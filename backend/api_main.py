"""
backend/api_main.py — v1 로컬 허브 API (/api/main/*).

게스트 공유(/api/v5/share/album/*, token+key 전제)와 달리, PC 주인이 자기
라이브러리를 보는 _로컬 전용_ API. token/key 없음. SQLite(hub_index)에서 읽음.

Phase B "photos 칸" (2026-06-01): GET /api/main/photos 만. (meta/thumb/stream/add 는 다음 칸들.)
   - 한 칸씩 원칙: 라우트 1개만 만들고 검증.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import subprocess
import threading
import time
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Request, Query, Body, UploadFile, File
from fastapi.responses import JSONResponse, FileResponse, Response, StreamingResponse

logger = logging.getLogger("catchbox.api_main")

router = APIRouter()

# 사이드바 메뉴 그룹 → 내부 type 리스트 (UI 매핑. 백엔드 type 은 불변).
#   📷사진=photo / 🎬영상=video / 🎵음악=audio / 📄문서=doc+other
TYPE_GROUPS = {
    "media": ["photo", "video"],   # 📷사진 = 사진+영상 (구글포토식, 같은 이벤트는 모여 있음)
    "photo": ["photo"],
    "video": ["video"],            # 🎬영상 = 영상만
    "audio": ["audio"],
    "doc": ["doc", "other"],
}


def _get_index(request: Request):
    """app_state 에 부착된 HubIndex 싱글톤 반환 (main.py lifespan 에서 set)."""
    state = request.app.state.app_state
    idx = getattr(state, "_hub_index", None)
    if idx is None:
        from backend.hub_index import get_hub_index
        idx = get_hub_index(state.data_dir)
        state._hub_index = idx
    return idx


_CACHE_INITED: set = set()   # data_dir별 1회 init(서브폴더 생성 + 레이아웃 마이그레이션)


def _hub_cache_dir(request: Request) -> Path:
    """썸네일 캐시 디렉토리 — 게스트 share_cache 와 _분리_ (data/hub_cache).
    🔴 2026-06-20 레이아웃 v2: 종류별 서브폴더 분리(개수=내 사진 보이나 검증 + 압축본 찾기).
      thumb/   = 작은 썸네일(사진 격자, {id}.jpg) → 개수=사진 수
      preview/ = 큰 썸네일(2048 프리뷰, {id}.pv2048.jpg)
      video/   = 영상 포스터({id}.poster.jpg, JPG)
      (HEIC변환·음악아트·실험·영상클립[videos/]은 기존 위치 유지)"""
    state = request.app.state.app_state
    d = Path(state.data_dir) / "hub_cache"
    if str(d) not in _CACHE_INITED:
        d.mkdir(parents=True, exist_ok=True)
        for sub in ("thumb", "preview", "video"):
            (d / sub).mkdir(exist_ok=True)
        _CACHE_INITED.add(str(d))
    return d


# ── 종류별 캐시 경로 (레이아웃 v2) ──────────────────────────────
def _thumb_path(cd: Path, iid, lossless: bool = False) -> Path:
    """작은 썸네일(사진 격자). thumb/{id}.jpg (PNG=.ll)."""
    return cd / "thumb" / f"{iid}{'.ll' if lossless else ''}.jpg"


def _preview_path(cd: Path, iid, lossless: bool = False) -> Path:
    """큰 썸네일(2048 프리뷰). preview/{id}.pv2048.jpg.
    🆕 2026-06-22 PNG(lossless)=WebP _무손실_(.pv2048.ll.webp) — 글씨/QR crisp(JPEG q92 뭉개짐·용량↑ 제거).
      ≤2048 은 축소 없이 원본해상도 무손실(=lossless 복사), >2048 만 2048 무손실 축소. 사진(JPG)은 그대로 JPEG."""
    if lossless:
        return cd / "preview" / f"{iid}.pv2048.ll.webp"
    return cd / "preview" / f"{iid}.pv2048.jpg"


def _video_poster_path(cd: Path, iid) -> Path:
    """영상 포스터(JPG). video/{id}.poster.jpg."""
    return cd / "video" / f"{iid}.poster.jpg"


import re as _re
_CACHE_GRID_RE = _re.compile(r"^(\d+)(?:\.ll)?\.jpg$")     # 격자 썸네일(사진): {id}.jpg / {id}.ll.jpg (2026-06-17 JPG 전환)
_CACHE_POSTER_RE = _re.compile(r"^(\d+)\.poster\.jpg$")    # 영상 포스터: video/{id}.poster.jpg (레이아웃 v2)


def _disconnected_render_filter(idx, cache_dir: Path):
    """🔴 2026-06-16: 외장하드 분리 시 _보여줄 수 있는_ 항목 판정 (빈칸 방지 + 카운트 정직화).
    반환 None(드라이브 전부 연결 = 필터 불필요) 또는 (disc_source_ids:set[int], cached_ids:set[str]).
      - disc = 지금 도달불가(분리)된 source id 들.
      - cached = 격자 썸네일/포스터 캐시가 _실제로_ 있는 항목 id (분리돼도 캐시로 감상 가능).
    → 분리된 드라이브 항목 중 캐시 없는 건 격자/카운트에서 숨김. C: 등 연결된 건 영향 0."""
    try:
        sources = idx.get_sources()
    except Exception:
        return None
    # 🆕 2026-06-21 분리 판정 = 마운트 글자 집합(디스크 안 찔러봄). 매 /list·/meta 호출 부담 0.
    from backend.hub_index import mounted_drive_letters
    mounted = mounted_drive_letters()
    disc = set()
    for s in sources:
        p = s.get("path") or ""
        if not p:
            continue
        drv = p[0].upper() if len(p) >= 2 and p[1] == ":" else None
        if drv and mounted is not None:
            if drv not in mounted:
                disc.add(s["id"])
        else:
            try:
                if not Path(p).is_dir():    # UNC 등 폴백
                    disc.add(s["id"])
            except Exception:
                pass
    if not disc:
        return None
    import os as _os
    cached = set()
    # 레이아웃 v2: 작은썸 = thumb/{id}.jpg, 영상 포스터 = video/{id}.poster.jpg.
    #   분리돼도 _작은썸/포스터 캐시가 있으면_ 격자에 보임(원본 위치 알려주기 — 사용자 외장하드 찾기).
    for sub, rex in (("thumb", _CACHE_GRID_RE), ("video", _CACHE_POSTER_RE)):
        try:
            with _os.scandir(cache_dir / sub) as it:
                for e in it:
                    m = rex.match(e.name)
                    if m:
                        cached.add(m.group(1))
        except Exception:
            pass
    return (disc, cached)


def _resolve_types(type_param: Optional[str]) -> Optional[list]:
    """?type= 파라미터를 내부 type 리스트로. 그룹명(doc→doc+other) 또는 단일 type."""
    if not type_param:
        return None
    if type_param in TYPE_GROUPS:
        return TYPE_GROUPS[type_param]
    return [type_param]


# 영상 native 재생 가능 코덱 (WebView2/브라우저). api_share_video._is_h264_compatible 과 동일 정의.
_NATIVE_VIDEO_CODECS = ("h264", "avc1", "vp8", "vp9")


def _needs_transcode(it: dict):
    """🔴 영상이 이 머신(WebView2)에서 변환 필요한지 _미리_ 판단 (vcodec 캐시 기반).
      True  = 알려진 비호환(hevc/h265 등) → 프론트가 곧바로 progressive 변환
      False = 알려진 호환(h264 계열)      → raw 네이티브 직결
      None  = vcodec 미상(아직 EXIF 백필 전) → 프론트가 raw-first 감지 폴백
    이렇게 미리 갈림길을 정해 '네이티브 돌려보고 안되면 전환'의 지연/검정 플래시를 없앰."""
    if it.get("type") != "video":
        return None
    vc = (it.get("vcodec") or "").lower()
    if not vc:
        return None
    return vc not in _NATIVE_VIDEO_CODECS


def _is_broken_photo(it: dict) -> bool:
    """🩹 2026-06-20: 손상/열 수 없는 사진 판정.
    type='photo' 인데 EXIF 1회 처리(exif_scanned=1) 후에도 width 가 NULL =
    PIL 이 디코딩 못 한 것 = 파일 손상(복사 중 에러 등)·비이미지. 격자/풀스크린에서
    빈칸·깨진 X박스 대신 '손상' placeholder 를 띄우는 신호. width 채워지면(다음 부팅
    재시도 성공) 자동으로 False → 회복. _원본은 절대 손대지 않음_."""
    return bool(it.get("type") == "photo"
                and it.get("width") is None
                and it.get("exif_scanned"))


def _item_to_dict(it: dict) -> dict:
    """DB row → 프론트용 아이템. URL 은 item_id 기반 (path 안 노출).
    ⚠️ id 는 정수 그대로 (프론트 비교 시 타입 통일은 어댑터 책임 — 2026-06-01 버그 교훈).
    thumb/stream URL 문자열만 박음 — 그 엔드포인트 자체는 _다음 칸_ 에서 구현.
    """
    iid = it["id"]
    return {
        "id": iid,
        "type": it["type"],
        "filename": it["filename"],
        "rel": it.get("rel", ""),
        "size": it.get("size", 0),
        "width": it.get("width"),
        "height": it.get("height"),
        "duration": it.get("duration"),
        "takenAt": it.get("taken_at"),
        "addedAt": it.get("added_at"),
        "isFavorite": bool(it.get("is_favorite", 0)),
        "sourceId": it.get("source_id"),
        "needsTranscode": _needs_transcode(it),   # True=hevc / False=h264 / None=미상
        "broken": _is_broken_photo(it),            # 🩹 손상/열 수 없는 사진 → placeholder
        "thumbUrl": f"/api/main/thumb?id={iid}",
        "previewUrl": f"/api/main/thumb?id={iid}&size=preview",
        "streamUrl": f"/api/main/stream?id={iid}",
        "downloadUrl": f"/api/main/stream?id={iid}&download=1",
    }


@router.get("/main/meta")
async def main_meta(request: Request):
    """사이드바 카운트용 라이브러리 통계.
    by_type(photo/video/audio/doc/other) → 사이드바 메뉴(사진/영상/음악/문서) 매핑.
    ⚠️ 문서 = doc + other 합산 (TYPE_GROUPS 규칙: 압축 등 기타도 📄문서 흡수).
    """
    idx = _get_index(request)
    try:
        st = idx.stats()
    except Exception as e:
        logger.error("main_meta stats failed: %s", e, exc_info=True)
        return JSONResponse({"ok": False, "error": "stats_failed"}, status_code=500)

    bt = dict(st.get("by_type", {}))
    total = st.get("total", 0)
    # 🔴 외장하드 분리 시: 그 드라이브의 _캐시 없는_ 항목은 카운트에서 제외(격자와 일치).
    #   C: 등 연결된 건 그대로 → "C 불변 / D 분리 시 캐시된 만큼" 일관성.
    _filt = _disconnected_render_filter(idx, _hub_cache_dir(request))
    if _filt:
        _disc, _cached = _filt
        for sid in _disc:
            try:
                for iid, typ in idx.item_id_type_for_source(sid):
                    if str(iid) not in _cached:
                        if typ in bt:
                            bt[typ] = max(0, bt[typ] - 1)
                        total = max(0, total - 1)
            except Exception:
                pass
    groups = {
        "photo": bt.get("photo", 0),
        "video": bt.get("video", 0),
        "audio": bt.get("audio", 0),
        "doc": bt.get("doc", 0) + bt.get("other", 0),   # 문서 = doc + 기타 흡수
    }
    return {
        "ok": True,
        "total": total,
        "groups": groups,               # 사이드바 사진/영상/음악/문서 카운트
        "favorites": st.get("favorites", 0),  # ⭐ 즐겨찾기
        "hidden": st.get("hidden", 0),        # 🗑 삭제함
        "sources": st.get("sources", 0),      # 📦 내 박스 개수
    }


@router.get("/main/places")
async def main_places(request: Request):
    """📍 장소 타일 — 지명별 사진수 + 표지. 역지오코딩 캐시(places) 기반."""
    idx = _get_index(request)
    try:
        rows = idx.places_summary()
    except Exception as e:
        logger.error("main_places failed: %s", e, exc_info=True)
        return JSONResponse({"ok": False, "error": "query_failed"}, status_code=500)
    places = [{
        "name": r["name"], "count": r["count"],
        "coverUrl": (f"/api/main/thumb?id={r['cover_item_id']}&size=preview"
                     if r.get("cover_item_id") else None),
    } for r in rows]
    try:
        pending = idx.count_pending_places()   # 아직 지명 정리 중인 장소 수
    except Exception:
        pending = 0
    return {"ok": True, "places": places, "pending": pending}


@router.get("/main/places-map")
async def main_places_map(request: Request):
    """place_key → 지명 맵 (격자 날짜헤더 라벨용)."""
    idx = _get_index(request)
    try:
        return {"ok": True, "map": idx.places_map()}
    except Exception:
        return {"ok": True, "map": {}}


@router.post("/main/upload")
async def main_upload(request: Request, files: list[UploadFile] = File(...)):
    """PC 온보딩/드래그앤드롭 업로드 — 파일을 받은파일함에 저장(사용자 _의도적_ 추가).
    🔴 파일만(폴더는 '폴더 선택'=경로참조). 동명 ' (n)'. 저장 후 프론트가 rescan. (2026-06-03)"""
    import shutil
    try:
        from backend.mobile_transfer import get_transfer_base   # 칸5-S-3: 설정 경로 반영
        inbox = Path(get_transfer_base("default"))
    except Exception:
        inbox = Path.home() / "Downloads" / "CatchBox" / "받은파일함"
    try:
        inbox.mkdir(parents=True, exist_ok=True)
    except Exception:
        return JSONResponse({"ok": False, "error": "no_inbox"}, status_code=500)

    saved = 0
    for uf in (files or []):
        name = Path(uf.filename or "file").name
        if not name:
            continue
        dst = inbox / name
        if dst.exists():
            stem, suf = dst.stem, dst.suffix
            n = 1
            while (inbox / f"{stem} ({n}){suf}").exists():
                n += 1
            dst = inbox / f"{stem} ({n}){suf}"
        try:
            def _write(src_file, dest):
                with open(dest, "wb") as out:
                    shutil.copyfileobj(src_file, out)
            await asyncio.to_thread(_write, uf.file, dst)
            saved += 1
        except Exception as e:
            logger.warning("[main] upload save failed %s: %s", name, e)
        finally:
            try:
                await uf.close()
            except Exception:
                pass
    return {"ok": True, "saved": saved}


def _copy_to_inbox_and_index(idx, p: Path):
    """🆕 2026-06-21 외부 파일을 받은파일함에 _복사 후 단일 upsert 인덱싱_. 반환 (item_dict, True).
    이미 같은 사본이 있으면 (그 item, False). open-file(사진/영상) + keep-file(담기) 공용."""
    import shutil, os as _os, time as _t
    from backend.hub_scan import classify, add_and_scan
    try:
        from backend.mobile_transfer import get_transfer_base
        inbox = Path(get_transfer_base("default"))
    except Exception:
        inbox = Path.home() / "Downloads" / "CatchBox" / "받은파일함"
    inbox.mkdir(parents=True, exist_ok=True)
    dst = inbox / p.name
    if dst.exists():
        try:    # 같은 크기 사본이 이미 있으면 재사용(중복 복사 방지)
            if dst.stat().st_size == p.stat().st_size:
                ex = idx.get_item_by_path(str(dst))
                if ex:
                    return ex, False
        except Exception:
            pass
        stem, suf = dst.stem, dst.suffix
        n = 1
        while (inbox / f"{stem} ({n}){suf}").exists():
            n += 1
        dst = inbox / f"{stem} ({n}){suf}"
    shutil.copy2(str(p), str(dst))

    def _under(child, parent: str) -> bool:
        try:
            Path(child).resolve().relative_to(Path(parent).resolve())
            return True
        except Exception:
            return False
    src_row = None
    for s in idx.get_sources():
        try:
            if str(Path(s["path"]).resolve()) == str(inbox.resolve()) or _under(inbox, s["path"]):
                src_row = s
                break
        except Exception:
            pass
    if src_row:
        root_str = str(Path(src_row["path"]))
        try:
            rel = _os.path.relpath(str(dst), root_str).replace("\\", "/")
        except ValueError:
            rel = dst.name
        st = dst.stat()
        ext = dst.suffix.lower()
        mtime = int(st.st_mtime)
        now = int(_t.time())
        item_id = idx.upsert_item(
            source_id=src_row["id"], path=str(Path(dst)), rel=rel,
            filename=dst.name, ext=ext, type=classify(ext, str(dst)),
            size=int(st.st_size), mtime=mtime, taken_at=mtime, added_at=now,
        )
        return idx.get_item(item_id), True
    # 소스 미등록(최초 1회) → 등록+스캔(받은함이 소스 목록에 없을 때만)
    add_and_scan(idx, str(inbox), label="받은파일함")
    return idx.get_item_by_path(str(dst)), True


@router.post("/main/open-file")
async def main_open_file(request: Request, payload: dict = Body(...)):
    """🔗 2026-06-18 파일연결/드롭 — 결국 _뷰어용 아이템_ 을 반환 → 프론트 window.cbxOpenFile 이 엶.
    🆕 2026-06-21 _뷰어 전용_ 원칙: 등록 소스 _안_=id 그대로 / 외부 문서=ephemeral(복사·인덱싱 0, 경로 뷰어)
       / 외부 사진·영상·오디오=받은파일함 복사+인덱싱(Phase 1 유지, Phase 2 전환 예정).
    🔒 loopback(127.0.0.1) 만 — 외부 게스트가 임의 path 못 열게."""
    client_host = (request.client.host if request.client else "") or ""
    if client_host not in ("127.0.0.1", "::1", "localhost"):
        return JSONResponse({"ok": False, "error": "loopback_only"}, status_code=403)
    raw = str((payload or {}).get("path") or "").strip().strip('"')
    p = Path(raw) if raw else None
    if not p or not p.is_file():
        return {"ok": False, "error": "not_a_file"}
    idx = _get_index(request)
    norm = str(p)

    # 이미 인덱싱된 파일(등록 소스 안) → id 기반 그대로 열기 (복사·재인덱싱 0).
    existing = await asyncio.to_thread(idx.get_item_by_path, norm)
    if existing:
        item = {
            "id": existing.get("id"),
            "type": existing.get("type"),
            "path": existing.get("path"),
            "filename": existing.get("name") or p.name,
        }
        return {"ok": True, "item": item, "copied": False}

    # 🆕 2026-06-21 미인덱싱(외부) = _뷰어 전용(ephemeral)_: 복사·인덱싱 0, 경로로 바로 열기.
    #   '받은파일함에 담기'(/main/keep-file) 누를 때만 정식 추가 → 사진정리 안 흐트러뜨림.
    #   문서/기타(Phase 1) + 사진/영상(Phase 2) 모두 ephemeral. 오디오만 복사(음악창은 id 기반 재생).
    from backend.hub_scan import classify
    ftype = classify(p.suffix.lower(), str(p))
    if ftype != "audio":
        item = {"ephemeral": True, "path": str(p), "type": ftype, "filename": p.name}
        logger.info("[open-file] %s -> ephemeral type=%s (no copy)", norm, ftype)
        return {"ok": True, "item": item, "copied": False, "ephemeral": True}

    # 외부 오디오 → 받은파일함 복사+인덱싱 (음악 플레이어 창이 id 로 재생)
    it, copied = await asyncio.to_thread(_copy_to_inbox_and_index, idx, p)
    if not it:
        return {"ok": False, "error": "index_failed"}
    item = {
        "id": it.get("id"),
        "type": it.get("type"),
        "path": it.get("path"),
        "filename": it.get("name") or Path(str(it.get("path") or "")).name,
    }
    logger.info("[open-file] %s -> id=%s type=%s copied=%s", norm, item["id"], item["type"], copied)
    return {"ok": True, "item": item, "copied": copied}


@router.get("/main/folder-images")
async def main_folder_images(request: Request, path: str = Query(...)):
    """🆕 2026-06-22 파일연결로 연 사진/영상의 _같은 폴더_ 형제 미디어 목록 — 폴더 뷰어식 연속 보기(다음/이전).
    🔒 loopback(127.0.0.1) 전용. scandir 로 폴더의 이미지/영상만 자연정렬(1,2,10). 인덱싱 불필요(경로 기반)."""
    client_host = (request.client.host if request.client else "") or ""
    if client_host not in ("127.0.0.1", "::1", "localhost"):
        return JSONResponse({"ok": False, "error": "loopback_only"}, status_code=403)
    try:
        import os as _os, re as _re2
        raw = str(path or "").strip().strip('"')
        folder = _os.path.dirname(raw)
        if not folder or not _os.path.isdir(folder):
            return {"ok": False, "error": "not_dir"}
        IMG = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp", ".heic", ".heif", ".tif", ".tiff", ".avif"}
        VID = {".mp4", ".mov", ".m4v", ".mkv", ".avi", ".webm", ".wmv", ".flv", ".3gp", ".mpg", ".mpeg", ".ts"}
        rows = []
        with _os.scandir(folder) as _it:
            for e in _it:
                try:
                    if not e.is_file():
                        continue
                    ext = _os.path.splitext(e.name)[1].lower()
                    t = "photo" if ext in IMG else ("video" if ext in VID else None)
                    if not t:
                        continue
                    rows.append({"path": e.path, "filename": e.name, "type": t})
                except Exception:
                    continue
        def _key(r):   # 자연 정렬 — 숫자/문자 혼합 안전(타입 태그로 비교 충돌 방지)
            return [(1, int(x)) if x.isdigit() else (0, x)
                    for x in _re2.split(r"(\d+)", r["filename"].lower())]
        rows.sort(key=_key)
        return {"ok": True, "items": rows, "folder": folder}
    except Exception:
        logger.debug("[folder-images] scan failed", exc_info=True)
        return {"ok": False, "error": "scan_failed"}


@router.post("/main/keep-file")
async def main_keep_file(request: Request, payload: dict = Body(...)):
    """🆕 2026-06-21 '받은파일함에 담기' — ephemeral(뷰어 전용)로 보던 외부 파일을 _그때_ 복사+인덱싱.
    🔒 loopback 전용."""
    client_host = (request.client.host if request.client else "") or ""
    if client_host not in ("127.0.0.1", "::1", "localhost"):
        return JSONResponse({"ok": False, "error": "loopback_only"}, status_code=403)
    raw = str((payload or {}).get("path") or "").strip().strip('"')
    p = Path(raw) if raw else None
    if not p or not p.is_file():
        return {"ok": False, "error": "not_a_file"}
    idx = _get_index(request)
    existing = await asyncio.to_thread(idx.get_item_by_path, str(p))
    if existing:
        return {"ok": True, "already": True, "name": p.name,
                "id": existing.get("id")}
    it, copied = await asyncio.to_thread(_copy_to_inbox_and_index, idx, p)
    if not it:
        return {"ok": False, "error": "keep_failed"}
    return {"ok": True, "name": it.get("name") or it.get("filename") or p.name,
            "id": it.get("id"), "copied": copied}


@router.get("/main/open-file-stream")
async def main_open_file_stream(request: Request, path: str = Query("")):
    """🆕 2026-06-21 외부(미인덱싱) 파일을 _경로로_ inline 서빙 — ephemeral 뷰어가 바이트를 읽어 렌더.
    PDF=iframe 내장 뷰어(inline), 그 외 문서=프론트가 fetch 후 client-side 렌더.
    🔒 loopback 전용 — 게스트/LAN 은 접근 불가(임의 디스크 파일 읽기 방지)."""
    client_host = (request.client.host if request.client else "") or ""
    if client_host not in ("127.0.0.1", "::1", "localhost"):
        return JSONResponse({"ok": False, "error": "loopback_only"}, status_code=403)
    raw = (path or "").strip().strip('"')
    if not raw:
        return JSONResponse({"ok": False, "error": "no_path"}, status_code=400)
    try:
        p = Path(raw)
        if not p.is_file():
            return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    except Exception:
        return JSONResponse({"ok": False, "error": "bad_path"}, status_code=400)
    from starlette.responses import FileResponse
    return FileResponse(str(p), content_disposition_type="inline")


# 🆕 2026-06-22 로컬 글꼴 열거 — HWP 편집기(rhwp-studio)의 '로컬 글꼴 감지'용. WebView2 는
#   window.queryLocalFonts(Local Font Access API)를 구현/허용하지 않아 빈 목록 → 편집기가 PC 폰트를
#   못 봄. HOP(Tauri)는 OS 에서 직접 폰트를 열거함 → 동일하게 _네이티브 GDI_ 로 설치 폰트를 나열해
#   편집기 iframe 에 queryLocalFonts 폴리필로 주입한다. 시스템 폰트는 OS 가 _이름으로_ 렌더하므로
#   메타데이터(family/style)만 반환(폰트 바이트 불필요).
_LOCAL_FONTS_CACHE = None


def _enumerate_system_fonts():
    import ctypes
    from ctypes import wintypes
    LF_FACESIZE = 32

    class LOGFONT(ctypes.Structure):
        _fields_ = [
            ("lfHeight", wintypes.LONG), ("lfWidth", wintypes.LONG),
            ("lfEscapement", wintypes.LONG), ("lfOrientation", wintypes.LONG),
            ("lfWeight", wintypes.LONG), ("lfItalic", ctypes.c_byte),
            ("lfUnderline", ctypes.c_byte), ("lfStrikeOut", ctypes.c_byte),
            ("lfCharSet", ctypes.c_byte), ("lfOutPrecision", ctypes.c_byte),
            ("lfClipPrecision", ctypes.c_byte), ("lfQuality", ctypes.c_byte),
            ("lfPitchAndFamily", ctypes.c_byte),
            ("lfFaceName", ctypes.c_wchar * LF_FACESIZE),
        ]

    class ENUMLOGFONTEX(ctypes.Structure):
        _fields_ = [
            ("elfLogFont", LOGFONT),
            ("elfFullName", ctypes.c_wchar * 64),
            ("elfStyle", ctypes.c_wchar * 32),
            ("elfScript", ctypes.c_wchar * 32),
        ]

    fams = {}
    FONTENUMPROC = ctypes.WINFUNCTYPE(
        ctypes.c_int, ctypes.POINTER(ENUMLOGFONTEX), ctypes.c_void_p,
        wintypes.DWORD, wintypes.LPARAM,
    )

    def _cb(lpelfe, lpntme, fonttype, lparam):
        try:
            if fonttype & 0x0001:    # RASTER_FONTTYPE — 비트맵 옛 폰트(System/Terminal 등) 제외
                return 1
            elf = lpelfe.contents
            if elf.elfLogFont.lfCharSet == 2:   # SYMBOL_CHARSET — 기호 폰트(Marlett/Wingdings 등) 제외
                return 1
            face = elf.elfLogFont.lfFaceName
            if face and not face.startswith("@") and face not in fams:  # '@' = 세로쓰기 변형 제외
                full = elf.elfFullName or face
                fams[face] = {
                    "family": face, "fullName": full,
                    "postscriptName": full, "style": elf.elfStyle or "normal",
                }
        except Exception:
            pass
        return 1

    gdi32 = ctypes.windll.gdi32
    user32 = ctypes.windll.user32
    hdc = user32.GetDC(0)
    try:
        lf = LOGFONT()
        lf.lfCharSet = 1          # DEFAULT_CHARSET → 모든 글자셋/패밀리 열거
        lf.lfFaceName = ""
        gdi32.EnumFontFamiliesExW(hdc, ctypes.byref(lf), FONTENUMPROC(_cb), 0, 0)
    finally:
        user32.ReleaseDC(0, hdc)
    return list(fams.values())


@router.get("/main/local-fonts")
def main_local_fonts(request: Request):
    """PC 설치 폰트 목록(HWP 편집기 로컬 글꼴 주입용). 🔒 loopback 전용."""
    client_host = (request.client.host if request.client else "") or ""
    if client_host not in ("127.0.0.1", "::1", "localhost"):
        return JSONResponse([], status_code=403)
    global _LOCAL_FONTS_CACHE
    if _LOCAL_FONTS_CACHE is None:
        try:
            _LOCAL_FONTS_CACHE = _enumerate_system_fonts()
            logger.info(f"[local-fonts] {len(_LOCAL_FONTS_CACHE)}개 시스템 폰트 열거")
        except Exception:
            logger.debug("[local-fonts] enumerate failed", exc_info=True)
            _LOCAL_FONTS_CACHE = []
    return _LOCAL_FONTS_CACHE


# 🔴 2026-06-13 P0-3: idle 게이트. 사용자가 스크롤/탐색 중(썸네일·목록 요청 빈발)이면 무거운
#   배치(썸네일 prewarm·영상/오디오 EXIF·HEVC 클립)를 양보·일시정지, 손 떼면(idle) 재개.
#   사진 EXIF(가볍고 정렬에 필수)는 idle 무관 계속. _serve_thumb·skeleton 핸들러가 활동 시각 갱신.
_UI_IDLE_SECONDS = 5.0   # 🔴 2026-06-18 10→5 (사용자: "사용중엔 굽기 멈춰"): 활동 후 5초만에 굽기 양보·재개


def _mark_ui_activity(state) -> None:
    try:
        state._last_ui_activity = time.monotonic()
    except Exception:
        pass
    # 🔵 굽기 동시성 idle 판정 — 활동 있으면 사용 중(2워커), 8초 무활동이면 idle(4워커).
    try:
        from backend import baking_power
        baking_power.mark_activity()
    except Exception:
        pass


def is_idle(state) -> bool:
    """최근 UI 활동(썸네일/목록 요청)이 _UI_IDLE_SECONDS 초 이상 없으면 idle=True(무거운 배치 OK)."""
    try:
        return (time.monotonic() - getattr(state, "_last_ui_activity", 0.0)) >= _UI_IDLE_SECONDS
    except Exception:
        return True


# 🔴 2026-06-16 (사용자 아이디어): 사용자가 _본_ 사진(격자 스크롤)의 2048 프리뷰를 _우선_ 굽기.
#   prewarm 은 added 순이라 멀리 스크롤한 화면은 한참 뒤 → 본 것 먼저 구워야 '썸네일 보이면 프리뷰 있다'
#   보장 + 오프라인 대비. 단일 워커(젠틀) + dedup. AVIF 인코딩이 GIL 풀어 스크롤 안 막음.
import concurrent.futures as _cf_pv
_PV_POOL = _cf_pv.ThreadPoolExecutor(max_workers=1, thread_name_prefix="cbx-pv")
_PV_INFLIGHT: set = set()
_PV_LOCK = threading.Lock()


def _kick_preview_bake(cache_dir: Path, it: dict) -> None:
    """격자 썸네일을 본 사진의 2048 프리뷰가 없으면 백그라운드 1워커로 굽기(논블로킹·dedup).
    🔴 2026-06-20 작은 썸네일 _최우선_: 작은 썸 전체 패스가 도는 동안엔 프리뷰 eager 굽기 _보류_.
      작은 썸이 _전부_ 깔린 뒤에만 프리뷰가 따라옴 → 외장하드 분리해도 작은 썸 누락 0(사용자 요청).
      (프리뷰는 풀스크린 _열 때_ on-demand 로도 생성되니 보류해도 감상 지장 없음.)"""
    try:
        if (it.get("type") != "photo"):
            return
        # 🆕 2026-06-22 로컬(C: 내부 드라이브) 비-HEIC = 풀스크린이 _원본_ 직접 → 2048 프리뷰 불필요(안 굽는다).
        #   외장(비-C:)=분리 대비 굽기 / HEIC=브라우저가 원본 못 열어 jpg 프리뷰 필요. 그 외 C: 사진은 스킵.
        #   (이 eager 굽기가 격자에 보이는 C: 스크린샷마다 .ll.jpg 를 양산하던 마지막 누수 경로.)
        try:
            import os as _osk
            _p = it.get("path") or ""
            _ext = (it.get("ext") or _osk.path.splitext(_p)[1] or "").lower().lstrip(".")
            _sd = (_osk.environ.get("SystemDrive", "C:") or "C:").upper()
            if _osk.path.splitdrive(_p)[0].upper() == _sd and _ext not in ("heic", "heif"):
                return
        except Exception:
            pass
        try:
            from backend import thumb_prewarm
            if thumb_prewarm.small_thumb_pass_active():
                return   # 작은 썸 굽는 중 → 프리뷰 양보(작은 썸 먼저 다 깔리게)
        except Exception:
            pass
        iid = it.get("id")
        with _PV_LOCK:
            if iid in _PV_INFLIGHT:
                return
            _PV_INFLIGHT.add(iid)
    except Exception:
        return

    def _job():
        try:
            from backend.api_share import _generate_thumb_and_preview
            abs_path = Path(it["path"])
            if not abs_path.is_file():
                return
            ext = (it.get("ext") or abs_path.suffix or "").lower().lstrip(".")
            lossless = (ext == "png")
            tp = _thumb_path(cache_dir, iid, lossless)
            pp = _preview_path(cache_dir, iid, lossless)
            if pp.is_file() and pp.stat().st_size > 0:
                return   # 이미 있음(prewarm/이전 클릭이 만듦)
            _generate_thumb_and_preview(abs_path, tp, pp, lossless)   # 400 은 이미 있으면 skip, 2048 만 생성
        except Exception:
            logger.debug("[pv] kick bake skip", exc_info=True)
        finally:
            with _PV_LOCK:
                _PV_INFLIGHT.discard(iid)
    try:
        _PV_POOL.submit(_job)
    except Exception:
        with _PV_LOCK:
            _PV_INFLIGHT.discard(iid)


def _kick_share_bake(request: Request, item_ids: list) -> None:
    """🆕 2026-06-22 공유박스 생성/추가 → 항목의 _게스트용 캐시_ 를 배경으로 미리 굽기.
    게스트는 원격이라 _내 원본에 접근 못 함_ → 프리뷰/포스터/클립이 _필수_. 그래서 **C: 항목도 굽는다**
    (로컬 굽기 폐지=Stage1 은 _내가 볼 때_ 원본 쓰는 용. 공유는 다름). 미리 구워두면 첫 게스트 즉시 +
    나중에 드라이브 분리돼도 게스트가 캐시로 계속 감상. 사진=2048 프리뷰(+작은썸) / 영상=포스터+5초 클립.
    이미 있으면 스킵(idempotent). on-demand 폴백도 있어 실패해도 치명적 아님. 저우선순위 단일 스레드."""
    try:
        ids = [int(i) for i in (item_ids or [])]
    except Exception:
        return
    if not ids:
        return
    idx = _get_index(request)
    cache_dir = _hub_cache_dir(request)
    _ast = request.app.state.app_state

    def _job():
        try:
            from backend.thumb_prewarm import _lower_this_thread
            _lower_this_thread()   # 전경(UI/감상) 양보
        except Exception:
            pass
        ff = {"p": None}
        def _ffmpeg():
            if ff["p"] is None:
                try:
                    from backend.api_share_video import _ffmpeg_paths
                    ff["p"] = _ffmpeg_paths()[0] or ""
                except Exception:
                    ff["p"] = ""
            return ff["p"]
        try:
            from backend.api_share import _generate_thumb_and_preview
            items = idx.query_items_by_ids(ids)
        except Exception:
            logger.debug("[share-bake] load failed", exc_info=True)
            return
        vdir = cache_dir / "videos"
        made = 0
        for it in items:
            if _ast.shutdown_event.is_set():
                break
            try:
                abs_path = Path(it["path"])
                if not abs_path.is_file():
                    continue   # 분리/이동 = 지금 못 구움(재연결 시 _maintenance 가 이어 처리)
                iid = it["id"]
                typ = it.get("type")
                if typ == "photo":
                    ext = (it.get("ext") or abs_path.suffix or "").lower().lstrip(".")
                    lossless = (ext == "png")
                    pp = _preview_path(cache_dir, iid, lossless)
                    if pp.is_file() and pp.stat().st_size > 0:
                        continue
                    tp = _thumb_path(cache_dir, iid, lossless)
                    _generate_thumb_and_preview(abs_path, tp, pp, lossless, which="both")  # 작은썸+2048(없는 것만)
                    made += 1
                elif typ == "video":
                    poster = _video_poster_path(cache_dir, iid)
                    clip = _hub_video_cache_path(vdir, abs_path, 5)
                    need_poster = not (poster.is_file() and poster.stat().st_size > 0)
                    need_clip = not (clip.is_file() and clip.stat().st_size > 0)
                    if not need_poster and not need_clip:
                        continue
                    fm = _ffmpeg()
                    if not fm:
                        continue
                    if need_poster:
                        from backend.api_share_video import _build_sprite
                        _build_sprite(fm, abs_path, poster, _clip_seek_sec(it.get("duration")), True)
                    if need_clip:
                        try:
                            vdir.mkdir(parents=True, exist_ok=True)
                        except Exception:
                            pass
                        pregen_preview_clip(vdir, fm, abs_path, 5, it.get("duration"))
                    made += 1
            except Exception:
                logger.debug("[share-bake] item skip", exc_info=True)
        if made:
            logger.info("[share-bake] 공유박스 게스트 캐시 %d개 생성(프리뷰/포스터/클립)", made)

    try:
        threading.Thread(target=_job, name="hub-share-bake", daemon=True).start()
    except Exception:
        logger.debug("[share-bake] thread start failed", exc_info=True)


def _folder_guard_reason(path) -> "str | None":
    """🔴 2026-06-13 A: 폴더 등록 가드. 차단 사유 문자열 반환(None=허용).
    시스템 드라이브 루트(C:\\) + 시스템/프로그램 폴더(Windows/Program Files(x86)/ProgramData/
    AppData/휴지통 등)는 사진 없이 수만~수십만 파일 → 통째 스캔 재앙(지인 C:\\ 통째등록 5시간 행).
    🔴 프로그램 폴더는 파일이 가장 많아 _그 하위까지_ 차단(필요하면 다운로드 등으로 복사해 쓰면 됨,
    사용자 결정 2026-06-13). 데이터 드라이브 루트(D:\\ 등)·일반 폴더는 허용. 원본 무접촉(path-only)."""
    import os as _os
    try:
        p = Path(path).resolve()
    except Exception:
        return None
    # 1) 드라이브 루트 — 시스템 드라이브(C:)면 차단, 데이터 드라이브(D: 등)는 허용.
    if p.parent == p:
        sysdrive = _os.environ.get("SystemDrive", "C:")
        return "drive_root" if _os.path.normcase(p.drive) == _os.path.normcase(sysdrive) else None
    # 2) 드라이브 루트 _직속_ 시스템/프로그램 폴더 + 그 _하위 전체_ (어느 드라이브든, 이름 기반).
    #    parts = ('C:\\', 'Program Files', 'App', ...) → parts[1] 이 시스템 이름이면 차단.
    _SYS_NAMES = {
        "windows", "windows.old", "program files", "program files (x86)",
        "programdata", "perflogs", "recovery", "$winreagent", "$sysreset",
        "msocache", "config.msi", "$recycle.bin", "system volume information",
    }
    parts = p.parts
    if len(parts) >= 2 and parts[1].lower() in _SYS_NAMES:
        return "system_folder"
    # 3) 사용자 AppData (앱 캐시·node_modules·설정 — 사진 없음, 파일 폭발).
    appdata = _os.path.normcase(_os.path.normpath(str(Path.home() / "AppData")))
    pn = _os.path.normcase(str(p))
    if pn == appdata or pn.startswith(appdata + _os.sep):
        return "system_folder"
    return None


@router.post("/main/drop-add")
async def main_drop_add(request: Request, paths: list = Body(..., embed=True)):
    """OS 드래그앤드롭 추가 (pywebview 가 추출한 _실제 경로_).
    🔴 폴더 _전용_ — 라이브러리 출처 등록(복사 0). (2026-06-05 사용자 결정 A)
       낱개 파일은 PC측 복사 0 원칙에 따라 _채팅 참조_(/pc-to-mobile/drop-paths)로 분리됨 →
       이 엔드포인트엔 폴더만 도달. 혹시 파일이 와도 복사하지 않고 건너뜀."""
    idx = _get_index(request)
    from backend.hub_scan import add_and_scan

    # 중첩/중복 폴더 검사 (/main/add-source 와 동일 규칙) — 조용히 넘어가지 않게 결과 집계.
    import os as _os
    try:
        from backend.mobile_transfer import DEFAULT_INBOX_FOLDER_NAME, DEFAULT_CHAT_FOLDER_NAME
        default_labels = {DEFAULT_INBOX_FOLDER_NAME, DEFAULT_CHAT_FOLDER_NAME}
    except Exception:
        default_labels = set()
    existing = idx.get_sources()

    folders = 0
    files = 0
    failed = 0
    dup = 0       # 이미 추가된 동일 폴더 (재스캔만)
    nested = 0    # 이미 추가된 폴더의 상위/하위 (스킵)
    blocked = 0   # 🔴 2026-06-13 A: C:\ 루트·시스템 폴더 (가드 차단)
    for raw in (paths or []):
        try:
            p = Path(str(raw))
        except Exception:
            failed += 1
            continue
        try:
            if p.is_dir():
                if _folder_guard_reason(str(p)):   # C:\ 루트·시스템 폴더 → 스킵 (스캔 재앙 방지)
                    blocked += 1
                    continue
                new_norm = _os.path.normcase(_os.path.normpath(str(p)))
                is_dup = False
                skip = False
                for s in existing:
                    ex = _os.path.normcase(_os.path.normpath(s.get("path") or ""))
                    if not ex:
                        continue
                    if new_norm == ex:
                        is_dup = True
                        break
                    if new_norm.startswith(ex + _os.sep):   # 이미 추가된 폴더의 하위
                        nested += 1
                        skip = True
                        break
                    if ex.startswith(new_norm + _os.sep):    # 이미 추가된 폴더의 상위
                        if s.get("label") in default_labels:
                            continue   # 기본소스(받은파일함 등) 부모는 허용
                        nested += 1
                        skip = True
                        break
                if skip:
                    continue
                # 🔴 2026-06-22 폴더 walk(add_and_scan)는 동기 무거운 작업 → to_thread 로 오프로드.
                #   안 그러면 큰 폴더 드롭 시 이벤트루프 블로킹 → 모든 API 멈춤(먹통 사고 원인).
                await asyncio.to_thread(add_and_scan, idx, str(p))
                if is_dup:
                    dup += 1
                else:
                    folders += 1
            elif p.is_file():
                # 낱개 파일은 복사하지 않음 — 채팅 참조로 분리 처리됨(상위 핸들러). 여기선 건너뜀.
                files += 1
            else:
                failed += 1
        except Exception as e:
            logger.warning("[drop-add] failed %s: %s", raw, e)
            failed += 1

    parts = []
    if folders:
        parts.append(f"폴더 {folders}개 추가")
    if dup:
        parts.append(f"{dup}개는 이미 추가된 폴더")
    if nested:
        parts.append(f"{nested}개는 이미 포함된 폴더")
    if blocked:
        parts.append(f"{blocked}개는 시스템 폴더라 제외(C:\\ 전체·Windows 등)")
    if failed:
        parts.append(f"{failed}개 실패")
    message = " · ".join(parts) if parts else "추가할 항목이 없어요"

    return {"ok": True, "folders": folders, "files": files,
            "dup": dup, "nested": nested, "blocked": blocked,
            "failed": failed, "message": message}


@router.post("/main/paste-image")
async def main_paste_image(request: Request):
    """클립보드 _이미지 비트맵_ 붙여넣기 (스크린샷·브라우저 이미지 등 — 파일경로 없음).
    채팅 폴더에 저장 → 인덱스 → 채팅 타임라인. (파일 붙여넣기는 CF_HDROP 경로참조; 이건
    원본 파일이 없어 _저장_ 함. 모바일→PC 도착과 동일하게 채팅 폴더에 실파일로 쌓임.) 2026-06-05"""
    idx = _get_index(request)
    data = await request.body()
    if not data:
        return JSONResponse({"ok": False, "error": "empty"}, status_code=400)
    ctype = (request.headers.get("content-type") or "image/png").split(";")[0].strip().lower()
    ext = {"image/png": "png", "image/jpeg": "jpg", "image/jpg": "jpg", "image/gif": "gif",
           "image/webp": "webp", "image/bmp": "bmp"}.get(ctype, "png")
    import time as _t
    import secrets as _secrets
    try:
        from backend.mobile_transfer import get_transfer_base
        chat_dir = Path(get_transfer_base("chat"))
    except Exception:
        chat_dir = Path.home() / "Downloads" / "CatchBox" / "채팅"
    try:
        chat_dir.mkdir(parents=True, exist_ok=True)
    except Exception:
        pass
    stamp = _t.strftime("%Y%m%d_%H%M%S")
    dst = chat_dir / f"붙여넣기_{stamp}.{ext}"
    while dst.exists():
        dst = chat_dir / f"붙여넣기_{stamp}_{_secrets.token_hex(2)}.{ext}"
    try:
        dst.write_bytes(data)
    except Exception:
        logger.exception("[paste-image] save failed")
        return JSONResponse({"ok": False, "error": "save_failed"}, status_code=500)
    try:
        from backend.hub_scan import add_and_scan
        await asyncio.to_thread(add_and_scan, idx, str(chat_dir))   # hub 표시 (동기 walk → to_thread)
    except Exception:
        pass
    try:
        from backend.api_catchlink import append_file_arrival, broadcast_new
        fd = {"name": dst.name, "size": len(data), "mime": ctype,
              "rel": dst.name, "local_path": str(dst.resolve())}
        msg = await append_file_arrival(origin="pc", files=[fd], total_size=len(data),
                                        upload_session_id="paste-" + _secrets.token_hex(6))
        if msg:
            await broadcast_new(msg)
    except Exception:
        logger.exception("[paste-image] catchlink append failed")
    return {"ok": True, "name": dst.name, "size": len(data)}


@router.get("/main/storage")
async def main_storage(request: Request):
    """저장 공간 — 타입별 개수/용량 + 받은파일함 드라이브 여유공간.
    🔴 캐치박스는 _내 PC 디스크_ 가 한계 → 대량 업로드 전 여유공간 인지(디스크 꽉참 방지).
    ⚠️ 폴더 '가져오기'는 경로참조라 용량 0 — 실제 디스크 쓰는 건 폰/게스트 업로드(받은파일함). (2026-06-03)"""
    idx = _get_index(request)
    try:
        st = idx.storage_stats()
    except Exception as e:
        logger.error("storage_stats failed: %s", e, exc_info=True)
        st = {}

    def g(t):
        v = st.get(t, {})
        return {"count": int(v.get("count", 0)), "bytes": int(v.get("bytes", 0))}

    photo, video, audio = g("photo"), g("video"), g("audio")
    doc = {"count": g("doc")["count"] + g("other")["count"],
           "bytes": g("doc")["bytes"] + g("other")["bytes"]}
    total = {"count": sum(g(t)["count"] for t in st),
             "bytes": sum(g(t)["bytes"] for t in st)}

    # 🔴 외장하드 분리 시: 그 드라이브의 _캐시 없는_ 항목은 카운트에서 제외(격자와 일치).
    #   C: 등 연결된 건 그대로. → "C 불변 / D 분리 시 캐시된 만큼" 일관성. (count 만 보정, bytes 는 모달용이라 유지)
    _filt = _disconnected_render_filter(idx, _hub_cache_dir(request))
    if _filt:
        _disc, _cached = _filt
        dec = {}
        for sid in _disc:
            try:
                for iid, typ in idx.item_id_type_for_source(sid):
                    if str(iid) not in _cached:
                        dec[typ] = dec.get(typ, 0) + 1
            except Exception:
                pass
        photo["count"] = max(0, photo["count"] - dec.get("photo", 0))
        video["count"] = max(0, video["count"] - dec.get("video", 0))
        audio["count"] = max(0, audio["count"] - dec.get("audio", 0))
        doc["count"] = max(0, doc["count"] - dec.get("doc", 0) - dec.get("other", 0))
        total["count"] = max(0, total["count"] - sum(dec.values()))

    # 받은파일함이 있는 드라이브의 여유공간 (업로드가 실제로 쓰는 곳)
    disk = None
    try:
        import shutil
        from backend.mobile_transfer import _default_base
        base = Path(_default_base())
        try:
            base.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        probe = base if base.exists() else Path.home()
        du = shutil.disk_usage(str(probe))
        disk = {"total": int(du.total), "used": int(du.used),
                "free": int(du.free), "path": str(base)}
    except Exception as e:
        logger.warning("disk_usage failed: %s", e)

    return {
        "ok": True,
        "groups": {"photo": photo, "video": video, "audio": audio, "doc": doc},
        "total": total,
        "disk": disk,
    }


@router.get("/main/photos")
async def main_photos(
    request: Request,
    type: Optional[str] = Query(None, description="photo|video|audio|doc 또는 raw type"),
    source: Optional[int] = Query(None, description="출처 박스 id"),
    favorite: bool = Query(False),
    view: Optional[str] = Query(None, description="trash=삭제함 / recent=최근추가"),
    place: Optional[str] = Query(None, description="📍장소(지명) 필터"),
    page: int = Query(1, ge=1),
    limit: int = Query(80, ge=1, le=500),
):
    """격자용 아이템 리스트. 사이드바/필터 → 쿼리 파라미터 매핑."""
    idx = _get_index(request)
    types = _resolve_types(type)
    only_hidden = (view == "trash")
    # 허브 기본 = 최근 추가순(added) — 넣으면/받으면 맨 위에 떠서 재스캔이 눈에 보임
    #   (2026-06-01 사용자 결정: 옛 '촬영일순' 기본을 뒤집음). 'taken'=촬영일순(D-4 타임라인 옵션).
    order = "taken" if view == "taken" else "added"
    offset = (page - 1) * limit

    try:
        items = idx.query_items(
            types=types, source_id=source, favorite=favorite,
            only_hidden=only_hidden, order=order, place_name=place,
            limit=limit + 1, offset=offset,   # +1 로 has_more 판정
        )
        has_more = len(items) > limit
        items = items[:limit]
        total = idx.count_items(types=types, source_id=source,
                                favorite=favorite, only_hidden=only_hidden, place_name=place)
    except Exception as e:
        logger.error("main_photos query failed: %s", e, exc_info=True)
        return JSONResponse({"ok": False, "error": "query_failed"}, status_code=500)

    return {
        "ok": True,
        "items": [_item_to_dict(it) for it in items],
        "page": page,
        "hasMore": has_more,
        "total": total,
    }


@router.get("/main/photo-skeleton")
async def main_photo_skeleton(
    request: Request,
    type: Optional[str] = Query(None),
    source: Optional[int] = Query(None),
    favorite: bool = Query(False),
    view: Optional[str] = Query(None),
    place: Optional[str] = Query(None, description="📍장소(지명) 필터"),
):
    """가상 타임라인 뼈대 — 현재 필터의 _전체_ 항목을 초경량으로(id/type/w/h/날짜/duration).
    프론트가 이걸로 날짜 섹션 높이를 미리 계산해 전체 스크롤 길이를 확정(연도 스크럽 점프용).
    썸네일은 id 기반이라 path 불필요 → 1만 장도 수백 KB."""
    try: _mark_ui_activity(request.app.state.app_state)   # P0-3: 탐색 활동 = idle 아님
    except Exception: pass
    idx = _get_index(request)
    types = _resolve_types(type)
    only_hidden = (view == "trash")
    order = "taken" if view == "taken" else "added"
    try:
        rows = idx.query_skeleton(types=types, source_id=source,
                                  favorite=favorite, only_hidden=only_hidden, order=order, place_name=place)
    except Exception as e:
        logger.error("photo_skeleton query failed: %s", e, exc_info=True)
        return JSONResponse({"ok": False, "error": "query_failed"}, status_code=500)
    # 🔴 외장하드 분리 시: 그 드라이브의 _캐시 없는_ 항목은 격자에서 숨김(빈칸 방지). 캐시된 건 계속 감상.
    _filt = _disconnected_render_filter(idx, _hub_cache_dir(request))
    _disc, _cached = _filt if _filt else (set(), set())
    # 🆕 2026-06-22 외장(비-C:) 소스 = 풀스크린에서 _프리뷰_ 사용(분리 대비·게스트). C:(시스템드라이브) =
    #   원본이 항상 있어 풀스크린이 _원본 직접_ → 프리뷰 on-demand 생성 0. (HEIC/영상은 프론트가 별도 판정)
    _ext_src = set()
    try:
        import os as _osk
        _sd = (_osk.environ.get("SystemDrive", "C:") or "C:").upper()
        for s in idx.get_sources():
            if _osk.path.splitdrive(s.get("path") or "")[0].upper() != _sd:
                _ext_src.add(s.get("id"))
    except Exception:
        logger.debug("[skeleton] ext-source calc skip", exc_info=True)
    items = []
    for r in rows:
        _src_disc = bool(_disc and r["source_id"] in _disc)   # 이 항목 소스가 분리됨?
        if _src_disc and str(r["id"]) not in _cached:
            continue                                          # 분리 + 캐시없음 = 숨김
        d = {
            "id": str(r["id"]), "type": r["type"],
            "w": r["width"] or 0, "h": r["height"] or 0,
            "t": r["ts"] or 0, "duration": r["duration"],
            "fav": bool(r["is_favorite"]),
            "nt": _needs_transcode({"type": r["type"], "vcodec": r["vcodec"]}),
            "pk": r["place_key"],
        }
        # 🔵 2026-06-20 분리된 외장하드 항목(캐시 있어 표시 중) — 영상은 'Clip' 배지 + 5초 클립만 재생.
        if _src_disc:
            d["disc"] = 1
        # 🆕 2026-06-22 외장 소스 항목 → 풀스크린 프리뷰 사용(C:는 플래그 없음=원본 직접). 드물게만(대부분 C:).
        if _ext_src and r["source_id"] in _ext_src:
            d["ext"] = 1
        # 출처 URL 은 _드물게만_ 존재 → 있을 때만 실어 스켈레톤 bloat 0 (대부분 NULL).
        su = r["src_url"] if "src_url" in r.keys() else None
        if su:
            d["u"] = su
        # 🆕 움짤(애니 GIF/WebP) — 있을 때만(드묾) → 배지 + hover 재생용.
        if ("is_animated" in r.keys()) and r["is_animated"]:
            d["anim"] = 1
        # 🩹 손상 사진(scan 후 width NULL) — 있을 때만 → 격자/풀스크린 placeholder.
        if r["type"] == "photo" and r["width"] is None and \
           ("exif_scanned" in r.keys()) and r["exif_scanned"]:
            d["b"] = 1
        items.append(d)
    return {"ok": True, "items": items, "total": len(items)}


@router.post("/main/open-url")
async def main_open_url(request: Request, url: str = Body(..., embed=True)):
    """이미지에 박힌 출처 URL(삼성 인터넷 웹캡처 등) 을 _기본 브라우저_ 로 연다.
    http(s) 만 허용(file://·javascript: 등 차단). webview 안이 아니라 시스템 브라우저로."""
    u = (url or "").strip()
    low = u.lower()
    if not (low.startswith("http://") or low.startswith("https://")):
        return JSONResponse({"ok": False, "error": "invalid_scheme"}, status_code=400)
    if len(u) > 2048:
        return JSONResponse({"ok": False, "error": "too_long"}, status_code=400)
    try:
        import webbrowser
        await asyncio.to_thread(webbrowser.open, u)
        return {"ok": True}
    except Exception as e:
        logger.debug("[open-url] failed: %s", e, exc_info=True)
        return JSONResponse({"ok": False, "error": "open_failed"}, status_code=500)


@router.get("/main/highlights")
async def main_highlights(
    request: Request,
    type: Optional[str] = Query(None),
    source: Optional[int] = Query(None),
    favorite: bool = Query(False),
    view: Optional[str] = Query(None),
):
    """월별 하이라이트 '스토리' — 메타데이터 휴리스틱 선별(ML 없음).
    반환: [{year, month, key, stories:[{id,title,coverIds,itemIds,count}]}].
    프론트가 월 구분선 아래 카드로 → 클릭 시 임시 공유링크 팝업."""
    idx = _get_index(request)
    types = _resolve_types(type)
    only_hidden = (view == "trash")
    order = "taken" if view == "taken" else "added"
    try:
        rows = idx.query_items(
            types=types, source_id=source, favorite=favorite,
            only_hidden=only_hidden, order=order, limit=200000, offset=0,
        )
        from backend import highlights as _hl
        groups = _hl.build_highlights(rows, mode=order)
    except Exception as e:
        logger.error("highlights build failed: %s", e, exc_info=True)
        return JSONResponse({"ok": False, "error": "highlights_failed"}, status_code=500)
    return {"ok": True, "groups": groups}


@router.get("/main/memories")
async def main_memories(request: Request):
    """🧠 최상단 회상 카드 — '몇 년 전 오늘' 등 (메타 휴리스틱, ML 없음, 2026-06-10).
    /main/highlights(월 divider용)와 _별도_. 반환 {ok, cards:[{id,type,title,coverIds,itemIds,count}]}.
    상세 플랜: 메모리 project_memories_redesign_v2."""
    idx = _get_index(request)
    try:
        from datetime import date as _date
        from backend import highlights as _hl
        rows = idx.query_items(types=["photo", "video"], order="taken",
                               limit=200000, offset=0)
        cards = _hl.build_memories(rows, today=_date.today())
    except Exception as e:
        logger.error("memories build failed: %s", e, exc_info=True)
        return JSONResponse({"ok": False, "error": "memories_failed"}, status_code=500)
    return {"ok": True, "cards": cards}


@router.get("/main/chat-video-info")
async def main_chat_video_info(request: Request, rel: str = Query(""), path: str = Query("")):
    """채팅(iframe) 영상 → hub item 매핑. PC 채팅에서 HEVC면 mpv 뷰어로 열기 위함.
    반환 {ok, id, needsTranscode}. rel(transfer_base 기준 상대) 또는 절대 path 중 하나."""
    idx = _get_index(request)
    # 후보 경로 모음 — 절대 path 우선, 없으면 transfer_base(default/chat) + rel.
    candidates = []
    if path:
        candidates.append(Path(path))
    if rel:
        try:
            from backend.mobile_transfer import get_transfer_base
            for kind in ("default", "chat"):
                candidates.append(Path(get_transfer_base(kind)) / rel)
        except Exception:
            pass
        candidates.append(Path(rel))   # rel 이 이미 절대/완전경로인 경우
    it = None
    matched_path = None
    for cand in candidates:
        try:
            it = idx.get_item_by_path(str(cand))
        except Exception:
            it = None
        if it:
            matched_path = cand
            break
    if not it or it.get("type") != "video":
        return {"ok": False, "error": "not_found"}
    nt = _needs_transcode(it)
    # 🔴 2026-06-07: vcodec 미상(예: v12 vcodec 리셋 후 미스캔)이면 파일을 직접 probe 해
    #   HEVC 여부를 즉시 판별 → PC 채팅 HEVC 영상이 mpv 로 승격 못 되고 <video>(소리만)로
    #   남던 회귀 fix. vcodec 가 채워지면 다음부터는 probe 없이 바로 판별.
    if nt is None and matched_path is not None:
        try:
            from backend.exif_backfill import extract_video_meta
            vc = ((extract_video_meta(matched_path) or {}).get("vcodec") or "").lower()
            if vc:
                nt = vc not in _NATIVE_VIDEO_CODECS
        except Exception:
            pass
    return {"ok": True, "id": it["id"], "needsTranscode": nt}


@router.get("/main/chat-thumb")
async def main_chat_thumb(request: Request, path: str = Query("")):
    """🔵 2026-06-07: 채팅 영상(인덱스에 없는 절대경로) 첫 프레임 포스터 — 채팅 즉시성.
    경로 해시로 캐시(한 번 만들면 다음부터 즉시). HEVC 포함 ffmpeg 가 디코드."""
    if not path:
        return JSONResponse({"ok": False, "error": "no_path"}, status_code=400)
    src = Path(path)
    if not src.is_file():
        return JSONResponse({"ok": False, "error": "missing"}, status_code=404)
    try:
        import hashlib
        from backend.api_share_video import _ffmpeg_paths, _build_sprite
        from backend.api_share import _serve_thumb_file
        ffmpeg, _ = _ffmpeg_paths()
        if not ffmpeg:
            return JSONResponse({"ok": False, "error": "no_ffmpeg"}, status_code=404)
        cache_dir = _hub_cache_dir(request)
        key = hashlib.sha1(str(src).encode("utf-8", "ignore")).hexdigest()[:16]
        poster = cache_dir / "video" / f"chat_{key}.poster.jpg"   # 영상 포스터 JPG (레이아웃 v2)
        if not poster.is_file():
            built = await asyncio.to_thread(_build_sprite, ffmpeg, src, poster, 1.0, False)  # on-demand=NORMAL (.jpg→mjpeg)
            if not built or not poster.is_file():
                return JSONResponse({"ok": False, "error": "poster_failed"}, status_code=404)
        return _serve_thumb_file(poster)
    except Exception as e:
        logger.debug("chat-thumb failed: %s", e, exc_info=True)
        return JSONResponse({"ok": False, "error": "error"}, status_code=404)


async def _serve_thumb(request: Request, it: dict, size: str, local: bool = True, w: int = 0, q: int = 0):
    """item 행 → 썸네일 응답 (사진/영상). /main 과 /box 게스트가 공유.
    원본 없으면 404 — 뷰어 철학 "원본 없으면 안 보여줌". 영상=ffmpeg 첫프레임 포스터.
    local=True(/main, PC 허브 디스크직결) → 큰 프리뷰 / False(/box 게스트·모바일) → 작은 프리뷰."""
    try: _mark_ui_activity(request.app.state.app_state)   # P0-3: 썸네일 요청 = 탐색 중(idle 아님)
    except Exception: pass
    iid = it["id"]
    abs_path = Path(it["path"])
    cache_dir = _hub_cache_dir(request)
    # 🆕 2026-06-21 분리 드라이브 항목이면 원본을 _찔러보지 않고_(is_file 생략) 캐시로 직행.
    #   썸네일 hot path 에서 disconnected D:\ 경로를 매번 접근 시도하던 것 제거("D:\\ 안 찾음").
    #   마운트 글자 부재 = 분리 → original 없음으로 간주 → 아래 캐시 폴백이 그림.
    from backend.hub_index import mounted_drive_letters as _mdl
    _mset = _mdl()
    _pstr = str(abs_path)
    _pdrv = _pstr[0].upper() if len(_pstr) >= 2 and _pstr[1] == ":" else None
    if _pdrv and _mset is not None and _pdrv not in _mset:
        original_exists = False
    else:
        original_exists = abs_path.is_file()
    # 🔴 2026-06-16 오프라인 감상: 원본 없어도(외장하드 분리/이동) _캐시된 썸네일/프리뷰_ 있으면 보여줌.
    #   옛 철학 "원본 없으면 404"를 뒤집음 — 외장하드를 PC 사진관처럼 늘 감상(차별점). 캐시도 없을 때만 404.

    # 영상 → 첫 프레임 포스터 (ffmpeg, 1초 지점, JPG). 검증된 _build_sprite 재사용.
    if it["type"] == "video":
        try:
            from backend.api_share import _serve_thumb_file
            poster = _video_poster_path(cache_dir, iid)   # video/{id}.poster.jpg (레이아웃 v2)
            # 🔴 캐시 히트 (2026-06-09): poster 이미 있으면 _ffmpeg 체크/생성 _전에_ 즉시 서빙.
            #   기존 버그: ① ffmpeg 게이트가 캐시히트보다 앞 → poster 있어도 ffmpeg 못 찾으면 404
            #   ② poster 있어도 무조건 _build_sprite 재생성 → 이미 존재 파일에 실패 → 404.
            #   prewarm 이 poster 를 다 구운 뒤 영상 썸네일이 전부 안 뜨던 원인. chat-thumb 과 동일 패턴.
            if poster.is_file() and poster.stat().st_size > 0:
                return _serve_thumb_file(poster)
            if not original_exists:
                return JSONResponse({"ok": False, "error": "missing"}, status_code=404)  # 원본·포스터캐시 둘 다 없음
            # poster 없을 때만 생성 (ffmpeg 필요).
            from backend.api_share_video import _ffmpeg_paths, _build_sprite
            ffmpeg, _ = _ffmpeg_paths()
            if not ffmpeg:
                return JSONResponse({"ok": False, "error": "no_ffmpeg"}, status_code=404)
            # 🔴 포스터 시점 = 클립 시작과 동일(_clip_seek_sec) → 라이브포토 정렬.
            #   3초 이하 짧은 영상도 클립(0초)과 포스터가 같은 프레임 (2026-06-10).
            #   to_thread — ffmpeg subprocess 가 이벤트 루프 막지 않게.
            # 🔴 2026-06-18 on-demand(사용자가 보는 영상) = NORMAL 우선순위 → 백그라운드 prewarm 과
            #   무관하게 즉시 생성(영상 페이지 타임아웃 해결). low_priority=False.
            built = await asyncio.to_thread(
                _build_sprite, ffmpeg, abs_path, poster, _clip_seek_sec(it.get("duration")), False)
            if built and poster.is_file():
                return _serve_thumb_file(poster)
            return JSONResponse({"ok": False, "error": "poster_failed"}, status_code=404)
        except Exception as e:
            logger.debug("video poster failed: %s", e, exc_info=True)
            return JSONResponse({"ok": False, "error": "poster_error"}, status_code=404)

    if it["type"] != "photo":
        return JSONResponse({"ok": False, "error": "no_thumb_for_type"}, status_code=404)

    from backend.api_share import (
        _generate_image_thumb, _thumb_webp_path,
        _serve_thumb_file, _IMAGE_THUMB_MAX_W, _IMAGE_PREVIEW_MAX_W,
    )
    base = _thumb_path(cache_dir, iid)         # 작은 썸네일 기준 경로 thumb/{id}.jpg (레이아웃 v2)
    is_preview = (size == "preview")
    # 🔴 Phase 2 (2026-06-05): PNG(스크린샷·그래픽) = WebP _무손실_ (쨍한 글씨/QR), 사진 = 손실.
    #   무손실은 별도 캐시명(.ll)으로 옛 손실 캐시와 분리 → 즉시 재생성.
    ext = (it.get("ext") or abs_path.suffix or "").lower().lstrip(".")
    lossless = (ext == "png")
    ll = ".ll" if lossless else ""
    use_lossless = lossless   # 🔧 q 실험에서 photo 분기가 override (preview 는 기본값 유지)
    force_quality = 0
    if is_preview:
        # 🔴 Phase 1-B (2026-06-05): 로컬/모바일 프리뷰 해상도 분리.
        #   로컬(PC 허브·디스크직결·대역폭0) = 큰 프리뷰(선명, 풀스크린서 원본 swap 의 placeholder).
        #   모바일/게스트(네트워크·데이터) = 작은 프리뷰(빠름·데이터 절약).
        #   🔴 2026-06-16 통일: hub·게스트(박스)·모바일 _전부 2048_ 단일 캐시(`{id}.pv2048.avif`).
        #   옛날엔 local=2048 / 게스트=1280 따로 → 굽기·디스크 2배 + 공유 시 HDD 없으면 게스트가
        #   1280 못 만듦. 한국=데이터/속도 최강이라 모바일도 2048 OK. local 파라미터는 프리뷰 크기엔 무관.
        target = _IMAGE_PREVIEW_MAX_W   # 2048 (api_share)
        cache_path = _preview_path(cache_dir, iid, use_lossless)   # preview/{id}.pv2048.jpg (레이아웃 v2)
    else:
        # 🔴 w(실험용 너비) 지정 시 그 크기로 — 미지정/범위밖이면 기본 400. 커스텀은 별도 캐시명.
        #   상한 8000 = 원본 해상도까지 허용(업스케일 X → 원본보다 크면 원본 크기). 샘플 비교용.
        if w and 200 <= w <= 8000:
            target = w
            cache_path = cache_dir / f"{iid}.w{target}.jpg"
        else:
            target = _IMAGE_THUMB_MAX_W
            cache_path = base   # thumb/{id}.jpg
        # 🔧 q(실험용 품질) — q<0=무손실 강제, q>0=손실품질(1~100), 0=기본(ext 로 결정).
        force_lossless = (q < 0)
        force_quality = (q if (q and 1 <= q <= 100) else 0)
        use_lossless = lossless or force_lossless
        if use_lossless:
            cache_path = cache_path.with_name(cache_path.stem + ".ll" + cache_path.suffix)
        elif force_quality:
            cache_path = cache_path.with_name(cache_path.stem + f".q{force_quality}" + cache_path.suffix)

    # 🔴 오프라인 감상: 원본 없으면(외장하드 분리) 캐시된 썸네일/프리뷰로 — 있으면 그걸로 감상.
    if not original_exists:
        if cache_path.is_file():
            return _serve_thumb_file(cache_path)
        # 🔴 2026-06-16: 풀스크린 프리뷰(.pv2048)가 미리 안 구워졌으면 _격자 썸네일이라도_ 서빙(검정 방지).
        thumb_fb = base   # thumb/{id}.jpg
        if thumb_fb.is_file():
            return _serve_thumb_file(thumb_fb)
        return JSONResponse({"ok": False, "error": "missing"}, status_code=404)
    # 🔴 to_thread — PIL 디코드/인코딩(특히 HEIC)이 동기라 이벤트 루프 막으면 전부 멈춤.
    ok = await asyncio.to_thread(_generate_image_thumb, abs_path, cache_path, target, use_lossless, force_quality)
    if not ok or not cache_path.is_file():
        return JSONResponse({"ok": False, "error": "thumb_failed"}, status_code=404)
    # 🔴 격자 썸네일(비-preview)을 _본_ 사진 = 2048 프리뷰도 백그라운드 우선 굽기(논블로킹).
    #   prewarm 보다 본 것 먼저 → '썸네일 보이면 프리뷰 있다' 보장 + 오프라인 대비. 로컬 hub 만.
    if (not is_preview) and local:
        _kick_preview_bake(cache_dir, it)
    return _serve_thumb_file(cache_path)


@router.get("/thumb-sample")
async def thumb_sample_page():
    """🔧 임시 — 썸네일 크기(400/600/800/1200/원본) 비교 샘플. 크롬에서 직접 열기. 검증 후 제거."""
    from fastapi.responses import FileResponse
    from pathlib import Path as _P
    p = _P(__file__).resolve().parent.parent / "homepage" / "thumb-sample.html"
    if not p.is_file():
        return JSONResponse({"ok": False, "error": "sample not found"}, status_code=404)
    return FileResponse(str(p), media_type="text/html")


@router.get("/thumb-quality")
async def thumb_quality_page():
    """🔧 임시 — 썸네일 품질(무손실/q90/q80) 비교. 크롬에서 직접 열기. 검증 후 제거."""
    from fastapi.responses import FileResponse
    from pathlib import Path as _P
    p = _P(__file__).resolve().parent.parent / "homepage" / "thumb-quality.html"
    if not p.is_file():
        return JSONResponse({"ok": False, "error": "sample not found"}, status_code=404)
    return FileResponse(str(p), media_type="text/html")


@router.get("/main/thumb")
async def main_thumb(request: Request, id: int = Query(...), size: str = Query(""),
                     w: int = Query(0, description="격자 썸네일 너비(px). 미지정=기본 400. 실험용(샘플)"),
                     q: int = Query(0, description="품질 — q>0: 손실품질(1~100), q<0: 무손실, 0: 기본. 실험용")):
    """on-demand 썸네일 (PC 주인). 사진만 생성. 영상=포스터. 그 외 404."""
    idx = _get_index(request)
    it = idx.get_item(id)
    if not it:
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    return await _serve_thumb(request, it, size, w=w, q=q)


@router.get("/main/stream")
async def main_stream(request: Request, id: int = Query(...), download: int = Query(0)):
    """원본 파일 스트림 (FileResponse — Range/sendfile 자동).
    이미지/영상/오디오/문서 모두. download=1 이면 attachment 로 다운로드.
    원본 없으면(이동/삭제/외장하드 분리) 404 — 뷰어 철학.

    🔴 2026-06-02 로컬 원본 inline 복원 (사용자 결정):
      게스트는 인터넷이라 원본이 무거웠지만, _로컬 허브는 디스크_ 라 원본도 즉시.
      → 풀스크린에서 _진짜 원본_ 을 보여준다 (PC 주인이 자기 사진 원본 못 보던 모순 해소).
      단 브라우저(WebView2/Chromium)가 inline 으로 _못 여는_ 포맷(HEIC 등)만
      풀해상도 webp 변환본으로 서빙. 그 외(jpg/png/webp/gif/bmp/avif)=원본 파일 그대로.
      download=1 은 _언제나_ raw 원본 (변환 없음).
    """
    try: _mark_ui_activity(request.app.state.app_state)   # 원본 감상 = 활동(prewarm 양보)
    except Exception: pass
    idx = _get_index(request)
    it = idx.get_item(id)
    if not it:
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    return await _serve_stream(request, it, download)


async def _serve_stream(request: Request, it: dict, download: int):
    """item 행 → 원본 스트림 응답. /main 과 /box 게스트가 공유.
    브라우저가 못 여는 inline 포맷(HEIC 등)은 풀해상도 webp 변환. download=1=raw 원본.
    영상 비호환 코덱(HEVC 등) inline = 프로그레시브 스트리밍 변환(_progressive_video_response)."""
    iid = it["id"]
    abs_path = Path(it["path"])
    if not abs_path.is_file():
        return JSONResponse({"ok": False, "error": "missing"}, status_code=404)

    # 인라인 이미지인데 브라우저가 못 여는 포맷 → 풀해상도 webp 변환본 (캐시).
    if not download and it.get("type") == "photo":
        ext = (it.get("ext") or abs_path.suffix or "").lower().lstrip(".")
        _NON_DISPLAYABLE = {"heic", "heif", "tif", "tiff"}
        if ext in _NON_DISPLAYABLE:
            from backend.api_share import _generate_image_thumb, _serve_thumb_file
            cache_dir = _hub_cache_dir(request)
            # target 크게 → thumbnail() 은 _축소만_ → 원본 해상도 유지(업스케일 X).
            full_path = cache_dir / f"{iid}.full.jpg"
            full_ok = await asyncio.to_thread(_generate_image_thumb, abs_path, full_path, 100000)
            if full_ok and full_path.is_file():
                return _serve_thumb_file(full_path)
            prev_path = cache_dir / f"{iid}.preview.jpg"
            prev_ok = await asyncio.to_thread(_generate_image_thumb, abs_path, prev_path, 1600)
            if prev_ok and prev_path.is_file():
                return _serve_thumb_file(prev_path)
            return JSONResponse({"ok": False, "error": "convert_failed"}, status_code=404)

    # 🔴 영상 = _기본 raw 직결_ (FileResponse, Range). 이 stream 라우트는 _절대_ 변환 안 함.
    #   변환이 필요한 경우(이 머신이 HEVC 등 디코드 불가)는 프론트가 '소리만(프레임 0)' 을 실측한
    #   뒤 _별도_ /main/transcode (progressive) 로 폴백함. 여기선 손대지 말 것 (raw 우선 규칙).

    fname = it.get("filename") or abs_path.name
    headers = {}
    if download:
        from urllib.parse import quote
        headers["Content-Disposition"] = f"attachment; filename*=UTF-8''{quote(fname)}"
    return FileResponse(
        str(abs_path),
        headers=headers,
        filename=(fname if download else None),
    )


# ---------------------------------------------------------------------------
# 🔴 영상 progressive 변환 폴백 (2026-06-05, 사용자 승인)
#   규칙: 재생은 _기본 raw 직결_. 이 변환은 "이 머신이 그 코덱(HEVC 등)을 디코드 못 하는"
#   게 프론트에서 실측된(소리만/프레임 0) 영상에만 _마지막 폴백_ 으로 호출됨.
#   전제: Edge/WebView2 는 MediaFoundation 경로라 OEM HEVC 확장 없으면 HEVC 디코드 불가
#         (제조사 미라이선스 노트북은 확장 설치도 거부) → 이 부류 머신은 변환이 유일한 길.
#
#   progressive = ffmpeg stdout 파이프(fragmented mp4)를 그대로 스트림. 본 부분만 변환:
#   클라가 천천히 소비하면 OS 파이프 backpressure 로 ffmpeg 도 천천히 인코딩 →
#   5초만 보고 넘기면 ~5초만 변환됨. 전체 선제 변환 X.
#
#   🔴 안전장치(지난 트라우마 원인 = 프로세스 쌓임·종료지연):
#     ① 동시 1개만 — 새 변환 시작 시 이전 ffmpeg 즉시 kill
#     ② 클라 연결 끊김(다른 영상/뒤로가기) → 제너레이터 finally 에서 kill
#     ③ 전송 중(arrival_in_progress)엔 변환 0
#     ④ 종료 시 _kill_hub_transcode() (main.py _shutdown_all 에서 호출)
# ---------------------------------------------------------------------------
_HUB_TC_LOCK = threading.Lock()
_HUB_TC: dict = {"proc": None}  # 현재 진행 중인 단일 progressive 변환 프로세스
_HUB_TC_SEQ: dict = {"n": 0}    # .part 파일 충돌 방지용 시퀀스


def _next_tc_seq() -> int:
    with _HUB_TC_LOCK:
        _HUB_TC_SEQ["n"] += 1
        return _HUB_TC_SEQ["n"]


def _hub_video_cache_path(cache_dir: Path, src: Path, clip_sec: int = 0) -> Path:
    """변환 캐시 경로 — 클립=경로 해시 / 풀변환=경로+mtime 해시.
    clip_sec>0 = hover/오프라인 미리보기 클립(360p, p360c<N>_), 0 = 풀스크린 전체(1080p, v1080_).
    🔴 2026-06-22 클립은 _경로만_ 해시(mtime 제외) — 외장하드 _분리 시 stat() 못 해도_ 동일 키로
       조회돼야 오프라인 클립이 재생됨(분리 대비가 클립의 존재 이유). 옛 구현은 mtime 포함이라,
       굽기(연결·mtime 있음) ↔ 조회(분리·mtime 없음) 키가 어긋나 캐시를 못 찾아 클립이 안 떴음.
       풀변환(v1080)은 원본 연결 상태에서만 쓰니 mtime 유지(원본 교체 시 자동 무효화).
    🔴 프리픽스에 해상도 포함 → 화질 정책 바꾸면 옛 캐시 자동 무효화."""
    is_clip = bool(clip_sec and clip_sec > 0)
    if is_clip:
        sig = str(src)                              # 경로만 → 분리돼도 동일 키(오프라인 클립 조회 가능)
    else:
        try:
            sig = f"{src}|{src.stat().st_mtime_ns}"  # 풀변환 = 경로+mtime(원본 연결 시에만 사용)
        except Exception:
            sig = str(src)
    h = hashlib.sha1(sig.encode("utf-8", "ignore")).hexdigest()[:16]
    prefix = f"p480c{int(clip_sec)}_" if is_clip else "v1080_"   # 🔴 2026-06-22 360p→480p (프리픽스 변경=옛 360p 자동 무효화)
    return cache_dir / f"{prefix}{h}.mp4"


def _kill_hub_transcode() -> None:
    """진행 중인 허브 변환 ffmpeg 즉시 종료 (있으면)."""
    with _HUB_TC_LOCK:
        proc = _HUB_TC.get("proc")
        _HUB_TC["proc"] = None
    if proc is not None and proc.poll() is None:
        try:
            proc.kill()
        except Exception:
            pass


def _hub_creation_flags() -> int:
    try:
        from backend.api_share_video import _creation_flags
        return _creation_flags()
    except Exception:
        return 0


# ── 미리보기 클립 _사전 생성_ (백그라운드) — hover 0초 대기용 ───────────────
#   480p 5초 클립을 미리 만들어 캐시. 옛 전체변환 pretranscode(폐기)와 달리 _경량_ +
#   낮은 우선순위 + 사용자 hover 변환(_HUB_TC)에 양보 + 종료 시 kill.
#   → 부팅 CPU 폭증·종료 지연 회피.
_PREGEN_LOCK = threading.Lock()
_PREGEN: dict = {"proc": None, "stop": False}
_BELOW_NORMAL = 0x00004000  # Windows BELOW_NORMAL_PRIORITY_CLASS


def _kill_pregen() -> None:
    """진행 중인 사전생성 ffmpeg 종료 + 정지 플래그 (종료 시 호출)."""
    with _PREGEN_LOCK:
        _PREGEN["stop"] = True
        proc = _PREGEN.get("proc")
        _PREGEN["proc"] = None
    if proc is not None and proc.poll() is None:
        try:
            proc.kill()
        except Exception:
            pass


def pregen_stopped() -> bool:
    return bool(_PREGEN.get("stop"))


def _clip_seek_sec(duration) -> float:
    """미리보기 클립 시작 지점 — 썸네일(1초)과 맞춤. 단 _짧은 영상은 0_ (1초 seek 시
    끝을 지나 빈 클립이 되어 '렉 걸린 듯' 깜빡임. 2026-06-06 버그)."""
    try:
        d = float(duration) if duration else 0.0
    except Exception:
        d = 0.0
    return 1.0 if d > 3.0 else 0.0


def pregen_preview_clip(cache_dir: Path, ffmpeg: str, src: Path, clip_sec: int = 5,
                        duration=None) -> bool:
    """src → 480p N초 미리보기 클립을 캐시에 _직접_ 생성 (사전 생성 전용, 스트림 아님).
    이미 있으면 skip. 단일슬롯(_HUB_TC) 안 건드림 → 사용자 hover 변환과 독립.
    낮은 우선순위로 실행, 종료 시 _kill_pregen 으로 즉시 중단."""
    if _PREGEN.get("stop"):
        return False
    dst = _hub_video_cache_path(cache_dir, src, clip_sec)
    if dst.is_file() and dst.stat().st_size > 0:
        return False
    tmp = dst.with_name(f"{dst.stem}.pregen{_next_tc_seq()}.part")
    ss = _clip_seek_sec(duration)
    # 🔴 2026-06-18 (사용자): _배경_ 클립 굽기 = 저우선순위(_BELOW_NORMAL)에 더해 _스레드 3 제한_ →
    #   16코어 중 3개만 써 전경(유튜브·작업·hover) 안 버벅임. (on-demand hover 변환은 제한 없음=빠름.)
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error", "-threads", "3"]
    if ss > 0:
        cmd += ["-ss", str(ss)]          # 썸네일(1초)과 시작 프레임 맞춤 (짧은 영상은 생략)
    cmd += [
        "-i", str(src),
        "-map", "0:v:0", "-map", "0:a:0?",
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "23",   # 🔴 2026-06-22 ultrafast→veryfast (노이즈↓, 풀스크린 화질)
        "-pix_fmt", "yuv420p", "-profile:v", "high", "-level", "4.1", "-tag:v", "avc1",
        "-c:a", "aac", "-b:a", "128k", "-sn", "-dn",
        "-r", "30",   # 30fps 캡 (속도·용량·CFR 정규화)
        "-vf", ("scale='min(iw,854)':'min(ih,480)':"   # 🔴 2026-06-22 360p→480p (분리/풀스크린 재생용)
                "force_original_aspect_ratio=decrease:force_divisible_by=2"),
        "-t", str(int(clip_sec)),
        # 🔴 on-demand(hover) 와 _동일_ fragmented 포맷 — 둘 다 같은 캐시라 재생 일관성(끊김 X).
        "-movflags", "frag_keyframe+empty_moov+default_base_moof", "-f", "mp4", str(tmp),
    ]
    proc = None
    try:
        proc = subprocess.Popen(
            cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=_hub_creation_flags() | _BELOW_NORMAL,
        )
        with _PREGEN_LOCK:
            if _PREGEN.get("stop"):
                proc.kill()
                return False
            _PREGEN["proc"] = proc
        rc = proc.wait(timeout=120)
        if rc == 0 and tmp.is_file() and tmp.stat().st_size > 0:
            tmp.replace(dst)
            return True
    except Exception:
        logger.debug("[preview] pregen one failed: %s", src.name, exc_info=True)
    finally:
        with _PREGEN_LOCK:
            if _PREGEN.get("proc") is proc:
                _PREGEN["proc"] = None
        try:
            tmp.unlink(missing_ok=True)
        except Exception:
            pass
    return False


def _start_hub_transcode(ffmpeg: str, src: Path, clip_sec: int = 0, duration=None):
    """이전 변환 kill 후, src → H.264 fragmented mp4 를 stdout 으로 내는 ffmpeg 시작.
    clip_sec>0 = 앞 N초만 인코딩(hover 미리보기 클립) → 빠르고 캐시 작음."""
    _kill_hub_transcode()  # ① 동시 1개만
    # 🔴 미리보기 클립 = 480p + veryfast (분리 시 풀스크린 재생 대비 노이즈↓) / 풀스크린 = 1080p + veryfast.
    #   QSV·VP9 실측 결과 libx264 가 가장 빠름. 4K 원본 화질은 "원본화질" 버튼(외부 플레이어)로.
    is_clip = bool(clip_sec and clip_sec > 0)
    preset = "veryfast"   # 🔴 2026-06-22 클립도 veryfast (ultrafast=노이즈 심함, 분리 풀스크린 재생 대비)
    max_w, max_h = (854, 480) if is_clip else (1920, 1080)   # 🔴 미리보기=480p(분리 풀스크린 재생용, hover도 무난)
    cmd = [ffmpeg, "-hide_banner", "-loglevel", "error"]
    if is_clip:
        ss = _clip_seek_sec(duration)   # 썸네일(1초)과 맞춤. 짧은 영상은 0 (빈 클립 방지)
        if ss > 0:
            cmd += ["-ss", str(ss)]
    cmd += [
        "-i", str(src),
        "-map", "0:v:0", "-map", "0:a:0?",
        "-c:v", "libx264", "-preset", preset, "-crf", "23",
        "-pix_fmt", "yuv420p", "-profile:v", "high", "-level", "4.1", "-tag:v", "avc1",
        "-c:a", "aac", "-b:a", "128k", "-sn", "-dn",
        "-r", "30",   # 🔴 30fps 캡 — 60fps 소스 절반 인코딩(빠름·작음) + VFR→CFR 정규화
        "-vf", (f"scale='min(iw,{max_w})':'min(ih,{max_h})':"
                f"force_original_aspect_ratio=decrease:force_divisible_by=2"),
    ]
    if is_clip:
        cmd += ["-t", str(int(clip_sec))]   # 앞 N초만 (hover 미리보기)
    cmd += [
        # fragmented mp4 = 끝(moov) 없이도 _처음부터_ 스트림 재생 가능 (faststart 는 seek 필요해 불가)
        "-movflags", "frag_keyframe+empty_moov+default_base_moof",
        "-f", "mp4", "pipe:1",
    ]
    proc = subprocess.Popen(
        cmd, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
        creationflags=_hub_creation_flags(), bufsize=0,
    )
    with _HUB_TC_LOCK:
        _HUB_TC["proc"] = proc
    return proc


async def _progressive_video_stream(ffmpeg: str, src: Path,
                                    cache_tmp: Optional[Path] = None,
                                    cache_final: Optional[Path] = None,
                                    clip_sec: int = 0, duration=None, state=None):
    """ffmpeg stdout 을 청크로 흘려보냄 + 동시에 cache_tmp 에 받아씀(tee).
    🔴 캐시 = 본 만큼만 받다가, ffmpeg 가 _끝까지 완주_(rc==0)했을 때만 cache_final 로 확정.
    전체 변환은 5초만 보고 끊기면 부분폐기(CPU 0). clip_sec>0(미리보기 클립)은 짧아 거의 항상 완주→캐시.
    클라 끊기면 finally 에서 kill (② 쌓임 방지)."""
    proc = await asyncio.to_thread(_start_hub_transcode, ffmpeg, src, clip_sec, duration)
    completed = False
    fh = None
    if cache_tmp is not None:
        try:
            fh = open(cache_tmp, "wb")
        except Exception:
            fh = None
    try:
        while True:
            chunk = await asyncio.to_thread(proc.stdout.read, 65536)
            if not chunk:
                break
            # 🔴 2026-06-16 먹통 fix: 스트리밍 = "감상 중"(활동) → prewarm(썸네일 ffmpeg/PIL)이
            #   재생 내내 양보. 단발 요청표시는 10초뿐이라 긴 풀스크린 변환은 중간에 prewarm 재개되어
            #   ffmpeg 동시 2개 → CPU/디스크 thrash(1분 먹통). 청크마다 갱신해 재생 동안 계속 멈춤.
            if state is not None:
                _mark_ui_activity(state)
            if fh is not None:
                try:
                    fh.write(chunk)
                except Exception:
                    pass
            yield chunk
        # stdout EOF — ffmpeg 종료됨. rc==0 이면 전체 변환 완주 = 캐시 확정 대상.
        try:
            rc = await asyncio.to_thread(proc.wait, 5)
        except Exception:
            rc = proc.poll()
        completed = (rc == 0)
    finally:
        with _HUB_TC_LOCK:
            if _HUB_TC.get("proc") is proc:
                _HUB_TC["proc"] = None
        if proc.poll() is None:
            try:
                proc.kill()
            except Exception:
                pass
        try:
            proc.stdout.close()
        except Exception:
            pass
        if fh is not None:
            try:
                fh.close()
            except Exception:
                pass
        # 완주했고 파일이 정상이면 캐시 확정, 아니면 부분파일 폐기.
        if cache_tmp is not None:
            try:
                if completed and cache_final is not None and cache_tmp.is_file() \
                        and cache_tmp.stat().st_size > 0:
                    cache_tmp.replace(cache_final)
                else:
                    cache_tmp.unlink(missing_ok=True)
            except Exception:
                pass


@router.get("/main/transcode")
async def main_transcode(request: Request, id: int = Query(...), clip: int = Query(0, ge=0, le=30)):
    """progressive H.264 변환. fullscreen(비호환 코덱) + 격자 hover 미리보기가 호출.
    clip>0 = 앞 N초만(긴 영상 hover 미리보기 클립, 별도 캐시). clip=0 = 전체.
    raw 우선 규칙: h264 는 이 라우트 거치지 말 것(프론트가 stream 으로 직결)."""
    # 🔴 영상 재생 요청 = 사용자 활동 → prewarm(썸네일 배치) 양보(먹통 fix, 스트림에서도 계속 갱신)
    _state = request.app.state.app_state
    try: _mark_ui_activity(_state)
    except Exception: pass
    # ③ 전송 중엔 변환 0 (허브 작업 규칙)
    try:
        from backend.api_mobile_chat import arrival_in_progress
        if arrival_in_progress(request.app.state.app_state):
            return JSONResponse({"ok": False, "error": "transfer_in_progress"}, status_code=503)
    except Exception:
        pass

    idx = _get_index(request)
    it = idx.get_item(id)
    if not it:
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    if it.get("type") != "video":
        return JSONResponse({"ok": False, "error": "not_video"}, status_code=400)
    src = Path(it["path"])

    # 🔴 2026-06-16: 미리보기 클립(clip>0) _캐시 히트면 원본 없어도_ 재생 (오프라인/게스트).
    #   캐시 경로는 src _경로_ 기반(파일 내용 X)이라 외장하드 분리돼도 계산·조회 가능.
    #   → src.is_file() 404 _전에_ 캐시 먼저 본다. 이미 구운 5초 클립은 분리 후에도 움직임.
    cache_tmp = cache_final = None
    if clip > 0:
        cache_dir = _hub_cache_dir(request) / "videos"
        try:
            cache_dir.mkdir(parents=True, exist_ok=True)
        except Exception:
            pass
        cache_final = _hub_video_cache_path(cache_dir, src, clip)
        if cache_final.is_file() and cache_final.stat().st_size > 0:
            return FileResponse(
                str(cache_final),
                media_type="video/mp4",
                headers={"Accept-Ranges": "bytes",
                         "Cache-Control": "private, max-age=86400",
                         "X-CatchBox-Transcode": "clip"},
            )

    # 여기부턴 _생성_ 필요 → 원본 있어야 함. (오프라인인데 클립 캐시도 없으면 여기서 404)
    if not src.is_file():
        return JSONResponse({"ok": False, "error": "missing"}, status_code=404)

    from backend.api_share_video import _ffmpeg_paths
    ffmpeg, _ = _ffmpeg_paths()
    if not ffmpeg:
        return JSONResponse({"ok": False, "error": "no_ffmpeg"}, status_code=503)

    if clip > 0 and cache_final is not None:
        cache_tmp = cache_final.with_name(f"{cache_final.stem}.{_next_tc_seq()}.part")

    return StreamingResponse(
        _progressive_video_stream(ffmpeg, src, cache_tmp, cache_final, clip,
                                  it.get("duration"), state=_state),
        media_type="video/mp4",
        headers={"Cache-Control": "no-store", "X-CatchBox-Transcode": "progressive"},
    )


@router.post("/main/play-native")
async def main_play_native(request: Request, id: int = Body(None, embed=True),
                           rect: list = Body(None, embed=True),
                           path: str = Body("", embed=True)):
    """🔴 영상 클릭 → libmpv(인프로세스)로 캐치박스 창 _rect 영역_ 에 임베드 재생.
    rect=[x,y,w,h] 물리px (영상 영역 = 컨트롤바 위). mpv=GPU 하드웨어 디코드, 변환 0.
    id = hub 아이템 / path = 인덱스에 없는 절대경로(채팅 영상 등) 직접 재생.
    played=False (libmpv 없음/실패) → 프론트가 기존 transcode 폴백."""
    rot = 0
    if path:
        # 🔵 2026-06-07: 채팅 영상 등 인덱스에 없는 파일 — 절대경로 직접 재생(PC 채팅 전부 mpv).
        src = Path(path)
    else:
        idx = _get_index(request)
        it = idx.get_item(id) if id is not None else None
        if not it:
            return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
        if it.get("type") != "video":
            return JSONResponse({"ok": False, "error": "not_video"}, status_code=400)
        src = Path(it["path"])
        rot = int(it.get("rotation") or 0)
    if not src.is_file():
        return JSONResponse({"ok": False, "error": "missing"}, status_code=404)
    try:
        from backend import native_player
        ok = await asyncio.to_thread(native_player.play, str(src), rect, rot)
    except Exception:
        logger.debug("[mpv] play-native error", exc_info=True)
        ok = False
    return {"ok": True, "played": bool(ok)}


@router.post("/main/player-rotate")
async def main_player_rotate(request: Request, id: int = Body(..., embed=True)):
    """영상 +90° 회전 → 새 델타를 DB에 저장(영상마다 기억, 다음에 열어도 유지). 반환 {rotation}."""
    idx = _get_index(request)
    try:
        from backend import native_player
        new = await asyncio.to_thread(native_player.rotate_step, 90)
        try:
            idx.set_rotation(id, new)
        except Exception:
            logger.debug("[mpv] set_rotation skip", exc_info=True)
        return {"ok": True, "rotation": new}
    except Exception:
        logger.debug("[mpv] player-rotate error", exc_info=True)
        return {"ok": False}


@router.post("/main/player-cmd")
async def main_player_cmd(request: Request, action: str = Body(..., embed=True),
                          value: float = Body(None, embed=True)):
    """HTML 컨트롤 → mpv. action: pause_toggle/play/pause/seek/seek_to/volume/stop/rect."""
    try:
        from backend import native_player
        if action == "stop":
            native_player.hide()
        else:
            native_player.cmd(action, value)
    except Exception:
        logger.debug("[mpv] player-cmd error", exc_info=True)
    return {"ok": True}


@router.post("/main/player-rect")
async def main_player_rect(request: Request, rect: list = Body(..., embed=True)):
    """창 리사이즈 시 영상 영역 갱신."""
    try:
        from backend import native_player
        if rect and len(rect) == 4:
            native_player.set_rect(*rect)
    except Exception:
        logger.debug("[mpv] player-rect error", exc_info=True)
    return {"ok": True}


@router.post("/main/player-capture")
async def main_player_capture(request: Request, id: int = Body(..., embed=True)):
    """🔴 현재 재생 프레임을 사진으로 저장 → 받은파일함/캡처 폴더 (스캔되어 타임라인 합류).
    path-only 원칙: 원본 영상은 불변, 새 캡처 이미지만 생성(사용자 의도적 추가)."""
    idx = _get_index(request)
    it = idx.get_item(id)
    if not it:
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    try:
        from backend.mobile_transfer import get_transfer_base
        root = Path(get_transfer_base("default"))
    except Exception:
        root = Path.home() / "Downloads" / "CatchBox" / "받은파일함"
    cap_dir = root / "캡처"
    try:
        cap_dir.mkdir(parents=True, exist_ok=True)
    except Exception:
        return JSONResponse({"ok": False, "error": "no_dir"}, status_code=500)
    import time as _t
    stem = Path(it["path"]).stem
    dst = cap_dir / f"{stem}_{int(_t.time())}.jpg"
    n = 1
    while dst.exists():
        dst = cap_dir / f"{stem}_{int(_t.time())}_{n}.jpg"
        n += 1
    try:
        from backend import native_player
        ok = await asyncio.to_thread(native_player.capture_frame, str(dst))
    except Exception:
        logger.debug("[mpv] capture error", exc_info=True)
        ok = False
    if not ok or not dst.is_file():
        return JSONResponse({"ok": False, "error": "capture_failed"}, status_code=500)
    # 캡처 폴더가 속한 소스 즉시 스캔 → 격자/타임라인에 바로 합류
    try:
        from backend.hub_scan import scan_source
        for s in idx.get_sources():
            if str(cap_dir).startswith(str(Path(s["path"]))):
                await asyncio.to_thread(scan_source, idx, s["id"], s["path"])
                break
    except Exception:
        logger.debug("[mpv] capture scan skip", exc_info=True)
    return {"ok": True, "name": dst.name}


@router.get("/main/player-state")
async def main_player_state(request: Request):
    """재생 상태 폴링 (시크바·시간·재생버튼)."""
    try:
        from backend import native_player
        return native_player.state()
    except Exception:
        return {"ok": False}


# ── 🎵 음악(오디오) 재생 — libmpv 오디오 전용 (창 없음). 영상과 별개. ──────────
@router.post("/main/audio-play")
async def main_audio_play(request: Request, id: int = Body(..., embed=True),
                          normalize: bool = Body(False, embed=True)):
    """음악 파일 재생 (앱 내). normalize=안정적인 볼륨. played=False → libmpv 없음."""
    idx = _get_index(request)
    it = idx.get_item(id)
    if not it:
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    src = Path(it["path"])
    if not src.is_file():
        return JSONResponse({"ok": False, "error": "missing"}, status_code=404)
    try:
        from backend import native_player
        ok = await asyncio.to_thread(native_player.audio_play, str(src), bool(normalize))
    except Exception:
        logger.debug("[mpv] audio-play error", exc_info=True)
        ok = False
    return {"ok": True, "played": bool(ok)}


@router.post("/main/audio-play-list")
async def main_audio_play_list(request: Request, ids: list = Body(..., embed=True),
                               start: int = Body(0, embed=True),
                               normalize: bool = Body(False, embed=True),
                               repeat: str = Body("off", embed=True)):
    """🔴 재생목록 전체를 mpv 네이티브 플레이리스트로 재생(곡 끝 자동전환 = 창 최소화/닫힘 무관).

    ids = 재생할 곡 id 순서대로. start = 처음 재생할 인덱스. 누락/없는 파일은 건너뛰되
    start 가 가리키던 곡으로 인덱스를 보정한다.
    """
    idx = _get_index(request)
    ids = [int(x) for x in (ids or [])]
    if not ids:
        return JSONResponse({"ok": True, "played": False, "error": "empty"})
    target_id = ids[start] if 0 <= start < len(ids) else ids[0]
    paths, kept_ids, new_start = [], [], 0
    for i in ids:
        it = idx.get_item(i)
        if not it:
            continue
        p = Path(it["path"])
        if not p.is_file():
            continue
        if i == target_id:
            new_start = len(paths)
        paths.append(str(p))
        kept_ids.append(i)
    if not paths:
        return JSONResponse({"ok": False, "error": "missing"}, status_code=404)
    try:
        from backend import native_player
        ok = await asyncio.to_thread(native_player.audio_play_list, paths, new_start,
                                     bool(normalize), str(repeat or "off"))
    except Exception:
        logger.debug("[mpv] audio-play-list error", exc_info=True)
        ok = False
    if ok:
        global _AUDIO_QUEUE_IDS
        _AUDIO_QUEUE_IDS = kept_ids   # 재열기(트레이) 시 현재 큐 복원용 — mpv 플레이리스트 순서와 동일
    return {"ok": True, "played": bool(ok)}


@router.get("/main/audio-queue")
async def main_audio_queue(request: Request):
    """현재 재생 큐(곡 id 순서) + mpv 재생 위치 — 음악창을 트레이로 다시 열 때 UI 복원용.
    (재생 명령 재실행 없이 '지금 재생 중'을 그대로 보여주기 위함.)"""
    try:
        from backend import native_player
        st = native_player.audio_state()
    except Exception:
        st = {}
    return {"ok": True, "ids": _AUDIO_QUEUE_IDS,
            "pos": st.get("pos", -1), "count": st.get("count", 0)}


@router.post("/main/audio-repeat")
async def main_audio_repeat(request: Request, mode: str = Body("off", embed=True)):
    """반복 모드 즉시 반영(off/all/one) — 재생 중 mpv loop 속성 변경."""
    try:
        from backend import native_player
        native_player.audio_set_repeat(str(mode or "off"))
    except Exception:
        logger.debug("[mpv] audio-repeat error", exc_info=True)
    return {"ok": True}


@router.post("/main/audio-cmd")
async def main_audio_cmd(request: Request, action: str = Body(..., embed=True),
                         value: float = Body(None, embed=True)):
    """음악 컨트롤. pause_toggle/play/pause/seek/seek_to/volume/normalize/stop/next/prev."""
    try:
        from backend import native_player
        if action == "stop":
            native_player.audio_stop()
        else:
            native_player.audio_cmd(action, value)
    except Exception:
        logger.debug("[mpv] audio-cmd error", exc_info=True)
    return {"ok": True}


@router.get("/main/audio-state")
async def main_audio_state(request: Request):
    """음악 재생 상태 폴링 (시크바·시간·재생버튼 + eof=다음곡)."""
    try:
        from backend import native_player
        return native_player.audio_state()
    except Exception:
        return {"ok": False}


_AUDIO_PLAYREQ = {"seq": 0, "id": None, "folderKey": None, "ids": None, "label": None, "shuffle": False}

# 🎵 음악 라이브러리 버전 — hub 에서 곡/앨범을 삭제/복원하면 +1. 플레이어 창이 폴링(audio-playreq)으로
#   변화를 감지해 목록·재생큐를 즉시 갱신(삭제곡 사라짐 + 자동전환에서 제외). (2026-06-14)
_AUDIO_LIB_VERSION = 0
def _bump_audio_lib():
    global _AUDIO_LIB_VERSION
    _AUDIO_LIB_VERSION += 1

# 🎵 현재 재생 큐(곡 id 순서, mpv 플레이리스트와 동일) — 음악창 재열기 시 복원용. (2026-06-14)
_AUDIO_QUEUE_IDS = []


@router.post("/main/audio-playreq")
async def main_audio_playreq_set(request: Request, id: int = Body(None, embed=True),
                                 folderKey: str = Body(None, embed=True),
                                 ids: list = Body(None, embed=True),
                                 label: str = Body(None, embed=True),
                                 shuffle: bool = Body(False, embed=True)):
    """hub 음악 라이브러리 → 플레이어 창에 '이 폴더/곡/목록 재생' 명령 전달(창이 폴링).

    ids = 명시적 큐(아티스트 등 폴더 경계를 넘는 곡 묶음). label = 큐 표시용 이름.
    """
    _AUDIO_PLAYREQ["seq"] += 1
    _AUDIO_PLAYREQ["id"] = id
    _AUDIO_PLAYREQ["folderKey"] = folderKey
    _AUDIO_PLAYREQ["ids"] = [int(x) for x in ids] if ids else None
    _AUDIO_PLAYREQ["label"] = label
    _AUDIO_PLAYREQ["shuffle"] = bool(shuffle)
    return {"ok": True, "seq": _AUDIO_PLAYREQ["seq"]}


@router.get("/main/audio-playreq")
async def main_audio_playreq_get(request: Request):
    return {"ok": True, "libver": _AUDIO_LIB_VERSION, **_AUDIO_PLAYREQ}


@router.get("/main/audio-list")
async def main_audio_list(request: Request):
    """음악 창용 전체 오디오 목록 — 폴더(상위 디렉터리)별 그룹 키 포함. (숨김 제외)"""
    idx = _get_index(request)
    try:
        rows = idx.query_items(types=["audio"], limit=5000, order="added")
    except Exception:
        rows = []
    items = []
    for it in rows:
        p = str(it.get("path") or "")
        i = max(p.rfind("\\"), p.rfind("/"))
        parent = p[:i] if i >= 0 else ""
        j = max(parent.rfind("\\"), parent.rfind("/"))
        folder = (parent[j + 1:] if j >= 0 else parent) or "음악"
        items.append({
            "id": it["id"], "filename": it.get("filename"),
            "folder": folder, "folderKey": parent,
            "duration": it.get("duration"), "size": it.get("size"),
            "title": it.get("mtitle"), "artist": it.get("martist"),
        })
    return {"ok": True, "items": items}


@router.get("/main/audio-meta")
async def main_audio_meta(request: Request, id: int = Query(...)):
    """음악 태그(제목·아티스트·앨범·연도·길이) — 미니바/now-playing 표시용."""
    idx = _get_index(request)
    it = idx.get_item(id)
    if not it:
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    src = Path(it["path"])
    if not src.is_file():
        return JSONResponse({"ok": False, "error": "missing"}, status_code=404)
    try:
        from backend import native_player
        m = await asyncio.to_thread(native_player.probe_audio_meta, str(src))
    except Exception:
        m = {}
    return {"ok": True, "filename": it.get("filename"), **(m or {})}


@router.get("/main/albumart")
async def main_albumart(request: Request, id: int = Query(...)):
    """음악 임베드 앨범아트 추출·캐시·서빙 (ffmpeg copy). 없으면 404 → 프론트가 기본 아이콘."""
    idx = _get_index(request)
    it = idx.get_item(id)
    if not it:
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    src = Path(it["path"])
    if not src.is_file():
        return JSONResponse({"ok": False, "error": "missing"}, status_code=404)
    cache_dir = _hub_cache_dir(request)
    art = cache_dir / f"{id}.art.jpg"
    miss = cache_dir / f"{id}.art.none"     # 아트 없음 마커(재시도 방지)
    if miss.exists():
        return JSONResponse({"ok": False, "error": "no_art"}, status_code=404)
    if not (art.is_file() and art.stat().st_size > 0):
        try:
            from backend.api_share_video import _ffmpeg_paths, _creation_flags
            ffmpeg, _ = _ffmpeg_paths()
            if ffmpeg:
                import subprocess
                await asyncio.to_thread(
                    subprocess.run,
                    [ffmpeg, "-hide_banner", "-loglevel", "error", "-y",
                     "-i", str(src), "-an", "-vcodec", "copy", str(art)],
                    capture_output=True, creationflags=_creation_flags())
        except Exception:
            logger.debug("[albumart] extract fail %s", src.name, exc_info=True)
    if art.is_file() and art.stat().st_size > 0:
        return FileResponse(str(art), media_type="image/jpeg",
                            headers={"Cache-Control": "max-age=86400"})
    try:
        miss.write_text("1", encoding="utf-8")   # 다음부터 추출 재시도 안 함
    except Exception:
        pass
    return JSONResponse({"ok": False, "error": "no_art"}, status_code=404)


# ── 캐시 용량 조회 / 비우기 (설정) ─────────────────────────────────────────
#   재생성 가능한 캐시만: 썸네일 + 영상 미리보기클립/변환. 원본·DB·설정은 절대 안 건드림.
_CACHE_SUBDIRS = ("hub_cache", "share_cache", "catchbox_thumbs", "catchlink_thumbs")


def _cache_dir_list(app_state) -> list:
    base = Path(app_state.data_dir)
    return [base / d for d in _CACHE_SUBDIRS]


def _dir_size_bytes(p: Path) -> int:
    total = 0
    if not p.is_dir():
        return 0
    for f in p.rglob("*"):
        try:
            if f.is_file():
                total += f.stat().st_size
        except Exception:
            pass
    return total


def _clear_dir_files(p: Path) -> int:
    """디렉토리 내 캐시 파일 삭제 (사용 중=변환 중인 파일은 skip). 확보 byte 반환."""
    freed = 0
    if not p.is_dir():
        return 0
    for f in p.rglob("*"):
        try:
            if f.is_file():
                sz = f.stat().st_size
                f.unlink()
                freed += sz
        except Exception:
            pass   # 사용 중 파일 등 → 건너뜀
    return freed


@router.get("/main/cache-info")
async def main_cache_info(request: Request):
    """재생성 가능한 캐시(썸네일·영상 미리보기/변환) 총 용량 (byte)."""
    app_state = request.app.state.app_state
    total = 0
    for d in _cache_dir_list(app_state):
        total += await asyncio.to_thread(_dir_size_bytes, d)
    return {"ok": True, "bytes": total}


@router.post("/main/cache-clear")
async def main_cache_clear(request: Request):
    """캐시 비우기 — 썸네일·영상 클립·변환 캐시 삭제. 🔴 원본/DB/설정 불변, 전부 재생성됨."""
    app_state = request.app.state.app_state
    freed = 0
    for d in _cache_dir_list(app_state):
        freed += await asyncio.to_thread(_clear_dir_files, d)
    logger.info("[cache] cleared: %.1f MB freed", freed / (1024 * 1024))
    return {"ok": True, "freed": freed}


@router.post("/main/download")
async def main_download(request: Request, id: int = Body(..., embed=True)):
    """로컬 다운로드 — 원본을 사용자 Downloads 폴더로 복사 (PC 주인 전용).
    pywebview(WebView2) 가 <a download> 를 무시해서, 같은 PC 의 백엔드가 직접 복사.
    동명 파일은 ' (n)' 부여. (게스트는 CF 패스스루에 /api/main/* 이 없어 도달 불가.)"""
    idx = _get_index(request)
    it = idx.get_item(id)
    if not it:
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    src = Path(it["path"])
    if not src.is_file():
        return JSONResponse({"ok": False, "error": "missing"}, status_code=404)

    import shutil
    downloads = Path.home() / "Downloads"
    try:
        downloads.mkdir(parents=True, exist_ok=True)
    except Exception:
        downloads = Path.home()
    fname = it.get("filename") or src.name
    dst = downloads / fname
    if dst.exists():
        stem, suf = dst.stem, dst.suffix
        n = 1
        while (downloads / f"{stem} ({n}){suf}").exists():
            n += 1
        dst = downloads / f"{stem} ({n}){suf}"
    try:
        await asyncio.to_thread(shutil.copy2, str(src), str(dst))
    except Exception as e:
        logger.warning("[main] download copy failed: %s", e)
        return JSONResponse({"ok": False, "error": "copy_failed"}, status_code=500)
    return {"ok": True, "name": dst.name, "path": str(dst)}


@router.post("/main/save-upload")
async def main_save_upload(request: Request):
    """🔴 2026-06-18: 클라이언트가 _생성_ 한 바이트(PDF 합치기/압축 결과 등)를 저장.
    multipart(file + filename [+ near_id]). near_id 가 있으면 그 항목의 _원본 폴더_ 에 저장(=감시폴더라
    바로 문서 목록에 뜸). 없으면 Downloads. 동명은 ' (n)'. PC 주인 전용(게스트 도달 불가)."""
    try:
        form = await request.form()
        up = form.get("file")
        fname = (form.get("filename") or getattr(up, "filename", None) or "catchbox.bin")
        near_id = form.get("near_id")
        if up is None:
            return JSONResponse({"ok": False, "error": "no_file"}, status_code=400)
        data = await up.read()
    except Exception as e:
        logger.warning("[main] save-upload read failed: %s", e)
        return JSONResponse({"ok": False, "error": "read_failed"}, status_code=400)
    # 파일명 위생(경로 분리·금지문자 제거) — 사용자 입력 신뢰 안 함.
    import re as _re
    fname = _re.sub(r'[\\/:*?"<>|]', "_", str(fname)).strip() or "catchbox.bin"
    fname = Path(fname).name
    # 🔴 near_id 의 원본 폴더에 저장(바로 확인) — 실패 시 Downloads 폴백.
    target_dir = None
    if near_id:
        try:
            it = _get_index(request).get_item(int(near_id))
            if it:
                p = Path(it["path"]).parent
                if p.is_dir():
                    target_dir = p
        except Exception:
            target_dir = None
    if target_dir is None:
        target_dir = Path.home() / "Downloads"
    # 🆕 2026-06-22 subdir: 하위 폴더에 모아 저장(PDF→JPG = 파일명 폴더). 위생 후 1단계만.
    sub = form.get("subdir")
    if sub:
        sub = _re.sub(r'[\\/:*?"<>|]', "_", str(sub)).strip().strip(". ")
        sub = Path(sub).name
        if sub:
            target_dir = target_dir / sub
    downloads = target_dir
    try:
        downloads.mkdir(parents=True, exist_ok=True)
    except Exception:
        downloads = Path.home()
    dst = downloads / fname
    if dst.exists():
        stem, suf = dst.stem, dst.suffix
        n = 1
        while (downloads / f"{stem} ({n}){suf}").exists():
            n += 1
        dst = downloads / f"{stem} ({n}){suf}"
    try:
        await asyncio.to_thread(dst.write_bytes, data)
    except Exception as e:
        logger.warning("[main] save-upload write failed: %s", e)
        return JSONResponse({"ok": False, "error": "write_failed"}, status_code=500)
    return {"ok": True, "name": dst.name, "path": str(dst), "dir": str(downloads)}


@router.post("/main/bulk-download")
async def main_bulk_download(
    request: Request,
    ids: list = Body(...),
    dest: str = Body(None),
):
    """선택분 _일괄_ 다운로드 — 원본을 dest(없으면 Downloads)로 복사. PC 주인 전용.
    동명 파일 ' (n)'. 원본 0 영향. (2026-06-02 선택 모델)"""
    idx = _get_index(request)
    import shutil
    # 대상 폴더 결정: dest 가 실제 폴더면 그곳, 아니면 ~/Downloads (없으면 ~).
    target = None
    if dest:
        try:
            d = Path(dest)
            if d.is_dir():
                target = d
        except Exception:
            target = None
    if target is None:
        target = Path.home() / "Downloads"
        try:
            target.mkdir(parents=True, exist_ok=True)
        except Exception:
            target = Path.home()

    count = 0
    failed = 0
    for raw in (ids or []):
        try:
            iid = int(raw)
        except (TypeError, ValueError):
            failed += 1
            continue
        it = idx.get_item(iid)
        if not it:
            failed += 1
            continue
        src = Path(it["path"])
        if not src.is_file():
            failed += 1
            continue
        fname = it.get("filename") or src.name
        dst = target / fname
        if dst.exists():
            stem, suf = dst.stem, dst.suffix
            n = 1
            while (target / f"{stem} ({n}){suf}").exists():
                n += 1
            dst = target / f"{stem} ({n}){suf}"
        try:
            await asyncio.to_thread(shutil.copy2, str(src), str(dst))
            count += 1
        except Exception as e:
            logger.warning("[main] bulk-download copy failed: %s", e)
            failed += 1
    return {"ok": True, "count": count, "failed": failed, "dest": str(target)}


@router.post("/main/open-folder")
async def main_open_folder(request: Request, path: str = Body(..., embed=True)):
    """폴더를 탐색기에서 열기 (다운로드 완료 후 '폴더 열기'). 존재하는 디렉터리만."""
    try:
        d = Path(path)
    except Exception:
        return JSONResponse({"ok": False, "error": "bad_path"}, status_code=400)
    if not d.is_dir():
        return JSONResponse({"ok": False, "error": "not_dir"}, status_code=404)
    import os
    try:
        await asyncio.to_thread(os.startfile, str(d))   # Windows 기본 탐색기로 폴더 열기
    except Exception as e:
        logger.warning("[main] open-folder failed: %s", e)
        return JSONResponse({"ok": False, "error": "open_failed"}, status_code=500)
    return {"ok": True}


@router.get("/main/exif-full")
async def main_exif_full(request: Request, id: int = Query(...)):
    """'전체 EXIF 더보기' — IFD0/Exif/GPS/Interop 전체 태그 + XMP. 클릭 시점에만 계산(LAZY)."""
    idx = _get_index(request)
    it = idx.get_item(id)
    if not it:
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    abs_path = Path(it["path"])
    if not abs_path.is_file() or it.get("type") != "photo":
        return {"ok": True, "groups": [], "xmp": None}
    try:
        from backend import exif_read
        full = await asyncio.to_thread(exif_read.read_full, abs_path)
        return {"ok": True, **full}
    except Exception as e:
        logger.debug("main_exif_full failed: %s", e)
        return {"ok": True, "groups": [], "xmp": None}


@router.post("/main/reveal")
async def main_reveal(request: Request, id: int = Body(..., embed=True),
                      which: str = Body("orig", embed=True)):
    """위치를 탐색기에서 열기 (파일 선택된 채). PC 주인 전용.
    which: 'orig'=원본 / 'small'=격자 썸네일 / 'large'=2048 프리뷰 (압축본 위치)."""
    idx = _get_index(request)
    it = idx.get_item(id)
    if not it:
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    if which in ("small", "large"):
        cache_dir = _hub_cache_dir(request)
        ext = (it.get("ext") or Path(it["path"]).suffix or "").lower().lstrip(".")
        loss = (ext == "png")
        src = _thumb_path(cache_dir, id, loss) if which == "small" \
            else _preview_path(cache_dir, id, loss)
    else:
        src = Path(it["path"])
    if not src.is_file():
        return JSONResponse({"ok": False, "error": "missing"}, status_code=404)
    import os
    import subprocess
    try:
        # Windows: explorer /select,<path> — 파일 선택된 채 폴더 열기 (Popen=비대기).
        await asyncio.to_thread(
            subprocess.Popen, ["explorer", "/select,", os.path.normpath(str(src))]
        )
    except Exception as e:
        logger.warning("[main] reveal failed: %s", e)
        return JSONResponse({"ok": False, "error": "reveal_failed"}, status_code=500)
    return {"ok": True}


@router.post("/main/favorite")
async def main_set_favorite(
    request: Request,
    id: int = Body(...),
    value: bool = Body(True),
):
    """⭐ 즐겨찾기 토글. item_id 앵커 — 파일 이동/불변. (Phase D-2b)"""
    idx = _get_index(request)
    if not idx.get_item(id):
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    idx.set_favorite(id, value)
    return {"ok": True, "id": id, "isFavorite": bool(value)}


@router.post("/main/hidden")
async def main_set_hidden(
    request: Request,
    id: int = Body(...),
    value: bool = Body(True),
):
    """🗑 삭제함으로 이동(value=True) / 복구(value=False). 원본 파일 0 영향
    (is_hidden 플래그만, 30일 후 purge_hidden 대상). (Phase D-2b)"""
    idx = _get_index(request)
    if not idx.get_item(id):
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    idx.set_hidden(id, value)
    return {"ok": True, "id": id, "isHidden": bool(value)}


@router.post("/main/bulk-favorite")
async def main_bulk_favorite(
    request: Request,
    ids: list = Body(...),
    value: bool = Body(True),
):
    """⭐ 여러 항목 _일괄_ 즐겨찾기 추가/해제. 선택(다중) → 즐겨찾기 액션. (2026-06-03)
    🔴 2026-06-05: 즐겨찾기 = 사진·영상 앨범 전용. _추가(value=True)_ 시 미디어만 별표,
       문서·음악·기타는 건너뜀(skipped). 해제(value=False)는 종류 무관(정리용)."""
    idx = _get_index(request)
    n = 0
    skipped = 0
    for raw in (ids or []):
        try:
            iid = int(raw)
        except (TypeError, ValueError):
            continue
        it = idx.get_item(iid)
        if not it:
            continue
        if value and it.get("type") not in ("photo", "video"):
            skipped += 1
            continue
        idx.set_favorite(iid, value)
        n += 1
    return {"ok": True, "count": n, "skipped": skipped, "isFavorite": bool(value)}


@router.get("/main/source-items")
async def main_source_items(request: Request, source: int = Query(...)):
    """출처(폴더) 통째 공유 — 그 폴더의 _모든_ 비숨김 item id. 내 박스 '공유박스 만들기'용.
    (사용자 흐름: 공유할 폴더 등록 → 그 폴더를 공유박스로. 즐겨찾기 불필요.) 2026-06-05"""
    idx = _get_index(request)
    s = idx.get_source(source)
    if not s:
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    items = idx.list_items_for_source(source)   # 비숨김만
    ids = [it["id"] for it in items]
    return {"ok": True, "ids": ids, "count": len(ids), "label": s.get("label")}


@router.get("/main/durations")
async def main_durations(request: Request, ids: str = Query("")):
    """영상 길이(초) 조회 — DB 에 없으면 ffprobe 로 _그 자리에서_ 추출+저장(캐시).
    🔴 LAZY 원칙 정합: 배경 대량 probe 아님 — 격자에 _보이는_ 영상만(행동 트리거).
    ffprobe 미포함 환경은 _ffprobe_meta 가 ffmpeg -i stderr 파싱으로 폴백. (2026-06-03)"""
    idx = _get_index(request)
    id_list = []
    for x in ids.split(","):
        x = x.strip()
        if x.isdigit():
            id_list.append(int(x))
    out = {}
    need = []
    for iid in id_list:
        it = idx.get_item(iid)
        if not it or it.get("type") != "video":
            continue
        d = it.get("duration")
        if d and d > 0:
            out[str(iid)] = d
        else:
            need.append((iid, it))
    if need:
        try:
            from backend.api_share_video import _ffmpeg_paths, _ffprobe_meta
            _, ffprobe = _ffmpeg_paths()
        except Exception:
            ffprobe = None
            _ffprobe_meta = None
        for iid, it in need:
            p = Path(it["path"])
            if not p.is_file() or _ffprobe_meta is None:
                continue
            try:
                meta = await asyncio.to_thread(_ffprobe_meta, ffprobe, p)
                d = float(meta.get("duration") or 0)
            except Exception:
                d = 0.0
            if d > 0:
                idx.update_item_meta(iid, duration=d)
                out[str(iid)] = d
    return {"ok": True, "durations": out}


@router.post("/main/bulk-hidden")
async def main_bulk_hidden(
    request: Request,
    ids: list = Body(...),
    value: bool = Body(True),
):
    """🗑 여러 항목 _일괄_ 삭제함 이동(value=True)/복구(value=False).
    선택(다중) → 삭제함 액션. 원본 파일 0 영향 (is_hidden 플래그만, 30일 purge 대상).
    (2026-06-02 선택 모델)"""
    idx = _get_index(request)
    n = 0
    audio_hit = False
    for raw in (ids or []):
        try:
            iid = int(raw)
        except (TypeError, ValueError):
            continue
        it = idx.get_item(iid)
        if it:
            idx.set_hidden(iid, value)
            n += 1
            if it.get("type") == "audio":
                audio_hit = True
    if audio_hit:
        _bump_audio_lib()   # 음악 삭제/복원 → 플레이어 창 즉시 갱신
    return {"ok": True, "count": n, "isHidden": bool(value)}


@router.post("/main/bulk-dismiss")
async def main_bulk_dismiss(request: Request, ids: list = Body(..., embed=True)):
    """삭제함 '캐치박스에서만 숨기기' = _즉시_ 격리 영구화. 원본 파일 0 영향(is_hidden 유지 +
    hidden_at backdate → 30일 필터 밖 → 어떤 뷰에도 안 뜸·로드 안 함). (2026-06-12)"""
    idx = _get_index(request)
    n = idx.dismiss_hidden(ids or [])
    _bump_audio_lib()   # 음악 포함 가능 → 플레이어 창 즉시 갱신
    return {"ok": True, "count": n}


@router.post("/main/bulk-recycle")
async def main_bulk_recycle(request: Request, ids: list = Body(..., embed=True)):
    """🔴 삭제함 'Windows 휴지통으로 이동' — 원본을 _복구 가능한_ 휴지통으로(FOF_ALLOWUNDO).
    캐치박스 원본 삭제 금지의 _유일한 예외_: 사용자가 삭제함에서 명시적으로 선택했을 때만.
    영구삭제(os.remove)는 절대 안 씀. 이동 성공분만 인덱스 행 정리(파일 사라짐 = 정상). (2026-06-12)"""
    from backend import recycle as _recycle
    idx = _get_index(request)
    rows = idx.paths_for_ids(ids or [])
    if not rows:
        return {"ok": True, "count": 0, "failed": 0}
    paths = [r["path"] for r in rows]
    res = _recycle.to_recycle_bin(paths)
    moved = res.get("moved", [])
    failed = res.get("failed", [])
    if moved:
        try:
            idx.remove_items_by_paths(moved)   # 휴지통으로 간 파일 = 인덱스 행 제거(재스캔 재등장 0)
        except Exception:
            logger.warning("[recycle] 행 정리 실패", exc_info=True)
        _bump_audio_lib()   # 음악 포함 가능 → 플레이어 창 즉시 갱신
    return {"ok": True, "count": len(moved), "failed": len(failed), "error": res.get("error")}


@router.post("/main/delete-classify")
async def main_delete_classify(request: Request, ids: list = Body(..., embed=True)):
    """삭제 전 분류 — 각 파일이 휴지통 가능(NTFS)인지 영구삭제만 가능(exFAT 외장하드 등)인지.
    프론트가 '휴지통으로?' vs '복구불가 영구삭제?' 올바른 확인문구를 띄우기 위함. (2026-06-16)"""
    from backend import recycle as _recycle
    idx = _get_index(request)
    rows = idx.paths_for_ids(ids or [])
    recycle_ids, permanent_ids, perm_drives = [], [], set()
    for r in rows:
        if _recycle.supports_recycle(r["path"]):
            recycle_ids.append(r["id"])
        else:
            permanent_ids.append(r["id"])
            d = Path(r["path"]).drive
            if d:
                perm_drives.add(d)
    return {"ok": True, "recycle": recycle_ids, "permanent": permanent_ids,
            "permanentDrives": sorted(perm_drives)}


@router.post("/main/bulk-delete-permanent")
async def main_bulk_delete_permanent(request: Request, ids: list = Body(..., embed=True)):
    """🔴 영구 삭제 (os.remove, 복구 불가) — 휴지통 없는 드라이브(exFAT 외장하드 등) 전용.
    사용자가 '영구삭제'를 _명시적으로 확인_ 했을 때만 프론트가 호출. 성공분만 행 정리. (2026-06-16)"""
    from backend import recycle as _recycle
    idx = _get_index(request)
    rows = idx.paths_for_ids(ids or [])
    if not rows:
        return {"ok": True, "count": 0, "failed": 0}
    paths = [r["path"] for r in rows]
    res = _recycle.to_permanent_delete(paths)
    moved = res.get("moved", [])
    failed = res.get("failed", [])
    if moved:
        try:
            idx.remove_items_by_paths(moved)   # 삭제된 파일 = 인덱스 행 제거
        except Exception:
            logger.warning("[delete] 행 정리 실패", exc_info=True)
        _bump_audio_lib()
    return {"ok": True, "count": len(moved), "failed": len(failed)}


@router.get("/main/info")
async def main_info(request: Request, id: int = Query(...)):
    """파일 정보 패널용 메타. DB 값 + 사진이면 _현재 1장만_ 파일 열어 EXIF/치수.
    ⚠️ 단건·사용자 트리거(정보 버튼 클릭 시점)라 LAZY 원칙·리소스 트라우마와 무관
    (배경 대량 스캔 금지가 규칙이지, 보는 1장 읽기는 정상). (Phase D-2b)"""
    idx = _get_index(request)
    it = idx.get_item(id)
    if not it:
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)

    abs_path = Path(it["path"])
    exists = abs_path.is_file()
    info = {
        "filename": it.get("filename"),
        "type": it.get("type"),
        "ext": it.get("ext"),
        "size": it.get("size"),
        "width": it.get("width"),
        "height": it.get("height"),
        "duration": it.get("duration"),     # 영상/오디오 길이(초)
        "vcodec": it.get("vcodec"),         # 영상 코덱 (h264/hevc…)
        "fps": it.get("fps"),               # 영상 프레임레이트 (mpv 추출)
        "takenAt": it.get("taken_at"),
        "addedAt": it.get("added_at"),
        "exists": exists,
        "gpsLat": it.get("gps_lat"),     # 📍 지도 아웃링크용 (있을 때만)
        "gpsLon": it.get("gps_lon"),
    }
    # 📍 장소명 (역지오코딩 캐시) — 정보패널 표시
    try:
        pk = it.get("place_key")
        if pk:
            pl = idx.get_place(pk)
            if pl and pl.get("name"):
                info["place"] = pl.get("detail") or pl.get("name")
    except Exception:
        pass
    exif = {}
    if exists and it.get("type") == "photo":
        try:
            from backend import exif_read
            core = exif_read.read_core(abs_path)
            if core.get("width"):
                info["width"], info["height"] = core["width"], core["height"]   # 실제 치수
            info["imageInfo"] = core.get("image_info")
            # 패널 그룹/복사/카드/GPS — 친화 EXIF (반디뷰급+)
            info["exifGroups"] = core.get("groups") or []
            info["exifCard"] = core.get("card") or {}
            info["exifCopy"] = exif_read.build_copy_text(info, core)   # GPS 제외 + — CatchBox
            info["gpsDms"] = (core.get("gps") or {}).get("text")        # 패널 표시 전용
            # 하위호환 flat (옛 프론트 키)
            exif = {
                "camera": core.get("camera"),
                "lens": core.get("lens"),
                "datetime": core.get("datetime"),
                "fnumber": core.get("fnumber"),
                "iso": core.get("iso"),
            }
        except Exception as e:
            logger.debug("main_info exif read failed: %s", e)

    # 🖼️ 캐시 썸네일 위치 — 작은썸(격자)·큰썸(2048) 바로가기용 (압축본 필요할 때).
    try:
        if it.get("type") == "photo":
            cache_dir = _hub_cache_dir(request)
            loss = ((it.get("ext") or abs_path.suffix or "").lower().lstrip(".") == "png")
            small = _thumb_path(cache_dir, id, loss)
            large = _preview_path(cache_dir, id, loss)
            info["cacheSmall"] = small.is_file()
            info["cacheLarge"] = large.is_file()
    except Exception:
        pass

    return {"ok": True, "info": info, "exif": exif}


@router.get("/main/exists")
async def main_exists(request: Request, id: int = Query(...)):
    """원본 파일 존재 여부(가벼운 1 stat). 풀스크린이 '원본 없으면 프리뷰/스틸 + 아이콘' 분기에 사용."""
    idx = _get_index(request)
    it = idx.get_item(id)
    if not it:
        return {"ok": True, "exists": False}
    try:
        return {"ok": True, "exists": Path(it["path"]).is_file()}
    except Exception:
        return {"ok": True, "exists": False}


@router.get("/main/drives")
async def main_drives(request: Request):
    """현재 드라이브 목록 — 외장하드/USB 자동 인식용. 시스템 드라이브(C:) 제외, isSource=이미 추가됨.
    프론트가 _새로 등장한_ 드라이브를 감지해 '추가할까요?' 팝업."""
    import ctypes
    import os as _os
    import string as _string
    idx = _get_index(request)
    src_paths = [(s.get("path") or "").lower() for s in idx.get_sources()]
    # 🆕 2026-06-17: 사용자가 '이 드라이브 안 묻기' 한 볼륨시리얼 — 다신 후보로 안 띄움(영속).
    try:
        declined = set(request.app.state.app_state.config.get("declined_drive_serials", []) or [])
    except Exception:
        declined = set()
    out = []
    try:
        bitmask = ctypes.windll.kernel32.GetLogicalDrives()
    except Exception:
        return {"ok": True, "drives": []}
    sys_drive = ((_os.environ.get("SystemDrive") or "C:")).upper().rstrip("\\")
    for i, letter in enumerate(_string.ascii_uppercase):
        if not (bitmask & (1 << i)):
            continue
        dl = f"{letter}:"
        if dl.upper() == sys_drive:
            continue                                  # 시스템 드라이브 제외
        root = f"{letter}:\\"
        # 드라이브 종류 (2=이동식 USB, 3=고정/외장HDD, 4=네트워크, 5=CD/DVD). CD/네트워크는 자동인식서 제외.
        try:
            dtype = int(ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(root)))
        except Exception:
            dtype = 0
        if dtype in (4, 5):                           # 네트워크·CD/DVD = 자동추가 대상 아님
            continue
        label = ""
        serial = None
        try:
            buf = ctypes.create_unicode_buffer(256)
            ser = ctypes.c_uint()
            ctypes.windll.kernel32.GetVolumeInformationW(
                ctypes.c_wchar_p(root), buf, 256, ctypes.byref(ser), None, None, None, 0)
            label = buf.value or ""
            serial = f"{ser.value:08X}"
        except Exception:
            pass
        if serial and serial in declined:
            continue                                  # '안 묻기' 한 드라이브 → 후보서 제외
        is_src = any(p.startswith(root.lower()) for p in src_paths)
        kind = {2: "removable", 3: "fixed"}.get(dtype, "other")   # USB / 외장HDD·파티션 / 기타
        out.append({"letter": dl, "root": root, "label": label, "type": kind,
                    "isSource": is_src, "volume_serial": serial})

    # 🔴 2026-06-16: source 가 사는 드라이브의 _연결 상태_ (분리된 것 포함) — 프론트 연결/해제 감지용.
    #   외장하드 글자(D:·E: 등)별로 지금 마운트돼 있는지. 시스템 드라이브(C:)는 항상 연결로 간주.
    mounted = {d["letter"][0].upper() for d in out} | {sys_drive[0].upper()}
    src_letters = sorted({p[0].upper() for p in src_paths
                          if len(p) >= 2 and p[1] == ":"})
    source_drives = [{"letter": f"{L}:", "connected": (L in mounted)} for L in src_letters]
    return {"ok": True, "drives": out, "sourceDrives": source_drives}


@router.post("/main/rescan")
async def main_rescan(request: Request):
    """사용자 행동(새로고침/창 포커스) 시 등록 소스를 1회 재스캔.
    🔴 배경 감시 데몬 아님 — _요청 시점에만_ os.scandir+stat(LAZY, 파일 안 엶).
       (리소스 트라우마 = 상시 감시 프로세스. 행동-트리거 1회 스캔은 정상.)
    경로 없는 소스(외장하드 분리 등)는 조용히 skip — DB 행 보존(재연결 시 복귀).
    changed=True 면 프론트가 격자 새로고침. (Phase D-2c-pre, 4.8 결함#1 해소)"""
    # 🔴 전송 중엔 보류 (2026-06-05) — 디스크 읽기/쓰기 경합 방지 (Phase D-final 규칙).
    #   포커스 복귀 등으로 전송 _도중_ 불려도 스캔 안 함. 완료 디바운스(_do_arrival_flush)가
    #   타이머 해제 후 cbxArrivalFlush→rescan 을 부르므로, 그때 정상 스캔+EXIF 수행.
    try:
        from backend.api_mobile_chat import arrival_in_progress
        if arrival_in_progress(request.app.state.app_state):
            return {"ok": True, "changed": False, "deferred": "transfer_in_progress"}
    except Exception:
        pass
    idx = _get_index(request)
    from backend.hub_scan import scan_source, app_base_skip_for
    before = idx.count_items(include_hidden=True)
    sources = idx.get_sources()

    # 🔴 2026-06-13 P0-1: os.scandir+stat walk 를 _스레드로_ 분리 → uvicorn 단일 이벤트 루프
    #   블로킹 제거. 대형 소스(C:\ 등) walk 중에도 /main/list·thumb·채팅 등 다른 API 가 응답.
    #   (DB 쓰기는 hub_index._conn 의 lock 으로 직렬화 — 스레드 안전. 배치커밋만 짧게 점유.)
    # 🆕 2026-06-21 분리/건너뛰기 드라이브는 _찾으러 가지 않음_ (디스크 접근 0).
    #   - 분리(마운트 글자 부재) → 스캔 스킵. C:만 켜져 있으면 C:만 동작, D: 안 찾음.
    #   - declined('이 드라이브 안 묻기'=건너뛰기) → _연결돼 있어도_ 스캔 스킵(사용자 명시).
    #   캐시된 썸네일은 _disconnected_render_filter 가 계속 보여줌(오프라인 감상 유지).
    from backend.hub_index import mounted_drive_letters as _mdl
    _mounted = _mdl()
    try:
        _declined = set(request.app.state.app_state.config.get("declined_drive_serials", []) or [])
    except Exception:
        _declined = set()
    def _skip_scan(s):
        p = s.get("path") or ""
        drv = p[0].upper() if len(p) >= 2 and p[1] == ":" else None
        if drv and _mounted is not None and drv not in _mounted:
            return True
        if s.get("volume_serial") and s.get("volume_serial") in _declined:
            return True
        return False

    def _do_rescan():
        sc = rm = 0
        for s in sources:
            try:
                if _skip_scan(s):
                    continue
                if not Path(s["path"]).is_dir():
                    continue
                # user 소스면 CatchBox 앱폴더 제외 (기본소스와 이중소유 방지). 2026-06-02
                r = scan_source(idx, s["id"], s["path"],
                                skip_subtree=app_base_skip_for(s["path"]))
                sc += r.get("scanned", 0)
                rm += r.get("removed", 0)
            except Exception as e:
                logger.debug("rescan source %s failed: %s", s.get("id"), e)
        return sc, rm
    scanned, removed = await asyncio.to_thread(_do_rescan)
    try:
        await asyncio.to_thread(idx.mark_live_videos)   # 🆕 라이브포토 .mov 페어 숨김(정지컷만)
    except Exception:
        logger.debug("[live] mark_live_videos 실패", exc_info=True)
    after = idx.count_items(include_hidden=True)
    # 🔴 Bug2 (2026-06-05): 새 사진의 EXIF(촬영일·해상도·GPS·장비) + 미리보기/썸네일 사전생성.
    #   ⚠️ 2026-06-10 핵심 수정: 예전엔 exif 백필을 _await_ 했다 → 폴더 대량전송(수천 장) 시
    #   rescan 이 수 분간 안 끝나, cbxArrivalFlush 의 그리드 전환이 막혀 hub 가 _검정으로 멈춰_
    #   보였다(최소화/복원 전까지). + 반환 후 썸네일 prewarm 이 CPU 를 점유해 첫 페인트도 굶김.
    #   → ① exif 도 백그라운드(await 제거) ② 무거운 작업(exif/clip/thumb)을 ~3초 _뒤_ 시작해
    #   그리드가 _먼저_ 렌더·페인트되게 한다(도착 직후 즉시 표시). 촬영일/해상도는 백필 완료 후
    #   다음 진입 때 반영(사용자 동의: "가로세로·날짜 구분 안 돼도 일단 바로 보여야"). 단일 실행 락이 중복 차단.
    try:
        _ast = request.app.state.app_state
        from backend.api_mobile_chat import arrival_in_progress
        _arr = lambda: arrival_in_progress(_ast)
        _stop = lambda: _ast.shutdown_event.is_set()
        _idle = lambda: is_idle(_ast)   # 🔴 P0-3: 사용자 활동 중이면 무거운 배치 양보
        added = (after != before)
        def _maintenance():
            # 🔴 2026-06-17 굽기 파이프라인 재설계(사용자 결정 "동시생성 폐기·작은 썸 먼저"):
            #   ④작은썸(EXIF와 병렬·즉시) ‖ ①영상EXIF(치수 먼저=격자 비율 빨리) → ②사진EXIF → ⑤2048 → ⑥영상포스터 → ⑦5초클립.
            #   장소(geocode)는 1초당 1건이라 통째 돌면 수 분 → 썸네일을 막지 않게 _별도 스레드_ 로 동시에
            #   흘려보냄(②직후 시작, await 안 함). 라벨이 늦게 붙어도 격자는 이미 채워짐.
            #   왜 분리: 옛 "원본1번 디코드→400+2048 동시"는 AVIF(장당 ~0.5s) 궁여지책. JPG+draft 로 작은 썸이
            #   훨씬 싸졌으니, 전체 라이브러리 작은 썸을 _먼저_ 깔면 아무 날짜로 점프해도 즉시 채워짐. 가장 비싼
            #   2048 은 풀스크린 열 때만 필요 → 뒤로. (사용자: "작은 썸 10분 보다 외장하드 뽑아도 됨")
            try:
                from backend.exif_backfill import run_exif_backfill, run_preview_pregen
                from backend.thumb_prewarm import run_thumb_prewarm
                from backend.geocode_backfill import run_geocode_backfill
                # 🆕 2026-06-22 ④ 작은 썸네일을 EXIF와 _병렬_ 시작 — 썸 이미지는 EXIF 불필요라 외장 연결/폴더
                #   추가 _즉시_ 격자가 채워짐(사용자: "연결되면 바로 굽기 시작"). EXIF는 가로세로/날짜를 뒤이어 채움.
                #   (옛 순서=EXIF 다 끝난 뒤 썸 → 외장 7천장 EXIF 7분간 썸 안 떠 "굽기 안 함"으로 보였음.)
                _t_thumb = threading.Thread(
                    target=lambda: run_thumb_prewarm(idx, _ast.data_dir, stop_check=_stop, arrival_check=_arr, idle_check=_idle, which="thumb"),
                    name="hub-thumb-fast", daemon=True)
                _t_thumb.start()                                                                      # ④ 작은 썸(병렬)
                # 🔴 2026-06-22 영상 EXIF _먼저_ — 영상 치수(가로세로)가 늦으면 격자 셀 비율이 안 맞아
                #   hover 영상이 _늘어나_(노이즈처럼 보임). 영상은 수가 적어 먼저 빨리 끝남 → 격자 비율 빨리 확정.
                #   사진은 cover라 비율 틀려도 안 늘어나(crop)니 뒤로. 영상 치수 우선이라 idle 양보 제거(끊김
                #   최소 영향=메타 probe 만, 풀디코드 아님). (옛 순서 ①사진→②영상이 영상 치수를 제일 늦게 줬음.)
                run_exif_backfill(idx, types=("video", "audio"), stop_check=_stop)                    # ① 영상/오디오 EXIF 먼저(치수)
                run_exif_backfill(idx, types=("photo",), stop_check=_stop)                            # ② 사진 EXIF
                def _geo():                                                                          # ③ 장소(병렬·논블로킹)
                    try:
                        run_geocode_backfill(idx, enabled=_ast.config.get("location_enabled", True), stop_check=_stop)
                    except Exception:
                        logger.debug("[rescan] geocode failed", exc_info=True)
                threading.Thread(target=_geo, name="hub-geocode-rescan", daemon=True).start()
                _t_thumb.join()   # 작은 썸 완료 후 무거운 패스(prewarm 락 경합 방지). _needs 캐시된 건 빠른 no-op.
                # 🔴 ⑤2048은 C: 스킵(1a)→외장만. ⑥영상포스터/⑦클립은 ffmpeg라 맨 뒤(이미지 굽기 중간 끼면 버벅).
                run_thumb_prewarm(idx, _ast.data_dir, stop_check=_stop, arrival_check=_arr, idle_check=_idle, which="preview")  # ⑤ 2048 프리뷰(외장만)
                run_thumb_prewarm(idx, _ast.data_dir, stop_check=_stop, arrival_check=_arr, idle_check=_idle, which="vthumb")   # ⑥ 영상 포스터(ffmpeg)
                run_preview_pregen(idx, _ast.data_dir, arrival_check=_arr, idle_check=_idle)      # ⑦ 영상 5초 클립
            except Exception:
                logger.debug("[rescan] maintenance failed", exc_info=True)
        # 🆕 2026-06-21 #1: 사소한 rescan(새 항목 0 · 재연결 0)은 _전체 유지보수 재가동 안 함_.
        #   파일 하나 추가/포커스 복귀마다 EXIF·prewarm·클립 패스를 통째로 다시 띄우던 부담 제거.
        #   재가동 조건 = (a) 새 항목 추가됨  또는  (b) 외장하드가 _방금 재연결_ 됨(남은 굽기 이어서).
        _prev_mounted = getattr(_ast, "_last_mounted_letters", None)
        _newly = (_mounted - _prev_mounted) if (_mounted and _prev_mounted is not None) else set()
        _reconnected = bool(_newly)
        try:
            _ast._last_mounted_letters = _mounted
        except Exception:
            pass
        # 🔵 2026-06-23 재연결된 드라이브 = 분리 중 3회캡으로 _영구 동결_ 된 width-NULL 사진의 재시도 예산 리셋
        #   → 백필이 치수·EXIF 재추출(하이라이트·정렬·굽기 복구). 분리가 broken-file 예산 까먹던 버그 fix.
        if _reconnected:
            try:
                _rn = idx.reset_failed_scans_for_drives(_newly)
                if _rn:
                    logger.info("[rescan] 재연결 %s — 동결 사진 %d장 재스캔 예약", sorted(_newly), _rn)
            except Exception:
                logger.debug("[rescan] reset_failed_scans 실패", exc_info=True)
        if added or _reconnected:
            # 그리드 첫 페인트 확보 후(3초) 단일 워커 스레드에서 순차 실행 (병렬 경합 제거).
            threading.Timer(3.0, lambda: threading.Thread(
                target=_maintenance, name="hub-maintenance-rescan", daemon=True).start()).start()
    except Exception:
        logger.debug("[rescan] exif/pregen skipped", exc_info=True)
    return {
        "ok": True,
        "changed": (after != before),
        "before": before, "after": after,
        "scanned": scanned, "removed": removed, "sources": len(sources),
    }


@router.get("/main/index-status")
async def main_index_status(request: Request):
    """🔴 2026-06-16 작업현황 위젯용 — 백그라운드 유지작업 _파이프라인_ 을 작업 큐로 반환.
    실행 순서(①사진정보 → ②영상·음악정보 → ③장소정리 → ④미리보기 → ⑤영상 미리보기굽기)대로 신호를 읽어
    각 단계 status(done/active/queued) 추론. 사용자: "모든 작업 끝날 때까지 현재·다음 작업 계속 표시".
      - 사진/영상 EXIF = DB count(라이브) · 썸네일/프리뷰 = bg_progress 레지스트리(실행 중에만)."""
    idx = _get_index(request)
    try:
        items = idx.count_items(include_hidden=True)
    except Exception:
        items = 0
    try:
        photo_pending = idx.count_pending_exif(("photo",))
        av_pending = idx.count_pending_exif(("video", "audio"))
    except Exception:
        photo_pending = av_pending = 0
    try:
        place_pending = idx.count_pending_places()   # 🆕 장소 정리(역지오코딩) 남은 곳
    except Exception:
        place_pending = 0
    try:
        from backend import bg_progress
        prog = bg_progress.snapshot()
    except Exception:
        prog = {}
    thumb = prog.get("thumb")
    vthumb = prog.get("vthumb")   # 🆕 영상 포스터(ffmpeg) — 사진 다 굽고 시작하는 별도 단계
    preview = prog.get("preview")

    # 파이프라인(실행 순서) — working = 지금 처리할 일이 남았는가.
    #   🔴 2026-06-18: 이미지(thumb/preview=사진) 다 굽고 → 영상 ffmpeg(vthumb 포스터 → preview 클립).
    stages = [
        {"id": "photo",   "label": "사진 정보 정리",       "hint": "촬영일·위치를 읽는 중",
         "working": photo_pending > 0, "count": photo_pending, "unit": "장"},
        {"id": "av",      "label": "영상·음악 정보 정리",   "hint": "재생시간·코덱을 읽는 중 (가벼움)",
         "working": av_pending > 0, "count": av_pending, "unit": "개"},
        {"id": "place",   "label": "장소 정리",            "hint": "GPS 사진의 지명을 찾는 중 (가벼움, EXIF 직후)",
         "working": place_pending > 0, "count": place_pending, "unit": "곳"},
        {"id": "thumb",   "label": "사진 미리보기 만들기",   "hint": "처음 한 번만 — 구워두면 외장하드 빼도 빨라요 (남은 것만 이어서)",
         "working": thumb is not None,
         "current": (thumb or {}).get("current"), "total": (thumb or {}).get("total")},
        {"id": "vthumb",  "label": "영상 미리보기 만들기",   "hint": "영상 위에 올리면 첫 장면이 바로 뜨게 (사진 다 만든 뒤)",
         "working": vthumb is not None,
         "current": (vthumb or {}).get("current"), "total": (vthumb or {}).get("total")},
        {"id": "preview", "label": "영상 미리보기 굽기",    "hint": "목록에서 영상 위에 올리면 바로 미리보기되게",
         "working": preview is not None,
         "current": (preview or {}).get("current"), "total": (preview or {}).get("total")},
    ]
    active_idx = next((i for i, s in enumerate(stages) if s["working"]), None)
    for i, s in enumerate(stages):
        # 🔴 2026-06-18: live = 이 단계가 _지금 실제로_ 일하는 중인가(독립). status 는 파이프라인상
        #   '첫 working 단계'만 active 로 직렬화하므로, photo 가 active 인 동안 preview(ffmpeg)가
        #   동시에 돌아도 queued 로 묶여 영상 스피너가 안 떴음. live 로 각 단계를 따로 켤 수 있게 노출.
        s["live"] = bool(s["working"])
        if active_idx is None:
            s["status"] = "done"
        elif i == active_idx:
            s["status"] = "active"
        elif i < active_idx:
            s["status"] = "done"
        else:
            s["status"] = "queued"
        s.pop("working", None)
    return {
        "ok": True,
        "items": items,
        "busy": active_idx is not None,
        "active": (stages[active_idx]["id"] if active_idx is not None else None),
        "stages": stages,
        # 하위호환(옛 배너) — 유지
        "photo_pending": photo_pending,
        "av_pending": av_pending,
    }


@router.get("/main/ping-active")
async def main_ping_active(request: Request):
    """🔴 2026-06-18: hub 활동 하트비트. 프론트가 스크롤/포인터/키 입력 시 호출 →
    _mark_ui_activity → idle-gate 가 굽기(ffmpeg/prewarm)를 즉시 양보. 캐시된 썸네일은
    thumb 엔드포인트를 안 거치므로(스크롤해도 fetch 0) 이 핸드셰이크로 '사용중=멈춤'을 보장."""
    try:
        _mark_ui_activity(request.app.state.app_state)
    except Exception:
        pass
    return {"ok": True}


@router.post("/main/add-source")
async def main_add_source(request: Request, path: str = Body(..., embed=True)):
    """＋가져오기 → 폴더 추가 = add_source + 즉시 재귀 스캔 (path-only, 원본 불변).
    pywebview pick_folder 가 준 _실제 경로_. 멱등(이미 등록된 폴더면 기존 id). (Phase D-2d)"""
    idx = _get_index(request)

    # 🔴 2026-06-13 A: 폴더 가드 — C:\ 루트·시스템 폴더는 사진 없이 수만 파일 → 통째 스캔 재앙 차단.
    _guard = _folder_guard_reason(path)
    if _guard:
        return JSONResponse({"ok": False, "error": _guard}, status_code=400)

    # 🔴 중첩 출처 방지 (2026-06-02): 이미 등록된 폴더의 _하위/상위_ 면 거부.
    #   파일은 source 1개만 가질 수 있고(path UNIQUE) 부모는 재귀 스캔하므로,
    #   중첩 박스는 부모/자식이 서로 파일을 뺏어가 0장이 되는 등 불안정 → 막고 안내.
    #   (하위 폴더 사진은 어차피 부모 박스에서 이미 보임.) 동일 폴더는 멱등 통과(재스캔).
    try:
        import os as _os
        from backend.mobile_transfer import (
            DEFAULT_INBOX_FOLDER_NAME, DEFAULT_CHAT_FOLDER_NAME,
        )
        default_labels = {DEFAULT_INBOX_FOLDER_NAME, DEFAULT_CHAT_FOLDER_NAME}
        new_norm = _os.path.normcase(_os.path.normpath(str(Path(path))))
        for s in idx.get_sources():
            sp = s.get("path") or ""
            if not sp:
                continue
            ex = _os.path.normcase(_os.path.normpath(sp))
            if new_norm == ex:
                break  # 동일 폴더 = 멱등 (아래에서 재스캔)
            if new_norm.startswith(ex + _os.sep):
                return JSONResponse({"ok": False, "error": "inside_existing",
                                     "label": s.get("label")}, status_code=409)
            if ex.startswith(new_norm + _os.sep):
                # 🔴 기본소스(받은파일함/나와의채팅)는 예외 — 부모(예: Downloads) 추가 허용.
                #   스캔이 CatchBox 앱폴더를 제외(app_base_skip_for)하므로 이중소유 없음. 2026-06-02
                if s.get("label") in default_labels:
                    continue
                return JSONResponse({"ok": False, "error": "contains_existing",
                                     "label": s.get("label")}, status_code=409)
    except Exception:
        pass  # 검사 실패해도 정상 추가 시도

    from backend.hub_scan import add_and_scan
    try:
        # 🔴 2026-06-13 P0-1: add+scan(폴더 walk)을 스레드로 → 등록 중에도 이벤트 루프 안 막힘.
        r = await asyncio.to_thread(add_and_scan, idx, path)
    except NotADirectoryError:
        return JSONResponse({"ok": False, "error": "not_a_dir"}, status_code=400)
    except Exception as e:
        logger.error("add-source failed: %s", e, exc_info=True)
        return JSONResponse({"ok": False, "error": "add_failed"}, status_code=500)
    return {
        "ok": True,
        "sourceId": r.get("source_id"),
        "scanned": r.get("scanned", 0),
        "label": r.get("label"),
        "path": r.get("path"),
    }


@router.post("/main/drive-decline")
async def main_drive_decline(request: Request, serial: str = Body("", embed=True),
                             drive: str = Body("", embed=True)):
    """🆕 '이 드라이브는 안 묻기' — 볼륨 시리얼을 config 에 기억(다신 후보로 안 띄움)."""
    cfg = request.app.state.app_state.config
    try:
        key = (serial or "").strip()
        if not key:
            return JSONResponse({"ok": False, "error": "no_serial"}, status_code=400)
        cur = list(cfg.get("declined_drive_serials", []) or [])
        if key not in cur:
            cur.append(key)
            cfg.set("declined_drive_serials", cur)
        return {"ok": True}
    except Exception as e:
        logger.debug("[drive] decline failed: %s", e, exc_info=True)
        return JSONResponse({"ok": False, "error": "decline_failed"}, status_code=500)


@router.get("/main/sources")
async def main_sources(request: Request):
    """📦 내 박스 — 등록된 출처 폴더 목록 + 박스별 장수 + 연결(존재) 여부.
    원본 폴더가 없으면(외장하드 분리 등) exists=False → '연결 안 됨' 표시용.
    isDefault(받은파일함/나와의채팅)는 제거 버튼 숨김 — 부팅 시 자동 재등록되므로."""
    idx = _get_index(request)
    try:
        from backend.mobile_transfer import (
            DEFAULT_INBOX_FOLDER_NAME, DEFAULT_CHAT_FOLDER_NAME,
        )
        default_labels = {DEFAULT_INBOX_FOLDER_NAME, DEFAULT_CHAT_FOLDER_NAME}
    except Exception:
        default_labels = {"받은파일함", "채팅"}

    out = []
    for s in idx.get_sources():
        sid = s["id"]
        p = s.get("path") or ""
        try:
            cnt = idx.count_items(source_id=sid)   # 비숨김(보이는) 항목 수
        except Exception:
            cnt = 0
        try:
            tcounts = idx.source_type_counts(sid)   # {photo,video,audio,doc} — 폴더 카드 칩
        except Exception:
            tcounts = {}
        out.append({
            "id": sid,
            "label": s.get("label") or (Path(p).name if p else f"source-{sid}"),
            "path": p,
            "count": cnt,
            "counts": tcounts,
            "exists": bool(p) and Path(p).is_dir(),
            "isDefault": (s.get("label") in default_labels),
            "lastScanned": s.get("last_scanned_at"),
        })
    return {"ok": True, "sources": out}


@router.post("/main/source-favorite")
async def main_source_favorite(request: Request, id: int = Body(..., embed=True),
                               value: bool = Body(True, embed=True)):
    """📦 내박스 ★ — 폴더(소스) 안 _보이는_ 항목 전체를 즐겨찾기 ON/OFF (대량 1쿼리)."""
    idx = _get_index(request)
    if not idx.get_source(id):
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    try:
        n = idx.set_favorite_for_source(id, bool(value))
        return {"ok": True, "changed": n}
    except Exception as e:
        logger.warning("[main] source-favorite failed: %s", e)
        return JSONResponse({"ok": False, "error": "failed"}, status_code=500)


@router.get("/main/browse")
async def main_browse(request: Request, source: int = Query(...), dir: str = Query("")):
    """📦 내 박스 탐색기 드릴다운 — 소스의 특정 폴더(dir) _직속_ 하위폴더 + 파일. (칸5-S-5)
    rel(상대경로) 기반 레벨 계산. 폴더 먼저 + 최신순(mtime desc)."""
    idx = _get_index(request)
    s = idx.get_source(source)
    if not s:
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    cur = (dir or "").replace("\\", "/").strip("/")
    prefix = (cur + "/") if cur else ""
    items = idx.list_items_for_source(source)
    folders = {}   # name -> {count, mtime}
    files = []
    for it in items:
        rel = (it.get("rel") or "").replace("\\", "/").strip("/")
        if cur:
            if not (rel == cur or rel.startswith(prefix)):
                continue
            sub = rel[len(prefix):] if rel.startswith(prefix) else ""
        else:
            sub = rel
        if "/" in sub:
            top = sub.split("/", 1)[0]
            f = folders.setdefault(top, {"count": 0, "mtime": 0, "ids": []})
            f["count"] += 1
            f["mtime"] = max(f["mtime"], int(it.get("mtime") or 0))
            f["ids"].append(it["id"])   # 폴더 선택용 — 하위 전체 item id (재귀)
        elif sub:
            files.append(it)
    folder_list = sorted(
        [{"name": n, "count": v["count"], "mtime": v["mtime"], "ids": v["ids"]}
         for n, v in folders.items()],
        key=lambda x: x["mtime"], reverse=True)
    files.sort(key=lambda it: int(it.get("mtime") or 0), reverse=True)
    file_list = [{
        "id": it["id"], "filename": it.get("filename"), "type": it.get("type"),
        "size": it.get("size") or 0, "mtime": it.get("mtime") or 0,
        "isFavorite": bool(it.get("is_favorite")),
        "thumbUrl": f"/api/main/thumb?id={it['id']}",
    } for it in files]
    parts = cur.split("/") if cur else []
    crumbs, acc = [], []
    for p in parts:
        acc.append(p)
        crumbs.append({"name": p, "dir": "/".join(acc)})
    return {
        "ok": True,
        "source": {"id": s["id"], "label": s.get("label"), "path": s.get("path")},
        "dir": cur,
        "breadcrumb": crumbs,
        "folders": folder_list,
        "files": file_list,
    }


@router.post("/main/remove-source")
async def main_remove_source(request: Request, id: int = Body(..., embed=True)):
    """출처 박스 제거 — _인덱스(DB)만_ 삭제 (items FK CASCADE).
    🔴 원본 파일/폴더 0 영향 (뷰어 철학 · 사용자 데이터 삭제 금지 규칙).
    기본 소스(받은파일함/나와의채팅)는 프론트가 제거 버튼을 숨기지만, 호출돼도
    부팅 시 register_default_sources 가 재등록하므로 무해."""
    idx = _get_index(request)
    if not idx.get_source(id):
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    removed = idx.remove_source(id)
    return {"ok": True, "removed": int(removed)}


@router.get("/main/recent-types")
async def main_recent_types(request: Request, within: int = Query(300, ge=10, le=3600)):
    """🔵 2026-06-19 최근 within초 내 추가된 항목의 type 목록 — 전송 완료 후 '받은 분류'로 이동 판단."""
    idx = _get_index(request)
    try:
        return {"ok": True, "types": idx.recent_added_types(within)}
    except Exception:
        return {"ok": True, "types": []}


@router.get("/main/legal")
async def main_legal(doc: str = Query("terms")):
    """📄 2026-06-19 설정 팝업용 — 설치파일과 _동일 원본_(installer/terms.txt·privacy.txt) 반환.
    dev=installer/, frozen=번들 legal/. 직접 작성 금지(단일 원본)."""
    import sys as _sys
    name = "privacy.txt" if doc == "privacy" else "terms.txt"
    if getattr(_sys, "frozen", False):
        base = Path(getattr(_sys, "_MEIPASS", ".")) / "legal"
    else:
        base = Path(__file__).resolve().parent.parent / "installer"
    p = base / name
    if not p.is_file():
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    try:
        text = p.read_text(encoding="utf-8-sig")   # BOM 제거
    except Exception:
        text = p.read_text(encoding="utf-8", errors="replace")
    return {"ok": True, "text": text}


@router.post("/main/open")
async def main_open(request: Request, id: int = Body(..., embed=True)):
    """파일을 윈도우 기본앱으로 열기 (out-link). PC 주인 전용.
    문서/음악 리스트 행 클릭 = 라이트박스 X → os.startfile 로 연결 프로그램 실행.
    (게스트는 CF 패스스루에 /api/main/* 없음 → owner 전용.)"""
    idx = _get_index(request)
    it = idx.get_item(id)
    if not it:
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    src = Path(it["path"])
    if not src.is_file():
        return JSONResponse({"ok": False, "error": "missing"}, status_code=404)
    import os
    # 🔵 2026-06-19 CatchBox 가 이 확장자(pptx 등)의 _기본앱_ 이면 os.startfile 이 자기 자신을
    #   재실행 → 무한 루프(깜박임). 그 경우 '연결 프로그램' 선택창으로 우회(사용자가 실제 앱 지정).
    self_default = False
    try:
        from backend import shell_integration as _shell
        self_default = _shell.is_self_default(src.suffix)
    except Exception:
        self_default = False
    try:
        if self_default:
            from backend import shell_integration as _shell
            await asyncio.to_thread(_shell.open_with_dialog, str(src))
        else:
            await asyncio.to_thread(os.startfile, str(src))   # Windows 기본앱 (비대기)
    except Exception as e:
        logger.warning("[main] open failed: %s", e)
        return JSONResponse({"ok": False, "error": "open_failed"}, status_code=500)
    return {"ok": True}


# ─────────────────────────────────────────────────────────────
# 공유박스 (owner CRUD) — 담기로 모은 가상 묶음 = 공유 단위. (2026-06-02 칸1)
#   게스트 서빙(/box/{key})은 별도 칸4. 여기는 PC 주인이 박스를 만들고 관리.
# ─────────────────────────────────────────────────────────────
def _new_share_key(idx) -> str:
    """유니크 짧은 링크 토큰 (충돌 시 재시도)."""
    import secrets
    for _ in range(6):
        cand = secrets.token_urlsafe(6).replace("-", "").replace("_", "")
        cand = (cand or secrets.token_hex(4))[:8]
        if not idx.get_share_by_key(cand):
            return cand
    return secrets.token_hex(6)


@router.post("/main/share/create")
async def main_share_create(request: Request, name: str = Body(""), ids: list = Body(default=[])):
    """공유박스 생성 — 담은 item_id 묶음 + 이름 → key 발급 (파일복사 0, 가상 참조)."""
    idx = _get_index(request)
    key = _new_share_key(idx)
    sid = idx.create_share(key, name, [int(i) for i in (ids or [])])
    _kick_share_bake(request, ids)   # 🆕 게스트용 프리뷰/포스터/클립 배경 굽기(C: 포함)
    return {"ok": True, "id": sid, "key": key, "count": len(ids or [])}


@router.post("/main/highlight-share")
async def main_highlight_share(request: Request, storyId: str = Body(...),
                               name: str = Body(""), ids: list = Body(default=[])):
    """하이라이트 카드 → _자동_ 공유박스. 스토리당 고정 키(hl_)로 1개만 재사용(무한 중복 방지).
    is_auto=1 로 표시 → 공유박스 관리목록에서 '자동' 탭으로 분리(삭제 X, 컬렉션 보존)."""
    idx = _get_index(request)
    # 🔴 공유 키는 _ASCII_ 여야 함(/box/{key} 라우팅·DB 매칭). str.isalnum() 은 한글도 통과시켜
    #   "hl_season-여름-2025" 같은 한글 키 → box 페이지가 못 찾던 버그(2026-06-11). 비-ASCII 가
    #   섞였으면 원본 해시를 붙여 ASCII 고정 + 충돌 방지.
    raw = str(storyId)
    safe = "".join(ch for ch in raw if ch.isascii() and (ch.isalnum() or ch in "_-"))[:40]
    if not safe or not all(ch.isascii() for ch in raw):
        import hashlib
        safe = ((safe + "_") if safe else "") + hashlib.md5(raw.encode("utf-8")).hexdigest()[:8]
        safe = safe[:48]
    key = "hl_" + safe
    existing = idx.get_share_by_key(key)
    if existing:
        # 🔴 2026-06-10: 재사용 시 itemIds _보충_ — 옛날에 빈/오래된 채로 만들어진 자동공유가
        #   영영 비어 "클릭해도 안 열리던" 버그. 현재 카드의 itemIds 를 add(중복은 INSERT IGNORE).
        try:
            idx.add_share_items(existing["id"], [int(i) for i in (ids or [])])
        except Exception:
            pass
        _kick_share_bake(request, ids)   # 🆕 게스트용 캐시 굽기
        return {"ok": True, "key": key, "id": existing["id"], "reused": True}
    sid = idx.create_share(key, name, [int(i) for i in (ids or [])], is_auto=True)
    _kick_share_bake(request, ids)   # 🆕 게스트용 캐시 굽기
    return {"ok": True, "key": key, "id": sid}


@router.get("/main/share/list")
async def main_share_list(request: Request):
    """공유박스 목록 (이름·항목수·표지·생성시각)."""
    idx = _get_index(request)
    out = []
    for s in idx.list_shares():
        cov = s.get("cover_item_id")
        out.append({
            "id": s["id"], "key": s["key"],
            "name": s.get("name") or "공유박스",
            "count": s.get("count", 0),
            "coverUrl": (f"/api/main/thumb?id={cov}" if cov else None),
            "createdAt": s.get("created_at"),
            "isPublic": bool(s.get("is_public")),   # 칸5-B: 공개/비공개
            "hasPassword": bool(s.get("password")),   # 칸5-D
            "allowUpload": bool(s.get("allow_upload")),
            "isAuto": bool(s.get("is_auto")),   # 자동생성(하이라이트) — 관리 탭 분리
        })
    return {"ok": True, "shares": out}


@router.post("/main/share/add")
async def main_share_add(request: Request, id: int = Body(...), ids: list = Body(default=[])):
    """기존 박스에 항목 추가 (다음 칸 '기존 박스에 담기'용)."""
    idx = _get_index(request)
    if not idx.get_share(id):
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    n = idx.add_share_items(id, [int(i) for i in (ids or [])])
    _kick_share_bake(request, ids)   # 🆕 추가 항목도 게스트용 캐시 굽기
    return {"ok": True, "added": n}


@router.post("/main/share/remove-items")
async def main_share_remove_items(request: Request, id: int = Body(...), ids: list = Body(default=[])):
    """박스에서 항목 빼기 (편집)."""
    idx = _get_index(request)
    if not idx.get_share(id):
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    n = idx.remove_share_items(id, [int(i) for i in (ids or [])])
    return {"ok": True, "removed": n}


@router.post("/main/share/rename")
async def main_share_rename(request: Request, id: int = Body(...), name: str = Body("")):
    idx = _get_index(request)
    if not idx.get_share(id):
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    idx.rename_share(id, name)
    return {"ok": True}


# ── 칸5-D (2026-06-04): 박스 보안옵션 — 비밀번호 + 올리기 허용 (v5 모델 미러) ──
def _validate_box_password(value):
    """4~8자 ASCII 영문/숫자. None/"" = 비번 없음(제거). (v5 _validate_password 미러.)"""
    if value is None:
        return ""
    s = str(value).strip()
    if s == "":
        return ""
    if not (s.isascii() and s.isalnum() and 4 <= len(s) <= 8):
        raise ValueError("비밀번호는 4~8자리 영문/숫자")
    return s


@router.post("/main/share/options")
async def main_share_options(request: Request, id: int = Body(...),
                             password: Optional[str] = Body(None),
                             allow_upload: Optional[bool] = Body(None)):
    """박스 보안옵션 설정 (owner). 비번(4~8 영숫자, ""=제거) + 📤 올리기 허용."""
    idx = _get_index(request)
    if not idx.get_share(id):
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    kwargs = {}
    if password is not None:
        try:
            kwargs["password"] = _validate_box_password(password)
        except ValueError as e:
            return JSONResponse({"ok": False, "error": "invalid_password",
                                 "message": str(e)}, status_code=400)
    if allow_upload is not None:
        kwargs["allow_upload"] = bool(allow_upload)
    idx.set_share_options(id, **kwargs)
    s = idx.get_share(id)
    # 공개 박스면 옵션(비번/올리기) 변경을 OG 카드에 반영.
    if s.get("is_public"):
        _push_box_og(request, s, "put")
    return {"ok": True, "id": id,
            "hasPassword": bool(s.get("password")),
            "allowUpload": bool(s.get("allow_upload"))}


@router.post("/main/share/remove")
async def main_share_remove(request: Request, id: int = Body(..., embed=True)):
    """공유박스 삭제 — 가상 묶음만 제거. 🔴 원본 파일·인덱스 0 영향.
    ⚠️ embed=True 필수 — body 파라미터가 id 하나뿐이라, 없으면 FastAPI 가 본문을
       {"id":N} 가 아니라 벌거벗은 N 으로 기대 → 422 (삭제 실패 버그, 2026-06-05 fix)."""
    idx = _get_index(request)
    s = idx.get_share(id)
    if not s:
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    was_public = bool(s.get("is_public"))
    idx.remove_share(id)
    # 공개 박스를 삭제한 경우 = 공개 0개 되면 마스터 자동 OFF (visibility 와 동일 규칙).
    if was_public:
        _push_box_og(request, s, "delete")   # OG 카드 KV 제거
        await _derive_master_after_unpublish(request)
    return {"ok": True}


# ── 칸5-B (2026-06-04): 공개/비공개 + 마스터 자동유도 ─────────────
async def _derive_master_after_unpublish(request: Request) -> None:
    """공개 박스가 줄어든 뒤(비공개 전환 or 삭제) 공개 0개면 마스터 자동 OFF."""
    idx = _get_index(request)
    state = request.app.state.app_state
    try:
        from backend.api_system import external_master_disable, _EXTERNAL_SHARE_CONFIG_KEY
        master_on = bool(state.config.get(_EXTERNAL_SHARE_CONFIG_KEY, False))
        if idx.count_public_shares() == 0 and master_on:
            await external_master_disable(state)
    except Exception as e:
        logger.warning("[share] master auto-off skipped: %s", e)


@router.post("/main/share/visibility")
async def main_share_visibility(request: Request, id: int = Body(...), is_public: bool = Body(...)):
    """공유박스 공개/비공개 전환 + 마스터 자동유도 (사용자 모델: "공개 박스 ≥1개면 외부 ON").

    공개(True)   → is_public=1. 첫 공개 박스면 외부 마스터 자동 ON (그 순간 UPnP/IPv6 탐지).
                  도달 불가(CGNAT/카페)여도 박스는 공개 유지 → UI 가 3갈래 안내(수동 공유기).
                  외부 URL = https://catchbox.co.kr/box/{token}?k={key} (Worker 라우팅=칸5-C).
    비공개(False) → is_public=0. 남은 공개 박스 0개면 마스터 자동 OFF (KV unregister 등).
    """
    idx = _get_index(request)
    state = request.app.state.app_state
    s = idx.get_share(id)
    if not s:
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)

    if not is_public:
        # 공개 → 비공개: 즉시. 남은 공개 0개면 마스터 자동 OFF.
        idx.set_share_public(id, False)
        _push_box_og(request, s, "delete")   # OG 카드 KV 제거
        await _derive_master_after_unpublish(request)
        return {"ok": True, "id": id, "is_public": False,
                "url": _box_lan_url(request, s["key"])}

    # 비공개 → 공개: 🔴 외부 도달 가능할 때만 공개 확정 (안 되면 비공개 유지 + 정직 안내).
    from backend.api_system import external_master_enable, _EXTERNAL_SHARE_CONFIG_KEY
    master_on = bool(state.config.get(_EXTERNAL_SHARE_CONFIG_KEY, False))
    if master_on:
        # 이미 다른 공개 박스로 마스터 ON → 도달성만 조회.
        try:
            from backend.api_share import _external_share_status
            ext = _external_share_status(state)
        except Exception:
            ext = {"ready": False, "reason": "internal_error", "message": ""}
    else:
        # 첫 공개 박스 → 그 순간 UPnP/IPv6 탐지 (도달 불가 시 마스터 자동 revert).
        ext = await external_master_enable(state, revert_if_not_ready=True)

    if not ext.get("ready"):
        # 외부 안 되면 공개 못 켬 → 비공개 유지. UI 가 3갈래(carfe/공유기) 안내.
        return {"ok": True, "id": id, "is_public": False,
                "external_ready": False,
                "reason": ext.get("reason", ""),
                "message": ext.get("message", ""),
                "url": _box_lan_url(request, s["key"])}

    # 도달 OK → 공개 확정.
    idx.set_share_public(id, True)
    _push_box_og(request, s, "put")   # OG 카드 KV 등록 (카톡 미리보기)
    return {"ok": True, "id": id, "is_public": True,
            "external_ready": True, "reason": ext.get("reason", "ok"),
            "url": _box_public_url(request, s["key"]) or _box_lan_url(request, s["key"])}


# ── 칸4-D: 공유박스 LAN 링크 + QR (실사용 진입점) ──────────────
def _box_lan_url(request: Request, key: str) -> str:
    """같은 Wi-Fi 게스트가 여는 박스 주소: http://<lan-ip>:<port>/box/{key}."""
    state = request.app.state.app_state
    try:
        from backend.mobile_transfer import refresh_lan_ip
        lan_ip = refresh_lan_ip(state)
    except Exception:
        lan_ip = getattr(state, "lan_ip", "") or "127.0.0.1"
    port = getattr(state, "port", 0) or 8000
    return f"http://{lan_ip}:{port}/box/{key}"


def _box_public_url(request: Request, key: str) -> str:
    """외부 공개 박스 주소: https://catchbox.co.kr/box/{token}?k={key}. user_token 없으면 ""."""
    state = request.app.state.app_state
    ut = (getattr(getattr(state, "_share_v5", None), "user_token", "") or "").lower()
    return f"https://catchbox.co.kr/box/{ut}?k={key}" if ut else ""


def _box_active_url(request: Request, share: dict) -> str:
    """🔴 박스당 링크 _하나_ (단순화 2026-06-04): 공개면 공개주소, 비공개면 LAN 주소.
    (둘 다 노출 X — 공개링크면 같은 Wi-Fi 도 자동 직결, LAN 은 외부 안 되는 사람용.)"""
    if share.get("is_public"):
        pub = _box_public_url(request, share["key"])
        if pub:
            return pub
    return _box_lan_url(request, share["key"])


@router.get("/main/share/link")
async def main_share_link(request: Request, key: str = Query(...)):
    """공유박스 링크 (복사용) — 박스 상태에 따라 _하나_: 공개=공개주소 / 비공개=LAN."""
    idx = _get_index(request)
    s = idx.get_share_by_key(key)
    if not s:
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    return {"ok": True, "key": key, "name": s.get("name") or "공유박스",
            "is_public": bool(s.get("is_public")), "url": _box_active_url(request, s)}


@router.get("/main/share/qr")
async def main_share_qr(request: Request, key: str = Query(...)):
    """공유박스 링크 QR PNG (공개=공개주소 / 비공개=LAN). qrcode 라이브러리."""
    idx = _get_index(request)
    s = idx.get_share_by_key(key)
    if not s:
        return Response(content="not found", status_code=404)
    url = _box_active_url(request, s)
    try:
        import qrcode as _qrcode  # type: ignore
        import io as _io
        img = _qrcode.make(url)
        buf = _io.BytesIO()
        img.save(buf, format="PNG")
        return Response(content=buf.getvalue(), media_type="image/png",
                        headers={"Cache-Control": "no-store"})
    except ImportError:
        return Response(content="qrcode 패키지가 필요합니다.", status_code=503)
    except Exception as e:
        logger.exception("box QR failed: %s", e)
        return Response(content=str(e), status_code=500)


# ═════════════════════════════════════════════════════════════════
# 칸4 (2026-06-02): 공유박스 게스트 LAN 서빙 — /api/box/{key}/* (읽기전용)
#   · LAN 클라이언트는 middleware_lan_only 무조건 통과 → LAN 자동 노출.
#     외부 IP 는 _EXTERNAL_ALLOW_PATTERNS 미등록 = 차단(칸5에서 개방 + CF).
#   · 게스트는 key 로만 접근. 🔴 각 데이터 요청은 id ∈ box 멤버십 검증 →
#     임의 item_id 열람 차단 (key 안다고 라이브러리 전체 못 봄).
#   · 읽기전용: 즐겨찾기/삭제/업로드/소셜 없음. 보기 + 다운로드만.
# ═════════════════════════════════════════════════════════════════

def _box_item_to_dict(it: dict, key: str, disconnected: bool = False) -> dict:
    """DB row → 게스트용 아이템 (URL 은 /api/box/{key}/* 로). path 안 노출.
    disconnected=호스트의 외장하드 분리된 항목(캐시 있어 표시) → 영상 Clip 배지 + 5초 클립만 재생."""
    iid = it["id"]
    d = {
        "id": iid,
        "type": it["type"],
        "filename": it["filename"],
        "rel": it.get("rel", ""),
        "size": it.get("size", 0),
        "width": it.get("width"),
        "height": it.get("height"),
        "duration": it.get("duration"),
        "takenAt": it.get("taken_at"),
        "addedAt": it.get("added_at"),
        "isFavorite": False,                 # 게스트엔 무의미
        "thumbUrl": f"/api/box/{key}/thumb?id={iid}",
        "previewUrl": f"/api/box/{key}/thumb?id={iid}&size=preview",
        "clipUrl": f"/api/box/{key}/clip?id={iid}",
        "streamUrl": f"/api/box/{key}/stream?id={iid}",
        "downloadUrl": f"/api/box/{key}/stream?id={iid}&download=1",
    }
    if disconnected:
        d["disconnected"] = True
    return d


def _resolve_box(request: Request, key: str):
    """key → (share dict, item_id set, idx). 없으면 (None, None, idx)."""
    idx = _get_index(request)
    s = idx.get_share_by_key(key)
    if not s:
        return None, None, idx
    return s, set(idx.get_share_item_ids(s["id"])), idx


def safe_box_folder(name: str) -> str:
    """박스 이름 → 안전한 폴더명 (Windows 금지문자/제어문자 제거, 60자). (칸5-D-3)"""
    s = (name or "공유박스").strip()
    for ch in '<>:"/\\|?*':
        s = s.replace(ch, "_")
    s = "".join(c for c in s if ord(c) >= 32)   # 제어문자 제거
    s = s.rstrip(". ")                           # Windows 끝 점/공백 금지
    return s[:60].strip() or "공유박스"


def box_upload_dirs(s: dict):
    """게스트 업로드 저장 경로 = (받은파일함 root, 받은파일함/{박스이름}/).
    🔴 박스별 분리: 친구·가족·지인 업로드가 섞이지 않게 + 폴더째 정리 용이. (칸5-D-3)
    🔴 칸5-S-3: 설정의 받은파일함 경로(get_transfer_base)를 따름 (외장하드 등 반영)."""
    try:
        from backend.mobile_transfer import get_transfer_base
        root_inbox = Path(get_transfer_base("default"))
    except Exception:
        root_inbox = Path.home() / "Downloads" / "CatchBox" / "받은파일함"
    return root_inbox, root_inbox / safe_box_folder(s.get("name"))


# ── 칸5-OG (2026-06-04): 공유박스 OG 카드 (카톡 미리보기) ──────────
def _box_og_date_range(items) -> str:
    """박스 아이템 taken_at min~max → "24년 10월 2일~6일" 식."""
    import datetime
    ts = [int(it.get("taken_at") or it.get("mtime") or 0) for it in items]
    ts = [t for t in ts if t > 0]
    if not ts:
        return ""
    a = datetime.datetime.fromtimestamp(min(ts))
    b = datetime.datetime.fromtimestamp(max(ts))
    ymd = lambda d: f"{d.year % 100}년 {d.month}월 {d.day}일"
    if a.year == b.year and a.month == b.month and a.day == b.day:
        return ymd(a)
    if a.year == b.year and a.month == b.month:
        return f"{a.year % 100}년 {a.month}월 {a.day}일~{b.day}일"
    return f"{ymd(a)}~{ymd(b)}"


def _box_og_thumb(items):
    """대표 이미지 1장 b64 (첫 사진 → 없으면 첫 영상 프레임). _build_og_sprite 재사용(파일 1개=1×1)."""
    from backend.api_share_v5 import _build_og_sprite
    for it in items:
        if it.get("type") == "photo":
            try:
                t = _build_og_sprite(Path(it["path"]))
                if t:
                    return t
            except Exception:
                pass
            break
    for it in items:
        if it.get("type") == "video":
            try:
                from backend.api_share_video import _ffmpeg_paths, _build_sprite, _sprite_path
                ffmpeg, _ = _ffmpeg_paths()
                if ffmpeg:
                    v = Path(it["path"])
                    sp = _sprite_path(v, 0)
                    if not (sp.is_file() and sp.stat().st_size > 0):
                        _build_sprite(ffmpeg, v, sp, seek_sec=1.0)
                    if sp.is_file():
                        return _build_og_sprite(sp)
            except Exception:
                pass
            break
    return None


def _build_box_og_meta(idx, share: dict) -> dict:
    """공유박스 → OG_META. 타입별 이모지(📷/🎬/🎵/☁️) + count·용량·설정 (Worker 가 카드 구성)."""
    items = idx.query_items_by_ids(idx.get_share_item_ids(share["id"]))
    count = len(items)
    total_size = sum(int(it.get("size") or 0) for it in items)
    has = {"photo": False, "video": False, "audio": False, "file": False}
    for it in items:
        t = it.get("type")
        if t in ("photo", "video", "audio"):
            has[t] = True
        else:
            has["file"] = True   # doc/other
    parts = [n for n, k in (("사진", "photo"), ("영상", "video"), ("음악", "audio"), ("파일", "file")) if has[k]]
    type_text = "·".join(parts) or "파일"
    # 🔴 사용자 스펙: 파일 섞이면 ☁️, 음악 🎵, 영상만 🎬, 그 외(사진/사진영상) 📷
    if has["file"]:
        emoji = "☁️"
    elif has["audio"]:
        emoji = "🎵"
    elif has["video"] and not has["photo"]:
        emoji = "🎬"
    else:
        emoji = "📷"
    meta = {
        "folder": share.get("name") or "공유박스",
        "date_range": _box_og_date_range(items),
        "count": count,
        "total_size": total_size,
        "type_text": type_text,
        "type_emoji": emoji,
        "has_password": bool(share.get("password")),
        "allow_upload": bool(share.get("allow_upload")),
        "is_box": True,
    }
    thumb = _box_og_thumb(items)
    if thumb:
        meta["thumb_b64"] = thumb
    return meta


def _push_box_og(request: Request, share: dict, action: str = "put") -> None:
    """박스 OG meta KV 동기화 (공개 시 put / 비공개·삭제 시 delete). fire-and-forget."""
    try:
        state = request.app.state.app_state
        ut = (getattr(getattr(state, "_share_v5", None), "user_token", "") or "").lower()
        if not ut:
            return
        from backend.api_share_v5 import _og_meta_fire_and_forget
        if action == "delete":
            _og_meta_fire_and_forget(state, ut, share["key"], None, action="delete")
        else:
            meta = _build_box_og_meta(_get_index(request), share)
            _og_meta_fire_and_forget(state, ut, share["key"], meta, action="put")
    except Exception:
        logger.debug("[box-og] push failed", exc_info=True)


def _box_locked(request: Request, s: dict) -> bool:
    """비번 설정된 박스인데 cookie 미통과 → True(잠김). (v5 cm_v5_pwd_{key} 패턴 미러.)"""
    pw = s.get("password")
    if not pw:
        return False
    cookie = (request.cookies.get(f"cm_box_pwd_{s['key']}") or "").strip()
    return cookie != pw


@router.post("/box/{key}/verify-password")
async def box_verify_password(request: Request, key: str,
                              password: str = Body(..., embed=True)):
    """게스트 비번 입력 → 검증 성공 시 cookie cm_box_pwd_{key} 발급(24h)."""
    s, ids, idx = _resolve_box(request, key)
    if s is None:
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    pw = s.get("password")
    if not pw:
        return {"ok": False, "error": "no_password_set"}
    if (password or "").strip() != pw:
        return JSONResponse({"ok": False, "error": "wrong_password"}, status_code=403)
    resp = JSONResponse({"ok": True})
    resp.set_cookie(key=f"cm_box_pwd_{key}", value=pw, max_age=24 * 60 * 60,
                    path="/", httponly=True, samesite="lax")
    return resp


@router.get("/box/{key}/meta")
async def box_meta(request: Request, key: str):
    """게스트 박스 메타 — 이름 + 타입별 카운트 + 보안옵션. (어댑터가 SPA 형태로 매핑.)"""
    s, ids, idx = _resolve_box(request, key)
    if s is None:
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    has_pw = bool(s.get("password"))
    allow_upload = bool(s.get("allow_upload"))
    if _box_locked(request, s):
        # 🔒 잠김 — 이름만 노출, 콘텐츠 0 (게스트는 비번 화면). 비번 통과 후 재요청.
        return {
            "ok": True, "name": s.get("name") or "공유박스",
            "count": 0, "groups": {"photo": 0, "video": 0, "audio": 0, "doc": 0},
            "hasPassword": True, "locked": True, "allowUpload": allow_upload,
        }
    items = idx.query_items_by_ids(idx.get_share_item_ids(s["id"]))  # 비숨김·순서보존
    groups = {"photo": 0, "video": 0, "audio": 0, "doc": 0}
    for it in items:
        t = it["type"]
        groups[t if t in ("photo", "video", "audio") else "doc"] += 1
    return {
        "ok": True,
        "name": s.get("name") or "공유박스",
        "count": len(items),
        "groups": groups,
        "hasPassword": has_pw, "locked": False, "allowUpload": allow_upload,
    }


@router.get("/box/{key}/photos")
async def box_photos(
    request: Request, key: str,
    type: Optional[str] = Query(None, description="photo|video|audio|doc"),
    page: int = Query(1, ge=1),
    limit: int = Query(80, ge=1, le=500),
):
    """게스트 박스 아이템 리스트 (타입 필터 + 페이지네이션). 박스 항목 안에서만."""
    s, ids, idx = _resolve_box(request, key)
    if s is None:
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    if _box_locked(request, s):
        return JSONResponse({"ok": False, "error": "needs_password"}, status_code=401)
    items = idx.query_items_by_ids(idx.get_share_item_ids(s["id"]))  # 비숨김·순서보존
    # 'media'=사진+영상(격자) / 'files'=문서+기타+음악(리스트). 그 외는 그룹 매핑(doc=doc+other 등).
    if type == "media":
        types = ["photo", "video"]
    elif type == "files":
        types = ["doc", "other", "audio"]
    else:
        types = _resolve_types(type)
    if types:
        items = [it for it in items if it["type"] in types]
    total = len(items)
    offset = (page - 1) * limit
    page_items = items[offset:offset + limit]
    # 🔵 호스트 외장하드 분리 판정 — 분리된 소스 영상은 Clip 배지 + 5초 클립만(원본 못 읽음).
    _filt = _disconnected_render_filter(idx, _hub_cache_dir(request))
    _disc = _filt[0] if _filt else set()
    return {
        "ok": True,
        "items": [_box_item_to_dict(it, key, disconnected=(it.get("source_id") in _disc))
                  for it in page_items],
        "page": page,
        "hasMore": offset + limit < total,
        "total": total,
    }


@router.get("/box/{key}/thumb")
async def box_thumb(request: Request, key: str, id: int = Query(...), size: str = Query("")):
    """게스트 썸네일 — 🔴 id 가 이 박스 항목인지 검증 후 서빙."""
    s, ids, idx = _resolve_box(request, key)
    if s is None:
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    if _box_locked(request, s):
        return JSONResponse({"ok": False, "error": "needs_password"}, status_code=401)
    if id not in ids:
        return JSONResponse({"ok": False, "error": "not_in_box"}, status_code=403)
    it = idx.get_item(id)
    if not it:
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    return await _serve_thumb(request, it, size, local=False)   # 게스트·모바일 = 작은 프리뷰


@router.post("/box/{key}/upload")
async def box_upload(request: Request, key: str, files: list[UploadFile] = File(...)):
    """게스트 업로드 (칸5-D-2) — allow_upload 박스만. 받은파일함 저장 → DB 등록 → 박스에 추가.
    🔴 비번 박스면 cookie 통과 필수. 외부 공개 박스도 middleware 가 이 경로 허용(공개+POST)."""
    import shutil
    s, ids, idx = _resolve_box(request, key)
    if s is None:
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    if _box_locked(request, s):
        return JSONResponse({"ok": False, "error": "needs_password"}, status_code=401)
    if not s.get("allow_upload"):
        return JSONResponse({"ok": False, "error": "upload_not_allowed"}, status_code=403)

    # 🔴 박스별 분리: 받은파일함/{박스이름}/ (친구·가족 등 박스별 구분·정리 용이).
    root_inbox, dest = box_upload_dirs(s)
    try:
        dest.mkdir(parents=True, exist_ok=True)
    except Exception:
        return JSONResponse({"ok": False, "error": "no_inbox"}, status_code=500)

    saved_paths = []
    for uf in (files or []):
        name = Path(uf.filename or "file").name
        if not name:
            continue
        dst = dest / name
        if dst.exists():
            stem, suf = dst.stem, dst.suffix
            n = 1
            while (dest / f"{stem} ({n}){suf}").exists():
                n += 1
            dst = dest / f"{stem} ({n}){suf}"
        try:
            def _write(src_file, dpath):
                with open(dpath, "wb") as out:
                    shutil.copyfileobj(src_file, out)
            await asyncio.to_thread(_write, uf.file, dst)
            saved_paths.append(dst)
        except Exception as e:
            logger.warning("[box] guest upload save failed %s: %s", name, e)
        finally:
            try:
                await uf.close()
            except Exception:
                pass

    if not saved_paths:
        return JSONResponse({"ok": False, "error": "no_files"}, status_code=400)

    # 받은파일함 root 재귀 스캔 → 새 파일(하위 박스폴더 포함) DB 등록 → 이 박스에 추가.
    added_ids = []
    try:
        from backend.hub_scan import scan_source
        root_norm = str(root_inbox)
        src = next((x for x in idx.get_sources() if x["path"] == root_norm), None)
        sid = src["id"] if src else idx.add_source(root_norm, "받은파일함")
        await asyncio.to_thread(scan_source, idx, sid, root_norm)
        for p in saved_paths:
            it = idx.get_item_by_path(str(p))
            if it:
                added_ids.append(int(it["id"]))
        if added_ids:
            idx.add_share_items(s["id"], added_ids)
    except Exception as e:
        logger.warning("[box] guest upload index/add failed: %s", e)

    # 🔔 알림 (칸5-D-4): 채팅 타임라인에 "새 파일 도착" 메시지 → 기존 채팅 도착 알림
    #   (창 소환·작업표시줄 깜빡 + 포커스 시 자동 리프레시)이 그대로 동작. (사용자 결정)
    try:
        from backend.api_catchlink import append_box_arrival
        await append_box_arrival(s.get("name"), len(added_ids) or len(saved_paths))
    except Exception:
        pass

    return {"ok": True, "saved": len(saved_paths), "added": len(added_ids)}


@router.get("/box/{key}/stream")
async def box_stream(request: Request, key: str, id: int = Query(...), download: int = Query(0)):
    """게스트 원본 스트림/다운로드 — 🔴 id 멤버십 검증 후 서빙."""
    s, ids, idx = _resolve_box(request, key)
    if s is None:
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    if _box_locked(request, s):
        return JSONResponse({"ok": False, "error": "needs_password"}, status_code=401)
    if id not in ids:
        return JSONResponse({"ok": False, "error": "not_in_box"}, status_code=403)
    it = idx.get_item(id)
    if not it:
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    return await _serve_stream(request, it, download)


@router.get("/box/{key}/clip")
async def box_clip(request: Request, key: str, id: int = Query(...)):
    """🔵 2026-06-20 게스트 박스 5초 미리보기 클립 — 호스트 외장하드 분리 시 _유일한_ 영상 재생 수단.
    캐시된 클립(videos/, 경로해시)만 서빙 → 원본 없어도 OK. 없으면 404(프론트가 스틸 폴백)."""
    s, ids, idx = _resolve_box(request, key)
    if s is None:
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    if _box_locked(request, s):
        return JSONResponse({"ok": False, "error": "needs_password"}, status_code=401)
    if id not in ids:
        return JSONResponse({"ok": False, "error": "not_in_box"}, status_code=403)
    it = idx.get_item(id)
    if not it or it.get("type") != "video":
        return JSONResponse({"ok": False, "error": "not_video"}, status_code=404)
    src = Path(it["path"])
    cache_dir = _hub_cache_dir(request) / "videos"
    cache_final = _hub_video_cache_path(cache_dir, src, 5)   # 경로해시 — 분리돼도 조회 가능
    if cache_final.is_file() and cache_final.stat().st_size > 0:
        return FileResponse(
            str(cache_final), media_type="video/mp4",
            headers={"Accept-Ranges": "bytes", "Cache-Control": "private, max-age=86400",
                     "X-CatchBox-Transcode": "clip"})
    # 캐시 없음 + 원본 있으면 그때 생성(호스트 드라이브 연결 상태) → 다음부턴 캐시 히트.
    if src.is_file():
        from backend.api_share_video import _ffmpeg_paths
        ffmpeg, _ = _ffmpeg_paths()
        if ffmpeg:
            cache_tmp = cache_final.with_name(f"{cache_final.stem}.{_next_tc_seq()}.part")
            return StreamingResponse(
                _progressive_video_stream(ffmpeg, src, cache_tmp, cache_final, 5,
                                          it.get("duration")),
                media_type="video/mp4",
                headers={"Cache-Control": "no-store", "X-CatchBox-Transcode": "progressive"})
    return JSONResponse({"ok": False, "error": "missing"}, status_code=404)


@router.get("/box/{key}/zip")
async def box_zip(request: Request, key: str):
    """🔵 2026-06-19 게스트 박스 전체 다운로드 — 박스 항목 전부를 ZIP 스트림으로.
    무압축(STORED, 미디어는 이미 압축됨) + 청크 스트림 → 큰 박스도 메모리 적게. 읽기전용."""
    import zipfile
    from urllib.parse import quote
    s, ids, idx = _resolve_box(request, key)
    if s is None:
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    if _box_locked(request, s):
        return JSONResponse({"ok": False, "error": "needs_password"}, status_code=401)
    items = idx.query_items_by_ids(idx.get_share_item_ids(s["id"]))
    files = []
    used = set()
    for it in items:
        raw = it.get("path")
        if not raw:
            continue
        fp = Path(raw)
        if not fp.is_file():
            continue
        name = it.get("filename") or fp.name
        if name in used:   # 같은 파일명 → " (2)" 로 구분
            stem, dot, ext = name.rpartition(".")
            i = 2
            while True:
                cand = (f"{stem} ({i}).{ext}" if dot else f"{name} ({i})")
                if cand not in used:
                    name = cand
                    break
                i += 1
        used.add(name)
        files.append((fp, name))
    if not files:
        return JSONResponse({"ok": False, "error": "empty"}, status_code=404)

    class _Sink:
        def __init__(self): self.buf = bytearray()
        def write(self, b): self.buf += b; return len(b)
        def flush(self): pass

    def _gen():
        sink = _Sink()
        zf = zipfile.ZipFile(sink, "w", zipfile.ZIP_STORED, allowZip64=True)
        for fp, name in files:
            try:
                with zf.open(name, "w") as dest, open(fp, "rb") as src:
                    while True:
                        chunk = src.read(1 << 20)
                        if not chunk:
                            break
                        dest.write(chunk)
                        if sink.buf:
                            yield bytes(sink.buf); del sink.buf[:]
            except Exception:
                logger.debug("[box-zip] skip %s", fp, exc_info=True)
            if sink.buf:
                yield bytes(sink.buf); del sink.buf[:]
        zf.close()
        if sink.buf:
            yield bytes(sink.buf); del sink.buf[:]

    zip_name = safe_box_folder(s.get("name")) + ".zip"
    cd = "attachment; filename=\"catchbox.zip\"; filename*=UTF-8''" + quote(zip_name)
    return StreamingResponse(_gen(), media_type="application/zip",
                             headers={"Content-Disposition": cd})
