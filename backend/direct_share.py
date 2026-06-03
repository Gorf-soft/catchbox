"""
CatchBox V4 — Direct Share Engine
외부 경로 자동 탐색·유지 엔진.

main.py 에서 추출 (Phase 1 리팩토링):
  - Orchestrator: recompute_direct_external_route()
  - Control Panel: retry_all / toggle / set_route_mode / set_protocols
  - Protocol handlers: UPnP / IPv6
  - Refresh workers: 2개 백그라운드 스레드 (fail-fast 후 활성된 것만)

2026-05-22: NAT-PMP / PCP 제거 (외부 AI Gemini + ChatGPT 합의).
  - 한국 시장 NAT-PMP/PCP 커버리지 사실상 0% (Apple AirPort / 최신 라우터만)
  - drift 제거 + fail-fast 패턴: no_igd_found / no_ipv6_candidate 시 worker 안 띄움
  - 자세히: project_direct_share_simplified.md

의존 방향:
  direct_share.py → net_diag.py, upnp_client.py
  api.py → direct_share.py (정방향, 순환 없음)
  main.py → direct_share.py (init 호출만)
"""

import logging
import threading
import time

logger = logging.getLogger("catchbox.direct_share")

# ── app_state 주입 ─────────────────────────────────────────────────────
# main.py 에서 init(app_state) 1회 호출. 모든 함수는 _app 을 통해 접근.

_app = None  # type: ignore


def init(app_state):
    """main.py 부트스트랩에서 1회 호출. app_state 참조를 주입한다."""
    global _app
    _app = app_state
    logger.debug("[direct-share] engine initialized")


# =========================================================================
# Phase 2: Config 메모리 캐시
# =========================================================================
# recompute / worker 가 매번 JSON 읽지 않도록 AppState 필드를 캐시로 사용.
# 설정 변경 시에만 config.set() + 캐시 갱신.

def load_config_cache():
    """앱 시작 시 config → AppState 캐시 1회 로드."""
    _app.ds_enabled        = _app.config.get("direct_share_enabled", True)
    _app.ds_route_mode     = _app.config.get("direct_share_route_mode", "auto")
    _app.ds_manual_source  = _app.config.get("direct_share_manual_source", "")
    _app.ds_ipv6_enabled   = _app.config.get("direct_share_ipv6_enabled", True)
    _app.ds_upnp_enabled   = _app.config.get("direct_share_upnp_enabled", True)
    logger.debug(
        f"[direct-share] config cache loaded: enabled={_app.ds_enabled} "
        f"mode={_app.ds_route_mode}"
    )


# =========================================================================
# Phase 3: Recompute Lock
# =========================================================================

_recompute_lock = threading.Lock()


def _external_master_on() -> bool:
    """외부 공유 마스터 ON 여부 (= 공개 박스 ≥1개). 2026-06-03 5-A.
    OFF 면 UPnP/IPv6 탐지·감시·KV 등록 _전부 skip_ → 외부 안 쓰는 유저 CF 간섭 0."""
    try:
        return bool(_app.config.get("external_share_enabled", False))
    except Exception:
        return False


def _kv_sync_on_change():
    """Stage 6-SYNC (2026-04-20): 외부 URL 변경 시 Cloudflare KV 갱신.
    백그라운드 스레드 문맥이므로 동기 헬퍼 사용. 실패는 log + swallow.
    """
    try:
        from backend.cloudflare_kv import push_all_active_shares_sync
        push_all_active_shares_sync(_app)
    except Exception:
        logger.debug("[direct-share] kv_sync_on_change failed", exc_info=True)


# =========================================================================
# Orchestrator — 외부 경로 단일 선택 엔진
# =========================================================================
#
# 우선순위: explicit(100) > ipv6(90) > upnp(80)
# 2026-05-22: NAT-PMP(70), PCP(60) 제거 (한국 시장 커버리지 0%).

def recompute_direct_external_route():
    """
    모든 외부 경로 후보를 평가하고 최상위 1개를 선택하여
    _app.direct_external_base_url / source / ready / reason 을 갱신한다.
    """
    with _recompute_lock:
        _recompute_impl()


def _recompute_impl():
    """Lock 내부 실행 — 캐시된 config 필드만 참조 (파일 I/O 없음)."""
    route_mode     = getattr(_app, "ds_route_mode", "auto")
    manual_source  = getattr(_app, "ds_manual_source", "")
    ipv6_enabled   = getattr(_app, "ds_ipv6_enabled", True)
    upnp_enabled   = getattr(_app, "ds_upnp_enabled", True)

    candidates = []  # (priority, source, url, reason)

    # 1. explicit (config 기반 수동 설정 — 항상 포함)
    try:
        ext_base = _app.config.get("external_share_base_url", "")
        ext_ready = _app.config.get("external_share_ready", False)
        if ext_ready and ext_base:
            candidates.append((100, "explicit", ext_base, "explicit_ready"))
    except Exception:
        pass

    # 2. IPv6
    if ipv6_enabled and _app.ipv6_direct_ready and _app.ipv6_external_candidate:
        candidates.append((90, "ipv6", _app.ipv6_external_candidate, "ipv6_verified"))

    # 3. UPnP
    if upnp_enabled and _app.upnp_mapped and _app.upnp_wan_public and _app.upnp_external_ip:
        url = f"http://{_app.upnp_external_ip}:{_app.upnp_external_port}"
        candidates.append((80, "upnp", url, "upnp_public"))

    # ── 최종 선택 ────────────────────────────────────────────
    if route_mode == "manual" and manual_source:
        manual_candidates = [c for c in candidates if c[1] == manual_source]
        if manual_candidates:
            best = manual_candidates[0]
            _pri, _src, _url, _reason = best
            changed = (
                _app.direct_external_source != _src
                or _app.direct_external_base_url != _url
            )
            _app.direct_external_base_url = _url
            _app.direct_external_source = _src
            _app.direct_external_ready = True
            _app.direct_external_reason = f"manual_{_reason}"
            if changed:
                logger.info(
                    f"[direct-share] route selected: source={_src} url={_url} "
                    f"reason=manual_{_reason} mode=manual"
                )
                _kv_sync_on_change()
        else:
            was_ready = _app.direct_external_ready
            _app.direct_external_base_url = ""
            _app.direct_external_source = ""
            _app.direct_external_ready = False

            _enabled_map = {
                "ipv6": ipv6_enabled, "upnp": upnp_enabled,
            }
            if manual_source in _enabled_map and not _enabled_map[manual_source]:
                _app.direct_external_reason = f"manual_{manual_source}_disabled"
                if was_ready:
                    logger.info(f"[direct-share] manual source disabled: {manual_source}")
            else:
                _app.direct_external_reason = f"manual_{manual_source}_unavailable"
                if was_ready:
                    logger.info(f"[direct-share] manual source not ready: {manual_source}")
    else:
        # auto 모드
        if candidates:
            candidates.sort(key=lambda c: c[0], reverse=True)
            best = candidates[0]
            _pri, _src, _url, _reason = best
            changed = (
                _app.direct_external_source != _src
                or _app.direct_external_base_url != _url
            )
            _app.direct_external_base_url = _url
            _app.direct_external_source = _src
            _app.direct_external_ready = True
            _app.direct_external_reason = _reason
            if changed:
                logger.info(
                    f"[direct-share] route selected: source={_src} url={_url} "
                    f"reason={_reason} (candidates={len(candidates)})"
                )
                _kv_sync_on_change()
            for c in candidates:
                logger.debug(
                    f"[direct-share]   candidate: pri={c[0]} source={c[1]} url={c[2]}"
                )
        else:
            was_ready = _app.direct_external_ready
            _app.direct_external_base_url = ""
            _app.direct_external_source = ""
            _app.direct_external_ready = False
            _app.direct_external_reason = "auto_no_ready_route"
            if was_ready:
                logger.info("[direct-share] route cleared (no ready candidate)")


# =========================================================================
# Control Panel 함수
# =========================================================================

def _detect_public_ip_sync(timeout: float = 3.0) -> str:
    """ipify 동기 호출 — 공인 IP 조회. 실패 시 빈 문자열.

    Phase 5-R14d (2026-05-23): 트레이뷰 [연결 확인] 이 retry_all 을 부를 때,
      UPnP/IPv6 다 실패 → 사용자가 수동 포트포워딩을 마쳤다는 명시적 의사로 간주.
      그 케이스에 ipify 로 공인 IP 자동 감지해서 direct_external_override 채움.
    """
    try:
        import httpx
        with httpx.Client(timeout=timeout) as client:
            r = client.get("https://api.ipify.org?format=json")
            r.raise_for_status()
            ip = (r.json().get("ip") or "").strip()
            return ip
    except Exception as e:
        logger.debug(f"[direct-share] ipify lookup failed: {e}")
        return ""


def retry_all(port: int) -> dict:
    """
    전체 direct share 경로를 다시 점검한다.
    Control Panel의 '연결 확인' 버튼에서 호출.

    Phase 5-R14f (2026-05-23):
      자동 ipify override 저장 패턴 _제거_. UPnP/IPv6 만 재검증.
      수동 포트포워딩 사용자는 카드 ②의 _[수동 모드 적용]_ 액션으로 별도 처리.
      (false positive — 포트포워딩 안 한 사용자도 ready=true 되는 문제 방지)
    """
    logger.info("[direct-share] control-panel retry requested")
    _app.direct_share_retry_running = True
    try:
        if not getattr(_app, "ds_enabled", True):
            logger.info("[direct-share] control-panel retry skipped (disabled)")
            return {"retried": False, "reason": "disabled"}

        _try_upnp_once(port, reason="manual_retry", owner="manual")
        refresh_ipv6_cache(port=port)
        recompute_direct_external_route()

        _app.direct_share_last_retry_at = time.time()
        logger.info(
            f"[direct-share] control-panel retry finished "
            f"source={_app.direct_external_source} "
            f"ready={_app.direct_external_ready}"
        )
        return {
            "retried": True,
            "source": _app.direct_external_source,
            "ready": _app.direct_external_ready,
            "reason": _app.direct_external_reason,
        }
    except Exception as e:
        logger.warning(f"[direct-share] control-panel retry error: {e}")
        return {"retried": False, "reason": f"error: {e}"}
    finally:
        _app.direct_share_retry_running = False


def toggle(enabled: bool) -> dict:
    """Direct Share on/off 토글."""
    logger.info(f"[direct-share] control-panel toggle enabled={enabled}")
    try:
        _app.config.set("direct_share_enabled", enabled)
        _app.ds_enabled = enabled  # 캐시 갱신
    except Exception as e:
        logger.warning(f"[direct-share] config save error: {e}")
        return {"ok": False, "reason": str(e)}

    if not enabled:
        _app.direct_external_ready = False
        _app.direct_external_reason = "disabled"
        logger.info("[direct-share] control-panel: share disabled, ready=False")
    else:
        recompute_direct_external_route()
        logger.info(
            f"[direct-share] control-panel: share enabled, "
            f"source={_app.direct_external_source} "
            f"ready={_app.direct_external_ready}"
        )
    return {
        "ok": True,
        "enabled": enabled,
        "ready": _app.direct_external_ready,
        "source": _app.direct_external_source,
    }


def set_route_mode(mode: str, manual_source: str = "") -> dict:
    """Route mode 변경 (auto / manual)."""
    if mode not in ("auto", "manual"):
        return {"ok": False, "reason": "invalid_mode"}
    valid_sources = ("ipv6", "upnp", "")
    if manual_source not in valid_sources:
        return {"ok": False, "reason": "invalid_source"}

    logger.info(f"[direct-share] route mode changed: {mode}" +
                (f" source={manual_source}" if manual_source else ""))
    try:
        _app.config.set("direct_share_route_mode", mode)
        _app.ds_route_mode = mode  # 캐시

        if mode == "manual" and manual_source:
            _app.config.set("direct_share_manual_source", manual_source)
            _app.ds_manual_source = manual_source
        elif mode == "auto":
            _app.config.set("direct_share_manual_source", "")
            _app.ds_manual_source = ""
    except Exception as e:
        logger.warning(f"[direct-share] config save error: {e}")
        return {"ok": False, "reason": str(e)}

    recompute_direct_external_route()
    return {
        "ok": True,
        "mode": mode,
        "manual_source": manual_source if mode == "manual" else "",
        "ready": _app.direct_external_ready,
        "source": _app.direct_external_source,
        "reason": _app.direct_external_reason,
    }


def set_protocols(flags: dict) -> dict:
    """프로토콜별 enabled/disabled 설정."""
    valid_keys = {
        "ipv6_enabled":   ("direct_share_ipv6_enabled",   "ds_ipv6_enabled"),
        "upnp_enabled":   ("direct_share_upnp_enabled",   "ds_upnp_enabled"),
    }
    changed = []
    try:
        for flag_key, (config_key, cache_attr) in valid_keys.items():
            if flag_key in flags:
                val = bool(flags[flag_key])
                _app.config.set(config_key, val)
                setattr(_app, cache_attr, val)  # 캐시 갱신
                changed.append(f"{flag_key}={val}")
    except Exception as e:
        logger.warning(f"[direct-share] protocol config save error: {e}")
        return {"ok": False, "reason": str(e)}

    if changed:
        logger.info(f"[direct-share] protocol flags changed: {', '.join(changed)}")

    recompute_direct_external_route()
    return {
        "ok": True,
        "changed": changed,
        "ready": _app.direct_external_ready,
        "source": _app.direct_external_source,
        "reason": _app.direct_external_reason,
    }


# =========================================================================
# IPv6 — cache refresh + worker
# =========================================================================

_IPV6_REFRESH_DEFAULT = 600      # 정상 refresh 간격 (초, 10분)
_IPV6_BACKOFF = (60, 180, 600)   # 연속 실패 backoff (초)
_IPV6_POLL_INTERVAL = 3          # worker sleep 간격 (초)


def _ipv6_compute_backoff(fail_count: int) -> int:
    if fail_count <= 0:
        return _IPV6_BACKOFF[0]
    idx = min(fail_count - 1, len(_IPV6_BACKOFF) - 1)
    return _IPV6_BACKOFF[idx]


def refresh_ipv6_cache(lan_ip: str = "", port: int = 0) -> bool:
    """
    IPv6 진단을 실행하고 cache + refresh 상태를 갱신한 뒤 recompute 를 호출한다.
    Phase 4: 경량 check_ipv6_quick() 사용.
    """
    try:
        from backend.net_diag import check_ipv6_quick

        _port = port or (_app.port or 0)

        verified, reason, candidate_url = check_ipv6_quick(
            port=_port,
            server_bind_family=getattr(_app, "server_bind_family", "unknown"),
            server_dual_stack=getattr(_app, "server_dual_stack", False),
            server_runtime_ready=getattr(_app, "server_runtime_ready", False),
        )

        now = time.time()
        _app.ipv6_last_refresh_at = now

        if verified and candidate_url:
            prev_ready = _app.ipv6_direct_ready
            _app.ipv6_external_candidate = candidate_url
            _app.ipv6_direct_ready = True
            _app.ipv6_last_reason = "verified"
            _app.ipv6_refresh_fail_count = 0
            _app.ipv6_next_refresh_at = now + _IPV6_REFRESH_DEFAULT
            if not prev_ready:
                logger.info(
                    f"[direct-share] ipv6 cache updated: ready=True url={candidate_url}"
                )
            recompute_direct_external_route()
            return True
        else:
            prev_ready = _app.ipv6_direct_ready
            _app.ipv6_external_candidate = ""
            _app.ipv6_direct_ready = False
            _app.ipv6_last_reason = reason
            _app.ipv6_refresh_fail_count += 1
            backoff = _ipv6_compute_backoff(_app.ipv6_refresh_fail_count)
            _app.ipv6_next_refresh_at = now + backoff
            if prev_ready:
                logger.info(f"[direct-share] ipv6 cache cleared: reason={reason}")
            recompute_direct_external_route()
            return False
    except Exception as e:
        logger.warning(f"[direct-share] ipv6 cache refresh error: {e}")
        _app.ipv6_direct_ready = False
        _app.ipv6_last_reason = "refresh_error"
        return False


def _start_ipv6_refresh_worker(port: int):
    """IPv6 candidate 주기적 재평가 background worker."""
    _app.ipv6_refresh_running = True
    logger.info("[direct-share] IPv6 refresh worker started")
    try:
        while not _app.shutdown_event.is_set():
            if not _external_master_on():   # 5-A: 외부공유 OFF 전환 시 워커 자체 종료
                logger.info("[direct-share] IPv6 refresh worker stopping (external share OFF)")
                break
            if not getattr(_app, "ds_enabled", True):
                _app.shutdown_event.wait(10)
                continue

            now = time.time()
            next_at = _app.ipv6_next_refresh_at
            if next_at > 0 and now < next_at:
                _app.shutdown_event.wait(_IPV6_POLL_INTERVAL)
                continue
            if next_at <= 0:
                _app.shutdown_event.wait(_IPV6_POLL_INTERVAL)
                continue
            if _app.shutdown_event.is_set():
                break

            reason = "retry" if _app.ipv6_refresh_fail_count > 0 else "scheduled"
            _app.ipv6_refresh_reason = reason
            logger.info(f"[direct-share] IPv6 refresh start reason={reason}")
            ok = refresh_ipv6_cache(port=port)
            if ok:
                logger.info(f"[direct-share] IPv6 refresh success url={_app.ipv6_external_candidate}")
            else:
                logger.warning(
                    f"[direct-share] IPv6 refresh failed "
                    f"fail_count={_app.ipv6_refresh_fail_count} reason={_app.ipv6_last_reason}"
                )
    except Exception as e:
        logger.warning(f"[direct-share] IPv6 refresh worker error: {e}")
    finally:
        _app.ipv6_refresh_running = False
        logger.info("[direct-share] IPv6 refresh worker stopped")


# =========================================================================
# UPnP — 1회 시도 + 주기적 refresh worker
# =========================================================================

_UPNP_REFRESH_MIN = 300
_UPNP_REFRESH_MAX = 1800
_UPNP_REFRESH_DEFAULT = 900
_UPNP_BACKOFF = (60, 180, 600)
_UPNP_POLL_INTERVAL = 3


def _try_upnp_once(port: int, reason: str = "startup", owner: str = "startup",
                    preferred_ext_port: int = 0) -> bool:
    """UPnP 포트 매핑 1회 시도. 결과를 _app 에 기록."""
    logger.debug(f"[direct-share] UPnP try_once start: port={port} reason={reason}")
    try:
        from backend.upnp_client import try_map_port
        from backend.net_diag import classify_wan_ipv4

        result = try_map_port(port, external_port=(preferred_ext_port if preferred_ext_port > 0 else 0))

        _app.upnp_available = result.available
        _app.upnp_mapped = result.success
        _app.upnp_external_ip = result.external_ip
        _app.upnp_external_port = result.external_port
        _app.upnp_last_reason = result.reason
        _app.upnp_lease_seconds = result.lease_seconds
        _app.upnp_mapping_owner = owner
        _app.upnp_refresh_reason = reason
        _app.upnp_last_refresh_at = time.time()

        wan = classify_wan_ipv4(result.external_ip)
        _app.upnp_wan_grade = wan.wan_reachability_grade
        _app.upnp_wan_reason = wan.wan_reason
        _app.upnp_wan_public = wan.wan_ip_public

        if result.success and result.external_ip:
            logger.info(
                f"[direct-share] UPnP mapped: "
                f"{result.external_ip}:{result.external_port} "
                f"wan={wan.wan_reachability_grade} reason={reason}"
            )
            _app.upnp_refresh_fail_count = 0
            lease = result.lease_seconds if result.lease_seconds > 0 else _UPNP_REFRESH_DEFAULT
            interval = max(_UPNP_REFRESH_MIN, min(int(lease * 0.5), _UPNP_REFRESH_MAX))
            _app.upnp_next_refresh_at = time.time() + interval
            logger.debug(f"[direct-share] UPnP refresh scheduled in {interval}s")
            recompute_direct_external_route()
            return True
        else:
            _upnp_clear_mapping_state()
            logger.info(f"[direct-share] UPnP result: {result.reason} reason={reason}")
            return False
    except Exception as e:
        _app.upnp_last_reason = "upnp_error"
        _upnp_clear_mapping_state()
        logger.warning(f"[direct-share] UPnP attempt failed: {e}")
        return False


def _upnp_clear_mapping_state():
    was_mapped = _app.upnp_mapped
    _app.upnp_mapped = False
    _app.upnp_wan_public = False
    if was_mapped:
        logger.info("[direct-share] UPnP mapping dropped")
    recompute_direct_external_route()


def _compute_upnp_backoff(fail_count: int) -> int:
    if fail_count <= 0:
        return _UPNP_BACKOFF[0]
    idx = min(fail_count - 1, len(_UPNP_BACKOFF) - 1)
    return _UPNP_BACKOFF[idx]


def _start_upnp_refresh_worker(port: int):
    """UPnP 매핑 유지/재시도 background worker."""
    _app.upnp_refresh_running = True
    logger.info("[direct-share] UPnP refresh worker started")
    try:
        while not _app.shutdown_event.is_set():
            if not _external_master_on():   # 5-A: 외부공유 OFF 전환 시 워커 자체 종료
                logger.info("[direct-share] UPnP refresh worker stopping (external share OFF)")
                break
            if not getattr(_app, "ds_enabled", True):
                _app.shutdown_event.wait(10)
                continue
            now = time.time()
            next_at = _app.upnp_next_refresh_at
            if next_at > 0 and now < next_at:
                _app.shutdown_event.wait(_UPNP_POLL_INTERVAL)
                continue
            if next_at <= 0:
                _app.shutdown_event.wait(_UPNP_POLL_INTERVAL)
                continue
            if _app.shutdown_event.is_set():
                break

            logger.info(
                f"[direct-share] UPnP refresh start "
                f"reason={'retry' if _app.upnp_refresh_fail_count > 0 else 'scheduled'}"
            )
            preferred = _app.upnp_external_port or 0
            ok = _try_upnp_once(
                port,
                reason="scheduled" if _app.upnp_refresh_fail_count == 0 else "retry",
                owner="refresh",
                preferred_ext_port=preferred,
            )
            if ok:
                logger.info(
                    f"[direct-share] UPnP refresh success "
                    f"ext_ip={_app.upnp_external_ip} ext_port={_app.upnp_external_port}"
                )
            else:
                _app.upnp_refresh_fail_count += 1
                backoff = _compute_upnp_backoff(_app.upnp_refresh_fail_count)
                _app.upnp_next_refresh_at = time.time() + backoff
                logger.warning(
                    f"[direct-share] UPnP refresh failed "
                    f"fail_count={_app.upnp_refresh_fail_count} next_retry_in={backoff}s"
                )
    except Exception as e:
        logger.warning(f"[direct-share] UPnP refresh worker error: {e}")
    finally:
        _app.upnp_refresh_running = False
        logger.info("[direct-share] UPnP refresh worker stopped")


# =========================================================================
# Startup — 초기화 + 워커 시작 (fail-fast: 활성된 프로토콜만 worker 띄움)
# =========================================================================

# fail-fast 트리거 — 이 reason 들이면 refresh worker 안 띄움 (영구 비활성)
# 재시도 트리거: 네트워크 변경, 수동 retry_all(), PC wake (장기 TODO).
_UPNP_FAIL_FAST_REASONS = {
    "no_igd_found",        # SSDP discovery 응답 0
    "no_control_url",      # IGD 발견했지만 WANIPConnection 못 찾음
    "ssdp_error",          # SSDP 자체 오류
    "no_igd_response",     # IGD 응답 timeout
}
_IPV6_FAIL_FAST_REASONS = {
    "server_ipv4_only",     # PC FastAPI 가 IPv4 only bind
    "no_ipv6_candidate",    # 공인 IPv6 주소 없음
    "no_global_ipv6",       # global scope IPv6 없음
}


def start_all(port: int):
    """
    서버 startup 완료 후 호출.
    UPnP + IPv6 순차 시도 → fail-fast 후 활성된 것만 refresh worker 시작.

    2026-05-22: NAT-PMP / PCP 제거. fail-fast 패턴 추가.
    """
    load_config_cache()

    # 1. UPnP startup probe
    _try_upnp_once(port, reason="startup", owner="startup")
    upnp_reason = getattr(_app, "upnp_last_reason", "")
    upnp_worth_retry = upnp_reason not in _UPNP_FAIL_FAST_REASONS

    # 2. IPv6 startup probe
    refresh_ipv6_cache(port=port)
    ipv6_reason = getattr(_app, "ipv6_last_reason", "")
    ipv6_worth_retry = ipv6_reason not in _IPV6_FAIL_FAST_REASONS

    # 3. Refresh workers — 활성된 프로토콜만. 🔴 5-A: 이미 돌고 있으면 재생성 안 함(멱등 —
    #    토글 ON 시 start_all 재호출돼도 워커 2개 안 뜨게).
    workers_started = []
    if upnp_worth_retry and not getattr(_app, "upnp_refresh_running", False):
        threading.Thread(
            target=_start_upnp_refresh_worker, args=(port,),
            name="UPnP-Refresh", daemon=True,
        ).start()
        workers_started.append("UPnP")
    else:
        logger.info(
            f"[direct-share] UPnP refresh worker skipped (fail-fast: {upnp_reason}). "
            "Manual retry_all() will re-probe."
        )

    if ipv6_worth_retry and not getattr(_app, "ipv6_refresh_running", False):
        threading.Thread(
            target=_start_ipv6_refresh_worker, args=(port,),
            name="IPv6-Refresh", daemon=True,
        ).start()
        workers_started.append("IPv6")
    else:
        logger.debug(
            f"[direct-share] IPv6 refresh worker skipped (fail-fast: {ipv6_reason}). "
            "Manual retry_all() will re-probe."
        )

    if workers_started:
        logger.debug(
            f"[direct-share] startup complete — workers active: {', '.join(workers_started)} (port={port})"
        )
    else:
        logger.warning(
            f"[direct-share] startup complete — NO refresh workers active (UPnP/IPv6 both fail-fast). "
            "External share will rely on manual port forwarding."
        )
