"""
backend/api_share_social.py — Phase C-4.

공유 앨범 v6 댓글/좋아요 API.
INTERFACES.md §3 (소셜 endpoints), §0-9 (PC 파일 + WS, KV X).

엔드포인트:
  GET    /api/v5/share/social/feed        — 현재 상태 (reactions + comments)
  POST   /api/v5/share/social/reaction    — 좋아요 add/remove
  POST   /api/v5/share/social/comment     — 댓글 작성
  DELETE /api/v5/share/social/comment/{id} — 댓글 soft delete

헤더:
  X-Guest-Id    — 게스트 고유 ID (localStorage 30일)
  X-Guest-Name  — 게스트 닉네임 (cookie 30일)

WS broadcast:
  catchlink_new 채널에 { type: 'share_reaction' | 'share_comment', message: {...} }
  notification-manager (PC tray) + 풀스크린 fullscreen-view 모두 청취.
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Header, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

logger = logging.getLogger("catchbox.api_share_social")
router = APIRouter()


# ── 헬퍼 ────────────────────────────────────────────────

def _get_social_store(request: Request):
    """app.state 에 _share_social 가 있으면 반환, 없으면 생성."""
    state = request.app.state.app_state
    store = getattr(state, "_share_social", None)
    if store is None:
        from backend.share_social_store import ShareSocialStore
        # data dir = main.py 가 _config_dir 로 설정한 위치
        data_dir = getattr(state, "data_dir", None)
        if data_dir is None:
            # fallback: cwd/data
            data_dir = Path("data")
        store = ShareSocialStore(Path(data_dir))
        state._share_social = store
    return store


def _resolve_share_for_social(request: Request, token: str, key: str):
    """token + key 검증 — _resolve_share 와 동일하지만 query 가 아니라 body 에서 옴."""
    from backend.api import _get_share_store_v5, _get_catchbox
    state = request.app.state.app_state
    store = _get_share_store_v5(request)
    if store is None:
        return None
    if token.lower() != (store.user_token or "").lower():
        return None
    link = store.get_link(key)
    if link is None or not link.is_valid():
        return None
    if not link.allow_download and not link.allow_upload:
        return None
    if link.password:
        cookie_val = (request.cookies.get(f"cm_v5_pwd_{key}") or "").strip()
        if cookie_val != link.password:
            return None
    if link.require_otp:
        knock_cookie = (request.cookies.get(f"cm_v5_knock_{key}") or "").strip()
        if knock_cookie != "ok":
            return None
    return link


def _resolve_share_for_ws(websocket: WebSocket, token: str, key: str):
    """Phase G-1 P0-3 (2026-05-29): WebSocket 용 게이트 검증.
    외부 게스트가 댓글/좋아요 실시간 받을 수 있게 share 방 구독 권한 확인.
    """
    state = websocket.app.state.app_state
    store = getattr(state, "_share_v5", None)
    if store is None:
        return None
    if token.lower() != (store.user_token or "").lower():
        return None
    link = store.get_link(key)
    if link is None or not link.is_valid():
        return None
    if not link.allow_download and not link.allow_upload:
        return None
    if link.password:
        cookie_val = (websocket.cookies.get(f"cm_v5_pwd_{key}") or "").strip()
        if cookie_val != link.password:
            return None
    if getattr(link, "require_otp", False):
        knock_cookie = (websocket.cookies.get(f"cm_v5_knock_{key}") or "").strip()
        if knock_cookie != "ok":
            return None
    return link


# ── Phase G-1 P0-3: share 방 구독자 관리 ────────────────────────────
# (token, key) → set of WebSocket
import asyncio as _aio
_share_rooms: dict = {}
_share_rooms_lock = _aio.Lock()


async def _share_room_join(websocket: WebSocket, token: str, key: str):
    async with _share_rooms_lock:
        _share_rooms.setdefault((token, key), set()).add(websocket)


async def _share_room_leave(websocket: WebSocket, token: str, key: str):
    async with _share_rooms_lock:
        room = _share_rooms.get((token, key))
        if room:
            room.discard(websocket)
            if not room:
                _share_rooms.pop((token, key), None)


async def _broadcast_to_share_room(token: str, key: str, payload: dict):
    """share 방 구독자 (외부 게스트들) 에게 broadcast."""
    async with _share_rooms_lock:
        room = list(_share_rooms.get((token, key), set()))
    if not room:
        return
    dead = []
    for ws in room:
        try:
            await ws.send_json(payload)
        except Exception:
            dead.append(ws)
    if dead:
        async with _share_rooms_lock:
            r = _share_rooms.get((token, key))
            if r:
                for ws in dead:
                    r.discard(ws)
                if not r:
                    _share_rooms.pop((token, key), None)


async def _broadcast_social(request: Request, event_type: str, message: dict):
    """catchlink_new 채널로 WS broadcast.

    Phase F: PC + 모바일 chat 양방향
    Phase G-1 P0-3 (2026-05-29): share 방 (외부 게스트) 추가 — 카톡 게스트 실시간 반영
    """
    wrapped = {"type": event_type, "message": message}
    try:
        from backend.api_catchlink import manager as _cl_manager
        await _cl_manager.broadcast(wrapped)
    except Exception:
        logger.debug("[social] catchlink manager broadcast failed", exc_info=True)
    try:
        from backend.api_catchlink import mobile_chat_mgr as _mc_manager
        await _mc_manager.broadcast(wrapped)
    except Exception:
        logger.debug("[social] mobile_chat broadcast failed", exc_info=True)
    # Phase G-1 P0-3: 외부 게스트 share 방
    token = message.get("token")
    key = message.get("key")
    if token and key:
        try:
            await _broadcast_to_share_room(token, key, wrapped)
        except Exception:
            logger.debug("[social] share room broadcast failed", exc_info=True)


# ── pydantic ────────────────────────────────────────────

class ReactionBody(BaseModel):
    token: str
    key: str
    photoId: str
    action: str = Field("add")     # 'add' | 'remove'


class CommentBody(BaseModel):
    token: str
    key: str
    photoId: str
    text: str
    parentId: Optional[str] = None


# ── endpoints ───────────────────────────────────────────

@router.get("/v5/share/social/feed")
async def social_feed(
    request: Request,
    token: str,
    key: str,
    x_guest_id: Optional[str] = Header(default=None, alias="X-Guest-Id"),
):
    """현재 상태 (reactions + comments) 반환."""
    link = _resolve_share_for_social(request, token, key)
    if link is None:
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    store = _get_social_store(request)
    feed = await asyncio.to_thread(store.get_feed, token, key, (x_guest_id or "").strip())
    return feed


@router.post("/v5/share/social/reaction")
async def social_reaction(
    request: Request,
    body: ReactionBody,
    x_guest_id: Optional[str] = Header(default=None, alias="X-Guest-Id"),
    x_guest_name: Optional[str] = Header(default=None, alias="X-Guest-Name"),
):
    """좋아요 add/remove."""
    link = _resolve_share_for_social(request, body.token, body.key)
    if link is None:
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    gid = (x_guest_id or "").strip()
    # Phase G-5 P1-5 (2026-05-29): guestName 32자 컷 (저장소 오염 방지)
    gname = ((x_guest_name or "").strip() or "익명")[:32]
    if not gid:
        return JSONResponse({"ok": False, "error": "guest_id_required"}, status_code=400)
    store = _get_social_store(request)
    rec = await asyncio.to_thread(
        store.add_reaction, body.token, body.key, body.photoId, gid, gname, body.action,
    )
    # 카운트 재산출 → 응답
    feed = await asyncio.to_thread(store.get_feed, body.token, body.key, gid)
    cnt = (feed["reactions"].get(body.photoId) or {}).get("count", 0)
    mine = (feed["reactions"].get(body.photoId) or {}).get("mine", False)

    # WS broadcast
    await _broadcast_social(request, "share_reaction", {
        **rec,
        "count": cnt,
        "photoPath": "",  # 트레이뷰가 lookup
    })

    return {"ok": True, "count": cnt, "mine": mine, "record": rec}


@router.post("/v5/share/social/comment")
async def social_comment(
    request: Request,
    body: CommentBody,
    x_guest_id: Optional[str] = Header(default=None, alias="X-Guest-Id"),
    x_guest_name: Optional[str] = Header(default=None, alias="X-Guest-Name"),
):
    """댓글 작성."""
    link = _resolve_share_for_social(request, body.token, body.key)
    if link is None:
        return JSONResponse({"ok": False, "error": "not_found"}, status_code=404)
    gid = (x_guest_id or "").strip()
    # Phase G-5 P1-5 (2026-05-29): guestName 32자 컷 (저장소 오염 방지)
    gname = ((x_guest_name or "").strip() or "익명")[:32]
    if not gid:
        return JSONResponse({"ok": False, "error": "guest_id_required"}, status_code=400)
    text = (body.text or "").strip()
    if not text:
        return JSONResponse({"ok": False, "error": "text_required"}, status_code=400)
    if len(text) > 2000:
        return JSONResponse({"ok": False, "error": "text_too_long"}, status_code=400)

    store = _get_social_store(request)
    rec = await asyncio.to_thread(
        store.add_comment,
        body.token, body.key, body.photoId, gid, gname, text, body.parentId,
    )

    # WS broadcast
    await _broadcast_social(request, "share_comment", {
        **rec,
        "photoPath": "",
    })

    return {"ok": True, "comment": rec}


@router.delete("/v5/share/social/comment/{comment_id}")
async def social_comment_delete(
    request: Request,
    comment_id: str,
    x_guest_id: Optional[str] = Header(default=None, alias="X-Guest-Id"),
):
    """댓글 soft delete — 본인만."""
    gid = (x_guest_id or "").strip()
    if not gid:
        return JSONResponse({"ok": False, "error": "guest_id_required"}, status_code=400)
    store = _get_social_store(request)
    ok = await asyncio.to_thread(store.delete_comment, comment_id, gid)
    if not ok:
        return JSONResponse({"ok": False, "error": "forbidden_or_not_found"}, status_code=403)
    return {"ok": True}


# ── Phase G-1 P0-3 (2026-05-29): 외부 게스트 share 방 WebSocket ──────
@router.websocket("/v5/share/social/ws")
async def share_social_ws(websocket: WebSocket, token: str = "", key: str = ""):
    """게스트가 share 방 구독 — 실시간 share_reaction / share_comment 받음.

    옛 /api/ws/progress 는 LAN Token Gate 로 외부 IP 차단 (PC 작업 전용).
    외부 게스트도 댓글/좋아요 실시간 반영 받으려면 이 endpoint 사용.
    토큰/키/비번/노크 모두 검증 후 share 방 (token, key) 에 join.
    """
    if not token or not key:
        await websocket.close(code=1008)
        return
    link = _resolve_share_for_ws(websocket, token, key)
    if link is None:
        await websocket.close(code=1008)
        return
    await websocket.accept()
    await _share_room_join(websocket, token, key)
    try:
        while True:
            # keep-alive — 클라이언트가 ping 보내거나 그냥 받기만
            try:
                await websocket.receive_text()
            except WebSocketDisconnect:
                break
    except Exception:
        logger.debug("[social ws] handler error", exc_info=True)
    finally:
        await _share_room_leave(websocket, token, key)
