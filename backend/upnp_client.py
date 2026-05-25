"""
CatchBox V4 — UPnP IGD Client
공유기가 UPnP IGD를 지원하면 포트를 자동 개방한다.

- Pure Python: SSDP M-SEARCH + SOAP (외부 라이브러리 없음)
- TCP 포트 매핑만 (UDP 불필요)
- 매핑 1회 시도 (재시도는 direct_share.py refresh worker 에서 관리)
- lease 3600초 (1시간), 결과에 lease_seconds 포함
- 실패해도 앱 기능에 지장 없음 (best-effort)
"""

import logging
import re
import socket
import time
import urllib.parse
from dataclasses import dataclass
from typing import Optional
from xml.etree import ElementTree

import requests

logger = logging.getLogger("catchbox.upnp")

# ── 상수 ──────────────────────────────────────────────────────────────

_SSDP_ADDR = "239.255.255.250"
_SSDP_PORT = 1900
_SSDP_TIMEOUT = 4  # seconds
_SSDP_RETRIES = 3  # M-SEARCH 재시도 횟수

# v4.11.3 (2026-04-23): IGD control_url 캐시.
#   시작 시 try_map_port 가 저장 → 종료 시 remove_port_mapping 이 재사용.
#   SSDP discovery (최대 24s) 스킵 → 앱 즉시 종료.
_cached_control_url = None
_cached_service_type = None
_SOAP_TIMEOUT = 5  # seconds
_LEASE_DURATION = 3600  # 1시간

_SSDP_SEARCH_TARGETS = [
    "urn:schemas-upnp-org:device:InternetGatewayDevice:1",
    "urn:schemas-upnp-org:device:InternetGatewayDevice:2",
]

_WAN_SERVICE_TYPES = [
    "urn:schemas-upnp-org:service:WANIPConnection:1",
    "urn:schemas-upnp-org:service:WANIPConnection:2",
    "urn:schemas-upnp-org:service:WANPPPConnection:1",
]


# ── 결과 구조 ─────────────────────────────────────────────────────────

@dataclass
class UpnpMappingResult:
    """UPnP 포트 매핑 결과."""
    success: bool = False
    available: bool = False       # IGD 장치가 발견되었는가
    external_ip: str = ""         # 공유기의 외부 IP
    external_port: int = 0        # 매핑된 외부 포트
    internal_port: int = 0        # 내부 포트
    lease_seconds: int = 0        # 요청한 lease 시간 (성공 시)
    reason: str = "not_attempted" # 결과 사유 코드

    def to_dict(self) -> dict:
        return {
            "success": self.success,
            "available": self.available,
            "external_ip": self.external_ip,
            "external_port": self.external_port,
            "internal_port": self.internal_port,
            "lease_seconds": self.lease_seconds,
            "reason": self.reason,
        }


# ── SSDP Discovery ───────────────────────────────────────────────────

def _ssdp_discover() -> Optional[str]:
    """
    SSDP M-SEARCH로 UPnP IGD 장치의 Location URL을 찾는다.
    발견하면 Location URL 문자열, 못 찾으면 None.

    UDP 비신뢰 특성을 고려해 ST당 최대 _SSDP_RETRIES회 재시도하며,
    소켓을 LAN IP에 명시적 바인드하여 Windows 멀티캐스트 라우팅을 안정화한다.
    """
    local_ip = _get_local_ip()
    bind_addr = local_ip if local_ip != "0.0.0.0" else ""

    for st in _SSDP_SEARCH_TARGETS:
        msg = (
            "M-SEARCH * HTTP/1.1\r\n"
            f"HOST: {_SSDP_ADDR}:{_SSDP_PORT}\r\n"
            'MAN: "ssdp:discover"\r\n'
            "MX: 2\r\n"
            f"ST: {st}\r\n"
            "\r\n"
        )
        for attempt in range(1, _SSDP_RETRIES + 1):
            try:
                with socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP) as s:
                    s.settimeout(_SSDP_TIMEOUT)
                    # LAN IP에 바인드 — Windows에서 멀티캐스트 라우팅 안정화
                    if bind_addr:
                        try:
                            s.bind((bind_addr, 0))
                        except OSError:
                            pass  # 바인드 실패 시 OS 기본 경로 사용
                    s.sendto(msg.encode("utf-8"), (_SSDP_ADDR, _SSDP_PORT))
                    logger.debug(
                        f"[upnp] SSDP M-SEARCH sent: ST={st} "
                        f"attempt={attempt}/{_SSDP_RETRIES} bind={bind_addr or 'any'}"
                    )

                    while True:
                        try:
                            data, addr = s.recvfrom(4096)
                            text = data.decode("utf-8", errors="replace")
                            # Location 헤더 추출
                            m = re.search(r"LOCATION:\s*(.+?)[\r\n]", text, re.IGNORECASE)
                            if m:
                                location = m.group(1).strip()
                                logger.debug(
                                    f"[upnp] IGD found: {location} "
                                    f"(from {addr[0]}, attempt {attempt})"
                                )
                                return location
                        except socket.timeout:
                            break
            except Exception as e:
                logger.debug(
                    f"[upnp] SSDP search failed for {st} "
                    f"attempt={attempt}: {e}"
                )

            # 재시도 간 짧은 대기 (마지막 시도 제외)
            if attempt < _SSDP_RETRIES:
                time.sleep(0.5)

    logger.info(
        f"[upnp] SSDP discovery exhausted: "
        f"{_SSDP_RETRIES} attempts × {len(_SSDP_SEARCH_TARGETS)} STs, "
        f"bind={bind_addr or 'any'}"
    )
    return None


# ── XML Description Parsing ──────────────────────────────────────────

def _find_wan_service(location: str) -> Optional[tuple]:
    """
    IGD XML description에서 WAN*Connection 서비스의 controlURL을 찾는다.
    Returns: (control_url, service_type) 또는 None
    """
    try:
        resp = requests.get(location, timeout=_SOAP_TIMEOUT)
        resp.raise_for_status()
    except Exception as e:
        logger.debug(f"[upnp] Failed to fetch device description: {e}")
        return None

    # XML 네임스페이스 무시하고 파싱
    xml_text = resp.text
    try:
        root = ElementTree.fromstring(xml_text)
    except ElementTree.ParseError as e:
        logger.debug(f"[upnp] XML parse error: {e}")
        return None

    # 네임스페이스 제거 (편의를 위해)
    ns_pattern = re.compile(r"\{[^}]+\}")

    def _strip_ns(tag):
        return ns_pattern.sub("", tag)

    # 모든 service 요소에서 WAN*Connection 찾기
    for elem in root.iter():
        if _strip_ns(elem.tag) == "service":
            stype_elem = None
            ctrl_elem = None
            for child in elem:
                tag = _strip_ns(child.tag)
                if tag == "serviceType":
                    stype_elem = child
                elif tag == "controlURL":
                    ctrl_elem = child

            if stype_elem is not None and ctrl_elem is not None:
                stype = (stype_elem.text or "").strip()
                ctrl = (ctrl_elem.text or "").strip()
                if stype in _WAN_SERVICE_TYPES and ctrl:
                    # controlURL 을 절대 URL로 변환
                    base = location
                    if ctrl.startswith("/"):
                        parsed = urllib.parse.urlparse(location)
                        ctrl_url = f"{parsed.scheme}://{parsed.netloc}{ctrl}"
                    elif ctrl.startswith("http"):
                        ctrl_url = ctrl
                    else:
                        ctrl_url = urllib.parse.urljoin(base, ctrl)

                    logger.debug(f"[upnp] WAN service: type={stype}, control={ctrl_url}")
                    return (ctrl_url, stype)

    return None


# ── SOAP Calls ───────────────────────────────────────────────────────

def _soap_call(control_url: str, service_type: str, action: str, args: str) -> Optional[str]:
    """SOAP 요청을 보내고 응답 XML 문자열을 반환한다."""
    body = (
        '<?xml version="1.0"?>'
        '<s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/"'
        ' s:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/">'
        "<s:Body>"
        f'<u:{action} xmlns:u="{service_type}">'
        f"{args}"
        f"</u:{action}>"
        "</s:Body>"
        "</s:Envelope>"
    )
    headers = {
        "Content-Type": 'text/xml; charset="utf-8"',
        "SOAPAction": f'"{service_type}#{action}"',
    }
    try:
        resp = requests.post(control_url, data=body, headers=headers, timeout=_SOAP_TIMEOUT)
        return resp.text
    except Exception as e:
        logger.debug(f"[upnp] SOAP call failed ({action}): {e}")
        return None


def _get_external_ip(control_url: str, service_type: str) -> str:
    """공유기의 외부 IP 주소를 가져온다."""
    xml = _soap_call(control_url, service_type, "GetExternalIPAddress", "")
    if not xml:
        return ""
    m = re.search(r"<NewExternalIPAddress>([^<]+)</NewExternalIPAddress>", xml)
    return m.group(1).strip() if m else ""


def _get_local_ip() -> str:
    """로컬 LAN IP (공유기 향)."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.settimeout(1)
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except Exception:
        return "0.0.0.0"


def _add_port_mapping(
    control_url: str,
    service_type: str,
    external_port: int,
    internal_ip: str,
    internal_port: int,
    description: str = "CatchBox Direct Share",
    lease: int = _LEASE_DURATION,
) -> bool:
    """AddPortMapping SOAP 호출. 성공하면 True."""
    args = (
        f"<NewRemoteHost></NewRemoteHost>"
        f"<NewExternalPort>{external_port}</NewExternalPort>"
        f"<NewProtocol>TCP</NewProtocol>"
        f"<NewInternalPort>{internal_port}</NewInternalPort>"
        f"<NewInternalClient>{internal_ip}</NewInternalClient>"
        f"<NewEnabled>1</NewEnabled>"
        f"<NewPortMappingDescription>{description}</NewPortMappingDescription>"
        f"<NewLeaseDuration>{lease}</NewLeaseDuration>"
    )
    xml = _soap_call(control_url, service_type, "AddPortMapping", args)
    if xml is None:
        return False
    # 에러 응답 확인
    if "<errorCode>" in xml:
        m = re.search(r"<errorCode>(\d+)</errorCode>", xml)
        code = m.group(1) if m else "unknown"
        logger.warning(f"[upnp] AddPortMapping error: code={code}")
        return False
    return True


def _delete_port_mapping(
    control_url: str,
    service_type: str,
    external_port: int,
) -> bool:
    """DeletePortMapping SOAP 호출. 성공하면 True."""
    args = (
        f"<NewRemoteHost></NewRemoteHost>"
        f"<NewExternalPort>{external_port}</NewExternalPort>"
        f"<NewProtocol>TCP</NewProtocol>"
    )
    xml = _soap_call(control_url, service_type, "DeletePortMapping", args)
    if xml is None:
        return False
    if "<errorCode>" in xml:
        return False
    return True


# ── Public API ───────────────────────────────────────────────────────

def try_map_port(internal_port: int, external_port: int = 0) -> UpnpMappingResult:
    """
    UPnP IGD를 통해 TCP 포트 매핑을 시도한다.

    Parameters
    ----------
    internal_port : int
        앱 서버 포트 (로컬).
    external_port : int
        원하는 외부 포트. 0이면 internal_port 와 동일 사용, 실패 시 high-port 1회 재시도.

    Returns
    -------
    UpnpMappingResult
    """
    result = UpnpMappingResult(internal_port=internal_port)

    # 1. SSDP Discovery
    location = _ssdp_discover()
    if not location:
        result.reason = "no_igd_found"
        logger.info("[upnp] No IGD device found")
        return result

    result.available = True

    # 2. WAN service 찾기
    svc = _find_wan_service(location)
    if not svc:
        result.reason = "no_wan_service"
        logger.info("[upnp] IGD found but no WAN service")
        return result

    control_url, service_type = svc

    # v4.11.3 (2026-04-23): IGD control_url 캐시 — 종료 시 remove_port_mapping 이
    #   재사용하여 SSDP discovery (최대 24s 소비) 스킵. 앱 종료 지연 해결.
    global _cached_control_url, _cached_service_type
    _cached_control_url = control_url
    _cached_service_type = service_type

    # 3. 외부 IP 가져오기
    ext_ip = _get_external_ip(control_url, service_type)
    if ext_ip:
        result.external_ip = ext_ip

    # 4. 로컬 IP
    local_ip = _get_local_ip()

    # 5. 포트 매핑 시도
    preferred = external_port if external_port > 0 else internal_port

    if _add_port_mapping(control_url, service_type, preferred, local_ip, internal_port):
        result.success = True
        result.external_port = preferred
        result.lease_seconds = _LEASE_DURATION
        result.reason = "mapped"
        logger.info(f"[upnp] Port mapped: {ext_ip}:{preferred} → {local_ip}:{internal_port}")
        return result

    # same-port 실패 → high-port 1회 시도 (49152 + internal_port % 16384)
    fallback_port = 49152 + (internal_port % 16384)
    if fallback_port == preferred:
        fallback_port += 1

    logger.info(f"[upnp] Preferred port {preferred} failed, trying fallback {fallback_port}")
    if _add_port_mapping(control_url, service_type, fallback_port, local_ip, internal_port):
        result.success = True
        result.external_port = fallback_port
        result.lease_seconds = _LEASE_DURATION
        result.reason = "mapped_fallback"
        logger.info(f"[upnp] Port mapped (fallback): {ext_ip}:{fallback_port} → {local_ip}:{internal_port}")
        return result

    result.reason = "mapping_failed"
    logger.warning("[upnp] All port mapping attempts failed")
    return result


def remove_port_mapping(external_port: int) -> bool:
    """
    포트 매핑을 삭제한다 (best-effort).
    앱 종료 시 호출. 실패해도 무시 — TTL (30분) 후 공유기가 자동 expire.

    v4.11.3 (2026-04-23): SSDP discovery 제거.
      기존엔 종료할 때마다 _ssdp_discover() 를 새로 호출해 3 attempts × 2 STs × 4s =
      최대 24초 소비. 시작 시 try_map_port 가 캐시한 control_url 을 재사용해 즉시 SOAP 호출.
      캐시 없으면 (UPnP 매핑 적 없던 세션) 조용히 실패 반환.
    """
    try:
        if not _cached_control_url or not _cached_service_type:
            logger.debug("[upnp] remove_port_mapping: no cached IGD, skip discovery")
            return False
        ok = _delete_port_mapping(_cached_control_url, _cached_service_type, external_port)
        if ok:
            logger.info(f"[upnp] Port mapping removed (cached): {external_port}")
        else:
            logger.debug(f"[upnp] Port mapping removal failed or already gone: {external_port}")
        return ok
    except Exception as e:
        logger.debug(f"[upnp] remove_port_mapping failed: {e}")
        return False
