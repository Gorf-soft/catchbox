/**
 * components/comment-thread.js — 무한 답글 트리 렌더.
 * INTERFACES.md §0-15 ("댓글 답글: 무한 꼬리").
 *
 * Comment[] 평면 배열 → parentId 기반 트리 구성 → 들여쓰기 (max 6 단계 시각).
 *   - 6단계 이상은 시각만 같은 깊이로 (텍스트 구분)
 *
 *   commentThread.render(commentsArray, { onReply, onDelete, myGuestId })
 */

function _esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[c]));
}

function _fmtTime(ts) {
  if (!Number.isFinite(ts)) return "";
  const diff = Date.now() / 1000 - ts;
  if (diff < 60) return "방금 전";
  if (diff < 3600) return `${Math.floor(diff / 60)}분 전`;
  if (diff < 86400) return `${Math.floor(diff / 3600)}시간 전`;
  if (diff < 86400 * 7) return `${Math.floor(diff / 86400)}일 전`;
  const d = new Date(ts * 1000);
  return `${d.getMonth() + 1}월 ${d.getDate()}일`;
}

function _buildTree(comments) {
  const byId = new Map();
  for (const c of comments) byId.set(c.id, { ...c, children: [] });
  const roots = [];
  for (const node of byId.values()) {
    if (node.parentId && byId.has(node.parentId)) {
      byId.get(node.parentId).children.push(node);
    } else {
      roots.push(node);
    }
  }
  // 시간순 정렬
  roots.sort((a, b) => a.ts - b.ts);
  for (const node of byId.values()) {
    node.children.sort((a, b) => a.ts - b.ts);
  }
  return roots;
}

function _renderNode(node, depth, myGuestId) {
  const indent = Math.min(depth, 6) * 16;
  // Phase G-5 P1-1: feed 가 mine: bool 만 응답 (guestId 노출 X).
  // 옛 fallback 호환: myGuestId 가 있으면 그걸로도 비교 (옛 record 보유 게스트)
  const mine = !!(node.mine || (node.guestId && myGuestId && node.guestId === myGuestId));
  const deleted = node.deleted;
  return `
    <div class="ct-node ${deleted ? 'is-deleted' : ''} ${mine ? 'is-mine' : ''}"
         data-id="${_esc(node.id)}"
         style="margin-left: ${indent}px;">
      <div class="ct-bubble">
        <div class="ct-head">
          <span class="ct-name">${_esc(node.guestName || "익명")}</span>
          <span class="ct-time">${_fmtTime(node.ts)}</span>
        </div>
        <div class="ct-body">${deleted ? "<i>삭제된 댓글</i>" : _esc(node.text)}</div>
        ${!deleted ? `
          <div class="ct-actions">
            <button class="ct-reply" data-act="reply" data-id="${_esc(node.id)}">답글</button>
            ${mine ? `<button class="ct-delete" data-act="delete" data-id="${_esc(node.id)}">삭제</button>` : ''}
          </div>
        ` : ''}
      </div>
      ${node.children.length > 0 ? `
        <div class="ct-children">
          ${node.children.map(c => _renderNode(c, depth + 1, myGuestId)).join("")}
        </div>
      ` : ''}
    </div>
  `;
}

export const commentThread = {
  /**
   * @param {Array<Comment>} comments
   * @param {{ myGuestId?: string }} [opts]
   * @returns {string} HTML
   */
  render(comments, opts = {}) {
    if (!Array.isArray(comments) || comments.length === 0) {
      return `<div class="ct-empty">첫 댓글의 주인공이 되어보세요</div>`;
    }
    const tree = _buildTree(comments);
    return `
      <div class="ct-thread">
        ${tree.map(node => _renderNode(node, 0, opts.myGuestId)).join("")}
      </div>
    `;
  },
};

if (typeof window !== 'undefined' && window.CB_DEBUG) {
  console.log('[cb-share] components/comment-thread loaded');
}
