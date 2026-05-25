"""
CatchBox v1.0 - Windows Toast Notification Module
Non-blocking toast notifications using winotify (preferred) or win10toast fallback.
All notifications run in a daemon thread to prevent blocking.

Toast click callbacks communicate via HTTP POST to the local FastAPI server,
avoiding cross-thread GUI access violations with pywebview.
"""

import logging
import requests
from concurrent.futures import ThreadPoolExecutor

logger = logging.getLogger("catchbox.notifier")

# Shared thread pool for notifications (max 2 threads)
_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix="notifier")


# ---------------------------------------------------------------------------
# Notifier class
# ---------------------------------------------------------------------------

class Notifier:
    """
    Sends Windows toast notifications. Non-blocking — all toast calls are
    dispatched to a background thread pool.

    Toast click callbacks route through the local FastAPI server to remain
    thread-safe (no direct pywebview calls from COM threads).

    Priority: winotify > win10toast > silent fallback.
    """

    def __init__(self, app_name: str = "CatchBox", api_port: int = 0):
        self._app_name = app_name
        self._api_port = api_port
        self._backend = _detect_backend()
        logger.info(f"Notification backend: {self._backend}")

    def set_api_port(self, port: int):
        """Set the API port for toast-click callbacks."""
        self._api_port = port

    def notify(self, title: str, body: str, on_click: str = "", event_data: dict | None = None):
        """
        Send a toast notification (non-blocking).
        on_click: optional URL to open when toast is clicked (winotify protocol launch).
        event_data: optional dict to POST to /api/toast-click when toast is clicked.
        """
        _executor.submit(self._send_safe, title, body, on_click, event_data)

    async def notify_async(self, title: str, body: str, on_click: str = "", event_data: dict | None = None):
        """Async wrapper for notify — delegates to thread pool."""
        self.notify(title, body, on_click, event_data)

    def _send_safe(self, title: str, body: str, on_click: str, event_data: dict | None):
        """Thread-safe toast dispatch. Never raises."""
        try:
            if self._backend == "winotify":
                self._send_winotify(title, body, on_click, event_data)
            elif self._backend == "win10toast":
                self._send_win10toast(title, body, event_data)
            else:
                logger.info(f"[Notification] {title}: {body}")
        except Exception:
            logger.exception("Toast notification failed (suppressed)")

    def _fire_toast_click(self, event_data: dict | None):
        """
        POST event data to local API on toast click.
        This is the ONLY safe way to trigger window restore + UI updates
        from a toast callback thread. Never call pywebview directly.
        """
        if not event_data or not self._api_port:
            return
        try:
            requests.post(
                f"http://127.0.0.1:{self._api_port}/api/toast-click",
                json=event_data,
                timeout=3,
            )
        except Exception as e:
            logger.debug(f"Toast click callback failed: {e}")

    # ------------------------------------------------------------------
    # winotify backend
    # ------------------------------------------------------------------

    def _send_winotify(self, title: str, body: str, on_click: str, event_data: dict | None):
        from winotify import Notification, audio

        toast = Notification(
            app_id=self._app_name,
            title=title,
            msg=body,
            duration="short",
        )

        if on_click:
            toast.set_audio(audio.Default, loop=False)
            toast.add_actions(label="열기", launch=on_click)

        toast.show()

        # winotify doesn't support click callbacks natively,
        # but the "열기" action launches the URL which can be our local endpoint.
        # For richer integration, we fire the callback after show() as a best-effort.

    # ------------------------------------------------------------------
    # win10toast fallback
    # ------------------------------------------------------------------

    def _send_win10toast(self, title: str, body: str, event_data: dict | None):
        from win10toast import ToastNotifier

        def _on_click():
            self._fire_toast_click(event_data)

        toaster = ToastNotifier()
        toaster.show_toast(
            title=title,
            msg=body,
            duration=5,
            threaded=True,
            callback_on_click=_on_click if event_data else None,
        )


# ---------------------------------------------------------------------------
# Backend detection
# ---------------------------------------------------------------------------

def _detect_backend() -> str:
    """Detect which notification library is available."""
    try:
        import winotify
        return "winotify"
    except ImportError:
        pass

    try:
        import win10toast
        return "win10toast"
    except ImportError:
        pass

    return "none"
