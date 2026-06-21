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
    # 🆕 2026-06-22 바탕화면 _필수_ — 많은 사용자(특히 비전문가)가 모든 파일을 바탕화면에만 둠.
    #   설치 직후 바탕화면 사진·문서가 바로 보여야 "설치하자마자 내 자료관" 경험. (FOLDERID_Desktop)
    ("{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}", "Desktop",   "바탕화면"),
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


def _drive_label(root: str):
    """드라이브 볼륨 라벨(예 'BACKUP'). 없으면 None. 배너 표시용."""
    try:
        import ctypes
        buf = ctypes.create_unicode_buffer(261)
        if ctypes.windll.kernel32.GetVolumeInformationW(
                ctypes.c_wchar_p(root), buf, 260, None, None, None, None, 0):
            return buf.value or None
    except Exception:
        pass
    return None


def _count_media_shallow(root: str, cap: int = 5, max_scan: int = 4000) -> int:
    """드라이브에 사진·영상이 있나 _빠른 표본_ 조사. cap개 찾으면 즉시 멈춤, max_scan 엔트리 상한
    (초대형 드라이브 행 방지). 빈/백업전용 드라이브는 0 → 안내 안 띄움."""
    import os as _os
    from backend.hub_scan import IMAGE_EXTS, VIDEO_EXTS
    media = IMAGE_EXTS | VIDEO_EXTS
    found = scanned = 0
    stack = [root]
    while stack and scanned < max_scan and found < cap:
        d = stack.pop()
        try:
            it = _os.scandir(d)
        except OSError:
            continue
        with it:
            for e in it:
                scanned += 1
                if scanned >= max_scan or found >= cap:
                    break
                try:
                    if e.is_dir(follow_symlinks=False):
                        nl = e.name.lower()
                        if nl.startswith(".") or nl in ("$recycle.bin", "system volume information"):
                            continue
                        stack.append(e.path)
                    elif e.is_file(follow_symlinks=False):
                        if _os.path.splitext(e.name)[1].lower() in media:
                            found += 1
                except OSError:
                    continue
    return found


def detect_drive_candidates(index, config) -> list[dict]:
    """🆕 2026-06-17 등록 안내할 외장/데이터 드라이브 후보 목록.
    조건: 마운트됨 + 시스템드라이브(C:) 아님 + _이미 등록된 소스가 그 드라이브에 없음_ +
          사진·영상 있음 + 사용자가 '안 묻기'(볼륨시리얼) 한 드라이브 아님.
    → 최초 실행/외장하드 연결 시 "추가할래요?" 배너의 근거."""
    import os as _os
    import string as _string
    from backend.hub_index import volume_serial_of
    sysdrive = (_os.environ.get("SystemDrive", "C:") or "C:").upper()
    src_roots = []
    try:
        for s in index.get_sources():
            p = s.get("path") or ""
            if p:
                src_roots.append(_os.path.normcase(_os.path.normpath(p)))
    except Exception:
        pass
    declined = set()
    try:
        if config:
            declined = set(config.get("declined_drive_serials", []) or [])
    except Exception:
        pass
    out = []
    for L in _string.ascii_uppercase:
        root = f"{L}:\\"
        if not _os.path.isdir(root) or (L + ":").upper() == sysdrive:
            continue
        rootn = _os.path.normcase(_os.path.normpath(root))
        if any(sr == rootn or sr.startswith(rootn + _os.sep) or sr.startswith(rootn)
               for sr in src_roots):
            continue   # 이 드라이브에 이미 등록된 소스 있음 → 안내 안 함
        serial = volume_serial_of(root)
        if serial and serial in declined:
            continue   # 사용자가 '안 묻기' 한 드라이브
        if _count_media_shallow(root) <= 0:
            continue   # 사진·영상 없음(빈/백업전용)
        out.append({
            "drive": L + ":",
            "root": root,
            "label": _drive_label(root) or (L + ":"),
            "volume_serial": serial,
        })
    return out


def reconcile_drive_letters(index) -> int:
    """🆕 2026-06-17 부팅 시 _스캔 전_ 1회: 외장하드 드라이브 문자 변경 화해.
    - 연결된 소스: 볼륨 일련번호가 비어 있으면 지금 채운다(앞으로 문자 바뀌어도 식별되게).
    - 분리된 소스: 저장된 일련번호와 _같은 일련번호_ 의 드라이브가 _다른 문자_ 로 마운트돼 있으면
      → 같은 외장하드가 다른 문자로 다시 꽂힌 것 → source·items 경로의 드라이브 문자만 교체.
      (id·캐시·미리보기 보존 = 6,000장 재굽기 방지. = 사용자 "같은 외장하드인지 판별".)
    반환 = remap 된 소스 수. 🔴 일련번호 _정확 일치 + 후보 1개_ 일 때만 — 추측 안 함(데이터 안전).
    """
    import os as _os
    import string as _string
    from backend.hub_index import volume_serial_of, drive_root_of

    try:
        srcs = index.get_sources()
    except Exception as e:
        logger.warning("[hub] reconcile: 소스 조회 실패: %s", e)
        return 0

    # 현재 마운트된 드라이브 루트 → 일련번호
    mounted: dict[str, str] = {}
    for L in _string.ascii_uppercase:
        root = f"{L}:\\"
        if _os.path.isdir(root):
            vs = volume_serial_of(root)
            if vs:
                mounted[root.upper()] = vs
    # 이미 어떤 소스가 차지한 드라이브 루트(중복 remap 방지)
    used_roots = {(drive_root_of(s.get("path")) or "").upper() for s in srcs}

    remapped = 0
    for s in srcs:
        path = s.get("path") or ""
        cur_root = drive_root_of(path)
        if not cur_root:
            continue   # UNC/네트워크 등 — 대상 아님
        connected = _os.path.isdir(cur_root)
        serial = s.get("volume_serial")
        if connected:
            # 연결됨 → 일련번호 비었으면 지금 채움
            if not serial:
                vs = volume_serial_of(cur_root)
                if vs:
                    try:
                        index.set_source_volume_serial(s["id"], vs)
                        logger.info("[hub] 볼륨 일련번호 기록: 소스#%s %s → %s", s["id"], cur_root, vs)
                    except Exception:
                        logger.debug("[hub] 일련번호 기록 실패", exc_info=True)
            continue
        # 분리됨 → 같은 일련번호의 _다른 문자_ 드라이브 찾기
        if not serial:
            continue
        candidates = [root for root, vs in mounted.items()
                      if vs == serial and root != cur_root.upper() and root not in used_roots]
        if len(candidates) != 1:
            if len(candidates) > 1:
                logger.warning("[hub] reconcile: 소스#%s 일련번호 %s 와 일치하는 드라이브 %d개 → 모호, 건너뜀",
                               s["id"], serial, len(candidates))
            continue
        new_root = candidates[0]                       # 'E:\\'
        old_drive = _os.path.splitdrive(path)[0]       # 'D:'
        new_drive = _os.path.splitdrive(new_root)[0]   # 'E:'
        try:
            n = index.remap_source_drive(s["id"], old_drive, new_drive)
            used_roots.add(new_root)
            remapped += 1
            logger.info("[hub] 🔁 드라이브 문자 변경 감지 — 같은 외장하드 remap: %s→%s "
                        "(소스#%s, 항목 %d개 경로 갱신, id·캐시·미리보기 보존)",
                        old_drive, new_drive, s["id"], n)
        except Exception as e:
            logger.warning("[hub] reconcile remap 실패 소스#%s (%s→%s): %s",
                           s["id"], old_drive, new_drive, e)
    return remapped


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
