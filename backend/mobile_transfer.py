"""
CatchBox v1.7.2 - Mobile Transfer Manager
QR-code-based local Wi-Fi file transfer for smartphones.
v1.6.1: Sort, card/list/folder views, thumbnails, folder navigation, ZIP download.
v1.7:   Backend QR generation (two-endpoint), default folder view.
v1.7.1: create_zip_bytes(in-memory) → create_zip_file(tempfile) — OOM 방지.
v1.7.2: ZIP_STORED(무압축) 전환, 체크박스 다중 선택 UI, 선택 파일 ZIP 엔드포인트.
Security: all file access is sandboxed inside the transfer base directory.
"""

import io
import json
import socket
import zipfile
import logging
import urllib.parse
from pathlib import Path

logger = logging.getLogger("catchbox.mobile")

TRANSFER_SUBDIR_NAME = "CatchBox"

IMAGE_EXTS   = {"jpg", "jpeg", "png", "gif", "webp"}
VIDEO_EXTS   = {"mp4", "mkv", "webm", "avi", "mov"}
AUDIO_EXTS   = {"mp3", "m4a", "flac", "wav", "ogg", "aac"}
DOC_EXTS     = {"txt", "srt", "pdf", "doc", "docx"}
ARCHIVE_EXTS = {"zip", "rar", "7z", "tar", "gz"}


def get_file_type(ext: str) -> str:
    if ext in IMAGE_EXTS:   return "image"
    if ext in VIDEO_EXTS:   return "video"
    if ext in AUDIO_EXTS:   return "audio"
    if ext in DOC_EXTS:     return "document"
    if ext in ARCHIVE_EXTS: return "archive"
    return "other"


def get_local_ip() -> str:
    """Return this machine's LAN IPv4 address (not loopback).

    Stage M01-S (2026-04-20): timeout 1s → 2s. 간혹 Wi-Fi 라우터가 응답이
    늦어서 127.0.0.1 로 폴백되는 경우가 있었다 (QR 링크가 localhost 가
    되어 폰에서 접속 불가).
    """
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(2)
            s.connect(("8.8.8.8", 80))
            ip = s.getsockname()[0]
            if ip and ip != "127.0.0.1":
                return ip
    except Exception:
        pass
    # Fallback — DNS 외부 접근 실패 시 네트워크 인터페이스 열거
    try:
        import socket as _sk
        hostname = _sk.gethostname()
        for info in _sk.getaddrinfo(hostname, None, _sk.AF_INET):
            ip = info[4][0]
            if ip and not ip.startswith("127.") and not ip.startswith("169.254."):
                return ip
    except Exception:
        pass
    return "127.0.0.1"


# Stage M01-S (2026-04-20): LAN IP 동적 갱신.
#   부팅 시 1회만 get_local_ip 를 호출했기 때문에 Wi-Fi 변경·VPN 연결 등
#   이후 네트워크 변경이 반영 안 됐음. QR 생성 직전 갱신으로 해결.
_lan_ip_cache_ts = 0.0
_LAN_IP_TTL_SEC = 30.0

def refresh_lan_ip(app_state, force: bool = False) -> str:
    """app_state.lan_ip 을 필요 시 재탐지해서 최신값으로 반환.

    - 캐시 TTL 30초 (또는 force=True)
    - 현재값이 127.0.0.1 이면 무조건 재시도
    """
    import time as _time
    global _lan_ip_cache_ts
    now = _time.time()
    cur = getattr(app_state, "lan_ip", "") or ""
    need_refresh = (
        force
        or not cur
        or cur == "127.0.0.1"
        or (now - _lan_ip_cache_ts) > _LAN_IP_TTL_SEC
    )
    if need_refresh:
        new_ip = get_local_ip()
        if new_ip and new_ip != cur:
            try:
                app_state.lan_ip = new_ip
            except Exception:
                pass
        _lan_ip_cache_ts = now
        cur = new_ip
    return cur or "127.0.0.1"


# Phase 6-U24 (2026-05-26): config 의존성 주입 (전역 _CONFIG 보관소).
#   main.py 부팅 단계에서 bind_config(state.config) 호출 → get_transfer_base 가
#   사용자 지정 경로 (save_path_default / save_path_chat) 를 _존재 검증 후_ 반환.
#   _임포트 사이클 회피_ 위해 backend.api 의 _get_app_state 안 쓰고 직접 holder.
_CONFIG = None  # type: ignore[assignment]


def bind_config(config_mgr) -> None:
    """main.py 부팅 시 state.config 를 주입 (싱글톤)."""
    global _CONFIG
    _CONFIG = config_mgr


def _default_base() -> Path:
    """Hardcoded fallback (외장하드 분리·경로 무효 시 항상 동작 보장)."""
    base = Path.home() / "Downloads" / TRANSFER_SUBDIR_NAME
    base.mkdir(parents=True, exist_ok=True)
    return base


# Phase 6-U28 (2026-05-26): 첫 실행 시 자동 생성되는 _기본 하위 폴더_ 이름.
#   사용자 명시 — 채팅 = "나와의 채팅" (옛 "chat"), 받기 = "받은파일함" (옛 "모바일 수신함").
DEFAULT_CHAT_FOLDER_NAME    = "나와의 채팅"
DEFAULT_INBOX_FOLDER_NAME   = "받은파일함"


def _default_chat_base() -> Path:
    """채팅 기본 저장 경로: ~/Downloads/CatchBox/나와의 채팅 (자동 mkdir)."""
    p = _default_base() / DEFAULT_CHAT_FOLDER_NAME
    p.mkdir(parents=True, exist_ok=True)
    return p


def ensure_default_folders() -> None:
    """첫 실행 + 매 부팅 시 호출 — 사용자가 모바일 모달에서 보게 될 기본 3폴더 mkdir.

    Phase 6-U28 (2026-05-26): 사용자 명시 — 캐치박스 첫 실행 시 자동 생성.
      1. ~/Downloads/CatchBox        (base, _default_base 가 보장)
      2. ~/Downloads/CatchBox/받은파일함
      3. ~/Downloads/CatchBox/나와의 채팅
    사용자가 _수동_ 으로 지운 폴더는 다음 부팅에 _재생성_ — _안전망_ 패턴.
    """
    try:
        base = _default_base()  # 1번 보장
        (base / DEFAULT_INBOX_FOLDER_NAME).mkdir(parents=True, exist_ok=True)
        (base / DEFAULT_CHAT_FOLDER_NAME).mkdir(parents=True, exist_ok=True)
    except OSError as e:
        logger.warning(f"[mobile_transfer] ensure_default_folders failed: {e}")


def get_transfer_base(kind: str = "default") -> Path:
    """Return the root CatchBox transfer directory.

    Phase 6-U24 (2026-05-26):
      - kind="default" → save_path_default (보내기 메뉴)
      - kind="chat"    → save_path_chat (모바일 채팅 첨부),
                         빈 값이면 save_path_default 와 동일 (사용자가 분리 안 한 경우)
      - config 경로 _존재 + isdir_ 검증 통과 시 반환.
        외장하드 분리 / 경로 삭제 등으로 무효화 → ~/Downloads/CatchBox fallback.
    """
    if _CONFIG is not None:
        try:
            if kind == "chat":
                # 채팅: 단일 키. Phase 6-U28: 빈 값 시 _default_chat_base (`나와의 채팅`).
                base_str = (_CONFIG.get("save_path_chat", "") or "").strip()
                if base_str:
                    p = Path(base_str)
                    try:
                        if p.exists() and p.is_dir():
                            return p
                    except OSError:
                        pass
                    logger.warning(f"[mobile_transfer] save_path_chat={base_str!r} 경로 무효 → fallback")
                return _default_chat_base()
            else:
                # Phase 6-U27 (2026-05-26): default = base + album 조합.
                #   PC 가 base 변경 (save_path_default), 모바일이 album 변경
                #   (save_path_default_album, base 직접 자식만 허용).
                # Phase 6-U29 (2026-05-26): base 빈값 시 _default_base() 를 _가상 base_ 로 사용.
                #   이전: base=None → album 검증 skip 버그 (사용자 보고: 모바일 변경 저장 안 됨).
                base_str  = (_CONFIG.get("save_path_default", "") or "").strip()
                album_str = (_CONFIG.get("save_path_default_album", "") or "").strip()
                base = None
                if base_str:
                    p = Path(base_str)
                    try:
                        if p.exists() and p.is_dir():
                            base = p
                    except OSError:
                        pass
                    if base is None:
                        logger.warning(f"[mobile_transfer] save_path_default={base_str!r} 무효 → fallback")
                if base is None:
                    # 사용자가 PC 트레이뷰에서 base 변경 안 한 케이스 → hardcoded default 를 base 로
                    base = _default_base()
                # album 검증: 절대경로 + base 의 _직접 자식_ + 존재
                if album_str:
                    try:
                        album = Path(album_str)
                        if album.exists() and album.is_dir() and album.parent == base:
                            return album
                    except OSError:
                        pass
                    logger.warning(f"[mobile_transfer] album={album_str!r} base 자식 아님/무효 → 받은파일함")
                # 2026-05-31: album 미설정/무효 → 보내기 기본 = <base>/받은파일함.
                #   이전: base 루트 직접 → 채팅(나와의 채팅)·loose 파일 섞여 지저분.
                #   받은파일함 고정 → 보내기/채팅 물리 분리 (통합 페이지가 타입별로 합쳐 보여줌).
                inbox = base / DEFAULT_INBOX_FOLDER_NAME
                try:
                    inbox.mkdir(parents=True, exist_ok=True)
                    return inbox
                except OSError:
                    return base
        except Exception:
            logger.debug("[mobile_transfer] config read failed", exc_info=True)
    return _default_base()


def safe_path(base: Path, rel: str) -> Path | None:
    """
    Resolve a user-supplied relative path under base.
    Returns None if the resolved path escapes the sandbox.
    Prevents directory traversal (../../ etc.).
    """
    if not rel:
        return None
    rel_clean = rel.replace("\\", "/").lstrip("/")
    try:
        resolved    = (base / rel_clean).resolve()
        base_str    = str(base.resolve())
        resolved_str = str(resolved)
        if resolved_str == base_str \
                or resolved_str.startswith(base_str + "\\") \
                or resolved_str.startswith(base_str + "/"):
            return resolved
        return None
    except Exception:
        return None


def _file_dict(p: Path, base: Path) -> dict:
    """Build a rich file metadata dict for a single file."""
    rel   = str(p.relative_to(base)).replace("\\", "/")
    stat  = p.stat()
    ext   = p.suffix.lstrip(".").lower()
    ftype = get_file_type(ext)
    folder_rel = str(p.parent.relative_to(base)).replace("\\", "/") if p.parent != base else ""
    thumb_url  = ("/api/mobile/download/" + urllib.parse.quote(rel)) if ftype == "image" else ""
    return {
        "name":          p.name,
        "rel":           rel,
        "size":          stat.st_size,
        "mtime":         stat.st_mtime,
        "file_type":     ftype,
        "thumbnail_url": thumb_url,
        "folder":        folder_rel,
    }


def list_files(base: Path) -> list[dict]:
    """Recursively list all files under base with rich metadata."""
    items = []
    if not base.exists():
        return items
    try:
        for p in sorted(base.rglob("*")):
            if not p.is_file():
                continue
            try:
                items.append(_file_dict(p, base))
            except Exception:
                continue
    except Exception as e:
        logger.warning(f"list_files error: {e}")
    return items


def list_folder(base: Path, subdir: str = "") -> dict:
    """
    List immediate contents (subfolders + files) of a specific subdirectory.
    Returns {"folders": [...], "files": [...]}.
    """
    if subdir:
        target = safe_path(base, subdir)
        if not target or not target.is_dir():
            return {"folders": [], "files": []}
    else:
        target = base

    folders = []
    files   = []
    try:
        for p in sorted(target.iterdir()):
            if p.is_dir():
                rel = str(p.relative_to(base)).replace("\\", "/")
                folders.append({"name": p.name, "rel": rel})
            elif p.is_file():
                try:
                    files.append(_file_dict(p, base))
                except Exception:
                    continue
    except Exception as e:
        logger.warning(f"list_folder error: {e}")
    return {"folders": folders, "files": files}


def create_zip_file(base: Path, rel_paths: list[str], dest_path: str) -> None:
    """
    Build a ZIP archive at dest_path from the given relative paths under base.
    v1.7.1: 물리적 파일에 직접 쓰기 — OOM 방지.
    v1.7.2: ZIP_STORED(무압축) 사용 — MP4/MP3 등 이미 압축된 포맷에 ZIP_DEFLATED를
            적용하면 CPU만 낭비하고 파일 크기는 거의 줄지 않음. STORED는 단순 묶음이라
            기가바이트 파일도 거의 즉시 처리됨.
    """
    with zipfile.ZipFile(dest_path, "w", zipfile.ZIP_STORED, allowZip64=True) as zf:
        for rel in rel_paths:
            path = safe_path(base, rel)
            if path and path.is_file():
                zf.write(path, arcname=rel)


def format_size(size_bytes: int) -> str:
    """Human-readable file size."""
    if size_bytes < 1024:            return f"{size_bytes} B"
    if size_bytes < 1024 * 1024:     return f"{size_bytes / 1024:.1f} KB"
    if size_bytes < 1024 ** 3:       return f"{size_bytes / (1024 ** 2):.1f} MB"
    return f"{size_bytes / (1024 ** 3):.2f} GB"


def _draw_catchbox_cube_marker_DEPRECATED(img, x, y, size, primary_color):  # noqa: N802
    """Phase 6-U35 (2026-05-26): 커스텀 큐브 마커 _폐기_ — 사용자 결정 "오리지널 QR 이 더 신뢰감".

    이전: 텔레그램 다크 QR 패턴 (cyan + 둥근 코너 + 투명 ring + 3D 음영).
    현재: 미사용 — generate_qr_bytes 가 표준 흑백 QR 로 단순화. 호환성 위해 함수 시그니처만 유지.
    """
    from PIL import ImageDraw
    draw = ImageDraw.Draw(img, "RGBA")
    radius = max(2, size // 6)

    # 1) 영역 클리어 (투명) — 기존 styled 도트가 그려진 자리 제거
    draw.rectangle([x, y, x + size, y + size], fill=(0, 0, 0, 0))

    # 2) 외부 둥근 사각형 (7×7 자리) — cyan 솔리드
    draw.rounded_rectangle(
        [x, y, x + size - 1, y + size - 1],
        radius=radius,
        fill=primary_color + (255,),
    )

    # 3) ring 자리 (5×5) — _투명_ 으로 뚫음 (다크 배경 비침)
    inner_off = size * 1 // 7
    inner_sz = size * 5 // 7
    draw.rounded_rectangle(
        [x + inner_off, y + inner_off,
         x + inner_off + inner_sz - 1, y + inner_off + inner_sz - 1],
        radius=max(2, radius - 2),
        fill=(0, 0, 0, 0),
    )

    # 4) 중앙 큐브 (3×3 자리) — cyan 솔리드
    cube_off = size * 2 // 7
    cube_sz = size * 3 // 7
    draw.rounded_rectangle(
        [x + cube_off, y + cube_off,
         x + cube_off + cube_sz - 1, y + cube_off + cube_sz - 1],
        radius=max(1, radius - 4),
        fill=primary_color + (255,),
    )

    # 5) 3D 음영 — 중앙 큐브의 오른쪽 + 아래 darker stripe
    shadow = (
        max(0, primary_color[0] - 60),
        max(0, primary_color[1] - 60),
        max(0, primary_color[2] - 60),
        220,
    )
    sh_w = max(1, cube_sz // 6)
    draw.rectangle(
        [x + cube_off + cube_sz - sh_w, y + cube_off + sh_w,
         x + cube_off + cube_sz - 1, y + cube_off + cube_sz - 1],
        fill=shadow,
    )
    draw.rectangle(
        [x + cube_off + sh_w, y + cube_off + cube_sz - sh_w,
         x + cube_off + cube_sz - 1, y + cube_off + cube_sz - 1],
        fill=shadow,
    )


# Phase 6-U35 (2026-05-26): QR PNG 캐시. URL → bytes.
#   QR 생성은 PIL + qrcode 라이브러리 호출이라 ~40~80ms. 같은 URL 매 요청마다 재생성은 낭비.
#   캐시 hit 시 즉시 반환 (0.1ms). LRU 256개 (URL 256개까지 캐싱) — 메모리 ~1MB.
import functools


@functools.lru_cache(maxsize=256)
def generate_qr_bytes(url: str) -> bytes:
    """
    Generate a standard QR code PNG for the given URL.

    Phase 6-U35 (2026-05-26): 사용자 결정 "오리지널 QR 이 더 신뢰감" — 옛 커스텀
      (둥근 도트 + 큐브 마커 + cyan 색 + 투명 배경) 모두 폐기. 표준 흑백 QR.
      장점: 생성 빠름 (~10ms vs 옛 ~80ms), 어떤 스캐너든 100% 호환, 출시 후
      사용자 신뢰감 ↑.
      추가: @lru_cache 로 동일 URL 매번 재생성 X — 첫 호출 후 캐시 hit (0.1ms).
    """
    try:
        import qrcode as _qrcode  # type: ignore
        img = _qrcode.make(url)  # 표준 흑백 QR, box_size/border 모두 기본값
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        return buf.getvalue()
    except ImportError:
        raise RuntimeError("qrcode 패키지가 설치되어 있지 않습니다. pip install qrcode[pil]")


# ---------------------------------------------------------------------------
# NOTE: V3 STEP 6 `build_catchbox_html` (CatchBox Lite, mtime-desc top 30)
# 은 CATCHBOX-REARCH v1.0 Phase 2 완료와 함께 제거되었다.
# /box 는 이제 frontend/catchbox.html + /api/catchbox/* (SPA) 로만 서비스된다.
# ---------------------------------------------------------------------------


# ---------------------------------------------------------------------------
# Mobile mini-web SPA
# ---------------------------------------------------------------------------

_MOBILE_CSS = """
*{box-sizing:border-box;margin:0;padding:0}
body{
  font-family:-apple-system,BlinkMacSystemFont,'Apple SD Gothic Neo','Malgun Gothic',sans-serif;
  background:#F5F6FA;color:#1a1a1a;min-height:100vh;padding-bottom:72px;
  -webkit-text-size-adjust:100%;
}

/* ── header ── */
.header{
  background:#fff;
  padding:12px 16px;
  border-bottom:1px solid #E8EBF0;
}
.header-row{display:flex;align-items:center;gap:8px}
.header-logo{width:28px;height:28px;border-radius:8px;flex-shrink:0}
.header-title{font-size:16px;font-weight:700;color:#1a1a1a}
.header-title a{color:inherit;text-decoration:none}

/* ── toolbar (sort + view) ── */
.toolbar{
  display:flex;align-items:center;gap:6px;
  padding:8px 14px;background:#fff;
  border-bottom:1px solid #F0F1F5;
  position:sticky;top:0;z-index:10;
}
.sort-select{
  flex:1;height:34px;border:1px solid #E0E3E8;border-radius:8px;
  padding:0 10px;font-size:13px;background:#fff;color:#1a1a1a;appearance:auto;
}
.view-btns{display:flex;gap:3px;flex-shrink:0}
.view-btn{
  width:34px;height:34px;border-radius:8px;
  border:1px solid #E0E3E8;background:#fff;
  font-size:16px;cursor:pointer;
  display:flex;align-items:center;justify-content:center;
  transition:all .12s;color:#888;
}
.view-btn.active{background:#4E8CFF;border-color:#4E8CFF;color:#fff}
.view-btn:active{background:#f0f2f5}

/* ── breadcrumb ── */
.breadcrumb{
  display:flex;align-items:center;flex-wrap:wrap;gap:3px;
  padding:7px 14px;background:#FAFBFD;font-size:13px;
  border-bottom:1px solid #F0F1F5;
}
.bc-item{color:#4E8CFF;cursor:pointer;text-decoration:none;padding:2px 4px;border-radius:4px}
.bc-item:active{background:#EEF3FF}
.bc-current{color:#1a1a1a;text-decoration:none;cursor:default;font-weight:600;padding:2px 4px}
.bc-sep{color:#C8CCD4;font-size:11px}

/* ── content area ── */
.content{padding:10px 14px}
.grid{display:grid;grid-template-columns:repeat(2,1fr);gap:8px}

/* ── list row ── */
.file-row{
  display:flex;align-items:center;gap:10px;
  background:#fff;border-radius:10px;padding:10px 12px;
  margin-bottom:6px;
  box-shadow:0 1px 2px rgba(0,0,0,.04);
  border:1px solid #F0F1F5;
}
.row-media{
  width:40px;height:40px;flex-shrink:0;border-radius:8px;
  overflow:hidden;display:flex;align-items:center;justify-content:center;
  background:#F5F6FA;
}
.row-thumb{width:100%;height:100%;object-fit:cover}
.row-icon{font-size:22px;line-height:1}
.row-info{flex:1;min-width:0}
.row-name{font-size:14px;font-weight:600;word-break:break-all;line-height:1.35;color:#1a1a1a}
.row-meta{font-size:11px;color:#8A95A5;margin-top:2px}
.dl-btn{
  background:#4E8CFF;color:#fff;text-decoration:none;
  border-radius:8px;padding:7px 14px;font-size:13px;font-weight:700;
  white-space:nowrap;flex-shrink:0;display:inline-block;
  transition:background .12s;
}
.dl-btn:active{background:#3A74E0}

/* ── card ── */
.file-card{
  background:#fff;border-radius:10px;overflow:hidden;
  box-shadow:0 1px 2px rgba(0,0,0,.04);border:1px solid #F0F1F5;
  display:flex;flex-direction:column;
}
.card-visual{
  position:relative;height:84px;background:#F5F6FA;
  display:flex;align-items:center;justify-content:center;overflow:hidden;
}
.card-thumb{width:100%;height:100%;object-fit:cover;position:absolute;inset:0}
.card-icon{font-size:30px;z-index:1}
.card-body{padding:8px 10px 0;flex:1}
.card-name{
  font-size:13px;font-weight:600;word-break:break-all;
  display:-webkit-box;-webkit-line-clamp:2;-webkit-box-orient:vertical;
  overflow:hidden;line-height:1.3;color:#1a1a1a;
}
.card-size{font-size:11px;color:#8A95A5;margin-top:2px}
.card-dl{
  display:block;margin:6px 10px 10px;text-align:center;
  background:#4E8CFF;color:#fff;border-radius:8px;
  padding:7px;font-size:13px;font-weight:700;text-decoration:none;
  transition:background .12s;
}
.card-dl:active{background:#3A74E0}

/* ── folder ── */
.folder-row{
  display:flex;align-items:center;gap:12px;
  background:#fff;border-radius:10px;padding:12px 14px;
  margin-bottom:6px;cursor:pointer;
  box-shadow:0 1px 2px rgba(0,0,0,.04);border:1px solid #F0F1F5;
  -webkit-tap-highlight-color:rgba(0,0,0,0.04);
  transition:background .1s;
}
.folder-row:active{background:#F7F8FA}
.folder-ico{font-size:22px;width:36px;height:36px;display:flex;align-items:center;justify-content:center;background:#F0F4FF;border-radius:8px;flex-shrink:0}
.folder-name{font-size:14px;font-weight:600;flex:1;color:#1a1a1a}
.folder-arrow{font-size:16px;color:#C8CCD4}

/* ── checkbox select bar ── */
.sel-bar{
  display:flex;align-items:center;gap:8px;
  padding:6px 14px;background:#FAFBFD;
  border-bottom:1px solid #F0F1F5;
}
.sel-all-wrap{
  display:flex;align-items:center;gap:6px;
  font-size:13px;font-weight:600;color:#555;
  cursor:pointer;user-select:none;-webkit-user-select:none;
}
.sel-all-wrap input[type=checkbox]{width:17px;height:17px;accent-color:#4E8CFF;cursor:pointer;flex-shrink:0}
.sel-count{font-size:12px;color:#8A95A5;flex:1;text-align:right}

/* ── checkbox on each row ── */
.row-check{width:18px;height:18px;accent-color:#4E8CFF;cursor:pointer;flex-shrink:0;margin-right:1px}

/* ── zip bar ── */
.zip-bar{
  position:fixed;bottom:0;left:0;right:0;
  padding:8px 14px;padding-bottom:max(8px,env(safe-area-inset-bottom));
  background:rgba(255,255,255,.97);
  border-top:1px solid #E8EBF0;
  backdrop-filter:blur(8px);-webkit-backdrop-filter:blur(8px);
  z-index:20;
}
.zip-btn{
  width:100%;height:44px;border-radius:12px;
  background:#27A05C;color:#fff;
  font-size:15px;font-weight:700;border:none;cursor:pointer;
  transition:background .12s,opacity .12s;
}
.zip-btn:active{background:#1F8A4D}
.zip-btn.loading{background:#A0A8B4;cursor:default}
.zip-btn.disabled{background:#C8CCD4;cursor:default;color:rgba(255,255,255,.7)}

.empty{text-align:center;padding:48px 20px;color:#A0A8B4;font-size:15px;line-height:1.8}
.footer{text-align:center;padding:8px 16px 14px;font-size:10px;color:#C8CCD4}
.hidden{display:none!important}
"""

_MOBILE_JS = r"""
var FILES = __FILES__;
var BASE_URL = __BASE_URL__;

var sort      = localStorage.getItem('cm_sort') || 'newest';
var view      = localStorage.getItem('cm_view') || 'folder';
var curFolder = '';

/* 체크된 rel 경로 집합 */
var CHECKED = {};

/* v2.x: ?highlight=<rel> — 방금 저장된 파일 위치로 자동 이동 + 강조 */
var HIGHLIGHT_REL = '';
function _parseHighlight() {
  try {
    var q = window.location.search || '';
    var m = /[?&]highlight=([^&#]+)/.exec(q);
    if (m) return decodeURIComponent(m[1]);
  } catch(e) {}
  return '';
}

function _findFileByRel(rel) {
  if (!rel) return null;
  for (var i=0; i<FILES.length; i++) {
    if (FILES[i].rel === rel) return FILES[i];
  }
  /* 부분 일치 폴백: basename 으로 매칭 */
  var base = rel.split('/').pop();
  for (var j=0; j<FILES.length; j++) {
    if (FILES[j].name === base) return FILES[j];
  }
  return null;
}

function _applyHighlight() {
  if (!HIGHLIGHT_REL) return;
  var target = _findFileByRel(HIGHLIGHT_REL);
  if (!target) return;
  /* 파일이 속한 폴더로 자동 이동 (folder 뷰 기준) */
  if (view === 'folder') {
    var targetFolder = target.folder || '';
    if (curFolder !== targetFolder) {
      curFolder = targetFolder;
      render();
      if (typeof _updateNavBackBtn === 'function') _updateNavBackBtn();
    }
  }
  /* DOM 에서 해당 row 찾아 강조 + 스크롤 */
  setTimeout(function(){
    var sel = '[data-rel="' + HIGHLIGHT_REL.replace(/"/g,'\\"') + '"]';
    var row = document.querySelector(sel);
    if (!row && target) {
      /* basename 폴백 */
      var rows = document.querySelectorAll('.file-row');
      for (var i=0; i<rows.length; i++) {
        if (rows[i].getAttribute('data-rel') &&
            rows[i].getAttribute('data-rel').split('/').pop() === target.name) {
          row = rows[i]; break;
        }
      }
    }
    if (row) {
      row.classList.add('hl-flash');
      try { row.scrollIntoView({behavior:'smooth', block:'center'}); } catch(e) { row.scrollIntoView(); }
      setTimeout(function(){ row.classList.remove('hl-flash'); }, 2400);
    }
  }, 60);
}

function init() {
  document.getElementById('sort-sel').value = sort;
  setViewBtns(view);
  HIGHLIGHT_REL = _parseHighlight();
  render();
  _applyHighlight();
}

function setSort(v) {
  sort = v; localStorage.setItem('cm_sort', v); render();
}
function setView(v) {
  view = v; localStorage.setItem('cm_view', v); setViewBtns(v); render();
}
function setViewBtns(v) {
  ['list','card','folder'].forEach(function(m) {
    var b = document.getElementById('vb-' + m);
    if (b) b.className = 'view-btn' + (m === v ? ' active' : '');
  });
}

function sortArr(arr) {
  var a = arr.slice();
  if (sort === 'name')   return a.sort(function(x,y){ return x.name.localeCompare(y.name, 'ko'); });
  if (sort === 'size')   return a.sort(function(x,y){ return y.size - x.size; });
  if (sort === 'oldest') return a.sort(function(x,y){ return x.mtime - y.mtime; });
  return a.sort(function(x,y){ return y.mtime - x.mtime; });
}

function fmt(b) {
  if (b < 1024) return b + ' B';
  if (b < 1048576) return (b/1024).toFixed(1) + ' KB';
  if (b < 1073741824) return (b/1048576).toFixed(1) + ' MB';
  return (b/1073741824).toFixed(2) + ' GB';
}
function typeIcon(t) {
  if (t==='image')    return '\uD83D\uDDBC\uFE0F';
  if (t==='video')    return '\uD83C\uDFAC';
  if (t==='audio')    return '\uD83C\uDFB5';
  if (t==='document') return '\uD83D\uDCC4';
  if (t==='archive')  return '\uD83D\uDCE6';
  return '\uD83D\uDCC1';
}
function esc(s) {
  return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;').replace(/"/g,'&quot;');
}
function dlUrl(rel) {
  return BASE_URL + '/api/mobile/download/' + encodeURIComponent(rel);
}

/* ── 체크박스 상태 관리 ── */
function onCheck(rel, checked) {
  if (checked) CHECKED[rel] = true;
  else delete CHECKED[rel];
  updateSelBar();
}

function toggleAll(checked) {
  /* 현재 뷰에서 보이는 파일들에 대해서만 전체 선택/해제 */
  var visibleFiles = getVisibleFiles();
  visibleFiles.forEach(function(f) {
    if (checked) CHECKED[f.rel] = true;
    else delete CHECKED[f.rel];
  });
  /* 체크박스 DOM 동기화 */
  document.querySelectorAll('.row-check').forEach(function(cb) {
    cb.checked = checked;
  });
  updateSelBar();
}

function getVisibleFiles() {
  /* 현재 폴더 기준으로 보이는 파일 목록 반환 */
  if (view !== 'folder') return sortArr(FILES);
  var curFiles = [];
  FILES.forEach(function(f) {
    var folder = f.folder || '';
    if (curFolder === '') { if (!folder) curFiles.push(f); }
    else { if (folder === curFolder) curFiles.push(f); }
  });
  return sortArr(curFiles);
}

function updateSelBar() {
  var count = Object.keys(CHECKED).length;
  var countEl = document.getElementById('sel-count');
  if (countEl) countEl.textContent = count > 0 ? count + '개 선택됨' : '';
  var btn = document.getElementById('zip-btn');
  if (!btn) return;
  if (count > 0) {
    btn.textContent = '\uD83D\uDCE6 선택 파일 묶어 받기 (ZIP) — ' + count + '개';
    btn.classList.remove('disabled');
  } else {
    btn.textContent = '\uD83D\uDCE6 선택 파일 묶어 받기 (ZIP)';
    btn.classList.remove('disabled');
  }
  /* 전체선택 체크박스 상태 동기화 */
  var allCb = document.getElementById('chk-all');
  if (allCb) {
    var vis = getVisibleFiles();
    var allChecked = vis.length > 0 && vis.every(function(f){ return CHECKED[f.rel]; });
    allCb.checked = allChecked;
    allCb.indeterminate = !allChecked && vis.some(function(f){ return CHECKED[f.rel]; });
  }
}

function render() {
  if (view === 'folder') renderFolder();
  else renderFlat();
  updateSelBar();
}

/* ── flat (list / card) ── */
function renderFlat() {
  var bc = document.getElementById('bc');
  bc.classList.add('hidden');
  var el = document.getElementById('content');
  var sorted = sortArr(FILES);
  if (!sorted.length) {
    el.className = 'content'; el.innerHTML = '<div class="empty">파일이 없습니다.<br>CatchBox에서 먼저 다운로드해 주세요.</div>'; return;
  }
  if (view === 'card') {
    el.className = 'content grid'; el.innerHTML = sorted.map(cardHtml).join('');
  } else {
    el.className = 'content'; el.innerHTML = sorted.map(rowHtml).join('');
  }
  bindCheckboxes();
}

/* ── folder view ── */
function renderFolder() {
  var bc = document.getElementById('bc');
  bc.classList.remove('hidden');

  /* breadcrumb */
  var bcHtml = '<span class="bc-item" onclick="nav(\'\')">홈</span>';
  if (curFolder) {
    var parts = curFolder.split('/'), acc = '';
    parts.forEach(function(p, i) {
      acc = acc ? acc + '/' + p : p;
      var cap = acc;
      bcHtml += ' <span class="bc-sep">&#x203A;</span> ';
      if (i < parts.length - 1) bcHtml += '<span class="bc-item" onclick="nav(\'' + esc(cap) + '\')">' + esc(p) + '</span>';
      else bcHtml += '<span class="bc-current">' + esc(p) + '</span>';
    });
  }
  bc.innerHTML = bcHtml;

  /* collect subfolders + files at this level */
  var subFolders = [], curFiles = [], seen = {};
  FILES.forEach(function(f) {
    var folder = f.folder || '';
    if (curFolder === '') {
      if (!folder) { curFiles.push(f); }
      else {
        var top = folder.split('/')[0];
        if (!seen[top]) { seen[top] = true; subFolders.push({name: top, rel: top}); }
      }
    } else {
      if (folder === curFolder) { curFiles.push(f); }
      else if (folder.startsWith(curFolder + '/')) {
        var rest = folder.slice(curFolder.length + 1).split('/')[0];
        var nextRel = curFolder + '/' + rest;
        if (!seen[nextRel]) { seen[nextRel] = true; subFolders.push({name: rest, rel: nextRel}); }
      }
    }
  });

  subFolders.sort(function(a,b){ return a.name.localeCompare(b.name,'ko'); });
  var el = document.getElementById('content');
  el.className = 'content';
  var html = subFolders.map(function(fd) {
    return '<div class="folder-row" onclick="nav(\'' + esc(fd.rel) + '\')"><span class="folder-ico">\uD83D\uDCC2</span><span class="folder-name">' + esc(fd.name) + '</span><span class="folder-arrow">&#x203A;</span></div>';
  }).join('');
  html += sortArr(curFiles).map(rowHtml).join('');
  if (!html) html = '<div class="empty">이 폴더에 파일이 없습니다.</div>';
  el.innerHTML = html;
  bindCheckboxes();
}

function nav(rel) { navTo(rel); }

/* ── 체크박스 이벤트 바인딩 ── */
function bindCheckboxes() {
  document.querySelectorAll('.row-check').forEach(function(cb) {
    cb.addEventListener('change', function() {
      onCheck(cb.dataset.rel, cb.checked);
    });
  });
}

/* ── row html (체크박스 포함) ── */
function rowHtml(f) {
  var checked = CHECKED[f.rel] ? ' checked' : '';
  var media = f.thumbnail_url
    ? '<img class="row-thumb" src="' + BASE_URL + esc(f.thumbnail_url) + '" loading="lazy" onerror="this.style.display=\'none\'">'
    : '<span class="row-icon">' + typeIcon(f.file_type) + '</span>';
  return '<div class="file-row" data-rel="' + esc(f.rel) + '">'
    + '<input type="checkbox" class="row-check" data-rel="' + esc(f.rel) + '"' + checked + '>'
    + '<div class="row-media">' + media + '</div>'
    + '<div class="row-info"><div class="row-name">' + esc(f.name) + '</div><div class="row-meta">' + fmt(f.size) + (f.folder ? ' &middot; ' + esc(f.folder) : '') + '</div></div>'
    + '<a class="dl-btn" href="' + esc(dlUrl(f.rel)) + '" download>받기</a>'
    + '</div>';
}

/* ── card html ── */
function cardHtml(f) {
  var visual = f.thumbnail_url
    ? '<img class="card-thumb" src="' + BASE_URL + esc(f.thumbnail_url) + '" loading="lazy" onerror="this.remove()"><span class="card-icon">' + typeIcon(f.file_type) + '</span>'
    : '<span class="card-icon">' + typeIcon(f.file_type) + '</span>';
  return '<div class="file-card"><div class="card-visual">' + visual + '</div><div class="card-body"><div class="card-name">' + esc(f.name) + '</div><div class="card-size">' + fmt(f.size) + '</div></div><a class="card-dl" href="' + esc(dlUrl(f.rel)) + '" download>받기</a></div>';
}

/* ── 선택 파일 ZIP 다운로드 ── */
function dlSelected() {
  var btn = document.getElementById('zip-btn');
  if (btn.classList.contains('loading')) return;

  var rels = Object.keys(CHECKED);
  if (!rels.length) {
    /* 아무것도 선택 안 했으면 현재 보이는 파일 전체 */
    rels = getVisibleFiles().map(function(f){ return f.rel; });
  }
  if (!rels.length) { alert('다운로드할 파일이 없습니다.'); return; }

  btn.classList.add('loading'); btn.textContent = '\u23F3 ZIP 생성 중...';

  fetch(BASE_URL + '/api/mobile/zip-selected', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({files: rels})
  }).then(function(r) {
    if (!r.ok) throw new Error('server error ' + r.status);
    return r.blob();
  }).then(function(blob) {
    var a = document.createElement('a');
    a.href = URL.createObjectURL(blob);
    a.download = 'CatchBox.zip';
    a.click();
    btn.classList.remove('loading');
    updateSelBar();
  }).catch(function(err) {
    alert('ZIP 다운로드 실패: ' + err.message);
    btn.classList.remove('loading');
    updateSelBar();
  });
}

init();
"""


def build_mobile_page(files: list[dict], base_url: str) -> str:
    """Render the full mobile mini-web SPA as an HTML string."""
    files_json   = json.dumps(files, ensure_ascii=False).replace("</", "<\\/")
    base_url_json = json.dumps(base_url)

    js = _MOBILE_JS.replace("__FILES__", files_json).replace("__BASE_URL__", base_url_json)

    nav_css = """
.exp-nav{
  display:flex;align-items:center;gap:4px;
  padding:6px 14px;background:#fff;
  border-bottom:1px solid #F0F1F5;
}
.exp-nav-btn{
  height:36px;padding:0 12px;border-radius:10px;
  border:1px solid #E0E3E8;background:#FAFBFD;
  font-size:13px;font-weight:600;color:#555;
  cursor:pointer;display:flex;align-items:center;gap:4px;
  white-space:nowrap;transition:all .12s;
  -webkit-tap-highlight-color:rgba(0,0,0,0.04);
}
.exp-nav-btn:active{background:#EEF0F4}
.exp-nav-btn:disabled{opacity:.35;cursor:default}
.exp-nav-btn.chat-back{
  background:#4E8CFF;border-color:#4E8CFF;color:#fff;
  margin-left:auto;
}
.exp-nav-btn.chat-back:active{background:#3A74E0}

/* v2.x: highlight 플래시 — 방금 저장된 파일 강조 */
.file-row.hl-flash{
  background:#f3fbf5 !important;
  box-shadow:0 0 0 2px #8bd29a inset;
  border-radius:10px;
  animation:hlPulse 2.2s ease-out 1;
}
@keyframes hlPulse{
  0%   { background:#d9f2df; box-shadow:0 0 0 2px #5fc077 inset; }
  60%  { background:#eaf7ed; box-shadow:0 0 0 2px #8bd29a inset; }
  100% { background:#f3fbf5; box-shadow:0 0 0 2px #cfe8d3 inset; }
}
"""

    nav_html = (
        "<div class='exp-nav'>"
        "<button class='exp-nav-btn' id='btn-nav-back' onclick='navBack()' title='뒤로' disabled>&#x2190; 뒤로</button>"
        "<button class='exp-nav-btn' onclick='navUp()' title='상위 폴더'>&#x2191; 상위</button>"
        "<button class='exp-nav-btn' onclick='navRefresh()' title='새로고침'>&#x21BB;</button>"
        "<button class='exp-nav-btn chat-back' onclick='location.href=\"/mobile\"'>&#x1F4AC; 채팅</button>"
        "</div>"
    )

    nav_js = r"""
/* 탐색기 내부 폴더 히스토리 스택 */
var _navHistory = [];

function navTo(rel) {
  /* nav()을 래핑: 이동 전 현재 폴더를 히스토리에 push */
  _navHistory.push(curFolder);
  curFolder = rel;
  render();
  _updateNavBackBtn();
}

function navBack() {
  if (_navHistory.length === 0) return;
  curFolder = _navHistory.pop();
  render();
  _updateNavBackBtn();
}

function navUp() {
  if (curFolder) {
    _navHistory.push(curFolder);
    var parts = curFolder.split('/');
    parts.pop();
    curFolder = parts.join('/');
    render();
    _updateNavBackBtn();
  }
}

function navRefresh() {
  /* 현재 폴더 유지한 채 다시 렌더링 */
  render();
}

function _updateNavBackBtn() {
  var btn = document.getElementById('btn-nav-back');
  if (btn) btn.disabled = (_navHistory.length === 0);
}
"""

    return (
        "<!DOCTYPE html>\n<html lang='ko'>\n<head>"
        "<meta charset='UTF-8'/>"
        "<meta name='viewport' content='width=device-width,initial-scale=1.0,maximum-scale=1.0,user-scalable=no'/>"
        "<meta name='apple-mobile-web-app-capable' content='yes'/>"
        "<title>캐치박스 — PC에서 파일 가져오기</title>"
        "<style>" + _MOBILE_CSS + nav_css + "</style>"
        "</head><body>"
        "<div class='header'>"
        "<div class='header-row'>"
        "<img class='header-logo' src='/assets/64.png' alt='캐치박스'/>"
        "<span class='header-title'><a href='/mobile'>캐치박스</a>"
        " <span style='font-weight:400;color:#8A95A5;font-size:14px'>PC에서 파일 가져오기</span></span>"
        "</div></div>"
        + nav_html +
        "<div class='toolbar'>"
        "<select class='sort-select' id='sort-sel' onchange='setSort(this.value)'>"
        "<option value='newest'>최신순</option>"
        "<option value='name'>이름순</option>"
        "<option value='size'>크기순</option>"
        "<option value='oldest'>오래된순</option>"
        "</select>"
        "<div class='view-btns'>"
        "<button id='vb-list' class='view-btn' onclick='setView(\"list\")' title='목록'>&#9776;</button>"
        "<button id='vb-card' class='view-btn' onclick='setView(\"card\")' title='카드'>&#9633;</button>"
        "<button id='vb-folder' class='view-btn active' onclick='setView(\"folder\")' title='폴더'>&#128193;</button>"
        "</div></div>"
        "<div class='sel-bar'>"
        "<label class='sel-all-wrap'>"
        "<input type='checkbox' id='chk-all' onchange='toggleAll(this.checked)'>"
        "<span>전체 선택</span>"
        "</label>"
        "<span id='sel-count' class='sel-count'></span>"
        "</div>"
        "<div id='bc' class='breadcrumb hidden'></div>"
        "<div id='content' class='content'></div>"
        "<div class='zip-bar'>"
        "<button id='zip-btn' class='zip-btn' onclick='dlSelected()'>&#128230; 선택 파일 묶어 받기 (ZIP)</button>"
        "</div>"
        "<script>" + nav_js + js + "</script>"
        "</body></html>"
    )
