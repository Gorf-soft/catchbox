"""
CatchBox V4 — Network Diagnostic Helper
로컬 네트워크 상태를 진단해서 직결형 공유 판정에 사용한다.

Phase 1: 진단만 수행 (포트 개방 없음)
Phase 2: IPv6 글로벌 주소를 외부 공유 경로 1차 후보로 승격
Phase 3: IPv6 direct ready 를 로컬 검증 기반으로 보수적 판정
Phase 4: 실제 서버 bind 상태를 IPv6 ready 판정에 연결
Phase 5 (현재): WAN IPv4 분류 — UPnP external_ip 의 공인/사설/CGNAT 판정

- UPnP / NAT-PMP / PCP 포트 개방 없음
- 외부 health-check 서버 의존 없음
- 제3자 서비스 연동 없음
"""

import ipaddress
import logging
import socket
from dataclasses import dataclass, asdict, field
from typing import List

logger = logging.getLogger("catchbox.net_diag")


# ── 상수 ──────────────────────────────────────────────────────────────

_DIAG_TIMEOUT = 1.5  # 소켓 타임아웃(초)


# ── 결과 구조 ─────────────────────────────────────────────────────────

@dataclass
class NetDiag:
    """직결형 공유 네트워크 진단 결과."""

    # IPv4
    lan_ip: str = ""              # 기본 LAN 주소 (e.g. 192.168.0.7)
    has_ipv4_lan: bool = False    # 사설 IPv4 주소가 있는가
    ipv4_is_private: bool = True  # LAN IP가 사설 대역인가

    # IPv6 — 후보
    ipv6_global: bool = False                   # 글로벌 IPv6 주소가 하나라도 있는가
    ipv6_candidates: List[str] = field(default_factory=list)
    ipv6_candidate_found: bool = False          # 후보 존재
    ipv6_primary: str = ""                      # 선택된 대표 IPv6 주소
    ipv6_url_host: str = ""                     # URL용 bracket 형식

    # IPv6 — 검증
    ipv6_verified: bool = False                 # 로컬 검증 완료
    ipv6_verify_reason: str = "no_ipv6_candidate"
    ipv6_primary_still_present: bool = False    # primary 가 현재 NIC 에 여전히 존재
    server_ipv6_listenable: bool = False        # OS AF_INET6 bind 가능

    # 서버 런타임 (app_state 에서 전달받음)
    server_runtime_ready: bool = False
    server_bind_host: str = ""
    server_bind_family: str = "unknown"         # ipv4 / ipv6 / dual / unknown
    server_dual_stack: bool = False
    server_ipv6_runtime_capable: bool = False   # 실서버가 IPv6 손님 가능

    # IPv6 — 승격
    can_ipv6_direct: bool = False               # 검증 완료 시에만 true
    external_candidate: str = ""                # 검증 완료 시에만 채워짐

    # 서버
    port: int = 0                               # 앱 서빙 포트

    # 판정
    can_lan_share: bool = False                 # 같은 네트워크 공유 가능
    needs_router_setup: bool = True             # 외부 공유에 공유기 설정 필요
    reason: str = "unknown"                     # 판정 근거 코드

    # URL 편의
    lan_url: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


# ── 진단 함수 ─────────────────────────────────────────────────────────

def diagnose(
    lan_ip: str = "",
    port: int = 0,
    server_bind_host: str = "",
    server_bind_family: str = "unknown",
    server_dual_stack: bool = False,
    server_runtime_ready: bool = False,
) -> NetDiag:
    """
    현재 PC 네트워크를 진단한다.

    Parameters
    ----------
    lan_ip : str
        app_state.lan_ip (이미 알려진 값). 빈 문자열이면 자체 탐지.
    port : int
        app_state.port.
    server_bind_host : str
        실행 중인 서버의 bind host (예: "0.0.0.0", "::")
    server_bind_family : str
        서버 bind family ("ipv4" / "ipv6" / "dual" / "unknown")
    server_dual_stack : bool
        서버가 dual stack 으로 떠 있는가
    server_runtime_ready : bool
        서버가 정상 기동 상태인가
    """
    result = NetDiag(
        port=port,
        server_bind_host=server_bind_host,
        server_bind_family=server_bind_family,
        server_dual_stack=server_dual_stack,
        server_runtime_ready=server_runtime_ready,
    )

    try:
        # ── 1. IPv4 LAN 주소 ──────────────────────────────────────
        if not lan_ip or lan_ip == "127.0.0.1":
            lan_ip = _detect_lan_ipv4()
        result.lan_ip = lan_ip

        if lan_ip and lan_ip != "127.0.0.1":
            try:
                addr = ipaddress.ip_address(lan_ip)
                result.has_ipv4_lan = True
                result.ipv4_is_private = addr.is_private
            except ValueError:
                result.has_ipv4_lan = False
                result.ipv4_is_private = True
        else:
            result.has_ipv4_lan = False

        # ── 2. IPv6 글로벌 후보 수집 + 대표 주소 선택 ────────────
        result.ipv6_candidates = _collect_global_ipv6()
        result.ipv6_global = len(result.ipv6_candidates) > 0
        result.ipv6_candidate_found = result.ipv6_global

        if result.ipv6_candidate_found:
            result.ipv6_primary = result.ipv6_candidates[0]
            result.ipv6_url_host = f"[{result.ipv6_primary}]"

        # ── 3. 서버 IPv6 런타임 능력 판정 ────────────────────────
        result.server_ipv6_runtime_capable = _check_server_ipv6_capable(
            server_runtime_ready, server_bind_family, server_dual_stack,
        )

        # ── 4. IPv6 로컬 검증 ────────────────────────────────────
        _verify_ipv6(result)

        # ── 5. LAN URL ───────────────────────────────────────────
        if result.has_ipv4_lan and port:
            result.lan_url = f"http://{result.lan_ip}:{port}"

        # ── 6. 공유 가능 판정 ─────────────────────────────────────
        result.can_lan_share = result.has_ipv4_lan and port > 0

        # ── 7. 외부 공유 필요성 / 후보 판정 ──────────────────────
        if result.can_ipv6_direct:
            result.needs_router_setup = False
            result.reason = "ipv6_direct_verified"
        elif result.ipv6_candidate_found:
            result.needs_router_setup = True
            result.reason = "ipv6_candidate_unverified"
        elif result.has_ipv4_lan and result.ipv4_is_private:
            result.needs_router_setup = True
            result.reason = "private_ipv4_only"
        elif result.has_ipv4_lan and not result.ipv4_is_private:
            result.needs_router_setup = False
            result.reason = "public_ipv4_detected"
        else:
            result.needs_router_setup = True
            result.reason = "no_lan_address"

    except Exception as e:
        logger.warning(f"[net_diag] 진단 실패: {e}")
        result.reason = "diag_error"
        result.ipv6_verify_reason = "diag_error"
        result.can_lan_share = False

    return result


# ── 서버 IPv6 런타임 능력 판정 ────────────────────────────────────────

def _check_server_ipv6_capable(
    runtime_ready: bool, bind_family: str, dual_stack: bool,
) -> bool:
    """
    실행 중인 서버가 IPv6 direct 손님을 받을 수 있는가.

    - runtime_ready=False → False (서버 미기동)
    - bind_family="ipv4" → False
    - bind_family="ipv6" → True
    - bind_family="dual" → True
    - bind_family="unknown" → False (보수적)
    """
    if not runtime_ready:
        return False
    return bind_family in ("ipv6", "dual")


# ── IPv6 검증 ─────────────────────────────────────────────────────────

def _verify_ipv6(result: NetDiag) -> None:
    """
    IPv6 direct 승격 검증 (로컬 검증 + 서버 런타임).

    조건 모두 충족 시 verified:
    1. ipv6_candidate_found == True
    2. ipv6_primary 가 재수집 시 여전히 존재
    3. AF_INET6 socket bind 가능 (OS 수준)
    4. port > 0
    5. server_runtime_ready == True
    6. server_ipv6_runtime_capable == True
    """

    # Step 0: 후보 없음
    if not result.ipv6_candidate_found:
        result.ipv6_verify_reason = "no_ipv6_candidate"
        return

    # Step 1: 서버 런타임 확인 (빠른 실패)
    if not result.server_runtime_ready:
        result.ipv6_verify_reason = "server_not_ready"
        return

    # Step 2: 서버 IPv6 능력 확인
    if not result.server_ipv6_runtime_capable:
        if result.server_bind_family == "ipv4":
            result.ipv6_verify_reason = "server_ipv4_only"
        elif result.server_bind_family == "unknown":
            result.ipv6_verify_reason = "server_bind_unknown"
        else:
            result.ipv6_verify_reason = "server_ipv4_only"
        return

    # Step 3: primary 주소 재검증 — 현재 NIC에 여전히 존재하는지
    fresh_candidates = _collect_global_ipv6()
    result.ipv6_primary_still_present = result.ipv6_primary in fresh_candidates

    if not result.ipv6_primary_still_present:
        result.ipv6_verify_reason = "primary_missing"
        return

    # Step 4: IPv6 socket bind 가능성 검사 (OS 수준)
    result.server_ipv6_listenable = _probe_ipv6_bind()

    if not result.server_ipv6_listenable:
        result.ipv6_verify_reason = "ipv6_bind_failed"
        return

    # Step 5: 포트 확인
    if result.port <= 0:
        result.ipv6_verify_reason = "no_port"
        return

    # ── 모든 조건 충족 → verified ─────────────────────────────
    result.ipv6_verified = True
    result.ipv6_verify_reason = "verified"
    result.can_ipv6_direct = True
    result.external_candidate = f"http://[{result.ipv6_primary}]:{result.port}"


def _probe_ipv6_bind() -> bool:
    """
    AF_INET6 소켓을 ephemeral port에 bind해서
    이 시스템이 IPv6 listen 가능한지 확인한다.
    실제 앱 서버 소켓은 건드리지 않는다.
    """
    try:
        with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as s:
            s.settimeout(_DIAG_TIMEOUT)
            s.bind(("::1", 0))
            return True
    except Exception as e:
        logger.debug(f"[net_diag] IPv6 bind probe 실패: {e}")
        return False


# ── Phase 4: 경량 IPv6 체크 ──────────────────────────────────────────

def check_ipv6_quick(
    port: int,
    server_bind_family: str = "unknown",
    server_dual_stack: bool = False,
    server_runtime_ready: bool = False,
) -> tuple:
    """
    IPv6 direct 가능 여부만 빠르게 확인한다.
    전체 diagnose() 대비 IPv4 LAN 감지·WAN 분류를 생략.

    Returns
    -------
    (verified: bool, reason: str, external_candidate_url: str)
    """
    # 1. IPv6 글로벌 주소 수집
    candidates = _collect_global_ipv6()
    if not candidates:
        return (False, "no_ipv6_candidate", "")

    primary = candidates[0]

    # 2. 서버 런타임 확인
    if not server_runtime_ready:
        return (False, "server_not_ready", "")

    # 3. 서버 IPv6 능력 확인
    if not _check_server_ipv6_capable(server_runtime_ready, server_bind_family, server_dual_stack):
        if server_bind_family == "ipv4":
            return (False, "server_ipv4_only", "")
        return (False, "server_bind_unknown", "")

    # 4. primary 재검증 — NIC에 여전히 존재?
    fresh = _collect_global_ipv6()
    if primary not in fresh:
        return (False, "primary_missing", "")

    # 5. IPv6 bind 가능성
    if not _probe_ipv6_bind():
        return (False, "ipv6_bind_failed", "")

    # 6. 포트
    if port <= 0:
        return (False, "no_port", "")

    return (True, "verified", f"http://[{primary}]:{port}")


# ── 내부 헬퍼 ─────────────────────────────────────────────────────────

def _detect_lan_ipv4() -> str:
    """UDP 커넥트로 기본 LAN IPv4 주소를 알아낸다."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(_DIAG_TIMEOUT)
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except Exception:
        return "127.0.0.1"


# ── WAN IPv4 분류 ─────────────────────────────────────────────────────

# CGNAT 대역: 100.64.0.0/10 (RFC 6598)
_CGNAT_NET = ipaddress.ip_network("100.64.0.0/10")


@dataclass
class WanIpv4Diag:
    """UPnP external IP의 WAN 품질 분류."""
    wan_ip: str = ""
    wan_ip_valid: bool = False
    wan_ip_public: bool = False
    wan_ip_private: bool = False
    wan_ip_cgnat: bool = False
    wan_ip_loopback: bool = False
    wan_ip_reserved: bool = False
    wan_reachability_grade: str = "unknown"   # public / private / cgnat / invalid / unknown
    wan_reason: str = "not_classified"


def classify_wan_ipv4(ip_str: str) -> WanIpv4Diag:
    """
    UPnP가 반환한 external_ip 문자열을 분류한다.

    Returns
    -------
    WanIpv4Diag
        wan_reachability_grade 와 세부 플래그가 채워진 결과
    """
    result = WanIpv4Diag(wan_ip=ip_str)

    if not ip_str or not ip_str.strip():
        result.wan_reason = "external_ip_missing"
        result.wan_reachability_grade = "unknown"
        return result

    # IPv6 문자열이 들어온 경우
    if ":" in ip_str:
        result.wan_reason = "invalid_ipv4"
        result.wan_reachability_grade = "invalid"
        return result

    try:
        addr = ipaddress.ip_address(ip_str.strip())
    except ValueError:
        result.wan_reason = "invalid_ipv4"
        result.wan_reachability_grade = "invalid"
        return result

    # IPv6 객체가 되면 invalid
    if addr.version != 4:
        result.wan_reason = "invalid_ipv4"
        result.wan_reachability_grade = "invalid"
        return result

    result.wan_ip_valid = True

    # 분류 순서: loopback → CGNAT → private → reserved/link-local/multicast → public
    if addr.is_loopback:
        result.wan_ip_loopback = True
        result.wan_reachability_grade = "invalid"
        result.wan_reason = "loopback_ipv4"
    elif addr in _CGNAT_NET:
        result.wan_ip_cgnat = True
        result.wan_reachability_grade = "cgnat"
        result.wan_reason = "carrier_grade_nat"
    elif addr.is_private:
        result.wan_ip_private = True
        result.wan_reachability_grade = "private"
        result.wan_reason = "private_ipv4"
    elif addr.is_link_local or addr.is_multicast or addr.is_reserved:
        result.wan_ip_reserved = True
        result.wan_reachability_grade = "invalid"
        result.wan_reason = "reserved_ipv4"
    else:
        result.wan_ip_public = True
        result.wan_reachability_grade = "public"
        result.wan_reason = "public_ipv4"

    logger.debug(
        f"[net_diag] WAN classify: ip={ip_str} "
        f"grade={result.wan_reachability_grade} reason={result.wan_reason}"
    )
    return result


def _collect_global_ipv6() -> List[str]:
    """
    로컬 NIC에서 글로벌 유니캐스트 IPv6 주소를 수집한다.
    link-local(fe80::), loopback(::1), ULA(fd00::) 는 제외.
    """
    candidates: List[str] = []
    try:
        infos = socket.getaddrinfo(
            socket.gethostname(), None, socket.AF_INET6,
            socket.SOCK_STREAM, 0, 0,
        )
        seen = set()
        for info in infos:
            addr_str = info[4][0]
            if "%" in addr_str:
                addr_str = addr_str.split("%")[0]
            if addr_str in seen:
                continue
            seen.add(addr_str)
            try:
                addr = ipaddress.ip_address(addr_str)
            except ValueError:
                continue
            if addr.is_global:
                candidates.append(addr_str)
    except Exception as e:
        logger.debug(f"[net_diag] IPv6 수집 실패: {e}")
    return candidates
