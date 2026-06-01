"""
backend/api_main.py — v1 로컬 허브 API (/api/main/*).

게스트 공유(/api/v5/share/album/*, token+key 전제)와 달리, PC 주인이 자기
라이브러리를 보는 _로컬 전용_ API. token/key 없음. SQLite(hub_index)에서 읽음.

Phase B "photos 칸" (2026-06-01): GET /api/main/photos 만. (meta/thumb/stream/add 는 다음 칸들.)
   - 한 칸씩 원칙: 라우트 1개만 만들고 검증.
"""

from __future__ import annotations

import logging
from typing import Optional

from fastapi import APIRouter, Request, Query
from fastapi.responses import JSONResponse

logger = logging.getLogger("catchbox.api_main")

router = APIRouter()

# 사이드바 메뉴 그룹 → 내부 type 리스트 (UI 매핑. 백엔드 type 은 불변).
#   📷사진=photo / 🎬영상=video / 🎵음악=audio / 📄문서=doc+other
TYPE_GROUPS = {
    "photo": ["photo"],
    "video": ["video"],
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


def _resolve_types(type_param: Optional[str]) -> Optional[list]:
    """?type= 파라미터를 내부 type 리스트로. 그룹명(doc→doc+other) 또는 단일 type."""
    if not type_param:
        return None
    if type_param in TYPE_GROUPS:
        return TYPE_GROUPS[type_param]
    return [type_param]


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
        "thumbUrl": f"/api/main/thumb?id={iid}",
        "previewUrl": f"/api/main/thumb?id={iid}&size=preview",
        "streamUrl": f"/api/main/stream?id={iid}",
        "downloadUrl": f"/api/main/stream?id={iid}&download=1",
    }


@router.get("/main/photos")
async def main_photos(
    request: Request,
    type: Optional[str] = Query(None, description="photo|video|audio|doc 또는 raw type"),
    source: Optional[int] = Query(None, description="출처 박스 id"),
    favorite: bool = Query(False),
    view: Optional[str] = Query(None, description="trash=삭제함 / recent=최근추가"),
    page: int = Query(1, ge=1),
    limit: int = Query(80, ge=1, le=500),
):
    """격자용 아이템 리스트. 사이드바/필터 → 쿼리 파라미터 매핑."""
    idx = _get_index(request)
    types = _resolve_types(type)
    only_hidden = (view == "trash")
    order = "added" if view == "recent" else "taken"
    offset = (page - 1) * limit

    try:
        items = idx.query_items(
            types=types, source_id=source, favorite=favorite,
            only_hidden=only_hidden, order=order,
            limit=limit + 1, offset=offset,   # +1 로 has_more 판정
        )
        has_more = len(items) > limit
        items = items[:limit]
        total = idx.count_items(types=types, source_id=source,
                                favorite=favorite, only_hidden=only_hidden)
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
