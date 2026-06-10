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

import re
from collections import OrderedDict
from datetime import datetime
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
    """items = 전체 행(메타 포함). 반환 = [{year, month, key, stories:[{id,title,coverIds,itemIds,count}]}]."""
    dated = [it for it in items if _ts(it, mode) > 0]
    if not dated:
        return []

    # 월별 묶기 (입력 정렬 무관)
    months: "OrderedDict[tuple, list]" = OrderedDict()
    for it in sorted(dated, key=lambda x: _ts(x, mode), reverse=True):
        d = datetime.fromtimestamp(_ts(it, mode))
        months.setdefault((d.year, d.month), []).append(it)

    result = []
    for (y, m), mitems in months.items():
        for it in mitems:
            it["_score"] = quality_score(it)   # 2026-06-10: 개선 점수(즐겨찾기·영상·폴더 반영)로 교체

        # 이벤트 분리 (시간 오름차순)
        asc = sorted(mitems, key=lambda x: _ts(x, mode))
        events, cur, last = [], [], None
        for it in asc:
            t = _ts(it, mode)
            if last is not None and (t - last) > EVENT_GAP_SEC:
                events.append(cur)
                cur = []
            cur.append(it)
            last = t
        if cur:
            events.append(cur)

        stories = []

        # 🔴 2026-06-10: per-month "월 최고의 사진"·"M월 D일" 카드 _전부 폐기_ (사용자: 부정확 + 클릭 안 열림).
        #   회상은 최상단 /memories(몇 년 전 오늘·특별한 날·영상)로 이전. per-month 슬롯은 비움(B 결정).
        #   정확한 per-month 이벤트 카드는 Phase B(home+장소 로직)에서 부활. 아래 events 계산은 그때 재사용.

        # 🔴 2026-06-10: 부정확한 "M월 D일의 추억"(6h갭, 장소무시) 이벤트 카드 _폐기_.
        #   per-month 슬롯은 유지(B 결정), 정확한 이벤트 카드는 Phase B(home+장소 로직)에서 부활.
        #   당장은 월최고(개선점수)만. (events 계산은 Phase B 가 재사용 — 지금은 미emit.)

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
    covers = sorted(items, key=_q, reverse=True)[:COVERS]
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
            if len(good) >= 4 and _on_this_day_score(arr, today) >= 14:
                n = cur_year - yr
                title = f"{n}년 전 오늘" if _has_exact_day(good, today) else f"{n}년 전 이맘때"
                year_cards.append(_make_card(
                    f"otd-{yr}-{today.month:02d}-{today.day:02d}",
                    "on_this_day", title, select_diverse(good, 40)))
        if year_cards:
            return year_cards[:2]

        # 2) 연도별 빈약 → 통합 카드
        merged = [x for arr in by_year.values() for x in arr if _q(x) > 0]
        if len(merged) >= 5 and _on_this_day_score(merged, today) >= 14:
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


def build_special_day_cards(items: list, today, max_cards: int = 1) -> list:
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
        if len(good) < 8:               # 진짜 이벤트(많이 찍은 날)만 — 빈약한 날 배제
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
        if s["sc"] < 5:
            break                        # 점수 내림차순이라 이하는 다 미달
        sel = select_diverse(s["items"], 40)
        if len(sel) < 6:                # 선별 후 6장 미만이면 안 특별함 → 다음 날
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


def build_memories(items: list, today=None) -> list:
    """최상단 회상 카드 (/api/main/memories). 우선순위: 몇 년 전 오늘 → 특별한 날 → 영상.
    전부 GPS-free (장소/여행 카드는 Phase B — GPS 차면 자동 활성). 겹침 억제 후 최대 5장."""
    if today is None:
        today = datetime.now().date()
    dated = [it for it in items if not it.get("is_hidden")]
    for it in dated:
        it["_q"] = quality_score(it)
    cards = []
    cards += build_on_this_day_cards(dated, today)
    cards += build_special_day_cards(dated, today)
    cards += build_notable_video_cards(dated)
    if not cards:
        cards = _cold_start_cards(dated, today)
    return _suppress_overlap(cards)[:5]
