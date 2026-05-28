"""
CatchBox - Preview / Analyze Module

URL 프리뷰(OG 메타), 미디어 스캔 stub 라우트.

분리 경위: 2026-04-17 리팩토링 2단계 (backend/api.py 6,600줄 → 모듈 분리) 2번째 추출.
엔드포인트:
  - POST /og-preview        : OG/메타 태그 수집 → 리치 링크 프리뷰
  - POST /media-scan        : 미디어 분석 stub (항상 disabled — 레거시 호환)
  - POST /analyze           : 분석 stub (항상 disabled — 레거시 호환)
  - POST /detect-url-type   : URL 타입 감지 stub (항상 "single")
"""

import asyncio
import logging

from fastapi import APIRouter, Request
from pydantic import BaseModel

logger = logging.getLogger("catchbox.api.preview")


def normalize_url(url: str) -> str:
    """URL 정규화 — 빈 입력 보호 + https:// 자동 보충."""
    if not url:
        return ""
    s = url.strip()
    if not s:
        return ""
    if not (s.startswith("http://") or s.startswith("https://")):
        s = "https://" + s
    return s

router = APIRouter()


# ---------------------------------------------------------------------------
# OG preview dependency self-check
# Phase 6-D6 (2026-05-24): top-level `import curl_cffi` + `import metadata_parser`
#   가 부팅 시 ~1.5s 소비 (curl_cffi 가 cffi/libcurl 초기화 무거움).
#   해결: importlib.util.find_spec — 모듈 _load 없이_ 존재 여부만 체크 (수 ms).
#   실제 모듈 load 는 사용처 (line 58, 258) 의 lazy import 가 처리.
#   첫 OG fetch 시 ~1s lag 가능하지만, 어차피 네트워크 fetch 자체가 0.5~2s 라
#   사용자 체감 거의 0.
# ---------------------------------------------------------------------------
import importlib.util as _impu
_og_deps = {
    "curl_cffi":       _impu.find_spec("curl_cffi") is not None,
    "metadata_parser": _impu.find_spec("metadata_parser") is not None,
}

_og_deps_str = " ".join(f"{k}={'ok' if v else 'MISSING'}" for k, v in _og_deps.items())
logger.debug(f"[OG] deps: {_og_deps_str}")
if not _og_deps["curl_cffi"]:
    logger.warning("[OG] ⚠ curl_cffi 미설치 — Cloudflare 사이트 프리뷰가 제한됩니다.")
if not _og_deps["metadata_parser"]:
    logger.warning("[OG] ⚠ metadata_parser 미설치 — 링크 프리뷰가 비활성됩니다. pip install metadata_parser")


def _extract_with_metadata_parser(html_text: str, url: str):
    """metadata_parser v1.0 API로 HTML에서 프리뷰 추출. 실패 시 None."""
    if not _og_deps["metadata_parser"]:
        return None
    try:
        import metadata_parser as mp
        page = mp.MetadataParser(
            html=html_text,
            url=url,
            search_head_only=False,
            support_malformed=True,
        )
        pr = page.parsed_result  # v1.0: parsed_result 통해 접근

        # ── helper: 여러 strategy를 순회해 첫 유효값 반환 ──
        def _first(field: str, strategies=None):
            """select_first_match → 실패 시 get_metadatas dict 탐색."""
            if strategies is None:
                strategies = [["og"], ["meta"], ["twitter"], ["page"]]
            for strat in strategies:
                try:
                    val = pr.select_first_match(field, strategy=strat)
                    if val and str(val).strip():
                        return str(val).strip()
                except Exception:
                    pass
            # fallback: metadata dict 직접 접근
            try:
                md = pr.metadata
                for ns in ("og", "meta", "twitter", "page"):
                    if ns in md and field in md[ns]:
                        v = md[ns][field]
                        if isinstance(v, list):
                            v = v[0] if v else ""
                        v = str(v).strip()
                        if v:
                            return v
            except Exception:
                pass
            return ""

        # ── title ──
        title = _first("title")
        logger.info(f"[OG] metadata_parser title='{title[:60]}'" if title else "[OG] metadata_parser title=(empty)")

        # ── description ──
        desc = _first("description")
        logger.info(f"[OG] metadata_parser desc='{desc[:60]}'" if desc else "[OG] metadata_parser desc=(empty)")

        # ── image: get_metadata_link 우선 (절대URL 보장) ──
        image = ""
        try:
            image = pr.get_metadata_link("image", allow_encoded_uri=True) or ""
        except Exception:
            pass
        if not image:
            image = _first("image")
        # 프로토콜 보정
        if image and image.startswith("//"):
            image = "https:" + image
        logger.info(f"[OG] metadata_parser image='{image[:80]}'" if image else "[OG] metadata_parser image=(empty)")

        # ── site_name ──
        site_name = _first("site_name")

        # ── 성공 판정: title 또는 image 중 하나라도 유효 ──
        if not title and not image:
            logger.info(f"[OG] metadata_parser insufficient: title='{title}' image='{image}' desc='{desc[:40]}'")
            return None

        return {
            "title": title[:200],
            "description": desc[:300],
            "image": image,
            "site_name": site_name,
        }
    except Exception as e:
        logger.warning(f"[OG] metadata_parser failed: {url} | {type(e).__name__}: {e}")
        return None


# 쇼핑몰 도메인 판별 상수
_SHOPPING_SITE_TYPES = frozenset({"coupang", "gmarket", "11st"})
_SHOPPING_LABELS = {
    "coupang": "쿠팡 상품 링크",
    "gmarket": "G마켓 상품 링크",
    "11st": "11번가 상품 링크",
}


# ---------------------------------------------------------------------------
# Request models
# ---------------------------------------------------------------------------

class AnalyzeRequest(BaseModel):
    url: str


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------

@router.post("/og-preview")
async def og_preview(req: AnalyzeRequest):
    """
    URL의 OG/메타 태그를 수집하여 리치 링크 프리뷰 데이터를 반환한다.
    파이프라인: curl_cffi fetch → metadata_parser 파싱 → 실패 시 minimal card.
    """
    from urllib.parse import urlparse as _urlparse

    url = normalize_url(req.url)
    result = {
        "url": url, "title": "", "description": "", "image": "",
        "domain": "", "downloadable": False,
        "price": "", "brand": "", "site_type": "", "final_url": url,
        # 진단 필드
        "fetch_client": "", "fetch_status": None,
        "degraded_reason": "", "preview_level": "rich",
    }
    try:
        _u = _urlparse(url)
        result["domain"] = _u.hostname.replace("www.", "") if _u.hostname else ""
    except Exception:
        pass

    # ── 사이트 타입 판별 ──
    def _detect_site_type(domain_str):
        dl = domain_str.lower()
        if "coupang.com" in dl: return "coupang"
        if "gmarket.co.kr" in dl or "gmarket.com" in dl: return "gmarket"
        if "11st.co.kr" in dl: return "11st"
        if "youtube.com" in dl or "youtu.be" in dl: return "youtube"
        if "naver.com" in dl: return "naver"
        if "ohou.se" in dl or "ozip.me" in dl or "ohou.com" in dl: return "ohou"
        return ""

    result["site_type"] = _detect_site_type(result["domain"])
    logger.info(f"[OG] Start: {url} | domain={result['domain']} site_type={result['site_type']}")

    # ── 2026-05-28 v1: catchbox.co.kr/s/* (V5 공유링크) Worker OG fetch ──
    # 사용자가 채팅에 share URL 직접 입력하면 fetch_og_for_text → 여기 도착.
    # 옛 코드: _고정 OG_ ("캐치박스 공유 링크" / "공유된 사진·영상·파일을 확인하세요")
    #          → 진짜 폴더 정보 (folder/count/size/copy) 무시.
    # 새 코드: Worker (catchbox-internal-og UA 박아서 isOgBot 분기 트리거) fetch →
    #          KV OG_META 기반 동적 OG HTML 응답 → 진짜 폴더 정보 parse.
    #          Worker 응답 실패/parse 실패 시 _기존 fallback_ 유지.
    try:
        _path = _urlparse(url).path or ""
        if result["domain"] == "catchbox.co.kr" and _path.startswith("/s/"):
            _og_extracted = False
            try:
                import html as _html
                import re as _re
                from urllib.request import Request as _Request, urlopen as _urlopen
                req = _Request(url, headers={
                    "User-Agent": "Mozilla/5.0 (compatible; catchbox-internal-og/1.0)",
                })
                with _urlopen(req, timeout=3) as resp:
                    raw = resp.read().decode("utf-8", errors="replace")
                m_title = _re.search(r'property="og:title"\s+content="([^"]+)"', raw)
                m_desc  = _re.search(r'property="og:description"\s+content="([^"]+)"', raw)
                m_img   = _re.search(r'property="og:image"\s+content="([^"]+)"', raw)
                if m_title:
                    result["title"]       = _html.unescape(m_title.group(1))
                    result["description"] = _html.unescape(m_desc.group(1)) if m_desc else ""
                    result["image"]       = _html.unescape(m_img.group(1)) if m_img else "https://catchbox.co.kr/og-share.png?v=20260516"
                    result["preview_level"] = "rich"
                    result["fetch_client"]  = "worker-og"
                    result["fetch_status"]  = 200
                    result["downloadable"]  = None
                    logger.info(f"[OG] catchbox.co.kr/s/* Worker OG: {result['title'][:30]!r}")
                    _og_extracted = True
                    return {"success": True, "data": result}
            except Exception as _e:
                logger.debug(f"[OG] catchbox.co.kr/s/* Worker fetch failed: {_e}")

            # fallback (Worker fetch 실패 또는 OG meta KV 미스)
            if not _og_extracted:
                result["title"]       = "캐치박스 공유 링크"
                result["description"] = "공유된 사진·영상·파일을 확인하세요"
                result["image"]       = "https://catchbox.co.kr/og-share.png?v=20260516"
                result["preview_level"] = "rich"
                result["fetch_client"]  = "shortcut-fallback"
                result["fetch_status"]  = 200
                logger.info(f"[OG] catchbox.co.kr/s/* fallback applied: {url}")
                result["downloadable"] = None
                return {"success": True, "data": result}
    except Exception:
        pass

    # ── HTTP fetch (curl_cffi → requests → urllib) ──
    def _fetch_html():
        nonlocal result
        headers = {
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                          "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8,en;q=0.7",
            "Accept-Encoding": "gzip, deflate, br",
            "Upgrade-Insecure-Requests": "1",
        }

        def _update_final_url(final_url):
            nonlocal result
            if final_url and str(final_url) != url:
                result["final_url"] = str(final_url)
                try:
                    _fu = _urlparse(str(final_url))
                    new_domain = _fu.hostname.replace("www.", "") if _fu.hostname else ""
                    if new_domain:
                        result["domain"] = new_domain
                        new_type = _detect_site_type(new_domain)
                        if new_type:
                            result["site_type"] = new_type
                except Exception:
                    pass

        def _decode_body(raw_bytes, content_type=""):
            _enc = None
            if "charset=" in content_type:
                _enc = content_type.split("charset=")[-1].split(";")[0].strip()
            if not _enc:
                import re as _re_enc
                cm = _re_enc.search(rb'charset=["\']?([a-zA-Z0-9_-]+)', raw_bytes[:3000])
                if cm:
                    _enc = cm.group(1).decode("ascii", errors="ignore")
            encodings = [_enc] if _enc else []
            encodings.extend(["utf-8", "euc-kr", "cp949", "latin-1"])
            for enc in encodings:
                try:
                    return raw_bytes.decode(enc)
                except Exception:
                    continue
            return raw_bytes.decode("utf-8", errors="replace")

        # ── 방법 1: curl_cffi (Chrome TLS 핑거프린트) ──
        try:
            from curl_cffi import requests as cffi_req
            resp = cffi_req.get(
                url, headers=headers, timeout=7,
                impersonate="chrome131",
                allow_redirects=True, verify=False,
            )
            _update_final_url(str(resp.url))
            result["fetch_client"] = "curl_cffi"
            result["fetch_status"] = resp.status_code
            if resp.status_code < 400:
                html = _decode_body(resp.content, resp.headers.get("Content-Type", ""))
                logger.info(f"[OG] fetch ok: curl_cffi HTTP {resp.status_code}, {len(html)} chars")
                return html
            else:
                logger.warning(f"[OG] curl_cffi HTTP {resp.status_code}")
                result["degraded_reason"] = "cloudflare_blocked"
        except ImportError:
            result["degraded_reason"] = "missing_curl_cffi"
        except Exception as e:
            logger.warning(f"[OG] curl_cffi failed: {e}")

        # ── 방법 2: requests ──
        try:
            import requests as req_lib
            resp = req_lib.get(url, headers=headers, timeout=7, verify=False, allow_redirects=True)
            _update_final_url(resp.url)
            result["fetch_client"] = "requests"
            result["fetch_status"] = resp.status_code
            if resp.status_code < 400:
                html = _decode_body(resp.content, resp.headers.get("Content-Type", ""))
                logger.info(f"[OG] fetch ok: requests HTTP {resp.status_code}, {len(html)} chars")
                result["degraded_reason"] = ""
                return html
        except Exception as e:
            logger.warning(f"[OG] requests failed: {e}")

        # ── 방법 3: urllib ──
        try:
            import urllib.request as _urlreq2
            import ssl as _ssl
            ctx = _ssl.create_default_context()
            ctx.check_hostname = False
            ctx.verify_mode = _ssl.CERT_NONE
            req2 = _urlreq2.Request(url, headers=headers)
            with _urlreq2.urlopen(req2, timeout=7, context=ctx) as resp:
                _update_final_url(resp.url)
                result["fetch_client"] = "urllib"
                result["fetch_status"] = resp.status
                if resp.status < 400:
                    import gzip, zlib
                    raw = resp.read(200000)
                    ce = resp.headers.get("Content-Encoding", "").lower()
                    if ce == "gzip":
                        try: raw = gzip.decompress(raw)
                        except Exception: pass
                    elif ce == "deflate":
                        try: raw = zlib.decompress(raw, -zlib.MAX_WBITS)
                        except Exception:
                            try: raw = zlib.decompress(raw)
                            except Exception: pass
                    html = _decode_body(raw, resp.headers.get("Content-Type", ""))
                    logger.info(f"[OG] fetch ok: urllib {len(html)} chars")
                    result["degraded_reason"] = ""
                    return html
        except Exception as e:
            logger.warning(f"[OG] urllib failed: {e}")

        if not result["degraded_reason"]:
            result["degraded_reason"] = "fetch_failed"
        return ""

    # ── 실행: fetch → metadata_parser → minimal ──
    html_text = None
    try:
        html_text = await asyncio.to_thread(_fetch_html)
    except Exception as e:
        logger.warning(f"[OG] Fetch error: {e}")

    if html_text and _og_deps["metadata_parser"]:
        logger.info(f"[OG] metadata_parser start: {url}")
        try:
            mp_result = await asyncio.to_thread(
                _extract_with_metadata_parser, html_text, result["final_url"])
            if mp_result and (mp_result["title"] or mp_result["image"]):
                result["title"] = mp_result["title"]
                result["description"] = mp_result["description"]
                result["image"] = mp_result["image"]
                if mp_result["site_name"] and not result["domain"]:
                    result["domain"] = mp_result["site_name"]
                result["fetch_client"] = (result.get("fetch_client") or "") + "+metadata_parser"
                logger.info(f"[OG] metadata_parser success: title='{result['title'][:50]}' img={bool(result['image'])}")
            else:
                logger.info(f"[OG] metadata_parser insufficient → minimal fallback")
        except Exception as e:
            logger.warning(f"[OG] metadata_parser exception: {type(e).__name__}: {e}")
    elif not html_text:
        logger.warning(f"[OG] Empty HTML for {url}")

    # ── preview_level 판별 ──
    has_title = bool(result["title"])
    has_image = bool(result["image"])
    has_desc  = bool(result["description"])

    if has_title and (has_image or has_desc):
        result["preview_level"] = "rich"
    elif has_title:
        result["preview_level"] = "basic"
    else:
        result["preview_level"] = "minimal"

    # ── minimal fallback: 쇼핑몰이면 라벨 카드, 일반이면 도메인 표시 ──
    if result["preview_level"] == "minimal":
        site = result.get("site_type", "")
        if site in _SHOPPING_SITE_TYPES:
            result["title"] = _SHOPPING_LABELS.get(site, "상품 링크")
            result["description"] = "미리보기가 제한될 수 있어요"
        elif not result["title"] and result["domain"]:
            result["title"] = result["domain"]
        logger.info(f"[OG] minimal fallback: site={site} title='{result['title'][:40]}'")

    logger.info(f"[OG] Result: level={result['preview_level']} client={result['fetch_client']} "
                f"degraded={result['degraded_reason']} title='{result['title'][:40]}'")

    result["downloadable"] = None
    return {"success": True, "data": result}


@router.post("/media-scan")
async def media_scan(req: AnalyzeRequest, request: Request):
    """
    영상 다운로드 기능이 폐기되어 항상 downloadable=False 를 반환하는 stub.
    레거시 호출 (모바일 / 외부 클라이언트) 보호용.
    """
    return {
        "success": True,
        "downloadable": False,
        "media_ready": False,
        "reason": "feature_disabled",
        "reason_message": "캐치박스는 영상 다운로드를 제공하지 않습니다.",
        "data": None,
    }


@router.post("/analyze")
async def analyze_url(req: AnalyzeRequest, request: Request):
    """분석 기능 폐기. 레거시 클라이언트 보호용 stub."""
    return {"success": False, "error": "feature_disabled"}


@router.post("/detect-url-type")
async def detect_url_type_endpoint(req: AnalyzeRequest):
    """URL 타입 감지 stub — 항상 'single' (레거시 호환)."""
    return {"success": True, "url_type": "single"}
