"""
CatchBox MVP — Unified Uploader REST API (Phase 6-A, 2026-05-23)

50MB+ 단일 파일 chunked upload 용 신규 endpoint 4개:
  POST /upload/start    — 세션 시작, file_id 발급
  POST /upload/chunk    — chunk 받기 (병렬 호출 안전)
  POST /upload/finish   — concat + save target
  POST /upload/cancel   — 세션 cleanup

Flow:
  1) client: POST /upload/start
       body: { kind, subfolder, files: [{filename, size, total_chunks}] }
       → { session_id, file_ids: {filename: file_id} }
  2) client: 병렬로 POST /upload/chunk
       multipart: session_id + file_id + chunk_index + data (bytes)
       → { ok, received_count, total }
  3) client: POST /upload/finish (per file_id)
       body: { session_id, file_id, subfolder? }
       → { ok, saved_name, size }
  4) client: 모든 파일 finish 후 (또는 abort 시)
     POST /upload/cancel
       body: { session_id }

호환성:
  - 기존 /api/v4/mobile/chat/upload, /api/v5/share/upload 는 _그대로 유지_
  - 본 endpoint 는 _50MB+ 단일 파일_ 케이스에서만 사용
  - 50MB 미만 = 기존 endpoint (single POST) 그대로
"""

from __future__ import annotations

import logging
import secrets
from pathlib import Path
from typing import Optional

from fastapi import APIRouter, Request, UploadFile, File, Form
from pydantic import BaseModel

from backend.uploader import (
    UploadTarget,
    get_session_manager,
    safe_filename,
    safe_folder_name,
)

logger = logging.getLogger("catchbox.api.uploader")

# 🔴 P2 (2026-06-10): multipart 파트 spool 임계값 ↑. Starlette 기본 1MB → 1MB 넘는 파트는
#   %TEMP% 디스크 임시파일로 spool(쓰기 1회 추가) 됨. 16MB 청크·수MB 사진이 전부 디스크를
#   거쳐 _쓰기 증폭_. 임계값을 20MB 로 올려 청크·사진이 RAM 에서 파싱되게 → 디스크 쓰기 절감.
#   (영상 청크 + 사진 배치 모두 적용. 워커 6개×파트 → 피크 RAM 수백 MB 수준, 데스크탑 OK.)
try:
    import starlette.formparsers as _starlette_fp
    _starlette_fp.MultiPartParser.spool_max_size = 20 * 1024 * 1024
except Exception:
    logger.debug("[uploader] spool_max_size tune skipped", exc_info=True)

router = APIRouter()


# ---------------------------------------------------------------------------
# Pydantic models
# ---------------------------------------------------------------------------

class StartFileInfo(BaseModel):
    filename: str
    size: int          # 클라이언트 측 전체 파일 크기 (검증용)
    total_chunks: int  # 클라이언트가 쪼갠 chunk 개수
    chunk_size: int = 16 * 1024 * 1024  # 기본 16MB
    last_modified: float = 0  # File.lastModified(ms) — 저장 후 원본 날짜 복원용 (2026-06-08)


class StartRequest(BaseModel):
    kind: str                            # "mobile_chat" | "share_v5"
    subfolder: str = ""
    files: list[StartFileInfo]
    # share_v5 의 경우 link key (저장 위치 결정용)
    share_key: Optional[str] = None
    share_password: Optional[str] = None
    # Phase 6-D2 (2026-05-24): mobile_chat 의 보내기 메뉴(phone-send.js) vs
    #   채팅 (mobile.js /mobile/chat) 분기 — chat timeline append skip 여부 결정.
    from_send: bool = False
    # 한 사용자 액션 ID — 채팅 timeline 배치 머지 그룹화 (single endpoint 와 동일)
    upload_session_id: str = ""


class FinishRequest(BaseModel):
    session_id: str
    file_id: str
    subfolder: str = ""


class CancelRequest(BaseModel):
    session_id: str


# ---------------------------------------------------------------------------
# Target 분기 — kind 별 저장 위치 결정
# ---------------------------------------------------------------------------

# ---------------------------------------------------------------------------
# Phase 6-C8 (2026-05-24): P0 보안 fix (외부 AI 자문 결과 반영)
#
# P0-1 (ChatGPT): kind=mobile_chat chunked endpoint 가 _외부 게스트도 호출_ 가능.
#   middleware_lan_only 가 /api/upload/* 화이트리스트 → 외부 IP 통과 → resolve
#   _target_mobile_chat 가 _아무 검증 없이_ ~/Downloads/CatchBox 폴더 반환 →
#   누구나 PC 디스크 침투 가능. 해결: mobile_chat 은 _LAN 전용_ 으로 검증.
#
# P0-2 (Gemini + ChatGPT 합의): share v5 chunked 가 link.allow_upload 만 체크 →
#   비번/만료 우회. 해결: _api_share_v5_ 의 single upload 와 동일한 검증
#   (is_valid + password cookie + OTP cookie).
# ---------------------------------------------------------------------------

# RFC1918 / loopback / link-local 만 LAN 으로 인정
_LAN_PRIVATE_NETS = None  # lazy init
def _is_lan_request(request) -> bool:
    """request.client.host 가 LAN 사설망/루프백/link-local 인지 판정.
    middleware_lan_only._is_lan_client 와 동일 정책."""
    global _LAN_PRIVATE_NETS
    if _LAN_PRIVATE_NETS is None:
        import ipaddress as _ip
        _LAN_PRIVATE_NETS = []  # 사용 안 함 (ipaddress.is_private 직접)
    host = request.client.host if (request and request.client) else ""
    if not host:
        return False
    try:
        import ipaddress as _ip
        ip = _ip.ip_address(host)
        return bool(ip.is_loopback or ip.is_private or ip.is_link_local)
    except ValueError:
        return False


def _resolve_target_mobile_chat(
    state,
    request=None,
    from_send: bool = False,
    upload_session_id: str = "",
) -> Optional[UploadTarget]:
    """mobile_chat: ~/Downloads/CatchBox/<subfolder>/

    Phase 6-C8: LAN 전용. 외부 게스트 차단 (P0-1 보안 fix).
    Phase 6-D2 (2026-05-24): from_send / upload_session_id meta 저장 — finish 후
      chat timeline append 분기에 사용.
    """
    # P0-1: mobile_chat 은 LAN 사용자 본인만 (외부 게스트 차단)
    if request is not None and not _is_lan_request(request):
        logger.warning(
            f"[upload/security] mobile_chat external rejected: "
            f"host={getattr(request.client, 'host', '?') if request.client else '?'}"
        )
        return None
    from backend.mobile_transfer import get_transfer_base
    # 🔴 2026-06-05 경로 일치 fix: 모바일 _채팅_(from_send=False) = 등록된 _채팅 폴더_ 에 직접 저장
    #   → hub 인덱스(채팅 출처)에 잡혀 최근/사진에 뜸. 보내기 메뉴(from_send=True) = 기본(받은파일함).
    #   옛날엔 둘 다 default+'chat' 하위폴더라 채팅 출처(…\채팅)와 경로 불일치 → 최근에 안 뜨던 버그.
    root = get_transfer_base("default") if from_send else get_transfer_base("chat")
    root.mkdir(parents=True, exist_ok=True)
    return UploadTarget(
        root=root,
        kind="mobile_chat",
        meta={
            "from_send": bool(from_send),
            "upload_session_id": upload_session_id or "",
        },
    )


def _resolve_target_share_v5(
    state,
    share_key: str,
    share_password: Optional[str],
    request=None,
) -> Optional[UploadTarget]:
    """share_v5: link.scope (source.path/rel) 안에 저장.

    Phase 6-C8 (2026-05-24): P0-2 보안 fix — _api_share_v5_ 의 single upload 와
    동일한 검증 적용 (is_valid + password cookie + OTP cookie).
      - 이전: allow_upload 만 체크 → 비번 / 만료 / 노크 우회 가능
      - 지금: 정상 v5 흐름과 동일한 게이팅
    """
    store = getattr(state, "_share_v5", None)
    if store is None:
        return None
    link = store.get_link(share_key)
    if link is None:
        return None
    # P0-2: 만료 / 소진 검증
    if not link.is_valid():
        logger.info(f"[upload/security] share_v5 invalid link: key={share_key}")
        return None
    if not link.allow_upload:
        return None
    # P0-2: 비번 cookie 검증 (cookie 이름: cm_v5_pwd_<key>, 값=password 평문)
    # Phase 6-C10 Fix 6 (2026-05-24): share_password 인자 fallback _제거_ (ChatGPT 2차).
    #   사유: 정상 share_files.js 는 이 값을 안 씀. 공격자가 link key 알고 있을 때
    #   /upload/start 에 비번 brute-force 시도 가능 → 공격면 축소.
    #   ★ verify-password 도 rate-limit 없음 — Phase 6-C 후속에서 처리 (nice).
    if link.password:
        cookie_val = ""
        if request is not None:
            cookie_val = (request.cookies.get(f"cm_v5_pwd_{share_key}") or "").strip()
        if cookie_val != link.password:
            logger.info(f"[upload/security] share_v5 password mismatch: key={share_key}")
            return None
    # P0-2: 노크 (OTP) cookie 검증
    if link.require_otp:
        knock = ""
        if request is not None:
            knock = (request.cookies.get(f"cm_v5_knock_{share_key}") or "").strip()
        if knock != "ok":
            logger.info(f"[upload/security] share_v5 OTP gate: key={share_key}")
            return None
    # source resolve
    from backend.api import _get_catchbox
    if request is not None:
        mgr = _get_catchbox(request)
    else:
        mgr = _get_catchbox(_DummyRequest(state))  # type: ignore
    src = mgr.sources.get(link.source_id)
    if not src:
        return None
    base = Path(src.path)
    if link.rel:
        for p in link.rel.replace("\\", "/").strip("/").split("/"):
            if p and p != "..":
                base = base / p
    if not base.exists() or not base.is_dir():
        return None
    return UploadTarget(root=base, kind="share_v5", meta={"link_key": share_key})


def _resolve_target_box(state, box_key: str, request=None) -> Optional[UploadTarget]:
    """box (칸5-D-3): 공유박스 게스트 chunked 업로드 → 받은파일함 저장, finish 후 박스에 추가.

    검증 (단일 endpoint /box/{key}/upload 와 동일 정책):
      박스 존재 + allow_upload + (비번 박스면) cm_box_pwd_{key} cookie 통과.
    외부 공개 박스도 가능 (middleware 가 /api/upload/* 이미 허용, start 에서 박스 검증).
    """
    idx = getattr(state, "_hub_index", None)
    if idx is None:
        return None
    s = idx.get_share_by_key(box_key)
    if not s or not s.get("allow_upload"):
        return None
    # 외부(non-LAN) 요청은 _공개 박스만_ (비공개=LAN 전용). 단일 endpoint middleware 와 정합.
    if request is not None and not _is_lan_request(request) and not s.get("is_public"):
        logger.info("[upload/security] box external non-public rejected: key=%s", box_key)
        return None
    pw = s.get("password")
    if pw:
        cookie_val = ""
        if request is not None:
            cookie_val = (request.cookies.get(f"cm_box_pwd_{box_key}") or "").strip()
        if cookie_val != pw:
            logger.info("[upload/security] box password mismatch: key=%s", box_key)
            return None
    # 🔴 박스별 분리 저장: 받은파일함/{박스이름}/ (단일 endpoint /box/{key}/upload 와 동일).
    try:
        from backend.api_main import box_upload_dirs
        root_inbox, dest = box_upload_dirs(s)
    except Exception:
        from backend.mobile_transfer import _default_base, DEFAULT_INBOX_FOLDER_NAME
        root_inbox = Path(_default_base()) / DEFAULT_INBOX_FOLDER_NAME
        dest = root_inbox
    dest.mkdir(parents=True, exist_ok=True)
    return UploadTarget(root=dest, kind="box",
                        meta={"box_key": box_key, "box_id": s["id"],
                              "box_name": s.get("name") or "공유박스",
                              "inbox_root": str(root_inbox)})


class _DummyRequest:
    """state attribute 만 흉내내는 헬퍼 (api._get_catchbox 호환용 임시)."""
    def __init__(self, state):
        self.app = type("A", (), {"state": type("S", (), {"app_state": state})()})()


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.post("/upload/start")
async def upload_start(req: StartRequest, request: Request):
    """세션 시작 + 파일 슬롯 등록. file_id 발급해서 반환."""
    from backend.api import _get_app_state
    state = _get_app_state(request)

    # 2026-05-29: 업로드 중 prewarm worker 양보 — disk I/O 경쟁 회피.
    try:
        pm = getattr(state, "_prewarm", None)
        if pm is not None:
            pm.note_upload_activity()
    except Exception:
        pass

    # Phase 6-C10 Fix 8 (2026-05-24): 시작 시점에 _버려진 세션 정리_.
    #   ChatGPT 2차 자문: cleanup_idle 함수만 있고 호출부 없음 → .upload_sessions 가
    #   네트워크 끊김/브라우저 종료 시 영구 누적. start 호출마다 cleanup = 거의 공짜.
    try:
        mgr_for_cleanup = get_session_manager(state)
        await mgr_for_cleanup.cleanup_idle()
    except Exception as e:
        logger.debug(f"[upload/start] cleanup_idle skip: {e}")

    # target 결정 (Phase 6-C8: request 전달 — kind 별 보안 검증 수행)
    if req.kind == "mobile_chat":
        # 🔴 2026-06-05: 채팅 파일은 _채팅 폴더(root) 자체_ 에 저장 (하위 'chat' 폴더 폐기 —
        #   root 가 이미 …\채팅). 옛 'chat' 하위폴더 default 제거 → 채팅 출처와 경로 일치.
        target = _resolve_target_mobile_chat(
            state,
            request=request,
            from_send=req.from_send,
            upload_session_id=req.upload_session_id,
        )
        if target is None:
            # P0-1: LAN 검증 실패 (외부 게스트 차단)
            return {"ok": False, "error": "mobile_chat_lan_only"}
        # subfolder 도 meta 에 저장 — finish 에서 timeline append 시 sub_prefix 재구성용
        target.meta["subfolder"] = req.subfolder or ""
    elif req.kind == "share_v5":
        if not req.share_key:
            return {"ok": False, "error": "share_key_required"}
        target = _resolve_target_share_v5(
            state, req.share_key, req.share_password, request=request
        )
        if target is None:
            # P0-2: 만료/비번/노크/권한 실패 모두 한 번에 (정보 누출 방지)
            return {"ok": False, "error": "share_target_unavailable"}
    elif req.kind == "box":
        # 칸5-D-3: 공유박스 게스트 chunked 업로드 (share_key=box_key 재사용).
        if not req.share_key:
            return {"ok": False, "error": "share_key_required"}
        target = _resolve_target_box(state, req.share_key, request=request)
        if target is None:
            return {"ok": False, "error": "box_upload_unavailable"}
    else:
        return {"ok": False, "error": f"unknown_kind: {req.kind}"}

    mgr = get_session_manager(state)
    session = await mgr.create(target)

    file_ids: dict[str, str] = {}
    for fi in req.files:
        # 같은 이름 파일 여러 개일 수도 있으므로 file_id 는 _filename + index_ 가 아닌 random
        file_id = secrets.token_urlsafe(6).replace("-", "_").replace("=", "")[:8]
        # 충돌 방지
        while file_id in file_ids.values():
            file_id = secrets.token_urlsafe(6).replace("-", "_").replace("=", "")[:8]
        session.register_file(
            file_id=file_id,
            filename=fi.filename,
            expected_size=fi.size,
            total_chunks=fi.total_chunks,
            chunk_size=fi.chunk_size,
            last_modified=getattr(fi, "last_modified", 0) or 0,
        )
        file_ids[fi.filename] = file_id

    logger.info(
        f"[upload/start] session={session.session_id} kind={req.kind} "
        f"files={len(req.files)} sub={req.subfolder!r}"
    )

    return {
        "ok": True,
        "session_id": session.session_id,
        "file_ids": file_ids,
    }


# Phase 6-C10 (2026-05-24) Fix 5: mobile_chat 세션의 chunk/finish/cancel/status
# 단계에서도 LAN 재검증. ChatGPT 2차 자문: "session_id 가 노출되어도 외부에서
# chunk 주입/finish/cancel/status 조회 불가" 되도록.
def _session_lan_gate(session, request):
    """mobile_chat 세션은 LAN 사용자만 후속 chunk/finish/cancel/status 호출 가능.
    share_v5 는 비번/만료 검증이 start 에서 처리되었으므로 추가 게이팅 X (link 무효화
    되어도 진행 중 세션은 finish 허용 = MVP 수용)."""
    if session is None:
        return None  # session_not_found 는 호출처가 처리
    if session.target.kind == "mobile_chat" and not _is_lan_request(request):
        logger.warning(
            f"[upload/security] mobile_chat session external rejected: "
            f"sid={session.session_id} host={getattr(request.client, 'host', '?') if request.client else '?'}"
        )
        return {"ok": False, "error": "mobile_chat_lan_only"}
    return None


@router.post("/upload/chunk")
async def upload_chunk(
    request: Request,
    session_id: str = Form(...),
    file_id: str = Form(...),
    chunk_index: int = Form(...),
    data: UploadFile = File(...),
):
    """단일 chunk 임시 파일 저장. 병렬 호출 안전 (independent 파일)."""
    from backend.api import _get_app_state
    state = _get_app_state(request)

    # 2026-05-29: 매 chunk 도착마다 prewarm worker 양보 갱신.
    #   1.3GB / 16MB = 84 chunks → 매 chunk 활성, 마지막 chunk 후 5초 더 양보 후 재가동.
    try:
        pm = getattr(state, "_prewarm", None)
        if pm is not None:
            pm.note_upload_activity()
    except Exception:
        pass

    mgr = get_session_manager(state)
    session = mgr.get(session_id)
    if session is None:
        return {"ok": False, "error": "session_not_found"}
    # Phase 6-C10 Fix 5: LAN gate
    gate = _session_lan_gate(session, request)
    if gate is not None:
        return gate

    # multipart UploadFile → bytes
    try:
        body = await data.read()
    except Exception as e:
        logger.warning(f"[upload/chunk] read failed: {e}")
        return {"ok": False, "error": "read_failed", "message": str(e)}

    result = await session.write_chunk(file_id, chunk_index, body)
    return result


@router.post("/upload/finish")
async def upload_finish(req: FinishRequest, request: Request):
    """모든 chunk 도착했으면 concat + save target. 결과는 한 파일만."""
    from backend.api import _get_app_state
    state = _get_app_state(request)
    mgr = get_session_manager(state)
    session = mgr.get(req.session_id)
    if session is None:
        return {"ok": False, "error": "session_not_found"}
    # Phase 6-C10 Fix 5: LAN gate
    gate = _session_lan_gate(session, request)
    if gate is not None:
        return gate

    # Phase 6-D2 (2026-05-24): subfolder 가 빈 값이면 start 때 결정된 기본값 사용.
    #   chat 기본 = "chat", 보내기 메뉴 = 빈 값 (root).
    sub = req.subfolder if req.subfolder else (session.target.meta.get("subfolder") or "")
    result = await session.finish_file(req.file_id, sub)

    # Phase 6-D2 (2026-05-24): mobile_chat 의 chunked 도 chat timeline + 전송내역에 통합.
    #   single endpoint (api_mobile_chat.mobile_chat_upload) 와 동일하게:
    #     - mobile_upload_complete WS broadcast (전송내역 카드 새로고침)
    #     - chat timeline append + broadcast_new (채팅 메시지 등장)
    #     - _save_transfer_session (전송내역 영구 기록)
    #   from_send=True (보내기 메뉴) 는 채팅 timeline append 만 skip — single 과 동일.
    post_result = None
    if result.get("ok") and session.target.kind == "mobile_chat":
        try:
            post_result = await _post_finish_mobile_chat(
                state, session.target, result
            )
        except Exception:
            logger.exception("[upload/finish] post-finish mobile_chat hook failed")
    elif result.get("ok") and session.target.kind == "box":
        # 칸5-D-3: chunked 큰 파일 finish → DB 등록 + 박스에 추가.
        try:
            await _post_finish_box(state, session.target, result)
        except Exception:
            logger.exception("[upload/finish] post-finish box hook failed")

    # 모든 파일 완료되면 on_complete 콜백 호출 + 세션 cleanup (선택)
    session_kind = session.target.kind
    from_send_done = bool(session.target.meta.get("from_send"))
    if result.get("ok") and len(session.files) == 0:
        try:
            if session.target.on_complete:
                await session.target.on_complete([result])
        except Exception as e:
            logger.debug(f"[upload/finish] on_complete failed: {e}")
        await mgr.remove(req.session_id)
        logger.info(f"[upload/finish] session done + removed: {req.session_id}")
        # 🔴 전송 완료 신호 (2026-06-05): 이 세션 제거 _후_ 활성 mobile_chat 세션이 0개면
        #   = 진짜 전송 끝 → 보내기는 완료 갱신(창소환+rescan+EXIF) 1회 예약. 영상 업로드 등으로
        #   파일 간격이 길어도 세션이 살아있는 동안엔 0 이 안 돼 _조기 갱신_ 안 함.
        if session_kind == "mobile_chat" and from_send_done:
            try:
                if mgr.active_count("mobile_chat") == 0:
                    from backend.api_mobile_chat import _schedule_arrival_flush
                    _schedule_arrival_flush(state)
            except Exception:
                logger.debug("[upload/finish] arrival flush schedule failed", exc_info=True)

    # Phase 6-U77 (2026-05-26): post_result = {id, files} (또는 None / 구 str id).
    #   frontend `_finishUpload` 가 catchlink_msg_id + files[name+url] 로 자기 row 갱신.
    if post_result is not None:
        if isinstance(post_result, dict):
            result["catchlink_msg_id"] = post_result.get("id")
            result["files"]            = post_result.get("files") or []
        else:
            result["catchlink_msg_id"] = post_result
    return result


async def _post_finish_box(state, target, finish_result):
    """box chunked finish 후처리 (칸5-D-3): 받은파일함 저장본을 DB 등록 + 박스에 추가.
    (단일/배치 경로 /box/{key}/upload 와 동일 결과 — 게스트 기여가 박스+허브에 보임.)"""
    saved_path = finish_result.get("saved_path") or ""
    if not saved_path:
        return
    idx = getattr(state, "_hub_index", None)
    if idx is None:
        return
    import asyncio as _aio
    from backend.hub_scan import scan_source
    # 받은파일함 root 기준으로 등록 (재귀 스캔 → 박스 하위폴더 파일도 잡힘).
    inbox_root = target.meta.get("inbox_root") or str(target.root)
    src = next((x for x in idx.get_sources() if x["path"] == inbox_root), None)
    sid = src["id"] if src else idx.add_source(inbox_root, "받은파일함")
    await _aio.to_thread(scan_source, idx, sid, inbox_root)
    it = idx.get_item_by_path(str(saved_path))
    box_id = target.meta.get("box_id")
    if it and box_id:
        idx.add_share_items(int(box_id), [int(it["id"])])
        logger.info("[upload/finish] box chunked added: %s → box_id=%s", saved_path, box_id)
        # 🔔 알림 (칸5-D-4): 채팅 메시지로 도착 알림 (기존 채팅 알림 재사용).
        try:
            from backend.api_catchlink import append_box_arrival
            await append_box_arrival(target.meta.get("box_name") or "공유박스", 1)
        except Exception:
            pass


async def _post_finish_mobile_chat(state, target, finish_result):
    """mobile_chat chunked 의 finish 직후 후처리 (Phase 6-D2, 2026-05-24).

    1 파일 단위로 호출됨 (chunked = file_id 1개 = finish 1회):
      - mobile_upload_complete WS broadcast (전송내역 카드 새로고침 신호)
      - _save_transfer_session 영구 기록 (전송내역 카드)
      - from_send=False 일 때만 chat timeline append + broadcast_new (채팅 메시지 등장)

    Phase 6-U77 (2026-05-26): 반환 = {id, files} dict — frontend `_finishUpload` 가
      자기 row 의 file 카드들에 _backend url_ 부여 (data-name 매칭).
      single endpoint 와 응답 구조 통일.
    """
    from datetime import datetime as _dt
    from backend.api import manager
    from backend.api_mobile_chat import _guess_mime, _detect_category
    from backend.api_transfer import _save_transfer_session

    saved_path_str = finish_result.get("saved_path") or ""
    saved_name = finish_result.get("saved_name") or ""
    client_name = finish_result.get("client_name") or saved_name  # Phase 6-U80
    size = int(finish_result.get("size") or 0)
    if not saved_path_str or not saved_name:
        return None

    saved_path = Path(saved_path_str)
    session_dir = saved_path.parent
    mime = _guess_mime(saved_name)
    ext = saved_path.suffix.lower()
    cat = _detect_category(saved_name, mime)
    sub_raw = (target.meta.get("subfolder") or "").strip().strip("/")
    upload_session_id = target.meta.get("upload_session_id") or ""
    from_send = bool(target.meta.get("from_send"))
    session_id_tag = _dt.now().strftime("%Y%m%d_%H%M%S")

    fd = {"name": saved_name, "size": size, "mime": mime, "ext": ext, "category": cat}

    # 1) PC WS broadcast — 전송내역 카드 갱신 신호 (single endpoint 와 동일 payload 형식)
    try:
        await manager.broadcast({
            "type": "mobile_upload_complete",
            "count": 1,
            "total_size": size,
            "session_id": session_id_tag,
            "path": str(session_dir),
            "category": cat,
            "files": [fd],
        })
    except Exception:
        logger.exception("[upload/finish] mobile_upload_complete broadcast failed")

    # 2) 전송내역 영구 기록 (single endpoint 와 동일 schema)
    try:
        await _save_transfer_session(Path(state.data_dir), {
            "session_id": session_id_tag,
            "direction": "mobile_to_pc",
            "type": "file",
            "category": cat,
            "name": saved_name,
            "count": 1,
            "is_zip": False,
            "saved_path": str(session_dir),
            "url": "",
            "mime": mime,
            "ext": ext,
            "total_size": size,
            "status": "success",
            "created_at": _dt.now().isoformat(),
            "files": [fd],
        })
    except Exception:
        logger.exception("[upload/finish] _save_transfer_session failed")

    # 2.5) 🔴 전송 중 hub 작업 0 — Phase D-final 규칙 복원 (2026-06-05 버그픽스).
    #   옛 per-finish scan_source(폴더 전체 walk)는 _전송과 동시에_ 돌아 디스크 읽기/쓰기 경합
    #   → 전송 속도 저하 + 50MB+ 청크 병합 실패(영상 깨짐) 위험. 제거.
    #   인덱싱·EXIF·렌더는 _전송 완료_(1.5초 무도착 디바운스) 시 _do_arrival_flush → main_rescan 이 한 번에.
    #   (출처 등록만은 가볍게 보장 — 완료 시 rescan 이 이 출처를 훑도록.)
    try:
        idx = getattr(state, "_hub_index", None)
        if idx is not None:
            root_str = str(target.root)
            if not any(x["path"] == root_str for x in idx.get_sources()):
                idx.add_source(root_str, "채팅" if not from_send else "받은파일함")
    except Exception:
        logger.debug("[upload/finish] source ensure skipped", exc_info=True)

    # 3) 채팅 timeline append — from_send=True (보내기 메뉴) 는 skip.
    #   완료 갱신(창 소환+rescan+EXIF)은 upload_finish 가 _활성 세션 0_ 일 때만 예약 (정확한 완료 신호).
    #   (채팅은 catchlink broadcast 가 채팅뷰 표시 담당 — grid flush 안 함. 둘 다 _전송 중엔 스캔 0_.)
    if from_send:
        return None
    try:
        from backend.api_catchlink import append_file_arrival, broadcast_new, _inject_file_urls
        rel = "/".join([p for p in (sub_raw, saved_name) if p])
        tf = {**fd, "rel": rel, "local_path": str(saved_path.resolve())}
        cl_msg = await append_file_arrival(
            origin="mobile",
            files=[tf],
            total_size=size,
            session_id=session_id_tag,
            upload_session_id=upload_session_id,
        )
        if cl_msg is None:
            return None
        try:
            await broadcast_new(cl_msg)
        except Exception:
            logger.exception("[upload/finish] catchlink broadcast_new failed")
        # Phase 6-U77/U80: frontend 가 자기 row file 카드에 url 부여하도록 file 정보 반환.
        #   client_name = 폰 측 원본 이름 (Windows 가 _(N) 추가하기 전).
        #   frontend 매칭 = data-name (= 폰 원본) vs client_name 우선.
        injected = _inject_file_urls(cl_msg)
        files_with_url = []
        if injected:
            inj_content = injected.get("content") or {}
            for f in (inj_content.get("files") or []):
                if isinstance(f, dict):
                    files_with_url.append({
                        "name": f.get("name"),
                        "client_name": client_name,  # chunked = 파일 1개 = 같은 client_name
                        "url":  f.get("url"),
                    })
        return {"id": cl_msg.get("id"), "files": files_with_url}
    except Exception:
        logger.exception("[upload/finish] catchlink append_file_arrival failed")
        return None


@router.post("/upload/cancel")
async def upload_cancel(req: CancelRequest, request: Request):
    """세션 취소 — 임시 chunk 파일 일괄 삭제."""
    from backend.api import _get_app_state
    state = _get_app_state(request)
    mgr = get_session_manager(state)
    # Phase 6-C10 Fix 5: LAN gate (cancel 도 session 확인 후 검증)
    session = mgr.get(req.session_id)
    gate = _session_lan_gate(session, request)
    if gate is not None:
        return gate
    ok = await mgr.cancel(req.session_id)
    return {"ok": ok}


@router.get("/upload/status")
async def upload_status(request: Request, session_id: str = "", file_id: str = ""):
    """진행률 조회 (debug 용). client 가 resume 안 하면 안 써도 됨."""
    from backend.api import _get_app_state
    state = _get_app_state(request)
    mgr = get_session_manager(state)
    session = mgr.get(session_id)
    if session is None:
        return {"ok": False, "error": "session_not_found"}
    # Phase 6-C10 Fix 5: LAN gate
    gate = _session_lan_gate(session, request)
    if gate is not None:
        return gate
    if file_id:
        slot = session.files.get(file_id)
        if slot is None:
            return {"ok": False, "error": "file_not_found"}
        return {
            "ok": True,
            "file_id": file_id,
            "received_count": len(slot.received_chunks),
            "total": slot.total_chunks,
            "missing": session.missing_chunks(file_id),
        }
    # 전체 세션 요약
    return {
        "ok": True,
        "session_id": session_id,
        "files": [
            {
                "file_id": fid,
                "filename": slot.filename,
                "received_count": len(slot.received_chunks),
                "total": slot.total_chunks,
            }
            for fid, slot in session.files.items()
        ],
    }
