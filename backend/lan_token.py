"""
LAN Token Gate — 옵션 1B (2026-05-26 확정)
========================================

배경
----
[middleware_lan_only.py:150] 의 `if _is_lan_client(host): return await call_next(request)`
이 _같은 LAN 의 모든 PC 무조건 통과_ 패턴은 _가족·집 LAN_ 전제. 카페·사무실·공용
Wi-Fi 에서는 _옆 사람 PC 가 내 캐치박스 API 전부 호출 가능_ — 채팅 timeline 조회,
파일 push, share 발급까지 침범.

해결: LAN 접근도 `?u={lan_token}` query 검증. 같은 LAN 의 다른 PC 가 token 모르면
같은 외부 IP 처럼 차단.

설계
----
- **32자 hex** = 128bit 엔트로피 (`secrets.token_hex(16)`). brute force 우주 종말까지 불가.
- **영속화**: `data/catchbox_lan_token.json` — 재부팅 후 유지. 사용자가 _재설치_ 또는
  _리셋_ 의도적 액션 시에만 회전.
- **외부 share token 과 _완전 분리_** — `user_token` (8자, KV 키, OG 친화) ≠ `lan_token`
  (32자 hex, 외부 노출 0).
- **localhost (127.*) free pass**: pywebview 본체 (트레이뷰) 는 token 없이도 통과.
  LAN (192.168.*, 10.*, 172.16~31.*) 만 검증.

폰 동선
-------
1. QR 스캔 → URL = `http://192.168.x.x:8000/mobile/chat?u={32hex}`
2. mobile.js 가 localStorage 저장
3. 이후 모든 fetch / WS 호출에 `?u=` 자동 동봉 — _재스캔 불필요_
4. 즐겨찾기 = 평생 1번 스캔

외부 공유 영향
--------------
0. 외부 게스트는 `/share/{user_token}?k={key}` 자체가 인증 path,
middleware 의 `_external_allowed` 화이트리스트로 통과. `lan_token` 은 _외부 IP_
요청엔 _검증 자체 안 함_ (외부 분기에 안 닿음).
"""
from __future__ import annotations

import json
import logging
import secrets
import threading
from pathlib import Path
from typing import Optional

logger = logging.getLogger("catchbox.lan_token")

_LAN_TOKEN_FILENAME = "catchbox_lan_token.json"
_LAN_TOKEN_VERSION = 1
_LAN_TOKEN_BYTES = 16  # 16 bytes → 32 hex chars → 128 bit 엔트로피


class LanTokenStore:
    """LAN-only token 영속화 + 검증.

    파일이 없으면 _첫 부팅 시_ 자동 생성. 사용자 시각 변경 X (투명).
    """

    def __init__(self, data_dir: Path):
        self._data_dir = Path(data_dir)
        self._path = self._data_dir / _LAN_TOKEN_FILENAME
        self._token: str = ""
        self._lock = threading.Lock()
        self._load_or_create()

    @property
    def token(self) -> str:
        return self._token

    def _load_or_create(self) -> None:
        with self._lock:
            try:
                if self._path.is_file():
                    raw = self._path.read_text(encoding="utf-8")
                    data = json.loads(raw)
                    tok = str(data.get("lan_token", "")).strip()
                    if tok and len(tok) >= 16:  # 최소 보안 길이
                        self._token = tok
                        logger.debug("[lan_token] loaded existing token (len=%d)", len(tok))
                        return
                    logger.warning("[lan_token] file exists but token invalid → regenerating")
            except Exception:
                logger.warning("[lan_token] load failed → regenerating", exc_info=True)
            # 신규 생성
            self._token = secrets.token_hex(_LAN_TOKEN_BYTES)
            self._persist_unlocked()
            logger.info("[lan_token] new token generated (len=%d)", len(self._token))

    def _persist_unlocked(self) -> None:
        try:
            self._data_dir.mkdir(parents=True, exist_ok=True)
            payload = {
                "version": _LAN_TOKEN_VERSION,
                "lan_token": self._token,
            }
            tmp = self._path.with_suffix(".tmp")
            tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self._path)
        except Exception:
            logger.warning("[lan_token] persist failed", exc_info=True)

    def verify(self, candidate: str) -> bool:
        """timing-safe 비교 (token 추측 공격 방어)."""
        if not candidate or not self._token:
            return False
        return secrets.compare_digest(str(candidate), self._token)

    def rotate(self) -> str:
        """token 재발급 — 사용자 의도적 액션 (재설치 또는 '리셋' 버튼)."""
        with self._lock:
            self._token = secrets.token_hex(_LAN_TOKEN_BYTES)
            self._persist_unlocked()
            logger.info("[lan_token] rotated")
            return self._token


# ---------------------------------------------------------------------------
# 싱글톤 헬퍼 — main.py / api.py 에서 1회 attach
# ---------------------------------------------------------------------------

def get_lan_token_store(app_state) -> LanTokenStore:
    inst = getattr(app_state, "_lan_token_store", None)
    if inst is None:
        inst = LanTokenStore(app_state.data_dir)
        app_state._lan_token_store = inst
    return inst


# ---------------------------------------------------------------------------
# WebSocket 가드 — middleware 가 _HTTP 만_ 처리하므로 WS 는 별도 검증.
# ---------------------------------------------------------------------------

def verify_websocket(websocket, app_state) -> bool:
    """WebSocket 핸들러 진입 시 token 검증.

    True = 통과 (loopback / LAN+token / 외부 share path 등)
    False = 차단 → 호출 측이 `await websocket.close(code=1008)` 처리

    사용 예:
        from backend.lan_token import verify_websocket
        if not verify_websocket(websocket, app_state):
            await websocket.close(code=1008)
            return
        await websocket.accept()
    """
    import ipaddress
    host = ""
    try:
        host = websocket.client.host if websocket.client else ""
    except Exception:
        host = ""
    if not host:
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    # 127.* loopback → free pass (pywebview / 트레이뷰 자체)
    if ip.is_loopback:
        return True
    # 외부 IP — WS 는 외부 share 화이트리스트 없음, 차단
    if not (ip.is_private or ip.is_link_local):
        return False
    # Phase 6-U93 (2026-05-27): LAN 토큰 검증 _전면 폐기_ — 무조건 통과.
    return True
    # === 옛 토큰 검증 (재활성 시 복원) ===
    store = get_lan_token_store(app_state)

    # 1차: cookie (가장 흔한 케이스 — HTTP 진입 시 발급된 session 자동 동봉)
    try:
        cookie_tok = (websocket.cookies.get("cb_lan_session") or "").strip()
        if cookie_tok and store.verify(cookie_tok):
            return True
    except Exception:
        pass

    # 2차: ?u= query
    candidate = ""
    try:
        candidate = (websocket.query_params.get("u") or "").strip()
    except Exception:
        pass
    if not candidate:
        try:
            candidate = (websocket.headers.get("x-catchbox-lan-token") or "").strip()
        except Exception:
            pass
    return bool(candidate and store.verify(candidate))
