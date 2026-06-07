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
