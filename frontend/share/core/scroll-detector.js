/**
 * core/scroll-detector.js — 스크롤 방향 감지 + state.scrollDirection 갱신.
 * INTERFACES.md §5.
 *
 * 사용처: floating-menu, auto-hide-controller, grid-view.
 * grid-view 가 자체 핸들러로 구현하지만 cover/fullscreen 등 다른 뷰에서 재사용용.
 *
 *   const off = scrollDetector.attach(window, state, { threshold: 2 });
 *   ... off(); // detach
 */

export const scrollDetector = {
  /**
   * @param {Window|HTMLElement} target — 스크롤 컨테이너
   * @param {{ get: Function, set: Function }} state — stateStore
   * @param {{ threshold?: number; minTop?: number }} [opts]
   * @returns {() => void} detach
   */
  attach(target, state, opts = {}) {
    const threshold = Number.isFinite(opts.threshold) ? opts.threshold : 2;
    let lastTop = 0;

    const onScroll = (e) => {
      const el = (target === window || target === document)
        ? (document.scrollingElement || document.documentElement)
        : target;
      const top = el.scrollTop || 0;
      let dir = state.get("scrollDirection") || "idle";
      if (top > lastTop + threshold) dir = "down";
      else if (top < lastTop - threshold) dir = "up";
      lastTop = top;
      if (dir !== state.get("scrollDirection")) {
        state.set({ scrollDirection: dir });
      }
    };

    target.addEventListener("scroll", onScroll, { passive: true });
    return () => target.removeEventListener("scroll", onScroll);
  },
};

if (typeof window !== 'undefined' && window.CB_DEBUG) {
  console.log('[cb-share] core/scroll-detector loaded');
}
