/**
 * components/media-player.js — 영상 재생 + 코덱 분기.
 * INTERFACES.md §5, §0-11 (ffmpeg essentials lazy + cache).
 *
 * 사용자 결정:
 *   - HEVC (.mov h265) 자동 → H.264 변환 (Phase D 에서 ffmpeg)
 *   - 변환 안 된 영상 = 인라인 안내 카드 ("처음 재생 시 변환 중…")
 *
 * Phase C 단계:
 *   - <video> 직접 src 부착 (브라우저 native 재생 시도)
 *   - canplay 실패 (error) → fallback 카드
 * Phase D 단계:
 *   - HEVC 감지 → /video/{...} (자동 변환 endpoint)
 *   - sprite preview 호환
 */

import { apiClient } from "../core/api-client.js";

function _esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[c]));
}

export const mediaPlayer = {
  /**
   * @param {HTMLElement} container
   * @param {{ token, key, photo: { path, type, duration?, bytes }, autoplay?: boolean }} props
   */
  mount(container, props) {
    const { token, key, photo, autoplay = false } = props;
    const url = apiClient.getVideoUrl(token, key, photo.path);

    container.innerHTML = `
      <video class="mp-video"
             src="${_esc(url)}"
             ${autoplay ? 'autoplay' : ''}
             controls
             playsinline
             preload="metadata">
      </video>
      <div class="mp-fallback" hidden>
        <div class="mp-fallback-card">
          <div class="mp-fallback-icon">🎬</div>
          <div class="mp-fallback-text">이 영상은 브라우저에서 바로 재생할 수 없어요.</div>
          <div class="mp-fallback-sub">처음 재생 시 PC 가 자동 변환 중… (Phase D)</div>
          <button class="mp-fallback-retry" type="button">다시 시도</button>
        </div>
      </div>
    `;

    const videoEl = container.querySelector(".mp-video");
    const fallback = container.querySelector(".mp-fallback");
    const retry = container.querySelector(".mp-fallback-retry");

    videoEl.addEventListener("error", () => {
      videoEl.hidden = true;
      fallback.hidden = false;
    });

    retry.addEventListener("click", () => {
      fallback.hidden = true;
      videoEl.hidden = false;
      videoEl.load();
    });

    return {
      pause() { try { videoEl.pause(); } catch {} },
      play() { try { videoEl.play(); } catch {} },
      unmount() { try { videoEl.pause(); videoEl.removeAttribute("src"); videoEl.load(); } catch {} container.innerHTML = ""; },
    };
  },
};

if (typeof window !== 'undefined' && window.CB_DEBUG) {
  console.log('[cb-share] components/media-player loaded');
}
