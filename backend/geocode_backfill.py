"""backend/geocode_backfill.py — place_key 역지오코딩 백필 (EXIF 백필과 동일 패턴).

부팅/재스캔 후 백그라운드 1회: 지명 캐시 안 된 place_key 들을 reverse_geocode → places 캐시.
🔴 설정 위치 OFF면 아무것도 안 함. throttle 은 geocode 모듈 내부(≤1 req/sec). place_key당 1회.
"""

from __future__ import annotations

import logging

logger = logging.getLogger("catchbox.geocode_backfill")


def run_geocode_backfill(index, enabled: bool = True, stop_check=None, limit: int = 300) -> int:
    """지명 미캐시 place_key → 역지오코딩 → places 저장. 반환 = 성공(ok) 건수."""
    if not enabled:
        return 0
    from backend.geocode import reverse_geocode

    pks = index.pending_place_keys(limit)
    if not pks:
        return 0
    n_ok = 0
    for pk in pks:
        if stop_check and stop_check():
            break
        try:
            lat, lon = (float(x) for x in pk.split(","))
        except Exception:
            index.upsert_place(pk, None, None, None, "fail")
            continue
        r = reverse_geocode(lat, lon)        # 내부 throttle ≤1 req/sec
        if r and r.get("name"):
            index.upsert_place(pk, r["name"], r.get("detail"), r.get("full"), "ok")
            n_ok += 1
        else:
            index.upsert_place(pk, None, None, None, "empty")
    if n_ok:
        logger.info("[geocode] 장소 지명 %s개 캐시 완료", n_ok)
    return n_ok
