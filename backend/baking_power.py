"""🔵 2026-06-20 굽기(EXIF·썸네일) 동시성 조절 — idle 인지.

세 상태로 워커 조절:
  - 창 열림 + _최근 활동_(스크롤·클릭·썸네일 fetch)  = _사용 중_  → low(2)  [UI 최우선, 멈추진 않음]
  - 창 열림 + 활동 없음(idle)                      = _자리 비움_ → full(4)
  - 창 닫힘(트레이 standby)                        = full(4)

사용자(2026-06-20): "사용중엔 2워커, 자리 비우면(idle) 4워커. 6/12는 메모리대역폭 병목으로
오히려 느리고 PC 버벅임 → 4가 적정." 동적이라 _사용 재개하면 즉시 2로_ 내려감(굽기 풀의 in-flight
상한을 매 항목 재평가 → 풀을 다시 안 만들고도 2↔4 램프, 멈춤 0).

main.py 의 _window_cycle 이 창 open/close 시 set_window_active(), api_main 의 _mark_ui_activity 가
mark_activity() 호출.
"""
import time

_active = False          # 창이 떠 있는가 (True=열림)
_last_activity = 0.0     # 마지막 UI 활동 시각(스크롤·썸네일 fetch 등)
_IDLE_SECONDS = 8        # 창 열림 + 이 시간 동안 활동 없음 = idle(자리 비움) → 풀가동


def set_window_active(v: bool) -> None:
    global _active
    _active = bool(v)


def is_window_active() -> bool:
    return _active


def mark_activity() -> None:
    """UI 활동(스크롤·클릭·썸네일/스트림 fetch) 발생 — 창 열림 중 _사용 중_ 판정용."""
    global _last_activity
    _last_activity = time.time()


def user_busy() -> bool:
    """_사용 중_(창 열림 + 최근 활동)이면 True → 저전력(2워커). standby 또는 idle이면 False → 풀가동."""
    if not _active:
        return False                      # 트레이 standby = 풀가동
    return (time.time() - _last_activity) < _IDLE_SECONDS


def scale_workers(full: int, low: int = 2) -> int:
    """사용 중=low(2), standby/idle=full(4). _매 호출 시점_ 상태 → 굽기 루프가 in-flight 상한을
    이걸로 매 항목 재평가하면 2↔4 동적 램프(멈춤 없이 사용 중엔 줄이고 자리 비우면 늘림)."""
    try:
        return max(1, int(low) if user_busy() else int(full))
    except Exception:
        return max(1, int(full))
