/**
 * components/dial-strip.js — 다이얼 스크럽 (모바일 하단 가로 / PC 우측 세로).
 * INTERFACES.md §5, §9.
 *
 * 사용자 결정 (2026-05-28):
 *   - 모바일 = 하단 가로 드래그 (가로 스크럽)
 *   - PC     = 우측 세로 (세로 스크럽)
 *   - 양방향 동기화: photo-strip ↔ dial-strip
 *   - 현재 위치 = 노란 테두리
 *   - 다이얼 미니 썸네일 = 100×60 px
 *
 * 구조:
 *   .ds-rail (가로 or 세로)
 *     ├ .ds-thumb (data-idx=N)
 *     │   └ img
 *
 * 외부:
 *   const dial = dialStrip.mount(rootEl, { token, key, photos, orientation });
 *   dial.setActive(idx);
 *   dial.unmount();
 *
 * 양방향 동기화: dial 클릭/드래그 → onIdxChange(idx) → photo-strip.goTo(idx).
 *               photo-strip idx 변경 → dial.setActive(idx).
 */

import { apiClient } from "../core/api-client.js";

function _esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[c]));
}

export const dialStrip = {
  /**
   * @param {HTMLElement} container
   * @param {{
   *   token: string, key: string,
   *   photos: Array,
   *   orientation: 'horizontal'|'vertical',
   *   onIdxChange?: (idx: number) => void,
   *   startIdx?: number,
   * }} props
   */
  mount(container, props) {
    const { token, key, photos, orientation, onIdxChange, startIdx = 0 } = props;
    const cls = orientation === "vertical" ? "ds-vertical" : "ds-horizontal";

    container.innerHTML = `
      <div class="ds-rail ${cls}">
        ${photos.map((p, i) => `
          <button class="ds-thumb ${i === startIdx ? 'is-active' : ''}"
                  data-idx="${i}"
                  aria-label="${i + 1}/${photos.length}">
            <img src="${_esc(apiClient.getThumbUrl(token, key, p.path, 400))}" alt="" draggable="false">
          </button>
        `).join("")}
      </div>
    `;

    const rail = container.querySelector(".ds-rail");
    let activeIdx = startIdx;

    function setActive(idx) {
      if (idx === activeIdx) return;
      const cur = rail.querySelector(".ds-thumb.is-active");
      if (cur) cur.classList.remove("is-active");
      const next = rail.querySelector(`.ds-thumb[data-idx="${idx}"]`);
      if (next) {
        next.classList.add("is-active");
        // 다이얼 자동 스크롤 (현재 thumb 가 보이게)
        next.scrollIntoView({
          behavior: "smooth",
          block: orientation === "vertical" ? "center" : "nearest",
          inline: orientation === "horizontal" ? "center" : "nearest",
        });
      }
      activeIdx = idx;
    }

    // 클릭 → idx 변경
    rail.addEventListener("click", (e) => {
      const t = e.target.closest(".ds-thumb");
      if (!t) return;
      const idx = Number(t.dataset.idx);
      if (Number.isFinite(idx) && onIdxChange) onIdxChange(idx);
    });

    // 드래그 스크럽 — 손가락/마우스가 통과한 thumb 의 idx 로 즉시 이동
    let isDragging = false;
    let lastIdx = -1;
    function pickIdxAt(x, y) {
      const el = document.elementFromPoint(x, y);
      if (!el) return -1;
      const thumb = el.closest(".ds-thumb");
      if (!thumb || !rail.contains(thumb)) return -1;
      return Number(thumb.dataset.idx);
    }
    rail.addEventListener("pointerdown", (e) => {
      isDragging = true;
      lastIdx = activeIdx;
      try { rail.setPointerCapture(e.pointerId); } catch {}
    });
    rail.addEventListener("pointermove", (e) => {
      if (!isDragging) return;
      const idx = pickIdxAt(e.clientX, e.clientY);
      if (idx >= 0 && idx !== lastIdx) {
        lastIdx = idx;
        if (onIdxChange) onIdxChange(idx);
      }
    });
    const stopDrag = (e) => {
      isDragging = false;
      try { rail.releasePointerCapture(e.pointerId); } catch {}
    };
    rail.addEventListener("pointerup", stopDrag);
    rail.addEventListener("pointercancel", stopDrag);

    // 초기 active 스크롤
    requestAnimationFrame(() => setActive(startIdx));

    return {
      setActive,
      unmount() { container.innerHTML = ""; },
    };
  },
};

if (typeof window !== 'undefined' && window.CB_DEBUG) {
  console.log('[cb-share] components/dial-strip loaded');
}
