"""highlights.py — 월별 하이라이트 '스토리' 선별 (ML·외부 모델 0, 메타데이터만).

설계(2026-06-07 사용자 합의):
- 진짜 ML 하이라이트(얼굴/미감 점수)는 데스크탑 앱에 모델 싣는 부담 → 안 씀.
- 우리가 이미 가진 EXIF/메타(촬영장비·GPS·해상도·시간·용량)만으로 80% 효과.
- 스토리 = 한 묶음의 itemIds + 대표(cover) + 제목. 프론트가 임시 공유링크로 팝업.

공식:
  1) 잡동사니 점수 하향 — cam_make(촬영장비) 없고 GPS 없는 이미지 = 스샷/웹저장/문서 추정.
  2) 월 → 시간 간격(6h)으로 '이벤트'(여행/생일 단위) 분리.
  3) 버스트(연사) 중복 제거 — 몇 초 내 연속은 대표 1장.
  4) 점수(장비/GPS/영상/해상도 + , 스샷/문서 -)로 대표 선별.
  5) 이벤트 스토리 + "YYYY년 M월 최고의 사진" 스토리.

장소명(역지오코딩)·근접중복(pHash)·흐림(OpenCV)은 _선택적 강화_ (Phase2).
"""
from __future__ import annotations

import hashlib
import re
from collections import OrderedDict
from datetime import date as _date_t, datetime, timedelta
from typing import Optional

# 파일명 출처 추정 — 전송이 EXIF(cam_make/GPS)를 벗겨도 출처를 알 수 있음(실측 2026-06-07).
#   카메라/폰 원본 명명(진짜 찍은 사진) / 스크린샷 / 웹다운로드(yt-dlp 등) 구분.
_FN_CAMERA = re.compile(r"^(\d{8}[_-]\d{6}|img[_-]|pxl_|dsc[_-]?\d|vid[_-]|mvimg|gopr|dji_)", re.I)
_FN_SCREENSHOT = re.compile(r"screen\s*shot|screenshot|스크린샷|화면\s*캡[처쳐]", re.I)
_FN_DOWNLOAD = re.compile(r"\[.+\]|official|music\s*video|\bm/?v\b|lyrics?|\bteaser\b", re.I)

# ── 튜닝 상수 (헤드리스 실측 후 조정) ──────────────────────────────
EVENT_GAP_SEC = 6 * 3600       # 이 간격 이상 벌어지면 새 이벤트
BURST_GAP_SEC = 12             # 이 간격 안 연속 = 버스트(대표 1장만)
MIN_STORY_ITEMS = 4            # 스토리가 되려면 최소 장수
MONTH_BEST_N = 30              # "이 달 최고의 사진" 최대 장수
COVERS = 4                     # 카드 표지 장수


def _ts(it: dict, mode: str) -> int:
    if mode == "taken":
        t = it.get("taken_at")
    else:
        t = it.get("added_at") or it.get("taken_at")
    return int(t) if t else 0


def _score(it: dict) -> float:
    """하이라이트 적합도. 높을수록 '진짜 볼 만한 순간'. 음수 = 잡동사니(스샷/문서)."""
    s = 0.0
    has_cam = bool(it.get("cam_make"))
    has_gps = it.get("gps_lat") is not None and it.get("gps_lon") is not None
    typ = it.get("type")
    w = it.get("width") or 0
    h = it.get("height") or 0

    if has_cam:
        s += 3.0                      # 촬영장비 EXIF = 진짜 찍은 사진(제일 큰 신호)
    if has_gps:
        s += 1.5                      # 위치 = 외출/여행 순간
    if typ == "video":
        s += 2.0                      # 영상 = 하이라이트각 많음

    mp = (w * h) / 1_000_000.0
    if mp >= 2.0:
        s += 1.0                      # 고해상 = 카메라 원본
    elif w and h and mp < 0.3:
        s -= 1.0                      # 아주 작음 = 썸네일/아이콘/저장이미지

    if w and h:
        ar = max(w, h) / max(1, min(w, h))
        if ar >= 2.2:
            s -= 1.5                  # 극단 비율 = 문서스캔/배너/파노라마컷

    # 아무 촬영 신호도 없는 정지 이미지 = 스샷/웹저장/문서 추정 → 강한 하향
    if not has_cam and not has_gps and typ != "video":
        s -= 3.0

    # 파일명 출처 보강 (전송으로 EXIF 벗겨진 진짜 사진 구제 / 스샷·다운로드 확정 제거)
    fn = it.get("filename") or ""
    if _FN_SCREENSHOT.search(fn):
        s -= 4.0                      # 스크린샷 = 확실히 제외
    elif _FN_CAMERA.search(fn):
        s += 4.0                      # 카메라/폰 원본 명명 = EXIF 없어도 진짜 사진
    if _FN_DOWNLOAD.search(fn):
        s -= 2.0                      # 웹 다운로드(yt-dlp 등)
    return s


def _dedup_bursts(items_score_desc: list, mode: str) -> list:
    """점수 내림차순 목록에서 버스트(연사) 중복 제거 — 각 burst 의 최고점만 남김."""
    out = []
    for it in items_score_desc:
        t = _ts(it, mode)
        if any(abs(_ts(o, mode) - t) < BURST_GAP_SEC for o in out):
            continue
        out.append(it)
    return out


def _event_title(ev: list, mode: str) -> str:
    """v1 제목 — 장소명(역지오코딩)은 Phase2. 지금은 이벤트 시작일 기반."""
    t = _ts(ev[0], mode)
    if not t:
        return "주목할 만한 날의 추억"
    d = datetime.fromtimestamp(t)
    return f"{d.month}월 {d.day}일의 추억"


def build_highlights(items: list, mode: str = "taken") -> list:
    """🔴 2026-06-11: 구글포토식 _매월_ 하이라이트 부활 — 각 월 divider 아래 카드 줄.
    그 달의 여행(country)·특별한 날(이벤트)·최고의 사진. 맨 위 /memories(연도 회상)와 _별도_.
    반환 = [{year, month, key="{y}-{m}", stories:[{id,title,coverIds,itemIds,count}]}].
    key 는 프론트 _monthKey(`{year}-{month}`, 0패딩 X)와 매칭돼 .gv-month[data-mk] 아래 삽입."""
    dated = [it for it in items if _ts(it, mode) > 0]
    if not dated:
        return []
    pool = _capture_pool(dated)            # 스샷/다운로드 제외 = 진짜 캡처만
    if not pool:
        return []
    home = _home_country(pool)

    months: "OrderedDict[tuple, list]" = OrderedDict()
    for it in sorted(pool, key=lambda x: _ts(x, mode), reverse=True):
        d = datetime.fromtimestamp(_ts(it, mode))
        months.setdefault((d.year, d.month), []).append(it)

    result = []
    for (y, m), mitems in months.items():
        good = [x for x in mitems if _q(x) > 0]
        if len(good) < 5:                  # 너무 적은 달은 스킵(억지 카드 X)
            continue
        stories = []

        # 1) 이 달의 _해외 여행_ (country != home) — GPS 없이 MCC 로 (국내 장소여행은 GPS Phase)
        by_country: dict = {}
        for it in good:
            c = it.get("country")
            if c and c != home:
                by_country.setdefault(c, []).append(it)
        for c, arr in sorted(by_country.items(), key=lambda kv: -len(kv[1])):
            if len(arr) < 8:
                continue
            sel = select_diverse(arr, 40)
            if len(sel) >= 6:
                stories.append(_make_card(
                    f"hlm-trip-{y}{m:02d}-{str(c).lower().replace(':', '')}",
                    "month_trip", f"{y}년 {_country_kr(c)} 여행", sel))

        # 2) 이 달의 _특별한 날_ (하루 사진 많고 점수 높은 날) — 최대 2개
        by_day: dict = {}
        for it in good:
            dd = datetime.fromtimestamp(_ts(it, mode)).date()
            by_day.setdefault(dd, []).append(it)
        day_cands = []
        for dd, arr in by_day.items():
            dgood = [x for x in arr if _q(x) > 0]
            if len(dgood) >= 6:
                day_cands.append((sum(_q(x) for x in dgood), dd, dgood))
        day_cands.sort(key=lambda t: t[0], reverse=True)
        for _sc, dd, dgood in day_cands[:2]:
            sel = select_diverse(dgood, 30)
            if len(sel) >= 5:
                stories.append(_make_card(
                    f"hlm-day-{dd.isoformat()}", "month_day", f"{y}년 {m}월 {dd.day}일", sel))

        # 3) 이 달 _최고의 사진_ (항상, 마지막) — 그 달 대표 묶음
        sel = select_diverse(good, MONTH_BEST_N)
        if len(sel) >= 4:
            stories.append(_make_card(
                f"hlm-best-{y}{m:02d}", "month_best", f"{y}년 {m}월 최고의 사진", sel))

        if stories:
            result.append({"year": y, "month": m, "key": f"{y}-{m}", "stories": stories})
    return result


# ═══════════════════════════════════════════════════════════════════════
# Phase A — 메타 회상 카드 v2 (2026-06-10, 4AI 자문 + 사용자 결정)
#   최상단 "몇 년 전 오늘" + 콜드스타트. /api/main/memories 로 별도 서빙.
#   GPS 필드(place_key 등)는 있으면 쓰고 없으면 폴백 — 앱 출시 시 자동 강화.
#   상세 플랜: 메모리 project_memories_redesign_v2.
# ═══════════════════════════════════════════════════════════════════════

def _looks_phone_photo(w: int, h: int) -> bool:
    """4:3·3:2 비율 + ≥1.5MP = 폰 카메라 원본 추정 (스샷 9:16 배제)."""
    if not (w and h):
        return False
    ar = max(w, h) / max(1, min(w, h))
    return 1.2 <= ar <= 1.6 and (w * h) >= 1_500_000


def _video_fragment(it: dict) -> float:
    """영상 점수 조각. 너무 짧음/김 = 강감점, 5초~3분 최적."""
    dur = it.get("duration") or 0
    if dur < 2:
        return -10.0
    if dur > 600:
        return -8.0
    s = 6.0 if 5 <= dur <= 180 else 2.0
    w = it.get("width") or 0
    h = it.get("height") or 0
    mp = w * h
    if mp >= 3840 * 2160:
        s += 3.0
    elif mp >= 1920 * 1080:
        s += 2.0
    if (it.get("fps") or 0) >= 55:
        s += 1.0
    fn = (it.get("filename") or "").lower()
    if "screenrec" in fn or "화면녹화" in fn or "recording" in fn:
        s -= 8.0
    return s


def quality_score(it: dict) -> float:
    """개선 점수 (자문 합의): 즐겨찾기 최강 + 원본신뢰도 + 영상 + 폴더경로,
    갤럭시 EXIF탈락 진짜사진 구제. 기존 _score 의 과부하를 완화한 버전."""
    s = 0.0
    typ = it.get("type")
    fn = it.get("filename") or ""
    rel = (it.get("rel") or "").lower()
    has_cam = bool(it.get("cam_make"))
    has_gps = it.get("gps_lat") is not None and it.get("gps_lon") is not None
    w = it.get("width") or 0
    h = it.get("height") or 0
    mp = (w * h) / 1_000_000.0 if w and h else 0

    if it.get("is_favorite"):
        s += 8.0                        # 사용자 신호 = 가장 강함
    if has_cam:
        s += 3.0
    if has_gps:
        s += 1.5
    if _FN_CAMERA.search(fn):
        s += 4.0
    if _FN_SCREENSHOT.search(fn):
        s -= 6.0
    if _FN_DOWNLOAD.search(fn):
        s -= 2.0
    if "screenshot" in rel:
        s -= 5.0
    elif "download" in rel:
        s -= 2.0

    if mp >= 8:
        s += 2.0
    elif mp >= 2:
        s += 1.0
    elif 0 < mp < 0.3:
        s -= 2.0

    if w and h:
        ar = max(w, h) / max(1, min(w, h))
        if ar >= 2.2:
            s -= 0.3 if (has_cam or has_gps or _FN_CAMERA.search(fn)) else 1.8

    if typ == "video":
        s += _video_fragment(it)
    elif not has_cam and not has_gps:
        # 갤럭시 EXIF탈락 구제: 카메라 파일명/폰 해상도면 약감점만
        s -= 0.5 if (_FN_CAMERA.search(fn) or _looks_phone_photo(w, h)) else 3.0

    return s


def _q(it: dict) -> float:
    """캐시된 quality_score (build_memories 가 1회 계산해 it['_q'] 에 저장)."""
    v = it.get("_q")
    return v if v is not None else quality_score(it)


def select_diverse(items: list, limit: int = 40) -> list:
    """greedy 다양성 선별 — 같은 장면 연속만 제거(풍성하게, 2026-06-10 사용자).
    반환=시간순(보기 흐름)."""
    selected = []
    for it in sorted(items, key=_q, reverse=True):
        if len(selected) >= limit:
            break
        t = _ts(it, "taken")
        if any(abs(_ts(o, "taken") - t) < 20 for o in selected):
            continue                     # 20초내 연사 1장 (순수 중복만 제거)
        if sum(1 for o in selected if abs(_ts(o, "taken") - t) < 1800) >= 3:
            continue                     # 30분 버킷 최대 3
        pk = it.get("place_key")
        if pk and sum(1 for o in selected if o.get("place_key") == pk) >= 6:
            continue                     # 같은 장소 최대 6
        selected.append(it)
    return sorted(selected, key=lambda x: _ts(x, "taken"))


def _make_card(card_id: str, card_type: str, title: str, items: list) -> dict:
    # 🔴 2026-06-11: 표지 = 고품질 후보 풀에서 _카드별로 회전_ 선택.
    #   옛 방식(항상 _q 최상위)은 월별 '최고의 사진'과 일별 카드가 같은 톱사진을 공유 → 중복=오류처럼 보임.
    #   card_id 해시로 시작점을 돌려 카드마다 다른 표지(안정적: 같은 카드는 항상 같은 표지, reload 무관).
    ranked = sorted(items, key=_q, reverse=True)
    pool = ranked[:max(COVERS, min(len(ranked), 8))] or ranked
    if pool:
        rot = int(hashlib.md5(str(card_id).encode("utf-8")).hexdigest(), 16) % len(pool)
        covers = (pool[rot:] + pool[:rot])[:COVERS]
    else:
        covers = []
    return {
        "id": card_id,
        "type": card_type,
        "title": title,
        "coverIds": [str(c["id"]) for c in covers],
        "itemIds": [str(it["id"]) for it in items],
        "count": len(items),
    }


def _within_month_day(d, today, window: int) -> bool:
    from datetime import date as _date
    try:
        anchor = _date(d.year, today.month, today.day)
    except ValueError:
        anchor = _date(d.year, today.month, 28)   # 2/29 가드
    return abs((d - anchor).days) <= window


def _on_this_day_score(items: list, today) -> float:
    """그날 묶음의 '볼 만한 정도'. 식상함 방지 게이트 (자문 ChatGPT 공식)."""
    n = len(items)
    good = [x for x in items if _q(x) > 0]
    videos = [x for x in items if x.get("type") == "video"]
    gps_keys = {x.get("place_key") for x in items if x.get("place_key")}
    favs = [x for x in items if x.get("is_favorite")]
    years = {datetime.fromtimestamp(_ts(x, "taken")).year for x in items if _ts(x, "taken")}
    score = 0.0
    score += min(20, len(good) * 2.0)
    score += min(10, len(videos) * 2.5)
    score += min(8, len(gps_keys) * 1.5)
    score += min(10, len(favs) * 5.0)
    score += min(8, len(years) * 2.0)
    if len(good) < 4:
        score -= 8
    junk = sum(1 for x in items if _q(x) <= -2)
    score -= (junk / max(1, n)) * 15
    return score


def _has_exact_day(items: list, today) -> bool:
    """묶음에 정확히 오늘(±1일) 사진이 있나 → 제목 '오늘' vs '이맘때' 판정용."""
    for x in items:
        t = _ts(x, "taken")
        if t and _within_month_day(datetime.fromtimestamp(t).date(), today, 1):
            return True
    return False


def build_on_this_day_cards(items: list, today) -> list:
    """'몇 년 전 오늘' — 풍성하게 ±3 우선→±7 폴백(2026-06-10 사용자). 현재연도 제외,
    score≥14 게이트. 제목=정확히 오늘 사진 있으면 '오늘', 아니면 '이맘때'."""
    cur_year = today.year
    for window in (3, 7):
        by_year: dict[int, list] = {}
        for it in items:
            t = _ts(it, "taken")
            if not t:
                continue
            d = datetime.fromtimestamp(t).date()
            if d.year >= cur_year:
                continue
            if _within_month_day(d, today, window):
                by_year.setdefault(d.year, []).append(it)
        if not by_year:
            continue

        # 1) 연도별 카드 (그 해가 충분히 강하면)
        year_cards = []
        for yr, arr in sorted(by_year.items(), reverse=True):
            good = [x for x in arr if _q(x) > 0]
            if len(good) >= 4 and _on_this_day_score(arr, today) >= 12:
                n = cur_year - yr
                title = f"{n}년 전 오늘" if _has_exact_day(good, today) else f"{n}년 전 이맘때"
                year_cards.append(_make_card(
                    f"otd-{yr}-{today.month:02d}-{today.day:02d}",
                    "on_this_day", title, select_diverse(good, 40)))
        if year_cards:
            return year_cards[:2]

        # 2) 연도별 빈약 → 통합 카드
        merged = [x for arr in by_year.values() for x in arr if _q(x) > 0]
        if len(merged) >= 5 and _on_this_day_score(merged, today) >= 12:
            title = "지난 오늘들의 추억" if _has_exact_day(merged, today) else f"{today.month}월 이맘때의 추억"
            return [_make_card(
                f"otd-merged-{today.month:02d}-{today.day:02d}",
                "on_this_day", title, select_diverse(merged, 40))]
    return []


def _cold_start_cards(items: list, today) -> list:
    """희소/신규 유저 — '추억' 대신 '정리' 언어(빈약해 보이면 첫인상 망함)."""
    cards = []
    recent = sorted((x for x in items if x.get("added_at")),
                    key=lambda x: x["added_at"], reverse=True)
    good_recent = [x for x in recent if _q(x) > -2][:30]
    if len(good_recent) >= 10:
        cards.append(_make_card("cs-recent", "recent_added",
                                "최근 가져온 사진", good_recent))
    return cards[:1]


def build_special_day_cards(items: list, today, max_cards: int = 4) -> list:
    """특별했던 날/요일 — 평소 대비 이상치(밀도급증·영상·즐겨찾기·주말). GPS-free."""
    by_day: dict = {}
    for it in items:
        t = _ts(it, "taken")
        if not t:
            continue
        d = datetime.fromtimestamp(t).date()
        by_day.setdefault(d, []).append(it)
    stats = []
    for d, arr in by_day.items():
        good = [x for x in arr if _q(x) > 0]
        if len(good) < 6:               # 진짜 이벤트(많이 찍은 날)만 — 빈약한 날 배제
            continue
        ts_list = [_ts(x, "taken") for x in arr]
        span_h = (max(ts_list) - min(ts_list)) / 3600.0 if len(ts_list) > 1 else 0
        junk = sum(1 for x in arr if _q(x) <= -2) / max(1, len(arr))
        stats.append({"date": d, "good": len(good),
                      "vid": sum(1 for x in arr if x.get("type") == "video"),
                      "fav": sum(1 for x in arr if x.get("is_favorite")),
                      "span": span_h, "junk": junk, "items": good})
    if len(stats) < 5:
        return []
    goods = sorted(s["good"] for s in stats)
    n = len(goods)
    med = goods[n // 2]
    mad = sorted(abs(g - med) for g in goods)[n // 2] or 1   # robust 분산
    wd_kr = ["월", "화", "수", "목", "금", "토", "일"]
    for s in stats:
        z = (s["good"] - med) / (1.4826 * mad + 2)
        v = 1.6 * z + 1.2 * min(s["span"] / 4, 1.5) + 1.0 * min(s["vid"], 4) + 0.8 * s["fav"]
        if s["date"].weekday() >= 5:
            v += 1.5
        s["sc"] = v - s["junk"] * 5
    stats.sort(key=lambda s: s["sc"], reverse=True)
    cards = []
    for s in stats:                     # 점수순 전체 스캔 (빈약하면 다음 후보)
        if len(cards) >= max_cards:
            break
        if s["sc"] < 4:
            break                        # 점수 내림차순이라 이하는 다 미달
        sel = select_diverse(s["items"], 40)
        if len(sel) < 5:                # 선별 후 5장 미만이면 안 특별함 → 다음 날
            continue
        weekend = s["date"].weekday() >= 5
        title = f"특별했던 {wd_kr[s['date'].weekday()]}요일" if weekend else "주목할 만한 날"
        cards.append(_make_card(f"sp-{s['date'].isoformat()}", "special_day", title, sel))
    return cards


def build_notable_video_cards(items: list, max_items: int = 20) -> list:
    """주목할 만한 영상 — 길이·fps·해상도·cam (화면녹화·너무짧음/김 제외). GPS-free."""
    good = [x for x in items if x.get("type") == "video" and _video_fragment(x) > 0]
    if len(good) < 3:
        return []
    good.sort(key=_video_fragment, reverse=True)
    sel = sorted(good[:max_items], key=lambda x: _ts(x, "taken"))
    return [_make_card("vid-notable", "notable_video", "주목할 만한 영상", sel)]


# ═══════════════════════════════════════════════════════════════════════
# 확장 렌즈 카탈로그 (2026-06-10, 메타데이터 전용·ML 0·오프라인)
#   공유 캡처풀 필터 + 명절/계절/주말/월별베스트/모인날/연말결산.
#   NEW 필드(is_screenshot·faces_count·country 등)는 백필 후 채워짐 →
#   NULL/누락 시 파일명 휴리스틱으로 graceful degrade (over-filter 금지).
# ═══════════════════════════════════════════════════════════════════════

_FN_NONCAPTURE = re.compile(r"screenshot|스크린샷|download|kakao|카카오", re.I)


def _is_capture(it: dict) -> bool:
    """'진짜 찍은 것' 판정 — 캡처풀 단위 필터(아래 _capture_pool 가 호출)."""
    if it.get("is_hidden"):
        return False
    if it.get("type") not in ("photo", "video"):
        return False
    fn = it.get("filename") or ""
    # 파일명이 명백히 비-캡처(스샷/다운로드/카톡)면 제외 (백필 전에도 작동)
    if _FN_NONCAPTURE.search(fn) or _FN_SCREENSHOT.search(fn):
        return False
    iss = it.get("is_screenshot")
    if iss == 1:                      # 백필된 스샷 플래그 = 확정 제외
        return False
    has_cam = bool(it.get("cam_make"))
    # cam_make 있으면 진짜 촬영. 없으면 카메라식 파일명 휴리스틱으로 구제.
    if has_cam:
        return True
    if _FN_CAMERA.search(fn):
        return True
    # 백필 전(is_screenshot NULL)·cam 없음·카메라식 파일명도 아님 → 단순규칙 폴백
    if iss is None and re.search(r"\d{8}[_-]\d{6}|dcim", fn, re.I):
        return True
    return False


def _capture_pool(items: list) -> list:
    """모든 신규 렌즈가 공유하는 '진짜 캡처' 풀. over-filter 금지 — 모호하면 살림."""
    return [it for it in items if _is_capture(it)]


def _cover_face_first(items: list, n: int = COVERS) -> list:
    """표지 — faces_count 있으면 사람 많은 순, 없으면 품질순."""
    has_faces = any(x.get("faces_count") for x in items)
    if has_faces:
        ranked = sorted(items, key=lambda x: ((x.get("faces_count") or 0), _q(x)), reverse=True)
    else:
        ranked = sorted(items, key=_q, reverse=True)
    return ranked[:n]


def _make_card_faces(card_id: str, card_type: str, title: str, items: list) -> dict:
    """_make_card 와 동일 shape 이되 표지를 faces_count 우선으로."""
    covers = _cover_face_first(items, COVERS)
    return {
        "id": card_id,
        "type": card_type,
        "title": title,
        "coverIds": [str(c["id"]) for c in covers],
        "itemIds": [str(it["id"]) for it in items],
        "count": len(items),
    }


def _seed_pick(candidates: list, today, key=lambda c: c["id"]):
    """상태 없는 결정론 회전 — 같은 ISO주=고정, 새 주=회전. 정렬 후 반환."""
    if not candidates:
        return candidates
    wk = today.isocalendar()[1]
    return sorted(candidates, key=lambda c: hashlib.sha1(
        f"{key(c)}|{wk}".encode()).hexdigest())


# ── 1. 명절 (설날·추석 음력→양력 정적표 2015~2030, +고정 명절) ──────────
#   양력 환산일(실측). seollal=(월,일), chuseok=(월,일).
_LUNAR_HOLIDAYS = {
    2015: ((2, 19), (9, 27)), 2016: ((2, 8), (9, 15)), 2017: ((1, 28), (10, 4)),
    2018: ((2, 16), (9, 24)), 2019: ((2, 5), (9, 13)), 2020: ((1, 25), (10, 1)),
    2021: ((2, 12), (9, 21)), 2022: ((2, 1), (9, 10)), 2023: ((1, 22), (9, 29)),
    2024: ((2, 10), (9, 17)), 2025: ((1, 29), (10, 6)), 2026: ((2, 17), (9, 25)),
    2027: ((2, 7), (9, 15)), 2028: ((1, 27), (10, 3)), 2029: ((2, 13), (9, 22)),
    2030: ((2, 3), (9, 12)),
}
_HOLIDAY_GOOD_MIN = 6


# 카드 id 는 _공유 키_(/box/{key})로 쓰여 ASCII 여야 함 — 한글 명절명 → ASCII slug.
_HOLIDAY_SLUG = {"설날": "seollal", "추석": "chuseok", "어린이날": "childrens",
                 "크리스마스": "xmas", "연말": "newyear"}


def _holiday_dates_for(year: int) -> list:
    """그 해의 (name, month, day) 명절 앵커 목록."""
    out = []
    lun = _LUNAR_HOLIDAYS.get(year)
    if lun:
        out.append(("설날", lun[0][0], lun[0][1]))
        out.append(("추석", lun[1][0], lun[1][1]))
    out.append(("어린이날", 5, 5))
    out.append(("크리스마스", 12, 25))
    out.append(("연말", 12, 31))
    return out


def build_holiday_cards(items: list, today) -> list:
    """명절 — 오늘이 D-7..D+3 창 안인 명절만, 과거 연도 ±1일 캡처를 묶음(≥6장)."""
    pool = _capture_pool(items)
    if not pool:
        return []
    # 오늘 근방(올해·내년 표) 명절 중 D-7..D+3 안에 드는 것 찾기
    active = []   # (name, anchor_date)
    for yr in (today.year, today.year + 1, today.year - 1):
        for name, mo, dy in _holiday_dates_for(yr):
            try:
                anchor = _date_t(yr, mo, dy)
            except ValueError:
                continue
            delta = (anchor - today).days
            if -3 <= delta <= 7:        # D-7..D+3 (오늘 기준 명절이 7일 앞~3일 지남)
                active.append((name, anchor))
    if not active:
        return []

    cards = []
    seen_dates = set()
    for name, anchor in active:
        # 과거 모든 연도에서 그 명절(±1일) 사진 모으기 (월/일 기준, 연도 무관)
        by_year: dict = {}
        for it in pool:
            t = _ts(it, "taken")
            if not t:
                continue
            d = datetime.fromtimestamp(t).date()
            if d.year >= today.year:     # 올해(진행중)는 제외, 과거 추억만
                continue
            # 그 연도의 같은 명절 양력일을 구해 ±1일 비교
            ha = None
            for hn, hmo, hdy in _holiday_dates_for(d.year):
                if hn == name:
                    try:
                        ha = _date_t(d.year, hmo, hdy)
                    except ValueError:
                        ha = None
                    break
            if ha is None:
                continue
            if abs((d - ha).days) <= 1:
                by_year.setdefault(d.year, []).append(it)
        for yr, arr in sorted(by_year.items(), reverse=True):
            good = [x for x in arr if _q(x) > 0]
            if len(good) < _HOLIDAY_GOOD_MIN:
                continue
            if yr in seen_dates:
                continue
            if name == "어린이날" and yr == today.year - 1:
                title = "작년 어린이날"
            else:
                title = f"{yr}년 {name}"
            sel = select_diverse(good, 40)
            if len(sel) < _HOLIDAY_GOOD_MIN:
                continue
            cards.append(_make_card_faces(
                f"hol-{_HOLIDAY_SLUG.get(name, 'h')}-{yr}", "holiday", title, sel))
            seen_dates.add(yr)
    return cards


# ── 2. 계절 (현재 계절의 과거 연도) ───────────────────────────────────
_SEASON_KR = {3: "봄", 6: "여름", 9: "가을", 12: "겨울"}


def _season_of(month: int) -> tuple:
    if month in (3, 4, 5):
        return (3, "봄")
    if month in (6, 7, 8):
        return (6, "여름")
    if month in (9, 10, 11):
        return (9, "가을")
    return (12, "겨울")


def build_season_cards(items: list, today) -> list:
    """계절 — 지금이 여름이면 과거 여름들만. good≥20, 연도는 day-seed 회전, ≤1장."""
    pool = _capture_pool(items)
    if not pool:
        return []
    skey, sname = _season_of(today.month)
    season_months = {
        3: {3, 4, 5}, 6: {6, 7, 8}, 9: {9, 10, 11}, 12: {12, 1, 2}}[skey]

    def _season_year(d):
        # 겨울(12,1,2)은 12월을 다음해 겨울로 묶음
        if skey == 12 and d.month in (1, 2):
            return d.year - 1
        return d.year

    by_year: dict = {}
    for it in pool:
        t = _ts(it, "taken")
        if not t:
            continue
        d = datetime.fromtimestamp(t).date()
        if d.month not in season_months:
            continue
        sy = _season_year(d)
        if sy >= today.year:             # 올해 계절(진행중) 제외 → 과거만
            continue
        by_year.setdefault(sy, []).append(it)

    cand = []
    for sy, arr in by_year.items():
        good = [x for x in arr if _q(x) > 0]
        if len(good) < 12:
            continue
        sel = select_diverse(good, 40)
        if len(sel) < 8:
            continue
        cand.append({"id": f"season-{skey}-{sy}", "year": sy, "sel": sel})   # id=ASCII(키 안전), 제목만 한글
    if not cand:
        return []
    # 자격 있는 연도 _전부_ 후보로 반환 (피드가 주-시드 회전·타입캡으로 1~2장만 채택).
    ordered = _seed_pick(cand, today)
    return [_make_card_faces(c["id"], "season",
                             f"{c['year']}년 {sname}", c["sel"]) for c in ordered]


# ── 3. 주말/일요일 (토·일·월에만 노출) ────────────────────────────────
def build_weekday_cards(items: list, today) -> list:
    """주말의 기록 — 토/일 사진(최근 ~12개월), 토·일·월에만. per-day quota 3."""
    if today.weekday() not in (5, 6, 0):    # Sat/Sun/Mon 만
        return []
    pool = _capture_pool(items)
    if not pool:
        return []
    cutoff = (datetime.combine(today, datetime.min.time()) - timedelta(days=370)).timestamp()
    per_day: dict = {}
    target = {5, 6}                          # 토(5)·일(6)
    for it in pool:
        t = _ts(it, "taken")
        if not t or t < cutoff:
            continue
        d = datetime.fromtimestamp(t)
        if d.weekday() not in target:
            continue
        per_day.setdefault(d.date(), []).append(it)
    chosen = []
    for d, arr in per_day.items():
        good = sorted((x for x in arr if _q(x) > 0), key=_q, reverse=True)[:3]
        chosen.extend(good)
    if len(chosen) < 10:
        return []
    sel = select_diverse(chosen, 40)
    if len(sel) < 8:
        return []
    # 일요일이 더 많으면 '일요일의 기록', 아니면 '주말의 가족시간'
    sun = sum(1 for x in sel if datetime.fromtimestamp(_ts(x, "taken")).weekday() == 6)
    title = "일요일의 기록" if sun >= len(sel) * 0.6 else "주말의 가족시간"
    return [_make_card_faces("weekend", "weekday", title, sel)]


# ── 4. 월별 베스트 (과거 연도의 같은 달) ──────────────────────────────
def build_month_best_cards(items: list, today) -> list:
    """월별 베스트 — 과거 연도의 '이번 달'(예: 2026-06 이면 2024년 6월). good≥15."""
    pool = _capture_pool(items)
    if not pool:
        return []
    mo = today.month
    by_year: dict = {}
    for it in pool:
        t = _ts(it, "taken")
        if not t:
            continue
        d = datetime.fromtimestamp(t).date()
        if d.month != mo or d.year >= today.year:
            continue
        by_year.setdefault(d.year, []).append(it)
    cards = []
    for yr, arr in sorted(by_year.items(), reverse=True):
        good = [x for x in arr if _q(x) > 0]
        if len(good) < 8:
            continue
        sel = select_diverse(good, 30)
        if len(sel) < 6:
            continue
        cards.append(_make_card_faces(
            f"mbest-{yr}-{mo:02d}", "month_best", f"{yr}년 {mo}월", sel))
    return cards


# ── 5. 모인 날 (faces_count 多 — 백필 필요) ───────────────────────────
def build_gathering_cards(items: list, today, max_cards: int = 1) -> list:
    """모인 날 — faces_count≥3 사진이 많았던 날(합≥5 또는 최대≥5). NULL뿐이면 []."""
    pool = _capture_pool(items)
    if not pool:
        return []
    if not any(x.get("faces_count") for x in pool):
        return []                            # 백필 전 = 발화 불가
    by_day: dict = {}
    for it in pool:
        t = _ts(it, "taken")
        if not t:
            continue
        d = datetime.fromtimestamp(t).date()
        by_day.setdefault(d, []).append(it)
    stats = []
    for d, arr in by_day.items():
        crowd = [x for x in arr if (x.get("faces_count") or 0) >= 3]
        if not crowd:
            continue
        face_sum = sum((x.get("faces_count") or 0) for x in crowd)
        face_max = max((x.get("faces_count") or 0) for x in crowd)
        if face_sum < 5 and face_max < 5:
            continue
        good = [x for x in arr if _q(x) > 0]
        if len(good) < 6:
            continue
        stats.append({"date": d, "score": face_sum + face_max * 2,
                      "items": good})
    if not stats:
        return []
    stats.sort(key=lambda s: s["score"], reverse=True)
    cards = []
    for s in stats:
        if len(cards) >= max_cards:
            break
        sel = select_diverse(s["items"], 40)
        if len(sel) < 6:
            continue
        cards.append(_make_card_faces(
            f"gather-{s['date'].isoformat()}", "gathering", "다 같이 모였던 날", sel))
    return cards


# ── 6. 연말 결산 (12월~1월에만) ───────────────────────────────────────
def build_year_review_cards(items: list, today) -> list:
    """연말 결산 — 12·1월에만. 월별 상위 5~8 + 즐겨찾기 전부 → select_diverse(60). good≥60."""
    if today.month not in (12, 1):
        return []
    pool = _capture_pool(items)
    if not pool:
        return []
    # 12월이면 올해, 1월이면 작년 = '돌아볼 해'
    review_year = today.year if today.month == 12 else today.year - 1
    by_month: dict = {}
    favs = []
    for it in pool:
        t = _ts(it, "taken")
        if not t:
            continue
        d = datetime.fromtimestamp(t).date()
        if d.year != review_year:
            continue
        if _q(it) <= 0:
            continue
        by_month.setdefault(d.month, []).append(it)
        if it.get("is_favorite"):
            favs.append(it)
    if not by_month:
        return []
    agg = list(favs)                         # 즐겨찾기는 항상 포함
    seen = {id(x) for x in agg}
    for m, arr in by_month.items():
        top = sorted(arr, key=_q, reverse=True)[:8]
        for x in top:
            if id(x) not in seen:
                agg.append(x)
                seen.add(id(x))
    good = [x for x in agg if _q(x) > 0]
    if len(good) < 40:
        return []
    sel = select_diverse(good, 60)
    if len(sel) < 30:
        return []
    title = (f"{review_year}년, 우리의 1년" if today.month == 12
             else f"{review_year}년 돌아보기")
    return [_make_card_faces(f"yreview-{review_year}", "year_review", title, sel)]


# ── 7. 월 경계선 앵커 (피드에 _항상_ 월 카드 ≥1, v2.1) ────────────────
def _prev_month(year: int, month: int) -> tuple:
    """(year, month) 의 직전 달."""
    return (year - 1, 12) if month == 1 else (year, month - 1)


def build_month_anchor_card(items, today):
    """경계선 앵커 — 피드가 _절대_ 월 카드 없이 비지 않게. 폴백 체인:
      1) 직전 _완료된_ 달(오늘 2026-06 → 2026-05). good≥8 게이트.
      2) 아니면 최대 12달 거슬러 올라가며 첫 good≥8 달.
      3) 아니면 라이브러리 전체에서 가장 많은 good≥8 달.
      4) 아니면 None(콜드스타트가 대체 — 가짜로 만들지 않음).
    각 후보는 select_diverse(good,30) 후 sel≥6 이면 채택, 아니면 체인 다음으로."""
    pool = _capture_pool(items)
    if not pool:
        return None

    # 달별 묶기 (good 만)
    by_month: dict = {}
    for it in pool:
        if _q(it) <= 0:
            continue
        t = _ts(it, "taken")
        if not t:
            continue
        d = datetime.fromtimestamp(t).date()
        by_month.setdefault((d.year, d.month), []).append(it)

    def _emit(ym):
        good = by_month.get(ym)
        if not good or len(good) < 8:
            return None
        sel = select_diverse(good, 30)
        if len(sel) < 6:
            return None
        yyyy, mm = ym
        return _make_card_faces(f"manchor-{yyyy}-{mm:02d}", "month_anchor",
                                f"{yyyy}년 {mm}월", sel)

    # 1) 직전 완료 달 → 2) 최대 12달 역행 (둘 다 같은 역행 루프로 처리)
    y, m = _prev_month(today.year, today.month)
    for _ in range(12):
        card = _emit((y, m))
        if card:
            return card
        y, m = _prev_month(y, m)

    # 3) 라이브러리 전체에서 가장 인구 많은 good≥8 달
    for ym, good in sorted(by_month.items(), key=lambda kv: len(kv[1]), reverse=True):
        card = _emit(ym)
        if card:
            return card

    # 4) 아무것도 없음 → 콜드스타트가 대체
    return None


# ── 8. 여행 (GPS-free, country 기반 — 1순위 여행) ─────────────────────
_COUNTRY_KR = {
    "JP": "일본", "US": "미국", "VN": "베트남", "TH": "태국", "TW": "대만",
    "CN": "중국", "PH": "필리핀", "SG": "싱가포르", "HK": "홍콩", "FR": "프랑스",
    "IT": "이탈리아", "ES": "스페인", "GB": "영국", "DE": "독일", "AU": "호주",
    "GU": "괌", "MO": "마카오", "ID": "인도네시아", "MY": "말레이시아",
    "LA": "라오스", "KH": "캄보디아", "MN": "몽골", "IN": "인도", "TR": "터키",
    "NL": "네덜란드", "CH": "스위스", "AT": "오스트리아", "GR": "그리스",
    "CA": "캐나다", "NZ": "뉴질랜드", "RU": "러시아", "AE": "아랍에미리트",
    "KR": "한국",
}
_TRIP_GAP_SEC = 14 * 86400         # 14일 이상 벌어지면 다른 trip


def _country_kr(country) -> str:
    """ISO('JP')→'일본'. 'MCC:xxx'·미매핑 → '해외'."""
    if not country or str(country).startswith("MCC:"):
        return "해외"
    return _COUNTRY_KR.get(str(country).upper(), "해외")


def _home_country(pool: list) -> str:
    """home = country-있는 행 중 최빈 country, 단 그 비중 ≥60% AND 그 행수 ≥30.
    아니면 'KR'. 'MCC:xxx' 도 유효한 distinct country 로 취급."""
    counts: dict = {}
    total = 0
    for it in pool:
        c = it.get("country")
        if c:
            counts[c] = counts.get(c, 0) + 1
            total += 1
    if not counts:
        return "KR"
    modal, modal_n = max(counts.items(), key=lambda kv: kv[1])
    if modal_n >= 30 and modal_n >= total * 0.6:
        return modal
    return "KR"


def build_travel_cards(items, today):
    """해외 여행 — GPS 없이 country(삼성 MCC/GPS) 로. trip = 같은 country 안에서
    14일 갭으로 분할. trip 게이트 raw≥10 AND good≥8. 윈도우 증강(MCC 는 삼성만
    태깅 → 같은 trip 의 아이폰·영상도 시간창으로 끌어옴). 모든 trip 반환."""
    pool = _capture_pool(items)
    if not pool:
        return []
    home = _home_country(pool)

    # 해외(=home 아님 & country 있음) 행을 country 별로 묶기
    abroad: dict = {}
    for it in pool:
        c = it.get("country")
        if c is None or c == home:
            continue
        t = _ts(it, "taken")
        if not t:
            continue
        abroad.setdefault(c, []).append(it)

    # 윈도우 증강용: 빠른 lookup (capture-pool 의 taken_at 있는 것)
    pool_dated = [(it, _ts(it, "taken")) for it in pool if _ts(it, "taken")]

    cards = []
    for country, rows in abroad.items():
        rows.sort(key=lambda x: _ts(x, "taken"))
        # 14일 갭으로 trip 분할
        trips, cur, last = [], [], None
        for it in rows:
            t = _ts(it, "taken")
            if last is not None and (t - last) > _TRIP_GAP_SEC:
                trips.append(cur)
                cur = []
            cur.append(it)
            last = t
        if cur:
            trips.append(cur)

        for trip in trips:
            start = _ts(trip[0], "taken")
            end = _ts(trip[-1], "taken")
            # 윈도우 증강 — [start-12h, end+12h] 안 & (country==trip-country OR NULL),
            #   단 country==home 제외, _q>0. (MCC 는 삼성만 → 아이폰·영상 합류)
            lo, hi = start - 12 * 3600, end + 12 * 3600
            members = {id(x) for x in trip}
            aug = list(trip)
            for it, t in pool_dated:
                if id(it) in members:
                    continue
                if t < lo or t > hi:
                    continue
                c = it.get("country")
                if c == home:
                    continue
                if not (c == country or c is None):
                    continue
                if _q(it) <= 0:
                    continue
                aug.append(it)
                members.add(id(it))

            raw = len(aug)
            good = [x for x in aug if _q(x) > 0]
            if raw < 10 or len(good) < 8:
                continue
            sel = select_diverse(good, 60)
            if len(sel) < 8:
                continue

            sd = datetime.fromtimestamp(start).date()
            yyyy, mm = sd.year, sd.month
            kr = _country_kr(country)
            cid = f"trip-{str(country).lower().replace(':', '')}-{yyyy}{mm:02d}"
            cards.append({
                "_country": country, "_kr": kr, "_year": yyyy, "_month": mm,
                "_start": sd, "_end": datetime.fromtimestamp(end).date(),
                "id": cid, "sel": sel,
            })

    if not cards:
        return []

    # 제목: 최근 12개월 안에 그 country 단일 trip 이면 '{국가}여행',
    #   아니면 '{yyyy}년 {m}월, {국가}여행'.
    cutoff = today.replace(year=today.year - 1) if today.month != 2 or today.day != 29 \
        else _date_t(today.year - 1, 2, 28)
    recent_count: dict = {}
    for c in cards:
        if c["_start"] >= cutoff:
            recent_count[c["_country"]] = recent_count.get(c["_country"], 0) + 1

    out = []
    for c in cards:
        single_recent = (c["_start"] >= cutoff and recent_count.get(c["_country"], 0) == 1)
        if single_recent:
            title = f"{c['_kr']}여행"
        else:
            title = f"{c['_year']}년 {c['_month']}월, {c['_kr']}여행"
        card = _make_card_faces(c["id"], "travel", title, c["sel"])
        # 여름휴가 retitle 판정용 메타 (피드가 사용)
        card["_start"] = c["_start"]
        card["_end"] = c["_end"]
        card["_kr"] = c["_kr"]
        out.append(card)
    # 최신 trip 우선 (피드가 most-recent first 로 채택)
    out.sort(key=lambda x: x["_start"], reverse=True)
    return out


# ── 9. 여름휴가 (여행 다음에 실행) ────────────────────────────────────
def build_summer_vacation_cards(items, today, travel_cards=None):
    """여름휴가 — 7/1~8/31 창, 과거 연도만.
    (A) 여행 trip 이 창과 ≥50%(일수) 겹치면 _발화 안 함_; 대신 그 여행 카드를
        '{yyyy}년 여름휴가 · {국가}' 로 retitle (피드가 적용).
    (B) 국내: 연속일 run(각 날 good≥6, run≥2일, 총 good≥20) → '{yyyy}년 여름휴가'.
    반환: {'cards': [...], 'retitle': {trip_id: new_title}}. 주-시드 회전으로 ≤1."""
    pool = _capture_pool(items)
    retitle: dict = {}
    if not pool:
        return {"cards": [], "retitle": retitle}

    # (A) 여행 trip 이 여름창과 겹치면 retitle 마커 (발화 X)
    overlap_years = set()
    for tc in (travel_cards or []):
        sd = tc.get("_start")
        ed = tc.get("_end")
        if not sd or not ed:
            continue
        if sd.year >= today.year:
            continue
        # 그 trip 의 해 7/1~8/31 과 일수 겹침
        wstart = _date_t(sd.year, 7, 1)
        wend = _date_t(sd.year, 8, 31)
        ov_start = max(sd, wstart)
        ov_end = min(ed, wend)
        ov_days = (ov_end - ov_start).days + 1 if ov_end >= ov_start else 0
        win_days = (wend - wstart).days + 1
        if ov_days >= win_days * 0.5:
            retitle[tc["id"]] = f"{sd.year}년 여름휴가 · {tc.get('_kr', '해외')}"
            overlap_years.add(sd.year)

    # (B) 국내 여름휴가 — 과거 연도, 7/1~8/31, 연속일 run
    by_day: dict = {}
    for it in pool:
        if _q(it) <= 0:
            continue
        t = _ts(it, "taken")
        if not t:
            continue
        d = datetime.fromtimestamp(t).date()
        if d.year >= today.year:
            continue
        if not (d.month in (7, 8)):
            continue
        by_day.setdefault(d, []).append(it)

    # 연도별 day-good 카운트로 연속 run 찾기
    day_good = {d: len([x for x in arr if _q(x) > 0]) for d, arr in by_day.items()}
    good_days = sorted([d for d, g in day_good.items() if g >= 6])

    cand = []
    i = 0
    while i < len(good_days):
        j = i
        while j + 1 < len(good_days) and (good_days[j + 1] - good_days[j]).days == 1:
            j += 1
        run_days = good_days[i:j + 1]
        if len(run_days) >= 2:
            yr = run_days[0].year
            if yr not in overlap_years:           # 그 해 여행으로 이미 retitle 됐으면 skip
                run_items = []
                for d in run_days:
                    run_items.extend(by_day.get(d, []))
                good = [x for x in run_items if _q(x) > 0]
                if len(good) >= 20:
                    sel = select_diverse(good, 50)
                    if len(sel) >= 12:
                        cand.append({"id": f"summer-{yr}", "year": yr, "sel": sel})
        i = j + 1

    cards = []
    if cand:
        ordered = _seed_pick(cand, today)
        pick = ordered[0]                          # ≤1 (주-시드 회전)
        cards.append(_make_card_faces(pick["id"], "summer",
                                      f"{pick['year']}년 여름휴가", pick["sel"]))
    return {"cards": cards, "retitle": retitle}


def _suppress_overlap(cards: list, thr: float = 0.35) -> list:
    """카드 간 itemIds 겹침 ≥thr 면 낮은 우선순위 제거 (먼저 온 카드 우선)."""
    kept = []
    for c in cards:
        cs = set(c["itemIds"])
        if any((len(cs & set(k["itemIds"])) / max(1, min(len(cs), len(k["itemIds"])))) >= thr
               for k in kept):
            continue
        kept.append(c)
    return kept


def _id_to_date(item_index: dict, item_id: str):
    """카드 itemId → 촬영 날짜 (date-collision 가드용)."""
    it = item_index.get(item_id)
    if not it:
        return None
    t = _ts(it, "taken")
    return datetime.fromtimestamp(t).date() if t else None


def _card_dates(card: dict, item_index: dict) -> set:
    """카드가 '대표하는' 날짜 집합 (표지 4장 기준 — 카드끼리 같은 날 회피)."""
    out = set()
    for cid in card.get("coverIds", []):
        d = _id_to_date(item_index, cid)
        if d:
            out.add(d)
    return out


# 날짜-충돌(used_dates) 가드가 적용되는 _day-lens_ 카드 타입만.
#   period 카드(month_anchor·month_best·season·travel·summer·year_review)는 면제 —
#   month_best 가 같은날 on_this_day 에 억눌리던 버그 해소. (itemId 0.35 겹침은 유지)
_DAY_LENS_TYPES = {"on_this_day", "special_day", "gathering", "holiday"}
_MEM_CAP = 8


def build_memories(items: list, today=None) -> list:
    """최상단 회상 피드 (/api/main/memories). 최대 8슬롯, 다양한 렌즈를 섞음(도배 방지).
    슬롯: ①몇년전오늘(≤2) → ②월앵커(_보장_·바이패스) → ③여행(≤1,주회전,최신우선)
    → ④달력(명절>연말>주말) → ⑤이벤트풀(모임+특별+여름+계절+월베스트 회전)
    → ⑥플레이버(영상+계절+월베스트 회전) → ⑦⑧채움.
    규칙: 같은 렌즈 ≤2 · itemId 겹침억제(0.35) · 날짜충돌은 day-lens 끼리만(period 면제).
    회전=hash((card_id, ISO주)) 무상태. 콜드스타트는 기존 동작 유지."""
    if today is None:
        today = datetime.now().date()
    dated = [it for it in items if not it.get("is_hidden")]
    for it in dated:
        it["_q"] = quality_score(it)
    item_index = {str(it["id"]): it for it in dated}

    # 각 렌즈 후보 산출 (실제 빌더 호출 — 게이팅은 빌더가 알아서)
    otd = build_on_this_day_cards(dated, today)            # ① (최우선·첫카드)
    month_anchor = build_month_anchor_card(dated, today)   # ② (보장)
    travel = build_travel_cards(dated, today)              # ③ (1순위 여행)
    holiday = build_holiday_cards(dated, today)
    year_review = build_year_review_cards(dated, today)
    weekend = build_weekday_cards(dated, today)
    gathering = build_gathering_cards(dated, today)
    special = build_special_day_cards(dated, today)
    season = build_season_cards(dated, today)
    month_best = build_month_best_cards(dated, today)
    notable_vid = build_notable_video_cards(dated)

    # 여름휴가 (여행 다음 실행) — 여행 trip 이 여름창 겹치면 retitle 마커 반환
    summer_res = build_summer_vacation_cards(dated, today, travel_cards=travel)
    summer = summer_res["cards"]
    retitle = summer_res["retitle"]
    # 여름휴가 retitle 적용 (여행 카드 제목 교체)
    for tc in travel:
        if tc["id"] in retitle:
            tc["title"] = retitle[tc["id"]]

    # ③ 여행: 주-시드 회전(같은 주 고정) + 최신 trip 우선
    travel = _seed_pick(travel, today)
    travel.sort(key=lambda x: x.get("_start"), reverse=True)

    # ④ 달력 이벤트 우선순위: 명절(창 안) > 연말결산(12-1월) > 주말(토일월)
    calendar = (holiday or year_review or weekend)

    # ⑤ 이벤트 후보 풀(회전) — 모임/특별한날/여름/계절/월베스트
    event_pool = []
    event_pool += gathering
    event_pool += special
    event_pool += summer
    event_pool += season
    event_pool += month_best
    event_pool = _seed_pick(event_pool, today)

    # ⑥ 플레이버 — 영상/계절/월베스트(회전)
    flavor_pool = []
    flavor_pool += notable_vid
    flavor_pool += season
    flavor_pool += month_best
    flavor_pool = _seed_pick(flavor_pool, today)

    # 슬롯 순서대로 채우되: 렌즈타입 ≤2, itemId 겹침억제, 날짜충돌은 day-lens 끼리만
    selected = []
    used_dates: set = set()       # day-lens 카드가 대표한 날짜 (period 카드는 기여·검사 안 함)
    type_count: dict = {}

    def _try_add(card) -> bool:
        if not card:
            return False
        if any(card["id"] == c["id"] for c in selected):
            return False
        if len(selected) >= _MEM_CAP:
            return False
        if type_count.get(card["type"], 0) >= 2:
            return False
        cs = set(card["itemIds"])
        # 겹침 억제(먼저 온 카드 우선)
        for k in selected:
            ks = set(k["itemIds"])
            if (len(cs & ks) / max(1, min(len(cs), len(ks)))) >= 0.35:
                return False
        # 날짜 충돌은 _day-lens 카드끼리만_ (period 카드는 면제 → month_best 억압 버그 해소)
        is_day_lens = card["type"] in _DAY_LENS_TYPES
        cds = _card_dates(card, item_index) if is_day_lens else set()
        if cds and (cds & used_dates):
            return False
        selected.append(card)
        if is_day_lens:
            used_dates.update(cds)
        type_count[card["type"]] = type_count.get(card["type"], 0) + 1
        return True

    # ① 첫 카드 = 몇 년 전 오늘 (있으면 우선)
    for c in otd[:2]:
        if len(selected) >= _MEM_CAP:
            break
        _try_add(c)

    # ② 월 앵커 — _보장_. _try_add 바이패스(타입캡·겹침·날짜충돌 무시).
    #    삽입 후 itemId 는 겹침셋에 들어가지만 날짜는 used_dates 에 안 넣음.
    if month_anchor and not any(month_anchor["id"] == c["id"] for c in selected):
        selected.append(month_anchor)
        type_count[month_anchor["type"]] = type_count.get(month_anchor["type"], 0) + 1

    # ③ 여행 (≤1)
    travel_added = 0
    for c in travel:
        if len(selected) >= _MEM_CAP or travel_added >= 1:
            break
        if _try_add(c):
            travel_added += 1

    # ④ 달력 이벤트
    for c in calendar:
        if len(selected) >= _MEM_CAP:
            break
        _try_add(c)

    # ⑤ 이벤트 풀
    for c in event_pool:
        if len(selected) >= _MEM_CAP:
            break
        _try_add(c)

    # ⑥ 플레이버
    for c in flavor_pool:
        if len(selected) >= _MEM_CAP:
            break
        _try_add(c)

    # ⑦⑧ 채움 — 남은 모든 후보로 빈 슬롯만(억지로 채우지 않음)
    for c in (otd + travel + calendar + event_pool + flavor_pool):
        if len(selected) >= _MEM_CAP:
            break
        _try_add(c)

    if not selected:
        selected = _cold_start_cards(dated, today)
    # 내부 메타 키 제거 후 반환
    for c in selected:
        c.pop("_start", None)
        c.pop("_end", None)
        c.pop("_kr", None)
    return selected[:_MEM_CAP]
