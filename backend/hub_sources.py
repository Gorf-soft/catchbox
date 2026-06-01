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
    # 경로는 _default_base() 로 부모만 얻어 폴더명을 직접 조립한다.
    #   이유: get_transfer_base() 는 _CONFIG 주입 여부에 따라 동작이 갈림
    #     (config 없으면 chat 도 base 루트를 반환 → "나와의 채팅" 못 찾음, 2026-06-01 확인).
    #   기본 2폴더는 항상 ~/Downloads/CatchBox 아래 고정 폴더명이므로 직접 조립이
    #   config 유무와 무관하게 _항상 정확_. (사용자 지정 경로는 다음 칸에서 별도 처리.)
    from backend.mobile_transfer import (
        _default_base,
        DEFAULT_INBOX_FOLDER_NAME,   # "받은파일함"
        DEFAULT_CHAT_FOLDER_NAME,    # "나와의 채팅"
    )

    base = Path(_default_base())
    registered = []

    for folder_name in (DEFAULT_INBOX_FOLDER_NAME, DEFAULT_CHAT_FOLDER_NAME):
        try:
            folder = base / folder_name
            sid = index.add_source(str(folder), folder_name)
            registered.append({"id": sid, "label": folder_name, "path": str(folder)})
            logger.info("[hub] default source #%s %s: %s", sid, folder_name, folder)
        except Exception as e:
            logger.warning("[hub] %s source 등록 실패: %s", folder_name, e)

    return registered
