/**
 * components/resolution-badge.js — 풀스크린 우상단 [3000×4000 ℹ️].
 * INTERFACES.md §9, 부록 A (눈뽕이 마케팅).
 *
 * 사용자 슬로건: "쌩눈으로 보고 눈뽕이 오면 홍보 다 된 겁니다."
 * → 차별화 배지 없음, 화질 정보만 명시.
 *
 *   resolutionBadge.render({ width: 3000, height: 4000, type: 'photo' })
 *   → '<span class="rb-badge">3000×4000 <span class="rb-i">ℹ</span></span>'
 *
 * 영상: duration 추가.
 *   resolutionBadge.render({ width: 1920, height: 1080, type: 'video', duration: 65 })
 *   → '1920×1080 · 1:05 ℹ'
 */

function _esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[c]));
}

function _fmtDuration(sec) {
  if (!Number.isFinite(sec) || sec <= 0) return "";
  const m = Math.floor(sec / 60);
  const s = Math.floor(sec % 60).toString().padStart(2, "0");
  return `${m}:${s}`;
}

function _fmtBytes(b) {
  if (!Number.isFinite(b) || b <= 0) return "";
  const KB = 1024, MB = KB * 1024, GB = MB * 1024;
  if (b >= GB) return (b / GB).toFixed(1) + " GB";
  if (b >= MB) return (b / MB).toFixed(1) + " MB";
  if (b >= KB) return (b / KB).toFixed(0) + " KB";
  return b + " B";
}

export const resolutionBadge = {
  /**
   * @param {{
   *   width?: number,
   *   height?: number,
   *   type?: 'photo'|'video',
   *   duration?: number,
   *   bytes?: number,
   * }} props
   * @returns {string} HTML span
   */
  render(props = {}) {
    const { width, height, type, duration, bytes } = props;
    const parts = [];
    if (Number.isFinite(width) && Number.isFinite(height) && width > 0 && height > 0) {
      parts.push(`${width}×${height}`);
    } else {
      // 메타 없을 때 영상 마커
      parts.push(type === "video" ? "영상" : "원본");
    }
    if (type === "video" && Number.isFinite(duration)) {
      parts.push(_fmtDuration(duration));
    }
    if (Number.isFinite(bytes) && bytes > 0) {
      parts.push(_fmtBytes(bytes));
    }
    const label = parts.join(" · ");
    return `
      <span class="rb-badge" data-type="${_esc(type || 'photo')}">
        <span class="rb-label">${_esc(label)}</span>
        <span class="rb-i" aria-hidden="true">ℹ</span>
      </span>
    `;
  },
};

if (typeof window !== 'undefined' && window.CB_DEBUG) {
  console.log('[cb-share] components/resolution-badge loaded');
}
