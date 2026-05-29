"""
backend/api_share_video.py — Phase D.

공유 앨범 v6 영상 — HEVC → H.264 lazy 변환 + 다중 프레임 sprite.
INTERFACES.md §0-11, §1, §9.

엔드포인트:
  GET /api/share/{token}/video?k=&rel=         — HEVC 자동 변환 스트리밍
  GET /api/share/{token}/video-sprite?k=&rel=  — 다중 프레임 sprite (다이얼/격자 오버레이)
  GET /api/share/{token}/video-probe?k=&rel=   — ffprobe 메타 (코덱/길이/해상도)

흐름:
  1. 클라이언트가 video URL 요청
  2. ffprobe 로 코덱 검사 (h264 → 캐시/원본 그대로 stream)
  3. HEVC 등 비호환 → 변환 캐시 확인
     · 캐시 있음 → stream
     · 없음 → lazy 변환 (단일 lock) → stream
  4. 변환 캐시 = 원본 옆 .cb_cache/<hash>.h264.mp4

영상 길이별 sprite 장수 (사용자 결정):
  0~30s   → 1장
  30s~3분 → 2장
  3분+    → 4장

각 sprite 는 640px 가로 WebP Q85 (다이얼 옆 미니 = 100×60 px 까지 축소).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import subprocess
import threading
import time
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse, FileResponse

logger = logging.getLogger("catchbox.api_share_video")
router = APIRouter()


# 영상 처리 lock — 같은 파일 동시 변환 방지
_VIDEO_LOCKS: dict[str, threading.Lock] = {}
_VIDEO_LOCKS_LOCK = threading.Lock()

# Phase G-3 (2026-05-29): 변환 진행 상태 (cache_key → bool)
#   /video-probe 가 enqueue 하면 백그라운드 ThreadPool 이 변환 시작.
#   /video 가 다시 호출되면 캐시 hit / 변환 중 / 완료 분기.
_VIDEO_TRANSCODING: set[str] = set()
_VIDEO_TRANSCODING_LOCK = threading.Lock()
# 백그라운드 큐 worker
from concurrent.futures import ThreadPoolExecutor as _TPE
_VIDEO_QUEUE = _TPE(max_workers=2, thread_name_prefix="cb-video-bg")


def _get_video_lock(cache_key: str) -> threading.Lock:
    with _VIDEO_LOCKS_LOCK:
        if cache_key not in _VIDEO_LOCKS:
            _VIDEO_LOCKS[cache_key] = threading.Lock()
        return _VIDEO_LOCKS[cache_key]


def _is_transcoding(cache_key: str) -> bool:
    with _VIDEO_TRANSCODING_LOCK:
        return cache_key in _VIDEO_TRANSCODING


def _enqueue_transcode(ffmpeg: str, src: Path, dst: Path) -> bool:
    """백그라운드 변환 큐에 enqueue. 이미 변환 중 / 캐시 있으면 skip.

    Returns True if newly enqueued, False if already running/cached.
    """
    if dst.is_file() and dst.stat().st_size > 0:
        return False
    cache_key = str(dst)
    with _VIDEO_TRANSCODING_LOCK:
        if cache_key in _VIDEO_TRANSCODING:
            return False
        _VIDEO_TRANSCODING.add(cache_key)

    def _bg_run():
        try:
            lock = _get_video_lock(cache_key)
            with lock:
                if not (dst.is_file() and dst.stat().st_size > 0):
                    _transcode_to_h264(ffmpeg, src, dst)
        except Exception as e:
            logger.warning("[video] bg transcode failed: %s", e)
        finally:
            with _VIDEO_TRANSCODING_LOCK:
                _VIDEO_TRANSCODING.discard(cache_key)
            # Phase G-5: video lock dict 누수 방지
            with _VIDEO_LOCKS_LOCK:
                _VIDEO_LOCKS.pop(cache_key, None)

    try:
        _VIDEO_QUEUE.submit(_bg_run)
        return True
    except Exception as e:
        with _VIDEO_TRANSCODING_LOCK:
            _VIDEO_TRANSCODING.discard(cache_key)
        logger.warning("[video] queue submit failed: %s", e)
        return False


def _creation_flags() -> int:
    """Windows: CREATE_NO_WINDOW — 자식 콘솔 깜빡임 방지."""
    try:
        import os
        if os.name == "nt":
            return 0x08000000
    except Exception:
        pass
    return 0


def _ffmpeg_paths():
    """번들 ffmpeg/ffprobe 경로 — backend.catchbox 의 헬퍼 재사용."""
    try:
        from backend.catchbox import _find_bundled_binary
        return _find_bundled_binary("ffmpeg"), _find_bundled_binary("ffprobe")
    except Exception:
        return None, None


def _ffprobe_meta(ffprobe: Optional[str], src: Path) -> dict:
    """ffprobe -show_format → dict. ffprobe 없으면 ffmpeg -i stderr parse 로 fallback.

    2026-05-29: gyan.dev essentials 빌드에서 사용자가 ffmpeg.exe 만 번들하고
    ffprobe.exe 미포함인 경우가 있음 (사용자 환경 확인). 이때 ffmpeg.exe 가
    -i 옵션만 받으면 stderr 에 "Duration: 00:01:23.45" / "Stream #0:0(...): Video:
    hevc (...) 1920x1080" 형식으로 메타 출력. 이걸 regex parse 해서 duration /
    codec / 해상도 추출.
    """
    # 1) ffprobe 정상 경로
    if ffprobe:
        try:
            result = subprocess.run(
                [ffprobe, "-v", "error", "-print_format", "json",
                 "-show_format", "-show_streams", str(src)],
                capture_output=True, text=True, encoding="utf-8", errors="ignore",
                timeout=10, creationflags=_creation_flags(),
            )
            if result.returncode == 0:
                data = json.loads(result.stdout or "{}")
                codec, width, height, duration = "", 0, 0, 0.0
                for s in (data.get("streams") or []):
                    if s.get("codec_type") == "video":
                        codec = (s.get("codec_name") or "").lower()
                        width = int(s.get("width") or 0)
                        height = int(s.get("height") or 0)
                        break
                fmt = data.get("format") or {}
                try: duration = float(fmt.get("duration") or 0)
                except (TypeError, ValueError): duration = 0.0
                if codec or duration > 0:
                    return {"codec": codec, "width": width, "height": height, "duration": duration}
        except (FileNotFoundError, subprocess.TimeoutExpired):
            pass
        except Exception as e:
            logger.debug("[video] ffprobe path failed, will try ffmpeg fallback: %s", e)

    # 2) ffmpeg fallback — stderr parse
    ffmpeg, _ = _ffmpeg_paths()
    if not ffmpeg:
        return {}
    try:
        result = subprocess.run(
            [ffmpeg, "-hide_banner", "-i", str(src)],
            capture_output=True, text=True, encoding="utf-8", errors="ignore",
            timeout=10, creationflags=_creation_flags(),
        )
        # ffmpeg -i 만 받으면 _output 없음_ 으로 exit 1 + stderr 에 메타 출력 — 정상
        stderr = result.stderr or ""
        # Duration: 00:01:23.45,
        duration = 0.0
        m_dur = re.search(r"Duration:\s*(\d+):(\d+):(\d+\.\d+)", stderr)
        if m_dur:
            h = int(m_dur.group(1)); m = int(m_dur.group(2)); s = float(m_dur.group(3))
            duration = h * 3600 + m * 60 + s
        # Stream #0:0[0x1](und): Video: hevc (Main) (hvc1 / 0x31637668), yuv420p(tv), 1920x1080 ...
        codec, width, height = "", 0, 0
        m_v = re.search(r"Stream #\d+:\d+.*?:\s*Video:\s*(\w+).*?(\d{2,5})x(\d{2,5})", stderr)
        if m_v:
            codec = m_v.group(1).lower()
            width = int(m_v.group(2))
            height = int(m_v.group(3))
        if codec or duration > 0:
            return {"codec": codec, "width": width, "height": height, "duration": duration}
        return {}
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return {}
    except Exception as e:
        logger.warning("[video] ffmpeg meta parse failed: %s", e)
        return {}


def _is_h264_compatible(codec: str) -> bool:
    """브라우저가 native 재생 가능한 코덱 화이트리스트."""
    return codec in ("h264", "avc1", "vp8", "vp9")


# Fix 2026-05-29: 캐시 위치를 _원본 옆_ → _data 디렉토리_ 로 이동.
#   사용자 보고: 공유 폴더에 .cb_cache 폴더 노출돼서 격자/표지에 보임.
#   새 위치: data_dir / share_cache / <hash>.<ext>  (충돌 없음 — sha256[:16])
_DATA_CACHE_DIR: Optional[Path] = None

def _resolve_data_cache_dir() -> Path:
    """data_dir / share_cache 보장 + 캐시. 모듈 lifetime 동안 1회 set."""
    global _DATA_CACHE_DIR
    if _DATA_CACHE_DIR is not None:
        return _DATA_CACHE_DIR
    # data_dir 가 app_state 에 있을 때 가져옴 (없으면 cwd/data 폴백)
    base = None
    try:
        # 모듈 전역에서 app_state 직접 접근 불가 → backend.catchbox 에서 export
        from backend.catchbox import _CATCHBOX_THUMB_DIR_LATEST as _thumb_dir
        if _thumb_dir is not None:
            base = Path(_thumb_dir).parent
    except Exception:
        pass
    if base is None:
        base = Path("data")
    d = base / "share_cache"
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    _DATA_CACHE_DIR = d
    return d


def _cache_dir_for(src: Path) -> Path:
    """캐시 dir 반환. 2026-05-29 fix: 옛 src.parent / .cb_cache 폐기.
    영상/sprite 캐시 모두 data_dir / share_cache 로 통일.
    """
    return _resolve_data_cache_dir()


def _hash_path(src: Path) -> str:
    """파일 path + size + mtime → 안정 해시."""
    try:
        st = src.stat()
        sig = f"{src.as_posix()}|{st.st_size}|{int(st.st_mtime)}"
    except OSError:
        sig = src.as_posix()
    return hashlib.sha256(sig.encode("utf-8")).hexdigest()[:16]


def _transcoded_path(src: Path) -> Path:
    cache = _cache_dir_for(src)
    cache.mkdir(parents=True, exist_ok=True)
    return cache / f"{_hash_path(src)}.h264.mp4"


def _sprite_path(src: Path, idx: int) -> Path:
    cache = _cache_dir_for(src)
    cache.mkdir(parents=True, exist_ok=True)
    return cache / f"{_hash_path(src)}.sprite{idx}.webp"


def _transcode_to_h264(ffmpeg: str, src: Path, dst: Path) -> bool:
    """HEVC → H.264 (preset veryfast, crf 23). 1080p 1분 분량 ~30s 처리.

    Phase G-3 (2026-05-29): 브라우저 호환성 옵션 강화 (ChatGPT/Codex 권장):
      -map 0:v:0 -map 0:a:0?    : 첫 video + 첫 audio (있으면)
      -pix_fmt yuv420p           : 모든 브라우저 호환
      -profile:v high -level 4.1 : HD/4K 안전 프로파일
      -tag:v avc1                : 컨테이너 안 codec tag 명시
      -sn -dn                    : subtitle / data stream 제거 (재생 방해 방지)
      -movflags +faststart       : moov atom 앞으로 (브라우저 즉시 재생 가능)
    """
    if dst.is_file() and dst.stat().st_size > 0:
        return True
    tmp = dst.with_suffix(dst.suffix + ".tmp")
    cmd = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(src),
        "-map", "0:v:0", "-map", "0:a:0?",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",
        "-pix_fmt", "yuv420p",
        "-profile:v", "high", "-level", "4.1",
        "-tag:v", "avc1",
        "-c:a", "aac", "-b:a", "128k",
        "-sn", "-dn",
        "-movflags", "+faststart",
        str(tmp),
    ]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="ignore",
            timeout=600, creationflags=_creation_flags(),
        )
        if proc.returncode != 0:
            logger.warning("[video] transcode rc=%d err=%s", proc.returncode, (proc.stderr or "")[:200])
            try: tmp.unlink(missing_ok=True)
            except Exception: pass
            return False
        tmp.replace(dst)
        return True
    except subprocess.TimeoutExpired:
        logger.warning("[video] transcode timeout: %s", src)
        try: tmp.unlink(missing_ok=True)
        except Exception: pass
        return False
    except Exception as e:
        logger.warning("[video] transcode failed: %s", e)
        return False


def _build_sprite(ffmpeg: str, src: Path, dst: Path, seek_sec: float) -> bool:
    """단일 프레임 sprite (WebP Q85, 640px 가로).

    Fix 2026-05-29 (ChatGPT Codex 발견 — video-sprite 500 의 진짜 원인):
      1. tmp 파일명: xxx.webp.tmp → xxx.{uuid}.tmp.webp
         ffmpeg 는 출력 확장자로 포맷 추론. .tmp 로 끝나면 tmp 포맷 인식 실패.
      2. scale=640:-1 → scale=640:-2 (높이 짝수 강제)
         libwebp / H.264 등은 홀수 높이 거부. -1 은 자유 비례, -2 는 짝수 강제.
      3. -f webp 명시 (확장자 의존 없이 명시적 포맷 지정)
      4. 실패 시 stderr 로그 남김 (옛 코드는 진단 정보 폐기)
      5. -map 0:v:0 -an -sn -dn (첫 video 만, audio/subtitle/data 제거)
    """
    if dst.is_file() and dst.stat().st_size > 0:
        return True
    # Fix #1: tmp 이름이 _.webp_ 로 끝나야 ffmpeg 가 포맷 인식
    import uuid as _uuid
    tmp = dst.with_name(dst.name + f".{_uuid.uuid4().hex[:8]}.tmp.webp")
    cmd = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-ss", f"{max(0.1, seek_sec):.2f}",
        "-i", str(src),
        "-map", "0:v:0",                              # 첫 video stream
        "-an", "-sn", "-dn",                          # audio/sub/data 제거
        "-frames:v", "1",
        "-vf", "scale=640:-2:flags=lanczos",          # Fix #2: 짝수 높이 + lanczos
        "-c:v", "libwebp", "-quality", "85",
        "-f", "webp",                                 # Fix #3: 포맷 명시
        str(tmp),
    ]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="ignore",
            timeout=15, creationflags=_creation_flags(),
        )
        if proc.returncode != 0:
            # Fix #4: 실패 시 stderr 로그 (진단 가능)
            logger.warning(
                "[video-sprite] rc=%s src=%s seek=%.2f err=%s",
                proc.returncode, src.name, seek_sec, (proc.stderr or "")[:400],
            )
            try: tmp.unlink(missing_ok=True)
            except Exception: pass
            return False
        if tmp.is_file() and tmp.stat().st_size > 500:
            tmp.replace(dst)
            return True
        # 너무 작은 출력 — 손상
        try: tmp.unlink(missing_ok=True)
        except Exception: pass
        return False
    except subprocess.TimeoutExpired:
        logger.warning("[video-sprite] timeout src=%s seek=%.2f", src.name, seek_sec)
        try: tmp.unlink(missing_ok=True)
        except Exception: pass
        return False
    except Exception as e:
        logger.warning("[video-sprite] exception src=%s err=%s", src.name, e)
        try: tmp.unlink(missing_ok=True)
        except Exception: pass
        return False


def _sprite_count_for_duration(duration: float) -> int:
    """INTERFACES.md §9: 0~30s=1, 30s~3분=2, 3분+=4."""
    if duration <= 30:
        return 1
    if duration <= 180:
        return 2
    return 4


def _preview_anim_path(src: Path) -> Path:
    """유튜브식 hover 미리보기 — animated WebP 경로."""
    cache = _cache_dir_for(src)
    cache.mkdir(parents=True, exist_ok=True)
    return cache / f"{_hash_path(src)}.preview-anim.webp"


def _build_preview_anim(ffmpeg: str, src: Path, dst: Path, duration: float = 0.0) -> bool:
    """유튜브식 휘리릭 미리보기 — animated WebP (5 frame loop).

    2026-05-30 (사용자 요청): "유튜브처럼 마우스 fetch 하면 휘리릭 미리보기".

    전략 — duration 알면 전체 영상 균일 5 frame, 모르면 첫 5초 1fps:
      duration > 0  → fps = 5 / duration → 영상 전체 흐름 5 frame
      duration == 0 → 첫 5초 1 fps × 5 frame

    출력: WebP 320px wide animated, loop=0 (무한 반복), q=60 (~30-50KB)
    각 frame 0.5초 노출 → 2.5초 1회 loop.
    """
    if dst.is_file() and dst.stat().st_size > 0:
        return True
    import uuid as _uuid
    tmp = dst.with_name(dst.name + f".{_uuid.uuid4().hex[:8]}.tmp.webp")

    # frame 시간 간격 결정
    if duration > 0.1:
        # 영상 균일 분포 5 frame
        fps = 5.0 / max(duration, 1.0)
        vf = f"fps={fps:.4f},scale=320:-2:flags=lanczos"
        time_args = []
    else:
        # 첫 5초 1 fps 5 frame
        vf = "fps=1,scale=320:-2:flags=lanczos"
        time_args = ["-t", "5"]

    cmd = [
        ffmpeg, "-y", "-hide_banner", "-loglevel", "error",
        "-i", str(src),
        *time_args,
        "-map", "0:v:0",
        "-an", "-sn", "-dn",
        "-vf", vf,
        "-vframes", "5",                # 최대 5 frame
        "-c:v", "libwebp",
        "-lossless", "0",
        "-compression_level", "6",
        "-q:v", "60",
        "-loop", "0",                   # 무한 반복
        "-preset", "picture",
        "-f", "webp",
        str(tmp),
    ]
    try:
        proc = subprocess.run(
            cmd, capture_output=True, text=True, encoding="utf-8", errors="ignore",
            timeout=20, creationflags=_creation_flags(),
        )
        if proc.returncode != 0:
            logger.warning(
                "[video-preview-anim] rc=%s src=%s dur=%.1f err=%s",
                proc.returncode, src.name, duration, (proc.stderr or "")[:400],
            )
            try: tmp.unlink(missing_ok=True)
            except Exception: pass
            return False
        if tmp.is_file() and tmp.stat().st_size > 1000:
            tmp.replace(dst)
            return True
        try: tmp.unlink(missing_ok=True)
        except Exception: pass
        return False
    except subprocess.TimeoutExpired:
        logger.warning("[video-preview-anim] timeout src=%s", src.name)
        try: tmp.unlink(missing_ok=True)
        except Exception: pass
        return False
    except Exception as e:
        logger.warning("[video-preview-anim] exception src=%s err=%s", src.name, e)
        try: tmp.unlink(missing_ok=True)
        except Exception: pass
        return False


def _resolve_share_path(request: Request, token: str, rel: str):
    """token + ?k= → (link, source_path, abs_path) 안전 검증."""
    from backend.api_share import _resolve_share
    from backend.api import _cbx_decode_rel
    from backend.catchbox import safe_resolve as _safe

    result = _resolve_share(request, token)
    if not result:
        return None
    share, src = result

    source_root = Path(src.path)
    share_root = _safe(source_root, share.rel)

    dec_rel = _cbx_decode_rel(rel)
    try:
        abs_path = _safe(source_root, dec_rel)
        abs_path.resolve().relative_to(share_root.resolve())
    except ValueError:
        return None
    if not abs_path.is_file():
        return None
    return share, src, abs_path


# ── Endpoints ───────────────────────────────────────────────

@router.get("/share/{token}/video-probe")
async def video_probe(token: str, request: Request, rel: str = ""):
    """ffprobe 메타 — 클라이언트가 codec/duration/해상도 파악."""
    resolved = _resolve_share_path(request, token, rel)
    if not resolved:
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    _, _, src = resolved
    ffmpeg, ffprobe = _ffmpeg_paths()
    if not ffmpeg and not ffprobe:
        return JSONResponse({"ok": False, "error": "ffmpeg_unavailable"}, status_code=503)
    # ffprobe 가 없으면 _ffprobe_meta 가 ffmpeg -i fallback (2026-05-29)
    meta = await asyncio.to_thread(_ffprobe_meta, ffprobe, src)
    if not meta:
        return JSONResponse({"ok": False, "error": "probe_failed"}, status_code=500)
    codec = meta.get("codec", "")
    compatible = _is_h264_compatible(codec)

    # Phase G-3: 비호환 codec 면 백그라운드 변환 미리 시작 (사용자 재생 클릭 _전_)
    if not compatible and ffmpeg:
        dst = _transcoded_path(src)
        if not (dst.is_file() and dst.stat().st_size > 0):
            _enqueue_transcode(ffmpeg, src, dst)

    return {
        "ok": True,
        "codec": codec,
        "width": meta.get("width", 0),
        "height": meta.get("height", 0),
        "duration": meta.get("duration", 0.0),
        "compatible": compatible,
    }


@router.get("/share/{token}/video")
async def video_stream(token: str, request: Request, rel: str = ""):
    """HEVC 자동 변환 후 H.264 스트리밍.

    h264 / vp8 / vp9 = 패스스루 (원본 그대로)
    hevc / 그 외 = 변환 캐시 → 캐시 stream
    캐시 생성 중엔 단일 lock — 두 번째 요청자는 캐시 대기.
    """
    resolved = _resolve_share_path(request, token, rel)
    if not resolved:
        return Response(content="not_found", status_code=404)
    share, _, src = resolved

    if not bool(getattr(share, "allow_download", True)):
        return Response(content="download disabled", status_code=403)

    ffmpeg, ffprobe = _ffmpeg_paths()
    if not ffmpeg:
        # ffmpeg _자체_ 없으면 원본 stream 시도 (브라우저가 알아서 분기)
        from backend.api_share import share_stream_api
        return await share_stream_api(token, request, rel)
    # ffprobe 없어도 _ffprobe_meta 가 ffmpeg -i fallback 으로 codec 추출 (2026-05-29)

    meta = await asyncio.to_thread(_ffprobe_meta, ffprobe, src)
    codec = meta.get("codec", "")
    if _is_h264_compatible(codec):
        # 패스스루 — share_stream_api 재사용
        from backend.api_share import share_stream_api
        return await share_stream_api(token, request, rel)

    # 비호환 → 변환 캐시
    dst = _transcoded_path(src)
    cache_key = str(dst)

    # Phase G-3 (2026-05-29): 캐시 있으면 즉시, 변환 중이면 202, 없으면 큐 추가 + 202
    if dst.is_file() and dst.stat().st_size > 0:
        return FileResponse(
            str(dst),
            media_type="video/mp4",
            headers={
                "Accept-Ranges": "bytes",
                "Cache-Control": "private, max-age=3600",
            },
        )

    if _is_transcoding(cache_key):
        return JSONResponse(
            {"ok": False, "status": "transcoding",
             "message": "영상을 브라우저용으로 변환 중이에요. 잠시 후 다시 재생해주세요."},
            status_code=202,
        )

    # 큐에 enqueue + 즉시 202 반환
    _enqueue_transcode(ffmpeg, src, dst)
    return JSONResponse(
        {"ok": False, "status": "queued",
         "message": "영상을 브라우저용으로 변환 시작합니다. 잠시 후 다시 재생해주세요."},
        status_code=202,
    )


@router.get("/share/{token}/video-sprite")
async def video_sprite(token: str, request: Request, rel: str = "", idx: int = 0):
    """다중 프레임 sprite — idx (0-base) 번째 프레임.

    Query:
      rel  — 영상 path
      idx  — 0..N (N = sprite_count - 1)
    """
    resolved = _resolve_share_path(request, token, rel)
    if not resolved:
        return Response(content="not_found", status_code=404)
    _, _, src = resolved

    ffmpeg, ffprobe = _ffmpeg_paths()
    if not ffmpeg:
        return Response(content="ffmpeg_unavailable", status_code=503)
    # ffprobe 없어도 _ffprobe_meta 가 ffmpeg fallback (2026-05-29)

    meta = await asyncio.to_thread(_ffprobe_meta, ffprobe, src)
    duration = meta.get("duration", 0.0) or 0.0
    count = _sprite_count_for_duration(duration)
    idx = max(0, min(count - 1, int(idx or 0)))
    # 각 sprite seek 시점 — 균등 분할 + 양쪽 패딩 1초
    if count == 1:
        seek = max(0.0, min(duration - 0.1, 1.0))
    else:
        step = max(0.5, (duration - 2.0) / (count - 1)) if duration > 2.0 else 0.5
        seek = max(0.5, 1.0 + idx * step)

    dst = _sprite_path(src, idx)
    cache_key = str(dst)
    lock = _get_video_lock(cache_key)

    def _do_build():
        with lock:
            if not (dst.is_file() and dst.stat().st_size > 0):
                _build_sprite(ffmpeg, src, dst, seek)
        return dst.is_file() and dst.stat().st_size > 0

    ok = await asyncio.to_thread(_do_build)
    if not ok:
        # Fix #5 (ChatGPT): 500 금지. sprite 는 본질 기능 X — 실패해도 앨범 열림.
        #   204 No Content → 프론트 img.onerror 가 영상 카드 fallback 표시.
        return Response(status_code=204)

    return FileResponse(
        str(dst),
        media_type="image/webp",
        headers={"Cache-Control": "private, max-age=86400"},
    )


@router.get("/share/{token}/video-preview-anim")
async def video_preview_anim(token: str, request: Request, rel: str = ""):
    """유튜브식 hover 휘리릭 미리보기 — animated WebP (5 frame loop).

    2026-05-30 (사용자 요청): 그리드 영상 cell 에 마우스 hover 시 휘리릭 미리보기.
    on-demand 캐시 — 첫 요청 1-2초 ffmpeg, 두 번째부터 즉시 hit.
    """
    resolved = _resolve_share_path(request, token, rel)
    if not resolved:
        return Response(content="not_found", status_code=404)
    share, _, src = resolved

    if not bool(getattr(share, "allow_download", True)):
        return Response(content="download disabled", status_code=403)

    ffmpeg, ffprobe = _ffmpeg_paths()
    if not ffmpeg:
        return Response(content="ffmpeg_unavailable", status_code=503)

    # ffprobe 로 duration 추출 (정확한 균일 분포 위해)
    meta = await asyncio.to_thread(_ffprobe_meta, ffprobe, src)
    duration = meta.get("duration", 0.0) or 0.0

    dst = _preview_anim_path(src)
    cache_key = str(dst) + ".anim"
    lock = _get_video_lock(cache_key)

    def _do_build():
        with lock:
            if not (dst.is_file() and dst.stat().st_size > 0):
                _build_preview_anim(ffmpeg, src, dst, duration)
        return dst.is_file() and dst.stat().st_size > 0

    ok = await asyncio.to_thread(_do_build)
    if not ok:
        return Response(status_code=204)

    return FileResponse(
        str(dst),
        media_type="image/webp",
        headers={"Cache-Control": "private, max-age=86400"},
    )
