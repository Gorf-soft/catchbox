/**
 * components/reaction-counter.js — 좋아요 카운터 표시 (구글 포토 식).
 * INTERFACES.md §5.
 *
 *   reactionCounter.render({ count: 3, mine: true })
 *   → '<span class="rc">❤ 3</span>'
 *
 * count=0 면 ❤ 만, mine=true 면 빨강.
 */

function _esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[c]));
}

export const reactionCounter = {
  /** @param {{ count?: number, mine?: boolean }} props */
  render(props = {}) {
    const count = Number.isFinite(props.count) ? props.count : 0;
    const mine = !!props.mine;
    return `
      <span class="rc ${mine ? 'is-mine' : ''}">
        <span class="rc-heart">${mine ? '❤' : '🤍'}</span>
        ${count > 0 ? `<span class="rc-count">${count}</span>` : ''}
      </span>
    `;
  },

  /** count 직접 갱신 — DOM 인스턴스 유지 */
  update(el, props = {}) {
    if (!el) return;
    const count = Number.isFinite(props.count) ? props.count : 0;
    const mine = !!props.mine;
    el.classList.toggle("is-mine", mine);
    const heart = el.querySelector(".rc-heart");
    if (heart) heart.textContent = mine ? "❤" : "🤍";
    let cnt = el.querySelector(".rc-count");
    if (count > 0) {
      if (!cnt) {
        cnt = document.createElement("span");
        cnt.className = "rc-count";
        el.appendChild(cnt);
      }
      cnt.textContent = String(count);
    } else if (cnt) {
      cnt.remove();
    }
  },
};

if (typeof window !== 'undefined' && window.CB_DEBUG) {
  console.log('[cb-share] components/reaction-counter loaded');
}
