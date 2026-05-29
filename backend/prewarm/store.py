"""
backend/prewarm/store.py — SQLite 영속 큐.

테이블: share_jobs
  UNIQUE key = (token, rel, kind, source_size, source_mtime)
  → 같은 파일/같은 사이즈 변환 = 1개 작업만. 파일이 수정/교체되면 재 enqueue.

상태 흐름:
  queued → running → done
                  → failed (attempts++)
  부팅 시 running → queued (attempts < 3)
"""

from __future__ import annotations

import json
import logging
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Optional

logger = logging.getLogger("catchbox.prewarm.store")


class PrewarmStore:
    """SQLite 기반 작업 큐. Thread-safe (단일 connection + Lock)."""

    SCHEMA_VERSION = 1

    def __init__(self, db_path: Path):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_schema()

    @contextmanager
    def _conn(self):
        with self._lock:
            conn = sqlite3.connect(str(self.db_path), timeout=10, isolation_level=None)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            try:
                yield conn
            finally:
                conn.close()

    def _init_schema(self):
        with self._conn() as c:
            c.execute("""
                CREATE TABLE IF NOT EXISTS share_jobs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    token TEXT NOT NULL,
                    rel TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    priority INTEGER NOT NULL,
                    status TEXT NOT NULL,
                    source_size INTEGER,
                    source_mtime INTEGER,
                    cache_path TEXT,
                    attempts INTEGER DEFAULT 0,
                    last_error TEXT,
                    payload TEXT,
                    created_at INTEGER,
                    updated_at INTEGER,
                    UNIQUE(token, rel, kind, source_size, source_mtime)
                )
            """)
            c.execute("CREATE INDEX IF NOT EXISTS idx_status_prio ON share_jobs(status, priority, id)")
            c.execute("CREATE INDEX IF NOT EXISTS idx_token ON share_jobs(token)")
            c.execute("CREATE INDEX IF NOT EXISTS idx_kind ON share_jobs(kind)")
            c.execute("""
                CREATE TABLE IF NOT EXISTS prewarm_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT
                )
            """)
            cur = c.execute("SELECT value FROM prewarm_meta WHERE key='schema_version'").fetchone()
            if not cur:
                c.execute("INSERT INTO prewarm_meta VALUES ('schema_version', ?)",
                          (str(self.SCHEMA_VERSION),))

    def enqueue(self, token: str, rel: str, kind: str, priority: int,
                source_size: int, source_mtime: int,
                payload: Optional[dict] = None) -> Optional[int]:
        """작업 추가. 이미 같은 unique key 있으면 None (no-op).
        payload = kind 별 옵션 (예: thumb target size)
        """
        now = int(time.time())
        payload_json = json.dumps(payload) if payload else None
        with self._conn() as c:
            try:
                cur = c.execute("""
                    INSERT OR IGNORE INTO share_jobs
                    (token, rel, kind, priority, status, source_size, source_mtime,
                     payload, created_at, updated_at)
                    VALUES (?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?)
                """, (token, rel, kind, priority, source_size, source_mtime,
                      payload_json, now, now))
                return cur.lastrowid if cur.lastrowid else None
            except sqlite3.IntegrityError:
                return None

    def enqueue_batch(self, jobs: list) -> int:
        """대량 enqueue. jobs = [{token, rel, kind, priority, source_size, source_mtime, payload?}]
        Returns: 실제 insert 된 개수.
        """
        now = int(time.time())
        rows = []
        for j in jobs:
            payload = j.get("payload")
            rows.append((
                j["token"], j["rel"], j["kind"], j["priority"],
                j.get("source_size", 0), j.get("source_mtime", 0),
                json.dumps(payload) if payload else None, now, now,
            ))
        with self._conn() as c:
            # row count 정확히 알려면 RETURNING 필요. 간단히 before/after diff.
            before = c.execute("SELECT COUNT(*) FROM share_jobs").fetchone()[0]
            c.executemany("""
                INSERT OR IGNORE INTO share_jobs
                (token, rel, kind, priority, status, source_size, source_mtime,
                 payload, created_at, updated_at)
                VALUES (?, ?, ?, ?, 'queued', ?, ?, ?, ?, ?)
            """, rows)
            after = c.execute("SELECT COUNT(*) FROM share_jobs").fetchone()[0]
            return after - before

    def claim_next(self, kinds: Optional[list] = None) -> Optional[dict]:
        """가장 높은 우선순위 (낮은 숫자) 의 queued 작업을 running 으로 전환 + 반환.
        kinds = ['thumb', 'preview'] 같이 워커 별 분리.
        """
        now = int(time.time())
        with self._conn() as c:
            sql = "SELECT * FROM share_jobs WHERE status='queued'"
            params = []
            if kinds:
                placeholders = ",".join(["?"] * len(kinds))
                sql += f" AND kind IN ({placeholders})"
                params.extend(kinds)
            sql += " ORDER BY priority ASC, id ASC LIMIT 1"
            row = c.execute(sql, params).fetchone()
            if not row:
                return None
            c.execute("UPDATE share_jobs SET status='running', updated_at=? WHERE id=?",
                      (now, row["id"]))
            d = dict(row)
            if d.get("payload"):
                try: d["payload"] = json.loads(d["payload"])
                except json.JSONDecodeError: d["payload"] = None
            return d

    def mark_done(self, job_id: int, cache_path: Optional[str] = None):
        now = int(time.time())
        with self._conn() as c:
            c.execute("""
                UPDATE share_jobs
                SET status='done', cache_path=?, updated_at=?
                WHERE id=?
            """, (cache_path, now, job_id))

    def mark_failed(self, job_id: int, error: str):
        now = int(time.time())
        with self._conn() as c:
            c.execute("""
                UPDATE share_jobs
                SET status='failed', attempts=attempts+1, last_error=?, updated_at=?
                WHERE id=?
            """, (str(error)[:500], now, job_id))

    def recover_on_boot(self) -> int:
        """부팅 시: running 상태로 멈춘 작업을 queued 로 복구.
        attempts >= 3 은 failed 유지 (수동 재시도).
        """
        now = int(time.time())
        with self._conn() as c:
            cur = c.execute("""
                UPDATE share_jobs SET status='queued', updated_at=?
                WHERE status='running' AND attempts < 3
            """, (now,))
            return cur.rowcount

    def purge_for_share(self, token: str) -> int:
        """share link 파기 시 정리 (개인정보보호법 정합)."""
        with self._conn() as c:
            cur = c.execute("DELETE FROM share_jobs WHERE token=?", (token,))
            return cur.rowcount

    def stats(self) -> dict:
        """현재 상태 통계 (관리/디버그용)."""
        with self._conn() as c:
            rows = c.execute("""
                SELECT status, COUNT(*) as cnt FROM share_jobs GROUP BY status
            """).fetchall()
            out = {row["status"]: row["cnt"] for row in rows}
            rows2 = c.execute("""
                SELECT kind, COUNT(*) as cnt FROM share_jobs
                WHERE status IN ('queued', 'running') GROUP BY kind
            """).fetchall()
            out["pending_by_kind"] = {row["kind"]: row["cnt"] for row in rows2}
            return out

    def boost_priority(self, token: str, rel: str, kind: str, new_priority: int):
        """사용자가 영상 클릭 → transcode 우선순위 상승 등."""
        now = int(time.time())
        with self._conn() as c:
            c.execute("""
                UPDATE share_jobs SET priority=?, updated_at=?
                WHERE token=? AND rel=? AND kind=? AND status='queued'
            """, (new_priority, now, token, rel, kind))

    def vacuum(self) -> None:
        """주기적 정리 — done 30일 이상 + failed attempts >= 3 제거."""
        cutoff = int(time.time()) - 86400 * 30
        with self._conn() as c:
            c.execute("""
                DELETE FROM share_jobs
                WHERE status='done' AND updated_at < ?
            """, (cutoff,))
            c.execute("""
                DELETE FROM share_jobs
                WHERE status='failed' AND attempts >= 3 AND updated_at < ?
            """, (cutoff - 86400 * 7,))   # failed 는 7일 추가 보존
            c.execute("VACUUM")
