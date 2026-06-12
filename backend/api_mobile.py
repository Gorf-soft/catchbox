"""
CatchBox - Mobile Transfer / Vault Module

모바일 연동(Wi-Fi 전송) + V3 Vault 스트리밍 + QR 코드 생성.

분리 경위: 2026-04-17 리팩토링 2단계 (backend/api.py 6,600줄 → 모듈 분리) 8번째 추출.

엔드포인트 (12개):
  - GET  /mobile/info                : LAN URL 반환 (JS QR 생성용)
  - GET  /mobile/files               : 전송 가능 파일 목록
  - GET  /mobile/download/{rel:path} : 개별 파일 다운로드 (sandbox)
  - GET  /vault/list                 : Vault 목록 (V3 Step 1, infra only)
  - GET  /vault/stream/{rel:path}    : HTTP Range 인라인 재생 (V3 Step 2)
  - POST /mobile/zip                 : 전체 ZIP (물리 tempfile, OOM 방지)
  - POST /mobile/zip-selected        : 선택 파일 ZIP_STORED (무압축, 빠름)
  - GET  /mobile/folder              : 서브폴더 내용 조회 (1-depth)
  - GET  /mobile/qrcode              : QR PNG 직반환
  - GET  /mobile/qrcode-info         : QR URL + 이미지 URL JSON
  - GET  /mobile/qr-image            : QR PNG (두 단계 방식)

공용 유틸:
  - _VAULT_MIME_MAP / _vault_guess_mime : 확장자 기반 MIME 추측
    (api_catchbox 등 다른 모듈이 참조하므로 api.py 가 re-export 함)

순환 참조 회피: backend.api 의 `_get_app_state`, 설정 접근은 함수 호출 시점 지연 import.
"""

import logging
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Request
from fastapi.responses import Response, StreamingResponse
from pydantic import BaseModel

logger = logging.getLogger("catchbox.api.mobile")

router = APIRouter()


# B안 (2026-06-13): 모바일 QR/URL 생성기.
#   공인 IP(모뎀직결) = 외부 도달 → 게이트 통과용 ?u={lan_token} 부착(미들웨어가 검증·쿠키발급).
#   사설(공유기 뒤)·CGNAT·루프백 = 같은 Wi-Fi 전용(토큰 면제) → URL 깨끗.
def _mobile_qr_url(state, lan_ip: str, path: str) -> str:
    import re as _re
    base = f"http://{lan_ip}:{state.port}{path}"
    # RFC1918 사설 + 루프백 + link-local + CGNAT(100.64/10) = '직접 도달 불가' → 토큰 불필요(LAN 전용)
    not_public = bool(_re.match(
        r"^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|127\.|169\.254\."
        r"|100\.(6[4-9]|[7-9]\d|1[01]\d|12[0-7])\.)", lan_ip or ""))
    if lan_ip and not not_public:
        try:
            from backend.lan_token import get_lan_token_store
            tok = get_lan_token_store(state).token
            if tok:
                sep = "&" if "?" in base else "?"
                return f"{base}{sep}u={tok}"
        except Exception:
            logger.debug("[mobile-qr] lan_token attach failed", exc_info=True)
    return base


# ---------------------------------------------------------------------------
# Pydantic request models
# ---------------------------------------------------------------------------

class MobileZipRequest(BaseModel):
    files: list[str] = []  # list of relative paths to include; empty = all files


# ---------------------------------------------------------------------------
# V3 Vault — MIME map for inline playback (extension-based, simple first-pass)
# api_catchbox 등이 _vault_guess_mime 을 참조하므로 api.py 가 re-export 한다.
# ---------------------------------------------------------------------------

_VAULT_MIME_MAP = {
    # video
    "mp4":  "video/mp4",
    "m4v":  "video/mp4",
    "mov":  "video/quicktime",
    "webm": "video/webm",
    "mkv":  "video/x-matroska",
    "avi":  "video/x-msvideo",
    "3gp":  "video/3gpp",
    # audio
    "mp3":  "audio/mpeg",
    "m4a":  "audio/mp4",
    "aac":  "audio/aac",
    "wav":  "audio/wav",
    "ogg":  "audio/ogg",
    "opus": "audio/ogg",
    "flac": "audio/flac",
    # image (for completeness; player mostly ignores)
    "jpg":  "image/jpeg",
    "jpeg": "image/jpeg",
    "png":  "image/png",
    "gif":  "image/gif",
    "webp": "image/webp",
    "avif": "image/avif",
}


def _vault_guess_mime(path: Path) -> str:
    ext = path.suffix.lstrip(".").lower()
    return _VAULT_MIME_MAP.get(ext, "application/octet-stream")


# ---------------------------------------------------------------------------
# /mobile/info, /mobile/files, /mobile/download
# ---------------------------------------------------------------------------

@router.get("/mobile/info")
async def mobile_info(request: Request):
    """Return the LAN URL for the mobile transfer page (used by JS QR generator)."""
    from backend.api import _get_app_state

    state = _get_app_state(request)
    # Stage M01-S (2026-04-20): LAN IP 동적 갱신 (Wi-Fi 변경/VPN 대응).
    from backend.mobile_transfer import refresh_lan_ip
    lan_ip = refresh_lan_ip(state)
    url = _mobile_qr_url(state, lan_ip, "/mobile")
    return {"success": True, "url": url, "lan_ip": lan_ip, "port": state.port}


@router.get("/mobile/files")
async def mobile_list_files(request: Request):
    """Return a list of all transferable files under the CatchBox download folder."""
    from backend.api import _get_app_state

    state = _get_app_state(request)
    if not state.config.get("mobile_transfer_enabled", True):
        return {"success": False, "error": "모바일 전송이 비활성화되어 있습니다."}
    from backend.mobile_transfer import get_transfer_base, list_files
    base  = get_transfer_base()
    files = list_files(base)
    return {"success": True, "files": files, "base": str(base)}


@router.get("/mobile/download/{rel:path}")
async def mobile_download_file(rel: str, request: Request):
    """Download a single file from the CatchBox folder (sandbox enforced)."""
    from backend.api import _get_app_state

    state = _get_app_state(request)
    if not state.config.get("mobile_transfer_enabled", True):
        return Response(content="모바일 전송이 비활성화되어 있습니다.", status_code=403)
    from backend.mobile_transfer import get_transfer_base, safe_path
    base = get_transfer_base()
    path = safe_path(base, rel)
    if not path or not path.is_file():
        return Response(content="파일을 찾을 수 없습니다.", status_code=404)
    import urllib.parse
    filename = urllib.parse.quote(path.name)

    def _iter_file():
        with open(path, "rb") as f:
            while True:
                chunk = f.read(65536)
                if not chunk:
                    break
                yield chunk

    return StreamingResponse(
        _iter_file(),
        media_type="application/octet-stream",
        headers={"Content-Disposition": f"attachment; filename*=UTF-8''{filename}"},
    )


# ---------------------------------------------------------------------------
# V3 Vault API (Step 1 + Step 2)
#
# Design notes (V3-PRODUCT-CORE):
#   • Vault root  = get_transfer_base()  (= ~/Downloads/CatchBox)
#     same physical root as mobile transfer. No new directory, no new config.
#   • /api/vault/list   : backend infra only. NOT a UX entry point.
#   • /api/vault/stream : NEW separate route — HTTP Range 206 Partial Content
#                         so HTML5 <video>/<audio> can seek.
#                         Do NOT extend /api/mobile/download (which forces
#                         attachment download). These are different contracts.
#   • safe_path() sandbox is reused — no traversal possible.
# ---------------------------------------------------------------------------

@router.get("/vault/list")
async def vault_list(request: Request):
    """
    V3 Step 1 — Vault 목록 API (backend infra only).

    Thin wrapper over list_files(get_transfer_base()). NOT a main-UX entry
    point: there is no dedicated screen. Chat-card completion flow (Step 4,
    deferred) and inline player (Step 3) are the only consumers.
    """
    from backend.api import _get_app_state

    state = _get_app_state(request)
    if not state.config.get("mobile_transfer_enabled", True):
        return {"success": False, "error": "Vault가 비활성화되어 있습니다."}
    from backend.mobile_transfer import get_transfer_base, list_files
    base  = get_transfer_base()
    files = list_files(base)
    return {"success": True, "files": files, "base": str(base)}


@router.get("/vault/stream/{rel:path}")
async def vault_stream(rel: str, request: Request):
    """
    V3 Step 2 — HTTP Range streaming for inline playback.

    * Separate route from /api/mobile/download (different contract: inline
      playback vs. forced attachment).
    * Honors `Range: bytes=start-end` → 206 Partial Content with
      Content-Range / Accept-Ranges / Content-Length so HTML5 <video>/<audio>
      can seek.
    * Sandbox enforced via safe_path() — no directory traversal.
    * Korean filename: rel is URL-decoded by FastAPI; safe_path handles it.
    """
    from backend.api import _get_app_state

    state = _get_app_state(request)
    if not state.config.get("mobile_transfer_enabled", True):
        return Response(content="Vault가 비활성화되어 있습니다.", status_code=403)

    from backend.mobile_transfer import get_transfer_base, safe_path
    base = get_transfer_base()
    path = safe_path(base, rel)
    if not path or not path.is_file():
        return Response(content="파일을 찾을 수 없습니다.", status_code=404)

    file_size = path.stat().st_size
    mime      = _vault_guess_mime(path)
    range_hdr = request.headers.get("range") or request.headers.get("Range")

    # Common headers for both full and partial responses.
    base_headers = {
        "Accept-Ranges":  "bytes",
        "Cache-Control":  "no-cache",
        "Content-Type":   mime,
    }

    # ---- No Range header → full 200 response (still streamed) ---------------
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
        return StreamingResponse(_iter_full(), status_code=200,
                                 media_type=mime, headers=headers)

    # ---- Parse "bytes=start-end" --------------------------------------------
    try:
        units, _, rng = range_hdr.partition("=")
        if units.strip().lower() != "bytes":
            raise ValueError("unsupported range unit")
        start_s, _, end_s = rng.partition("-")
        start = int(start_s) if start_s.strip() else 0
        end   = int(end_s)   if end_s.strip()   else file_size - 1
    except Exception:
        return Response(
            content="잘못된 Range 헤더입니다.",
            status_code=400,
            headers={"Content-Range": f"bytes */{file_size}"},
        )

    # Clamp + validate.
    if start < 0 or start >= file_size:
        return Response(
            content="Range를 해석할 수 없습니다.",
            status_code=416,  # Range Not Satisfiable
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
    headers["Content-Range"]  = f"bytes {start}-{end}/{file_size}"
    headers["Content-Length"] = str(length)
    return StreamingResponse(
        _iter_range(),
        status_code=206,  # Partial Content
        media_type=mime,
        headers=headers,
    )


# ---------------------------------------------------------------------------
# ZIP download endpoints
# ---------------------------------------------------------------------------

@router.post("/mobile/zip")
async def mobile_download_zip(req: MobileZipRequest, request: Request, bg: BackgroundTasks):
    """
    Build and stream a ZIP archive of the requested files.
    v1.7.1: in-memory BytesIO 방식 폐기 → 물리적 tempfile 사용으로 OOM 방지.
    - tempfile.NamedTemporaryFile(delete=False) 로 디스크에 ZIP 생성
    - FileResponse 로 스트리밍 응답 반환
    - BackgroundTasks 로 응답 완료 후 임시 파일 자동 삭제 (디스크 누수 방지)
    """
    import os as _os
    import tempfile as _tempfile
    from fastapi.responses import FileResponse
    from backend.api import _get_app_state

    state = _get_app_state(request)
    if not state.config.get("mobile_transfer_enabled", True):
        return Response(content="모바일 전송이 비활성화되어 있습니다.", status_code=403)

    from backend.mobile_transfer import get_transfer_base, list_files, create_zip_file
    base      = get_transfer_base()
    rel_paths = req.files if req.files else [f["rel"] for f in list_files(base)]
    if not rel_paths:
        return Response(content="전송할 파일이 없습니다.", status_code=404)

    # 물리적 임시 파일 생성 (delete=False — FileResponse 전송 후 bg task가 삭제)
    tmp = _tempfile.NamedTemporaryFile(delete=False, suffix=".zip")
    tmp_path = tmp.name
    tmp.close()  # 파일 핸들을 닫아야 zipfile이 같은 경로에 쓸 수 있음

    try:
        create_zip_file(base, rel_paths, tmp_path)
    except Exception as e:
        logger.exception("ZIP 생성 실패")
        try:
            _os.unlink(tmp_path)
        except Exception:
            pass
        return Response(content=f"ZIP 생성 실패: {e}", status_code=500)

    # 응답 완료 후 임시 파일 삭제 등록
    def _cleanup_tmp():
        try:
            _os.unlink(tmp_path)
            logger.debug(f"Temp ZIP deleted: {tmp_path}")
        except Exception:
            pass

    bg.add_task(_cleanup_tmp)

    return FileResponse(
        path=tmp_path,
        media_type="application/zip",
        filename="CatchBox.zip",
    )


@router.post("/mobile/zip-selected")
async def mobile_download_zip_selected(req: MobileZipRequest, request: Request, bg: BackgroundTasks):
    """
    선택된 파일들만 ZIP_STORED(무압축)으로 묶어 반환합니다. (v1.7.2)
    - req.files 가 비어있으면 전체 파일 목록 사용 (fallback)
    - tempfile + FileResponse + BackgroundTasks 삭제 — OOM 없음, 디스크 누수 없음
    - ZIP_STORED: MP4/MP3 등 이미 압축된 파일을 재압축하지 않아 거의 즉시 완료
    """
    import os as _os
    import tempfile as _tempfile
    from fastapi.responses import FileResponse
    from backend.api import _get_app_state

    state = _get_app_state(request)
    if not state.config.get("mobile_transfer_enabled", True):
        return Response(content="모바일 전송이 비활성화되어 있습니다.", status_code=403)

    from backend.mobile_transfer import get_transfer_base, list_files, create_zip_file
    base      = get_transfer_base()
    rel_paths = req.files if req.files else [f["rel"] for f in list_files(base)]
    if not rel_paths:
        return Response(content="전송할 파일이 없습니다.", status_code=404)

    tmp = _tempfile.NamedTemporaryFile(delete=False, suffix=".zip")
    tmp_path = tmp.name
    tmp.close()

    try:
        create_zip_file(base, rel_paths, tmp_path)
    except Exception as e:
        logger.exception("ZIP-selected 생성 실패")
        try:
            _os.unlink(tmp_path)
        except Exception:
            pass
        return Response(content=f"ZIP 생성 실패: {e}", status_code=500)

    def _cleanup_tmp():
        try:
            _os.unlink(tmp_path)
            logger.debug(f"Temp ZIP-selected deleted: {tmp_path}")
        except Exception:
            pass

    bg.add_task(_cleanup_tmp)

    return FileResponse(
        path=tmp_path,
        media_type="application/zip",
        filename="CatchBox.zip",
    )


# ---------------------------------------------------------------------------
# Subfolder browse + QR code endpoints
# ---------------------------------------------------------------------------

@router.get("/mobile/folder")
async def mobile_list_folder(request: Request, subdir: str = ""):
    """List immediate contents (subfolders + files) of a subfolder."""
    from backend.api import _get_app_state

    state = _get_app_state(request)
    if not state.config.get("mobile_transfer_enabled", True):
        return {"success": False, "error": "모바일 전송이 비활성화되어 있습니다."}
    from backend.mobile_transfer import get_transfer_base, list_folder
    base   = get_transfer_base()
    result = list_folder(base, subdir)
    return {"success": True, **result}


@router.get("/mobile/qrcode")
async def mobile_qrcode(request: Request):
    """
    Generate and return a QR code PNG pointing to this server's /mobile page.
    The URL uses the machine's LAN IP so smartphones on the same Wi-Fi can reach it.
    """
    from backend.api import _get_app_state

    state = _get_app_state(request)
    if not state.config.get("mobile_transfer_enabled", True):
        return Response(content="모바일 전송이 비활성화되어 있습니다.", status_code=403)
    # Stage M01-S (2026-04-20): LAN IP 동적 갱신 (Wi-Fi 변경/VPN 대응).
    from backend.mobile_transfer import refresh_lan_ip
    lan_ip = refresh_lan_ip(state)
    url = _mobile_qr_url(state, lan_ip, "/mobile")
    try:
        from backend.mobile_transfer import generate_qr_bytes
        qr_png = generate_qr_bytes(url)
        return Response(
            content=qr_png,
            media_type="image/png",
            headers={"Cache-Control": "no-store"},
        )
    except RuntimeError as e:
        logger.warning(f"QR generation failed: {e}")
        return {"success": False, "error": str(e)}


# ---------------------------------------------------------------------------
# QR two-endpoint approach (v1.7) — stable backend QR generation
# ---------------------------------------------------------------------------

@router.get("/mobile/qrcode-info")
async def mobile_qrcode_info(request: Request):
    """
    Return JSON with the mobile URL and the QR image endpoint URL.
    Frontend renders: <img src=data.qr_image_url>
    """
    from backend.api import _get_app_state

    state  = _get_app_state(request)
    # Stage M01-S (2026-04-20): LAN IP 동적 갱신 (Wi-Fi 변경/VPN 대응).
    from backend.mobile_transfer import refresh_lan_ip
    lan_ip = refresh_lan_ip(state)
    # ⚠️ Phase 6-U90b (2026-05-27): _연결 QR vs 채팅 QR 엔드포인트 차이_ (사용자 명시).
    #   /mobile      = 연결 pane QR (히어로 — 보내기/채팅 선택 진입)
    #   /mobile/chat = 채팅 pane QR (바로 채팅 진입)
    # Phase 6-U93 (2026-05-27): LAN Token 폐기 — URL 깨끗 (?u= 부착 X).
    dest = (request.query_params.get("dest") or "").strip().lower()
    path = "/mobile/chat" if dest == "chat" else "/mobile"
    url = _mobile_qr_url(state, lan_ip, path)
    return {
        "success":      True,
        "url":          url,
        "qr_image_url": "/api/mobile/qr-image" + (f"?dest={dest}" if dest else ""),
    }


@router.get("/mobile/qr-image")
async def mobile_qr_image(request: Request):
    """
    Return a QR code PNG using Python qrcode library.
    Uses Response(content=bytes) — NOT StreamingResponse — to avoid BytesIO buffer hang.
    LAN IP is used so the QR points to the correct address.
    """
    from backend.api import _get_app_state

    state  = _get_app_state(request)
    # Stage M01-S (2026-04-20): LAN IP 동적 갱신 (Wi-Fi 변경/VPN 대응).
    # Phase 6-U51 (2026-05-26): QR URL = /mobile (히어로) 로 환원. _이전_ /mobile/chat
    #   직행 패턴은 mobile-hero (보내기/채팅 선택 화면) 폐기 시 의도였으나, 현재 hero 가
    #   다시 진입점 — 사용자가 보내기/채팅 골라야 함. qrcode-info 의 url 과도 일치.
    # ⚠️ Phase 6-U90b (2026-05-27): _연결 QR vs 채팅 QR 엔드포인트 차이_ (사용자 명시).
    #   /mobile      = 연결 pane QR (히어로 — 보내기/채팅 선택 진입)
    #   /mobile/chat = 채팅 pane QR (바로 채팅 진입)
    # Phase 6-U93 (2026-05-27): LAN Token 폐기 — URL 깨끗 (?u= 부착 X).
    from backend.mobile_transfer import refresh_lan_ip
    lan_ip = refresh_lan_ip(state)
    dest = (request.query_params.get("dest") or "").strip().lower()
    path = "/mobile/chat" if dest == "chat" else "/mobile"
    url = _mobile_qr_url(state, lan_ip, path)
    try:
        import qrcode as _qrcode  # type: ignore
        import io as _io
        img = _qrcode.make(url)
        buf = _io.BytesIO()
        img.save(buf, format="PNG")
        # StreamingResponse causes hang with BytesIO — use Response with .getvalue()
        return Response(
            content=buf.getvalue(),
            media_type="image/png",
            headers={"Cache-Control": "no-store"},
        )
    except ImportError:
        logger.warning("qrcode package not installed — returning 503")
        return Response(content="qrcode 패키지가 필요합니다. pip install qrcode[pil]", status_code=503)
    except Exception as e:
        logger.exception(f"QR image generation failed: {e}")
        return Response(content=str(e), status_code=500)
