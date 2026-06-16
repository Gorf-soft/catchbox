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


def run_thumb_prewarm(hub_index, data_dir, *, stop_check=None, arrival_check=None,
                      idle_check=None) -> int:
    """그리드 썸네일/영상 포스터를 added 내림차순으로 1패스 사전 생성. 반환 = 새로 만든 수.
    🔴 idle_check(): False(사용자 활동 중)면 양보·대기 → 스크롤 on-demand 와 디스크 경합 회피 (P0-3)."""
    if not _THUMB_PREWARM_LOCK.acquire(blocking=False):
        logger.debug("[thumb] prewarm already running — skip duplicate")
        return 0
    try:
        return _run_thumb_prewarm_inner(hub_index, data_dir, stop_check, arrival_check, idle_check)
    except Exception:
        logger.debug("[thumb] prewarm error", exc_info=True)
        return 0
    finally:
        try:
            from backend import bg_progress
            bg_progress.clear("thumb")    # 모든 종료 경로에서 진행률 정리
        except Exception:
            pass
        _THUMB_PREWARM_LOCK.release()


def _worker_count() -> int:
    """idle 굽기 병렬 워커 수 — 코어-2, 2~4 사이. (HDD 동시읽기 thrash 방지 위해 4 상한)"""
    try:
        import os as _os
        return max(2, min((_os.cpu_count() or 4) - 2, 4))
    except Exception:
        return 2


def _run_thumb_prewarm_inner(hub_index, data_dir, stop_check, arrival_check, idle_check=None) -> int:
    cache_dir = Path(data_dir) / "hub_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    from backend.api_share import _generate_thumb_and_preview, _thumb_webp_path

    try:
        # 🔴 최근(added desc) 우선 = 가장 많이 쓰는 메뉴의 첫 화면부터 캐시.
        #   같은 캐시 파일이라 사진/영상 메뉴도 자동 커버. 경량 컬럼만 필요하나 query_items 재사용.
        rows = hub_index.query_items(types=["photo", "video"], order="added",
                                     limit=1_000_000, offset=0)
    except Exception:
        logger.debug("[thumb] prewarm query failed", exc_info=True)
        return 0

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

    # 🔴 작업 순서: 외장하드(비시스템 드라이브) 먼저 → C: 나중 (외장은 빠질 수 있으니 우선 처리).
    #   안정정렬이라 각 드라이브 내 added-desc 순서 보존. [[project_catchbox_drive_unit_model]]
    try:
        import os as _os2
        _sys = (_os2.environ.get("SystemDrive") or "C:").upper().rstrip("\\")[:1]
        def _ext_first(r):
            p = (r.get("path") or "")
            dk = p[0].upper() if (len(p) >= 2 and p[1] == ":" and p[0].isalpha()) else ""
            return (dk == _sys, dk)   # 시스템 드라이브=True(나중), 외장=False(먼저)
        rows.sort(key=_ext_first)
    except Exception:
        logger.debug("[thumb] prewarm order skip", exc_info=True)

    from backend import bg_progress
    import concurrent.futures as _cf
    _total = len(rows)
    bg_progress.update("thumb", 0, _total)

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
        """(thumb_path, preview_path|None) — 사진=둘, 영상=poster만(preview None)."""
        iid = it["id"]
        if it.get("type") == "video":
            return (cache_dir / f"{iid}.poster.webp", None)
        ext = (it.get("ext") or Path(it["path"]).suffix or "").lower().lstrip(".")
        ll = ".ll" if ext == "png" else ""
        tp = _thumb_webp_path(cache_dir / f"{iid}.jpg")
        if ext == "png":
            tp = tp.with_name(tp.stem + ".ll" + tp.suffix)
        return (tp, cache_dir / f"{iid}.pv2048{ll}.avif")

    def _cached(p):
        return bool(p) and p.is_file() and p.stat().st_size > 0

    def _needs(it):
        """메인스레드 빠른 캐시히트 판정 — 굽기 필요하면 True (워커에 안 던지고 스킵 결정)."""
        try:
            tp, pp = _paths(it)
            if it.get("type") == "video":
                return not _cached(tp)
            return not (_cached(tp) and _cached(pp))
        except Exception:
            return False

    def _gen(it):
        """워커 스레드 — 한 항목 굽기. 반환 1=생성, 0=스킵/실패, -1=원본 도달불가(총량서 제외).
        (PIL/ffmpeg 가 GIL 풀어 멀티코어 효과)"""
        try:
            abs_path = Path(it["path"])
            if not abs_path.is_file():
                return -1   # 🔴 원본 없음(외장하드 중간 분리/이동) → 허수 제거: 총량서 뺀다
            tp, pp = _paths(it)
            if it.get("type") == "video":
                if _cached(tp):
                    return 0
                ff = _ffmpeg()
                if not ff:
                    return 0
                from backend.api_share_video import _build_sprite
                return 1 if _build_sprite(ff, abs_path, tp, 1.0) else 0
            # 사진: 원본 1번 디코드 → 400+2048 동시
            lossless = (Path(it["path"]).suffix.lower() == ".png")
            mt, mp = _generate_thumb_and_preview(abs_path, tp, pp, lossless)
            return 1 if (mt or mp) else 0
        except Exception:
            logger.debug("[thumb] gen skip", exc_info=True)
            return 0

    N = _worker_count()
    made = 0
    checked = 0
    pool = _cf.ThreadPoolExecutor(max_workers=N)
    inflight = set()

    def _reap(fs):
        nonlocal made, checked, _total
        for f in fs:
            try:
                r = f.result()
            except Exception:
                r = 0
            if r < 0:
                _total = max(0, _total - 1)   # 🔴 도달불가 = 허수 → 총량 축소 (검 / 총 비율 정직)
                bg_progress.update("thumb", checked, _total)
            else:
                made += r
                checked += 1
                if checked % 25 == 0:
                    bg_progress.update("thumb", checked, _total)

    try:
        for it in rows:
            if stop_check and stop_check():
                break
            # 전송 중이면 대기 (디스크 경합 회피)
            while arrival_check and arrival_check():
                if stop_check and stop_check():
                    break
                time.sleep(1.0)
            # 🔴 사용자 활동 중이면 _제출 중단_ → idle 될 때까지 대기. (in-flight ≤N 만 마저 끝남)
            while idle_check and not idle_check():
                if stop_check and stop_check():
                    break
                time.sleep(0.5)
            if stop_check and stop_check():
                break
            # 캐시 히트는 메인스레드서 즉시 스킵 (워커 오버헤드 0)
            if not _needs(it):
                checked += 1
                if checked % 25 == 0:
                    bg_progress.update("thumb", checked, _total)
                continue
            # 백프레셔: in-flight ≤ N 유지
            while len(inflight) >= N:
                done, inflight = _cf.wait(inflight, return_when=_cf.FIRST_COMPLETED)
                inflight = set(inflight)
                _reap(done)
            inflight.add(pool.submit(_gen, it))
        # 남은 작업 마무리
        _reap(list(inflight))
        inflight.clear()
    finally:
        try:
            pool.shutdown(wait=True, cancel_futures=True)
        except TypeError:
            pool.shutdown(wait=True)   # py<3.9 폴백
        bg_progress.clear("thumb")
    if made:
        logger.info("[thumb] prewarm done: %d generated / %d items (workers=%d)", made, checked, N)
    return made
