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

def _exif_taken_at(path: Path) -> Optional[float]:
    """EXIF DateTimeOriginal → unix timestamp. 실패 시 None.
    사진 촬영 시각 (mtime 아님). 2026-05-29 fix.
    """
    if path.suffix.lower() not in {".jpg", ".jpeg", ".heic", ".heif", ".tiff", ".tif"}:
        return None
    try:
        from PIL import Image, ExifTags
        from datetime import datetime
        with Image.open(path) as img:
            exif = img._getexif() or {}
            for tag_id, tag_name in ExifTags.TAGS.items():
                if tag_name == "DateTimeOriginal":
                    v = exif.get(tag_id)
                    if v:
                        try:
                            return datetime.strptime(v, "%Y:%m:%d %H:%M:%S").timestamp()
                        except ValueError:
                            pass
                    break
    except Exception:
        pass
    return None


def _format_date_range(scope_path: Path) -> str:
    """폴더 안 사진의 _최소~최대_ 촬영일 산출.

    우선순위 (2026-05-29 fix): EXIF DateTimeOriginal → 파일 mtime.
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
                ts = _exif_taken_at(f)
                if ts is None:
                    ts = f.stat().st_mtime
                timestamps.append(ts)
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
    """token + key → link + scope path 결정 (V5 share_store).

    Phase G-1 P0-2 (2026-05-29): password + require_otp cookie 검증 추가.
    옛 버전은 검증 누락 → /api/v5/share/album/* 직접 호출 시 비밀번호 우회 가능했음.
    api_share.py 의 _resolve_share 와 동일 게이트 패턴.
    """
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
    # Phase G-1 P0-2: 비밀번호 게이팅 — cookie 검증
    if link.password:
        cookie_val = (request.cookies.get(f"cm_v5_pwd_{key}") or "").strip()
        if cookie_val != link.password:
            return None
    # Phase G-1 P0-2: 노크 (OTP) 게이팅 — cookie 검증
    if getattr(link, "require_otp", False):
        knock_cookie = (request.cookies.get(f"cm_v5_knock_{key}") or "").strip()
        if knock_cookie != "ok":
            return None
    # source path
    try:
        from backend.api import _get_catchbox
        from backend.catchbox import safe_resolve as _safe
        mgr = _get_catchbox(state)
        src = mgr.sources.get(link.source_id)
        if src is None:
            return None
        # Phase G-1 P0-1: link.rel 도 safe_resolve 로 통일 (옛 ".." 만 거르는 방식 → 안전한 path 처리)
        source_root = Path(src.path)
        scope_path = _safe(source_root, link.rel) if link.rel else source_root
        # scope 가 source_root 밖이면 거부
        try:
            scope_path.resolve().relative_to(source_root.resolve())
        except ValueError:
            return None
        if not scope_path.exists() or not scope_path.is_dir():
            return None
        return {"link": link, "scope_path": scope_path, "store": store,
                "source_root": source_root}
    except Exception:
        logger.debug("[album] resolve failed", exc_info=True)
        return None


def _resolve_subfolder_scope(scope_path: Path, subfolder: Optional[str]) -> Optional[Path]:
    """Phase G-1 P0-1 (2026-05-29): subfolder path traversal 차단.

    허용:
      - subfolder None 또는 빈 문자열 → scope_path 자체
      - subfolder = "여행사진" 같은 단일 _직속 폴더명_ → scope_path / "여행사진"

    거부 (None 반환):
      - subfolder = ".." 또는 "."
      - subfolder = "a/b/c" (계층 path)
      - subfolder 가 \\ 또는 / 포함
      - resolve() 결과가 scope_path 밖
    """
    if not subfolder:
        return scope_path
    raw = str(subfolder).strip().replace("\\", "/")
    if not raw:
        return scope_path
    # 단일 폴더명만 허용 — 계층 path / 이스케이프 제거
    if "/" in raw or raw in (".", ".."):
        return None
    try:
        candidate = (scope_path / raw).resolve()
        # scope_path 직속이어야 함 (parent == scope_path.resolve())
        if candidate.parent != scope_path.resolve():
            return None
        if not candidate.is_dir():
            return None
        return candidate
    except (OSError, ValueError):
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
            # Fix 2026-05-29: dot-prefix 폴더 숨김 (.cb_cache 옛 잔재 + 사용자 .git 등)
            if entry.name.startswith("."):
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


# ── photo / video dimensions 캐시 (justified-layout 용) ─────────────────
# 사이드카 파일: <원본 옆>/.cb_cache/<hash>.dim.json
# Format: {"w": 4032, "h": 3024, "d": 12.5}  (duration 은 영상만)
#
# PIL.Image.open()(path).size 는 lazy 로 작아서 빠름 (~3~10ms)
# ffmpeg -i parse 는 ~150ms — 영상은 첫 fetch 에 살짝 느린데 캐시되면 0
# 두 번째 페이지네이션 부터는 캐시 hit → 0ms.

_DIM_CACHE_MEMORY: dict = {}   # path str → {w, h, d}  (현재 프로세스 메모리)

# Phase G-5 P1-2 (2026-05-29): per-request ThreadPoolExecutor → 모듈 레벨.
#   옛 코드: 요청마다 ThreadPoolExecutor(8) 생성 → 동접 3명 = 24 worker, CPU bound.
#   새 코드: 모듈 레벨 4 worker 고정 — 4코어 가정용 PC 에서도 안정.
from concurrent.futures import ThreadPoolExecutor as _TPE
_ALBUM_DIM_EXECUTOR = _TPE(max_workers=4, thread_name_prefix="cb-album-dim")


def _dim_cache_path(src: Path) -> Path:
    """Fix 2026-05-29: data_dir/share_cache 로 통일 (옛 src.parent/.cb_cache 폐기).
    공유 폴더 안 .cb_cache 폴더 노출 버그 fix.
    """
    try:
        from backend.api_share_video import _resolve_data_cache_dir
        cache_dir = _resolve_data_cache_dir()
    except Exception:
        cache_dir = src.parent / ".cb_cache"
        try: cache_dir.mkdir(parents=True, exist_ok=True)
        except OSError: pass
    import hashlib
    try:
        st = src.stat()
        sig = f"{src.as_posix()}|{st.st_size}|{int(st.st_mtime)}"
    except OSError:
        sig = src.as_posix()
    h = hashlib.sha256(sig.encode("utf-8")).hexdigest()[:16]
    return cache_dir / f"{h}.dim.json"


def _get_dimensions(src: Path, type_: str) -> dict:
    """사진/영상의 width / height (+ duration) 반환. 캐시 우선.

    실패 시 빈 dict — 클라이언트가 fallback ratio (4:3) 사용 가능.
    """
    import json
    key = src.as_posix()
    if key in _DIM_CACHE_MEMORY:
        return _DIM_CACHE_MEMORY[key]
    # 디스크 sidecar
    cache_f = _dim_cache_path(src)
    if cache_f.is_file():
        try:
            data = json.loads(cache_f.read_text(encoding="utf-8"))
            _DIM_CACHE_MEMORY[key] = data
            return data
        except (json.JSONDecodeError, OSError):
            pass

    out = {}
    try:
        if type_ == "photo":
            try:
                from PIL import Image, ImageOps
                with Image.open(src) as img:
                    # EXIF rotation 적용 (폰 사진 세로 정확화)
                    try:
                        img = ImageOps.exif_transpose(img)
                    except Exception:
                        pass
                    w, h = img.size
                    out = {"w": int(w), "h": int(h)}
            except Exception:
                pass
        else:  # video
            try:
                from backend.api_share_video import _ffmpeg_paths, _ffprobe_meta
                _, ffprobe = _ffmpeg_paths()
                meta = _ffprobe_meta(ffprobe, src)
                if meta:
                    out = {"w": meta.get("width", 0), "h": meta.get("height", 0),
                           "d": meta.get("duration", 0.0)}
            except Exception:
                pass
    except Exception as e:
        logger.debug("[album] dim probe failed for %s: %s", src, e)

    if out:
        _DIM_CACHE_MEMORY[key] = out
        try:
            cache_f.write_text(json.dumps(out), encoding="utf-8")
        except OSError:
            pass
    return out


def _list_photos(
    scope_path: Path,
    page: int = 1,
    limit: int = 50,
    subfolder: Optional[str] = None,
) -> dict:
    """폴더 안 사진/영상 페이지네이션 + 메타 (width/height 포함).

    INTERFACES.md §1: PhotoMeta { id, path, type, width, height, duration?, bytes, taken_at? }.
    2026-05-29: width/height 채워서 반환 (justified-layout 용).
    """
    # Phase G-1 P0-1: subfolder path traversal 차단 — safe_resolve + 직속 폴더만 허용
    base = _resolve_subfolder_scope(scope_path, subfolder)
    if base is None:
        # 잘못된 subfolder 면 빈 응답 (404 대신 — 안전한 fail)
        return {"photos": [], "page": page, "limit": limit, "total": 0, "hasMore": False}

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

    # Phase G-5 P1-2: 모듈 레벨 _ALBUM_DIM_EXECUTOR 사용 (per-request 생성 X)
    def _build_photo(item):
        f, type_, mtime = item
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
        dim = _get_dimensions(f, type_)
        if dim:
            photo["width"] = dim.get("w", 0)
            photo["height"] = dim.get("h", 0)
            if "d" in dim and dim["d"] > 0:
                photo["duration"] = dim["d"]
        return photo

    photos = list(_ALBUM_DIM_EXECUTOR.map(_build_photo, chunk))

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

    # 2026-05-29 (B+G): 첫 페이지 진입 시 preview 2048px 큐에 enqueue.
    # 풀스크린 진입 전 호스트 PC 가 미리 만들어두면 게스트는 즉시 4K 풀스크린.
    if page == 1 and not subfolder:
        try:
            from backend.prewarm import enqueue_for_album_entry
            from backend.api import _get_app_state
            state = _get_app_state(request)
            link_obj = resolved.get("link")
            if link_obj is not None:
                added = enqueue_for_album_entry(state, link_obj)
                if added > 0:
                    logger.info(f"[prewarm] album entry → enqueued {added} preview jobs (key={key})")
        except Exception:
            logger.debug("[prewarm] album entry hook failed", exc_info=True)

    return {"ok": True, **_list_photos(resolved["scope_path"], page, limit, subfolder)}
