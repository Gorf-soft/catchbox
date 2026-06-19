"""🔵 2026-06-20 굽기(EXIF·썸네일) 동시성 조절.

창이 떠 _사용 중_ 이면 굽기 워커를 줄여 UI(클릭·영상 재생)를 우선,
standby(트레이)/유휴면 풀가동으로 빨리 완주.

배경: 대형 폴더(수천 장)를 추가하면 굽기 워커가 CPU/메모리 대역폭을 다 먹어
WebView2 렌더러가 굶어 _검정화면 1분 먹통_ 발생(2026-06-19 Downloads 추가 사건).
완전 멈춤(pause)은 사용자가 거부 → 워커 수만 줄여 UI 양보(옵션 A).

main.py 의 _window_cycle 이 창 open/close 시 set_window_active() 호출.
워커 수는 굽기 풀 _생성 시점_ 에 읽힘(런 시작 시 상태 반영).
"""

_active = False   # 창이 떠서 사용 중인가 (True=저전력 굽기)


def set_window_active(v: bool) -> None:
    global _active
    _active = bool(v)


def is_window_active() -> bool:
    return _active


def scale_workers(full: int, low: int = 2) -> int:
    """창 사용 중이면 low(기본 2), standby/유휴면 full."""
    try:
        return max(1, int(low) if _active else int(full))
    except Exception:
        return max(1, int(full))
