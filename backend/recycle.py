"""backend/recycle.py — 원본 파일을 Windows _휴지통_ 으로 이동 (복구 가능).

🔴 캐치박스 절대 규칙(원본 파일 삭제 금지)의 _유일한 예외_:
   사용자가 삭제함에서 명시적으로 "Windows 휴지통으로 이동"을 선택했을 때만 호출.
   - SHFileOperationW + FOF_ALLOWUNDO = _휴지통_(복구 가능). 휴지통 비우기 전까진 되살릴 수 있음.
   - os.remove / unlink (영구 삭제)는 _절대_ 쓰지 않음.
   - 안전-실패: 구조체/플래그 이상 시 SHFileOperation 이 0 이외 반환 → 'failed' 처리(이동 안 됨).
"""
from __future__ import annotations

import os
import sys
import ctypes
import logging
from pathlib import Path

logger = logging.getLogger("catchbox.recycle")


def supports_recycle(path) -> bool:
    """이 경로의 볼륨이 Windows 휴지통을 지원하나 — NTFS면 O(USB라도), exFAT/FAT32면 X.
    🔴 드라이브 종류(고정/이동식)가 아니라 _파일시스템_ 기준(NTFS 외장하드는 휴지통 됨).
    삭제 전 '휴지통으로?' vs '영구삭제?' 질문 분기에 사용. (2026-06-16)"""
    if sys.platform != "win32":
        return False
    try:
        from ctypes import create_unicode_buffer, c_wchar_p
        drive = Path(path).drive          # 예: "E:"
        if not drive:
            return False
        root = drive + "\\"
        fsname = create_unicode_buffer(64)
        ok = ctypes.windll.kernel32.GetVolumeInformationW(
            c_wchar_p(root), None, 0, None, None, None, fsname, 64)
        return bool(ok) and fsname.value.upper() == "NTFS"
    except Exception:
        logger.debug("[recycle] supports_recycle 판별 실패: %s", path, exc_info=True)
        return False


def to_permanent_delete(paths: list) -> dict:
    """🔴 원본 _영구 삭제_ (os.remove, 복구 불가). 휴지통 없는 드라이브(exFAT 외장하드 등)에서
    사용자가 '영구삭제'를 _명시적으로 확인_ 했을 때만 프론트가 호출. 반환 {moved, failed}.
    이미 없는 파일(외장하드 포맷 등)은 moved 취급(행만 정리)."""
    moved, failed = [], []
    for p in (paths or []):
        try:
            path = str(Path(p))
            if not Path(path).exists():
                moved.append(p)              # 이미 없음 → 행만 정리
                continue
            os.remove(path)
            moved.append(p)
        except Exception:
            failed.append(p)
            logger.warning("[delete] 영구삭제 실패: %s", p, exc_info=True)
    return {"moved": moved, "failed": failed}

# SHFileOperation 상수
_FO_DELETE = 0x0003
_FOF_SILENT = 0x0004
_FOF_NOCONFIRMATION = 0x0010
_FOF_ALLOWUNDO = 0x0040          # 🔴 휴지통으로(복구 가능) — 이 플래그 없으면 영구삭제. 반드시 포함.
_FOF_NOERRORUI = 0x0400


def _build_struct():
    from ctypes import wintypes

    class SHFILEOPSTRUCTW(ctypes.Structure):
        # Windows SHFILEOPSTRUCTW. fFlags=WORD(2B) 뒤 BOOL(4B) → ctypes 자연정렬이 2B 패딩 삽입(C 동일).
        _fields_ = [
            ("hwnd", wintypes.HWND),
            ("wFunc", wintypes.UINT),
            ("pFrom", wintypes.LPCWSTR),
            ("pTo", wintypes.LPCWSTR),
            ("fFlags", ctypes.c_uint16),
            ("fAnyOperationsAborted", wintypes.BOOL),
            ("hNameMappings", ctypes.c_void_p),
            ("lpszProgressTitle", wintypes.LPCWSTR),
        ]
    return SHFILEOPSTRUCTW


def to_recycle_bin(paths: list) -> dict:
    """주어진 파일들을 _하나씩_ Windows 휴지통으로 이동.
    반환 {"moved": [경로...], "failed": [경로...]}. 이미 없는 파일은 moved 취급(행 정리 대상)."""
    if sys.platform != "win32":
        return {"moved": [], "failed": list(paths or []), "error": "win_only"}

    moved, failed = [], []
    try:
        SHFILEOPSTRUCTW = _build_struct()
        shell32 = ctypes.windll.shell32
        shell32.SHFileOperationW.argtypes = [ctypes.POINTER(SHFILEOPSTRUCTW)]
        shell32.SHFileOperationW.restype = ctypes.c_int
    except Exception:
        logger.warning("[recycle] SHFileOperationW 준비 실패", exc_info=True)
        return {"moved": [], "failed": list(paths or []), "error": "init_failed"}

    flags = _FOF_ALLOWUNDO | _FOF_NOCONFIRMATION | _FOF_SILENT | _FOF_NOERRORUI
    for p in (paths or []):
        try:
            path = str(Path(p))
            if not Path(path).exists():
                moved.append(p)              # 이미 없음 → 행만 정리하면 됨
                continue
            op = SHFILEOPSTRUCTW()
            op.hwnd = None
            op.wFunc = _FO_DELETE
            op.pFrom = path + "\x00\x00"      # double-null terminated list
            op.pTo = None
            op.fFlags = flags
            rc = shell32.SHFileOperationW(ctypes.byref(op))
            if rc == 0 and not op.fAnyOperationsAborted:
                moved.append(p)
            else:
                failed.append(p)
                logger.warning("[recycle] 이동 실패 rc=%s aborted=%s: %s",
                               rc, bool(op.fAnyOperationsAborted), path)
        except Exception:
            failed.append(p)
            logger.warning("[recycle] 예외: %s", p, exc_info=True)
    return {"moved": moved, "failed": failed}
