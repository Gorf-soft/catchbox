/**
 * components/date-divider.js — 격자 사이 날짜 구분선 (구글 포토 식).
 * INTERFACES.md §5.
 *
 *   ┌─ 2024년 10월 6일 ──────────────────────
 *   [📷][📷][📷][📷]
 *
 * grid-view 에서 사진 list 정렬 후 taken_at 기준 일자 구분에 사용.
 */

function _esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[c]));
}

function _formatKDate(ts) {
  if (!Number.isFinite(ts)) return "";
  const d = new Date(ts * 1000);
  const y = d.getFullYear();
  const m = d.getMonth() + 1;
  const day = d.getDate();
  return `${y}년 ${m}월 ${day}일`;
}

export const dateDivider = {
  /**
   * @param {number} ts — unix timestamp (초)
   * @param {{ count?: number }} [opts]
   */
  render(ts, opts = {}) {
    const label = _formatKDate(ts);
    const count = opts.count;
    return `
      <div class="gv-date-divider" data-ts="${ts || 0}">
        <span class="gv-date-label">${_esc(label)}</span>
        ${Number.isFinite(count) ? `<span class="gv-date-count">${count}</span>` : ''}
      </div>
    `;
  },

  /**
   * 사진 배열을 일자 단위로 group.
   * @param {Array<{taken_at?:number, modified_at:number}>} photos
   * @returns {Array<{ts:number, photos:any[]}>}
   */
  group(photos) {
    const buckets = new Map();
    for (const p of photos) {
      const t = Number.isFinite(p.taken_at) ? p.taken_at : p.modified_at || 0;
      const d = new Date(t * 1000);
      d.setHours(0, 0, 0, 0);
      const key = Math.floor(d.getTime() / 1000);
      if (!buckets.has(key)) buckets.set(key, []);
      buckets.get(key).push(p);
    }
    return Array.from(buckets.entries())
      .sort((a, b) => b[0] - a[0])
      .map(([ts, photos]) => ({ ts, photos }));
  },
};

if (typeof window !== 'undefined' && window.CB_DEBUG) {
  console.log('[cb-share] components/date-divider loaded');
}
