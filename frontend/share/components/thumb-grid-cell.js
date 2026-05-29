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
  render({ photo, thumbUrl, animUrl = "", selected = false, selectMode = false }) {
    const p = photo;
    const isVideo = p.type === "video";
    // 2026-05-30 (라이트 회귀): thumbUrl=null 이면 img 생략 — 영상 sprite 폐기 케이스.
    //   CSS .gv-cell.is-video.is-sprite-fail 패턴이 검정 배경 + 🎬 표시.
    const imgTag = thumbUrl
      ? `<img loading="lazy" src="${_esc(thumbUrl)}" alt="" onerror="this.style.display='none';">`
      : '';
    const videoFailClass = (isVideo && !thumbUrl) ? 'is-sprite-fail' : '';
    // 2026-05-30: hover 휘리릭 미리보기 URL — grid-view.js 의 mouseenter 핸들러가 사용.
    const animAttr = (isVideo && animUrl) ? ` data-anim-url="${_esc(animUrl)}"` : '';
    return `
      <div class="gv-cell ${isVideo ? 'is-video' : ''} ${videoFailClass} ${selected ? 'is-selected' : ''}"
           data-photo-id="${_esc(p.id)}"
           data-path="${_esc(p.path)}"${animAttr}>
        ${imgTag}
        ${isVideo ? `<div class="gv-video-badge">▶</div>` : ''}
        ${isVideo && p.duration ? `<div class="gv-duration">${_fmtDuration(p.duration)}</div>` : ''}
        ${selectMode ? `<div class="gv-check" aria-hidden="true">${selected ? '✓' : ''}</div>` : ''}
      </div>
    `;
  },
};

if (typeof window !== 'undefined' && window.CB_DEBUG) {
  console.log('[cb-share] components/thumb-grid-cell loaded');
}
