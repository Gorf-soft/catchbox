"""
CatchBox V5 — Sleep Blocker (Windows SetThreadExecutionState)

Phase 8 (2026-04-26)
====================
공유 활성 중 PC 가 절전 모드로 빠지면 외부 게스트가 접속할 수 없음 (P2P 모델
의 본질적 약점). Windows API `SetThreadExecutionState` 를 주기적으로 호출해서
시스템 슬립을 차단한다.

정책
----
- ShareStoreV5 에 active link 가 1개 이상 존재할 때만 차단
- `settings.prevent_sleep_when_sharing` (기본 True) 으로 사용자 제어
- 모니터(디스플레이) 는 끄도록 허용 (사용자 화면 보지 않을 때 화면은 꺼져도 OK)
- 시스템 슬립 (S3/하이브리드) 만 차단 → 외부 접속 가능 상태 유지

플랫폼
------
Windows 만 지원. macOS/Linux 는 no-op (V5 는 Windows 전용 — pywebview).

작동 원리
---------
SetThreadExecutionState 는 _스레드 단위_ 로 작동하므로 백그라운드 스레드를
런처로 사용하고 주기적(`_REFRESH_INTERVAL`)으로 호출. 스레드가 살아있는 동안
플래그가 유지됨. 스레드 종료시 자동 해제.

ES_CONTINUOUS 플래그를 쓰면 이후 호출 없이도 유지되지만, 안전을 위해 주기적
재호출 (혹시 OS가 reset 하는 케이스 대비).
"""

from __future__ import annotations

import logging
import platform
import threading
import time
from typing import Optional

logger = logging.getLogger("catchbox.sleep_blocker")

_IS_WINDOWS = (platform.system() == "Windows")

# Windows API constants
_ES_CONTINUOUS       = 0x80000000  # 플래그 유지 (이후 호출 없이도)
_ES_SYSTEM_REQUIRED  = 0x00000001  # 시스템 슬립 차단
# _ES_DISPLAY_REQUIRED = 0x00000002  # 모니터 끄기 차단 (V5 는 사용 안 함)
# _ES_AWAYMODE_REQUIRED = 0x00000040  # away mode (서버 시나리오)

_REFRESH_INTERVAL = 30.0          # 초 — 30초마다 SetThreadExecutionState 재호출
_POLL_INTERVAL    = 5.0           # 초 — 5초마다 active link 상태 점검


class SleepBlocker:
    """공유 활성 상태에 따라 Windows 슬립을 차단/해제.

    백그라운드 스레드 1개. 시작 = `start(app_state)`. 종료 = `stop()`.
    """

    def __init__(self, app_state):
        self._app_state = app_state
        self._thread: Optional[threading.Thread] = None
        self._stop_evt = threading.Event()
        self._currently_blocked = False  # 현재 슬립 차단 중인지

    def start(self) -> None:
        if not _IS_WINDOWS:
            logger.info("[sleep_blocker] non-Windows platform — disabled")
            return
        if self._thread and self._thread.is_alive():
            return
        self._stop_evt.clear()
        self._thread = threading.Thread(
            target=self._run, name="SleepBlocker", daemon=True,
        )
        self._thread.start()
        logger.debug("[sleep_blocker] started")

    def stop(self) -> None:
        self._stop_evt.set()
        if self._thread:
            self._thread.join(timeout=3)
        # 스레드 종료시 자동 해제되지만, 명시적으로도 해제
        if self._currently_blocked:
            self._unblock()
            self._currently_blocked = False

    # ------------------------------------------------------------------

    def _should_block(self) -> bool:
        """현재 슬립 차단해야 하는가? — settings + active links 모두 만족."""
        store = getattr(self._app_state, "_share_v5", None)
        if store is None:
            return False
        try:
            settings = store.get_settings()
            if not settings.get("prevent_sleep_when_sharing", True):
                return False
            # active link 1개 이상이면 차단
            return len(store.list_links()) > 0
        except Exception:
            return False

    def _block(self) -> bool:
        """SetThreadExecutionState — 슬립 차단 활성화."""
        try:
            import ctypes
            res = ctypes.windll.kernel32.SetThreadExecutionState(
                _ES_CONTINUOUS | _ES_SYSTEM_REQUIRED
            )
            if res == 0:
                logger.warning("[sleep_blocker] SetThreadExecutionState returned 0")
                return False
            return True
        except Exception as e:
            logger.warning(f"[sleep_blocker] block failed: {e}")
            return False

    def _unblock(self) -> bool:
        """ES_CONTINUOUS 만 호출하면 이전 플래그 모두 해제 (시스템 슬립 다시 허용)."""
        try:
            import ctypes
            res = ctypes.windll.kernel32.SetThreadExecutionState(_ES_CONTINUOUS)
            return res != 0
        except Exception as e:
            logger.warning(f"[sleep_blocker] unblock failed: {e}")
            return False

    def _run(self) -> None:
        """백그라운드 루프 — 5초마다 상태 점검, 30초마다 차단 재확인."""
        last_refresh = 0.0
        while not self._stop_evt.is_set():
            try:
                should = self._should_block()
                now = time.time()

                if should and not self._currently_blocked:
                    # OFF → ON 전환
                    if self._block():
                        self._currently_blocked = True
                        last_refresh = now
                        logger.debug("[sleep_blocker] sleep blocked (active links present)")
                elif not should and self._currently_blocked:
                    # ON → OFF 전환
                    if self._unblock():
                        self._currently_blocked = False
                        last_refresh = 0.0
                        logger.info("[sleep_blocker] sleep allowed (no active links)")
                elif should and self._currently_blocked:
                    # 차단 유지 — 주기적 재호출 (안전망)
                    if (now - last_refresh) >= _REFRESH_INTERVAL:
                        self._block()
                        last_refresh = now
                        logger.debug("[sleep_blocker] refresh — keep blocking")
            except Exception:
                logger.debug("[sleep_blocker] loop iteration failed", exc_info=True)

            self._stop_evt.wait(_POLL_INTERVAL)


# ---------------------------------------------------------------------------
# 싱글톤 헬퍼 — main.py 에서 1회 start
# ---------------------------------------------------------------------------

def get_sleep_blocker(app_state) -> SleepBlocker:
    """app_state._sleep_blocker 지연 생성."""
    inst = getattr(app_state, "_sleep_blocker", None)
    if inst is None:
        inst = SleepBlocker(app_state)
        app_state._sleep_blocker = inst
    return inst
