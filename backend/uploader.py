"""
CatchBox MVP — Unified Uploader (Phase 6-A, 2026-05-23)

3개 분산 업로드 경로 (mobile chat / share v5 / phone-send) 의 _공통 코어_:
  - 파일명 / 폴더명 sanitize (NFC + Windows 예약명 + 경로 탈출 방지)
  - atomic O_EXCL 충돌 회피 + suffix _(N)_
  - aiofiles 16MB stream write
  - 50MB+ 단일 파일 chunked upload (병렬 워커) + 임시 part → concat
  - 세션 단위 cleanup (취소 / 실패 시 임시 파일 삭제)

설계 합의 (project_phase_6_uploader_design.md 참조):
  - HTTP POST (multipart 또는 binary stream)
  - 임시 chunk 파일 (`<tmp>/session_id/part_N`) → finish 시 concat (Windows 안전)
  - resume / checksum 제외 (MVP)
  - LAN: 10 workers / 16MB chunk
  - 외부: 5 workers / 16MB chunk (LTE/공공 wifi 에서 adaptive 로 8MB 다운)

호환성:
  - 기존 3개 endpoint (mobile-chat/upload, v5/share/upload) 는 _그대로_ 유지
  - 내부 구현만 본 모듈의 공통 유틸 import 로 단순화 (Phase 6-A 에서 우선 신규 생성, 교체는 Phase 6-C)
"""

from __future__ import annotations

import asyncio
import logging
import os
import secrets
import shutil
import time
import unicodedata
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Awaitable, Callable, Optional

import aiofiles

logger = logging.getLogger("catchbox.uploader")


# ---------------------------------------------------------------------------
# 원본 파일 날짜 보존 (2026-06-08) — 전송 시 mtime 이 "지금"으로 찍혀 사진이 전부
#   '오늘'로 뜨고, 같은 시각이라 연속촬영(버스트)으로 오인되던 버그 해결.
#   클라이언트가 보낸 File.lastModified(ms)로 저장본 mtime 을 되돌린다.
#   → hub_scan 의 taken_at=mtime 이 _원본 날짜_(메신저 저장 사진=다운로드 시각,
#     카메라 사진=EXIF 백필이 다시 촬영일로 정밀화) 가 되어 타임라인 위치가 맞아진다.
# ---------------------------------------------------------------------------
def apply_original_mtime(path, last_modified_ms) -> bool:
    """저장된 파일의 mtime/atime 을 클라이언트 원본 lastModified(ms)로 설정.
    값이 없거나 비합리적(2001년 이전 / 미래)이면 건드리지 않음. 성공 시 True."""
    try:
        if last_modified_ms in (None, "", 0, "0"):
            return False
        ts = float(last_modified_ms) / 1000.0
        # sanity: 2001-01-01 ~ 지금+1일 사이만 (잘못된 0/음수/먼 미래 차단)
        if ts < 978_307_200 or ts > time.time() + 86_400:
            return False
        os.utime(str(path), (ts, ts))
        return True
    except Exception:
        logger.debug("[uploader] apply_original_mtime skip: %s", path, exc_info=True)
        return False


# ---------------------------------------------------------------------------
# 파일명 / 폴더명 sanitize — 기존 api_mobile_chat.py 에서 이식 (동일 동작 보장)
# ---------------------------------------------------------------------------

_WIN_RESERVED = {
    "CON", "PRN", "AUX", "NUL",
    *(f"COM{i}" for i in range(1, 10)),
    *(f"LPT{i}" for i in range(1, 10)),
}


def safe_filename(name: str) -> str:
    """파일명 sanitize — NFC + 경로 탈출/Windows 예약명/길이 200B 제한."""
    name = unicodedata.normalize("NFC", name or "")
    name = name.replace("\\", "_").replace("/", "_").replace(":", "_")
    name = "".join(c for c in name if 32 <= ord(c) < 127 or ord(c) >= 160)
    name = "".join(c for c in name if c not in '<>"|?*')
    name = name.strip(". ")
    if len(name.encode("utf-8")) > 200:
        stem, sep, suffix = name.rpartition(".")
        if stem and sep and len(suffix) < 20:
            max_stem = 200 - len(suffix) - 1
            name = stem[:max_stem] + "." + suffix
        else:
            name = name[:200]
    stem_check = name.rpartition(".")[0] or name
    if stem_check.upper() in _WIN_RESERVED:
        name = "_" + name
    return name or f"unnamed_{datetime.now().strftime('%Y%m%d_%H%M%S')}"


def safe_folder_name(name: str) -> str:
    """폴더명 sanitize — 단일 레벨 강제, slash 모두 _ 치환."""
    if not name:
        return ""
    name = unicodedata.normalize("NFC", name)
    name = name.replace("\\", "_").replace("/", "_").replace(":", "_")
    name = "".join(c for c in name if 32 <= ord(c) < 127 or ord(c) >= 160)
    name = "".join(c for c in name if c not in '<>"|?*')
    name = name.strip(". ")
    if len(name.encode("utf-8")) > 100:
        name = name[:100]
    stem_check = name.rpartition(".")[0] or name
    if stem_check.upper() in _WIN_RESERVED:
        name = "_" + name
    return name


def safe_relative_dir(rel: str) -> Path:
    """Phase 6-C10 Fix 1 (2026-05-24): 다단계 _상대 경로_ sanitize (ChatGPT 2차).

    `safe_folder_name` 은 _단일 레벨_ 만 처리 (slash 를 `_` 로 치환) → 중첩 폴더
    "엄마/제주여행" 이 "엄마_제주여행" 으로 변형됨. chunked upload 가 _진짜
    중첩 폴더_ 에 저장되려면 _단계별 sanitize_ 가 필요.

    각 컴포넌트에 safe_folder_name 적용 → Path 로 합침. ".." 차단.
    """
    parts = []
    if not rel:
        return Path()
    for raw in str(rel).replace("\\", "/").split("/"):
        raw = raw.strip()
        if not raw or raw == "..":
            continue
        part = safe_folder_name(raw)
        if part:
            parts.append(part)
    return Path(*parts) if parts else Path()


def claim_target(directory: Path, name: str) -> Path:
    """파일명 충돌 시 `_(1)`, `_(2)` 추가하면서 atomic O_EXCL create.

    병렬 워커 race-free. 1000회 초과 시 RuntimeError.
    """
    base = Path(name)
    stem, suffix = base.stem, base.suffix
    n = 0
    while True:
        target = directory / (name if n == 0 else f"{stem}_({n}){suffix}")
        try:
            fd = os.open(str(target), os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644)
            os.close(fd)
            return target
        except FileExistsError:
            n += 1
            if n > 1000:
                raise RuntimeError("Too many filename collisions")


# ---------------------------------------------------------------------------
# Stream write — 단일 POST upload 의 _바디_ 를 16MB chunk 로 디스크에 쓰기
# ---------------------------------------------------------------------------

DEFAULT_STREAM_CHUNK = 16 * 1024 * 1024  # 16MB


async def stream_to_file(source, target: Path, chunk_size: int = DEFAULT_STREAM_CHUNK) -> int:
    """multipart UploadFile 또는 read(N) 호환 객체 → aiofiles 16MB stream write.

    Returns: 쓴 바이트 수.
    Raises: 실패 시 부분 쓰기 파일 자동 cleanup 후 raise.
    """
    fsize = 0
    try:
        async with aiofiles.open(target, "wb") as buf:
            while True:
                chunk = await source.read(chunk_size)
                if not chunk:
                    break
                await buf.write(chunk)
                fsize += len(chunk)
        return fsize
    except Exception:
        # 부분 쓰기 정리
        try:
            if target.exists():
                target.unlink()
        except Exception:
            pass
        raise


# ---------------------------------------------------------------------------
# UploadTarget — 각 사용처가 _저장 위치 + 후속 처리_ 를 정의
# ---------------------------------------------------------------------------

@dataclass
class UploadTarget:
    """업로드 완료 시 _어디에 저장하고 무엇을 할지_ 정의 (사용처별 분기 추상).

    kind:
      - "mobile_chat"   : 모바일 → PC 채팅 업로드 (Downloads/CatchBox/{subfolder})
      - "share_v5"      : 게스트 → PC 공유 폴더 업로드 (link.scope 안)
      - "phone_send"    : PC → 모바일 (mobile chat 같은 endpoint 사용)

    root: 저장 폴더 (이미 mkdir 됨)
    on_complete: finish 시 호출될 콜백 (catchlink push / WS broadcast / etc).
      signature: async (saved_files: list[dict]) -> None
    """
    root: Path
    kind: str
    on_complete: Optional[Callable[[list], Awaitable[None]]] = None
    meta: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------
# UploadSession — chunked upload 세션 (50MB+ 단일 파일용)
# ---------------------------------------------------------------------------

# 임시 chunk 디렉토리 root — data 폴더 안에
_TMP_SESSIONS_DIRNAME = ".upload_sessions"
# 세션 idle timeout — chunk 한 번도 안 오고 N초 지나면 cleanup
_SESSION_IDLE_TIMEOUT_S = 300.0  # 5분


def _tmp_root(data_dir: Path) -> Path:
    root = Path(data_dir) / _TMP_SESSIONS_DIRNAME
    root.mkdir(parents=True, exist_ok=True)
    return root


def _gen_session_id() -> str:
    """짧고 고유한 세션 ID — 12 chars urlsafe."""
    return secrets.token_urlsafe(9).replace("-", "_").replace("=", "")[:12]


@dataclass
class _FileSlot:
    """세션 안 한 파일의 chunk 모음."""
    file_id: str
    filename: str             # client 가 보낸 raw name (sanitize 전)
    expected_size: int
    received_chunks: set = field(default_factory=set)  # {chunk_index}
    total_chunks: int = 0
    chunk_size: int = DEFAULT_STREAM_CHUNK
    last_modified: float = 0   # client File.lastModified(ms) — 저장 후 원본 날짜 복원용
    # 🔴 P1 (2026-06-10): concat 제거 — 청크를 단일 .cbxpart 의 offset 위치에 직접 기록.
    #   _fh = 그 조립 파일의 열린 핸들(aiofiles), _wlock = 파일별 쓰기 직렬화(Windows 단일 핸들 seek+write).
    fh: object = None
    wlock: object = None


class UploadSession:
    """50MB+ 단일 파일 chunked upload 세션.

    Flow:
      1. start(target, files=[(file_id, filename, size, total_chunks)]) → session_id
      2. write_chunk(session_id, file_id, chunk_index, data)  (병렬 가능, atomic)
      3. finish(session_id, file_id) → concat + safe save + on_complete callback
      4. cancel(session_id) → 임시 파일 일괄 cleanup

    구현 핵심:
      - 각 chunk 는 _독립 임시 파일_ (`tmp/<sid>/<file_id>_part_<idx>`) 로 저장 → race-free
      - finish 시 chunk_index 순서대로 읽어 concat → race condition 없음, GIL 영향 X
    """

    def __init__(self, session_id: str, target: UploadTarget, tmp_dir: Path):
        self.session_id = session_id
        self.target = target
        self.tmp_dir = tmp_dir
        self.tmp_dir.mkdir(parents=True, exist_ok=True)
        self.files: dict[str, _FileSlot] = {}
        self.created_at = time.time()
        self.last_activity = time.time()
        self._lock = asyncio.Lock()

    def register_file(self, file_id: str, filename: str, expected_size: int,
                      total_chunks: int, chunk_size: int = DEFAULT_STREAM_CHUNK,
                      last_modified: float = 0) -> None:
        """upload start 시 한 파일을 슬롯에 등록."""
        self.files[file_id] = _FileSlot(
            file_id=file_id,
            filename=filename,
            expected_size=expected_size,
            total_chunks=total_chunks,
            chunk_size=chunk_size,
            last_modified=last_modified or 0,
        )
        self.last_activity = time.time()

    def _assembly_path(self, file_id: str) -> Path:
        """조립 파일(완성본 그 자체) — 청크를 offset 위치에 직접 써넣는 단일 파일."""
        return self.tmp_dir / f"{file_id}.cbxpart"

    async def write_chunk(self, file_id: str, chunk_index: int, data: bytes) -> dict:
        """🔴 P1 (2026-06-10): 파트 파일 대신 _단일 조립 파일의 offset 위치_ 에 직접 기록.
        → finish 의 concat(재복사) 제거 = 영상 디스크 쓰기 3회→1회. 재시도는 같은 offset
        재기록이라 idempotent. Windows 는 한 파일 동시 핸들 불가 → 파일별 lock 으로 직렬화
        (어차피 단일 디스크라 동시 쓰기 이득 없음).

        Returns: {ok, received_count, total}
        """
        slot = self.files.get(file_id)
        if slot is None:
            return {"ok": False, "error": "unknown_file_id"}
        if chunk_index < 0 or (slot.total_chunks > 0 and chunk_index >= slot.total_chunks):
            return {"ok": False, "error": "chunk_index_out_of_range"}

        if slot.wlock is None:
            slot.wlock = asyncio.Lock()
        path = self._assembly_path(file_id)
        offset = chunk_index * (slot.chunk_size or DEFAULT_STREAM_CHUNK)
        try:
            async with slot.wlock:
                if slot.fh is None:
                    # 랜덤 offset 쓰기(r+b) 위해 먼저 파일 존재 보장
                    if not path.exists():
                        async with aiofiles.open(path, "wb"):
                            pass
                    slot.fh = await aiofiles.open(path, "r+b")
                await slot.fh.seek(offset)
                await slot.fh.write(data)
                slot.received_chunks.add(chunk_index)
                self.last_activity = time.time()
        except Exception as e:
            logger.warning(f"[uploader] chunk write failed: sid={self.session_id} fid={file_id} idx={chunk_index}: {e}")
            return {"ok": False, "error": "write_failed", "message": str(e)}

        return {
            "ok": True,
            "received_count": len(slot.received_chunks),
            "total": slot.total_chunks,
        }

    def is_complete(self, file_id: str) -> bool:
        slot = self.files.get(file_id)
        if slot is None or slot.total_chunks <= 0:
            return False
        return len(slot.received_chunks) >= slot.total_chunks

    def missing_chunks(self, file_id: str) -> list[int]:
        slot = self.files.get(file_id)
        if slot is None:
            return []
        return sorted(set(range(slot.total_chunks)) - slot.received_chunks)

    async def finish_file(self, file_id: str, subfolder: str = "") -> dict:
        """모든 chunk 도착 검증 → concat → safe save target → 임시 정리.

        Returns: {ok, saved_path, size} 또는 {ok: False, error, missing}
        """
        slot = self.files.get(file_id)
        if slot is None:
            return {"ok": False, "error": "unknown_file_id"}

        if not self.is_complete(file_id):
            missing = self.missing_chunks(file_id)
            return {"ok": False, "error": "incomplete", "missing": missing}

        # 저장 위치 결정
        # Phase 6-C10 Fix 1: subfolder 가 _다단계 경로_ (예: "엄마/제주여행") 일 수 있음.
        #   safe_folder_name 은 단일 레벨만 → safe_relative_dir 로 단계별 sanitize.
        #   share root escape 차단을 위해 resolve 후 relative_to 검증.
        # 🔴 폴더 보내기(webkitdirectory): slot.filename 이 상대경로("폴더/파일")일 수 있음
        #   → _하위 폴더_ 로 복원 (멀티파트 _resolve_rel_target 과 동일 정책). 2026-06-08.
        #   이전엔 safe_filename 이 슬래시를 평면화 → 청크 영상이 폴더 무시하고 root 에 저장되던 버그.
        _rel = (slot.filename or "").replace("\\", "/")
        _parts = [p for p in _rel.split("/") if p not in ("", ".", "..")]
        _base = _parts[-1] if _parts else slot.filename
        _file_dirs = _parts[:-1]
        safe_name = safe_filename(_base)
        safe_sub_path = safe_relative_dir(subfolder)
        save_dir = (self.target.root / safe_sub_path).resolve() if str(safe_sub_path) else self.target.root.resolve()
        for _d in _file_dirs:
            _sd = safe_folder_name(_d)
            if _sd:
                save_dir = save_dir / _sd
        save_dir = save_dir.resolve()
        # share root escape 차단 (보안)
        try:
            save_dir.relative_to(self.target.root.resolve())
        except ValueError:
            logger.warning(
                f"[uploader] subfolder escape attempt: sid={self.session_id} "
                f"subfolder={subfolder!r} → fallback to root"
            )
            save_dir = self.target.root.resolve()
        save_dir.mkdir(parents=True, exist_ok=True)

        # 🔴 P1 (2026-06-10): 조립 파일은 _이미 완성본_ (청크가 offset 에 직접 기록됨).
        #   concat(재복사) 없이 — 핸들 닫고 → 사이즈 검증 → 최종 위치로 _이동_(rename).
        part = self._assembly_path(file_id)
        if slot.wlock is None:
            slot.wlock = asyncio.Lock()
        async with slot.wlock:
            if slot.fh is not None:
                try:
                    await slot.fh.close()
                except Exception:
                    pass
                slot.fh = None

        try:
            total_written = part.stat().st_size
        except Exception:
            total_written = 0

        # 사이즈 검증
        size_mismatch = (slot.expected_size > 0 and total_written != slot.expected_size)
        if size_mismatch:
            logger.warning(
                f"[uploader] size mismatch: sid={self.session_id} fid={file_id} "
                f"expected={slot.expected_size} got={total_written}"
            )
            try:
                part.unlink()
            except Exception:
                pass
            self.files.pop(file_id, None)
            return {"ok": False, "error": "size_mismatch",
                    "expected": slot.expected_size, "got": total_written}

        final_path = claim_target(save_dir, safe_name)
        # 🔴 원본 파일 날짜 복원 (2026-06-08) — 클라이언트 lastModified 로 되돌림.
        #   이후 rescan 의 taken_at=mtime 이 원본 날짜가 됨.
        apply_original_mtime(part, slot.last_modified)
        # 조립 파일 → 최종 위치로 이동. 같은 볼륨=즉시 rename(복사 0), 교차 볼륨=move(복사 폴백).
        try:
            os.replace(str(part), str(final_path))
        except OSError as e:
            logger.debug(f"[uploader] os.replace cross-volume? fallback to move: {e}")
            try:
                shutil.move(str(part), str(final_path))
            except Exception as e2:
                logger.exception(f"[uploader] finalize move failed: sid={self.session_id} fid={file_id}: {e2}")
                self.files.pop(file_id, None)
                return {"ok": False, "error": "finalize_failed", "message": str(e2)}
        apply_original_mtime(final_path, slot.last_modified)

        # 슬롯 자체도 정리
        self.files.pop(file_id, None)
        self.last_activity = time.time()

        return {
            "ok": True,
            "saved_path": str(final_path),
            "saved_name": final_path.name,
            # Phase 6-U80 (2026-05-26): client 원본 파일명도 반환 — frontend 자기 row 의
            # 카드 _data-name_ 과 매칭용. Windows 가 중복 방지로 _(N) 자동 추가하면
            # saved_name 이 달라져서 매칭 실패하던 버그 해결.
            "client_name": slot.filename,
            "size": total_written,
        }

    async def cancel(self) -> int:
        """세션 임시 디렉토리 통째로 삭제. Returns: 삭제된 chunk 파일 수.
        🔴 P1: 열린 조립 핸들(.cbxpart)을 먼저 닫아야 Windows 에서 rmtree 가능."""
        for slot in list(self.files.values()):
            fh = getattr(slot, "fh", None)
            if fh is not None:
                try:
                    await fh.close()
                except Exception:
                    pass
                slot.fh = None
        count = 0
        try:
            if self.tmp_dir.exists():
                count = sum(1 for _ in self.tmp_dir.iterdir())
                shutil.rmtree(self.tmp_dir, ignore_errors=True)
        except Exception as e:
            logger.debug(f"[uploader] cancel cleanup failed: {e}")
        self.files.clear()
        return count

    def is_idle_expired(self, now: Optional[float] = None) -> bool:
        return ((now or time.time()) - self.last_activity) > _SESSION_IDLE_TIMEOUT_S


# ---------------------------------------------------------------------------
# SessionManager — 활성 세션 풀 (전역 1개)
# ---------------------------------------------------------------------------

class UploadSessionManager:
    """앱 전역 세션 풀. session_id → UploadSession."""

    def __init__(self, data_dir: Path):
        self.data_dir = data_dir
        self._sessions: dict[str, UploadSession] = {}
        self._lock = asyncio.Lock()

    async def create(self, target: UploadTarget) -> UploadSession:
        sid = _gen_session_id()
        # 고유 보장 — 충돌 시 재발급 (현실적으로 거의 발생 안 함)
        async with self._lock:
            while sid in self._sessions:
                sid = _gen_session_id()
            tmp_dir = _tmp_root(self.data_dir) / sid
            session = UploadSession(sid, target, tmp_dir)
            self._sessions[sid] = session
        logger.info(f"[uploader] session created: {sid} kind={target.kind} root={target.root}")
        return session

    def get(self, session_id: str) -> Optional[UploadSession]:
        return self._sessions.get(session_id)

    def active_count(self, kind: Optional[str] = None) -> int:
        """활성 세션 수 (kind 필터). 🔴 전송 완료 판정용 정확한 신호 (2026-06-05).
        시간 디바운스 추측 대신 '세션 0개 = 전송 끝'. 동기·락 불필요(스냅샷 읽기)."""
        try:
            sessions = list(self._sessions.values())
            if kind is None:
                return len(sessions)
            return sum(1 for s in sessions if getattr(s.target, "kind", None) == kind)
        except Exception:
            return 0

    async def cancel(self, session_id: str) -> bool:
        async with self._lock:
            session = self._sessions.pop(session_id, None)
        if session is None:
            return False
        await session.cancel()
        logger.info(f"[uploader] session cancelled: {session_id}")
        return True

    async def cleanup_idle(self) -> int:
        """idle timeout 지난 세션 일괄 정리. 주기적 호출 권장."""
        now = time.time()
        to_remove = []
        async with self._lock:
            for sid, s in self._sessions.items():
                if s.is_idle_expired(now):
                    to_remove.append((sid, s))
            for sid, _ in to_remove:
                self._sessions.pop(sid, None)
        # lock 밖에서 디스크 정리 — 🔴 P1: _실제_ 세션 cancel (열린 .cbxpart 핸들 닫고 rmtree).
        #   더미 세션은 핸들을 안 닫아 Windows 에서 열린 파일이 안 지워짐.
        for sid, s in to_remove:
            try:
                await s.cancel()
            except Exception:
                pass
        if to_remove:
            logger.info(f"[uploader] cleaned {len(to_remove)} idle session(s): {[sid for sid, _ in to_remove]}")
        return len(to_remove)

    async def remove(self, session_id: str) -> None:
        """정상 종료 시 — 임시 파일 cleanup 후 풀에서 제거."""
        async with self._lock:
            session = self._sessions.pop(session_id, None)
        if session is not None:
            await session.cancel()


# ---------------------------------------------------------------------------
# AppState 통합 헬퍼 — 한 곳에서 전역 매니저 반환
# ---------------------------------------------------------------------------

def get_session_manager(app_state) -> UploadSessionManager:
    """app_state._upload_session_mgr 지연 생성."""
    mgr = getattr(app_state, "_upload_session_mgr", None)
    if mgr is None:
        data_dir = Path(getattr(app_state, "data_dir", "./data"))
        mgr = UploadSessionManager(data_dir)
        app_state._upload_session_mgr = mgr
    return mgr
