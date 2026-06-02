"""
CatchBox - PC↔Mobile Transfer Sessions Module

PC→Mobile 파일 전송 (경로 전송 / 멀티파트 업로드) + 전송 세션 히스토리 (JSONL append-safe).

🔴 절대 규칙 (2026-05-21): 사용자 파일은 _절대로_ 자동 삭제하지 않는다.
   디스크 쓰기 자체를 최소화 (PC→Mobile 은 memory passthrough 로 전환됨).

엔드포인트:
  - DELETE /transfer-sessions/{session_id}  : 채팅 기록(JSONL)에서 세션 삭제 (파일은 보존)
  - POST   /pc-to-mobile/drop-paths         : pywebview 가 추출한 path 리스트 → catchlink 등록
  - GET    /transfer-sessions               : 최근 전송 세션 목록 (file_exists 보강)
  - POST   /transfer-sessions/resend        : 저장된 PC→모바일 세션 재전송

Helper (모듈 내부):
  - _migrate_legacy_json      : transfer_sessions.json → .jsonl 1회성 변환
  - _save_transfer_session    : JSONL append (atomic, 최근 세션 compact)
  - _compact_if_needed        : 300줄 초과 시 최근 100줄만 남김
  - _read_recent_sessions     : .jsonl 뒤에서 최대 limit 개 파싱 (최신 우선)

순환 참조 회피: backend.api 의 `_get_app_state`, `manager`, `mobile_chat_mgr`,
`_guess_mime`, `_detect_category` 는 함수 호출 시점 지연 import.
"""

import asyncio
import json
import logging
from pathlib import Path

from fastapi import APIRouter, HTTPException, Request

logger = logging.getLogger("catchbox.api.transfer")

router = APIRouter()


# ---------------------------------------------------------------------------
# 🎯 PC→Mobile 은 _전부 path-based_ (2026-05-21, Phase 2)
# ---------------------------------------------------------------------------
# 메모리 캐시 / FormData 업로드 / 토큰 발급 모두 폐기.
# 입력 경로:
#   - pywebview OS-level drag-drop → main.py 가 path 추출 → 아래 /drop-paths
#   - pywebview create_file_dialog (native picker) → 동일 /drop-paths
# 백엔드는 _path 만 catchlink jsonl 에 기록_ → broadcast 시점에 url 동적 주입.
# 우리 파일 사본 0, 메모리 캐시 0, 자동 삭제 0.
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Transfer session history — JSONL (append-safe)
# ---------------------------------------------------------------------------
# 형식: transfer_sessions.jsonl  (한 줄 = JSON 1개, 최신이 마지막)
# write: append-only (file open "a")  → 동시 write 안전
# read : 뒤에서 최대 100줄만 파싱  → 성능 안전
# 손상 줄: skip (try/except per line)
# 기존 transfer_sessions.json → 최초 실행 시 자동 마이그레이션
# ---------------------------------------------------------------------------

_transfer_lock = asyncio.Lock()

_JSONL_NAME = "transfer_sessions.jsonl"
_LEGACY_NAME = "transfer_sessions.json"
_MAX_SESSIONS = 100


def _migrate_legacy_json(data_dir: Path):
    """기존 transfer_sessions.json → .jsonl 변환 (1회성)."""
    legacy = data_dir / _LEGACY_NAME
    jsonl = data_dir / _JSONL_NAME
    if not legacy.exists():
        return
    if jsonl.exists() and jsonl.stat().st_size > 0:
        # 이미 jsonl이 존재하면 레거시만 제거
        try:
            legacy.rename(legacy.with_suffix(".json.bak"))
        except OSError:
            pass
        return
    try:
        sessions = json.loads(legacy.read_text(encoding="utf-8"))
        if not isinstance(sessions, list):
            sessions = []
    except (json.JSONDecodeError, OSError):
        sessions = []
    # 역순: legacy[0]이 최신 → jsonl 끝이 최신
    lines = []
    for s in reversed(sessions):
        try:
            lines.append(json.dumps(s, ensure_ascii=False))
        except (TypeError, ValueError):
            continue
    if lines:
        jsonl.write_text("\n".join(lines) + "\n", encoding="utf-8")
    try:
        legacy.rename(legacy.with_suffix(".json.bak"))
    except OSError:
        pass
    logger.info(f"Migrated {len(lines)} transfer sessions from JSON → JSONL")


async def _save_transfer_session(data_dir: Path, session: dict):
    """세션 1건을 .jsonl에 append. atomic append-only이므로 읽기 충돌 없음."""
    try:
        async with _transfer_lock:
            _migrate_legacy_json(data_dir)  # 최초 1회
            fpath = data_dir / _JSONL_NAME
            line = json.dumps(session, ensure_ascii=False) + "\n"
            with open(fpath, "a", encoding="utf-8") as f:
                f.write(line)
            # 주기적 정리: 300줄 초과 시 최근 100줄만 남김
            _compact_if_needed(fpath)
    except Exception as e:
        logger.warning(f"Failed to save transfer session: {e}")


def _compact_if_needed(fpath: Path, threshold: int = 300):
    """줄 수가 threshold를 넘으면 최근 _MAX_SESSIONS줄만 남김 (atomic rename)."""
    try:
        raw = fpath.read_text(encoding="utf-8")
    except OSError:
        return
    lines = raw.strip().split("\n")
    if len(lines) <= threshold:
        return
    keep = lines[-_MAX_SESSIONS:]
    tmp = fpath.with_suffix(".jsonl.tmp")
    tmp.write_text("\n".join(keep) + "\n", encoding="utf-8")
    tmp.replace(fpath)  # atomic rename on Windows NTFS / Linux
    logger.info(f"Compacted transfer_sessions.jsonl: {len(lines)} → {len(keep)} lines")


def _read_recent_sessions(data_dir: Path, limit: int = _MAX_SESSIONS) -> list:
    """
    .jsonl에서 최근 limit개 세션을 반환 (최신 우선).
    손상된 줄은 skip.
    """
    _migrate_legacy_json(data_dir)
    fpath = data_dir / _JSONL_NAME
    if not fpath.exists():
        return []
    try:
        raw = fpath.read_text(encoding="utf-8")
    except OSError:
        return []
    lines = raw.strip().split("\n") if raw.strip() else []
    # 뒤에서 limit줄만 파싱
    recent_lines = lines[-limit:] if len(lines) > limit else lines
    sessions = []
    for ln in reversed(recent_lines):  # 최신 우선
        ln = ln.strip()
        if not ln:
            continue
        try:
            sessions.append(json.loads(ln))
        except (json.JSONDecodeError, ValueError):
            logger.debug(f"JSONL corrupted line skipped: {ln[:80]}")
            continue
    return sessions


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.delete("/transfer-sessions/{session_id}")
async def delete_transfer_session(session_id: str, request: Request):
    """
    채팅 기록(JSONL)에서 해당 세션 삭제. 실제 파일은 절대 삭제하지 않음.
    선택적으로 PC/모바일 양쪽에 delete_session 브로드캐스트.
    """
    from backend.api import _get_app_state, manager, mobile_chat_mgr

    state = _get_app_state(request)
    data_dir = Path(state.data_dir)

    # 요청 body에서 broadcast 옵션 확인
    broadcast_pc = False
    try:
        body = await request.json()
        broadcast_pc = body.get("broadcast_pc", False)
    except Exception:
        pass

    # JSONL에서 해당 session_id 줄 제거
    deleted = False
    try:
        async with _transfer_lock:
            fpath = data_dir / _JSONL_NAME
            if not fpath.exists():
                return {"success": False, "error": "기록 파일이 없습니다."}
            raw = fpath.read_text(encoding="utf-8")
            lines = raw.strip().split("\n") if raw.strip() else []
            new_lines = []
            for ln in lines:
                ln = ln.strip()
                if not ln:
                    continue
                try:
                    entry = json.loads(ln)
                    if entry.get("session_id") == session_id:
                        deleted = True
                        continue  # 이 줄 제거
                except (json.JSONDecodeError, ValueError):
                    pass
                new_lines.append(ln)
            fpath.write_text("\n".join(new_lines) + ("\n" if new_lines else ""), encoding="utf-8")
    except Exception as e:
        logger.warning(f"Failed to delete session {session_id}: {e}")
        return {"success": False, "error": "삭제 중 오류가 발생했습니다."}

    if not deleted:
        return {"success": False, "error": "해당 기록을 찾을 수 없습니다."}

    logger.info(f"Deleted session: {session_id} (broadcast_pc={broadcast_pc})")

    # WS 브로드캐스트 (양방향 실시간 동기화)
    delete_event = {"type": "delete_session", "session_id": session_id}
    # 모바일에 항상 알림
    await mobile_chat_mgr.broadcast(delete_event)
    # PC에도 알림 (체크박스 선택 시)
    if broadcast_pc:
        await manager.broadcast(delete_event)

    return {"success": True}


# ---------------------------------------------------------------------------
# PC → Mobile: pywebview OS-level drop / native picker 가 보낸 path 리스트
# ---------------------------------------------------------------------------

@router.post("/pc-to-mobile/drop-paths")
async def pc_to_mobile_drop_paths(request: Request):
    """🎯 path-based PC→Mobile 전송 (Phase 2).

    pywebview 가 OS-level drag-drop / native picker 로 추출한 _사용자 디스크 경로_ 를
    받아 catchlink 에 _local_path 만_ 기록. 사본 안 만들고 메모리에도 안 올림.

    Body: {paths: ["C:\\...\\IMG.JPG", ...], upload_session_id?: "us_..."}
    - 디렉토리 경로면 재귀 펼침
    - 각 파일은 jsonl 의 content.files[i].local_path 에 저장
    - broadcast_new 시점에 /api/catchlink/file/{msg_id}/{idx} URL 동적 주입
    - 폰이 그 URL fetch → FileResponse 가 사용자 원본 디스크에서 직접 스트림
    """
    from datetime import datetime as _dt
    from backend.api import _get_app_state, _guess_mime, _detect_category

    state = _get_app_state(request)
    try:
        body = await request.json()
    except Exception:
        raise HTTPException(status_code=400, detail="invalid json")

    raw_paths = body.get("paths") or []
    if not isinstance(raw_paths, list) or not raw_paths:
        return {"success": False, "error": "paths 가 비어있습니다."}
    upload_session_id = str(body.get("upload_session_id") or "").strip()

    # 디렉토리 → 재귀 펼침, 파일만 추림
    file_paths: list[Path] = []
    for raw in raw_paths:
        if not raw:
            continue
        p = Path(str(raw))
        try:
            if p.is_file():
                file_paths.append(p)
            elif p.is_dir():
                for sub in p.rglob("*"):
                    try:
                        if sub.is_file():
                            file_paths.append(sub)
                    except OSError:
                        continue
        except OSError:
            continue

    if not file_paths:
        return {"success": False, "error": "전송 가능한 파일이 없습니다."}

    # file_details 구성 — local_path 만 기록, url 은 broadcast inject 가 처리
    file_details = []
    total_size = 0
    for p in file_paths:
        try:
            sz = p.stat().st_size
        except OSError:
            continue
        mime = _guess_mime(p.name)
        cat = _detect_category(p.name, mime)
        try:
            abs_path = str(p.resolve())
        except OSError:
            abs_path = str(p)
        file_details.append({
            "name": p.name,
            "size": sz,
            "mime": mime,
            "ext": p.suffix.lower(),
            "category": cat,
            "local_path": abs_path,
        })
        total_size += sz

    if not file_details:
        return {"success": False, "error": "전송 가능한 파일이 없습니다."}

    session_id = _dt.now().strftime("%Y%m%d_%H%M%S")
    logger.info(f"PC→Mobile (drop): {len(file_details)} file(s), {total_size} bytes")

    # 🔴 중복 재전송 — 같은 파일이면 DB 새 줄 안 쌓고 기존 메시지를 맨 아래로 올려 재게시.
    #   (채팅 특성: 폰에서 계속 확인하므로 다시 띄워줘야 함. 2026-06-03 사용자.)
    try:
        from backend.api_catchlink import redrop_existing_by_paths, broadcast_new as _bcast
        resolved = set(d.get("local_path") for d in file_details if d.get("local_path"))
        dup_msg = await redrop_existing_by_paths(resolved)
        if dup_msg is not None:
            await _bcast(dup_msg)
            logger.info("[drop] dedup → re-broadcast existing msg %s", dup_msg.get("id"))
            return {
                "success": True, "dedup": True,
                "count": len(file_details), "total_size": total_size,
                "msg_id": dup_msg.get("id"),
            }
    except Exception:
        logger.exception("[drop] dedup check failed (continue normal append)")

    # catchlink 등록 + broadcast (inject_file_urls 가 url/thumb_url 동적 주입)
    try:
        from backend.api_catchlink import append_file_arrival, broadcast_new
        cl = await append_file_arrival(
            origin="pc", files=file_details,
            total_size=total_size, session_id=session_id,
            upload_session_id=upload_session_id,
        )
        await broadcast_new(cl)
    except Exception:
        logger.exception("catchlink append failed (drop-paths)")
        return {"success": False, "error": "catchlink 기록 실패"}

    # 세션 메타 jsonl (사본 안 만들었으므로 saved_path 비움)
    from collections import Counter as _Cnt
    primary_cat = _Cnt(f["category"] for f in file_details).most_common(1)[0][0]
    is_single = (len(file_details) == 1)
    await _save_transfer_session(Path(state.data_dir), {
        "session_id": session_id,
        "direction": "pc_to_mobile",
        "type": "file",
        "category": primary_cat,
        "name": file_details[0]["name"] if is_single else f"파일 {len(file_details)}개",
        "count": len(file_details),
        "is_zip": False,
        "saved_path": "",
        "total_size": total_size,
        "files": file_details,
        "status": "success",
        "created_at": _dt.now().isoformat(),
    })

    return {
        "success": True,
        "count": len(file_details),
        "total_size": total_size,
        "category": primary_cat,
        "session_id": session_id,
        "msg_id": cl.get("id") if cl else None,
    }


# 2026-05-21 (Phase 2): /pc-to-mobile/upload (FormData) 엔드포인트 _완전 폐기_.
#   브라우저 FormData 는 사용자 디스크 경로를 노출 안 함 (보안). 그래서 우리가 _사본을
#   만들어야_ 했고 17GB 누적의 원인이 됐다. Phase 2 부터는 pywebview OS-level drop +
#   native picker 가 path 를 직접 추출 → /pc-to-mobile/drop-paths 단일 진입점.


@router.get("/transfer-sessions")
async def get_transfer_sessions(request: Request):
    """최근 전송 세션 목록 반환 (file_exists 필드 보강)."""
    from backend.api import _get_app_state

    state = _get_app_state(request)
    sessions = _read_recent_sessions(Path(state.data_dir))
    # 각 세션에 file_exists 필드 추가
    for s in sessions:
        sp = s.get("saved_path", "")
        try:
            s["file_exists"] = bool(sp and Path(sp).exists())
        except (OSError, ValueError):
            s["file_exists"] = False
    return {"sessions": sessions}


@router.post("/transfer-sessions/resend")
async def resend_transfer_session(request: Request):
    """
    저장된 PC→모바일 전송 세션을 다시 보내기.
    원본 파일/ZIP이 남아있으면 재브로드캐스트만 수행.
    """
    import urllib.parse

    from backend.api import _get_app_state, mobile_chat_mgr

    state = _get_app_state(request)
    try:
        body = await request.json()
    except Exception:
        return {"success": False, "error": "잘못된 요청입니다."}
    session_id = body.get("session_id", "")
    if not session_id:
        return {"success": False, "error": "세션 ID가 없습니다."}

    # 세션 찾기
    sessions = _read_recent_sessions(Path(state.data_dir))
    target = None
    for s in sessions:
        if s.get("session_id") == session_id:
            target = s
            break
    if not target:
        return {"success": False, "error": "세션을 찾을 수 없습니다."}
    if target.get("direction") != "pc_to_mobile":
        return {"success": False, "error": "PC→모바일 세션만 다시 보낼 수 있습니다."}

    saved_path = target.get("saved_path", "")
    try:
        path_valid = bool(saved_path and Path(saved_path).exists())
    except (OSError, ValueError):
        path_valid = False
    if not path_valid:
        return {"success": False, "error": "원본 파일을 찾을 수 없습니다. 파일이 삭제되었을 수 있어요."}

    base_url = f"http://{state.lan_ip}:{state.port}"
    p = Path(saved_path)

    from backend.mobile_transfer import get_transfer_base
    transfer_base = get_transfer_base()

    try:
        rel = str(p.relative_to(transfer_base)).replace("\\", "/")
        url = f"{base_url}/api/mobile/download/{urllib.parse.quote(rel)}"
    except ValueError:
        url = f"{base_url}/api/mobile-chat/temp-download/{urllib.parse.quote(p.name)}"

    is_zip = target.get("is_zip", False)
    count = target.get("count", 1)

    try:
        file_size = p.stat().st_size
    except OSError:
        return {"success": False, "error": "원본 파일을 읽을 수 없습니다."}

    try:
        if is_zip:
            await mobile_chat_mgr.broadcast({
                "type": "file_send_multi",
                "name": p.name,
                "count": count,
                "total_size": file_size,
                "url": url,
            })
        else:
            await mobile_chat_mgr.broadcast({
                "type": "file_send",
                "name": p.name,
                "size": file_size,
                "url": url,
            })
    except Exception as e:
        logger.warning(f"Resend broadcast error: {e}")
        return {"success": False, "error": "모바일에 전달할 수 없습니다. 모바일 연결을 확인해주세요."}

    logger.info(f"Resend session {session_id}: {p.name}")
    return {"success": True, "name": p.name}
