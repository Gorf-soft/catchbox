"""
CatchBox V3 — CatchBox module
==================================

PC 파일 시스템을 "라이브러리 소스" 단위로 등록하고, 폴더/파일을 탐색·스트리밍
소비할 수 있게 해주는 모듈. DB 를 쓰지 않으며, 상태는 전부 JSON 파일 2개와
메모리 캐시로만 관리한다.

설계 원칙
---------
* DB 금지 — `catchbox_sources.json` / `catchbox_ui.json` 단 2개.
* 파일 이동/복사로 라이브러리를 만들지 않는다. source 는 "포인터" 일 뿐이다.
* 모든 `rel` 경로는 source root 기준 POSIX 스타일. 외부 노출 시 슬래시(`/`) 사용.
* 경로 탈출 방지: `safe_resolve()` 가 `resolve().relative_to(source_root)` 로 검증.
* flatten(folder_mode off) 모드는 메모리 캐시(TTL + 수동 무효화) 로 성능 보호.
* ffmpeg 썸네일 생성은 per-file lock 으로 동시 실행을 막는다 (Phase 2 에서 사용).
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import os
import re
import shutil
import subprocess
import threading
import time
import unicodedata
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable, Optional

logger = logging.getLogger("catchbox.catchbox")


# ---------------------------------------------------------------------------
# 파일 유형
# ---------------------------------------------------------------------------

VIDEO_EXTS = {".mp4", ".mkv", ".webm", ".mov", ".avi", ".m4v", ".3gp", ".ts",
              ".mpg", ".mpeg", ".wmv", ".flv", ".vob", ".f4v"}
AUDIO_EXTS = {".mp3", ".m4a", ".wav", ".ogg", ".opus", ".flac", ".aac", ".wma", ".aiff", ".alac"}
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tiff", ".tif", ".heic", ".heif"}
IMAGE_THUMB_MAX_W = 400  # 이미지 썸네일 최대 가로 px
SUBTITLE_EXTS = {".srt", ".vtt", ".ass", ".txt"}

MEDIA_EXTS = VIDEO_EXTS | AUDIO_EXTS
"""CatchBox 메인 소비 대상. Phase 1 은 video 중심이지만, 오디오도 같은 스캐너로 노출."""


def _ext_of(name: str) -> str:
    i = name.rfind(".")
    return name[i:].lower() if i >= 0 else ""


# ---------------------------------------------------------------------------
# v4.11.10 (2026-04-25): 영상과 함께 저장된 인접 썸네일 이미지 자동 숨김
# ---------------------------------------------------------------------------
# 배경: 영상 파일 옆에 같은 stem 의 .jpg poster 가 함께 저장되는 경우
#   타임라인 카드 poster 로 활용하면서도 갤러리에서는 중복 타일로 보이지 말아야 한다.
# 원칙: 파일시스템은 그대로 두고(사용자가 Windows 탐색기에서 볼 때는 여전히 썸네일
#   미리보기 가능), 디스플레이 레이어에서만 필터링.
# 규칙: 같은 디렉토리에 `{stem}.{video_ext}` 가 존재하는 `{stem}.jpg/.jpeg/.webp/.png`
#   파일만 숨김. 사용자가 직접 추가한 (stem 일치하는 영상이 없는) jpg 는 그대로 표시.
# ---------------------------------------------------------------------------

_THUMB_SIDECAR_EXTS = {".jpg", ".jpeg", ".png", ".webp"}


def _sibling_thumb_skipset(names) -> set:
    """주어진 파일 이름 시퀀스에서, 영상 사이드카 썸네일로 판단되는 이름들을 반환.

    `names` 는 Path/str/DirEntry 등 name 속성을 가지거나 str 변환 가능한 객체의
    반복 가능한 시퀀스. 같은 디렉토리 내에서만 판단하므로 호출측이 1-depth 로
    전달해야 한다. 재귀 스캔에서는 각 디렉토리별로 별도 호출 필요.
    """
    try:
        name_list = []
        for n in names:
            # Path 객체
            if hasattr(n, "name"):
                name_list.append(n.name)
            else:
                name_list.append(str(n))
    except TypeError:
        return set()

    video_stems: set = set()
    for nm in name_list:
        if not nm:
            continue
        i = nm.rfind(".")
        if i < 0:
            continue
        ext = nm[i:].lower()
        if ext in VIDEO_EXTS:
            video_stems.add(nm[:i])

    if not video_stems:
        return set()

    skip: set = set()
    for nm in name_list:
        i = nm.rfind(".")
        if i < 0:
            continue
        ext = nm[i:].lower()
        if ext not in _THUMB_SIDECAR_EXTS:
            continue
        stem = nm[:i]
        if stem in video_stems:
            skip.add(nm)
    return skip


def _kind_of_file(name: str) -> str:
    e = _ext_of(name)
    if e in VIDEO_EXTS:
        return "video"
    if e in AUDIO_EXTS:
        return "audio"
    if e in IMAGE_EXTS:
        return "image"
    if e in SUBTITLE_EXTS:
        return "subtitle"
    return "other"


def _is_media_file(name: str) -> bool:
    return _ext_of(name) in MEDIA_EXTS


# ---------------------------------------------------------------------------
# 경로 정규화 / 안전 해석
# ---------------------------------------------------------------------------


def _normalize_rel(rel: str) -> str:
    """
    외부에서 들어오는 rel 경로를 정규화.
      * NFC 정규화 (Windows/macOS 유니코드 차이 방어)
      * 백슬래시 → 슬래시
      * 앞뒤 공백/슬래시 제거
      * 빈 문자열이면 그대로 반환 (= source root)
    """
    if not rel:
        return ""
    r = unicodedata.normalize("NFC", rel)
    r = r.replace("\\", "/").strip().strip("/")
    return r


def safe_resolve(source_root: Path, rel: str) -> Path:
    """
    source_root + rel 을 해석해서 실제 절대경로를 반환.
    경로 탈출(`..` / 절대경로) 시 ValueError.
    """
    rel = _normalize_rel(rel)
    if not rel:
        return source_root.resolve()

    # 절대경로/드라이브 우회 차단
    candidate = (source_root / rel).resolve()
    root_resolved = source_root.resolve()
    try:
        candidate.relative_to(root_resolved)
    except ValueError as e:
        raise ValueError(f"path escape: rel={rel}") from e
    return candidate


def _rel_from(source_root: Path, abs_path: Path) -> str:
    """source_root 기준 상대경로를 POSIX 스타일(+NFC) 로 반환.

    NFC 정규화는 필수: 프런트에서 `item.rel` 과 썸네일 라우트의 `_normalize_rel` /
    WebSocket `catchbox_thumb_ready` payload 가 동일한 표기로 매칭되어야
    `data-rel` selector 가 hit 된다.
    """
    try:
        rel = abs_path.resolve().relative_to(source_root.resolve()).as_posix()
    except ValueError:
        return ""
    return unicodedata.normalize("NFC", rel)


# ---------------------------------------------------------------------------
# 저장소: catchbox_sources.json
# ---------------------------------------------------------------------------


@dataclass
class Source:
    id: str
    label: str
    type: str  # "folder" | "file"
    path: str
    added_at: int

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "label": self.label,
            "type": self.type,
            "path": self.path,
            "added_at": self.added_at,
        }


class SourceStore:
    """
    catchbox_sources.json 의 CRUD 래퍼. 스레드 안전.

    JSON 스키마:
      {
        "version": 1,
        "sources": [ {id,label,type,path,added_at}, ... ]
      }
    """

    _DEFAULTS: list[dict] = [
        # 기본 추천 폴더는 추가 API 에서 동적으로 주입 (홈경로 때문에 여기서 하드코딩 불가)
    ]

    def __init__(self, data_dir: Path):
        self._file = Path(data_dir) / "catchbox_sources.json"
        self._lock = threading.RLock()
        self._sources: list[Source] = []
        self._load()

    # ---- IO ----

    def _load(self):
        if not self._file.exists():
            self._sources = []
            return
        try:
            raw = json.loads(self._file.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as e:
            logger.warning(f"[catchbox] sources.json load failed: {e}")
            self._sources = []
            return
        items = raw.get("sources", []) if isinstance(raw, dict) else []
        out: list[Source] = []
        for it in items:
            try:
                out.append(Source(
                    id=str(it["id"]),
                    label=str(it.get("label") or Path(it["path"]).name or "라이브러리"),
                    type=str(it.get("type") or "folder"),
                    path=str(it["path"]),
                    added_at=int(it.get("added_at") or 0),
                ))
            except (KeyError, ValueError, TypeError) as e:
                logger.warning(f"[catchbox] skip invalid source entry: {e} ({it!r})")
        self._sources = out

    def _save(self):
        try:
            self._file.parent.mkdir(parents=True, exist_ok=True)
            self._file.write_text(
                json.dumps(
                    {"version": 1, "sources": [s.to_dict() for s in self._sources]},
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
        except OSError as e:
            logger.warning(f"[catchbox] sources.json save failed: {e}")

    # ---- Query ----

    def list(self) -> list[Source]:
        with self._lock:
            return list(self._sources)

    def get(self, source_id: str) -> Source | None:
        with self._lock:
            for s in self._sources:
                if s.id == source_id:
                    return s
        return None

    def find_by_path(self, path: str) -> Source | None:
        norm = str(Path(path).resolve())
        with self._lock:
            for s in self._sources:
                try:
                    if str(Path(s.path).resolve()) == norm:
                        return s
                except OSError:
                    continue
        return None

    # ---- Mutate ----

    def add(self, path: str, label: str = "", type_: str = "folder") -> tuple[Source, bool]:
        """
        Returns (source, created). 중복 등록 시 기존 항목 반환 + created=False.
        """
        p = Path(path)
        if not p.exists():
            raise FileNotFoundError(f"path not found: {path}")
        if type_ == "folder" and not p.is_dir():
            raise NotADirectoryError(f"not a directory: {path}")
        if type_ == "file" and not p.is_file():
            raise IsADirectoryError(f"not a file: {path}")

        abs_path = str(p.resolve())
        with self._lock:
            existing = self.find_by_path(abs_path)
            if existing:
                return existing, False

            src = Source(
                id="src_" + uuid.uuid4().hex[:8],
                label=(label or p.name or "라이브러리"),
                type=type_,
                path=abs_path,
                added_at=int(time.time()),
            )
            self._sources.append(src)
            self._save()
        return src, True

    def remove(self, source_id: str) -> bool:
        with self._lock:
            before = len(self._sources)
            self._sources = [s for s in self._sources if s.id != source_id]
            changed = len(self._sources) != before
            if changed:
                self._save()
        return changed


# ---------------------------------------------------------------------------
# 공유 토큰 저장소 (catchbox_shares.json) — V4 Guest Gift View
# ---------------------------------------------------------------------------


@dataclass
class Share:
    token: str
    label: str
    source_id: str
    rel: str            # 공유 루트 (source 내 상대경로, "" = source 전체)
    created_at: int
    enabled: bool = True

    def to_dict(self) -> dict:
        return {
            "token": self.token,
            "label": self.label,
            "source_id": self.source_id,
            "rel": self.rel,
            "created_at": self.created_at,
            "enabled": self.enabled,
        }


class ShareStore:
    """
    catchbox_shares.json 의 CRUD 래퍼. 스레드 안전.

    JSON 스키마:
      {
        "version": 1,
        "shares": [ {token, label, source_id, rel, created_at, enabled}, ... ]
      }
    """

    def __init__(self, data_dir: Path):
        self._file = Path(data_dir) / "catchbox_shares.json"
        self._lock = threading.RLock()
        self._shares: list[Share] = []
        self._load()

    def _load(self):
        if not self._file.exists():
            self._shares = []
            return
        try:
            raw = json.loads(self._file.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, OSError) as e:
            logger.warning(f"[catchbox] shares.json load failed: {e}")
            self._shares = []
            return
        items = raw.get("shares", []) if isinstance(raw, dict) else []
        out: list[Share] = []
        for it in items:
            try:
                out.append(Share(
                    token=str(it["token"]),
                    label=str(it.get("label") or ""),
                    source_id=str(it["source_id"]),
                    rel=str(it.get("rel") or ""),
                    created_at=int(it.get("created_at") or 0),
                    enabled=bool(it.get("enabled", True)),
                ))
            except (KeyError, ValueError, TypeError) as e:
                logger.warning(f"[catchbox] skip invalid share entry: {e}")
        self._shares = out

    def _save(self):
        try:
            self._file.parent.mkdir(parents=True, exist_ok=True)
            self._file.write_text(
                json.dumps(
                    {"version": 1, "shares": [s.to_dict() for s in self._shares]},
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
        except OSError as e:
            logger.warning(f"[catchbox] shares.json save failed: {e}")

    # ---- Query ----

    def list(self) -> list[Share]:
        with self._lock:
            return list(self._shares)

    def get(self, token: str) -> Share | None:
        with self._lock:
            for s in self._shares:
                if s.token == token:
                    return s
        return None

    def get_active(self, token: str) -> Share | None:
        """enabled=True 인 공유만 반환."""
        s = self.get(token)
        if s and s.enabled:
            return s
        return None

    # ---- Mutate ----

    def create(self, source_id: str, rel: str = "", label: str = "") -> Share:
        """중복 방지: 동일 source_id + rel 이 이미 있으면 재활성화 후 반환."""
        norm_rel = _normalize_rel(rel)
        with self._lock:
            for s in self._shares:
                if s.source_id == source_id and s.rel == norm_rel:
                    if not s.enabled:
                        s.enabled = True
                        self._save()
                    return s
            import secrets
            import string
            # base62 (0-9 a-z A-Z) 8자 — 62^8 ≈ 218조 가지, brute-force 불가.
            # token_urlsafe 는 base64url 이라 `-`/`_` 가 섞여 Firebase redirect
            # `:token` 파라미터 매칭이 실패하는 사례가 있어 base62 로 고정.
            _TOKEN_ALPHA = string.ascii_letters + string.digits
            token = "".join(secrets.choice(_TOKEN_ALPHA) for _ in range(8))
            share = Share(
                token=token,
                label=label,
                source_id=source_id,
                rel=norm_rel,
                created_at=int(time.time()),
                enabled=True,
            )
            self._shares.append(share)
            self._save()
        return share

    def disable(self, token: str) -> bool:
        with self._lock:
            for s in self._shares:
                if s.token == token:
                    s.enabled = False
                    self._save()
                    return True
        return False

    def enable(self, token: str) -> bool:
        with self._lock:
            for s in self._shares:
                if s.token == token:
                    s.enabled = True
                    self._save()
                    return True
        return False

    def remove(self, token: str) -> bool:
        with self._lock:
            before = len(self._shares)
            self._shares = [s for s in self._shares if s.token != token]
            changed = len(self._shares) != before
            if changed:
                self._save()
        return changed


# ---------------------------------------------------------------------------
# 공유 피드 생성 — Guest Gift View 용
# ---------------------------------------------------------------------------


def share_feed(source: Source, share_rel: str) -> dict:
    """공유된 범위 안의 콘텐츠를 V4 게스트 홈용 피드로 변환.

    home_feed() 와 유사하지만:
      - 단일 source, 단일 rel 루트만 대상
      - source_id 노출 불필요 (프런트가 token 으로만 동작)
      - 속도 우선: 공유 루트 1-depth + 최근 서브폴더 3개
    """
    source_root = Path(source.path)
    share_root = safe_resolve(source_root, share_rel)
    if not share_root.is_dir():
        return {
            "ok": True,
            "empty": True,
            "hero": None,
            "recent_videos": [],
            "recent_images": [],
            "recent_audio": [],
            "stats": {"video_count": 0, "audio_count": 0, "image_count": 0,
                      "other_count": 0, "total_size": 0},
        }

    all_files: list[dict] = []
    # 1-depth
    _share_scan_dir(source.id, source_root, share_root, 500, all_files)
    # 최근 서브폴더 보강
    _share_scan_recent_subdirs(source.id, source_root, share_root, all_files)

    if not all_files:
        return {
            "ok": True,
            "empty": True,
            "hero": None,
            "recent_videos": [],
            "recent_images": [],
            "recent_audio": [],
            "stats": {"video_count": 0, "audio_count": 0, "image_count": 0,
                      "other_count": 0, "total_size": 0},
        }

    videos, images, audios = [], [], []
    v_cnt = a_cnt = i_cnt = o_cnt = 0
    total_sz = 0

    for f in all_files:
        cat = f.get("category", "other")
        sz = f.get("size") or 0
        total_sz += sz
        if cat == "video":
            v_cnt += 1; videos.append(f)
        elif cat == "audio":
            a_cnt += 1; audios.append(f)
        elif cat == "image":
            i_cnt += 1; images.append(f)
        else:
            o_cnt += 1

    def _top(lst, n=20):
        lst.sort(key=lambda x: x.get("mtime", 0), reverse=True)
        return lst[:n]

    recent_videos = _top(videos)
    recent_images = _top(images)
    recent_audio = _top(audios)

    hero = None
    hero_src = recent_videos or recent_images
    if hero_src:
        hero = dict(hero_src[0])

    return {
        "ok": True,
        "empty": False,
        "hero": hero,
        "recent_videos": recent_videos,
        "recent_images": recent_images,
        "recent_audio": recent_audio,
        "stats": {
            "video_count": v_cnt,
            "audio_count": a_cnt,
            "image_count": i_cnt,
            "other_count": o_cnt,
            "total_size": total_sz,
        },
    }


def _share_scan_dir(sid: str, source_root: Path, scan_dir: Path,
                    cap: int, out: list[dict]) -> int:
    """1-depth 파일 스캔. source_root 기준 rel 로 URL 생성."""
    count = 0
    try:
        entries = list(scan_dir.iterdir())
    except OSError:
        return 0
    # v4.11.10 (2026-04-25): 영상 사이드카 썸네일 숨김.
    skip_names = _sibling_thumb_skipset(entries)
    for entry in entries:
        if count >= cap:
            break
        if entry.name.startswith("."):
            continue
        if entry.name in skip_names:
            continue
        try:
            if entry.is_file():
                item = _file_item(sid, source_root, entry)
                if item:
                    out.append(item)
                    count += 1
        except OSError:
            continue
    return count


def _share_scan_recent_subdirs(sid: str, source_root: Path,
                               share_root: Path, out: list[dict]) -> None:
    """최근 서브폴더 3개를 추가 스캔."""
    subdirs: list[tuple[float, Path]] = []
    try:
        for entry in share_root.iterdir():
            if entry.name.startswith("."):
                continue
            try:
                if entry.is_dir():
                    subdirs.append((entry.stat().st_mtime, entry))
            except OSError:
                continue
    except OSError:
        return
    subdirs.sort(key=lambda x: x[0], reverse=True)
    for _, sub in subdirs[:3]:
        _share_scan_dir(sid, source_root, sub, 50, out)


def share_list_items(source: Source, share_rel: str, browse_rel: str,
                     sort_by: str = "time", order: str = "desc",
                     page: int = 1, page_size: int = 200) -> dict:
    """게스트 전체보기 — 공유 루트 내 폴더 탐색.

    browse_rel 은 공유 루트 기준 상대경로.
    실제 파일시스템 접근은 source.path / share_rel / browse_rel.
    경로 탈출 방지: share_root 기반 safe_resolve 적용.

    2026-04-17: 파일 레벨 공유(share_rel 이 파일) 지원 — 단일 항목 리스트 반환.
    """
    source_root = Path(source.path)
    share_root = safe_resolve(source_root, share_rel)

    # ── 파일 레벨 공유: 단일 항목 리스트로 반환 (경로 탈출 방지 차원) ──
    if share_root.is_file():
        item = _file_item(source.id, source_root, share_root)
        if not item:
            return {"ok": False, "error": "file not found"}
        return {
            "ok": True,
            "breadcrumb": [{"label": "\uD64D", "rel": ""}],  # 홈
            "items": [item],
            "total": 1,
            "page": 1,
            "page_size": 1,
            "has_more": False,
            "single_file": True,
        }

    if not share_root.is_dir():
        return {"ok": False, "error": "shared folder not found"}

    # browse_rel 이 공유 루트를 벗어나지 못하게
    browse_rel = _normalize_rel(browse_rel)
    try:
        cur = safe_resolve(share_root, browse_rel)
    except ValueError:
        return {"ok": False, "error": "bad path"}
    if not cur.is_dir():
        return {"ok": False, "error": "folder not found"}

    items: list[dict] = []
    try:
        entries = list(cur.iterdir())
    except OSError:
        entries = []

    # v4.11.10 (2026-04-25): 영상 사이드카 썸네일 숨김.
    skip_names = _sibling_thumb_skipset(entries)

    for entry in entries:
        if entry.name.startswith("."):
            continue
        if entry.name in skip_names:
            continue
        try:
            if entry.is_dir():
                item = _folder_item(source_root, entry)
                if item:
                    # rel 을 share_root 기준으로 변환 (게스트가 share_rel 을 모르게)
                    _make_guest_rel(item, share_root, entry)
                    items.append(item)
            elif entry.is_file():
                item = _file_item(source.id, source_root, entry)
                if item:
                    items.append(item)
        except OSError:
            continue

    items = _sort_items(items, sort_by, order)
    total = len(items)
    # 2026-05-16: 라이트박스 카운터 분모용 - 이미지/영상만의 총합.
    total_media = sum(
        1 for it in items
        if it.get("kind") == "file"
        and it.get("category") in ("image", "video")
    )
    items_page, has_more = paginate(items, page, page_size)

    # breadcrumb — 공유 루트 기준
    crumbs = [{"label": "\uD648", "rel": ""}]  # 홈
    if browse_rel:
        parts = browse_rel.split("/")
        accum = ""
        for p in parts:
            accum = (accum + "/" + p).lstrip("/")
            crumbs.append({"label": p, "rel": accum})

    return {
        "ok": True,
        "breadcrumb": crumbs,
        "items": items_page,
        "total": total,
        "total_media": total_media,
        "page": page,
        "page_size": page_size,
        "has_more": has_more,
    }


def _make_guest_rel(item: dict, share_root: Path, abs_path: Path) -> None:
    """폴더 item 의 rel 을 share_root 기준으로 변환."""
    try:
        guest_rel = abs_path.resolve().relative_to(share_root.resolve()).as_posix()
        item["guest_rel"] = unicodedata.normalize("NFC", guest_rel)
    except ValueError:
        item["guest_rel"] = item.get("rel", "")


# ---------------------------------------------------------------------------
# UI 상태 저장소 (catchbox_ui.json)
# ---------------------------------------------------------------------------


class UiStateStore:
    """view / sort_by / order / folder_mode 만 단일 파일에 보관."""

    _DEFAULTS = {
        "view": "grid",       # grid | list
        "sort_by": "time",    # name | time | size
        "order": "desc",      # asc | desc
        "folder_mode": True,
    }

    def __init__(self, data_dir: Path):
        self._file = Path(data_dir) / "catchbox_ui.json"
        self._lock = threading.RLock()
        self._state: dict = dict(self._DEFAULTS)
        self._load()

    def _load(self):
        if not self._file.exists():
            return
        try:
            raw = json.loads(self._file.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                for k, v in self._DEFAULTS.items():
                    if k in raw:
                        self._state[k] = raw[k]
        except (json.JSONDecodeError, OSError) as e:
            logger.warning(f"[catchbox] ui.json load failed: {e}")

    def _save(self):
        try:
            self._file.parent.mkdir(parents=True, exist_ok=True)
            self._file.write_text(
                json.dumps(self._state, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError as e:
            logger.warning(f"[catchbox] ui.json save failed: {e}")

    def get(self) -> dict:
        with self._lock:
            return dict(self._state)

    def update(self, patch: dict) -> dict:
        with self._lock:
            for k in ("view", "sort_by", "order", "folder_mode"):
                if k in patch:
                    self._state[k] = patch[k]
            self._save()
            return dict(self._state)


# ---------------------------------------------------------------------------
# 플랫 캐시 (folder_mode=0 전용, TTL + 수동 무효화)
# ---------------------------------------------------------------------------


@dataclass
class _FlattenEntry:
    items: list[dict]
    built_at: float
    root_mtime: float


class FlattenCache:
    """
    folder_mode off 시 source 전체 미디어 파일을 walk 해서 flatten 한 결과를
    source_id 별로 메모리에 캐시한다.

    무효화 조건:
      1) TTL (기본 60초) 초과
      2) source root 디렉토리 mtime 변경
      3) 수동 invalidate(path) — 특정 절대경로가 해당 캐시의 source 하위면 제거
    """

    TTL = 60.0

    def __init__(self):
        self._lock = threading.RLock()
        self._cache: dict[str, _FlattenEntry] = {}

    def get(self, source_id: str, source_root: Path) -> list[dict] | None:
        with self._lock:
            ent = self._cache.get(source_id)
            if not ent:
                return None
            # TTL
            if (time.time() - ent.built_at) > self.TTL:
                return None
            # root mtime drift
            try:
                cur_mtime = source_root.stat().st_mtime
            except OSError:
                return None
            if cur_mtime != ent.root_mtime:
                return None
            return list(ent.items)

    def put(self, source_id: str, source_root: Path, items: list[dict]) -> None:
        with self._lock:
            try:
                root_mtime = source_root.stat().st_mtime
            except OSError:
                root_mtime = 0.0
            self._cache[source_id] = _FlattenEntry(
                items=list(items),
                built_at=time.time(),
                root_mtime=root_mtime,
            )

    def invalidate_source(self, source_id: str) -> None:
        with self._lock:
            self._cache.pop(source_id, None)

    def invalidate_all(self) -> None:
        with self._lock:
            self._cache.clear()

    def invalidate_path(self, sources: Iterable[Source], abs_path: str) -> list[str]:
        """
        주어진 절대경로가 어떤 source 의 하위에 있으면 그 source 의 캐시를 제거한다.
        hit 된 source_id 목록을 반환 (_send_paths_to_mobile 로깅용).
        """
        try:
            target = Path(abs_path).resolve()
        except OSError:
            return []
        hits: list[str] = []
        with self._lock:
            for s in sources:
                try:
                    root = Path(s.path).resolve()
                except OSError:
                    continue
                try:
                    target.relative_to(root)
                except ValueError:
                    continue
                if s.id in self._cache:
                    del self._cache[s.id]
                    hits.append(s.id)
        return hits


# ---------------------------------------------------------------------------
# 썸네일: per-file lock + 결과 캐시 path
# ---------------------------------------------------------------------------


class ThumbLockManager:
    """
    ffmpeg 썸네일 생성은 같은 파일에 대해 동시에 여러 번 돌지 않도록
    per-file lock 을 준다. asyncio 가 아닌 threading.Lock 기반(동기 함수가
    `run_in_executor` 에서 돌기 때문).

    사용 예:
        with thumb_locks.acquire(cache_key):
            if cache_path.exists(): return cache_path
            _run_ffmpeg(...)
    """

    def __init__(self):
        self._master = threading.Lock()
        self._locks: dict[str, threading.Lock] = {}
        self._refcount: dict[str, int] = {}

    def acquire(self, key: str) -> "ThumbLockManager._Guard":
        return ThumbLockManager._Guard(self, key)

    def _get(self, key: str) -> threading.Lock:
        with self._master:
            lk = self._locks.get(key)
            if lk is None:
                lk = threading.Lock()
                self._locks[key] = lk
                self._refcount[key] = 0
            self._refcount[key] += 1
            return lk

    def _release(self, key: str) -> None:
        with self._master:
            if key in self._refcount:
                self._refcount[key] -= 1
                if self._refcount[key] <= 0:
                    self._locks.pop(key, None)
                    self._refcount.pop(key, None)

    class _Guard:
        def __init__(self, parent: "ThumbLockManager", key: str):
            self._parent = parent
            self._key = key
            self._lk: threading.Lock | None = None

        def __enter__(self):
            self._lk = self._parent._get(self._key)
            self._lk.acquire()
            return self

        def __exit__(self, exc_type, exc_val, exc_tb):
            if self._lk:
                self._lk.release()
            self._parent._release(self._key)


def thumb_cache_key(video_path: Path) -> str:
    """video_path + mtime_ns 조합 sha1. 원본 수정 시 자동 재생성."""
    try:
        mtime_ns = video_path.stat().st_mtime_ns
    except OSError:
        mtime_ns = 0
    seed = f"{video_path.resolve()}::{mtime_ns}"
    return hashlib.sha1(seed.encode("utf-8")).hexdigest()


def find_sibling_thumbnail(video_path: Path) -> Path | None:
    """
    동명 이미지 파일(jpg/jpeg/png/webp) 을 같은 디렉토리에서 찾는다.
    대소문자 무시, 첫 일치 우선.
    """
    try:
        parent = video_path.parent
        if not parent.is_dir():
            return None
    except OSError:
        return None
    stem_lower = video_path.stem.lower()
    # 우선순위 순서대로 직접 확인 (iterdir 비용 회피)
    for ext in (".jpg", ".jpeg", ".png", ".webp"):
        for cand_name in (video_path.stem + ext, video_path.stem + ext.upper()):
            cand = parent / cand_name
            if cand.is_file():
                return cand
    # 대소문자가 정확히 안 맞는 경우를 대비해 1회 iterdir
    try:
        for f in parent.iterdir():
            if not f.is_file():
                continue
            if f.stem.lower() == stem_lower and f.suffix.lower() in IMAGE_EXTS:
                return f
    except OSError:
        return None
    return None


# ---------------------------------------------------------------------------
# 스캐너 (list API 백엔드)
# ---------------------------------------------------------------------------


def _stat_safe(p: Path) -> tuple[int, float]:
    try:
        st = p.stat()
        return (st.st_size, st.st_mtime)
    except OSError:
        return (0, 0.0)


def _sort_items(items: list[dict], sort_by: str, order: str) -> list[dict]:
    reverse = (order == "desc")
    folders = [it for it in items if it["kind"] == "folder"]
    files = [it for it in items if it["kind"] == "file"]

    key_map = {
        "name": lambda it: (it.get("name") or "").lower(),
        "time": lambda it: it.get("mtime") or 0,
        "size": lambda it: it.get("size") or 0,
    }
    key_fn = key_map.get(sort_by, key_map["time"])

    # 2026-05-22 (Phase 5.5b): 이미지 우선, 영상 맨끝.
    #   이유: 영상은 썸네일 생성 신뢰성 낮음 + sprite 합성 대상 아님.
    #         이미지를 위로 모아 sprite 효율 ↑, 영상은 뒤로 빠져 시각 노이즈 ↓.
    #   순서: folders → images → other files → videos
    images = [it for it in files if it.get("category") == "image"]
    videos = [it for it in files if it.get("category") == "video"]
    others = [it for it in files if it.get("category") not in ("image", "video")]

    folders.sort(key=key_fn, reverse=reverse)
    images.sort(key=key_fn, reverse=reverse)
    others.sort(key=key_fn, reverse=reverse)
    videos.sort(key=key_fn, reverse=reverse)

    return folders + images + others + videos


def _build_urls(source_id: str, rel: str) -> dict:
    from urllib.parse import quote
    q = quote(rel, safe="")
    return {
        "thumb_url": f"/api/catchbox/thumb/{source_id}?rel={q}",
        "stream_url": f"/api/catchbox/stream/{source_id}?rel={q}",
    }


def _file_item(source_id: str, source_root: Path, abs_path: Path) -> dict | None:
    try:
        rel = _rel_from(source_root, abs_path)
        if not rel:
            return None
        size, mtime = _stat_safe(abs_path)
        name = abs_path.name
        ext = _ext_of(name).lstrip(".")
        urls = _build_urls(source_id, rel)
        category = _kind_of_file(name)
        # 2026-05-14 (FAST-SEEK v1.0): 이미지 + 영상 둘 다 thumb_url 부여.
        #   - 이미지: PIL 400px 썸네일
        #   - 영상: ffmpeg -ss 00:00:01 fast-seek (~50ms)
        thumb_url = urls["thumb_url"] if category in ("image", "video") else None
        # 2026-05-14 (FAST-SEEK v1.1): 영상은 코덱 사이드카에서 video_codec 조회.
        #   썸네일이 아직 생성 안 됐으면 None — 프런트는 5초 timeout 으로 폴백.
        #   생성된 후엔 즉시 사이드카에서 읽어 HEVC 등 비호환 코덱 클릭 시 안내창.
        video_codec = None
        if category == "video" and _CATCHBOX_THUMB_DIR_LATEST is not None:
            try:
                key = thumb_cache_key(abs_path)
                # 캐시 경로 구조: thumb_dir / source_id / key[:2] / {key}.jpg
                cache_path = _CATCHBOX_THUMB_DIR_LATEST / source_id / key[:2] / f"{key}.jpg"
                video_codec = read_codec_sidecar(cache_path)
            except Exception:
                video_codec = None
        return {
            "kind": "file",
            "name": name,
            "rel": rel,
            "ext": ext,
            "size": size,
            "mtime": int(mtime),
            "category": category,
            "thumb_url": thumb_url,
            "stream_url": urls["stream_url"],
            "video_codec": video_codec,
            # 2026-05-15: 라이트박스 우클릭 컨텍스트 메뉴 (폴더에서 보기 / 복사 /
            # 다른 이름으로 저장) 가 /api/catchlink/* 엔드포인트에 path 를 넘기는데,
            # 캐치박스 진입 시엔 source_id+rel 만 있고 절대경로가 없어 액션이
            # "로컬 경로 정보 없음" 으로 빠져나갔음. 로컬 전용 API 이므로 경로 노출
            # 위험 없음 (FastAPI 는 localhost:19153, pywebview 만 호출).
            "local_path": str(abs_path),
        }
    except OSError:
        return None


def _folder_item(source_root: Path, abs_path: Path) -> dict | None:
    try:
        rel = _rel_from(source_root, abs_path)
        size, mtime = _stat_safe(abs_path)
        # child_count: 1-depth iterdir (성능 보호용 상한)
        child = 0
        try:
            for i, _ in enumerate(abs_path.iterdir()):
                child = i + 1
                if child >= 9999:
                    break
        except OSError:
            pass
        return {
            "kind": "folder",
            "name": abs_path.name,
            "rel": rel,
            "mtime": int(mtime),
            "child_count": child,
        }
    except OSError:
        return None


def _summarize_outbox_session(dir_path: Path) -> dict:
    """
    발신함 세션 폴더의 얕은 요약. 직계 iterdir 1회만 — rglob/재귀 금지.
    반환: {"file_count": int, "has_subdir": bool, "mtime": float}
    """
    file_count = 0
    has_subdir = False
    mtime = 0.0
    try:
        mtime = dir_path.stat().st_mtime
    except OSError:
        return {"file_count": 0, "has_subdir": False, "mtime": 0.0}
    try:
        for child in dir_path.iterdir():
            try:
                if child.is_dir():
                    has_subdir = True
                elif child.is_file():
                    file_count += 1
            except OSError:
                continue
    except OSError:
        pass
    return {"file_count": file_count, "has_subdir": has_subdir, "mtime": mtime}


def _format_outbox_display_name(summary: dict) -> str:
    """`_summarize_outbox_session` 결과 → display_name 문자열."""
    import datetime as _dt
    mt = summary.get("mtime") or 0.0
    fc = int(summary.get("file_count") or 0)
    has_sub = bool(summary.get("has_subdir"))
    try:
        ts = _dt.datetime.fromtimestamp(mt).strftime("%m/%d %H:%M") if mt else "--/-- --:--"
    except (OSError, ValueError, OverflowError):
        ts = "--/-- --:--"
    if fc == 0 and not has_sub:
        return f"{ts} · 빈 세션"
    suffix = f"{fc}개{'+' if has_sub else ''}"
    return f"{ts} · {suffix}"


def scan_folder(source: Source, rel: str) -> list[dict]:
    """folder_mode=1 — 1-depth iterdir. 폴더 + (V4 부터) 모든 파일 반환.

    ALL-FILES-UNLOCK V4:
      확장자 필터(`_is_media_file`) 제거. 숨김 파일(`.` 시작) 만 제외하고
      일반 파일은 종류와 무관하게 내려준다. 프런트는 `item.category` 로
      클라이언트 사이드 필터링한다.
    """
    source_root = Path(source.path)
    cur = safe_resolve(source_root, rel)
    if not cur.is_dir():
        return []

    out: list[dict] = []
    try:
        entries = list(cur.iterdir())
    except OSError as e:
        logger.warning(f"[catchbox] scan_folder iterdir failed: {e}")
        return []

    # v4.11.10 (2026-04-25): 영상 사이드카 썸네일(.jpg 등) 숨김.
    skip_names = _sibling_thumb_skipset(entries)

    for entry in entries:
        name = entry.name
        if name.startswith("."):
            continue
        if name in skip_names:
            continue
        try:
            if entry.is_dir():
                item = _folder_item(source_root, entry)
                if item:
                    out.append(item)
            elif entry.is_file():
                item = _file_item(source.id, source_root, entry)
                if item:
                    out.append(item)
        except OSError:
            continue
    return out


def scan_flatten(source: Source) -> list[dict]:
    """folder_mode=0 — source 전체 재귀, (V4 부터) 모든 파일.

    ALL-FILES-UNLOCK V4:
      확장자 필터 제거. 숨김 파일/디렉토리만 제외.
    """
    source_root = Path(source.path)
    if not source_root.is_dir():
        return []

    out: list[dict] = []
    for root, dirs, files in os.walk(str(source_root)):
        # 숨김 디렉토리 스킵
        dirs[:] = [d for d in dirs if not d.startswith(".")]
        # v4.11.10 (2026-04-25): 현재 디렉토리의 영상 사이드카 썸네일 숨김.
        skip_names = _sibling_thumb_skipset(files)
        for fname in files:
            if fname.startswith("."):
                continue
            if fname in skip_names:
                continue
            abs_path = Path(root) / fname
            item = _file_item(source.id, source_root, abs_path)
            if item:
                out.append(item)
    return out


# ---------------------------------------------------------------------------
# V4 Home Feed — 빠른 근사 집계 (Phase 1: 속도 우선)
# ---------------------------------------------------------------------------

_HOME_FEED_LIMIT = 20   # 카테고리별 최대 건수
_HOME_FEED_SCAN_CAP = 500  # source 당 1-depth 스캔 상한 (속도 보호)


def _scan_source_root(sid: str, source_root: Path, cap: int,
                      all_files: list[dict]) -> int:
    """source root 1-depth 스캔. 수집 건수 반환."""
    count = 0
    try:
        for entry in source_root.iterdir():
            if count >= cap:
                break
            if entry.name.startswith("."):
                continue
            try:
                if entry.is_file():
                    item = _file_item(sid, source_root, entry)
                    if item:
                        item["source_id"] = sid
                        all_files.append(item)
                        count += 1
            except OSError:
                continue
    except OSError:
        pass
    return count


# 최근성 부스트 — CatchBox 기본 다운로드 영역과 모바일발신함의 최근 서브폴더까지 탐색
_PRIORITY_LABELS = {"영상", "음악", "모바일발신함"}
_PRIORITY_SUBDEPTH_CAP = 3        # 최근 서브폴더 최대 탐색 수
_PRIORITY_SUB_FILE_CAP = 50       # 서브폴더 당 파일 상한


def _scan_priority_subdirs(sid: str, source_root: Path,
                           all_files: list[dict]) -> None:
    """우선순위 source 의 최근 서브폴더 N 개를 추가 스캔 (2-depth 보강)."""
    subdirs: list[tuple[float, Path]] = []
    try:
        for entry in source_root.iterdir():
            if entry.name.startswith("."):
                continue
            try:
                if entry.is_dir():
                    subdirs.append((entry.stat().st_mtime, entry))
            except OSError:
                continue
    except OSError:
        return
    # mtime 내림차순으로 최근 N 개만
    subdirs.sort(key=lambda x: x[0], reverse=True)
    for _, sub in subdirs[:_PRIORITY_SUBDEPTH_CAP]:
        count = 0
        try:
            for entry in sub.iterdir():
                if count >= _PRIORITY_SUB_FILE_CAP:
                    break
                if entry.name.startswith("."):
                    continue
                try:
                    if entry.is_file():
                        item = _file_item(sid, source_root, entry)
                        if item:
                            item["source_id"] = sid
                            all_files.append(item)
                            count += 1
                except OSError:
                    continue
        except OSError:
            continue


def home_feed(sources: dict[str, "Source"]) -> dict:
    """전 source 를 합산해 V4 홈 뷰용 피드를 반환한다.

    empty_state, hero, recent_videos, recent_images, recent_audio, stats
    6개 키를 한 번에 집계한다.

    Phase 1 원칙: 정확도보다 속도 우선.
      - 각 source 의 root 1-depth 만 스캔 (재귀 X).
      - source 당 파일 수가 _HOME_FEED_SCAN_CAP 을 넘으면 잘라낸다.
      - 우선순위 source (영상/음악/모바일발신함)는 최근 서브폴더 추가 스캔.
      - 이렇게 수집한 부분 집합에서 category 별 mtime desc 상위 N 을 뽑는다.
      - stats 도 이 부분 집합 기반 근사치 (total 은 아님).
    """
    has_sources = len(sources) > 0
    all_files: list[dict] = []

    for sid, src in sources.items():
        source_root = Path(src.path)
        if not source_root.is_dir():
            continue
        # root 1-depth 스캔
        _scan_source_root(sid, source_root, _HOME_FEED_SCAN_CAP, all_files)
        # 우선순위 source 는 최근 서브폴더까지 추가 탐색
        if src.label in _PRIORITY_LABELS:
            _scan_priority_subdirs(sid, source_root, all_files)

    has_any = len(all_files) > 0

    # ── empty_stage ────────────────────────────────────────────────
    if not has_sources:
        empty_stage = "empty"
    elif not has_any:
        empty_stage = "no_content"
    else:
        empty_stage = "ready"
    # "connecting" 은 프런트/WS 가 폴더 추가 직후 ~ 첫 스캔 완료 전에 설정하는
    # transient 상태. 서버에서는 static 으로 판별 불가하므로 프런트가 heuristic 으로
    # 전이한다 (empty → connecting → no_content|ready).

    empty_state = {
        "has_sources": has_sources,
        "has_any_content": has_any,
        "empty_stage": empty_stage,
    }

    if not has_any:
        return {
            "ok": True,
            "empty_state": empty_state,
            "hero": None,
            "recent_videos": [],
            "recent_images": [],
            "recent_audio": [],
            "stats": {
                "total_sources": len(sources),
                "video_count": 0,
                "audio_count": 0,
                "image_count": 0,
                "other_count": 0,
                "total_size": 0,
            },
        }

    # ── 카테고리별 분류 + stats ────────────────────────────────────
    videos: list[dict] = []
    images: list[dict] = []
    audios: list[dict] = []
    v_cnt = a_cnt = i_cnt = o_cnt = 0
    total_sz = 0

    for f in all_files:
        cat = f.get("category", "other")
        sz = f.get("size") or 0
        total_sz += sz
        if cat == "video":
            v_cnt += 1
            videos.append(f)
        elif cat == "audio":
            a_cnt += 1
            audios.append(f)
        elif cat == "image":
            i_cnt += 1
            images.append(f)
        else:
            o_cnt += 1

    # mtime desc 정렬 + limit
    def _top(lst: list[dict], n: int = _HOME_FEED_LIMIT) -> list[dict]:
        lst.sort(key=lambda x: x.get("mtime", 0), reverse=True)
        return lst[:n]

    recent_videos = _top(videos)
    recent_images = _top(images)
    recent_audio = _top(audios)

    # ── hero — 최근 영상 1건 (없으면 최근 이미지, 그래도 없으면 None) ──
    hero = None
    hero_source = recent_videos or recent_images
    if hero_source:
        h = hero_source[0]
        # source_id 추가 (프런트 player 링크에 필요)
        hero = dict(h)
        # source label 도 추가
        src_obj = sources.get(h.get("source_id", h.get("_sid", "")))
        hero["source_label"] = src_obj.label if src_obj else ""

    stats = {
        "total_sources": len(sources),
        "video_count": v_cnt,
        "audio_count": a_cnt,
        "image_count": i_cnt,
        "other_count": o_cnt,
        "total_size": total_sz,
    }

    return {
        "ok": True,
        "empty_state": empty_state,
        "hero": hero,
        "recent_videos": recent_videos,
        "recent_images": recent_images,
        "recent_audio": recent_audio,
        "stats": stats,
    }


def build_breadcrumb(source: Source, rel: str) -> list[dict]:
    """source label 을 루트로 하는 breadcrumb."""
    rel = _normalize_rel(rel)
    crumbs = [{"label": source.label, "rel": ""}]
    if not rel:
        return crumbs
    accum = ""
    for seg in rel.split("/"):
        if not seg:
            continue
        accum = f"{accum}/{seg}" if accum else seg
        crumbs.append({"label": seg, "rel": accum})
    return crumbs


def paginate(items: list[dict], page: int, page_size: int) -> tuple[list[dict], bool]:
    """page 는 1-based."""
    if page_size <= 0:
        page_size = 200
    if page < 1:
        page = 1
    start = (page - 1) * page_size
    end = start + page_size
    sliced = items[start:end]
    has_more = end < len(items)
    return sliced, has_more


# ---------------------------------------------------------------------------
# ffmpeg 썸네일 생성 (블로킹, executor/worker 에서만 호출)
# ---------------------------------------------------------------------------


# ffmpeg / ffprobe 경로 탐지 — 번들 ffmpeg/bin/ + PATH fallback.
import shutil as _shutil_for_ffmpeg
from pathlib import Path as _PathForFfmpeg


def _find_bundled_binary(name: str) -> str | None:
    """프로젝트 루트의 ffmpeg/bin/<name>.exe 우선, 없으면 PATH 에서 찾음.

    Windows 빌드는 ffmpeg/bin/ffmpeg.exe 형태로 번들된다.
    개발/실행 시점의 작업 디렉토리에 따라 base_dir 가 달라지므로 두 후보 모두 검사.
    """
    # __file__ 기반 — backend/catchbox.py 의 상위가 프로젝트 루트
    here = _PathForFfmpeg(__file__).resolve().parent.parent
    exe_name = f"{name}.exe" if os.name == "nt" else name
    bundled = here / "ffmpeg" / "bin" / exe_name
    if bundled.exists():
        return str(bundled)
    flat = here / "ffmpeg" / exe_name
    if flat.exists():
        return str(flat)
    # 최후 fallback: PATH 검색
    found = _shutil_for_ffmpeg.which(name)
    return found


def _ffmpeg_path() -> str | None:
    """catchbox 내부 호환 wrapper — 번들 ffmpeg/bin/ffmpeg.exe 또는 PATH."""
    return _find_bundled_binary("ffmpeg")


def _ffprobe_path() -> str | None:
    """catchbox 내부 호환 wrapper — 번들 ffmpeg/bin/ffprobe.exe 또는 PATH."""
    return _find_bundled_binary("ffprobe")


# duration sanity upper bound: 7 days (604800s)
_MAX_SANE_DURATION = 7 * 24 * 60 * 60


# ---------------------------------------------------------------------------
# 썸네일 캐시 age-based prune (Phase 3 Axis 1-B)
# ---------------------------------------------------------------------------

# 지난 N일 동안 사용되지 않은 썸네일 캐시 파일은 제거한다.
# 사용 시 mtime 을 갱신(touch)하여 "최근 사용" 지표로 대체한다.
THUMB_MAX_AGE_DAYS = 30
THUMB_PRUNE_INTERVAL_S = 24 * 60 * 60      # 24h
THUMB_TOUCH_INTERVAL_S = 6 * 60 * 60       # 6h (write amplification 방지)

# 캐시 파일명은 sha1 hex(40) + ".jpg". 그 외는 prune 대상에서 보호.
# NOTE: thumb_cache_key() 를 sha1 이외로 바꾸면 이 정규식도 반드시 동기화할 것.
_THUMB_KEY_RE = re.compile(r"^[0-9a-f]{40}\.jpg$")


def _touch_thumb_if_stale(thumb_path: Path, now: float | None = None) -> None:
    """
    generated thumbnail cache file 의 mtime 을 현재 시각으로 갱신한다.
    단, 마지막 갱신이 THUMB_TOUCH_INTERVAL_S(6h) 이내면 no-op — 과도한 write 방지.

    주의: 반드시 ffmpeg 가 생성한 '캐시 파일' 에만 적용할 것.
    - sibling thumbnail (사용자 폴더 내 원본 이미지) 에는 절대 호출 금지
    - 사용자 원본 파일 mtime 을 건드리면 안 된다
    """
    try:
        if now is None:
            now = time.time()
        st = thumb_path.stat()
        if (now - st.st_mtime) < THUMB_TOUCH_INTERVAL_S:
            return
        os.utime(str(thumb_path), (now, now))
    except OSError:
        # stat/utime 실패는 조용히 무시 (prune 이 다음 주기에 처리)
        pass


def _probe_duration_seconds(video_path: Path, timeout: float = 2.0) -> float | None:
    """
    ffprobe 로 영상 길이(초)를 조회한다. 실패/타임아웃/비정상 값은 None.

    - NaN / inf / 음수 / 0 → None
    - 7일 초과(_MAX_SANE_DURATION) → None (메타데이터 오류로 간주)
    - timeout 기본 2.0s — 품질 향상용이므로 워커를 오래 점유하지 않는다.
    """
    ffprobe = _ffprobe_path()
    if not ffprobe:
        return None
    if not video_path.is_file():
        return None

    cmd = [
        ffprobe,
        "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=nw=1:nk=1",
        str(video_path),
    ]
    # 2026-05-13: BELOW_NORMAL_PRIORITY_CLASS — 사용자 UI 인터랙션 우선.
    #   CREATE_NO_WINDOW (0x08000000) + BELOW_NORMAL_PRIORITY_CLASS (0x00004000) = 0x08004000
    _BG_FLAGS = (0x08000000 | 0x00004000) if os.name == "nt" else 0
    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
            creationflags=_BG_FLAGS,
        )
    except subprocess.TimeoutExpired:
        logger.debug(f"[catchbox] ffprobe timeout: {video_path}")
        return None
    except Exception as e:
        logger.debug(f"[catchbox] ffprobe exec failed: {e}")
        return None

    if proc.returncode != 0:
        return None

    raw = (proc.stdout or b"").decode("utf-8", errors="ignore").strip()
    if not raw:
        return None
    try:
        dur = float(raw)
    except ValueError:
        return None

    if not math.isfinite(dur):
        return None
    if dur <= 0:
        return None
    if dur > _MAX_SANE_DURATION:
        logger.debug(f"[catchbox] ffprobe duration out of sane range: {dur} ({video_path})")
        return None
    return dur


# 2026-05-14 (FAST-SEEK v1.1): _file_item 이 manager 없이도 codec sidecar 조회 가능하도록
#   thumb_cache_dir 의 현재 경로를 export. CatchBoxManager.__init__ 에서 set.
_CATCHBOX_THUMB_DIR_LATEST: Optional[Path] = None


# 2026-05-14 (FAST-SEEK v1.1): ffmpeg stderr 에서 비디오 코덱 추출용 regex.
#   ffmpeg -loglevel info (또는 그 이상) 에서 출력하는 예:
#     Stream #0:0[0x1](und): Video: hevc (Main) (hvc1 / 0x31637668), ...
#     Stream #0:0(und): Video: h264 (High) (avc1 / 0x31637661), ...
#   첫 번째 그룹의 코덱 이름 (hevc, h264, vp9 ...) 만 추출.
_VIDEO_CODEC_RE = re.compile(
    r"Stream\s+#\d+:\d+(?:\[[^\]]+\])?(?:\([^)]*\))?\s*:\s*Video:\s*([a-zA-Z0-9_\-]+)",
    re.IGNORECASE,
)


def _parse_video_codec(stderr_text: str) -> Optional[str]:
    """ffmpeg stderr 에서 비디오 코덱 이름 추출 (소문자). 실패시 None."""
    if not stderr_text:
        return None
    m = _VIDEO_CODEC_RE.search(stderr_text)
    return m.group(1).lower() if m else None


def _codec_sidecar_path(thumb_path: Path) -> Path:
    """썸네일 jpg 옆에 두는 코덱 정보 텍스트 파일 경로 (예: abc.jpg.codec)."""
    return thumb_path.with_name(thumb_path.name + ".codec")


def _write_codec_sidecar(thumb_path: Path, codec: str) -> None:
    try:
        _codec_sidecar_path(thumb_path).write_text(codec, encoding="utf-8")
    except OSError:
        pass


def read_codec_sidecar(thumb_path: Path) -> Optional[str]:
    """썸네일 옆 .codec 파일에서 코덱 읽기. 없거나 실패하면 None."""
    sc = _codec_sidecar_path(thumb_path)
    try:
        if sc.is_file():
            return sc.read_text(encoding="utf-8").strip().lower() or None
    except OSError:
        pass
    return None


def _generate_thumbnail_blocking(video_path: Path, out_path: Path, timeout: float = 8.0) -> bool:
    """
    ffmpeg fast-seek 로 영상 1초 위치의 스틸컷을 생성한다.
    동기/블로킹 — 반드시 executor 또는 워커 스레드에서 호출할 것.

    2026-05-14 (FAST-SEEK v1.1): 썸네일 생성과 동시에 코덱 정보도 사이드카로 저장.
      cmd: ffmpeg -ss 00:00:01 -i video.mp4 -vframes 1 -q:v 2 thumb.jpg
      -ss 가 -i BEFORE 에 위치 → 컨테이너 레벨 즉시 점프 (~50ms, 디코더 워크 없음).
      stderr 를 fully capture → "Video: hevc" 같은 라인 파싱 → out_path.codec 사이드카 저장.
      프런트는 사이드카 코덱을 조회해 HEVC 등 비호환 코덱은 클릭 즉시 안내창 표시.
    """
    ffmpeg = _ffmpeg_path()
    if not ffmpeg:
        return False

    if not video_path.is_file():
        return False

    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        logger.warning(f"[catchbox] thumb dir create failed: {e}")
        return False

    tmp_path = out_path.with_name(out_path.name + ".tmp.jpg")
    _BG_FLAGS = (0x08000000 | 0x00004000) if os.name == "nt" else 0
    captured_codec: Optional[str] = None

    def _run(seek: str) -> bool:
        nonlocal captured_codec
        # 코덱 파싱을 위해 -loglevel 을 'info' 로 (error 면 Stream 라인 안 찍힘).
        # 단, ffmpeg 가 너무 시끄러우니 -hide_banner 는 유지.
        cmd = [
            ffmpeg,
            "-hide_banner",
            "-loglevel", "info",
            "-y",
            "-ss", seek,
            "-i", str(video_path),
            "-frames:v", "1",
            "-q:v", "2",
            str(tmp_path),
        ]
        try:
            proc = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                timeout=timeout,
                creationflags=_BG_FLAGS,
            )
            stderr_text = (proc.stderr or b"").decode("utf-8", errors="ignore")
            # 코덱 추출 (성공/실패 무관하게 정보가 있으면 캡쳐)
            if captured_codec is None:
                codec = _parse_video_codec(stderr_text)
                if codec:
                    captured_codec = codec
            if proc.returncode == 0 and tmp_path.is_file() and tmp_path.stat().st_size > 0:
                return True
            if stderr_text.strip():
                logger.debug(f"[catchbox] ffmpeg(ss={seek}) rc={proc.returncode} err={stderr_text.strip()[:200]}")
            return False
        except subprocess.TimeoutExpired:
            logger.warning(f"[catchbox] ffmpeg timeout ({timeout}s): {video_path.name}")
            return False
        except Exception as e:
            logger.warning(f"[catchbox] ffmpeg exec failed: {e}")
            return False

    # Stage 1: 1초 위치 (fast-seek). 대부분 영상 ~50ms 이내.
    ok = _run("00:00:01")
    # Stage 2: 1초 위치 실패 시 (영상이 1초 미만) → 0 위치 폴백.
    if not ok:
        ok = _run("0")

    if not ok:
        # 썸네일 생성은 실패했어도 코덱은 추출되었을 수 있음 → 사이드카만 저장.
        # (호환 안 되는 코덱 영상은 클릭 즉시 안내창에서 활용)
        if captured_codec:
            _write_codec_sidecar(out_path, captured_codec)
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        return False

    # tmp → final (원자적 교체)
    try:
        os.replace(str(tmp_path), str(out_path))
    except OSError as e:
        logger.warning(f"[catchbox] thumb replace failed: {e}")
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        return False

    # 코덱 사이드카 저장 (있으면)
    if captured_codec:
        _write_codec_sidecar(out_path, captured_codec)
    return True


def _generate_image_thumb_blocking(image_path: Path, out_path: Path) -> bool:
    """
    Pillow 로 이미지 썸네일 생성 (400px).
    동기/블로킹 — 반드시 executor 또는 워커 스레드에서 호출할 것.

    전략 (순서대로 시도):
      1) EXIF 내장 썸네일 추출 (DSLR JPG는 160×120~320×240 내장, 0ms)
      2) Pillow thumbnail() — 안전한 풀 디코딩 + 리사이즈
    """
    if not image_path.is_file():
        return False
    try:
        if image_path.stat().st_size == 0:
            return False
    except OSError:
        return False
    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError:
        return False

    tmp_path = out_path.with_name(out_path.name + ".tmp.jpg")
    target = IMAGE_THUMB_MAX_W  # 400

    try:
        from PIL import Image, ImageOps, ImageFile
        ImageFile.LOAD_TRUNCATED_IMAGES = True

        # ── Strategy 1: EXIF 내장 썸네일 (DSLR은 거의 항상 포함, 매우 빠름) ──
        try:
            import io
            with Image.open(str(image_path)) as img:
                exif = img.getexif()
                thumbdata = exif.get_thumbnail() if exif else None
                if thumbdata and len(thumbdata) > 1000:
                    thumb_img = Image.open(io.BytesIO(thumbdata))
                    if thumb_img.size[0] >= 160:
                        try:
                            thumb_img = ImageOps.exif_transpose(thumb_img)
                        except Exception:
                            pass
                        if thumb_img.mode != "RGB":
                            thumb_img = thumb_img.convert("RGB")
                        if thumb_img.size[0] > target:
                            thumb_img.thumbnail((target, target), Image.LANCZOS)
                        thumb_img.save(str(tmp_path), "JPEG", quality=82, optimize=True)
                        if tmp_path.is_file() and tmp_path.stat().st_size > 500:
                            os.replace(str(tmp_path), str(out_path))
                            return True
        except Exception:
            pass  # EXIF 실패 → Strategy 2로

        # ── Strategy 2: 안전한 풀 디코딩 + thumbnail ──
        # JPEG draft 모드: 대형 이미지를 축소 해상도로 디코딩 (4~8× 빠름)
        with Image.open(str(image_path)) as img:
            try:
                if img.format == "JPEG" and max(img.size) > target * 4:
                    img.draft("RGB", (target * 2, target * 2))
            except Exception:
                pass
            try:
                img = ImageOps.exif_transpose(img)
            except Exception:
                pass

            if img.mode not in ("RGB", "L"):
                img = img.convert("RGB")

            img.thumbnail((target, target), Image.LANCZOS)
            img.save(str(tmp_path), "JPEG", quality=78, optimize=False)

        if not tmp_path.is_file() or tmp_path.stat().st_size == 0:
            return False
        os.replace(str(tmp_path), str(out_path))
        return True

    except Exception as e:
        logger.debug(f"[catchbox] image thumb skip: {image_path.name} ({e})")
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        return False


def _extract_audio_cover_blocking(
    audio_path: Path, out_path: Path, timeout: float = 8.0
) -> bool:
    """
    오디오 파일(mp3/m4a/flac 등) 의 embedded cover art 를 추출해 `out_path` 에 저장.
    동기/블로킹 — executor/워커 전용.

    ffmpeg 는 mp3/flac 의 앨범 커버를 video 스트림(attached_pic) 으로 노출하므로
    `-an + -frames:v 1 + scale` 조합으로 첫 video 프레임(= cover) 을 jpeg 화.
    커버가 없는 파일은 ffmpeg 가 즉시 fail → False 반환.
    """
    ffmpeg = _ffmpeg_path()
    if not ffmpeg:
        return False
    if not audio_path.is_file():
        return False
    try:
        out_path.parent.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        logger.warning(f"[catchbox] audio cover dir create failed: {e}")
        return False

    tmp_path = out_path.with_name(out_path.name + ".tmp.jpg")
    # Raw Extraction: attached picture(video stream) 을 재인코딩 없이 그대로 복사.
    # scale / mjpeg / image2 제거 — 원본 cover bytes 를 그대로 jpeg 파일로 꺼낸다.
    cmd = [
        ffmpeg,
        "-hide_banner",
        "-loglevel", "error",
        "-y",
        "-i", str(audio_path),
        "-an",
        "-c:v", "copy",
        str(tmp_path),
    ]
    # 2026-05-14 (POST-ROLLBACK): audio cover 추출도 BELOW_NORMAL_PRIORITY 적용
    #   (영상 썸네일 경로와 일관성 — 사용자 UI 응답성 우선).
    _BG_FLAGS_COVER = (0x08000000 | 0x00004000) if os.name == "nt" else 0
    try:
        proc = subprocess.run(
            cmd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            timeout=timeout,
            creationflags=_BG_FLAGS_COVER,
        )
    except subprocess.TimeoutExpired:
        logger.warning(f"[catchbox] ffmpeg cover timeout: {audio_path}")
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        return False
    except Exception as e:
        logger.warning(f"[catchbox] ffmpeg cover exec failed: {e}")
        return False

    # rc==0 + 파일 존재 + 최소 크기 검사만 — JPEG SOI 검사는 폐기.
    # `-c:v copy` 경로에서 원본 cover 가 PNG 일 수 있는데, 브라우저는 확장자에
    # 상관없이 렌더링하므로 SOI 검사로 PNG 커버를 오탐 삭제하지 않는다.
    ok = proc.returncode == 0 and tmp_path.is_file()
    if ok:
        try:
            sz = tmp_path.stat().st_size
        except OSError:
            sz = 0
        if sz < 64:
            ok = False
    if not ok:
        err = (proc.stderr or b"").decode("utf-8", errors="ignore").strip()
        if err:
            logger.debug(f"[catchbox] ffmpeg cover rc={proc.returncode} err={err[:160]}")
        else:
            logger.debug(f"[catchbox] ffmpeg cover rc={proc.returncode} produced no valid jpeg for {audio_path.name}")
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        return False

    try:
        os.replace(str(tmp_path), str(out_path))
    except OSError as e:
        logger.warning(f"[catchbox] cover replace failed: {e}")
        try:
            if tmp_path.exists():
                tmp_path.unlink()
        except OSError:
            pass
        return False
    return True


# ---------------------------------------------------------------------------
# 썸네일 생성 큐 (asyncio, worker N개, 중복 enqueue 차단)
# ---------------------------------------------------------------------------


@dataclass
class _ThumbJob:
    source_id: str
    rel: str           # 이미 NFC/slash 정규화된 형태 — WS notify 와 프런트 data-rel 이 동일
    abs_path: Path
    key: str           # (source_id, rel_norm) 기반 dedupe 키
    kind: str = "video"  # "video" | "audio" | "image"


class ThumbnailQueue:
    """
    /api/catchbox/thumb 요청 miss 시 job 을 enqueue 하고, 1~2개 워커가
    executor 에서 ffmpeg 을 돌린 뒤 WS 이벤트로 프런트에 알린다.

    * 중복 enqueue 차단: `_pending` set((source_id, rel_norm))
    * ThumbLockManager 로 같은 파일의 ffmpeg 재실행 방지
    * 완료 시 `notify_cb(source_id, rel)` 호출 — api.py 에서 주입
    """

    def __init__(self, mgr: "CatchBoxManager", concurrency: int = 1):
        self.mgr = mgr
        self.concurrency = max(1, int(concurrency))
        self._queue: "asyncio.Queue[_ThumbJob]" = asyncio.Queue(maxsize=2048)
        self._pending_lock = threading.Lock()
        self._pending: set[str] = set()
        self._failed: dict[str, int] = {}     # 실패한 파일 키 → 실패 횟수 (3회 이상이면 영구 차단)
        self._failed_lock = threading.Lock()
        self._workers: list[asyncio.Task] = []
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._notify_cb: Optional[Callable[[str, str], Any]] = None
        self._started = False

    # ---- lifecycle ----

    def start(
        self,
        loop: asyncio.AbstractEventLoop,
        notify_cb: Optional[Callable[[str, str], Any]] = None,
    ) -> None:
        if self._started:
            return
        self._loop = loop
        self._notify_cb = notify_cb
        for i in range(self.concurrency):
            t = loop.create_task(self._worker(i))
            self._workers.append(t)
        self._started = True
        logger.info(f"[catchbox] ThumbnailQueue started (workers={self.concurrency})")

        # Phase 3 1-B: 썸네일 캐시 age-based prune 루프 kick-off
        # 중복 기동 방지는 _schedule_periodic_prune 내부에서 task guard 로 처리.
        try:
            self.mgr._schedule_periodic_prune(loop)
        except Exception:
            logger.exception("[catchbox] schedule_periodic_prune failed")

    # ---- enqueue ----

    @staticmethod
    def _make_key(source_id: str, rel: str) -> str:
        return f"{source_id}::{_normalize_rel(rel)}"

    def enqueue(self, source_id: str, rel: str, abs_path: Path, kind: str = "video") -> bool:
        """
        이미 대기/처리 중인 동일 키면 False 반환.
        큐가 꽉 찼거나 루프가 없으면 False.

        `rel` 은 _normalize_rel 로 NFC 정규화한 형태로 저장되어야 한다 —
        WS `catchbox_thumb_ready.rel` 과 프런트 `item.rel`/`data-rel` 이
        동일한 NFC 표기로 일치되어야 img.src 부분 갱신 selector 가 hit 된다.
        """
        if not self._started or self._loop is None:
            return False
        norm_rel = _normalize_rel(rel)
        key = self._make_key(source_id, norm_rel)
        # 3회 이상 실패한 파일은 재시도하지 않음
        with self._failed_lock:
            if self._failed.get(key, 0) >= 3:
                return False
        with self._pending_lock:
            if key in self._pending:
                return False
            self._pending.add(key)
        job = _ThumbJob(
            source_id=source_id,
            rel=norm_rel,
            abs_path=abs_path,
            key=key,
            kind=(kind if kind in ("video", "audio", "image") else "video"),
        )
        try:
            # put_nowait — 큐가 꽉 차면 pending 에서 제거 후 실패
            self._loop.call_soon_threadsafe(self._put_nowait_safe, job)
            return True
        except Exception as e:
            with self._pending_lock:
                self._pending.discard(key)
            logger.warning(f"[catchbox] enqueue dispatch failed: {e}")
            return False

    def _put_nowait_safe(self, job: _ThumbJob) -> None:
        try:
            self._queue.put_nowait(job)
        except asyncio.QueueFull:
            with self._pending_lock:
                self._pending.discard(job.key)
            logger.warning(f"[catchbox] thumb queue full, dropped: {job.rel}")

    # ---- worker ----

    async def _worker(self, worker_id: int) -> None:
        loop = asyncio.get_event_loop()
        while True:
            try:
                job = await self._queue.get()
            except asyncio.CancelledError:
                return
            try:
                # logger.debug(f"[catchbox] worker pick: {job.kind} {job.rel[:60]}")
                ok = await loop.run_in_executor(None, self._run_job, job)
                if not ok:
                    # 실패 카운터 증가 — 3회까지는 재시도 허용, 이후 영구 차단
                    with self._failed_lock:
                        self._failed[job.key] = self._failed.get(job.key, 0) + 1
                if ok and self._notify_cb is not None:
                    try:
                        result = self._notify_cb(job.source_id, job.rel)
                        if asyncio.iscoroutine(result):
                            await result
                    except Exception:
                        logger.exception("[catchbox] thumb notify_cb failed")
            except Exception:
                logger.exception(f"[catchbox] thumb worker {worker_id} error")
            finally:
                with self._pending_lock:
                    self._pending.discard(job.key)
                try:
                    self._queue.task_done()
                except ValueError:
                    pass
                # 2026-05-14 (FAST-SEEK v1.2): yield 200ms → 50ms.
                #   4 워커 병렬 환경에선 워커간 자동 분산되므로 짧아도 됨.
                #   BELOW_NORMAL_PRIORITY 가 UI 차단 방지.
                try:
                    await asyncio.sleep(0.05)
                except asyncio.CancelledError:
                    return

    def _run_job(self, job: _ThumbJob) -> bool:
        """executor 스레드에서 실행 — per-file lock + 캐시 재확인.

        2026-05-14 (FAST-SEEK v1.0): ffmpeg.exe 단일 바이너리 + fast-seek 기법.
          - image → PIL 400px 리사이즈
          - video → ffmpeg -ss 00:00:01 -i ... -vframes 1 -q:v 2 (~50ms)
          - audio → 비활성 (ffprobe 없이 cover art 추출 어려움 + 우선순위 낮음)
        """
        try:
            out_path = self.mgr.thumb_cache_path(job.source_id, job.abs_path)
        except Exception as e:
            logger.warning(f"[catchbox] thumb cache path failed: {e}")
            return False

        key = thumb_cache_key(job.abs_path)
        with self.mgr.thumb_locks.acquire(key):
            # lock 안에서 한 번 더 캐시 확인 (다른 요청이 먼저 생성했을 수 있음)
            if out_path.is_file() and out_path.stat().st_size > 0:
                return True
            if job.kind == "image":
                return _generate_image_thumb_blocking(job.abs_path, out_path)
            if job.kind == "video":
                return _generate_thumbnail_blocking(job.abs_path, out_path)
            # audio / other → 미지원
            return False


# ---------------------------------------------------------------------------
# 최상위 facade — api.py 에서 이걸 들고 다님
# ---------------------------------------------------------------------------


class CatchBoxManager:
    """SourceStore + UiStateStore + FlattenCache + ThumbLockManager 묶음."""

    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.sources = SourceStore(self.data_dir)
        self.shares = ShareStore(self.data_dir)
        self.ui = UiStateStore(self.data_dir)
        self.flatten_cache = FlattenCache()
        self.thumb_locks = ThumbLockManager()

        # 썸네일 캐시 폴더
        self.thumb_cache_dir = self.data_dir / "catchbox_thumbs"
        self.thumb_cache_dir.mkdir(parents=True, exist_ok=True)

        # 2026-05-14 (FAST-SEEK v1.1): 모듈 단일 인스턴스 가정.
        #   `_file_item` 이 manager 인스턴스 없이도 codec sidecar 를 조회할 수 있도록
        #   thumb_cache_dir 의 최신 경로를 모듈 변수에 export.
        global _CATCHBOX_THUMB_DIR_LATEST
        _CATCHBOX_THUMB_DIR_LATEST = self.thumb_cache_dir

        # Phase 2: 썸네일 생성 큐 — api.py 가 `_get_catchbox` 최초 init 시 start() 호출
        self.thumb_queue: ThumbnailQueue | None = None

        # Phase 3 3-D: 발신함 소스 경로 (api.py `_get_catchbox` 에서 주입)
        self.outbox_path: Path | None = None

        # Phase 3 1-B: age-based prune 상태
        # prune state 파일은 thumb_cache_dir 내부가 아닌 data_dir 루트에 둔다.
        # (thumb 디렉토리 내부에 두면 prune walk 가 자기 자신을 대상으로 보는 edge case 발생 가능)
        self._prune_state_file = self.data_dir / "catchbox_thumb_prune.json"
        self._prune_task: asyncio.Task | None = None
        self._prune_lock = threading.Lock()

    # ---- 기본 추천 폴더 자동 등록 (PC 측 초기 세팅) ----

    def ensure_default_sources(self, download_base: Path) -> list[Source]:
        """
        CatchBox 설치 직후 기본 폴더를 생성 + 자동 등록.

        Phase 6-U34 (2026-05-26): 폴더 이름 "모바일 수신함" → "받은파일함" (U28 정합).
          위치는 _사용자 save_path_default 와 무관하게_ ~/Downloads/CatchBox/받은파일함
          (mobile_transfer 의 _default_base + DEFAULT_INBOX_FOLDER_NAME) — 캐치박스 시스템
          inbox 라 사용자가 base 를 어디로 바꿔도 _고정 위치_ 유지.
          전 동작 (download_base / "모바일 수신함") 은 save_path_default 가 작업 디렉토리로
          잘못 설정된 케이스에 _v1\\모바일 수신함_ 같은 잘못된 위치 생성 버그 유발.

        호출은 멱등: 이미 등록된 path 는 무시. download_base 인자는 _하위 호환_ 위해 유지하되
        실제 사용 X.
        """
        from backend.mobile_transfer import _default_base, DEFAULT_INBOX_FOLDER_NAME
        inbox_path = _default_base() / DEFAULT_INBOX_FOLDER_NAME
        created: list[Source] = []
        candidates = [
            (DEFAULT_INBOX_FOLDER_NAME, inbox_path),
        ]
        for label, path in candidates:
            try:
                # 폴더가 없으면 먼저 생성 (설치 직후에는 비어있음)
                if not path.exists():
                    path.mkdir(parents=True, exist_ok=True)
                    logger.info(f"[catchbox] default folder created: {label} → {path}")
                if self.sources.find_by_path(str(path)):
                    continue
                src, was_created = self.sources.add(str(path), label=label, type_="folder")
                if was_created:
                    created.append(src)
                    logger.info(f"[catchbox] default source registered: {label} → {path}")
            except Exception as e:
                logger.warning(f"[catchbox] default source skip {label}: {e}")
        return created

    # ---- list 쿼리 ----

    def list_items(
        self,
        source_id: str,
        rel: str,
        view: str,
        sort_by: str,
        order: str,
        folder_mode: bool,
        page: int,
        page_size: int,
        focus_rel: str = "",
        focus_mode: bool = False,
    ) -> dict:
        """
        Phase 3 2-B: `focus_mode=True` 이고 `focus_rel` 매칭 hit 시에만 서버에서
        정렬 후 index 를 탐색해 `focus_page` 로 `page` override. 일반 lazy fetch
        (focus_mode=False) 는 절대 override 하지 않는다.
        """
        src = self.sources.get(source_id)
        if not src:
            raise KeyError(f"source not found: {source_id}")

        source_root = Path(src.path)
        if not source_root.is_dir():
            # source 경로가 사라진 경우 — 빈 결과로만 응답 (삭제는 별도 API)
            return {
                "ok": True,
                "source": {"id": src.id, "label": src.label},
                "breadcrumb": build_breadcrumb(src, ""),
                "view": view,
                "sort_by": sort_by,
                "order": order,
                "folder_mode": folder_mode,
                "items": [],
                "total": 0,
                "page": 1,
                "page_size": page_size,
                "has_more": False,
                "focus_index": None,
                "focus_page": None,
                "warning": "source path missing",
            }

        rel = _normalize_rel(rel)

        if folder_mode:
            items = scan_folder(src, rel)
        else:
            cached = self.flatten_cache.get(src.id, source_root)
            if cached is None:
                items = scan_flatten(src)
                self.flatten_cache.put(src.id, source_root, items)
            else:
                items = cached
            # flatten 모드에서는 breadcrumb 의 현재 rel 은 무의미
            rel = ""

        # ---- Phase 3 3-D: 발신함 소스의 루트 진입에서만 세션 폴더 display_name 주입 ----
        # 규칙:
        #   - folder_mode=True AND rel=="" AND _is_outbox_source(src) 일 때만
        #   - 원본 "name"/"rel" 은 절대 변경하지 않음 (추가-only 필드)
        #   - iterdir 얕은 요약만 수행 — rglob 금지
        is_outbox_root = (
            folder_mode
            and rel == ""
            and self._is_outbox_source(src)
        )
        if is_outbox_root:
            for it in items:
                if it.get("kind") != "folder":
                    continue
                try:
                    sub_abs = source_root / it.get("rel", "")
                    summary = _summarize_outbox_session(sub_abs)
                    it["display_name"] = _format_outbox_display_name(summary)
                except Exception:
                    continue

        items = _sort_items(items, sort_by, order)
        total = len(items)
        # 2026-05-15: 라이트박스가 streaming pagination 진행 중에도 전체 개수를
        # 처음부터 표시할 수 있도록 미디어(image+video) 개수만 따로 카운트.
        total_media = sum(
            1 for it in items
            if it.get("kind") == "file"
            and it.get("category") in ("image", "video")
        )

        # ---- Phase 3 2-B: focus_mode 기반 page override ------------------
        # 조건: focus_mode=True AND focus_rel != "" AND 매칭 hit
        # page 값 / 기본값 여부는 판정에 쓰지 않는다 — 오직 focus_mode 플래그로만 진입.
        focus_index: int | None = None
        focus_page: int | None = None
        effective_page = page
        if focus_mode and focus_rel:
            target = _normalize_rel(focus_rel)
            if target:
                for i, it in enumerate(items):
                    if it.get("rel") == target:
                        focus_index = i
                        if page_size <= 0:
                            focus_page = 1
                        else:
                            focus_page = (i // page_size) + 1
                        effective_page = focus_page
                        break
        # ------------------------------------------------------------------

        items_page, has_more = paginate(items, effective_page, page_size)

        response = {
            "ok": True,
            "source": {"id": src.id, "label": src.label},
            "breadcrumb": build_breadcrumb(src, rel),
            "view": view,
            "sort_by": sort_by,
            "order": order,
            "folder_mode": folder_mode,
            "items": items_page,
            "total": total,
            "total_media": total_media,   # 2026-05-15: 라이트박스 전체 카운터용
            "page": effective_page,
            "page_size": page_size,
            "has_more": has_more,
            "focus_index": focus_index,
            "focus_page": focus_page,
        }

        # Phase 3 3-D: 발신함 루트 진입에서만 클라이언트에 "첫 방문 추천 UI" 를 제안.
        # 서버는 저장 상태를 조회/갱신하지 않는다 — 적용 여부는 전적으로 클라이언트가 결정.
        if is_outbox_root:
            response["suggested_ui"] = {
                "view": "list",
                "sort_by": "time",
                "order": "desc",
                "folder_mode": True,
            }

        return response

    # ---- 수동 캐시 무효화 훅 ----

    def invalidate_for_path(self, abs_path: str) -> list[str]:
        """
        외부 이벤트(예: _send_paths_to_mobile 성공) 에서 호출.
        해당 경로가 속한 source 의 flatten 캐시를 즉시 제거한다.
        """
        hits = self.flatten_cache.invalidate_path(self.sources.list(), abs_path)
        if hits:
            logger.info(f"[catchbox] flatten cache invalidated for {abs_path} → {hits}")
        return hits

    def invalidate_all(self) -> None:
        self.flatten_cache.invalidate_all()

    # ---- Phase 3 3-D: 발신함 소스 판별 + path→(source,rel) 매핑 ----

    def _is_outbox_source(self, src: Source) -> bool:
        """
        라벨 정확 일치 + 경로 `resolve()` 일치 둘 다 True 일 때만 True.
        사용자가 동일 라벨을 다른 Custom Source 에 붙여도 false positive 방지.
        """
        if not src or src.label != "모바일발신함":
            return False
        if self.outbox_path is None:
            return False
        try:
            src_resolved = Path(src.path).resolve()
            expected = Path(self.outbox_path).resolve()
        except OSError:
            return False
        return src_resolved == expected

    def resolve_source_for_path(self, abs_path: str) -> tuple[Source, str] | None:
        """
        절대경로가 어떤 source 의 하위면 `(source, rel)` 반환. 아니면 None.
        `_send_paths_to_mobile` 이 session_dir 에 해당하는 source_id/rel 을
        찾아 WS 에 싣기 위해 사용.
        """
        try:
            target = Path(abs_path).resolve()
        except OSError:
            return None
        for s in self.sources.list():
            try:
                root = Path(s.path).resolve()
            except OSError:
                continue
            try:
                rel_path = target.relative_to(root)
            except ValueError:
                continue
            rel = str(rel_path).replace("\\", "/")
            if rel == ".":
                rel = ""
            return (s, _normalize_rel(rel))
        return None

    # ---- 썸네일 캐시 경로 ----

    def thumb_cache_path(self, source_id: str, video_path: Path) -> Path:
        """
        썸네일 캐시 파일 경로. source_id 로 한 번 더 나눠서 sweep/삭제가 쉽게 한다.
        파일명은 `thumb_cache_key(video_path)` 기반 sha1 → 원본 변경 시 자동 재생성.
        """
        key = thumb_cache_key(video_path)
        # 2글자 prefix 로 하위 디렉토리 나눠서 대량 저장 시 fs 스트레스 완화
        return self.thumb_cache_dir / source_id / key[:2] / f"{key}.jpg"

    # ---- 썸네일 해결 (비차단 lookup 전용) ----

    def lookup_thumbnail(self, source_id: str, video_path: Path) -> Path | None:
        """
        요청 응답 경로에서만 호출되는 **비차단** 조회.
          1) 동명 이미지(jpg/jpeg/png/webp)
          2) ffmpeg 캐시 파일 존재 시 반환
          3) 없으면 None — 라우터가 placeholder 반환 + 큐에 enqueue
        """
        sibling = find_sibling_thumbnail(video_path)
        if sibling:
            # sibling 은 사용자 원본 파일 — 절대 touch 금지
            return sibling
        try:
            cache_path = self.thumb_cache_path(source_id, video_path)
        except Exception:
            return None
        if cache_path.is_file() and cache_path.stat().st_size > 0:
            # Phase 3 1-B: generated cache hit 에 한해서만 mtime 갱신
            _touch_thumb_if_stale(cache_path)
            return cache_path
        return None

    def resolve_thumbnail(self, video_path: Path) -> Path | None:
        """
        과거 Phase 1 호환용. source_id 를 모르는 호출자를 위한 sibling-only lookup.
        Phase 2 의 라우트는 `lookup_thumbnail(source_id, ...)` 을 직접 사용해야 한다.
        """
        return find_sibling_thumbnail(video_path)

    # ---- 썸네일 캐시 GC (source 삭제 hook + 보조 orphan sweep) ----

    def cleanup_source_thumbs(self, source_id: str) -> int:
        """
        source 삭제 시 해당 source 의 캐시 디렉토리를 통째로 날린다.
        반환값: 실제로 제거한 파일 개수 (로깅/디버그용, rmtree 실패 시 0).
        """
        if not source_id:
            return 0
        target = self.thumb_cache_dir / source_id
        if not target.exists():
            return 0
        count = 0
        try:
            # 개수 집계는 best-effort
            for p in target.rglob("*"):
                if p.is_file():
                    count += 1
        except OSError:
            pass
        try:
            import shutil as _sh
            _sh.rmtree(str(target), ignore_errors=True)
            logger.info(f"[catchbox] thumb cache cleared: {source_id} ({count} files)")
        except Exception as e:
            logger.warning(f"[catchbox] cleanup_source_thumbs failed {source_id}: {e}")
            return 0
        return count

    def sweep_orphan_thumbs(self) -> list[str]:
        """
        보조 GC: `catchbox_thumbs/` 아래의 하위 폴더 중, 현재 등록된 source id 와
        매칭되지 않는 디렉토리를 모두 제거한다. (수동 삭제/JSON 편집으로 생긴 고아 방지)

        호출 시점은 호출자 재량. 싱글톤 init 시 1회만 돌려도 충분.
        """
        removed: list[str] = []
        try:
            if not self.thumb_cache_dir.is_dir():
                return removed
            valid_ids = {s.id for s in self.sources.list()}
            import shutil as _sh
            for child in self.thumb_cache_dir.iterdir():
                if not child.is_dir():
                    continue
                if child.name in valid_ids:
                    continue
                try:
                    _sh.rmtree(str(child), ignore_errors=True)
                    removed.append(child.name)
                except Exception as e:
                    logger.warning(f"[catchbox] sweep orphan {child.name} failed: {e}")
        except OSError as e:
            logger.warning(f"[catchbox] sweep_orphan_thumbs scan failed: {e}")
        if removed:
            logger.info(f"[catchbox] orphan thumb dirs removed: {removed}")
        return removed

    # ---- 썸네일 캐시 age-based prune (Phase 3 1-B) ----

    def _load_prune_state(self) -> dict:
        try:
            if not self._prune_state_file.is_file():
                return {}
            raw = self._prune_state_file.read_text(encoding="utf-8")
            data = json.loads(raw) if raw else {}
            return data if isinstance(data, dict) else {}
        except Exception as e:
            logger.debug(f"[catchbox] prune state load failed: {e}")
            return {}

    def _save_prune_state(self, state: dict) -> None:
        try:
            self._prune_state_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._prune_state_file.with_suffix(".json.tmp")
            tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(str(tmp), str(self._prune_state_file))
        except Exception as e:
            logger.debug(f"[catchbox] prune state save failed: {e}")

    def prune_aged_thumbs(self, max_age_days: int | None = None) -> dict:
        """
        thumb_cache_dir 하위의 generated cache 파일 중, 마지막 사용(mtime)이
        max_age_days 이전인 것을 삭제한다. 동기/블로킹 — executor 에서 호출할 것.

        보호 규칙:
        - `.tmp` 접미사 (ffmpeg 진행 중) → skip
        - `_THUMB_KEY_RE` 불일치 (사용자 파일/README 등) → skip
        - 디렉토리 / 심볼릭링크 → skip
        """
        with self._prune_lock:
            if max_age_days is None:
                max_age_days = THUMB_MAX_AGE_DAYS
            cutoff = time.time() - max(0, int(max_age_days)) * 86400

            scanned = 0
            deleted = 0
            kept = 0
            skipped = 0
            freed_bytes = 0

            try:
                if not self.thumb_cache_dir.is_dir():
                    return {
                        "scanned": 0, "deleted": 0, "kept": 0,
                        "skipped": 0, "freed_bytes": 0,
                    }
                # 2-depth walk: thumb_cache_dir / <source_id> / <2-char prefix> / <key>.jpg
                for root, _dirs, files in os.walk(str(self.thumb_cache_dir)):
                    for name in files:
                        scanned += 1
                        # `.tmp` 보호 (in-flight ffmpeg 쓰기)
                        if name.endswith(".tmp"):
                            skipped += 1
                            continue
                        # 파일명 패턴 검사 — 알 수 없는 파일 보호
                        if not _THUMB_KEY_RE.match(name):
                            skipped += 1
                            continue
                        fpath = Path(root) / name
                        try:
                            st = fpath.stat()
                        except OSError:
                            skipped += 1
                            continue
                        if st.st_mtime >= cutoff:
                            kept += 1
                            continue
                        size = st.st_size
                        try:
                            fpath.unlink()
                            deleted += 1
                            freed_bytes += size
                        except OSError as e:
                            logger.debug(f"[catchbox] prune unlink failed {fpath}: {e}")
                            skipped += 1
            except Exception as e:
                logger.warning(f"[catchbox] prune walk failed: {e}")

            result = {
                "scanned": scanned,
                "deleted": deleted,
                "kept": kept,
                "skipped": skipped,
                "freed_bytes": freed_bytes,
                "max_age_days": int(max_age_days),
                "ts": time.time(),
            }
            if deleted > 0:
                mb = freed_bytes / (1024 * 1024)
                logger.info(
                    f"[catchbox] thumb prune: deleted={deleted} kept={kept} "
                    f"skipped={skipped} freed={mb:.1f}MB (max_age={max_age_days}d)"
                )
            else:
                logger.debug(
                    f"[catchbox] thumb prune: scanned={scanned} kept={kept} "
                    f"skipped={skipped} (nothing to delete)"
                )

            # 상태 파일 업데이트
            state = self._load_prune_state()
            state["last_prune_ts"] = result["ts"]
            state["last_result"] = {
                k: result[k] for k in ("scanned", "deleted", "kept", "skipped", "freed_bytes", "max_age_days")
            }
            self._save_prune_state(state)

            return result

    def _schedule_periodic_prune(self, loop: asyncio.AbstractEventLoop) -> None:
        """
        백그라운드 prune 루프를 1개 기동한다. 중복 기동 방지 필수.
        ThumbnailQueue.start() 에서 호출된다.
        """
        # 필수: 이미 살아있는 task 가 있으면 재기동하지 않는다
        existing = self._prune_task
        if existing is not None and not existing.done():
            logger.debug("[catchbox] prune loop already running, skip re-schedule")
            return
        try:
            self._prune_task = loop.create_task(self._prune_loop())
            logger.info("[catchbox] thumb prune loop scheduled")
        except Exception:
            logger.exception("[catchbox] prune loop schedule failed")
            self._prune_task = None

    async def _prune_loop(self) -> None:
        """
        1) 시작 직후: 상태 파일의 last_prune_ts 가 INTERVAL/2 이상 오래됐으면 1회 실행
        2) 이후 INTERVAL(24h) 마다 반복
        모든 실제 prune 은 executor 에서 블로킹 수행.
        """
        loop = asyncio.get_event_loop()
        try:
            # startup 1회 판정
            try:
                state = self._load_prune_state()
                last_ts = float(state.get("last_prune_ts") or 0.0)
            except Exception:
                last_ts = 0.0
            now = time.time()
            stale_after = THUMB_PRUNE_INTERVAL_S / 2
            if (now - last_ts) >= stale_after:
                try:
                    await loop.run_in_executor(None, self.prune_aged_thumbs, None)
                except Exception:
                    logger.exception("[catchbox] startup prune failed")
            else:
                logger.debug(
                    f"[catchbox] startup prune skipped (last ran {int(now - last_ts)}s ago)"
                )

            # 주기 루프
            while True:
                try:
                    await asyncio.sleep(THUMB_PRUNE_INTERVAL_S)
                except asyncio.CancelledError:
                    return
                try:
                    await loop.run_in_executor(None, self.prune_aged_thumbs, None)
                except Exception:
                    logger.exception("[catchbox] periodic prune failed")
        except asyncio.CancelledError:
            return
        except Exception:
            logger.exception("[catchbox] prune loop terminated unexpectedly")
