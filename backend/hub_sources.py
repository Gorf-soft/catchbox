"""
backend/hub_sources.py — 허브 출처(source) 등록 로직.

Phase B 첫 칸 (2026-06-01): 받은파일함 + 나와의 채팅을 허브 기본 source 2개로 등록.
   - 백엔드 순수 함수만. API 라우트/프론트 없음 (다음 칸에서).
   - hub_index.add_source 는 멱등(INSERT OR IGNORE) → 매 부팅 호출해도 중복 안 생김.
   - 경로 조립 주의: get_transfer_base("default") 는 _base 루트_(~/Downloads/CatchBox)
     를 줄 수 있음 → "받은파일함" 폴더까지 직접 조립해야 함 (2026-05-31 사고 교훈).
     get_transfer_base("chat") 은 "나와의 채팅" 폴더를 직접 반환.

설계 원칙 (뷰어 철학): source 등록 = "이런 폴더가 있다"는 _기록_. 폴더가 실제로
   존재하는지(외장하드 분리 등)는 _조회 시점_ 에 확인 (여기선 등록만, 존재 검증 X).
"""

from __future__ import annotations

import logging
import os
from pathlib import Path

logger = logging.getLogger("catchbox.hub_sources")


def register_default_sources(index) -> list[dict]:
    """받은파일함 + 나와의 채팅을 허브 source 로 등록 (멱등).

    Args:
        index: HubIndex 인스턴스.
    Returns:
        등록된 source 정보 리스트: [{id, label, path}, ...]
        (멱등이라 이미 있으면 기존 id 그대로 반환)
    """
    # 칸5-S-3 (2026-06-04): _실효 경로_(get_transfer_base = 설정 반영) 를 소스로 등록.
    #   설정에서 받은파일함/채팅 경로를 바꾸면 그 경로가 소스가 됨 (config 주입은 부팅 시 완료).
    #   멱등(add_source INSERT OR IGNORE) → 경로 변경 시 재호출하면 새 경로 소스 추가.
    from backend.mobile_transfer import (
        get_transfer_base,
        DEFAULT_INBOX_FOLDER_NAME,   # "받은파일함"
        DEFAULT_CHAT_FOLDER_NAME,    # "채팅"
    )

    pairs = [
        (str(get_transfer_base("default")), DEFAULT_INBOX_FOLDER_NAME),
        (str(get_transfer_base("chat")),    DEFAULT_CHAT_FOLDER_NAME),
    ]
    valid_paths = {p for p, _ in pairs}
    default_labels = {DEFAULT_INBOX_FOLDER_NAME, DEFAULT_CHAT_FOLDER_NAME}

    # 🔴 기본 폴더(받은파일함/채팅)를 옮겼을 때 옛 경로 소스 처리 (2026-06-07 사용자 결정 개정):
    #   - 옛 폴더가 _아직 존재_(C:\ 등 연결됨) → 삭제 X, _일반 폴더로 강등_(라벨만 변경).
    #     → 항목·썸네일/클립 캐시·EXIF·즐겨찾기·_공유박스 참조_ 전부 보존. id 안 바뀜.
    #     (기본 폴더 변경 = '새 파일 저장 위치만' 바뀜. 옛 사진은 갤러리에 그대로 남음.)
    #   - 옛 폴더가 _사라짐_(외장하드 분리/폴더 삭제) → 기존처럼 제거(정리).
    #   ⚠️ 옛 동작(무조건 remove_source)은 한 번의 폴더 변경으로 캐시·공유박스를 통째로
    #      날려 재생성/파손을 유발 → 폐기.
    try:
        for s in index.get_sources():
            if s.get("label") in default_labels and s.get("path") not in valid_paths:
                old_path = s.get("path") or ""
                if old_path and Path(old_path).is_dir():
                    index.rename_source(s["id"], Path(old_path).name)
                    logger.info("[hub] 기본 폴더 이동 — 옛 경로 _보존(강등)_: %s (%s→일반)",
                                old_path, s.get("label"))
                else:
                    index.remove_source(s["id"])
                    logger.info("[hub] 기본 폴더 이동 — 옛 경로 _사라짐_ 정리: %s (%s)",
                                old_path, s.get("label"))
    except Exception as e:
        logger.warning("[hub] 기본 소스 이동 처리 실패: %s", e)

    registered = []
    for folder, label in pairs:
        try:
            sid = index.add_source(folder, label)
            # 예전에 강등됐던 폴더를 다시 기본으로 지정한 경우 라벨 복원(add_source=INSERT OR IGNORE).
            try: index.rename_source(sid, label)
            except Exception: pass
            registered.append({"id": sid, "label": label, "path": folder})
            logger.info("[hub] default source #%s %s: %s", sid, label, folder)
        except Exception as e:
            logger.warning("[hub] %s source 등록 실패: %s", label, e)

    return registered


# ── 🆕 윈도우 기본 라이브러리 자동 등록 (2026-06-16) ──────────────────
# 설치 직후 허브가 비어 QR 만 있던 문제 → 사진/동영상/음악/문서 폴더를 _첫 실행 1회_ 소스로
# 등록(참조만, 복사·이동 0). 부팅 스캔이 메타만 인덱싱 → "설치하자마자 내 사진관" = 구글포토 경험.
# 🔴 C:\ 통째 스캔 절대 X — 알려진 라이브러리 폴더만. 존재+비어있지 않은 것만. 사용자가 지우면
#    재추가 안 함(config 플래그 1회성 = 사용자 의사 존중).
_KNOWN_FOLDERS = [
    ("{33E28130-4E1E-4676-835A-98395C3BC3BB}", "Pictures",  "사진"),
    ("{18989B1D-99B5-455B-841C-AB7C74E4DDFC}", "Videos",    "동영상"),
    ("{4BD8D571-6D19-48D3-BE97-422220080E43}", "Music",     "음악"),
    ("{FDD39AD0-238F-46AF-ADB4-6C85480369C7}", "Documents", "문서"),
]


def _win_known_folder(folderid_guid: str):
    """Windows '알려진 폴더' 실제 경로(D:\\ 등으로 이동된 라이브러리도 정확). 실패 시 None."""
    try:
        import ctypes
        from ctypes import wintypes, windll, byref, c_wchar_p

        class GUID(ctypes.Structure):
            _fields_ = [("Data1", wintypes.DWORD), ("Data2", wintypes.WORD),
                        ("Data3", wintypes.WORD), ("Data4", ctypes.c_ubyte * 8)]

        guid = GUID()
        if windll.ole32.CLSIDFromString(folderid_guid, byref(guid)) != 0:
            return None
        ptr = c_wchar_p()
        if windll.shell32.SHGetKnownFolderPath(byref(guid), 0, None, byref(ptr)) != 0:
            return None
        path = ptr.value
        windll.ole32.CoTaskMemFree(ptr)
        return path
    except Exception:
        return None


def _has_any_entry(path: str) -> bool:
    """폴더에 항목이 하나라도 있나 — 빈 폴더는 소스로 안 넣어 클러터 방지."""
    try:
        with os.scandir(path) as it:
            return next(it, None) is not None
    except OSError:
        return False


def seed_library_sources(index, config) -> list[dict]:
    """설치 직후 1회: 윈도우 기본 라이브러리(사진/동영상/음악/문서)를 허브 소스로 등록(참조만).
    부팅 스캔이 메타만 인덱싱 → 설치 즉시 '내 사진'이 보임. 사용자가 지운 폴더는 재추가 안 함.
    """
    if config is None or config.get("default_libraries_seeded", False):
        return []   # 이미 1회 완료 → 사용자 의사 존중(지운 것 재추가 X)

    home = Path.home()
    registered = []
    for guid, en_name, ko_label in _KNOWN_FOLDERS:
        path = _win_known_folder(guid) or str(home / en_name)
        try:
            if not Path(path).is_dir() or not _has_any_entry(path):
                continue                                    # 없거나 빈 폴더 = 건너뜀
            sid = index.add_source(path, ko_label)          # 경로 등록만(복사 X)
            try: index.rename_source(sid, ko_label)
            except Exception: pass
            registered.append({"id": sid, "label": ko_label, "path": path})
            logger.info("[hub] 기본 라이브러리 소스 #%s %s: %s", sid, ko_label, path)
        except Exception as e:
            logger.warning("[hub] 라이브러리 %s 등록 실패: %s", ko_label, e)

    try:
        config.set("default_libraries_seeded", True)        # 1회성 마킹(재추가 방지)
    except Exception:
        pass
    return registered
