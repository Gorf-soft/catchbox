/**
 * components/video-sprite.js — 영상 sprite (다이얼 / 격자 오버레이).
 * INTERFACES.md §9 (sprite count by duration).
 *
 *   0~30s   → 1장
 *   30s~3분 → 2장
 *   3분+    → 4장
 *
 *   const html = videoSprite.render({ token, key, photoPath, duration, idx: 0 });
 */

import { apiClient } from "../core/api-client.js";

function _esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[c]));
}

function _spriteCount(duration) {
  if (!Number.isFinite(duration) || duration <= 30) return 1;
  if (duration <= 180) return 2;
  return 4;
}

export const videoSprite = {
  count: _spriteCount,

  /**
   * @param {{ token, key, photoPath, duration, idx?: number }} props
   * @returns {string} <img> HTML
   */
  render(props) {
    const { token, key, photoPath, duration } = props;
    const idx = Math.max(0, Math.min(_spriteCount(duration) - 1, props.idx || 0));
    const url = apiClient.getVideoSpriteUrl(token, key, photoPath, idx);
    return `<img class="vs-frame" src="${_esc(url)}" loading="lazy" alt="">`;
  },

  /**
   * 다이얼 옆 모든 sprite 를 렌더 (가로 한 줄).
   * @returns {string} HTML
   */
  renderAll(props) {
    const { token, key, photoPath, duration } = props;
    const count = _spriteCount(duration);
    const items = [];
    for (let i = 0; i < count; i++) {
      const url = apiClient.getVideoSpriteUrl(token, key, photoPath, i);
      items.push(`<img class="vs-frame" src="${_esc(url)}" loading="lazy" alt="">`);
    }
    return `<div class="vs-strip" data-count="${count}">${items.join("")}</div>`;
  },
};

if (typeof window !== 'undefined' && window.CB_DEBUG) {
  console.log('[cb-share] components/video-sprite loaded');
}
