/**
 * components/photo-strip.js — 풀스크린 가로 스와이프 (CSS scroll-snap).
 * INTERFACES.md §5.
 *
 * 구조:
 *   .ps-strip (scroll-snap-type: x mandatory)
 *     ├ .ps-slide (snap-align: center) × N
 *     │   └ <img|video>
 *
 * IntersectionObserver 로 현재 슬라이드 감지 → state.currentPhotoIdx.
 * scroll-snap 이 native 스와이프 처리 → JS 0 (성능 최고).
 *
 * pinch-zoom 은 slide 내부 <img> 에 attach. 줌 상태일 때 strip 의 scroll-snap 비활성화
 * (overflow-x: hidden 토글) — 줌 pan 과 strip 스와이프 충돌 방지.
 */

import { apiClient } from "../core/api-client.js";

function _esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[c]));
}

function _slideHtml(token, key, p, idx) {
  const isVideo = p.type === "video";
  const url = isVideo
    ? apiClient.getVideoUrl(token, key, p.path)
    : apiClient.getPhotoUrl(token, key, p.path);
  return `
    <div class="ps-slide" data-idx="${idx}" data-photo-id="${_esc(p.id)}" data-type="${_esc(p.type)}">
      <div class="ps-media-wrap">
        ${isVideo
          ? `<video class="ps-media" src="${_esc(url)}" controls preload="metadata" playsinline></video>`
          : `<img    class="ps-media" src="${_esc(url)}" alt="" draggable="false">`
        }
      </div>
    </div>
  `;
}

export const photoStrip = {
  /**
   * @param {HTMLElement} container
   * @param {{
   *   token: string,
   *   key: string,
   *   photos: Array,
   *   startIdx?: number,
   *   onIdxChange?: (idx: number) => void,
   * }} props
   */
  mount(container, props) {
    const { token, key, photos, startIdx = 0, onIdxChange } = props;
    container.innerHTML = `
      <div class="ps-strip">
        ${photos.map((p, i) => _slideHtml(token, key, p, i)).join("")}
      </div>
    `;
    const strip = container.querySelector(".ps-strip");

    // 첫 슬라이드로 즉시 이동
    requestAnimationFrame(() => {
      const slide = strip.querySelector(`.ps-slide[data-idx="${startIdx}"]`);
      if (slide) {
        strip.scrollLeft = slide.offsetLeft;
      }
    });

    // IntersectionObserver — 현재 슬라이드 감지
    let observer = null;
    if (typeof IntersectionObserver !== "undefined") {
      observer = new IntersectionObserver((entries) => {
        // 가장 가시 비율 높은 슬라이드를 current 로 결정
        let best = null;
        for (const e of entries) {
          if (!best || e.intersectionRatio > best.intersectionRatio) best = e;
        }
        if (best && best.intersectionRatio > 0.5) {
          const idx = Number(best.target.dataset.idx);
          if (Number.isFinite(idx) && onIdxChange) onIdxChange(idx);
        }
      }, { root: strip, threshold: [0.5, 0.9, 1.0] });

      strip.querySelectorAll(".ps-slide").forEach(s => observer.observe(s));
    }

    return {
      goTo(idx) {
        const slide = strip.querySelector(`.ps-slide[data-idx="${idx}"]`);
        if (slide) {
          strip.scrollTo({ left: slide.offsetLeft, behavior: "smooth" });
        }
      },
      setZoomLock(locked) {
        // 줌 상태에서 scroll-snap 비활성화 (pan 충돌 방지)
        strip.style.overflowX = locked ? "hidden" : "";
        strip.style.scrollSnapType = locked ? "none" : "";
      },
      unmount() {
        if (observer) observer.disconnect();
        container.innerHTML = "";
      },
      getStrip() { return strip; },
    };
  },
};

if (typeof window !== 'undefined' && window.CB_DEBUG) {
  console.log('[cb-share] components/photo-strip loaded');
}
