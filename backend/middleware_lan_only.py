"""
Stage 6-SEC (2026-04-20): LAN 전용 접근 게이트 미들웨어.

배경
----
CatchBox 은 uvicorn 을 0.0.0.0:8000 에 바인딩한다. 외부 공유 토큰을
사용자가 생성하면 UPnP/NAT-PMP 로 공인 IP:8000 이 외부에 열린다.
이때 `/share/{token}/*` 는 `_resolve_share` 로 보호되지만, 다른 모든
라우트 (`/box`, `/box/files`, `/mobile`, `/api/*`) 는 인증이 없어서
공인 IP 를 아는 누구나 쓰기 권한이 있는 UI 에 접근할 수 있었다.

이 미들웨어는:
  1. 요청의 `request.client.host` 를 확인
  2. LAN (사설망 / 루프백 / IPv6 link-local) 이면 전부 허용
  3. 외부 IP 이면 화이트리스트 경로만 허용, 나머지는 302 리다이렉트

토큰 자체가 잘못됐거나 만료된 경우 `/share/{token}` 핸들러가
다시 한 번 검증해서 `https://catchbox.co.kr` 으로 리다이렉트한다.
"""

import ipaddress
import logging
import re

from fastapi import Request
from fastapi.responses import RedirectResponse


logger = logging.getLogger(__name__)


# 외부에서 CatchBox 이 공식적으로 노출해도 되는 경로 패턴.
#   /share/{token}(/files|/player)   — 게스트 공유 페이지 (HTML)
#   /api/share/{token}/*             — 게스트 공유 API (feed/list/info/stream/thumb/zip/meta)
#                                      v4.11.3 (2026-04-23) 추가 — FastAPI router 가 prefix="/api"
#                                      로 마운트되어 실제 경로가 `/api/share/...` 였는데
#                                      기존 패턴은 `/share/...` 만 허용해서 외부 접근 시
#                                      HTML 은 떴지만 내부 API 호출 전부 302 리다이렉트 되는 치명
#                                      버그가 있었다. 로그 증상: `redirect external GET
#                                      /api/share/{token}/info ... -> catchbox.co.kr`.
#                                      토큰 유효성은 여전히 라우트 핸들러의 _resolve_share 가 검증.
#   /static/*, /assets/*      — 공유 페이지가 참조하는 정적 리소스
#   /favicon.ico              — 브라우저 자동 요청
#   /healthz                  — Cloudflare / 모니터링 헬스체크
#   /cdn-cgi/*                — Cloudflare 자체 경로 (미래 호환)
_EXTERNAL_ALLOW_PATTERNS = [
    # 2026-05-30 (사용자 0명 청소): /share/ HTML path 폐기 → /album/ 단일.
    # /api/share/ 는 backend API (thumb/stream/zip/social) 라 유지.
    re.compile(r"^/api/share/[A-Za-z0-9_\-]+(?:/.*)?$"),
    re.compile(r"^/static/.*$"),
    re.compile(r"^/assets/.*$"),
    re.compile(r"^/favicon\.ico$"),
    re.compile(r"^/healthz/?$"),
    re.compile(r"^/cdn-cgi/.*$"),
    # 2026-05-22: V5 share — 게스트가 호출하는 endpoint 만 외부 허용.
    #   증상: Phase 5.5 도입 후 CF Worker 가 proxy 한 POST 가 _CF AS IP_
    #         (104.23.x.x, 172.70.x.x) 로 PC 에 도착 → 외부 IP 로 차단 → 게스트가
    #         "PC 가 꺼져있어요" 안내. 비번/노크/업로드 share 가 _전부_ 깨졌었음.
    #   허용:
    #     /api/v5/share/upload           — 업로드 (allow_upload share)
    #     /api/v5/share/precheck         — 업로드 _전_ 중복 검사 (2026-05-23)
    #     /api/v5/share/mkdir            — 새 폴더 만들어 올리기
    #     /api/v5/share/verify-password  — 비밀번호 검증
    #     /api/v5/share/knock/request    — 노크 요청 (게스트 → PC)
    #     /api/v5/share/knock/status     — 노크 상태 polling (게스트가 승인 대기)
    #   차단 _유지_ (PC 호스트 전용):
    #     /api/v5/share/info, /settings, /links/*, /knock/decide, /links/republish, /links/remove
    re.compile(r"^/api/v5/share/upload$"),
    re.compile(r"^/api/v5/share/precheck$"),
    re.compile(r"^/api/v5/share/mkdir$"),
    re.compile(r"^/api/v5/share/verify-password$"),
    re.compile(r"^/api/v5/share/knock/request$"),
    re.compile(r"^/api/v5/share/knock/status$"),
    # Phase 6-A (2026-05-23): Unified Uploader — 게스트 share v5 도 사용 가능
    re.compile(r"^/api/upload/(start|chunk|finish|cancel|status)$"),
    # 공유 앨범 v6 — 단일 path /album/{token}?k= (2026-05-30 청소 완료)
    re.compile(r"^/album/[A-Za-z0-9_\-]+/?$"),
    re.compile(r"^/api/v5/share/album/.*$"),
    re.compile(r"^/api/v5/share/social/.*$"),
    # Phase G-1 P0-3 (2026-05-29): 외부 게스트 share 방 WebSocket — 댓글/좋아요 실시간
    re.compile(r"^/api/v5/share/social/ws/?$"),
    # 2026-05-29: /sample 라우트 폐기 — 테스트 완료, 외부 노출 우려로 whitelist 제거.
]

# 외부 접근 차단 시 유도할 브랜드 홈페이지 — Cloudflare Pages 메인.
BRAND_HOME_URL = "https://catchbox.co.kr"
# Phase 5-R19 (2026-05-23): 공유 link 가 _차단된 상태_ 에서 외부 접근 시 유도할 안내 페이지.
# 사용자 의도: "왜 잘 열리던 폴더가 안 열리지? 캐치박스가 해킹했나?" 같은 오해 방지.
EXPIRED_PAGE_URL = "https://catchbox.co.kr/expired"

# Phase 6-U50.2 (2026-05-26): LAN Token Gate cookie session.
#   첫 진입 시 ?u= 검증 통과 → cookie 발급 → 이후 cookie 만으로 통과.
#   사용자 동선: 폰 QR 1회 스캔 → 30일 cookie → 즐겨찾기 영구 사용.
LAN_SESSION_COOKIE = "cb_lan_session"
LAN_SESSION_TTL_SEC = 30 * 24 * 60 * 60  # 30일

# share path 패턴 — 이거 매칭되면 차단 시 expired 페이지로
# 2026-05-30 (사용자 0명 청소): /share/ HTML 폐기, /album/ 단일.
_SHARE_PATH_PATTERNS = [
    re.compile(r"^/album/[A-Za-z0-9_\-]+/?$"),
    re.compile(r"^/api/share/[A-Za-z0-9_\-]+(?:/.*)?$"),
    re.compile(r"^/api/v5/share/.*$"),
    re.compile(r"^/file/.*$"),
    re.compile(r"^/thumb/.*$"),
    # 칸5-C: 공유박스 경로도 차단 시 expired 페이지로 (브랜드홈 아님).
    re.compile(r"^/(?:api/)?box/[A-Za-z0-9_\-]+(?:/.*)?$"),
]


# 칸5-C (2026-06-04): 공유박스 외부 경로 — /box/{key}(HTML) + /api/box/{key}/*(데이터).
#   🔴 _공개(is_public) 박스만_ 외부 허용. 비공개 박스는 외부 차단(LAN 은 그대로).
_BOX_PATH_RE = re.compile(r"^/(?:api/)?box/([A-Za-z0-9_\-]+)(?:/.*)?$")


def _box_key_from_path(path: str):
    m = _BOX_PATH_RE.match(path)
    return m.group(1) if m else None


# B안 (2026-06-13): 외부 가져오기(/mobile) 토큰 게이트 경로.
#   외부 IP 는 이 경로들에 _토큰(쿠키/?u=)_ 있어야 통과. LAN 은 위에서 이미 면제.
#   삭제 완료된 폴더브라우즈(base-dir/list)·저장위치변경(save-paths/set)·/mobile-explorer 는
#   애초에 경로가 없으므로 토큰이 있어도 외부 접근 불가(404). 가져오기·채팅·업로드만 허용.
_MOBILE_EXTERNAL_PATTERNS = [
    re.compile(r"^/mobile(?:/.*)?$"),            # /mobile, /mobile/chat (HTML)
    re.compile(r"^/api/mobile(?:[/-].*)?$"),     # /api/mobile/*, /api/mobile-status, /api/mobile-chat/*, /api/mobile-remote-download
    re.compile(r"^/api/catchlink/.*$"),          # 채팅 timeline/post/file/zip/msg
    re.compile(r"^/api/ws/mobile.*$"),           # 채팅·상태 WebSocket
    re.compile(r"^/api/transfer-sessions/.*$"),  # 전송 기록
    re.compile(r"^/api/og-preview$"),            # 링크 미리보기 (채팅)
    re.compile(r"^/api/auto-catch$"),            # 링크 자동 인식 (채팅)
]


def _is_mobile_external_path(path: str) -> bool:
    for pat in _MOBILE_EXTERNAL_PATTERNS:
        if pat.match(path):
            return True
    return False


def _is_share_path(path: str) -> bool:
    for pat in _SHARE_PATH_PATTERNS:
        if pat.match(path):
            return True
    return False


def _redirect_target(path: str) -> str:
    """차단 응답으로 보낼 URL — share 관련이면 expired, 그 외 브랜드 홈."""
    return EXPIRED_PAGE_URL if _is_share_path(path) else BRAND_HOME_URL


def _is_lan_client(host: str) -> bool:
    """요청이 LAN / localhost / link-local 에서 왔는지 판정.

    True 기준 (허용):
      - 127.0.0.0/8 (루프백)
      - 10.0.0.0/8, 172.16.0.0/12, 192.168.0.0/16 (RFC1918 사설망)
      - 169.254.0.0/16 (link-local)
      - ::1 (IPv6 루프백)
      - fe80::/10 (IPv6 link-local)
      - fc00::/7 (IPv6 unique local)
    False 기준 (차단 대상):
      - 공인 IPv4 (예: 175.207.47.120)
      - 공인 IPv6 (2000::/3 등)
      - host 가 빈 문자열인 경우 (안전 차단)
    """
    if not host:
        return False
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        return False
    return bool(ip.is_loopback or ip.is_private or ip.is_link_local)


def _external_allowed(path: str) -> bool:
    """외부 IP 에서 접근 허용할 경로인지 패턴 매칭."""
    for pat in _EXTERNAL_ALLOW_PATTERNS:
        if pat.match(path):
            return True
    return False


async def lan_only_middleware(request: Request, call_next):
    """FastAPI HTTP 미들웨어 — 외부 IP 에서 오는 비허용 경로를 302 리다이렉트.

    사용 예 (main.py create_app):
        from backend.middleware_lan_only import lan_only_middleware
        app.middleware("http")(lan_only_middleware)

    Phase 5-R18 (2026-05-23): 마스터 스위치 OFF 시 _외부 IP 일체 차단_.
        화이트리스트 무시. 발급된 share link URL 도 게스트 못 들어옴.
        사용자가 "외부 공유 끔" 의도 = 게스트 진입 _완전 stop_ (link 보존, 다시 ON 누르면 즉시 복귀).
        LAN 은 영향 0 (사용자 본인 PC/폰은 계속 작동).
    """
    host = request.client.host if request.client else ""
    if _is_lan_client(host):
        # Phase 6-U93 (2026-05-27): LAN 토큰 검증 _전면 폐기_ — 무조건 통과.
        #   사용자 결정: PC ON/OFF 환경 차이로 진단/디버깅 비용 폭증.
        #   출시 후 안정화 시 재검토. lan_token.py 모듈은 보존 (재활성용).
        try:
            ip = ipaddress.ip_address(host)
            if ip.is_loopback or ip.is_private or ip.is_link_local:
                return await call_next(request)
        except ValueError:
            pass
        return await call_next(request)

    # Phase 5-R18: 외부 IP — 마스터 스위치 enabled=False 면 화이트리스트 무시하고 일체 차단
    # Fix 1 (2026-05-29): config 키 미존재 시 _자동 마이그레이션_ (트레이뷰 status 호출 대기 X).
    #   증상: 부팅 직후 ~5초 동안 트레이뷰가 status 호출 _전_ 외부 게스트가 들어오면
    #         config = None → middleware default False → /expired 페이지로 redirect.
    #         사용자 보고 "캐치박스 켜져있는데 만료 페이지 보임" 의 가장 큰 원인.
    #   해결: middleware 가 첫 외부 진입 시 V5 store 보고 자동 결정 + config 저장.
    #         V5 링크 ≥ 1 → master_on = True (마이그레이션)
    #         V5 링크 0  → master_on = False (옛 동작 유지)
    #   사용자 확정 (2026-05-29): 캐치박스 종료 시 master OFF _안 시킴_ (옛 폐기 동작).
    #         shutdown / startup 어디서도 enabled 변경 코드 _없음_ 확인.
    try:
        state = request.app.state.app_state
        cfg = state.config
        raw = cfg.get("external_share_enabled")
        if raw is None:
            # 첫 외부 진입 — 자동 마이그레이션
            try:
                store = getattr(state, "_share_v5", None)
                has_links = store is not None and len(store.list_links()) > 0
            except Exception:
                has_links = False
            try:
                cfg.set("external_share_enabled", has_links)
            except Exception:
                pass
            master_on = has_links
            logger.info(
                "[lan_only] auto-migrated external_share_enabled=%s (V5 links=%s)",
                has_links, "yes" if has_links else "no",
            )
        else:
            master_on = bool(raw)
    except Exception:
        master_on = False  # state 접근 실패 시 안전 측 (차단)

    path = request.url.path

    if not master_on:
        # share path 면 expired 페이지 (사용자가 "왜 안 열리지?" 오해 방지)
        target = _redirect_target(path)
        logger.info(
            "lan_only: master OFF, blocking external %s %s %s -> %s",
            request.method, path, host, target,
        )
        return RedirectResponse(url=target, status_code=302)

    # B안 (2026-06-13): 외부 가져오기 토큰 게이트 — 외부 IP 가 /mobile(+채팅/업로드) 접근 시
    #   쿠키(cb_lan_session) 우선 검증 → 없으면 ?u={lan_token} 검증 → 통과 시 쿠키 발급(30일).
    #   토큰 없거나 틀리면 차단(랜딩). LAN 은 위에서 이미 통과(토큰 면제 — 옛 실수 회피).
    #   👉 지인이 QR(공인IP+?u=토큰) 스캔하면 진입, IP만 아는 외부인은 토큰 없어 차단.
    if _is_mobile_external_path(path):
        try:
            from backend.lan_token import get_lan_token_store
            store = get_lan_token_store(state)
        except Exception:
            store = None
            logger.debug("[lan_only] lan_token store unavailable", exc_info=True)
        if store is not None:
            cookie_tok = (request.cookies.get(LAN_SESSION_COOKIE) or "").strip()
            if cookie_tok and store.verify(cookie_tok):
                return await call_next(request)
            qtok = (request.query_params.get("u") or "").strip()
            if qtok and store.verify(qtok):
                resp = await call_next(request)
                try:
                    resp.set_cookie(
                        LAN_SESSION_COOKIE, qtok,
                        max_age=LAN_SESSION_TTL_SEC, path="/",
                        httponly=True, samesite="lax",  # HTTP 직결이라 secure=False
                    )
                except Exception:
                    logger.debug("[lan_only] set_cookie failed", exc_info=True)
                return resp
        logger.info(
            "lan_only: external mobile blocked (no/invalid token) %s %s %s",
            request.method, path, host,
        )
        return RedirectResponse(url=BRAND_HOME_URL, status_code=302)

    # 칸5-C (2026-06-04): 공유박스 외부 접근 — _공개(is_public) 박스만_ 허용.
    #   /box/{key}(HTML) + /api/box/{key}/*(데이터). 비공개 박스는 외부 차단(LAN 영향 0).
    #   🔴 master ON 이어도 다른 공개 박스의 존재가 _이 비공개 박스_ 를 노출하면 안 됨 → key 별 검증.
    box_key = _box_key_from_path(path)
    if box_key is not None:
        try:
            hi = getattr(state, "_hub_index", None)
            sh = hi.get_share_by_key(box_key) if hi is not None else None
        except Exception:
            sh = None
            logger.debug("[lan_only] box visibility lookup failed", exc_info=True)
        if sh and sh.get("is_public"):
            return await call_next(request)
        logger.info(
            "lan_only: external box blocked (not public) %s %s %s -> %s",
            request.method, path, host, EXPIRED_PAGE_URL,
        )
        return RedirectResponse(url=EXPIRED_PAGE_URL, status_code=302)

    if _external_allowed(path):
        # 외부 IP 이지만 토큰 경로 / 정적 리소스 / 헬스체크 는 통과
        return await call_next(request)

    # 외부 IP 가 내부 전용 라우트에 접근 시도 — 브랜드 홈으로 302
    logger.info(
        "lan_only: redirect external %s %s %s -> %s",
        request.method, path, host, BRAND_HOME_URL,
    )
    return RedirectResponse(url=BRAND_HOME_URL, status_code=302)
