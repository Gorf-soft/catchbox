"""
backend/prewarm — 공유 생성 즉시 호스트 PC 가 미리 만들어두는 작업 큐.

사용자 본질 요청 (2026-05-29):
  "변환하는걸 호스트 pc가 해놓으면 되는거 아니야?
   왜 브라우저에 접속할때 이 작업을 하는걸까?
   서버가 할일을 유저가 해야할 필요가 없잖아."

설계 (ChatGPT 자문 우선순위):
  P10 즉시   — album metadata / dimensions / cover / OG 1280x640
  P20 첫화면 — 첫 100장 grid thumb (800px) + 첫 페이지 video poster
  P30 첫풀스 — 첫 50장 preview 2048px
  P40 idle   — 나머지 grid thumb page 단위
  P50 고비용 — HEVC probe + 첫 3~5개 transcode (사용자 클릭 시 우선순위 상승)

영속화 (SQLite share_jobs 테이블):
  PC 재시작 시 running → queued 복구 (attempts < 3)
  done + cache 있음 → skip
  failed attempts >= 3 → 수동 재시도만
"""

from backend.prewarm.store import PrewarmStore
from backend.prewarm.worker import PrewarmManager
from backend.prewarm.scheduler import enqueue_for_share_create, enqueue_for_album_entry

__all__ = [
    "PrewarmStore",
    "PrewarmManager",
    "enqueue_for_share_create",
    "enqueue_for_album_entry",
]
