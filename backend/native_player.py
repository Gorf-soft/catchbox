"""
backend/native_player.py — libmpv(인프로세스) 네이티브 영상 플레이어 (2026-06-06).

WebView2(엣지)가 HEVC 를 못 해서, 영상 클릭 시 mpv(libmpv)로 캐치박스 창 _안에_
임베드 재생. mpv = GPU 하드웨어 디코드, 코덱 무관, 변환 0 (곰/팟플레이어처럼).

🔴 방식 = wid 임베드 (검증된 방식):
  - _우리_ 가 테두리 없는 자식 창("Static" 컨테이너)을 캐치박스 창 안에 만들고,
    mpv 에 wid 로 그 핸들을 줌 → mpv 는 _그 창 안에 렌더만_ 함 (자기 창 안 만듦
    → 제목바·테두리 없음, mpv 와 창 관리 충돌 없음).
  - 자식 창은 _전용 스레드_ 가 메시지 루프 돌림 (입력/OSC 동작).
  - ESC / q = 숨김(허브 복귀). 인스턴스 재사용(다음 영상 즉시).
  - libmpv 없거나 실패 = play() False → 프론트가 기존 transcode 폴백.

🔴 64bit HWND: ctypes 가 기본 c_int(32bit)로 자르면 핸들 깨짐 → restype/argtypes 지정.
"""
from __future__ import annotations

import os
import sys
import time
import ctypes
import threading
import logging
from pathlib import Path

logger = logging.getLogger("catchbox.native_player")

_PARENT_TITLE = "CatchBox"     # 캐치박스 메인 창 제목

_lock = threading.Lock()
_player = None             # mpv.MPV (재사용)
_available = None          # None=미확인 / bool
_parent_hwnd = 0
_child_hwnd = 0
_win_thread = None
_win_tid = 0          # 자식 창 소유 스레드 id (포커스용)
_nav_request = 0      # mpv 휠/화살표 → 프론트 네비 신호 (-1 이전 / +1 다음). state() 가 읽고 리셋.
_close_request = False  # mpv ESC → 프론트 닫기 신호. state() 가 읽고 리셋.
_MPV_CLASS = "CatchBoxMpvHost"   # 자체 윈도우 클래스명
_wndproc_keepalive = None        # WNDPROC 콜백 GC 방지 (반드시 전역 보존)
_class_atom = 0                  # RegisterClassExW 결과 (1회 등록)

# ── Win32 (64bit 안전 시그니처) ──────────────────────────────────────────
if sys.platform == "win32":
    from ctypes import wintypes
    _u32 = ctypes.windll.user32
    _k32 = ctypes.windll.kernel32
    _u32.FindWindowW.restype = wintypes.HWND
    _u32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
    _u32.CreateWindowExW.restype = wintypes.HWND
    _u32.CreateWindowExW.argtypes = [
        wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
        ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
        wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID]
    _u32.DestroyWindow.argtypes = [wintypes.HWND]
    _u32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    _u32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND,
                                  ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                  ctypes.c_uint]
    _u32.GetClientRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
    _u32.GetMessageW.restype = ctypes.c_int
    _u32.GetMessageW.argtypes = [ctypes.c_void_p, wintypes.HWND, ctypes.c_uint, ctypes.c_uint]
    _u32.SetFocus.restype = wintypes.HWND
    _u32.SetFocus.argtypes = [wintypes.HWND]
    _u32.SetForegroundWindow.argtypes = [wintypes.HWND]
    _u32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
    # 🔴 2026-06-12: 트레이 standby — 창 사이클마다 _window_thread 메시지루프를 WM_QUIT 로 종료(누수 방지).
    _u32.PostThreadMessageW.restype = wintypes.BOOL
    _u32.PostThreadMessageW.argtypes = [wintypes.DWORD, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    _k32.GetModuleHandleW.restype = wintypes.HMODULE
    _k32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
    _k32.GetCurrentThreadId.restype = wintypes.DWORD

    # 🔴 자체 윈도우 클래스 등록용 (입력 통과 버그 해결).
    #   "Static" 내장 클래스는 WM_NCHITTEST 가 HTTRANSPARENT 라 마우스 클릭/휠이
    #   부모로 그냥 통과 → mpv 가 마우스 입력을 못 받음. 일반 클래스(DefWindowProc =
    #   HTCLIENT)로 만들면 클릭·휠·OSC 가 정상 동작.
    LRESULT = ctypes.c_ssize_t
    _u32.DefWindowProcW.restype = LRESULT
    _u32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
    _u32.LoadCursorW.restype = wintypes.HANDLE
    _u32.LoadCursorW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR]
    _gdi = ctypes.windll.gdi32
    _gdi.GetStockObject.restype = wintypes.HANDLE
    _gdi.GetStockObject.argtypes = [ctypes.c_int]
    _WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT,
                                  wintypes.WPARAM, wintypes.LPARAM)

    class _WNDCLASSEXW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.UINT), ("style", wintypes.UINT),
            ("lpfnWndProc", _WNDPROC), ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE),
            ("hIcon", wintypes.HANDLE), ("hCursor", wintypes.HANDLE),
            ("hbrBackground", wintypes.HANDLE), ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR), ("hIconSm", wintypes.HANDLE),
        ]
    _u32.RegisterClassExW.restype = wintypes.ATOM
    _u32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]

    class _MSG(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("message", wintypes.UINT),
                    ("wParam", wintypes.WPARAM), ("lParam", wintypes.LPARAM),
                    ("time", wintypes.DWORD), ("pt", wintypes.POINT)]
else:
    _u32 = _k32 = _gdi = None

WS_CHILD = 0x40000000
WS_VISIBLE = 0x10000000
WS_CLIPCHILDREN = 0x02000000
WS_CLIPSIBLINGS = 0x04000000
SW_HIDE, SW_SHOW = 0, 5
HWND_TOP = 0
SWP_NOACTIVATE, SWP_SHOWWINDOW = 0x0010, 0x0040
SWP_ASYNCWINDOWPOS = 0x4000   # 🔴 교차-스레드 SetWindowPos 가 _블록 안 하고_ post → 데드락(행) 방지


def _mpv_dll_dir() -> Path:
    # 🔴 2026-06-11: frozen(빌드) = _MEIPASS/mpv (build.py --add-data mpv;mpv).
    #   dev = 소스 루트/mpv. (옛 __file__.parent.parent 는 frozen 에서 _internal/backend
    #   기준이라 경로가 어긋났음 → 번들돼도 못 찾던 잠재 버그까지 차단.)
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS) / "mpv"
    return Path(__file__).resolve().parent.parent / "mpv"


def is_available() -> bool:
    """libmpv-2.dll + python-mpv 로드 가능? (1회 판정 캐시)"""
    global _available
    if _available is not None:
        return _available
    if _u32 is None:
        _available = False
        return False
    try:
        d = _mpv_dll_dir()
        if not (d / "libmpv-2.dll").is_file():
            logger.info("[mpv] libmpv-2.dll 없음 → 네이티브 비활성 (transcode 폴백)")
            _available = False
            return False
        if hasattr(os, "add_dll_directory"):
            os.add_dll_directory(str(d))
        os.environ["PATH"] = str(d) + os.pathsep + os.environ.get("PATH", "")
        import mpv  # noqa: F401
        _available = True
        logger.info("[mpv] libmpv 사용 가능")
    except Exception:
        logger.warning("[mpv] libmpv 로드 실패 → transcode 폴백", exc_info=True)
        _available = False
    return _available


def _register_class(hinst):
    """자체 윈도우 클래스 1회 등록. 성공 시 클래스명, 실패 시 'Static' 폴백."""
    global _wndproc_keepalive, _class_atom
    if _class_atom:
        return _MPV_CLASS
    try:
        def _wndproc(hwnd, msg, wparam, lparam):
            # 🔴 2026-06-12: 영상 위 _휠_ = 이전/다음 사진(프론트 nav 신호).
            #   mpv(임베드 창)는 마우스 입력을 안 받아 mpv WHEEL_UP/DOWN 바인딩이 죽어 있음
            #   (2026-06-06 확인). 대신 _우리_ 컨테이너 창이 WM_MOUSEWHEEL 을 받으므로
            #   (Win10+ '비활성 창 스크롤' 기본 ON → 커서 밑 창이 휠 수신) 여기서 가로채
            #   _nav_request 로 변환. state() 가 읽어 player-state.nav → 프론트 폴링이 실행.
            if msg == 0x020A:  # WM_MOUSEWHEEL
                global _nav_request
                delta = ctypes.c_short((wparam >> 16) & 0xFFFF).value  # HIWORD = 부호있는 델타
                if delta:
                    _nav_request = -1 if delta > 0 else 1   # 위로=이전 / 아래로=다음
                return 0
            return _u32.DefWindowProcW(hwnd, msg, wparam, lparam)
        _wndproc_keepalive = _WNDPROC(_wndproc)   # 🔴 전역 보존 (GC 시 크래시)
        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.style = 0x0003           # CS_HREDRAW | CS_VREDRAW
        wc.lpfnWndProc = _wndproc_keepalive
        wc.hInstance = hinst
        wc.hCursor = _u32.LoadCursorW(None, ctypes.cast(ctypes.c_void_p(32512), wintypes.LPCWSTR))  # IDC_ARROW
        wc.hbrBackground = _gdi.GetStockObject(4)  # BLACK_BRUSH (첫 프레임 전 흰 깜빡임 방지)
        wc.lpszClassName = _MPV_CLASS
        _class_atom = _u32.RegisterClassExW(ctypes.byref(wc))
        if not _class_atom:
            logger.warning("[mpv] window class 등록 실패 → Static 폴백")
            return "Static"
        return _MPV_CLASS
    except Exception:
        logger.warning("[mpv] window class 등록 예외 → Static 폴백", exc_info=True)
        return "Static"


def _window_thread(parent: int):
    """테두리 없는 자식 컨테이너 창 생성 + 메시지 루프 (입력/OSC 동작)."""
    global _child_hwnd, _win_tid
    try:
        _win_tid = _k32.GetCurrentThreadId()
        hinst = _k32.GetModuleHandleW(None)
        # 🔴 자체 클래스(HTCLIENT) = 마우스 클릭·휠이 mpv 로 전달됨. WS_CHILD = 테두리·제목바 없음.
        cls = _register_class(hinst)
        child = _u32.CreateWindowExW(
            0, cls, None,
            WS_CHILD | WS_CLIPCHILDREN | WS_CLIPSIBLINGS,
            0, 0, 640, 360, parent, None, hinst, None)
        _child_hwnd = int(child) if child else 0
        if not _child_hwnd:
            logger.warning("[mpv] 자식 컨테이너 창 생성 실패")
            return
        # 메시지 루프 (이 스레드가 창을 소유 → 입력 펌프).
        msg = _MSG()
        while _u32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
            _u32.TranslateMessage(ctypes.byref(msg))
            _u32.DispatchMessageW(ctypes.byref(msg))
    except Exception:
        logger.warning("[mpv] window thread 오류", exc_info=True)


def _ensure_player():
    """자식 창 + mpv(wid) 준비 (최초 1회). 실패 시 None."""
    global _player, _parent_hwnd, _win_thread, _child_hwnd
    if _player is not None and _child_hwnd:
        return _player
    import mpv

    parent = int(_u32.FindWindowW(None, _PARENT_TITLE) or 0)
    if not parent:
        logger.warning("[mpv] '%s' 창을 못 찾음", _PARENT_TITLE)
        return None
    _parent_hwnd = parent

    _child_hwnd = 0
    _win_thread = threading.Thread(target=_window_thread, args=(parent,),
                                   name="mpv-host-win", daemon=True)
    _win_thread.start()
    for _ in range(150):           # 최대 ~3s
        if _child_hwnd:
            break
        time.sleep(0.02)
    if not _child_hwnd:
        logger.warning("[mpv] 자식 창 HWND 못 얻음")
        return None

    # 🔴 mpv = 우리 창(wid) 안에 렌더만. 자기 창 안 만듦 → 제목바·테두리 없음.
    #   osc=no: mpv 가 임베드 창에서 마우스 입력을 못 받아 OSC/클릭/휠이 안 동작함이
    #   확인됨(2026-06-06). 컨트롤은 _HTML 고정 바_(영상 아래, mpv 밖)가 전담. mpv는 영상만.
    p = mpv.MPV(
        wid=str(_child_hwnd),
        osc=False,
        keep_open="yes",
        idle="yes",
        hwdec="auto-safe",
        input_default_bindings=False,
        input_vo_keyboard=False,
    )
    # 영상 클릭=재생/정지, 휠/화살표=이전/다음(프론트로 신호), ESC=닫기(프론트로 신호).
    #   (OSC 가 떠 있는 영역의 클릭은 OSC 가 우선 소비 → 버튼 충돌 없음.)
    def _act(st):   # down 또는 repeat(키 누름 유지) 에서 동작
        s = str(st)
        return s.startswith("d") or s.startswith("r")
    def _toggle_pause():
        try: p.pause = not p.pause
        except Exception: pass
    def _on_click(st="d", *a):
        if str(st).startswith("d"): _toggle_pause()
    def _on_space(st="d", *a):
        if str(st).startswith("d"): _toggle_pause()
    def _nav(delta):
        global _nav_request
        _nav_request = delta
    def _seek(st, sec):
        if _act(st):
            try: p.command("seek", float(sec), "relative")
            except Exception: pass
    def _on_esc(st="d", *a):
        global _close_request
        if str(st).startswith("d"): _close_request = True
    try:
        # 영상 클릭/스페이스 = 재생/정지, 휠 = 이전/다음(프론트 신호),
        # 화살표 = ±5초 시크(영상 감상 중 관례), ESC = 닫기(프론트 신호).
        p.register_key_binding("MBTN_LEFT", _on_click)
        p.register_key_binding("SPACE", _on_space)
        p.register_key_binding("WHEEL_UP", lambda *a: _nav(-1))
        p.register_key_binding("WHEEL_DOWN", lambda *a: _nav(1))
        p.register_key_binding("LEFT", lambda st="d", *a: _seek(st, -5))
        p.register_key_binding("RIGHT", lambda st="d", *a: _seek(st, 5))
        p.register_key_binding("ESC", _on_esc)
    except Exception:
        logger.debug("[mpv] 입력 바인딩 실패", exc_info=True)

    _player = p
    logger.info("[mpv] wid 임베드 준비 (parent=%s child=%s)", parent, _child_hwnd)
    return p


def _focus_child():
    """mpv(자식 창)에 키보드 포커스 → ESC/q 등 입력 받게. (초기 포커스가 허브에 있어서 필요)
    AttachThreadInput 으로 호출 스레드를 창 소유 스레드에 붙여 SetFocus 적용."""
    try:
        cur = _k32.GetCurrentThreadId()
        attached = False
        if _win_tid and _win_tid != cur:
            attached = bool(_u32.AttachThreadInput(cur, _win_tid, True))
        try:
            _u32.SetForegroundWindow(_parent_hwnd)
            _u32.SetFocus(_child_hwnd)
        finally:
            if attached:
                _u32.AttachThreadInput(cur, _win_tid, False)
    except Exception:
        logger.debug("[mpv] focus 실패", exc_info=True)


def _fit_to_parent():
    """자식 창을 캐치박스 클라이언트 영역에 꽉 채움 (DPI 무관 — 둘 다 물리픽셀)."""
    if not (_child_hwnd and _parent_hwnd):
        return
    r = wintypes.RECT()
    _u32.GetClientRect(_parent_hwnd, ctypes.byref(r))
    w, h = r.right - r.left, r.bottom - r.top
    if w > 0 and h > 0:
        _u32.SetWindowPos(_child_hwnd, HWND_TOP, 0, 0, w, h,
                          SWP_NOACTIVATE | SWP_SHOWWINDOW)


def _set_rect(x: int, y: int, w: int, h: int, async_: bool = False):
    if _child_hwnd and w > 0 and h > 0:
        flags = SWP_NOACTIVATE | SWP_SHOWWINDOW
        if async_:
            flags |= SWP_ASYNCWINDOWPOS   # 런타임 갱신(폴링/리사이즈)은 비동기 → 메인스레드 행 방지
        _u32.SetWindowPos(_child_hwnd, HWND_TOP, int(x), int(y), int(w), int(h), flags)


def play(path: str, rect=None, rotation: int = 0) -> bool:
    """영상 path 를 캐치박스 창 안 _rect 영역_ 에 임베드 재생 (rect=[x,y,w,h] 물리px,
    None=클라이언트 전체). rotation = 사용자 회전 델타(영상별, 자동회전에 더함 — 매 재생 리셋).
    성공 True / 폴백필요 False."""
    if not is_available():
        return False
    with _lock:
        try:
            p = _ensure_player()
            if p is None:
                return False
            if rect and len(rect) == 4:
                _set_rect(*rect)
            else:
                _fit_to_parent()
            _u32.ShowWindow(_child_hwnd, SW_SHOW)
            p.play(path)
            # 🔴 매 재생 자동재생 강제 — 이전 영상에서 일시정지했던 pause 상태가 인스턴스에
            #   남아 다음 영상이 멈춘 채 로드되던 버그 방지(유튜브식 자동재생 기본).
            try:
                p.pause = False
            except Exception:
                pass
            # 🔴 회전 델타 적용(이전 영상 회전 잔류 방지 — 매 재생 명시 설정). 0=자동회전 그대로.
            try:
                p.video_rotate = int(rotation) % 360
            except Exception:
                pass
            # 🔴 영상 시작 = 재생 중이던 음악 자동 일시정지(나가면 자동 재개).
            _duck_audio_for_video()
            return True
        except Exception:
            logger.warning("[mpv] play 실패 → transcode 폴백", exc_info=True)
            return False


def rotate_step(step: int = 90) -> int:
    """현재 영상 회전을 step(기본 90°) 더하고 새 델타(0/90/180/270) 반환.
    🔴 회전 직후 현재 프레임 강제 재렌더(정확 시크) → torn/반쪽 화면 방지."""
    with _lock:
        p = _player
        if not p:
            return 0
        try:
            cur = int(getattr(p, "video_rotate", 0) or 0)
        except Exception:
            cur = 0
        new = (cur + int(step)) % 360
        try:
            p.video_rotate = new
        except Exception:
            pass
        try:
            p.command("seek", 0, "relative+exact")   # 현재 위치 재디코드 → 회전 찢김 제거
        except Exception:
            pass
        return new


def set_rect(x: int, y: int, w: int, h: int):
    """영상 영역 위치/크기 갱신 (창 리사이즈/최대화 시 프론트가 호출). 🔴 비동기 = 행 방지."""
    with _lock:
        try:
            _set_rect(x, y, w, h, async_=True)
        except Exception:
            logger.debug("[mpv] set_rect 실패", exc_info=True)


def capture_frame(dst: str) -> bool:
    """현재 재생 프레임을 이미지 파일로 저장 (OSD 없이 영상만, 확장자로 포맷 결정). 성공 True."""
    with _lock:
        p = _player
        if not p:
            return False
        try:
            p.command("screenshot-to-file", str(dst), "video")
            return True
        except Exception:
            logger.warning("[mpv] capture 실패", exc_info=True)
            return False


def set_window_visible(visible: bool):
    """영상 창만 숨김/표시 (재생은 유지). 선택모드 토스트가 영상 위로 보이게 할 때 사용."""
    with _lock:
        try:
            if _child_hwnd:
                _u32.ShowWindow(_child_hwnd, SW_SHOW if visible else SW_HIDE)
        except Exception:
            logger.debug("[mpv] set_window_visible 실패", exc_info=True)


def cmd(action: str, value=None):
    """HTML 컨트롤 → mpv 명령. pause_toggle/play/pause/seek/seek_to/volume."""
    with _lock:
        p = _player
        if not p:
            return
        try:
            if action == "pause_toggle":
                p.pause = not p.pause
            elif action == "play":
                p.pause = False
            elif action == "pause":
                p.pause = True
            elif action == "seek":
                p.command("seek", float(value), "relative")
            elif action == "seek_to":
                p.command("seek", float(value), "absolute")
            elif action == "volume":
                p.volume = max(0.0, min(130.0, float(value)))
            elif action == "speed":
                p.speed = max(0.25, min(4.0, float(value)))
            elif action == "normalize":
                # 안정적인 볼륨 — loudnorm(EBU R128): 목표 -16 LUFS 로 맞추고 TP -1.5dB 로
                #   피크 제한(갑자기 빵 튀는 소리 방지) + LRA 로 큰/작은 음량 평탄화.
                #   🔴 'af set' _명령_ + 버퍼 플러시(재생 중 토글이면) → 즉시 반영.
                on = bool(value and float(value) > 0)
                p.command("af", "set",
                          "loudnorm=I=-16:TP=-1.5:LRA=11" if on else "")
                try:
                    tp = p.time_pos
                    if tp is not None and float(tp) > 1.0:   # 재생 중 토글 → 버퍼 플러시(즉시). 시작 직후엔 불필요
                        p.command("seek", 0, "relative+exact")
                except Exception:
                    pass
            elif action == "win_hide":
                if _child_hwnd:
                    _u32.ShowWindow(_child_hwnd, SW_HIDE)
            elif action == "win_show":
                if _child_hwnd:
                    _u32.ShowWindow(_child_hwnd, SW_SHOW)
        except Exception:
            logger.debug("[mpv] cmd 실패: %s", action, exc_info=True)


def reset_video():
    """🔴 2026-06-12 트레이 standby: 창(CatchBox HWND) destroy 후 mpv 풀 정리.
    다음 창 사이클에서 _ensure_player 가 새 부모를 찾아 깨끗이 재초기화하도록 전역을 비운다.

    핵심 (데드락/누수 방지 — 순서가 곧 안전):
      1) 자식창은 부모 destroy 시 OS가 _이미_ 파괴 → 여기서 자식 HWND 대상 Win32 동기호출 _금지_.
      2) mpv terminate 를 _메시지루프가 살아있는 동안_ 먼저 — vo 종료가 자식창에 SendMessage 할 수 있어,
         루프를 먼저 죽이면 그게 행(hang). terminate → 그 다음 루프 종료.
      3) _window_thread 의 GetMessageW(hwnd=None) 은 _스레드 메시지_ 를 받으므로 PostThreadMessageW(WM_QUIT)
         로 0 반환시켜 루프 탈출(PostQuitMessage/DestroyWindow 는 소유 스레드 전용이라 교차스레드 불가).
      보존: _available(DLL판정), _class_atom + _wndproc_keepalive(클래스 1회 등록·GC크래시 방지), _audio.
    """
    global _player, _parent_hwnd, _child_hwnd, _win_thread, _win_tid, _nav_request, _close_request
    # mpv terminate (루프 살아있는 동안 먼저)
    with _lock:
        p = _player
        _player = None
    if p is not None:
        try:
            p.terminate()
        except Exception:
            logger.debug("[mpv] reset terminate 예외", exc_info=True)
    # 메시지루프 스레드 종료
    WM_QUIT = 0x0012
    tid = _win_tid
    if tid and _u32 is not None:
        try:
            _u32.PostThreadMessageW(tid, WM_QUIT, 0, 0)
        except Exception:
            logger.debug("[mpv] reset PostThreadMessage 예외", exc_info=True)
    th = _win_thread
    if th is not None:
        try:
            th.join(timeout=2.0)
            if th.is_alive():
                logger.warning("[mpv] reset: window thread join timeout (잔존 — 메인 루프는 진행)")
        except Exception:
            pass
    # 전역 리셋 (다음 사이클 = 깨끗한 재초기화)
    _parent_hwnd = 0
    _child_hwnd = 0
    _win_thread = None
    _win_tid = 0
    _nav_request = 0
    _close_request = False
    # 🔴 2026-06-12 음악 백그라운드: _audio 는 _건드리지 않음_ — 창 닫혀도(standby) 음악은 계속 재생.
    #   네이티브 mpv(창 없음)라 WebView2 반납과 무관하게 지속. 정지 = 트레이 '음악 정지'/음악창.
    logger.info("[mpv] reset_video — 영상 플레이어 정리 완료 (음악은 백그라운드 지속)")


# ── 🎵 오디오 전용 재생 (음악) — 창 없음, 영상용 wid 인스턴스와 별개 ───────────
_audio = None
_audio_lock = threading.Lock()
_AUDIO_LOUDNORM = "loudnorm=I=-16:TP=-1.5:LRA=11"   # 안정적인 볼륨(영상과 동일)
_audio_ducked_by_video = False   # 영상 때문에 음악을 자동 일시정지했는지(나가면 자동 재개)


def _duck_audio_for_video():
    """영상 재생 시작 → 음악이 재생 중이면 일시정지(영상 나가면 자동 재개하도록 표시).
    이미 사용자가 멈춘 음악은 건드리지 않음."""
    global _audio_ducked_by_video
    with _audio_lock:
        a = _audio
        if a is None:
            return
        try:
            if (not bool(a.pause)) and (a.time_pos is not None):
                a.pause = True
                _audio_ducked_by_video = True
        except Exception:
            pass


def _unduck_audio_after_video():
    """영상 종료 → 영상 때문에 멈췄던 음악이면 다시 재생."""
    global _audio_ducked_by_video
    with _audio_lock:
        if not _audio_ducked_by_video:
            return
        _audio_ducked_by_video = False
        a = _audio
        if a is None:
            return
        try:
            a.pause = False
        except Exception:
            pass


def _ensure_audio():
    global _audio
    if _audio is not None:
        return _audio
    if not is_available():
        return None
    import mpv
    try:
        # vid=no = 영상 디코드/창 없음(오디오만). keep_open=yes → 곡 끝 eof 감지(프론트 다음곡).
        _audio = mpv.MPV(vid="no", ytdl=False, idle="yes", keep_open="yes")
    except Exception:
        logger.warning("[mpv] audio 인스턴스 생성 실패", exc_info=True)
        _audio = None
    return _audio


def audio_play(path: str, normalize: bool = False) -> bool:
    """음악 파일 재생 (오디오 전용). normalize=안정적인 볼륨(loudnorm). 성공 True."""
    if not is_available():
        return False
    with _audio_lock:
        a = _ensure_audio()
        if a is None:
            return False
        try:
            a.play(str(path))
            a.command("af", "set", _AUDIO_LOUDNORM if normalize else "")
            a.pause = False
            return True
        except Exception:
            logger.warning("[mpv] audio_play 실패", exc_info=True)
            return False


def _audio_set_repeat(a, repeat: str):
    """반복 모드 → mpv loop 속성. off / all(목록반복) / one(한곡반복)."""
    try:
        a.loop_playlist = "inf" if repeat == "all" else "no"
        a.loop_file = "inf" if repeat == "one" else "no"
    except Exception:
        pass


def audio_set_repeat(repeat: str):
    with _audio_lock:
        a = _audio
        if a:
            _audio_set_repeat(a, repeat)


def audio_play_list(paths, start: int = 0, normalize: bool = False, repeat: str = "off") -> bool:
    """🔴 재생목록 전체를 mpv 네이티브 플레이리스트로 재생. 곡이 끝나면 mpv가 스스로
    다음 곡으로 넘어가므로 음악창이 최소화/닫힘/트레이여도 끊김 없이 연속재생된다.
    (이전엔 프론트 JS 타이머가 eof 폴링 → 다음곡 호출이라, 창 최소화 시 throttle 로 ~20초 지연)
    """
    if not is_available():
        return False
    paths = [str(p) for p in (paths or [])]
    if not paths:
        return False
    si = max(0, min(int(start), len(paths) - 1))
    with _audio_lock:
        a = _ensure_audio()
        if a is None:
            return False
        try:
            # 🔴 stop(=idle) 거치지 않고 'replace' 로 바로 재생 시작 — idle/EOF(직전 곡 끝나 멈춤)
            #   상태에서 playlist_pos 만으론 재생이 안 켜지던 '재생중인데 멈춤' 버그 회피.
            a.pause = True
            a.command("loadfile", paths[0], "replace")   # 플레이리스트=[0], 엔진 기동(로드)
            for p in paths[1:]:
                a.command("loadfile", p, "append")
            a.command("af", "set", _AUDIO_LOUDNORM if normalize else "")
            _audio_set_repeat(a, repeat)
            if si != 0:
                a.playlist_pos = si                      # si 곡으로 점프(이미 로드된 상태라 안정)
            a.pause = False                              # 재생 시작
            return True
        except Exception:
            logger.warning("[mpv] audio_play_list 실패", exc_info=True)
            return False


def audio_cmd(action: str, value=None):
    """음악 컨트롤. pause_toggle/play/pause/seek/seek_to/volume/normalize/stop/next/prev."""
    with _audio_lock:
        a = _audio
        if not a:
            return
        try:
            if action == "pause_toggle":
                a.pause = not a.pause
            elif action == "play":
                a.pause = False
            elif action == "pause":
                a.pause = True
            elif action == "seek":
                a.command("seek", float(value), "relative")
            elif action == "seek_to":
                a.command("seek", float(value), "absolute")
            elif action == "volume":
                a.volume = max(0.0, min(130.0, float(value)))
            elif action == "normalize":
                on = bool(value and float(value) > 0)
                a.command("af", "set", _AUDIO_LOUDNORM if on else "")
                try:
                    tp = a.time_pos
                    if tp is not None and float(tp) > 1.0:
                        a.command("seek", 0, "relative+exact")
                except Exception:
                    pass
            elif action == "stop":
                a.command("stop")
            elif action == "next":
                a.command("playlist-next", "force")   # mpv 가 다음곡(목록 순서)
            elif action == "prev":
                a.command("playlist-prev", "force")
        except Exception:
            logger.debug("[mpv] audio_cmd 실패: %s", action, exc_info=True)


def audio_state() -> dict:
    """음악 재생 상태 (프론트 폴링 → 시크바·시간·재생버튼 + eof=다음곡)."""
    with _audio_lock:
        a = _audio
        if not a:
            return {"ok": False}
        try:
            return {
                "ok": True,
                "time": float(a.time_pos) if a.time_pos is not None else 0.0,
                "duration": float(a.duration) if a.duration is not None else 0.0,
                "pause": bool(a.pause),
                "volume": float(a.volume) if a.volume is not None else 100.0,
                "eof": bool(getattr(a, "eof_reached", False)),
                "pos": int(a.playlist_pos) if a.playlist_pos is not None else -1,
                "count": int(a.playlist_count) if a.playlist_count is not None else 0,
            }
        except Exception:
            return {"ok": True, "time": 0, "duration": 0, "pause": False,
                    "volume": 100, "eof": False}


def audio_stop():
    with _audio_lock:
        try:
            if _audio:
                _audio.command("stop")
        except Exception:
            pass


def probe_audio_meta(path: str, timeout: float = 8.0) -> dict:
    """음악 파일 태그 추출 → {title, artist, album, date, duration}. 별개 probe 인스턴스."""
    if not is_available():
        return {}
    import time as _t
    try:
        import mpv as _mpv
    except Exception:
        return {}
    out = {"title": None, "artist": None, "album": None, "date": None, "duration": None}
    m = None
    try:
        m = _mpv.MPV(vid="no", ao="null", ytdl=False, idle="yes", pause="yes")
        m.play(str(path))
        deadline = _t.monotonic() + timeout
        while _t.monotonic() < deadline:
            try:
                if m.duration is not None and m.metadata:
                    break
            except Exception:
                pass
            _t.sleep(0.05)
        meta = {}
        try:
            meta = dict(m.metadata or {})
        except Exception:
            pass
        out["title"] = _meta_get(meta, "title")
        out["artist"] = _meta_get(meta, "artist", "album_artist", "composer")
        out["album"] = _meta_get(meta, "album")
        out["date"] = _meta_get(meta, "date", "year")
        try:
            out["duration"] = float(m.duration) if m.duration else None
        except Exception:
            pass
    except Exception:
        logger.debug("[mpv] probe_audio_meta 실패: %s", path, exc_info=True)
        return {}
    finally:
        if m is not None:
            try:
                m.terminate()
            except Exception:
                pass
    return out


def _meta_get(meta: dict, *keys):
    """metadata dict 에서 대소문자 무시 키 조회."""
    if not isinstance(meta, dict):
        return None
    low = {}
    for k, v in meta.items():
        try:
            low[str(k).lower()] = v
        except Exception:
            pass
    for k in keys:
        v = low.get(str(k).lower())
        if v not in (None, ""):
            return v
    return None


def _parse_iso6709(s):
    """ISO6709 위치('+35.6248+139.7751+009.892/') → (lat, lon). 실패 시 (None, None).
    아이폰 영상 com.apple.quicktime.location.ISO6709 형식."""
    if not s:
        return None, None
    import re
    nums = re.findall(r"[+-]\d+(?:\.\d+)?", str(s))
    if len(nums) >= 2:
        try:
            lat, lon = float(nums[0]), float(nums[1])
            if -90 <= lat <= 90 and -180 <= lon <= 180:
                return round(lat, 6), round(lon, 6)
        except (TypeError, ValueError):
            pass
    return None, None


def probe_meta(path: str, timeout: float = 12.0) -> dict:
    """libmpv 로 영상 메타 추출 (재생/창 없이, 소프트 디코드 1프레임).
    → {width, height, duration, vcodec, fps, creation, gps_lat, gps_lon, cam_make, cam_model}.
       회전은 width/height 에 자동 보정. creation = 촬영일 원문(ISO 문자열) — 호출부가 파싱.
       🔴 촬영일은 com.apple.quicktime.creationdate(진짜 촬영시각) 우선, creation_time(복사/재인코딩
       시각)은 차선. 불가/실패 시 {} (ffmpeg 폴백). per-call timeout 으로 손상 파일 행 방지."""
    if not is_available():
        return {}
    import time as _t
    try:
        import mpv as _mpv
    except Exception:
        return {}
    out = {"width": None, "height": None, "duration": None,
           "vcodec": None, "fps": None, "creation": None,
           "gps_lat": None, "gps_lon": None, "cam_make": None, "cam_model": None}
    m = None
    try:
        # vo=null = 창 없이 디코드만(첫 프레임 → width/height 회전보정). hwdec=no = GPU 경합 회피.
        m = _mpv.MPV(vo="null", ao="null", mute=True, pause=True,
                     idle=True, hwdec="no", ytdl=False)
        m.play(str(path))
        deadline = _t.monotonic() + timeout
        while _t.monotonic() < deadline:
            try:
                w = m.dwidth
                dur = m.duration
            except Exception:
                w = dur = None
            if w and dur is not None:
                break
            _t.sleep(0.05)

        def _g(attr):
            try:
                return getattr(m, attr)
            except Exception:
                return None

        # 🔴 dwidth/dheight = 표시 크기(회전·종횡비 보정됨). width/height 는 원본(회전 전).
        w, h = _g("dwidth"), _g("dheight")
        if not (w and h):                      # 폴백: 원본 + rotate 직접 보정
            w, h = _g("width"), _g("height")
            vp = _g("video_params") or {}
            try:
                if w and h and int(vp.get("rotate") or 0) % 180 == 90:
                    w, h = h, w
            except (TypeError, ValueError):
                pass
        if w and h:
            out["width"], out["height"] = int(w), int(h)
        dur = _g("duration")
        if dur:
            try:
                out["duration"] = float(dur) if float(dur) > 0 else None
            except (TypeError, ValueError):
                pass
        vf = _g("video_format")            # 'hevc' / 'h264' / 'vp9' …
        if vf:
            out["vcodec"] = str(vf).lower()
        fps = _g("container_fps") or _g("estimated_vf_fps")
        if fps:
            try:
                out["fps"] = round(float(fps), 3)
            except (TypeError, ValueError):
                pass
        meta = _g("metadata") or {}
        # 🔴 촬영일 = quicktime.creationdate(진짜 촬영시각) 우선 → creation_time(복사시각)은 차선.
        out["creation"] = _meta_get(
            meta, "com.apple.quicktime.creationdate", "creation_time", "date")
        # GPS — ISO6709 파싱. 아이폰(quicktime.iso6709) + 표준 ©xyz(location) 둘 다 지원.
        #   (GPS 가 박힌 파일이면 기기 무관 자동 추출. 단 전송 중 제거된 파일은 읽을 게 없음.)
        lat, lon = _parse_iso6709(_meta_get(
            meta, "com.apple.quicktime.location.iso6709", "location", "location-eng"))
        out["gps_lat"], out["gps_lon"] = lat, lon
        # 촬영장비
        mk = _meta_get(meta, "com.apple.quicktime.make", "make")
        md = _meta_get(meta, "com.apple.quicktime.model", "model")
        if mk:
            out["cam_make"] = str(mk).strip()[:80]
        if md:
            out["cam_model"] = str(md).strip()[:80]
    except Exception:
        logger.debug("[mpv] probe_meta 실패: %s", path, exc_info=True)
        return {}
    finally:
        if m is not None:
            try:
                m.terminate()
            except Exception:
                pass
    return out


def state() -> dict:
    """현재 재생 상태 (프론트 폴링 → 휠/화살표 네비 + ESC 닫기 신호). 컨트롤바는 mpv OSC 가 담당."""
    global _nav_request, _close_request
    with _lock:
        p = _player
        nav = _nav_request
        _nav_request = 0
        close = _close_request
        _close_request = False
        if not p:
            return {"ok": False, "nav": nav, "close": close}
        try:
            out = {
                "ok": True,
                "time": float(p.time_pos) if p.time_pos is not None else 0.0,
                "duration": float(p.duration) if p.duration is not None else 0.0,
                "pause": bool(p.pause),
                "volume": float(p.volume) if p.volume is not None else 100.0,
                "eof": bool(getattr(p, "eof_reached", False)),
                "nav": nav,
                "close": close,
            }
        except Exception:
            out = {"ok": True, "time": 0, "duration": 0, "pause": False, "volume": 100, "nav": nav, "close": close}
        # 🔴 2026-06-12: 표시 치수 vw/vh — 프론트 fit-rect 용 (mpv rect 를 영상 표시비율로 줄여
        #   레터박스를 HTML(stage)에 이양 → chevron 이 영상 옆 검은 여백에 보임).
        #   dwidth/dheight = 컨테이너 회전·종횡비 보정된 표시 크기(로드 전엔 None → 0 = 프론트 풀폭 폴백).
        #   video_rotate(사용자 ⟳ 델타)는 dwidth 에 반영 안 됨 → 90/270° 면 가로세로 스왑.
        vw = vh = 0
        try:
            dw, dh = p.dwidth, p.dheight
            if dw and dh:
                vw, vh = int(dw), int(dh)
                try:
                    if int(getattr(p, "video_rotate", 0) or 0) % 180 == 90:
                        vw, vh = vh, vw
                except (TypeError, ValueError):
                    pass
        except Exception:
            vw = vh = 0
        out["vw"], out["vh"] = vw, vh
        return out


def hide():
    """mpv 숨김 (허브 복귀) + 정지. 인스턴스는 살려둠(다음 영상 즉시)."""
    with _lock:
        try:
            if _child_hwnd:
                _u32.ShowWindow(_child_hwnd, SW_HIDE)
            if _player:
                _player.command("stop")
        except Exception:
            logger.debug("[mpv] hide 실패", exc_info=True)
    # 🔴 영상 종료 = 영상 때문에 멈췄던 음악 자동 재개.
    _unduck_audio_after_video()


def shutdown():
    """종료 시 정리."""
    global _player, _audio
    with _lock:
        try:
            if _player:
                _player.terminate()
        except Exception:
            pass
        _player = None
    with _audio_lock:
        try:
            if _audio:
                _audio.terminate()
        except Exception:
            pass
        _audio = None
