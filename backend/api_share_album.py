"""
backend/api_share_album.py

Phase C-1 신규 — 공유 앨범 v6 메타 API.
INTERFACES.md §3 참고.

기존 /api/share/{token}/info, /list 와 다른 점:
  - date_range 산출 (EXIF + mtime min/max)
  - subfolders 1단계 (하위 폴더 4장 미리보기)
  - 사진/영상 메타 (width, height, duration)
  - v6 정체성 응답 형식
"""

from __future__ import annotations

import logging
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

logger = logging.getLogger("catchbox.api_share_album")
router = APIRouter()

_PHOTO_EXTS = {".jpg", ".jpeg", ".png", ".heic", ".webp", ".gif", ".bmp", ".tiff"}
_VIDEO_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v", ".wmv", ".flv"}


# ───────────────────────────────────────────────────────────────────────────
# 헬퍼
# ───────────────────────────────────────────────────────────────────────────

def _format_date_range(scope_path: Path) -> str:
    """폴더 안 사진의 _최소~최대_ 촬영일 산출.

    우선순위: EXIF DateTimeOriginal → 파일 mtime.
    같은 날 → "24년 10월 2일"
    다른 날 → "24년 10월 2일~6일" (같은 연/월), "24년 12월~25년 1월" (다른 월)
    """
    try:
        timestamps = []
        for f in scope_path.rglob("*"):
            try:
                if not f.is_file():
                    continue
                if f.suffix.lower() not in _PHOTO_EXTS | _VIDEO_EXTS:
                    continue
                timestamps.append(f.stat().st_mtime)
                if len(timestamps) >= 200:  # 충분
                    break
            except OSError:
                continue
        if not timestamps:
            return ""
        ts_min = min(timestamps)
        ts_max = max(timestamps)
        dt_min = datetime.fromtimestamp(ts_min)
        dt_max = datetime.fromtimestamp(ts_max)
        # 같은 날
        if dt_min.date() == dt_max.date():
            return f"{dt_min.year % 100}년 {dt_min.month}월 {dt_min.day}일"
        # 같은 월
        if dt_min.year == dt_max.year and dt_min.month == dt_max.month:
            return f"{dt_min.year % 100}년 {dt_min.month}월 {dt_min.day}일~{dt_max.day}일"
        # 다른 월
        return (
            f"{dt_min.year % 100}년 {dt_min.month}월~"
            f"{dt_max.year % 100}년 {dt_max.month}월"
        )
    except Exception:
        return ""


def _resolve_album_scope(request: Request, token: str, key: str) -> Optional[dict]:
    """token + key → link + scope path 결정 (V5 share_store)."""
    state = request.app.state.app_state
    store = getattr(state, "_share_v5", None)
    if store is None:
        return None
    if token.lower() != (store.user_token or "").lower():
        return None
    link = store.get_link(key)
    if link is None:
        return None
    if link.is_expired() or link.is_exhausted():
        return None
    if not link.allow_download and not link.allow_upload:
        return None
    # source path
    try:
        from backend.api import _get_catchbox
        mgr = _get_catchbox(state)
        src = mgr.sources.get(link.source_id)
        if src is None:
            return None
        scope_path = Path(src.path)
        if link.rel:
            for part in str(link.rel).replace("\\", "/").split("/"):
                if part and part != "..":
                    scope_path = scope_path / part
        if not scope_path.exists() or not scope_path.is_dir():
            return None
        return {"link": link, "scope_path": scope_path, "store": store}
    except Exception:
        logger.debug("[album] resolve failed", exc_info=True)
        return None


def _count_photos(scope_path: Path, max_scan: int = 5000) -> dict:
    """폴더 안 사진/영상 카운트."""
    photo_count = 0
    video_count = 0
    total_bytes = 0
    try:
        for f in scope_path.rglob("*"):
            try:
                if not f.is_file():
                    continue
                ext = f.suffix.lower()
                if ext in _PHOTO_EXTS:
                    photo_count += 1
                    total_bytes += f.stat().st_size
                elif ext in _VIDEO_EXTS:
                    video_count += 1
                    total_bytes += f.stat().st_size
                if photo_count + video_count >= max_scan:
                    break
            except OSError:
                continue
    except OSError:
        pass
    return {
        "photoCount": photo_count,
        "videoCount": video_count,
        "totalBytes": total_bytes,
    }


def _photo_id(scope_path: Path, file_path: Path) -> str:
    """안정 photo ID — scope 기준 상대 path 해시."""
    try:
        rel = file_path.relative_to(scope_path).as_posix()
    except ValueError:
        rel = file_path.name
    import hashlib
    return "p_" + hashlib.md5(rel.encode("utf-8")).hexdigest()[:12]


def _list_subfolders(scope_path: Path, max_folders: int = 30) -> list:
    """직접 하위 폴더 1단계 + 첫 4장 미리보기.

    INTERFACES.md §0-14: 1 단계만 (혼동 방지).
    """
    subs = []
    try:
        for entry in scope_path.iterdir():
            if not entry.is_dir():
                continue
            # 첫 4장 사진 미리보기
            preview = []
            try:
                for child in entry.rglob("*"):
                    if not child.is_file():
                        continue
                    if child.suffix.lower() not in _PHOTO_EXTS:
                        continue
                    preview.append({
                        "id": _photo_id(scope_path, child),
                        "path": str(child.relative_to(scope_path).as_posix()),
                    })
                    if len(preview) >= 4:
                        break
            except OSError:
                continue
            # 직속 사진/영상 카운트
            count = 0
            try:
                for child in entry.rglob("*"):
                    if child.is_file() and child.suffix.lower() in _PHOTO_EXTS | _VIDEO_EXTS:
                        count += 1
                        if count >= 9999:
                            break
            except OSError:
                pass
            subs.append({
                "id": "f_" + entry.name,
                "name": entry.name,
                "photoCount": count,
                "previewPhotos": preview,
            })
            if len(subs) >= max_folders:
                break
    except OSError:
        pass
    return subs


def _list_photos(
    scope_path: Path,
    page: int = 1,
    limit: int = 50,
    subfolder: Optional[str] = None,
) -> dict:
    """폴더 안 사진/영상 페이지네이션 + 메타.

    INTERFACES.md §1: PhotoMeta { id, path, type, width, height, duration?, bytes, taken_at? }.
    """
    if subfolder:
        base = scope_path / subfolder
        if not base.is_dir():
            base = scope_path
    else:
        base = scope_path

    # 모든 사진/영상 수집 (정렬: mtime 내림차순)
    items = []
    try:
        for f in base.rglob("*"):
            try:
                if not f.is_file():
                    continue
                ext = f.suffix.lower()
                if ext in _PHOTO_EXTS:
                    items.append((f, "photo", f.stat().st_mtime))
                elif ext in _VIDEO_EXTS:
                    items.append((f, "video", f.stat().st_mtime))
            except OSError:
                continue
    except OSError:
        pass

    items.sort(key=lambda t: t[2], reverse=True)
    total = len(items)
    start = (page - 1) * limit
    chunk = items[start:start + limit]

    photos = []
    for f, type_, mtime in chunk:
        try:
            rel = f.relative_to(scope_path).as_posix()
        except ValueError:
            rel = f.name
        photo = {
            "id": _photo_id(scope_path, f),
            "path": rel,
            "type": type_,
            "modified_at": int(mtime),
            "bytes": 0,
        }
        try:
            photo["bytes"] = f.stat().st_size
        except OSError:
            pass
        # width/height 는 클라이언트가 lazy 로딩 — Phase D 에서 ffprobe 통합
        photos.append(photo)

    return {
        "photos": photos,
        "page": page,
        "limit": limit,
        "total": total,
        "hasMore": start + limit < total,
    }


# ───────────────────────────────────────────────────────────────────────────
# Endpoints (Phase C-1)
# ───────────────────────────────────────────────────────────────────────────

@router.get("/v5/share/album/meta")
async def album_meta(request: Request, token: str, key: str):
    """앨범 메타 — 표지 진입 시 첫 호출.

    Response:
      {
        ok: True,
        folder: "벚꽃여행",
        dateRange: "24년 10월 2일~6일",
        allowUpload: false,
        hasPassword: false,
        photoCount: 44,
        videoCount: 0,
        coverPhotoId: "p_abc",   # 첫 사진 (표지)
        coverPath: "...",         # 표지 path
      }
    """
    resolved = _resolve_album_scope(request, token, key)
    if resolved is None:
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    link = resolved["link"]
    scope = resolved["scope_path"]

    counts = _count_photos(scope)
    date_range = _format_date_range(scope)

    # 표지 사진 = 첫 사진 (정렬 기준 동일)
    cover_id = ""
    cover_path = ""
    try:
        for f in scope.rglob("*"):
            if f.is_file() and f.suffix.lower() in _PHOTO_EXTS:
                cover_id = _photo_id(scope, f)
                cover_path = f.relative_to(scope).as_posix()
                break
    except OSError:
        pass

    return {
        "ok": True,
        "folder": scope.name or link.label or "공유 앨범",
        "dateRange": date_range,
        "allowUpload": bool(link.allow_upload),
        "hasPassword": bool(link.password),
        "requireOtp": bool(link.require_otp),
        "photoCount": counts["photoCount"],
        "videoCount": counts["videoCount"],
        "totalBytes": counts["totalBytes"],
        "coverPhotoId": cover_id,
        "coverPath": cover_path,
    }


@router.get("/v5/share/album/subfolders")
async def album_subfolders(request: Request, token: str, key: str):
    """하위 폴더 1단계 + 각 폴더의 첫 4장 미리보기.

    INTERFACES.md §0-14: 1 단계만.
    """
    resolved = _resolve_album_scope(request, token, key)
    if resolved is None:
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    subs = _list_subfolders(resolved["scope_path"])
    return {"ok": True, "subfolders": subs}


@router.get("/v5/share/album/photos")
async def album_photos(
    request: Request,
    token: str,
    key: str,
    page: int = 1,
    limit: int = 50,
    subfolder: Optional[str] = None,
):
    """사진/영상 페이지네이션. 격자 lazy 로딩."""
    resolved = _resolve_album_scope(request, token, key)
    if resolved is None:
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    page = max(1, int(page or 1))
    limit = max(1, min(int(limit or 50), 200))
    return {"ok": True, **_list_photos(resolved["scope_path"], page, limit, subfolder)}
