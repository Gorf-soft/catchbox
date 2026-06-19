"""
CatchBox v1.0 - System Tray Integration
트레이 아이콘:
  - 왼쪽 클릭 → 화면 중앙 플로팅 입력창 (Claude Desktop 스타일)
  - 오른쪽 클릭 → 간단 컨텍스트 메뉴 (앱 표시 / 종료)
플로팅 입력창에 URL을 붙여넣으면 캐치박스 본체로 전달.
"""

import logging
import os
import sys
import threading
from pathlib import Path
from typing import Callable, Optional

logger = logging.getLogger("catchbox.tray")


# ---------------------------------------------------------------------------
# Windows 시작프로그램 등록/해제 헬퍼
# ---------------------------------------------------------------------------

_STARTUP_REG_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
_STARTUP_APP_NAME = "CatchBox"


def _get_exe_path() -> str:
    """현재 실행 중인 exe 경로 반환."""
    if getattr(sys, "frozen", False):
        return sys.executable
    return ""


def is_autostart_enabled() -> bool:
    """레지스트리에 자동 시작이 등록되어 있는지 확인."""
    if os.name != "nt":
        return False
    try:
        import winreg
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, _STARTUP_REG_KEY, 0, winreg.KEY_READ)
        try:
            winreg.QueryValueEx(key, _STARTUP_APP_NAME)
            return True
        except FileNotFoundError:
            return False
        finally:
            winreg.CloseKey(key)
    except Exception:
        return False


def set_autostart(enabled: bool):
    """레지스트리에 자동 시작 등록/해제."""
    if os.name != "nt":
        return
    try:
        import winreg
        key = winreg.OpenKey(winreg.HKEY_CURRENT_USER, _STARTUP_REG_KEY, 0, winreg.KEY_SET_VALUE)
        try:
            if enabled:
                exe = _get_exe_path()
                if exe:
                    # 🔴 2026-06-12: --tray 필수 — 없으면 부팅 시 인자 없이 실행돼 hub(전체 창)가
                    #   떠버림. 자동시작 = 트레이 standby 만(메모리 최소). main.py 가 --tray →
                    #   start_hidden=True → 창 미생성. (shell_integration.autostart_enable 과 동일 규약.)
                    winreg.SetValueEx(key, _STARTUP_APP_NAME, 0, winreg.REG_SZ, f'"{exe}" --tray')
                    logger.info(f"Autostart registered (tray standby): {exe} --tray")
            else:
                try:
                    winreg.DeleteValue(key, _STARTUP_APP_NAME)
                    logger.info("Autostart removed.")
                except FileNotFoundError:
                    pass
        finally:
            winreg.CloseKey(key)
    except Exception as e:
        logger.warning(f"Autostart registry error: {e}")


# ---------------------------------------------------------------------------
# Floating Quick-Input Window (Claude Desktop 스타일)
# ---------------------------------------------------------------------------

class FloatingInput:
    """
    화면 중앙에 표시되는 다크 테마 플로팅 입력창.
    URL 붙여넣기 → Enter → 캐치박스 본체로 전달 → 자동 닫힘.
    빈 화면 클릭(포커스 잃음) → 자동 닫힘.

    **스레드 안전**: Tkinter는 자신을 생성한 스레드에서만 호출해야 합니다.
    외부(pystray 등)에서는 _cmd 플래그만 세팅하고,
    Tkinter 스레드가 _poll_commands()로 자체 처리합니다.
    """

    # 외부 → Tkinter 스레드 통신용 명령 상수
    _CMD_NONE    = 0
    _CMD_SHOW    = 1
    _CMD_DISMISS = 2

    def __init__(self, on_submit: Callable[[str], None], icon_path: Optional[Path] = None):
        self._on_submit = on_submit
        self._icon_path = icon_path
        self._root = None          # Tkinter root — Tkinter 스레드에서만 접근
        self._alive = False        # Tkinter mainloop 실행 중 여부
        self._creating = False     # 스레드 생성 중 (중복 방지)
        self._cmd = self._CMD_NONE # 외부 스레드 → Tkinter 스레드 명령
        self._lock = threading.Lock()
        self._cooldown = 0.0       # 마지막 닫힌 시각 (재생성 쿨다운)

    @property
    def is_visible(self) -> bool:
        return self._alive

    def show(self):
        """
        플로팅 창 표시 (스레드 안전).
        - Tkinter 루프가 돌고 있으면 → 명령 플래그만 세팅 (Tkinter 스레드가 처리)
        - 생성 중이면 → 무시 (중복 스레드 방지)
        - 루프가 없으면 → 새 스레드에서 생성
        """
        import time as _time
        with self._lock:
            if self._alive:
                self._cmd = self._CMD_SHOW
                return
            if self._creating:
                return  # 이미 스레드 생성 중
            # 닫힌 직후 재생성 방지 (500ms 쿨다운)
            if _time.time() - self._cooldown < 0.5:
                return
            self._creating = True
        t = threading.Thread(target=self._create_window, daemon=True, name="FloatingInput")
        t.start()

    def dismiss(self):
        """창 닫기 (스레드 안전 — 명령 플래그만 세팅)."""
        with self._lock:
            if self._alive:
                self._cmd = self._CMD_DISMISS

    # ------------------------------------------------------------------
    # Tkinter 스레드 내부 — 명령 폴링
    # ------------------------------------------------------------------

    def _poll_commands(self, root, entry):
        """50ms 간격으로 외부 명령을 확인 (Tkinter 스레드에서 실행)."""
        cmd = self._cmd
        self._cmd = self._CMD_NONE

        if cmd == self._CMD_SHOW:
            try:
                root.deiconify()
                root.focus_force()
                entry.focus_set()
            except Exception:
                pass
        elif cmd == self._CMD_DISMISS:
            self._do_destroy(root)
            return  # mainloop 종료 → after 체인 중단

        try:
            root.after(50, lambda: self._poll_commands(root, entry))
        except Exception:
            pass

    # ------------------------------------------------------------------
    # Window creation (Tkinter 스레드)
    # ------------------------------------------------------------------

    # URL 감지 패턴 (붙여넣기 자동 제출용)
    _URL_RE = __import__("re").compile(
        r"https?://[^\s<>\"']+", __import__("re").IGNORECASE
    )

    def _create_window(self):
        try:
            import tkinter as tk
        except ImportError:
            logger.warning("Tkinter unavailable — floating input skipped")
            with self._lock:
                self._creating = False
            return

        try:
            root = tk.Tk()
            self._root = root
            root.withdraw()

            # ── 기본 설정 ──
            root.overrideredirect(True)
            root.attributes("-topmost", True)

            # ── Claude Desktop 스타일 색상 ──
            BG_BAR    = "#303030"     # 바 전체 배경 (Claude Desktop 참고)
            BG_INNER  = "#303030"     # 동일 톤
            FG_TEXT   = "#e0e0e0"
            FG_PLACE  = "#808080"
            ACCENT    = "#E8825A"     # 캐치박스 오렌지 (✺ 색상)

            root.configure(bg="#000000")  # 투명 역할

            # ── 크기 & 위치 (화면 중앙, 약간 위) ──
            win_w, win_h = 720, 56
            screen_w = root.winfo_screenwidth()
            screen_h = root.winfo_screenheight()
            x = (screen_w - win_w) // 2
            y = (screen_h - win_h) // 2 - 100
            root.geometry(f"{win_w}x{win_h}+{x}+{y}")

            # Windows 투명색 (검정을 투명으로) — 라운드 효과 시뮬레이션
            root.attributes("-transparentcolor", "#000000")

            # ── Canvas로 둥근 사각형 배경 ──
            canvas = tk.Canvas(
                root, width=win_w, height=win_h,
                bg="#000000", highlightthickness=0,
            )
            canvas.pack(fill="both", expand=True)

            # 둥근 사각형 그리기
            r = 16  # corner radius
            pad = 2
            x1, y1, x2, y2 = pad, pad, win_w - pad, win_h - pad
            # 라운드 모서리 (arc + rectangle 조합)
            canvas.create_arc(x1, y1, x1 + 2*r, y1 + 2*r, start=90, extent=90, fill=BG_BAR, outline=BG_BAR)
            canvas.create_arc(x2 - 2*r, y1, x2, y1 + 2*r, start=0, extent=90, fill=BG_BAR, outline=BG_BAR)
            canvas.create_arc(x1, y2 - 2*r, x1 + 2*r, y2, start=180, extent=90, fill=BG_BAR, outline=BG_BAR)
            canvas.create_arc(x2 - 2*r, y2 - 2*r, x2, y2, start=270, extent=90, fill=BG_BAR, outline=BG_BAR)
            canvas.create_rectangle(x1 + r, y1, x2 - r, y2, fill=BG_BAR, outline=BG_BAR)
            canvas.create_rectangle(x1, y1 + r, x2, y2 - r, fill=BG_BAR, outline=BG_BAR)

            # ── 내부 위젯을 Canvas 위에 배치 ──
            inner = tk.Frame(canvas, bg=BG_BAR)
            canvas.create_window(win_w // 2, win_h // 2, window=inner, width=win_w - 40, height=win_h - 12)

            # ── 아이콘 (캐치박스 이미지 또는 ✺) ──
            icon_image = None
            icon_label = None

            icon_file = None
            if self._icon_path and self._icon_path.exists():
                icon_file = self._icon_path
            else:
                # PyInstaller 빌드: sys._MEIPASS / 개발환경: 소스 루트
                if getattr(sys, "frozen", False):
                    _assets = Path(sys._MEIPASS) / "assets"
                else:
                    _assets = Path(__file__).parent.parent / "assets"
                for candidate in [
                    _assets / "48.png",
                    _assets / "64.png",
                ]:
                    if candidate.exists():
                        icon_file = candidate
                        break

            if icon_file:
                # 방법 1: PIL ImageTk (가장 깨끗)
                try:
                    from PIL import Image as PILImage, ImageTk
                    pil_img = PILImage.open(str(icon_file)).resize(
                        (28, 28), PILImage.LANCZOS
                    )
                    icon_image = ImageTk.PhotoImage(pil_img)
                    icon_label = tk.Label(inner, image=icon_image, bg=BG_BAR)
                    icon_label._photo = icon_image  # prevent GC
                except Exception as e1:
                    logger.debug(f"Floating icon PIL failed: {e1}")
                    icon_image = None
                    # 방법 2: tkinter 네이티브 PhotoImage (PNG 직접 로드)
                    try:
                        icon_image = tk.PhotoImage(file=str(icon_file))
                        # 28x28로 축소 (원본이 48 또는 64)
                        factor = max(1, icon_image.width() // 28)
                        if factor > 1:
                            icon_image = icon_image.subsample(factor, factor)
                        icon_label = tk.Label(inner, image=icon_image, bg=BG_BAR)
                        icon_label._photo = icon_image
                    except Exception as e2:
                        logger.debug(f"Floating icon tkinter fallback failed: {e2}")
                        icon_image = None

            if icon_label is None:
                icon_label = tk.Label(
                    inner, text="🔍", font=("Segoe UI Emoji", 16),
                    fg=ACCENT, bg=BG_BAR,
                )

            icon_label.pack(side="left", padx=(4, 12))

            # ── 입력 필드 (바 배경과 동일 — 경계선 없이 깔끔) ──
            entry_var = tk.StringVar()
            entry = tk.Entry(
                inner,
                textvariable=entry_var,
                font=("Segoe UI", 15),
                fg=FG_TEXT,
                bg=BG_BAR,
                insertbackground=FG_TEXT,
                insertwidth=2,
                relief="flat",
                border=0,
                highlightthickness=0,
            )
            entry.pack(side="left", fill="both", expand=True, pady=0)

            # 플레이스홀더
            placeholder = "무엇을 도와드릴까요?"

            def _on_focus_in(e=None):
                if entry.get() == placeholder:
                    entry.delete(0, "end")
                    entry.config(fg=FG_TEXT)

            def _on_focus_out(e=None):
                if not entry.get().strip():
                    entry.insert(0, placeholder)
                    entry.config(fg=FG_PLACE)

            entry.insert(0, placeholder)
            entry.config(fg=FG_PLACE)
            entry.bind("<FocusIn>", _on_focus_in)
            entry.bind("<FocusOut>", _on_focus_out)

            # ── 키 바인딩 ──
            def _submit_and_close():
                text = entry_var.get().strip()
                if text and text != placeholder:
                    self._on_submit(text)
                    self._do_destroy(root)

            def _on_enter(e=None):
                _submit_and_close()

            def _on_escape(e=None):
                self._do_destroy(root)

            entry.bind("<Return>", _on_enter)
            entry.bind("<Escape>", _on_escape)
            root.bind("<Escape>", _on_escape)

            # URL 붙여넣기 → 자동 제출 (약간 딜레이로 Entry 반영 대기)
            def _on_paste(e=None):
                root.after(100, _check_paste_url)

            def _check_paste_url():
                text = entry_var.get().strip()
                if text and text != placeholder and self._URL_RE.search(text):
                    self._on_submit(text)
                    self._do_destroy(root)

            entry.bind("<<Paste>>", _on_paste)
            # Ctrl+V도 처리 (일부 환경에서 <<Paste>> 미발생)
            entry.bind("<Control-v>", _on_paste)

            # 포커스 잃음 → 닫기
            def _on_deactivate(e=None):
                root.after(200, lambda: self._check_focus_and_close(root))

            root.bind("<FocusOut>", _on_deactivate)

            # ── 표시 & 포커스 ──
            # alpha=0.95로 즉시 표시 (fade-in 제거 — 텍스트 안 보이는 버그 방지)
            root.attributes("-alpha", 0.95)
            root.deiconify()
            root.focus_force()
            entry.focus_set()

            # 외부 명령 폴링 시작
            with self._lock:
                self._alive = True
                self._creating = False
            root.after(50, lambda: self._poll_commands(root, entry))

            root.mainloop()

        except Exception:
            logger.exception("Floating input window failed")
        finally:
            import time as _time
            with self._lock:
                self._alive = False
                self._creating = False
                self._root = None
                self._cooldown = _time.time()

    def _check_focus_and_close(self, root):
        """포커스가 완전히 떠났는지 확인 후 닫기 (Tkinter 스레드)."""
        try:
            focused = root.focus_get()
            if focused is None:
                self._do_destroy(root)
        except Exception:
            self._do_destroy(root)

    def _do_destroy(self, root):
        """Tkinter 스레드에서 안전하게 창 닫기."""
        import time as _time
        with self._lock:
            self._alive = False
            self._creating = False
            self._root = None
            self._cooldown = _time.time()
        try:
            root.quit()
            root.destroy()
        except Exception:
            pass


# ---------------------------------------------------------------------------
# Tray Icon Manager
# ---------------------------------------------------------------------------

class TrayManager:
    """
    System tray icon (v4.11.13 6-item menu):
      - 왼쪽 클릭(default) → 캐치박스 열기
      - 우클릭 메뉴:
          1) 캐치박스 열기
          2) 알림 on/off (checkbox, config.notifications_enabled)
          3) 윈도우 시작시 자동실행 on/off (checkbox, HKCU\\Run)
          4) 항상 위 on/off (checkbox, window.on_top)
          5) 종료
    """

    def __init__(
        self,
        on_show_window: Callable,
        on_toggle_ontop: Callable,
        on_exit: Callable,
        on_toggle_notifications: Optional[Callable[[bool], None]] = None,
        on_toggle_autostart: Optional[Callable[[bool], None]] = None,
        # 2026-05-13: on_toggle_clipboard_watch / get_clipboard_watch_enabled 폐기.
        get_notifications_enabled: Optional[Callable[[], bool]] = None,
        get_autostart_enabled: Optional[Callable[[], bool]] = None,
        icon_path: Optional[Path] = None,
        api_port: int = 0,
        # 🔴 2026-06-12: 나에게 보내기(채팅 미니창) / 음악플레이어(열기·재생정지·정지).
        on_open_chat: Optional[Callable[[], None]] = None,
        on_open_music: Optional[Callable[[], None]] = None,
        on_toggle_music: Optional[Callable[[], None]] = None,
        on_stop_music: Optional[Callable[[], None]] = None,
        get_music_active: Optional[Callable[[], bool]] = None,   # 🔵 2026-06-19 음악 재생 중?
        # Phase 6-D5 (2026-05-24): on_show_legacy_window 제거 — legacy main window 폐기.
    ):
        self._on_show_window = on_show_window
        self._on_toggle_ontop = on_toggle_ontop
        self._on_exit = on_exit
        self._on_toggle_notifications = on_toggle_notifications
        self._on_toggle_autostart = on_toggle_autostart
        self._on_open_chat = on_open_chat
        self._on_open_music = on_open_music
        self._on_toggle_music = on_toggle_music
        self._on_stop_music = on_stop_music
        self._get_music_active = get_music_active or (lambda: False)
        self._get_notifications_enabled = get_notifications_enabled or (lambda: True)
        self._get_autostart_enabled = get_autostart_enabled or (lambda: False)
        self._icon_path = icon_path
        self._api_port = api_port
        # Phase 6-D5: _on_show_legacy_window 폐기 — legacy main window 제거됨.
        self._icon = None
        self._thread: threading.Thread | None = None
        self._ontop_enabled = False
        self._autostart_enabled = bool(is_autostart_enabled() or self._get_autostart_enabled())
        self._notifications_enabled = bool(self._get_notifications_enabled())

    @property
    def ontop_enabled(self) -> bool:
        return self._ontop_enabled

    @ontop_enabled.setter
    def ontop_enabled(self, value: bool):
        self._ontop_enabled = value
        self._refresh_menu()

    @property
    def notifications_enabled(self) -> bool:
        return self._notifications_enabled

    @notifications_enabled.setter
    def notifications_enabled(self, value: bool):
        self._notifications_enabled = bool(value)
        self._refresh_menu()

    # 2026-05-13: clipboard_watch_enabled property 폐기.

    @property
    def autostart_enabled(self) -> bool:
        return self._autostart_enabled

    @autostart_enabled.setter
    def autostart_enabled(self, value: bool):
        self._autostart_enabled = bool(value)
        self._refresh_menu()

    def _refresh_menu(self):
        """Checkbox 상태 반영 — pystray 는 update_menu() 로 재렌더."""
        if self._icon:
            try:
                self._icon.update_menu()
            except Exception:
                pass

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self):
        """Start the tray icon in a daemon thread."""
        if self._thread and self._thread.is_alive():
            return
        self._thread = threading.Thread(
            target=self._run,
            name="TrayIcon",
            daemon=True,
        )
        self._thread.start()
        logger.debug("System tray started.")

    def stop(self):
        """Stop and remove the tray icon."""
        if self._icon:
            try:
                self._icon.stop()
            except Exception:
                pass
        logger.debug("System tray stopped.")

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _run(self):
        """Create and run the tray icon (blocks this thread)."""
        try:
            import pystray
            from PIL import Image

            image = self._load_icon()
            manager = self  # closure 참조

            # v4.11.8: 5-item 메뉴. checked lambda 는 호출 시점마다 최신 상태 반환
            # → update_menu() 호출 시 UI 자동 갱신.
            menu = pystray.Menu(
                pystray.MenuItem(
                    "캐치박스 열기",
                    lambda icon, item: manager._action_show(),
                    default=True,
                ),
                # 🔴 2026-06-12: 나에게 보내기(채팅 미니창, 본체와 공존) + 음악플레이어(2단).
                pystray.MenuItem(
                    "나에게 보내기",
                    lambda icon, item: manager._action_open_chat(),
                ),
                # 클릭 = 음악창 열기(재생/정지는 창 안에서). 2단 서브메뉴 폐기. (2026-06-14)
                pystray.MenuItem(
                    "음악 플레이어",
                    lambda icon, item: manager._action_open_music(),
                ),
                # 🔵 2026-06-19 음악 _재생 중일 때만_ 노출 — 창 닫아도 계속 재생되는 음악을
                #   여기서 바로 끔(못 끄면 삭제하는 사용자 방지).
                pystray.MenuItem(
                    "음악 정지",
                    lambda icon, item: manager._action_stop_music(),
                    visible=lambda item: bool(manager._get_music_active()),
                ),
                pystray.Menu.SEPARATOR,
                # v4.11.13 hotfix (2026-04-25): checked= 는 **config getter 직접 호출**.
                #   기존엔 self._xxx_enabled (인스턴스 캐시) 를 읽었는데,
                #   설정 페이지/다른 탭이 config 를 바꾼 뒤 tm._xxx_enabled 를
                #   직접 대입 → update_menu() 를 해도 Windows 메뉴 리렌더 타이밍이
                #   느려 체크 표시가 한 박자 늦게 갱신되는 현상이 있었다.
                #   이제 메뉴를 열 때마다 config 값을 직접 조회 → 항상 최신 보장.
                pystray.MenuItem(
                    "알림",
                    lambda icon, item: manager._action_toggle_notifications(),
                    checked=lambda item: bool(manager._get_notifications_enabled()),
                ),
                pystray.MenuItem(
                    "윈도우 시작시 자동 실행",
                    lambda icon, item: manager._action_toggle_autostart(),
                    checked=lambda item: bool(manager._get_autostart_enabled() or is_autostart_enabled()),
                ),
                pystray.MenuItem(
                    "항상 위",
                    lambda icon, item: manager._action_toggle_ontop(),
                    checked=lambda item: manager._ontop_enabled,
                ),
                pystray.Menu.SEPARATOR,
                # Phase 6-D5 (2026-05-24): "옛 메인 화면 (디버그)" 메뉴 제거 — legacy window 폐기.
                pystray.MenuItem(
                    "종료",
                    lambda icon, item: manager._action_exit(),
                ),
            )

            self._icon = pystray.Icon(
                name="CatchBox",
                icon=image,
                title="캐치박스",
                menu=menu,
            )

            self._icon.run()

        except Exception:
            logger.exception("Tray icon failed")

    # ------------------------------------------------------------------
    # Icon loader
    # ------------------------------------------------------------------

    def _load_icon(self):
        """Load the tray icon image. Falls back to a generated icon."""
        from PIL import Image, ImageDraw

        if self._icon_path and self._icon_path.exists():
            try:
                return Image.open(str(self._icon_path))
            except Exception:
                pass

        size = 64
        img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        draw.ellipse([4, 4, size - 4, size - 4], fill=(78, 140, 255, 255))
        try:
            draw.text((size // 2, size // 2), "C", fill=(255, 255, 255, 255), anchor="mm")
        except Exception:
            draw.text((22, 16), "C", fill=(255, 255, 255, 255))
        return img

    # ------------------------------------------------------------------
    # Actions (모든 콜백 try/except 보호 — 충돌 방지)
    # ------------------------------------------------------------------

    def _action_show(self, icon=None, item=None):
        try:
            self._on_show_window()
            # 🔵 2026-06-19 음악 재생 중이면 음악창도 같이 띄움 — 정지 버튼에 접근 가능하게
            #   (창 닫고 재생만 도는 상태에서 '캐치박스 열기'로 음악창 복귀 → 정지).
            if self._get_music_active() and self._on_open_music:
                self._on_open_music()
        except Exception as e:
            logger.warning(f"action_show error: {e}")

    def _action_open_chat(self, icon=None, item=None):
        try:
            if self._on_open_chat:
                self._on_open_chat()
        except Exception as e:
            logger.warning(f"action_open_chat error: {e}")

    def _action_open_music(self, icon=None, item=None):
        try:
            if self._on_open_music:
                self._on_open_music()
        except Exception as e:
            logger.warning(f"action_open_music error: {e}")

    def _action_toggle_music(self, icon=None, item=None):
        try:
            if self._on_toggle_music:
                self._on_toggle_music()
        except Exception as e:
            logger.warning(f"action_toggle_music error: {e}")

    def _action_stop_music(self, icon=None, item=None):
        try:
            if self._on_stop_music:
                self._on_stop_music()
        except Exception as e:
            logger.warning(f"action_stop_music error: {e}")

    # Phase 6-D5 (2026-05-24): _action_show_legacy 메서드 제거 — legacy window 폐기.

    def _action_toggle_notifications(self, icon=None, item=None):
        """알림 on/off 토글 — config.notifications_enabled 반영."""
        try:
            new_val = not self._notifications_enabled
            self._notifications_enabled = new_val
            if self._on_toggle_notifications:
                self._on_toggle_notifications(new_val)
            self._refresh_menu()
            logger.info(f"Notifications toggled → {new_val}")
        except Exception as e:
            logger.warning(f"action_toggle_notifications error: {e}")

    def _action_toggle_autostart(self, icon=None, item=None):
        """
        Windows 시작시 자동 실행 on/off (HKCU\\Run).

        v4.11.12 (2026-04-25) 정리:
          - 기존엔 set_autostart() 후 is_autostart_enabled() 결과로 체크 상태를
            결정했는데, 개발 빌드(frozen=False) 에선 exe 경로가 "" 라 레지스트리
            쓰기가 no-op → 사용자 눈엔 "클릭해도 변화 없음" 으로 보임.
          - 이제 사용자의 토글 의도(new_val) 를 우선 시각 반영하고, 레지스트리
            실제값은 로그로만 비교. 또한 on_toggle_autostart 콜백으로 main.py 에
            위임해 config.autostart_enabled 동기화 + 설정 페이지 WS 전파.
        """
        try:
            new_val = not self._autostart_enabled
            # 1) 사용자 의도 즉시 UI 반영 (체크박스 시각 갱신)
            self._autostart_enabled = new_val
            self._refresh_menu()
            # 2) 레지스트리 반영
            set_autostart(new_val)
            reg_state = is_autostart_enabled()
            if reg_state != new_val:
                # 개발 모드(frozen=False) 이거나 권한 문제 — 경고 로그만
                logger.warning(
                    f"Autostart registry mismatch: requested={new_val} actual={reg_state} "
                    f"(dev build? missing exe path?)"
                )
            else:
                logger.info(f"Autostart toggled → {new_val}")
            # 3) main.py 의 config/WS 동기화 훅 (있으면)
            if self._on_toggle_autostart:
                try:
                    self._on_toggle_autostart(new_val)
                except Exception as _hook_err:
                    logger.debug(f"on_toggle_autostart hook error: {_hook_err}")
        except Exception as e:
            logger.warning(f"action_toggle_autostart error: {e}")

    def _action_toggle_ontop(self, icon=None, item=None):
        """항상 위 on/off — main.py 의 _tray_toggle_ontop 를 호출하고 반환값을 반영."""
        try:
            result = self._on_toggle_ontop()
            if isinstance(result, bool):
                self._ontop_enabled = result
            else:
                self._ontop_enabled = not self._ontop_enabled
            self._refresh_menu()
            logger.info(f"On-top toggled → {self._ontop_enabled}")
        except Exception as e:
            logger.warning(f"action_toggle_ontop error: {e}")

    def _action_exit(self, icon=None, item=None):
        try:
            self._on_exit()
        except Exception as e:
            logger.warning(f"action_exit error: {e}")
        try:
            self.stop()
        except Exception:
            pass
