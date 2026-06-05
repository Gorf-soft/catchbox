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
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Optional, Tuple

logger = logging.getLogger("catchbox.exif")

# 🔴 pregen 단일 실행 보장 — main_rescan 이 포커스/새로고침마다 호출돼도 _하나만_ 돌게.
#   (없으면 rescan 마다 새 스레드 → ffmpeg 수십개 동시 실행 → CPU 병목. 2026-06-06 버그.)
_PREGEN_RUN_LOCK = threading.Lock()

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


def _parse_iso_ts(s) -> Optional[float]:
    """ffprobe creation_time(ISO8601, UTC 'Z') → unix ts. 실패 시 None."""
    if not s:
        return None
    txt = str(s).strip().replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(txt).timestamp()
    except Exception:
        pass
    try:
        return datetime.strptime(txt[:19], "%Y-%m-%dT%H:%M:%S").timestamp()
    except Exception:
        return None


def _rotation_of(stream: dict) -> int:
    """ffprobe 스트림의 회전각(0/90/180/270). tags.rotate 또는 side_data displaymatrix."""
    try:
        r = abs(int((stream.get("tags") or {}).get("rotate") or 0)) % 360
        if r:
            return r
    except (TypeError, ValueError):
        pass
    for sd in (stream.get("side_data_list") or []):
        try:
            r = abs(int(round(float(sd.get("rotation") or 0)))) % 360
            if r:
                return r
        except (TypeError, ValueError):
            pass
    return 0


def _video_via_ffprobe(ffprobe, path: Path, out: dict, flags: int) -> None:
    import json
    import subprocess
    r = subprocess.run(
        [ffprobe, "-v", "error", "-print_format", "json",
         "-show_format", "-show_streams", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="ignore",
        timeout=15, creationflags=flags,
    )
    if r.returncode != 0:
        return
    data = json.loads(r.stdout or "{}")
    fmt = data.get("format") or {}
    if out["taken_at"] is None:
        out["taken_at"] = _parse_iso_ts((fmt.get("tags") or {}).get("creation_time"))
    if out["duration"] is None:
        try:
            d = float(fmt.get("duration") or 0)
            out["duration"] = d if d > 0 else None
        except (TypeError, ValueError):
            pass
    for s in (data.get("streams") or []):
        if s.get("codec_type") == "video":
            if out.get("vcodec") is None:
                out["vcodec"] = (s.get("codec_name") or "").lower() or None
            if out["width"] is None:
                w = int(s.get("width") or 0); h = int(s.get("height") or 0)
                if _rotation_of(s) in (90, 270):
                    w, h = h, w
                if w and h:
                    out["width"], out["height"] = w, h
            break


def _video_via_ffmpeg_stderr(ffmpeg, path: Path, out: dict, flags: int) -> None:
    """ffprobe.exe 미번들 시 폴백 — ffmpeg -i stderr 에 creation_time·Duration·해상도 출력."""
    import re
    import subprocess
    r = subprocess.run(
        [ffmpeg, "-hide_banner", "-i", str(path)],
        capture_output=True, text=True, encoding="utf-8", errors="ignore",
        timeout=15, creationflags=flags,
    )
    err = r.stderr or ""   # ffmpeg -i (출력 없음) = exit 1 + stderr 에 메타 = 정상
    if out["taken_at"] is None:
        m = re.search(r"creation_time\s*:\s*(\S+)", err)   # 첫 매칭 = 컨테이너 레벨
        if m:
            out["taken_at"] = _parse_iso_ts(m.group(1))
    if out["duration"] is None:
        m = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.\d+)", err)
        if m:
            out["duration"] = int(m.group(1)) * 3600 + int(m.group(2)) * 60 + float(m.group(3))
    if out.get("vcodec") is None:
        mc = re.search(r"Video:\s*(\w+)", err)
        if mc:
            out["vcodec"] = mc.group(1).lower()
    if out["width"] is None:
        m = re.search(r"Stream #\d+:\d+.*?:\s*Video:.*?(\d{2,5})x(\d{2,5})", err)
        if m:
            w, h = int(m.group(1)), int(m.group(2))
            mr = re.search(r"rotation of (-?\d+(?:\.\d+)?) degrees", err)
            if mr and abs(int(float(mr.group(1)))) % 360 in (90, 270):
                w, h = h, w
            out["width"], out["height"] = w, h


def extract_video_meta(path: Path) -> dict:
    """영상 메타 → {taken_at, width, height, duration}. taken_at = creation_time (촬영일).
    ffprobe.exe 있으면 우선(JSON, 정확), 없거나 부족하면 ffmpeg -i stderr 폴백.
    (영상은 EXIF 가 없어 creation_time 이 유일한 날짜원.)"""
    out = {"taken_at": None, "width": None, "height": None, "duration": None, "vcodec": None}
    try:
        from backend.api_share_video import _ffmpeg_paths, _creation_flags
        ffmpeg, ffprobe = _ffmpeg_paths()
        flags = _creation_flags()
        if ffprobe:
            try:
                _video_via_ffprobe(ffprobe, path, out, flags)
            except Exception as e:
                logger.debug("[exif] ffprobe failed %s (%s)", path.name, e)
        if (out["taken_at"] is None or out["width"] is None) and ffmpeg:
            try:
                _video_via_ffmpeg_stderr(ffmpeg, path, out, flags)
            except Exception as e:
                logger.debug("[exif] ffmpeg meta failed %s (%s)", path.name, e)
    except Exception as e:
        logger.debug("[exif] video probe skip %s (%s)", path.name, e)
    # 🔴 다운받은 영상 = creation_time 없음 → mtime(다운로드시각)이 "오늘"로 오인됨.
    #   추출은 됐는데(width 있음) 촬영일이 없으면 taken_at=0(날짜 미상) 으로 _명시_ →
    #   타임라인 '오늘'이 아니라 '날짜 미상'(맨 아래)으로. (mtime fallback 차단.)
    if out["taken_at"] is None and out["width"] is not None:
        out["taken_at"] = 0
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
                if it.get("type") == "video":
                    m = extract_video_meta(Path(it["path"]))
                else:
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


def run_video_pretranscode(hub_index, *, stop_check=None, arrival_check=None) -> int:
    """🔴 HEVC 영상 백그라운드 사전 변환 (2026-06-05) — '어떤 건 바로, 어떤 건 변환대기' 안정화.
    부팅 후 1회: 비-h264 영상을 미리 h264 캐시로 변환 → 모든 영상 _첫 재생부터 즉시_.
    - 한 번에 하나씩(순차), 이미 캐시된 건 skip, 전송 중이면 대기(디스크 경합 방지).
    - on-demand 재생과 _같은 per-file 락_ 으로 중복 변환 방지.
    arrival_check(): True 면 전송 중 → 변환 보류. stop_check(): True 면 종료.
    """
    try:
        from backend.api_share_video import (
            _ffmpeg_paths, _is_h264_compatible, _transcoded_path,
            _transcode_to_h264, _get_video_lock,
        )
    except Exception:
        return 0
    ffmpeg, _ffprobe = _ffmpeg_paths()
    if not ffmpeg:
        return 0
    try:
        rows = hub_index.videos_for_transcode()
    except Exception:
        logger.debug("[video] pretranscode query failed", exc_info=True)
        return 0
    # 변환 필요한 것만 (비-h264 + 캐시 없음)
    todo = []
    for r in rows:
        vcodec = (r.get("vcodec") or "").lower()
        if not vcodec or _is_h264_compatible(vcodec):
            continue
        p = Path(r["path"])
        if not p.is_file():
            continue
        dst = _transcoded_path(p)
        if dst.is_file() and dst.stat().st_size > 0:
            continue
        todo.append((p, dst))
    if not todo:
        return 0
    logger.info("[video] pretranscode start (%d HEVC 영상)", len(todo))
    done = 0
    for p, dst in todo:
        if stop_check and stop_check():
            break
        # 전송 중이면 끝날 때까지 대기 (디스크 읽기/쓰기 경합 방지).
        waited = 0
        while arrival_check and arrival_check() and waited < 600:
            if stop_check and stop_check():
                return done
            time.sleep(2.0); waited += 2
        try:
            lock = _get_video_lock(str(dst))   # on-demand 와 동일 락 → 중복 변환 방지
            with lock:
                if dst.is_file() and dst.stat().st_size > 0:
                    continue
                ok = _transcode_to_h264(ffmpeg, p, dst)
            if ok:
                done += 1
                logger.info("[video] pretranscode ok: %s (%d/%d)", p.name, done, len(todo))
        except Exception:
            logger.debug("[video] pretranscode skip %s", p.name, exc_info=True)
        time.sleep(0.5)   # CPU 숨 돌리기
    if done:
        logger.info("[video] pretranscode done: %d", done)
    return done


def run_preview_pregen(hub_index, data_dir, *, arrival_check=None) -> int:
    """🔴 HEVC 영상의 480p 5초 _미리보기 클립_ 을 백그라운드 순차 사전생성 (2026-06-06).
    → 격자 hover 시 0초 캐시 히트(변환 대기 없음). h264 는 raw 라 불필요(생성 안 함).
    경량(480p ultrafast ~1MB) + 낮은 우선순위 + 사용자 hover 변환 양보 + 전송 중 대기 +
    종료 시 즉시 중단. 이미 캐시된 건 skip → 보통 새 영상만 처리(증분).
    🔴 단일 실행 보장(_PREGEN_RUN_LOCK) — 동시 호출되면 _하나만_ 돌고 나머지는 즉시 skip."""
    if not _PREGEN_RUN_LOCK.acquire(blocking=False):
        logger.debug("[preview] pregen already running — skip")
        return 0
    try:
        return _run_preview_pregen_inner(hub_index, data_dir, arrival_check=arrival_check)
    finally:
        _PREGEN_RUN_LOCK.release()


def _run_preview_pregen_inner(hub_index, data_dir, *, arrival_check=None) -> int:
    try:
        from backend.api_main import (
            pregen_preview_clip, _hub_video_cache_path, pregen_stopped, _HUB_TC,
        )
        from backend.api_share_video import _ffmpeg_paths, _is_h264_compatible
    except Exception:
        return 0
    if pregen_stopped():
        return 0
    ffmpeg, _ = _ffmpeg_paths()
    if not ffmpeg:
        return 0
    cache_dir = Path(data_dir) / "hub_cache" / "videos"
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
    except Exception:
        return 0
    try:
        rows = hub_index.videos_for_transcode()
    except Exception:
        logger.debug("[preview] pregen query failed", exc_info=True)
        return 0
    todo = []
    for r in rows:
        vcodec = (r.get("vcodec") or "").lower()
        if not vcodec or _is_h264_compatible(vcodec):
            continue   # h264 등 = raw 재생, 클립 불필요
        p = Path(r["path"])
        if not p.is_file():
            continue
        dst = _hub_video_cache_path(cache_dir, p, 5)
        if dst.is_file() and dst.stat().st_size > 0:
            continue   # 이미 캐시됨
        todo.append((p, r.get("duration")))
    if not todo:
        return 0
    logger.info("[preview] pregen start (%d HEVC 클립)", len(todo))
    done = 0
    for p, dur in todo:
        if pregen_stopped():
            break
        # 전송 중이면 대기 (디스크/CPU 경합 방지)
        waited = 0.0
        while arrival_check and arrival_check() and waited < 600:
            if pregen_stopped():
                return done
            time.sleep(2.0); waited += 2
        # 사용자 hover 변환 진행 중이면 양보 (인터랙션 우선, 최대 ~15s)
        waited = 0.0
        while _HUB_TC.get("proc") is not None and waited < 15:
            if pregen_stopped():
                return done
            time.sleep(0.5); waited += 0.5
        try:
            if pregen_preview_clip(cache_dir, ffmpeg, p, 5, duration=dur):
                done += 1
                if done % 5 == 0 or done == len(todo):
                    logger.info("[preview] pregen %d/%d", done, len(todo))
        except Exception:
            logger.debug("[preview] pregen skip %s", p.name, exc_info=True)
        time.sleep(0.3)   # CPU 숨
    if done:
        logger.info("[preview] pregen done: %d clips", done)
    return done
