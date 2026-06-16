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


def _run_thumb_prewarm_inner(hub_index, data_dir, stop_check, arrival_check, idle_check=None) -> int:
    cache_dir = Path(data_dir) / "hub_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)
    from backend.api_share import (_generate_image_thumb, _generate_thumb_and_preview,
                                    _thumb_webp_path, _IMAGE_THUMB_MAX_W)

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

    from backend import bg_progress
    _total = len(rows)
    bg_progress.update("thumb", 0, _total)
    _ffmpeg = None
    made = 0
    checked = 0
    for it in rows:
        if stop_check and stop_check():
            break
        # 전송 중이면 디스크 경합 회피 — 끝날 때까지 대기.
        while arrival_check and arrival_check():
            if stop_check and stop_check():
                return made
            time.sleep(1.0)
        # 🔴 P0-3: 사용자 활동 중(스크롤·탐색)이면 양보 — idle 될 때까지 대기 (on-demand 와 경합 회피).
        while idle_check and not idle_check():
            if stop_check and stop_check():
                return made
            time.sleep(0.5)
        try:
            iid = it["id"]
            typ = it.get("type")
            abs_path = Path(it["path"])
            if not abs_path.is_file():
                continue
            if typ == "video":
                poster = cache_dir / f"{iid}.poster.webp"
                if poster.is_file() and poster.stat().st_size > 0:
                    continue
                if _ffmpeg is None:
                    try:
                        from backend.api_share_video import _ffmpeg_paths
                        _ffmpeg = _ffmpeg_paths()[0] or ""
                    except Exception:
                        _ffmpeg = ""
                if not _ffmpeg:
                    continue
                from backend.api_share_video import _build_sprite
                if _build_sprite(_ffmpeg, abs_path, poster, 1.0):
                    made += 1
                    time.sleep(0.02)
            elif typ == "photo":
                # 🔴 2026-06-16: 격자 썸네일(400) + 풀스크린/공유 프리뷰(2048)를 _원본 1번 디코드로 동시_ 생성.
                #   (옛날엔 400만 굽고 2048은 on-demand → 외장하드 빼면 풀스크린 깨짐. 이제 둘 다 미리.)
                ext = (it.get("ext") or abs_path.suffix or "").lower().lstrip(".")
                lossless = (ext == "png")   # _serve_thumb 와 동일 규칙 (PNG=무손실 .ll)
                ll = ".ll" if lossless else ""
                thumb_path = _thumb_webp_path(cache_dir / f"{iid}.jpg")
                if lossless:
                    thumb_path = thumb_path.with_name(thumb_path.stem + ".ll" + thumb_path.suffix)
                preview_path = cache_dir / f"{iid}.pv2048{ll}.avif"   # _serve_thumb 통일 경로와 동일
                t_have = thumb_path.is_file() and thumb_path.stat().st_size > 0
                p_have = preview_path.is_file() and preview_path.stat().st_size > 0
                if t_have and p_have:
                    continue
                mt, mp = _generate_thumb_and_preview(abs_path, thumb_path, preview_path, lossless)
                if mt or mp:
                    made += 1
                    time.sleep(0.015)   # 생성했을 때만 양보 (캐시 히트는 빠르게 스킵)
        except Exception:
            logger.debug("[thumb] prewarm item skip", exc_info=True)
        checked += 1
        if checked % 25 == 0:
            bg_progress.update("thumb", checked, _total)   # 진행상황 위젯용
        if made and made % 300 == 0:
            logger.info("[thumb] prewarm progress: %d generated (%d checked)", made, checked)
    bg_progress.clear("thumb")
    if made:
        logger.info("[thumb] prewarm done: %d generated / %d items", made, checked)
    return made
