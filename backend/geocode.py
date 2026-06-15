"""backend/geocode.py — 좌표 → 한글 지명 역지오코딩 (place_key당 1회, 캐시 전제).

🔴 정체성: 사진 _원본_ 은 서버에 안 나감(서버리스). 여기선 _좌표만_ 동의 하에 전송 → 지명 받음.
   place_key(~1km 격자)당 1회만 호출 → DB(places) 캐시 → 이후 인터넷 없어도 영속. 설정 위치 OFF면 호출 X.

현재 공급자 = Nominatim(OpenStreetMap, 키 없음, accept-language=ko).
   🔴 대규모(수만 사용자) 시 OSM 무료서버 정책 부담 → CF Worker 프록시(키 서버측·캐시)로 교체.
   _이 모듈이 유일한 교체점_ (reverse_geocode 시그니처 유지하면 호출부 무변경).
"""

from __future__ import annotations

import json
import logging
import time
import urllib.parse
import urllib.request

logger = logging.getLogger("catchbox.geocode")

_UA = "CatchBox/1.0 (personal photo organizer)"
_ENDPOINT = "https://nominatim.openstreetmap.org/reverse"
_MIN_INTERVAL = 1.1          # Nominatim 정책: ≤1 req/sec
_last_call = [0.0]


def _throttle():
    dt = time.time() - _last_call[0]
    if dt < _MIN_INTERVAL:
        time.sleep(_MIN_INTERVAL - dt)
    _last_call[0] = time.time()


def reverse_geocode(lat, lon, timeout: int = 8):
    """(lat, lon) → {"name": 타일/그룹 라벨, "detail": 상세, "full": 원문}. 한글. 실패/없음 시 None.
    name 예) 한국=서울특별시·하남시 / 해외=오사카시. detail 예) 서울특별시 강남구 역삼1동."""
    try:
        _throttle()
        q = urllib.parse.urlencode({
            "lat": lat, "lon": lon, "format": "jsonv2",
            "accept-language": "ko", "zoom": "14", "addressdetails": "1",
        })
        req = urllib.request.Request(f"{_ENDPOINT}?{q}", headers={"User-Agent": _UA})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            d = json.loads(resp.read().decode("utf-8"))
        a = d.get("address", {})
        if not a:
            return None
        cc = (a.get("country_code") or "").lower()
        city = a.get("city") or a.get("town") or a.get("county") or a.get("province") or a.get("state")
        borough = a.get("borough") or a.get("city_district")
        suburb = a.get("suburb") or a.get("village")
        country = a.get("country")
        if cc == "kr":
            name = city or borough or country or "위치"
            detail = " ".join(x for x in (city, borough, suburb) if x)
        else:
            name = city or borough or country or "위치"
            detail = " ".join(x for x in (city, borough, country) if x)
        return {"name": (name or "").strip(), "detail": (detail or name or "").strip(),
                "full": d.get("display_name", "")}
    except Exception as e:                                       # noqa: BLE001
        logger.debug("[geocode] 실패 %s,%s: %s", lat, lon, e)
        return None
