"""bg_progress.py — 백그라운드 유지작업(썸네일·프리뷰 굽기) 진행률 공유 레지스트리.

🔴 2026-06-16 (사용자 요청): "모든 작업이 끝날 때까지 현재 작업·다음 작업 현황을 계속 보여줘".
- 사진/영상 EXIF 는 DB count(count_pending_exif)로 _라이브_ 조회되지만,
  썸네일 prewarm·프리뷰(HEVC 클립) 굽기는 디스크 파일이라 DB count 가 없음.
- 그래서 그 두 단계는 _실행 중에만_ 여기에 (current/total) 을 써두고, index-status 가 읽어
  진행상황 위젯에 보여준다. 단계 함수가 어디서 호출되든(부팅·rescan) 자동 반영.
"""
from __future__ import annotations

import threading

_LOCK = threading.Lock()
# stage_id -> {"current": int, "total": int}.  없으면 = 해당 단계 미실행/완료.
_STAGES: dict = {}


def update(stage: str, current: int, total: int) -> None:
    """단계 진행 갱신. 끝났으면(current>=total 또는 total<=0) 자동 제거."""
    with _LOCK:
        try:
            current = int(current); total = int(total)
        except Exception:
            _STAGES.pop(stage, None); return
        if total > 0 and current < total:
            _STAGES[stage] = {"current": current, "total": total}
        else:
            _STAGES.pop(stage, None)


def clear(stage: str) -> None:
    with _LOCK:
        _STAGES.pop(stage, None)


def snapshot() -> dict:
    with _LOCK:
        return {k: dict(v) for k, v in _STAGES.items()}
