/**
 * views/grid-view.js
 * Phase B stub. Phase C-2 에서 구현.
 * INTERFACES.md §5 참고.
 */

export const gridView = {
  _phase: 'B-stub',
  mount(container, state) {
    container.innerHTML = '<div class="placeholder">grid-view (Phase C 에서 구현)</div>';
  },
  unmount() {},
};

if (typeof window !== 'undefined' && window.CB_DEBUG) {
  console.log('[cb-share] views/grid-view loaded');
}
