"""
Cloudflare Workers KV 동기화 클라이언트 + 매니저.

Stage 6-SYNC (2026-04-20)
-------------------------
CatchBox 의 공유 토큰 생성/삭제 이벤트를 Cloudflare Workers KV
네임스페이스 `TOKEN_IP_MAP` 에 실시간 동기화한다. 그러면
`catchbox.co.kr/album/{token}` Worker 가 KV 를 조회해서 집 PC 공인 IP 로
라우팅할 수 있다.

설정 (backend.config.ConfigManager):
  cloudflare_account_id         : Cloudflare 계정 ID
  cloudflare_namespace_id       : TOKEN_IP_MAP 네임스페이스 ID
  cloudflare_api_token          : API 토큰 (Workers KV write 권한)
  cloudflare_sync_enabled       : bool (기본 False — 사용자가 켜야 활성)

환경변수 오버라이드 (있으면 우선):
  CATCHBOX_CF_API_TOKEN

이 모듈은 "best-effort" 동기화만 수행한다. KV 호출 실패가 공유 생성/
삭제 로컬 로직을 막지 않도록 호출측에서 예외 swallow 필수.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote

import httpx


logger = logging.getLogger("catchbox.cloudflare_kv")

_API_BASE = "https://api.cloudflare.com/client/v4"
_DEFAULT_TIMEOUT = 5.0

# 토큰 문자열 검증 — Worker 의 TOKEN_PATTERN 과 동일 규칙
_TOKEN_RE = re.compile(r"^[A-Za-z0-9_\-]{4,64}$")

# origin 포맷 검증 — "host" 또는 "host:port", 외부 base URL 에서 추출
_ORIGIN_RE = re.compile(r"^[A-Za-z0-9\.\-]+(?::\d+)?$")

# 2026-05-11 PR-3: KV 값 스키마 버전. Worker 는 v1 (평문) 과 v2 (JSON) 둘 다 호환.
_KV_VALUE_SCHEMA_VERSION = 2


def _build_kv_value(origin: str, box_meta: Optional[Dict[str, Any]] = None) -> str:
    """KV 에 저장할 JSON 문자열 생성 (스키마 v2).

    구조:
        {
          "v": 2,
          "origin": "1.2.3.4:8000",
          "door_password_hash": "pbkdf2$..." | null,
          "cloud_urls": [{ id, name, url, icon, created_at }, ...]
        }

    Worker (PR-5) 가 이 JSON 을 파싱하여:
      - origin 으로 PC IP redirect 시도
      - PC OFF 시 box 메인 페이지 응답
      - door_password_hash 로 도어락 검증
      - cloud_urls 로 외부 클라우드 타일 렌더

    호환: 옛 평문 KV 값(예: "1.2.3.4:8000") 도 Worker 가 try-JSON.parse →
    실패시 origin-only 로 fallback.
    """
    box = box_meta or {}
    # Phase 5-R19 (2026-05-23): cloud_urls 를 KV value 에서 _제외_.
    #   사용자 도메인 박스 홈 페이지가 _단일 catchbox.co.kr/offline_ 으로 통합되어
    #   Worker 가 cloud_urls 를 안 읽음. data 자체는 share_store_v5 에 보존
    #   (Phase 2 프리미엄 기능 — 폐쇄형 SNS / 나만의 캐치박스 / 아이디 선점용).
    payload: Dict[str, Any] = {
        "v": _KV_VALUE_SCHEMA_VERSION,
        "origin": origin or "",
        "door_password_hash": box.get("door_password_hash"),
    }
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))


def _get_box_meta(app_state) -> Dict[str, Any]:
    """ShareStoreV5 에서 KV 동기화용 box meta 추출. 없으면 빈 dict."""
    store = getattr(app_state, "_share_v5", None)
    if store is None:
        return {}
    try:
        return store.get_box_meta_kv()
    except Exception:
        logger.debug("[CF sync] get_box_meta_kv failed", exc_info=True)
        return {}


@dataclass
class CloudflareCreds:
    """Cloudflare 인증 4요소. 유효성 확인 후에만 생성."""
    account_id: str
    namespace_id: str
    api_token: str
    enabled: bool = True


class CloudflareKV:
    """KV 호출 클라이언트.

    2026-05-17 (Proxy 모델 도입):
      Cloudflare API 직접 호출 → catchbox Worker /api/register 호출로 전환.
      PC 측에 API 토큰 불필요. register_secret (PC 자체 생성) 만으로 인증.

    2026-05-28 (v1 단일 도메인 재설계):
      옛 *.catchbox.co.kr 와일드카드 폐기 → catchbox.co.kr 단일 도메인.
      봇 트래픽 차단 (CT log trigger 없음) + URL 형식 catchbox.co.kr/album/{token}?k={key}.
      신규: OG meta API 추가 (공유링크 미리보기용 KV PUT).

    인터페이스 시그니처는 그대로 유지 — 호출자 코드 변경 X. 단:
      · creds 매개변수: deprecated. 받지만 사용 안 함 (placeholder).
      · list_keys / admin 작업: Proxy 모드에서 권한 없음 → 빈 결과 반환.
    """

    # 2026-05-28 단일 도메인 (옛 https://{token}.catchbox.co.kr → https://catchbox.co.kr)
    WORKER_BASE = "https://catchbox.co.kr"
    REGISTER_URL = WORKER_BASE + "/api/register"
    OG_META_URL_TEMPLATE = WORKER_BASE + "/api/og-meta/{token}/{key}"

    def __init__(
        self,
        creds: Optional["CloudflareCreds"] = None,
        *,
        timeout: float = _DEFAULT_TIMEOUT,
        app_state=None,
    ):
        # creds 는 더 이상 의미 없음 — 옛 인터페이스 호환만.
        self.creds = creds
        self._timeout = timeout
        self._app_state = app_state

    def _get_register_secret(self) -> Optional[str]:
        """share_store_v5 에서 register_secret 자가 생성/조회."""
        if self._app_state is None:
            return None
        store = getattr(self._app_state, "_share_v5", None)
        if store is None:
            return None
        try:
            return store.get_or_create_register_secret()
        except Exception:
            logger.debug("[CF KV] register_secret fetch failed", exc_info=True)
            return None

    async def put(self, token: str, value: str) -> bool:
        """Worker POST /api/register 로 KV 갱신.

        value: _build_kv_value() 가 만든 JSON 문자열 (origin + box meta).
        Worker (v1) 가 받는 필드: {token, origin, secret}.
        2026-05-28: door_password_hash / cloud_urls 는 v1 Worker 가 안 받음
                    (PC backend 의 share_files.html 이 직접 검증).
        """
        if not _TOKEN_RE.match(token):
            logger.warning("[CF KV] put: invalid token %r", token)
            return False
        if not isinstance(value, str) or not value:
            logger.warning("[CF KV] put: empty/non-string value for %s", token)
            return False
        secret = self._get_register_secret()
        if not secret:
            logger.warning("[CF KV] put skipped: no register_secret available (token=%s)", token)
            return False

        # value (JSON v2) → dict. 옛 평문 origin 도 호환.
        try:
            value_dict = json.loads(value) if value.strip().startswith("{") else {"origin": value.strip()}
        except json.JSONDecodeError:
            value_dict = {"origin": value.strip()}

        origin = str(value_dict.get("origin") or "").strip()
        if not origin:
            logger.warning("[CF KV] put: empty origin for %s", token)
            return False

        # v1 Worker payload: {token, origin, secret}
        payload = {
            "token": token.lower(),
            "origin": origin,
            "secret": secret,
        }

        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                r = await client.post(self.REGISTER_URL, json=payload)
            if r.status_code == 200:
                try:
                    js = r.json()
                except Exception:
                    js = {}
                if js.get("ok"):
                    logger.info("[CF KV] proxy put OK: %s -> origin=%s", token, origin)
                    return True
            logger.warning(
                "[CF KV] proxy put failed: token=%s status=%d body=%s",
                token, r.status_code, r.text[:200],
            )
            return False
        except Exception as e:
            logger.warning("[CF KV] proxy put exception for %s: %s", token, e)
            return False

    async def delete(self, token: str) -> bool:
        """Worker DELETE /api/register/{token} — KV entry 자체 삭제.

        2026-05-28 (v1): KV value 통째 삭제 (옛 cloud_urls 보존 흐름 폐기).
        다음 사용자 /album/{token} 접속 시 'PC 꺼져있어요' 응답.
        """
        if not _TOKEN_RE.match(token):
            logger.warning("[CF KV] delete: invalid token %r", token)
            return False
        secret = self._get_register_secret()
        if not secret:
            logger.warning("[CF KV] delete skipped: no register_secret available (token=%s)", token)
            return False
        payload = {"secret": secret}
        url = f"{self.WORKER_BASE}/api/register/{token.lower()}"
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                r = await client.request("DELETE", url, json=payload)
            if r.status_code == 200:
                logger.info("[CF KV] proxy delete OK: %s", token)
                return True
            logger.warning(
                "[CF KV] proxy delete failed: token=%s status=%d body=%s",
                token, r.status_code, r.text[:200],
            )
            return False
        except Exception as e:
            logger.warning("[CF KV] proxy delete exception for %s: %s", token, e)
            return False

    # ────────────────────────────────────────────────────────────────────
    # OG meta API (v1 신규, 2026-05-28)
    # 공유링크 발급/삭제 시 Worker KV OG_META 동기화.
    # 카톡 봇이 미리보기 fetch 시 Worker 가 정적 OG HTML 응답 → PC fetch 0.
    # ────────────────────────────────────────────────────────────────────

    async def put_og_meta(
        self, token: str, key: str, meta: Dict[str, Any]
    ) -> bool:
        """공유링크별 OG meta KV PUT.

        meta: {folder, count, size_mb, type} — Worker 가 카톡 미리보기 응답에 사용.
        """
        if not _TOKEN_RE.match(token):
            return False
        if not key or len(key) > 64:
            return False
        secret = self._get_register_secret()
        if not secret:
            return False
        payload = {**meta, "secret": secret}
        url = self.OG_META_URL_TEMPLATE.format(token=token.lower(), key=key)
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                r = await client.put(url, json=payload)
            if r.status_code == 200:
                logger.info(
                    "[CF KV] og-meta PUT OK: %s/%s folder=%r", token, key, meta.get("folder")
                )
                return True
            logger.warning(
                "[CF KV] og-meta PUT failed: %s/%s status=%d body=%s",
                token, key, r.status_code, r.text[:200],
            )
            return False
        except Exception as e:
            logger.warning("[CF KV] og-meta PUT exception for %s/%s: %s", token, key, e)
            return False

    async def delete_og_meta(self, token: str, key: str) -> bool:
        """공유링크 삭제 시 OG meta 정리."""
        if not _TOKEN_RE.match(token):
            return False
        if not key or len(key) > 64:
            return False
        secret = self._get_register_secret()
        if not secret:
            return False
        payload = {"secret": secret}
        url = self.OG_META_URL_TEMPLATE.format(token=token.lower(), key=key)
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                r = await client.request("DELETE", url, json=payload)
            if r.status_code == 200:
                logger.info("[CF KV] og-meta DELETE OK: %s/%s", token, key)
                return True
            logger.warning(
                "[CF KV] og-meta DELETE failed: %s/%s status=%d",
                token, key, r.status_code,
            )
            return False
        except Exception as e:
            logger.warning("[CF KV] og-meta DELETE exception for %s/%s: %s", token, key, e)
            return False

    async def list_keys(self) -> List[str]:
        """Proxy 모드 — admin API 권한 없음. 빈 리스트 반환.

        호출자 (e.g. migrate_kv_to_v5 의 정리 루프) 가 _빈 리스트_ 받으면
        삭제 대상 없는 것으로 처리하고 put 만 진행. V5 단순화에 부합.
        """
        return []

    async def test_connection(self) -> Dict[str, Any]:
        """Proxy 모드 — Worker alive 확인으로 대체."""
        try:
            async with httpx.AsyncClient(timeout=self._timeout) as client:
                r = await client.get("https://catchbox.co.kr/")
            if r.status_code < 500:
                return {"ok": True, "status": r.status_code, "key_count": 0, "mode": "proxy"}
            return {"ok": False, "status": r.status_code, "mode": "proxy"}
        except Exception as e:
            return {"ok": False, "status": None, "error": str(e), "mode": "proxy"}


# ---------------------------------------------------------------------------
# Sync Manager — 이벤트 ↔ KV 호출 orchestration
# ---------------------------------------------------------------------------

def _extract_origin_from_url(url: Optional[str]) -> Optional[str]:
    """직결 외부 URL ('http://175.207.47.120:8000') 에서 'host:port' 만 추출.

    None / 빈값 / 잘못된 포맷 → None.
    """
    if not url:
        return None
    # scheme 제거
    s = url.strip()
    for prefix in ("https://", "http://"):
        if s.lower().startswith(prefix):
            s = s[len(prefix):]
            break
    # 경로 제거 (첫 '/' 이후 버림)
    s = s.split("/", 1)[0].strip()
    if not _ORIGIN_RE.match(s):
        return None
    return s


def _load_creds(app_state) -> Optional[CloudflareCreds]:
    """2026-05-17 (Proxy 모드 재정의):

    Proxy 모델에선 Cloudflare API token 이 _PC 측에 필요 없음_.
    Worker (catchbox-router) 가 KV 바인딩으로 직접 KV 쓰기 처리.

    이 함수는 옛 인터페이스 호환용 — 사용자가 명시적으로
    cloudflare_sync_enabled=False 로 끄지 않은 한 placeholder creds 반환.
    실제 sync 활성 여부 결정만 담당.

    옛 cloudflare_account_id / namespace_id / api_token 필드는 무시.
    """
    cfg = getattr(app_state, "config", None)
    if cfg is not None and cfg.get("cloudflare_sync_enabled") is False:
        return None
    # 사용 안 하는 placeholder. CloudflareKV 내부에선 참조 안 함.
    return CloudflareCreds(
        account_id="proxy",
        namespace_id="proxy",
        api_token="proxy",
    )


def _get_external_origin(app_state) -> Optional[str]:
    """현재 외부 직결 URL 에서 'host:port' 추출.

    v4.11.5 (2026-04-23): 수동 override 저장은 host 만. port 는 언제나 현재
      런타임 값(`app_state.port`) 을 동적으로 결합.
      → 사용자가 앱 포트를 변경했을 때 override 재저장 없이 자동 반영.
      → 기존 "host:port" 포맷으로 저장된 값은 자동으로 host 부분만 추출.
    """
    try:
        override = (app_state.config.get("direct_external_override", "") or "").strip() \
                   if getattr(app_state, "config", None) else ""
        if override:
            # host 만 분리 — "host:port", "http://host:port", "host" 모두 수용
            raw = override
            if raw.startswith(("http://", "https://")):
                from urllib.parse import urlparse
                raw = (urlparse(raw).hostname or "").strip()
            elif ":" in raw:
                raw = raw.split(":", 1)[0].strip()
            host = raw
            port = int(getattr(app_state, "port", 0) or 0)
            if host and port:
                return f"{host}:{port}"
    except Exception:
        pass
    url = getattr(app_state, "direct_external_base_url", None)
    return _extract_origin_from_url(url)


def _get_active_shares(app_state) -> List[Any]:
    """현재 enabled=True 인 모든 공유 객체 리스트."""
    mgr = getattr(app_state, "_catchbox", None)
    if mgr is None:
        return []
    try:
        return [s for s in mgr.shares.list() if getattr(s, "enabled", False)]
    except Exception:
        logger.debug("[CF sync] list active shares failed", exc_info=True)
        return []


# ---------------------------------------------------------------------------
# v4.11.11 (2026-04-25): KV 쓰기 dedup 캐시 (P1 최적화)
# ---------------------------------------------------------------------------
# 목적: 같은 (token, origin) 페어를 반복 PUT 하면 매번 1 write 가 KV 일일
#   한도 (1k/day) 에서 차감됨. 토글 ON/OFF 핑퐁이 가장 큰 누수 패턴.
#   메모리 + 디스크에 (token → 마지막 push 한 origin) 을 들고 있다가, 같은 값
#   재push 시 client.put 호출 자체를 건너뛴다.
# 디스크 영속화 위치: data/cf_kv_state.json
# 형식:
#   {
#     "version": 1,
#     "pushed": { "<token>": "<origin>" }
#   }
# 동시성: 파일 I/O 는 self._lock 으로 직렬화. KV 호출 자체는 비동기 OK.
# ---------------------------------------------------------------------------

class _DedupState:
    """token → last-pushed-origin 매핑. 디스크에 best-effort 저장."""

    def __init__(self, app_state):
        self._lock = threading.Lock()
        self._pushed: Dict[str, str] = {}
        self._file: Optional[Path] = None
        try:
            data_dir = getattr(app_state, "data_dir", None) or "data"
            p = Path(data_dir) / "cf_kv_state.json"
            self._file = p
            if p.is_file():
                raw = json.loads(p.read_text(encoding="utf-8"))
                pushed = raw.get("pushed") if isinstance(raw, dict) else None
                if isinstance(pushed, dict):
                    self._pushed = {
                        str(k): str(v) for k, v in pushed.items()
                        if isinstance(k, str) and isinstance(v, str)
                    }
                logger.debug("[CF sync] dedup state loaded: %d entries", len(self._pushed))
        except (OSError, json.JSONDecodeError, TypeError) as e:
            logger.debug("[CF sync] dedup state load failed: %s", e)
            self._pushed = {}

    def _save_locked(self) -> None:
        if not self._file:
            return
        try:
            self._file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._file.with_suffix(".json.tmp")
            tmp.write_text(
                json.dumps(
                    {"version": 1, "pushed": self._pushed},
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            tmp.replace(self._file)
        except OSError as e:
            logger.debug("[CF sync] dedup state save failed: %s", e)

    def get(self, token: str) -> Optional[str]:
        with self._lock:
            return self._pushed.get(token)

    def has(self, token: str) -> bool:
        with self._lock:
            return token in self._pushed

    def set(self, token: str, origin: str) -> None:
        with self._lock:
            if self._pushed.get(token) == origin:
                return
            self._pushed[token] = origin
            self._save_locked()

    def remove(self, token: str) -> None:
        with self._lock:
            if token in self._pushed:
                del self._pushed[token]
                self._save_locked()

    def snapshot(self) -> Dict[str, str]:
        with self._lock:
            return dict(self._pushed)


class KVSyncManager:
    """앱 수명주기에 붙는 싱글톤 — 공유 이벤트 시 KV 호출.

    모든 공개 메서드는 best-effort. 실패해도 예외를 호출자에게 전파하지
    않는다 (로컬 공유 로직은 항상 성공해야 함).
    """

    def __init__(self, app_state):
        self._app_state = app_state
        self._client: Optional[CloudflareKV] = None
        self._last_origin: Optional[str] = None
        self._dedup = _DedupState(app_state)
        self._migrated_file_shares = False  # 1회만 실행

    # ---- setup ----

    def _client_or_none(self) -> Optional[CloudflareKV]:
        """매 요청 전에 client 가용성 확인. Sync 비활성이면 None.

        2026-05-17 (Proxy 모드): creds 자체는 placeholder. 핵심은
        CloudflareKV 가 _app_state_ 를 통해 register_secret 을 가져올 수 있어야 함.
        """
        creds = _load_creds(self._app_state)
        if creds is None:
            self._client = None
            return None
        if self._client is None:
            self._client = CloudflareKV(creds=creds, app_state=self._app_state)
        return self._client

    # ---- event handlers ----

    async def on_share_created(self, token: str) -> None:
        """새 공유 토큰이 생긴 즉시 호출."""
        await self._push_token(token)

    async def on_share_enabled(self, token: str) -> None:
        """disabled → enabled 전환 시."""
        await self._push_token(token)

    async def on_share_disabled(self, token: str) -> None:
        """enabled → disabled 전환 시. KV 에서도 제거 (토큰은 로컬 유지)."""
        await self._delete_token(token)

    async def on_share_removed(self, token: str) -> None:
        """로컬 completely 삭제 시."""
        await self._delete_token(token)

    async def on_external_url_changed(self) -> None:
        """v4.11.6 (2026-04-23) — 토큰 불변 원칙:
          외부 IP/포트가 바뀌어도 **이미 KV 에 등록된 기존 토큰은 건드리지 않는다**.
          이유:
            1) 공용 CF namespace 에서 다른 사용자 토큰을 실수로 덮어쓸 위험 차단
            2) 사용자 기대 — "한 번 만든 링크는 그대로, 새로 만들면 새 origin"
            3) CatchBox 철학에 부합 — 공유 링크는 일회성·명시적 수명주기

          origin 변경 반영은 **신규 공유 생성 시점에만** 자동으로 이뤄진다.
          기존 토큰은 포트 변경 시 접속 불가 → 사용자가 명시적으로 "공유 중지"
          + "다시 공유" 하면 새 토큰 + 새 origin 으로 재발급.
        """
        origin = _get_external_origin(self._app_state)
        if origin and origin != self._last_origin:
            self._last_origin = origin
            logger.info(
                "[CF sync] origin changed -> %s; 기존 토큰은 건드리지 않음 (불변 원칙)",
                origin,
            )
        return

    async def _legacy_unused_origin_push(self) -> None:
        """v4.11.6: 기존 origin 변경 시 re-push 로직 — 불변 원칙으로 폐기.
           호출처 없음. 참고용으로만 남김."""
        client = self._client_or_none()
        if client is None:
            return
        origin = _get_external_origin(self._app_state)
        if origin is None:
            logger.debug("[CF sync] external_url_changed: no origin yet")
            return
        if origin == self._last_origin:
            return  # 변동 없음
        self._last_origin = origin
        shares = _get_active_shares(self._app_state)
        if not shares:
            logger.debug("[CF sync] origin changed to %s; no active shares", origin)
            return
        logger.info(
            "[CF sync] origin changed -> %s; re-pushing %d share(s)",
            origin, len(shares),
        )
        results = await asyncio.gather(
            *(client.put(s.token, origin) for s in shares),
            return_exceptions=True,
        )
        ok = sum(1 for r in results if r is True)
        logger.info("[CF sync] origin re-push: %d/%d ok", ok, len(shares))

    async def reconcile(self) -> Dict[str, Any]:
        """v4.11.6 (2026-04-23) — 대폭 축소. 불변 원칙 + 공용 namespace 보호.

        달라진 점:
          ① stale cleanup 완전 제거 — 공용 CF namespace 에서 "내 로컬에 없는 토큰" 을
             찾아 지우면 **다른 사용자의 토큰**까지 삭제되는 치명적 버그였음.
          ② 기존 KV 값 덮어쓰기 금지 — 포트/IP 변경 후에도 기존 토큰 origin 유지.
             사용자 기대: "한 번 발급된 링크는 그대로, 새로 만들면 새 주소".
          ③ 누락 복구만 수행 — list_keys 조회 후 "내 로컬에 있지만 KV 에 없는"
             토큰만 신규 put (예: KV 삭제 사고 or put 실패 재시도).

        Returns: {"ok": bool, "created": N, "skipped": M, "origin": str}
        """
        client = self._client_or_none()
        if client is None:
            return {"ok": False, "reason": "disabled"}
        origin = _get_external_origin(self._app_state)
        if origin is None:
            return {"ok": False, "reason": "no external origin"}
        self._last_origin = origin
        shares = _get_active_shares(self._app_state)
        if not shares:
            logger.info("[CF sync] reconcile: no active shares")
            return {"ok": True, "created": 0, "skipped": 0, "origin": origin, "active_count": 0}

        # KV 에 이미 있는 토큰은 그대로 두고, 누락된 것만 신규 put.
        remote_keys: set = set()
        try:
            remote_keys = set(await client.list_keys())
        except Exception:
            logger.debug("[CF sync] reconcile list failed", exc_info=True)

        # v4.11.11: dedup 캐시 시드 — 원격에 이미 있는 토큰은 origin 일치 가정하고 등록.
        #   (실제 origin 이 다르면 immutability 원칙으로 어차피 안 건드림.)
        for s in shares:
            if s.token in remote_keys and not self._dedup.has(s.token):
                self._dedup.set(s.token, origin)

        to_create = [s for s in shares if s.token not in remote_keys]
        skipped = len(shares) - len(to_create)

        created = 0
        if to_create:
            put_results = await asyncio.gather(
                *(client.put(s.token, origin) for s in to_create),
                return_exceptions=True,
            )
            for s, r in zip(to_create, put_results):
                if r is True:
                    created += 1
                    self._dedup.set(s.token, origin)

        logger.info(
            "[CF sync] reconcile: created=%d skipped=%d (existing untouched) origin=%s",
            created, skipped, origin,
        )
        return {
            "ok": True,
            "synced": created,        # v4.11.6 호환: 기존 키 유지
            "stale_removed": 0,       # v4.11.6: stale cleanup 제거
            "created": created,
            "skipped": skipped,
            "origin": origin,
            "active_count": len(shares),
        }

    # ---- V5 (2026-04-26): KV 를 user_token 1개만 보유하도록 정리 ----

    async def migrate_kv_to_v5(self, user_token: str) -> Dict[str, Any]:
        """V5 KV 모델 정착: KV 에 user_token 1개만 두고 나머지 모두 삭제.

        Why:
          - V5 는 per-user 토큰 모델 — KV 키 1개로 충분
          - 옛 V4 폴더 토큰들은 의미 없음 (PC FastAPI 가 더 이상 인식 안 함)
          - 호출 자주 해도 dedup 캐시로 idempotent (실제 PUT/DELETE 는 변동 있을 때만)

        절차:
          1) 현재 origin 확보 (없으면 abort — IP 미확보 단계)
          2) KV list_keys() 로 모든 키 가져옴
          3) user_token 외 모든 키 DELETE
          4) user_token PUT (현재 origin) — dedup 으로 중복 PUT skip

        Returns: {ok, user_token, origin, kept, deleted, total_before}
        """
        client = self._client_or_none()
        if client is None:
            return {"ok": False, "reason": "disabled"}
        if not user_token:
            return {"ok": False, "reason": "no_user_token"}

        # MVP (2026-05-02): DNS 는 대소문자 무시 정규화 → KV 키도 lowercase 로 저장.
        #   Worker (catchbox-router) 가 lowercase subdomain 으로 KV 조회.
        kv_key = user_token.lower()

        origin = _get_external_origin(self._app_state)
        if origin is None:
            return {"ok": False, "reason": "no_external_origin"}

        # 모든 KV 키 조회
        try:
            all_keys = set(await client.list_keys())
        except Exception:
            logger.debug("[CF sync] V5 migrate: list_keys failed", exc_info=True)
            return {"ok": False, "reason": "list_failed"}

        # kv_key (lowercase) 외 키 모두 삭제 — 옛 mixed-case 키도 함께 정리
        to_delete = [k for k in all_keys if k != kv_key]
        deleted = 0
        if to_delete:
            results = await asyncio.gather(
                *(client.delete(k) for k in to_delete),
                return_exceptions=True,
            )
            for k, r in zip(to_delete, results):
                if r is True:
                    deleted += 1
                    self._dedup.remove(k)

        # 2026-05-11 PR-3: KV value = JSON v2 (origin + box meta)
        box_meta = _get_box_meta(self._app_state)
        kv_value = _build_kv_value(origin, box_meta)

        # 2026-05-12 PR-6 hotfix: 부팅 시 dedup 비교 폐기.
        #   사유: push_offline_sync (shutdown 시) 가 KV는 갱신했지만 dedup state
        #   디스크 write 가 OS shutdown timing 으로 미반영 → 다음 부팅 시 dedup 이
        #   stale 한 옛 origin 값을 들고 있어 새 origin push 를 skip 하는 버그.
        #   부담: 사용자당 1 KV write/부팅 추가. 무료 한도 영향 미미 (~1k/일).
        kept = 0
        ok = await client.put(kv_key, kv_value)
        if ok:
            self._dedup.set(kv_key, kv_value)
            kept = 1
        elif kv_key in all_keys:
            # 실패해도 KV 에는 있으니 유지로 간주 (값 갱신 실패만)
            kept = 1

        # _last_origin 갱신
        self._last_origin = origin

        # 옛 mixed-case dedup 엔트리도 정리
        if user_token != kv_key:
            self._dedup.remove(user_token)

        result = {
            "ok": True,
            "user_token": user_token,
            "origin": origin,
            "kept": kept,
            "deleted": deleted,
            "total_before": len(all_keys),
        }
        logger.info(
            "[CF sync] V5 migration: user_token=%s origin=%s kept=%d deleted=%d (total_before=%d)",
            user_token, origin, kept, deleted, len(all_keys),
        )
        return result

    # ---- v4.11.11 (2026-04-25): 파일 공유 일괄 폐기 마이그레이션 (Legacy) ----

    async def migrate_drop_file_shares(self) -> Dict[str, Any]:
        """폴더 단위 공유로 일원화하면서, 기존 파일 단위 공유 토큰을 일괄 폐기한다.

        규칙:
          - share.rel 이 source 의 실제 파일이면 폐기 대상.
          - 로컬 ShareStore 에서 remove() — 토큰 영구 소멸.
          - KV 에서도 DELETE (dedup 캐시에 있으면).
          - 1세션 1회만 실행 (self._migrated_file_shares 가드).

        실패는 swallow. 호출자는 결과 dict 만 활용.
        """
        if self._migrated_file_shares:
            return {"ok": True, "skipped": "already_migrated"}
        self._migrated_file_shares = True

        try:
            mgr = getattr(self._app_state, "_catchbox", None)
            if mgr is None:
                return {"ok": True, "skipped": "no_catchbox"}
            shares = list(mgr.shares.list())
        except Exception:
            logger.debug("[CF sync] migrate: list shares failed", exc_info=True)
            return {"ok": False, "reason": "list_failed"}

        if not shares:
            return {"ok": True, "removed": 0, "kv_deleted": 0}

        # 어떤 share 가 파일인지 판정
        from backend.catchbox import safe_resolve as _safe
        file_tokens: List[str] = []
        for s in shares:
            try:
                src = mgr.sources.get(s.source_id)
                if not src:
                    # 소스 자체가 없으면 share 도 의미 없음 — 제거 후보
                    file_tokens.append(s.token)
                    continue
                rel = (s.rel or "").strip()
                if not rel:
                    # source 루트 공유 (= 폴더) → 유지
                    continue
                target = _safe(Path(src.path), rel)
                if target.is_file():
                    file_tokens.append(s.token)
            except Exception:
                # 경로 해석 실패 = 깨진 share → 제거
                file_tokens.append(s.token)

        if not file_tokens:
            logger.info("[CF sync] migrate: no file shares to drop")
            return {"ok": True, "removed": 0, "kv_deleted": 0}

        # KV DELETE 먼저 시도 (dedup 에 있는 것만)
        client = self._client_or_none()
        kv_deleted = 0
        if client is not None:
            tokens_in_kv = [t for t in file_tokens if self._dedup.has(t)]
            if tokens_in_kv:
                results = await asyncio.gather(
                    *(client.delete(t) for t in tokens_in_kv),
                    return_exceptions=True,
                )
                for t, r in zip(tokens_in_kv, results):
                    if r is True:
                        kv_deleted += 1
                        self._dedup.remove(t)

        # 로컬 ShareStore 에서도 제거 (영구 소멸)
        removed = 0
        for t in file_tokens:
            try:
                if mgr.shares.remove(t):
                    removed += 1
            except Exception:
                logger.debug("[CF sync] migrate: local remove failed for %s", t, exc_info=True)

        logger.info(
            "[CF sync] migrate file→folder: removed=%d kv_deleted=%d (out of %d candidates)",
            removed, kv_deleted, len(file_tokens),
        )
        return {
            "ok": True,
            "removed": removed,
            "kv_deleted": kv_deleted,
            "candidates": len(file_tokens),
        }

    async def test_connection(self) -> Dict[str, Any]:
        """설정 UI 의 '연결 테스트' 버튼용."""
        creds = _load_creds(self._app_state)
        if creds is None:
            return {"ok": False, "reason": "disabled or missing creds"}
        client = CloudflareKV(creds)
        return await client.test_connection()

    # ---- internal ----

    async def _push_token(self, token: str) -> None:
        # V5 (2026-04-26) gate: V5 모드에서는 user_token 외 V4 토큰 PUT 차단.
        v5_store = getattr(self._app_state, "_share_v5", None)
        if v5_store is not None and token != v5_store.user_token:
            logger.debug(
                "[CF sync] V5 mode — ignoring V4 _push_token(%s)", token,
            )
            return

        # MVP (2026-05-02): DNS 정규화 — KV 키는 항상 lowercase
        kv_key = token.lower()

        client = self._client_or_none()
        if client is None:
            return
        origin = _get_external_origin(self._app_state)
        if origin is None:
            logger.debug("[CF sync] push_token %s: no external origin yet", token)
            return
        # 2026-05-11 PR-3: origin + box meta 합쳐서 JSON v2 로 push
        box_meta = _get_box_meta(self._app_state)
        kv_value = _build_kv_value(origin, box_meta)
        # dedup — 같은 (kv_key, kv_value) 이면 KV PUT 건너뛰기.
        if self._dedup.get(kv_key) == kv_value:
            logger.debug("[CF sync] skip put %s (no change)", kv_key)
            return
        ok = await client.put(kv_key, kv_value)
        if ok:
            self._dedup.set(kv_key, kv_value)

    async def on_box_meta_changed(self) -> None:
        """ShareStoreV5 의 box 메타가 바뀐 직후 호출 (도어락·클라우드 URL).

        user_token 의 KV 값을 갱신 PUT. dedup 으로 자동 idempotent.
        """
        v5_store = getattr(self._app_state, "_share_v5", None)
        if v5_store is None:
            return
        await self._push_token(v5_store.user_token)

    async def _delete_token(self, token: str) -> None:
        # V5 (2026-04-26) gate: V5 모드에서는 V4 hooks 가 절대 KV 안 건드림.
        #   user_token 보호 + 옛 V4 토큰들도 손대지 않음 (KV migration 만 정리).
        v5_store = getattr(self._app_state, "_share_v5", None)
        if v5_store is not None:
            logger.debug(
                "[CF sync] V5 mode — ignoring V4 _delete_token(%s)", token,
            )
            return

        client = self._client_or_none()
        if client is None:
            return
        # v4.11.11: 한번도 push 한 적 없는 토큰은 KV 에도 없음 → DELETE 생략.
        if not self._dedup.has(token):
            logger.debug("[CF sync] skip delete %s (never pushed)", token)
            return
        ok = await client.delete(token)
        if ok:
            self._dedup.remove(token)


# 싱글톤 (app_state 에 부착)
def get_kv_sync(app_state) -> KVSyncManager:
    """app_state._kv_sync 지연 생성."""
    mgr = getattr(app_state, "_kv_sync", None)
    if mgr is None:
        mgr = KVSyncManager(app_state)
        app_state._kv_sync = mgr
    return mgr


# ---------------------------------------------------------------------------
# 동기 헬퍼 — 이벤트 루프 없는 백그라운드 스레드용 (direct_share.py 등)
# ---------------------------------------------------------------------------

def push_offline_sync(app_state) -> None:
    """PR-6 (2026-05-12): PC 정상 종료 시 KV 에 'offline' 신호 push.

    동작:
      - 기존 KV 값의 box meta (door_password_hash, cloud_urls) 는 그대로 유지
      - origin 만 빈 문자열로 변경 → Worker 가 'PC OFF' 로 판정
      - sync HTTP 호출 (shutdown 중에 호출되므로 asyncio 사용 불가)
      - 짧은 timeout (3 초) — shutdown delay 최소화

    Worker 분기 (PR-6):
      - kv.origin 있음 → PC 살아있음 → 직접 PC 로 redirect
      - kv.origin 빈 문자열 → PC OFF → 클라우드 폴더로 fallback redirect

    한계:
      - 정상 종료에서만 동작. 강제 종료 (정전·BSOD·taskkill /F) 시는 KV 못 갱신.
        그 경우 KV 는 마지막 origin 유지 → 친구가 PC 향한 시도 실패 → 브라우저 에러.
    """
    import httpx
    try:
        creds = _load_creds(app_state)
        if creds is None:
            return
        v5_store = getattr(app_state, "_share_v5", None)
        if v5_store is None:
            return
        user_token = v5_store.user_token
        if not user_token:
            return
        kv_key = user_token.lower()

        # 2026-05-28 v1: Worker DELETE /api/register/{token} — KV entry 삭제.
        #   다음 사용자 /album/{token} 접속 시 Worker 가 'PC OFF' 응답.
        try:
            secret = v5_store.get_or_create_register_secret()
        except Exception:
            secret = ""
        if not secret:
            logger.warning("[CF sync] OFFLINE push skipped: no register_secret")
            return

        url = f"https://catchbox.co.kr/api/register/{kv_key}"
        with httpx.Client(timeout=3.0) as client:
            r = client.request("DELETE", url, json={"secret": secret})
            if r.status_code == 200:
                logger.info("[CF sync] OFFLINE push OK: %s (origin cleared)", kv_key)
                # dedup 캐시 동기화 — 다음 부팅 시 origin push 가 dedup 우회되도록
                try:
                    mgr = get_kv_sync(app_state)
                    box_meta = _get_box_meta(app_state)
                    kv_value_empty = _build_kv_value("", box_meta)
                    mgr._dedup.set(kv_key, kv_value_empty)
                except Exception:
                    pass
            else:
                logger.warning(
                    "[CF sync] OFFLINE push failed: %d %s",
                    r.status_code, r.text[:120],
                )
    except Exception:
        logger.debug("[CF sync] push_offline_sync exception", exc_info=True)


def push_all_active_shares_sync(app_state) -> None:
    """origin 변경시 KV 동기화 (blocking, 비-asyncio 스레드용).

    `direct_share.py` 가 IP/포트 변경 감지 시 호출.
    실패는 로그만 남기고 swallow.

    V5 (2026-04-26):
      - V5 모드 (app_state._share_v5 존재): **user_token 1개만** PUT.
        V4 ShareStore 의 옛 토큰들은 절대 손대지 않음. KV 누수 방지.
      - V4 모드 (legacy): 기존 동작 유지 — 활성 V4 shares 전체 push.

    Why V5 부터 이렇게 분리:
      예전 V4 모드 코드를 그대로 두면 direct_share 가 origin 변경 감지할 때마다
      V4 ShareStore 의 모든 active 토큰을 KV 에 다시 PUT 함. V5 정체성 (KV 에는
      user_token 1개) 위반 + KV writes 누수.
    """
    import httpx
    try:
        creds = _load_creds(app_state)
        if creds is None:
            return
        origin = _get_external_origin(app_state)
        if origin is None:
            return

        mgr = get_kv_sync(app_state)

        # ── V5 mode: user_token 1개만 push ──
        v5_store = getattr(app_state, "_share_v5", None)
        if v5_store is not None:
            user_token = v5_store.user_token
            if not user_token:
                return

            # MVP (2026-05-02): DNS 정규화 — KV 키는 항상 lowercase
            kv_key = user_token.lower()

            # 2026-05-11 PR-3: KV value = JSON v2 (origin + box meta)
            box_meta = _get_box_meta(app_state)
            kv_value = _build_kv_value(origin, box_meta)

            # 변동 없으면 즉시 종료
            if mgr._last_origin == origin and mgr._dedup.get(kv_key) == kv_value:
                return
            mgr._last_origin = origin

            # dedup 검사 — 같은 값이면 PUT 생략 (이미 KV 에 있음)
            if mgr._dedup.get(kv_key) == kv_value:
                logger.debug(
                    "[CF sync] (sync V5) skip put %s (no change)", kv_key,
                )
                return

            # 2026-05-28 v1: Worker POST /api/register — 단일 도메인 + 새 payload.
            #   v1 Worker 가 받는 필드: {token, origin, secret} (3개).
            #   door_password_hash / cloud_urls 는 v1 에서 PC backend 가 직접 검증
            #   (Worker 는 단순 redirect/secret 검증만).
            try:
                secret = v5_store.get_or_create_register_secret()
            except Exception:
                secret = ""
            if not secret:
                logger.warning("[CF sync] (sync V5) skip: no register_secret")
                return

            try:
                value_dict = json.loads(kv_value) if kv_value.startswith("{") else {"origin": kv_value}
            except Exception:
                value_dict = {"origin": kv_value}
            origin_str = str(value_dict.get("origin") or "").strip()
            if not origin_str:
                logger.warning("[CF sync] (sync V5) skip: empty origin %s", kv_key)
                return
            payload = {
                "token": kv_key,
                "origin": origin_str,
                "secret": secret,
            }
            url = "https://catchbox.co.kr/api/register"
            with httpx.Client(timeout=_DEFAULT_TIMEOUT) as client:
                try:
                    r = client.post(url, json=payload)
                    if r.status_code == 200:
                        mgr._dedup.set(kv_key, kv_value)
                        logger.info(
                            "[CF sync] (sync V5) proxy push OK: %s -> origin=%s",
                            kv_key, payload["origin"] or "(empty)",
                        )
                    else:
                        logger.warning(
                            "[CF sync] (sync V5) %s failed: %d %s",
                            kv_key, r.status_code, r.text[:120],
                        )
                except Exception:
                    logger.debug("[CF sync] (sync V5) put exception", exc_info=True)
            return

        # ── V4 legacy path ──
        shares = _get_active_shares(app_state)
        if not shares:
            return
        if mgr._last_origin == origin:
            return
        mgr._last_origin = origin

        dedup = mgr._dedup
        to_push = [s for s in shares if not dedup.has(s.token)]
        if not to_push:
            logger.info(
                "[CF sync] (sync) origin -> %s; all %d share(s) already in KV, skip",
                origin, len(shares),
            )
            return

        logger.info(
            "[CF sync] (sync) origin -> %s; pushing %d new share(s) (skipping %d known)",
            origin, len(to_push), len(shares) - len(to_push),
        )
        ok = 0
        with httpx.Client(timeout=_DEFAULT_TIMEOUT) as client:
            for s in to_push:
                try:
                    url = (
                        f"{_API_BASE}/accounts/{creds.account_id}"
                        f"/storage/kv/namespaces/{creds.namespace_id}"
                        f"/values/{quote(s.token, safe='')}"
                    )
                    r = client.put(
                        url,
                        headers={
                            "Authorization": f"Bearer {creds.api_token}",
                            "Content-Type": "text/plain",
                        },
                        content=origin.encode("utf-8"),
                    )
                    if r.status_code == 200:
                        ok += 1
                        dedup.set(s.token, origin)
                    else:
                        logger.warning(
                            "[CF sync] (sync) %s failed: %d %s",
                            s.token, r.status_code, r.text[:120],
                        )
                except Exception:
                    logger.debug("[CF sync] (sync) put exception", exc_info=True)
        logger.info("[CF sync] (sync) push done: %d/%d ok", ok, len(to_push))
    except Exception:
        logger.debug("[CF sync] push_all_active_shares_sync failed", exc_info=True)
