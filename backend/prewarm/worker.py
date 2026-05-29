"""
backend/prewarm/worker.py — Prewarm 워커 매니저.

설계:
  ImageQueue (3 worker) — dim / thumb / preview / poster / og / cover
  VideoQueue (1 worker)  — transcode (HEVC → H.264, 가장 무거움)

각 워커는 store.claim_next(kinds=...) 폴링.
새 작업 enqueue 시 이벤트로 wake up.
"""

from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Optional

from backend.prewarm.store import PrewarmStore
from backend.prewarm.jobs import execute_job

logger = logging.getLogger("catchbox.prewarm.worker")


# 워커 별 처리 가능 kind
IMAGE_KINDS = ["dim", "cover", "og", "thumb", "poster", "preview"]
VIDEO_KINDS = ["transcode"]


class PrewarmManager:
    """전체 워커 라이프사이클 + share-aware source resolver."""

    def __init__(self, store: PrewarmStore, app_state, image_workers: int = 3, video_workers: int = 1):
        self.store = store
        self.app_state = app_state
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._image_workers = image_workers
        self._video_workers = video_workers
        self._threads: list = []
        # 2026-05-29 (사용자 보고 1.3GB 15→20초 회귀):
        #   prewarm worker (image x3 + video x1) 가 _상시 disk I/O_ → 1.3GB 업로드 시
        #   backend aiofiles write 와 disk 경쟁 → throughput 33% 감소.
        #   해결: timestamp 패턴 (ref-count 안 씀 — net 끊김 시 영원 paused 위험 회피).
        #         업로드 endpoint 진입마다 _last_upload_ts 갱신.
        #         worker 가 최근 idle_grace 초 내 activity 있으면 sleep.
        #         업로드 끝나면 자동 재가동 (안전).
        self._last_upload_ts = 0.0
        self._upload_idle_grace = 5.0  # 마지막 활동 후 N초 동안 prewarm 양보

    # ── 라이프사이클 ─────────────────────────────────────
    def start(self):
        recovered = self.store.recover_on_boot()
        if recovered > 0:
            logger.info("[prewarm] recovered %d running → queued on boot", recovered)
        for i in range(self._image_workers):
            t = threading.Thread(
                target=self._worker_loop, args=(IMAGE_KINDS,),
                name=f"prewarm-img-{i}", daemon=True,
            )
            t.start()
            self._threads.append(t)
        for i in range(self._video_workers):
            t = threading.Thread(
                target=self._worker_loop, args=(VIDEO_KINDS,),
                name=f"prewarm-vid-{i}", daemon=True,
            )
            t.start()
            self._threads.append(t)
        # vacuum 매일 1회
        threading.Thread(target=self._vacuum_loop, name="prewarm-vacuum", daemon=True).start()
        logger.info("[prewarm] started: %d image + %d video workers",
                    self._image_workers, self._video_workers)

    def stop(self):
        self._stop.set()
        self._wake.set()
        for t in self._threads:
            t.join(timeout=2)

    def wake(self):
        """새 작업 enqueue 후 호출 — 워커 즉시 폴링."""
        self._wake.set()

    # ── 업로드 활동 감지 (disk I/O 양보) ──────────────────
    def note_upload_activity(self):
        """업로드 endpoint 진입 시 호출. 5초간 prewarm worker 양보."""
        self._last_upload_ts = time.time()

    @property
    def is_uploading(self) -> bool:
        """최근 _upload_idle_grace 초 안에 업로드 활동 있었으면 True."""
        return (time.time() - self._last_upload_ts) < self._upload_idle_grace

    # ── 워커 루프 ────────────────────────────────────────
    def _worker_loop(self, kinds: list):
        idle_sleep = 2.0
        pause_sleep = 0.5  # 업로드 진행 중 폴링 간격
        while not self._stop.is_set():
            # 업로드 활동 감지 — 진행 중이면 disk I/O 양보
            if self.is_uploading:
                self._stop.wait(pause_sleep)
                continue

            try:
                job = self.store.claim_next(kinds=kinds)
            except Exception as e:
                logger.warning("[prewarm] claim_next failed: %s", e)
                self._stop.wait(idle_sleep)
                continue

            if job is None:
                # 새 작업 도착하면 wake — timeout 으로 깨어남
                self._wake.wait(timeout=idle_sleep)
                self._wake.clear()
                continue

            self._process(job)

    def _process(self, job: dict):
        t0 = time.time()
        try:
            cache_path = execute_job(job, self._resolve_source)
            dt = (time.time() - t0) * 1000
            self.store.mark_done(job["id"], cache_path or "")
            logger.debug(
                "[prewarm] done id=%d kind=%s rel=%s (%.0fms)",
                job["id"], job["kind"], job["rel"][:40], dt,
            )
        except Exception as e:
            self.store.mark_failed(job["id"], str(e))
            logger.warning(
                "[prewarm] failed id=%d kind=%s rel=%s err=%s",
                job["id"], job["kind"], job["rel"][:40], e,
            )

    def _vacuum_loop(self):
        # 24h 마다 정리
        while not self._stop.is_set():
            self._stop.wait(timeout=86400)
            if self._stop.is_set():
                break
            try:
                self.store.vacuum()
                logger.info("[prewarm] vacuum done")
            except Exception as e:
                logger.debug("[prewarm] vacuum failed: %s", e)

    # ── source resolver ─────────────────────────────────
    def _resolve_source(self, token: str) -> Optional[tuple]:
        """token → (scope_path, link). share_store_v5 + catchbox mgr 활용."""
        state = self.app_state
        store_v5 = getattr(state, "_share_v5", None)
        if store_v5 is None:
            return None
        if token.lower() != (store_v5.user_token or "").lower():
            return None
        # 첫 활성 link 의 scope 사용 — share 의 폴더는 user_token 기준 동일 source 가정.
        # 사실은 link 별 scope 가 다를 수 있어서 enqueue 시 rel 에 scope 포함해야 함.
        # 여기는 단순화 — 작업이 enqueue 될 때 rel 이 _source_ 기준 절대.
        try:
            from backend.api import _get_catchbox
            mgr = _get_catchbox(state)
            # 어느 link 든 첫 active link 의 source 사용 (대부분 token = 1 source)
            # rel 은 source root 기준 (enqueue 시 source root 의 상대 path 로 저장)
            for link in store_v5.list_links():
                if not link.is_valid():
                    continue
                src = mgr.sources.get(link.source_id)
                if src is None:
                    continue
                return (Path(src.path), link)
        except Exception:
            return None
        return None
