"""
CatchBox V5 — Share Store (per-user 토큰 + access keys 모델)

V5 정체성
=========
V4 의 "폴더당 1 토큰" 모델을 폐기하고, 사용자당 1개의 영구 user_token + 다수의
access key (link) 로 통합.

데이터 파일
-----------
`data/catchbox_share.json`
```json
{
  "version": 1,
  "user_token": "uI9gwh0h",
  "links": [
    {
      "key": "Xy7Q9aB2",
      "source_id": "src_xxx",
      "rel": "여행사진",
      "label": "기본",
      "password": null,
      "allow_upload": false,
      "allow_download": true,
      "expires_at": null,
      "max_access_count": null,
      "current_access_count": 0,
      "require_otp": false,
      "created_at": 1777200000
    }
  ],
  "settings": {
    "prevent_sleep_when_sharing": true
  }
}
```

URL 형식
--------
`https://catchbox.co.kr/album/{user_token}?k={link.key}`

- Worker: KV `{user_token} → "IP:port"` 조회 후 쿼리스트링 forward
- PC FastAPI: `?k=` 검증 + 정책 적용 (비번/만료/접근횟수/OTP)

스레드 안전성
------------
- threading.RLock 으로 모든 조회/수정 보호
- 디스크 저장: `.tmp` → `replace()` atomic write
"""

from __future__ import annotations

import json
import logging
import secrets
import shutil
import string
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Optional

from backend.box_security import (
    hash_door_password,
    verify_door_password,
    make_cloud_entry,
    sanitize_cloud_list,
)

logger = logging.getLogger("catchbox.share_v5")


# ---------------------------------------------------------------------------
# 토큰 생성 — 8자 base62 (62^8 ≈ 218조 조합)
# ---------------------------------------------------------------------------

_TOKEN_ALPHA = string.ascii_letters + string.digits  # base62
_TOKEN_LENGTH = 8


def generate_token() -> str:
    """user_token / link.key 둘 다 동일 형식.

    `secrets.choice` 는 OS 의 암호학적 난수원 사용 → 추측 불가.
    8자 base62 = 62^8 ≈ 2.18 × 10^14 조합 (218조).
    초당 1만번 시도해도 무차별 대입에 ~692,000년 소요.
    """
    return "".join(secrets.choice(_TOKEN_ALPHA) for _ in range(_TOKEN_LENGTH))


# ---------------------------------------------------------------------------
# Link — 단일 공유 링크 (access key 단위)
# ---------------------------------------------------------------------------

@dataclass
class Link:
    """공유 링크 1개의 모든 속성과 정책.

    - `scope` 는 (source_id, rel) 페어. rel="" 은 source 루트.
    - `password` None = OFF. 문자열 = 입력 필요.
    - `expires_at` None = 영구. Unix timestamp = 그 시점 이후 무효.
    - `max_access_count` None = 무제한. 정수 N = N회만 허용.
    - V5 에는 `enabled` 플래그 없음 — 링크 존재 = 활성. 끄려면 remove.
    """

    key: str
    source_id: str
    rel: str
    label: str = "기본"
    password: Optional[str] = None
    allow_upload: bool = False
    allow_download: bool = True
    expires_at: Optional[int] = None
    max_access_count: Optional[int] = None
    current_access_count: int = 0
    require_otp: bool = False
    created_at: int = 0
    # Phase 5-R13d (2026-05-23): 원본 파일/폴더 경로 (탐색기 열기용).
    # 단일/다중 파일 우클릭 공유 시 source.path 는 data/shell_singles/<token>/ 임시 폴더이므로
    # 사용자가 "📂 폴더" 누르면 _원본 파일 위치_ 를 보여줘야 함.
    # 단일 파일 = 그 파일의 절대경로 (탐색기 /select,).
    # 다중 파일 = 첫 파일의 부모 폴더 (탐색기 폴더 진입).
    # 폴더 모드 = None (source.path 와 동일하므로 굳이 저장 안 함).
    original_path: Optional[str] = None
    # Phase 5-R17b (2026-05-23): link.offline_url 폐기 — 박스 단위 cloud_urls 로 통합.
    # 옛 데이터 호환: from_dict 가 offline_url 키 있어도 무시 (필드 자체 제거).

    # ---- 유효성 검사 (PC FastAPI 게스트 요청 처리시 호출) ----

    def is_expired(self, now: Optional[float] = None) -> bool:
        if self.expires_at is None:
            return False
        return (now or time.time()) > self.expires_at

    def is_exhausted(self) -> bool:
        if self.max_access_count is None:
            return False
        return self.current_access_count >= self.max_access_count

    def is_valid(self, now: Optional[float] = None) -> bool:
        return not (self.is_expired(now) or self.is_exhausted())

    def expiry_reason(self, now: Optional[float] = None) -> Optional[str]:
        """무효 사유 반환 (UI 메시지용). 유효하면 None."""
        if self.is_expired(now):
            return "expired"
        if self.is_exhausted():
            return "exhausted"
        return None

    # ---- 직렬화 ----

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "Link":
        return cls(
            key=str(d["key"]),
            source_id=str(d["source_id"]),
            rel=str(d.get("rel") or ""),
            label=str(d.get("label") or "기본"),
            password=(str(d["password"]) if d.get("password") else None),
            allow_upload=bool(d.get("allow_upload", False)),
            allow_download=bool(d.get("allow_download", True)),
            expires_at=(int(d["expires_at"]) if d.get("expires_at") else None),
            max_access_count=(int(d["max_access_count"]) if d.get("max_access_count") else None),
            current_access_count=int(d.get("current_access_count") or 0),
            require_otp=bool(d.get("require_otp", False)),
            created_at=int(d.get("created_at") or 0),
            original_path=(str(d["original_path"]) if d.get("original_path") else None),
        )


# ---------------------------------------------------------------------------
# ShareStoreV5 — catchbox_share.json CRUD
# ---------------------------------------------------------------------------

_DEFAULT_SETTINGS: dict[str, Any] = {
    "prevent_sleep_when_sharing": True,
}

# 2026-05-11 — 박스 메타데이터: PC OFF 시에도 catchbox.co.kr 서브도메인을 통해
# 외부에 노출되는 부분. KV 동기화에 함께 push 된다.
#   - door_password_hash: PBKDF2 해시 또는 None (미설정 = 공개 박스)
#   - cloud_urls: 외부 클라우드 폴더 링크 목록 (PC 꺼져도 접근 가능)
_DEFAULT_BOX: dict[str, Any] = {
    "door_password_hash": None,
    "cloud_urls": [],
}


class ShareStoreV5:
    """V5 공유 저장소.

    파일이 없으면 새 user_token 생성 + 빈 링크 목록으로 초기화.
    파일이 있으면 그대로 로드.

    마이그레이션 (V4 → V5) 은 별도 클래스 메서드 `migrate_from_v4()`.
    호출 순서:
      1) ShareStoreV5.migrate_from_v4(data_dir)   # 1회, 파일 없을 때만
      2) store = ShareStoreV5(data_dir)           # 매번
    """

    # v2 (2026-05-11): box 메타데이터 (도어락 + 클라우드 URL) 추가.
    # v1 데이터는 자동 마이그레이션 — 누락된 키만 기본값 채워서 저장.
    SCHEMA_VERSION = 2

    def __init__(self, data_dir: Path):
        self._file = Path(data_dir) / "catchbox_share.json"
        self._lock = threading.RLock()
        self._user_token: str = ""
        # 2026-05-17: Proxy Worker 등록 검증용 비밀.
        #   PC 가 첫 register 시 UUID 생성 → KV 저장. 이후 매 register 시 동일 secret 동봉.
        #   Worker 가 secret 일치할 때만 KV PUT 허용 — 가짜 PC 의 user_token 도용 방지.
        #   _PC 외부에 절대 노출 안 됨_ — catchbox_share.json 에만 저장.
        self._register_secret: str = ""
        self._links: list[Link] = []
        self._settings: dict[str, Any] = dict(_DEFAULT_SETTINGS)
        self._box: dict[str, Any] = dict(_DEFAULT_BOX)
        # 외부 옵저버 (KV sync 등) — box 메타가 바뀔 때마다 호출.
        # signature: callback(store: ShareStoreV5) -> None
        self._box_listeners: list = []
        self._load_or_init()

    # ---- 초기화 / 영속화 ----

    def _load_or_init(self) -> None:
        if not self._file.exists():
            self._user_token = generate_token()
            self._links = []
            self._settings = dict(_DEFAULT_SETTINGS)
            self._save_locked()
            logger.info("[share_v5] new store initialized: user_token=%s", self._user_token)
            return

        try:
            raw = json.loads(self._file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError) as e:
            logger.error("[share_v5] load failed (%s) — refusing to overwrite, raising", e)
            raise

        self._user_token = str(raw.get("user_token") or "")
        if not self._user_token:
            # 손상 복구 — user_token 없으면 새로 발급 (links 는 보존)
            self._user_token = generate_token()
            logger.warning("[share_v5] user_token missing, generated new: %s", self._user_token)

        # 2026-05-17: register_secret 로드. 옛 데이터엔 없음 → 첫 register 시 자동 생성.
        self._register_secret = str(raw.get("register_secret") or "")

        items = raw.get("links") or []
        self._links = []
        for it in items:
            try:
                self._links.append(Link.from_dict(it))
            except (KeyError, ValueError, TypeError) as e:
                logger.warning("[share_v5] skip invalid link entry: %s", e)

        st = raw.get("settings") or {}
        self._settings = {**_DEFAULT_SETTINGS, **(st if isinstance(st, dict) else {})}

        # v2: box 메타데이터 (없으면 기본값 → 다음 save 에서 v2 로 업그레이드)
        bx = raw.get("box") or {}
        if not isinstance(bx, dict):
            bx = {}
        self._box = {
            "door_password_hash": bx.get("door_password_hash") if isinstance(bx.get("door_password_hash"), str) else None,
            "cloud_urls": sanitize_cloud_list(bx.get("cloud_urls")),
        }

        logger.debug(
            "[share_v5] loaded: user_token=%s links=%d door=%s clouds=%d",
            self._user_token, len(self._links),
            "set" if self._box["door_password_hash"] else "off",
            len(self._box["cloud_urls"]),
        )

    def _save_locked(self) -> None:
        """lock 보유 상태에서 호출. atomic write (.tmp → replace)."""
        try:
            self._file.parent.mkdir(parents=True, exist_ok=True)
            tmp = self._file.with_suffix(".json.tmp")
            data = {
                "version": self.SCHEMA_VERSION,
                "user_token": self._user_token,
                # 2026-05-17: Proxy 등록 검증 secret. 비어있으면 키 자체 생략.
                **({"register_secret": self._register_secret} if self._register_secret else {}),
                "links": [l.to_dict() for l in self._links],
                "settings": dict(self._settings),
                "box": {
                    "door_password_hash": self._box.get("door_password_hash"),
                    "cloud_urls": list(self._box.get("cloud_urls") or []),
                },
            }
            tmp.write_text(
                json.dumps(data, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            tmp.replace(self._file)
        except OSError as e:
            logger.error("[share_v5] save failed: %s", e)
            raise

    def _notify_box_changed_locked(self) -> None:
        """box 메타가 바뀐 직후 (lock 보유 중에) 옵저버에게 알림.

        옵저버 예외는 swallow — storage 의 일관성을 깨면 안 된다.
        """
        for cb in list(self._box_listeners):
            try:
                cb(self)
            except Exception:
                logger.debug("[share_v5] box listener failed", exc_info=True)

    def add_box_listener(self, cb) -> None:
        """box 메타 변경 옵저버 등록 (KV sync 가 사용)."""
        with self._lock:
            if cb not in self._box_listeners:
                self._box_listeners.append(cb)

    # ---- user_token / settings ----

    @property
    def user_token(self) -> str:
        return self._user_token

    # 2026-05-17: Proxy Worker 등록 secret — lazy 생성 + 디스크 저장.
    def get_or_create_register_secret(self) -> str:
        """첫 호출 시 UUID 생성 → catchbox_share.json 에 저장. 이후 같은 값 반환.

        포맷: secrets.token_urlsafe(24) → 32자 URL-safe base64. Worker 에서 16~128자 검증.
        """
        with self._lock:
            if self._register_secret:
                return self._register_secret
            self._register_secret = secrets.token_urlsafe(24)
            self._save_locked()
            logger.info("[share_v5] register_secret generated (len=%d)", len(self._register_secret))
            return self._register_secret

    def get_settings(self) -> dict[str, Any]:
        with self._lock:
            return dict(self._settings)

    def update_settings(self, **changes: Any) -> dict[str, Any]:
        with self._lock:
            for k, v in changes.items():
                if k in _DEFAULT_SETTINGS:
                    self._settings[k] = v
            self._save_locked()
            return dict(self._settings)

    # ---- Box 메타: 도어락 비번 (2026-05-11) ----

    def has_door_password(self) -> bool:
        """도어락 비번이 설정되어 있는지 (해시 존재 여부)."""
        with self._lock:
            return bool(self._box.get("door_password_hash"))

    def get_door_password_hash(self) -> Optional[str]:
        """KV 동기화·공개 메타용 — 해시 문자열 그대로 반환 (None 가능).

        평문 비번은 어디에도 저장되지 않으므로 해시 노출은 안전.
        """
        with self._lock:
            return self._box.get("door_password_hash")

    def set_door_password(self, plaintext: Optional[str]) -> bool:
        """비번 설정·변경·제거.

        - plaintext = 비어있지 않은 문자열 → 새로 해싱·저장
        - plaintext = None 또는 빈 문자열 → 해시 삭제 (= 공개 박스로 전환)

        Returns: 변경 여부 (이전과 같으면 False)
        """
        with self._lock:
            if not plaintext:
                old = self._box.get("door_password_hash")
                if not old:
                    return False
                self._box["door_password_hash"] = None
                self._save_locked()
                self._notify_box_changed_locked()
                logger.info("[share_v5] door password cleared (public box)")
                return True
            try:
                new_hash = hash_door_password(plaintext)
            except ValueError as e:
                logger.warning("[share_v5] set_door_password failed: %s", e)
                return False
            self._box["door_password_hash"] = new_hash
            self._save_locked()
            self._notify_box_changed_locked()
            logger.info("[share_v5] door password set/updated")
            return True

    def verify_door(self, plaintext: str) -> bool:
        """입력 비번이 저장된 해시와 일치하는지. 미설정 시 항상 False.

        도어락 검증은 Worker (Cloudflare) 가 먼저 수행하지만,
        PC FastAPI 도 fallback 검증을 제공해야 한다 (Worker 다운 시).
        """
        stored = self.get_door_password_hash()
        if not stored:
            return False
        return verify_door_password(plaintext, stored)

    # ---- Box 메타: 외부 클라우드 URL (2026-05-11) ----

    def list_cloud_urls(self) -> list[dict[str, Any]]:
        with self._lock:
            return list(self._box.get("cloud_urls") or [])

    def get_cloud_url(self, entry_id: str) -> Optional[dict[str, Any]]:
        with self._lock:
            for c in self._box.get("cloud_urls") or []:
                if c.get("id") == entry_id:
                    return dict(c)
        return None

    def add_cloud_url(
        self,
        name: str,
        url: str,
        icon: Optional[str] = None,
        provider: Optional[str] = None,
    ) -> dict[str, Any]:
        """새 클라우드 URL 추가. 검증 실패 시 ValueError 전파.

        2026-05-16: provider 필드 추가 (gdrive/mybox/terabox/other).
        같은 provider 의 링크를 무한 추가 가능 — unique 제약 없음.
        """
        with self._lock:
            entry = make_cloud_entry(name=name, url=url, icon=icon, provider=provider)
            # 중복 URL 방지 (동일 URL 두 번 등록 막기) — provider 와 무관하게 URL 만 검사.
            for c in self._box.get("cloud_urls") or []:
                if c.get("url") == entry["url"]:
                    raise ValueError("duplicate_url")
            self._box.setdefault("cloud_urls", []).append(entry)
            self._save_locked()
            self._notify_box_changed_locked()
            logger.info("[share_v5] cloud_url added: %s (%s, provider=%s)",
                        entry["name"], entry["id"], entry.get("provider"))
            return dict(entry)

    def update_cloud_url(
        self,
        entry_id: str,
        name: Optional[str] = None,
        url: Optional[str] = None,
        icon: Optional[str] = None,
        provider: Optional[str] = None,
    ) -> Optional[dict[str, Any]]:
        """기존 cloud_url 수정. 검증 실패 시 ValueError."""
        with self._lock:
            for c in self._box.get("cloud_urls") or []:
                if c.get("id") != entry_id:
                    continue
                # 변경할 필드들로 미리 검증 (검증 실패 시 원상 유지)
                proposed = make_cloud_entry(
                    name=(name if name is not None else c.get("name", "")),
                    url=(url if url is not None else c.get("url", "")),
                    icon=(icon if icon is not None else c.get("icon")),
                    provider=(provider if provider is not None else c.get("provider")),
                    entry_id=entry_id,
                )
                # created_at 보존
                proposed["created_at"] = int(c.get("created_at") or proposed["created_at"])
                # 동일 URL 중복 검사 (자기 자신 제외)
                if url is not None:
                    for other in self._box.get("cloud_urls") or []:
                        if other.get("id") != entry_id and other.get("url") == proposed["url"]:
                            raise ValueError("duplicate_url")
                c.clear()
                c.update(proposed)
                self._save_locked()
                self._notify_box_changed_locked()
                logger.info("[share_v5] cloud_url updated: %s", entry_id)
                return dict(c)
        return None

    def remove_cloud_url(self, entry_id: str) -> bool:
        with self._lock:
            before = len(self._box.get("cloud_urls") or [])
            self._box["cloud_urls"] = [
                c for c in (self._box.get("cloud_urls") or [])
                if c.get("id") != entry_id
            ]
            changed = len(self._box["cloud_urls"]) != before
            if changed:
                self._save_locked()
                self._notify_box_changed_locked()
                logger.info("[share_v5] cloud_url removed: %s", entry_id)
            return changed

    # ---- Box 메타: 통합 조회 (UI / KV sync 용) ----

    def get_box_meta_public(self) -> dict[str, Any]:
        """프론트엔드 UI 용 — 해시 자체는 노출하지 않고 set 여부만.

        Returns:
            {
                "has_door_password": bool,
                "cloud_urls": [...]
            }
        """
        with self._lock:
            return {
                "has_door_password": bool(self._box.get("door_password_hash")),
                "cloud_urls": list(self._box.get("cloud_urls") or []),
            }

    def get_box_meta_kv(self) -> dict[str, Any]:
        """Cloudflare KV 동기화 용 — 해시 + cloud_urls 모두 포함.

        Worker 가 도어락 검증·클라우드 렌더링에 직접 사용.
        Returns:
            {
                "door_password_hash": str | None,
                "cloud_urls": [...]
            }
        """
        with self._lock:
            return {
                "door_password_hash": self._box.get("door_password_hash"),
                "cloud_urls": list(self._box.get("cloud_urls") or []),
            }

    # ---- Links: 조회 ----

    def list_links(self) -> list[Link]:
        with self._lock:
            return list(self._links)

    def get_link(self, key: str) -> Optional[Link]:
        with self._lock:
            for l in self._links:
                if l.key == key:
                    return l
        return None

    def find_link_by_scope(self, source_id: str, rel: str) -> Optional[Link]:
        """동일 폴더에 이미 발급된 링크가 있는지 (1폴더=1링크 정책 강제)."""
        norm_rel = (rel or "").strip("/")
        with self._lock:
            for l in self._links:
                if l.source_id == source_id and l.rel.strip("/") == norm_rel:
                    return l
        return None

    # ---- Links: 변경 ----

    def create_link(
        self,
        source_id: str,
        rel: str = "",
        label: str = "기본",
        password: Optional[str] = None,
        allow_upload: bool = False,
        allow_download: bool = True,
        expires_at: Optional[int] = None,
        max_access_count: Optional[int] = None,
        require_otp: bool = False,
        original_path: Optional[str] = None,
    ) -> Link:
        """새 링크 발급. 동일 scope 가 이미 있으면 그것을 반환 (1폴더=1링크).

        업데이트(옵션 변경) 는 `update_link()` 별도 사용.
        """
        with self._lock:
            existing = self.find_link_by_scope(source_id, rel)
            if existing is not None:
                # Phase 5-R15b (2026-05-23): 같은 scope 라도 _사용자가 새 옵션으로 발급_ 하면
                # 옵션 전체 갱신 (단, key 는 유지 — 이미 카톡 등으로 공유한 링크 안 깨짐).
                # 이전엔 existing 그대로 반환해서 _신규 옵션이 사일런트 무시_ 됐던 버그.
                changed = False
                if existing.password != password:
                    existing.password = password; changed = True
                if existing.allow_upload != allow_upload:
                    existing.allow_upload = allow_upload; changed = True
                if existing.allow_download != allow_download:
                    existing.allow_download = allow_download; changed = True
                if existing.expires_at != expires_at:
                    existing.expires_at = expires_at; changed = True
                if existing.max_access_count != max_access_count:
                    existing.max_access_count = max_access_count; changed = True
                if existing.require_otp != require_otp:
                    existing.require_otp = require_otp; changed = True
                if label and existing.label != label:
                    existing.label = label; changed = True
                # original_path 갱신 (단일 파일 우클릭 시 매번 다른 파일)
                if original_path and existing.original_path != original_path:
                    existing.original_path = original_path; changed = True
                # Phase 5-R15c (2026-05-23): 재발급 = _카운터도 새로 시작_.
                #   기존 카운트가 누적되어 있으면 새 max 설정해도 _이미 도달_ 상태로 보임 ("2번 도달" 버그).
                #   사용자가 옵션 새로 매기는 행위 = 새 캠페인 시작 의도로 해석 → 0 리셋.
                if existing.current_access_count != 0:
                    logger.info(
                        "[share_v5] re-issue: reset current_access_count %d → 0 (key=%s)",
                        existing.current_access_count, existing.key
                    )
                    existing.current_access_count = 0
                    changed = True
                if changed:
                    self._save_locked()
                    logger.info(
                        "[share_v5] link options updated: key=%s pw=%s upload=%s exp=%s max=%s knock=%s",
                        existing.key, bool(password), allow_upload, expires_at, max_access_count, require_otp
                    )
                return existing

            # 키 충돌 방지 — generate_token 재시도 (현실적으로 거의 발생 안 함)
            key = generate_token()
            tries = 0
            while any(l.key == key for l in self._links) and tries < 5:
                key = generate_token()
                tries += 1

            link = Link(
                key=key,
                source_id=source_id,
                rel=(rel or ""),
                label=(label or "기본"),
                password=password,
                allow_upload=allow_upload,
                allow_download=allow_download,
                expires_at=expires_at,
                max_access_count=max_access_count,
                current_access_count=0,
                require_otp=require_otp,
                created_at=int(time.time()),
                original_path=original_path,
            )
            self._links.append(link)
            self._save_locked()
            logger.info(
                "[share_v5] link created: key=%s scope=%s/%s",
                key, source_id, rel,
            )
            return link

    def update_link(self, key: str, **changes: Any) -> Optional[Link]:
        """링크 옵션 변경 (UI 토글 변경시 호출).

        변경 가능 필드: label, password, allow_upload, allow_download,
        expires_at, max_access_count, require_otp
        (key, source_id, rel, current_access_count, created_at 은 불변)
        """
        ALLOWED = {
            "label", "password", "allow_upload", "allow_download",
            "expires_at", "max_access_count", "require_otp",
        }
        with self._lock:
            for l in self._links:
                if l.key == key:
                    for k, v in changes.items():
                        if k in ALLOWED:
                            setattr(l, k, v)
                    self._save_locked()
                    return l
        return None

    def remove_link(self, key: str) -> bool:
        """링크 영구 삭제 (= 공유 끄기). 토큰 자체가 사라짐.

        호출자가 별도로 Cloudflare KV 정리를 해야 함 (v5 model 에서는
        user_token 외엔 KV 안 씀 → 사실상 정리 불필요).
        """
        with self._lock:
            before = len(self._links)
            self._links = [l for l in self._links if l.key != key]
            changed = len(self._links) != before
            if changed:
                self._save_locked()
                logger.info("[share_v5] link removed: key=%s", key)
        return changed

    # 2026-05-13 (Share lifecycle 안정화): 폴더 unmount 시 일괄 정리.
    #   사용자가 "내 캐치박스" 에서 source 를 제거하면 그 source_id 를 가진 모든 V5 link
    #   는 orphan 상태가 됨 (공유 페이지 진입 시 폴더 못 찾아 에러). 이런 link 들을
    #   자동으로 일괄 삭제해 share 메뉴에 유령 카드가 남지 않도록 한다.
    def remove_links_by_source(self, source_id: str) -> list[str]:
        """source_id 와 연결된 모든 link 영구 삭제. 삭제된 key 리스트 반환."""
        removed_keys: list[str] = []
        if not source_id:
            return removed_keys
        with self._lock:
            kept: list[Link] = []
            for l in self._links:
                if l.source_id == source_id:
                    removed_keys.append(l.key)
                else:
                    kept.append(l)
            if removed_keys:
                self._links = kept
                self._save_locked()
                logger.info(
                    "[share_v5] source removed → %d link(s) cleaned: source_id=%s keys=%s",
                    len(removed_keys), source_id, removed_keys,
                )
        return removed_keys

    def increment_access(self, key: str) -> Optional[int]:
        """게스트가 정상 진입할 때마다 카운트 증가. 새 카운트 반환.

        max_access_count 초과 직전에 호출되면 link 가 _바로 다음_ 요청부터 무효.
        반환값 None = 키 없음.
        """
        with self._lock:
            for l in self._links:
                if l.key == key:
                    l.current_access_count += 1
                    self._save_locked()
                    return l.current_access_count
        return None

    # ---- 마이그레이션 (V4 → V5) ----

    @classmethod
    def migrate_from_v4(cls, data_dir: Path) -> dict[str, Any]:
        """V4 의 catchbox_shares.json 을 V5 의 catchbox_share.json 로 변환.

        - catchbox_share.json 이 이미 있으면 skip (1회성)
        - 비활성(`enabled=false`) 공유는 폐기 (V5 에 enabled 개념 없음)
        - 파일 단위 공유는 폐기 (V5 는 폴더 단위만)
        - 폴더 단위 공유는 모두 Link 로 변환 (key 는 기존 token 재사용 → URL 호환)
        - 새 user_token 은 fresh 생성 (기존 토큰 재사용 안 함 — 의미가 다름)
        - 기존 catchbox_shares.json 은 access_keys_legacy.json 로 백업

        Returns:
            {
                "migrated": bool,
                "reason": str?,
                "links_created": int,
                "skipped_disabled": int,
                "skipped_files": int,
                "skipped_invalid": int,
                "user_token": str?,
                "backup": str?,
            }
        """
        new_file = data_dir / "catchbox_share.json"
        old_file = data_dir / "catchbox_shares.json"
        sources_file = data_dir / "catchbox_sources.json"
        backup_file = data_dir / "access_keys_legacy.json"

        if new_file.exists():
            return {"migrated": False, "reason": "already_migrated"}

        # 새 user_token 생성 (영구)
        user_token = generate_token()

        # source_id → 절대 경로 매핑 (파일 vs 폴더 검증용)
        sources: dict[str, str] = {}
        if sources_file.exists():
            try:
                raw = json.loads(sources_file.read_text(encoding="utf-8"))
                for s in raw.get("sources") or []:
                    sid = s.get("id")
                    spath = s.get("path")
                    if sid and spath:
                        sources[str(sid)] = str(spath)
            except (OSError, json.JSONDecodeError) as e:
                logger.warning("[share_v5] migrate: sources read failed: %s", e)

        links: list[Link] = []
        skipped_disabled = 0
        skipped_files = 0
        skipped_invalid = 0

        if old_file.exists():
            try:
                raw = json.loads(old_file.read_text(encoding="utf-8"))
                shares = raw.get("shares") or []
            except (OSError, json.JSONDecodeError) as e:
                logger.warning("[share_v5] migrate: old shares read failed: %s", e)
                shares = []

            for s in shares:
                if not s.get("enabled", True):
                    skipped_disabled += 1
                    continue

                source_id = str(s.get("source_id") or "")
                rel = str(s.get("rel") or "")
                token = str(s.get("token") or "")

                if not (source_id and token):
                    skipped_invalid += 1
                    continue

                # 폴더 검증 — source 경로가 알려져 있으면 실제로 디렉토리인지 확인
                if source_id in sources:
                    try:
                        from backend.catchbox import safe_resolve
                        target = safe_resolve(Path(sources[source_id]), rel)
                        if target.is_file():
                            skipped_files += 1
                            continue
                        if not target.is_dir():
                            # 경로가 더 이상 존재하지 않는 경우 — 무시 (사용자가 폴더 삭제 등)
                            skipped_invalid += 1
                            continue
                    except (ValueError, OSError):
                        skipped_invalid += 1
                        continue

                link = Link(
                    key=token,                                  # 기존 토큰 재사용
                    source_id=source_id,
                    rel=rel,
                    label=str(s.get("label") or "기본"),
                    password=None,                              # V4 에 비번 없음
                    allow_upload=False,                         # V5 신규 — 디폴트 OFF
                    allow_download=True,                        # 디폴트 ON
                    expires_at=None,
                    max_access_count=None,
                    current_access_count=0,
                    require_otp=False,
                    created_at=int(s.get("created_at") or time.time()),
                )
                links.append(link)

        # 새 파일 작성
        data = {
            "version": cls.SCHEMA_VERSION,
            "user_token": user_token,
            "links": [l.to_dict() for l in links],
            "settings": dict(_DEFAULT_SETTINGS),
        }
        try:
            new_file.parent.mkdir(parents=True, exist_ok=True)
            tmp = new_file.with_suffix(".json.tmp")
            tmp.write_text(
                json.dumps(data, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            tmp.replace(new_file)
        except OSError as e:
            logger.error("[share_v5] migrate: save new file failed: %s", e)
            raise

        # 백업
        backup_path: Optional[str] = None
        if old_file.exists():
            try:
                shutil.copy2(old_file, backup_file)
                backup_path = str(backup_file)
            except OSError as e:
                logger.warning("[share_v5] migrate: backup failed: %s", e)

        result = {
            "migrated": True,
            "links_created": len(links),
            "skipped_disabled": skipped_disabled,
            "skipped_files": skipped_files,
            "skipped_invalid": skipped_invalid,
            "user_token": user_token,
            "backup": backup_path,
        }
        logger.info("[share_v5] migration complete: %s", result)
        return result
