"""
CatchBox V4 -- CatchLink 통합 타임라인 (텔레그램 Saved Messages 스타일).

철학:
  PC·모바일이 같은 "나에게 채팅" 로그를 공유한다. "보냄/받음" 구분 없이
  어느 쪽에서 올려두든 양쪽에서 보이고, 앱을 껐다 켜도 기록이 유지된다.

저장소:
  data/catchlink_timeline.jsonl   — append-only 줄단위 JSON.
  각 줄 = { id, ts, origin, type, content }
    id      : "m_" + 짧은 base36 (timestamp+random)
    ts      : UNIX epoch float
    origin  : "pc" | "mobile"
    type    : "text" | "url" | "image" | "file" | "folder"
              (image/file/folder 은 mobile_chat / pc-to-mobile 업로드 훅에서 자동 append)
    content : type 별 스키마 (text/url 은 string, 나머지는 dict)

엔드포인트:
  GET    /api/catchlink/timeline?limit=100&before=<ts>  — 최근 메시지 페이지
  POST   /api/catchlink/post    body:{type,content,origin}  — 텍스트/URL 추가
  DELETE /api/catchlink/msg/{id}                            — 개별 삭제

WebSocket:
  manager.broadcast({type:"catchlink_new", message:{...}})
  mobile_chat_mgr.broadcast({type:"catchlink_new", message:{...}})
  → PC 와 모바일 양쪽 채팅창이 실시간 동기화.

보관 정책 (사용자 확정 2026-04-18):
  모두 무한 보관 — 수동 삭제만. 파일 시스템 단위 정리(용량 압박 시 archive
  롤오버) 는 추후 결정.
"""
from __future__ import annotations

import asyncio
import io
import json
import logging
import os
import random
import re as _re_thumb
import secrets as _secrets
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from pydantic import BaseModel

logger = logging.getLogger("catchbox.api.catchlink")
router = APIRouter()

# ---------------------------------------------------------------------------
# 저장소 위치: project_root/data/catchlink_timeline.jsonl
# ---------------------------------------------------------------------------
def _data_dir() -> Path:
    # backend/api_catchlink.py 에서 두 단계 올라가면 project root
    here = Path(__file__).resolve().parent.parent
    d = here / "data"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _timeline_path() -> Path:
    return _data_dir() / "catchlink_timeline.jsonl"


# ---------------------------------------------------------------------------
# 🖼️ 썸네일 캐시 (2026-05-21)
# ---------------------------------------------------------------------------
# 채팅 기록용 작은 JPEG 썸네일 (~30KB/장) 만 디스크 영구 보존.
# 풀파일 원본은 메모리 캐시 (1h TTL). 만료 후엔 클릭 시 broken-link.
#
# 디렉토리: data/catchlink_thumbs/{token}.jpg
# 정책: _우리가 만든_ 캐시 = 우리 책임. 자동 삭제 없음. 사용자가 폴더를
#       직접 정리하거나 (추후) 설정 메뉴의 "썸네일 캐시 정리" 버튼으로만.
# ---------------------------------------------------------------------------

_THUMB_DIR_NAME = "catchlink_thumbs"
# 2026-05-23: JPEG 240px → WebP 400px (share_files 와 동일 사양).
# 400px 는 모바일 retina 그리드/앨범 모달 모두에서 선명. WebP q78 ≈ JPEG q85 화질 + 30% 절약.
_THUMB_MAX_DIM = 1280   # 고해상 — 스크린샷/글씨 선명. 손실 q90 으로도 1280px 면 충분히 또렷.
_THUMB_QUALITY = 90     # 🔴 2026-06-12: 무손실→손실 q90 (큰 사진 lazy 썸 998ms→~165ms). 1280px 고해상.
_THUMB_TOKEN_RE = _re_thumb.compile(r'^[A-Za-z0-9_\-]{1,64}$')


def _thumb_dir() -> Path:
    p = _data_dir() / _THUMB_DIR_NAME
    p.mkdir(parents=True, exist_ok=True)
    return p


def _save_thumb_bytes(thumb_bytes: bytes) -> str:
    """이미 생성된 JPEG 썸네일 바이트를 토큰명으로 저장 → 토큰 반환."""
    token = _secrets.token_urlsafe(12)
    (_thumb_dir() / f"{token}.jpg").write_bytes(thumb_bytes)
    return token


def _encode_thumb(img) -> Optional[bytes]:
    """PIL Image → WebP bytes (RGB 변환 + thumbnail). 실패 시 None.

    2026-05-23: share_files 와 동일하게 WebP. 투명 PNG 는 _flatten 으로 흰 배경 합성
    (단순 convert("RGB") 는 알파 영역이 _검정_ 으로 떨어짐 — share 와 같은 버그 회피)."""
    try:
        img.thumbnail((_THUMB_MAX_DIM, _THUMB_MAX_DIM))
        # 투명 처리 (share api 의 _flatten_to_rgb 와 동일 패턴)
        if img.mode in ("RGBA", "LA"):
            from PIL import Image as _Image
            bg = _Image.new("RGB", img.size, (255, 255, 255))
            bg.paste(img, mask=img.split()[-1])
            img = bg
        elif img.mode == "P":
            if "transparency" in img.info:
                from PIL import Image as _Image
                img = img.convert("RGBA")
                bg = _Image.new("RGB", img.size, (255, 255, 255))
                bg.paste(img, mask=img.split()[-1])
                img = bg
            else:
                img = img.convert("RGB")
        elif img.mode != "RGB":
            img = img.convert("RGB")
        out = io.BytesIO()
        # 🔴 2026-06-12: 손실 WebP q90 method2 — 큰 사진 lazy 썸 생성이 무손실 q100 m4 에서
        #   ~998ms(체감 5초+)였던 것 ~165ms 로 (6배). 1280px 고해상이라 스크린샷·글씨도 또렷
        #   (손실 뭉개짐은 옛 400px 저화질 때 문제였고, 고해상에선 무관). 엔드포인트의 draft 디코드와 합산.
        img.save(out, "WEBP", quality=_THUMB_QUALITY, method=2)
        return out.getvalue()
    except Exception:
        logger.debug("thumb encode failed", exc_info=True)
        return None


# 2026-05-21 (Phase 2): legacy save_thumb_from_bytes + /api/catchlink/thumb/{token}
#   엔드포인트는 _완전 폐기_. PC→Mobile 메모리 캐시가 사라지면서 더 이상 호출처 없음.
#   유일한 썸 진입점은 아래 path-based /api/catchlink/thumb/{msg_id}/{idx} (lazy).


# ---------------------------------------------------------------------------
# 🎯 path-based file & thumb serve (2026-05-21, V4.Box 패턴)
# ---------------------------------------------------------------------------
# URL: /api/catchlink/file/{msg_id}/{idx} → jsonl 의 content.files[idx].local_path
#                                            → FileResponse 로 _사용자 디스크에서 직접 스트림_
# URL: /api/catchlink/thumb/{msg_id}/{idx} → lazy PIL 생성 + disk cache 재사용
# 사용자 파일은 _읽기만_, 사본 안 만듦. path 가 사라지면 자연스럽게 404.
# ---------------------------------------------------------------------------

_MSG_ID_RE = _re_thumb.compile(r"^[A-Za-z0-9_\-]{1,128}$")


def _lookup_message_by_id(msg_id: str) -> Optional[Dict[str, Any]]:
    """jsonl 에서 해당 id 의 메시지를 찾아 반환. 없으면 None.
    파일 작아서 전체 스캔으로 충분 (보통 100K 라인 이하)."""
    path = _timeline_path()
    if not path.exists():
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            for line in f:
                line = line.strip()
                if not line:
                    continue
                try:
                    rec = json.loads(line)
                except Exception:
                    continue
                if rec.get("id") == msg_id:
                    return rec
    except Exception:
        logger.exception("lookup_message_by_id read failed")
    return None


def _local_path_of(msg: Dict[str, Any], idx: int) -> Optional[str]:
    """msg.content.files[idx].local_path 안전 추출."""
    if not msg:
        return None
    content = msg.get("content") or {}
    files = content.get("files") or []
    if idx < 0 or idx >= len(files):
        return None
    lp = (files[idx] or {}).get("local_path") or ""
    return lp.strip() or None


@router.get("/catchlink/file/{msg_id}/{idx}")
async def catchlink_file(msg_id: str, idx: int):
    """채팅 메시지 안 파일을 _사용자 원본 디스크에서 직접 스트림_.
    사본 안 만들고 우리 메모리에도 안 올림. PIL/aiofiles 도 안 씀 — 그냥 FileResponse.

    Phase 6-U70 (2026-05-26): _Content-Disposition: inline_ 명시 — 모바일 크롬이
    형식별 처리 (PDF/이미지/MP4 = 인라인 viewer, 미지원 = 다운로드). _이전_ filename
    인자가 FastAPI 가 attachment 강제 → 모든 파일이 다운로드 강제됐던 버그.
    filename* (RFC 5987) 으로 한글 파일명도 다운로드 시 보존.
    """
    from urllib.parse import quote
    if not _MSG_ID_RE.match(msg_id) or idx < 0:
        raise HTTPException(status_code=404, detail="invalid id/idx")
    msg = _lookup_message_by_id(msg_id)
    lp = _local_path_of(msg, idx)
    if not lp or not os.path.isfile(lp):
        # 사용자가 파일 옮기거나 지움 — 자연스러운 404. 우리가 만든 게 아니라 알 수 없음.
        raise HTTPException(status_code=404, detail="source moved or removed")
    content = msg.get("content") or {}
    fmeta = (content.get("files") or [])[idx] or {}
    fname = fmeta.get("name") or os.path.basename(lp)
    mime = fmeta.get("mime") or "application/octet-stream"
    return FileResponse(
        lp,
        media_type=mime,
        headers={
            "Content-Disposition": f"inline; filename*=UTF-8''{quote(fname)}",
        },
    )


@router.get("/catchlink/thumb/{msg_id}/{idx}")
async def catchlink_thumb_by_msg(msg_id: str, idx: int):
    """채팅 메시지 안 이미지의 썸네일 (lazy 생성 + disk 캐시).
    같은 (msg_id, idx) 에 대해 _첫 요청_ 시 PIL 로 생성·저장, 이후엔 디스크에서 직접 반환.

    2026-05-23: JPEG 240 → WebP 400 (share_files 와 동일 사양).
    DSLR 사진은 EXIF 내장 썸네일 먼저 시도 (수 ms 안에 응답, 풀 디코딩 X).
    응답에 Cache-Control: public, max-age=86400 추가 — 브라우저가 1일 캐시.
    """
    if not _MSG_ID_RE.match(msg_id) or idx < 0:
        raise HTTPException(status_code=404, detail="invalid id/idx")
    cache_name = f"{msg_id}_{idx}.webp"
    cached = _thumb_dir() / cache_name
    cache_headers = {"Cache-Control": "public, max-age=86400"}
    if cached.exists():
        return FileResponse(str(cached), media_type="image/webp", headers=cache_headers)
    # 옛 .jpg 캐시도 인지 (이전 버전 사용자) — 있으면 그대로 서빙 (점진 마이그레이션).
    legacy_jpg = _thumb_dir() / f"{msg_id}_{idx}.jpg"
    if legacy_jpg.exists():
        return FileResponse(str(legacy_jpg), media_type="image/jpeg", headers=cache_headers)

    msg = _lookup_message_by_id(msg_id)
    lp = _local_path_of(msg, idx)
    if not lp or not os.path.isfile(lp):
        raise HTTPException(status_code=404, detail="source moved or removed")
    # lazy 생성 — PIL 이 _읽기만_ 함, 원본 파일에 절대 안 씀
    try:
        from PIL import Image, ImageOps, ImageFile
        ImageFile.LOAD_TRUNCATED_IMAGES = True

        # 🔵 2026-06-08: EXIF 내장 썸네일(작은 손실 jpg ~160px)은 건너뜀 —
        #   무손실 고해상 우선(스크린샷·글씨 선명). 풀 디코딩 → 무손실 WebP.
        with Image.open(lp) as img:
            # 🔴 2026-06-12: draft 디코드 — JPEG 을 1/2~1/8 DCT 스케일로 _빠르게_ 디코딩(품질 손실 0,
            #   어차피 다운스케일). 큰 사진 디코드 비용 대폭 감소. _반드시_ 픽셀 로드(exif_transpose) 전에.
            try:
                img.draft("RGB", (_THUMB_MAX_DIM, _THUMB_MAX_DIM))
            except Exception:
                pass
            try:
                img = ImageOps.exif_transpose(img)
            except Exception:
                pass
            thumb = _encode_thumb(img)
        if thumb is None:
            raise HTTPException(status_code=500, detail="thumb encode failed")
        cached.write_bytes(thumb)
    except HTTPException:
        raise
    except Exception:
        logger.exception("lazy thumb gen failed for %s idx=%s", msg_id, idx)
        raise HTTPException(status_code=500, detail="thumb gen failed")
    return FileResponse(str(cached), media_type="image/webp", headers=cache_headers)


# ---------------------------------------------------------------------------
# 📦 ZIP 다운로드 — 모바일 채팅 라이트박스 "전체 저장" / "선택 저장 (2장+)"
# ---------------------------------------------------------------------------
# 모바일 브라우저는 단순 a[download] 다중 호출을 차단 (특히 카톡/인앱·iOS Safari)
# → 2장+ 일괄 저장 시 첫 1장만 저장됨. share_files 의 /share/{token}/zip 패턴
# 그대로 도입 — POST 로 msg_id + indices 받아 ZIP 스트림.
# 보안: msg_id 매칭 검증 + 각 파일의 local_path 가 실제 디스크에 존재해야만 포함.
# ---------------------------------------------------------------------------

class _ZipRequest(BaseModel):
    msg_id: str
    indices: Optional[List[int]] = None  # None → 메시지의 모든 파일


@router.post("/catchlink/zip")
async def catchlink_zip(req: _ZipRequest):
    """채팅 메시지 안 파일들을 한 번에 ZIP 으로 다운로드.

    Body:
        msg_id: 채팅 메시지 ID (m_xxx)
        indices: 다운로드할 파일 인덱스 배열 (생략 시 전체)

    응답: application/zip 스트리밍.

    참고: share_files 의 /share/{token}/zip 패턴 (api_share.py:1141~) 과 동일.
    동시 다중 다운로드 차단 회피용 — 모바일에선 사실상 유일한 일괄 저장 방법.
    """
    if not _MSG_ID_RE.match(req.msg_id):
        raise HTTPException(status_code=400, detail="invalid msg_id")
    msg = _lookup_message_by_id(req.msg_id)
    if not msg:
        raise HTTPException(status_code=404, detail="message not found")
    content = msg.get("content") or {}
    files = content.get("files") or []
    if not files:
        raise HTTPException(status_code=400, detail="message has no files")

    # indices 정규화 — None → 전체, 중복/범위 외/순서 보정
    if req.indices is None:
        idxs = list(range(len(files)))
    else:
        seen = set()
        idxs = []
        for raw in req.indices:
            try:
                v = int(raw)
            except (TypeError, ValueError):
                continue
            if v < 0 or v >= len(files) or v in seen:
                continue
            seen.add(v)
            idxs.append(v)
    if not idxs:
        raise HTTPException(status_code=400, detail="no valid indices")

    # 각 파일의 local_path 해석 + 디스크 존재 검증
    abs_files: List[tuple] = []  # (Path, arcname)
    name_count: Dict[str, int] = {}
    for i in idxs:
        fmeta = files[i] or {}
        lp = (fmeta.get("local_path") or "").strip()
        if not lp or not os.path.isfile(lp):
            continue  # 사용자가 파일 옮기거나 지움 → 조용히 스킵
        # arcname 충돌 회피 (드물지만 같은 이름 있을 때 _1 _2 suffix)
        raw_name = fmeta.get("name") or Path(lp).name
        if raw_name in name_count:
            name_count[raw_name] += 1
            stem, dot, ext = raw_name.rpartition(".")
            if dot:
                arcname = f"{stem}_{name_count[raw_name]}.{ext}"
            else:
                arcname = f"{raw_name}_{name_count[raw_name]}"
        else:
            name_count[raw_name] = 0
            arcname = raw_name
        abs_files.append((Path(lp), arcname))

    if not abs_files:
        raise HTTPException(status_code=404, detail="no files available")

    # ZIP 생성 (임시 파일 → 스트림). ZIP_STORED — JPEG/MP4 는 이미 압축되어 있어 의미 없음.
    import zipfile
    import tempfile
    import urllib.parse as _ulp

    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".zip")
    tmp_path = tmp.name
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED, allowZip64=True) as zf:
            for abs_path, arcname in abs_files:
                try:
                    zf.write(str(abs_path), arcname)
                except Exception:
                    continue
        tmp.close()
    except Exception:
        tmp.close()
        try:
            os.unlink(tmp_path)
        except OSError:
            pass
        raise HTTPException(status_code=500, detail="zip build failed")

    file_size = Path(tmp_path).stat().st_size

    def _zip_iter():
        try:
            with open(tmp_path, "rb") as f:
                while True:
                    chunk = f.read(1024 * 1024)  # 1MB chunks
                    if not chunk:
                        break
                    yield chunk
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

    # 파일명 — "CatchBox_YYYYMMDD_HHMMSS.zip" (메시지 ts 기준)
    ts = msg.get("ts") or time.time()
    try:
        from datetime import datetime as _dt
        stamp = _dt.fromtimestamp(float(ts)).strftime("%Y%m%d_%H%M%S")
    except Exception:
        stamp = "files"
    zip_name = f"CatchBox_{stamp}.zip"

    return StreamingResponse(
        _zip_iter(),
        media_type="application/zip",
        headers={
            "Content-Disposition": (
                f'attachment; filename="CatchBox.zip"; '
                f"filename*=UTF-8''{_ulp.quote(zip_name)}"
            ),
            "Content-Length": str(file_size),
        },
    )


# ---------------------------------------------------------------------------
# 동시 쓰기 보호 (FastAPI 싱글 프로세스 가정 — Windows asyncio.Lock)
# ---------------------------------------------------------------------------
_write_lock = asyncio.Lock()


def _new_id() -> str:
    """앞부분은 timestamp(36진법), 뒷부분은 랜덤 3자 — 전역 유일 + 시간순 정렬 편함."""
    t = int(time.time() * 1000)
    r = random.randint(0, 46655)  # 36^3 - 1
    return f"m_{t:x}_{r:03x}"


async def fetch_og_for_text(content: str, msg_type: str) -> Optional[Dict[str, Any]]:
    """v5.3 (2026-04-26): URL/text 메시지 → 첫 URL 추출 → og-preview 호출 → og 메타 반환.

    msg_type:
      "url"  : content 전체를 URL 로 사용
      "text" : content 안 첫 URL 자동 추출
    Returns:
      {"title", "image", "description", "url", ...} 또는 None (실패/빈값)
    """
    target_url = None
    if msg_type == "url" and isinstance(content, str):
        target_url = content.strip()
    elif msg_type == "text" and isinstance(content, str):
        m = _RE_FIND_URL.search(content)
        if m:
            target_url = m.group(0).rstrip(".,;:!?)\"'>")

    if not target_url:
        return None

    try:
        from backend.api_preview import og_preview, AnalyzeRequest
        resp = await og_preview(AnalyzeRequest(url=target_url))
        if resp and isinstance(resp, dict) and resp.get("success") and resp.get("data"):
            og_data = resp["data"]
            if og_data.get("title") or og_data.get("image"):
                logger.info(
                    f"[og fetch] type={msg_type} url={target_url[:80]} "
                    f"title={og_data.get('title','')[:40]!r}"
                )
                return og_data
            logger.info(f"[og fetch] empty (no title/image) for {target_url[:80]}")
        else:
            logger.info(f"[og fetch] no data for {target_url[:80]}")
    except Exception as e:
        logger.warning(f"[og fetch] exception: {e}", exc_info=True)
    return None


async def _append_message(
    *, origin: str, msg_type: str, content: Any,
    ts: Optional[float] = None, client_id: Optional[str] = None,
    extra: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """타임라인에 한 줄 append. 호출 측에서 await 해야 함.

    client_id: 프론트엔드가 미리 생성한 id. 있으면 이걸 msg.id 로 사용 →
               POST 응답 보다 먼저 catchlink_new WS 이벤트가 도착해도 프론트
               에서 미리 data-mid 로 심어둔 값과 일치하여 중복 렌더 방지.
    extra:     v5.2 — type=url 일 때 OG 메타 등 추가 필드. msg dict 에 머지됨.
               jsonl 에 영구 저장 → 재진입시 OG 카드 복원.
    """
    msg_id = (client_id or "").strip() or _new_id()
    msg = {
        "id": msg_id,
        "ts": ts if ts is not None else time.time(),
        "origin": origin,
        "type": msg_type,
        "content": content,
    }
    if extra and isinstance(extra, dict):
        # 시스템 필드 보호 — 사용자 입력으로 덮어쓰지 못하게
        for k, v in extra.items():
            if k not in ("id", "ts", "origin", "type", "content"):
                msg[k] = v
    path = _timeline_path()
    async with _write_lock:
        # 동기 I/O 이지만 append 줄 단위라 빠름 (blocking 최소).
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps(msg, ensure_ascii=False) + "\n")
    return msg


def _read_tail(limit: int = 100, before_ts: Optional[float] = None) -> List[Dict[str, Any]]:
    """파일 끝에서부터 limit 개 읽어 ts 오름차순 리스트로 반환.

    before_ts 지정 시: 그보다 이전(ts <) 메시지만. 무한 스크롤 용.

    성능: jsonl 이 100,000 줄 넘기 전까지는 단순 read-all 로 충분.
          이후 필요하면 mmap + reverse 로 최적화.
    """
    path = _timeline_path()
    if not path.exists():
        return []
    try:
        with open(path, "r", encoding="utf-8") as f:
            all_lines = f.readlines()
    except Exception:
        logger.exception("timeline read failed")
        return []

    out: List[Dict[str, Any]] = []
    # 뒤에서부터 훑어 조건 만족하는 limit 개 수집
    for line in reversed(all_lines):
        line = line.strip()
        if not line:
            continue
        try:
            rec = json.loads(line)
        except Exception:
            continue
        if before_ts is not None and rec.get("ts", 0) >= before_ts:
            continue
        out.append(rec)
        if len(out) >= limit:
            break
    out.reverse()  # ts 오름차순
    return out


def _delete_by_id(msg_id: str) -> bool:
    """해당 id 메시지를 타임라인에서 제거. 임시 파일 기반 rewrite."""
    path = _timeline_path()
    if not path.exists():
        return False
    tmp = path.with_suffix(".jsonl.tmp")
    found = False
    try:
        with open(path, "r", encoding="utf-8") as r, open(tmp, "w", encoding="utf-8") as w:
            for line in r:
                line_stripped = line.strip()
                if not line_stripped:
                    continue
                try:
                    rec = json.loads(line_stripped)
                except Exception:
                    w.write(line)
                    continue
                if rec.get("id") == msg_id:
                    found = True
                    continue
                w.write(line_stripped + "\n")
        os.replace(tmp, path)
    except Exception:
        logger.exception("timeline delete failed")
        try:
            if tmp.exists():
                tmp.unlink()
        except Exception:
            pass
        return False
    return found


def _delete_by_ids(msg_ids: List[str]) -> List[str]:
    """여러 id 한꺼번에 단일 rewrite 패스로 제거. 반환 = 실제 삭제된 id 리스트.

    Phase 6-U85 (2026-05-27): 선택 모드 다중 삭제 — _delete_by_id 를 N 번 호출하면
    파일 rewrite 가 N 번 발생. 한 번의 패스로 정리.

    절대 규칙: timeline 항목만 제거 — content.files[].local_path 의 실 파일은
    절대 건드리지 않음 (feedback_never_delete_user_files.md).
    """
    path = _timeline_path()
    if not path.exists() or not msg_ids:
        return []
    targets = set(msg_ids)
    tmp = path.with_suffix(".jsonl.tmp")
    removed: List[str] = []
    try:
        with open(path, "r", encoding="utf-8") as r, open(tmp, "w", encoding="utf-8") as w:
            for line in r:
                line_stripped = line.strip()
                if not line_stripped:
                    continue
                try:
                    rec = json.loads(line_stripped)
                except Exception:
                    w.write(line)
                    continue
                rid = rec.get("id")
                if rid in targets:
                    removed.append(rid)
                    continue
                w.write(line_stripped + "\n")
        os.replace(tmp, path)
    except Exception:
        logger.exception("timeline batch delete failed")
        try:
            if tmp.exists():
                tmp.unlink()
        except Exception:
            pass
        return []
    return removed


# ---------------------------------------------------------------------------
# 외부 모듈에서 호출하는 헬퍼 — 파일/이미지 업로드가 완료되면 이 함수로 append.
#   backend/api_mobile_chat.py / pc-to-mobile 업로드 핸들러에서 import 해서 사용.
# ---------------------------------------------------------------------------
async def append_upload_report(
    *,
    source: str,                       # "mobile_send" | "mobile_chat" | "guest_upload"
    saved_count: int,
    total_size: int = 0,
    elapsed_sec: float = 0.0,
    max_speed_bps: float = 0.0,
    avg_speed_bps: float = 0.0,
    subfolder: str = "",
    session_id: str = "",
    upload_session_id: str = "",
    guest: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """업로드 완료 _리포트 카드_ 를 catchlink timeline 에 append + 양방향 broadcast.

    Phase 6-U1 (2026-05-25): 퀵쉐어식 UX — 폰 보내기 끝나면 PC chat + 모바일 chat 에
    _자동 카드 등장_. 폰에서도 다시 보고 _공유_ 가능. 외부공유 게스트 업로드도 동일.

    msg type = 'upload_complete' (신규 — file/image/text/url 과 별개)
    origin = 'pc' (PC backend 가 broadcast 주체)
    content = {
        source        : mobile_send / mobile_chat / guest_upload
        saved_count   : 받은 파일 수
        total_size    : 총 bytes
        elapsed_sec   : 전송 소요 시간
        max_speed_bps : 최고 속도 (bytes/s)
        avg_speed_bps : 평균 속도 (bytes/s)
        subfolder     : 저장 폴더 (Downloads/CatchBox/<subfolder>)
        session_id    : 전송 세션 ID
        upload_session_id : 사용자 액션 ID
        guest         : 게스트 정보 (외부공유 게스트 업로드 시) — share_label / ip_hash
    }

    _inject_file_urls 는 type='image'/'file' 만 처리하므로 'upload_complete' 는 그대로 통과.
    """
    content = {
        "source": source,
        "saved_count": int(saved_count),
        "total_size": int(total_size),
        "elapsed_sec": float(elapsed_sec),
        "max_speed_bps": float(max_speed_bps),
        "avg_speed_bps": float(avg_speed_bps),
        "subfolder": subfolder or "",
        "session_id": session_id or "",
        "upload_session_id": upload_session_id or "",
    }
    if guest and isinstance(guest, dict):
        content["guest"] = guest
    msg = await _append_message(origin="pc", msg_type="upload_complete", content=content)
    # 양방향 broadcast (PC + 모바일 chat 자동 카드 등장)
    try:
        await broadcast_new(msg)
    except Exception:
        logger.exception("append_upload_report broadcast failed")
    return msg


async def append_file_arrival(
    *,
    origin: str,  # "pc" (PC가 폰으로 보냄) | "mobile" (폰이 PC로 보냄)
    files: List[Dict[str, Any]],  # 각 {name, size, mime, rel, thumb_url?}
    total_size: int = 0,
    session_id: str = "",
    upload_session_id: str = "",
) -> Dict[str, Any]:
    """업로드 완료 이벤트를 timeline 에 쌓는다. 1건 append = 파일 그룹 1개.

    `upload_session_id` (2026-05-21): 프론트가 _한 사용자 액션_ (한 번의 드래그·
    파일 선택 등) 마다 생성하는 ID. 워커큐가 N batches 로 쪼개도 동일 ID 공유.
    백엔드는 _같은 upload_session_id 일 때만_ 머지 → "별개 사용자 액션끼리는
    절대 합쳐지지 않음" 보장.

    v4.10.4 (2026-04-22): Windows .url 쇼트컷 파일 자동 해석.
      모바일에서 유튜브 영상 공유 → 브라우저가 `.url` shortcut (INI 포맷) 파일을
      생성해서 PC로 보내는 경우가 흔함. 기존엔 파일 카드로 표시돼 OG/다운로드
      액션이 없었음 → 사용자 피드백: "URL 로 인식되어 OG 카드가 떠야 한다".
      단일 `.url` 파일이면 내용에서 `URL=...` 를 파싱해 `type="url"` 메시지로
      저장. 물리 파일은 그대로 유지 (필요하면 캐치박스에서 여전히 접근 가능).
    """
    if len(files) == 1 and (files[0].get("name") or "").lower().endswith(".url"):
        referenced = _extract_url_from_shortcut(files[0])
        if referenced:
            return await _append_message(origin=origin, msg_type="url", content=referenced)

    imgs = [f for f in files if (f.get("mime") or "").startswith("image/")]
    msg_type = "image" if imgs and len(imgs) == len(files) else "file"

    # 2026-05-21: 시간 윈도우 통합 — 같은 upload_session_id _그리고_ 10초 이내일 때만.
    #   upload_session_id 가 비어있으면 (호환 모드) 머지 안 함 — 안전 우선.
    if upload_session_id:
        merged = await _try_merge_with_previous(
            origin=origin, msg_type=msg_type, files=files,
            total_size=total_size, session_id=session_id,
            upload_session_id=upload_session_id, window_sec=10.0,
        )
        if merged is not None:
            return merged

    content = {
        "files": files,
        "count": len(files),
        "total_size": total_size,
        "images": imgs,
        "session_id": session_id,
        "upload_session_id": upload_session_id,
    }
    return await _append_message(origin=origin, msg_type=msg_type, content=content)


def _msg_local_path_set(msg: Dict[str, Any]) -> set:
    """메시지의 파일 local_path 집합 (정규화). 빈 set 이면 파일 메시지 아님."""
    import os as _os
    c = msg.get("content") or {}
    files = c.get("files") or []
    out = set()
    for f in (files or []):
        lp = ((f or {}).get("local_path") or "").strip()
        if lp:
            try:
                out.add(_os.path.normcase(_os.path.normpath(lp)))
            except Exception:
                out.add(lp)
    return out


async def redrop_existing_by_paths(paths) -> Optional[Dict[str, Any]]:
    """🔴 채팅 중복 재전송 — 드롭한 파일 경로 집합과 _완전히 같은_ 기존 메시지가 있으면
    새 줄을 쌓지 않고 그 메시지를 _맨 끝(최신)으로 이동 + ts 갱신_ 후 반환. 없으면 None.
    (호출 측이 broadcast_new 로 재게시 → 폰 채팅 맨 아래에 다시 뜸.) (2026-06-03)"""
    import os as _os
    target = set()
    for p in (paths or []):
        if not p:
            continue
        try:
            target.add(_os.path.normcase(_os.path.normpath(str(p))))
        except Exception:
            target.add(str(p))
    if not target:
        return None

    path = _timeline_path()
    if not path.exists():
        return None
    async with _write_lock:
        try:
            with open(path, "r", encoding="utf-8") as f:
                lines = f.readlines()
        except Exception:
            logger.exception("[redrop] timeline read failed")
            return None
        recs: List[Dict[str, Any]] = []
        for ln in lines:
            s = ln.strip()
            if not s:
                continue
            try:
                recs.append(json.loads(s))
            except Exception:
                pass
        found = -1
        for i in range(len(recs) - 1, -1, -1):   # 최신부터
            m = recs[i]
            if m.get("type") not in ("file", "image"):
                continue
            if _msg_local_path_set(m) == target:
                found = i
                break
        if found < 0:
            return None
        msg = recs.pop(found)
        msg["ts"] = time.time()        # 맨 아래(최신)로
        recs.append(msg)
        tmp = path.with_suffix(".jsonl.tmp")
        try:
            with open(tmp, "w", encoding="utf-8") as f:
                for m in recs:
                    f.write(json.dumps(m, ensure_ascii=False) + "\n")
            tmp.replace(path)
        except Exception:
            logger.exception("[redrop] timeline rewrite failed")
            return None
        return msg


async def _try_merge_with_previous(
    *,
    origin: str,
    msg_type: str,
    files: List[Dict[str, Any]],
    total_size: int,
    session_id: str,
    upload_session_id: str,
    window_sec: float,
) -> Optional[Dict[str, Any]]:
    """직전 메시지가 같은 origin + 같은 type + 같은 upload_session_id +
    window_sec 이내면 그 메시지의 content.files 에 새 files 를 누적하고 ts 를 갱신.
    jsonl 마지막 라인을 교체 (rewrite). 병합된 메시지 dict 를 반환.
    조건 불충족 시 None."""
    path = _timeline_path()
    if not path.exists():
        return None
    try:
        with open(path, "r", encoding="utf-8") as f:
            all_lines = f.readlines()
    except Exception:
        logger.exception("timeline merge read failed")
        return None
    # 마지막 비어있지 않은 라인 찾기
    last_idx = -1
    for i in range(len(all_lines) - 1, -1, -1):
        if all_lines[i].strip():
            last_idx = i
            break
    if last_idx < 0:
        return None
    try:
        last_rec = json.loads(all_lines[last_idx].strip())
    except Exception:
        return None
    # 조건 검사
    if last_rec.get("origin") != origin:
        return None
    if last_rec.get("type") != msg_type:
        return None
    # upload_session_id 매칭 — 별개 사용자 액션끼리는 절대 머지 X
    last_content = last_rec.get("content") or {}
    if (last_content.get("upload_session_id") or "") != upload_session_id:
        return None
    last_ts = float(last_rec.get("ts", 0) or 0)
    now = time.time()
    if now - last_ts > window_sec:
        return None
    # 병합
    last_files = list(last_content.get("files") or [])
    new_files = last_files + list(files)
    new_total = (last_content.get("total_size", 0) or 0) + (total_size or 0)
    last_content["files"] = new_files
    last_content["count"] = len(new_files)
    last_content["total_size"] = new_total
    last_content["images"] = [f for f in new_files if (f.get("mime") or "").startswith("image/")]
    last_rec["content"] = last_content
    last_rec["ts"] = now  # 갱신 — 후속 batch 도 같은 윈도우 안에 묶임
    # jsonl 마지막 라인 교체 (rewrite)
    async with _write_lock:
        all_lines[last_idx] = json.dumps(last_rec, ensure_ascii=False) + "\n"
        tmp = path.with_suffix(".jsonl.tmp")
        try:
            with open(tmp, "w", encoding="utf-8") as w:
                w.writelines(all_lines)
            os.replace(tmp, path)
        except Exception:
            logger.exception("timeline merge rewrite failed")
            try:
                if tmp.exists():
                    tmp.unlink()
            except Exception:
                pass
            return None
    return last_rec


import re as _re
_RE_URL_LINE = _re.compile(r"^\s*URL\s*=\s*(\S.*?)\s*$", _re.MULTILINE | _re.IGNORECASE)

# v5.3 (2026-04-26): 텍스트 메시지 안 첫 URL 추출 (OG 자동 fetch 용).
#   문장 부호로 끝나는 경우 호출측에서 rstrip 처리.
_RE_FIND_URL = _re.compile(r"https?://[^\s<>\"']+", _re.IGNORECASE)


def _extract_url_from_shortcut(file_meta: Dict[str, Any]) -> str:
    """Windows .url 쇼트컷 파일 내용에서 URL= 값 추출. 실패 시 빈 문자열."""
    try:
        # 절대 경로 우선, 없으면 transfer_base + rel 로 복원
        abs_path: Optional[Path] = None
        raw_path = file_meta.get("path") or file_meta.get("full_path") or ""
        if raw_path:
            abs_path = Path(str(raw_path))
        else:
            rel = file_meta.get("rel") or ""
            if rel:
                try:
                    from backend.api import get_transfer_base
                    abs_path = Path(get_transfer_base()) / rel
                except Exception:
                    abs_path = None
        if not abs_path or not abs_path.exists():
            return ""

        # .url 은 보통 UTF-8 또는 ANSI. 파일이 작으니 둘 다 시도.
        text = ""
        try:
            text = abs_path.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            try:
                text = abs_path.read_bytes().decode("utf-16", errors="ignore")
            except Exception:
                return ""
        m = _RE_URL_LINE.search(text)
        return m.group(1).strip() if m else ""
    except Exception:
        logger.debug("extract_url_from_shortcut failed", exc_info=True)
        return ""


async def append_channel_batch(videos: List[Dict[str, Any]]) -> Dict[str, Any]:
    """v4.11.0 (2026-04-23): 채널 모니터가 감지한 새 영상 묶음을 timeline 에 저장.

    한 cycle (30분) 동안 여러 채널에서 감지된 영상들을 **1개 메시지로** 묶어 저장.
    모바일 origin 필터 — 모바일 웹뷰엔 origin="system" 메시지를 숨겨 PC 전용으로 표시.
    프론트 _renderTimelineMessage 가 type="channel_new_batch" 분기에서
    썸네일 리스트 + 체크박스 + 3버튼 (영상/음악만/자막) 을 렌더한다.
    """
    content = {
        "videos": videos,
        "count":  len(videos),
    }
    msg = await _append_message(origin="system", msg_type="channel_new_batch", content=content)
    # WS broadcast — 호출측(channel_monitor) 이 broadcast 도 호출하므로 여기선 저장만.
    return msg


def _inject_file_urls(msg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """jsonl 에 local_path 만 있는 파일 entry 에 _서빙용 URL_ 을 동적 주입한다.

    2026-05-21 (Phase 3): _path 존재 체크 추가_.
      - local_path 가 _현재 디스크에 존재_ 하는 file 만 응답에 포함
      - 사용자가 폴더 옮기거나 지운 파일 → 그 entry 채팅에서 _자동 제외_
      - 모든 file 이 missing 인 메시지 → 메시지 _전체 None 반환_ (호출처가 skip)
      - text/url/channel_new_batch 같이 file 없는 메시지는 path 체크 없이 통과

    이미 url 이 set 인 legacy entry (PC→Mobile 메모리 캐시 시절) 는 path 체크 면제.
    """
    if not msg or not isinstance(msg, dict):
        return msg
    mtype = msg.get("type")
    if mtype not in ("image", "file"):
        return msg
    content = msg.get("content")
    if not isinstance(content, dict):
        return msg
    files = content.get("files")
    if not isinstance(files, list) or not files:
        return msg
    msg_id = msg.get("id") or ""
    if not msg_id:
        return msg
    # files 를 얕은 복사 — url 주입 + missing path 필터
    new_files = []
    for idx, f in enumerate(files):
        if not isinstance(f, dict):
            new_files.append(f)
            continue
        nf = dict(f)
        has_url_already = bool(nf.get("url"))
        lp = nf.get("local_path") or ""
        # path-based entry 면 _존재 확인_. 없으면 이 file 자체를 skip.
        if not has_url_already:
            if not lp or not os.path.isfile(lp):
                # 사용자가 파일 옮기거나 지움 — 채팅에서 자연스럽게 사라짐
                continue
            nf["url"] = f"/api/catchlink/file/{msg_id}/{idx}"
        # 이미지면 thumb_url 도 주입 (lazy 생성됨)
        # Phase 6-D9-j (2026-05-25): SVG/AVIF 등 PIL 미지원 포맷은 _is_image=False_.
        #   이전: image/svg+xml → is_image=True → thumb_url 부여 → PIL Image.open(svg) 실패 → 500.
        #   해결: 일찍 false 처리. 파일 카드 (📄 아이콘) 로 표시.
        _mime_low = (nf.get("mime") or "").lower()
        is_image = _mime_low.startswith("image/") and "svg" not in _mime_low
        name_low = (nf.get("name") or "").lower()
        if not is_image and name_low.endswith((".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp", ".avif")):
            is_image = True
        if is_image and not nf.get("thumb_url") and lp:
            nf["thumb_url"] = f"/api/catchlink/thumb/{msg_id}/{idx}"
        # local_path 보존 — PC 라이트박스 우클릭 (reveal/copy/save) 사용.
        new_files.append(nf)
    # 모든 file 이 missing → 메시지 자체를 timeline 에서 숨김
    if not new_files:
        return None
    out = dict(msg)
    out_content = dict(content)
    out_content["files"] = new_files
    # count / total_size / images 도 일치하게 재계산
    out_content["count"] = len(new_files)
    out_content["total_size"] = sum(int(f.get("size") or 0) for f in new_files if isinstance(f, dict))
    out_content["images"] = [
        f for f in new_files
        if isinstance(f, dict) and (f.get("mime") or "").startswith("image/")
    ]
    out["content"] = out_content
    return out


async def broadcast_new(msg: Dict[str, Any]) -> None:
    """PC·모바일 양쪽 WS 에 catchlink_new 이벤트 송신.
    2026-05-21: local_path 만 있는 entry 에 url/thumb_url 동적 주입 (V4.Box 패턴).
    Phase 3: missing-path entry 필터링. _inject_file_urls 가 None 반환하면 broadcast 안 함."""
    injected = _inject_file_urls(msg)
    if injected is None:
        # 직전 등록한 메시지인데 디스크 path 이미 사라짐 (드물지만 안전망)
        return
    payload = {"type": "catchlink_new", "message": injected}
    try:
        from backend.api import manager
        await manager.broadcast(payload)
    except Exception:
        logger.debug("manager broadcast failed", exc_info=True)
    try:
        from backend.api_mobile_chat import mobile_chat_mgr
        await mobile_chat_mgr.broadcast(payload)
    except Exception:
        logger.debug("mobile_chat_mgr broadcast failed", exc_info=True)

    # 채팅 도착(폰→PC) 시 hub 창 소환 — 숨김/최소화면 띄우고, 가려졌으면 작업표시줄 깜빡.
    #   incoming(origin=mobile) 만. PC 자기 전송(origin=pc)은 소환 안 함. (2026-06-01)
    if (msg.get("origin") or "") == "mobile":
        try:
            from backend.native_notify import summon_for_chat
            summon_for_chat("chat")
        except Exception:
            logger.debug("summon_for_chat failed", exc_info=True)


async def append_box_arrival(box_name: str, count: int) -> None:
    """칸5-D-4: 공유박스 게스트 업로드 도착 → 채팅 타임라인에 알림 메시지 + broadcast.
    origin='mobile' → 기존 채팅 도착 알림(창 소환·작업표시줄 깜빡 + 포커스 시 자동 리프레시)이
    _그대로_ 동작 → 별도 알림 구현 불필요 (사용자 결정 2026-06-04)."""
    try:
        n = int(count or 0)
        if n <= 0:
            return
        box = (box_name or "공유박스").strip() or "공유박스"
        text = f"📦 '{box}' 공유박스에 새 파일 {n}개가 도착했어요"
        msg = await _append_message(origin="mobile", msg_type="text", content=text)
        await broadcast_new(msg)
    except Exception:
        logger.debug("append_box_arrival failed", exc_info=True)


# ---------------------------------------------------------------------------
# Pydantic 모델
# ---------------------------------------------------------------------------
class PostMessageRequest(BaseModel):
    type: str  # "text" | "url"
    content: Any  # text: str / url: str
    origin: str = "pc"  # "pc" | "mobile"
    id: Optional[str] = None  # 프론트 사전 생성 id (dedupe 용, 선택)


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------
@router.get("/catchlink/timeline")
async def get_timeline(limit: int = 100, before: Optional[float] = None) -> Dict[str, Any]:
    """최근 메시지 페이지. before=<ts> 면 그 이전 메시지 (무한 스크롤).

    Phase 3 (2026-05-21):
      - file/image 메시지의 _local_path 가 디스크에 있는 file 만_ 응답 포함
      - 모든 file 이 missing 인 메시지 → 응답에서 _완전 제외_
      - 사용자가 폴더 옮긴 사진은 채팅에 _아예 안 나타남_ → X 박스 / broken thumb 없음
      - text/url 같은 path-무관 메시지는 그대로 통과
    """
    limit = max(1, min(int(limit or 100), 500))
    msgs = _read_tail(limit=limit, before_ts=before)
    filtered = []
    for m in msgs:
        injected = _inject_file_urls(m)
        if injected is not None:
            filtered.append(injected)
    return {"messages": filtered, "count": len(filtered)}


@router.post("/catchlink/post")
async def post_message(req: PostMessageRequest) -> Dict[str, Any]:
    """텍스트/URL 한 줄 추가. 이미지·파일은 업로드 엔드포인트 경유.

    v5.2 (2026-04-26): type="url" 인 경우 og-preview 자동 호출 → msg.og 에 저장.
      PC + 모바일 양쪽이 OG 카드 일관 렌더 + jsonl 영구 저장 → 재진입시 복원.
    """
    t = (req.type or "").strip().lower()
    if t not in ("text", "url"):
        raise HTTPException(status_code=400, detail=f"invalid type: {t!r}")
    content = req.content
    if not isinstance(content, str) or not content.strip():
        raise HTTPException(status_code=400, detail="empty content")
    origin = (req.origin or "pc").strip().lower()
    if origin not in ("pc", "mobile"):
        origin = "pc"

    # v5.3 (2026-04-26): URL/text 메시지 → og 자동 부착 (helper 통합)
    extra = None
    og_data = await fetch_og_for_text(content, t)
    if og_data:
        extra = {"og": og_data}

    msg = await _append_message(
        origin=origin, msg_type=t, content=content, client_id=req.id, extra=extra,
    )
    await broadcast_new(msg)
    return {"success": True, "message": msg}


@router.post("/catchlink/upload-report")
async def upload_report(request: Request) -> Dict[str, Any]:
    """Phase 6-U2 (2026-05-25): 업로드 완료 리포트 카드 등록.

    client (phone-send.js / mobile.js / share_files.js) 가 onComplete 에서 호출.
    body: { source, saved_count, total_size, elapsed_sec, max_speed_bps,
            avg_speed_bps, subfolder, upload_session_id, guest? }

    backend 는 _stats 정확히 안 앎_ — client 측정값을 그대로 받아 catchlink timeline
    에 'upload_complete' type 카드 append + PC/모바일 chat 양방향 broadcast.

    탐색기 자동 열기 등 PC 측 후속 동작은 _PC JS WS listener_ 가 broadcast 받고 처리.
    """
    try:
        body = await request.json()
    except Exception:
        return {"success": False, "error": "invalid json"}
    source = (body.get("source") or "").strip()
    if source not in ("mobile_send", "mobile_chat", "guest_upload"):
        return {"success": False, "error": f"invalid source: {source!r}"}
    try:
        msg = await append_upload_report(
            source=source,
            saved_count=int(body.get("saved_count") or 0),
            total_size=int(body.get("total_size") or 0),
            elapsed_sec=float(body.get("elapsed_sec") or 0),
            max_speed_bps=float(body.get("max_speed_bps") or 0),
            avg_speed_bps=float(body.get("avg_speed_bps") or 0),
            subfolder=(body.get("subfolder") or "").strip(),
            session_id=(body.get("session_id") or "").strip(),
            upload_session_id=(body.get("upload_session_id") or "").strip(),
            guest=body.get("guest") if isinstance(body.get("guest"), dict) else None,
        )
        return {"success": True, "message": msg}
    except Exception as e:
        logger.exception("upload-report failed")
        return {"success": False, "error": str(e)}


@router.delete("/catchlink/msg/{msg_id}")
async def delete_message(msg_id: str) -> Dict[str, Any]:
    ok = _delete_by_id(msg_id)
    if not ok:
        return {"success": False, "error": "not found"}
    # 삭제 이벤트도 양쪽에 broadcast 해서 UI 에서 제거
    try:
        from backend.api import manager
        await manager.broadcast({"type": "catchlink_delete", "id": msg_id})
    except Exception:
        pass
    try:
        from backend.api_mobile_chat import mobile_chat_mgr
        await mobile_chat_mgr.broadcast({"type": "catchlink_delete", "id": msg_id})
    except Exception:
        pass
    return {"success": True, "id": msg_id}


class PathRequest(BaseModel):
    # 2026-05-15: source_id+rel 도 받도록 확장.
    # 캐치박스 라이트박스 우클릭은 파일 절대경로를 모를 수 있어 (FE 캐시에 없음),
    # source_id+rel 만 들고 와도 백엔드에서 절대경로로 해석한다.
    path: Optional[str] = None
    source_id: Optional[str] = None
    rel: Optional[str] = None


def _resolve_path(req: "PathRequest", request: Request) -> str:
    """req.path 가 비어있고 source_id+rel 이 있으면 catchbox source 에서 해석.
    실패 시 빈 문자열 반환 — 호출자가 적절히 에러 처리."""
    path = (req.path or "").strip()
    if path:
        return path
    if not req.source_id:
        return ""
    try:
        from backend.api import _get_app_state
        state = _get_app_state(request)
        mgr = getattr(state, "_catchbox", None)
        if mgr is None or not hasattr(mgr, "sources"):
            return ""
        src = mgr.sources.get(req.source_id)
        if not src:
            return ""
        from pathlib import Path as _P
        rel_clean = (req.rel or "").lstrip("/\\").replace("\\", "/")
        src_root = _P(src.path).resolve()
        abs_p = (src_root / rel_clean).resolve() if rel_clean else src_root
        # path traversal 방지: resolved 절대경로가 source 루트 하위인지 확인
        try:
            abs_p.relative_to(src_root)
        except ValueError:
            return ""
        return str(abs_p)
    except Exception:
        logger.debug("[catchlink] _resolve_path failed", exc_info=True)
        return ""


@router.post("/catchlink/copy-file")
async def copy_file_to_clipboard(req: PathRequest, request: Request) -> Dict[str, Any]:
    """Stage 5-D (2026-04-19): 로컬 파일을 Windows 클립보드에 CF_HDROP 으로 기록.
    PowerShell Set-Clipboard -Path. 사용자가 탐색기/채팅에 Ctrl+V 로 붙여넣기 가능.
    api_v4_box.copy_to_clipboard 와 동등 로직 — catchbox 소속이 아닌 경로도 허용.
    """
    import subprocess, sys, os as _os
    path = _resolve_path(req, request)
    if not path:
        return {"success": False, "error": "경로 없음"}
    if not _os.path.isfile(path):
        return {"success": False, "error": "파일을 찾을 수 없습니다"}
    if not sys.platform.startswith("win"):
        return {"success": False, "error": "Windows 에서만 지원됩니다"}
    try:
        ps_path = path.replace("'", "''")
        result = subprocess.run(
            ["powershell", "-NoProfile", "-WindowStyle", "Hidden",
             "-Command", f"Set-Clipboard -Path '{ps_path}'"],
            capture_output=True, text=True, timeout=10,
            # 🔴 2026-06-12: windowed 빌드에서 콘솔(cmd) 창 번쩍임 방지. -WindowStyle Hidden 은
            #   PowerShell 창만 숨길 뿐 subprocess 가 만드는 콘솔은 못 막음 → CREATE_NO_WINDOW 필수.
            creationflags=0x08000000,
        )
        if result.returncode != 0:
            logger.warning("Set-Clipboard rc=%s stderr=%s", result.returncode, result.stderr[:200])
            return {"success": False, "error": "클립보드 등록 실패"}
        return {"success": True}
    except Exception as e:
        logger.exception("copy-file failed")
        return {"success": False, "error": str(e)}


@router.post("/catchlink/reveal")
async def reveal_file(req: PathRequest, request: Request) -> Dict[str, Any]:
    """Stage 5-D: 탐색기에서 파일 위치 열기 (explorer /select,<path>)."""
    import subprocess, sys, os as _os
    path = _resolve_path(req, request)
    if not path or not _os.path.exists(path):
        return {"success": False, "error": "파일을 찾을 수 없습니다"}
    try:
        if sys.platform.startswith("win"):
            subprocess.Popen(
                ["explorer", "/select,", _os.path.normpath(path)],
                creationflags=0x08000000,
            )
        elif sys.platform == "darwin":
            subprocess.Popen(["open", "-R", path])
        else:
            subprocess.Popen(["xdg-open", _os.path.dirname(path)])
        return {"success": True}
    except Exception as e:
        return {"success": False, "error": str(e)}


@router.post("/catchlink/save-as")
async def save_as_dialog(req: PathRequest, request: Request) -> Dict[str, Any]:
    """Stage 5-D: Windows 네이티브 "다른 이름으로 저장" 대화상자 띄우고,
    사용자가 선택한 경로로 원본 파일을 복사한다.
    구현: PowerShell System.Windows.Forms.SaveFileDialog (외부 의존성 없음).
    """
    import subprocess, sys, os as _os, shutil
    path = _resolve_path(req, request)
    if not path or not _os.path.isfile(path):
        return {"success": False, "error": "원본 파일을 찾을 수 없습니다"}
    if not sys.platform.startswith("win"):
        return {"success": False, "error": "Windows 에서만 지원됩니다 (v4.0)"}

    name = _os.path.basename(path)
    ext = _os.path.splitext(name)[1].lstrip(".").lower()
    filter_str = "*.*|*.*" if not ext else f"{ext.upper()} Files (*.{ext})|*.{ext}|All Files (*.*)|*.*"
    # PowerShell 이 출력할 때 UTF-8 로 강제
    ps_script = (
        "[Console]::OutputEncoding=[System.Text.Encoding]::UTF8;"
        "Add-Type -AssemblyName System.Windows.Forms;"
        "$dlg = New-Object System.Windows.Forms.SaveFileDialog;"
        f"$dlg.FileName = '{name.replace(chr(39), chr(39)*2)}';"
        f"$dlg.Filter = '{filter_str}';"
        "$dlg.Title = '다른 이름으로 저장';"
        "if ($dlg.ShowDialog() -eq 'OK') { $dlg.FileName } else { '' }"
    )
    try:
        result = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps_script],
            capture_output=True, text=True, encoding="utf-8", timeout=120,
            creationflags=0x08000000,  # 🔴 2026-06-12: cmd 창 번쩍임 방지 (CREATE_NO_WINDOW)
        )
        target = (result.stdout or "").strip()
        if not target:
            return {"success": False, "cancelled": True}
        # 선택된 경로로 원본 복사 (덮어쓰기 허용 — 대화상자가 확인했음)
        try:
            shutil.copy2(path, target)
        except Exception as e:
            return {"success": False, "error": f"복사 실패: {e}"}
        return {"success": True, "saved_to": target}
    except Exception as e:
        logger.exception("save-as failed")
        return {"success": False, "error": str(e)}


@router.post("/catchlink/resolve-catchbox")
async def resolve_catchbox(req: PathRequest, request: Request) -> Dict[str, Any]:
    """Stage 5-D/F: 로컬 파일 절대경로가 어떤 CatchBox 소스의 어떤 rel 에 해당하는지
    역산. 있으면 {source_id, rel, parent_rel} 반환, 없으면 null.
    라이트박스 "캐치박스 열기" 메뉴가 정확한 위치로 이동하려고 사용.

    Stage 5-F (2026-04-19):
      - 상세 로깅 추가 (어떤 source 와 비교했는지, 어떤 exception 이 났는지)
      - "모바일 수신함" 자동 등록 폴백 — 파일이 mobile_inbox 경로에 속하는데
        소스로 등록되지 않은 경우 즉석 등록.
    """
    import os as _os
    from pathlib import Path as _P
    try:
        from backend.api import _get_catchbox, _get_app_state
        state = _get_app_state(request)
        mgr = _get_catchbox(state)
        if mgr is None:
            logger.warning("resolve-catchbox: catchbox mgr unavailable")
            return {"success": False, "error": "catchbox unavailable"}
        raw = (req.path or "").strip()
        path_abs = _os.path.normpath(_os.path.abspath(raw))
        if not path_abs or not _os.path.exists(path_abs):
            logger.info("resolve-catchbox: path not found raw=%r abs=%r", raw, path_abs)
            return {"success": False, "error": "파일을 찾을 수 없습니다"}
        try:
            fp = _P(path_abs).resolve()
        except Exception:
            fp = _P(path_abs)
        fp_str_lower = str(fp).replace("\\", "/").lower()

        # Stage 5-F (2026-04-19): SourceStore 는 .values() 가 없고 .list() 가 있다.
        #   이전 구현이 .values() 호출 → AttributeError → 항상 실패 (이게 근본 원인).
        # 기존 소스 스캔
        compared: list[str] = []
        for src in mgr.sources.list():
            try:
                src_root = _P(src.path).resolve()
            except Exception:
                src_root = _P(src.path)
            compared.append(str(src_root))
            try:
                rel_path = fp.relative_to(src_root)
                rel_str = str(rel_path).replace("\\", "/")
                parent_rel = str(rel_path.parent).replace("\\", "/")
                if parent_rel in (".", ""):
                    parent_rel = ""
                logger.info("resolve-catchbox OK: src=%s rel=%s", src.id, rel_str)
                return {
                    "success": True,
                    "source_id": src.id,
                    "source_name": getattr(src, "display_name", None) or getattr(src, "label", None) or src.id,
                    "rel": rel_str,
                    "parent_rel": parent_rel,
                }
            except ValueError:
                continue

        # Stage 5-F: 모바일 수신함 자동 등록 폴백
        try:
            from backend.mobile_transfer import get_transfer_base
            inbox_base = get_transfer_base() / "모바일 수신함"
            inbox_base_lower = str(inbox_base.resolve()).replace("\\", "/").lower()
            if fp_str_lower.startswith(inbox_base_lower + "/") or fp_str_lower == inbox_base_lower:
                if inbox_base.is_dir():
                    new_src, created = mgr.sources.add(str(inbox_base), label="모바일 수신함")
                    logger.info("resolve-catchbox: auto-registered 모바일 수신함 src=%s created=%s",
                                new_src.id, created)
                    try:
                        rel_path = fp.relative_to(_P(new_src.path).resolve())
                        rel_str = str(rel_path).replace("\\", "/")
                        parent_rel = str(rel_path.parent).replace("\\", "/")
                        if parent_rel in (".", ""):
                            parent_rel = ""
                        return {
                            "success": True,
                            "source_id": new_src.id,
                            "source_name": "모바일 수신함",
                            "rel": rel_str,
                            "parent_rel": parent_rel,
                            "auto_registered": True,
                        }
                    except ValueError:
                        pass
        except Exception:
            logger.debug("mobile_inbox auto-register fallback failed", exc_info=True)

        logger.info("resolve-catchbox MISS: path=%s compared=%s", fp_str_lower, compared)
        return {
            "success": False,
            "error": "no matching catchbox source",
            "debug_path": str(fp),
            "debug_sources": compared,
        }
    except Exception as e:
        logger.exception("resolve-catchbox failed")
        return {"success": False, "error": str(e)}


@router.get("/catchlink/local-stream")
async def local_stream(p: str, request: Request):
    """Stage 5-E (2026-04-19): PC-orig 로컬 파일을 브라우저/폰이 HTTP 로 읽을 수 있게 스트리밍.
    PC 로컬 영상을 타임라인·모바일 카드에 inline <video> 로 표시하려면
    브라우저가 접근 가능한 URL 이 필요 (file:// 는 WebView2 가 거부).

    보안: 화이트리스트 — 경로가 아래 중 하나 아래에 있어야 함:
      - state.data_dir (data/)
      - get_transfer_base() (~/Downloads/CatchBox)
    + 경로 정규화 후 실제 존재 파일만 허용. 쿼리 파라미터로 path 전달 (URL-encoded).
    """
    import os as _os
    from urllib.parse import unquote
    from fastapi import HTTPException
    from fastapi.responses import FileResponse
    from backend.api import _get_app_state
    from backend.mobile_transfer import get_transfer_base

    path_raw = unquote(p or "")
    if not path_raw:
        raise HTTPException(status_code=400, detail="empty path")
    abs_p = _os.path.normpath(_os.path.abspath(path_raw))
    if not _os.path.isfile(abs_p):
        # v5.4 (2026-04-27): 누락된 _썸네일 .jpg/.png/.webp_ 는 404 대신 빈 PNG 응답.
        #   사유: catchlink 타임라인 jsonl 의 옛 다운로드 카드들이 사용자가 지운
        #   .jpg 썸네일을 video poster 로 요청 → 콘솔 404 노이즈. 영상 자체는
        #   poster 없으면 첫 프레임을 자동 표시하므로 빈 응답으로 조용히 처리.
        ext = _os.path.splitext(abs_p)[1].lower()
        if ext in (".jpg", ".jpeg", ".png", ".webp"):
            from fastapi.responses import Response as _Resp
            # 1x1 transparent PNG (67 bytes)
            _BLANK_PNG = bytes.fromhex(
                "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c489"
                "0000000d49444154789c6300010000000500010d0a2db40000000049454e44ae426082"
            )
            return _Resp(content=_BLANK_PNG, media_type="image/png",
                         headers={"Cache-Control": "public, max-age=3600"})
        raise HTTPException(status_code=404, detail="not a file")

    # 화이트리스트 — 경로 이탈 차단
    try:
        state = _get_app_state(request)
        allowed_roots = []
        try:
            allowed_roots.append(_os.path.normpath(_os.path.abspath(str(state.data_dir))))
        except Exception:
            pass
        try:
            allowed_roots.append(_os.path.normpath(_os.path.abspath(str(get_transfer_base()))))
        except Exception:
            pass
        # 기본 다운로드 위치
        # v4.10 (2026-04-22): 폴더 구조 재편으로 default_single_dir / default_bulk_base
        #   추가. 기존 default_video_dir / default_audio_dir / default_transcript_dir 은
        #   하위 호환 shim 으로 남아있고 모두 default_single_dir 을 반환 → 중복 허용이지만
        #   화이트리스트에 문제 없음. bulk_base 는 채널/재생목록 하위 파일 접근에 필수.
        for meth in (
            "default_single_dir",
            "default_bulk_base",
            "default_video_dir",        # 하위 호환 shim
            "default_audio_dir",        # 하위 호환 shim
            "default_transcript_dir",   # 하위 호환 shim
        ):
            try:
                root = _os.path.normpath(_os.path.abspath(str(getattr(state, meth)())))
                allowed_roots.append(root)
            except Exception:
                pass
    except Exception:
        allowed_roots = []

    if not any(abs_p.lower().startswith(r.lower() + _os.sep) or abs_p.lower() == r.lower()
               for r in allowed_roots if r):
        raise HTTPException(status_code=403, detail="path outside allowed roots")

    return FileResponse(abs_p)


class DeleteBatchRequest(BaseModel):
    ids: List[str]


@router.post("/catchlink/delete-batch")
async def delete_messages_batch(req: DeleteBatchRequest) -> Dict[str, Any]:
    """Phase 6-U85 (2026-05-27): 선택 모드 다중 삭제 — id 배열 받아 단일 rewrite 로 정리.

    body: { "ids": ["m_xxx", "m_yyy", ...] }
    response: { "success": true, "removed": ["m_xxx", "m_yyy"] }

    절대 규칙: 첨부파일 원본은 _절대 건드리지 않음_. timeline 항목만 정리.
    """
    ids = [str(x).strip() for x in (req.ids or []) if x and str(x).strip()]
    if not ids:
        return {"success": False, "error": "no ids", "removed": []}

    async with _write_lock:
        removed = _delete_by_ids(ids)

    if not removed:
        return {"success": False, "error": "not found", "removed": []}

    # 양쪽 UI 에 'catchlink_delete' broadcast — 기존 단건 이벤트 재사용해서 호환 유지
    try:
        from backend.api import manager
        for rid in removed:
            await manager.broadcast({"type": "catchlink_delete", "id": rid})
    except Exception:
        pass
    try:
        from backend.api_mobile_chat import mobile_chat_mgr
        for rid in removed:
            await mobile_chat_mgr.broadcast({"type": "catchlink_delete", "id": rid})
    except Exception:
        pass
    return {"success": True, "removed": removed}


def _html_escape(s: str) -> str:
    """간단 HTML 이스케이프 — 외부 라이브러리 없이."""
    if s is None:
        return ""
    return (
        str(s)
        .replace("&", "&amp;")
        .replace("<", "&lt;")
        .replace(">", "&gt;")
        .replace('"', "&quot;")
        .replace("'", "&#39;")
    )


def _fmt_size(n: int) -> str:
    try:
        n = float(n or 0)
    except Exception:
        return ""
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if abs(n) < 1024.0:
            return f"{n:,.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024.0
    return f"{n:,.1f} PB"


def _build_export_html(saved_path: Optional[str] = None) -> str:
    """Phase 6-U85 v2 (2026-05-27): 사람이 읽을 수 있는 HTML 형식 내보내기.

    텔레그램 채팅 export 와 유사 — 자기완결형 HTML (인라인 CSS).
    이미지/파일 첨부는 _파일명·크기·종류만_ 표기 (원본 데이터 폴더는 그대로 두는
    원칙이라 인라인 base64 / 외부 폴더 복사 안 함). 사용자는 PC 의
    `data/catchlink_files/` 에 가서 직접 백업하면 됨.

    Phase 6-U85 v3 (2026-05-27): saved_path 인자 추가 — 헤더에 _이 파일이 저장된 절대경로_
    표시. 사용자가 나중에 다시 봤을 때 "어디서 내보낸 파일인지" 추적 가능.
    """
    path = _timeline_path()
    recs: List[Dict[str, Any]] = []
    if path.exists():
        try:
            with open(path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        recs.append(json.loads(line))
                    except Exception:
                        continue
        except Exception:
            logger.exception("export-html: read failed")

    # ts 오름차순 (jsonl 자체가 append-only 라 이미 그렇지만 안전 정렬)
    recs.sort(key=lambda r: r.get("ts", 0))

    exported_at = time.strftime("%Y년 %m월 %d일 (%a) %H:%M", time.localtime())
    total = len(recs)

    parts: List[str] = []
    last_day = ""

    def _fmt_day(ts: float) -> str:
        t = time.localtime(ts)
        weekday = ["월", "화", "수", "목", "금", "토", "일"][t.tm_wday]
        return f"{t.tm_year}년 {t.tm_mon}월 {t.tm_mday}일 ({weekday})"

    def _fmt_hm(ts: float) -> str:
        t = time.localtime(ts)
        hh, mm = t.tm_hour, t.tm_min
        ap = "오전" if hh < 12 else "오후"
        h12 = hh if hh <= 12 else hh - 12
        if h12 == 0:
            h12 = 12
        return f"{ap} {h12}:{mm:02d}"

    for rec in recs:
        ts = float(rec.get("ts") or 0)
        day = _fmt_day(ts) if ts else ""
        if day and day != last_day:
            parts.append(f'<div class="day-sep">{_html_escape(day)}</div>')
            last_day = day

        mtype = rec.get("type") or "text"
        origin = rec.get("origin") or "pc"
        origin_label = "💻 PC" if origin == "pc" else "📱 모바일" if origin == "mobile" else _html_escape(origin)
        content = rec.get("content")
        body_html = ""

        if mtype in ("text", "url"):
            txt = content if isinstance(content, str) else ""
            if mtype == "url":
                safe = _html_escape(txt)
                body_html = f'<a class="msg-url" href="{safe}" target="_blank" rel="noopener">{safe}</a>'
            else:
                # 줄바꿈 보존 + 자동 링크는 안 함 (보안)
                body_html = f'<div class="msg-text">{_html_escape(txt).replace(chr(10), "<br>")}</div>'
        elif mtype in ("image", "file"):
            c = content if isinstance(content, dict) else {}
            files = c.get("files") or []
            caption = c.get("caption") or c.get("text") or ""
            items_html: List[str] = []
            for f in files:
                if not isinstance(f, dict):
                    continue
                name = f.get("name") or f.get("client_name") or "(이름 없음)"
                size = f.get("size") or 0
                mime = (f.get("mime") or "").lower()
                kind = "이미지" if mime.startswith("image/") else "동영상" if mime.startswith("video/") else "파일"
                icon = "🖼" if mime.startswith("image/") else "🎬" if mime.startswith("video/") else "📄"
                items_html.append(
                    f'<div class="att-row">'
                    f'<span class="att-icon">{icon}</span>'
                    f'<span class="att-name">{_html_escape(name)}</span>'
                    f'<span class="att-meta">{_html_escape(kind)} · {_html_escape(_fmt_size(size))}</span>'
                    f'</div>'
                )
            if caption:
                items_html.insert(0, f'<div class="msg-caption">{_html_escape(caption)}</div>')
            body_html = "".join(items_html) or '<div class="msg-text">(첨부 정보 없음)</div>'
        elif mtype == "upload_complete":
            c = content if isinstance(content, dict) else {}
            saved = c.get("saved_count") or 0
            total_size = c.get("total_size") or 0
            body_html = (
                f'<div class="msg-text msg-system">'
                f'📥 업로드 완료 — {saved}개 파일 · {_html_escape(_fmt_size(total_size))}'
                f'</div>'
            )
        else:
            body_html = f'<div class="msg-text msg-system">[{_html_escape(mtype)}] 시스템 메시지</div>'

        time_label = _fmt_hm(ts) if ts else ""
        parts.append(
            f'<div class="msg">'
            f'<div class="msg-meta"><span class="msg-origin">{origin_label}</span>'
            f'<span class="msg-time">{_html_escape(time_label)}</span></div>'
            f'<div class="msg-body">{body_html}</div>'
            f'</div>'
        )

    body_inner = "\n".join(parts) or '<div class="empty">대화 기록이 없습니다.</div>'

    # 캐치박스 디자인 토큰 — 라이트 모드 기준 (HTML export 는 라이트 권장).
    style = """
:root { color-scheme: light; }
* { box-sizing: border-box; }
body {
  margin: 0;
  padding: 32px 16px 64px;
  background: #F8FAFC;
  color: #0F172A;
  font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', 'Apple SD Gothic Neo', 'Malgun Gothic', sans-serif;
  font-size: 14px;
  line-height: 1.5;
}
.wrap { max-width: 720px; margin: 0 auto; }
.head {
  display: flex; align-items: center; gap: 14px;
  padding: 16px 20px; margin-bottom: 24px;
  background: linear-gradient(135deg, #2563EB 0%, #38BDF8 100%);
  color: #fff;
  border-radius: 16px;
  box-shadow: 0 4px 16px rgba(56,189,248,0.32);
}
.head-logo {
  width: 40px; height: 40px;
  background: rgba(255,255,255,0.18);
  border-radius: 10px;
  display: inline-flex; align-items: center; justify-content: center;
  font-size: 22px;
}
.head-title { font-size: 17px; font-weight: 700; letter-spacing: -0.3px; }
.head-sub { font-size: 12px; opacity: 0.85; margin-top: 2px; }
.day-sep {
  text-align: center;
  color: #64748B;
  font-size: 12px;
  font-weight: 600;
  margin: 24px 0 12px;
  letter-spacing: -0.1px;
}
.msg {
  background: #ffffff;
  border: 1px solid #E2E8F0;
  border-radius: 12px;
  padding: 12px 14px;
  margin: 6px 0;
  box-shadow: 0 1px 2px rgba(15,23,42,0.04);
}
.msg-meta {
  display: flex; align-items: center; gap: 8px;
  font-size: 11.5px;
  color: #64748B;
  margin-bottom: 6px;
}
.msg-origin { font-weight: 600; }
.msg-time { font-variant-numeric: tabular-nums; }
.msg-text { color: #0F172A; word-break: break-word; white-space: pre-wrap; }
.msg-text.msg-system { color: #64748B; font-style: italic; }
.msg-url { color: #2563EB; text-decoration: none; word-break: break-all; }
.msg-url:hover { text-decoration: underline; }
.msg-caption { color: #0F172A; margin-bottom: 6px; }
.att-row {
  display: flex; align-items: center; gap: 10px;
  padding: 8px 10px;
  background: #F1F5F9;
  border-radius: 8px;
  margin-top: 4px;
}
.att-icon { font-size: 18px; flex-shrink: 0; }
.att-name { flex: 1; font-weight: 500; color: #0F172A; word-break: break-all; }
.att-meta { color: #64748B; font-size: 12px; flex-shrink: 0; }
.footer {
  text-align: center;
  margin-top: 36px;
  color: #94A3B8;
  font-size: 11.5px;
}
.empty { text-align: center; color: #94A3B8; padding: 64px 16px; }
"""

    saved_path_html = ""
    if saved_path:
        saved_path_html = (
            f'<div class="saved-path" title="이 파일이 저장된 위치">'
            f'<span class="saved-path-icon">📁</span>'
            f'<code class="saved-path-text">{_html_escape(saved_path)}</code>'
            f'</div>'
        )

    extra_style = """
.saved-path {
  display: flex; align-items: center; gap: 8px;
  margin: -8px 0 24px;
  padding: 10px 12px;
  background: #ffffff;
  border: 1px solid #E2E8F0;
  border-radius: 10px;
  font-size: 12px;
  color: #475569;
  overflow: hidden;
}
.saved-path-icon { flex-shrink: 0; font-size: 14px; }
.saved-path-text {
  font-family: 'SF Mono', Menlo, Consolas, 'Liberation Mono', monospace;
  font-size: 12px;
  color: #0F172A;
  background: transparent;
  word-break: break-all;
  user-select: all;
}
"""

    return f"""<!DOCTYPE html>
<html lang="ko">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <title>캐치박스 대화내용</title>
  <style>{style}{extra_style}</style>
</head>
<body>
<div class="wrap">
  <div class="head">
    <div class="head-logo">💬</div>
    <div>
      <div class="head-title">캐치박스 대화내용</div>
      <div class="head-sub">{_html_escape(exported_at)} 내보냄 · 총 {total}건</div>
    </div>
  </div>
  {saved_path_html}
  {body_inner}
  <div class="footer">
    첨부 파일은 캐치박스 PC 의 <code>data/catchlink_files/</code> 폴더에 그대로 보관되어 있습니다.
  </div>
</div>
</body>
</html>
"""


@router.post("/catchlink/export-html")
async def export_timeline_html(request: Request) -> Dict[str, Any]:
    """Phase 6-U85 v2 (2026-05-27): 대화내용을 _사람이 읽을 수 있는 HTML_ 로 내보내기.

    동작:
      1) pywebview SAVE_DIALOG 띄움 → 사용자가 저장 위치 선택
      2) 백엔드가 HTML 생성 후 해당 경로에 직접 기록
      3) {ok, path, removed_no} 응답

    pywebview 없는 환경 (CLI 등) 에서는 webview_window=None → 에러 반환.
    """
    from backend.api import _get_app_state
    state = _get_app_state(request)
    window = getattr(state, "webview_window", None)
    if not window:
        return {"ok": False, "error": "PC 창에서만 사용할 수 있습니다."}

    try:
        import webview as _wv
        try:
            save_dialog_const = _wv.FileDialog.SAVE
        except AttributeError:
            save_dialog_const = _wv.SAVE_DIALOG
    except Exception as e:
        logger.warning(f"[catchlink/export-html] pywebview import failed: {e}")
        return {"ok": False, "error": "pywebview 를 사용할 수 없습니다."}

    ts = time.strftime("%Y%m%d_%H%M%S", time.localtime())
    default_name = f"catchbox_chat_{ts}.html"

    loop = asyncio.get_event_loop()
    try:
        result = await loop.run_in_executor(
            None,
            lambda: window.create_file_dialog(
                save_dialog_const,
                save_filename=default_name,
                file_types=("HTML 파일 (*.html)", "모든 파일 (*.*)"),
            ),
        )
    except Exception as e:
        logger.exception("[catchlink/export-html] save dialog error")
        return {"ok": False, "error": f"저장 대화상자 오류: {e}"}

    if not result:
        return {"ok": False, "cancelled": True}

    picked = result[0] if isinstance(result, (list, tuple)) else str(result)
    target_path = Path(picked)
    # 확장자 .html 강제 (사용자가 누락한 경우)
    if target_path.suffix.lower() not in (".html", ".htm"):
        target_path = target_path.with_suffix(".html")

    try:
        html = _build_export_html(saved_path=str(target_path))
        target_path.write_text(html, encoding="utf-8")
    except Exception as e:
        logger.exception("[catchlink/export-html] write failed")
        return {"ok": False, "error": f"파일 저장 실패: {e}"}

    return {"ok": True, "path": str(target_path)}


@router.get("/catchlink/export")
async def export_timeline() -> StreamingResponse:
    """Phase 6-U85 (2026-05-27): 대화내용 내보내기 — JSONL 원본 그대로 스트리밍.

    _고급 사용자용_. 일반 사용자는 /catchlink/export-html (사람이 읽는 HTML) 사용.
    JSONL 은 raw 백업 — 추후 복원/마이그레이션 등 데이터 분석 용도.
    """
    path = _timeline_path()
    ts = time.strftime("%Y%m%d_%H%M%S", time.localtime())
    fname = f"catchbox_chat_{ts}.jsonl"

    def _iter():
        if not path.exists():
            return
        try:
            with open(path, "rb") as f:
                while True:
                    chunk = f.read(64 * 1024)
                    if not chunk:
                        break
                    yield chunk
        except Exception:
            logger.exception("timeline export failed")
            return

    return StreamingResponse(
        _iter(),
        media_type="application/x-ndjson",
        headers={
            "Content-Disposition": f'attachment; filename="{fname}"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/catchlink/clear")
async def clear_timeline() -> Dict[str, Any]:
    """Stage 5-C (2026-04-19): 타임라인 전체 삭제 — 실 파일은 절대 건드리지 않고
    catchlink_timeline.jsonl 만 비운다. 사용자가 채팅 지저분해질 때 사용.
    """
    path = _timeline_path()
    removed = 0
    async with _write_lock:
        try:
            if path.exists():
                with open(path, "r", encoding="utf-8") as f:
                    removed = sum(1 for line in f if line.strip())
                # 빈 파일로 truncate
                with open(path, "w", encoding="utf-8") as f:
                    pass
        except Exception:
            logger.exception("timeline clear failed")
            return {"success": False, "error": "file io failed"}

    # 양쪽 UI 에 'clear' broadcast
    payload = {"type": "catchlink_clear"}
    try:
        from backend.api import manager
        await manager.broadcast(payload)
    except Exception:
        pass
    try:
        from backend.api_mobile_chat import mobile_chat_mgr
        await mobile_chat_mgr.broadcast(payload)
    except Exception:
        pass
    return {"success": True, "removed": removed}
