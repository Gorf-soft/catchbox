"""
CatchBox - Share Module (V4 Direct Share + Public Share)

V4 직결형 공유 상태/컨트롤 패널 + 게스트 공유 토큰 기반 읽기 전용 API.

분리 경위: 2026-04-17 리팩토링 2단계 (backend/api.py 6,600줄 → 모듈 분리) 9번째 추출.

설계 원칙:
  - 직결형 공유: UPnP / NAT-PMP / PCP / IPv6 4경로 오케스트레이터 상태 노출.
  - 공유 토큰: source_id + rel 범위 내 읽기 전용 (list/meta/stream/thumb/zip).
  - 모든 경계 검증은 share_root.resolve().relative_to() 로 가드.
  - 이미지 썸네일: Pillow 리사이즈 + 캐시 (DSLR 8MB → ~30KB).

엔드포인트 (19개):
  Direct Share (5):
    - GET  /direct-share/status           : 5-state 상태 (off/local_only/preparing/ready/blocked)
    - GET  /direct-share/control-panel    : Control Panel 전용 통합 상태
    - POST /direct-share/retry            : 전체 경로 재시도
    - POST /direct-share/toggle           : 공유 on/off
    - POST /direct-share/route-mode       : auto / manual 모드 변경
    - POST /direct-share/protocols        : 프로토콜별 enabled 설정
  Public Share (7):
    - GET  /share/{token}/feed            : 게스트 홈 피드
    - GET  /share/{token}/info            : 경량 공유 정보
    - GET  /share/{token}/list            : 폴더/파일 목록 (+ pre-warm)
    - GET  /share/{token}/meta            : 파일 메타
    - GET  /share/{token}/stream          : HTML5 Range 스트리밍
    - GET  /share/{token}/thumb           : 썸네일 (이미지 리사이즈 + 캐시)
    - POST /share/{token}/zip             : ZIP 다운로드 (선택/폴더 전체)
  Share CRUD (5):
    - POST /share/create                  : 공유 토큰 생성
    - GET  /share/list                    : 공유 목록
    - POST /share/toggle                  : 공유 활성/비활성
    - POST /share/remove                  : 공유 완전 삭제
    - GET  /share/find                    : source_id + rel 매칭 조회

순환 참조 회피: backend.api 의 `_get_app_state`, `_get_catchbox`, `_vault_guess_mime`,
`_cbx_decode_rel`, `_CBX_PLACEHOLDER_PNG` 는 함수 호출 시점 지연 import.

Note: `_serve_thumb_file` 은 이 모듈에서 정의되며, api.py 가 re-export 해서
      api_catchbox 의 deferred import 와 호환 유지.
"""

import asyncio
import logging
import os
import threading
import urllib.parse
import uuid
from typing import Any, Dict
from pathlib import Path

from fastapi import APIRouter, Request
from fastapi.responses import Response, StreamingResponse, JSONResponse, FileResponse

logger = logging.getLogger("catchbox.api.share")

router = APIRouter()


# =========================================================================
# V4 Direct Share Status — 직결형 공유 상태 조회
# =========================================================================

def _any_mapped_not_public(
    upnp_mapped, upnp_wan_public, upnp_wan_grade,
) -> bool:
    """mapped 이지만 WAN public 아닌 경로가 하나라도 있는지.
    2026-05-22: NAT-PMP / PCP 제거. UPnP 만 검사."""
    return upnp_mapped and not upnp_wan_public


def _mapped_not_public_hint(
    upnp_mapped, upnp_wan_public, upnp_wan_grade,
) -> str:
    """mapped-not-public 경로의 WAN grade 에 따라 힌트를 반환."""
    grade = upnp_wan_grade if (upnp_mapped and not upnp_wan_public) else "unknown"
    if grade == "cgnat":
        return "자동 개방은 되었지만 현재 인터넷 환경에서는 외부 직접 공유가 제한될 수 있어요."
    elif grade == "private":
        return "공유기는 포트를 열었지만 현재 외부 주소가 내부망 주소예요."
    return "공유기는 포트를 열었지만 외부 주소가 유효하지 않아요."


@router.get("/direct-share/status")
async def direct_share_status_api(request: Request):
    """
    직결형 공유 현재 상태를 반환.
    5-state: off / local_only / preparing / ready / blocked
    실제 네트워크 진단 기반 판정.
    """
    from backend.api import _get_app_state
    from backend.net_diag import diagnose as _net_diagnose

    app = _get_app_state(request)
    cfg = app.config

    enabled = cfg.get("direct_share_enabled", True)
    if not enabled:
        return {
            "ok": True,
            "status": "off",
            "label": "공유 꺼짐",
            "hint": "설정에서 직결 공유를 켜면 같은 와이파이 안에서 링크를 공유할 수 있어요.",
            "lan_ip": "",
            "port": 0,
            "lan_url": "",
            "external_url": "",
            "diag": None,
        }

    # ── 실제 네트워크 진단 (서버 런타임 정보 포함) ─────────────
    diag = await asyncio.to_thread(
        _net_diagnose,
        app.lan_ip or "",
        app.port or 0,
        server_bind_host=getattr(app, "server_bind_host", ""),
        server_bind_family=getattr(app, "server_bind_family", "unknown"),
        server_dual_stack=getattr(app, "server_dual_stack", False),
        server_runtime_ready=getattr(app, "server_runtime_ready", False),
    )

    # 진단 결과로 app_state.lan_ip 갱신 (최초 또는 변경 시)
    if diag.lan_ip and diag.lan_ip != "127.0.0.1":
        app.lan_ip = diag.lan_ip

    # ── IPv6 route cache 동기화 ──────────────────────────────────
    if diag.ipv6_verified and diag.external_candidate:
        if not app.ipv6_direct_ready or app.ipv6_external_candidate != diag.external_candidate:
            app.ipv6_external_candidate = diag.external_candidate
            app.ipv6_direct_ready = True
            app.ipv6_last_reason = "verified"
            from backend.direct_share import recompute_direct_external_route
            recompute_direct_external_route()
    else:
        if app.ipv6_direct_ready:
            app.ipv6_external_candidate = ""
            app.ipv6_direct_ready = False
            app.ipv6_last_reason = getattr(diag, "ipv6_verify_reason", "not_verified") or "not_verified"
            from backend.direct_share import recompute_direct_external_route
            recompute_direct_external_route()

    # re-read orchestrator results (may have changed from cache sync)
    orch_ready = getattr(app, "direct_external_ready", False)
    orch_source = getattr(app, "direct_external_source", "")
    orch_url = getattr(app, "direct_external_base_url", "")
    orch_reason = getattr(app, "direct_external_reason", "not_computed")

    # ── 외부 공유 플래그 (향후 direct-share engine이 설정) ────
    ext_base = cfg.get("external_share_base_url", "")
    ext_ready = cfg.get("external_share_ready", False)
    ext_error = cfg.get("external_share_last_error", "")

    # ── UPnP 상태 ────────────────────────────────────────────
    upnp_available = getattr(app, "upnp_available", False)
    upnp_mapped = getattr(app, "upnp_mapped", False)
    upnp_external_ip = getattr(app, "upnp_external_ip", "")
    upnp_external_port = getattr(app, "upnp_external_port", 0)
    upnp_reason = getattr(app, "upnp_last_reason", "not_attempted")

    # ── WAN IPv4 진단 ────────────────────────────────────────
    upnp_wan_grade = getattr(app, "upnp_wan_grade", "unknown")
    upnp_wan_reason = getattr(app, "upnp_wan_reason", "not_classified")
    upnp_wan_public = getattr(app, "upnp_wan_public", False)

    # ── UPnP refresh 상태 ────────────────────────────────────
    upnp_lease_seconds = getattr(app, "upnp_lease_seconds", 0)
    upnp_last_refresh_at = getattr(app, "upnp_last_refresh_at", 0.0)
    upnp_next_refresh_at = getattr(app, "upnp_next_refresh_at", 0.0)
    upnp_refresh_running = getattr(app, "upnp_refresh_running", False)
    upnp_refresh_fail_count = getattr(app, "upnp_refresh_fail_count", 0)

    # 2026-05-22: NAT-PMP / PCP 상태 변수 제거 (한국 시장 커버리지 0%, 코드 단순화)

    # ── 5단계 상태 판정 ──────────────────────────────────────
    # 오케스트레이터가 선택한 최종 경로를 기반으로 판정하되,
    # IPv6 verified / preparing / blocked / local_only 보조 판정은 diag 기반.
    effective_ext_url = ""

    # source별 ready 힌트 매핑 (중앙 집중)
    _READY_HINTS = {
        "explicit": "외부 공유 주소가 준비되어 있어요.",
        "ipv6":     "직접 연결 가능한 서버 상태가 확인되었어요.",
        "upnp":     "공유기가 자동으로 공유 경로를 유지하고 있어요.",
    }

    if ext_base and not ext_ready and not ext_error:
        ds_status = "preparing"
        label = "외부 공유 준비 중..."
        hint = "네트워크 연결을 준비하고 있어요."
    elif ext_error and not orch_ready:
        ds_status = "blocked"
        label = "외부 공유 연결 실패"
        hint = ext_error
    elif not diag.can_lan_share:
        ds_status = "blocked"
        label = "내부 주소를 찾지 못했어요"
        hint = "네트워크 연결을 확인해 주세요."
    elif orch_ready and orch_url:
        # 오케스트레이터가 선택한 경로 (upnp/ipv6/explicit)
        ds_status = "ready"
        label = "외부에서도 바로 열 수 있어요"
        hint = _READY_HINTS.get(orch_source, "외부 공유 경로가 준비되었어요.")
        effective_ext_url = orch_url
    elif _any_mapped_not_public(upnp_mapped, upnp_wan_public, upnp_wan_grade):
        # UPnP mapped 이지만 WAN 이 public 아님
        ds_status = "local_only"
        label = "같은 와이파이에서 접속 가능"
        hint = _mapped_not_public_hint(upnp_mapped, upnp_wan_public, upnp_wan_grade)
    elif diag.ipv6_candidate_found:
        ds_status = "local_only"
        label = "같은 와이파이에서 접속 가능"
        vr = diag.ipv6_verify_reason
        if vr == "server_ipv4_only":
            hint = "직접 연결 후보는 감지됐지만 현재 서버가 외부 직접 연결용으로 준비되지 않았어요."
        elif vr == "server_bind_unknown":
            hint = "직접 연결 후보는 감지됐지만 서버 상태를 아직 확인하지 못했어요."
        elif vr == "server_not_ready":
            hint = "직접 연결 후보는 감지됐지만 서버가 아직 시작되지 않았어요."
        else:
            hint = "직접 연결 후보는 감지됐지만 아직 확인되지 않았어요."
    else:
        # LAN only — 보조 진단
        ds_status = "local_only"
        _stale = upnp_available and not upnp_mapped and upnp_refresh_fail_count > 0
        _detected = upnp_available
        if _stale:
            label = "같은 와이파이에서만 접속 가능"
            hint = "자동 공유 경로가 만료되었거나 다시 확인이 필요해요."
        elif _detected:
            label = "같은 와이파이에서만 접속 가능"
            hint = "공유기는 찾았지만 자동 공유 준비에 실패했어요."
        elif diag.needs_router_setup:
            label = "같은 와이파이에서만 접속 가능"
            hint = "외부 공유를 위해 공유기 설정이 필요할 수 있어요."
        else:
            label = "같은 와이파이에서 접속 가능"
            hint = "외부 공유 준비가 가능한 환경이에요."

    return {
        "ok": True,
        "status": ds_status,
        "label": label,
        "hint": hint,
        "lan_ip": diag.lan_ip,
        "port": diag.port,
        "lan_url": diag.lan_url,
        "external_url": effective_ext_url,
        "diag": {
            "ipv6_global": diag.ipv6_global,
            "ipv6_candidates": diag.ipv6_candidates,
            "ipv6_candidate_found": diag.ipv6_candidate_found,
            "ipv6_primary": diag.ipv6_primary,
            "ipv6_url_host": diag.ipv6_url_host,
            "ipv6_verified": diag.ipv6_verified,
            "ipv6_verify_reason": diag.ipv6_verify_reason,
            "ipv6_primary_still_present": diag.ipv6_primary_still_present,
            "server_ipv6_listenable": diag.server_ipv6_listenable,
            "server_runtime_ready": diag.server_runtime_ready,
            "server_bind_host": diag.server_bind_host,
            "server_bind_family": diag.server_bind_family,
            "server_dual_stack": diag.server_dual_stack,
            "server_ipv6_runtime_capable": diag.server_ipv6_runtime_capable,
            "can_ipv6_direct": diag.can_ipv6_direct,
            "external_candidate": diag.external_candidate,
            "has_ipv4_lan": diag.has_ipv4_lan,
            "ipv4_is_private": diag.ipv4_is_private,
            "can_lan_share": diag.can_lan_share,
            "needs_router_setup": diag.needs_router_setup,
            "reason": diag.reason,
            "upnp_available": upnp_available,
            "upnp_mapped": upnp_mapped,
            "upnp_external_ip": upnp_external_ip,
            "upnp_external_port": upnp_external_port,
            "upnp_reason": upnp_reason,
            "upnp_wan_grade": upnp_wan_grade,
            "upnp_wan_reason": upnp_wan_reason,
            "upnp_wan_public": upnp_wan_public,
            "upnp_lease_seconds": upnp_lease_seconds,
            "upnp_last_refresh_at": upnp_last_refresh_at,
            "upnp_next_refresh_at": upnp_next_refresh_at,
            "upnp_refresh_running": upnp_refresh_running,
            "upnp_refresh_fail_count": upnp_refresh_fail_count,
            # NAT-PMP / PCP 필드 제거 (2026-05-22, 한국 시장 커버리지 0%)
            "orch_ready": orch_ready,
            "orch_source": orch_source,
            "orch_reason": orch_reason,
            "ipv6_direct_ready": getattr(app, "ipv6_direct_ready", False),
            "ipv6_last_refresh_at": getattr(app, "ipv6_last_refresh_at", 0.0),
            "ipv6_next_refresh_at": getattr(app, "ipv6_next_refresh_at", 0.0),
            "ipv6_refresh_running": getattr(app, "ipv6_refresh_running", False),
            "ipv6_refresh_fail_count": getattr(app, "ipv6_refresh_fail_count", 0),
            "ipv6_refresh_reason": getattr(app, "ipv6_refresh_reason", ""),
        },
    }


# =========================================================================
# Direct Share Control Panel / Retry / Toggle
# =========================================================================

@router.get("/direct-share/control-panel")
async def direct_share_control_panel_api(request: Request):
    """
    Control Panel 전용 통합 상태.
    상단 요약 + 프로토콜별 간소 상태 + 액션 가능 여부.
    """
    from backend.api import _get_app_state
    from backend.net_diag import diagnose as _net_diagnose

    app = _get_app_state(request)
    cfg = app.config
    enabled = cfg.get("direct_share_enabled", True)
    route_mode = cfg.get("direct_share_route_mode", "auto")
    manual_source = cfg.get("direct_share_manual_source", "")
    protocol_flags = {
        "ipv6_enabled": cfg.get("direct_share_ipv6_enabled", True),
        "upnp_enabled": cfg.get("direct_share_upnp_enabled", True),
    }

    # 프로토콜별 간소 상태 계산 헬퍼
    def _proto_state(available, mapped, wan_public, reason, refresh_running=False, refresh_fail=0, proto_enabled=True):
        if not enabled:
            return {"state": "off", "label": "공유 꺼짐", "enabled": proto_enabled}
        if not proto_enabled:
            return {"state": "off", "label": "꺼짐", "enabled": False}
        if mapped and wan_public:
            lbl = "자동 개방됨 (유지 중)" if refresh_running else "자동 개방됨"
            return {"state": "ready", "label": lbl, "enabled": True}
        if mapped and not wan_public:
            return {"state": "limited", "label": "개방됨 (외부망 제한)", "enabled": True}
        if available and not mapped and refresh_fail > 0:
            return {"state": "retrying", "label": "자동 준비 실패", "enabled": True}
        if available and not mapped:
            return {"state": "available", "label": "감지됨", "enabled": True}
        if reason == "not_attempted":
            return {"state": "idle", "label": "확인 중...", "enabled": True}
        return {"state": "unsupported", "label": "미지원", "enabled": True}

    # IPv6 상태
    def _ipv6_state():
        ipv6_en = protocol_flags.get("ipv6_enabled", True)
        if not enabled:
            return {"state": "off", "label": "공유 꺼짐", "enabled": ipv6_en}
        if not ipv6_en:
            return {"state": "off", "label": "꺼짐", "enabled": False}
        ipv6_ready = getattr(app, "ipv6_direct_ready", False)
        ipv6_reason = getattr(app, "ipv6_last_reason", "not_checked")
        ipv6_refresh_running = getattr(app, "ipv6_refresh_running", False)
        ipv6_fail_count = getattr(app, "ipv6_refresh_fail_count", 0)
        if ipv6_ready:
            lbl = "사용 가능 (유지 중)" if ipv6_refresh_running else "사용 가능"
            return {"state": "ready", "label": lbl, "enabled": True}
        bind_family = getattr(app, "server_bind_family", "unknown")
        dual = getattr(app, "server_dual_stack", False)
        if bind_family in ("ipv6", "dual") or dual:
            if ipv6_fail_count > 0:
                return {"state": "retrying", "label": "자동 준비 실패", "enabled": True}
            if ipv6_reason in ("primary_missing", "ipv6_bind_failed"):
                return {"state": "available", "label": "서버 준비됨 (확인 필요)", "enabled": True}
            return {"state": "available", "label": "서버 준비됨", "enabled": True}
        return {"state": "idle", "label": "미지원", "enabled": True}

    protocols = {
        "ipv6": _ipv6_state(),
        "upnp": _proto_state(
            getattr(app, "upnp_available", False),
            getattr(app, "upnp_mapped", False),
            getattr(app, "upnp_wan_public", False),
            getattr(app, "upnp_last_reason", "not_attempted"),
            getattr(app, "upnp_refresh_running", False),
            getattr(app, "upnp_refresh_fail_count", 0),
            proto_enabled=protocol_flags.get("upnp_enabled", True),
        ),
    }

    # top-level 상태 결정
    orch_ready = getattr(app, "direct_external_ready", False)
    orch_source = getattr(app, "direct_external_source", "")
    orch_url = getattr(app, "direct_external_base_url", "")
    orch_reason = getattr(app, "direct_external_reason", "not_computed")
    retry_running = getattr(app, "direct_share_retry_running", False)

    lan_ip = getattr(app, "lan_ip", "") or ""
    port = getattr(app, "port", 0) or 0
    lan_url = f"http://{lan_ip}:{port}" if lan_ip and port else ""

    # 상태/라벨/힌트 결정
    _READY_HINTS = {
        "explicit": "외부 공유 주소가 준비되어 있어요.",
        "ipv6":     "직접 연결 가능한 서버 상태가 확인되었어요.",
        "upnp":     "공유기가 자동으로 공유 경로를 유지하고 있어요.",
    }

    if not enabled:
        status = "off"
        label = "공유 꺼짐"
        hint = "필요할 때만 켜서 사용할 수 있어요."
    elif retry_running:
        status = "preparing"
        label = "공유 경로 다시 확인 중..."
        hint = "사용 가능한 외부 경로를 찾고 있어요."
    elif route_mode == "manual" and manual_source:
        # manual 모드 전용 판정
        if orch_ready and orch_url:
            status = "ready"
            label = "선택한 공유 경로로 외부 접속 가능"
            hint = _READY_HINTS.get(orch_source, "선택한 경로가 준비되었어요.")
        elif orch_reason and "disabled" in orch_reason:
            status = "local_only"
            label = "선택한 공유 경로가 꺼져 있어요"
            hint = "경로를 다시 켜거나 자동 모드로 전환해 보세요."
        else:
            status = "local_only"
            label = "선택한 공유 경로를 아직 사용할 수 없어요"
            hint = "다시 시도하거나 자동 모드로 전환해 보세요."
    elif orch_ready and orch_url:
        status = "ready"
        label = "외부에서도 바로 열 수 있어요"
        hint = _READY_HINTS.get(orch_source, "외부 공유 경로가 준비되었어요.")
    elif getattr(app, "upnp_mapped", False) and not getattr(app, "upnp_wan_public", False):
        status = "local_only"
        label = "같은 와이파이에서 접속 가능"
        hint = "자동 개방은 되었지만 현재 인터넷 환경에서는 외부 직접 공유가 제한될 수 있어요."
    elif getattr(app, "upnp_available", False):
        status = "local_only"
        label = "같은 와이파이에서만 접속 가능"
        hint = "외부 공유를 위해 자동 공유 경로를 다시 시도할 수 있어요."
    else:
        status = "local_only"
        label = "같은 와이파이에서만 접속 가능"
        hint = "외부 공유 준비가 가능한 환경이에요."

    return {
        "ok": True,
        "enabled": enabled,
        "status": status,
        "label": label,
        "hint": hint,
        "external_url": orch_url if enabled and orch_ready else "",
        "lan_url": lan_url,
        "selected_source": orch_source if enabled else "",
        "selected_reason": orch_reason,
        "ready": orch_ready and enabled,
        "retry_running": retry_running,
        "route_mode": route_mode,
        "manual_source": manual_source,
        "protocol_flags": protocol_flags,
        "protocols": protocols,
    }


@router.post("/direct-share/retry")
async def direct_share_retry_api(request: Request):
    """전체 direct share 경로 재시도.

    Phase 5-R14e (2026-05-23): 완료 후 WS broadcast → 모든 client (연결 pane / 공유 pane / 옛 메인) 자동 동기화.
    """
    from backend.api import _get_app_state
    app = _get_app_state(request)
    port = getattr(app, "port", 0) or 0

    if not port:
        return {"ok": False, "reason": "no_port"}

    # direct_share 모듈의 retry 함수를 별도 스레드에서 실행 (blocking I/O)
    from backend.direct_share import retry_all
    result = await asyncio.to_thread(retry_all, port)

    # Phase 5-R14e: 결과 broadcast (ready/reason 포함) — 모든 트레이뷰 인스턴스 자동 갱신
    try:
        from backend.api import manager
        await manager.broadcast({
            "type": "direct_share_retry_done",
            "ready": result.get("ready", False),
            "source": result.get("source", ""),
            "reason": result.get("reason", ""),
        })
    except Exception:
        logger.debug("[direct-share] broadcast skipped", exc_info=True)

    return {"ok": True, **result}


@router.post("/direct-share/toggle")
async def direct_share_toggle_api(request: Request):
    """Direct Share on/off 토글."""
    body = await request.json()
    enabled = bool(body.get("enabled", True))

    from backend.direct_share import toggle as direct_share_toggle
    result = direct_share_toggle(enabled)

    return result


@router.post("/direct-share/route-mode")
async def direct_share_route_mode_api(request: Request):
    """Route mode 변경 (auto / manual)."""
    body = await request.json()
    mode = str(body.get("mode", "auto"))
    manual_source = str(body.get("manual_source", ""))

    from backend.direct_share import set_route_mode
    result = set_route_mode(mode, manual_source)

    return result


@router.post("/direct-share/protocols")
async def direct_share_protocols_api(request: Request):
    """프로토콜별 enabled/disabled 설정."""
    body = await request.json()

    from backend.direct_share import set_protocols
    result = set_protocols(body)

    return result


# =========================================================================
# V4 Guest Gift View — 공유 토큰 기반 읽기 전용 API
# =========================================================================

def _resolve_share(request: Request, token: str):
    """token → (share_obj, Source) 반환. 실패 시 None.

    V5 (2026-04-26):
      - token == user_token 이면 V5 모드: `?k=access_key` 쿼리에서 link 조회
      - link 의 만료/접근횟수 체크. 통과시 (Link, Source) 반환.
      - 비밀번호/OTP 게이팅은 _상위_ 핸들러 책임 (Phase 5 에서 도입).

    V4 fallback (2026-04-17 ~):
      - V5 가 아닌 토큰이면 기존 ShareStore.get_active(token) 으로 lookup.
      - 마이그레이션 후엔 사실상 호출 안 됨. 안전망.

    반환값: (link_or_share_obj, Source) — 두 객체 모두 source_id/rel/label/to_dict() 호환.
    """
    from backend.api import _get_app_state, _get_catchbox, _get_share_store_v5
    state = _get_app_state(request)

    # ── V5 path: token == user_token 일 때 ?k= 검사 ──
    # MVP (2026-05-02): Worker 가 lowercase 로 redirect 하므로 case-insensitive 비교.
    store = _get_share_store_v5(request)
    if store is not None and token.lower() == (store.user_token or "").lower():
        access_key = (request.query_params.get("k") or "").strip()
        if not access_key:
            # V5 URL 인데 access key 누락 — 거부
            return None
        link = store.get_link(access_key)
        if link is None or not link.is_valid():
            return None
        # Phase 5-R23 (2026-05-24): 정지 상태 (allow_download=false + allow_upload=false)
        # 면 모든 API 차단. 이전엔 페이지 핸들러만 분기, list/thumb/stream API 는 통과 →
        # 정지된 link 가 LTE 게스트에게 그대로 열림.
        if not link.allow_download and not link.allow_upload:
            return None
        # V5 비밀번호 게이팅 — link.password 있으면 cookie 검증
        # cookie 이름: cm_v5_pwd_{access_key}, 값: password 평문
        # serve_share_* 에서 비밀번호 페이지로 분기하므로 _resolve_share 는 None 반환만.
        if link.password:
            cookie_val = (request.cookies.get(f"cm_v5_pwd_{access_key}") or "").strip()
            if cookie_val != link.password:
                return None
        # V5 노크 (OTP) 게이팅 — link.require_otp 면 knock cookie 통과 필수.
        # 게스트가 PC 사용자 승인 받은 후 cm_v5_knock_{key}=ok cookie 발급됨.
        if link.require_otp:
            knock_cookie = (request.cookies.get(f"cm_v5_knock_{access_key}") or "").strip()
            if knock_cookie != "ok":
                return None
        mgr = _get_catchbox(state)
        src = mgr.sources.get(link.source_id)
        if not src:
            return None
        # Phase 5-R23: 사용자가 폴더 삭제/이동했으면 disk path 없음 → 차단
        try:
            from pathlib import Path as _P
            base = _P(src.path)
            if link.rel:
                for part in str(link.rel).replace("\\", "/").split("/"):
                    if part and part != "..":
                        base = base / part
            if not base.exists() or not base.is_dir():
                return None
        except Exception:
            return None
        return link, src

    # ── V4 fallback: 기존 폴더 토큰 ──
    mgr = _get_catchbox(state)
    share = mgr.shares.get_active(token)
    if not share:
        return None
    src = mgr.sources.get(share.source_id)
    if not src:
        return None
    return share, src


@router.get("/share/{token}/feed")
async def share_feed_api(token: str, request: Request):
    """게스트 홈 피드 — 공유 범위 안의 최근 콘텐츠."""
    result = _resolve_share(request, token)
    if not result:
        return {"ok": False, "error": "not_found"}
    share, src = result
    from backend.catchbox import share_feed as _share_feed
    feed = await asyncio.to_thread(_share_feed, src, share.rel)
    feed["label"] = share.label
    return feed


@router.get("/share/{token}/info")
async def share_info_api(token: str, request: Request):
    """경량 공유 정보 — 파일 스캔 없이 즉시 응답 (label + 폴더/파일 크기 추정).
    2026-04-17: 파일 레벨 공유 지원 — share_rel 이 파일이면 exists=True (kind=file).
    2026-05-17: no-store — 주인이 옵션 변경 시 수신자 새로고침 즉시 반영 보장.
    """
    result = _resolve_share(request, token)
    if not result:
        return JSONResponse({"ok": False, "error": "not_found"}, headers=_SHARE_API_NO_STORE)
    share, src = result
    from backend.catchbox import safe_resolve as _safe
    share_root = _safe(Path(src.path), share.rel)
    kind = "unknown"
    exists = False
    if share_root:
        if share_root.is_dir():
            exists = True
            kind = "folder"
        elif share_root.is_file():
            exists = True
            kind = "file"
    response = {
        "ok": True,
        "label": share.label or "",
        "exists": exists,
        "kind": kind,
    }
    # V5 (2026-04-26): Link 객체면 권한 플래그도 노출 — 게스트 UI 가 업로드/다운로드
    # 버튼 노출 여부 결정에 사용. V4 Share 객체엔 이 필드들 없으므로 hasattr 가드.
    if hasattr(share, "allow_upload"):
        response["allow_upload"] = bool(getattr(share, "allow_upload", False))
    if hasattr(share, "allow_download"):
        response["allow_download"] = bool(getattr(share, "allow_download", True))
    return JSONResponse(response, headers=_SHARE_API_NO_STORE)


# 2026-05-17: share 권한/메타 API 는 항상 fresh — 주인이 옵션 변경 시 수신자가 새로고침만
# 하면 즉시 반영되어야 함. 미디어 스트림/썸네일 캐시 (max-age=3600 / 24h) 와는 분리된 헤더.
_SHARE_API_NO_STORE = {
    "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
    "Pragma": "no-cache",
    "Expires": "0",
}


@router.get("/share/{token}/list")
async def share_list_api(
    token: str, request: Request,
    rel: str = "",
    sort_by: str = "time",
    order: str = "desc",
    page: int = 1,
    page_size: int = 200,
    warm: int = 1,
):
    """게스트 전체보기 — 공유 루트 내 폴더/파일 탐색.
    warm=1 이면 반환된 항목 + 다음 2페이지의 썸네일을 백그라운드로 미리 생성."""
    from backend.api import _get_app_state, _get_catchbox, _cbx_decode_rel
    result = _resolve_share(request, token)
    if not result:
        return {"ok": False, "error": "not_found"}
    share, src = result
    from backend.catchbox import share_list_items as _share_list, safe_resolve as _safe
    _page = max(1, page)
    _ps = min(1000, max(1, page_size))
    data = await asyncio.to_thread(
        _share_list, src, share.rel, _cbx_decode_rel(rel),
        sort_by, order, _page, _ps,
    )

    # 2026-05-23: sprite 시스템 폐기 (PC HTTP 직결로 25 MB/s 확보 후 단순 WebP thumb 으로 회귀).
    # /list 응답에 sprite_url / sprite_x/y 좌표 더 이상 주입 안 함 — client 가 단순 thumb_url 사용.

    # ── 썸네일 Pre-warm (백그라운드) ──
    if warm and data.get("ok"):
        state = _get_app_state(request)
        mgr = _get_catchbox(state)
        source_root = Path(src.path)
        current_items = data.get("items", [])

        def _do_prewarm():
            # 현재 페이지 thumb (400px + preview 1600px)
            _prewarm_thumbs(src.id, source_root, current_items, mgr)
            # 다음 2페이지도 미리 (has_more인 경우만)
            if data.get("has_more"):
                for extra_page in [_page + 1, _page + 2]:
                    extra = _share_list(
                        src, share.rel, _cbx_decode_rel(rel),
                        sort_by, order, extra_page, _ps,
                    )
                    if extra.get("ok") and extra.get("items"):
                        _prewarm_thumbs(src.id, source_root, extra["items"], mgr)
                    if not extra.get("has_more"):
                        break

        threading.Thread(target=_do_prewarm, name="ThumbPrewarm", daemon=True).start()

    return data


@router.get("/share/{token}/meta")
async def share_meta_api(token: str, request: Request, rel: str = ""):
    """게스트용 파일 메타 — 플레이어에서 사용."""
    from backend.api import _cbx_decode_rel, _vault_guess_mime
    result = _resolve_share(request, token)
    if not result:
        return {"ok": False, "error": "not_found"}
    share, src = result
    from backend.catchbox import safe_resolve as _safe, _normalize_rel
    source_root = Path(src.path)
    share_root = _safe(source_root, share.rel)

    dec_rel = _cbx_decode_rel(rel)

    # rel 이 공유 루트 안에 있는지 검증
    try:
        abs_path = _safe(source_root, dec_rel)
        # 공유 루트 바깥이면 차단
        abs_path.resolve().relative_to(share_root.resolve())
    except ValueError:
        return {"ok": False, "error": "access denied"}
    if not abs_path.is_file():
        return {"ok": False, "error": "파일을 찾을 수 없습니다."}
    try:
        st = abs_path.stat()
    except OSError as e:
        return {"ok": False, "error": f"stat 실패: {e}"}
    return {
        "ok": True,
        "name": abs_path.name,
        "size": st.st_size,
        "mtime": int(st.st_mtime),
        "mime": _vault_guess_mime(abs_path),
    }


@router.get("/share/{token}/stream")
async def share_stream_api(token: str, request: Request, rel: str = ""):
    """게스트용 스트리밍 — 공유 범위 내 파일만 허용.

    2026-05-16: ?download=1 쿼리 지원. Content-Disposition: attachment 부여로
    브라우저가 무조건 다운로드. HEVC 등 인라인 재생 불가 파일의 PC 저장에 사용.
    """
    from backend.api import _cbx_decode_rel, _vault_guess_mime
    result = _resolve_share(request, token)
    if not result:
        return Response(content="not found", status_code=404)
    share, src = result
    # 2026-05-22 fix (ChatGPT 자문 P1): allow_download 서버 강제.
    # 종전 UI 토글만 있고 endpoint 직접 호출 우회 가능했음.
    if not bool(getattr(share, "allow_download", True)):
        return Response(content="download disabled", status_code=403)
    from backend.catchbox import safe_resolve as _safe
    source_root = Path(src.path)
    share_root = _safe(source_root, share.rel)

    dec_rel = _cbx_decode_rel(rel)
    try:
        abs_path = _safe(source_root, dec_rel)
        abs_path.resolve().relative_to(share_root.resolve())
    except ValueError:
        return Response(content="access denied", status_code=403)
    if not abs_path.is_file():
        return Response(content="not found", status_code=404)

    file_size = abs_path.stat().st_size
    mime = _vault_guess_mime(abs_path)
    range_hdr = request.headers.get("range") or request.headers.get("Range")

    # 2026-05-16: download=1 → 강제 다운로드 (Content-Disposition: attachment)
    force_download = (request.query_params.get("download") or "").strip() in ("1", "true")
    # 2026-05-16 v4: Cache-Control 변경 — no-cache → private,max-age=3600.
    #   기존엔 라이트박스 next/prev 마다 conditional GET (304 round-trip) → 100~500ms 지연.
    #   share 파일은 사실상 immutable (rel 가 같으면 같은 파일). 1시간 캐시로 두 번째
    #   탐색부터는 네트워크 0 roundtrip → 0초 표시. 새 파일 업로드는 새 rel 이라 충돌 X.
    #   force_download 시엔 캐시 막아 매번 신선 다운로드.
    base_headers = {
        "Accept-Ranges": "bytes",
        "Cache-Control": (
            "no-store" if force_download else "private, max-age=3600"
        ),
        "Content-Type": mime,
    }
    if force_download:
        from urllib.parse import quote as _q
        fname = abs_path.name
        # RFC 5987 — UTF-8 인코딩으로 한글 파일명도 안전
        base_headers["Content-Disposition"] = (
            f"attachment; filename*=UTF-8''{_q(fname)}"
        )

    if not range_hdr:
        def _iter_full():
            with open(abs_path, "rb") as f:
                while True:
                    chunk = f.read(65536)
                    if not chunk:
                        break
                    yield chunk
        h = dict(base_headers)
        h["Content-Length"] = str(file_size)
        return StreamingResponse(_iter_full(), status_code=200, media_type=mime, headers=h)

    # Range 요청
    try:
        units, _, rng = range_hdr.partition("=")
        if units.strip().lower() != "bytes":
            raise ValueError
        start_s, _, end_s = rng.partition("-")
        start = int(start_s) if start_s.strip() else 0
        end = int(end_s) if end_s.strip() else file_size - 1
    except Exception:
        return Response(content="bad range", status_code=400,
                        headers={"Content-Range": f"bytes */{file_size}"})
    if start < 0 or start >= file_size:
        return Response(content="range not satisfiable", status_code=416,
                        headers={"Content-Range": f"bytes */{file_size}"})
    if end >= file_size:
        end = file_size - 1
    length = end - start + 1

    def _iter_range():
        with open(abs_path, "rb") as f:
            f.seek(start)
            rem = length
            while rem > 0:
                chunk = f.read(min(65536, rem))
                if not chunk:
                    break
                rem -= len(chunk)
                yield chunk

    h = dict(base_headers)
    h["Content-Range"] = f"bytes {start}-{end}/{file_size}"
    h["Content-Length"] = str(length)
    return StreamingResponse(_iter_range(), status_code=206, media_type=mime, headers=h)


_IMAGE_THUMB_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tiff", ".tif", ".heic", ".heif"}
_IMAGE_THUMB_MAX_W = 400   # 그리드 썸네일 최대 가로 px
# ChatGPT 2차 자문 (2026-05-29): preview 1600 → 2048, ICC 보존 + UnsharpMask.
#   "모바일은 빠른 4K급 프리뷰" — 414×DPR2 = 828, retina 화면에 1600px 부족.
#   2048px Q85 ~500 KB / LTE 200ms — 4K 원본앨범 정체성 적합.
_IMAGE_PREVIEW_MAX_W = 2048

# 2026-05-23: sprite 시스템 폐기. PC HTTP 직결 25 MB/s 확보 후 단순 WebP thumb 으로 회귀.
# 옛 sprite 상수/함수/endpoint 모두 제거.


def _thumb_cache_path(thumb_cache_path: Path) -> Path:
    """thumb 캐시 경로를 출력 포맷(AVIF)으로 변환.
    2026-06-10: WebP → AVIF (동일 화질 더 작음 + ICC 색보존 + 글씨 선명).
    예: .../abc123.jpg → .../abc123.avif
    기존 .webp/.jpg 캐시 파일은 사용 안 됨 (prune 로 자연 정리)."""
    name = thumb_cache_path.name
    if name.lower().endswith(".jpg"):
        return thumb_cache_path.with_name(name[:-4] + ".jpg")
    return thumb_cache_path.with_name(name + ".jpg")


# 하위호환 alias (옛 호출부 보호) — 신규 코드는 _thumb_cache_path 사용.
_thumb_webp_path = _thumb_cache_path


def _generate_image_thumb(abs_path: Path, cache_path: Path, target: int = _IMAGE_THUMB_MAX_W,
                          lossless: bool = False, quality: int = 0) -> bool:
    """Pillow 로 이미지 썸네일 생성 (EXIF 우선 → 풀 디코딩). AVIF 출력.

    2026-06-10: WebP → AVIF (사용자 결정). 동일 화질 더 작음 + ICC 색보존 + 글씨 선명.
        실측(800px): 카톡캡처 webp q90 24.7KB/126ms → avif q80 22.5KB/62ms.
        speed=8 = 빠른 인코딩(품질 거의 동일, 디코딩 부담 상쇄). ICC 왕복 보존 확인.
    cache_path 는 _thumb_cache_path() 로 변환된 .avif 경로 전달 필수.

    target 파라미터로 최대 가로 px 지정 (기본 400, preview 는 2048).
    품질: grid(≤600) q78 / preview(>600) q85 / lossless(PNG·스크린샷) q90.

    lossless=True (스크린샷·그래픽 PNG): 옛 무손실 WebP(44KB/335ms) → AVIF q90(29KB/30ms).
        글자·QR 선명 + 더 작고 빠름. 무손실은 EXIF 내장 썸네일(Strategy 1) 건너뛰고 풀디코딩만.
    """
    if cache_path.is_file() and cache_path.stat().st_size > 0:
        return True
    # Phase 5.5b fix (2026-05-22): tmp 파일 동시성 충돌 방지 (uuid 부착).
    # 종전 고정 *.tmp.webp 는 동시 호출 시 같은 파일에 다중 쓰기 → 이미지 깨짐 / PermissionError.
    tmp = None
    try:
        import io
        from PIL import Image, ImageOps, ImageFile
        ImageFile.LOAD_TRUNCATED_IMAGES = True
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache_path.with_name(cache_path.name + f".{uuid.uuid4().hex[:8]}.tmp.avif")

        # ChatGPT 2차 자문 (2026-05-29):
        #   thumb (≤600px) = Q78 (옛 Q75 → "캐치박스 4K 원본앨범" 정체성 위해 ↑)
        #   preview (>600) = Q85 (옛 Q82 → ICC + UnsharpMask 와 조합 시 안정)
        #   🔧 quality override (실험용): 지정 시 그 품질로(1~100). 미지정=기존 78/85.
        qual = quality if (quality and 1 <= quality <= 100) else (85 if target > 600 else 78)

        # Strategy 1: EXIF 내장 썸네일 (DSLR 카메라는 거의 항상 포함, 매우 빠름).
        #   무손실 요청(PNG 스크린샷)은 내장 썸네일(손실 jpg)을 쓰면 안 됨 → 건너뜀.
        if target <= 600 and not lossless:
            try:
                with Image.open(str(abs_path)) as img:
                    exif = img.getexif()
                    thumbdata = exif.get_thumbnail() if exif else None
                    if thumbdata and len(thumbdata) > 1000:
                        thumb_img = Image.open(io.BytesIO(thumbdata))
                        try:   # 🆕 2026-06-22 굽기 대량처리 시 디코더/버퍼 즉시 해제(GC 전까지 누적 방지)
                            if thumb_img.size[0] >= 160:
                                try:
                                    thumb_img = ImageOps.exif_transpose(thumb_img)
                                except Exception:
                                    pass
                                thumb_img = _flatten_to_rgb(thumb_img)
                                if thumb_img.size[0] > target:
                                    thumb_img.thumbnail((target, target), Image.LANCZOS)
                                thumb_img.save(str(tmp), "JPEG", quality=qual, optimize=True, progressive=True)
                                if tmp.is_file() and tmp.stat().st_size > 500:
                                    os.replace(str(tmp), str(cache_path))
                                    return True
                        finally:
                            try: thumb_img.close()
                            except Exception: pass
            except Exception:
                pass

        # Strategy 2: 안전한 풀 디코딩 + thumbnail.
        # ChatGPT 2차 자문 (2026-05-29):
        #   - ICC 보존 (DCI-P3 wide gamut 디스플레이에서 색감 차이 명확)
        #   - UnsharpMask (radius 0.6, percent 45, threshold 2) — Lanczos 후 약한 sharpen
        #   - preview (target > 600) 만 적용 — grid 는 작아서 sharpen 무의미
        with Image.open(str(abs_path)) as img:
            # 🔴 2026-06-17: 격자 작은 썸(≤600)은 JPEG draft(1/2~1/8 축소 디코드)로 풀디코드보다 몇 배 빠르게.
            #   안 구운 페이지로 점프 시 _온디맨드_ 도 draft → 빈칸이 순식간에 채워짐(실측 풀452ms→draft~58ms).
            #   preview(>600)·무손실(PNG 글씨/QR)은 풀해상도 필요 → 제외. 픽셀접근(exif_transpose) _전_ 호출.
            if target <= 600 and not lossless:
                try:
                    img.draft("RGB", (target * 2, target * 2))
                except Exception:
                    pass
            icc_profile = img.info.get("icc_profile")
            try:
                img = ImageOps.exif_transpose(img)
            except Exception:
                pass
            img = _flatten_to_rgb(img)
            img.thumbnail((target, target), Image.LANCZOS)
            if target > 600:
                try:
                    from PIL import ImageFilter
                    img = img.filter(ImageFilter.UnsharpMask(radius=0.6, percent=45, threshold=2))
                except Exception:
                    pass
            if lossless:
                # 🆕 2026-06-22 PNG(스크린샷/글씨/QR)=WebP _무손실_ — JPEG q92 글씨 뭉개짐 0, 대개 원본 PNG보다 작음.
                #   ≤2048 은 위 thumbnail 이 축소를 안 해 원본해상도 그대로 무손실 인코드(=lossless 복사).
                save_kwargs = {"lossless": True, "quality": 100, "method": 4}
                _fmt = "WEBP"
            else:
                save_kwargs = {"quality": qual, "optimize": True, "progressive": True}
                _fmt = "JPEG"
            if icc_profile:
                save_kwargs["icc_profile"] = icc_profile
            img.save(str(tmp), _fmt, **save_kwargs)
        os.replace(str(tmp), str(cache_path))
        return cache_path.is_file() and cache_path.stat().st_size > 0
    except Exception as e:
        logger.debug(f"[share-thumb] thumb skip: {abs_path.name} ({e})")
        try:
            if tmp is not None and tmp.exists():
                tmp.unlink()
        except OSError:
            pass
        return False


def _generate_thumb_and_preview(abs_path: Path, thumb_path: Path, preview_path: Path,
                                lossless: bool = False, which: str = "both") -> tuple:
    """격자썸네일(400) + 프리뷰(2048) 생성. 반환 (thumb_made, preview_made). 둘 다 JPEG, ICC 보존.
    품질: 썸 q80 / 프리뷰 q85 / lossless(PNG 스크린샷) q92. 프리뷰만 약한 UnsharpMask.

    which: "both" | "thumb" | "preview" — 어느 쪽을 생성할지.
      🔴 2026-06-17: 옛 "원본 1번 디코드 → 400+2048 _동시_"(AVIF 시절 궁여지책)를 _분리_.
        JPG+draft 로 작은 썸네일이 훨씬 싸졌으니, 썸네일 전체를 먼저 깔아 격자가 다다다닥 채워지게
        하고(which="thumb"), 가장 비싼 2048 프리뷰는 뒤로 미룬다(which="preview").
      🔴 which="thumb" 단독일 땐 JPEG draft(1/2~1/8 축소 디코드)로 풀디코드(=비용 54%)를 몇 배 단축."""
    need_thumb = which in ("both", "thumb") and not (thumb_path.is_file() and thumb_path.stat().st_size > 0)
    need_prev  = which in ("both", "preview") and not (preview_path.is_file() and preview_path.stat().st_size > 0)
    if not need_thumb and not need_prev:
        return (False, False)
    tmp_t = tmp_p = None
    made_t = made_p = False
    try:
        from PIL import Image, ImageOps, ImageFile, ImageFilter
        ImageFile.LOAD_TRUNCATED_IMAGES = True
        with Image.open(str(abs_path)) as src:
            # 🔴 썸네일만 필요(프리뷰 불필요)하면 JPEG draft 로 축소 디코드 — 디코드 비용 급감.
            #   2048 프리뷰가 필요할 땐 풀해상도가 있어야 하므로 draft 안 씀. 비-JPEG는 무시(안전).
            #   픽셀 접근(exif_transpose) _전_ 에 호출해야 적용됨.
            if need_thumb and not need_prev:
                try:
                    src.draft("RGB", (_IMAGE_THUMB_MAX_W * 2, _IMAGE_THUMB_MAX_W * 2))
                except Exception:
                    pass
            icc = src.info.get("icc_profile")
            try:
                src = ImageOps.exif_transpose(src)
            except Exception:
                pass
            src = _flatten_to_rgb(src)
            # ── 프리뷰 2048 (q85 / 무손실 q90) + 약한 샤픈 ──
            if need_prev:
                preview_path.parent.mkdir(parents=True, exist_ok=True)
                pv = src.copy()
                pv.thumbnail((_IMAGE_PREVIEW_MAX_W, _IMAGE_PREVIEW_MAX_W), Image.LANCZOS)
                if not lossless:   # 🆕 무손실(PNG 글씨/QR)은 샤픈하면 halo·뭉개짐 → 픽셀 그대로 유지
                    try:
                        pv = pv.filter(ImageFilter.UnsharpMask(radius=0.6, percent=45, threshold=2))
                    except Exception:
                        pass
                if lossless:
                    # 🆕 2026-06-22 PNG 프리뷰=WebP 무손실(.pv2048.ll.webp, preview_path 가 그 경로로 옴).
                    #   ≤2048 은 thumbnail 이 축소 안 해 원본해상도 무손실(=lossless 복사), >2048 만 2048 무손실 축소.
                    kw = {"lossless": True, "quality": 100, "method": 4}
                    _pfmt = "WEBP"
                else:
                    kw = {"quality": 85, "optimize": True, "progressive": True}
                    _pfmt = "JPEG"
                if icc:
                    kw["icc_profile"] = icc
                tmp_p = preview_path.with_name(preview_path.name + f".{uuid.uuid4().hex[:8]}.tmp")
                pv.save(str(tmp_p), _pfmt, **kw)
                os.replace(str(tmp_p), str(preview_path)); tmp_p = None
                made_p = preview_path.is_file() and preview_path.stat().st_size > 0
                try: pv.close()   # 🆕 2048 프리뷰 버퍼 즉시 해제(굽기 대량처리 메모리 누적 방지)
                except Exception: pass
            # ── 격자 400 (q78 / 무손실 q90) ──
            if need_thumb:
                thumb_path.parent.mkdir(parents=True, exist_ok=True)
                th = src.copy()
                th.thumbnail((_IMAGE_THUMB_MAX_W, _IMAGE_THUMB_MAX_W), Image.LANCZOS)
                kw = {"quality": 92 if lossless else 80, "optimize": True, "progressive": True}
                if icc:
                    kw["icc_profile"] = icc
                tmp_t = thumb_path.with_name(thumb_path.name + f".{uuid.uuid4().hex[:8]}.tmp.jpg")
                th.save(str(tmp_t), "JPEG", **kw)
                os.replace(str(tmp_t), str(thumb_path)); tmp_t = None
                made_t = thumb_path.is_file() and thumb_path.stat().st_size > 0
                try: th.close()   # 🆕 격자 썸 버퍼 즉시 해제
                except Exception: pass
        return (made_t, made_p)
    except Exception as e:
        logger.debug(f"[share-thumb] combo skip: {abs_path.name} ({e})")
        for t in (tmp_t, tmp_p):
            try:
                if t and t.exists():
                    t.unlink()
            except OSError:
                pass
        return (made_t, made_p)


def _preview_cache_path(thumb_cache_path: Path) -> Path:
    """thumb 캐시 경로에서 preview 캐시 경로 도출.
       2026-06-10: .preview.webp → .preview.avif (풀스크린 프리뷰도 AVIF).
       예: .../abc123.jpg → .../abc123.preview.avif"""
    name = thumb_cache_path.name
    if name.lower().endswith(".jpg"):
        return thumb_cache_path.with_name(name[:-4] + ".preview.jpg")
    return thumb_cache_path.with_name(name + ".preview.jpg")


def _prewarm_thumbs(source_id: str, source_root: Path, items: list[dict], mgr) -> None:
    """배경에서 이미지 썸네일(400px) + preview(1600px) 둘 다 미리 생성.

    2026-05-17: preview 도 prewarm. 그리드 + 라이트박스 양쪽 모두 첫 로드 즉시 캐시 hit.
    """
    from backend.catchbox import safe_resolve as _safe
    for item in items:
        cat = item.get("category", "")
        if cat != "image":
            continue
        rel = item.get("rel", "")
        if not rel:
            continue
        try:
            abs_path = _safe(source_root, rel)
        except (ValueError, OSError):
            continue
        if not abs_path.is_file():
            continue
        suffix = abs_path.suffix.lower()
        if suffix not in _IMAGE_THUMB_EXTS:
            continue
        # 2026-06-10: AVIF 캐시 경로 (.jpg → .avif)
        thumb_cache_jpg = mgr.thumb_cache_path(source_id, abs_path)
        thumb_cache = _thumb_cache_path(thumb_cache_jpg)
        # 1) 400px 그리드 썸네일 (AVIF)
        if not (thumb_cache.is_file() and thumb_cache.stat().st_size > 0):
            _generate_image_thumb(abs_path, thumb_cache)
        # 2) 1600px preview (라이트박스용, WebP)
        preview_cache = _preview_cache_path(thumb_cache_jpg)
        if not (preview_cache.is_file() and preview_cache.stat().st_size > 0):
            _generate_image_thumb(abs_path, preview_cache, _IMAGE_PREVIEW_MAX_W)


@router.get("/share/{token}/thumb")
async def share_thumb_api(token: str, request: Request, rel: str = "", size: str = ""):
    """
    게스트용 썸네일.
    - 이미지: Pillow 로 리사이즈 + 캐시
      - size 미지정 / 기본: 400px (그리드용, ~30KB)
      - size=preview: 1600px (라이트박스용, ~200-400KB)
    - 영상: 기존 lookup_thumbnail (ffmpeg 프레임 추출)
    2026-05-17: preview 모드 추가 — 라이트박스가 원본 5~15MB 대신 1600px 사용해
      LAN 에서도 0.1초 이내 표시. "사진첩" 체감 속도 달성.
    """
    from backend.api import _get_app_state, _get_catchbox, _cbx_decode_rel, _CBX_PLACEHOLDER_PNG
    result = _resolve_share(request, token)
    if not result:
        return Response(content=_CBX_PLACEHOLDER_PNG, media_type="image/png", status_code=404)
    share, src = result
    from backend.catchbox import safe_resolve as _safe
    source_root = Path(src.path)
    share_root = _safe(source_root, share.rel)

    dec_rel = _cbx_decode_rel(rel)
    try:
        abs_path = _safe(source_root, dec_rel)
        abs_path.resolve().relative_to(share_root.resolve())
    except ValueError:
        return Response(content=_CBX_PLACEHOLDER_PNG, media_type="image/png", status_code=403)
    if not abs_path.is_file():
        return Response(content=_CBX_PLACEHOLDER_PNG, media_type="image/png", status_code=404)

    state = _get_app_state(request)
    mgr = _get_catchbox(state)

    # ── 이미지인 경우: 리사이즈 썸네일 ──
    # 2026-06-10: AVIF 캐시 파일 (.avif)
    suffix = abs_path.suffix.lower()
    if suffix in _IMAGE_THUMB_EXTS:
        thumb_cache_jpg = mgr.thumb_cache_path(src.id, abs_path)
        thumb_cache = _thumb_webp_path(thumb_cache_jpg)
        # 2026-05-17: size=preview → 1600px 별도 캐시 파일
        if size == "preview":
            preview_cache = _preview_cache_path(thumb_cache_jpg)
            if preview_cache.is_file() and preview_cache.stat().st_size > 0:
                return _serve_thumb_file(preview_cache)
            ok = await asyncio.to_thread(
                _generate_image_thumb, abs_path, preview_cache, _IMAGE_PREVIEW_MAX_W
            )
            if ok:
                return _serve_thumb_file(preview_cache)
            # preview 실패 시 그리드 thumb 로 fallback (있으면)
            if thumb_cache.is_file() and thumb_cache.stat().st_size > 0:
                return _serve_thumb_file(thumb_cache)
            return Response(content=_CBX_PLACEHOLDER_PNG, media_type="image/png", status_code=404)
        # 기본 그리드 썸네일 (400px WebP)
        if thumb_cache.is_file() and thumb_cache.stat().st_size > 0:
            return _serve_thumb_file(thumb_cache)
        ok = await asyncio.to_thread(_generate_image_thumb, abs_path, thumb_cache)
        if ok:
            return _serve_thumb_file(thumb_cache)
        return Response(content=_CBX_PLACEHOLDER_PNG, media_type="image/png", status_code=404)

    # ── 영상 등 기타: 기존 lookup_thumbnail ──
    thumb_path = mgr.lookup_thumbnail(src.id, abs_path)
    if thumb_path and thumb_path.is_file():
        return _serve_thumb_file(thumb_path)
    return Response(content=_CBX_PLACEHOLDER_PNG, media_type="image/png", status_code=404)


def _serve_thumb_file(thumb_path: Path):
    """캐시된 썸네일 파일 — Fix 2026-05-29 (ChatGPT × 2 권장):
       옛 StreamingResponse + 64KB chunk loop → FileResponse (OS sendfile).
       Python generator / 수동 chunk 폐기. cache hit 시 PIL/uvicorn 모두 0 호출.
       Phase G-5 P1-4: 공유 사진은 개인 콘텐츠 — private 캐시 유지.
    """
    from backend.api import _vault_guess_mime
    return FileResponse(
        str(thumb_path),
        media_type=_vault_guess_mime(thumb_path),
        headers={"Cache-Control": "private, max-age=86400"},
    )


# =========================================================================
# Phase 5.5b — Sprite sheet endpoint
# =========================================================================
# 50개 thumbnail 을 10×5 grid (1600×800px) WebP 로 합성하여 1 요청에 전달.
# Worker request count: 1000장 갤러리 = 1000 req → 20 req (sprite 만, 98% 감소).
# 이미지 외 파일·실패 tile 은 회색 placeholder 로 채움.

def _flatten_to_rgb(img):
    """투명 PNG/팔레트 → RGB 변환 시 _흰 배경_ 으로 알파 합성.

    2026-05-22 fix: 단순 .convert("RGB") 는 alpha 채널 _drop_ 만 함 → 투명 영역이
    _검정_ 으로 처리됨 (사용자 보고: 투명 PNG 업로드 시 검은 박스 표시).
    흰 배경에 alpha 마스크로 paste 해서 자연스러운 표시.
    """
    from PIL import Image
    if img.mode == "RGB":
        return img
    if img.mode in ("RGBA", "LA"):
        bg = Image.new("RGB", img.size, (255, 255, 255))
        bg.paste(img, mask=img.split()[-1])
        return bg
    if img.mode == "P":
        # palette → RGBA 거쳐서 합성 (transparency 정보 보존)
        if "transparency" in img.info:
            img = img.convert("RGBA")
            bg = Image.new("RGB", img.size, (255, 255, 255))
            bg.paste(img, mask=img.split()[-1])
            return bg
        return img.convert("RGB")
    return img.convert("RGB")


# ── Share ZIP download (게스트용 — 선택/전체 다운로드) ──

@router.post("/share/{token}/zip")
async def share_zip_api(token: str, request: Request):
    """
    게스트용 ZIP 다운로드.
    Body: { "files": ["rel1", "rel2", ...] }   ← 선택 다운로드
          { "files": [] } 또는 생략              ← 현재 폴더 전체
          { "folder": "sub/dir" }                ← 특정 폴더 전체
    """
    from backend.api import _cbx_decode_rel
    result = _resolve_share(request, token)
    if not result:
        return Response(content="not found", status_code=404)
    share, src = result
    # 2026-05-22 fix (ChatGPT 자문 P1): allow_download 서버 강제.
    if not bool(getattr(share, "allow_download", True)):
        return Response(content="download disabled", status_code=403)
    from backend.catchbox import safe_resolve as _safe
    source_root = Path(src.path)
    share_root = _safe(source_root, share.rel)

    body = await request.json()
    file_rels = body.get("files", [])
    folder_rel = body.get("folder", "")

    # 파일 목록 수집
    abs_files = []  # (abs_path, arcname)

    if file_rels:
        # 선택 다운로드
        for rel in file_rels:
            dec = _cbx_decode_rel(rel)
            try:
                ap = _safe(source_root, dec)
                ap.resolve().relative_to(share_root.resolve())
            except ValueError:
                continue
            if ap.is_file():
                abs_files.append((ap, ap.name))
    else:
        # 전체 다운로드 (폴더)
        target_dir = share_root
        if folder_rel:
            dec = _cbx_decode_rel(folder_rel)
            try:
                target_dir = _safe(source_root, dec)
                target_dir.resolve().relative_to(share_root.resolve())
            except ValueError:
                return {"ok": False, "error": "invalid_folder"}
        if target_dir.is_dir():
            for fp in sorted(target_dir.rglob("*")):
                if fp.is_file():
                    try:
                        arcname = str(fp.relative_to(target_dir))
                    except ValueError:
                        continue
                    abs_files.append((fp, arcname))

    if not abs_files:
        return {"ok": False, "error": "no_files"}

    # ZIP 생성 → 임시 파일에 쓰고 스트리밍 (대용량 안전)
    import zipfile
    import tempfile

    zip_name = share.label or "CatchBox"
    zip_name = zip_name.replace("/", "_").replace("\\", "_")

    # 임시 파일에 ZIP 작성
    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".zip")
    tmp_path = tmp.name
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED) as zf:
            for abs_path, arcname in abs_files:
                try:
                    zf.write(abs_path, arcname)
                except Exception:
                    continue
        tmp.close()
    except Exception:
        tmp.close()
        import os
        os.unlink(tmp_path)
        return {"ok": False, "error": "zip_failed"}

    file_size = Path(tmp_path).stat().st_size

    def _zip_iter():
        try:
            with open(tmp_path, "rb") as f:
                while True:
                    chunk = f.read(1024 * 1024)  # 1MB chunks
                    if not chunk:
                        break
                    yield chunk
        finally:
            import os
            try:
                os.unlink(tmp_path)
            except Exception:
                pass

    return StreamingResponse(
        _zip_iter(),
        media_type="application/zip",
        headers={
            "Content-Disposition": (
                f'attachment; filename="CatchBox.zip"; '
                f"filename*=UTF-8''{urllib.parse.quote(zip_name + '.zip')}"
            ),
            "Content-Length": str(file_size),
        },
    )


# Phase 5.5b (2026-05-22, ChatGPT 권장):
# folder-only ZIP 다운로드용 GET endpoint. 프론트엔드가 <a href> 로 호출 →
# 브라우저 native download 직결 (resp.blob() 메모리 폭증 회피).
# selection (파일 N개) 은 기존 POST 유지 (선택은 보통 작아서 blob OK).
@router.get("/share/{token}/zip")
async def share_zip_get_api(token: str, request: Request, folder: str = ""):
    """게스트용 folder ZIP 다운로드 (GET) — 브라우저 native streaming.
    Query:
        folder: 폴더 rel (빈 문자열 = share root)
    """
    from backend.api import _cbx_decode_rel
    result = _resolve_share(request, token)
    if not result:
        return Response(content="not found", status_code=404)
    share, src = result
    # 2026-05-22 fix (ChatGPT 자문 P1): allow_download 서버 강제.
    if not bool(getattr(share, "allow_download", True)):
        return Response(content="download disabled", status_code=403)
    from backend.catchbox import safe_resolve as _safe
    source_root = Path(src.path)
    share_root = _safe(source_root, share.rel)

    target_dir = share_root
    if folder:
        try:
            target_dir = _safe(source_root, _cbx_decode_rel(folder))
            target_dir.resolve().relative_to(share_root.resolve())
        except ValueError:
            return Response(content="access denied", status_code=403)
    if not target_dir.is_dir():
        return Response(content="not folder", status_code=404)

    # 파일 목록 수집 — POST 와 동일 로직
    abs_files = []
    for fp in sorted(target_dir.rglob("*")):
        if fp.is_file():
            try:
                arcname = str(fp.relative_to(target_dir))
            except ValueError:
                continue
            abs_files.append((fp, arcname))

    if not abs_files:
        return Response(content="no files", status_code=404)

    # 임시 파일에 ZIP 작성 → streaming response (POST 와 동일)
    import zipfile
    import tempfile

    zip_name = share.label or "CatchBox"
    zip_name = zip_name.replace("/", "_").replace("\\", "_")

    tmp = tempfile.NamedTemporaryFile(delete=False, suffix=".zip")
    tmp_path = tmp.name
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_STORED) as zf:
            for abs_path, arcname in abs_files:
                try:
                    zf.write(abs_path, arcname)
                except Exception:
                    continue
        tmp.close()
    except Exception:
        tmp.close()
        import os
        os.unlink(tmp_path)
        return Response(content="zip failed", status_code=500)

    file_size = Path(tmp_path).stat().st_size

    def _zip_iter():
        try:
            with open(tmp_path, "rb") as f:
                while True:
                    chunk = f.read(1024 * 1024)
                    if not chunk:
                        break
                    yield chunk
        finally:
            import os
            try:
                os.unlink(tmp_path)
            except Exception:
                pass

    return StreamingResponse(
        _zip_iter(),
        media_type="application/zip",
        headers={
            "Content-Disposition": (
                f'attachment; filename="CatchBox.zip"; '
                f"filename*=UTF-8''{urllib.parse.quote(zip_name + '.zip')}"
            ),
            "Content-Length": str(file_size),
        },
    )


# ── Share CRUD (관리자용 — 이번 Phase에서는 API만 제공, UI는 다음) ──

# V4 share Cloudflare KV hook (`_kv_fire_and_forget`) 폐기 (2026-05-28 v1).
#   V4 share endpoints 자체가 삭제되어 호출자 없음.
#   V5 (api_share_v5.py) 는 자체 _og_meta_fire_and_forget 사용.


def _external_share_status(state) -> Dict[str, Any]:
    """v4.11.4 (2026-04-23): 외부 공유 가능 여부 진단.

    공유 토큰을 만들기 전에 "외부에서 실제 도달 가능한지" 검증.
    실패 시 프론트에 명확한 사유 반환 → 토큰 자체를 만들지 않아
    "링크는 생겼는데 왜 안 되지?" 혼란 제거.

    검증 순서:
      1) direct_external_base_url 존재?         → 없으면 no_external_route
      2) URL 호스트가 사설 대역 (RFC1918)?       → 이중 NAT / 내부 공유만 가능
      3) URL 호스트가 CGNAT 대역 (100.64.0.0/10)? → 통신사 공유 IP — 외부 도달 불가
      4) 통과 → ready=True
    """
    # v4.11.4 (2026-04-23): 수동 override 우선. 사용자가 설정 페이지에서 공인 주소를
    #   직접 입력했으면 UPnP 실패해도 토큰 생성 허용 — 실제 연결 여부는 사용자 책임.
    try:
        override = (state.config.get("direct_external_override", "") or "").strip()
        if override:
            return {"ready": True, "reason": "manual_override", "message": ""}
    except Exception:
        pass

    # v4.11.4: 3개 케이스 공통 톤 — 자동 연결 실패 안내 + 해결법 2가지는 모달 정적 HTML 에 제시.
    #   reason 은 진단 코드로만 구분 (지원 요청 시 사용).
    COMMON_MSG = "자동으로 외부 연결을 맺지 못했어요. 아래 두 가지 방법 중 하나로 해결할 수 있어요."
    url = getattr(state, "direct_external_base_url", "") or ""
    if not url:
        return {"ready": False, "reason": "no_external_route", "message": COMMON_MSG}
    try:
        from urllib.parse import urlparse
        import ipaddress
        host = (urlparse(url).hostname or "").strip()
        if host:
            try:
                ip = ipaddress.ip_address(host)
                if ip.is_private:
                    return {"ready": False, "reason": "private_ip", "message": COMMON_MSG}
                if ip in ipaddress.ip_network("100.64.0.0/10"):
                    return {"ready": False, "reason": "cgnat", "message": COMMON_MSG}
            except ValueError:
                # host 가 도메인 (DDNS 등) — OK, 통과
                pass
    except Exception:
        logger.debug("[share] external status check exception", exc_info=True)
    return {"ready": True, "reason": "ok", "message": ""}


# V4 share endpoints (/share/create, /list, /toggle, /remove, /find) 완전 폐기 (2026-05-28 v1).
#   현재 frontend = V5 API (/api/v5/share/links/*) 만 사용.
#   V4 ShareManager 데이터 모델 자체는 다른 endpoint 들 (zip 다운로드 등) 에서 일부 참조 가능 — 보존.
#   대체 endpoint: api_share_v5.py 의 /v5/share/links/create, /update, /remove.


# ── Stage 6-SYNC (2026-04-20): Cloudflare KV 관리 엔드포인트 ─────────────

@router.get("/cfsync/status")
async def cfsync_status_api(request: Request):
    """KV 동기화 현재 상태 — 설정 UI 표시용 (Proxy 모드).
    2026-05-17 Proxy 모델 전환 이후: account_id/namespace_id/api_token 검증 폐기.
    sync_enabled=True 이면 ready. Worker /api/register 가 모든 KV 쓰기 대행.
    """
    from backend.api import _get_app_state
    state = _get_app_state(request)
    cfg = state.config
    enabled = bool(cfg.get("cloudflare_sync_enabled", True))
    return {
        "ok": True,
        "enabled": enabled,
        "ready": enabled,
        "mode": "proxy",
        "direct_external_base_url": getattr(state, "direct_external_base_url", ""),
    }


@router.post("/cfsync/test")
async def cfsync_test_api(request: Request):
    """Cloudflare API 연결 테스트 — 키 목록 1건 가져와서 인증 확인."""
    from backend.api import _get_app_state
    from backend.cloudflare_kv import get_kv_sync
    state = _get_app_state(request)
    result = await get_kv_sync(state).test_connection()
    return {"ok": bool(result.get("ok")), **result}


@router.post("/cfsync/reconcile")
async def cfsync_reconcile_api(request: Request):
    """모든 활성 공유를 현재 외부 URL 기준으로 KV 에 재등록 + stale 제거."""
    from backend.api import _get_app_state
    from backend.cloudflare_kv import get_kv_sync
    state = _get_app_state(request)
    result = await get_kv_sync(state).reconcile()
    return result
