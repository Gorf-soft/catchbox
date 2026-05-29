"""
backend/prewarm/jobs.py — kind 별 작업 실행 dispatcher.

기존 backend 모듈의 함수 (PIL / ffmpeg) 를 재사용.
모든 작업은 idempotent — 이미 캐시 있으면 즉시 done.
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

logger = logging.getLogger("catchbox.prewarm.jobs")


# kind 우선순위 (낮은 숫자 = 먼저 실행)
PRIORITY = {
    "dim":       10,   # PIL.open size — 가장 빠름
    "cover":     10,   # cover photo 결정 (사진 정렬 + 첫 사진 path)
    "og":        10,   # OG sprite 1280x640
    "thumb":     20,   # grid 800px WebP
    "poster":    20,   # video sprite 첫 프레임
    "preview":   30,   # fullscreen 2048px WebP + ICC
    "transcode": 50,   # HEVC → H.264 (가장 무거움)
}


def execute_job(job: dict, source_resolver) -> Optional[str]:
    """job 실행. source_resolver(token) → (scope_path, link) 반환 함수.

    Returns: cache_path 문자열 (성공) / raise Exception (실패)
    """
    kind = job["kind"]
    token = job["token"]
    rel = job["rel"]
    payload = job.get("payload") or {}

    # source path 결정
    scope_info = source_resolver(token)
    if scope_info is None:
        raise RuntimeError(f"share token not found: {token}")
    scope_path, link = scope_info

    abs_path = scope_path / rel
    if rel and not abs_path.is_file():
        # rel="" 인 dim/cover 등은 scope 자체 작업
        if rel:
            raise FileNotFoundError(f"source file not found: {abs_path}")

    if kind == "dim":
        return _job_dim(abs_path)
    elif kind == "thumb":
        target = payload.get("target", 800)
        return _job_thumb(abs_path, target)
    elif kind == "preview":
        target = payload.get("target", 2048)
        return _job_preview(abs_path, target)
    elif kind == "poster":
        return _job_video_poster(abs_path)
    elif kind == "transcode":
        return _job_transcode(abs_path)
    elif kind == "cover":
        return _job_cover(scope_path)
    elif kind == "og":
        key = payload.get("key", "")
        return _job_og_sprite(scope_path, token, key)
    else:
        raise ValueError(f"unknown kind: {kind}")


def _job_dim(abs_path: Path) -> str:
    """사진 width/height 추출 + sidecar 캐시."""
    from backend.api_share_album import _get_dimensions, _dim_cache_path
    suffix = abs_path.suffix.lower()
    is_photo = suffix in {".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".bmp", ".tiff", ".tif"}
    is_video = suffix in {".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v", ".wmv", ".flv"}
    if not (is_photo or is_video):
        return ""
    type_ = "photo" if is_photo else "video"
    dim = _get_dimensions(abs_path, type_)
    return str(_dim_cache_path(abs_path)) if dim else ""


def _job_thumb(abs_path: Path, target: int) -> str:
    """grid 썸네일 (target 기본 800px WebP)."""
    from backend.api_share import _generate_image_thumb
    from backend.api_share_video import _resolve_data_cache_dir, _hash_path
    cache_dir = _resolve_data_cache_dir()
    cache_path = cache_dir / f"{_hash_path(abs_path)}.thumb{target}.webp"
    if cache_path.is_file() and cache_path.stat().st_size > 0:
        return str(cache_path)
    ok = _generate_image_thumb(abs_path, cache_path, target=target)
    if not ok:
        raise RuntimeError(f"thumb gen failed: {abs_path.name}")
    return str(cache_path)


def _job_preview(abs_path: Path, target: int) -> str:
    """fullscreen preview (target 기본 2048px WebP + ICC + UnsharpMask)."""
    from backend.api_share import _generate_image_thumb
    from backend.api_share_video import _resolve_data_cache_dir, _hash_path
    cache_dir = _resolve_data_cache_dir()
    cache_path = cache_dir / f"{_hash_path(abs_path)}.preview{target}.webp"
    if cache_path.is_file() and cache_path.stat().st_size > 0:
        return str(cache_path)
    ok = _generate_image_thumb(abs_path, cache_path, target=target)
    if not ok:
        raise RuntimeError(f"preview gen failed: {abs_path.name}")
    return str(cache_path)


def _job_video_poster(abs_path: Path) -> str:
    """영상 첫 프레임 sprite (격자 representative)."""
    from backend.api_share_video import _build_sprite, _ffmpeg_paths, _sprite_path
    ffmpeg, _ = _ffmpeg_paths()
    if not ffmpeg:
        raise RuntimeError("ffmpeg unavailable")
    dst = _sprite_path(abs_path, 0)  # idx=0 = 대표 프레임
    if dst.is_file() and dst.stat().st_size > 0:
        return str(dst)
    ok = _build_sprite(ffmpeg, abs_path, dst, seek_sec=1.0)
    if not ok:
        raise RuntimeError(f"poster gen failed: {abs_path.name}")
    return str(dst)


def _job_transcode(abs_path: Path) -> str:
    """HEVC → H.264 (lazy, P50 — 첫 클릭 영상만 boost)."""
    from backend.api_share_video import (
        _ffmpeg_paths, _ffprobe_meta, _is_h264_compatible,
        _transcode_to_h264, _transcoded_path,
    )
    ffmpeg, ffprobe = _ffmpeg_paths()
    if not ffmpeg:
        raise RuntimeError("ffmpeg unavailable")
    meta = _ffprobe_meta(ffprobe, abs_path)
    codec = meta.get("codec", "")
    if _is_h264_compatible(codec):
        return ""  # 호환 — 변환 불필요
    dst = _transcoded_path(abs_path)
    if dst.is_file() and dst.stat().st_size > 0:
        return str(dst)
    ok = _transcode_to_h264(ffmpeg, abs_path, dst)
    if not ok:
        raise RuntimeError(f"transcode failed: {abs_path.name}")
    return str(dst)


def _job_cover(scope_path: Path) -> str:
    """폴더 첫 사진 결정 — 가벼운 작업 (path 만 결정, 캐시 X)."""
    # api_share_album 의 _scan 흐름 활용
    photo_exts = {".jpg", ".jpeg", ".png", ".heic", ".webp"}
    try:
        for f in scope_path.rglob("*"):
            if f.is_file() and f.suffix.lower() in photo_exts:
                return str(f)
    except OSError:
        pass
    return ""


def _job_og_sprite(scope_path: Path, token: str, key: str) -> str:
    """Phase E OG sprite 1280×640. KV 에 PUT 까지."""
    from backend.api_share_v5 import _scan_scope_for_og, _og_meta_fire_and_forget
    meta = _scan_scope_for_og(scope_path)
    # KV PUT (앱 lifecycle 의존하므로 best-effort)
    # 실제 KV push 는 share create 시점에 이미 한 번 호출됨.
    # 여기서는 sprite 만 생성 (이미 _scan_scope_for_og 안에서 _build_og_sprite 호출됨).
    return "ok" if meta else ""
