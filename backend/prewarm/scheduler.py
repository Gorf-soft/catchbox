"""
backend/prewarm/scheduler.py — 작업 enqueue 정책.

트리거:
  enqueue_for_share_create(state, link)        — share create 직후
  enqueue_for_album_entry(state, link)         — /album 진입 직후 (preview)
  enqueue_transcode_boost(state, link, rel)    — 영상 클릭 시 우선순위 ↑

호출 시점:
  api_share_v5.v5_share_links_create 끝부분
  api_share_album._resolve_album_scope 또는 first /photos 호출
  api_share_video./video 클릭 시
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Optional

from backend.prewarm.jobs import PRIORITY

logger = logging.getLogger("catchbox.prewarm.scheduler")


_PHOTO_EXTS = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".webp", ".bmp", ".tiff", ".tif"}
_VIDEO_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v", ".wmv", ".flv"}


def _list_media(scope_path: Path, max_scan: int = 5000) -> list:
    """폴더 안 사진/영상 전체 (mtime 내림차순)."""
    items = []
    try:
        for f in scope_path.rglob("*"):
            try:
                if not f.is_file():
                    continue
                ext = f.suffix.lower()
                if ext in _PHOTO_EXTS:
                    items.append((f, "photo"))
                elif ext in _VIDEO_EXTS:
                    items.append((f, "video"))
                if len(items) >= max_scan:
                    break
            except OSError:
                continue
    except OSError:
        pass
    items.sort(key=lambda t: -t[0].stat().st_mtime if t[0].exists() else 0)
    return items


def _file_signature(path: Path) -> tuple:
    """파일 변경 감지용 (size, mtime)."""
    try:
        st = path.stat()
        return (st.st_size, int(st.st_mtime))
    except OSError:
        return (0, 0)


def _rel_to_scope(path: Path, scope_path: Path) -> str:
    try:
        return path.relative_to(scope_path).as_posix()
    except ValueError:
        return path.name


def enqueue_for_share_create(state, link) -> int:
    """공유링크 생성 직후 — 첫 화면용 작업 enqueue.

    P10: dim (전체)
    P20: 첫 100장 thumb 800px
    P20: 첫 페이지 video poster (최대 30개)

    Returns: 실제 추가된 작업 수.
    """
    mgr_state = state
    pm = getattr(mgr_state, "_prewarm", None)
    if pm is None:
        return 0
    store = pm.store

    try:
        from backend.api import _get_catchbox
        mgr = _get_catchbox(state)
        src = mgr.sources.get(link.source_id)
        if src is None:
            return 0
        scope_path = Path(src.path)
        if link.rel:
            for part in str(link.rel).replace("\\", "/").split("/"):
                if part and part != "..":
                    scope_path = scope_path / part
        if not scope_path.is_dir():
            return 0
    except Exception:
        return 0

    token_lower = (getattr(getattr(state, "_share_v5", None), "user_token", "") or "").lower()
    if not token_lower:
        return 0

    items = _list_media(scope_path)
    jobs = []

    # P10 — 전체 dim (~5ms/장)
    for f, _type in items:
        size, mt = _file_signature(f)
        if size == 0:
            continue
        jobs.append({
            "token": token_lower,
            "rel": _rel_to_scope(f, scope_path),
            "kind": "dim",
            "priority": PRIORITY["dim"],
            "source_size": size,
            "source_mtime": mt,
        })

    # P20 — 첫 100장 thumb 800px
    thumb_count = 0
    for f, type_ in items:
        if type_ != "photo": continue
        if thumb_count >= 100: break
        size, mt = _file_signature(f)
        if size == 0: continue
        jobs.append({
            "token": token_lower,
            "rel": _rel_to_scope(f, scope_path),
            "kind": "thumb",
            "priority": PRIORITY["thumb"],
            "source_size": size,
            "source_mtime": mt,
            "payload": {"target": 800},
        })
        thumb_count += 1

    # P20 — 첫 30개 video poster
    poster_count = 0
    for f, type_ in items:
        if type_ != "video": continue
        if poster_count >= 30: break
        size, mt = _file_signature(f)
        if size == 0: continue
        jobs.append({
            "token": token_lower,
            "rel": _rel_to_scope(f, scope_path),
            "kind": "poster",
            "priority": PRIORITY["poster"],
            "source_size": size,
            "source_mtime": mt,
        })
        poster_count += 1

    if not jobs:
        return 0
    added = store.enqueue_batch(jobs)
    if added > 0:
        pm.wake()
        logger.info(
            "[prewarm] share create enqueue: token=%s added=%d (dim=%d thumb=%d poster=%d)",
            token_lower, added, len(items), thumb_count, poster_count,
        )
    return added


def enqueue_for_album_entry(state, link) -> int:
    """/album 진입 직후 — 첫 풀스크린 preview enqueue (P30, 첫 50장)."""
    pm = getattr(state, "_prewarm", None)
    if pm is None: return 0
    store = pm.store

    try:
        from backend.api import _get_catchbox
        mgr = _get_catchbox(state)
        src = mgr.sources.get(link.source_id)
        if src is None: return 0
        scope_path = Path(src.path)
        if link.rel:
            for part in str(link.rel).replace("\\", "/").split("/"):
                if part and part != "..":
                    scope_path = scope_path / part
        if not scope_path.is_dir(): return 0
    except Exception:
        return 0

    token_lower = (getattr(getattr(state, "_share_v5", None), "user_token", "") or "").lower()
    if not token_lower: return 0

    items = _list_media(scope_path)
    jobs = []
    preview_count = 0
    for f, type_ in items:
        if type_ != "photo": continue
        if preview_count >= 50: break
        size, mt = _file_signature(f)
        if size == 0: continue
        jobs.append({
            "token": token_lower,
            "rel": _rel_to_scope(f, scope_path),
            "kind": "preview",
            "priority": PRIORITY["preview"],
            "source_size": size,
            "source_mtime": mt,
            "payload": {"target": 2048},
        })
        preview_count += 1

    if not jobs: return 0
    added = store.enqueue_batch(jobs)
    if added > 0:
        pm.wake()
        logger.info("[prewarm] album entry enqueue: token=%s preview=%d",
                    token_lower, added)
    return added


def enqueue_transcode_boost(state, token: str, rel: str) -> None:
    """영상 클릭 시 transcode 우선순위 상승 (P50 → P25)."""
    pm = getattr(state, "_prewarm", None)
    if pm is None: return
    store = pm.store
    try:
        store.boost_priority(token.lower(), rel, "transcode", 25)
        pm.wake()
    except Exception as e:
        logger.debug("[prewarm] boost failed: %s", e)


def purge_for_share_remove(state, token: str) -> int:
    """share link 파기 시 prewarm 작업 정리."""
    pm = getattr(state, "_prewarm", None)
    if pm is None: return 0
    return pm.store.purge_for_share(token.lower())
