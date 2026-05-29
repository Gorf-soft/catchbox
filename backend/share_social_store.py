"""
backend/share_social_store.py — Phase C-4.

공유 앨범 v6 소셜 (댓글/좋아요) 영구 저장.

INTERFACES.md §6 (파일 구조), §9 (KV X — PC 파일 only).

저장 모델:
  data/catchbox_share_social.jsonl  (append-only)

JSONL 라인 포맷:
  {"type":"reaction","id":"r_xxx","ts":1779999000,"token":"...","key":"...",
   "photoId":"p_abc","guestId":"g_xyz","guestName":"영희","action":"add"}
  {"type":"comment","id":"c_xxx","ts":1779999100,"token":"...","key":"...",
   "photoId":"p_abc","guestId":"g_xyz","guestName":"영희","text":"예쁘다",
   "parentId":null}

특징:
  - append-only — 데이터 손실 불가 (catchlink jsonl 패턴 동일)
  - 삭제 = soft delete (deleted=true 별도 record append)
  - feed 조회 = jsonl 전체 fold (현재 상태 재구성)
  - WS broadcast = api 라우터가 처리 (별도)

성능:
  - 100 게스트 × 50 댓글 = 5000 records ≈ 1.5 MB jsonl → fold ~50ms (충분)
  - 1만 records 까지 안전. 그 이상이면 in-memory cache 도입 검토.
"""

from __future__ import annotations

import json
import logging
import secrets
import threading
import time
from pathlib import Path
from typing import Any, Optional

logger = logging.getLogger("catchbox.share_social_store")


def _gen_id(prefix: str) -> str:
    return f"{prefix}_" + secrets.token_hex(6)


class ShareSocialStore:
    """append-only jsonl + fold reader."""

    def __init__(self, data_dir: Path):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.data_dir / "catchbox_share_social.jsonl"
        self._lock = threading.Lock()

    # ── append ───────────────────────────────────────────────
    def _append(self, record: dict) -> None:
        line = json.dumps(record, ensure_ascii=False)
        with self._lock:
            with open(self.path, "a", encoding="utf-8") as f:
                f.write(line + "\n")

    def add_reaction(
        self,
        token: str, key: str, photo_id: str,
        guest_id: str, guest_name: str,
        action: str = "add",
    ) -> dict:
        """좋아요 추가/취소."""
        rec = {
            "type": "reaction",
            "id": _gen_id("r"),
            "ts": int(time.time()),
            "token": token,
            "key": key,
            "photoId": photo_id,
            "guestId": guest_id,
            "guestName": guest_name or "익명",
            "action": "remove" if action == "remove" else "add",
        }
        self._append(rec)
        return rec

    def add_comment(
        self,
        token: str, key: str, photo_id: str,
        guest_id: str, guest_name: str,
        text: str, parent_id: Optional[str] = None,
    ) -> dict:
        """댓글 작성."""
        rec = {
            "type": "comment",
            "id": _gen_id("c"),
            "ts": int(time.time()),
            "token": token,
            "key": key,
            "photoId": photo_id,
            "guestId": guest_id,
            "guestName": guest_name or "익명",
            "text": text,
            "parentId": parent_id,
        }
        self._append(rec)
        return rec

    def delete_comment(self, comment_id: str, guest_id: str) -> bool:
        """soft delete — 본인 댓글만. record append."""
        # 본인 검증을 위해 fold 한 번
        records = self._read_all()
        target = None
        for r in records:
            if r.get("type") == "comment" and r.get("id") == comment_id and not r.get("_deleted"):
                target = r
                break
        if not target:
            return False
        if target.get("guestId") != guest_id:
            return False
        rec = {
            "type": "comment_delete",
            "id": _gen_id("cd"),
            "ts": int(time.time()),
            "token": target.get("token"),
            "key": target.get("key"),
            "commentId": comment_id,
            "guestId": guest_id,
        }
        self._append(rec)
        return True

    # ── read ─────────────────────────────────────────────────
    def _read_all(self) -> list[dict]:
        if not self.path.exists():
            return []
        out = []
        try:
            with open(self.path, "r", encoding="utf-8") as f:
                for line in f:
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        out.append(json.loads(line))
                    except json.JSONDecodeError:
                        continue
        except OSError:
            pass
        return out

    def get_feed(
        self,
        token: str, key: str,
        guest_id: str = "",
    ) -> dict:
        """현재 상태 fold:
        {
          reactions: { photoId: { count, mine } },
          comments:  { photoId: [Comment, ...] },
        }
        """
        records = self._read_all()
        # 같은 token/key 만
        records = [r for r in records if r.get("token") == token and r.get("key") == key]

        # reaction fold — 게스트별 한 번 좋아요 (add/remove 토글)
        rx_by_photo: dict[str, dict] = {}
        rx_my_by_photo: dict[str, bool] = {}
        rx_by_guest_photo: dict[tuple, bool] = {}  # (guestId, photoId) → liked

        # comment fold
        cm_by_photo: dict[str, dict] = {}  # id → record
        cm_order: dict[str, list[str]] = {}  # photoId → [comment ids in chronological]
        deleted_cm: set[str] = set()

        for r in records:
            t = r.get("type")
            if t == "reaction":
                pid = r.get("photoId")
                gid = r.get("guestId")
                liked = r.get("action") == "add"
                rx_by_guest_photo[(gid, pid)] = liked
            elif t == "comment":
                pid = r.get("photoId")
                cid = r.get("id")
                cm_by_photo[cid] = r
                cm_order.setdefault(pid, []).append(cid)
            elif t == "comment_delete":
                cid = r.get("commentId")
                deleted_cm.add(cid)

        # reaction 집계
        for (gid, pid), liked in rx_by_guest_photo.items():
            if liked:
                rx_by_photo.setdefault(pid, {"count": 0, "mine": False})
                rx_by_photo[pid]["count"] += 1
                if gid == guest_id:
                    rx_by_photo[pid]["mine"] = True

        # Phase G-5 P1-1 (2026-05-29): feed 에 _다른 게스트의 guestId_ 노출 금지.
        #   옛 코드: comment.guestId 그대로 응답 → 다른 게스트가 X-Guest-Id 헤더 변조로
        #            남의 댓글 삭제 가능했음. feed 에는 `mine: true/false` 만.
        comments_out: dict[str, list] = {}
        for pid, cids in cm_order.items():
            arr = []
            for cid in cids:
                rec = cm_by_photo.get(cid)
                if not rec:
                    continue
                arr.append({
                    "id": rec["id"],
                    "ts": rec["ts"],
                    "mine": (rec.get("guestId") == guest_id),
                    "guestName": rec.get("guestName", "익명"),
                    "text": "" if cid in deleted_cm else rec.get("text", ""),
                    "parentId": rec.get("parentId"),
                    "deleted": cid in deleted_cm,
                })
            comments_out[pid] = arr

        return {
            "ok": True,
            "reactions": rx_by_photo,
            "comments": comments_out,
        }

    def get_count(self, token: str, key: str, guest_id: str = "") -> dict:
        """간단 카운트 — feed full fold 보다 빠른 경로 (Phase D 최적화 여지)."""
        feed = self.get_feed(token, key, guest_id)
        rx_total = sum(v.get("count", 0) for v in feed["reactions"].values())
        cm_total = sum(len(v) for v in feed["comments"].values())
        return {"reactionTotal": rx_total, "commentTotal": cm_total}

    def purge_for_share(self, token: str, key: str) -> int:
        """공유 link 파기 시 — 해당 token/key 의 모든 records 제거.
        INTERFACES.md §0-7: "공유 link 파기 시 DELETE 만" (개인정보보호법 정합)."""
        records = self._read_all()
        keep = [r for r in records if not (r.get("token") == token and r.get("key") == key)]
        removed = len(records) - len(keep)
        with self._lock:
            tmp = self.path.with_suffix(".jsonl.tmp")
            with open(tmp, "w", encoding="utf-8") as f:
                for r in keep:
                    f.write(json.dumps(r, ensure_ascii=False) + "\n")
            tmp.replace(self.path)
        logger.info("[social] purged %d records for token=%s key=%s", removed, token, key)
        return removed
