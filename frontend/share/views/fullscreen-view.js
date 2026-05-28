/**
 * views/fullscreen-view.js
 * Phase B stub. Phase C-3 에서 구현.
 * INTERFACES.md §5 참고.
 */

export const fullscreenView = {
  _phase: 'B-stub',
  mount(container, state) {
    container.innerHTML = '<div class="placeholder">fullscreen-view (Phase C 에서 구현)</div>';
  },
  unmount() {},
};

if (typeof window !== 'undefined' && window.CB_DEBUG) {
  console.log('[cb-share] views/fullscreen-view loaded');
}
