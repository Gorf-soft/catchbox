"""thumb_prewarm.py — 그리드 썸네일 _경량_ 사전 캐싱 (로컬 중심 속도 고도화, 2026-06-08).

배경(사용자 결정):
- 옛 prewarm(폐기) = 공유 게스트용 _eager 전체 처리_ + 영상 25프레임 hover 스프라이트 +
  풀스크린 원본 캐싱 + _상시 감시_ → PC 버벅임·전송속도 절감. 공유 중심일 때 폐기.
- 지금은 _로컬 중심_(로컬 80% / 공유 20%). 최근/사진/영상 메뉴가 매번 느리면 갤러리로서 실격.
- 그래서 _그리드 썸네일만_ (작은 webp 1장/항목, 영상=포스터 1장) _1회_ 미리 만든다.

설계(옛 실패 모드 회피):
- 🔴 그리드 캐시 파일명 = `{id}.webp`(사진)/`{id}.poster.webp`(영상) = _메뉴·정렬 무관 동일_.
  → added 순으로 _한 번만_ 돌면 사진·최근·영상 _전부_ 커버 (메뉴별 중복 0).
- 단일 실행 락(중복 호출 즉시 skip), 이미 있으면 skip(빠른 stat), _생성했을 때만_ 디스크 양보,
  전송 중이면 대기, 종료(stop_check) 시 즉시 중단. 1회 끝나면 멈춤(상시 감시 아님).
"""
from __future__ import annotations

import logging
import threading
import time
from pathlib import Path

logger = logging.getLogger("catchbox.thumb")

# 단일 실행 — 부팅/rescan/도착 후 여러 번 호출돼도 _하나만_ 돌게.
_THUMB_PREWARM_LOCK = threading.Lock()

# 🔴 2026-06-20 작은 썸네일 _최우선_: which="thumb" 패스가 도는 동안엔 프리뷰 eager 굽기(_kick_preview_bake)
#   를 보류 → 작은 썸이 _전부_ 깔린 뒤 프리뷰가 따라옴. 외장하드 분리해도 작은 썸은 빠짐없이 있어 누락0.
#   (사용자: "작은 썸 미완인데 프리뷰만 늘면 외장하드 뽑을 때 누락 사진 생긴다 → 작은 썸 최우선")
_SMALL_THUMB_PASS_ACTIVE = 0   # which='thumb' 패스 진행 중 (작은썸 최우선 — 프리뷰 eager 게이트)
_IMAGE_PASS_ACTIVE = 0         # which in ('thumb','preview') 진행 중 (영상 클립 ffmpeg 게이트)
_SMALL_THUMB_FLAG_LOCK = threading.Lock()


def small_thumb_pass_active() -> bool:
    """which='thumb'(작은 썸네일 전체) 패스가 현재 돌고 있는가. _kick_preview_bake 게이트용."""
    return _SMALL_THUMB_PASS_ACTIVE > 0


def image_pass_active() -> bool:
    """사진 굽기(작은썸 또는 2048 프리뷰) 패스가 도는 중인가 — 🔴 영상 클립(ffmpeg) 게이트용.
    True면 클립 pregen 보류 → 클립 인코딩이 프리뷰 굽기와 _병렬로 안 돌아_ 영상 재생 끊김 방지(사용자)."""
    return _IMAGE_PASS_ACTIVE > 0
# 🔴 2026-06-18 영상 포스터 ffmpeg 동시성 캡(=1) — 워커 여러 개여도 영상 ffmpeg 은 _딱 1개_.
#   2개는 느린 노트북에서 PC 가 불남(사용자 실측). 각 ffmpeg 은 짧은 subprocess 라 끝나면 메모리 즉시 반환.
#   이미지 PIL 썸네일은 풀워커 유지(빠름). 클립 인코딩도 run_preview_pregen 에서 별도 직렬(=1).
_VIDEO_FFMPEG_SEM = threading.Semaphore(1)

# 🔴 2026-06-18 굽기 워커 스레드를 _BELOW_NORMAL_ 로 (1회/스레드) — PIL 디코드/인코딩이 UI·FastAPI
#   서버 스레드(NORMAL)에 CPU 를 양보 → 굽는 중에도 앱·PC 가 안 버벅임. (Windows SetThreadPriority)
import ctypes as _ctypes
import threading as _threading_tls
_tls = _threading_tls.local()
def _lower_this_thread():
    if getattr(_tls, "lowered", False):
        return
    _tls.lowered = True
    try:
        k = _ctypes.windll.kernel32
        k.SetThreadPriority(k.GetCurrentThread(), -1)   # THREAD_PRIORITY_BELOW_NORMAL = -1
    except Exception:
        pass


def _connected_drive_roots(hub_index) -> set:
    """현재 _연결된_ 소스 드라이브 루트 집합(대문자, 예 {'C:\\','D:\\'}). 새 외장하드 감지용."""
    import os as _os
    roots = set()
    try:
        for s in hub_index.get_sources():
            drv = _os.path.splitdrive(s.get("path") or "")[0]
            if drv:
                root = drv + _os.sep
                if _os.path.isdir(root):
                    roots.add(root.upper())
    except Exception:
        pass
    return roots


def run_thumb_prewarm(hub_index, data_dir, *, stop_check=None, arrival_check=None,
                      idle_check=None, which="thumb") -> int:
    """그리드 썸네일/영상 포스터를 _외장하드 우선 → added 내림차순_ 으로 사전 생성. 반환 = 새로 만든 수.
    🔴 which="thumb": 작은 400 썸네일(+영상 포스터)만 — 격자가 빨리 채워지게 _전체부터_. (draft 고속)
       which="preview": 2048 프리뷰만 — 풀스크린용, 가장 비싸 _뒤로_. (영상은 프리뷰 없음→스킵)
    🔴 idle_check(): False(사용자 활동 중)면 양보·대기 → 스크롤 on-demand 와 디스크 경합 회피 (P0-3).
    🔴 2026-06-17: 굽는 _도중_ 새 외장하드가 연결되면 그 패스를 끊고 재시작 → 외장하드부터 다시 우선.
       (사용자: "C: 굽다가 외장하드 인식되면 멈추고 외장하드부터")."""
    if not _THUMB_PREWARM_LOCK.acquire(blocking=False):
        logger.debug("[thumb] prewarm already running — skip duplicate")
        return 0
    # 🔴 패스 진행 표시: 작은썸=프리뷰 eager 게이트 / 이미지(썸+프리뷰)=영상 클립 ffmpeg 게이트.
    global _SMALL_THUMB_PASS_ACTIVE, _IMAGE_PASS_ACTIVE
    with _SMALL_THUMB_FLAG_LOCK:
        if which == "thumb":
            _SMALL_THUMB_PASS_ACTIVE += 1
        if which in ("thumb", "preview"):
            _IMAGE_PASS_ACTIVE += 1
    try:
        total = 0
        for _ in range(64):   # 무한루프 안전망(드라이브를 64번 갈아끼울 일은 없음)
            baseline = _connected_drive_roots(hub_index)
            def _new_drive(_b=baseline):
                return bool(_connected_drive_roots(hub_index) - _b)
            made = _run_thumb_prewarm_inner(hub_index, data_dir, stop_check,
                                            arrival_check, idle_check,
                                            restart_check=_new_drive, which=which)
            total += (made or 0)
            if (stop_check and stop_check()) or not _new_drive():
                break
            logger.info("[thumb] 굽는 도중 새 외장하드 연결 감지 → 외장하드 우선 재정렬·이어서 재시작")
        return total
    except Exception:
        logger.debug("[thumb] prewarm error", exc_info=True)
        return 0
    finally:
        try:
            from backend import bg_progress
            _pk = {"preview": "preview", "vthumb": "vthumb"}.get(which, "thumb")
            bg_progress.clear(_pk)    # 모든 종료 경로에서 진행률 정리(패스별 키)
        except Exception:
            pass
        with _SMALL_THUMB_FLAG_LOCK:
            if which == "thumb":
                _SMALL_THUMB_PASS_ACTIVE = max(0, _SMALL_THUMB_PASS_ACTIVE - 1)
            if which in ("thumb", "preview"):
                _IMAGE_PASS_ACTIVE = max(0, _IMAGE_PASS_ACTIVE - 1)
        _THUMB_PREWARM_LOCK.release()


# 드라이브 SSD 판별 캐시 (drive_letter 'D' -> True=스피닝/False=SSD/None=불명)
_SEEK_CACHE: dict = {}


def _drive_has_seek_penalty(drive_letter: str):
    """True=스피닝 HDD, False=SSD/플래시, None=불명. Windows IOCTL_STORAGE_QUERY_PROPERTY
    (서브프로세스 없이 ctypes). 결과 캐시. 실패=None → 호출자가 보수적으로 처리."""
    dl = (drive_letter or "").rstrip(":").upper()
    if not dl:
        return None
    if dl in _SEEK_CACHE:
        return _SEEK_CACHE[dl]
    res = None
    try:
        import ctypes
        from ctypes import wintypes, Structure, c_ulong, c_byte, sizeof, byref
        k = ctypes.windll.kernel32
        k.CreateFileW.restype = wintypes.HANDLE
        k.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD,
                                  wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
        INVALID = wintypes.HANDLE(-1).value
        IOCTL = 0x002D1400   # IOCTL_STORAGE_QUERY_PROPERTY

        class _SPQ(Structure):
            _fields_ = [("PropertyId", c_ulong), ("QueryType", c_ulong), ("Extra", c_byte * 1)]

        class _SEEK(Structure):
            _fields_ = [("Version", c_ulong), ("Size", c_ulong), ("IncursSeekPenalty", wintypes.BOOLEAN)]

        h = k.CreateFileW("\\\\.\\%s:" % dl, 0, 3, None, 3, 0, None)   # 0 access=쿼리전용
        if h and h != INVALID:
            try:
                q = _SPQ(7, 0, (c_byte * 1)())   # StorageDeviceSeekPenaltyProperty=7, StandardQuery=0
                d = _SEEK()
                ret = c_ulong()
                if k.DeviceIoControl(h, IOCTL, byref(q), sizeof(q), byref(d), sizeof(d), byref(ret), None):
                    res = bool(d.IncursSeekPenalty)
            finally:
                k.CloseHandle(h)
    except Exception:
        res = None
    _SEEK_CACHE[dl] = res
    return res


def _worker_count(hub_index=None) -> int:
    """idle 굽기 병렬 워커 수.
    🔴 2026-06-17: 소스 드라이브가 _전부 SSD_(seek penalty 없음)면 CPU 코어를 적극 활용(min 코어-2, 12).
       옛 4-상한은 _스피닝 HDD 동시읽기 thrash_ 방지였는데 SSD엔 해당 없음 → CPU만 병목 → 워커↑=속도↑.
       (외장하드도 USB-NVMe SSD 확인. 16코어인데 4개만 굴려 ~3배 손해였음.) 스피닝 HDD 하나라도/불명=보수적 4."""
    try:
        import os as _os
        cpu = _os.cpu_count() or 4
        spinning = known_ssd = False
        if hub_index is not None:
            seen = set()
            try:
                for s in hub_index.get_sources():
                    drv = _os.path.splitdrive(s.get("path") or "")[0]
                    if not drv or drv in seen or not _os.path.isdir(drv + _os.sep):
                        continue   # 빈/중복/분리된 드라이브는 무시
                    seen.add(drv)
                    sp = _drive_has_seek_penalty(drv)
                    if sp is True:
                        spinning = True
                    elif sp is False:
                        known_ssd = True
            except Exception:
                pass
        # 🔴 2026-06-18 "젠틀한 상시 백그라운드" — 워커 _적게_ 유지(12→4). 12워커는 below-normal 이어도
        #   동시 JPEG 디코드의 _메모리 대역폭 thrash_ 로 UI(WebView2/FastAPI)가 끊김(실측). CPU/대역폭에
        #   여유를 남겨 _늘 매끄럽게_ + idle-gate 없이 _쭉 완주_. 체감 속도는 on-demand(보는 것)가 좌우하지
        #   백그라운드 총시간이 아님. cpu//4 라 저사양도 자동 축소(8코어=2, 4코어=1).
        # 🔵 2026-06-20: 이건 _풀 천장_(full)만 반환 — 실제 in-flight 상한은 루프가 baking_power.scale_workers
        #   로 매 항목 재평가(사용 중=2 / idle·standby=full). 풀은 천장으로 만들고 동적으로 2↔full 램프.
        if spinning:
            return 2                        # 스피닝 HDD = 동시읽기 thrash 방지(천장도 2)
        if known_ssd:
            return max(2, min(cpu // 4, 4))  # SSD: 16코어=4
        return max(2, min(cpu // 4, 3))      # 불명 = 더 보수적
    except Exception:
        return 4


def _run_thumb_prewarm_inner(hub_index, data_dir, stop_check, arrival_check, idle_check=None,
                             restart_check=None, which="thumb") -> int:
    cache_dir = Path(data_dir) / "hub_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    for _sub in ("thumb", "preview", "video"):   # 레이아웃 v2 서브폴더(개수=내 사진 검증)
        (cache_dir / _sub).mkdir(exist_ok=True)
    from backend.api_share import _generate_thumb_and_preview
    # 진행률 키(패스별 분리) — thumb=사진 작은썸 / preview=사진 2048 / vthumb=영상 포스터(ffmpeg)
    pkey = {"preview": "preview", "vthumb": "vthumb"}.get(which, "thumb")

    try:
        # 🔴 최근(added desc) 우선 = 가장 많이 쓰는 메뉴의 첫 화면부터 캐시.
        #   같은 캐시 파일이라 사진/영상 메뉴도 자동 커버. 경량 컬럼만 필요하나 query_items 재사용.
        rows = hub_index.query_items(types=["photo", "video"], order="added",
                                     limit=1_000_000, offset=0)
    except Exception:
        logger.debug("[thumb] prewarm query failed", exc_info=True)
        return 0

    # 🔴 2026-06-18 이미지 작업과 영상 ffmpeg _완전 분리_ (사용자: "ffmpeg 가 이미지 굽기 중간에
    #   끼어들어 버벅임. 영상 클립/포스터는 이미지 다 만든 _뒤_ 에 해라.").
    #   which=vthumb → 영상만(포스터, ffmpeg). which=thumb/preview → 사진만(PIL, 12워커 쾌적).
    if which == "vthumb":
        rows = [it for it in rows if it.get("type") == "video"]
    else:
        rows = [it for it in rows if it.get("type") != "video"]

    # 🔴 2026-06-16: 외장하드 _분리_ 된 드라이브 항목은 원본을 못 읽어 어차피 못 구움 →
    #   작업목록·총량에서 제외(진행 위젯 "0/9636 stuck" 방지). 재연결 시 다시 포함돼 굽는다.
    try:
        import os as _os
        disc_roots = []
        for s in hub_index.get_sources():
            p = s.get("path") or ""
            if p and not Path(p).is_dir():
                disc_roots.append(_os.path.normcase(_os.path.normpath(p)))
        if disc_roots:
            def _on_disc(pth):
                pn = _os.path.normcase(_os.path.normpath(pth or ""))
                return any(pn == r or pn.startswith(r + _os.sep) for r in disc_roots)
            rows = [r for r in rows if not _on_disc(r.get("path"))]
    except Exception:
        logger.debug("[thumb] prewarm disc-filter skip", exc_info=True)

    # 🆕 2026-06-22 로컬(C: 내부 드라이브) 사진은 2048 프리뷰를 _안 굽는다_ — 원본이 항상 있어
    #   풀스크린은 원본/on-demand 로 충분(캐치박스 정체성: 원본 보유 로컬 클라우드). 외장(비-C:)만
    #   프리뷰 굽기(분리 대비). 작은썸·영상포스터는 C:도 유지(격자). 외장 없는 사용자 = 프리뷰 굽기 0
    #   → 10분 CPU 점유·GB 캐시 폭증 제거. (which=preview 패스에만 적용)
    if which == "preview":
        try:
            import os as _osc
            _sd = (_osc.environ.get("SystemDrive", "C:") or "C:").upper()
            before = len(rows)
            rows = [r for r in rows if _osc.path.splitdrive(r.get("path") or "")[0].upper() != _sd]
            if before != len(rows):
                logger.info("[thumb] preview: C: %d개 스킵(원본 보유) → 외장 %d개만 굽기", before - len(rows), len(rows))
        except Exception:
            logger.debug("[thumb] C: preview-skip filter skip", exc_info=True)

    # 🔴 2026-06-17 외장하드 우선: 시스템드라이브(C:)가 _아닌_ 드라이브 항목을 먼저 굽는다.
    #   외장하드는 빼는 물건 → 먼저 캐시해야 분리해도 감상 가능. C:는 항상 붙어 있으니 후순위.
    #   안정정렬이라 그룹 내부의 added desc 순서는 그대로 보존(외장하드 블록 → C: 블록).
    #   (사용자: "외장하드 최우선 → 그다음 C: 한 타임 따로 돌리면 꼬임 없이 잘됨")
    try:
        import os as _os2
        _sysdrv = (_os2.environ.get("SystemDrive", "C:") or "C:").upper()
        rows.sort(key=lambda it: 1 if (_os2.path.splitdrive(it.get("path") or "")[0].upper()
                                       in ("", _sysdrv)) else 0)
    except Exception:
        logger.debug("[thumb] external-first sort skip", exc_info=True)

    from backend import bg_progress
    import concurrent.futures as _cf

    # 영상 포스터용 ffmpeg 경로 (lazy, 워커 공용)
    _ff = {"path": None}
    def _ffmpeg():
        if _ff["path"] is None:
            try:
                from backend.api_share_video import _ffmpeg_paths
                _ff["path"] = _ffmpeg_paths()[0] or ""
            except Exception:
                _ff["path"] = ""
        return _ff["path"]

    def _paths(it):
        """(thumb_path, preview_path|None) — 사진=둘, 영상=poster만(preview None). 레이아웃 v2 서브폴더."""
        iid = it["id"]
        if it.get("type") == "video":
            return (cache_dir / "video" / f"{iid}.poster.jpg", None)   # 영상 포스터 JPG
        ext = (it.get("ext") or Path(it["path"]).suffix or "").lower().lstrip(".")
        png = (ext == "png")
        tp = cache_dir / "thumb" / f"{iid}{'.ll' if png else ''}.jpg"        # 작은 썸은 PNG도 JPEG(.ll)
        pp = cache_dir / "preview" / (f"{iid}.pv2048.ll.webp" if png else f"{iid}.pv2048.jpg")  # 🆕 PNG 프리뷰=WebP 무손실
        return (tp, pp)

    def _cached(p):
        return bool(p) and p.is_file() and p.stat().st_size > 0

    def _needs(it):
        """캐시히트 판정 — 굽기 필요하면 True. (캐시는 로컬 data/hub_cache=빠른 stat)
        🔴 which="thumb": 작은 썸/포스터만 본다. which="preview": 2048 프리뷰만(영상은 프리뷰 없음→불필요)."""
        try:
            tp, pp = _paths(it)
            if it.get("type") == "video":
                return False if which == "preview" else (not _cached(tp))   # 영상=포스터(썸 패스)만
            if which == "thumb":
                return not _cached(tp)
            if which == "preview":
                return not _cached(pp)
            return not (_cached(tp) and _cached(pp))   # both
        except Exception:
            return False

    # 🔴 2026-06-17 _수렴 진행률_: 위젯 총량 = _연결된 사진+영상 전체_(=최종 목표),
    #   현재 = _이미 구운 것 + 이번에 구운 것_. → 재시작해도 1,249/7,187 → 1,400/7,187 …
    #   처럼 _끝을 향해 줄지 않고 차오름_ ("매번 6,065 처음부터" 오인 해소). 한 번만 다 구우면
    #   need=0 → current>=total → 위젯 자동 소멸. (rows 는 위에서 분리드라이브 제외된 '연결된 것'만.)
    _universe = len(rows)                        # 굽기 목표(연결된 사진+영상 전체)
    rows = [it for it in rows if _needs(it)]      # 이번에 _실제로 구울 것_만
    _already = max(0, _universe - len(rows))      # 지난 세션까지 이미 구워둔 수
    bg_progress.update(pkey, _already, _universe)
    if not rows:
        bg_progress.clear(pkey)               # 다 구워짐 → 위젯 안 뜸
        return 0

    def _gen(it):
        """워커 스레드 — 한 항목 굽기. 반환 1=생성, 0=스킵/실패, -1=원본 도달불가(총량서 제외).
        (PIL/ffmpeg 가 GIL 풀어 멀티코어 효과)"""
        _lower_this_thread()   # 🔴 이 워커 스레드 = BELOW_NORMAL (UI/서버 양보)
        try:
            abs_path = Path(it["path"])
            if not abs_path.is_file():
                return -1   # 🔴 원본 없음(외장하드 중간 분리/이동) → 허수 제거: 총량서 뺀다
            tp, pp = _paths(it)
            if it.get("type") == "video":
                if which == "preview":
                    return 0   # 영상=2048 프리뷰 없음 → 프리뷰 패스에선 스킵
                if _cached(tp):
                    return 0
                ff = _ffmpeg()
                if not ff:
                    return 0
                from backend.api_share_video import _build_sprite
                # 🔴 2026-06-18 (사용자: PC 먹통): 영상 포스터 ffmpeg 동시성 _캡_(세마포어). 12 워커가
                #   12 ffmpeg 를 동시에 띄워 PC 프리즈했음 → 영상만 ≤2 동시(이미지 PIL 은 풀워커 유지).
                #   + 포스터 ffmpeg 자체가 저우선순위·2스레드라 2개여도 전경 양보. 클립은 별도 직렬(=1).
                with _VIDEO_FFMPEG_SEM:
                    return 1 if _build_sprite(ff, abs_path, tp, 1.0) else 0
            # 사진: which 에 따라 작은 썸(draft 고속) 또는 2048 프리뷰만 생성
            lossless = (Path(it["path"]).suffix.lower() == ".png")
            mt, mp = _generate_thumb_and_preview(abs_path, tp, pp, lossless, which=which)
            return 1 if (mt or mp) else 0
        except Exception:
            logger.debug("[thumb] gen skip", exc_info=True)
            return 0

    from backend import baking_power
    N = _worker_count(hub_index)   # 풀 천장(full). 실제 in-flight 상한은 매 항목 동적(사용중=2/idle=full).
    made = 0
    checked = 0
    # 🔴 2026-06-18 가시성: 시작/진행/완료 로그 (EXIF 처럼) — 콘솔에서 진척·완료 확인 가능.
    logger.info("[thumb] %s prewarm start: %d to make / %d total (pool_max=%d)", which, len(rows), _universe, N)
    pool = _cf.ThreadPoolExecutor(max_workers=N)
    inflight = set()

    def _reap(fs):
        nonlocal made, checked, _universe
        for f in fs:
            try:
                r = f.result()
            except Exception:
                r = 0
            if r < 0:
                # 🔴 도달불가 원본(외장하드 중간 분리/이동) = 못 구움 → 목표(universe)서 제외(정직).
                _universe = max(_already, _universe - 1)
                bg_progress.update(pkey, _already + checked, _universe)
            else:
                made += r
                checked += 1
                if checked % 25 == 0:
                    bg_progress.update(pkey, _already + checked, _universe)   # 수렴: 이미+이번
                if checked % 200 == 0:
                    logger.info("[thumb] %s progress: %d/%d (made=%d, workers=%d)",
                                which, _already + checked, _universe, made, N)

    try:
        for it in rows:
            if stop_check and stop_check():
                break
            # 🔴 굽는 도중 새 외장하드 연결 → 현재 패스 중단(래퍼가 외장하드 우선 재정렬·재시작).
            if restart_check and restart_check():
                break
            # 전송 중이면 대기 (디스크 경합 회피)
            while arrival_check and arrival_check():
                if stop_check and stop_check():
                    break
                time.sleep(1.0)
            if stop_check and stop_check():
                break
            # 🔵 2026-06-20 동적 in-flight 상한: 사용 중(창+최근활동)=2 / idle·standby=full(4).
            #   멈추지 않고 _동시성만_ 2↔4 램프 → 사용 재개하면 즉시 2로 양보, 자리 비우면 4로 빨라짐.
            #   (옛 idle-gate=완전 멈춤은 "안 끝남"으로 폐기했었음. 이건 멈춤 0, 동시성만 조절.)
            if (stop_check and stop_check()) or (restart_check and restart_check()):
                break
            cap = baking_power.scale_workers(N)   # 매 항목 재평가
            while len(inflight) >= cap:
                done, inflight = _cf.wait(inflight, return_when=_cf.FIRST_COMPLETED)
                inflight = set(inflight)
                _reap(done)
                cap = baking_power.scale_workers(N)   # 대기 중에도 재평가(사용 시작하면 즉시 좁힘)
            inflight.add(pool.submit(_gen, it))
        # 남은 작업 마무리
        _reap(list(inflight))
        inflight.clear()
    finally:
        try:
            pool.shutdown(wait=True, cancel_futures=True)
        except TypeError:
            pool.shutdown(wait=True)   # py<3.9 폴백
        bg_progress.clear(pkey)
    if made:
        logger.info("[thumb] prewarm done: %d generated / %d items (workers=%d)", made, checked, N)
    return made
