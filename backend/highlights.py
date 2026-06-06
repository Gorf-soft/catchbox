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
            it["_score"] = _score(it)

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

        # "이 달 최고의 사진" — 월 전체 상위 N (버스트 제거)
        good = [it for it in mitems if it["_score"] > 0]
        best = _dedup_bursts(sorted(good, key=lambda x: x["_score"], reverse=True), mode)
        if len(best) >= MIN_STORY_ITEMS:
            topn = best[:MONTH_BEST_N]
            stories.append({
                "id": f"best-{y}-{m:02d}",
                "title": f"{y}년 {m}월 최고의 사진",
                "coverIds": [str(it["id"]) for it in topn[:COVERS]],
                "itemIds": [str(it["id"]) for it in topn],
                "count": len(topn),
            })

        # 이벤트 스토리 (여행/생일 단위)
        for ev in events:
            kept = [it for it in ev if it["_score"] > 0]
            if len(kept) < MIN_STORY_ITEMS:
                continue
            covers = _dedup_bursts(sorted(kept, key=lambda x: x["_score"], reverse=True), mode)[:COVERS]
            # 시간순 itemIds (보기 흐름)
            ordered = sorted(kept, key=lambda x: _ts(x, mode))
            stories.append({
                "id": f"ev-{y}-{m:02d}-{_ts(ev[0], mode)}",
                "title": _event_title(ev, mode),
                "coverIds": [str(c["id"]) for c in covers],
                "itemIds": [str(it["id"]) for it in ordered],
                "count": len(ordered),
            })

        if stories:
            result.append({"year": y, "month": m, "key": f"{y}-{m}", "stories": stories})
    return result
