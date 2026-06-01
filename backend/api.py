"""
CatchBox - API Routes
FastAPI router with REST endpoints and WebSocket for real-time progress.
Supports config management, mobile transfer endpoints, and share-link endpoints.
"""

import asyncio
import json
import logging
from typing import Optional

from fastapi import APIRouter, WebSocket, WebSocketDisconnect, Request
from pydantic import BaseModel  # noqa: F401  (legacy import compatibility)
try:
    from starlette.websockets import WebSocketState
except Exception:  # pragma: no cover — Starlette 항상 존재하지만 안전망
    WebSocketState = None  # type: ignore

from backend.config import ConfigManager  # noqa: F401  (legacy import compatibility)
from backend.native_notify import notify_hybrid, stop_flash_taskbar, is_app_active  # noqa: F401
from backend.notifier import Notifier
from backend.updater import router as updater_router
from backend.catchbox import CatchBoxManager  # noqa: F401  (legacy import compatibility)

logger = logging.getLogger("catchbox.api")

# ---------------------------------------------------------------------------
# OG preview / analyze → backend/api_preview.py 로 분리됨 (2026-04-17 리팩토링 2단계)
# _og_deps 는 system-health 엔드포인트가 참조하므로 여기서 re-export.
# ---------------------------------------------------------------------------
from backend.api_preview import _og_deps  # noqa: F401 (system-health 에서 사용)

router = APIRouter()
router.include_router(updater_router)

# Lock to protect concurrent JSON writes
_history_lock = asyncio.Lock()

# ---------------------------------------------------------------------------
# WebSocket connection manager
# ---------------------------------------------------------------------------

class ConnectionManager:
    """Manages WebSocket connections for real-time progress updates."""

    def __init__(self):
        self.active_connections: list[WebSocket] = []

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        self.active_connections.append(websocket)
        logger.debug(f"WebSocket connected. Total: {len(self.active_connections)}")

    def disconnect(self, websocket: WebSocket):
        try:
            self.active_connections.remove(websocket)
        except ValueError:
            pass
        logger.info(f"WebSocket disconnected. Total: {len(self.active_connections)}")

    async def broadcast(self, message: dict):
        """Broadcast to all connected clients; prunes dead connections.

        v4.11.10 (2026-04-25): 연속 업로드/다운로드 시 느려진 WS 클라이언트
        (폰이 백그라운드로 빠졌거나 절전 모드) 때문에 후속 메시지가 전부
        지연되어 일부 버블이 누락되던 문제 대응. 개별 send 에 2초 타임아웃.
        초과시 해당 연결만 끊고 나머지는 계속 진행.

        2026-05-14 (POST-ROLLBACK): client_state 사전 체크 추가.
          기존엔 close 직후/disconnect race 인 ws 에도 send_json 시도 →
          asyncio.exceptions.CancelledError + RuntimeError("Cannot call ... after close")
          가 170+ 회 폭주. CONNECTED 상태 아닌 ws 는 그냥 prune.
        """
        if not self.active_connections:
            return
        disconnected = []
        for ws in list(self.active_connections):
            # 사전 가드: 이미 닫힌/닫히는 중인 ws 는 건너뛰고 prune.
            try:
                if WebSocketState is not None:
                    cs = getattr(ws, "client_state", None)
                    if cs is not None and cs != WebSocketState.CONNECTED:
                        disconnected.append(ws)
                        continue
            except Exception:
                disconnected.append(ws)
                continue
            try:
                await asyncio.wait_for(ws.send_json(message), timeout=2.0)
            except asyncio.TimeoutError:
                logger.warning("WebSocket send_json timed out — dropping slow client")
                disconnected.append(ws)
            except Exception:
                disconnected.append(ws)
        for ws in disconnected:
            try:
                self.active_connections.remove(ws)
            except ValueError:
                pass
            logger.debug("Removed dead WebSocket connection during broadcast.")


manager = ConnectionManager()

# Module-level singletons
_notifier: Optional[Notifier] = None


# ---------------------------------------------------------------------------
# Singleton helpers
# ---------------------------------------------------------------------------

def _get_app_state(request: Request):
    return request.app.state.app_state


def _get_share_store_v5(request: Request):
    """V5 ShareStore 싱글톤 반환. 부팅시 main.py 가 app_state._share_v5 설정.

    V5 (2026-04-26): per-user 토큰 + access keys 모델.
    부팅 실패시 _share_v5 가 None 일 수 있으니 호출측 가드.
    """
    state = _get_app_state(request)
    return getattr(state, "_share_v5", None)


# ---------------------------------------------------------------------------
# V3 CatchBox DI helpers → backend/api_catchbox.py 로 분리됨 (2026-04-17 리팩토링)
# api_v4_box.py / api_v4_phone.py / 내부 _send_paths_to_mobile 호환 위해 re-export.
# ---------------------------------------------------------------------------
from backend.api_catchbox import (  # noqa: F401
    _get_catchbox,
    _start_thumb_queue,
    _cbx_notify_thumb_ready,
    _cbx_publish_items_changed,
    _CBX_PLACEHOLDER_PNG,  # api_share 의 /share/{token}/thumb 에서 deferred import
    _cbx_decode_rel,       # api_share 의 다수 endpoint 에서 deferred import
)


def _get_notifier(request: Request = None) -> Notifier:
    global _notifier
    if _notifier is None:
        _notifier = Notifier()
        if request:
            state = _get_app_state(request)
            _notifier.set_api_port(state.port)
    return _notifier


def _notify_with_config(config, **kwargs):
    """
    notify_hybrid wrapper. v4.11.12 (2026-04-25): 마스터 DND 스위치 우선 검사.
      - notifications_enabled=False → 모든 알림 억제, notify_hybrid 미호출.
        (사운드, 토스트, 작업표시줄 flash 포함 전부 OFF — 방해금지 모드 시맨틱)
      - notifications_enabled=True → 기존 notify_sound / notify_toast 세부 스위치로 분기.
    반환값은 notify_hybrid 시맨틱 유지 (app active 여부) — DND 차단 시엔 False.
    """
    try:
        if config is not None and not config.get("notifications_enabled", True):
            return False  # DND — skip notification entirely
    except Exception:
        pass
    return notify_hybrid(
        **kwargs,
        sound_enabled=config.get("notify_sound", True),
        toast_enabled=config.get("notify_toast", True),
    )


def notify_gated(config, **kwargs):
    """
    공개 API: 개별 native 알림 호출 지점(main.py 의 엔진 업데이트 등) 이
      _notify_with_config 와 동일한 DND 정책을 따르도록 쓰는 헬퍼.
    _notify_with_config 와 기능은 같지만 이름만 외부 호출용으로 분리 (명확성).
    """
    return _notify_with_config(config, **kwargs)


# ---------------------------------------------------------------------------
# v4.11.12 (2026-04-25): 크로스-스레드 config 변경 브로드캐스트.
#   트레이 스레드(pystray) 에서 config 을 수정했을 때 프런트엔드(설정 페이지)
#   가 실시간으로 체크박스 상태를 따라가도록 WS 로 알린다.
#   app_state._main_loop 은 FastAPI lifespan 시작 시 main.py 에서 저장.
# ---------------------------------------------------------------------------

def broadcast_config_update_threadsafe(app_state, key: str, value):
    """
    아무 스레드에서나 호출해도 안전한 config_update WS 브로드캐스트.
    app_state 가 보유한 asyncio 메인 루프에 스케줄링한다.
    메인 루프가 아직 없거나 종료된 경우엔 조용히 스킵.
    """
    loop = getattr(app_state, "_main_loop", None)
    if not loop:
        return
    try:
        payload = {"type": "config_update", "key": key, "value": value}
        asyncio.run_coroutine_threadsafe(manager.broadcast(payload), loop)
    except Exception as e:
        logger.debug(f"broadcast_config_update_threadsafe error: {e}")


# ---------------------------------------------------------------------------
# REST endpoints — preview/analyze → backend/api_preview.py 로 분리됨
# ---------------------------------------------------------------------------
from backend.api_preview import router as _preview_router
router.include_router(_preview_router)


# ---------------------------------------------------------------------------
# System / Config / Window → backend/api_system.py 로 분리됨 (2026-04-17 리팩토링)
#   floating-input, chat-history, config, system-health,
#   export-logs, open-folder, save-file-as, open-url,
#   open-transcript-folder, choose-download-dir, set-autostart,
#   stop-flash, save-window-state, toggle-ontop
# ---------------------------------------------------------------------------
from backend.api_system import router as _system_router
router.include_router(_system_router)


# ---------------------------------------------------------------------------
# Phase 6-A (2026-05-23): Unified Uploader (50MB+ 단일 파일 chunked upload)
#   POST /upload/start /chunk /finish /cancel  + GET /upload/status
#   기존 /api/v4/mobile/chat/upload, /api/v5/share/upload 는 그대로 (50MB 미만용).
#   Phase 6-B: frontend UnifiedUploader 가 본 endpoint 호출.
# ---------------------------------------------------------------------------
from backend.api_uploader import router as _uploader_router
router.include_router(_uploader_router)


# ---------------------------------------------------------------------------
# CatchLink timeline — 텔레그램 "Saved Messages" 스타일 양방향 공유 로그
# (Phase 1C v3, 2026-04-18). PC·모바일 어느 쪽에서 올려도 양쪽 공유.
# ---------------------------------------------------------------------------
from backend.api_catchlink import router as _catchlink_router
router.include_router(_catchlink_router)


# ---------------------------------------------------------------------------
# Mobile / Vault / QR → backend/api_mobile.py 로 분리됨 (2026-04-17 리팩토링)
# _vault_guess_mime 는 api_catchbox 가 참조하므로 re-export.
# ---------------------------------------------------------------------------
from backend.api_mobile import router as _mobile_router
router.include_router(_mobile_router)
from backend.api_mobile import _vault_guess_mime  # noqa: F401


# ---------------------------------------------------------------------------
# WebSocket endpoint — generic progress / control channel (PC 전용)
# /ws/mobile 은 api_mobile_chat 으로 분리됨.
# ---------------------------------------------------------------------------

@router.websocket("/ws/progress")
async def websocket_progress(websocket: WebSocket):
    # Phase 6-U50 (2026-05-26): LAN Token Gate — WS 도 검증.
    from backend.lan_token import verify_websocket
    app_state = websocket.app.state.app_state
    if not verify_websocket(websocket, app_state):
        await websocket.close(code=1008)
        return
    await manager.connect(websocket)
    try:
        while True:
            raw = await websocket.receive_text()
            if raw == "status":
                # 진행 중인 작업이 없으므로 빈 배열로 응답 (레거시 클라이언트 호환).
                await websocket.send_json({"type": "status", "tasks": []})
            else:
                # JSON 메시지 처리 (pc_text 등)
                try:
                    data = json.loads(raw)
                    if data.get("type") == "pc_text":
                        # _handle_pc_text 는 api_mobile_chat 으로 분리됨 — 순환 참조 회피 deferred
                        from backend.api_mobile_chat import _handle_pc_text
                        await _handle_pc_text(websocket, data)
                except (json.JSONDecodeError, ValueError):
                    pass
    except WebSocketDisconnect:
        manager.disconnect(websocket)
    except Exception:
        logger.exception("WebSocket handler error")
        manager.disconnect(websocket)


# ---------------------------------------------------------------------------
# Mobile Chat / Mobile WebSocket
# → backend/api_mobile_chat.py 로 분리됨 (2026-04-17 리팩토링 2단계 — 최종 추출)
#   GET       /mobile-status
#   WebSocket /ws/mobile
#   POST      /mobile-chat/upload
#   POST      /mobile-chat/send-to-mobile
#   GET       /mobile-chat/temp-download/{filename}
#   GET       /mobile-chat/inbox-file/{rel:path}
#
# Re-export 주의:
#   - mobile_chat_mgr : api_catchbox / api_system / api_transfer / api_v4_phone
#                       이 `from backend.api import mobile_chat_mgr` 로 사용.
#   - _send_paths_to_mobile : api_transfer 의 /pc-to-mobile/send-path,
#                             /transfer-sessions/resend 에서 사용.
#   - _detect_category / _guess_mime : api_transfer 의 파일 메타 구성에서 사용.
# ---------------------------------------------------------------------------
from backend.api_mobile_chat import router as _mobile_chat_router
router.include_router(_mobile_chat_router)
from backend.api_mobile_chat import (  # noqa: F401
    mobile_chat_mgr,
    _send_paths_to_mobile,
    _detect_category,
    _guess_mime,
)


# ---------------------------------------------------------------------------
# PC↔Mobile Transfer Sessions → backend/api_transfer.py 로 분리됨 (2026-04-17 리팩토링)
#   DELETE /transfer-sessions/{session_id}
#   POST   /pc-to-mobile/send-path
#   POST   /pc-to-mobile/upload
#   GET    /transfer-sessions
#   POST   /transfer-sessions/resend
#
# Helper (_save_transfer_session) 은 api.py 의 다른 엔드포인트가 사용하므로 re-export.
# ---------------------------------------------------------------------------
from backend.api_transfer import router as _transfer_router
router.include_router(_transfer_router)
from backend.api_transfer import (  # noqa: F401
    _save_transfer_session,
)


# ---------------------------------------------------------------------------
# D5: GitHub Issues 오류 신고 (Error Report)
# → backend/api_errors.py 로 분리됨 (2026-04-17 리팩토링 2단계)
# ---------------------------------------------------------------------------
from backend.api_errors import router as _errors_router
router.include_router(_errors_router)


# ===========================================================================
# V3 CATCHBOX-REARCH v1.0 → backend/api_catchbox.py 로 분리됨 (2026-04-17 리팩토링)
#   /catchbox/home-feed, /catchbox/sources (GET/POST/DELETE), /catchbox/pick-folder,
#   /catchbox/ui-state (GET/POST), /catchbox/list, /catchbox/meta,
#   /catchbox/thumb/{id}, /catchbox/stream/{id}
# ===========================================================================
from backend.api_catchbox import router as _catchbox_router
router.include_router(_catchbox_router)


# ===========================================================================
# V4 Direct Share + Public Share → backend/api_share.py 로 분리됨 (2026-04-17 리팩토링)
#   /direct-share/status, control-panel, retry, toggle, route-mode, protocols
#   /share/{token}/feed, info, list, meta, stream, thumb, zip
#   /share/create, list, toggle, remove, find
# ===========================================================================
from backend.api_share import router as _share_router
router.include_router(_share_router)
from backend.api_share import _serve_thumb_file  # noqa: F401  (api_catchbox deferred import 호환)

# ===========================================================================
# V5 (2026-04-26) — per-user 토큰 + access keys 모델
#   /api/v5/share/info, settings, links, links/find, links/create, links/update, links/remove
# 기존 /api/share/* (V4) 엔드포인트는 Phase 4 에서 프런트 전환 후 정리.
# ===========================================================================
from backend.api_share_v5 import router as _share_v5_router
router.include_router(_share_v5_router)

# Phase C-1 v6 (2026-05-29): 공유 앨범 API — INTERFACES.md §3 신규 라우트.
from backend.api_share_album import router as _share_album_router
router.include_router(_share_album_router)

# Phase C-4 v6 (2026-05-29): 공유 앨범 댓글/좋아요 (PC 파일 + WS, KV X).
from backend.api_share_social import router as _share_social_router
router.include_router(_share_social_router)

# Phase D v6 (2026-05-29): HEVC 자동 변환 + 영상 sprite — ffmpeg essentials.
from backend.api_share_video import router as _share_video_router
router.include_router(_share_video_router)

# v1 로컬 허브 (2026-06-01): /api/main/* — PC 주인이 자기 라이브러리(SQLite) 보기.
from backend.api_main import router as _main_router
router.include_router(_main_router)
