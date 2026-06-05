"""
exif_backfill.py — 사진 EXIF 후작업 백필 (촬영일 타임라인 enabler).

배경 (2026-06-05 사용자 결정 A):
  사진(홈) = 추억 타임라인 → _촬영일(EXIF DateTimeOriginal)_ 순 정렬이 핵심.
  허브 스캔은 확장자 결정론(빠름)이라 EXIF 를 안 읽음 → taken_at 초기값 = mtime(복사시각).
  받은/복사 파일은 mtime 도 복사시각이라, 진짜 촬영일의 유일한 출처 = EXIF.

설계:
  - 부팅 스캔 _후_ 백그라운드 1회 패스. 파일당 _딱 한 번_ EXIF 읽고 DB(catchbox.db)에 캐시.
  - exif_scanned=1 마커 → 다음 실행부턴 재작업 0, DB 에서 바로 불러옴. 새 파일만 추가 처리.
  - 같은 패스에서 GPS 좌표(위/경도)도 확보 → 장소 묶음(Phase2) 때 5천 장 재스캔 0.
  - 사용 중 디스크 독점 방지: 배치 사이 짧은 yield.

path-only 원칙 유지: 원본 파일 _읽기만_, 절대 수정/이동 안 함.
"""

import logging
import time
from datetime import datetime
from pathlib import Path
from typing import Optional, Tuple

logger = logging.getLogger("catchbox.exif")

# EXIF 촬영일/GPS 가 들어있을 수 있는 확장자 (HEIC = pillow-heif 등록 시 지원).
_EXIF_EXTS = {".jpg", ".jpeg", ".heic", ".heif", ".tif", ".tiff"}


def _to_degrees(value, ref) -> Optional[float]:
    """EXIF GPS (도,분,초) rational 3-tuple + 방위(N/S/E/W) → 십진수 도."""
    try:
        d = float(value[0]); m = float(value[1]); s = float(value[2])
        deg = d + (m / 60.0) + (s / 3600.0)
        if str(ref).upper() in ("S", "W"):
            deg = -deg
        if deg < -180 or deg > 180:
            return None
        return round(deg, 6)
    except Exception:
        return None


def _clean(s) -> Optional[str]:
    if s is None:
        return None
    t = str(s).strip().strip("\x00").strip()
    return t[:80] if t else None


def extract_meta(path: Path) -> dict:
    """이미지 1회 열어 메타 추출 → {taken_at, gps_lat, gps_lon, width, height, cam_make, cam_model}.

    - width/height: _모든_ 사진(png 스크린샷 포함) — img.size, EXIF 방향(0x0112)으로 가로/세로 보정.
      → justified 그리드의 진짜 가로/세로 구분 근거. (이게 없어 4:3 기본으로 깔리던 문제 해결)
    - taken_at/gps/cam: EXIF 있는 포맷(jpg/heic/tif)만. 없으면 None.
    실패해도 빈 dict 가 아니라 부분값 반환 (size 만이라도).
    """
    out = {"taken_at": None, "gps_lat": None, "gps_lon": None,
           "width": None, "height": None, "cam_make": None, "cam_model": None}
    try:
        from PIL import Image
        with Image.open(str(path)) as img:
            w, h = img.size
            exif = None
            try:
                exif = img.getexif()
            except Exception:
                exif = None
            # 방향 보정 — 5/6/7/8 은 90° 회전이라 표시 시 가로↔세로 뒤바뀜.
            orient = None
            if exif:
                try:
                    orient = exif.get(0x0112)
                except Exception:
                    orient = None
            if orient in (5, 6, 7, 8):
                w, h = h, w
            if w and h:
                out["width"], out["height"] = int(w), int(h)

            if exif and path.suffix.lower() in _EXIF_EXTS:
                # 촬영장비 (main IFD): Make(0x010F) / Model(0x0110)
                out["cam_make"] = _clean(exif.get(0x010F))
                out["cam_model"] = _clean(exif.get(0x0110))
                # 촬영일 — Exif sub-IFD(0x8769): DateTimeOriginal(0x9003)/Digitized(0x9004), 폴백 DateTime(0x0132)
                try:
                    sub = exif.get_ifd(0x8769)
                except Exception:
                    sub = {}
                raw_dt = (sub.get(0x9003) or sub.get(0x9004) or exif.get(0x0132))
                if raw_dt:
                    txt = str(raw_dt).strip()
                    for fmt in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
                        try:
                            out["taken_at"] = datetime.strptime(txt, fmt).timestamp()
                            break
                        except ValueError:
                            continue
                # GPS — GPSInfo IFD(0x8825): Ref/위도/Ref/경도 = tag 1/2/3/4
                try:
                    gps = exif.get_ifd(0x8825)
                except Exception:
                    gps = {}
                if gps:
                    out["gps_lat"] = _to_degrees(gps.get(2), gps.get(1))
                    out["gps_lon"] = _to_degrees(gps.get(4), gps.get(3))
    except Exception as e:
        logger.debug("[exif] read skip %s (%s)", path.name, e)
    return out


def run_exif_backfill(hub_index, *, stop_check=None, batch: int = 150,
                      batch_pause: float = 0.4) -> int:
    """exif_scanned=0 사진을 배치로 처리. 파일당 1회 EXIF → set_exif(DB 캐시).

    stop_check(): True 반환 시 즉시 중단 (종료 시그널 등). 반환 = 처리한 항목 수.
    """
    try:
        pending = hub_index.count_pending_exif()
    except Exception:
        pending = -1
    if pending == 0:
        return 0
    logger.info("[exif] backfill start (pending=%s)", pending)
    total = 0
    while True:
        if stop_check and stop_check():
            logger.info("[exif] backfill stopped (processed=%d)", total)
            return total
        try:
            rows = hub_index.items_pending_exif(batch)
        except Exception:
            logger.debug("[exif] pending query failed", exc_info=True)
            break
        if not rows:
            break
        for it in rows:
            if stop_check and stop_check():
                logger.info("[exif] backfill stopped (processed=%d)", total)
                return total
            try:
                m = extract_meta(Path(it["path"]))
                hub_index.set_exif(it["id"], **m)
            except Exception:
                # 어떤 이유로든 실패해도 마커는 찍어 무한 재시도 방지.
                try:
                    hub_index.set_exif(it["id"])
                except Exception:
                    pass
            total += 1
        logger.info("[exif] backfill progress: %d", total)
        time.sleep(batch_pause)   # 사용 중 디스크 독점 방지
    if total:
        logger.info("[exif] backfill done: %d items (촬영일/GPS DB 캐시)", total)
    return total
