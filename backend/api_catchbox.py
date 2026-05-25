"""
CatchBox - CatchBox Module (V3 CATCHBOX-REARCH v1.0)

로컬 라이브러리 소스 관리 + 폴더 브라우저 + HTTP Range 스트리밍 + 썸네일 큐.

분리 경위: 2026-04-17 리팩토링 2단계 (backend/api.py 6,600줄 → 모듈 분리) 7번째 추출.

설계 원칙:
  - DB 없음. catchbox_sources.json + catchbox_ui.json 만 사용.
  - 모든 rel 은 source root 기준 POSIX 상대경로 + query(?rel=...) 전달.
  - folder_mode=1 : 1-depth iterdir, folder_mode=0 : flatten walk + 메모리 캐시.
  - 썸네일 우선순위: same-basename image → ffmpeg 캐시 → placeholder.

엔드포인트 (11개):
  - GET  /catchbox/home-feed            : V4 홈 뷰 집계
  - GET  /catchbox/sources              : 소스 목록
  - POST /catchbox/sources              : 소스 추가
  - DELETE /catchbox/sources/{id}       : 소스 제거
  - POST /catchbox/pick-folder          : pywebview 네이티브 폴더 선택
  - GET  /catchbox/ui-state             : UI 상태 조회
  - POST /catchbox/ui-state             : UI 상태 업데이트
  - GET  /catchbox/list                 : 폴더/플랫 항목 목록 (페이지네이션)
  - GET  /catchbox/meta                 : 개별 파일 메타 (플레이어용)
  - GET  /catchbox/thumb/{id}           : 썸네일 서빙 (비차단 + 큐)
  - GET  /catchbox/stream/{id}          : HTML5 video/audio + Range 스트리밍

DI 싱글톤: `_catchbox_mgr`, `_start_thumb_queue`, `_get_catchbox`,
          `_cbx_notify_thumb_ready`, `_cbx_publish_items_changed`
          (api.py 가 re-export 하여 다른 모듈들과 호환 유지)

순환 참조 회피: backend.api 의 `manager`, `mobile_chat_mgr`, `_vault_guess_mime` 은
함수 호출 시점 지연 import.
"""

import asyncio
import logging
from pathlib import Path
from typing import Optional
from urllib.parse import unquote as _cbx_unquote

from fastapi import APIRouter, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel

from backend.catchbox import CatchBoxManager

logger = logging.getLogger("catchbox.api.catchbox")

router = APIRouter()


# ---------------------------------------------------------------------------
# Module-level singleton + DI helpers
# ---------------------------------------------------------------------------

_catchbox_mgr: CatchBoxManager | None = None


def _start_thumb_queue(mgr: CatchBoxManager) -> None:
    """ThumbnailQueue 를 안전하게 시작한다.

    worker thread 에서 호출되면 event loop 을 얻을 수 없으므로
    그 경우 skip 하고, 다음에 async 컨텍스트에서 재시도한다.
    """
    if mgr.thumb_queue is not None:
        return  # 이미 시작됨
    try:
        from backend.catchbox import ThumbnailQueue as _ThumbQueue
        loop: asyncio.AbstractEventLoop | None = None
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            try:
                loop = asyncio.get_event_loop()
            except RuntimeError:
                pass
        if loop is None or loop.is_closed():
            logger.warning("[catchbox] thumb queue deferred — no event loop in current thread")
            return
        # 2026-05-14 (FAST-SEEK v1.2): workers 1 → 4 (병렬 처리).
        #   배경: 단일 워커는 50개 영상에 20초 이상 걸려 사용자 체감 너무 느림.
        #   변경: 4 워커 병렬 + BELOW_NORMAL_PRIORITY (ffmpeg) + 50ms yield (worker loop)
        #         이미지(PIL) — JPEG encode 시 GIL release → 3-4배 가속.
        #         영상(ffmpeg subprocess) — GIL 무관 → 거의 선형 4배 가속.
        #         결과: 50개 영상 ~20초 → ~5초.
        #   안전망: BELOW_NORMAL_PRIORITY 가 UI 인터랙션 우선시. 4 동시 ffmpeg = 4 core.
        #         + 50ms yield 로 워커당 작업 간 짧은 호흡.
        q = _ThumbQueue(mgr, concurrency=4)
        q.start(loop, notify_cb=_cbx_notify_thumb_ready)
        mgr.thumb_queue = q
    except Exception:
        logger.exception("[catchbox] thumb queue start failed")


def _get_catchbox(state) -> CatchBoxManager:
    """state 에 CatchBoxManager 싱글톤을 lazy 로 붙인다."""
    global _catchbox_mgr
    mgr = getattr(state, "_catchbox", None)
    if mgr is not None:
        return mgr
    if _catchbox_mgr is None:
        _catchbox_mgr = CatchBoxManager(Path(state.data_dir))
        # 기본 추천 폴더 자동 등록 (멱등)
        # Phase 6-U34 (2026-05-26): _default_base 사용 — 사용자가 save_path_default 를
        #   _작업 디렉토리_ 같은 곳으로 바꿔도 inbox/outbox 는 _시스템 고정 위치_ 유지.
        try:
            from backend.mobile_transfer import _default_base
            _system_base = _default_base()
            _catchbox_mgr.ensure_default_sources(_system_base)
            # 발신함 소스 경로 (판별용) — 시스템 고정 위치
            _catchbox_mgr.outbox_path = _system_base / "모바일발신함"
        except Exception:
            logger.exception("[catchbox] ensure_default_sources failed")

        # Phase 2: 썸네일 생성 큐 start
        _start_thumb_queue(_catchbox_mgr)

        # Phase 2: 보조 orphan sweep — JSON 수동 편집/비정상 종료로 남은 고아 제거
        try:
            _catchbox_mgr.sweep_orphan_thumbs()
        except Exception:
            logger.exception("[catchbox] sweep_orphan_thumbs failed")

        # NOTE: startup pre-index 는 하지 않는다. 폴더 진입 시 해당 페이지만 enqueue.
    state._catchbox = _catchbox_mgr
    return _catchbox_mgr


async def _cbx_notify_thumb_ready(source_id: str, rel: str) -> None:
    """
    ThumbnailQueue 워커가 ffmpeg 생성을 완료하면 호출된다.
    PC(manager) + 모바일(mobile_chat_mgr) 양쪽에 `catchbox_thumb_ready` 이벤트를 뿌린다.
    프런트는 해당 카드의 img.src 만 부분 갱신한다 (전체 재렌더 없음).

    2026-05-14 (FAST-SEEK v1.1): 코덱 사이드카가 있으면 video_codec 도 포함.
      프런트가 즉시 코덱 캐시 업데이트 → 다음 클릭 시 HEVC 안내창 표시.
    """
    from backend.api import manager, mobile_chat_mgr

    payload = {"type": "catchbox_thumb_ready", "source_id": source_id, "rel": rel}

    # 코덱 사이드카 조회 후 payload 에 첨부
    try:
        from backend.catchbox import (
            _CATCHBOX_THUMB_DIR_LATEST,
            thumb_cache_key,
            read_codec_sidecar,
            safe_resolve as _safe,
        )
        global _catchbox_mgr
        if _catchbox_mgr is not None and _CATCHBOX_THUMB_DIR_LATEST is not None:
            src = _catchbox_mgr.sources.get(source_id)
            if src is not None:
                abs_path = _safe(Path(src.path), rel)
                if abs_path.is_file():
                    key = thumb_cache_key(abs_path)
                    cache_path = _CATCHBOX_THUMB_DIR_LATEST / source_id / key[:2] / f"{key}.jpg"
                    codec = read_codec_sidecar(cache_path)
                    if codec:
                        payload["video_codec"] = codec
    except Exception:
        logger.debug("[catchbox] thumb_ready codec lookup failed", exc_info=True)

    try:
        await manager.broadcast(payload)
    except Exception:
        logger.debug("[catchbox] thumb_ready manager broadcast failed", exc_info=True)
    try:
        await mobile_chat_mgr.broadcast(payload)
    except Exception:
        logger.debug("[catchbox] thumb_ready mobile broadcast failed", exc_info=True)


async def _cbx_publish_items_changed(source_id: str, rel: str) -> None:
    """
    Phase 3 3-D: 발신함(또는 임의 source) 내부에 새 항목이 생겼음을 알리는
    단일 진입점. PC(manager) + 모바일(mobile_chat_mgr) 양쪽으로 브로드캐스트.

    payload: {type, source_id, rel}
    - 클라이언트는 현재 view 의 source_id 와 일치할 때만 soft reload 수행
    - folder_mode=true 에서만 1차 적용 (클라이언트 가드)
    """
    from backend.api import manager, mobile_chat_mgr

    if not source_id:
        return
    payload = {
        "type": "catchbox_items_changed",
        "source_id": source_id,
        "rel": rel or "",
    }
    try:
        await manager.broadcast(payload)
    except Exception:
        logger.debug("[catchbox] items_changed manager broadcast failed", exc_info=True)
    try:
        await mobile_chat_mgr.broadcast(payload)
    except Exception:
        logger.debug("[catchbox] items_changed mobile broadcast failed", exc_info=True)


def _cbx_decode_rel(rel: str) -> str:
    if rel is None:
        return ""
    # FastAPI 가 이미 한 번 디코드하지만, 이중 인코딩 방어를 위해 한 번 더 시도
    try:
        if "%" in rel:
            rel = _cbx_unquote(rel)
    except Exception:
        pass
    return rel


# ---------------------------------------------------------------------------
# Pydantic request models
# ---------------------------------------------------------------------------

class CatchBoxSourceAddRequest(BaseModel):
    path: str
    label: str = ""
    type: str = "folder"


class CatchBoxUiStateRequest(BaseModel):
    view: Optional[str] = None
    sort_by: Optional[str] = None
    order: Optional[str] = None
    folder_mode: Optional[bool] = None


# ---------------------------------------------------------------------------
# V4 Home Feed
# ---------------------------------------------------------------------------

@router.get("/catchbox/home-feed")
async def catchbox_home_feed(request: Request):
    """V4 홈 뷰용 집계 — hero / recent_videos / recent_images / recent_audio / stats / empty_state."""
    from backend.api import _get_app_state

    state = _get_app_state(request)
    mgr = _get_catchbox(state)
    try:
        from backend.catchbox import home_feed as _home_feed
        sources_dict = {s.id: s for s in mgr.sources.list()}
        return await asyncio.to_thread(_home_feed, sources_dict)
    except Exception as e:
        logger.exception("[catchbox] home-feed failed")
        return {
            "ok": False,
            "error": f"홈 피드 실패: {e}",
            "empty_state": {"has_sources": False, "has_any_content": False, "empty_stage": "empty"},
            "hero": None,
            "recent_videos": [],
            "recent_images": [],
            "recent_audio": [],
            "stats": {"total_sources": 0, "video_count": 0, "audio_count": 0,
                      "image_count": 0, "other_count": 0, "total_size": 0},
        }


# ---------------------------------------------------------------------------
# Sources CRUD
# ---------------------------------------------------------------------------

@router.get("/catchbox/sources")
async def catchbox_list_sources(request: Request):
    from backend.api import _get_app_state

    state = _get_app_state(request)
    mgr = _get_catchbox(state)
    return {
        "ok": True,
        "sources": [s.to_dict() for s in mgr.sources.list()],
    }


# MOBILE-CATCHBOX-ADJUST v1.0 (2026-04-21): 폴더 전체 zip 다운로드.
#   /box/files [전체 다운로드] 버튼 탭 시 호출.
#   source_id + rel(폴더) 받아 해당 폴더 하위 모든 파일을 zip 으로 묶어 전송.
#   create_zip_file (mobile_transfer.py) 의 ZIP_STORED 재사용.
#
#   v1.1 (2026-04-21): GET 메서드 추가. fetch+blob() 이 모바일에서 수 GB zip
#     을 메모리 버퍼링해 타임아웃/OOM 유발 → <a href> 네이티브 다운로드로
#     전환 (브라우저 다운로드 매니저가 직접 스트리밍 저장).
# v5.4 (2026-04-27): 다운로드 전 미리보기용 stats — 모바일이 다운로드 확정 전
#   "총 X개 파일 · YGB" 확인 다이얼로그를 표시할 수 있도록.
@router.get("/catchbox/zip-info")
async def catchbox_folder_zip_info(
    request: Request,
    source_id: str = "",
    rel: str = "",
):
    """폴더 zip 다운로드 전 미리보기 — 파일 수 + 총 용량 (실제 zip 생성 X)."""
    import os as _os
    from pathlib import Path as _P
    from backend.api import _get_app_state
    from backend.catchbox import _normalize_rel

    state = _get_app_state(request)
    mgr = _get_catchbox(state)

    source_id = (source_id or "").strip()
    rel = _normalize_rel(rel or "")
    if not source_id:
        return {"ok": False, "error": "source_id required"}

    src = mgr.sources.get(source_id)
    if not src:
        return {"ok": False, "error": "source not found"}

    try:
        src_root = _P(src.path).resolve()
    except Exception:
        return {"ok": False, "error": "invalid source path"}

    if not src_root.is_dir():
        return {"ok": False, "error": "source not available"}

    if rel:
        target = (src_root / rel).resolve()
        try:
            target.relative_to(src_root)
        except ValueError:
            return {"ok": False, "error": "rel out of source"}
    else:
        target = src_root

    if not target.is_dir():
        return {"ok": False, "error": "target is not a folder"}

    file_count = 0
    total_size = 0
    for root, _dirs, files in _os.walk(target):
        for name in files:
            try:
                fp = _P(root) / name
                total_size += fp.stat().st_size
                file_count += 1
            except OSError:
                continue

    return {
        "ok": True,
        "file_count": file_count,
        "total_size": total_size,
        "folder_name": target.name if rel else (src.label or src.id),
    }


@router.post("/catchbox/zip")
@router.get("/catchbox/zip")
async def catchbox_folder_zip(
    request: Request,
    source_id: str = "",
    rel: str = "",
):
    """지정된 source + rel 경로 이하 모든 파일을 zip 으로 묶어 전송.

    POST Body: {"source_id": "...", "rel": "..."(optional)}
    GET  Query: ?source_id=...&rel=...  (네이티브 다운로드용)
    Returns: application/zip (FileResponse + BackgroundTasks cleanup)
    """
    import os as _os
    import re as _re
    import tempfile as _tempfile
    from pathlib import Path as _P
    from fastapi import BackgroundTasks
    from fastapi.responses import FileResponse
    from backend.api import _get_app_state
    from backend.catchbox import _normalize_rel
    from backend.mobile_transfer import create_zip_file

    state = _get_app_state(request)
    mgr = _get_catchbox(state)

    # POST: JSON body, GET: query params
    if request.method == "POST":
        try:
            body = await request.json()
        except Exception:
            body = {}
        source_id = (body.get("source_id") or "").strip()
        rel       = _normalize_rel(body.get("rel") or "")
    else:
        source_id = (source_id or "").strip()
        rel       = _normalize_rel(rel or "")
    if not source_id:
        return {"ok": False, "error": "source_id required"}

    src = mgr.sources.get(source_id)
    if not src:
        return {"ok": False, "error": "source not found"}

    try:
        src_root = _P(src.path).resolve()
    except Exception:
        return {"ok": False, "error": "invalid source path"}

    if not src_root.is_dir():
        return {"ok": False, "error": "source not available"}

    # rel 이 지정되면 그 하위 폴더, 아니면 source 루트 전체
    if rel:
        target = (src_root / rel).resolve()
        # traversal 방어 — target 이 src_root 하위여야
        try:
            target.relative_to(src_root)
        except ValueError:
            return {"ok": False, "error": "rel out of source"}
    else:
        target = src_root

    if not target.is_dir():
        return {"ok": False, "error": "target is not a folder"}

    # 폴더 하위 모든 파일의 target-기준 상대경로 수집
    rel_paths: list[str] = []
    for root, _, files in _os.walk(target):
        root_p = _P(root)
        for name in files:
            try:
                abs_p = (root_p / name).resolve()
                # 다시 traversal 방어
                abs_p.relative_to(src_root)
                rel_from_target = str((root_p / name).relative_to(target)).replace("\\", "/")
                rel_paths.append(rel_from_target)
            except Exception:
                continue

    if not rel_paths:
        return {"ok": False, "error": "no files to zip"}

    # 물리 tempfile 생성 (메모리 OOM 방지, 기존 mobile/zip 과 동일 패턴)
    tmp = _tempfile.NamedTemporaryFile(delete=False, suffix=".zip")
    tmp_path = tmp.name
    tmp.close()
    try:
        create_zip_file(target, rel_paths, tmp_path)
    except Exception as e:
        logger.exception("catchbox zip 생성 실패")
        try: _os.unlink(tmp_path)
        except Exception: pass
        return {"ok": False, "error": f"zip 생성 실패: {e}"}

    # 파일명: 폴더 이름 기반, 안전문자만 남김
    folder_label = target.name if rel else (src.label or src.id)
    safe_label = _re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", folder_label).strip() or "folder"
    zip_name = f"{safe_label}.zip"

    bg = BackgroundTasks()
    def _cleanup():
        try: _os.unlink(tmp_path)
        except Exception: pass
    bg.add_task(_cleanup)

    return FileResponse(
        path=tmp_path,
        media_type="application/zip",
        filename=zip_name,
        background=bg,
    )


@router.post("/catchbox/sources")
async def catchbox_add_source(req: CatchBoxSourceAddRequest, request: Request):
    from backend.api import _get_app_state, manager, mobile_chat_mgr

    state = _get_app_state(request)
    mgr = _get_catchbox(state)
    try:
        src, created = mgr.sources.add(req.path, label=req.label, type_=req.type or "folder")
    except FileNotFoundError:
        return {"ok": False, "error": "경로를 찾을 수 없습니다."}
    except NotADirectoryError:
        return {"ok": False, "error": "폴더 경로가 아닙니다."}
    except IsADirectoryError:
        return {"ok": False, "error": "파일 경로가 아닙니다."}
    except Exception as e:
        logger.exception("[catchbox] add source failed")
        return {"ok": False, "error": f"등록 실패: {e}"}

    # 새 source 는 캐시 flush 대상
    mgr.flatten_cache.invalidate_source(src.id)

    # 양쪽 채널에 알림 (PC + 모바일 SPA 즉시 리로드)
    try:
        payload = {"type": "catchbox_sources_changed"}
        await manager.broadcast(payload)
        await mobile_chat_mgr.broadcast(payload)
    except Exception:
        pass

    return {
        "ok": True,
        "created": created,
        "source": src.to_dict(),
    }


@router.delete("/catchbox/sources/{source_id}")
async def catchbox_remove_source(source_id: str, request: Request):
    from backend.api import _get_app_state, manager, mobile_chat_mgr

    state = _get_app_state(request)
    mgr = _get_catchbox(state)
    changed = mgr.sources.remove(source_id)
    if changed:
        mgr.flatten_cache.invalidate_source(source_id)
        # Phase 2: 썸네일 캐시 디렉토리도 함께 제거 (source selective cleanup)
        try:
            removed = mgr.cleanup_source_thumbs(source_id)
            if removed:
                logger.info(
                    f"[catchbox] removed source {source_id} — thumb cache files: {removed}"
                )
        except Exception:
            logger.exception("[catchbox] cleanup_source_thumbs failed")

        # 2026-05-13 (Share lifecycle 안정화): source 제거 시 연관된 V5 공유 링크 일괄 정리.
        #   사용자가 폴더를 캐치박스에서 빼면 그 source_id 의 모든 공유 링크는 무효 (게스트가
        #   접속해도 폴더 못 찾음). orphan link 가 공유 메뉴에 남는 걸 방지.
        cleaned_keys: list[str] = []
        try:
            share_v5 = getattr(state, "_share_v5", None)
            if share_v5 is not None:
                cleaned_keys = share_v5.remove_links_by_source(source_id)
                if cleaned_keys:
                    logger.info(
                        f"[catchbox] removed source {source_id} → V5 shares cleaned: "
                        f"{len(cleaned_keys)} key(s)"
                    )
        except Exception:
            logger.exception("[catchbox] share_v5 cleanup_by_source failed")

        try:
            payload = {"type": "catchbox_sources_changed"}
            await manager.broadcast(payload)
            await mobile_chat_mgr.broadcast(payload)
            # share 가 함께 정리됐다면 공유 메뉴 (view-share) 도 새로고침되도록 별도 알림
            if cleaned_keys:
                await manager.broadcast({"type": "share_links_changed"})
        except Exception:
            pass
    return {"ok": changed}


# ---------------------------------------------------------------------------
# PC-only: pywebview 네이티브 폴더 선택기
# ---------------------------------------------------------------------------

@router.post("/catchbox/pick-folder")
async def catchbox_pick_folder(request: Request):
    """
    PC 캐치박스 헤더의 '📁 라이브러리 추가' 버튼용.
    pywebview.create_file_dialog(FOLDER_DIALOG) 로 윈도우 네이티브 폴더 선택창을 띄우고,
    선택 즉시 source 로 등록한다. 모바일에서는 절대 호출되지 않는다 (파일 선택기 없음).
    """
    from backend.api import _get_app_state, manager, mobile_chat_mgr

    state = _get_app_state(request)
    window = getattr(state, "webview_window", None)
    if not window:
        return {"ok": False, "error": "PC 창에서만 사용할 수 있습니다."}

    # pywebview.FOLDER_DIALOG 상수
    try:
        import webview as _wv
        folder_dialog_const = _wv.FOLDER_DIALOG
    except Exception as e:
        logger.warning(f"[catchbox] pywebview import failed: {e}")
        return {"ok": False, "error": "pywebview 를 사용할 수 없습니다."}

    # create_file_dialog 는 블로킹이므로 executor 로 실행
    loop = asyncio.get_event_loop()
    try:
        result = await loop.run_in_executor(
            None,
            lambda: window.create_file_dialog(folder_dialog_const, allow_multiple=False),
        )
    except Exception as e:
        logger.exception("[catchbox] folder dialog error")
        return {"ok": False, "error": f"폴더 선택 대화상자 오류: {e}"}

    if not result:
        return {"ok": False, "cancelled": True}

    picked = result[0] if isinstance(result, (list, tuple)) else str(result)
    picked_path = Path(picked)
    if not picked_path.exists() or not picked_path.is_dir():
        return {"ok": False, "error": "선택한 경로가 유효하지 않습니다."}

    mgr = _get_catchbox(state)
    try:
        src, created = mgr.sources.add(str(picked_path), label=picked_path.name, type_="folder")
    except Exception as e:
        logger.exception("[catchbox] pick-folder add failed")
        return {"ok": False, "error": f"등록 실패: {e}"}

    mgr.flatten_cache.invalidate_source(src.id)
    try:
        payload = {"type": "catchbox_sources_changed"}
        await manager.broadcast(payload)
        await mobile_chat_mgr.broadcast(payload)
    except Exception:
        pass

    return {
        "ok": True,
        "created": created,
        "source": src.to_dict(),
    }


# ---------------------------------------------------------------------------
# UI state
# ---------------------------------------------------------------------------

@router.get("/catchbox/ui-state")
async def catchbox_get_ui_state(request: Request):
    from backend.api import _get_app_state

    state = _get_app_state(request)
    mgr = _get_catchbox(state)
    return {"ok": True, **mgr.ui.get()}


@router.post("/catchbox/ui-state")
async def catchbox_set_ui_state(req: CatchBoxUiStateRequest, request: Request):
    from backend.api import _get_app_state

    state = _get_app_state(request)
    mgr = _get_catchbox(state)
    patch = {k: v for k, v in req.dict().items() if v is not None}
    new_state = mgr.ui.update(patch)
    return {"ok": True, **new_state}


# ---------------------------------------------------------------------------
# List (folder / flatten)
# ---------------------------------------------------------------------------

@router.get("/catchbox/list")
async def catchbox_list(
    request: Request,
    source_id: str,
    rel: str = "",
    view: str = "grid",
    sort_by: str = "time",
    order: str = "desc",
    folder_mode: int = 1,
    page: int = 1,
    page_size: int = 200,
    focus_rel: str = "",
    focus_mode: int = 0,
):
    """
    Phase 3 2-B: `focus_mode=1` 이고 `focus_rel` 이 매칭 hit 일 때만 서버에서
    `focus_page` 를 계산해 `page` 를 override. 일반 lazy fetch 는 `focus_mode=0`
    고정이어야 하며, 이때는 `focus_rel` 이 들어와도 무시된다.
    """
    from backend.api import _get_app_state

    state = _get_app_state(request)
    mgr = _get_catchbox(state)
    try:
        result = mgr.list_items(
            source_id=source_id,
            rel=_cbx_decode_rel(rel),
            view=view,
            sort_by=sort_by,
            order=order,
            folder_mode=bool(folder_mode),
            page=max(1, int(page)),
            page_size=min(1000, max(1, int(page_size))),
            focus_rel=_cbx_decode_rel(focus_rel) if focus_rel else "",
            focus_mode=bool(int(focus_mode) if str(focus_mode).isdigit() else 0),
        )
        # NOTE: pre-warm 은 하지 않는다. 각 카드의 thumb API 요청 시 enqueue 된다.
        return result
    except KeyError:
        return {"ok": False, "error": "source not found"}
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    except Exception as e:
        logger.exception("[catchbox] list failed")
        return {"ok": False, "error": f"조회 실패: {e}"}


# ---------------------------------------------------------------------------
# Meta (player page 용)
# ---------------------------------------------------------------------------

@router.get("/catchbox/meta")
async def catchbox_meta(request: Request, source_id: str, rel: str = ""):
    from backend.api import _get_app_state, _vault_guess_mime

    state = _get_app_state(request)
    mgr = _get_catchbox(state)
    src = mgr.sources.get(source_id)
    if not src:
        return {"ok": False, "error": "source not found"}
    try:
        from backend.catchbox import safe_resolve as _cbx_safe_resolve
        abs_path = _cbx_safe_resolve(Path(src.path), _cbx_decode_rel(rel))
    except ValueError as e:
        return {"ok": False, "error": str(e)}
    if not abs_path.is_file():
        return {"ok": False, "error": "파일을 찾을 수 없습니다."}
    try:
        st = abs_path.stat()
    except OSError as e:
        return {"ok": False, "error": f"stat 실패: {e}"}
    return {
        "ok": True,
        "source": {"id": src.id, "label": src.label},
        "name": abs_path.name,
        "rel": _cbx_decode_rel(rel),
        "size": st.st_size,
        "mtime": int(st.st_mtime),
        "mime": _vault_guess_mime(abs_path),
    }


# ---------------------------------------------------------------------------
# Thumbnail
# ---------------------------------------------------------------------------

# 1x1 투명 PNG (placeholder)
_CBX_PLACEHOLDER_PNG = bytes.fromhex(
    "89504E470D0A1A0A0000000D49484452000000010000000108060000001F15C4"
    "890000000D49444154789C6300010000000500010D0A2DB40000000049454E44"
    "AE426082"
)


@router.get("/catchbox/thumb/{source_id}")
async def catchbox_thumb(source_id: str, request: Request, rel: str = "", size: str = ""):
    """
    비차단 썸네일 서빙.
      - 이미지: 400px 리사이즈 캐시만 사용 (원본 반환 금지!)
      - 영상/오디오: sibling lookup → ffmpeg 캐시 → 큐 enqueue
    요청 스레드에서 ffmpeg 직접 실행 금지.

    2026-05-17: size=preview 추가 — 1600px preview (라이트박스용).
      share 의 preview 와 동일한 헬퍼 사용. 원본 fetch 없이 빠른 사진첩 체감.
    """
    from backend.api import _get_app_state, _serve_thumb_file, _vault_guess_mime

    state = _get_app_state(request)
    mgr = _get_catchbox(state)
    # async 컨텍스트이므로 deferred thumb_queue 를 여기서 시작할 수 있다
    if mgr.thumb_queue is None:
        _start_thumb_queue(mgr)
    src = mgr.sources.get(source_id)
    if not src:
        return Response(content=_CBX_PLACEHOLDER_PNG, media_type="image/png", status_code=404)

    try:
        from backend.catchbox import safe_resolve as _cbx_safe_resolve
        from backend.catchbox import VIDEO_EXTS as _CBX_VIDEO_EXTS
        from backend.catchbox import AUDIO_EXTS as _CBX_AUDIO_EXTS
        from backend.catchbox import IMAGE_EXTS as _CBX_IMAGE_EXTS
        dec_rel = _cbx_decode_rel(rel)
        abs_path = _cbx_safe_resolve(Path(src.path), dec_rel)
    except ValueError:
        return Response(content=_CBX_PLACEHOLDER_PNG, media_type="image/png", status_code=400)
    if not abs_path.is_file():
        return Response(content=_CBX_PLACEHOLDER_PNG, media_type="image/png", status_code=404)

    ext_lower = abs_path.suffix.lower()
    is_image = ext_lower in _CBX_IMAGE_EXTS

    # ── 이미지: 리사이즈 캐시만 확인 (sibling=원본 반환 절대 금지) ──
    if is_image:
        try:
            thumb_cache = mgr.thumb_cache_path(source_id, abs_path)
        except Exception:
            thumb_cache = None
        # 2026-05-17: size=preview → 1600px preview (라이트박스용)
        if size == "preview" and thumb_cache:
            from backend.api_share import (
                _preview_cache_path,
                _generate_image_thumb,
                _IMAGE_PREVIEW_MAX_W,
            )
            preview_cache = _preview_cache_path(thumb_cache)
            if preview_cache.is_file() and preview_cache.stat().st_size > 0:
                return _serve_thumb_file(preview_cache)
            # 캐시 miss → 인라인 생성 (한 번에 1장이라 부담 X)
            ok = await asyncio.to_thread(
                _generate_image_thumb, abs_path, preview_cache, _IMAGE_PREVIEW_MAX_W
            )
            if ok:
                return _serve_thumb_file(preview_cache)
            # preview 실패 시 기존 400px 썸네일로 fallback
            if thumb_cache.is_file() and thumb_cache.stat().st_size > 0:
                return _serve_thumb_file(thumb_cache)
            return Response(content=_CBX_PLACEHOLDER_PNG, media_type="image/png", status_code=404)
        # 기본 그리드 썸네일 (400px) — 큐 기반
        if thumb_cache and thumb_cache.is_file() and thumb_cache.stat().st_size > 0:
            return _serve_thumb_file(thumb_cache)
        # 캐시 miss → enqueue + placeholder
        if mgr.thumb_queue is not None:
            try:
                mgr.thumb_queue.enqueue(source_id, dec_rel, abs_path, kind="image")
            except Exception:
                logger.exception("[catchbox] image thumb enqueue failed")
        return Response(
            content=_CBX_PLACEHOLDER_PNG,
            media_type="image/png",
            headers={"Cache-Control": "no-store"},
        )

    # ── 영상: sibling sidecar → ffmpeg fast-seek 캐시 → enqueue ──
    # 2026-05-14 (FAST-SEEK v1.0): ffmpeg.exe -ss 00:00:01 -vframes 1 으로
    #   1초 위치 스틸컷 생성 (~50ms). 큐에 enqueue → 워커가 처리 → WS 알림.
    #   첫 요청은 placeholder 반환, 다음 폴링/WS 알림 시 실제 썸네일로 교체.
    thumb_path = mgr.lookup_thumbnail(source_id, abs_path)
    if thumb_path and thumb_path.is_file():
        mime = _vault_guess_mime(thumb_path)
        def _iter():
            with open(thumb_path, "rb") as f:
                while True:
                    chunk = f.read(65536)
                    if not chunk:
                        break
                    yield chunk
        return StreamingResponse(
            _iter(),
            media_type=mime,
            headers={"Cache-Control": "public, max-age=86400"},
        )

    # 영상이면 enqueue + placeholder 반환 (워커가 생성 후 WS 알림)
    is_video = ext_lower in _CBX_VIDEO_EXTS
    if is_video and mgr.thumb_queue is not None:
        try:
            mgr.thumb_queue.enqueue(source_id, dec_rel, abs_path, kind="video")
        except Exception:
            logger.exception("[catchbox] video thumb enqueue failed")
        return Response(
            content=_CBX_PLACEHOLDER_PNG,
            media_type="image/png",
            headers={"Cache-Control": "no-store"},
        )

    # 영상도 아니고 sidecar 도 없음 → 404 (오디오 / 기타)
    return Response(
        content=_CBX_PLACEHOLDER_PNG,
        media_type="image/png",
        status_code=404,
        headers={"Cache-Control": "no-store"},
    )


# ---------------------------------------------------------------------------
# Stream (HTML5 video/audio + Range)
# ---------------------------------------------------------------------------

@router.get("/catchbox/stream/{source_id}")
async def catchbox_stream(source_id: str, request: Request, rel: str = ""):
    from backend.api import _get_app_state, _vault_guess_mime

    state = _get_app_state(request)
    mgr = _get_catchbox(state)
    src = mgr.sources.get(source_id)
    if not src:
        return Response(content="source not found", status_code=404)

    try:
        from backend.catchbox import safe_resolve as _cbx_safe_resolve
        path = _cbx_safe_resolve(Path(src.path), _cbx_decode_rel(rel))
    except ValueError:
        return Response(content="bad path", status_code=400)
    if not path.is_file():
        return Response(content="not found", status_code=404)

    file_size = path.stat().st_size
    mime = _vault_guess_mime(path)
    range_hdr = request.headers.get("range") or request.headers.get("Range")

    # 2026-05-17: no-cache → private,max-age=3600 (1 시간 캐시).
    #   라이트박스에서 이미지는 preview 로 빠지지만 영상은 여전히 stream 사용.
    #   비디오 seek 시 같은 byte range 재요청 없도록 캐시 허용.
    base_headers = {
        "Accept-Ranges": "bytes",
        "Cache-Control": "private, max-age=3600",
        "Content-Type": mime,
    }

    if not range_hdr:
        def _iter_full():
            with open(path, "rb") as f:
                while True:
                    chunk = f.read(65536)
                    if not chunk:
                        break
                    yield chunk
        headers = dict(base_headers)
        headers["Content-Length"] = str(file_size)
        return StreamingResponse(
            _iter_full(), status_code=200, media_type=mime, headers=headers
        )

    try:
        units, _, rng = range_hdr.partition("=")
        if units.strip().lower() != "bytes":
            raise ValueError("unsupported unit")
        start_s, _, end_s = rng.partition("-")
        start = int(start_s) if start_s.strip() else 0
        end = int(end_s) if end_s.strip() else file_size - 1
    except Exception:
        return Response(
            content="bad range",
            status_code=400,
            headers={"Content-Range": f"bytes */{file_size}"},
        )

    if start < 0 or start >= file_size:
        return Response(
            content="range not satisfiable",
            status_code=416,
            headers={"Content-Range": f"bytes */{file_size}"},
        )
    if end >= file_size:
        end = file_size - 1
    if end < start:
        end = start
    length = end - start + 1

    def _iter_range():
        with open(path, "rb") as f:
            f.seek(start)
            remaining = length
            while remaining > 0:
                chunk = f.read(min(65536, remaining))
                if not chunk:
                    break
                remaining -= len(chunk)
                yield chunk

    headers = dict(base_headers)
    headers["Content-Range"] = f"bytes {start}-{end}/{file_size}"
    headers["Content-Length"] = str(length)
    return StreamingResponse(
        _iter_range(),
        status_code=206,
        media_type=mime,
        headers=headers,
    )
