"""
CatchBox - Mobile Chat Module (v5.2+)

모바일 채팅 전용 WebSocket + 파일 업로드/귀환.
기존 mobile transfer 경로와 완전히 분리된 채널 (ConnectionManager 는 PC 전용).

분리 경위: 2026-04-17 리팩토링 2단계 (backend/api.py 분리) 11번째 (최종) 추출.

엔드포인트:
  - GET       /mobile-status                        : 현재 모바일 WS 접속 수
  - WebSocket /ws/mobile                            : 모바일 채팅 전용 WebSocket
  - POST      /mobile-chat/upload                   : 모바일 → PC 파일 업로드 (multipart)
  - POST      /mobile-chat/send-to-mobile           : PC → 모바일 파일 전송 (경로 기반)
  - GET       /mobile-chat/temp-download/{filename} : 임시 ZIP/파일 다운로드
  - GET       /mobile-chat/inbox-file/{rel:path}    : mobile_inbox 파일 inline 서빙

이 모듈이 관리하는 모듈 레벨 싱글톤:
  - mobile_chat_mgr : _MobileChatManager() — PC 채널(manager)과 완전 분리

헬퍼 / 클래스:
  - _MobileChatManager           : WebSocket 연결 + 세션(device_id) 메타 관리
  - _handle_mobile_message       : 모바일에서 수신한 text/link 처리
  - _handle_pc_text              : PC 에서 보낸 text/link 처리
  - _send_paths_to_mobile        : PC → 모바일 파일 전송 공용 유틸 (catchbox 무효화 포함)
  - _detect_category             : 확장자/MIME 기반 image/video/audio/document 분류
  - _guess_mime                  : mimetypes 기반 MIME 추정

Re-export 주의:
  - api.py 는 `mobile_chat_mgr`, `_send_paths_to_mobile`, `_detect_category`,
    `_guess_mime` 을 re-export 하여 api_catchbox / api_system / api_transfer /
    api_v4_phone 등이 `from backend.api import ...` 로 유지하던 deferred import
    경로를 그대로 보존한다.
  - `_handle_pc_text` 는 api.py 의 /ws/progress WebSocket 핸들러가 호출하므로
    api.py 도 deferred import 로 참조한다.

순환 참조 회피: backend.api 의 `_get_app_state`, `manager`, `_get_catchbox`,
`_cbx_publish_items_changed`, `_notify_with_config` 은 함수 호출 시점 지연 import.

backend.api_transfer 의 `_save_transfer_session` 도 지연 import.
"""

import asyncio
import json
import logging
import os
import re
import unicodedata
import uuid
from datetime import datetime
from pathlib import Path
from typing import Optional

import aiofiles
from fastapi import APIRouter, WebSocket, WebSocketDisconnect, Request, BackgroundTasks
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel
try:
    from starlette.websockets import WebSocketState
except Exception:  # pragma: no cover
    WebSocketState = None  # type: ignore

logger = logging.getLogger("catchbox.api.mobile_chat")

router = APIRouter()


# ---------------------------------------------------------------------------
# 폰 → PC 보내기 — 보안 함수 + Pydantic 모델 (catchbox/src 이식, 2026-05-20)
# ---------------------------------------------------------------------------

_WIN_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


class PrecheckItem(BaseModel):
    name: str
    size: int


class PrecheckRequest(BaseModel):
    subfolder: str = ""
    items: list[PrecheckItem]
    from_send: bool = False  # Phase 6-U24 (2026-05-26): True 면 save_path_default 사용


def _safe_filename(name: str) -> str:
    """파일명 sanitize — NFC 정규화 + 경로 탈출·Windows 예약명·길이 200B 회피."""
    name = unicodedata.normalize("NFC", name or "")
    name = name.replace("\\", "_").replace("/", "_").replace(":", "_")
    name = "".join(c for c in name if 32 <= ord(c) < 127 or ord(c) >= 160)
    name = "".join(c for c in name if c not in '<>"|?*')
    name = name.strip(". ")
    name_bytes = name.encode("utf-8")
    if len(name_bytes) > 200:
        stem, sep, suffix = name.rpartition(".")
        if stem and sep and len(suffix) < 20:
            max_stem = 200 - len(suffix) - 1
            name = stem[:max_stem] + "." + suffix
        else:
            name = name[:200]
    stem_check = name.rpartition(".")[0] or name
    if stem_check.upper() in _WIN_RESERVED:
        name = "_" + name
    return name or f"unnamed_{datetime.now().strftime('%Y%m%d_%H%M%S')}"


def _safe_folder_name(name: str) -> str:
    """폴더명 sanitize — NFC 정규화 + 예약명 stem 판정 + 단일 레벨 강제."""
    if not name:
        return ""
    name = unicodedata.normalize("NFC", name)
    name = name.replace("\\", "_").replace("/", "_").replace(":", "_")
    name = "".join(c for c in name if 32 <= ord(c) < 127 or ord(c) >= 160)
    name = "".join(c for c in name if c not in '<>"|?*')
    name = name.strip(". ")
    if len(name.encode("utf-8")) > 100:
        name = name[:100]
    stem_check = name.rpartition(".")[0] or name
    if stem_check.upper() in _WIN_RESERVED:
        name = "_" + name
    return name


def _resolve_rel_target(base_dir: Path, relpath: str):
    """폴더 보내기 (webkitdirectory) 의 상대경로 보존.

    2026-05-31: 갤럭시 "폴더 보내기" → 파일이 webkitRelativePath ("일본여행/IMG.jpg")
    를 multipart filename 으로 전송. 이를 _평면 prefix_ ("일본여행_IMG.jpg") 대신
    _실제 하위 폴더_ (base_dir/일본여행/IMG.jpg) 로 복원 = 폰 폴더명 그대로 PC 에.

    반환: (target_subdir, safe_basename)
      - '/' 없으면 (사진/파일 보내기) → (base_dir, safe_filename) — 기존과 동일.
      - 각 경로 컴포넌트 _safe_folder_name sanitize → traversal('..') 방지.
    """
    rel = (relpath or "").replace("\\", "/")
    parts = [p for p in rel.split("/") if p not in ("", ".", "..")]
    if not parts:
        return base_dir, _safe_filename(relpath)
    dirs, base = parts[:-1], parts[-1]
    target = base_dir
    for d in dirs:
        safe_d = _safe_folder_name(d)
        if safe_d:
            target = target / safe_d
    return target, _safe_filename(base)


def _claim_target(directory: Path, name: str) -> Path:
    """파일명 충돌 시 _(1), _(2) 추가하면서 atomic create (O_EXCL = race-free)."""
    base = Path(name)
    stem, suffix = base.stem, base.suffix
    n = 0
    while True:
        target = directory / (name if n == 0 else f"{stem}_({n}){suffix}")
        try:
            fd = os.open(str(target), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
            os.close(fd)
            return target
        except FileExistsError:
            n += 1
            if n > 1000:
                raise RuntimeError("Too many filename collisions")


# ---------------------------------------------------------------------------
# Mobile Chat Transfer — v5.2 (신규, 기존 mobile transfer 완전 분리)
# ---------------------------------------------------------------------------

# 모바일 채팅 전용 WebSocket 연결 관리
class _MobileChatManager:
    """
    모바일 채팅 WebSocket 관리 (기존 manager와 완전 분리).

    v2.x: 원격 다운로드 지원을 위해 연결별 세션 메타데이터 저장.
    - sessions: WebSocket → {"device_id": str, "device_name": str, "last_seen": float}
    - 멀티 디바이스 완전 지원 전까지는 "가장 최근 세션"을 기본 타겟으로 본다.
    """
    def __init__(self):
        self.connections: list[WebSocket] = []
        # WebSocket 객체를 키로 사용 — 연결 수명과 동일
        self.sessions: dict[WebSocket, dict] = {}
        # v5.4 (2026-04-27): 토스트 알림 디바운스 — 마지막 알림 시각.
        #   모바일이 페이지 이동할 때마다 WS 재연결 → 매번 토스트 발생 문제 방지.
        self._last_notify_ts: float = 0.0
        # 2026-05-14: device_id 별 마지막 알림 시각 — 같은 폰이 페이지 이동으로
        #   재연결할 때 cooldown 확실히 보장. device_id 가 없는 익명 연결은
        #   전역 _last_notify_ts 만 사용.
        self._last_notify_by_device: dict[str, float] = {}

    @property
    def count(self) -> int:
        return len(self.connections)

    async def connect(self, websocket: WebSocket):
        await websocket.accept()
        import time as _time
        was_zero = (len(self.connections) == 0)
        now = _time.time()
        self.connections.append(websocket)
        # 초기 세션 엔트리 (device_id는 mobile_join에서 채워짐)
        self.sessions[websocket] = {
            "device_id": "",
            "device_name": "",
            "last_seen": now,
        }
        logger.info(f"Mobile WS connected. Total: {self.count}")
        await self._notify_pc_status()
        # 2026-05-14: 알림 발사는 mobile_join 메시지로 device_id 가 들어온 뒤로 미룸.
        #   connect 시점엔 device_id 가 비어있어 같은 폰의 페이지 이동 인지 어려움.
        #   _maybe_notify_connect(ws) 가 update_session 안에서도 호출됨.
        #   was_zero / now 를 세션에 stash 해서 join 시 활용.
        self.sessions[websocket]["_was_zero"] = was_zero
        self.sessions[websocket]["_connected_at"] = now
        # device_id 없는 연결도 빠르게 알림 발사 (모바일 페이지에서 join 안 보낼 수 있음)
        # — 우선 익명 알림 정책으로 한 번 시도, device_id 들어오면 다시 체크.
        self._maybe_notify_connect(websocket)

    # ── 2026-05-14: 토스트 알림 발사 가드 ──
    #   1) was_zero (0→1 신규 연결) 이고
    #   2) device_id 기반 cooldown (10분) 또는 전역 cooldown (10분) 을 통과해야 발사.
    #   같은 폰의 페이지 이동(WS 재연결) 은 같은 device_id → cooldown 적용 → 알림 X.
    #   다른 폰의 신규 연결은 device_id 다름 → 알림 발사.
    _NOTIFY_COOLDOWN_SEC = 600   # 10 분
    _did_notify_keyed: dict = None   # type: ignore[assignment]  (init in __init__)

    def _maybe_notify_connect(self, websocket) -> None:
        import time as _time
        sess = self.sessions.get(websocket)
        if not sess:
            return
        if sess.get("_notified"):
            return  # 이미 알림 발사된 세션 (재호출 무시)
        was_zero = bool(sess.get("_was_zero"))
        if not was_zero:
            sess["_notified"] = True  # 다른 연결이 이미 있으니 알림 X
            return
        now = _time.time()
        device_id = sess.get("device_id") or ""
        cooldown = self._NOTIFY_COOLDOWN_SEC
        # device_id 별 cooldown 우선 체크
        if device_id:
            last = self._last_notify_by_device.get(device_id, 0.0)
            if (now - last) <= cooldown:
                sess["_notified"] = True
                return
        # 전역 cooldown (익명 연결 + 새 device_id 양쪽 보호)
        if (now - self._last_notify_ts) <= cooldown:
            sess["_notified"] = True
            return
        # 알림 발사
        sess["_notified"] = True
        self._last_notify_ts = now
        if device_id:
            self._last_notify_by_device[device_id] = now
        try:
            from backend.native_notify import notify_hybrid
            notify_hybrid(
                title="📱 폰 연결됨",
                body="모바일 캐치링크가 연결되었습니다.",
                channel="mobile_connect",
                popup_duration_ms=3500,
                sound_enabled=True,
                toast_enabled=True,
            )
        except Exception:
            logger.debug("mobile_connect: notify_hybrid failed", exc_info=True)

    def disconnect(self, websocket: WebSocket):
        try:
            self.connections.remove(websocket)
        except ValueError:
            pass
        self.sessions.pop(websocket, None)
        logger.info(f"Mobile WS disconnected. Total: {self.count}")
        asyncio.ensure_future(self._notify_pc_status())

    def update_session(self, websocket: WebSocket, *, device_id: str = "", device_name: str = ""):
        """mobile_join 수신 시 세션 메타 업데이트. 빈 필드는 유지."""
        sess = self.sessions.get(websocket)
        if not sess:
            return
        prev_device_id = sess.get("device_id") or ""
        if device_id:
            sess["device_id"] = device_id
        if device_name:
            sess["device_name"] = device_name
        sess["last_seen"] = __import__("time").time()
        # 2026-05-14: 알림이 connect 시점엔 device_id 없이 발사됐을 수 있음.
        #   join 으로 device_id 가 들어오면 _last_notify_by_device 동기화 →
        #   다음 페이지 이동 시 같은 폰 인식 → cooldown 적용 → 재알림 차단.
        if device_id and sess.get("_notified") and prev_device_id != device_id:
            self._last_notify_by_device[device_id] = self._last_notify_ts

    def touch(self, websocket: WebSocket):
        sess = self.sessions.get(websocket)
        if sess:
            sess["last_seen"] = __import__("time").time()

    def get_primary_session(self) -> Optional[dict]:
        """
        현재 '대표' 모바일 세션 반환.
        1차: 가장 최근 활동 세션 1개. 멀티 디바이스 확장 시 여기를 교체.
        """
        if not self.sessions:
            return None
        # last_seen 내림차순
        items = sorted(self.sessions.values(), key=lambda s: s.get("last_seen", 0.0), reverse=True)
        return items[0] if items else None

    def find_session_by_device(self, device_id: str) -> Optional[dict]:
        if not device_id:
            return None
        for sess in self.sessions.values():
            if sess.get("device_id") == device_id:
                return sess
        return None

    async def broadcast(self, message: dict):
        # v4.11.10 (2026-04-25): 폰 백그라운드/절전으로 느려진 WS 클라이언트가
        # 후속 broadcast 를 막지 않도록 개별 send 에 2초 타임아웃.
        # 2026-05-14 (POST-ROLLBACK): client_state 사전 체크 추가. close race
        #   상태인 ws 에 send_json 시도하면 asyncio CancelledError + RuntimeError
        #   ("Cannot call ... after close") 가 170+ 회 폭주.
        dead = []
        for ws in list(self.connections):
            try:
                if WebSocketState is not None:
                    cs = getattr(ws, "client_state", None)
                    if cs is not None and cs != WebSocketState.CONNECTED:
                        dead.append(ws)
                        continue
            except Exception:
                dead.append(ws)
                continue
            try:
                await asyncio.wait_for(ws.send_json(message), timeout=2.0)
            except asyncio.TimeoutError:
                logger.warning("mobile WebSocket send_json timed out — dropping slow client")
                dead.append(ws)
            except Exception:
                dead.append(ws)
        for ws in dead:
            try:
                self.connections.remove(ws)
            except ValueError:
                pass
            self.sessions.pop(ws, None)

    async def _notify_pc_status(self):
        """모바일 접속 수 변경 시 PC WebSocket으로 상태 브로드캐스트.

        2026-05-21: device_name 도 함께 전송 → PC 프론트가 별도 HTTP 폴링 없이
        WS 이벤트만으로 chip/onboard 메시지 갱신 가능.
        """
        from backend.api import manager
        device_name = ""
        try:
            for sess in self.sessions.values():
                nm = (sess.get("device_name") or "").strip()
                if nm:
                    device_name = nm
                    break
        except Exception:
            pass
        await manager.broadcast({
            "type": "mobile_status",
            "connected": self.count,
            "device_name": device_name,
        })


mobile_chat_mgr = _MobileChatManager()


@router.get("/mobile-status")
async def get_mobile_status():
    """현재 모바일 WebSocket 접속 수 + 가장 최근 기기 이름 반환.

    v4.11.7 (2026-04-23): 상단 폰 연결 상태 표시용. device_name 이 있는
      세션이 하나라도 있으면 그 이름을 사용 (여러 폰 동시 접속 케이스 희귀).
    """
    device_name = ""
    try:
        for sess in mobile_chat_mgr.sessions.values():
            nm = (sess.get("device_name") or "").strip()
            if nm:
                device_name = nm
                break
    except Exception:
        pass
    return {"connected": mobile_chat_mgr.count, "device_name": device_name}


@router.websocket("/ws/mobile")
async def websocket_mobile(websocket: WebSocket):
    """모바일 채팅 전용 WebSocket."""
    # Phase 6-U50 (2026-05-26): LAN Token Gate — WS 도 검증.
    from backend.lan_token import verify_websocket
    app_state = websocket.app.state.app_state
    if not verify_websocket(websocket, app_state):
        await websocket.close(code=1008)
        return
    await mobile_chat_mgr.connect(websocket)
    try:
        while True:
            raw = await websocket.receive_text()
            try:
                data = json.loads(raw)
                msg_type = data.get("type")

                if msg_type == "mobile_join":
                    # v2.x: device_id / device_name 수용 (리모컨 세션 식별자)
                    dev_id = (data.get("device_id") or "").strip()
                    dev_name = (data.get("device_name") or "").strip()
                    mobile_chat_mgr.update_session(
                        websocket, device_id=dev_id, device_name=dev_name,
                    )
                    logger.info(f"Mobile client joined chat device_id={dev_id or '-'}")

                elif msg_type in ("text_send", "link_send"):
                    mobile_chat_mgr.touch(websocket)
                    await _handle_mobile_message(websocket, data)

                elif msg_type == "ping":
                    mobile_chat_mgr.touch(websocket)
                    await websocket.send_json({"type": "pong"})

            except json.JSONDecodeError:
                pass
    except WebSocketDisconnect:
        mobile_chat_mgr.disconnect(websocket)
    except Exception:
        logger.exception("Mobile WebSocket error")
        mobile_chat_mgr.disconnect(websocket)


_URL_RE = re.compile(r'https?://[^\s]+', re.IGNORECASE)


async def _handle_mobile_message(websocket: WebSocket, data: dict):
    """모바일에서 수신한 텍스트/링크 메시지를 PC에 브로드캐스트하고 JSONL에 저장."""
    from backend.api import _notify_with_config
    from backend.api_transfer import _save_transfer_session

    text = (data.get("text") or "").strip()
    if not text:
        return

    url = (data.get("url") or "").strip()
    # 서버 측 검증: 프론트가 보낸 type을 신뢰하되, URL 포함 여부도 확인
    has_url = bool(url) or bool(_URL_RE.search(text))
    if has_url and not url:
        m = _URL_RE.search(text)
        url = m.group(0) if m else ""

    msg_type = "link" if has_url else "text"
    ts = datetime.now().isoformat()
    session_id = datetime.now().strftime("%Y%m%d_%H%M%S")

    # V3 MOBILE-V3-UNIFY: PC↔모바일 채팅 동기화 레이어 제거.
    # 모바일에서 친 텍스트/링크는 더 이상 PC 채팅에 에코하지 않는다.
    # (명령/결과 이벤트 — remote_dl_progress / file_send / delete 등 — 는 그대로 유지)
    # JSONL 기록 / 네이티브 알림 / logger 는 유지.
    logger.info(f"Mobile {msg_type} (chat-sync OFF): {text[:80]}")

    # v2.6: Windows 네이티브 알림
    try:
        state = websocket.app.state.app_state
        _notify_with_config(
            state.config,
            title="📱 모바일 메시지",
            body=text[:80],
        )
    except Exception:
        pass

    # 2) JSONL 기록 (transfer_sessions.jsonl)
    try:
        state = websocket.app.state.app_state
        await _save_transfer_session(Path(state.data_dir), {
            "session_id": session_id,
            "direction": "mobile_to_pc",
            "type": msg_type,
            "name": text[:50],
            "text": text,
            "url": url,
            "count": 1,
            "is_zip": False,
            "saved_path": "",
            "total_size": 0,
            "status": "success",
            "created_at": ts,
        })
    except Exception as e:
        logger.warning(f"Failed to save mobile message session: {e}")


async def _handle_pc_text(websocket: WebSocket, data: dict):
    """PC에서 보낸 텍스트를 모바일에 브로드캐스트하고 JSONL에 저장."""
    from backend.api_transfer import _save_transfer_session

    text = (data.get("text") or "").strip()
    if not text:
        return

    url = ""
    has_url = bool(_URL_RE.search(text))
    if has_url:
        m = _URL_RE.search(text)
        url = m.group(0) if m else ""

    msg_type = "link" if has_url else "text"
    ts = datetime.now().isoformat()
    session_id = datetime.now().strftime("%Y%m%d_%H%M%S")

    # V3 MOBILE-V3-UNIFY: PC↔모바일 채팅 동기화 레이어 제거.
    # PC에서 친 텍스트/링크는 더 이상 모바일 채팅에 에코하지 않는다.
    # (명령/결과 이벤트 — pc_to_mobile_send_path / pc_to_mobile_upload 등 — 는 그대로 유지)
    # JSONL 기록 / logger 는 유지.
    logger.info(f"PC {msg_type} (chat-sync OFF): {text[:80]}")

    # JSONL 기록
    try:
        state = websocket.app.state.app_state
        await _save_transfer_session(Path(state.data_dir), {
            "session_id": session_id,
            "direction": "pc_to_mobile",
            "type": msg_type,
            "name": text[:50],
            "text": text,
            "url": url,
            "count": 1,
            "is_zip": False,
            "saved_path": "",
            "total_size": 0,
            "status": "success",
            "created_at": ts,
        })
    except Exception as e:
        logger.warning(f"Failed to save PC text session: {e}")


# ---------------------------------------------------------------------------
# 파일 카테고리 감지 헬퍼
# ---------------------------------------------------------------------------
_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".heic", ".heif", ".bmp", ".svg"}
_VIDEO_EXTS = {".mp4", ".mov", ".avi", ".webm", ".mkv", ".wmv", ".flv", ".m4v"}
_AUDIO_EXTS = {".mp3", ".wav", ".m4a", ".aac", ".ogg", ".flac", ".wma"}

def _detect_category(filename: str, mime: str = "") -> str:
    ext = Path(filename).suffix.lower()
    if ext in _IMAGE_EXTS or mime.startswith("image/"):
        return "image"
    if ext in _VIDEO_EXTS or mime.startswith("video/"):
        return "video"
    if ext in _AUDIO_EXTS or mime.startswith("audio/"):
        return "audio"
    return "document"

def _guess_mime(filename: str) -> str:
    import mimetypes
    mt, _ = mimetypes.guess_type(filename)
    return mt or "application/octet-stream"


@router.post("/mobile-chat/precheck")
async def mobile_chat_precheck(request: Request, body: PrecheckRequest):
    """업로드 _전_ 중복 검사 (catchbox/src 이식, 2026-05-20).

    같은 이름 + 같은 크기 = 'skip', 새로 업로드할 항목 = 'upload'.
    저장 위치 결정 로직은 /mobile-chat/upload 와 동일.
    """
    from backend.mobile_transfer import get_transfer_base
    from starlette.concurrency import run_in_threadpool
    # Phase 6-U24 (2026-05-26): from_send 분기 — upload 와 동일 로직.
    inbox_base = get_transfer_base("default" if body.from_send else "chat")
    safe_sub = _safe_folder_name(body.subfolder)
    target_dir = inbox_base / safe_sub if safe_sub else inbox_base

    # 2026-05-31: 폴더 통째 (685개+) 보내기 → 동기 stat 루프가 event loop 블로킹
    #   → "전송 준비 중" 에서 멈춤. threadpool 로 빼서 비동기 처리.
    def _scan():
        skip = []
        upload = []
        for item in body.items:
            # 2026-05-31: 폴더 보내기 상대경로 보존 → 업로드 저장 위치와 동일 키로 체크.
            sub_dir, safe_name = _resolve_rel_target(target_dir, item.name)
            existing = sub_dir / safe_name
            if existing.exists() and existing.is_file():
                try:
                    if existing.stat().st_size == item.size:
                        skip.append(item.name)
                        continue
                except OSError:
                    pass
            upload.append(item.name)
        return skip, upload

    skip, upload = await run_in_threadpool(_scan)
    return {"skip": skip, "upload": upload}


# ── Phase D-final 안정화 (2026-06-01): 모바일히어로 전송완료 판정 + 창 소환 (백엔드 디바운스) ──
#   채팅은 broadcast_new→summon 으로 창을 띄우지만, 모바일히어로는 evaluate_js 만 해서
#   숨김/최소화 시 창이 안 떴음. 또 프론트 setTimeout 은 창 숨김 시 throttle 됨.
#   → 백엔드에서 배치마다 1.5초 디바운스 → 완료 시 window.show + 전면화 + 사진 렌더.
_arrival_timer = None

# 🔴 2026-06-09: 작은 사진 multipart 업로드(/mobile-chat/upload)는 chunked 세션
#   매니저(active_count)에 안 잡힘 → 전송 중 active_count("mobile_chat")=0 →
#   arrival_in_progress 가 1.5초 디바운스에만 의존 → 사진 배치 사이 공백마다
#   조기 flush → 전송 _도중_ rescan+thumb_prewarm 발동(디스크 경합, 5초→7~8초).
#   해결: in-flight multipart 업로드 수를 직접 카운트(진입 +1 / 종료 -1).
#   멀티전송 10워커가 동시에 돌아도 _마지막_ 워커가 끝나야 0 → 정확한 "전송 중" 신호.
#   (이벤트 루프 단일 스레드 + GIL: 정수 inc/dec 는 원자적, 별도 Lock 불필요.)
_inflight_hero_uploads = 0


def _hero_upload_inc() -> None:
    global _inflight_hero_uploads
    _inflight_hero_uploads += 1


def _hero_upload_dec() -> None:
    global _inflight_hero_uploads
    _inflight_hero_uploads = max(0, _inflight_hero_uploads - 1)


def arrival_in_progress(app_state=None) -> bool:
    """전송 진행 중? — 🔴 정확한 신호 = _활성 업로드_ 가 있거나 완료 settle 디바운스 대기 중.
    (시간 추측 아님 — 영상처럼 파일 간격이 길어도 업로드가 살아있으면 진행 중.)
    main_rescan 이 _전송 중_ 무거운 scan/EXIF/썸네일을 보류하는 가드 (디스크 경합 방지, Phase D-final)."""
    # ① 작은 사진 multipart 업로드 in-flight (chunked 와 달리 세션매니저에 안 잡힘)
    if _inflight_hero_uploads > 0:
        return True
    try:
        if app_state is not None:
            from backend.uploader import get_session_manager
            # ② chunked(50MB+ 영상) 업로드 세션
            if get_session_manager(app_state).active_count("mobile_chat") > 0:
                return True
    except Exception:
        pass
    # ③ 완료 settle 디바운스 대기 중
    return _arrival_timer is not None


def _do_arrival_flush(app_state):
    """전송 완료 → 창 소환(숨김/최소화 복원 + 전면화) + 사진 그리드 렌더."""
    global _arrival_timer
    # 🔴 settle(1.5초) 대기 중 _새 전송_ 이 진행 중이면 아직 진행 중 → 다시 미룸.
    #   ① in-flight 사진 multipart 업로드(2026-06-09) — 디바운스 공백 동안 워커가 살아있으면
    #      타이머 만료 순간에도 0 이 아님 → 조기 flush(전송 중 rescan/썸네일) 방지.
    if _inflight_hero_uploads > 0:
        _schedule_arrival_flush(app_state)
        return
    #   ② 영상 chunked 업로드 세션이 다시 떠 있는 경우(파일 간격이 길어도) 조기 갱신 방지.
    try:
        from backend.uploader import get_session_manager
        if get_session_manager(app_state).active_count("mobile_chat") > 0:
            _schedule_arrival_flush(app_state)
            return
    except Exception:
        pass
    _arrival_timer = None   # 🔴 전송 완료 확정 → 이후 main_rescan 이 정상 동작(scan+EXIF 수행)
    win = getattr(app_state, "webview_window", None)
    if not win:
        return
    try: win.show()        # pywebview 정식 un-hide (WebView2 제대로 깨움)
    except Exception: pass
    # 🔴 2026-06-05: win.restore() 제거 — 최대화(전체화면) 상태를 기본크기로 되돌리는 버그.
    #   복원/전면화는 bring_to_front 가 담당: _최소화면만_ SW_RESTORE, 그 외는 SW_SHOW(최대화 유지).
    try:
        from backend.native_notify import bring_to_front
        bring_to_front("grid")   # 최소화 복원 + 전면화 (최대화는 그대로 유지)
    except Exception:
        pass
    try:
        win.evaluate_js("window.cbxArrivalFlush && window.cbxArrivalFlush()")
    except Exception:
        logger.debug("arrival flush evaluate_js failed", exc_info=True)


def _schedule_arrival_flush(app_state):
    """배치마다 호출 — 1.5초 무도착이면(전송완료) 위를 실행. 백엔드 디바운스라 창 숨김 무관."""
    global _arrival_timer
    try:
        loop = asyncio.get_running_loop()
    except Exception:
        return
    if _arrival_timer:
        try: _arrival_timer.cancel()
        except Exception: pass
    _arrival_timer = loop.call_later(1.5, _do_arrival_flush, app_state)


@router.post("/mobile-chat/upload")
async def mobile_chat_upload(request: Request):
    """🔴 진행 카운터 래퍼 (2026-06-09) — in-flight multipart 업로드를 카운트해
    전송 _내내_ arrival_in_progress=True 유지 → 전송 중 rescan/썸네일/인덱싱 보류
    (디스크 경합 방지). 멀티전송 10워커가 동시에 와도 마지막이 끝나야 0 → 정확.
    본체는 _mobile_chat_upload_impl (기존 로직 그대로)."""
    _hero_upload_inc()
    try:
        return await _mobile_chat_upload_impl(request)
    finally:
        _hero_upload_dec()


async def _mobile_chat_upload_impl(request: Request):
    """모바일 → PC 보내기 (강화판, 2026-05-20 catchbox/src 이식).

    이식된 보안·성능:
      - _safe_filename / _safe_folder_name: NFC + Windows 예약명 + 길이 제한
      - _claim_target: atomic O_EXCL (race-free 병렬 워커 안전)
      - aiofiles + 16MB 청크: 비동기 디스크 IO (대용량 메모리 안전)

    저장 경로: ~/Downloads/CatchBox/<subfolder>/ ("모바일 수신함" 제거, 사용자 결정 ② A)
    채팅 timeline append 분기 제거 (사용자 요청 — 보내기 완료가 채팅으로 흘러가지 않음).
    전송내역(transfer_session) 기록과 PC WS broadcast 는 보존 (전송내역 카드 갱신용).
    """
    from backend.api import _get_app_state, manager, _notify_with_config
    from backend.api_transfer import _save_transfer_session
    from backend.mobile_transfer import get_transfer_base

    state = _get_app_state(request)

    # 2026-05-29: 업로드 중 prewarm worker 양보 — disk I/O 경쟁 회피.
    try:
        pm = getattr(state, "_prewarm", None)
        if pm is not None:
            pm.note_upload_activity()
    except Exception:
        pass

    form = await request.form()
    files = form.getlist("files")
    if not files:
        return {"success": False, "error": "파일이 없습니다."}
    # 🔴 원본 파일 날짜 (2026-06-08) — files 와 _같은 순서_ 의 평행 리스트.
    #   저장 후 mtime 을 되돌려 '오늘'/연속촬영 오인 버그 해결.
    lm_list = form.getlist("last_modified")

    session_id = datetime.now().strftime("%Y%m%d_%H%M%S")

    subfolder_raw = ""
    from_send = False  # phone-send.js (보내기 메뉴) 가 "from_send=1" 보내면 채팅 timeline 분기 skip
    upload_session_id = ""  # 2026-05-21: 한 사용자 액션 ID — 배치 머지 그룹화
    for key in form.keys():
        if key == "subfolder":
            val = form.getlist("subfolder")
            subfolder_raw = val[0] if val and isinstance(val[0], str) else ""
        elif key == "from_send":
            v = form.getlist("from_send")
            from_send = bool(v and v[0] in ("1", "true", "True"))
        elif key == "upload_session_id":
            v = form.getlist("upload_session_id")
            upload_session_id = (v[0] if v and isinstance(v[0], str) else "").strip()

    # Phase 6-U24 (2026-05-26): from_send 에 따라 _다른_ 저장 경로 base.
    #   from_send=True  → 보내기 메뉴 = save_path_default (config)
    #   from_send=False → 채팅 첨부   = save_path_chat (config, 빈값이면 default 와 동일)
    #   외장하드 분리 등으로 경로 무효 시 mobile_transfer.get_transfer_base 가 자동 fallback.
    inbox_base = get_transfer_base("default" if from_send else "chat")
    inbox_base.mkdir(parents=True, exist_ok=True)

    # Phase 6-U28 (2026-05-26): 자동 subfolder 로직 _완전 폐기_ — get_transfer_base("chat")
    #   가 _완성형 경로_ 반환 (save_path_chat 명시 → 그 경로, 비어있으면
    #   ~/Downloads/CatchBox/나와의 채팅). 사용자 명시 폴더 이름 변경 ("chat" → "나와의 채팅").

    safe_sub = _safe_folder_name(subfolder_raw)
    session_dir = inbox_base / safe_sub if safe_sub else inbox_base
    session_dir.mkdir(parents=True, exist_ok=True)

    saved_count = 0
    total_size = 0
    file_details = []
    client_names = []  # Phase 6-U80: 원본 client 이름 보존 (frontend 매칭용)
    CHUNK_SIZE = 16 * 1024 * 1024  # 16MB

    for i, f in enumerate(files):
        if not hasattr(f, "filename") or not f.filename:
            continue
        orig_client_name = f.filename  # _safe_filename 변환 전 원본 보존
        # 2026-05-31: 폴더 보내기 → webkitRelativePath ("폴더/파일") 를 _하위 폴더_ 로 복원.
        #   사진/파일 보내기 ('/' 없음) → session_dir 직접 저장 (기존 동일).
        sub_dir, safe_name = _resolve_rel_target(session_dir, f.filename)
        if sub_dir is not session_dir:
            sub_dir.mkdir(parents=True, exist_ok=True)
        target = _claim_target(sub_dir, safe_name)
        fsize = 0
        try:
            async with aiofiles.open(target, "wb") as buffer:
                while chunk := await f.read(CHUNK_SIZE):
                    await buffer.write(chunk)
                    fsize += len(chunk)
        except Exception as e:
            logger.warning(f"Mobile upload write error ({f.filename}): {e}")
            try:
                if target.exists():
                    target.unlink()
            except Exception:
                pass
            continue
        # 🔴 원본 날짜 복원 (2026-06-08): 저장 직후, rescan 전에 mtime 되돌림.
        try:
            from backend.uploader import apply_original_mtime
            lm = lm_list[i] if i < len(lm_list) else None
            apply_original_mtime(target, lm)
        except Exception:
            logger.debug("[mobile-chat] mtime restore skip", exc_info=True)
        saved_count += 1
        total_size += fsize
        mime = _guess_mime(target.name)
        ext_str = target.suffix.lower()
        cat = _detect_category(target.name, mime)
        file_details.append({
            "name": target.name,
            "size": fsize,
            "mime": mime,
            "ext": ext_str,
            "category": cat,
        })
        client_names.append(orig_client_name)  # Phase 6-U80: 응답 매칭용
        logger.info(f"Mobile upload: {target.name} ({fsize} bytes, {cat})")

    if saved_count == 0:
        return {"success": False, "error": "저장된 파일이 없습니다."}

    # Phase 6-U77/U80 (2026-05-26) helper — append_file_arrival 후 frontend 매칭용.
    #   client_name = 폰 측 원본 이름 (Windows _(N) 추가 전). 같은 순서로 zip.
    def _build_response_files(cl_msg_param):
        if not cl_msg_param:
            return []
        from backend.api_catchlink import _inject_file_urls
        inj = _inject_file_urls(cl_msg_param)
        if not inj:
            return []
        out = []
        inj_content = inj.get("content") or {}
        inj_files = inj_content.get("files") or []
        for idx_, ff in enumerate(inj_files):
            if isinstance(ff, dict):
                cn = client_names[idx_] if idx_ < len(client_names) else ff.get("name")
                out.append({
                    "name": ff.get("name"),
                    "client_name": cn,
                    "url": ff.get("url"),
                })
        return out

    from collections import Counter as _Counter
    cat_counts = _Counter(fd["category"] for fd in file_details)
    primary_cat = cat_counts.most_common(1)[0][0] if cat_counts else "document"

    # PC WebSocket 알림 (전송내역 갱신 신호 — 채팅 timeline 분기는 제거됨)
    await manager.broadcast({
        "type": "mobile_upload_complete",
        "count": saved_count,
        "total_size": total_size,
        "session_id": session_id,
        "path": str(session_dir),
        "category": primary_cat,
        "files": file_details,
    })

    logger.info(f"Mobile upload session {session_id}: {saved_count} files, {total_size} bytes, cat={primary_cat}")

    # 채팅 timeline append + WS broadcast — 보내기 메뉴(from_send=True) 일 때만 skip.
    # 채팅 메뉴 (mobile.js /mobile/chat) 의 파일 첨부는 그대로 채팅에 흘러감.
    catchlink_msg_id = None
    if not from_send:
        try:
            from backend.api_catchlink import append_file_arrival, broadcast_new
            sub_prefix = (subfolder_raw or "").strip().strip("/")
            timeline_files = []
            stem_to_jpg = {}
            for fd in file_details:
                nm = fd["name"]
                if "." in nm:
                    stem, ext = nm.rsplit(".", 1)
                    if ext.lower() in ("jpg", "jpeg", "png", "webp"):
                        stem_to_jpg.setdefault(stem, nm)
            # 2026-05-21: 각 파일에 local_path 만 넣음. URL 은 timeline GET / broadcast 직전에
            #   /api/catchlink/file/{msg_id}/{idx} 형태로 _주입_ (broadcast_new 가 처리).
            #   사용자 디스크 path 는 jsonl 에만 있고 응답엔 url 만 노출 (privacy).
            for idx_, fd in enumerate(file_details):
                try:
                    rel_parts = []
                    if sub_prefix:
                        rel_parts.append(sub_prefix)
                    rel_parts.append(fd["name"])
                    rel = "/".join(rel_parts)
                    try:
                        abs_path = str((session_dir / fd["name"]).resolve())
                    except Exception:
                        abs_path = str(session_dir / fd["name"])
                    tf = {
                        **fd,
                        "rel": rel,
                        "local_path": abs_path,
                        # url / thumb_url 은 broadcast/timeline 응답에서 inject. jsonl 엔 path 만.
                    }
                    nm = fd["name"]
                    is_video = (fd.get("mime") or "").startswith("video/") or nm.lower().endswith(
                        (".mp4", ".webm", ".mov", ".mkv", ".m4v")
                    )
                    # 영상은 인접 poster JPG (같은 stem) 가 있으면 그걸 활용
                    if is_video and "." in nm:
                        stem = nm.rsplit(".", 1)[0]
                        jpg_name = stem_to_jpg.get(stem)
                        if jpg_name:
                            jpg_rel_parts = []
                            if sub_prefix:
                                jpg_rel_parts.append(sub_prefix)
                            jpg_rel_parts.append(jpg_name)
                            tf["thumb_url"] = f"/api/mobile-chat/inbox-file/{'/'.join(jpg_rel_parts)}"
                    timeline_files.append(tf)
                except Exception:
                    logger.exception("mobile upload: per-file timeline_files build failed for %s", fd.get("name"))
                    continue
            if timeline_files:
                try:
                    cl_msg = await append_file_arrival(
                        origin="mobile",
                        files=timeline_files,
                        total_size=total_size,
                        session_id=session_id,
                        upload_session_id=upload_session_id,
                    )
                    catchlink_msg_id = cl_msg.get("id") if cl_msg else None
                    if cl_msg is not None:
                        try:
                            await broadcast_new(cl_msg)
                        except Exception:
                            logger.exception("catchlink broadcast_new failed (session=%s)", session_id)
                except Exception:
                    logger.exception("catchlink append_file_arrival failed (session=%s)", session_id)
        except Exception:
            logger.exception("catchlink timeline append failed (session=%s)", session_id)

    # 🔴 Phase D-final 안정화 (2026-06-01): 전송 중엔 hub 작업 _0_.
    #   이전: 배치마다 scan_source(폴더 전체 walk=O(n²)) + 썸네일 렌더 → 디스크 읽기/쓰기 경합
    #         → 1937장이 55초(원래 30~40초) + 중간 깜빡임 + 불안정(중단/누락/영상깨짐 위험).
    #   지금: 배치마다 _가벼운 ping_ 만(스캔·썸네일·렌더 0). 프론트가 ping 끊기면(=전송완료)
    #         그때 한 번에 rescan(DB 최신) + 사진 렌더. 썸네일은 전송 끝난 뒤 생성 → 경합 0.
    #   채팅(from_send=False)은 채팅뷰 summon 이 표시 담당(catchlink). 여기 ping 은 모바일히어로만.
    if from_send and saved_count > 0:
        try:
            _schedule_arrival_flush(request.app.state.app_state)
        except Exception:
            logger.debug("[hub] schedule arrival flush failed", exc_info=True)

    # Windows 네이티브 알림 (받기 토스트)
    try:
        state = request.app.state.app_state
        _notify_with_config(
            state.config,
            title="📱 모바일에서 파일 도착",
            body=f"{file_details[0]['name']}" if saved_count == 1 else f"파일 {saved_count}개 도착",
        )
    except Exception:
        pass

    # 전송내역 카드용 히스토리 기록
    await _save_transfer_session(Path(state.data_dir), {
        "session_id": session_id,
        "direction": "mobile_to_pc",
        "type": "file",
        "category": primary_cat,
        "name": file_details[0]["name"] if saved_count == 1 else f"내 기기 파일 {saved_count}개",
        "count": saved_count,
        "is_zip": False,
        "saved_path": str(session_dir),
        "url": "",
        "mime": file_details[0]["mime"] if saved_count == 1 else "",
        "ext": file_details[0]["ext"] if saved_count == 1 else "",
        "total_size": total_size,
        "status": "success",
        "created_at": datetime.now().isoformat(),
        "files": file_details,
    })

    # Phase 6-U77 (2026-05-26): catchlink_new replaceWith race 시에도 자기 row 의 file 카드
    #   _즉시_ 클릭 가능하도록 _catchlink url_ 을 응답에 포함. frontend `_finishUpload` 가
    #   _name → url_ 매핑으로 자기 row 카드들에 onclick 부여.
    response_files = _build_response_files(cl_msg) if 'cl_msg' in locals() and cl_msg else []
    return {
        "success": True,
        "count": saved_count,
        "total_size": total_size,
        "session_id": session_id,
        "category": primary_cat,
        "files": response_files if response_files else file_details,
        # 채팅 timeline 메시지 ID (보내기 메뉴 from_send=True 일 때는 None)
        "catchlink_msg_id": catchlink_msg_id,
    }


async def _send_paths_to_mobile(
    state,
    file_paths: list[str],
    target_device_id: str = "",
    remote_meta: dict | None = None,
) -> dict:
    """
    PC → 모바일 파일 전송 공용 유틸 (v2.x: 세션 영속화 통합).

    흐름:
      1) 파일을 transfer_base/모바일발신함/{session_id}/ 로 복사
      2) file_details (name, size, mime, category, url) 구성
      3) mobile_chat_mgr 로 file_send(단일) / file_send_multi(복수) 브로드캐스트
         — session_id, category, files 를 포함하므로 새로고침 후에도 복원 가능
      4) transfer_sessions.jsonl 기록 (direction="pc_to_mobile")
         — remote_meta 가 주어지면 remote_origin 메타를 함께 저장해서
           원격 다운로드 기록을 영구 보존한다.

    remote_meta 예시:
      {"remote_origin": True, "task_id": "...", "request_id": "...",
       "source_url": "..."}
    """
    from datetime import datetime as _dt_send
    import shutil as _shutil

    from backend.api import _get_catchbox, _cbx_publish_items_changed
    from backend.api_transfer import _save_transfer_session

    if not file_paths:
        logger.warning("[_send_paths_to_mobile] abort: empty file_paths list")
        return {"success": False, "error": "전송할 파일이 없습니다."}

    # 원본 파일 존재 검증 — V3 FIX: 실패 시 부모 디렉토리 스냅샷 로깅
    sources: list[Path] = []
    missing: list[str] = []
    for fp in file_paths:
        p = Path(fp)
        try:
            exists = p.exists()
        except OSError:
            exists = False
        if not exists:
            missing.append(str(p))
            continue
        if p.is_file():
            sources.append(p)
        elif p.is_dir():
            for f in sorted(p.iterdir()):
                if f.is_file():
                    sources.append(f)
    if missing:
        logger.warning(
            f"[_send_paths_to_mobile] {len(missing)} input paths not found: {missing[:3]}"
        )
    if not sources:
        # 진단: 부모 디렉토리 실제 내용을 로깅해서 파일 경합 여부 확인
        parents_seen: set[str] = set()
        for fp in file_paths:
            try:
                parent = Path(fp).parent
                key = str(parent)
                if key in parents_seen:
                    continue
                parents_seen.add(key)
                if parent.is_dir():
                    listing = [f.name for f in parent.iterdir() if f.is_file()][:20]
                    logger.warning(
                        f"[_send_paths_to_mobile] parent={parent} "
                        f"file_count_sample={len(listing)} files={listing}"
                    )
                else:
                    logger.warning(
                        f"[_send_paths_to_mobile] parent not a dir: {parent}"
                    )
            except Exception as _e:
                logger.warning(
                    f"[_send_paths_to_mobile] parent inspect error for {fp}: {_e}"
                )
        return {"success": False, "error": "파일을 찾을 수 없습니다."}

    # 세션 디렉토리 준비
    # v2.x FIX: get_transfer_base() (= ~/Downloads/CatchBox) 하위에 써야
    #          /api/mobile/download/{rel} 엔드포인트(safe_path(get_transfer_base(), rel))가
    #          실제 파일을 찾을 수 있다. 이전에는 BASE_DIR/transfer_base 로 복사해서
    #          엔드포인트가 404를 돌려주고, 모바일이 그 에러 본문(~30B)을 파일로 저장하는
    #          0.03KB 버그가 있었다.
    from backend.mobile_transfer import get_transfer_base as _get_tb
    transfer_base = _get_tb() / "모바일발신함"
    session_id = _dt_send.now().strftime("%Y%m%d_%H%M%S_") + uuid.uuid4().hex[:6]
    session_dir = transfer_base / session_id
    session_dir.mkdir(parents=True, exist_ok=True)

    # 복사 + 메타 수집
    file_details: list[dict] = []
    total_size = 0
    for src in sources:
        dest = session_dir / src.name
        try:
            _shutil.copy2(str(src), str(dest))
        except Exception as e:
            logger.warning(f"[_send_paths_to_mobile] copy failed {src}: {e}")
            continue
        fsize = dest.stat().st_size
        total_size += fsize
        mime = _guess_mime(dest.name)
        cat = _detect_category(dest.name, mime)
        rel = f"모바일발신함/{session_id}/{dest.name}"
        file_details.append({
            "name": dest.name,
            "size": fsize,
            "mime": mime,
            "category": cat,
            "url": f"/api/mobile/download/{rel}",
        })

    if not file_details:
        logger.warning(
            "[_send_paths_to_mobile] no file_details after copy — "
            f"sources={len(sources)}, session_dir={session_dir}"
        )
        return {"success": False, "error": "전송 가능한 파일이 없습니다."}

    # 대표 카테고리
    from collections import Counter as _Ctr3
    cat_counts = _Ctr3(fd["category"] for fd in file_details)
    primary_cat = cat_counts.most_common(1)[0][0] if cat_counts else "document"

    # WS 브로드캐스트 — 단일/복수 구분
    if len(file_details) == 1:
        fd0 = file_details[0]
        ws_payload = {
            "type": "file_send",
            "name": fd0["name"],
            "size": fd0["size"],
            "url": fd0["url"],
            "category": primary_cat,
            "session_id": session_id,
            "files": file_details,
            "target_device_id": target_device_id,
        }
    else:
        ws_payload = {
            "type": "file_send_multi",
            "count": len(file_details),
            "total_size": total_size,
            "category": primary_cat,
            "files": file_details,
            "session_id": session_id,
            "target_device_id": target_device_id,
        }

    # remote 메타는 WS 이벤트와 JSONL 모두에 붙여서 완료 카드 dedupe/복원을 지원
    if remote_meta:
        for k in ("remote_origin", "task_id", "request_id", "source_url"):
            if k in remote_meta:
                ws_payload[k] = remote_meta[k]

    await mobile_chat_mgr.broadcast(ws_payload)

    # Phase 1C v3 step 2 (2026-04-18): PC→폰 업로드도 timeline 에 1건 append.
    # remote_meta 가 있으면 "유튜브 원격 다운로드 → 폰 토스" 케이스 (기존 기능 보존) —
    # 이 경우에도 같은 log 엔트리로 남아 사용자가 시간순으로 확인 가능.
    try:
        from backend.api_catchlink import append_file_arrival, broadcast_new
        cl_msg = await append_file_arrival(
            origin="pc",
            files=file_details,   # 이미 {name,size,mime,category,url} 포함
            total_size=total_size,
            session_id=session_id,
        )
        # remote 다운로드 메타 보존 — 폰/PC timeline 렌더 시 출처 표시 가능
        if remote_meta:
            cl_msg.setdefault("content", {}).setdefault("remote_meta", {})
            for k in ("remote_origin", "task_id", "request_id", "source_url"):
                if k in remote_meta:
                    cl_msg["content"]["remote_meta"][k] = remote_meta[k]
        await broadcast_new(cl_msg)
    except Exception:
        logger.exception("catchlink timeline append failed (pc→mobile)")

    # JSONL 영속화
    session_record = {
        "session_id": session_id,
        "direction": "pc_to_mobile",
        "type": "file",
        "category": primary_cat,
        "name": file_details[0]["name"] if len(file_details) == 1 else f"파일 {len(file_details)}개",
        "count": len(file_details),
        "total_size": total_size,
        "saved_path": str(session_dir),
        "files": file_details,
    }
    if remote_meta:
        session_record["remote_origin"] = bool(remote_meta.get("remote_origin", True))
        for k in ("task_id", "request_id", "source_url"):
            if remote_meta.get(k):
                session_record[k] = remote_meta[k]

    try:
        await _save_transfer_session(Path(state.data_dir), session_record)
    except Exception:
        logger.exception("[_send_paths_to_mobile] save_transfer_session failed")

    # V3 CATCHBOX: 전송 성공 → 소스 경로와 최종 세션 디렉토리 양쪽 모두
    #              flatten cache prefix 무효화. 60초 TTL 을 기다리지 않고
    #              모바일이 즉시 새 파일을 볼 수 있게 한다.
    try:
        mgr = _get_catchbox(state)
        seen_hits: set[str] = set()
        for src_path in file_paths:
            for hit in mgr.invalidate_for_path(str(src_path)):
                seen_hits.add(hit)
        for hit in mgr.invalidate_for_path(str(session_dir)):
            seen_hits.add(hit)
        if seen_hits:
            logger.info(
                f"[_send_paths_to_mobile] catchbox flatten cache invalidated: {sorted(seen_hits)}"
            )
    except Exception:
        logger.exception("[_send_paths_to_mobile] catchbox invalidation failed")

    # Phase 3 3-D: 세션 디렉토리가 속한 source 를 해석해 `catchbox_items_changed` 브로드캐스트
    # 실패해도 전송 자체는 이미 완료 — 조용히 로깅만.
    try:
        mgr = _get_catchbox(state)
        match = mgr.resolve_source_for_path(str(session_dir))
        if match is not None:
            _src, _rel = match
            await _cbx_publish_items_changed(_src.id, "")
    except Exception:
        logger.exception("[_send_paths_to_mobile] catchbox items_changed publish failed")

    return {
        "success": True,
        "session_id": session_id,
        "count": len(file_details),
        "total_size": total_size,
        "files": file_details,
    }


@router.post("/mobile-chat/send-to-mobile")
async def send_to_mobile(request: Request, bg: BackgroundTasks):
    """
    PC → 모바일 파일 전송.
    PC에서 파일 경로 목록을 보내면 1개는 URL 직접, 여러개는 ZIP으로 묶어 모바일 WS에 알림.
    v2.x: 실제 로직은 _send_paths_to_mobile 공용 유틸로 위임.
    """
    from backend.api import _get_app_state

    state = _get_app_state(request)
    body = await request.json()
    file_paths = body.get("files", [])
    return await _send_paths_to_mobile(state, file_paths)


@router.get("/mobile-chat/temp-download/{filename}")
async def mobile_chat_temp_download(filename: str, request: Request):
    """모바일 채팅 전송용 임시 파일 다운로드."""
    import tempfile as _tempfile
    import urllib.parse as _up
    from fastapi.responses import FileResponse as _FR

    from backend.api import _get_app_state

    # 임시 전송 디렉토리에서 찾기
    tmp_dir = Path(_tempfile.gettempdir()) / "catchbox_send"
    # 🔒 2026-06-13 보안: 경로 탐색 차단. filename 에 ..\ 등이 와도 tmp_dir 밖 임의 파일을
    #   읽지 못하게 resolve 후 relative_to 로 봉쇄(컨테인먼트). (Windows 백슬래시 우회 포함.)
    try:
        fpath = (tmp_dir / filename).resolve()
        fpath.relative_to(tmp_dir.resolve())
    except (OSError, ValueError):
        return Response(content="잘못된 경로입니다.", status_code=400)
    if fpath.is_file():
        encoded = _up.quote(Path(filename).name)
        return _FR(
            path=str(fpath),
            media_type="application/octet-stream",
            headers={"Content-Disposition": f"attachment; filename*=UTF-8''{encoded}"},
        )

    # state._temp_zips에서 찾기
    state = _get_app_state(request)
    zip_id = filename.replace(".zip", "")
    if hasattr(state, "_temp_zips") and zip_id in state._temp_zips:
        zpath = state._temp_zips[zip_id]
        if Path(zpath).is_file():
            return _FR(
                path=zpath,
                media_type="application/zip",
                filename="CatchBox.zip",
            )

    return Response(content="파일을 찾을 수 없습니다.", status_code=404)


@router.get("/mobile-chat/inbox-file/{rel:path}")
async def serve_inbox_file(rel: str, request: Request):
    """mobile_inbox 하위 파일을 inline으로 서빙 (이미지 썸네일 등).
    2026-05-21: 저장 경로 단순화 (모바일 수신함 제거, 사용자 결정 ② A) — base = get_transfer_base() 직접."""
    from backend.mobile_transfer import get_transfer_base as _gtb_serve
    inbox_base = _gtb_serve()
    # 보안: inbox_base 밖 접근 차단.
    #   🔒 2026-06-13: startswith(구분자 경계 없음 → 형제폴더 prefix 우회) → relative_to 로 교체.
    try:
        target = (inbox_base / rel).resolve()
        target.relative_to(inbox_base.resolve())
    except (OSError, ValueError):
        return Response(content="잘못된 경로입니다.", status_code=400)
    if not target.is_file():
        return Response(content="파일을 찾을 수 없습니다.", status_code=404)

    import mimetypes as _mt
    mime, _ = _mt.guess_type(str(target))
    mime = mime or "application/octet-stream"

    def _iter():
        with open(target, "rb") as f:
            while True:
                chunk = f.read(65536)
                if not chunk:
                    break
                yield chunk

    return StreamingResponse(_iter(), media_type=mime)
