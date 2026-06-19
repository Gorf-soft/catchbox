"""
CatchBox v2.5 - Native Windows Notification Module
Win32 API-based hybrid notification system:
  1. is_app_active()    — detect if CatchBox window is foreground
  2. flash_taskbar()    — messenger-style taskbar icon flashing
  3. desktop_mini_popup() — KakaoTalk-style borderless popup (Tkinter)

All operations are thread-safe and non-blocking.
"""

import ctypes
import logging
import os
import threading
import winsound
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

logger = logging.getLogger("catchbox.native_notify")

# Thread pool for popup windows (prevents blocking the event loop)
_popup_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="native_notify")

# ---------------------------------------------------------------------------
# v2.6: Signature alert sound
# ---------------------------------------------------------------------------
# 프로젝트 루트/assets/alert.wav (없으면 시스템 기본 비프)
# PyInstaller frozen: sys._MEIPASS / assets, 개발환경: __file__/../.. / assets
import sys as _sys
_BUNDLE_DIR = Path(_sys._MEIPASS) if getattr(_sys, "frozen", False) else Path(__file__).resolve().parent.parent
_ASSETS_DIR = _BUNDLE_DIR / "assets"
ALERT_SOUND_PATH = str(_ASSETS_DIR / "alert.wav")


def play_alert_sound():
    """2026-05-21: Windows OS-level 알림 일체 차단 — no-op."""
    return


def _play_alert_sound_disabled():
    """이전 구현 (참고용, 미사용).
    비동기(SND_ASYNC)로 시그니처 사운드 재생.
    파일이 없으면 조용히 무시 — 절대 시스템을 멈추지 않음.
    """
    try:
        if os.path.isfile(ALERT_SOUND_PATH):
            winsound.PlaySound(
                ALERT_SOUND_PATH,
                winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_NODEFAULT,
            )
        else:
            # 파일 없으면 시스템 기본 알림음 1회
            winsound.PlaySound("SystemExclamation", winsound.SND_ALIAS | winsound.SND_ASYNC | winsound.SND_NODEFAULT)
    except Exception as e:
        logger.debug(f"Alert sound failed: {e}")

# ---------------------------------------------------------------------------
# Win32 constants and structures
# ---------------------------------------------------------------------------
try:
    import ctypes.wintypes as wt

    user32 = ctypes.windll.user32
    kernel32 = ctypes.windll.kernel32

    FLASHW_ALL = 0x00000003
    FLASHW_TIMERNOFG = 0x0000000C
    FLASHW_STOP = 0x00000000

    class FLASHWINFO(ctypes.Structure):
        _fields_ = [
            ("cbSize", wt.UINT),
            ("hwnd", wt.HWND),
            ("dwFlags", wt.DWORD),
            ("uCount", wt.UINT),
            ("dwTimeout", wt.DWORD),
        ]

    _WIN32_AVAILABLE = True
except Exception:
    _WIN32_AVAILABLE = False
    logger.warning("Win32 API unavailable — native notifications disabled")


# ---------------------------------------------------------------------------
# 1. App Active Detection
# ---------------------------------------------------------------------------

def _find_catchbox_hwnd() -> int:
    """Find the CatchBox main window handle by title.
    2026-06-01: hub 창 제목 = "CatchBox" (영문). 옛 트레이뷰 = "캐치박스". 둘 다 검색."""
    if not _WIN32_AVAILABLE:
        return 0
    try:
        for _title in ("CatchBox", "캐치박스"):
            hwnd = user32.FindWindowW(None, _title)
            if hwnd:
                return hwnd
        return 0
    except Exception:
        return 0


# ---------------------------------------------------------------------------
# v4.11.2 (2026-04-23) — 토스트 클릭 시 창 전면화
# ---------------------------------------------------------------------------
# Win32 SW_* constants
_SW_SHOW    = 5
_SW_RESTORE = 9
_SW_SHOWNORMAL = 1


# v5.1 (2026-04-26): bring_to_front 후 추가 동작 (예: 캐치링크 뷰 전환) 콜백.
#   main.py 가 webview_window.evaluate_js 로 view 전환 등록.
_post_focus_callback = None


def set_post_focus_callback(cb):
    """main.py 가 등록 — bring_to_front 후 channel 별 후속 작업 실행."""
    global _post_focus_callback
    _post_focus_callback = cb


def bring_to_front(channel: str = ""):
    """CatchBox 창을 복원 + 전면화. 토스트/트레이 클릭 핸들러에서 호출.

    최소화되어 있으면 복원, 숨겨져 있으면 보이게, 그리고 포그라운드 전환.
    SetForegroundWindow 는 Windows 포커스 정책상 실패할 수 있으므로
    AttachThreadInput 트릭으로 강제 전면화한다.

    v5.1 (2026-04-26): channel 인자 추가 — _post_focus_callback 에 전달.
      "knock" / "share_link" 등 → 캐치링크 뷰 자동 전환에 사용.
    """
    if not _WIN32_AVAILABLE:
        # 비-Windows 도 callback 만이라도 실행
        if _post_focus_callback:
            try: _post_focus_callback(channel)
            except Exception: pass
        return False
    try:
        hwnd = _find_catchbox_hwnd()
        if not hwnd:
            logger.debug("bring_to_front: CatchBox window not found")
            return False

        # 1) 복원/표시
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, _SW_RESTORE)
        else:
            user32.ShowWindow(hwnd, _SW_SHOW)

        # 2) AttachThreadInput 으로 포그라운드 권한 우회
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
            # fallback — 단순 SetForegroundWindow
            try:
                user32.SetForegroundWindow(hwnd)
            except Exception:
                pass

        # 3) 플래시 중단 (사용자가 이미 앱을 본 상태)
        try:
            stop_flash_taskbar()
        except Exception:
            pass

        # 4) v5.1: 후속 콜백 (예: 캐치링크 뷰 자동 전환)
        if _post_focus_callback:
            try: _post_focus_callback(channel)
            except Exception as e: logger.debug(f"post_focus_callback failed: {e}")

        return True
    except Exception as e:
        logger.debug(f"bring_to_front failed: {e}")
        return False


# 2026-06-01: 채팅 도착 시 main.py 가 등록하는 소환 콜백 (app_state.webview_window 접근 필요 —
#   pywebview show() 로 WebView2 제대로 깨우기 + 채팅뷰 전환). native_notify 는 중계만.
_chat_arrival_callback = None


def set_chat_arrival_callback(cb):
    """main.py 등록 — 채팅 도착 시 hub 소환(창 show + 채팅뷰 전환)."""
    global _chat_arrival_callback
    _chat_arrival_callback = cb


# 🔗 2026-06-19 Slice 2b: 탐색기 더블클릭(--open) → IPC → main.py 가 resolve(C안)+창 소환+cbxOpenFile.
#   native_notify 는 중계만(콜백 호출). api_system.py 의 /system/open-file 가 fire_open_file 호출.
_open_file_callback = None


def set_open_file_callback(cb):
    """main.py 등록 — 파일 열기 요청(path) 도착 시 hub 에서 뷰어로 엶."""
    global _open_file_callback
    _open_file_callback = cb


def fire_open_file(path: str) -> bool:
    if _open_file_callback:
        try:
            _open_file_callback(path)
            return True
        except Exception as e:
            logger.debug(f"open_file_callback failed: {e}")
    return False


def summon_for_chat(channel: str = "chat"):
    """채팅 도착 시 hub 창 소환. 등록된 콜백(main.py)이 pywebview show()+채팅뷰 전환 수행.
    콜백 미등록 시에만 Win32 fallback (raw ShowWindow → 흰화면 위험)."""
    if _chat_arrival_callback:
        try:
            _chat_arrival_callback()
            return
        except Exception as e:
            logger.debug(f"chat_arrival_callback failed: {e}")
    # fallback (콜백 미등록 — 정상 경로 아님)
    if not _WIN32_AVAILABLE:
        return
    try:
        hwnd = _find_catchbox_hwnd()
        if not hwnd:
            return
        if int(user32.GetForegroundWindow() or 0) == int(hwnd):
            return
        if (not user32.IsWindowVisible(hwnd)) or user32.IsIconic(hwnd):
            bring_to_front(channel)
        else:
            flash_taskbar()
    except Exception as e:
        logger.debug(f"summon_for_chat fallback failed: {e}")


def is_app_active() -> bool:
    """
    Check if CatchBox's main window is the foreground (active) window.
    Returns False if minimized or another app is in front.
    """
    if not _WIN32_AVAILABLE:
        return True  # Assume active if Win32 unavailable (safe fallback)

    try:
        fg_hwnd = user32.GetForegroundWindow()
        cm_hwnd = _find_catchbox_hwnd()
        if not cm_hwnd:
            return False  # Can't find window — user can't see it → show popup

        # Check if foreground window is our window or a child of it
        if fg_hwnd == cm_hwnd:
            return True

        # Also check if minimized
        if user32.IsIconic(cm_hwnd):
            return False

        # Check if our window's process owns the foreground
        fg_pid = wt.DWORD()
        user32.GetWindowThreadProcessId(fg_hwnd, ctypes.byref(fg_pid))
        cm_pid = wt.DWORD()
        user32.GetWindowThreadProcessId(cm_hwnd, ctypes.byref(cm_pid))
        return fg_pid.value == cm_pid.value
    except Exception as e:
        logger.debug(f"is_app_active check failed: {e}")
        return True


# ---------------------------------------------------------------------------
# 2. Taskbar Flash (Messenger-style)
# ---------------------------------------------------------------------------

def flash_taskbar(count: int = 5):
    """작업 표시줄 아이콘 깜빡임 (Win32 FlashWindowEx).

    Phase 6-D9-am (2026-05-25): JS bridge.raise_for_message 안에서만 호출.
    FLASHW_TRAY = 작업표시줄 아이콘만 (caption 깜빡임 X) + FLASHW_TIMERNOFG
    (포커스 받으면 자동 중단). count=5 회.
    """
    if not _WIN32_AVAILABLE:
        return
    try:
        hwnd = _find_catchbox_hwnd()
        if not hwnd:
            return
        finfo = FLASHWINFO()
        finfo.cbSize = ctypes.sizeof(FLASHWINFO)
        finfo.hwnd = hwnd
        # FLASHW_TRAY (2) only — caption bar 깜빡임 X
        finfo.dwFlags = 0x00000002 | FLASHW_TIMERNOFG
        finfo.uCount = count
        finfo.dwTimeout = 0
        user32.FlashWindowEx(ctypes.byref(finfo))
    except Exception as e:
        logger.debug(f"flash_taskbar failed: {e}")


def _flash_taskbar_disabled(count: int = 0):
    """이전 구현 (참고용, 미사용).
    Flash CatchBox's taskbar icon.
    count=0 means flash until the user clicks the window.
    """
    if not _WIN32_AVAILABLE:
        return

    try:
        hwnd = _find_catchbox_hwnd()
        if not hwnd:
            return

        finfo = FLASHWINFO()
        finfo.cbSize = ctypes.sizeof(FLASHWINFO)
        finfo.hwnd = hwnd
        finfo.dwFlags = FLASHW_ALL | FLASHW_TIMERNOFG
        finfo.uCount = count  # 0 = flash until foreground
        finfo.dwTimeout = 0  # default rate
        user32.FlashWindowEx(ctypes.byref(finfo))
    except Exception as e:
        logger.debug(f"flash_taskbar failed: {e}")


def stop_flash_taskbar():
    """Stop flashing the taskbar icon."""
    if not _WIN32_AVAILABLE:
        return
    try:
        hwnd = _find_catchbox_hwnd()
        if not hwnd:
            return
        finfo = FLASHWINFO()
        finfo.cbSize = ctypes.sizeof(FLASHWINFO)
        finfo.hwnd = hwnd
        finfo.dwFlags = FLASHW_STOP
        finfo.uCount = 0
        finfo.dwTimeout = 0
        user32.FlashWindowEx(ctypes.byref(finfo))
    except Exception as e:
        logger.debug(f"stop_flash failed: {e}")


# ---------------------------------------------------------------------------
# 3. Desktop Mini Popup (KakaoTalk-style)
# ---------------------------------------------------------------------------

def desktop_mini_popup(title: str, body: str, channel: str = "", duration_ms: int = 5000):
    """2026-05-21: Windows OS-level 알림 일체 차단 — no-op.
    이전: winotify 로 Windows 토스트 알림 발사. 캐치박스가 트레이 앱이라 OS 알림은 방해."""
    return


def _show_toast_thread(title: str, body: str, channel: str):
    """Thread worker: Windows toast notification.

    v4.11.2 (2026-04-23): win11toast 우선 사용 — on_click 콜백 지원.
      클릭 시 bring_to_front() 실행 → 창 복원 + 전면화.
      win11toast 미설치 시 winotify 로 fallback (클릭 불가, 기존 동작).
      pip install win11toast 로 설치 권장.
    """
    # 1순위: win11toast (클릭 콜백 지원)
    try:
        from win11toast import toast as _w11_toast
        icon_path = str(_ASSETS_DIR / "64.png")
        _w11_toast(
            title,
            body[:200] if body else "",
            app_id="캐치박스",
            icon={"src": icon_path, "placement": "appLogoOverride"} if os.path.isfile(icon_path) else None,
            on_click=lambda _args=None, _ch=channel: bring_to_front(channel=_ch),
            duration="short",
        )
        return
    except ImportError:
        pass  # fallback to winotify
    except Exception as e:
        logger.debug(f"win11toast failed: {e} — falling back to winotify")

    # 2순위: winotify (기존 동작 — 클릭 불가)
    try:
        from winotify import Notification, audio
        toast = Notification(
            app_id="캐치박스",
            title=title,
            msg=body[:200] if body else "",
            duration="short",
            icon=str(_ASSETS_DIR / "64.png"),
        )
        toast.set_audio(audio.Default, loop=False)
        toast.show()
    except ImportError:
        logger.warning("winotify not installed — falling back to taskbar flash")
        flash_taskbar()
    except Exception as e:
        logger.debug(f"Toast notification failed: {e}")
        try:
            flash_taskbar()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# 4. Unified Notification Dispatcher
# ---------------------------------------------------------------------------

def notify_hybrid(
    title: str,
    body: str = "",
    channel: str = "",
    popup_duration_ms: int = 5000,
    sound_enabled: bool = True,
    toast_enabled: bool = True,
):
    """
    2026-05-21: _전면 비활성화_ — Windows 시스템 알림(토스트/사운드/작업표시줄 flash)
    캐치박스가 트레이 앱으로 동작하면서 OS-level 알림이 사용자 작업을 방해함.
    호출 사이트는 그대로 유지 (변경 최소화) — 함수 내부만 no-op.
    `active` 반환값은 badge_chat WS broadcast 결정 등 다운스트림 UX 가 사용하므로
    `is_app_active()` 결과는 보존.

    이전 동작 (참고용):
      - App inactive → desktop mini popup + alert sound
      - App active   → taskbar flash + alert sound
    """
    return is_app_active()
