"""CatchBox V5 — Box 메타데이터 보안 유틸 (도어락 비번 + 외부 클라우드 URL)

설계 결정 (2026-05-11)
======================
사용자가 결정한 "단순화 풀 버전" 정책:
- PC 가 꺼져있어도 `{token}.catchbox.co.kr` 박스 메인 페이지에 접근 가능
- **입구에 도어락 1개** (선택, 기본 미설정) — 비번 미설정 시 누구나 입장 가능
- 폴더는 PC OFF 면 자동 비활성 (캐치박스 측 보안 책임 X)
- 외부 클라우드 URL 은 각 클라우드의 자체 보안 정책 따름

비밀번호 해싱 — PBKDF2-SHA256
============================
- Python (hashlib.pbkdf2_hmac) 와 Cloudflare Worker (WebCrypto API) 양쪽 호환
- 100,000 iterations · 16-byte salt · 32-byte derived key
- 저장 형식: ``"pbkdf2$<iter>$<base64_salt>$<base64_hash>"``

자동생성 정책 (한국 사용성)
=========================
- 자동 생성 ❌ — 분실 위험 + 고객지원 부담 (사용자 결정 2026-05-11)
- 사용자가 직접 입력한 비번만 해싱·저장
- 미설정 = 공개 박스 (커뮤니티/사진관/공방 등 다양한 사용 케이스 OK)
"""

from __future__ import annotations

import base64
import hashlib
import re
import secrets
import time
from typing import Any, Optional
from urllib.parse import urlparse

# ---------------------------------------------------------------------------
# PBKDF2-SHA256 도어락 비번 해싱
# ---------------------------------------------------------------------------

_PBKDF2_ITER = 100_000
_PBKDF2_SALT_BYTES = 16
_PBKDF2_HASH_BYTES = 32
_HASH_PREFIX = "pbkdf2"


def _b64encode(b: bytes) -> str:
    """URL-safe base64 인코딩 (padding 제거). Worker WebCrypto 와 호환."""
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


def _b64decode(s: str) -> bytes:
    pad = "=" * (-len(s) % 4)
    return base64.urlsafe_b64decode(s + pad)


def hash_door_password(plaintext: str) -> str:
    """평문 비번 → PBKDF2-SHA256 해시 문자열.

    Returns: ``"pbkdf2$100000$<salt_b64>$<hash_b64>"``
    """
    if not isinstance(plaintext, str) or not plaintext:
        raise ValueError("empty password")
    salt = secrets.token_bytes(_PBKDF2_SALT_BYTES)
    derived = hashlib.pbkdf2_hmac(
        "sha256",
        plaintext.encode("utf-8"),
        salt,
        _PBKDF2_ITER,
        dklen=_PBKDF2_HASH_BYTES,
    )
    return f"{_HASH_PREFIX}${_PBKDF2_ITER}${_b64encode(salt)}${_b64encode(derived)}"


def verify_door_password(plaintext: str, stored_hash: Optional[str]) -> bool:
    """저장된 해시와 평문 비교. 해시 없으면(=비번 미설정) False.

    상수 시간 비교 ``secrets.compare_digest`` 사용 → timing 공격 차단.
    """
    if not stored_hash or not plaintext:
        return False
    try:
        prefix, iter_str, salt_b64, hash_b64 = stored_hash.split("$", 3)
        if prefix != _HASH_PREFIX:
            return False
        iterations = int(iter_str)
        salt = _b64decode(salt_b64)
        expected = _b64decode(hash_b64)
    except (ValueError, TypeError):
        return False
    derived = hashlib.pbkdf2_hmac(
        "sha256",
        plaintext.encode("utf-8"),
        salt,
        iterations,
        dklen=len(expected),
    )
    return secrets.compare_digest(derived, expected)


# ---------------------------------------------------------------------------
# 외부 클라우드 URL — 형식 검증 + 정규화
# ---------------------------------------------------------------------------

# 허용 도메인 화이트리스트는 두지 않는다 — 사용자가 어떤 클라우드를 쓸지 우리가
# 알 수 없음 (테라박스, 네이버 마이박스, 드롭박스, 구글 폼, 개인 NAS 등 다양).
# 다만 http(s):// 스킴만 허용 + 호스트 존재 + 길이 제한.

_ALLOWED_SCHEMES = {"http", "https"}
_MAX_URL_LEN = 2048
_MAX_NAME_LEN = 60
_NAME_RE = re.compile(r"^[\w\s가-힣\-_·.()&!?+,]{1,60}$")


def validate_cloud_url(url: str) -> tuple[bool, str]:
    """클라우드 URL 검증.

    Returns: (ok, reason_or_normalized_url)
    """
    if not isinstance(url, str):
        return False, "url_not_string"
    s = url.strip()
    if not s:
        return False, "empty"
    if len(s) > _MAX_URL_LEN:
        return False, "too_long"
    try:
        p = urlparse(s)
    except (ValueError, TypeError):
        return False, "parse_failed"
    if p.scheme.lower() not in _ALLOWED_SCHEMES:
        return False, "scheme_not_allowed"
    if not p.netloc:
        return False, "no_host"
    # 정규화: scheme 소문자, host 소문자, fragment 제거 안 함 (decryption key 들어갈 수 있음)
    normalized = p._replace(scheme=p.scheme.lower(), netloc=p.netloc.lower()).geturl()
    return True, normalized


def validate_cloud_name(name: str) -> tuple[bool, str]:
    """클라우드 항목 표시 이름 검증."""
    if not isinstance(name, str):
        return False, "name_not_string"
    s = name.strip()
    if not s:
        return False, "empty"
    if len(s) > _MAX_NAME_LEN:
        return False, "too_long"
    if not _NAME_RE.match(s):
        return False, "invalid_chars"
    return True, s


# ---------------------------------------------------------------------------
# Cloud URL 엔트리 — dict 인터페이스 (storage 는 share_store_v5 가 담당)
# ---------------------------------------------------------------------------

_DEFAULT_ICON = "☁️"
_ALLOWED_ICONS = {"☁️", "📦", "📁", "📷", "🎬", "💼", "🏠", "👨‍👩‍👧", "🎁"}
# 2026-05-16 (CATCHBOX-CLOUD-RECOMMEND-LINKS v1.0): provider 필드 도입.
#   사용자가 어떤 외부 서비스(공유 링크 호스트)에 등록한 링크인지 표시 — 추천 카드/
#   카드 색상·로고 표시에 사용. **unique 제약 없음** — 같은 provider 무한 추가 가능.
_DEFAULT_PROVIDER = "other"
_ALLOWED_PROVIDERS = {"gdrive", "mybox", "terabox", "other"}


def make_cloud_entry(
    name: str,
    url: str,
    icon: Optional[str] = None,
    entry_id: Optional[str] = None,
    provider: Optional[str] = None,
) -> dict[str, Any]:
    """검증된 cloud URL 엔트리 dict 생성. 검증 실패 시 ValueError.

    Returns:
        ``{"id": str, "name": str, "url": str, "icon": str, "provider": str, "created_at": int}``
    """
    name_ok, name_or_reason = validate_cloud_name(name)
    if not name_ok:
        raise ValueError(f"invalid name: {name_or_reason}")
    url_ok, url_or_reason = validate_cloud_url(url)
    if not url_ok:
        raise ValueError(f"invalid url: {url_or_reason}")
    icon = icon if icon in _ALLOWED_ICONS else _DEFAULT_ICON
    prov = provider if provider in _ALLOWED_PROVIDERS else _DEFAULT_PROVIDER
    eid = entry_id or "c_" + secrets.token_urlsafe(6)
    return {
        "id": eid,
        "name": name_or_reason,
        "url": url_or_reason,
        "icon": icon,
        "provider": prov,
        "created_at": int(time.time()),
    }


def sanitize_cloud_list(items: Any) -> list[dict[str, Any]]:
    """저장 직전 cloud_urls 리스트 정제. 잘못된 엔트리는 자동 제외.

    호환성: 단순 ``{"name", "url"}`` 만 있는 옛 엔트리도 받아서 보강.
    provider 가 누락된 옛 엔트리는 자동으로 ``"other"`` 로 보강 (마이그레이션 무료).
    """
    out: list[dict[str, Any]] = []
    if not isinstance(items, list):
        return out
    seen_ids: set[str] = set()
    for it in items:
        if not isinstance(it, dict):
            continue
        name = it.get("name") or ""
        url = it.get("url") or ""
        try:
            entry = make_cloud_entry(
                name=str(name),
                url=str(url),
                icon=str(it.get("icon") or _DEFAULT_ICON),
                entry_id=str(it.get("id")) if it.get("id") else None,
                provider=str(it.get("provider")) if it.get("provider") else None,
            )
        except ValueError:
            continue
        if entry["id"] in seen_ids:
            entry["id"] = "c_" + secrets.token_urlsafe(6)
        seen_ids.add(entry["id"])
        # created_at 보존 (기존 데이터)
        if it.get("created_at"):
            try:
                entry["created_at"] = int(it["created_at"])
            except (ValueError, TypeError):
                pass
        out.append(entry)
    return out
