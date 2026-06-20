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
  render({ photo, thumbUrl, selected = false, selectMode = false, broken = false, burstCount = 0 }) {
    const p = photo;
    // 🩹 손상/열 수 없는 사진 — 빈칸·깨진 X박스 대신 명확한 안내 카드. (원본은 그대로 보존)
    if (broken) {
      const name = _esc(p.filename || "");
      return `
        <div class="gv-cell gv-broken ${selected ? 'is-selected' : ''}"
             data-photo-id="${_esc(p.id)}"
             data-path="${_esc(p.path)}"
             data-broken="1"
             title="${name}">
          <div class="gv-broken-inner">
            <svg viewBox="0 0 24 24" width="26" height="26" aria-hidden="true">
              <path fill="none" stroke="currentColor" stroke-width="1.6" stroke-linejoin="round"
                    d="M3 5.5A1.5 1.5 0 0 1 4.5 4h15A1.5 1.5 0 0 1 21 5.5v13A1.5 1.5 0 0 1 19.5 20h-15A1.5 1.5 0 0 1 3 18.5z"/>
              <circle cx="8.5" cy="9" r="1.5" fill="currentColor"/>
              <path fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round"
                    d="M4 16l4.5-4 3 2.5M14 13l2.5-2L20 14"/>
              <path fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" d="M16 16l5 5M21 16l-5 5"/>
            </svg>
            <span class="gv-broken-label">열 수 없는 사진</span>
          </div>
          ${selectMode ? `<div class="gv-check" aria-hidden="true">${selected ? '✓' : ''}</div>` : ''}
        </div>
      `;
    }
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
        ${isVideo ? (p.disconnected
          ? `<div class="gv-duration gv-clip" title="외장하드 분리 — 5초 클립만 재생">CLIP ▶</div>`
          : `<div class="gv-duration">${p.duration ? _fmtDuration(p.duration) + ' ' : ''}▶</div>`) : ''}
        ${isAnim ? `<div class="gv-duration gv-anim">GIF</div>` : ''}
        ${selectMode ? `<div class="gv-check" aria-hidden="true">${selected ? '✓' : ''}</div>` : ''}
      </div>
    `;
  },
};

if (typeof window !== 'undefined' && window.CB_DEBUG) {
  console.log('[cb-share] components/thumb-grid-cell loaded');
}
