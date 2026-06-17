/**
 * components/thumb-grid-cell.js — 격자 셀 HTML 빌더 (순수 함수).
 * INTERFACES.md §5.
 *
 * grid-view.js 의 _photoCell 인라인 정의를 더 풍부한 셀 패턴으로 재사용 가능하게 분리.
 * 영상/사진 구분, 길이 오버레이, 선택 모드 체크박스 모두 처리.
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

export const thumbGridCell = {
  /**
   * @param {{
   *   photo: { id, path, type, width, height, duration?, bytes },
   *   thumbUrl: string,
   *   selected?: boolean,
   *   selectMode?: boolean,
   * }} props
   * @returns {string} HTML
   */
  render({ photo, thumbUrl, selected = false, selectMode = false, burstCount = 0 }) {
    const p = photo;
    const isVideo = p.type === "video";
    const isAnim = !!p.anim;   // 🆕 움짤(애니 GIF/WebP) — 배지 + hover 재생
    // 2026-05-30 (라이트 회귀): thumbUrl=null 이면 img 생략 — 영상 sprite 폐기 케이스.
    //   CSS .gv-cell.is-video.is-sprite-fail 패턴이 검정 배경 + 🎬 표시.
    const imgTag = thumbUrl
      ? `<img loading="lazy" src="${_esc(thumbUrl)}" alt="" onerror="this.style.display='none';">`
      : '';
    const videoFailClass = (isVideo && !thumbUrl) ? 'is-sprite-fail' : '';
    // 연속촬영(버스트) 묶음 = 스택 카드 + N 배지(구글 포토식). 클릭 시 멤버만 뷰어로.
    const isBurst = burstCount > 1;
    const burstBadge = isBurst
      ? `<div class="gv-burst-badge" aria-hidden="true">` +
        `<svg viewBox="0 0 24 24" width="14" height="14"><path fill="currentColor" d="M4 8h12v12H4z" opacity=".55"/><path fill="currentColor" d="M8 4h12v12H8V4zm2 2v8h8V6h-8z"/></svg>` +
        `<span>${burstCount}</span></div>`
      : '';
    return `
      <div class="gv-cell ${isVideo ? 'is-video' : ''} ${isAnim ? 'is-anim' : ''} ${videoFailClass} ${isBurst ? 'is-burst' : ''} ${selected ? 'is-selected' : ''}"
           data-photo-id="${_esc(p.id)}"
           data-path="${_esc(p.path)}">
        ${imgTag}
        ${burstBadge}
        ${isVideo ? `<div class="gv-duration">${p.duration ? _fmtDuration(p.duration) + ' ' : ''}▶</div>` : ''}
        ${isAnim ? `<div class="gv-duration gv-anim">GIF</div>` : ''}
        ${selectMode ? `<div class="gv-check" aria-hidden="true">${selected ? '✓' : ''}</div>` : ''}
      </div>
    `;
  },
};

if (typeof window !== 'undefined' && window.CB_DEBUG) {
  console.log('[cb-share] components/thumb-grid-cell loaded');
}
