"""backend/tracking.py — 광고 효율 측정용 설치/실행 생애주기 추적 (CatchBox V1).

목적: "광고로 설치된 PC가 실제 라이브(시작 시 상주 실행)되어 광고수익을 내는지"를
per-install 로 추적. 친구 fastping 집계 카운터(총 숫자만)를 자체 측정서버로 대체.

설계 (스펙: docs/CatchBox_측정연동_스펙.md 1~3번):
  · install_id  = 최초 실행 시 UUID 생성 → 레지스트리(HKCU\\Software\\CatchBox) + AppData 영속.
                  재설치(언인스톨 안 한 덮어쓰기)는 기존 값 유지. (uuid 생성은 신뢰성 위해 앱이 담당)
  · machine_hash = 기기정보(MachineGuid) salted SHA256 — 🔴 비가역, 원문 저장 금지(PIPA 대비).
  · 생애주기 핑(HTTPS POST, base URL = config 'tracking_base_url'):
        install     {install_id, machine_hash, version, os, ts, click_token?}
        first_run   {install_id, ts, click_token?}
        live        {install_id, ts}                 (매일 첫 실행 1회)
        revenue     {install_id, amount, impressions, ts}   (광고모듈)
        uninstall   {install_id, ts}                 (인스톨러가 전송 — registry 값 사용)
  · 🔴 비차단: 모든 핑은 백그라운드 워커 스레드 + 영속 재시도 큐. 실패해도 앱 동작 0 영향.
  · 🔴 base URL 미설정(빈값)이면 전부 no-op(서버 미구축 단계 안전). install_id 생성·미러는 진행.
  · click_token(채널/키워드 귀속, 스펙 4번)은 _자리만_ — registry 'ClickToken' 있으면 실어보냄(없으면 생략).

레지스트리 HKCU\\Software\\CatchBox 미러 값(인스톨러 언인스톨 핑 + 광고모듈 revenue 핑이 읽음):
  InstallId, TrackBase   (+ 인스톨러가 기존에 쓰는 Installed 마커와 공존)
"""

import json
import logging
import platform
import threading
import time
import urllib.request
import uuid
from pathlib import Path

logger = logging.getLogger(__name__)

# 🔴 측정서버 base URL — 광고엔진 쪽에서 URL 전달되면 여기에 박으면 신규 설치 전체에 적용(재빌드 1회).
#   config 'tracking_base_url' 가 있으면 그게 우선(런타임 오버라이드). 둘 다 비면 전부 no-op(안전).
DEFAULT_BASE_URL = "https://police.synology.me:8443"

# machine_hash salt — 비밀이 아니라 비가역성/도메인분리용 고정 문자열(서버와 무관, 클라 단독 해시).
_SALT = "catchbox.measure.v1::mh"
_REG_SUBKEY = r"Software\CatchBox"          # HKCU
_CONFIG_BASE_KEY = "tracking_base_url"
_CONFIG_FIRST_RUN = "tracking_first_run_done"
_CONFIG_LAST_LIVE = "tracking_last_live_date"
_MAX_QUEUE = 500                            # 재시도 큐 상한(초과 시 오래된 것부터 버림)

_state = {
    "base_url": "",
    "install_id": "",
    "version": "1.0.0",
    "data_dir": None,    # Path
    "config": None,      # ConfigManager
    "started": False,
}
_lock = threading.Lock()
_pending = []            # [{"endpoint","payload","attempts"}]
_wake = threading.Event()
_worker = None


# ───────────────────────── 레지스트리 (Windows) ─────────────────────────
def _reg_write(name: str, value: str) -> None:
    try:
        import winreg
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, _REG_SUBKEY) as k:
            winreg.SetValueEx(k, name, 0, winreg.REG_SZ, str(value))
    except Exception:
        logger.debug("[tracking] reg write %s 실패", name, exc_info=True)


def _reg_read(name: str) -> str:
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _REG_SUBKEY) as k:
            val, _ = winreg.QueryValueEx(k, name)
            return str(val or "")
    except FileNotFoundError:
        return ""
    except Exception:
        return ""


def _machine_guid() -> str:
    """안정적 기기 식별자 — HKLM\\...\\Cryptography\\MachineGuid (재설치/재부팅에도 불변)."""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE,
                            r"SOFTWARE\Microsoft\Cryptography", 0,
                            winreg.KEY_READ | winreg.KEY_WOW64_64KEY) as k:
            val, _ = winreg.QueryValueEx(k, "MachineGuid")
            return str(val or "")
    except Exception:
        return ""


# ───────────────────────── install_id / machine_hash ─────────────────────────
def _get_or_create_install_id(data_dir: Path) -> str:
    """레지스트리 → AppData 파일 순으로 읽고, 없으면 UUID 생성 후 둘 다에 영속.
    (재설치=기존 값 유지. 언인스톨은 인스톨러가 registry 키를 지움 → 다음 설치 = 새 id.)"""
    iid = _reg_read("InstallId").strip()
    fpath = data_dir / "install_id"
    if not iid and fpath.is_file():
        try:
            iid = fpath.read_text(encoding="utf-8").strip()
        except Exception:
            iid = ""
    if not iid:
        iid = uuid.uuid4().hex
    # 항상 두 저장소 동기화(어느 한쪽만 있던 경우 보강)
    _reg_write("InstallId", iid)
    try:
        fpath.write_text(iid, encoding="utf-8")
    except Exception:
        logger.debug("[tracking] install_id 파일 저장 실패", exc_info=True)
    return iid


def machine_hash() -> str:
    """기기정보 salted 비가역 해시(SHA256 hex). 원문은 저장/전송하지 않음."""
    import hashlib
    guid = _machine_guid() or platform.node() or "unknown"
    return hashlib.sha256((_SALT + "|" + guid).encode("utf-8")).hexdigest()


def _click_token() -> str:
    """채널/키워드 귀속 토큰(스펙 4번) — 인스톨러가 registry 에 심어두면 회수(없으면 '')."""
    return _reg_read("ClickToken").strip()


# ───────────────────────── 영속 재시도 큐 ─────────────────────────
def _queue_file() -> Path:
    return Path(_state["data_dir"]) / "tracking_queue.json"


def _save_queue() -> None:
    try:
        _queue_file().write_text(json.dumps(_pending, ensure_ascii=False), encoding="utf-8")
    except Exception:
        logger.debug("[tracking] 큐 저장 실패", exc_info=True)


def _load_queue() -> None:
    try:
        f = _queue_file()
        if f.is_file():
            data = json.loads(f.read_text(encoding="utf-8"))
            if isinstance(data, list):
                _pending.extend(data)
    except Exception:
        logger.debug("[tracking] 큐 로드 실패", exc_info=True)


def _enqueue(endpoint: str, payload: dict) -> None:
    """이벤트를 비차단 전송 큐에 적재. base_url 미설정이면 무시."""
    if not _state["base_url"]:
        return
    with _lock:
        _pending.append({"endpoint": endpoint, "payload": payload, "attempts": 0})
        while len(_pending) > _MAX_QUEUE:
            _pending.pop(0)   # 오래된 것부터 폐기(무한 증가 방지)
        _save_queue()
    _wake.set()


def _post(endpoint: str, payload: dict) -> bool:
    base = (_state["base_url"] or "").rstrip("/")
    if not base:
        return False
    url = base + endpoint
    body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=body, method="POST",
                                 headers={"Content-Type": "application/json",
                                          "User-Agent": "CatchBox/" + _state["version"]})
    try:
        with urllib.request.urlopen(req, timeout=8) as resp:
            return 200 <= getattr(resp, "status", 200) < 300
    except Exception:
        return False


def _worker_loop() -> None:
    backoff = 5
    while True:
        _wake.wait(timeout=60)
        _wake.clear()
        # 처리할 항목 스냅샷(순서 보존)
        with _lock:
            items = list(_pending)
        if not items:
            backoff = 5
            continue
        failed_this_round = False
        for item in items:
            if _post(item["endpoint"], item["payload"]):
                with _lock:
                    if item in _pending:
                        _pending.remove(item)
                    _save_queue()
            else:
                with _lock:
                    item["attempts"] = item.get("attempts", 0) + 1
                    _save_queue()
                failed_this_round = True
                break   # 네트워크 불가로 보고 이번 라운드 중단 → 백오프 후 재시도
        if failed_this_round:
            time.sleep(min(backoff, 300))
            backoff = min(backoff * 2, 300)
            _wake.set()   # 남은 항목 재시도 예약
        else:
            backoff = 5


def _ensure_worker() -> None:
    global _worker
    if _worker is None or not _worker.is_alive():
        _worker = threading.Thread(target=_worker_loop, name="catchbox-tracking", daemon=True)
        _worker.start()


# ───────────────────────── 공개 API ─────────────────────────
def init(data_dir, config, version: str = "") -> None:
    """부팅 시 1회 호출(비차단). install_id 생성·영속 + registry 미러 + 생애주기 핑 적재.
    실패해도 앱 부팅에 영향 0 (전부 try 로 감쌈)."""
    try:
        _state["data_dir"] = Path(data_dir)
        _state["config"] = config
        _state["version"] = (version or "").lstrip("v") or "1.0.0"
        try:
            _state["base_url"] = (str(config.get(_CONFIG_BASE_KEY, "") or "").strip()
                                  or DEFAULT_BASE_URL.strip())
        except Exception:
            _state["base_url"] = DEFAULT_BASE_URL.strip()

        # install_id 확보 + registry 미러(언인스톨 핑·광고모듈 revenue 핑이 읽음).
        _state["install_id"] = _get_or_create_install_id(_state["data_dir"])
        _reg_write("TrackBase", _state["base_url"])

        _load_queue()
        _ensure_worker()

        if not _state["base_url"]:
            logger.info("[tracking] base URL 미설정 → 핑 보류(install_id=%s 발급·미러 완료)",
                        _state["install_id"][:8])
            return

        ts = int(time.time())
        ct = _click_token()

        # 최초 실행 1회: install + first_run
        try:
            first_done = bool(config.get(_CONFIG_FIRST_RUN, False))
        except Exception:
            first_done = False
        if not first_done:
            inst = {"install_id": _state["install_id"], "machine_hash": machine_hash(),
                    "version": _state["version"], "os": platform.platform(), "ts": ts}
            fr = {"install_id": _state["install_id"], "ts": ts}
            if ct:
                inst["click_token"] = ct
                fr["click_token"] = ct
            _enqueue("/track/install", inst)
            _enqueue("/track/first_run", fr)
            try:
                config.set(_CONFIG_FIRST_RUN, True)
            except Exception:
                pass

        # 라이브: 매일(로컬 날짜) 첫 실행 1회
        today = time.strftime("%Y-%m-%d", time.localtime(ts))
        try:
            last_live = str(config.get(_CONFIG_LAST_LIVE, "") or "")
        except Exception:
            last_live = ""
        if last_live != today:
            _enqueue("/track/live", {"install_id": _state["install_id"], "ts": ts})
            try:
                config.set(_CONFIG_LAST_LIVE, today)
            except Exception:
                pass
        _state["started"] = True
    except Exception:
        logger.warning("[tracking] init 실패(무시)", exc_info=True)


def track_revenue(amount, impressions, ts: int = 0) -> None:
    """광고수익 핑 — 광고모듈이 앱 내에서 호출할 경우용(별도 exe 면 registry InstallId/TrackBase 사용)."""
    try:
        if not _state.get("install_id"):
            return
        _enqueue("/track/revenue", {
            "install_id": _state["install_id"],
            "amount": amount, "impressions": impressions,
            "ts": int(ts or time.time()),
        })
    except Exception:
        logger.debug("[tracking] track_revenue 실패", exc_info=True)


def get_install_id() -> str:
    return _state.get("install_id", "")
