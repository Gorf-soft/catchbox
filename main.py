"""
CatchBox v1.7 - Smart Media Assistant
Main application bootstrap: pywebview + FastAPI + system tray + channel monitor.
v1.6: QR-code-based smartphone Wi-Fi transfer (local mini-web).
v1.7: Backend QR (two-endpoint), unlimited playlist, quality selector, video list pagination.
All modules share a single shutdown_event for coordinated cleanup.
"""

import os
import sys

# ---------------------------------------------------------------------------
# v1.0: PyInstaller frozen 환경 UTF-8 강제 — 한글 파일명 깨짐 방지
# 반드시 다른 모듈 import 전에 실행해야 함
# ---------------------------------------------------------------------------
if getattr(sys, "frozen", False):
    os.environ["PYTHONUTF8"] = "1"
    os.environ["PYTHONIOENCODING"] = "utf-8"
    # stdout/stderr 인코딩 강제 (cp949 → utf-8)
    if hasattr(sys.stdout, "reconfigure"):
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    if hasattr(sys.stderr, "reconfigure"):
        try:
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

import socket
import threading
import logging
import logging.handlers
import time
import zipfile
from pathlib import Path
from typing import Optional

import uvicorn
import webview

# 🆕 문서 정크 인덱스 1회 정리 가드 (부팅당 1회만 prune_junk_docs 실행). 2026-06-18
_JUNK_PRUNED_ONCE = False

# ---------------------------------------------------------------------------
# v3.4: Windows DPI Awareness — 반드시 webview 초기화 전에 호출
# OS의 DPI 가상화(뻥튀기) 차단: 창 크기가 배율에 의해 강제 확대되는 현상 방지
# ---------------------------------------------------------------------------
import platform as _platform
if _platform.system() == "Windows":
    import ctypes as _ctypes
    try:
        # Windows 8.1+ : Per-Monitor DPI Aware (가장 정밀)
        _ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            # Windows Vista+ fallback : System DPI Aware
            _ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass

# ---------------------------------------------------------------------------
# Global exception handler — prevents silent crashes in background threads
# ---------------------------------------------------------------------------

def _global_excepthook(exc_type, exc_value, exc_tb):
    if exc_type is KeyboardInterrupt:
        sys.__excepthook__(exc_type, exc_value, exc_tb)
        return
    logging.getLogger("catchbox").critical(
        "Unhandled exception", exc_info=(exc_type, exc_value, exc_tb)
    )

sys.excepthook = _global_excepthook

def _thread_excepthook(args):
    if args.exc_type is SystemExit:
        return
    logging.getLogger("catchbox").critical(
        f"Unhandled exception in thread '{args.thread.name}'",
        exc_info=(args.exc_type, args.exc_value, args.exc_traceback),
    )

threading.excepthook = _thread_excepthook

# ---------------------------------------------------------------------------
# Path helpers
# ---------------------------------------------------------------------------

def get_base_dir() -> Path:
    """Return the base directory (frozen exe or source root)."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent


def get_bundle_dir() -> Path:
    """
    번들된 리소스(frontend, assets) 경로.
    PyInstaller --onedir: _internal/ 안에 add-data 파일이 위치.
    개발 환경: 소스 루트와 동일.
    """
    if getattr(sys, "frozen", False):
        return Path(sys._MEIPASS)
    return Path(__file__).resolve().parent


BASE_DIR = get_base_dir()          # exe 옆: data/, logs/, tools/, ffmpeg/
BUNDLE_DIR = get_bundle_dir()      # 번들 리소스: frontend/, assets/
FRONTEND_DIR = BUNDLE_DIR / "frontend"
DATA_DIR = BASE_DIR / "data"
FFMPEG_DIR = BASE_DIR / "ffmpeg"

# Ensure data directory exists
DATA_DIR.mkdir(parents=True, exist_ok=True)

# ---------------------------------------------------------------------------
# Logging
# ---------------------------------------------------------------------------

LOG_DIR = BASE_DIR / "logs"
LOG_DIR.mkdir(parents=True, exist_ok=True)

_log_formatter = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")

_file_handler = logging.handlers.RotatingFileHandler(
    LOG_DIR / "catchbox.log",
    maxBytes=5 * 1024 * 1024,  # 5 MB
    backupCount=3,
    encoding="utf-8",
)
_file_handler.setFormatter(_log_formatter)

# Phase 5-R12 fix (2026-05-23): pythonw / frozen --windowed 환경은 sys.stderr=None.
# StreamHandler 가 None 에 write 시도 → Windows 가 AllocConsole 자동 호출 → cmd 창
# 잠깐 등장 (특히 두 번째 인스턴스 `--share` IPC stub). 콘솔 핸들 _실제로 있을 때만_
# StreamHandler 등록.
# 🔴 2026-06-11: frozen(--windowed) 은 콘솔이 없고 stderr 가 _reconfigure 없는 cp949
#   스트림_ → StreamHandler 가 em-dash(—) 등 로그를 cp949 인코딩하다 크래시(스레드 사망,
#   false "HEIC 등록 실패", CRITICAL 폭주). 빌드는 utf-8 파일 핸들러로 충분하므로 콘솔
#   핸들러는 _dev 전용_. (빌드 검증으로 실측한 버그 — 빌드앱 catchbox.log cp949 에러.)
_handlers = [_file_handler]
if not getattr(sys, "frozen", False) and sys.stderr is not None and hasattr(sys.stderr, "write"):
    try:
        # write 가능한지 실제 테스트 (속성만 있고 None 인 경우 방지)
        sys.stderr.write("")
        _stream_handler = logging.StreamHandler()
        _stream_handler.setFormatter(_log_formatter)
        _handlers.append(_stream_handler)
    except Exception:
        pass

logging.basicConfig(
    level=logging.INFO,
    handlers=_handlers,
)
logger = logging.getLogger("catchbox")

# ── HEIC/HEIF 지원 (2026-06-01): pillow-heif 를 PIL 에 등록 ──
#   아이폰 사진 = 거의 다 HEIC. register 안 하면 PIL 이 HEIC 를 못 열어
#   썸네일/preview/원본 변환 전부 실패(404). 부팅 시 1회 등록하면
#   _generate_image_thumb 등 모든 PIL.open 경로가 HEIC 를 자동 인식.
#   ⚠️ 빌드(PyInstaller) 시 pillow_heif 네이티브(libheif) hidden-import 필요
#      — [[feedback_pyinstaller_pil_plugins]] 사건과 동류. dev 모드엔 영향 없음.
try:
    import pillow_heif
    pillow_heif.register_heif_opener()
    logger.info("[img] pillow-heif registered — HEIC/HEIF 지원 ON")
except Exception as e:
    logger.warning(f"[img] pillow-heif 등록 실패 (HEIC 썸네일 불가): {e}")


# ---------------------------------------------------------------------------
# Windows asyncio ProactorEventLoop 의 알려진 cosmetic 에러 silencer
# (Python bpo-39010 — 수년째 미해결)
#
# 증상:
#   ERROR asyncio: Exception in callback
#     _ProactorBasePipeTransport._call_connection_lost(None)
#     ConnectionResetError: [WinError 10054]
#
# 원인:
#   클라이언트(브라우저/모바일)가 TCP RST 로 갑작스럽게 끊었을 때 asyncio 가
#   cleanup 단계에서 이미 죽은 소켓에 shutdown(SHUT_RDWR) 시도 → 무의미한 예외.
#   기능 영향 0 — 로그만 지저분.
#
# 해결: asyncio 로거에 logging.Filter 부착, 해당 패턴만 silently drop.
# ---------------------------------------------------------------------------
class _AsyncioConnResetFilter(logging.Filter):
    """ProactorBasePipeTransport._call_connection_lost ConnectionResetError 만 차단.
    그 외 asyncio 에러는 모두 통과."""

    def filter(self, record: logging.LogRecord) -> bool:
        # exc_info 에 ConnectionResetError 가 있고 메시지에 _call_connection_lost 가 보이면 drop
        try:
            exc = record.exc_info
            if exc and isinstance(exc, tuple) and len(exc) >= 1:
                exc_type = exc[0]
                if exc_type is not None and issubclass(exc_type, ConnectionResetError):
                    msg = record.getMessage()
                    if "_call_connection_lost" in msg or "_ProactorBasePipeTransport" in msg:
                        return False  # silently drop
        except Exception:
            pass
        return True


logging.getLogger("asyncio").addFilter(_AsyncioConnResetFilter())


def export_logs_zip() -> Path:
    """Compress all log files into logs/catchbox_logs.zip for user export."""
    zip_path = LOG_DIR / "catchbox_logs.zip"
    with zipfile.ZipFile(zip_path, "w", zipfile.ZIP_DEFLATED) as zf:
        for log_file in LOG_DIR.glob("catchbox.log*"):
            zf.write(log_file, log_file.name)
    logger.info(f"Logs exported to {zip_path}")
    return zip_path

# ---------------------------------------------------------------------------
# Dynamic port allocation
# ---------------------------------------------------------------------------

def find_free_port() -> int:
    """Find and return an available TCP port."""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]

# ---------------------------------------------------------------------------
# Shared state (accessible by backend modules)
# ---------------------------------------------------------------------------

class AppState:
    """Global application state shared across modules."""

    def __init__(self):
        self.base_dir = BASE_DIR
        self.frontend_dir = FRONTEND_DIR
        self.data_dir = DATA_DIR
        self.ffmpeg_dir = FFMPEG_DIR
        self.port: int = 0
        self.lan_ip: str = ""
        self.webview_window: webview.Window | None = None
        self.shutdown_event = threading.Event()
        # 🔴 2026-06-12 트레이 standby: 창 열기 요청 신호 (트레이'열기'/2차실행 IPC/채팅소환/--share 가 set).
        #   메인스레드 슈퍼바이저 루프가 wait → 창 생성 + webview.start. standby 중엔 WebView2 0개.
        self.open_request = threading.Event()
        # 🔴 2026-06-12 미니창: 다음 open 이 'hub'(전체) 인지 'chat'(미니 채팅창) 인지. 사이클마다 hub 로 리셋.
        self.open_target = "hub"
        self.nav_host = "127.0.0.1"   # 서버 probe 후 결정(127.0.0.1 / localhost) — 창 생성이 읽음.
        self.safe_mode: bool = False
        # v4.11.8 (2026-04-24): --tray 플래그 → 윈도우 숨김 시작 (자동 실행 시 트레이-전용 모드)
        self.start_hidden: bool = False
        # Phase 5 (2026-05-23): --share <path> 또는 IPC 로 도착한 공유 요청 경로 큐.
        #   첫 인스턴스의 main thread 가 pywebview 준비된 후 소비. 큐로 둠 (사용자가 빠르게
        #   여러 파일을 우클릭해도 손실 없게).
        self.pending_share_path: Optional[str] = None  # 초기 1회용
        self.share_request_queue: list[str] = []        # 이후 IPC 누적
        # 🔗 2026-06-19 Slice 2b: 탐색기 더블클릭(--open) 파일 열기.
        self.pending_open_path: Optional[str] = None    # 부팅 시 --open path(raw, 1회)
        self.open_file_queue: list = []                 # resolve된 아이템 큐 → 창 로드 후 cbxOpenFile
        # Phase 5-8: sliding debounce 기준 시각 — push 마다 갱신, watcher 가 만료 판단
        self.share_request_last_ts: float = 0.0
        # Phase 5-R5: share_popup_batches (별도 모달용 token→paths) 폐기.
        # 우클릭 path 는 _dispatch_shell_share 가 직접 처리 → 트레이뷰로 흡수.
        self.start_time: float = time.time()

        # Direct Share — 서버 bind 런타임 정보
        self.server_bind_host: str = ""
        self.server_bind_port: int = 0
        self.server_bind_family: str = "unknown"   # ipv4 / ipv6 / dual / unknown
        self.server_dual_stack: bool = False
        self.server_runtime_ready: bool = False

        # Direct Share — UPnP 상태
        self.upnp_available: bool = False
        self.upnp_mapped: bool = False
        self.upnp_external_ip: str = ""
        self.upnp_external_port: int = 0
        self.upnp_last_reason: str = "not_attempted"
        self.direct_external_base_url: str = ""
        self.direct_external_source: str = ""   # "explicit"/"ipv6"/"upnp"/""
        self.direct_external_ready: bool = False
        self.direct_external_reason: str = "not_computed"  # 선택 사유

        # Direct Share — WAN IPv4 진단
        self.upnp_wan_grade: str = "unknown"    # public / private / cgnat / invalid / unknown
        self.upnp_wan_reason: str = "not_classified"
        self.upnp_wan_public: bool = False

        # 2026-05-22: NAT-PMP / PCP 제거 (Gemini + ChatGPT 합의, 한국 시장 커버리지 0%)

        # Direct Share — UPnP refresh 상태
        self.upnp_lease_seconds: int = 0
        self.upnp_last_refresh_at: float = 0.0
        self.upnp_next_refresh_at: float = 0.0
        self.upnp_refresh_running: bool = False
        self.upnp_refresh_fail_count: int = 0
        self.upnp_mapping_owner: str = ""       # "startup" / "refresh"
        self.upnp_refresh_reason: str = ""      # "scheduled" / "expired" / "retry"

        # Direct Share — Control Panel 상태
        self.direct_share_retry_running: bool = False
        self.direct_share_last_retry_at: float = 0.0

        # Direct Share — IPv6 route cache
        self.ipv6_external_candidate: str = ""      # "http://[addr]:port"
        self.ipv6_direct_ready: bool = False
        self.ipv6_last_reason: str = "not_checked"  # verified / primary_missing / server_ipv4_only / etc.

        # Direct Share — IPv6 refresh 상태
        self.ipv6_last_refresh_at: float = 0.0
        self.ipv6_next_refresh_at: float = 0.0
        self.ipv6_refresh_running: bool = False
        self.ipv6_refresh_fail_count: int = 0
        self.ipv6_refresh_reason: str = ""      # "startup" / "scheduled" / "retry"

        # Direct Share — Config 메모리 캐시 (Phase 2: 파일 I/O 제거)
        self.ds_enabled: bool = True
        self.ds_route_mode: str = "auto"
        self.ds_manual_source: str = ""
        self.ds_ipv6_enabled: bool = True
        self.ds_upnp_enabled: bool = True

        # Configuration manager (JSON-based persistent settings)
        from backend.config import ConfigManager
        self.config = ConfigManager(DATA_DIR)

        # Phase 6-U24 (2026-05-26): mobile_transfer 의 get_transfer_base 가
        #   save_path_default / save_path_chat 를 _존재 검증 후_ 사용하도록
        #   config 주입 (외장하드 분리 시 자동 fallback).
        # Phase 6-U28 (2026-05-26): 첫 실행 + 매 부팅 시 기본 3폴더 자동 생성
        #   (Downloads\CatchBox / 받은파일함 / 나와의 채팅).
        try:
            from backend import mobile_transfer as _mt
            _mt.bind_config(self.config)
            _mt.ensure_default_folders()
        except Exception:
            logger.exception("[boot] mobile_transfer init failed")

    @property
    def ffmpeg_path(self) -> str:
        # Check ffmpeg/bin/ffmpeg.exe first (standard bundle layout)
        bundled_bin = self.ffmpeg_dir / "bin" / "ffmpeg.exe"
        if bundled_bin.exists():
            return str(bundled_bin)
        # Check ffmpeg/ffmpeg.exe (flat layout)
        bundled = self.ffmpeg_dir / "ffmpeg.exe"
        if bundled.exists():
            return str(bundled)
        return "ffmpeg"  # fallback to PATH

    def _download_base(self) -> Path:
        """설정된 다운로드 기본 경로. 비어 있으면 ~/Downloads/CatchBox."""
        custom = self.config.get("download_base_dir", "")
        if custom and Path(custom).is_absolute():
            return Path(custom)
        return Path.home() / "Downloads" / "CatchBox"

    # ──────────────────────────────────────────────────────────────
    # 다운로드 폴더 구조 — base/캐치링크/ (단일) + base/캐치링크/{title}/ (모음)
    # ──────────────────────────────────────────────────────────────
    def default_single_dir(self) -> Path:
        """단일 다운로드 기본 폴더 — flat."""
        d = self._download_base() / "캐치링크"
        d.mkdir(parents=True, exist_ok=True)
        return d

    def default_bulk_base(self) -> Path:
        """모음 다운로드 베이스 — 캐치링크 하위에 자동 생성."""
        d = self._download_base() / "캐치링크"
        d.mkdir(parents=True, exist_ok=True)
        return d

    # 하위 호환 shim — 기존 호출부 전환 완료 후에도 제거하지 않고 모두
    # default_single_dir() 로 합쳐 리그레션 방지. 과거 "영상/음악/자막" 폴더는
    # 기존 사용자 데이터 유지 (사용자 결정: B안 — 새 구조는 오늘부터만 적용).
    def default_video_dir(self) -> Path:
        return self.default_single_dir()

    def default_audio_dir(self) -> Path:
        return self.default_single_dir()

    def default_transcript_dir(self) -> Path:
        return self.default_single_dir()


app_state = AppState()

# ---------------------------------------------------------------------------
# Sub-module references (initialized in start())
# ---------------------------------------------------------------------------

_tray_manager = None
_uvicorn_server = None
# 2026-05-13: _clipboard_watcher 폐기 (ClipboardWatcher 모듈 삭제됨).


# ---------------------------------------------------------------------------
# Stage 5-G (2026-04-19): 창 크기/위치 헬퍼를 모듈 레벨로 승격.
#   이전에는 run_application() 내부 중첩 함수라서 _V4WindowBridge 가 직접
#   쓰지 못했다. 기본 사이즈 복귀 기능에서 재사용하기 위해 이곳으로 이동.
#   run_application() 의 복원 로직도 같은 이름으로 참조한다 (하위 호환).
# ---------------------------------------------------------------------------
def _get_dpi_scale() -> float:
    """현재 주 모니터의 DPI 스케일 팩터 반환 (예: 1.5 = 150%)."""
    try:
        import ctypes as _c
        try:
            dpi = _c.windll.user32.GetDpiForSystem()
            return dpi / 96.0
        except Exception:
            pass
        hdc = _c.windll.user32.GetDC(0)
        dpi = _c.windll.gdi32.GetDeviceCaps(hdc, 88)
        _c.windll.user32.ReleaseDC(0, hdc)
        return dpi / 96.0
    except Exception:
        return 1.0


def _get_virtual_screen_bounds():
    """가상 화면(모든 모니터 합산) 범위를 물리 픽셀로 반환. (x, y, w, h)"""
    try:
        import ctypes as _c
        vx = _c.windll.user32.GetSystemMetrics(76)
        vy = _c.windll.user32.GetSystemMetrics(77)
        vw = _c.windll.user32.GetSystemMetrics(78)
        vh = _c.windll.user32.GetSystemMetrics(79)
        return (vx, vy, vw, vh)
    except Exception:
        return (0, 0, 1920, 1080)


def _get_primary_workarea():
    """주 모니터의 작업영역(작업표시줄 제외)을 물리 픽셀로 반환. (x, y, w, h)"""
    try:
        import ctypes as _c
        from ctypes import wintypes, byref
        rect = wintypes.RECT()
        _c.windll.user32.SystemParametersInfoW(0x0030, 0, byref(rect), 0)
        wx = rect.left
        wy = rect.top
        ww = rect.right - rect.left
        wh = rect.bottom - rect.top
        if ww > 0 and wh > 0:
            return (wx, wy, ww, wh)
    except Exception:
        pass
    return _get_virtual_screen_bounds()


def _is_position_visible(px, py, pw, ph, screen_bounds):
    """물리 픽셀 좌표 (px, py)에 크기 (pw, ph)인 창이 화면에 충분히 보이는지 판정."""
    vx, vy, vw, vh = screen_bounds
    sr = vx + vw
    sb = vy + vh
    half_w = pw // 2
    x_ok = (px + half_w > vx) and (px + half_w < sr)
    y_ok = (py >= vy) and (py + 50 <= sb)
    return x_ok and y_ok


def _compute_safe_position(win_w, win_h):
    """주 모니터 작업영역 기준 안전한 창 위치(논리 픽셀) 반환. (x, y)"""
    scale = _get_dpi_scale()
    wx, wy, ww, wh = _get_primary_workarea()
    l_wx = wx / scale
    l_wy = wy / scale
    l_ww = ww / scale
    l_wh = wh / scale
    safe_x = int(l_wx + max(20, (l_ww - win_w) / 2))
    safe_y = int(l_wy + max(40, min(100, (l_wh - win_h) / 6)))
    return (safe_x, safe_y)


def _find_catchbox_hwnd():
    """Win32 HWND 찾기 — title 폴백.
    Stage 5-J (2026-04-20): SetWindowPos 로 atomic 리사이즈+이동 용.

    Phase 6-D9-q (2026-05-25, Gemini 진단): WebView2 가 _document.title_ 을
    Win32 창 title 로 _자동 동기화_. tray-view.html 의 <title>캐치박스</title>
    가 페이지 로드 후 _Win32 창 이름을 "캐치박스" 로 바꿈_. create_window 의
    title="CatchBox" 만으로는 _NULL 반환_ → _set_window_pos 가 silent fail →
    JS .cm-rz 핸들이 좌표 계산해서 보냈는데 _아무 일도 일어나지 않음_.
    해결: 두 이름 모두 검색.
    """
    try:
        import ctypes
        u32 = ctypes.windll.user32
        # 1차: create_window 시점의 title (splash html, document.title 변경 전)
        hwnd = u32.FindWindowW(None, "CatchBox")
        if hwnd:
            return hwnd
        # 2차: tray-view.html 의 <title>캐치박스</title> 가 덮어쓴 후
        hwnd = u32.FindWindowW(None, "캐치박스")
        if hwnd:
            return hwnd
        return 0
    except Exception:
        return 0


def _set_window_pos(hwnd, x, y, w, h):
    """Win32 SetWindowPos — atomic 창 위치+크기 설정 (물리 픽셀).
    Returns: True on success, False on failure.
    """
    if not hwnd:
        return False
    try:
        import ctypes
        # SWP_NOZORDER=0x0004, SWP_NOACTIVATE=0x0010, SWP_ASYNCWINDOWPOS=0x4000
        flags = 0x0004 | 0x0010
        result = ctypes.windll.user32.SetWindowPos(
            hwnd, 0, int(x), int(y), int(w), int(h), flags
        )
        return bool(result)
    except Exception:
        return False


def _find_chrome() -> Optional[str]:
    """설치된 Chrome 실행파일 경로(없으면 None). 하이라이트 팝업을 크롬 앱창으로 띄울 때."""
    try:
        import winreg
        for root in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
            try:
                with winreg.OpenKey(
                    root, r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\chrome.exe"
                ) as k:
                    p, _ = winreg.QueryValueEx(k, None)
                    if p and os.path.isfile(p):
                        return p
            except OSError:
                pass
    except Exception:
        pass
    for p in (
        os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%ProgramFiles(x86)%\Google\Chrome\Application\chrome.exe"),
        os.path.expandvars(r"%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe"),
    ):
        if os.path.isfile(p):
            return p
    return None


# ---------------------------------------------------------------------------
# V4: JS bridge — 프레임리스 환경에서 목업의 .win-btn (X/─/▢) 를 실제 창
# 제어에 연결. pywebview 가 create_window(js_api=...) 로 받은 객체의 public
# 메서드를 JS 에서 `pywebview.api.<name>()` 로 호출 가능하게 노출한다.
# ---------------------------------------------------------------------------
class _V4WindowBridge:
    def __init__(self):
        self._window = None
        # Stage 5-F (2026-04-19): pywebview 의 w.maximized 속성이 버전별로
        #   불안정해서 restore() 로 이어지지 않는 문제 발견 → 자체 상태 추적.
        self._is_maximized = False
        # 🆕 2026-06-22 문서 세로(A4) 모드 진입 전 창 상태(닫을 때 복원). None=가로(기본).
        self._doc_portrait_saved = None

    def _w(self):
        # 🔴 2026-06-12: _살아있는_ 창 반환 (파일다이얼로그·close 등). self._window 가 stale(파괴된
        #   hub)일 수 있음 — 채팅 미니창만 떠 있을 때. webview.windows(live 목록)로 검증·폴백.
        try:
            import webview
            live = list(webview.windows)
            w = self._window
            if w is not None and w in live:
                return w
            aw = getattr(app_state, "webview_window", None)
            if aw is not None and aw in live:
                return aw
            if live:
                return live[0]   # 채팅/음악 미니창 등 살아있는 첫 창
        except Exception:
            pass
        return self._window if self._window is not None else getattr(app_state, "webview_window", None)

    def close(self):
        w = self._w()
        if w:
            try:
                w.destroy()
            except Exception:
                pass
        return True

    def raise_for_message(self):
        """JS WS listener 가 호출 — 모바일 메시지 도착 시 트레이뷰 raise + flash.

        Phase 6-D9-am (2026-05-25): D9-ak/al revert 후 안전한 재시도.
        다른 메신저 (카톡/디스코드) 패턴 답습 — JS 가 trigger.

        핵심 안전 장치:
          - 절대 _create_window_ 호출 X (D9-ak/al 의 port 0 버그 회피)
          - _tray_view_window 글로벌 참조만 사용
          - JS 가 호출 = 윈도우 살아있음 보장 (hide 상태에서도 JS WS 작동)
          - show()/restore() = 시각적 표시 토글, race condition X
          - flash_taskbar = Win32 FlashWindowEx, 스레드 무관 안전
        """
        global _tray_view_window
        win = _tray_view_window
        if win is None:
            # JS 가 호출 시점에 윈도우 None 이면 비정상 — 무시 (재생성 X)
            return True
        try:
            try:
                win.show()
            except Exception:
                logger.debug("raise: win.show failed", exc_info=True)
            try:
                win.restore()
            except Exception:
                logger.debug("raise: win.restore failed", exc_info=True)
            try:
                from backend.native_notify import flash_taskbar
                flash_taskbar(count=5)
            except Exception:
                logger.debug("raise: flash_taskbar failed", exc_info=True)
            return True
        except Exception:
            logger.exception("raise_for_message failed")
            return False

    def minimize(self):
        w = self._w()
        if w:
            try:
                w.minimize()
            except Exception:
                pass
        return True

    def toggle_maximize(self):
        """Stage 5-G (2026-04-19): 최대화 버튼 두 번 누르면 "기본 사이즈(1280x820)"
        로 돌아가게 수정. 이전 버전은 pywebview 의 restore() 가 "최대화 직전 크기"
        로 돌리는데, 사용자가 이미 큰 크기로 저장해둔 경우 여전히 꽉 차게 보여
        불편하다고 피드백. → 항상 안전한 기본 크기·중앙 위치로 강제.

        v4.11.7.11 (2026-04-23): 기본 크기 920 → 926 (+6px, 홈 뷰 스크롤 제거).
        2026-05-13 (LAYOUT-POLISH v1.5): 1440x926 → 1280x820.

        또한 "이미 거의 풀스크린 크기인데 maximized 플래그는 꺼져 있는" 상황도
        감지 — 창 크기가 작업영역의 90% 이상이면 사용자가 원하는 건 "줄이기"
        이므로 restore 쪽으로 분기.
        """
        w = self._w()
        if not w:
            return True
        try:
            # 1) 풀스크린 잠김 탈출 — 최우선
            if getattr(w, "fullscreen", False):
                if hasattr(w, "toggle_fullscreen"):
                    w.toggle_fullscreen()
                self._is_maximized = False
                return True

            # 2) "지금이 거의 풀스크린 크기인가?" 판정 — 플래그 뿐만 아니라 실제
            #    창 크기도 고려. 사용자가 마우스로 키워놓은 경우 플래그는 False.
            is_huge = False
            try:
                cur_w = int(getattr(w, "width", 0) or 0)
                cur_h = int(getattr(w, "height", 0) or 0)
                if cur_w > 0 and cur_h > 0:
                    wa = _get_primary_workarea()
                    if wa and wa[2] > 0 and wa[3] > 0:
                        # pywebview 는 물리 픽셀 반환 — DPI 고려
                        sc = _get_dpi_scale() or 1.0
                        lw = cur_w / sc
                        lh = cur_h / sc
                        wlw = wa[2] / sc
                        wlh = wa[3] / sc
                        if lw >= wlw * 0.9 and lh >= wlh * 0.9:
                            is_huge = True
            except Exception:
                pass

            if self._is_maximized or is_huge:
                # 3) 복귀 → Windows 표준 restore (최대화 직전 사용자 크기/위치 자동 복원)
                #    Phase 6-U89-d (2026-05-27): 옛 _reset_to_default_size (1280x820 + 중앙)
                #    는 옛 메인용 — 트레이뷰엔 부적합. OS 자체의 _최대화 직전 상태_ 저장
                #    메커니즘 활용. (사용자 명시 옵션 B.)
                try:
                    w.restore()
                except Exception:
                    logger.exception("[tray] w.restore failed")
                self._is_maximized = False
            else:
                # 4) 그 외 → 최대화
                try:
                    w.maximize()
                except Exception:
                    logger.exception("w.maximize failed")
                self._is_maximized = True
        except Exception:
            logger.exception("toggle_maximize failed")
        return True

    def _reset_to_default_size(self, w):
        """기본 1440x926 (논리 픽셀) · 주 모니터 중앙 안전 좌표로 창 강제 리셋.

        Stage 5-J (2026-04-20): DPI 단위 버그 수정.
          - pywebview 6 의 Window.resize/move 는 실제로는 "물리 픽셀" 을 받음.
          - 이전 코드는 1440/920 을 논리 픽셀인 채로 그대로 resize() 에 넘겨서
            1.5x DPI 환경에서는 960/614 (= 1440/1.5, 920/1.5) 로 표시됨.
          - 해결: 논리→물리 변환 (곱하기 DPI scale) 후 SetWindowPos 로 atomic 적용.

        v4.11.7.11 (2026-04-23): 홈 뷰 미세 스크롤 제거 위해 920 → 926 (+6px).
        2026-05-13 (LAYOUT-POLISH v1.5): 1440x926 → 1280x820 으로 기본값 변경.
          캐치박스는 생활형 데스크탑 유틸이므로 첫 실행 창을 작게.
        """
        DEFAULT_W_L, DEFAULT_H_L = 1340, 820   # 논리 픽셀 (🔵 2026-06-19 가로 +60 누적: 1280→1340)
        try:
            sc = _get_dpi_scale() or 1.0

            # 논리 단위로 clamp (작업영역도 논리로 환산)
            try:
                wa = _get_primary_workarea()
                wlw = int((wa[2] / sc)) if wa else DEFAULT_W_L
                wlh = int((wa[3] / sc)) if wa else DEFAULT_H_L
                tw_l = DEFAULT_W_L if wlw >= DEFAULT_W_L else max(480, int(wlw * 0.9))
                th_l = DEFAULT_H_L if wlh >= DEFAULT_H_L else max(360, int(wlh * 0.9))
            except Exception:
                tw_l, th_l = DEFAULT_W_L, DEFAULT_H_L

            # 안전 중앙 좌표 (논리)
            try:
                sx_l, sy_l = _compute_safe_position(tw_l, th_l)
            except Exception:
                sx_l, sy_l = 50, 50

            # 논리 → 물리 변환
            tw_p = int(tw_l * sc)
            th_p = int(th_l * sc)
            sx_p = int(sx_l * sc)
            sy_p = int(sy_l * sc)

            # (1) 최대화 상태 먼저 해제 — 후속 maximize() 먹통 방지
            try:
                w.restore()
            except Exception:
                logger.debug("w.restore pre-reset failed (ok)", exc_info=True)

            # (2) SetWindowPos 로 atomic 적용 (물리 픽셀)
            hwnd = _find_catchbox_hwnd()
            if hwnd and _set_window_pos(hwnd, sx_p, sy_p, tw_p, th_p):
                logger.debug("reset via SetWindowPos: pos=(%d,%d) size=%dx%d phys",
                             sx_p, sy_p, tw_p, th_p)
                return

            # (3) 폴백: pywebview API — 이것도 물리 픽셀 기대
            try:
                w.resize(tw_p, th_p)
            except Exception:
                logger.exception("w.resize failed")
            try:
                if hasattr(w, "move"):
                    w.move(sx_p, sy_p)
            except Exception:
                logger.exception("w.move failed")
        except Exception:
            logger.exception("_reset_to_default_size failed")

    def reset_size(self):
        """JS 바리지 엔드포인트 — 사용자가 원하는 순간에 '기본 크기로' 복귀."""
        w = self._w()
        if w:
            self._reset_to_default_size(w)
            self._is_maximized = False
        return True

    # ---- Stage 5-H (2026-04-19): JS 엣지 핸들로 수동 리사이즈 --------------
    # pywebview frameless=True 는 Windows 에서 엣지 드래그 리사이즈를 지원하지
    # 않음 (알려진 제약). 대신 프런트 엣지 DIV 들이 mouse 이벤트를 잡아서 이
    # 두 메서드를 호출한다. 현재 창 geometry 를 돌려주고, 새 geometry 를 받아서
    # 창에 반영.

    def get_geometry(self):
        """현재 창의 _물리 픽셀_ geometry. JS 엣지 드래그 시작점 기준값.

        Phase 6-D9-r (2026-05-25): 확정적 물리 픽셀을 위해 HWND 가 있으면
        Win32 GetWindowRect 사용 (이게 _가장 신뢰_). pywebview window.x 는
        버전·플랫폼별 단위가 흔들려서 좌측/상단 드래그 시 anchor 가 어긋남.
        """
        sc = _get_dpi_scale() or 1.0
        # 1순위: Win32 GetWindowRect — 무조건 물리 픽셀
        try:
            import ctypes
            from ctypes import wintypes
            hwnd = _find_catchbox_hwnd()
            if hwnd:
                rect = wintypes.RECT()
                ok = ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(rect))
                if ok:
                    return {
                        "x": int(rect.left),
                        "y": int(rect.top),
                        "w": int(rect.right - rect.left),
                        "h": int(rect.bottom - rect.top),
                        "scale": sc,
                    }
        except Exception:
            logger.debug("GetWindowRect path failed", exc_info=True)
        # 2순위: pywebview API (단위 불확실 → JS 가 g.scale 로 보정 시도)
        w = self._w()
        if not w:
            return {"x": 0, "y": 0, "w": 0, "h": 0, "scale": sc}
        try:
            return {
                "x": int(getattr(w, "x", 0) or 0),
                "y": int(getattr(w, "y", 0) or 0),
                "w": int(getattr(w, "width", 0) or 0),
                "h": int(getattr(w, "height", 0) or 0),
                "scale": sc,
            }
        except Exception:
            logger.exception("get_geometry failed")
            return {"x": 0, "y": 0, "w": 0, "h": 0, "scale": sc}

    # 🆕 2026-06-22 문서 세로(A4) 모드 — PDF/HWP/DOC(세로 포맷)을 열면 창을 A4 세로 비율로.
    #   본문 영역이 정확히 A4가 되도록 _상단 헤더(타이틀바+탭바+도구막대)만큼_ 높이를 더한다.
    #   닫기/뒤로 시 doc_portrait_exit 가 _원래 가로 창_(크기·위치·최대화)을 그대로 복원.
    #   설정 doc_portrait(기본 ON)로 끌 수 있음. JS(pywebview.api)에서 호출.
    def _is_window_maximized(self):
        """🆕 2026-06-23 _실제_ 최대화 상태 — Win32 IsZoomed. 내부 _is_maximized 플래그는 _우리 코드_가
        maximize() 한 경우만 켜져서 OS 타이틀바 버튼 최대화를 못 잡음 → IsZoomed 로 직접 확인."""
        try:
            import ctypes
            hwnd = _find_catchbox_hwnd()
            if hwnd:
                return bool(ctypes.windll.user32.IsZoomed(hwnd))
        except Exception:
            logger.debug("IsZoomed check failed", exc_info=True)
        return bool(self._is_maximized)

    def _portrait_enter(self, ratio, header, min_w):
        """본문 비율 ratio(높이/폭)로 창을 세로 전환. header=상단 크롬(논리), min_w=최소 창 너비(논리).
        🆕 최대화 중엔 전환 안 함. 🆕 _첫 진입만_ 현재(가로) 창 상태 저장 → 수동 리사이즈 후 재진입해도
        원본 가로로 복원되고, 매번 세로 크기는 다시 적용(창 옮긴 뒤에도 자동 전환됨).
        🔴 2026-06-23 본문 여백(패딩) 금지 — 패딩은 편집기 iframe 을 줄여 메뉴바를 접히게 함. 대신
           _창 자체_ 를 min_w 이상으로 넓혀 편집기가 풀폭을 쓰게 한다(빈 공간은 창이 커지며 자연 발생)."""
        try:
            if not bool(app_state.config.get("doc_portrait", True)):
                return False
            if self._is_window_maximized():
                return False   # 🆕 최대화(OS 버튼 포함) 상태면 세로 전환 안 함 — 그대로 꽉 찬 채 봄
            if self._doc_portrait_saved is None:
                self._doc_portrait_saved = {"max": False, "geo": self.get_geometry()}
            sc = _get_dpi_scale() or 1.0
            wa = _get_primary_workarea()
            wa_x = (wa[0] / sc) if wa else 0.0
            wa_y = (wa[1] / sc) if wa else 0.0
            wa_w = (wa[2] / sc) if wa else 1340.0
            wa_h = (wa[3] / sc) if wa else 980.0
            max_h = wa_h - 8.0
            body_w = min(820.0, (max_h - header) / ratio)   # 본문 폭(화면 높이에 맞춤)
            body_w = max(420.0, body_w)
            h_l = body_w * ratio + header
            if h_l > max_h:                                  # 화면보다 길면 높이 clamp 후 폭 재산출
                h_l = max_h
                body_w = max(360.0, (h_l - header) / ratio)
            w_l = min(max(body_w, min_w), wa_w - 16.0)       # 🆕 메뉴 안 접히는 최소 너비 보장(작은 화면=min_w / 큰 화면=A4 폭)
            x_l = wa_x + (wa_w - w_l) / 2.0                  # 작업영역 중앙
            y_l = wa_y + (wa_h - h_l) / 2.0
            return self.resize_and_move(int(x_l * sc), int(y_l * sc), int(w_l * sc), int(h_l * sc))
        except Exception:
            logger.debug("_portrait_enter failed", exc_info=True)
            return False

    def doc_portrait_enter(self):
        return self._portrait_enter(1.41421, 116.0, 1300.0)   # A4 세로 + 메뉴바 _전체_ 펴지는 최소 너비

    def media_portrait_enter(self, w, h):
        """🆕 2026-06-23 세로 사진(반디뷰식, _열 때만_) — 창을 사진 비율로 세로 전환. 가로/거의정사각=무시.
        헤더 작게(풀스크린 툴바), 최소너비 0(사진은 메뉴 없음 → 사진 비율 그대로)."""
        try:
            w = float(w or 0); h = float(h or 0)
            if w <= 0 or h <= 0 or (h / w) < 1.15:
                return False
            # 🆕 2026-06-23 최소 가로폭 = 허브 기본폭(1340)의 ~85%(1140) — 폴더에 가로/세로 섞였을 때
            #   세로 창에서 가로 사진 넘기면 너무 작아지던 것 방지(세로 사진은 양옆 레터박스로 표시).
            return self._portrait_enter(h / w, 56.0, 1140.0)
        except Exception:
            logger.debug("media_portrait_enter failed", exc_info=True)
            return False

    def doc_portrait_exit(self):
        try:
            saved = self._doc_portrait_saved
            self._doc_portrait_saved = None
            if not saved:
                return False
            if saved.get("max"):
                w = self._w()
                if w:
                    try:
                        w.maximize()
                    except Exception:
                        logger.debug("portrait restore-maximize failed", exc_info=True)
                    self._is_maximized = True
                return True
            geo = saved.get("geo") or {}
            if geo.get("w") and geo.get("h"):
                return self.resize_and_move(int(geo["x"]), int(geo["y"]), int(geo["w"]), int(geo["h"]))
            w = self._w()
            if w:
                self._reset_to_default_size(w)             # geometry 못 얻었으면 기본 가로
            return True
        except Exception:
            logger.debug("doc_portrait_exit failed", exc_info=True)
            return False

    def resize_and_move(self, x, y, w, h):
        """창의 크기와 위치를 atomic 하게 설정. JS 엣지 드래그에서 호출.
        인자는 _물리 픽셀_ (get_geometry 가 돌려준 것과 동일 단위).

        Phase 6-D9-r (2026-05-25): D9-q 의 DPI 곱셈은 _버그_ 였다.
        - 옛 V4 메인 (작동 확인) 코드 = 곱셈 _없음_ (JS 가 이미 물리 픽셀 보냄)
        - D9-o (실패) = pywebview.move() 폴백이 logical 단위라 1.5× 폭주
        - D9-q (실패) = HWND 찾는데 SetWindowPos 에 1.5× 곱한 값 넘김 → 또 폭주

        교정:
        - SetWindowPos 경로: 곱셈 X (옛 V4 패턴 그대로)
        - pywebview.move() 폴백: _logical_ 변환 (physical / sc)
        """
        try:
            sc = _get_dpi_scale() or 1.0
            min_w_phys = int(480 * sc)
            min_h_phys = int(360 * sc)
            # ★ JS 가 보낸 것은 _이미 물리 픽셀_ → 그대로 사용
            w_i = max(min_w_phys, int(w))
            h_i = max(min_h_phys, int(h))
            x_i = int(x)
            y_i = int(y)
        except Exception:
            return False

        # (1) Win32 atomic 경로 (최우선) — 물리 픽셀 직접
        hwnd = _find_catchbox_hwnd()
        # D9-r 진단 로그 — 좌표가 정상 범위인지 확인 (1차 드래그 후 사용자가 로그 확인)
        try:
            logger.debug(
                "[D9-r] resize_and_move in=(%d,%d,%d,%d) sc=%.2f hwnd=0x%x",
                int(x), int(y), int(w), int(h), sc, hwnd or 0,
            )
        except Exception:
            pass
        if hwnd and _set_window_pos(hwnd, x_i, y_i, w_i, h_i):
            self._is_maximized = False
            return True

        # (2) pywebview 폴백 경로 — _logical 단위_ 필요 → physical / sc 역변환
        # 이 경로가 D9-o 의 폭주 원인이었음 (physical 그대로 넘겨서 OS 가 또 ×1.5).
        win = self._w()
        if not win:
            return False
        try:
            x_l = int(round(x_i / sc))
            y_l = int(round(y_i / sc))
            w_l = int(round(w_i / sc))
            h_l = int(round(h_i / sc))
            try:
                cur_x = int(getattr(win, "x", 0) or 0)
                cur_y = int(getattr(win, "y", 0) or 0)
            except Exception:
                cur_x, cur_y = x_l, y_l
            if ((abs(cur_x - x_l) > 0) or (abs(cur_y - y_l) > 0)) and hasattr(win, "move"):
                try:
                    win.move(x_l, y_l)
                except Exception:
                    logger.exception("win.move failed")
            try:
                win.resize(w_l, h_l)
            except Exception:
                logger.exception("win.resize failed")
            self._is_maximized = False
            return True
        except Exception:
            logger.exception("resize_and_move failed")
            return False

    def set_fullscreen(self, on: bool = True):
        """Stage 5-D (2026-04-19): pywebview 네이티브 풀스크린 토글.
        JS 의 HTML5 requestFullscreen 이 pywebview/WebView2 환경에서 잘 동작
        하지 않는 경우 대체 경로. 라이트박스 open/close 에서 호출.
        반환: True 성공, False 실패/창 없음.
        """
        w = self._w()
        if not w:
            return False
        try:
            # pywebview 4.x+: window.toggle_fullscreen() 또는 fullscreen 속성 직접 할당
            if hasattr(w, "toggle_fullscreen"):
                cur = bool(getattr(w, "fullscreen", False))
                if cur != bool(on):
                    w.toggle_fullscreen()
                return True
            # 구버전 폴백: fullscreen 속성만 있는 경우
            try:
                w.fullscreen = bool(on)
                return True
            except Exception:
                return False
        except Exception:
            logger.exception("set_fullscreen failed")
            return False

    def toggle_fullscreen(self):
        """순수 토글 — pywebview 창 _프레임 없는_ 전체화면 on/off (반디뷰식 몰입 모드).
        w.fullscreen 속성이 버전별 불안정하므로 _상태는 JS(_nativeFs)가 추적_,
        여기선 그냥 toggle 만 호출. (2026-06-02 풀스크린 뷰어 Enter)"""
        try:
            w = self._w()
            if w and hasattr(w, "toggle_fullscreen"):
                w.toggle_fullscreen()
                return True
        except Exception:
            logger.exception("toggle_fullscreen failed")
        return False

    def open_music_window(self, resume=False):
        """🎵 음악 전용 창 — 화면 _우측 하단_ 에 별도 윈도우(이미 있으면 show/restore).
        독립 창: 자유 이동/리사이즈. 🔴 2026-06-12 창 닫아도 _음악은 백그라운드 계속_(네이티브 mpv).
        정지 = 트레이 '음악 정지' 또는 창 재열기. (2026-06-07)

        resume=True (트레이로 다시 열기): 마지막 재생 명령을 _재실행하지 않고_ 현재 mpv 재생
        상태(큐·위치)로 UI 만 복원 → '재열기 시 곡이 처음부터 다시 시작'하던 버그 회피. (2026-06-14)"""
        try:
            global _music_window
            port = getattr(app_state, "port", None) or 8000
            if _music_window is not None:
                try:
                    _music_window.show(); _music_window.restore()
                    return True
                except Exception:
                    _music_window = None
            W, H = 440, 760
            x = y = None
            try:   # 생성 시점에 우측 하단 좌표 지정(논리 픽셀 — workarea/DPI scale).
                _sc = _get_dpi_scale() or 1.0
                _wx, _wy, _ww, _wh = _get_primary_workarea()
                x = int((_wx + _ww) / _sc - W - 12)
                y = int((_wy + _wh) / _sc - H - 12)
            except Exception:
                x = y = None
            _murl = f"http://127.0.0.1:{port}/music" + ("?resume=1" if resume else "")
            win = webview.create_window(
                title="CatchBox 음악",
                url=_murl,
                width=W, height=H, x=x, y=y,
                min_size=(360, 480),
                frameless=False, resizable=True, on_top=False,
            )
            _music_window = win
            # 🔴 2026-06-12 음악 백그라운드: 창 닫혀도 _audio_stop 안 함_ → 음악 계속 재생.
            #   참조만 해제(다음에 다시 열 수 있게). 정지는 트레이 '음악 정지'/창 안의 정지 버튼.
            def _on_music_closed():
                global _music_window
                _music_window = None
            try:
                win.events.closed += _on_music_closed
            except Exception:
                logger.debug("[music] closed-event hook failed", exc_info=True)
            return True
        except Exception:
            logger.exception("open_music_window failed")
            return False

    def open_box_window(self, key):
        """📸 하이라이트/박스 → _브라우저 새 탭_ 으로 /box/{key} 열기.
        --app 팝업 대신 일반 탭(2026-06-07 사용자): 쓰던 크롬에 탭 추가 + 주소(공유 가능
        LAN URL)가 보임 + 여러 개 동시. 크롬 있으면 크롬 새 탭, 없으면 기본 브라우저.
        외부 브라우저라 HEVC 등 OS 코덱 재생 가능성도↑(WebView2 대비)."""
        try:
            if not key:
                return False
            port = getattr(app_state, "port", None) or 8000
            host = getattr(app_state, "lan_ip", None) or "127.0.0.1"
            url = f"http://{host}:{port}/box/{key}"   # LAN IP = 그대로 공유 가능한 주소
            chrome = _find_chrome()
            if chrome:
                import subprocess
                subprocess.Popen([chrome, url])   # 실행 중 크롬이면 _새 탭_ 으로 열림
                return True
            import webbrowser
            webbrowser.open(url)   # 크롬 없으면 기본 브라우저(크롬이 기본이면 크롬 탭)
            return True
        except Exception:
            logger.exception("open_box_window failed")
            return False

    # STAGE 3-C: 네이티브 폴더 선택기 — CatchBox "폴더 추가" 에서 호출.
    # 반환: 선택된 폴더 절대경로 (문자열) 또는 취소 시 None.
    def pick_folder(self, title: str = "폴더 선택"):
        w = self._w()
        if not w:
            logger.warning("pick_folder: window unavailable")
            return None
        try:
            import webview  # pywebview
            # pywebview 4.x: create_file_dialog(dialog_type, dir, allow_multiple, file_types)
            # title 은 native OS 대화상자의 타이틀을 직접 지정하는 API 가 없으므로 로그만 남긴다.
            logger.info(f"pick_folder: opening FOLDER_DIALOG (title hint={title!r})")
            result = w.create_file_dialog(
                webview.FOLDER_DIALOG,
                allow_multiple=False,
            )
            logger.info(f"pick_folder: raw result = {result!r}")
            if not result:
                return None
            # pywebview 는 보통 list/tuple 을 돌려주나 버전마다 다르다.
            if isinstance(result, (list, tuple)):
                return result[0] if result else None
            return str(result)
        except Exception:
            logger.exception("pick_folder failed")
            return None

    # 🔗 2026-06-19: 네이티브 _파일_ 선택기 — 문서 "＋ 열기" 등에서 사용.
    #   반환: 선택된 파일 절대경로 리스트(취소=None). 프론트가 /main/open-file 로 열기.
    def pick_file(self, title: str = "파일 열기", allow_multiple: bool = True):
        w = self._w()
        if not w:
            logger.warning("pick_file: window unavailable")
            return None
        try:
            import webview  # pywebview
            logger.info(f"pick_file: opening OPEN_DIALOG (title hint={title!r}, multi={allow_multiple})")
            result = w.create_file_dialog(webview.OPEN_DIALOG, allow_multiple=bool(allow_multiple))
            if not result:
                return None
            return list(result) if isinstance(result, (list, tuple)) else [str(result)]
        except Exception:
            logger.exception("pick_file failed")
            return None

    def add_files_dialog(self):
        """🔵 2026-06-19 ＋추가 '파일 추가' — 파일 선택 → 받은파일함에 추가(인덱싱). _뷰어로 안 엶_.
        등록 폴더 안 파일은 복사 없이 인덱싱, 밖 파일은 받은함에 복사(C안). 반환 {ok, count}."""
        try:
            paths = self.pick_file("추가할 파일 선택", True)
            if not paths:
                return {"ok": True, "count": 0}
            plist = paths if isinstance(paths, (list, tuple)) else [paths]
            items = _open_files_in_hub(list(plist))   # 받은함 복사(밖)/그대로(안) → 인덱싱. (열기는 안 함)
            return {"ok": True, "count": len(items or [])}
        except Exception:
            logger.exception("add_files_dialog failed")
            return {"ok": False, "count": 0}

    # 2026-05-21 (Phase 2): 네이티브 파일/폴더 선택기 — PC→Mobile 채팅에서 사용.
    #   브라우저 <input type=file> 은 경로 안 줘서 우리가 사본을 만들어야 했음 → 17GB 누적.
    #   여기는 pywebview create_file_dialog 로 _실제 경로_ 받음 → /pc-to-mobile/drop-paths 에
    #   전달 → 백엔드는 catchlink 에 path 만 기록. 사본 0.
    def pick_for_mobile_send(self, allow_multiple: bool = True, want_folder: bool = False):
        """파일/폴더 선택창 → 선택된 path 리스트를 /pc-to-mobile/drop-paths 로 즉시 POST.
        반환: {success, count, msg_id} 또는 {success: False, ...}"""
        w = self._w()
        if not w:
            return {"success": False, "error": "window unavailable"}
        try:
            import webview
            if want_folder:
                result = w.create_file_dialog(webview.FOLDER_DIALOG, allow_multiple=False)
            else:
                result = w.create_file_dialog(webview.OPEN_DIALOG, allow_multiple=bool(allow_multiple))
            if not result:
                return {"success": False, "cancelled": True}
            paths = list(result) if isinstance(result, (list, tuple)) else [str(result)]
            return _submit_paths_to_backend(paths)
        except Exception as e:
            logger.exception("pick_for_mobile_send failed")
            return {"success": False, "error": str(e)}

    # 🔴 2026-06-12: pick_for_share(공유 pane ＋만들기 → 액션시트) 제거 — 우클릭 공유 폐기 + 공유 pane 삭제.
    #   채팅 파일선택은 pick_for_mobile_send(채팅 모드)가 담당 — 무관.

    # Phase 5-R21d (2026-05-23): 트레이뷰 헤더의 커스텀 — / ✕ 버튼.
    # frameless=True 라 OS 컨트롤 없음. 헤더 안에 직접 그린 버튼이 호출.
    def minimize_tray(self):
        """트레이뷰 최소화 — 작업 표시줄로 내려감."""
        try:
            if _tray_view_window is not None:
                _tray_view_window.minimize()
                return {"ok": True}
        except Exception as e:
            logger.debug(f"[tray-view] minimize failed: {e}")
        return {"ok": False}

    def hide_tray(self):
        """트레이뷰 hide — 화면에서 사라짐. 트레이 아이콘 클릭으로 다시 등장."""
        try:
            if _tray_view_window is not None:
                _tray_view_window.hide()
                return {"ok": True}
        except Exception as e:
            logger.debug(f"[tray-view] hide failed: {e}")
        return {"ok": False}

    def popout_chat(self):
        """hub '새창' 버튼 — 채팅을 미니 채팅창으로 빼고 hub 본체는 트레이로 닫음.
        🔴 2026-06-12 사용자 요청: 나에게 보내기 옆 ⧉. hub 안 채팅 iframe 대신 독립 미니창.
        순서가 중요 — 미니창을 _먼저_ 생성(공존)해야 hub destroy 시 webview.start 가 안 끝남."""
        try:
            global _hub_window
            # 1. 미니 채팅창 확보 (없으면 생성 — hub 와 잠시 공존). _gui_alive 라 직접 생성 OK.
            if _chat_window is not None:
                try:
                    _chat_window.restore(); _chat_window.show()
                except Exception:
                    pass
            else:
                _make_chat_window()
            # 2. hub 창 닫기 (destroy → 트레이 standby). 미니가 떠있어 webview.start 유지.
            hub = _hub_window if _hub_window is not None else getattr(app_state, "webview_window", None)
            if hub is not None:
                try:
                    hub.destroy()
                except Exception:
                    logger.debug("[popout-chat] hub destroy failed", exc_info=True)
                _hub_window = None
            return {"ok": True}
        except Exception:
            logger.exception("popout_chat failed")
            return {"ok": False}

    def set_dark_titlebar(self, is_dark: bool = True):
        """Phase D-2a (2026-06-01): hub 라이트/다크 테마 시 OS 타이틀바 색 동기화.
        Win32 DWM DWMWA_USE_IMMERSIVE_DARK_MODE 토글. hub JS 테마 토글이 호출.
        Win11/Win10 2004+ = attr 20, 옛 빌드 = 19. SWP_FRAMECHANGED 로 즉시 리페인트."""
        try:
            import ctypes
            hwnd = _find_catchbox_hwnd()
            if not hwnd:
                return {"ok": False, "reason": "hwnd not found"}
            val = ctypes.c_int(1 if is_dark else 0)
            for attr in (20, 19):  # 20 먼저, 실패(비-0 HRESULT) 시 19
                res = ctypes.windll.dwmapi.DwmSetWindowAttribute(
                    hwnd, attr, ctypes.byref(val), ctypes.sizeof(val)
                )
                if res == 0:
                    break
            # 타이틀바 즉시 리페인트 (SWP_NOSIZE|NOMOVE|NOZORDER|FRAMECHANGED)
            ctypes.windll.user32.SetWindowPos(
                hwnd, 0, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0004 | 0x0020
            )
            return {"ok": True, "is_dark": bool(is_dark)}
        except Exception as e:
            logger.debug(f"[titlebar] set_dark_titlebar failed: {e}")
            return {"ok": False}


_v4_bridge = _V4WindowBridge()


# 2026-05-21 (Phase 2): pywebview drop / picker 에서 받은 path 를 백엔드로 전달.
def _submit_paths_to_backend(paths: list) -> dict:
    """우리 로컬 FastAPI 의 /api/pc-to-mobile/drop-paths 에 POST.
    pywebview 핸들러는 동기적이라 백엔드 호출도 urllib 동기 방식 사용."""
    if not paths:
        return {"success": False, "error": "no paths"}
    try:
        import json as _json
        import urllib.request as _urlreq
        port = getattr(app_state, "port", None) or 8080
        url = f"http://127.0.0.1:{port}/api/pc-to-mobile/drop-paths"
        body = _json.dumps({"paths": list(paths)}).encode("utf-8")
        req = _urlreq.Request(
            url, data=body,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with _urlreq.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8", errors="replace")
            try:
                return _json.loads(raw)
            except Exception:
                return {"success": True, "raw": raw}
    except Exception as e:
        logger.exception("submit_paths_to_backend failed")
        return {"success": False, "error": str(e)}


def _extract_drop_paths(e) -> list:
    """pywebview drop event 의 dataTransfer.files 에서 디스크 경로만 뽑는 헬퍼."""
    dt = (e.get("dataTransfer") or {}) if isinstance(e, dict) else {}
    files = dt.get("files") or []
    paths = []
    for f in files:
        entry = f if isinstance(f, dict) else {}
        p = (entry.get("pywebviewFullPath") or "").strip()
        if p:
            paths.append(p)
    return paths



def _on_pywebview_drop(e):
    """pywebview 의 OS-level drop 이벤트 핸들러 (기본 — 채팅 모드).
    e['dataTransfer']['files'][i]['pywebviewFullPath'] 에서 _실제 디스크 경로_ 추출.
    브라우저 보안 우회 — 우리가 데스크탑 권한을 가졌으므로 OS 경로를 받을 수 있다."""
    try:
        logger.info(f"[drop] _on_pywebview_drop fired")
        paths = _extract_drop_paths(e)
        if not paths:
            logger.warning("[drop] no pywebviewFullPath in any file — WebView2 may not expose it")
            return
        logger.info(f"[drop] received {len(paths)} path(s) — submitting to backend (chat mode)")
        result = _submit_paths_to_backend(paths)
        logger.info(f"[drop] backend response: {result}")
    except Exception:
        logger.exception("on_pywebview_drop failed")



def _open_files_in_hub(files: list) -> list:
    """🔗 2026-06-18 드롭/연결된 _파일_ 을 C안으로 인덱싱(등록폴더 밖=받은함 복사 / 안=그대로)하고
    뷰어용 아이템 목록을 반환. /api/main/open-file 호출(파일당 1회)."""
    import json as _json, urllib.request as _urlreq
    port = getattr(app_state, "port", None) or 8000
    items = []
    for fp in files:
        try:
            body = _json.dumps({"path": str(fp)}).encode("utf-8")
            req = _urlreq.Request(f"http://127.0.0.1:{port}/api/main/open-file",
                                  data=body, headers={"Content-Type": "application/json"}, method="POST")
            with _urlreq.urlopen(req, timeout=60) as resp:
                r = _json.loads(resp.read().decode("utf-8", errors="replace"))
            if r.get("ok") and r.get("item"):
                items.append(r["item"])
            else:
                logger.warning("[open] resolve failed %s: %s", fp, (r or {}).get("error"))
        except Exception:
            logger.exception("[open] file open request failed: %s", fp)
    return items


# 🔗 2026-06-19 Slice 2b: 탐색기 더블클릭(--open) → resolve(C안) → hub 창 소환 → cbxOpenFile.
def _drain_open_files(window) -> None:
    """open_file_queue(resolve된 아이템들)를 hub 창에 cbxOpenFile 로 전달. 창 로드 후 호출."""
    try:
        items = app_state.open_file_queue
        if not items:
            return
        # 🔵 /main 로드 완료(cbxOpenFile 정의)됐을 때만 드레인. 스플래시 로드 단계면 큐 _보존_ →
        #   standby에서 창 생성 시 스플래시 loaded가 큐를 비워 '첫화면만 뜨던' 버그 방지.
        try:
            ready = bool(window.evaluate_js("!!window.cbxOpenFile"))
        except Exception:
            ready = False
        if not ready:
            logger.debug("[open] cbxOpenFile 미정의(스플래시) — 큐 보존")
            return
        app_state.open_file_queue = []
        import json as _json
        for it in items:
            try:
                window.evaluate_js("window.cbxOpenFile && window.cbxOpenFile(" + _json.dumps(it) + ")")
            except Exception:
                logger.debug("[open] cbxOpenFile eval 실패", exc_info=True)
        logger.info("[open] drained %d item(s)", len(items))
    except Exception:
        logger.debug("[open] drain 실패", exc_info=True)


def _drain_when_ready(window, tries: int = 30) -> None:
    """🔵 cbxOpenFile(ES 모듈) 가 _async 로드_ 라 document loaded 시점엔 미정의일 수 있음 →
    정의될 때까지 0.15s 간격 폴링 후 드레인(standby 새 창 '첫화면만 뜨던' 버그 fix)."""
    def _poll(n: int = tries):
        try:
            # cbxReady = 초기 뷰 마운트 완료(bootstrap) → 이후 cbxOpenFile 의 fullscreen 전환이 grid에 안 덮임.
            ready = bool(window.evaluate_js("!!(window.cbxOpenFile && window.cbxReady)"))
        except Exception:
            ready = False
        if ready:
            _drain_open_files(window)
        elif n > 0 and app_state.open_file_queue:
            threading.Timer(0.15, _poll, args=(n - 1,)).start()
    _poll()


def _request_open_path(path: str) -> None:
    """path 를 /main/open-file 로 resolve(C안) → 큐 적재 → hub 창 소환(_tray_show_window 패턴) → 드레인.
    별도 스레드에서 호출(IPC 응답 비차단). resolve(HTTP)·창 소환 포함."""
    try:
        items = _open_files_in_hub([path])
    except Exception:
        logger.exception("[open] resolve 실패: %s", path); return
    if not items:
        logger.warning("[open] resolve 결과 없음: %s", path); return
    try:
        app_state.open_file_queue.extend(items)
    except Exception:
        return
    # 🔴 이 함수는 uvicorn 스레드(콜백)에서 호출 → create_window/restore _직접_ 금지(검정/무반응 원인).
    #   채팅 도착 패턴 미러: hub 살아있으면 evaluate_js 먼저 → 검증된 _tray_show_window 로 앞으로 /
    #   standby·닫힘이면 open_request 로 _슈퍼바이저(메인스레드)_ 에 창 생성 위임 → _on_loaded 드레인.
    try:
        import webview
        hub_alive = _hub_window is not None and _hub_window in list(webview.windows)
    except Exception:
        hub_alive = False
    if hub_alive:
        # 🔴 최소화 중 문서 렌더 = WebView2 GPU 합성 안 됨 → 검정. 그래서 _먼저 복원(보이게)_ →
        #   repaint nudge(리사이즈 1px) → _보인 뒤_ 드레인(파일 열기). 시각화 후 열어야 검정 0.
        try:
            _hub_window.restore(); _hub_window.show()
        except Exception:
            logger.debug("[open] restore 실패", exc_info=True)

        def _delayed_open():
            try:
                time.sleep(0.45)   # 복원·합성 안정화 대기
                try:
                    w = getattr(_hub_window, "width", None)
                    h = getattr(_hub_window, "height", None)
                    if w and h:
                        _hub_window.resize(int(w), int(h) + 1)   # repaint nudge
                        _hub_window.resize(int(w), int(h))
                except Exception:
                    pass
                _drain_open_files(_hub_window)
            except Exception:
                logger.debug("[open] delayed drain 실패", exc_info=True)
        threading.Thread(target=_delayed_open, name="open-delayed-drain", daemon=True).start()
        return
    app_state.open_target = "hub"             # standby → 슈퍼바이저가 메인스레드에서 hub 생성
    app_state.open_request.set()


def _on_open_file_request(path: str) -> None:
    """native_notify 콜백(백엔드 스레드) — 즉시 반환 위해 스레드로 위임."""
    threading.Thread(target=_request_open_path, args=(path,), name="open-file-req", daemon=True).start()


def _submit_paths_to_hub(paths: list) -> dict:
    """HUB 드롭 — 파일 드롭 = _뷰어로 열기_(채팅 아님). 폴더 = 라이브러리 출처 등록(/main/drop-add, 복사 0).
    🆕 2026-06-21 파일 = /main/open-file → _뷰어 전용(ephemeral)_: 외부 파일은 복사·인덱싱 0, 경로로 바로 봄
       (사진정리 안 흐트러뜨림). '받은파일함에 담기'로만 정식 추가. 채팅 드롭은 채팅 iframe 별도 처리."""
    import os as _os
    if not paths:
        return {"ok": False, "error": "no_paths"}
    folders, files = [], []
    for p in paths:
        try:
            if _os.path.isdir(str(p)):
                folders.append(p)
            else:
                files.append(p)
        except Exception:
            files.append(p)
    parts = []
    if folders:
        try:
            import json as _json
            import urllib.request as _urlreq
            port = getattr(app_state, "port", None) or 8000
            url = f"http://127.0.0.1:{port}/api/main/drop-add"
            body = _json.dumps({"paths": list(folders)}).encode("utf-8")
            req = _urlreq.Request(url, data=body,
                                  headers={"Content-Type": "application/json"}, method="POST")
            with _urlreq.urlopen(req, timeout=120) as resp:
                r = _json.loads(resp.read().decode("utf-8", errors="replace"))
            if r.get("message"):
                parts.append(r["message"])
        except Exception:
            logger.exception("[drop-hub] folder submit failed")
            parts.append("폴더 추가 실패")
    open_items = []
    if files:
        open_items = _open_files_in_hub(files)   # 🔗 C안: 받은함 복사(밖)/그대로(안) → 인덱싱 → 뷰어
        if open_items:
            parts.append(f"파일 {len(open_items)}개 열기")
        else:
            parts.append("파일 열기 실패")
    return {"ok": True, "open_items": open_items,
            "message": " · ".join(parts) or "추가할 항목이 없어요"}


_last_hub_drop = {"key": None, "ts": 0.0}  # 🔴 동일 드롭 다중 발화 디바운스


def _bind_hub_drop_handler(window) -> None:
    """HUB(/main) 창에 OS-level drop 핸들러 바인딩 — 검증된 _extract_drop_paths 재사용.
    파일/폴더 떨어뜨리면 라이브러리에 추가(path-only) 후 격자 갱신. (2026-06-03)

    🔴 2026-06-12 v2: events.loaded 가 _메인 + 채팅 iframe 로드_ 로 여러 번 발화 → += 로
       핸들러가 누적되면 드롭 1번에 제출 N번(버블 N개). v1 의 -= 멱등은 실패(window.dom.
       document.events 가 접근마다 새 컨테이너라 ref 제거 no-op). → 이중 방어:
         (a) JS 플래그(window.__cbxHubDropBound)로 _document 당 1회만_ 바인딩.
             플래그는 top-document 에 살아 iframe 로드로 loaded 또 떠도 재바인딩 안 함.
             네비게이션(새 document)이면 플래그도 리셋 → 정상 재바인딩.
         (b) 핸들러에서 동일 paths 1초 내 재진입 디바운스 — 잔여 다중 발화 최종 차단."""
    if window is None:
        return
    try:
        # (a) 이미 이 document 에 바인딩됐으면 skip.
        try:
            if window.evaluate_js("!!window.__cbxHubDropBound"):
                return
        except Exception:
            pass
        from webview.dom import DOMEventHandler

        def _handler(e):
            try:
                paths = _extract_drop_paths(e)
                if not paths:
                    logger.warning("[drop-hub] no pywebviewFullPath in drop")
                    return
                # (b) 동일 드롭 다중 발화 디바운스 — 같은 paths 가 1초 내 재진입이면 무시.
                import time as _t
                key = tuple(sorted(paths))
                now = _t.time()
                if _last_hub_drop["key"] == key and (now - _last_hub_drop["ts"]) < 1.0:
                    logger.debug("[drop-hub] 중복 드롭 무시 (multi-fire)")
                    return
                _last_hub_drop["key"] = key
                _last_hub_drop["ts"] = now
                # 🔗 2026-06-18 (사용자 결정): _채팅 뷰_ 에 드롭 = 기존처럼 채팅 첨부("채팅에서만 채팅").
                #   그 외 뷰(사진/영상/문서/장소 등) = 뷰어로 _열기_(C안). __cbxHubView 로 판별.
                cur_view = ""
                try:
                    cur_view = window.evaluate_js("window.__cbxHubView || ''") or ""
                except Exception:
                    pass
                if cur_view == "chat":
                    _submit_paths_to_backend(paths)   # 채팅 참조(local_path) + 폰 전송 — 복사 0(기존 동작)
                    try:
                        window.evaluate_js("window.cbxShowChat && window.cbxShowChat()")
                    except Exception:
                        pass
                    logger.info("[drop-hub] %d path(s) → 채팅 뷰 첨부", len(paths))
                    return
                # 폴더 = 내 박스 출처 등록 / 파일 = open-file(C안). (_submit_paths_to_hub 가 분기)
                res = _submit_paths_to_hub(paths)
                logger.info("[drop-hub] %d path(s) %s", len(paths), res)
                try:
                    import json as _json
                    open_items = (res or {}).get("open_items") or []
                    if open_items:
                        # 🔗 2026-06-19 드롭=뷰어: _먼저 즉시 열고_ → 격자 갱신은 그 뒤(열기 지연 제거).
                        # 🆕 2026-06-21 드롭한 파일 _전부_ 열기(문서=탭 누적). 미디어는 순서대로(마지막 풀스크린).
                        for _oi in open_items:
                            window.evaluate_js("window.cbxOpenFile && window.cbxOpenFile("
                                               + _json.dumps(_oi) + ")")
                        # 🆕 2026-06-21 ephemeral(복사·인덱싱 0)만이면 rescan 불필요 — 라이브러리 안 변함(가볍게).
                        #   받은함 복사된 항목(오디오 등)이 하나라도 있으면 그때만 격자 갱신.
                        if any(not (_oi or {}).get("ephemeral") for _oi in open_items):
                            window.evaluate_js("window.cbxArrivalFlush && window.cbxArrivalFlush()")
                    else:
                        # 폴더 등록만 등 = 격자 갱신 + 결과 토스트(시각 피드백).
                        window.evaluate_js("window.cbxArrivalFlush && window.cbxArrivalFlush()")
                        msg = (res or {}).get("message") or ""
                        if msg:
                            window.evaluate_js("window.cbxToast && window.cbxToast(" + _json.dumps(msg) + ")")
                except Exception:
                    logger.debug("[drop-hub] refresh js failed", exc_info=True)
            except Exception:
                logger.exception("[drop-hub] handler failed")

        window.dom.document.events.drop += DOMEventHandler(_handler, True, True)
        try:
            window.evaluate_js("window.__cbxHubDropBound = true")
        except Exception:
            pass
        logger.debug("[drop] hub drop handler registered (/main)")
    except ImportError as e:
        logger.error("[drop] webview.dom import failed: %s", e)
    except Exception:
        logger.exception("[drop] hub bind failed")



def _bind_pywebview_dom_drop_handlers(window) -> None:
    """현재 로드된 document 에 drop 핸들러 바인딩 — 채팅 모드(드롭 → 채팅 첨부).

    🔴 2026-06-12: 옛 split_mode(액션시트) 분기 제거 — 우클릭 공유 폐기로 actsheet 핸들러 삭제.

    2026-05-21 (Phase 2.1, 외부 검수 통합):
      - dragover 는 _JS 사이드_ preventDefault 로 충분. Python 으로 바인딩 시
        매 frame IPC 직렬화 발생 → 큐 폭주 → drop 이벤트까지 막힘 (Gemini 검수).
      - 재바인딩 필요: webview.start 시점엔 splash document, load_url 후엔 앱
        document 로 _교체_ — splash 에 묶인 핸들러는 사라진다 (ChatGPT Codex 검수).
        events.loaded 마다 이 함수를 다시 호출해 새 document 에 부착.
    """
    if window is None:
        return
    try:
        from webview.dom import DOMEventHandler
        window.dom.document.events.drop += DOMEventHandler(_on_pywebview_drop, True, True)
        logger.debug("[drop] pywebview DOM drop handler registered (chat)")
    except ImportError as e:
        logger.error(f"[drop] ❌ webview.dom import failed — pywebview version may not support DOMEventHandler: {e}")
    except Exception:
        logger.exception("[drop] ❌ bind drop handler failed")


def _bind_pywebview_dom():
    """webview.start(func=...) 가 별도 thread 에서 _인자 없이_ 호출.
    초기 (splash) document 에 한 번 등록 — 이후 events.loaded 에서 매 load 마다 재바인딩.
    2026-06-03: primary 창 = HUB(/main) → hub drop 핸들러(라이브러리 추가)."""
    window = getattr(app_state, "webview_window", None)
    if window is None:
        logger.error("[drop] ❌ bind: app_state.webview_window is None — create_window 가 아직 안 끝났음")
        return
    _bind_hub_drop_handler(window)


# 로드 완료 후 주입할 JS:
#   (1) win-btn 요소에 onclick 바인딩 (X/─/▢)
#   (2) 프레임리스 창 엣지 리사이즈 핸들 주입 (pywebview 제약 우회)
_V4_BIND_JS = r"""
(function(){
  var closeBtn = document.querySelector('.win-btn.close');
  var minBtn   = document.querySelector('.win-btn.expand[title="최소화"]');
  var maxBtn   = document.querySelector('.win-btn.expand[title="최대화"]');
  function safeCall(fn){
    try {
      if (window.pywebview && window.pywebview.api && window.pywebview.api[fn]) {
        window.pywebview.api[fn]();
      } else {
        console.warn('[v4] pywebview.api.' + fn + ' unavailable');
      }
    } catch(e) { console.warn('bridge', fn, e); }
  }
  if (closeBtn) closeBtn.addEventListener('click', function(){ safeCall('close'); });
  if (minBtn)   minBtn.addEventListener('click', function(){ safeCall('minimize'); });
  if (maxBtn)   maxBtn.addEventListener('click', function(){ safeCall('toggle_maximize'); });
  console.log('[v4] window control bridge bound');

  /* ===================================================================
     Stage 5-H (2026-04-19): 엣지 리사이즈 핸들.
     pywebview frameless=True 는 Windows 에서 엣지 드래그 리사이즈를
     지원하지 않음 → JS 로 8방향 핸들을 주입하고, mousedown+screenXY delta
     를 계산해 pywebview.api.resize_and_move(x,y,w,h) 에 물리 픽셀로 전달.
     =================================================================== */
  if (!document.getElementById('__cm_resize_style')) {
    var st = document.createElement('style');
    st.id = '__cm_resize_style';
    st.textContent = [
      // Phase 6-D9-q (2026-05-25):
      //   - background transparent → rgba(0,0,0,0.01) — Gemini: Chromium 이
      //     "완전 투명" 요소는 hit-test 무시할 수 있음. 1% alpha 로 hit 보장.
      //   - pointer-events:auto / user-select:none / touch-action:none — ChatGPT 권장.
      //   - 두께 5→8px, corner 10→14px — 가장자리 hit area 넉넉히.
      '.cm-rz{position:fixed;z-index:2147483646;-webkit-app-region:no-drag;background:rgba(0,0,0,0.01);pointer-events:auto;user-select:none;touch-action:none}',
      '.cm-rz.n{top:0;left:14px;right:14px;height:8px;cursor:ns-resize}',
      '.cm-rz.s{bottom:0;left:14px;right:14px;height:8px;cursor:ns-resize}',
      '.cm-rz.w{top:14px;bottom:14px;left:0;width:8px;cursor:ew-resize}',
      '.cm-rz.e{top:14px;bottom:14px;right:0;width:8px;cursor:ew-resize}',
      '.cm-rz.nw{top:0;left:0;width:14px;height:14px;cursor:nwse-resize}',
      '.cm-rz.ne{top:0;right:0;width:14px;height:14px;cursor:nesw-resize}',
      '.cm-rz.sw{bottom:0;left:0;width:14px;height:14px;cursor:nesw-resize}',
      '.cm-rz.se{bottom:0;right:0;width:14px;height:14px;cursor:nwse-resize}',
      /* 드래그 중에 iframe/webview 이벤트 가로채기용 투명 전체 덮개 */
      '.cm-rz-capture{position:fixed;inset:0;z-index:2147483647;background:transparent;cursor:inherit}'
    ].join('\n');
    document.head.appendChild(st);
  }
  ['n','s','w','e','nw','ne','sw','se'].forEach(function(dir){
    if (document.querySelector('.cm-rz.' + dir.split(' ').join('.'))) return;
    var d = document.createElement('div');
    d.className = 'cm-rz ' + dir;
    d.setAttribute('data-rz', dir);
    document.body.appendChild(d);
  });

  var MIN_W = 480, MIN_H = 360;   // logical
  var drag = null;                // {dir, sx, sy, g:{x,y,w,h,scale}}
  var capture = null;             // full-screen overlay during drag

  function bridgeCall(fn, args){
    try {
      if (window.pywebview && window.pywebview.api && window.pywebview.api[fn]) {
        return window.pywebview.api[fn].apply(null, args || []);
      }
    } catch(_) {}
    return Promise.resolve(null);
  }

  function onDown(e){
    var el = e.target;
    if (!el || !el.classList || !el.classList.contains('cm-rz')) return;
    var dir = el.getAttribute('data-rz');
    if (!dir) return;
    e.preventDefault(); e.stopPropagation();
    bridgeCall('get_geometry').then(function(g){
      if (!g) return;
      drag = {dir: dir, sx: e.screenX, sy: e.screenY, g: g};
      // 전체 화면 덮개 — 커서 유지 + iframe/webview 이벤트 캡쳐
      capture = document.createElement('div');
      capture.className = 'cm-rz-capture';
      var cur = getComputedStyle(el).cursor;
      capture.style.cursor = cur;
      document.body.appendChild(capture);
    });
  }

  var pending = null;
  var raf = 0;
  function onMove(e){
    if (!drag) return;
    var dx = e.screenX - drag.sx;
    var dy = e.screenY - drag.sy;
    var g = drag.g;
    var sc = g.scale || 1.0;
    // 물리 픽셀 기준으로 새 geometry 계산
    var nx = g.x, ny = g.y, nw = g.w, nh = g.h;
    var d = drag.dir;
    if (d.indexOf('e') !== -1)  { nw = g.w + dx; }
    if (d.indexOf('w') !== -1)  { nx = g.x + dx; nw = g.w - dx; }
    if (d.indexOf('s') !== -1)  { nh = g.h + dy; }
    if (d.indexOf('n') !== -1)  { ny = g.y + dy; nh = g.h - dy; }
    // min 치수 clamp (물리)
    var minW = Math.floor(MIN_W * sc);
    var minH = Math.floor(MIN_H * sc);
    if (nw < minW) {
      if (d.indexOf('w') !== -1) nx = g.x + (g.w - minW);
      nw = minW;
    }
    if (nh < minH) {
      if (d.indexOf('n') !== -1) ny = g.y + (g.h - minH);
      nh = minH;
    }
    pending = {x: nx, y: ny, w: nw, h: nh};
    if (!raf) {
      raf = requestAnimationFrame(function(){
        raf = 0;
        if (!pending || !drag) return;
        var p = pending; pending = null;
        bridgeCall('resize_and_move', [p.x, p.y, p.w, p.h]);
      });
    }
  }

  function onUp(){
    if (!drag) return;
    drag = null;
    if (capture && capture.parentNode) capture.parentNode.removeChild(capture);
    capture = null;
    if (raf) { cancelAnimationFrame(raf); raf = 0; }
    pending = null;
  }

  document.addEventListener('mousedown', onDown, true);
  document.addEventListener('mousemove', onMove, true);
  document.addEventListener('mouseup',   onUp,   true);
  // Phase 6-D9-q (2026-05-25, ChatGPT): location 과 핸들 개수 함께 로그.
  //   splash vs tray-view 페이지 구분 + .cm-rz 8개 모두 들어갔는지 검증.
  console.log('[v4] edge resize handles bound', location.href,
              'count=' + document.querySelectorAll('.cm-rz').length);
})();
"""

# ---------------------------------------------------------------------------
# FastAPI application factory
# ---------------------------------------------------------------------------

def create_app():
    """Create and configure the FastAPI application."""
    from fastapi import FastAPI, Request
    from fastapi.staticfiles import StaticFiles
    from fastapi.responses import FileResponse, RedirectResponse
    from contextlib import asynccontextmanager
    from backend.api import router as api_router

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        # v4.11.12 (2026-04-25): 트레이 스레드(pystray) 에서 config 가 바뀌었을 때
        #   WS 로 프런트엔드에 알리기 위해 메인 asyncio 루프 참조를 AppState 에 보관.
        #   run_coroutine_threadsafe 대상.
        try:
            import asyncio as _aio_main
            app_state._main_loop = _aio_main.get_running_loop()
        except Exception:
            app_state._main_loop = None

        # 📊 광고 효율 측정 — install_id + 생애주기 핑(install/first_run/live). 비차단(자체 스레드+재시도 큐).
        #   base URL(config 'tracking_base_url') 미설정이면 install_id 발급·미러만 하고 핑은 보류.
        try:
            from backend import tracking as _tracking
            from backend.updater import CURRENT_VERSION as _CBX_VER
            _tracking.init(app_state.data_dir, app_state.config, _CBX_VER)
        except Exception:
            logger.debug("[tracking] init 호출 실패(무시)", exc_info=True)

        # ── V5 (2026-04-26): per-user 토큰 + access keys 모델 ────────
        # 부팅 시점에 1회 마이그레이션 (catchbox_shares.json → catchbox_share.json),
        # 그 후 ShareStoreV5 싱글톤 생성. 동기 처리 — 매우 빠름 (수~수십 ms).
        # 실패시 raise — 공유 시스템이 동작 불가하므로 부팅 중단.
        try:
            from backend.share_store_v5 import ShareStoreV5
            from pathlib import Path as _Path
            _data_dir = _Path(app_state.data_dir)
            mig_v5 = ShareStoreV5.migrate_from_v4(_data_dir)
            if mig_v5.get("migrated"):
                logger.info(f"[V5] migration: {mig_v5}")
            app_state._share_v5 = ShareStoreV5(_data_dir)
            logger.info(
                f"[V5] share store ready: user_token={app_state._share_v5.user_token} "
                f"links={len(app_state._share_v5.list_links())}"
            )

            # 2026-05-11 PR-3: box 메타(도어락·클라우드 URL) 변경 시 KV 자동 push.
            # 백그라운드 스레드로 분리 — store lock 보유 중에 HTTP 호출 안 하도록.
            def _on_box_changed(_store):
                import threading
                def _push():
                    try:
                        from backend.cloudflare_kv import push_all_active_shares_sync
                        push_all_active_shares_sync(app_state)
                    except Exception:
                        logger.debug("[V5] on_box_changed KV push failed", exc_info=True)
                threading.Thread(target=_push, daemon=True, name="kv-push-box").start()
            app_state._share_v5.add_box_listener(_on_box_changed)
        except Exception as e:
            logger.error(f"[V5] share store init failed: {e}", exc_info=True)
            raise

        # ── Prewarm Queue _폐기_ (2026-05-30, ChatGPT + Gemini 자문 일치) ──
        # 옛 (930a98e B+G) prewarm SQLite + 상주 worker 폐기.
        # 사용자 본질 비판: "왜 모든 사용자가 PC 부담 겪어야 하나?
        #   1년에 1번 공유하는 사람도, 자기만족만 하는 사람도, 영상 없는
        #   폴더 공유하는 사람도 모두 prewarm 4 워커 CPU/disk 부담."
        # AI 자문 합의: "구글포토도 못 하는 걸 개인 PC 가 다 하려는 환상."
        # 새 정책: on-demand 캐시 (data/share_cache/) 만으로 충분.
        #   링크 생성 시 무거운 작업 0건. 게스트 진입 시 필요한 thumb 만 생성.
        # enqueue_for_share_create / enqueue_for_album_entry / note_upload_activity
        # 호출은 모두 getattr(state, "_prewarm", None) is None 자동 skip.
        app_state._prewarm = None

        # ── v1 로컬 허브 (2026-06-01): SQLite 인덱스 init + 기본 source 등록 ──
        #   Phase B 배선 — 딱 2가지만:
        #     1. hub_index(SQLite) 생성 → app_state._hub_index 에 보관
        #     2. 받은파일함 + 나와의 채팅을 기본 source 로 등록 (멱등)
        #   ⚠️ 스캔/WS/API 는 _다음 칸_ — 여기 욱여넣지 말 것 (2026-06-01 단계별 원칙).
        try:
            from backend.hub_index import get_hub_index
            from backend.hub_sources import register_default_sources
            app_state._hub_index = get_hub_index(app_state.data_dir)
            logger.info(f"[hub] index ready: {app_state._hub_index.db_path}")
            regd = register_default_sources(app_state._hub_index)
            logger.info(f"[hub] default sources registered: {len(regd)}")

            # 🆕 2026-06-16: 설치 직후 1회 — 윈도우 기본 라이브러리(사진/동영상/음악/문서)를
            #   허브 소스로 자동 등록(참조만). 아래 부팅 스캔이 그대로 인덱싱 → 설치 즉시 '내 사진관'.
            try:
                from backend.hub_sources import seed_library_sources
                seeded = seed_library_sources(app_state._hub_index, app_state.config)
                if seeded:
                    logger.info(f"[hub] 기본 라이브러리 첫 등록: {[s['label'] for s in seeded]}")
            except Exception as e:
                logger.warning(f"[hub] 라이브러리 시드 실패: {e}")

            # 등록된 source 를 백그라운드 1회 스캔 → items 채우기.
            #   LAZY: 메타만(파일 안 엶, ~0.04s/수십개). UI 안 막게 데몬 스레드.
            #   증분: 이미 있는 파일 건너뜀, 사라진 파일 인덱스에서 제거.
            #   ⚠️ 감시 데몬 아님 — 부팅 시 1회만. 이후는 새로고침/재부팅 시 재스캔(다음 칸).
            def _hub_boot_scan():
                try:
                    from backend.hub_scan import scan_source
                    hi = app_state._hub_index
                    from pathlib import Path as _P
                    # 🆕 2026-06-17: 스캔 _전_ 드라이브 문자 화해 — 같은 외장하드가 다른 문자(D→E)로
                    #   다시 꽂혔으면 경로만 교체(id·캐시 보존). 안 하면 옛 D:\ 행이 prune→새 E:\ 행 재색인
                    #   →6,000장 재굽기. 연결된 소스 일련번호도 여기서 채워 둠.
                    try:
                        from backend.hub_sources import reconcile_drive_letters
                        _rm = reconcile_drive_letters(hi)
                        if _rm:
                            logger.info(f"[hub] 드라이브 문자 화해: {_rm}개 소스 remap")
                    except Exception as e:
                        logger.warning(f"[hub] 드라이브 문자 화해 실패: {e}")
                    for s in hi.get_sources():
                        try:
                            # 🔴 2026-06-16: 외장하드 분리 등 도달불가 source 는 _스캔 자체를 건너뜀_.
                            #   (scan_source 가 내부적으로도 prune 을 막지만, 빈 스캔 자체가 무의미)
                            if not _P(s["path"]).is_dir():
                                logger.info(f"[hub] boot scan #{s['id']} {s.get('label')}: 도달불가(드라이브 분리?) → 보존")
                                continue
                            r = scan_source(hi, s["id"], s["path"])
                            logger.info(f"[hub] boot scan #{s['id']} {s.get('label')}: {r}")
                        except Exception as e:
                            logger.warning(f"[hub] boot scan #{s['id']} failed: {e}")
                    try:
                        _nd = hi.remove_dotfiles()   # 🆕 숨김/임시(. 시작) 정크 항목 정리(.temp 등 → ffmpeg 실패 방지)
                        if _nd:
                            logger.info(f"[scan] 숨김/임시 항목 {_nd}개 정리")
                    except Exception:
                        logger.debug("[scan] dotfile 정리 실패", exc_info=True)
                    # 🆕 2026-06-18: 스캔 정책 도입 전 들어온 시스템 정크 doc/other 행 _1회_ 정리
                    #   (무확장자·.tmp/.bak/.log 등이 문서 메뉴 도배 → 인덱스 행만 제거, 원본 불변).
                    #   부팅당 1회 (build 는 data/ 와이프라 새 스캔이 정책 적용 → 잔존 0; 실사용자만 의미).
                    global _JUNK_PRUNED_ONCE
                    if not _JUNK_PRUNED_ONCE:
                        _JUNK_PRUNED_ONCE = True
                        try:
                            _pj = hi.prune_junk_docs()
                            if _pj:
                                logger.info(f"[scan] 문서 정크 인덱스 {_pj}개 정리(파일 불변)")
                        except Exception:
                            logger.debug("[scan] junk doc 정리 실패", exc_info=True)
                    try:
                        hi.mark_live_videos()   # 🆕 라이브포토 .mov 페어 숨김(정지컷만 표시)
                    except Exception:
                        logger.debug("[live] mark_live_videos 실패", exc_info=True)
                    # 🔴 2026-06-13 P0-2: 무거운 후작업 _직렬 + 우선순위 재정렬_. 옛 순서(EXIF전량→클립
                    #   →썸네일)는 썸네일이 ~46분 뒤로 밀렸음. 새 순서: ①사진EXIF(촬영일/치수=정렬 enabler,
                    #   가벼움) → ②썸네일(보이는 화면 즉시) → ③영상/오디오EXIF(mpv probe, 무거움) →
                    #   ④HEVC 클립(가장 무거움). 한 스레드 순차 실행 = 디스크 경합 없음. 파일당 1회·다음
                    #   실행부턴 재작업 0(exif_scanned 마커)·생성 시만 양보·전송중 대기·종료 시 중단.
                    _stop = lambda: app_state.shutdown_event.is_set()
                    from backend.api_main import is_idle as _is_idle   # 🔴 P0-3: 사용자 활동 중 양보
                    _idle = lambda: _is_idle(app_state)
                    try:   # ① 사진 EXIF — 촬영일/해상도 (타임라인 정렬 enabler, 가벼움, idle 무관 계속)
                        from backend.exif_backfill import run_exif_backfill
                        run_exif_backfill(hi, types=("photo",), stop_check=_stop)
                    except Exception:
                        logger.debug("[exif] photo backfill error", exc_info=True)
                    try:   # ② 영상·음악 정보 정리 (EXIF) — 재생시간/코덱/해상도/촬영일. _가벼움_ →
                        #   2026-06-17 사용자 요청: 무거운 미리보기보다 _먼저_ 끝내 영상 정렬·길이·HEVC판정을
                        #   빨리 확보. (그리드는 on-demand 라 미리보기 순서 늦춰도 화면엔 손해 0.)
                        from backend.exif_backfill import run_exif_backfill
                        run_exif_backfill(hi, types=("video", "audio"), stop_check=_stop, idle_check=_idle)
                    except Exception:
                        logger.debug("[exif] av backfill error", exc_info=True)
                    try:   # ③ 장소 지명 역지오코딩 (place_key당 1회 캐시) — EXIF(GPS) 끝나면 _바로_ 장소부터.
                        #   🔴 2026-06-17 사용자: 무거운 미리보기 뒤로 밀려 장소 정리가 한참 안 됨(재시작해야 시작)
                        #   → EXIF 직후(미리보기 _앞_)로 올림. 가볍고 EXIF의 GPS만 있으면 되니 먼저 끝낸다.
                        from backend.geocode_backfill import run_geocode_backfill
                        run_geocode_backfill(hi, enabled=app_state.config.get("location_enabled", True),
                                             stop_check=_stop)
                    except Exception:
                        logger.debug("[geocode] backfill error", exc_info=True)
                    try:   # ④ 사진 썸네일 prewarm — _이미지만_(PIL, 12워커 쾌적). 🔴 2026-06-18: 영상
                        #   포스터/클립 ffmpeg 를 _뒤로_ 완전히 빼서, 부팅 직후 이미지 굽기에 ffmpeg 가
                        #   끼어들어 버벅이던 것 제거(사용자: "이미지 12워커는 잘되는데 ffmpeg 가 범인").
                        from backend.thumb_prewarm import run_thumb_prewarm
                        from backend.api_mobile_chat import arrival_in_progress
                        run_thumb_prewarm(
                            hi, app_state.data_dir,
                            stop_check=_stop,
                            arrival_check=lambda: arrival_in_progress(app_state),
                            idle_check=_idle,
                            which="thumb",
                        )
                    except Exception:
                        logger.debug("[thumb] prewarm error", exc_info=True)
                    try:   # ④-b 사진 2048 프리뷰 — 🔴 작은 썸 _전부_ 끝난 뒤(thumb 패스 완료 후) 시작.
                        #   부팅에도 프리뷰 백그라운드 패스 추가(rescan 과 일관) → 외장하드 분리 시 풀스크린도
                        #   고화질 감상 가능. 작은 썸이 최우선이라 _이 다음_ 에 옴(2026-06-20 사용자 요청).
                        from backend.thumb_prewarm import run_thumb_prewarm as _rtp_pv
                        from backend.api_mobile_chat import arrival_in_progress as _aip_pv
                        _rtp_pv(
                            hi, app_state.data_dir,
                            stop_check=_stop,
                            arrival_check=lambda: _aip_pv(app_state),
                            idle_check=_idle,
                            which="preview",
                        )
                    except Exception:
                        logger.debug("[preview] prewarm error", exc_info=True)
                    try:   # ⑤ 영상 포스터 prewarm(ffmpeg, 세마포어=1) — _사진 다 구운 뒤_ 시작.
                        from backend.thumb_prewarm import run_thumb_prewarm as _rtp
                        from backend.api_mobile_chat import arrival_in_progress as _aip
                        _rtp(
                            hi, app_state.data_dir,
                            stop_check=_stop,
                            arrival_check=lambda: _aip(app_state),
                            idle_check=_idle,
                            which="vthumb",
                        )
                    except Exception:
                        logger.debug("[vthumb] poster prewarm error", exc_info=True)
                    try:   # ⑥ HEVC 480p 5초 클립 — hover 캐시 히트용 (가장 무거움 → 맨 뒤)
                        from backend.exif_backfill import run_preview_pregen
                        from backend.api_mobile_chat import arrival_in_progress
                        run_preview_pregen(
                            hi, app_state.data_dir,
                            arrival_check=lambda: arrival_in_progress(app_state),
                            idle_check=_idle,
                        )
                    except Exception:
                        logger.debug("[preview] pregen error", exc_info=True)
                except Exception:
                    logger.debug("[hub] boot scan thread error", exc_info=True)
            import threading as _hub_th
            _hub_th.Thread(target=_hub_boot_scan, name="hub-boot-scan", daemon=True).start()

            # 🆕 2026-06-17 외장하드 감지 watcher — 새 드라이브가 _꽂히는 순간_(또는 최초 실행 시 이미
            #   꽂혀 있으면) 작업표시줄을 깜빡여 주의를 끈다(FlashWindowEx, 포커스는 안 뺏음). 프론트는
            #   /main/drive-candidates 폴링으로 "추가할래요?" 배너를 띄움 → 여기선 _알림_만 담당.
            #   비용: 4초마다 드라이브 문자 존재만 확인(싼 stat), 새 문자 등장 때만 미디어 스캔.
            def _flash_taskbar(times: int = 5):
                try:
                    import ctypes
                    from ctypes import wintypes
                    hwnd = _find_catchbox_hwnd()   # 🔴 창 제목이 'CatchBox'/'캐치박스' 둘 다라 폴백 헬퍼 재사용
                    if not hwnd:
                        return
                    class _FLASHWINFO(ctypes.Structure):
                        _fields_ = [("cbSize", wintypes.UINT), ("hwnd", wintypes.HWND),
                                    ("dwFlags", wintypes.DWORD), ("uCount", wintypes.UINT),
                                    ("dwTimeout", wintypes.DWORD)]
                    FLASHW_TRAY = 0x2
                    FLASHW_TIMERNOFG = 0xC   # 창이 전경에 올 때까지 깜빡
                    fi = _FLASHWINFO(ctypes.sizeof(_FLASHWINFO), hwnd,
                                     FLASHW_TRAY | FLASHW_TIMERNOFG, times, 0)
                    ctypes.windll.user32.FlashWindowEx(ctypes.byref(fi))
                except Exception:
                    logger.debug("[drive] flash 실패", exc_info=True)

            def _drive_watch():
                import os as _os
                import string as _string
                from backend.hub_sources import detect_drive_candidates
                def _mounted_non_sys():
                    sysd = (_os.environ.get("SystemDrive", "C:") or "C:").upper()
                    return {L for L in _string.ascii_uppercase
                            if _os.path.isdir(f"{L}:\\") and (L + ":").upper() != sysd}
                # 최초 실행: 이미 꽂힌 미등록 외장하드(미디어 있음)가 있으면 한 번 깜빡임.
                try:
                    if detect_drive_candidates(app_state._hub_index, app_state.config):
                        logger.info("[drive] 시작 시 미등록 외장하드 발견 → 작업표시줄 깜빡임")
                        _flash_taskbar()
                except Exception:
                    logger.debug("[drive] 시작 감지 실패", exc_info=True)
                prev = _mounted_non_sys()
                while not app_state.shutdown_event.is_set():
                    app_state.shutdown_event.wait(4.0)
                    if app_state.shutdown_event.is_set():
                        break
                    try:
                        cur = _mounted_non_sys()
                        if cur - prev:   # 새 드라이브 문자 등장(꽂힘) → 그때만 미디어 스캔
                            if detect_drive_candidates(app_state._hub_index, app_state.config):
                                logger.info(f"[drive] 새 외장하드 감지 → 깜빡임: {cur - prev}")
                                _flash_taskbar()
                        prev = cur
                    except Exception:
                        logger.debug("[drive] watch tick 오류", exc_info=True)
            _hub_th.Thread(target=_drive_watch, name="drive-watch", daemon=True).start()
        except Exception as e:
            logger.error(f"[hub] init failed: {e}", exc_info=True)

        # Phase 8 (2026-04-26): 절전 모드 차단 백그라운드 스레드 시작.
        # 공유 활성 중 PC sleep 시 게스트가 접속 못하므로 SetThreadExecutionState
        # 로 시스템 슬립 차단. settings.prevent_sleep_when_sharing 으로 사용자 제어.
        try:
            from backend.sleep_blocker import get_sleep_blocker
            get_sleep_blocker(app_state).start()
        except Exception as e:
            logger.warning(f"[V5] sleep_blocker start failed: {e}")

        # v1.0: 서버를 최대한 빨리 시작 — 무거운 초기화는 백그라운드 태스크로 이동
        async def _deferred_init():
            """서버 바인딩 후 백그라운드에서 실행되는 초기화 작업들."""
            # Cloudflare KV V5 동기화 (2026-04-26 — V5 모델로 전환).
            #    V5 정책:
            #      - KV 에는 user_token 1개만 영구 등록
            #      - 옛 V4 폴더 토큰들은 일괄 삭제 (V5 model 에선 access key 가 KV 안 씀)
            #      - access key 변경/추가/삭제는 PC 내부 처리 → KV 무관
            #    외부 URL 이 아직 준비 안 됐거나 sync 비활성이면 no-op.
            try:
                # 🔴 5-A (2026-06-04): 외부공유 OFF면 KV 동기화 자체가 무의미 → skip (외부 간섭 0).
                #   켤 때 토글 핸들러가 start_all→KV register 하므로 부팅 시 KV 손댈 필요 없음.
                if not bool(app_state.config.get("external_share_enabled", False)):
                    logger.info("[CF sync] 외부공유 OFF → V5 KV 동기화 skip")
                    return
                # 외부 URL 설정이 먼저 완료돼야 의미 있음 → 짧게 대기
                await _aio.sleep(3.0)
                from backend.cloudflare_kv import get_kv_sync
                kv_mgr = get_kv_sync(app_state)
                user_token = getattr(app_state._share_v5, "user_token", "")
                if user_token:
                    v5_kv = await kv_mgr.migrate_kv_to_v5(user_token)
                    logger.info(f"[CF sync] V5 KV migration: {v5_kv}")
                else:
                    logger.warning("[CF sync] V5 KV migration skipped: no user_token")
            except Exception as e:
                logger.debug(f"[CF sync] startup V5 KV sync skipped: {e}")

        import asyncio as _aio
        _aio.create_task(_deferred_init())

        yield

        # Shutdown
        logger.info("FastAPI shutting down.")
        # prewarm 폐기됨 (2026-05-30) — _prewarm 은 항상 None, stop 호출 불필요.

    app = FastAPI(title="캐치박스", version="1.0", lifespan=lifespan)

    # Stage 6-SEC (2026-04-20): LAN 전용 접근 게이트.
    #   외부 IP 에서 오는 요청 중 토큰 공유 / 정적 / 헬스체크 가 아닌 것은
    #   https://catchbox.co.kr 로 302 리다이렉트. 쓰기 권한이 있는
    #   /box, /mobile, /api/* 가 공인 IP 에 그대로 노출되던 보안 구멍 차단.
    from backend.middleware_lan_only import lan_only_middleware
    app.middleware("http")(lan_only_middleware)

    # API routes
    app.include_router(api_router, prefix="/api")

    # 2026-05-28 v1: /healthz — Cloudflare Worker PC alive probe 대상.
    #   (Worker probe 폐기됨 2026-05-30. /healthz 는 LAN/모니터링용으로 유지.)
    #   200 응답 = PC ON → PC IP 로 redirect. 응답 없음/timeout = PC OFF → /offline.
    #   middleware_lan_only.py 의 _EXTERNAL_ALLOW_PATTERNS 가 이미 /healthz 허용.
    @app.get("/healthz")
    async def healthz():
        return {"ok": True, "service": "catchbox"}

    # Phase C-1 v6 (2026-05-29): 공유 앨범 v6 진입 라우트 — _스텁만_.
    #   실제 핸들러는 아래 V5 게이트 분기 라우트 정의 후 통합 (Path B 통일).
    #   카톡 카드 URL = catchbox.co.kr/album/{token}?k={key} → Worker → PC IP redirect.

    # Phase 6-U33 (2026-05-26): v4 sub-router (api_v4*.py, 5/14~5/15 폐기) 영구 제거.
    #   옛 /api/v4/phone, /api/v4/box, /api/v4/tube, /api/v4/tv 라우트.
    #   현용 대체: /api/mobile/qrcode-info (QR), /api/v5/share/* (공유), /api/catchbox/* (소스).

    # Phase 6-U31 (2026-05-26): _캐시 버스터 자동화_ — 정적/HTML 응답에 no-cache 헤더
    #   강제. 이전엔 `?v=20260526-uXX` 수동 query string 으로 캐시 무효화했는데, 매
    #   수정마다 _누락 사고_ 빈발 (사용자 보고). 개발 단계 + LAN HTTP 환경에선 캐시
    #   자체가 _독_ (대역폭 0, 사용자 0 → 캐시 가치 없음, 누락 사고 가치 큼).
    #
    #   동작:
    #     - 정적 파일(/static/*, /assets/*) → no-cache (브라우저가 매번 검증)
    #     - HTML 라우트 (/, /mobile, /mobile/chat, /share/{token} 등) → 동일
    #     - API 응답 (/api/*) → 그대로 (각 endpoint 가 명시한 헤더 유지)
    @app.middleware("http")
    async def _no_cache_for_frontend(request, call_next):
        response = await call_next(request)
        path = request.url.path
        if (
            path.startswith("/static/")
            or path.startswith("/assets/")
            or (not path.startswith("/api/") and not path.startswith("/ws"))
        ):
            response.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
            response.headers["Pragma"] = "no-cache"
            response.headers["Expires"] = "0"
        return response

    # Serve frontend static files
    app.mount("/static", StaticFiles(directory=str(FRONTEND_DIR)), name="static")

    # Serve assets (logo images, sounds, etc.)
    app.mount("/assets", StaticFiles(directory=str(BUNDLE_DIR / "assets")), name="assets")

    # 🆕 2026-06-22 rhwp-studio(한글 편집기) 자체 호스팅 — 배포본이 절대경로 /rhwp/ 를 써서
    #   전용 마운트. 오프라인·외부의존0(edwardkim.github.io 안 씀). HWP 뷰어가 iframe(/rhwp/)으로 임베드.
    try:
        _studio_dir = FRONTEND_DIR / "share" / "vendor" / "rhwp-studio"
        if _studio_dir.is_dir():
            app.mount("/rhwp", StaticFiles(directory=str(_studio_dir), html=True), name="rhwp-studio")
    except Exception:
        logger.debug("[rhwp] studio mount skipped", exc_info=True)

    # 2026-05-29: 이미지 사이즈/품질 비교 sample 페이지 — 테스트 완료 후 폐기.
    #   외부 LAN 모두 열려있어 보안 우려로 mount + middleware whitelist 모두 제거.
    #   frontend/sample/ 파일 자체는 보존 (사용자 파일 절대 삭제 금지 규칙).
    #   재가동 필요 시 mount 한 줄만 다시 추가 + middleware regex 도 복원.

    @app.get("/")
    async def serve_index():
        # Phase 6-U32 (2026-05-26): 옛 app.html (V4 6차 목업) 진입점 폐기.
        #   사용자 결정: "트레이뷰가 정식 UI, app.html 은 옛 v5 잔재 → / 도 트레이뷰로".
        #   외부 LAN 접속도 동일 트레이뷰. 부팅 시 옛 화면 자동 로드 0 + API 호출 0.
        return RedirectResponse(url="/tray-view", status_code=302)

    # ── M01 (2026-04-20): Mobile Hero Launcher ─────────────────────────
    #   /mobile        → 신규 히어로 런처 (3선택: 캐치폰/캐치박스/캐치링크)
    #   /mobile/phone  → 기존 mobile.html, phone 모드
    #   /mobile/chat   → 기존 mobile.html, chat 모드
    #   /mobile?mode=phone|chat → 정식 경로로 302 redirect (호환 별칭)

    @app.get("/mobile")
    async def serve_mobile_hero(request: Request, mode: str = ""):
        """M01 모바일 히어로. ?mode=phone|chat 은 정식 경로로 리다이렉트.

        Phase 6-U102 (2026-05-27): no-store — 모바일 Chrome 이 HTML 캐싱 시 카피/애니메이션
        변경 안 보임. 개발/베타 단계 cache 무효화.
        """
        if mode == "phone":
            return RedirectResponse(url="/mobile/phone", status_code=302)
        if mode == "chat":
            return RedirectResponse(url="/mobile/chat", status_code=302)
        return FileResponse(
            str(FRONTEND_DIR / "mobile-hero.html"),
            headers={"Cache-Control": "no-store, must-revalidate"},
        )

    @app.get("/mobile/phone")
    async def serve_mobile_phone():
        """M01: 캐치폰 모드 — 기존 mobile.html 재사용.
        클라이언트에서 URL path 로 phone/chat 모드 분기 (window.CM_MOBILE_MODE)."""
        return FileResponse(str(FRONTEND_DIR / "mobile.html"))

    @app.get("/mobile/chat")
    async def serve_mobile_chat():
        """M01: 캐치링크 모드 — 기존 mobile.html 재사용."""
        return FileResponse(str(FRONTEND_DIR / "mobile.html"))

    # ── 트레이 미니 뷰 (2026-05-21) ────────────────────────────────────
    #   /tray-view → 4 메뉴 사이드바 (연결/채팅/공유/설정) 의 380×580 미니 뷰.
    #   Phase 1: 정적 페이지 + 연결 메뉴 (QR + LAN 주소) 만 동작.
    #   Phase 2: 트레이 좌클릭 → 이 페이지 로딩, 4 색 상태 동적 전환.
    @app.get("/tray-view")
    async def serve_tray_view():
        """PC 트레이 미니 뷰 — System Blue Transfer."""
        return FileResponse(str(FRONTEND_DIR / "tray-view.html"))

    # Phase 5-R5 (2026-05-23): /share-popup 라우트 폐기 — share-popup.html 삭제됨.
    # 트레이뷰의 split drop overlay + create-link endpoint 로 통합.

    # Phase 6-U33 (2026-05-26): v1 클린 — 옛 진입점 5개 라우트 _완전 제거_.
    #   /mobile-explorer, /box, /box-home-legacy, /box/files, /box/player, /box/mobile-sent
    #   → 모두 옛 V4/V3 메인 UI 진입점. v1 은 트레이뷰 + 모바일 + 게스트 공유만 유지.
    #   외부 공유 게스트 페이지 (/share/{token}, /share/{token}/files, /share/{token}/player)
    #   는 그대로 (catchbox.co.kr 카톡 링크 → PC origin 도달 경로).

    # Stage 6-SEC (2026-04-20): Cloudflare 헬스체크 엔드포인트.
    #   Cloudflare Workers 가 오리진 서버 살아있는지 확인할 때 GET /healthz.
    #   응답이 200 이면 정상, 실패면 Cloudflare Pages 메인으로 리다이렉트.
    @app.get("/healthz")
    async def serve_healthz():
        """Health check — 라이브니스 확인용 (Cloudflare / 모니터링).

        2026-05-11 PR-5 hotfix v4: 응답 body 를 sig 문자열로 변경 +
          X-CatchBox-Alive 헤더 추가. Cloudflare Worker (catchbox-router) 가
          ISP/라우터의 가짜 응답과 진짜 PC 응답을 구별하기 위함.
        """
        from fastapi.responses import PlainTextResponse
        return PlainTextResponse(
            "catchbox-ok",
            status_code=200,
            headers={"X-CatchBox-Alive": "1"},
        )

    # ── V4 Guest Gift View 라우트 ────────────────────────────────────
    #   /share/{token}        = 게스트 홈 (선물 랜딩)
    #   /share/{token}/files  = 게스트 전체보기
    #   /share/{token}/player = 게스트 플레이어
    #
    # Stage 6-SEC (2026-04-20): 토큰이 없거나 만료/무효 이면
    #   https://catchbox.co.kr 메인 페이지로 302 리다이렉트.
    #   서버 사이드 검증이라 잘못된 토큰은 share_files.html 조차
    #   로드되지 않아서 정보 노출 최소화.

    _BRAND_HOME = "https://catchbox.co.kr"

    def _share_token_valid(request, token: str) -> bool:
        """토큰 유효성 검증 실패 시 False. _resolve_share 래퍼."""
        try:
            from backend.api_share import _resolve_share
            return _resolve_share(request, token) is not None
        except Exception:
            logger.debug("share token validation raised", exc_info=True)
            return False

    def _resolve_share_serve(request, token: str):
        """V5 (2026-04-26) 게스트 페이지 분기.
        Returns: ("ok" | "expired" | "exhausted" | "paused" | "missing"
                  | "needs_password" | "needs_otp" | "redirect", link?)

        V5 모드: token == user_token + ?k= 검증 → 만료/소진/비번/정지/원본없음 사유별 분기.
        V4 모드: 기존 _resolve_share 로 위임.

        Phase 5-R23 (2026-05-24):
          - "paused": link.allow_download = false + link.allow_upload = false → 게스트 진입 차단
            (이전엔 정지된 link 가 그대로 페이지 열림 → LTE 접속 가능 버그)
          - "missing": link.source_id 가 mgr.sources 에 없거나 (사용자가 폴더 삭제) 또는
            disk path 가 사라짐 (이동/삭제) → expired 페이지로 안내
        """
        try:
            state = request.app.state.app_state
            store = getattr(state, "_share_v5", None)

            # V5 path — MVP (2026-05-02): case-insensitive 비교.
            #   DNS 는 대소문자 구분 없이 정규화하므로 Worker 가 항상 lowercase 로 redirect.
            #   기존 user_token 은 mixed-case (base62) 이므로 .lower() 비교 필수.
            if store is not None and token.lower() == (store.user_token or "").lower():
                access_key = (request.query_params.get("k") or "").strip()
                if not access_key:
                    return ("redirect", None)
                link = store.get_link(access_key)
                if link is None:
                    return ("redirect", None)
                if link.is_expired():
                    return ("expired", link)
                if link.is_exhausted():
                    return ("exhausted", link)
                # Phase 5-R23: 정지 — 사용자가 카드 [정지] 누른 상태
                if not link.allow_download and not link.allow_upload:
                    return ("paused", link)
                # Phase 5-R23: source / 폴더가 사라진 경우 (사용자가 폴더 삭제/이동)
                try:
                    from backend.api import _get_catchbox
                    # Phase 6-U40 (2026-05-26): _get_catchbox 는 state 를 받음 (request 아님).
                    #   이전 호출 `_get_catchbox(request)` 는 첫 share 진입 시점에 AttributeError →
                    #   except 분기 → "missing" → 모든 공유 링크 expired 페이지 보임.
                    mgr = _get_catchbox(state)
                    src = mgr.sources.get(link.source_id)
                    if src is None:
                        return ("missing", link)
                    from pathlib import Path as _P
                    share_root = _P(src.path)
                    if link.rel:
                        # rel 안전 분해 (.. 방지)
                        for part in str(link.rel).replace("\\", "/").split("/"):
                            if part and part != "..":
                                share_root = share_root / part
                    if not share_root.exists() or not share_root.is_dir():
                        return ("missing", link)
                except Exception:
                    logger.debug("source/path resolve raised", exc_info=True)
                    return ("missing", link)
                if link.password:
                    cookie_val = (request.cookies.get(f"cm_v5_pwd_{access_key}") or "").strip()
                    if cookie_val != link.password:
                        return ("needs_password", link)
                # 노크 (OTP) — Phase 9 (2026-04-26)
                if link.require_otp:
                    knock_cookie = (request.cookies.get(f"cm_v5_knock_{access_key}") or "").strip()
                    if knock_cookie != "ok":
                        return ("needs_otp", link)
                return ("ok", link)

            # V4 fallback
            from backend.api_share import _resolve_share
            if _resolve_share(request, token) is None:
                return ("redirect", None)
            return ("ok", None)
        except Exception:
            logger.debug("_resolve_share_serve raised", exc_info=True)
            return ("redirect", None)

    # 2026-05-17: 동적 상태(비번/만료/소진/노크)에 따라 다른 페이지 반환하므로
    #   브라우저 캐싱 절대 금지. 이전엔 share_password.html 이 휴리스틱 캐싱돼
    #   주인이 비번 제거 후에도 수신자 브라우저가 옛 비번 페이지를 그대로 보여줘
    #   "비번 제거가 즉시 반영 안 됨" 증상이 발생했음.
    _NO_STORE_HEADERS = {
        "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
        "Pragma": "no-cache",
        "Expires": "0",
    }

    def _serve_v5_status(status: str):
        """status enum → static HTML 응답 매핑 (만료/소진/비번/노크/정지/원본없음). 모두 no-store.

        Phase 5-R23 (2026-05-24): paused / missing 도 _expired 페이지_ 로 처리.
          사용자 의도: "캐치박스가 만든 안내 페이지" 가 떠야 함 (brand home redirect X).
        """
        if status in ("expired", "exhausted", "paused", "missing"):
            return FileResponse(
                str(FRONTEND_DIR / "share_expired.html"),
                headers=_NO_STORE_HEADERS,
            )
        if status == "needs_password":
            return FileResponse(
                str(FRONTEND_DIR / "share_password.html"),
                headers=_NO_STORE_HEADERS,
            )
        if status == "needs_otp":
            return FileResponse(
                str(FRONTEND_DIR / "share_otp_wait.html"),
                headers=_NO_STORE_HEADERS,
            )
        return RedirectResponse(url=_BRAND_HOME, status_code=302)

    # ── Phase F+ v6 (2026-05-29): /share + /album 통합 ────────────────────
    #
    # 사용자 결정 (사용자 0명 → 호환성 부담 0): 옛 share_files.html / share_player.html
    # 완전 폐기, 모든 게스트 진입을 _하나의_ v6 SPA 로 통일.
    #
    # 2026-05-30 (사용자 0명 출시전 대청소): URL path _완전 단일_.
    #   유일 path: catchbox.co.kr/album/{token}?k={key}
    #   옛 /share/{token}, /share/{token}/files, /share/{token}/player 모두 폐기
    #   옛 /s/{token} 도 폐기 — Worker rewrite 부채 영구 제거
    #   미래 확장 시 같은 패턴: /file/{token}, /video/{token}, /chat/{token}
    #
    # 게이트 페이지 (비번/노크/만료) 는 _serve_v5_status 가 처리.

    def _serve_v6_album(token: str, request: Request, count_access: bool = True):
        """v6 게스트 진입 — V5 게이트 검증 후 share/index.html 응답."""
        status, link = _resolve_share_serve(request, token)
        if status == "ok":
            if count_access and link is not None:
                try:
                    store = getattr(app_state, "_share_v5", None)
                    if store is not None:
                        store.increment_access(link.key)
                except Exception:
                    logger.debug("increment_access failed", exc_info=True)
            return FileResponse(
                str(FRONTEND_DIR / "share" / "index.html"),
                headers=_NO_STORE_HEADERS,
            )
        return _serve_v5_status(status)

    @app.get("/album/{token}")
    async def serve_album_v6(token: str, request: Request):
        return _serve_v6_album(token, request, count_access=True)

    # ── v1 로컬 허브 (2026-06-01): /main — PC 주인이 자기 라이브러리 보기 ──
    #   같은 share/index.html SPA 재사용 (새 그리드 X). bootstrap 이 path=/main
    #   감지 → 로컬 어댑터 설치 → /api/main/* 호출 (token/key 없음).
    #   ⚠️ 어제(4.8) 버그: _ALBUM_HTML(미정의) 참조 → NameError 500.
    #      정확한 패턴 = FRONTEND_DIR/share/index.html + _NO_STORE_HEADERS (위 /album 과 동일).
    #   lan_only 미들웨어가 외부 접근은 차단 → 로컬 전용 정합.
    @app.get("/main")
    async def serve_local_hub(request: Request):
        return FileResponse(
            str(FRONTEND_DIR / "share" / "index.html"),
            headers=_NO_STORE_HEADERS,
        )

    # ── 🎵 음악 전용 창 (2026-06-07): hub 우측 별도 윈도우. /api/main/audio-* 사용. ──
    @app.get("/music")
    async def serve_music_window(request: Request):
        return FileResponse(
            str(FRONTEND_DIR / "share" / "music.html"),
            headers=_NO_STORE_HEADERS,
        )

    # ── 칸4 (2026-06-02): 공유박스 게스트 진입 — /box/{key} ──
    #   같은 share/index.html SPA 재사용 (bootstrap 이 /box/{key} 감지 → box-adapter).
    #   LAN 게스트는 middleware 통과 → LAN 자동. 외부는 allowlist 미등록=차단(칸5).
    #   key 유효성/멤버십은 /api/box/{key}/* 데이터 라우트가 검증 (HTML 은 항상 SPA).
    @app.get("/box/{key}")
    async def serve_box_guest(key: str, request: Request):
        return FileResponse(
            str(FRONTEND_DIR / "share" / "index.html"),
            headers=_NO_STORE_HEADERS,
        )

    # Inject shared state
    app.state.app_state = app_state

    return app

# ---------------------------------------------------------------------------
# Server thread
# ---------------------------------------------------------------------------

def _classify_bind_family(host: str) -> tuple:
    """(bind_family, dual_stack) 를 host 문자열로부터 판정."""
    if ":" in host:
        return ("ipv6", False)
    return ("ipv4", False)


def _check_firewall_rule():
    """
    Windows 방화벽에 CatchBox 규칙이 존재하는지 확인만 한다 (로그용).
    규칙 등록은 InnoSetup 설치 시 관리자 권한으로 수행.
    """
    import sys
    if sys.platform != "win32":
        return
    import subprocess
    try:
        # 2026-05-13: text=True → text=False + 명시적 utf-8 디코딩.
        #   한글 Windows 의 netsh 출력은 cp949 가 아닌 UTF-8/locale 혼재이고,
        #   text=True 는 cp949 기본 디코더로 _readerthread 에서 UnicodeDecodeError 발생.
        check = subprocess.run(
            ["netsh", "advfirewall", "firewall", "show", "rule",
             "name=CatchBox Direct Share"],
            capture_output=True, text=False, timeout=5,
            creationflags=0x08000000 if sys.platform == "win32" else 0,  # CREATE_NO_WINDOW
        )
        stdout_text = ""
        try:
            stdout_text = check.stdout.decode("utf-8", errors="replace") if check.stdout else ""
        except Exception:
            try:
                stdout_text = check.stdout.decode("cp949", errors="replace") if check.stdout else ""
            except Exception:
                stdout_text = ""
        if check.returncode == 0 and "CatchBox Direct Share" in stdout_text:
            logger.info("[firewall] rule exists ✓")
        else:
            logger.warning(
                "[firewall] rule not found — external connections may be blocked. "
                "Reinstall CatchBox to fix."
            )
    except Exception as e:
        logger.debug(f"[firewall] check failed: {e}")


def _probe_bind(host: str, port: int) -> bool:
    """host:port 에 실제 bind 가능한지 사전 검사. 성공하면 즉시 해제."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            s.bind((host, port))
            return True
    except OSError as e:
        logger.debug(f"[server] probe bind failed: host={host} port={port} err={e}")
        return False


def run_server(port: int):
    """Run the FastAPI/Uvicorn server in a background thread."""
    global _uvicorn_server

    app = create_app()

    # Phase 6-U36 (2026-05-26): firewall check 부팅 시점 폐기 — 외부공유와 함께 묶음.
    #   user_intent ON 시 5초 후 자동 호출 (auto-restore 함수 안) +
    #   사용자가 마스터 OFF→ON 토글할 때 호출 (toggle endpoint).
    #   외부공유 OFF 상태에서는 firewall 확인 자체가 불필요 (외부 노출 0).

    # ── 바인드: 0.0.0.0 (모든 IPv4 인터페이스) ─────────────────
    bind_host = "0.0.0.0"

    if not _probe_bind(bind_host, port):
        logger.error(f"[server] bind probe failed: host={bind_host} port={port}")
        # 최후 수단 — uvicorn 이 자체 에러를 낼 수 있지만 시도는 한다

    # bind family 판정
    family, dual = _classify_bind_family(bind_host)

    # app_state 에 bind 의도 기록 (아직 runtime_ready=False)
    app_state.server_bind_host = bind_host
    app_state.server_bind_port = port
    app_state.server_bind_family = family
    app_state.server_dual_stack = dual
    app_state.server_runtime_ready = False  # uvicorn 시작 전까지 false

    logger.debug(
        f"[server] bind: host={bind_host}, "
        f"family={family}, dual_stack={dual}"
    )

    config = uvicorn.Config(
        app,
        host=bind_host,
        port=port,
        log_level="warning",
        access_log=False,
    )
    _uvicorn_server = uvicorn.Server(config)

    # uvicorn startup 완료 시 runtime_ready 설정
    _orig_startup = _uvicorn_server.startup

    async def _patched_startup(sockets=None):
        await _orig_startup(sockets)
        app_state.server_runtime_ready = True
        logger.info("[server] runtime ready")

        # Direct Share 엔진 초기화 (참조 주입만 — 무비용)
        from backend.direct_share import init as ds_init, start_all as ds_start_all
        ds_init(app_state)

        # 🔴 5-A (2026-06-03): 외부공유 OFF(공개 박스 0개) = 대부분 유저 → UPnP/IPv6 탐지·
        #   refresh 워커·CF KV 등록·firewall 체크 _전부 skip_. 외부 간섭 0 (CF 사용량 절감).
        #   공개로 전환(토글 ON)하는 _그 순간_ api_system 이 start_all 을 부른다 (부팅 선체크 폐기).
        if bool(app_state.config.get("external_share_enabled", False)):
            threading.Thread(
                target=ds_start_all, args=(port,),
                name="DirectShare-Init", daemon=True,
            ).start()
            try:
                threading.Thread(
                    target=_check_firewall_rule,
                    name="firewall-check-boot", daemon=True,
                ).start()
            except Exception:
                pass
        else:
            logger.info("[boot] 외부공유 OFF → UPnP/IPv6 탐지·CF KV 등록 skip (외부 간섭 0)")

    _uvicorn_server.startup = _patched_startup

    _uvicorn_server.run()

# ---------------------------------------------------------------------------
# Tray callbacks (thread-safe)
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# 2026-05-21: 트레이 앱 통합 (Phase A) — Phase 6-D5 (2026-05-24) legacy main 제거.
#   - 부팅 시 _첫 윈도우 = tray-view_ (480x820, frameless). legacy main 자체 폐기.
#   - 트레이 좌클릭 default = tray-view 미니 윈도우 토글.
#   - tray-view 윈도우에 _bind_pywebview_dom_drop_handlers(split_mode=True) 등록.
# ---------------------------------------------------------------------------
_tray_view_window = None  # webview.Window | None
_music_window = None      # 🎵 음악 전용 창 (webview.Window | None)
# Phase 5-8 (2026-05-23): 디바운스 윈도우 (ms) — sliding window 방식 (마지막 path 도착 기준).
# 실측: 사용자가 4개 파일 우클릭 → Windows 가 1.7초 동안 4번 호출. 콜드 스타트면 더 길어질 수도.
# 너무 길면 1개 파일 우클릭도 X 초 대기. 1200ms = burst 안전 + 단일 우클릭 체감 OK.
_SHELL_SHARE_DEBOUNCE_MS = 1200


def _compute_tray_bottom_right(win_w: int, win_h: int):
    """트레이뷰 시작 위치 = 주 모니터 작업영역 우측 하단 _딱 붙음_ (PC Manager 와 동일).

    Phase 5-R21f (2026-05-23): 옛 메인 패턴 (_compute_safe_position) 그대로.
      _get_primary_workarea() = _physical 픽셀_ → DPI scale 로 나눠야 _logical 픽셀_.
      pywebview create_window(x=, y=) 는 _logical 픽셀_ 받음.
    Phase 5-R21g (2026-05-23): 마진 12 → 0 (PC Manager 와 동일 — 작업 표시줄에 딱 붙음).
      안전하지 않으면 _compute_safe_position (중앙) 폴백.
    """
    try:
        scale = _get_dpi_scale() or 1.0
        wx, wy, ww, wh = _get_primary_workarea()  # physical
        l_wx = wx / scale
        l_wy = wy / scale
        l_ww = ww / scale
        l_wh = wh / scale
        # 마진 0 — PC Manager 와 동일하게 _작업 표시줄에 딱 붙음 + 우측 끝_
        x = int(l_wx + l_ww - win_w)
        y = int(l_wy + l_wh - win_h)
        # 작업영역 안 검증 — 음수 / 너무 작은 화면 = 폴백
        if x < l_wx or y < l_wy:
            logger.warning(
                f"[tray-view] bottom-right out of workarea: pos=({x},{y}) "
                f"workarea(logical)=({l_wx},{l_wy},{l_ww},{l_wh}) — fallback to center"
            )
            return _compute_safe_position(win_w, win_h)
        return (x, y)
    except Exception as e:
        logger.warning(f"[tray-view] position calc failed: {e} — fallback to center")
        return _compute_safe_position(win_w, win_h)


# 🔴 2026-06-12: 우클릭 공유 폐기(2026-06-05 결정·레지스트리 uninstall) 후속 — 죽은 dispatch 체인 제거.
#   삭제: _create_tray_view_window / _ensure_tray_view_visible / _toggle_tray_view_window /
#         _dispatch_shell_share / _share_popup_watcher(스레드 시작도 없던 완전 死코드).
#   (액션시트 JS·마크업은 tray-view 정리에서 제거됨. --share 부팅 분기는 inert-dead 로 잔존.)


# 🔴 2026-06-12 트레이 미니창 — hub(전체) + 채팅(/tray-view) _동시_ 가능. 둘 다 webview.start 하에 관리.
_hub_window = None     # webview.Window | None — hub(전체) 창
_chat_window = None    # webview.Window | None — 채팅 미니창(본체와 별개·공존)

# 부팅 스플래시(블루베리 중앙 스피너) — 모듈 상수(hub 창 생성이 트레이/슈퍼바이저 양쪽에서 씀).
_SPLASH_HTML = """
<!DOCTYPE html><html lang="ko"><head><meta charset="UTF-8">
<style>
  * { margin:0; padding:0; box-sizing:border-box; }
  html, body { height:100%; background:#000; overflow:hidden; }
  .splash { display:flex; align-items:center; justify-content:center; height:100%; }
  .cb-spinner { width:36px; height:36px; border-radius:50%;
                border:3px solid rgba(255,255,255,0.13); border-top-color:#5558D9;
                animation:cb-spin .8s linear infinite; }
  @keyframes cb-spin { to { transform:rotate(360deg); } }
</style></head><body><div class="splash"><div class="cb-spinner"></div></div></body></html>
"""

def _build_chat_window():
    """채팅 미니창 — 🔴 PC 데스크탑 채팅(/tray-view), 모바일 채팅 아님. 우측 하단 440×820.
    /tray-view = tray-view.html (연결/채팅/공유 사이드바 데스크탑 SPA). 본체와 _동시_ 띄움 가능."""
    port = getattr(app_state, "port", None) or 8000
    W, H = 440, 820
    x = y = None
    try:
        _sc = _get_dpi_scale() or 1.0
        _wx, _wy, _ww, _wh = _get_primary_workarea()
        x = int((_wx + _ww) / _sc - W - 12)
        y = int((_wy + _wh) / _sc - H - 12)
    except Exception:
        x = y = None
    return webview.create_window(
        title="CatchBox 채팅",
        url=f"http://127.0.0.1:{port}/tray-view?mini=chat",   # 🔴 채팅만(사이드바·중복헤더 숨김)
        width=W, height=H, x=x, y=y,
        min_size=(360, 520), frameless=False, resizable=True, on_top=False,
        background_color="#000000",
        js_api=_v4_bridge,   # 🔴 파일/폴더 선택(pywebview.api) — hub 와 동일 브릿지 재사용
    )

def _gui_alive():
    """webview.start() 가 도는 중인가(= 창 하나라도 떠 있나). 보조 창 직접 생성 가능 판단."""
    try:
        return len(webview.windows) > 0
    except Exception:
        return app_state.webview_window is not None

def _make_hub_window():
    """hub(전체) 창 생성 — 슈퍼바이저 첫 창 + 트레이 '열기' 보조 창 _공용_(모듈레벨이라 트레이서 직접 호출).
       이미 있으면 앞으로. 🔴 채팅 미니창과 _동시_ 공존(둘 다 webview.start 하에서 관리)."""
    global _hub_window, _tray_view_window
    if _hub_window is not None:
        try:
            _hub_window.restore(); _hub_window.show(); return _hub_window
        except Exception:
            _hub_window = None
    port = getattr(app_state, "port", None) or 8000
    host = getattr(app_state, "nav_host", None) or "127.0.0.1"
    W, H = 1280, 800
    x = y = None
    try:
        sc = _get_dpi_scale() or 1.0
        wx, wy, ww, wh = _get_primary_workarea()
        lw, lh = ww / sc, wh / sc
        W = int(max(1100, min(1500, lw * 0.92)))
        H = int(max(720, min(940, lh * 0.94)))
        x = int(wx / sc + (lw - W) / 2)
        y = int(wy / sc + (lh - H) / 2)
    except Exception:
        x = y = None
    window = webview.create_window(
        title="CatchBox", html=_SPLASH_HTML, width=W, height=H, x=x, y=y,
        min_size=(900, 600), frameless=False, resizable=True, on_top=False,
        background_color="#000000", js_api=_v4_bridge,
    )
    _hub_window = window
    app_state.webview_window = window
    _v4_bridge._window = window
    _tray_view_window = window
    _gready = threading.Event()
    def _on_gready():
        _gready.set()
    def _navigate():
        _gready.wait(timeout=10)
        # 🔵 2026-06-19 open-file 로 소환된 창은 ?open=1 → bootstrap 이 _초기 격자 마운트 스킵_ →
        #   '메인 격자 먼저 떴다가 풀스크린' 깜빡임 제거 + 격자 마운트 시간 절약(바로 뷰어).
        suffix = ""
        try:
            # 🔵 2026-06-20 콜드스타트 fix: --open 부팅은 _pending_open_path_ 만 세팅(resolve는 로드 후)
            #   이라 open_file_queue 는 아직 비어 있음 → ?open=1 이 안 붙어 '메인 격자 먼저' 깜빡임이 남았음.
            #   pending_open_path 도 보면 콜드스타트도 바로 풀스크린(격자 마운트 스킵).
            if app_state.open_file_queue or app_state.pending_open_path:
                suffix = "?open=1"
        except Exception:
            pass
        logger.info(f"[hub] navigating to /main{suffix} (nav_host={host}, port {port})")
        try:
            window.load_url(f"http://{host}:{port}/main{suffix}")
        except Exception as e:
            logger.warning(f"load_url failed: {e}")
    def _on_loaded():
        try:
            window.evaluate_js(_V4_BIND_JS)
        except Exception as _e:
            logger.warning(f"[v4] bridge bind failed: {_e}")
        try:
            _bind_hub_drop_handler(window)
        except Exception as _e:
            logger.warning(f"[drop] hub rebind failed: {_e}")
        # 🔗 2026-06-19 open-file: standby/make 경유 큐 드레인 + 부팅 --open path(raw) resolve.
        try:
            _drain_when_ready(window)
            pp = app_state.pending_open_path
            if pp:
                app_state.pending_open_path = None
                def _boot_open(_pp=pp):
                    try:
                        items = _open_files_in_hub([_pp])
                        if items:
                            app_state.open_file_queue.extend(items)
                            _drain_when_ready(window)
                    except Exception:
                        logger.debug("[open] boot open 실패", exc_info=True)
                threading.Thread(target=_boot_open, name="boot-open", daemon=True).start()
        except Exception:
            logger.debug("[open] _on_loaded open-file 처리 실패", exc_info=True)
    def _on_hub_closed():
        global _hub_window
        _hub_window = None
        if app_state.webview_window is window:
            app_state.webview_window = None
    try:
        window.events.shown += _on_gready
    except AttributeError:
        window.events.loaded += _on_gready
    window.events.loaded += _on_loaded
    window.events.closing += on_window_closing
    window.events.closed += _on_hub_closed
    threading.Thread(target=_navigate, name="NavWhenReady", daemon=True).start()
    return window

def _make_chat_window():
    """채팅 미니창(PC /tray-view) 생성 — 본체와 공존. 이미 있으면 앞으로."""
    global _chat_window, _tray_view_window
    if _chat_window is not None:
        try:
            _chat_window.restore(); _chat_window.show(); return _chat_window
        except Exception:
            _chat_window = None
    win = _build_chat_window()
    _chat_window = win
    _tray_view_window = win
    def _on_chat_closed():
        global _chat_window
        _chat_window = None
    # 🔴 매 load 마다 drop 핸들러 재바인딩(splash→앱 document 교체로 사라짐).
    #   채팅 미니창 드롭 → 채팅에 바로 첨부/전송(/api/pc-to-mobile/drop-paths). + V4 win-btn 바인딩.
    def _on_chat_loaded():
        try:
            win.evaluate_js(_V4_BIND_JS)
        except Exception:
            pass
        try:
            _bind_pywebview_dom_drop_handlers(win)
        except Exception:
            logger.debug("[chat] drop rebind failed", exc_info=True)
    try:
        win.events.loaded += _on_chat_loaded
    except Exception:
        pass
    try:
        win.events.closing += on_window_closing
    except Exception:
        pass
    try:
        win.events.closed += _on_chat_closed
    except Exception:
        logger.debug("[chat] closed-event hook failed", exc_info=True)
    return win

def _tray_open_chat():
    """트레이 '나에게 보내기' — 채팅 미니창. 있으면 앞으로 / 창 떠있으면 보조창 직접 / standby 면 슈퍼바이저.
       🔴 본체와 _동시_ 가능(둘 중 하나만 X — 텔레그램처럼 계속 켜두기 OK)."""
    if _chat_window is not None:
        try:
            _chat_window.restore(); _chat_window.show(); return
        except Exception:
            pass
    if _gui_alive():
        try:
            _make_chat_window(); return
        except Exception:
            logger.debug("[chat] direct open failed → supervisor", exc_info=True)
    app_state.open_target = "chat"
    app_state.open_request.set()

# ── 트레이 '음악플레이어' 서브메뉴 콜백 ──
def _tray_open_music():
    """음악 미니창 열기. 🔴 2026-06-12 먹통 fix: standby(webview.start 안 도는 중)에서 직접
       create_window 하면 'Main window failed to start' 먹통 → gui_alive 면 직접, 아니면 슈퍼바이저."""
    if _gui_alive():
        try:
            _v4_bridge.open_music_window(resume=True)   # 트레이 열기 = 현재 재생 복원(재시작 X)
            return
        except Exception:
            logger.debug("[music] direct open failed → supervisor", exc_info=True)
    app_state.open_target = "music"
    app_state.open_request.set()

def _tray_toggle_music():
    """재생/정지 토글 (백그라운드 mpv)."""
    try:
        from backend import native_player
        native_player.audio_cmd("pause_toggle")
    except Exception:
        logger.debug("[music] tray pause toggle failed", exc_info=True)

def _tray_stop_music():
    """음악 정지 (백그라운드 mpv)."""
    try:
        from backend import native_player
        native_player.audio_stop()
    except Exception:
        logger.debug("[music] tray stop failed", exc_info=True)


def _tray_music_active() -> bool:
    """🔵 2026-06-19 음악 재생 중? — 트레이 '음악 정지' 노출 + '열기' 시 음악창 동반 판단."""
    try:
        from backend import native_player
        st = native_player.audio_state()
        return bool(st.get("ok") and (st.get("duration") or 0) > 0)
    except Exception:
        return False


def _tray_show_window():
    """트레이 좌클릭 / '캐치박스 열기' — hub(전체) 창. 있으면 앞으로 / 창 떠있으면 보조 hub 직접 /
       standby 면 슈퍼바이저. 🔴 채팅 미니창과 _동시_ 가능."""
    if _hub_window is not None:
        try:
            _hub_window.restore(); _hub_window.show(); return
        except Exception:
            pass
    if _gui_alive():
        try:
            _make_hub_window(); return
        except Exception:
            logger.debug("[hub] direct open failed → supervisor", exc_info=True)
    app_state.open_target = "hub"
    app_state.open_request.set()


def _summon_hub_for_chat():
    """채팅 도착(폰→PC, 게스트 박스 업로드) 시 처리.

    🔴 2026-06-12 (미니 채팅 우선): 사용자 결정 —
      ① 미니 채팅창이 이미 있으면 → 앞으로(restore/show) + 작업표시줄 깜빡.
      ② hub(본체)가 살아있으면 → 본체 채팅뷰 전환 + 깜빡 (미니 추가로 안 띄움 — 사용자가 이미 앱 안).
      ③ standby/닫힘 → 미니 채팅창 팝업(슈퍼바이저 open_request). ← '알림 연결' 갭 해결.
    설정 chat_notify_enabled(기본 ON)=OFF 면 무동작.
    ⚠️ 이 콜백은 uvicorn 이벤트루프 스레드에서 동기 호출됨 → create_window 직접 호출 금지
       (블로킹 위험). standby 창 생성은 Event(open_request)로 _슈퍼바이저(메인스레드)_ 에 위임."""
    # 알림 설정 게이트 (기본 ON)
    try:
        if not bool(app_state.config.get("chat_notify_enabled", True)):
            return
    except Exception:
        pass

    def _flash():
        try:
            import ctypes
            from backend.native_notify import _find_catchbox_hwnd, flash_taskbar
            u = ctypes.windll.user32
            hwnd = _find_catchbox_hwnd()
            if hwnd and int(u.GetForegroundWindow() or 0) != int(hwnd):
                flash_taskbar()
        except Exception:
            pass

    # ① 미니 채팅창이 이미 있으면 → 앞으로 + 깜빡
    if _chat_window is not None:
        try:
            _chat_window.restore(); _chat_window.show()
        except Exception:
            logger.debug("[chat-arrival] mini raise failed", exc_info=True)
        _flash()
        return

    # ② hub(본체)가 살아있으면 → 본체 채팅뷰 전환 + 깜빡 (창은 안 띄움 = 방해 0)
    try:
        import webview
        hub_alive = _hub_window is not None and _hub_window in list(webview.windows)
    except Exception:
        hub_alive = False
    if hub_alive:
        try:
            _hub_window.evaluate_js("window.cbxShowChat && window.cbxShowChat()")
        except Exception:
            pass
        _flash()
        return

    # ③ standby/닫힘 → 미니 채팅창 팝업 (슈퍼바이저가 메인스레드에서 _make_chat_window).
    app_state.open_target = "chat"
    app_state.open_request.set()


def _tray_toggle_ontop() -> bool:
    """Toggle always-on-top from tray. Returns new state."""
    window = app_state.webview_window
    if window:
        try:
            window.on_top = not window.on_top
            return window.on_top
        except Exception:
            pass
    return False


def _tray_exit():
    """Full application exit from tray."""
    logger.info("Exit requested from tray.")
    _shutdown_all()


def _tray_toggle_notifications(enabled: bool):
    """
    트레이의 '알림' 토글 콜백.
    v4.11.8 (2026-04-24): config.notifications_enabled 에 기록.
    v4.11.12 (2026-04-25): 설정 페이지(프런트) 실시간 동기화를 위해 WS 브로드캐스트.
      이 값은 '방해금지(DND) 마스터 스위치' — 모든 알림 경로가 참조한다.
    """
    try:
        app_state.config.set("notifications_enabled", bool(enabled))
        logger.info(f"config.notifications_enabled = {enabled}")
        try:
            from backend.api import broadcast_config_update_threadsafe
            broadcast_config_update_threadsafe(app_state, "notifications_enabled", bool(enabled))
        except Exception as _ws_err:
            logger.debug(f"notifications_enabled WS sync skipped: {_ws_err}")
    except Exception as e:
        logger.warning(f"toggle_notifications config write failed: {e}")


def _tray_toggle_autostart(enabled: bool):
    """
    트레이의 '윈도우 시작시 자동 실행' 토글 콜백. v4.11.12 (2026-04-25).
      레지스트리 쓰기는 tray.py 의 set_autostart() 에서 이미 수행됨.
      여기서는 config.autostart_enabled 를 동기화하고 (다음 부팅 시 보정 로직 일치)
      설정 페이지로 WS 실시간 알림을 보낸다.
    """
    try:
        app_state.config.set("autostart_enabled", bool(enabled))
        logger.info(f"config.autostart_enabled = {enabled}")
        try:
            from backend.api import broadcast_config_update_threadsafe
            broadcast_config_update_threadsafe(app_state, "autostart_enabled", bool(enabled))
        except Exception as _ws_err:
            logger.debug(f"autostart_enabled WS sync skipped: {_ws_err}")
    except Exception as e:
        logger.warning(f"toggle_autostart config write failed: {e}")


# ---------------------------------------------------------------------------
# Safe shutdown orchestration
# ---------------------------------------------------------------------------

def _shutdown_all():
    """
    Coordinated shutdown of all modules:
    1. Signal shutdown event
    2. Stop tray icon
    3. Stop uvicorn server
    4. Destroy pywebview window
    """
    if app_state.shutdown_event.is_set():
        return  # already shutting down
    app_state.shutdown_event.set()
    logger.info("Shutdown sequence started.")

    # 🔴 2026-06-12 트레이 standby: 창 없이 open_request.wait() 로 잠든 메인스레드(슈퍼바이저)를
    #   깨워 루프를 탈출시킴 (창 열린 상태면 아래 window.destroy 가 webview.start() 반환 유발).
    try:
        app_state.open_request.set()
    except Exception:
        pass
    # 🔴 강제종료 안전망 부활(2026-06-12): 정리 중 uvicorn/스레드 행이 남아도 3초 뒤 프로세스 확실 종료.
    #   (옛 _register_win32_ctrl_handler 안의 force-exit 가 미호출 죽은코드였음 — Fable5 발견.)
    try:
        threading.Timer(3.0, lambda: os._exit(0)).start()
    except Exception:
        pass

    # 🔴 진행 중 영상 변환(ffmpeg) 즉시 정리 — 안 그러면 변환 큐 join 으로 종료가 2~3분 지연 (2026-06-05).
    try:
        from backend.api_share_video import shutdown_transcodes
        shutdown_transcodes()
    except Exception:
        logger.debug("shutdown_transcodes skipped", exc_info=True)
    try:
        from backend.api_main import _kill_hub_transcode
        _kill_hub_transcode()  # 허브 progressive 변환(있으면) 즉시 종료
    except Exception:
        logger.debug("kill_hub_transcode skipped", exc_info=True)
    try:
        from backend.api_main import _kill_pregen
        _kill_pregen()  # 미리보기 사전생성 ffmpeg(있으면) 즉시 종료
    except Exception:
        logger.debug("kill_pregen skipped", exc_info=True)
    try:
        from backend import native_player
        native_player.shutdown()  # libmpv 네이티브 플레이어 정리
    except Exception:
        logger.debug("native_player shutdown skipped", exc_info=True)

    # Phase 6-U39 (2026-05-26): U36 의 _종료 시 enabled=False 저장_ 패턴 롤백.
    #   부작용: 외부 게스트가 _다음 부팅 5초 buffer_ 동안 share_expired 페이지 봄.
    #   카톡 OG 봇 크롤링 시점에 걸리면 미리보기도 깨짐. _사용자 share 안정성_ 우선.
    #   enabled 는 사용자가 _명시적_ 으로 토글할 때만 변경.

    # 0-pre. PR-6 (2026-05-12): KV 에 OFFLINE 신호 push (best-effort, ~3 초 timeout).
    #   친구가 share 링크 클릭 시 Worker 가 PC OFF 로 즉시 인지 → 클라우드 fallback.
    #   강제 종료 (정전·BSOD) 시는 호출 안 됨 (그 경우는 KV 가 마지막 origin 유지).
    #   🔴 5-A: 외부공유 OFF 유저는 애초에 KV 에 등록 안 했으므로 offline push 도 skip (불필요 DELETE 방지).
    try:
        if bool(app_state.config.get("external_share_enabled", False)):
            from backend.cloudflare_kv import push_offline_sync
            push_offline_sync(app_state)
    except Exception as e:
        logger.debug(f"KV offline push error: {e}")

    # 0-a. UPnP 포트 매핑 해제 (best-effort)
    if app_state.upnp_mapped and app_state.upnp_external_port:
        try:
            from backend.upnp_client import remove_port_mapping
            remove_port_mapping(app_state.upnp_external_port)
        except Exception as e:
            logger.debug(f"UPnP cleanup error: {e}")

    # 2026-05-22: NAT-PMP / PCP shutdown hook 제거 (프로토콜 자체 제거됨)

    # 0-b2. 2026-05-13: ClipboardWatcher 폐기됨 — 정지 로직 불필요.

    # 1. Stop tray icon
    if _tray_manager:
        try:
            _tray_manager.stop()
        except Exception as e:
            logger.debug(f"Tray stop error: {e}")

    # 3. Stop uvicorn server
    if _uvicorn_server:
        try:
            _uvicorn_server.should_exit = True
        except Exception as e:
            logger.debug(f"Uvicorn stop error: {e}")

    # 4. Destroy pywebview windows (causes webview.start() to return)
    #    2026-05-22: 옛 메인 윈도우 _만_ destroy 하던 옛 코드는 트레이 미니 윈도우
    #    (_tray_view_window) 를 놓쳐서 webview.start() 가 안 끝남 → 프로세스 잔존.
    #    이제 모든 추적 중인 윈도우 + webview.windows 전체를 안전하게 destroy.
    for window in (getattr(app_state, "webview_window", None), _tray_view_window):
        if window is None:
            continue
        try:
            window.destroy()
        except Exception as e:
            logger.debug(f"Window destroy error: {e}")
    # 안전망 — pywebview 가 관리하는 모든 윈도우 추가 정리 (위에서 놓친 게 있을 경우)
    try:
        for w in list(getattr(webview, "windows", []) or []):
            try:
                w.destroy()
            except Exception:
                pass
    except Exception:
        pass

    logger.info("Shutdown sequence completed.")

    # 5. Mutex 해제 — 즉시 재실행 가능하게 (force exit 전에 반드시 해제)
    _release_single_instance_lock()

    # 6. 로그 파일 핸들 해제 — Windows에서 파일 잠금 방지
    try:
        logging.shutdown()
    except Exception:
        pass


# ───────────────────────────────────────────────────────────────────────────
# PR-6 step 5 (2026-05-12): Windows 전원 종료 / 로그오프 / Ctrl+C 등 비정상 종료
# 시에도 KV OFFLINE 신호가 전달되도록 system-level shutdown hook 등록.
#   - atexit: Python 정상 종료 (대부분 케이스)
#   - signal.SIGINT/SIGBREAK/SIGTERM: 콘솔 신호
#   - SetConsoleCtrlHandler (Win32 API via ctypes): Windows shutdown/logoff event
# 트레이 Exit 는 기존대로 _shutdown_all() 명시 호출. 이 hook 들은 추가 안전망.
# ───────────────────────────────────────────────────────────────────────────
_win_ctrl_handler_ref = None  # GC 방지용 영구 참조


def _register_shutdown_hooks():
    """Python 정상 종료 시 _shutdown_all() 자동 호출.

    2026-05-12 v3: Win32 SetConsoleCtrlHandler 등록이 사용자 환경에서 process abort 를
      트리거하는 케이스 발견 → 제거. atexit 만 남김.

      Windows 전원 종료 시 KV OFFLINE 미갱신은 acceptable trade-off:
        - 트레이 Exit / 창 X 클릭 → 정상 동작 (대부분 케이스)
        - Windows 전원 종료 → atexit 가 호출되면 동작, 안 호출되면 KV 그대로
          (그 경우 친구가 PC 로 시도 → connection error, 차선 UX)
      차후 보완: pywebview window message loop 에서 WM_QUERYENDSESSION 캐치.
    """
    import atexit
    atexit.register(_shutdown_all)


def _register_win32_ctrl_handler():
    """Windows 시스템 shutdown/logoff/close events 캐치하여 _shutdown_all() 호출.

    Windows 가 process 에게 정리 시간을 주는 5~10초 안에 KV PUT 이 끝나야 함.
    KV PUT 은 보통 0.7초 → 충분.
    """
    global _win_ctrl_handler_ref
    import ctypes
    import ctypes.wintypes

    HANDLER_ROUTINE = ctypes.WINFUNCTYPE(ctypes.wintypes.BOOL, ctypes.wintypes.DWORD)
    CTRL_NAMES = {
        0: "CTRL_C",
        1: "CTRL_BREAK",
        2: "CTRL_CLOSE",
        5: "CTRL_LOGOFF",
        6: "CTRL_SHUTDOWN",
    }

    def _handler(ctrl_type):
        name = CTRL_NAMES.get(int(ctrl_type), str(ctrl_type))
        try:
            logger.info(f"Windows ctrl event: {name} — initiating shutdown.")
        except Exception:
            pass
        try:
            _shutdown_all()
        except Exception:
            pass
        return True  # 핸들러가 처리함 — 다음 핸들러로 propagate 안 함

    _win_ctrl_handler_ref = HANDLER_ROUTINE(_handler)
    kernel32 = ctypes.windll.kernel32
    kernel32.SetConsoleCtrlHandler.argtypes = [HANDLER_ROUTINE, ctypes.wintypes.BOOL]
    kernel32.SetConsoleCtrlHandler.restype = ctypes.wintypes.BOOL
    result = kernel32.SetConsoleCtrlHandler(_win_ctrl_handler_ref, True)
    try:
        if result:
            logger.info("Win32 SetConsoleCtrlHandler registered (shutdown/logoff/close).")
        else:
            err = ctypes.get_last_error()
            logger.warning(f"Win32 SetConsoleCtrlHandler returned 0 (last_error={err}).")
    except Exception:
        pass

    # 7. v4.11.7 (2026-04-23) — WebView2/Chromium 종료 노이즈 억제.
    #   pywebview 창 해제 후 Chromium 내부 C++ 코드가 stderr 로 직접 출력하는
    #   `Failed to unregister class Chrome_WidgetWin_0. Error = 1411` 노이즈는
    #   WebView2 의 알려진 클린업 경고로 앱 동작엔 영향이 없다. Python 의
    #   sys.stderr 래핑으로는 잡히지 않으므로 (native 코드가 OS fd 2 를 직접 씀)
    #   OS level 로 stderr 를 nul 로 리다이렉트한다. 이 시점 이후 발생하는 출력은
    #   정상 종료 과정 로그뿐이라 억제해도 안전.
    try:
        if sys.platform == "win32":
            _nul = os.open(os.devnull, os.O_WRONLY)
            os.dup2(_nul, 2)
    except Exception:
        pass

    # 7. v1.0: 강제 종료 타이머 — daemon 스레드/uvicorn이 안 죽을 경우 대비
    def _force_exit():
        time.sleep(3)
        os._exit(0)

    threading.Thread(target=_force_exit, daemon=True).start()

# ---------------------------------------------------------------------------
# Window events
# ---------------------------------------------------------------------------

_x_hidden_toast_shown = False  # 세션당 최초 X 누름에만 안내 토스트

def on_window_closing():
    """
    X 버튼 단일 정책 (v4.11.8, 2026-04-24):
      트레이가 가용하면 → 무조건 트레이로 숨김 (autostart 설정과 무관).
      세션당 최초 1회만 "트레이로 숨겼어요" 네이티브 토스트로 안내.
      트레이가 없으면 (safe-mode 등) → 정상 종료.

    v4.11.12 (2026-04-25) 정리:
      1) 트레이 메뉴 '종료' 에서 호출된 경우(shutdown 이미 진행 중) → 안내 토스트
         절대 금지 + 창 정상 닫힘 허용. 기존엔 '종료' 에서도 X 이벤트가 발생하면서
         풍선이 떠서 사용자 혼란 유발.
      2) 방해금지(notifications_enabled=False) 상태면 교육용 토스트도 억제.
    """
    global _x_hidden_toast_shown
    # (1) 프로그램 종료 중이면 풍선 없이 창 닫음 — 트레이 → 종료 경로
    if app_state.shutdown_event.is_set():
        return True
    # 🔴 2026-06-12 트레이 standby: X = 창 _destroy_ → WebView2 회수 → 트레이 standby 복귀.
    #   옛 hide()(return False)는 WebView2 가 안 죽어 메모리 절감 0 이라 폐기. destroy 후
    #   on_window_closed → webview.start() 반환 → 슈퍼바이저 루프가 reset_video 후 다시 대기.
    if _tray_manager:
        # 최초 1회 교육용 토스트 — "앱이 사라졌다" 오해 방지. DND 면 생략.
        if not _x_hidden_toast_shown and app_state.config.get("notifications_enabled", True):
            _x_hidden_toast_shown = True
            try:
                from backend.native_notify import desktop_mini_popup
                desktop_mini_popup(
                    title="캐치박스가 트레이에 숨어있어요",
                    body="오른쪽 아래 트레이 아이콘을 클릭하면 다시 열려요. 완전 종료는 트레이 → 종료.",
                    channel="tray",
                )
            except Exception as _toast_err:
                logger.debug(f"first-hide toast skipped: {_toast_err}")
    return True  # destroy 허용 → on_window_closed → 슈퍼바이저 루프 standby 복귀


def on_window_closed():
    """창 destroy 시. 🔴 2026-06-12 standby 모델: 창 닫힘 ≠ 앱 종료.
    webview.start() 가 반환 → 슈퍼바이저 루프가 reset_video 후 다시 open_request 대기(standby).
    진짜 종료(트레이 '종료')는 _shutdown_all 이 shutdown_event 를 set 해 루프가 탈출한다."""
    logger.info("Window closed (→ 트레이 standby, 종료 아님).")
    # 🔴 _shutdown_all() 호출 _제거_ — 옛 모델(창=앱 수명)의 잔재. standby 에선 종료 트리거 X.

# ---------------------------------------------------------------------------
# Application entry point
# ---------------------------------------------------------------------------

_mutex_handle = None  # 전역 Mutex 핸들 — shutdown 시 명시적 해제

def _acquire_single_instance_lock():
    """
    중복 실행 방지 — Windows Named Mutex.
    이미 실행 중이면 기존 창을 활성화하고 False 반환 (호출자가 sys.exit).

    Phase 6-D8 (2026-05-24) — 우클릭 공유 시 중복 실행 fix:
      ① Global\\ → Local\\ : 일반 사용자 권한으로 Global\\ mutex 생성 시
         ERROR_ACCESS_DENIED (5) 가 떨어져 CreateMutexW 가 NULL 반환했음.
         이전 코드는 last_error == 183 만 체크해서 _NULL handle + return True_
         → 두 번째 인스턴스도 진행 = 중복 실행.
      ② FindWindowW("캐치박스") → "CatchBox" : Phase 6-D5 에서 윈도우 title
         을 "CatchBox" 로 변경했으므로 "캐치박스" 검색이 못 찾음.
      ③ handle NULL 체크 강화 — CreateMutexW 실패 시 즉시 로그 + return True
         (안전 fallback, 첫 부팅은 막지 않음).
    """
    global _mutex_handle
    if os.name != "nt":
        return True
    try:
        import ctypes
        kernel32 = ctypes.windll.kernel32
        # Local\\ = 현재 사용자 세션 — 권한 거부 없음. 중복 실행 차단엔 충분.
        mutex_name = "Local\\CatchBox_SingleInstance_v1"
        handle = kernel32.CreateMutexW(None, True, mutex_name)
        last_error = kernel32.GetLastError()

        # CreateMutexW 자체 실패 (handle == 0) — 권한 / OOM / 시스템 오류.
        # mutex 못 만들면 _중복 차단 불가_ — 안전 fallback (첫 부팅 허용).
        if not handle:
            logger.warning(
                f"CreateMutexW returned NULL (last_error={last_error}) — "
                f"single-instance check disabled this run."
            )
            return True

        if last_error == 183:  # ERROR_ALREADY_EXISTS
            logger.warning("CatchBox is already running. Activating existing window.")
            # 기존 창 활성화 시도 — title 은 "CatchBox" (Phase 6-D5 정합)
            user32 = ctypes.windll.user32
            hwnd = user32.FindWindowW(None, "CatchBox")
            if hwnd:
                SW_RESTORE = 9
                user32.ShowWindow(hwnd, SW_RESTORE)
                user32.SetForegroundWindow(hwnd)
            else:
                logger.info("Existing window not found by title — IPC fallback expected.")
            # 두 번째 인스턴스는 _즉시_ False 반환 (sys.exit). 옛 1.5s 대기 로직 폐기.
            kernel32.CloseHandle(handle)
            return False

        # 첫 인스턴스 — mutex 핸들 전역 보존
        _mutex_handle = handle
        return True
    except Exception as e:
        logger.warning(f"Single instance check exception: {e} — safe fallback (allow run)")
        return True


def _release_single_instance_lock():
    """Mutex 핸들 명시적 해제 — 즉시 재실행 가능하게."""
    global _mutex_handle
    if _mutex_handle and os.name == "nt":
        try:
            import ctypes
            ctypes.windll.kernel32.ReleaseMutex(_mutex_handle)
            ctypes.windll.kernel32.CloseHandle(_mutex_handle)
            _mutex_handle = None
            logger.debug("Single instance mutex released.")
        except Exception:
            pass


def _parse_share_arg() -> Optional[str]:
    """Phase 5 (2026-05-23): `--share <path>` 인자 추출.

    탐색기 우클릭 "캐치박스로 공유" → Windows 가 `CatchBox.exe --share "%1"` 실행.
    %1 은 선택된 파일/폴더 경로. 빈값/없음이면 None.
    """
    argv = sys.argv
    for i, a in enumerate(argv):
        if a == "--share" and i + 1 < len(argv):
            raw = argv[i + 1]
            if raw and not raw.startswith("--"):
                return raw
        if a.startswith("--share="):
            raw = a[len("--share="):]
            if raw:
                return raw
    return None


def _parse_open_arg() -> Optional[str]:
    """🔗 2026-06-19 Slice 2b: `--open <path>` 인자 추출 (탐색기 더블클릭 → 연결프로그램 CatchBox)."""
    argv = sys.argv
    for i, a in enumerate(argv):
        if a == "--open" and i + 1 < len(argv):
            raw = argv[i + 1]
            if raw and not raw.startswith("--"):
                return raw
        if a.startswith("--open="):
            raw = a[len("--open="):]
            if raw:
                return raw
    return None


def _runtime_port_file() -> "Path":
    """현재 실행 중인 캐치박스의 HTTP 포트를 기록하는 파일.
    Phase 5 (2026-05-23): 두 번째 인스턴스 (`--share`) 가 IPC 대상 포트를 찾을 때 사용.
    """
    return DATA_DIR / "runtime_port.txt"


def _write_runtime_port(port: int) -> None:
    try:
        _runtime_port_file().write_text(str(port), encoding="utf-8")
    except Exception as e:
        logger.debug(f"runtime port write failed: {e}")


def _read_runtime_port() -> Optional[int]:
    try:
        v = _runtime_port_file().read_text(encoding="utf-8").strip()
        return int(v) if v else None
    except Exception:
        return None


def _send_share_request_ipc(path: str) -> bool:
    """이미 실행 중인 캐치박스 인스턴스에 공유 요청 전달 (Phase 5).

    /api/system/share-request 로 POST. 성공이면 True.
    포트는 runtime_port.txt → 기본 8080 → 8000 순으로 시도.
    """
    import urllib.request
    import json as _json
    candidates = []
    rp = _read_runtime_port()
    if rp:
        candidates.append(rp)
    # 폴백 — 자주 쓰이는 기본값
    for p in (8080, 8000):
        if p not in candidates:
            candidates.append(p)
    body = _json.dumps({"path": path}).encode("utf-8")
    for port in candidates:
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/system/share-request",
                data=body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req, timeout=2.0) as resp:
                if resp.status == 200:
                    logger.info(f"[share-ipc] forwarded path to existing instance on :{port}")
                    return True
        except Exception as e:
            logger.debug(f"[share-ipc] :{port} failed: {e}")
            continue
    return False


def _send_open_request_ipc() -> bool:
    """🔴 2026-06-12 standby: 2차 인스턴스 → 기존 인스턴스에게 '창 열어줘' (POST /api/system/open-request).
    standby(창 없음)에선 FindWindowW 활성화가 안 되므로 이 IPC 가 유일한 '앱 띄우기' 경로."""
    import urllib.request
    candidates = []
    rp = _read_runtime_port()
    if rp:
        candidates.append(rp)
    for p in (8080, 8000):
        if p not in candidates:
            candidates.append(p)
    for port in candidates:
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/system/open-request",
                data=b"{}", headers={"Content-Type": "application/json"}, method="POST",
            )
            with urllib.request.urlopen(req, timeout=2.0) as resp:
                if resp.status == 200:
                    logger.info(f"[open-ipc] requested existing instance to open window on :{port}")
                    return True
        except Exception as e:
            logger.debug(f"[open-ipc] :{port} failed: {e}")
            continue
    return False


def _send_open_file_ipc(path: str) -> bool:
    """🔗 2026-06-19 Slice 2b: 2차 인스턴스(--open) → 첫 인스턴스에 path 전달 (POST /api/system/open-file)."""
    import urllib.request
    import json as _json
    candidates = []
    rp = _read_runtime_port()
    if rp:
        candidates.append(rp)
    for p in (8080, 8000):
        if p not in candidates:
            candidates.append(p)
    body = _json.dumps({"path": path}).encode("utf-8")
    for port in candidates:
        try:
            req = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/system/open-file",
                data=body, headers={"Content-Type": "application/json"}, method="POST",
            )
            with urllib.request.urlopen(req, timeout=3.0) as resp:
                if resp.status == 200:
                    logger.info(f"[openfile-ipc] forwarded path to existing instance on :{port}")
                    return True
        except Exception as e:
            logger.debug(f"[openfile-ipc] :{port} failed: {e}")
            continue
    return False


def start():
    """Main entry point. pywebview runs on the main thread."""
    global _tray_manager

    # 🔗 2026-06-19 Slice 2b: 인스톨러/언인스톨러용 — 파일연결만 등록/해제하고 즉시 종료(서버·창 X).
    #   언인스톨 시 InnoSetup [UninstallRun] 이 CatchBox.exe --unregister-assoc 호출(메모리 의무).
    if "--unregister-assoc" in sys.argv:
        try:
            from backend import shell_integration as _shell
            _shell.unregister_all_file_integration()
        except Exception:
            pass
        sys.exit(0)
    if "--register-assoc" in sys.argv:
        try:
            from backend import shell_integration as _shell
            _shell.register_all_file_integration()
        except Exception:
            pass
        sys.exit(0)

    # Phase 5 (2026-05-23): --share <path> 인자 처리.
    #   탐색기 우클릭 "캐치박스로 공유" → Windows 가 이 인자로 호출.
    #   ① 기존 인스턴스 살아있으면 → HTTP IPC 로 path 전달 후 _이 프로세스_ 즉시 종료
    #   ② 새 인스턴스면 → 정상 부팅 후 공유 모달 진입 (path 를 app_state 에 stash)
    _share_path = _parse_share_arg()
    if _share_path:
        logger.info(f"[boot] launched with --share path={_share_path!r}")
    # 🔗 2026-06-19 Slice 2b: 탐색기 더블클릭(연결프로그램) → CatchBox.exe --open "%1"
    _open_path = _parse_open_arg()
    if _open_path:
        logger.info(f"[boot] launched with --open path={_open_path!r}")

    # 중복 실행 방지
    if not _acquire_single_instance_lock():
        # mutex 획득 실패 = 이미 실행 중. --share path 있으면 IPC 로 전달 후 종료.
        # Phase 6-D8 (2026-05-24): IPC 실패해도 _두 번째 인스턴스 진입 차단_.
        #   사용자 의도 = "중복 실행 막아주세요". IPC 실패 시 _자체 부팅_ 하면 중복 발생.
        #   기존 인스턴스가 살아있는데 IPC 만 실패 (방화벽/포트 변경 등) = 사용자가
        #   다시 시도하면 됨. 중복 윈도우보다 _시도 재발_ 이 덜 혼란스러움.
        if _share_path:
            ok = _send_share_request_ipc(_share_path)
            if ok:
                logger.info("[share-ipc] handed off to existing instance — exiting.")
            else:
                logger.warning(
                    "[share-ipc] 기존 인스턴스에 전달 실패 — 중복 진입 차단 정책상 "
                    "이 프로세스도 종료. 사용자가 다시 시도해야 함."
                )
        elif _open_path:
            # 🔗 탐색기 더블클릭 --open: 기존 인스턴스에 path 전달(resolve+뷰어는 거기서) 후 종료.
            ok = _send_open_file_ipc(_open_path)
            logger.info(f"[openfile-ipc] handed off ({'ok' if ok else 'fail'}) — exiting.")
        else:
            # 🔴 2026-06-12 standby: 인자 없는 2차 실행(더블클릭) = "창 열어줘". standby 엔 창이 없어
            #   _acquire_lock 의 FindWindowW 활성화가 실패하므로, open IPC 로 기존 인스턴스에게 창 생성 요청.
            ok = _send_open_request_ipc()
            logger.info(f"[single-instance] 이미 실행 중 — open 요청 전송({'성공' if ok else '실패'}) 후 종료.")
        sys.exit(0)

    # mutex 획득 성공 = 첫 인스턴스. --share path 가 있으면 app_state 에 stash.
    # Phase 5-R8 (2026-05-23): --share 로 부팅 시 메인 윈도우는 _숨김_ 시작.
    #   watcher 가 트레이뷰만 띄우고 액션 시트 호출. 사용자가 _옛 메인 화면_ 보지 않게.
    if _share_path:
        app_state.pending_share_path = _share_path
        app_state.start_hidden = True
        logger.info(f"[share-arg] 초기 공유 요청 path={_share_path!r} (start_hidden=True)")
    elif _open_path:
        # 🔗 2026-06-19 --open: 창을 _보여서_ 파일을 띄움(공유처럼 숨기지 않음).
        app_state.pending_open_path = _open_path
        logger.info(f"[open-arg] 초기 열기 요청 path={_open_path!r}")

    # 2026-06-05: 옛 우클릭 "캐치박스로 공유"(Phase 5) 메뉴 제거(폐기).
    # 🔗 2026-06-19 Slice 2b: 연결프로그램(Open with) 등록 — 지원 확장자 더블클릭 → CatchBox.
    try:
        from backend import shell_integration as _shell
        _shell.uninstall_shell_menu()                # 옛 우클릭 공유 메뉴 제거
        _shell.ensure_file_assoc_registered()        # 파일연결 등록(멱등 + command 갱신)
    except Exception as _e:
        logger.debug(f"[shell] register/uninstall skipped (non-fatal): {_e}")

    # Parse --safe-mode flag
    if "--safe-mode" in sys.argv:
        app_state.safe_mode = True
        logger.info("*** SAFE MODE enabled — tray, channel monitor disabled ***")

    # v4.11.8 (2026-04-24): --tray 플래그 → 윈도우 숨김으로 시작 (트레이-전용 모드).
    #   Windows 시작 시 자동 실행 경로 (작업 스케줄러 + HKCU\Run 양쪽 전부) 에서
    #   이 플래그로 호출하면 스플래시도 안 보이고 바로 트레이에만 상주.
    #   사용자가 트레이 아이콘 클릭 → window.show() 로 화면 복원.
    if "--tray" in sys.argv:
        app_state.start_hidden = True
        logger.info("*** TRAY MODE — window starts hidden, tray only ***")

    # 포트 결정: config에 고정 포트가 있으면 우선 사용, 실패 시 동적 할당
    preferred_port = app_state.config.get("mobile_transfer_port", 8000)
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as _s:
            _s.bind(("0.0.0.0", preferred_port))
        port = preferred_port
        logger.debug(f"Using configured port: {port}")
    except OSError:
        port = find_free_port()
        logger.warning(f"Port {preferred_port} in use, falling back to dynamic port: {port}")
    app_state.port = port
    # Phase 5 (2026-05-23): runtime port 기록 — 두 번째 인스턴스 IPC 가 이걸 읽음.
    _write_runtime_port(port)

    # Resolve LAN IP for mobile transfer QR codes
    try:
        from backend.mobile_transfer import get_local_ip
        app_state.lan_ip = get_local_ip()
    except Exception:
        app_state.lan_ip = "127.0.0.1"

    logger.info(f"CatchBox starting on port {port} (LAN IP: {app_state.lan_ip})")

    # ---------------------------------------------------------------
    # v1.0 고속 부팅: 윈도우 껍데기 먼저, 서버는 백그라운드
    # ---------------------------------------------------------------

    # Stage 5-G (2026-04-19): 창 헬퍼는 모듈 레벨로 이동됨
    # (_get_dpi_scale, _get_virtual_screen_bounds, _get_primary_workarea,
    #  _is_position_visible, _compute_safe_position). 아래 코드는 모두 동일 이름으로
    # 모듈 스코프의 버전을 참조한다.

    # ------------------------------------------------------------------
    # 1. 창 크기 복원 기능 비활성화 (v4.8 · 2026-04-21)
    # ------------------------------------------------------------------
    #   과거에는 이전 세션의 창 크기/위치를 config.json 에 저장해서 복원했으나,
    #   DPI 스케일 변환 오차(예: 저장 920 → 복원 900)가 반복적으로 발생하여
    #   "매번 같은 크기로 열리지 않는" 사용자 혼란을 유발. 단순화를 위해
    #   복원 기능 자체를 제거하고, 프로그램 시작 시 **항상 기본 1440x926** 에
    #   주 모니터 안전 좌표로 시작하도록 변경. (v4.11.7.11 · 920→926)
    #
    #   저장 측(_save_window_geometry / events.resized·moved 바인딩)도 무력화
    #   하여 config.json 에 불필요한 noise 가 쌓이지 않도록 함.
    #
    #   나중에 복원 기능을 재도입하려면 이 블록과 event 바인딩 주석을 되돌리면 됨.
    # 2026-05-13 (LAYOUT-POLISH v1.2): 1440x926 → 1280x820. 캐치박스는 생활형 데스크탑
    #   유틸리티이므로 첫 실행 창을 너무 크지 않게. 1280px 폭에서 홈 카드 4+1, 모바일
    #   가져오기 QR + 수신함 2 컬럼, 모바일 보내기 채팅 모두 자연스럽게 들어옴.
    # 2026-05-16: 기본 높이 820→830 — 홈 튜토리얼 화면(슬라이드+가이드+카드 2개) 세로 스크롤 제거.
    _saved_w, _saved_h = 1280, 830
    _saved_x, _saved_y = None, None
    _ws = {}  # 아래 코드의 _ws.get("scale") 호환용 더미

    if _saved_x is not None and _saved_y is not None:
        try:
            _vbounds = _get_virtual_screen_bounds()
            # scale이 저장 안 된 구버전 config는 현재 DPI scale 사용
            _saved_scale = _ws.get("scale") or _get_dpi_scale()
            _phys_x = int(_saved_x * _saved_scale)
            _phys_y = int(_saved_y * _saved_scale)
            _phys_w = int(_saved_w * _saved_scale)
            _phys_h = int(_saved_h * _saved_scale)

            if not _is_position_visible(_phys_x, _phys_y, _phys_w, _phys_h, _vbounds):
                # v4.5: off-screen → 주 모니터 중앙 안전 좌표로 강제 복구
                _safe_x, _safe_y = _compute_safe_position(_saved_w, _saved_h)
                logger.warning(
                    f"Saved position off-screen (logical={_saved_x},{_saved_y}, "
                    f"physical={_phys_x},{_phys_y}, size={_phys_w}x{_phys_h}, "
                    f"screen={_vbounds}). Recovering to safe=({_safe_x},{_safe_y}).")
                _saved_x, _saved_y = _safe_x, _safe_y
        except Exception as _e:
            logger.warning(f"Screen bounds check failed: {_e}")
            _safe_x, _safe_y = _compute_safe_position(_saved_w, _saved_h)
            _saved_x, _saved_y = _safe_x, _safe_y
    else:
        # 저장 좌표 없음 — 안전 좌표로 시작
        _saved_x, _saved_y = _compute_safe_position(_saved_w, _saved_h)

    # v4.6: 주 모니터 작업영역 경계에 clamp — 부분적으로 잘리는 것도 방지
    try:
        _wa = _get_primary_workarea()
        _sc = _get_dpi_scale()
        _wa_lx = int(_wa[0] / _sc)
        _wa_ly = int(_wa[1] / _sc)
        _wa_lr = int((_wa[0] + _wa[2]) / _sc)  # 작업영역 오른쪽 끝 (논리)
        _wa_lb = int((_wa[1] + _wa[3]) / _sc)  # 작업영역 아래쪽 끝 (논리)
        # 오른쪽/아래쪽 잘림 방지
        if _saved_x + _saved_w > _wa_lr:
            _saved_x = max(_wa_lx, _wa_lr - _saved_w)
        if _saved_y + _saved_h > _wa_lb:
            _saved_y = max(_wa_ly, _wa_lb - _saved_h)
        # 왼쪽/위쪽 잘림 방지
        if _saved_x < _wa_lx:
            _saved_x = _wa_lx
        if _saved_y < _wa_ly:
            _saved_y = _wa_ly
        logger.debug(f"Final window position: ({_saved_x},{_saved_y}) {_saved_w}x{_saved_h} "
                     f"(workarea: {_wa_lx},{_wa_ly}~{_wa_lr},{_wa_lb})")
    except Exception as _clamp_e:
        logger.warning(f"Position clamp failed: {_clamp_e}")

    # 3. 스플래시 HTML — 서버 대기 없이 즉시 윈도우 표시 (외부 리소스 의존 없음)
    #    Phase 6-U16 (2026-05-25): 라이트웜(amber) 캐릭터 스플래시 → 트레이뷰 톤 모래시계 스플래시.
    #    - 배경: tray-view 디자인 시스템 v2 토큰 (다크 #070B14 / 라이트 #F5F7FA, prefers-color-scheme)
    #    - 액센트: cyan #38BDF8 (다크) / blue #2563EB (라이트)
    #    - 로딩 표시: 모래시계 이모지 ⏳ + 스피너 (캐치몽 캐릭터 의존 0)
    # 🔴 부팅 스플래시 = 앱(index.html)과 _완전히 동일한_ 블루베리(#5558D9) 중앙 스피너.
    #   이모지·텍스트·시안색 제거 → 스플래시→앱 전환 시 색·모양 안 바뀜(통일). (2026-06-10)
    _splash_html = """
    <!DOCTYPE html><html lang="ko"><head><meta charset="UTF-8">
    <style>
      * { margin:0; padding:0; box-sizing:border-box; }
      html, body { height:100%; background:#000; overflow:hidden; }
      .splash { display:flex; align-items:center; justify-content:center; height:100%; }
      .cb-spinner { width:36px; height:36px; border-radius:50%;
                    border:3px solid rgba(255,255,255,0.13); border-top-color:#5558D9;
                    animation:cb-spin .8s linear infinite; }
      @keyframes cb-spin { to { transform:rotate(360deg); } }
    </style></head><body><div class="splash"><div class="cb-spinner"></div></div></body></html>
    """

    # Phase 6-D5 (2026-05-24): legacy main window 완전 제거 — 첫 윈도우가 곧 tray-view.
    #   사용자 결정: "main.py 에서 legacy main window 관련된걸 모두 없애야해. 의존성 0."
    #   이전: 1280x820 큰 frame + app.html + hide() 임시방편 (탐색기 우클릭 시 z-order 튀어나옴).
    #   현재: _create_tray_view_window 와 _동일한_ 480x820 tray-view 인자로 첫 윈도우 생성.
    #         이게 곧 _tray_view_window 가 됨 (alias). app.html 의존 0, 부팅 시간 단축.
    # Phase D-1 (2026-06-01): 트레이뷰 폐기 → hub 가 얼굴. 부팅 창 = 표준 OS 창.
    #   480×820 프레임리스 우하단 트레이 → 1280×800 OS테두리 중앙(닫기/이동/리사이즈).
    #   사용자 결정: "프레임리스=커스텀이라 범용성↓, OS테두리=안정. 표준창." 트레이뷰에서
    #   가져올 자산은 채팅 하나뿐(hub 에 앨범 붙인 방식으로 추후 이식).
    # 🔴 유튜브 PC 앱 표준 크기(~1500x920)로 _크게_. 화면 작업영역에 맞춰 적응(작은 화면은 축소).
    #   create_window width/height = 논리 픽셀. workarea(physical) / DPI scale = 논리.
    #   사진·영상·음악을 무난히 소화하려면 넓은 표준이 보기 좋음 (2026-06-07 사용자 요청).
    _HUB_WIN_W, _HUB_WIN_H = 1280, 800   # 폴백 기본값
    # 화면 _정중앙_ 배치. 작업영역(taskbar 제외) 기준이라 작업표시줄을 안 가림.
    try:
        _hub_scale = _get_dpi_scale() or 1.0
        _wa_x, _wa_y, _wa_w, _wa_h = _get_primary_workarea()
        _lw = _wa_w / _hub_scale            # 논리 작업영역 폭
        _lh = _wa_h / _hub_scale            # 논리 작업영역 높이
        _HUB_WIN_W = int(max(1100, min(1500, _lw * 0.92)))
        _HUB_WIN_H = int(max(720, min(940, _lh * 0.94)))
        _hub_x = int(_wa_x / _hub_scale + (_lw - _HUB_WIN_W) / 2)
        _hub_y = int(_wa_y / _hub_scale + (_lh - _HUB_WIN_H) / 2)
    except Exception:
        _hub_x, _hub_y = None, None  # 실패 시 pywebview 기본 위치
    logger.debug(
        f"[boot] primary window (=hub) {_HUB_WIN_W}x{_HUB_WIN_H} "
        f"center=({_hub_x},{_hub_y}) (DPI scale={_get_dpi_scale():.2f})"
    )

    # ════════════════════════════════════════════════════════════════════
    # 🔴 2026-06-12 트레이 standby (직렬 webview.start 슈퍼바이저 루프).
    #   부팅 = 서버+트레이+콜백 _1회_ 시작(데몬 스레드, 창과 무관). 메인스레드는 아래(Edit B)
    #   open_request 를 wait → standby(WebView2 0개). 트레이'열기'/2차실행IPC/--share/채팅이
    #   open_request.set() → _window_cycle()(창 생성 + webview.start 블록). X(destroy) → 반환 →
    #   reset_video → 다시 standby. 트레이'종료' → shutdown_event + open_request 로 루프 탈출.
    # ════════════════════════════════════════════════════════════════════

    # 5-a. FastAPI 서버 시작 + bind probe (1회). nav_host 는 dict 로 _window_cycle 에 공유.
    _nav_host_holder = {"host": "127.0.0.1"}
    server_thread = threading.Thread(target=run_server, args=(port,), daemon=True)
    server_thread.start()
    time.sleep(0.05)
    _probe_ok = False
    for _ in range(60):
        try:
            with socket.create_connection(("127.0.0.1", port), timeout=0.1):
                _probe_ok = True
                break
        except (ConnectionRefusedError, OSError):
            pass
        time.sleep(0.05)
    if not _probe_ok:
        logger.warning(f"[server] probe 실패 (port {port}) — localhost 폴백")
        _nav_host_holder["host"] = "localhost"
    app_state.nav_host = _nav_host_holder["host"]   # 🔴 모듈 _make_hub_window 가 읽음
    logger.info(f"[server] runtime ready (port {port}, nav_host={_nav_host_holder['host']}, probe_ok={_probe_ok})")

    # 5-b. 토스트 클릭/채팅 도착 콜백 등록 (1회) — app_state.webview_window 를 읽어 사이클 무관 동작.
    try:
        from backend.native_notify import set_post_focus_callback
        def _on_post_focus(channel: str):
            if channel in ("knock", "share_link"):
                try:
                    win = app_state.webview_window
                    if win:
                        win.evaluate_js(
                            "if(typeof switchView==='function') switchView('view-catchtube','tube');"
                        )
                except Exception as e:
                    logger.debug(f"[v5.1] post_focus evaluate_js failed: {e}")
        set_post_focus_callback(_on_post_focus)
    except Exception as e:
        logger.debug(f"[v5.1] post_focus callback registration failed: {e}")
    try:
        from backend.native_notify import set_chat_arrival_callback
        set_chat_arrival_callback(_summon_hub_for_chat)
        # 🔗 2026-06-19 Slice 2b: 탐색기 더블클릭(--open) IPC → 파일 열기 콜백
        from backend.native_notify import set_open_file_callback
        set_open_file_callback(_on_open_file_request)
    except Exception as e:
        logger.debug(f"[chat] arrival callback registration failed: {e}")

    def _start_tray_async():
        """Phase 6-D7 (2026-05-24): Chromium 초기화 _전_ 에 트레이 아이콘 즉시 띄움.
        사용자가 까만 chromium 화면 (~0.82s) 대신 트레이 아이콘으로 "켜졌다" 즉시 인지."""
        global _tray_manager
        if app_state.safe_mode:
            return
        try:
            from backend.tray import TrayManager, is_autostart_enabled
            _tray_manager = TrayManager(
                on_show_window=_tray_show_window,
                on_toggle_ontop=_tray_toggle_ontop,
                on_exit=_tray_exit,
                on_toggle_notifications=_tray_toggle_notifications,
                on_toggle_autostart=_tray_toggle_autostart,  # v4.11.12: config + WS 동기화
                on_open_chat=_tray_open_chat,                 # 🔴 2026-06-12 나에게 보내기(채팅 미니창)
                on_open_music=_tray_open_music,               #   음악플레이어: 열기
                on_toggle_music=_tray_toggle_music,           #   음악플레이어: 재생/정지
                on_stop_music=_tray_stop_music,               #   음악플레이어: 끄기
                get_music_active=_tray_music_active,           # 🔵 재생 중? (정지 항목 노출·열기 동반)
                get_notifications_enabled=lambda: bool(
                    app_state.config.get("notifications_enabled", True)
                ),
                get_autostart_enabled=lambda: bool(
                    app_state.config.get("autostart_enabled", False)
                ),
                # Phase 6-U46 (2026-05-26): 트레이뷰 본체 로고 (#cbx-logo SVG, #38BDF8 단색)
                #   에서 직접 렌더한 tray.ico 사용. app.ico/favicon.ico/tray.ico 모두 _같은
                #   디자인_ (multi-size 16~256, 그라데이션 X). 통일된 브랜드 인식.
                icon_path=BUNDLE_DIR / "assets" / "v2" / "system" / "tray.ico",
                api_port=port,
            )
            _tray_manager.start()
            app_state._tray_manager = _tray_manager

            # v4.11.12: registry 가 진실의 원천 — config 는 registry 값에 맞춰 보정.
            try:
                reg_state = bool(is_autostart_enabled())
                cfg_state = bool(app_state.config.get("autostart_enabled", False))
                if reg_state != cfg_state:
                    app_state.config.set("autostart_enabled", reg_state)
                    logger.info(f"autostart config synced to registry: {reg_state}")
                _tray_manager._autostart_enabled = reg_state
            except Exception:
                pass
        except Exception as e:
            logger.warning(f"System tray failed to start: {e}")
            _tray_manager = None

    # Phase 6-D7: 트레이를 _가장 먼저_ 띄움 (Chromium 초기화와 병렬).
    #   webview.create_window 는 즉시 반환 (실제 chromium init 은 webview.start 시).
    #   pystray.Icon.run 자체가 별도 thread 라 즉시 visible — 사용자 체감 부팅 0.3s 이내.
    tray_thread = threading.Thread(target=_start_tray_async, name="TrayInit", daemon=True)
    tray_thread.start()

    # DRAG_REGION (1회) + 창 아이콘
    try:
        webview.settings['DRAG_REGION_SELECTOR'] = '.cb-drag-region'
        webview.settings['DRAG_REGION_DIRECT_TARGET_ONLY'] = True
    except Exception as _e:
        logger.debug(f"[v4] DRAG_REGION_SELECTOR set failed: {_e}")

    # 🔤 2026-06-22 로컬 글꼴 — 편집기(rhwp-studio) 환경설정의 '로컬 글꼴 감지하기'는 내장 기능이지만,
    #   그 내부 window.queryLocalFonts(Local Font Access API)를 WebView2 가 기본 차단(프롬프트조차 안 뜸).
    #   → CoreWebView2.PermissionRequested 에서 LocalFonts 권한을 _자동 허용_ 해야 내장 감지가 PC 폰트를
    #   읽음(HOP 동작과 동일). webview.start 전(클래스 패치)에 해두면 이후 모든 창에 적용.
    try:
        from webview.platforms import edgechromium as _edge
        from Microsoft.Web.WebView2.Core import (
            CoreWebView2PermissionKind as _CB_PK,
            CoreWebView2PermissionState as _CB_PS,
        )
        if not getattr(_edge.EdgeChrome, "_cb_localfonts_patched", False):
            _cb_orig_ready = _edge.EdgeChrome.on_webview_ready
            def _cb_ready_with_perms(self, sender, args, _o=_cb_orig_ready):
                _o(self, sender, args)
                try:
                    def _on_perm(s, e):
                        try:
                            if e.PermissionKind == _CB_PK.LocalFonts:
                                e.State = _CB_PS.Allow   # 'PC에 설치된 글꼴 감지' 허용
                        except Exception:
                            pass
                    self._cb_perm_handler = _on_perm     # GC 방지(델리게이트 참조 유지)
                    sender.CoreWebView2.PermissionRequested += _on_perm
                except Exception:
                    logger.debug("[localfonts] PermissionRequested hook failed", exc_info=True)
            _edge.EdgeChrome.on_webview_ready = _cb_ready_with_perms
            _edge.EdgeChrome._cb_localfonts_patched = True
            logger.info("[localfonts] WebView2 LocalFonts 권한 자동허용 활성화")
    except Exception as _e:
        logger.debug(f"[localfonts] patch skipped: {_e}")

    _icon_path = str(BUNDLE_DIR / "assets" / "v2" / "system" / "app.ico")

    # shutdown hooks (1회) — Windows shutdown/logoff/Ctrl+C 시 KV OFFLINE 신호.
    try:
        _register_shutdown_hooks()
    except Exception as e:
        logger.warning(f"shutdown hook registration failed: {e}")

    # ── per-window 사이클: open_request 마다 1회. 창 destroy 시 webview.start() 반환. ──
    def _window_cycle():
        # 🔴 standby → 첫 창 생성(트레이 '나에게 보내기'=chat, 그 외=hub). 모듈함수라 트레이가
        #   webview.start 도는 중엔 _보조 창_ 으로도 직접 호출(본체+채팅 공존). webview.start 는
        #   _모든_ 창이 닫힐 때까지 블록 → 반환 = 전부 닫힘 → standby.
        target = app_state.open_target
        app_state.open_target = "hub"
        if target == "chat":
            _make_chat_window()
        elif target == "music":
            try:
                _v4_bridge.open_music_window(resume=True)   # 트레이 열기(standby) = 현재 재생 복원
            except Exception:
                logger.exception("[supervisor] music window 생성 실패")
                _make_hub_window()               # 실패 시 hub 폴백
        else:
            _make_hub_window()
        # 🔵 2026-06-19 임시파일 누수 fix: 기본(private_mode=True)은 webview.start 마다 _새_
        #   %TEMP%\tmpXXXX\EBWebView 프로필을 만들고 안 지움 → 창 열 때마다 누적(9.7GB 사건).
        #   고정 storage_path + private_mode=False → _한 폴더 재사용_(WebView2 가 캐시 자체 관리·상한).
        try:
            _wv_dir = Path(app_state.data_dir) / "webview2"
            _wv_dir.mkdir(parents=True, exist_ok=True)
            _wv_storage = str(_wv_dir)
        except Exception:
            _wv_storage = None
        # 🔵 2026-06-20 창 떠있는 동안 = 굽기 저전력(워커↓) → UI(클릭·영상) 우선. (대형 폴더 추가 먹통 fix)
        try:
            from backend import baking_power
            baking_power.set_window_active(True)
        except Exception:
            pass
        if _wv_storage:
            webview.start(_bind_pywebview_dom, debug=False, icon=_icon_path,
                          private_mode=False, storage_path=_wv_storage)
        else:
            webview.start(_bind_pywebview_dom, debug=False, icon=_icon_path)
        # 모든 창 닫힘 → standby → 굽기 풀가동
        try:
            from backend import baking_power
            baking_power.set_window_active(False)
        except Exception:
            pass
        app_state.webview_window = None

    # ── 부팅: 일반 = 즉시 창 / --tray = standby(창 없이 대기) ──
    if not app_state.start_hidden:
        app_state.open_request.set()
    else:
        logger.info("[boot] --tray standby — 창 없이 트레이만 상주 (WebView2 미기동, 메모리 최소)")

    # ════════════════ 메인스레드 슈퍼바이저 루프 ════════════════
    while not app_state.shutdown_event.is_set():
        app_state.open_request.wait()
        app_state.open_request.clear()
        if app_state.shutdown_event.is_set():
            break
        try:
            _window_cycle()
        except Exception:
            logger.exception("[supervisor] window cycle 예외")
        # 창 닫힘 → mpv 풀 정리 (다음 사이클 = 깨끗한 재초기화). standby 복귀.
        try:
            from backend import native_player
            native_player.reset_video()
        except Exception:
            logger.debug("[supervisor] reset_video 예외", exc_info=True)

    # 루프 탈출 = 진짜 종료
    if not app_state.shutdown_event.is_set():
        _shutdown_all()
    logger.info("CatchBox exited.")


if __name__ == "__main__":
    start()
