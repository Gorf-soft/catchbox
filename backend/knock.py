"""
CatchBox V5 — Knock (OTP) Manager

Phase 9 (2026-04-26)
====================
게스트가 link.require_otp=True 링크 접속 시:
  1) 게스트 → POST /api/v5/knock/request — knock_id 발급, pending 큐 등록
  2) PC: 메인 WS broadcast 로 type=knock_request 수신 → 캐치박스 창에 다이얼로그
  3) 사용자 [허용]/[거부] → POST /api/v5/knock/decide
  4) 게스트의 long-poll (GET /api/v5/knock/status) 가 응답 받음 → 결과 처리
  5) 60초 안에 응답 없으면 자동 거부

전제
----
- 게스트 페이지(share_otp_wait.html) 는 long-poll 모델 (단순함, WS 없음).
- PC 측은 기존 메인 WS (`/ws/progress`) 로 broadcast — 프론트 V4.Knock 이 다이얼로그.
- in-memory store (재시작시 모든 pending 노크 폐기 — 게스트는 다시 시도)

상태 머신
---------
pending → approved   (PC 사용자가 허용)
       → denied      (PC 사용자가 거부 또는 timeout)
"""

from __future__ import annotations

import asyncio
import logging
import secrets
import time
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger("catchbox.knock")


# 노크 자동 거부 timeout (초)
# 노크 자동 거부 timeout (초)
# v5.1 (2026-04-26): 60s → 300s. 사용자가 자리 비웠다 돌아올 시간 확보.
_KNOCK_TIMEOUT = 300.0
# pending knock 최대 보관 (메모리 누수 방지)
_MAX_PENDING = 100


@dataclass
class KnockRequest:
    knock_id: str
    access_key: str
    guest_ip: str
    created_at: float
    status: str = "pending"          # pending | approved | denied
    decided_at: Optional[float] = None
    # asyncio Event — long-poll 깨우기 위한 신호
    _event: asyncio.Event = field(default_factory=asyncio.Event)


class KnockManager:
    """노크 요청 풀. asyncio 친화적 (Event 사용).

    호출 패턴:
      mgr = get_knock_manager(app_state)
      knock_id = mgr.create(access_key, guest_ip)
      # ... 게스트 long-poll ...
      result = await mgr.wait(knock_id, timeout=60)  # "approved" | "denied"
      # ... PC 사용자 응답 ...
      mgr.decide(knock_id, "approved")
    """

    def __init__(self):
        self._pending: dict[str, KnockRequest] = {}
        self._lock = asyncio.Lock()

    def _gen_id(self) -> str:
        return secrets.token_urlsafe(8)

    async def create(self, access_key: str, guest_ip: str) -> str:
        """새 노크 요청 등록. knock_id 반환.

        용량 초과 시 가장 오래된 pending 자동 거부 (LRU).
        """
        async with self._lock:
            # 용량 정리
            if len(self._pending) >= _MAX_PENDING:
                oldest = sorted(self._pending.values(), key=lambda r: r.created_at)
                if oldest:
                    self._reject_locked(oldest[0].knock_id, reason="evicted")

            knock_id = self._gen_id()
            tries = 0
            while knock_id in self._pending and tries < 5:
                knock_id = self._gen_id()
                tries += 1

            req = KnockRequest(
                knock_id=knock_id,
                access_key=access_key,
                guest_ip=guest_ip,
                created_at=time.time(),
            )
            self._pending[knock_id] = req
        logger.info(
            "[knock] created: id=%s key=%s guest_ip=%s",
            knock_id, access_key, guest_ip,
        )
        return knock_id

    def get(self, knock_id: str) -> Optional[KnockRequest]:
        return self._pending.get(knock_id)

    async def wait(self, knock_id: str, timeout: float = _KNOCK_TIMEOUT) -> str:
        """게스트 long-poll — 결정 또는 timeout 까지 대기.

        Returns: "approved" | "denied" | "timeout" | "not_found"
        """
        req = self._pending.get(knock_id)
        if req is None:
            return "not_found"
        if req.status != "pending":
            return req.status
        try:
            await asyncio.wait_for(req._event.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            # 자동 거부
            await self._timeout(knock_id)
            return "denied"

        return req.status

    def decide(self, knock_id: str, decision: str) -> bool:
        """PC 측 결정 적용. decision: "approved" | "denied". 성공시 True."""
        if decision not in ("approved", "denied"):
            return False
        req = self._pending.get(knock_id)
        if req is None or req.status != "pending":
            return False
        req.status = decision
        req.decided_at = time.time()
        req._event.set()
        logger.info("[knock] decided: id=%s → %s", knock_id, decision)
        return True

    async def _timeout(self, knock_id: str) -> None:
        async with self._lock:
            req = self._pending.get(knock_id)
            if req is None or req.status != "pending":
                return
            req.status = "denied"
            req.decided_at = time.time()
            req._event.set()
        logger.info("[knock] timeout → denied: id=%s", knock_id)

    def _reject_locked(self, knock_id: str, reason: str = "") -> None:
        """lock 보유 상태에서 강제 거부. 큐 용량 정리용."""
        req = self._pending.get(knock_id)
        if req is None:
            return
        if req.status == "pending":
            req.status = "denied"
            req.decided_at = time.time()
            req._event.set()
        del self._pending[knock_id]
        logger.debug("[knock] rejected: id=%s reason=%s", knock_id, reason)

    async def cleanup_stale(self) -> int:
        """완료된지 5분 지난 노크 제거 (메모리 청소). 백그라운드 호출."""
        now = time.time()
        removed = 0
        async with self._lock:
            stale_ids = [
                kid for kid, req in self._pending.items()
                if req.decided_at is not None and (now - req.decided_at) > 300
            ]
            for kid in stale_ids:
                del self._pending[kid]
                removed += 1
        return removed


# 싱글톤
def get_knock_manager(app_state) -> KnockManager:
    mgr = getattr(app_state, "_knock_mgr", None)
    if mgr is None:
        mgr = KnockManager()
        app_state._knock_mgr = mgr
    return mgr
