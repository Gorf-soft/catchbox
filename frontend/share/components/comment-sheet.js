/**
 * components/comment-sheet.js — 사진별 댓글 시트.
 * INTERFACES.md §5 (모바일=우→좌 슬라이딩 풀스크린, PC=우측 사이드).
 *
 * 흐름:
 *   1. fullscreen-view 💬 → commentSheet.open(state, photoId)
 *   2. 시트 슬라이드 인 + 사진 + 좋아요 + 댓글 트리 + 입력창
 *   3. 답글 → reply target 표시 + parentId 설정
 *   4. 댓글 전송 → optimistic + state 갱신 + WS 통보
 *
 * 첫 댓글 작성 시 — 닉네임 미설정이면 prompt 1회 (cookie 30일 저장).
 */

import { apiClient }       from "../core/api-client.js";
import { guestIdentity }   from "../core/guest-identity.js";
import { commentThread }   from "./comment-thread.js";
import { reactionButton }  from "./reaction-button.js";

let _sheetEl = null;
let _state = null;
let _photoId = null;
let _replyTo = null;   // parentId
let _outsideClick = null;

function _esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[c]));
}

async function _renderTree() {
  if (!_state || !_photoId || !_sheetEl) return;
  const all = (_state.get("comments") || {})[_photoId] || [];
  const tree = _sheetEl.querySelector(".cs-tree");
  if (tree) tree.innerHTML = commentThread.render(all, { myGuestId: guestIdentity.getId() });
}

async function _renderHeart() {
  if (!_state || !_photoId || !_sheetEl) return;
  const r = (_state.get("reactions") || {})[_photoId] || { count: 0, mine: false };
  const btn = _sheetEl.querySelector(".cs-heart");
  if (btn) {
    btn.classList.toggle("is-mine", r.mine);
    btn.querySelector(".cs-heart-icon").textContent = r.mine ? "❤" : "🤍";
    btn.querySelector(".cs-heart-count").textContent = r.count > 0 ? r.count : "";
  }
}

async function _onSubmit(text) {
  if (!_state || !_photoId) return;
  const trimmed = String(text || "").trim();
  if (!trimmed) return;

  // 닉네임 첫 입력 prompt
  let name = guestIdentity.getName();
  if (!name) {
    name = prompt("닉네임을 정해주세요 (30일간 저장돼요)", "익명");
    if (!name) return;
    guestIdentity.setName(name);
  }

  const token = _state.get("token");
  const key = _state.get("key");
  const guestId = guestIdentity.getId();

  // optimistic
  const all = (_state.get("comments") || {})[_photoId] || [];
  const optimistic = {
    id: "tmp_" + Date.now(),
    ts: Math.floor(Date.now() / 1000),
    guestId,
    guestName: name,
    text: trimmed,
    parentId: _replyTo || null,
  };
  const next = { ...(_state.get("comments") || {}) };
  next[_photoId] = [...all, optimistic];
  _state.set({ comments: next });
  _renderTree();

  try {
    const r = await apiClient.postComment(token, key, _photoId, trimmed, guestId, name, _replyTo || null);
    if (r.ok && r.comment) {
      const arr = [...(_state.get("comments")[_photoId] || [])];
      const i = arr.findIndex(c => c.id === optimistic.id);
      if (i >= 0) arr[i] = r.comment;
      const final = { ...(_state.get("comments") || {}) };
      final[_photoId] = arr;
      _state.set({ comments: final });
      _renderTree();
    }
  } catch (e) {
    // 롤백
    const arr = (_state.get("comments")[_photoId] || []).filter(c => c.id !== optimistic.id);
    const final = { ...(_state.get("comments") || {}) };
    final[_photoId] = arr;
    _state.set({ comments: final });
    _renderTree();
    console.warn("[comment] post failed", e);
  }

  _replyTo = null;
  const replyMark = _sheetEl.querySelector(".cs-reply-mark");
  if (replyMark) replyMark.hidden = true;
}

async function _onDelete(commentId) {
  if (!_state || !_photoId) return;
  const token = _state.get("token");
  const key = _state.get("key");
  const guestId = guestIdentity.getId();
  if (!confirm("정말 삭제하시겠어요?")) return;
  try {
    await apiClient.deleteComment(token, key, commentId, guestId);
    const arr = (_state.get("comments")[_photoId] || []).map(c =>
      c.id === commentId ? { ...c, deleted: true, text: "" } : c
    );
    const final = { ...(_state.get("comments") || {}) };
    final[_photoId] = arr;
    _state.set({ comments: final });
    _renderTree();
  } catch (e) {
    console.warn("[comment] delete failed", e);
  }
}

function _setupHandlers() {
  if (!_sheetEl) return;
  _sheetEl.addEventListener("click", async (e) => {
    const closeBtn = e.target.closest(".cs-close");
    if (closeBtn) { commentSheet.close(); return; }

    const heart = e.target.closest(".cs-heart");
    if (heart && _photoId) {
      await reactionButton.toggle(_state, _photoId);
      _renderHeart();
      return;
    }

    const replyBtn = e.target.closest('[data-act="reply"]');
    if (replyBtn) {
      _replyTo = replyBtn.dataset.id;
      const mark = _sheetEl.querySelector(".cs-reply-mark");
      if (mark) {
        const name = e.target.closest(".ct-node")?.querySelector(".ct-name")?.textContent || "";
        mark.hidden = false;
        mark.querySelector(".cs-reply-target").textContent = `${name} 에 답글`;
      }
      _sheetEl.querySelector(".cs-input").focus();
      return;
    }

    const cancelReply = e.target.closest(".cs-reply-cancel");
    if (cancelReply) {
      _replyTo = null;
      const mark = _sheetEl.querySelector(".cs-reply-mark");
      if (mark) mark.hidden = true;
      return;
    }

    const delBtn = e.target.closest('[data-act="delete"]');
    if (delBtn) {
      await _onDelete(delBtn.dataset.id);
      return;
    }
  });

  // 입력 — Enter 전송
  const input = _sheetEl.querySelector(".cs-input");
  const submit = _sheetEl.querySelector(".cs-submit");
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      _onSubmit(input.value);
      input.value = "";
    }
  });
  submit.addEventListener("click", () => {
    _onSubmit(input.value);
    input.value = "";
  });

  // 백드롭 클릭 닫기
  _outsideClick = (e) => {
    if (e.target.closest(".cs-backdrop")) commentSheet.close();
  };
  _sheetEl.addEventListener("click", _outsideClick);
}

export const commentSheet = {
  /**
   * @param {{get: Function, set: Function}} state
   * @param {string} photoId
   */
  async open(state, photoId) {
    _sheetEl = document.getElementById("commentSheet");
    if (!_sheetEl) return;
    _state = state;
    _photoId = photoId;
    _replyTo = null;

    _sheetEl.hidden = false;
    _sheetEl.innerHTML = `
      <div class="cs-backdrop"></div>
      <aside class="cs-panel">
        <header class="cs-header">
          <button class="cs-close" aria-label="닫기">×</button>
          <div class="cs-title">${_esc(state.get("folderName") || "댓글")}</div>
          <button class="cs-heart" aria-label="좋아요">
            <span class="cs-heart-icon">🤍</span>
            <span class="cs-heart-count"></span>
          </button>
        </header>
        <div class="cs-body">
          <div class="cs-tree"></div>
        </div>
        <div class="cs-reply-mark" hidden>
          <span class="cs-reply-target"></span>
          <button class="cs-reply-cancel">취소</button>
        </div>
        <footer class="cs-footer">
          <input class="cs-input" type="text" maxlength="2000"
                 placeholder="댓글 입력 후 Enter…"
                 autocomplete="off" autocorrect="off" autocapitalize="off">
          <button class="cs-submit">전송</button>
        </footer>
      </aside>
    `;
    requestAnimationFrame(() => _sheetEl.classList.add("is-open"));
    _setupHandlers();

    // 첫 렌더 (이미 state 에 있는 데이터)
    _renderTree();
    _renderHeart();

    // 최신 feed 보장 (다른 게스트가 단 댓글 보강)
    try {
      const feed = await apiClient.getSocialFeed(state.get("token"), state.get("key"), guestIdentity.getId());
      if (feed?.reactions) state.set({ reactions: feed.reactions });
      if (feed?.comments) state.set({ comments: feed.comments });
      _renderTree();
      _renderHeart();
    } catch (e) {
      console.debug("[comment-sheet] feed reload failed", e?.message);
    }
  },

  close() {
    if (!_sheetEl) return;
    _sheetEl.classList.remove("is-open");
    setTimeout(() => {
      if (_sheetEl) { _sheetEl.hidden = true; _sheetEl.innerHTML = ""; }
      _sheetEl = null;
      _state = null;
      _photoId = null;
      _replyTo = null;
    }, 240);
  },
};

if (typeof window !== 'undefined' && window.CB_DEBUG) {
  console.log('[cb-share] components/comment-sheet loaded');
}
