"""
CatchBox - System & Window Module

시스템 관리, 설정, 파일/폴더 다이얼로그, 창 제어 엔드포인트.

분리 경위: 2026-04-17 리팩토링 2단계 (backend/api.py 6,600줄 → 모듈 분리) 3번째 추출.

엔드포인트 (남은 것):
  - POST /floating-input            : 트레이 플로팅 입력 전달
  - POST /chat-history, GET /chat-history : 채팅 HTML 영속화
  - GET  /config, POST /config      : 앱 설정 CRUD
  - GET  /system-health             : 시스템 상태 (CPU/Mem + OG 의존성)
  - POST /export-logs               : 로그 zip 내보내기
  - POST /open-folder, /open-file   : 폴더/파일 위치 열기
  - POST /save-file-as              : 파일 다른 이름으로 저장
  - POST /open-url                  : 외부 브라우저 URL 열기
  - POST /open-transcript-folder    : 자막 폴더 열기
  - POST /set-autostart             : Windows 시작 프로그램 레지스트리
  - POST /stop-flash                : 태스크바 플래시 중지
  - POST /save-window-state         : 창 위치/크기 저장
  - GET  /system/detect-public-ip   : 공인 IP 자동 채우기
  - POST /toggle-ontop              : 항상 위 토글

순환 참조 회피: backend.api 의 `manager`, `mobile_chat_mgr`, DI 헬퍼(`_get_*`)
는 함수 호출 시점에 지연 import 로 해결.
"""

import asyncio
import logging
import os
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Request
from pydantic import BaseModel

from backend.native_notify import stop_flash_taskbar

logger = logging.getLogger("catchbox.api.system")

router = APIRouter()


# ---------------------------------------------------------------------------
# Pydantic request models
# ---------------------------------------------------------------------------

class FloatingInputEvent(BaseModel):
    text: str


class ChatHistoryReq(BaseModel):
    html: str


class ConfigUpdateRequest(BaseModel):
    data: dict


class OpenFolderRequest(BaseModel):
    path: str = ""
    subfolder: str = ""  # Phase 6-U3: subfolder 만 받으면 base Downloads/CatchBox 와 결합


class OpenFileRequest(BaseModel):
    """임의 로컬 파일을 OS 기본 연결 프로그램으로 여는 요청."""
    path: str


class OpenUrlRequest(BaseModel):
    url: str


class AutostartRequest(BaseModel):
    enabled: bool


class WindowStateRequest(BaseModel):
    x: int
    y: int
    width: int
    height: int


# ---------------------------------------------------------------------------
# Floating tray input
# ---------------------------------------------------------------------------

@router.post("/floating-input")
async def floating_input(req: FloatingInputEvent):
    """트레이 플로팅 입력창 전달 — 유지."""
    from backend.api import manager

    text = req.text.strip()
    if not text:
        return {"success": False}
    await manager.broadcast({"type": "floating_input", "text": text})
    logger.info(f"Floating input forwarded: {text[:80]}")
    return {"success": True}


# ---------------------------------------------------------------------------
# Chat history (v1.9.5: physical file storage)
# ---------------------------------------------------------------------------

@router.post("/chat-history")
async def save_chat_history(req: ChatHistoryReq, request: Request):
    """Persist chat HTML to a physical file so it survives pywebview localStorage resets."""
    from backend.api import _get_app_state

    state = _get_app_state(request)
    file_path = state.data_dir / "chat_history.html"
    file_path.write_text(req.html, encoding="utf-8")
    return {"success": True}


@router.get("/chat-history")
async def get_chat_history(request: Request):
    """Load previously persisted chat HTML from the physical file."""
    from backend.api import _get_app_state

    state = _get_app_state(request)
    file_path = state.data_dir / "chat_history.html"
    if file_path.exists():
        return {"success": True, "html": file_path.read_text(encoding="utf-8")}
    return {"success": True, "html": ""}


# ---------------------------------------------------------------------------
# Config
# ---------------------------------------------------------------------------

@router.get("/config")
async def get_config(request: Request):
    from backend.api import _get_app_state

    state = _get_app_state(request)
    return {"success": True, "config": state.config.get_all()}


@router.post("/config")
async def update_config(req: ConfigUpdateRequest, request: Request):
    """
    v4.11.12 (2026-04-25): 설정 페이지에서 토글한 값이 **다른 클라이언트 + 트레이 메뉴**
      로 즉시 전파되도록 정리.
      - notifications_enabled / autostart_enabled 변경 시 config_update WS 브로드캐스트
      - notifications_enabled 변경 시 트레이 인스턴스 _notifications_enabled + 메뉴 갱신
    (다른 키는 기존대로 DB 저장만.)
    """
    from backend.api import _get_app_state, manager

    state = _get_app_state(request)
    state.config.update(req.data)

    try:
        changed_keys = list(req.data.keys()) if isinstance(req.data, dict) else []
    except Exception:
        changed_keys = []

    # 동기화 대상 키: 트레이 메뉴와 공유되는 2개 (notifications + autostart)
    for key in ("notifications_enabled", "autostart_enabled"):
        if key in changed_keys:
            val = state.config.get(key)

            # (a) WS 브로드캐스트 — 다른 창/탭/모바일 실시간 동기화
            try:
                await manager.broadcast({"type": "config_update", "key": key, "value": val})
            except Exception:
                pass

            # (b) 트레이 메뉴 체크박스 라이브 갱신
            # 🔴 2026-06-11 ROOT FIX: 옛 코드는 `import main`._tray_manager 였는데, frozen/dev
            #   모두 entry script 는 __main__ 으로 돌아 _tray_manager 가 __main__ 에만 있고
            #   `import main` 은 _별도 모듈_(=None)이라 tm=None → update_menu() 영영 미호출
            #   → 본체→트레이 동기화가 _절대_ 안 됐음(5회+ 재발 원인). app_state._tray_manager
            #   (main.py:3442 에서 설정)를 직접 쓴다. (게터는 라이브 config 읽으므로 refresh 만 하면 됨.)
            try:
                tm = getattr(state, "_tray_manager", None)
                if tm is not None:
                    tm._refresh_menu()
            except Exception as _tm_err:
                logger.debug(f"tray sync skipped: {_tm_err}")

    return {"success": True, "config": state.config.get_all()}


# ---------------------------------------------------------------------------
# System health
# ---------------------------------------------------------------------------


@router.get("/system-health")
async def system_health(request: Request):
    import time as _time
    from backend.api import _get_app_state, manager
    from backend.api_preview import _og_deps

    state = _get_app_state(request)
    result = {
        "websocket_clients": len(manager.active_connections),
        "uptime_seconds":    round(_time.time() - state.start_time, 1),
        "safe_mode":         state.safe_mode,
    }
    try:
        import psutil
        proc = psutil.Process()
        result["cpu_percent"] = proc.cpu_percent(interval=0.5)
        result["memory_mb"]   = round(proc.memory_info().rss / (1024 * 1024), 1)
    except ImportError:
        result["cpu_percent"] = None
        result["memory_mb"]   = None
    # OG preview dependency status
    result["og_preview_deps"] = _og_deps
    result["og_shopping_ready"] = _og_deps["curl_cffi"]
    return {"success": True, **result}


@router.post("/export-logs")
async def export_logs(request: Request):
    from main import export_logs_zip
    try:
        zip_path = export_logs_zip()
        return {"success": True, "path": str(zip_path)}
    except Exception as e:
        logger.exception("Log export failed")
        return {"success": False, "error": str(e)}


# ---------------------------------------------------------------------------
# Folder / file open (Windows Explorer)
# ---------------------------------------------------------------------------

def _find_explorer_window_for_path(target_path: str) -> int:
    """Phase 6-U7 (2026-05-25): 이미 열린 탐색기 창 중에 target_path 보는 창 찾기.
    HWND 반환 또는 0. win32com 우선, 실패 시 0 (fallback = 새 창).
    """
    try:
        import pythoncom
        import win32com.client
        import urllib.parse
        # COM apartment 초기화 (다른 스레드에서 호출될 수 있음)
        try:
            pythoncom.CoInitialize()
        except Exception:
            pass
        try:
            shell = win32com.client.Dispatch("Shell.Application")
            target_norm = os.path.normpath(target_path).rstrip("\\").lower()
            for window in shell.Windows():
                try:
                    location = getattr(window, "LocationURL", "") or ""
                    if not location.startswith("file:///"):
                        continue
                    win_path_url = location[len("file:///"):]
                    # URL decode + slash 정규화
                    win_path = urllib.parse.unquote(win_path_url).replace("/", "\\")
                    win_path_norm = os.path.normpath(win_path).rstrip("\\").lower()
                    if win_path_norm == target_norm:
                        return int(getattr(window, "HWND", 0) or 0)
                except Exception:
                    continue
        finally:
            try: pythoncom.CoUninitialize()
            except Exception: pass
    except Exception as e:
        logger.debug(f"_find_explorer_window_for_path failed: {e}")
    return 0


def _bring_window_to_front(hwnd: int) -> bool:
    """기존 창 활성화 (SetForegroundWindow + 복원). native_notify 패턴 참조."""
    if not hwnd:
        return False
    try:
        import ctypes
        user32 = ctypes.windll.user32
        kernel32 = ctypes.windll.kernel32
        # 최소화 상태면 복원
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, 9)  # SW_RESTORE
        else:
            user32.ShowWindow(hwnd, 5)  # SW_SHOW
        # AttachThreadInput 트릭으로 포그라운드 권한 우회
        try:
            fg_hwnd = user32.GetForegroundWindow()
            fg_tid = user32.GetWindowThreadProcessId(fg_hwnd, 0) if fg_hwnd else 0
            cur_tid = kernel32.GetCurrentThreadId()
            if fg_tid and fg_tid != cur_tid:
                user32.AttachThreadInput(cur_tid, fg_tid, True)
            user32.BringWindowToTop(hwnd)
            user32.SetForegroundWindow(hwnd)
            if fg_tid and fg_tid != cur_tid:
                user32.AttachThreadInput(cur_tid, fg_tid, False)
        except Exception:
            try: user32.SetForegroundWindow(hwnd)
            except Exception: pass
        return True
    except Exception as e:
        logger.debug(f"_bring_window_to_front failed: {e}")
        return False


# Phase 6-U15 _ROLLBACK_ (2026-05-25): 탐색기 보기 모드 강제 변경 폐기.
#   사유: Windows 탐색기는 _폴더별 사용자 설정_ 을 기억한다 — 우리가 매번 콘텐츠 보기로
#         덮어쓰면 사용자가 본인이 설정해둔 리스트/세부정보 보기를 캐치박스가 침범.
#         캐치박스 단독 사용 시 _마지막 보기 모드_ 가 Windows 측에서 그대로 복원됨을
#         사용자 실측 확인 → 우리가 강제할 필요 없음. 한 번만 사용자가 원하는 보기 모드로
#         바꾸면 그 폴더는 영구히 그 보기로 열림.
#   (helper 함수 `_set_explorer_view_content` / `_schedule_view_content` 제거)


@router.post("/open-folder")
async def open_folder(req: OpenFolderRequest, request: Request):
    import subprocess
    from backend.api import _get_app_state

    # Phase 6-U3 (2026-05-25): subfolder 만 받았으면 base Downloads/CatchBox 와 결합
    file_path = req.path
    if not file_path and req.subfolder is not None:
        try:
            from backend.mobile_transfer import get_transfer_base
            base = get_transfer_base()
            target = base / req.subfolder if req.subfolder else base
            file_path = str(target)
        except Exception:
            pass

    # Phase 6-U7 (2026-05-25): 이미 열린 탐색기 창에서 target 폴더 보고 있으면
    #   _그 창 활성화_ (중복 창 등장 방지). file path → directory case 만 처리.
    try:
        if file_path and os.path.isdir(file_path):
            existing = _find_explorer_window_for_path(file_path)
            if existing:
                _bring_window_to_front(existing)
                return {"success": True, "activated": True}
    except Exception:
        pass

    try:
        if os.path.isfile(file_path):
            subprocess.Popen(
                ["explorer", "/select,", os.path.normpath(file_path)],
                creationflags=0x08000000,
            )
        elif os.path.isdir(file_path):
            subprocess.Popen(
                ["explorer", os.path.normpath(file_path)],
                creationflags=0x08000000,
            )
        else:
            # v1.0: 파일이 없어도 부모 폴더 or 기본 다운로드 폴더를 열기
            parent = os.path.dirname(file_path)
            if os.path.isdir(parent):
                subprocess.Popen(
                    ["explorer", os.path.normpath(parent)],
                    creationflags=0x08000000,
                )
            else:
                # 최후 수단: 기본 다운로드 폴더
                state = _get_app_state(request)
                fallback = str(state.default_video_dir())
                if os.path.isdir(fallback):
                    subprocess.Popen(
                        ["explorer", os.path.normpath(fallback)],
                        creationflags=0x08000000,
                    )
                else:
                    return {"success": False, "error": "경로를 찾을 수 없습니다."}
        return {"success": True}
    except Exception as e:
        return {"success": False, "error": str(e)}


@router.post("/open-file")
async def open_file(req: OpenFileRequest):
    """임의 로컬 파일을 OS 기본 연결 프로그램으로 연다.

    - CatchTube 완료 카드의 [▶재생] 버튼이 호출.
    - `/open-folder` 는 탐색기에서 파일 위치만 열지만, 이쪽은 실제로 파일을 실행한다.
    - `/v4/box/open-file`, `/v4/phone/open-file` 은 source_id 기반 검증이 있어
      CatchBox/CatchPhone 경로에만 쓸 수 있으므로, 다운로드 결과물처럼 임의 경로를
      여는 용도로는 이 엔드포인트를 사용한다.
    """
    import subprocess
    import sys

    file_path = (req.path or "").strip()
    try:
        if not file_path or not os.path.isfile(file_path):
            return {"success": False, "error": "파일을 찾을 수 없습니다."}

        if sys.platform.startswith("win"):
            os.startfile(os.path.normpath(file_path))  # type: ignore[attr-defined]
        elif sys.platform == "darwin":
            subprocess.Popen(["open", file_path])
        else:
            subprocess.Popen(["xdg-open", file_path])
        return {"success": True}
    except Exception as e:
        logger.exception("open_file failed: %s", e)
        return {"success": False, "error": str(e)}


@router.post("/save-file-as")
async def save_file_as(request: Request):
    """이미지/파일을 '다른 이름으로 저장' (탐색기 대화상자)."""
    from backend.api import _get_app_state

    try:
        body = await request.json()
        url = body.get("url", "")
    except Exception:
        return {"success": False}

    # /api/mobile-chat/inbox-file/{rel} → 실제 파일 경로 확인
    _ = _get_app_state(request)  # state 보관 (추후 확장 대비)
    prefix = "/api/mobile-chat/inbox-file/"
    if url.startswith(prefix):
        rel = url[len(prefix):]
        from urllib.parse import unquote
        rel = unquote(rel)
        from backend.mobile_transfer import get_transfer_base as _gtb_cast
        inbox_base = _gtb_cast() / "모바일 수신함"
        src = (inbox_base / rel).resolve()
        if not src.is_file() or not str(src).startswith(str(inbox_base.resolve())):
            return {"success": False, "error": "파일을 찾을 수 없습니다."}
    else:
        return {"success": False, "error": "지원하지 않는 경로입니다."}

    # 다운로드 폴더에 복사 (파일 이름 유지)
    import subprocess
    try:
        # Windows 탐색기에서 파일 위치 표시 → 사용자가 직접 복사/이동
        subprocess.Popen(
            ["explorer", "/select,", str(src)],
            creationflags=0x08000000,
        )
        return {"success": True}
    except Exception as e:
        return {"success": False, "error": str(e)}


@router.post("/open-url")
async def open_url(req: OpenUrlRequest):
    """v5.2: 외부 브라우저에서 URL 열기 (썸네일 클릭 시)."""
    import webbrowser
    try:
        webbrowser.open(req.url)
        return {"success": True}
    except Exception as e:
        return {"success": False, "error": str(e)}


@router.post("/open-transcript-folder")
async def open_transcript_folder(request: Request):
    """Open the default CatchBox 자막 directory in Windows Explorer."""
    import subprocess
    from backend.api import _get_app_state

    state = _get_app_state(request)
    folder = state.default_transcript_dir()   # ~/Downloads/CatchBox/자막
    try:
        subprocess.Popen(
            ["explorer", os.path.normpath(str(folder))],
            creationflags=0x08000000,
        )
        return {"success": True, "path": str(folder)}
    except Exception as e:
        return {"success": False, "error": str(e)}


# ---------------------------------------------------------------------------
# Autostart registry toggle (v1.0)
# ---------------------------------------------------------------------------

@router.post("/set-autostart")
async def set_autostart_api(req: AutostartRequest, request: Request):
    """
    Update the Windows startup registry entry.

    v4.11.12 (2026-04-25): config.autostart_enabled + 트레이 메뉴 체크 상태도 동시 반영.
      프런트엔드(Settings.toggleAutostart) 는 이후 /api/config 로 autostart_enabled 도
      보내지만, 그 사이 레이스/에러를 방지해 여기서도 일괄 처리.
    """
    try:
        from backend.tray import set_autostart, is_autostart_enabled
        from backend.api import _get_app_state, manager
        set_autostart(req.enabled)
        actual = bool(is_autostart_enabled())

        # config + 트레이 + WS 동기화
        state = _get_app_state(request)          # 🔴 try 밖 — 트레이 동기화에서 항상 정의
        try:
            state.config.set("autostart_enabled", bool(req.enabled))
        except Exception:
            pass
        try:
            # 🔴 2026-06-11 ROOT FIX: import main._tray_manager 는 frozen/dev 모두 None
            #   (entry=__main__). app_state._tray_manager 사용 → 본체→트레이 갱신 작동.
            tm = getattr(state, "_tray_manager", None)
            if tm is not None:
                tm._refresh_menu()
        except Exception as _tm_err:
            logger.debug(f"tray sync skipped: {_tm_err}")
        try:
            await manager.broadcast({
                "type": "config_update",
                "key": "autostart_enabled",
                "value": bool(req.enabled),
            })
        except Exception:
            pass

        return {"success": True, "enabled": req.enabled, "registry_actual": actual}
    except Exception as e:
        return {"success": False, "error": str(e)}


# ---------------------------------------------------------------------------
# Window control: stop-flash, save window state, toggle always-on-top
# ---------------------------------------------------------------------------

@router.post("/stop-flash")
async def stop_flash():
    """Frontend reports focus gained — stop taskbar flashing."""
    stop_flash_taskbar()
    return {"success": True}


@router.post("/save-window-state")
async def save_window_state(req: WindowStateRequest, request: Request):
    """Persist the window's x, y, width, height to config.json."""
    from backend.api import _get_app_state

    state = _get_app_state(request)
    state.config.set("window_state", {
        "x":      req.x,
        "y":      req.y,
        "width":  req.width,
        "height": req.height,
    })
    return {"success": True}


@router.get("/system/detect-public-ip")
async def detect_public_ip(request: Request):
    """v4.11.4 (2026-04-23): 수동 외부 주소 입력 원클릭 자동 채우기.

    우선순위:
      1) UPnP 로 이미 확보된 direct_external_base_url 의 host (신뢰도 높음)
      2) api.ipify.org 공개 API 로 공인 IP 조회 (fallback)
    port 는 현재 FastAPI bind 포트 반환.
    응답에 local_ip 도 포함 — 포트포워딩 가이드 규칙 렌더링용.
    """
    from backend.api import _get_app_state
    state = _get_app_state(request)
    port = int(getattr(state, "port", 0) or 0)
    local_ip = str(getattr(state, "lan_ip", "") or "")

    # 1순위: UPnP 로 확보된 external
    ext_url = getattr(state, "direct_external_base_url", "") or ""
    if ext_url:
        try:
            from urllib.parse import urlparse
            host = (urlparse(ext_url).hostname or "").strip()
            if host:
                return {"ok": True, "ip": host, "port": port, "source": "upnp", "local_ip": local_ip}
        except Exception:
            pass

    # 2순위: 외부 API 로 공인 IP 조회
    try:
        import httpx
        async with httpx.AsyncClient(timeout=3.0) as client:
            r = await client.get("https://api.ipify.org?format=json")
            r.raise_for_status()
            data = r.json()
            ip = (data.get("ip") or "").strip()
            if ip:
                return {"ok": True, "ip": ip, "port": port, "source": "ipify", "local_ip": local_ip}
    except Exception as e:
        logger.debug(f"detect-public-ip ipify failed: {e}")

    return {"ok": False, "ip": "", "port": port, "source": "none", "local_ip": local_ip}


@router.post("/toggle-ontop")
async def toggle_ontop(request: Request):
    """Toggle pywebview window on_top property."""
    from backend.api import _get_app_state

    state = _get_app_state(request)
    window = state.webview_window
    if not window:
        return {"success": False, "error": "Window not available"}
    try:
        current = getattr(window, "on_top", False)
        window.on_top = not current
        return {"success": True, "on_top": not current}
    except Exception as e:
        logger.exception("toggle-ontop error")
        return {"success": False, "error": str(e)}


def _read_clipboard_hdrop_paths() -> list[str]:
    """Windows 클립보드의 CF_HDROP 에서 _경로 문자열만_ 추출. 재시도 루프 포함.

    WebView2 가 paste 처리 직후 OS 클립보드 lock 을 잠시 잡고 있어서 즉시
    OpenClipboard 시도하면 ERROR_ACCESS_DENIED 가 흔하게 발생. 50ms × 8회
    progressive backoff 재시도. 파일 사본 / bytes 절대 안 만짐 — 순수 path 문자열만.
    """
    import time
    import win32clipboard
    import pywintypes

    last_exc = None
    for attempt in range(8):
        opened = False
        try:
            win32clipboard.OpenClipboard(None)
            opened = True
            if not win32clipboard.IsClipboardFormatAvailable(win32clipboard.CF_HDROP):
                return []
            data = win32clipboard.GetClipboardData(win32clipboard.CF_HDROP)
            return [str(p).strip() for p in (data or []) if str(p).strip()]
        except pywintypes.error as e:
            last_exc = e
            time.sleep(0.05 * (attempt + 1))  # 50ms, 100ms, 150ms, ...
        finally:
            if opened:
                try:
                    win32clipboard.CloseClipboard()
                except Exception:
                    pass
    raise RuntimeError(f"CF_HDROP clipboard read failed after retries: {last_exc!r}")


# 2026-05-21 Phase 4.1 (외부 검수 통합):
#   - async def → def: FastAPI 가 sync def 를 _스레드풀_ 에서 실행 → 이벤트 루프
#     블록 X + win32 API STA/COM 충돌 자연스럽게 회피 (Gemini 권고).
#   - 재시도 루프: WebView2 가 paste 직후 클립보드 lock 잡고 있어서 즉시 호출 시
#     Access Denied. 50ms × 8회 (Gemini + Codex 합의).
#   - 시작/성공/실패 로깅: backend 로그로 즉시 진단 (Codex 권고).
@router.post("/system/clipboard-paths")
def get_clipboard_paths():
    """🎯 OS 클립보드의 CF_HDROP 포맷에서 _파일 경로 리스트_ 만 추출 (Phase 4.1).

    Ctrl+V 진입점. drag-drop / 파일선택과 동일한 path-based 파이프라인 재사용:
      - 사용자 파일 사본 _안 만듦_
      - 메모리에 bytes _안 올림_ (path 문자열만)
      - 우리 디스크 쓰기 0

    Windows-only (pywin32 / win32clipboard). 다른 OS 에선 success=False.
    """
    try:
        import win32clipboard  # noqa: F401
    except ImportError:
        return {"success": False, "error": "win32clipboard unavailable (Windows only)", "paths": []}

    logger.info("[clipboard] clipboard-paths requested")
    try:
        paths = _read_clipboard_hdrop_paths()
        logger.info("[clipboard] CF_HDROP read ok: %d path(s)", len(paths))
        return {"success": True, "paths": paths}
    except Exception as e:
        logger.exception("[clipboard] CF_HDROP read failed")
        return {"success": False, "error": str(e), "paths": []}


# ---------------------------------------------------------------------------
# Phase 5-R12 (2026-05-23) — 외부 공유 마스터 스위치 (ON/OFF)
# ---------------------------------------------------------------------------
# default: OFF — 사용자가 명시적으로 켤 때만 외부 공유 활성화.
#   OFF 시: 드래그/우클릭 → 즉시 폰으로 전송 (액션 시트 안 띄움).
#   ON 시:  드래그/우클릭 → 카드 [폰/공유] 선택지.
# 토글:
#   ON  → UPnP 시도 후 결과 반환 (실패 시 enabled=False + reason)
#   OFF → 모든 V5 링크 삭제 + CF KV 비우기 + config 저장
# 클라이언트 (액션 시트 JS) 가 status endpoint 로 현재 상태 조회.
# ---------------------------------------------------------------------------

_EXTERNAL_SHARE_CONFIG_KEY = "external_share_enabled"
# Phase 6-U39 (2026-05-26): U36 의 user_intent 분리 폐기 — enabled 자체가 user_intent.
#   부팅 시 enabled 변경 안 함 → 5초 buffer 차단 부작용 0.
_EXTERNAL_SHARE_USER_INTENT_KEY = "external_share_user_intent"  # legacy, no-op 호환


@router.get("/system/external-share/status")
async def external_share_status_api(request: Request):
    """현재 외부 공유 ON/OFF 상태 + 외부 접속 가능 여부.

    마이그레이션: config 에 키가 _없으면_ (첫 호출) — 기존 V5 링크가 있으면 True 로,
    없으면 False 로 _자동 결정_ + 저장. 옛 사용자가 갑자기 OFF 로 보이지 않게.
    """
    from backend.api import _get_app_state
    state = _get_app_state(request)
    raw = state.config.get(_EXTERNAL_SHARE_CONFIG_KEY)
    if raw is None:
        # 첫 호출 — 마이그레이션
        try:
            store = getattr(state, "_share_v5", None)
            has_links = store is not None and len(store.list_links()) > 0
        except Exception:
            has_links = False
        state.config.set(_EXTERNAL_SHARE_CONFIG_KEY, has_links)
        enabled = has_links
        logger.info(f"[external-share] migrated initial enabled={has_links}")
    else:
        enabled = bool(raw)
    # 외부 접속 환경 (UPnP/IPv6/터널) 가능 여부
    try:
        from backend.api_share import _external_share_status
        ext = _external_share_status(state)
        ready = bool(ext.get("ready"))
        reason = ext.get("reason", "")
        message = ext.get("message", "")
    except Exception:
        ready = False
        reason = "internal_error"
        message = ""
    # 발급된 link 개수 (사용자 표시용)
    link_count = 0
    try:
        store = getattr(state, "_share_v5", None)
        if store is not None:
            link_count = len(store.list_links())
    except Exception:
        pass
    return {
        "ok": True,
        "enabled": enabled,
        "external_ready": ready,
        "reason": reason,
        "message": message,
        "link_count": link_count,
        "local_ip": getattr(state, "lan_ip", "") or "",
        "local_port": int(getattr(state, "port", 0) or 0),
    }


async def external_master_enable(state, *, revert_if_not_ready: bool) -> dict:
    """외부공유 마스터 ON (재사용 헬퍼 — 수동 토글 + 공개 박스 자동유도 공유).

    🔴 5-A: config 를 start_all _전_ 에 True 로 (refresh 워커가 마스터 OFF 보고
            self-stop 하는 것 방지). 그 순간 UPnP/IPv6 탐지 + 경로계산 + 워커 시작.
    revert_if_not_ready=True  → 도달 불가 시 config 를 다시 False 로 (수동 토글: 안 켜짐).
    revert_if_not_ready=False → 도달 못해도 ON 유지 (공개 박스 존재=intent, UI 가 3갈래 안내).
    반환: {"ready", "reason", "message"}.
    """
    state.config.set(_EXTERNAL_SHARE_CONFIG_KEY, True)
    try:
        from backend.direct_share import start_all as _ds_start_all
        _port = getattr(state, "port", 0) or 8000
        await asyncio.to_thread(_ds_start_all, _port)   # 블로킹 SSDP 탐지를 스레드로
    except Exception as e:
        logger.warning("[external-share] enable probe failed: %s", e)

    try:
        from backend.api_share import _external_share_status
        ext = _external_share_status(state)
    except Exception as e:
        ext = {"ready": False, "reason": "status_check_failed", "message": str(e)}
    ready = bool(ext.get("ready"))

    if not ready and revert_if_not_ready:
        state.config.set(_EXTERNAL_SHARE_CONFIG_KEY, False)   # 도달 불가 → OFF 복귀 (워커 self-stop)
        return {"ready": False, "reason": ext.get("reason", ""), "message": ext.get("message", "")}

    # config 유지 (ready 또는 박스 intent) → 사용자 의도 명시
    state.config.set(_EXTERNAL_SHARE_USER_INTENT_KEY, True)
    if ready:
        logger.info("[external-share] enabled=True")
    else:
        logger.info("[external-share] enabled=True (intent) — 외부 도달 아직 안 됨 (수동 공유기 안내)")
    # 마스터 ON 시 firewall 룰 확인 (백그라운드, 로그만).
    try:
        import threading as _th
        from main import _check_firewall_rule
        _th.Thread(target=_check_firewall_rule, daemon=True, name="firewall-check-on-toggle").start()
    except Exception:
        pass
    return {"ready": ready, "reason": ext.get("reason", ""), "message": ext.get("message", "")}


async def external_master_disable(state) -> None:
    """외부공유 마스터 OFF (재사용 헬퍼). _우리가 만진 것만_ 되돌림 — 사용자 시스템 불변.
    KV user_token 매핑 unregister + UPnP unmap + manual override clear + config False.
    🔴 공유 link/박스 삭제 안 함 (의도 = 외부만 끔, 링크 보존). middleware 가 외부 IP 차단.
    """
    try:
        from backend.cloudflare_kv import unregister_user_token
        await unregister_user_token(state)
    except ImportError:
        pass
    except Exception as e:
        logger.debug(f"[external-share] CF KV unregister skipped: {e}")
    try:
        from backend.direct_share import unmap_now
        unmap_now(state)
    except ImportError:
        pass
    except Exception as e:
        logger.debug(f"[external-share] UPnP unmap skipped: {e}")
    try:
        prev_override = (state.config.get("direct_external_override", "") or "").strip()
        if prev_override:
            state.config.set("direct_external_override", "")
            logger.info(f"[external-share] manual_override cleared on OFF: was={prev_override}")
            try:
                from backend.direct_share import recompute_direct_external_route
                recompute_direct_external_route()
            except Exception:
                pass
    except Exception as e:
        logger.debug(f"[external-share] override clear skipped: {e}")
    state.config.set(_EXTERNAL_SHARE_CONFIG_KEY, False)
    state.config.set(_EXTERNAL_SHARE_USER_INTENT_KEY, False)
    logger.info("[external-share] enabled=False (links preserved, middleware will block external)")


@router.post("/system/external-share/toggle")
async def external_share_toggle_api(request: Request):
    """외부 공유 ON/OFF 토글. body: { enabled: bool }

    ON 호출 시:
        - UPnP/IPv6 시도 → 성공 시 config 저장 + enabled=True 반환
        - 실패 시 config 변경 X, enabled=False + reason 반환 (UI 가 안내 표시)
    OFF 호출 시:
        - 모든 V5 링크 삭제 + CF KV 비우기 + UPnP unmap (best-effort)
        - config 저장 + enabled=False 반환
    """
    from backend.api import _get_app_state
    state = _get_app_state(request)
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        return {"ok": False, "error": "invalid_body"}
    want_enabled = bool(body.get("enabled", False))

    if want_enabled:
        # 5-A/5-B: 켜는 순간 탐지 (수동 토글 = 도달 불가 시 안 켜짐 → revert).
        r = await external_master_enable(state, revert_if_not_ready=True)
        if not r["ready"]:
            return {
                "ok": True,
                "enabled": False,
                "external_ready": False,
                "reason": r["reason"],
                "message": r["message"] or "외부 공유가 아직 활성화되지 않았습니다.",
            }
        # WS broadcast
        try:
            from backend.api import manager
            await manager.broadcast({"type": "external_share_toggle", "enabled": True})
        except Exception:
            pass
        return {"ok": True, "enabled": True, "external_ready": True}

    # OFF — _우리가 만진 것만_ 되돌림 (헬퍼). 공유 link/박스 보존, middleware 가 외부 차단.
    await external_master_disable(state)

    # WS broadcast
    try:
        from backend.api import manager
        await manager.broadcast({
            "type": "external_share_toggle",
            "enabled": False,
        })
    except Exception:
        pass

    return {
        "ok": True,
        "enabled": False,
    }


# ---------------------------------------------------------------------------
# Phase 5-R14f (2026-05-23) — 수동 포트포워딩 명시 적용 (사용자 액션)
# ---------------------------------------------------------------------------

@router.post("/system/external-share/manual-apply")
async def external_share_manual_apply_api(request: Request):
    """사용자가 _수동 포트포워딩 완료_ 를 명시적으로 선언 → ipify 로 공인 IP 받아 override 저장.

    옛 메인의 V4.Settings.saveExternal() 와 동일 패턴.
    카드 ②의 [수동 모드 적용] 버튼이 호출.

    Flow:
      1) ipify 로 공인 IP 조회 (실패 시 에러 응답)
      2) direct_external_override 에 저장
      3) recompute_direct_external_route() → ready 재계산
      4) WS broadcast → 모든 client 자동 갱신
    """
    from backend.api import _get_app_state
    state = _get_app_state(request)

    # ipify 호출 (동기, ~1초)
    try:
        from backend.direct_share import _detect_public_ip_sync
        public_ip = await asyncio.to_thread(_detect_public_ip_sync, 5.0)
    except Exception as e:
        return {"ok": False, "error": "ipify_failed", "message": str(e)}

    if not public_ip:
        return {
            "ok": False,
            "error": "no_public_ip",
            "message": "공인 IP 를 가져올 수 없어요. 인터넷 연결을 확인해 주세요.",
        }

    try:
        state.config.set("direct_external_override", public_ip)
        logger.info(f"[external-share] manual_apply: override saved = {public_ip}")
    except Exception as e:
        return {"ok": False, "error": "save_failed", "message": str(e)}

    # cache 갱신 + 새 ready 상태 계산
    try:
        from backend.direct_share import recompute_direct_external_route
        recompute_direct_external_route()
    except Exception:
        pass

    # broadcast (status / connect pane 자동 갱신)
    try:
        from backend.api import manager
        await manager.broadcast({"type": "direct_share_retry_done", "ready": True, "source": "manual"})
    except Exception:
        pass

    return {"ok": True, "ip": public_ip}


# ---------------------------------------------------------------------------
# 2026-06-05 — 외부 도달 _실제 검증_ probe (정석). manual-apply 의 blind override 대체.
# ---------------------------------------------------------------------------
# 문제: manual-apply 는 "수동 포트포워딩 했다" 선언만으로 override 를 저장 → _external_share_status
#   가 무조건 ready=True (api_share.py:1352). 사용자가 실제 포워딩 안 했어도 공개 → 링크는
#   나오는데 페이지는 안 열림. 게다가 override 가 남아 다음에도 "공개"로 오인.
# 해법: Cloudflare Worker(/api/probe)를 _외부 관점_ 으로 써서 publicIP:port → /healthz 가
#   실제로 열리는지 검증. 통과한 _뒤에만_ override 저장. (재탐지 + 외부 도달 테스트 = 연결 확인)
#   ⚠️ probe 가 /healthz 게이트를 통과하려면 외부공유 마스터가 ON 이어야 함
#     (middleware_lan_only: 마스터 OFF 면 /healthz 포함 외부 요청 일체 302 차단).
#   → verify 가 마스터를 켜고 probe, 실패 시 (이전이 OFF 였으면) 원복.

_PROBE_WORKER_URL = "https://catchbox.co.kr/api/probe"


async def _external_reach_probe(host: str, port: int, secret: str) -> dict:
    """CF Worker 경유 외부 도달 검증. 반환: {reachable, status_code, latency_ms, error}."""
    try:
        import httpx
        params = {"host": host, "port": str(int(port)), "secret": secret or ""}
        async with httpx.AsyncClient(timeout=12.0) as client:
            r = await client.get(_PROBE_WORKER_URL, params=params)
            data = r.json()
        return data if isinstance(data, dict) else {"reachable": False, "error": "bad_response"}
    except Exception as e:
        logger.debug(f"[external-share] probe call failed: {e}")
        return {"reachable": False, "error": f"probe_call_failed"}


@router.post("/system/external-share/verify")
async def external_share_verify_api(request: Request):
    """🔵 연결 확인 = 재탐지(UPnP/IPv6) + _외부에서 publicIP:port 도달 테스트_ → 통과 시에만 공개 가능.

    Flow:
      1) 외부공유 마스터 ON (probe 가 /healthz 외부 게이트 통과하려면 필수) + UPnP/IPv6 재탐지.
      2) 공인 IP 확보 (UPnP 외부 IP 우선 → ipify).
      3) register_secret 으로 CF Worker /api/probe 호출 → 실제 도달 검증.
      4) 도달 OK → direct_external_override 저장(이제 _검증된_ 값) + recompute + 마스터 ON 유지.
         도달 실패 → override 설정 안 함. 마스터가 이전에 OFF 였으면 원복.
    반환: {ok, reachable, ip, latency_ms?, status_code?, reason?, message?}
    """
    from backend.api import _get_app_state
    state = _get_app_state(request)
    port = int(getattr(state, "port", 0) or 8000)
    prev_master = bool(state.config.get(_EXTERNAL_SHARE_CONFIG_KEY, False))

    # 🔴 2026-06-13: 공인 IP(모뎀직결/IPv6식 직접 도달)면 UPnP 탐지 불필요 — 이미 외부에서 직접 닿음.
    #   retry_all 의 SSDP 탐지(있지도 않은 공유기를 ~26초 찾는 헛수고)를 스킵하고 바로 probe.
    #   (IPv6 가 공인주소라 바로 되는 것과 동일 원리 — 모뎀직결 공인 IPv4 도 같음.)
    import re as _re
    local_ip = (getattr(state, "lan_ip", "") or "").strip()
    local_is_public = bool(local_ip) and not bool(_re.match(
        r"^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|127\.|169\.254\.)", local_ip))

    # 1) 마스터 ON (게이트 통과용). UPnP/IPv6 재탐지는 _사설 IP일 때만_ (공인은 직접 도달이라 스킵).
    state.config.set(_EXTERNAL_SHARE_CONFIG_KEY, True)
    if not local_is_public:
        try:
            from backend.direct_share import retry_all
            await asyncio.to_thread(retry_all, port)
        except Exception as e:
            logger.debug(f"[external-share] verify retry_all skipped: {e}")

    def _revert_master():
        if not prev_master:
            try:
                state.config.set(_EXTERNAL_SHARE_CONFIG_KEY, False)
                from backend.direct_share import recompute_direct_external_route
                recompute_direct_external_route()
            except Exception:
                pass

    # 2) 공인 IP — 모뎀직결(local 이 공인)이면 그걸 그대로, 아니면 UPnP 외부 IP → ipify.
    if local_is_public:
        public_ip = local_ip
    else:
        public_ip = (getattr(state, "upnp_external_ip", "") or "").strip()
        if not public_ip:
            try:
                from backend.direct_share import _detect_public_ip_sync
                public_ip = await asyncio.to_thread(_detect_public_ip_sync, 5.0)
            except Exception:
                public_ip = ""
    if not public_ip:
        _revert_master()
        return {"ok": True, "reachable": False, "reason": "no_public_ip",
                "message": "공인 IP 를 가져올 수 없어요. 인터넷 연결을 확인해 주세요."}

    # 3) register_secret + Worker probe.
    secret = ""
    try:
        store = getattr(state, "_share_v5", None)
        if store is not None:
            secret = store.get_or_create_register_secret()
    except Exception:
        secret = ""

    probe = await _external_reach_probe(public_ip, port, secret)

    if probe.get("reachable"):
        # 4a) 검증됨 → override 저장 (manual-apply 와 동일하나 _실측_ 통과한 값).
        try:
            state.config.set("direct_external_override", public_ip)
            state.config.set(_EXTERNAL_SHARE_USER_INTENT_KEY, True)
            from backend.direct_share import recompute_direct_external_route
            recompute_direct_external_route()
        except Exception as e:
            logger.debug(f"[external-share] verify override save warn: {e}")
        # 🔴 2026-06-13: verify 성공 → KV 등록 (부팅 _deferred_init 과 _동일_ 경로).
        #   수동 포트포워딩 사용자는 toggle(UPnP 탐지 실패→revert)도, boot(외부공유 OFF였음→skip)도
        #   KV 등록을 못 해서 origin 이 KV 에 안 박힘 → 게스트가 catchbox.co.kr/box/* 접속 시
        #   Worker 가 PC 못 찾고 /offline. verify 가 origin 확정(recompute) 직후 등록해 해결.
        try:
            from backend.cloudflare_kv import get_kv_sync
            user_token = getattr(getattr(state, "_share_v5", None), "user_token", "") or ""
            if user_token:
                kv_res = await get_kv_sync(state).migrate_kv_to_v5(user_token)
                logger.info(f"[external-share] verify → KV register OK: {kv_res}")
            else:
                logger.warning("[external-share] verify → KV register skipped: no user_token")
        except Exception as e:
            logger.warning(f"[external-share] verify → KV register failed: {e}")
        try:
            from backend.api import manager
            await manager.broadcast({"type": "direct_share_retry_done", "ready": True, "source": "verified"})
        except Exception:
            pass
        logger.info(f"[external-share] verify OK: {public_ip}:{port} reachable ({probe.get('latency_ms')}ms)")
        return {"ok": True, "reachable": True, "ip": public_ip,
                "latency_ms": probe.get("latency_ms")}

    # 4b) 도달 실패 → override 설정 안 함. 마스터 원복.
    _revert_master()
    logger.info(
        f"[external-share] verify FAIL: {public_ip}:{port} not reachable "
        f"(status={probe.get('status_code')} err={probe.get('error')})"
    )
    return {"ok": True, "reachable": False, "ip": public_ip,
            "status_code": probe.get("status_code"),
            "error": probe.get("error"),
            "reason": "not_reachable",
            "message": "외부에서 아직 포트가 안 열려요. 공유기 포트포워딩(외부 포트 → 내부 IP:포트, TCP)을 확인하고 다시 눌러주세요."}


# ---------------------------------------------------------------------------
# Phase 5 (2026-05-23) — 탐색기 우클릭 "캐치박스로 공유" IPC 수신
# ---------------------------------------------------------------------------
# 두 번째 인스턴스 (CatchBox.exe --share "%1") 가 main.py 의 _send_share_request_ipc()
# 로 호출. 받은 path 를 app_state.share_request_queue 에 push → 메인 thread (Step 4
# 의 share modal launcher) 가 큐 폴링해서 모달 띄움.
#
# 보안: middleware_lan_only 가 /api/system/* 는 LAN 만 허용 (외부 차단). 추가로 여기서
# 127.0.0.1 출처도 다시 검증 — 외부 게스트가 이 endpoint 로 path 를 보내도 절대 안 받음.
# ---------------------------------------------------------------------------

class ShareRequestEvent(BaseModel):
    path: str


@router.post("/system/share-request")
async def system_share_request(req: ShareRequestEvent, request: Request):
    """탐색기 우클릭으로 도착한 공유 요청 path 를 큐에 넣음.

    호출자: 두 번째 CatchBox 프로세스 (--share "%1" 로 시작). 자신은 mutex 획득 실패라
    서버 못 띄움 → 살아있는 첫 인스턴스에 HTTP 로 전달.

    보안:
        - 127.0.0.1 발신만 허용 (외부 게스트가 이 endpoint 로 임의 path 받지 못하게).
        - path 가 실제 파일/폴더로 존재해야 함.
    """
    from backend.api import _get_app_state

    # 출처 검증 — loopback 만
    client_host = (request.client.host if request.client else "") or ""
    if client_host not in ("127.0.0.1", "::1", "localhost"):
        logger.warning(f"[share-ipc] rejected non-loopback request from {client_host!r}")
        return {"success": False, "error": "loopback_only"}

    raw_path = (req.path or "").strip().strip('"')
    if not raw_path:
        return {"success": False, "error": "empty_path"}

    # 실제 파일·폴더 존재 검증
    if not (os.path.isfile(raw_path) or os.path.isdir(raw_path)):
        logger.warning(f"[share-ipc] path not found: {raw_path!r}")
        return {"success": False, "error": "path_not_found"}

    state = _get_app_state(request)
    try:
        # 큐가 너무 길어지면 (사용자가 폭주적으로 우클릭) 앞부분 버림 — 메모리 안전
        if len(state.share_request_queue) >= 50:
            state.share_request_queue = state.share_request_queue[-49:]
        state.share_request_queue.append(raw_path)
        # Phase 5-8: sliding debounce 기준 시각 갱신 — watcher 가 만료 판단에 사용
        import time as _t
        state.share_request_last_ts = _t.time()
    except Exception as e:
        logger.exception("[share-ipc] queue push failed")
        return {"success": False, "error": str(e)}

    logger.info(f"[share-ipc] enqueued: {raw_path!r} (queue size={len(state.share_request_queue)})")

    # 🔴 2026-06-12: --share 도 _창을 열게_ (트레이 standby). 옛 공유모달은 폐기됐지만 최소한
    #   "앱이 뜨게" — 큐만 쌓고 아무 일 없던 블랙홀 해소. (레거시 우클릭 메뉴 잔존 사용자 대비.)
    try:
        if getattr(state, "open_request", None) is not None:
            state.open_request.set()
    except Exception:
        pass

    return {"success": True, "queued": len(state.share_request_queue)}


@router.post("/system/open-request")
async def system_open_request(request: Request):
    """🔴 2026-06-12 트레이 standby: 2차 인스턴스(인자 없는 더블클릭) 또는 외부 트리거가
    '창 열어줘' 신호. standby 엔 창이 없어 FindWindowW 활성화가 실패하므로 이 IPC 가 대체.
    메인스레드 슈퍼바이저 루프가 open_request 를 wait → 창 생성."""
    from backend.api import _get_app_state
    state = _get_app_state(request)
    try:
        if getattr(state, "open_request", None) is not None:
            state.open_request.set()
        return {"success": True}
    except Exception as e:
        logger.exception("[open-ipc] set failed")
        return {"success": False, "error": str(e)}


# ---------------------------------------------------------------------------
# Phase 5-4 (2026-05-23) — 공유 모달이 path 메타·썸네일 조회용
# ---------------------------------------------------------------------------
# 모달 HTML 의 JS 가 ?path=<...> 로 진입 후 이 endpoint 들에 추가 조회:
#   GET /api/system/share-popup/meta?path=...   → name/kind/size/ext/is_image
#   GET /api/system/share-popup/thumb?path=...  → 이미지 썸네일 직접 스트림
# 보안: 두 endpoint 모두 loopback 만 허용 + middleware_lan_only 가 외부 차단.
# ---------------------------------------------------------------------------

_POPUP_IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".heic", ".heif", ".tif", ".tiff"}


def _share_popup_loopback_only(request: Request) -> bool:
    host = (request.client.host if request.client else "") or ""
    return host in ("127.0.0.1", "::1", "localhost")


# Phase 5-R5 (2026-05-23): UI 전용 endpoint 폐기.
#   - /system/share-popup/batch  — token→paths 모달 fetch (별도 모달 폐기로 미사용)
#   - /system/share-popup/meta   — 모달 카드 메타 (모달 폐기로 미사용)
#   - /system/share-popup/thumb  — 모달 카드 이미지 미리보기 (모달 폐기로 미사용)
# 위 셋 모두 _share-popup.html_ 전용이라 함께 삭제. _POPUP_IMAGE_EXTS 상수도
# 더 이상 참조 안 됨이지만 변수 자체는 유지 (다른 곳 import 안전성).


def _shell_singles_dir(state) -> Path:
    """단일 파일 공유용 임시 폴더 root. data/shell_singles/

    각 공유는 그 안의 _개별 token 폴더_ 에 원본 파일을 hardlink 로 모아둠.
    사용자 원본 파일은 _전혀 안 건드림_ — hardlink 는 inode 참조만 추가.
    """
    base = Path(state.data_dir) / "shell_singles"
    base.mkdir(parents=True, exist_ok=True)
    return base


def _link_or_copy_file(src: str, dst: str) -> str:
    """원본 파일을 _임시 폴더에 노출_ 시키는 가장 가벼운 방법 시도.

    Phase 5-R11 (2026-05-23): symlink 단계 _제거_.
        symlink 가 catchbox 의 _rel_from() 의 abs_path.resolve() 와 충돌 — symlink
        target 절대경로가 share_root 밖이라 relative_to() 실패 → 목록에서 entry 사라짐.
        결과: 공유 폴더 비어 보임 (사용자 보고).

    우선순위:
        1. hardlink (os.link)  — 같은 파티션, 일반 권한 OK. inode 참조만 추가.
        2. copy (shutil.copy2) — hardlink 실패 시 (다른 파티션 / 보호 파일).
                                사용자 원본은 그대로, 사본 생성.

    반환: 사용된 방법 ("hardlink" | "copy")
    """
    import shutil

    # 1. hardlink
    try:
        os.link(src, dst)
        return "hardlink"
    except (OSError, NotImplementedError) as e:
        logger.debug(f"hardlink failed ({e}), falling back to copy")

    # 2. copy — 최후 수단 (대용량 파일이면 시간 + 디스크 사용)
    shutil.copy2(src, dst)
    return "copy"


_SHARE_POPUP_DEFAULTS_KEY = "share_popup_defaults"


@router.get("/system/share-popup/defaults")
async def share_popup_defaults_get(request: Request):
    """액션 시트의 마지막 공유 옵션 default 조회.

    Phase 6-D9-g (2026-05-25): localStorage 가 WebView2 의 user data folder
    재생성 / 프로세스 재시작 시 _초기화_ 되는 문제 발견. backend config
    (data/config.json) 에 영구 저장하도록 마이그레이션.
    """
    from backend.api import _get_app_state
    state = _get_app_state(request)
    raw = state.config.get(_SHARE_POPUP_DEFAULTS_KEY) or {}
    if not isinstance(raw, dict):
        raw = {}
    return {"ok": True, "defaults": raw}


class _ShareDefaultsBody(BaseModel):
    password: Optional[str] = None
    allow_upload: bool = False
    expires_days: Optional[int] = None
    max_access_count: Optional[int] = None
    require_otp: bool = False


@router.post("/system/share-popup/defaults")
async def share_popup_defaults_set(body: _ShareDefaultsBody, request: Request):
    """액션 시트의 마지막 공유 옵션 default 저장 (Phase 6-D9-g)."""
    from backend.api import _get_app_state
    state = _get_app_state(request)
    state.config.set(_SHARE_POPUP_DEFAULTS_KEY, body.dict())
    return {"ok": True}


@router.post("/system/share-popup/create-link")
async def share_popup_create_link(request: Request):
    """공유 모달의 "링크 만들기" 버튼 백엔드. loopback only.

    body: { "path": "C:\\\\Users\\\\...", "options": {...optional} }

    동작:
        ① path 가 폴더 → 그 폴더 자체를 catchbox source 등록 + share 발급
        ② path 가 파일 → data/shell_singles/<token>/ 임시 폴더 생성 + 원본을 hardlink
                       (실패 시 symlink → copy 폴백). 그 폴더 source 등록 + share.
                       사용자 원본은 _절대 안 건드림_ (hardlink/symlink = inode 참조만).
        ③ catchbox source 는 dedup — 같은 path 면 기존 source 재사용.
        ④ share link 발급 (기본 옵션: download=ON).

    반환: { ok, share_url, key, label, scope_label, is_file,
            link_method ("hardlink"|"symlink"|"copy"|null), target_dir,
            auto_registered, advisory, link: {...} }
    """
    if not _share_popup_loopback_only(request):
        return {"ok": False, "error": "loopback_only"}
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        return {"ok": False, "error": "invalid_body"}

    # ── paths 결정: body["paths"] (Phase 5-8 batch) 또는 body["path"] (단일) ─
    raw_paths = body.get("paths")
    if isinstance(raw_paths, list) and raw_paths:
        paths = [str(x).strip().strip('"') for x in raw_paths if str(x).strip()]
    else:
        raw_path = str(body.get("path") or "").strip().strip('"')
        paths = [raw_path] if raw_path else []
    if not paths:
        return {"ok": False, "error": "empty_path"}
    # 디스크 존재 검증 + 중복 제거
    seen = set()
    valid_paths = []
    for raw in paths:
        n = os.path.normpath(raw)
        if n in seen:
            continue
        if os.path.isfile(n) or os.path.isdir(n):
            seen.add(n)
            valid_paths.append(n)
    if not valid_paths:
        return {"ok": False, "error": "path_not_found"}

    # Phase 5-R12 (2026-05-23): 마스터 스위치 OFF 면 발급 거부.
    from backend.api import _get_app_state, _get_catchbox
    from backend.api_share import _external_share_status
    state = _get_app_state(request)
    if not bool(state.config.get(_EXTERNAL_SHARE_CONFIG_KEY, False)):
        return {
            "ok": False,
            "error": "external_share_disabled",
            "message": "외부 공유가 꺼져있어요. 공유 관리 메뉴에서 켜 주세요.",
        }
    # 외부 공유 가능 여부 검증 (UPnP/IPv6/터널 어느 하나라도 OK)
    ext_status = _external_share_status(state)
    if not ext_status.get("ready"):
        return {
            "ok": False,
            "error": "external_not_ready",
            "reason": ext_status.get("reason", ""),
            "message": ext_status.get("message", "외부 공유가 활성화되지 않았습니다."),
        }

    # ── target_dir + 모드 결정 ────────────────────────────────────────────
    # 케이스 분석:
    #   ① paths == [1 folder]      → 그 폴더 share (folder 모드)
    #   ② paths == [1 file]        → 임시 폴더 + hardlink (single-file 모드)
    #   ③ paths == [N files]       → 임시 폴더에 모두 hardlink (multi-file 모드)
    #   ④ paths 중 폴더 + 파일 섞임 → 폴더는 무시 + 파일들만 multi-file (advisory)
    #   ⑤ paths == [N folders]     → 첫 폴더만 + 나머지 무시 (advisory)
    link_method = None
    advisory = ""
    is_file = False
    skipped_folders = []
    skipped_files = []

    folder_paths = [x for x in valid_paths if os.path.isdir(x)]
    file_paths = [x for x in valid_paths if os.path.isfile(x)]

    if len(valid_paths) == 1 and folder_paths:
        # 케이스 ①: 단일 폴더
        target_dir = folder_paths[0]
        is_file = False
    elif len(folder_paths) == 0 and len(file_paths) >= 1:
        # 케이스 ② / ③: 1개 이상 파일 → 임시 폴더에 hardlink 모음
        is_file = True
        import secrets as _secrets
        token = _secrets.token_urlsafe(8).replace("-", "_").replace("=", "")
        singles_root = _shell_singles_dir(state)
        target_dir = str(singles_root / token)
        try:
            os.makedirs(target_dir, exist_ok=False)
            methods = set()
            # 같은 이름 충돌 시 _1 _2 suffix
            used_names: dict = {}
            for src_path in file_paths:
                base = os.path.basename(src_path)
                name = base
                if name in used_names:
                    used_names[name] += 1
                    stem, dot, ext = base.rpartition(".")
                    name = f"{stem}_{used_names[base]}.{ext}" if dot else f"{base}_{used_names[base]}"
                used_names[name] = 0
                try:
                    method = _link_or_copy_file(src_path, os.path.join(target_dir, name))
                    methods.add(method)
                except Exception as e:
                    logger.warning(f"single-file expose failed for {src_path}: {e}")
                    skipped_files.append(src_path)
                    continue
            # 적어도 1개 성공해야 함
            try:
                exposed = [x for x in os.scandir(target_dir)]
            except OSError:
                exposed = []
            if not exposed:
                try:
                    os.rmdir(target_dir)
                except OSError:
                    pass
                return {
                    "ok": False,
                    "error": "single_file_expose_failed",
                    "message": "파일 노출 실패 (모든 방법 실패)",
                }
            # 사용된 method 종합
            if "copy" in methods:
                link_method = "copy"
                advisory = "원본은 그대로 두고 임시 _사본_ 으로 공유합니다 (보호 영역/다른 드라이브)."
            elif "hardlink" in methods:
                link_method = "hardlink"
            logger.info(
                f"[share-popup] multi-file mode: {len(file_paths)} files → {target_dir!r} "
                f"(method={link_method}, skipped={len(skipped_files)})"
            )
        except Exception as e:
            logger.exception(f"multi-file temp dir create failed")
            return {"ok": False, "error": "temp_dir_failed", "message": str(e)}
    else:
        # 케이스 ④ / ⑤: 폴더 + 파일 섞임 또는 여러 폴더 — 첫 폴더만 사용 + 나머지 advisory
        target_dir = folder_paths[0]
        is_file = False
        skipped_folders = folder_paths[1:]
        skipped_files = file_paths
        skipped_total = len(skipped_folders) + len(skipped_files)
        if skipped_total > 0:
            advisory = (
                f"여러 폴더·파일이 함께 선택되어 '{os.path.basename(target_dir)}' "
                f"폴더만 공유합니다 (나머지 {skipped_total}개 항목은 제외). "
                f"섞이지 않게 _파일만_ 또는 _폴더 1개만_ 선택해 다시 우클릭하세요."
            )

    # catchbox source 등록 (dedup — 같은 path 면 기존 source 반환).
    # 단일/다중 파일 모드: 임시 폴더 라벨 = (원본 파일명 1개 || "공유 파일 N개")
    mgr = _get_catchbox(state)
    if is_file and len(file_paths) == 1:
        src_label = os.path.basename(file_paths[0])
    elif is_file:
        src_label = f"파일 {len(file_paths)}개"
    else:
        src_label = os.path.basename(target_dir)
    try:
        src, created = mgr.sources.add(target_dir, label=src_label)
    except Exception as e:
        logger.exception("share-popup auto-source add failed")
        return {"ok": False, "error": "source_add_failed", "message": str(e)}

    # share store 에 link 발급
    try:
        store = state._share_v5
    except AttributeError:
        return {"ok": False, "error": "share_store_unavailable"}
    if store is None:
        return {"ok": False, "error": "share_store_unavailable"}

    # 기본 옵션 — 받기는 허용, 업로드 X, 비번 X, 만료 X. (모달에서 옵션은 추후 라운드)
    opts = body.get("options") if isinstance(body.get("options"), dict) else {}
    # Phase 5-R13b (2026-05-23): 라벨은 _원본 파일/폴더 이름_ (랜덤 token 폴더명 X).
    # 단일 파일 모드: target_dir 가 data/shell_singles/<token> 이라 의미 없음 → 원본 파일명.
    # 다중 파일 모드: "파일 N개" (이미 src_label 에 그렇게 처리됨).
    # 폴더 모드: 그대로 폴더 이름.
    if opts.get("label"):
        label_in = opts.get("label")
    elif is_file and len(file_paths) == 1:
        label_in = os.path.basename(file_paths[0])
    elif is_file:
        label_in = f"파일 {len(file_paths)}개"
    else:
        label_in = os.path.basename(target_dir)

    # Phase 5-R13d (2026-05-23): 원본 경로를 link 메타에 저장 → "📂 폴더" 가 임시 폴더 X, 원본 위치 열기.
    #   단일 파일 = 그 파일의 절대경로 (탐색기 /select, 로 강조)
    #   다중 파일 = 첫 파일의 부모 폴더 (그 폴더로 진입)
    #   폴더 모드 = target_dir 자체 (source.path 와 동일하므로 굳이 따로 저장 안 해도 무방)
    if is_file and len(file_paths) == 1:
        original_path_in = file_paths[0]
    elif is_file and len(file_paths) >= 1:
        original_path_in = os.path.dirname(file_paths[0])
    else:
        original_path_in = target_dir
    # Phase 5-R15b (2026-05-23): 옵션 4개 (pw/expires_at/max/knock) 가 하드코딩 None/False 로
    # 무시되던 버그 fix. 클라이언트가 보낸 opts 그대로 전달 + 안전 검증.
    opts_d = opts if isinstance(opts, dict) else {}
    # 비밀번호 — 4~8자 영숫자 검증 (client 도 막지만 백엔드 한 번 더)
    _pw_in = opts_d.get("password")
    pw_val = None
    if isinstance(_pw_in, str):
        _pw_clean = _pw_in.strip()
        if _pw_clean and 4 <= len(_pw_clean) <= 8 and _pw_clean.isalnum():
            pw_val = _pw_clean
    # 만료 시각 (Unix ts)
    _exp_in = opts_d.get("expires_at")
    exp_val = None
    if isinstance(_exp_in, (int, float)) and _exp_in > 0:
        exp_val = int(_exp_in)
    # 접근 횟수
    _max_in = opts_d.get("max_access_count")
    max_val = None
    if isinstance(_max_in, (int, float)) and _max_in > 0:
        max_val = int(_max_in)
    # Phase 5-R17b (2026-05-23): link.offline_url 폐기 — 박스 단위 cloud_urls 로 통합.

    try:
        link = store.create_link(
            source_id=src.id,
            rel="",
            label=label_in,
            password=pw_val,
            allow_upload=bool(opts_d.get("allow_upload", False)),
            allow_download=True,
            expires_at=exp_val,
            max_access_count=max_val,
            require_otp=bool(opts_d.get("require_otp", False)),
            original_path=original_path_in,
        )
    except Exception as e:
        logger.exception("share-popup create_link failed")
        return {"ok": False, "error": "create_link_failed", "message": str(e)}
    logger.info(
        "[share-popup] options applied: pw=%s upload=%s exp=%s max=%s knock=%s",
        bool(pw_val), bool(opts_d.get("allow_upload")), exp_val, max_val, bool(opts_d.get("require_otp"))
    )

    # 2026-05-30: catchbox.co.kr/album/{token}?k={key} (semantic URL, 사용자 0명 청소)
    share_url = f"https://catchbox.co.kr/album/{(store.user_token or '').lower()}?k={link.key}"
    logger.info(
        "[share-popup] link created: scope=%s/%s key=%s url=%s auto_registered=%s",
        src.id, "", link.key, share_url, created,
    )

    # 2026-05-28 v1: OG meta 산출 — 두 갈래 사용.
    #   (1) Worker KV PUT (fire-and-forget) → 카톡/텔레그램 외부 미리보기에 폴더 정보
    #   (2) catchlink 카드 og_data (직접 주입) → PC 자체 채팅에 _즉시_ 반영 (race 없음)
    #   share-popup 의 정교한 라벨링 (단일파일=파일명, 다중파일="파일 N개", 폴더=폴더명) 활용.
    og_meta_for_catchlink = None
    try:
        from backend.api_share_v5 import (
            _scan_scope_for_og,
            _og_meta_fire_and_forget,
            _og_meta_to_catchlink_dict,
        )
        from pathlib import Path as _Path
        _user_token = (store.user_token or "").lower()
        if _user_token:
            og_meta = _scan_scope_for_og(_Path(src.path))
            if og_meta and label_in:
                og_meta["folder"] = label_in
            _og_meta_fire_and_forget(state, _user_token, link.key, og_meta, action="put")
            og_meta_for_catchlink = _og_meta_to_catchlink_dict(
                og_meta, share_url, token=_user_token, key=link.key,
            )
    except Exception:
        logger.debug("[share-popup] og_meta hook failed", exc_info=True)

    # Phase 5-R11 (2026-05-23): catchlink 채팅에 _URL 단독_ push (안내 텍스트 제거).
    # OG 카드가 자동으로 미리보기 렌더하므로 안내 문구 불필요.
    # 2026-05-28 v1: og_data 를 _직접 산출_ (외부 fetch 0 + race 0). 폴백 시만 fetch_og_for_text.
    try:
        from backend.api_catchlink import _append_message, broadcast_new, fetch_og_for_text
        message_text = share_url  # URL 한 줄만
        og_data = og_meta_for_catchlink
        if og_data is None:
            og_data = await fetch_og_for_text(message_text, "url")
        extra = {"og": og_data} if og_data else None
        msg = await _append_message(
            origin="pc", msg_type="url", content=message_text, extra=extra,
        )
        await broadcast_new(msg)
        logger.info(
            f"[share-popup] catchlink push OK: key={link.key} og={bool(og_data)} src={'self' if og_meta_for_catchlink else 'external'}"
        )
    except Exception as e:
        logger.warning(f"[share-popup] catchlink push failed (non-fatal): {e}")

    # 트레이/PC 토스트 (사용자가 화면 안 볼 때)
    try:
        from backend.api import _notify_with_config
        _notify_with_config(
            state.config,
            title="🔗 캐치박스 — 공유 링크 생성",
            body=f"{link.label} — 카톡으로 보낼 준비 완료",
            channel="share_link",
        )
    except Exception as e:
        logger.debug(f"[share-popup] notify failed: {e}")

    # link 옵션 dict — 클라이언트 폼이 현재 상태 hydrate 하는데 사용
    try:
        from backend.api_share_v5 import _link_to_response
        link_resp = _link_to_response(link, store.user_token)
    except Exception:
        link_resp = {
            "key": link.key,
            "label": link.label,
            "password": link.password,
            "allow_upload": link.allow_upload,
            "allow_download": link.allow_download,
            "expires_at": link.expires_at,
            "max_access_count": link.max_access_count,
            "require_otp": link.require_otp,
        }

    return {
        "ok": True,
        "share_url": share_url,
        "key": link.key,
        "label": link.label,
        "scope_label": src.label,
        "is_file": is_file,
        "file_count": len(file_paths) if is_file else 0,
        "link_method": link_method,         # "hardlink"|"symlink"|"copy"|None
        "target_dir": target_dir,
        "auto_registered": bool(created),
        "advisory": advisory,
        "skipped_count": len(skipped_folders) + len(skipped_files),
        "link": link_resp,
    }


# Phase 5-R5: /system/share-popup/thumb 폐기 (모달 카드 이미지 미리보기 — 별도 모달 폐기로 미사용)



# ---------------------------------------------------------------------------
# Phase 6-U24 (2026-05-26): 저장 경로 설정 — 보내기 / 채팅 두 경로 + 외장하드 OK.
#
# 데이터 모델:
#   config.save_path_default : str (보내기 메뉴 저장 경로, 빈 값 = ~/Downloads/CatchBox)
#   config.save_path_chat    : str (채팅 첨부 저장 경로, 빈 값 = save_path_default 와 동일)
#
# 동작:
#   - GET  /system/save-paths       → 현재 두 경로 + _실효_ 경로(존재 검증 후) + 기본값 반환
#   - POST /system/save-paths/pick  → pywebview FOLDER_DIALOG → 선택 → config 저장
#   - POST /system/save-paths/reset → 빈 문자열로 되돌리기 (기본값으로 fallback)
#
# 외장하드 분리 시 mobile_transfer.get_transfer_base 가 자동 fallback. config 는 그대로 보존
# (다시 꽂으면 자동 복귀). 사용자 명시: "외장하드 분리시 캐치박스 기본 다운로드 주소로 fallback".
# ---------------------------------------------------------------------------

class _SavePathPickReq(BaseModel):
    kind: str  # "default" | "chat"


class _SavePathResetReq(BaseModel):
    kind: str  # "default" | "chat"


def _reregister_after_path_change(state) -> None:
    """칸5-S-3: 저장경로 변경 후 새 실효 경로를 소스로 (재)등록 + 스캔 → 허브 즉시 반영."""
    try:
        idx = getattr(state, "_hub_index", None)
        if idx is None:
            return
        from backend.hub_sources import register_default_sources
        from backend.hub_scan import scan_source
        for s in register_default_sources(idx):
            try:
                scan_source(idx, s["id"], s["path"])
            except Exception:
                pass
    except Exception:
        logger.debug("[save-path] reregister failed", exc_info=True)


def _save_path_effective(state, kind: str) -> str:
    """get_transfer_base 와 동일 로직으로 _실효_ 경로 계산 (UI 표시용)."""
    from backend.mobile_transfer import get_transfer_base
    try:
        return str(get_transfer_base(kind))
    except Exception:
        return str(Path.home() / "Downloads" / "CatchBox")


@router.get("/system/save-paths")
async def system_save_paths_get(request: Request):
    """현재 두 저장 경로 + 실효 경로 + 기본 fallback 경로 반환.

    Phase 6-U27 (2026-05-26): default 에 album 정보 추가. PC 가 base 결정, 모바일이
    album 결정. UI 는 base / album / effective 모두 알아야 표시 가능.
    """
    from backend.api import _get_app_state
    state = _get_app_state(request)
    default_raw = (state.config.get("save_path_default", "") or "").strip()
    album_raw   = (state.config.get("save_path_default_album", "") or "").strip()
    chat_raw    = (state.config.get("save_path_chat", "") or "").strip()
    fallback    = str(Path.home() / "Downloads" / "CatchBox")
    # default 의 _실제 base_ (album 무시) — 모바일 모달 진입 위치.
    default_base = default_raw if default_raw else fallback

    # 2026-05-31: is_fallback 를 _명시 계산_. 이전엔 frontend 가 effective != configured
    #   로 추론했으나, 보내기 기본이 base/받은파일함 이 되면서 effective 가 _항상_ configured
    #   와 다름 → 거짓 "외장하드 분리?" 경고. configured 설정됐는데 경로 무효일 때만 fallback.
    def _is_fallback(raw: str) -> bool:
        if not raw:
            return False
        try:
            return not Path(raw).is_dir()
        except OSError:
            return True

    return {
        "ok": True,
        "default": {
            "configured": default_raw,                              # PC 설정 base (빈 값 가능)
            "base":       default_base,                             # _모바일 모달 진입 위치_ (PC base 또는 fallback)
            "album":      album_raw,                                # 모바일 선택 하위 (절대경로 또는 빈값)
            "effective":  _save_path_effective(state, "default"),   # 실제 저장 경로 (base/받은파일함 또는 album)
            "is_default": (not default_raw),
            "is_fallback": _is_fallback(default_raw),
        },
        "chat": {
            "configured": chat_raw,
            "effective":  _save_path_effective(state, "chat"),
            "is_default": (not chat_raw),
            "is_fallback": _is_fallback(chat_raw),
        },
        "fallback": fallback,
    }


@router.post("/system/save-paths/pick")
async def system_save_paths_pick(req: _SavePathPickReq, request: Request):
    """pywebview FOLDER_DIALOG 띄워서 새 경로 선택 → config 저장.

    외장하드(D:, E:, UNC 등) 모두 OK — 검증 = exists + is_dir 만.
    """
    from backend.api import _get_app_state
    if req.kind not in ("default", "chat"):
        return {"ok": False, "error": "kind 는 default/chat 만 허용"}

    state = _get_app_state(request)
    window = getattr(state, "webview_window", None)
    if not window:
        logger.warning(f"[save-path] pick {req.kind!r}: webview_window 없음")
        return {"ok": False, "error": "PC 창에서만 사용할 수 있습니다."}

    # Phase 6-U30 (2026-05-26): pywebview deprecation 해결 — FileDialog.FOLDER 우선,
    #   옛 FOLDER_DIALOG fallback. 사용자 로그에 deprecation 경고 떠 있었음.
    try:
        import webview as _wv
        try:
            folder_dialog_const = _wv.FileDialog.FOLDER          # 새 API (pywebview ≥ 5.x)
        except AttributeError:
            folder_dialog_const = _wv.FOLDER_DIALOG              # 옛 API fallback
    except Exception as e:
        logger.warning(f"[save-path] pywebview import failed: {e}")
        return {"ok": False, "error": "pywebview 를 사용할 수 없습니다."}

    loop = asyncio.get_event_loop()
    try:
        result = await loop.run_in_executor(
            None,
            lambda: window.create_file_dialog(folder_dialog_const, allow_multiple=False),
        )
    except Exception as e:
        logger.exception("[save-path] folder dialog error")
        return {"ok": False, "error": f"폴더 선택 대화상자 오류: {e}"}

    logger.info(f"[save-path] pick {req.kind!r} dialog raw result = {result!r}")

    if not result:
        return {"ok": False, "cancelled": True}

    picked = result[0] if isinstance(result, (list, tuple)) else str(result)
    picked_path = Path(picked)
    if not picked_path.exists() or not picked_path.is_dir():
        logger.warning(f"[save-path] picked path 유효하지 않음: {picked!r}")
        return {"ok": False, "error": "선택한 경로가 유효하지 않습니다."}

    cfg_key = "save_path_chat" if req.kind == "chat" else "save_path_default"
    target_value = str(picked_path)
    state.config.set(cfg_key, target_value)
    # Phase 6-U27 (2026-05-26): base 가 바뀌면 album 도 _리셋_ — 옛 album 이 새 base 자식
    #   아닐 수 있음. PC 측 변경은 모바일 album 무효화.
    if req.kind == "default":
        state.config.set("save_path_default_album", "")

    # Phase 6-U30 (2026-05-26): _set 직후 디스크 재읽기 검증_ — 진짜 저장됐는지 확인.
    #   사용자 보고: "트레이뷰 설정에서 변경된 폴더가 저장 기록이 안됨".
    #   정말 디스크 write 실패면 critical 로그 + 응답 error.
    persisted = (state.config.get(cfg_key, "") or "").strip()
    if persisted != target_value:
        logger.error(
            f"[save-path] CRITICAL persist 실패: cfg={cfg_key} expected={target_value!r} "
            f"got={persisted!r} config_file={state.config._file}"
        )
        return {"ok": False, "error": f"디스크 저장 실패 — config 파일 권한을 확인하세요 ({state.config._file})"}
    logger.info(f"[save-path] {cfg_key} = {target_value!r} 저장 OK")
    _reregister_after_path_change(state)   # 새 경로를 소스로 등록 + 스캔
    return {
        "ok": True,
        "kind": req.kind,
        "configured": target_value,
        "effective":  _save_path_effective(state, req.kind),
    }


@router.post("/system/save-paths/reset")
async def system_save_paths_reset(req: _SavePathResetReq, request: Request):
    """저장 경로를 _기본값_ (~/Downloads/CatchBox) 으로 되돌리기."""
    from backend.api import _get_app_state
    if req.kind not in ("default", "chat"):
        return {"ok": False, "error": "kind 는 default/chat 만 허용"}
    state = _get_app_state(request)
    cfg_key = "save_path_chat" if req.kind == "chat" else "save_path_default"
    state.config.set(cfg_key, "")
    # Phase 6-U27 (2026-05-26): default reset 시 album 도 함께 리셋
    if req.kind == "default":
        state.config.set("save_path_default_album", "")
    _reregister_after_path_change(state)   # 기본 경로를 소스로 등록 + 스캔
    return {
        "ok": True,
        "kind": req.kind,
        "configured": "",
        "effective":  _save_path_effective(state, req.kind),
    }


# ---------------------------------------------------------------------------
# Phase 6-U26 (2026-05-26): 모바일 히어로의 _디스크 폴더 탐색 + 직접 선택_.
#
# 사용자 요청: "폴더 생성은 탐색기에서만, 모바일은 _선택_ 만. 모바일 변경값이
# PC 트레이뷰 설정에도 동기화." → save_path_default 절대 경로를 _모바일이 직접 변경_.
# ---------------------------------------------------------------------------


@router.get("/system/base-dir/list")
async def system_base_dir_list(request: Request, path: str = ""):
    """주어진 path 의 _1단계 디렉토리 목록_ 반환. path 비어있으면 save_path_default 사용.

    반환: { current, parent, children: [{name, full_path}] }
    - parent = current 의 상위 (root 면 None)
    - children = 디렉토리만, 알파벳/한글 정렬, 숨김 폴더 (.) 제외
    """
    from backend.api import _get_app_state
    state = _get_app_state(request)

    cur = (path or "").strip()
    if not cur:
        cur = _save_path_effective(state, "default")

    cur_path = Path(cur)
    if not cur_path.exists() or not cur_path.is_dir():
        return {"ok": False, "error": f"경로가 유효하지 않습니다: {cur}"}

    # parent — Path("/").parent == Path("/") 이라 비교 후 None
    parent = cur_path.parent
    parent_str = None if (parent == cur_path) else str(parent)

    children = []
    try:
        for entry in sorted(cur_path.iterdir(), key=lambda p: p.name.lower()):
            try:
                if entry.is_dir() and not entry.name.startswith("."):
                    children.append({
                        "name":      entry.name,
                        "full_path": str(entry),
                    })
            except OSError:
                continue
    except PermissionError:
        return {"ok": False, "error": "권한이 없습니다."}
    except OSError as e:
        return {"ok": False, "error": str(e)}

    return {
        "ok":       True,
        "current":  str(cur_path),
        "parent":   parent_str,
        "children": children,
    }


class _SavePathSetReq(BaseModel):
    kind: str    # "default" | "chat"
    path: str    # 절대 경로 (모바일 측에서 직접 set)


@router.post("/system/save-paths/set")
async def system_save_paths_set(req: _SavePathSetReq, request: Request):
    """모바일이 _하위 album_ 변경. PC base 는 _변경 X_ (사용자 안전 경계).

    Phase 6-U27 (2026-05-26): 모바일은 _base 자체_ 변경 못 함. path 가 base 자체 →
    album="" 으로 리셋. path 가 base 직접 자식 → album=path. 그 외 → 거부.
    """
    from backend.api import _get_app_state, manager, mobile_chat_mgr
    if req.kind not in ("default", "chat"):
        return {"ok": False, "error": "kind 는 default/chat 만 허용"}

    state = _get_app_state(request)
    p = Path((req.path or "").strip())
    if not p.exists() or not p.is_dir():
        return {"ok": False, "error": "경로가 유효하지 않습니다."}

    if req.kind == "chat":
        # chat 은 album 분리 없음 — 기존 동작 유지
        state.config.set("save_path_chat", str(p))
    else:
        # default: base 결정 (PC 만), album 변경 (모바일)
        base_str = (state.config.get("save_path_default", "") or "").strip()
        if not base_str:
            base_str = str(Path.home() / "Downloads" / "CatchBox")
        try:
            base = Path(base_str).resolve()
            p_resolved = p.resolve()
        except OSError:
            return {"ok": False, "error": "경로 해석 실패"}
        if p_resolved == base:
            # base 자체 = album 리셋 (기본 폴더에 직접 저장)
            state.config.set("save_path_default_album", "")
        elif p_resolved.parent == base:
            # base 의 _직접 자식_ = album 설정
            state.config.set("save_path_default_album", str(p_resolved))
        else:
            # base 위 또는 base 의 손자 이하 → 거부 (사용자 안전 경계)
            return {
                "ok": False,
                "error": "base 의 직접 자식만 선택 가능합니다. PC 트레이뷰에서 base 를 먼저 변경하세요.",
            }

    # WS broadcast — 트레이뷰가 _열려 있으면_ 즉시 save-paths 갱신
    try:
        payload = {"type": "save_path_changed", "kind": req.kind, "path": str(p)}
        await manager.broadcast(payload)
        await mobile_chat_mgr.broadcast(payload)
    except Exception:
        logger.debug("save_path_changed broadcast failed", exc_info=True)

    return {
        "ok":         True,
        "kind":       req.kind,
        "configured": str(p),
        "effective":  _save_path_effective(state, req.kind),
    }
