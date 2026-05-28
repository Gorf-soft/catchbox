/**
 * core/auto-hide-controller.js — 풀스크린 UI 자동 숨김 (3초).
 * INTERFACES.md §5.
 *
 * 사용자 터치/마우스 → UI 보임 → 3초 후 자동 숨김.
 * 카톡 웹뷰는 _자체적으로_ 상하단 frame 자동 숨김 → 우리는 헤더/다이얼/소셜 패널만.
 *
 *   const ctrl = autoHideController.attach({
 *     root: containerEl,
 *     onShow: () => containerEl.classList.add('is-ui-visible'),
 *     onHide: () => containerEl.classList.remove('is-ui-visible'),
 *     delay: 3000,
 *   });
 *   ctrl.show(); ctrl.detach();
 */

export const autoHideController = {
  /**
   * @param {{
   *   root: HTMLElement,
   *   onShow: () => void,
   *   onHide: () => void,
   *   delay?: number,
   * }} opts
   */
  attach(opts) {
    const { root, onShow, onHide } = opts;
    const delay = opts.delay || 3000;

    let timer = null;
    let visible = true;

    function show() {
      if (!visible) { visible = true; onShow(); }
      clearTimeout(timer);
      timer = setTimeout(() => {
        visible = false;
        onHide();
      }, delay);
    }

    function hide() {
      clearTimeout(timer);
      visible = false;
      onHide();
    }

    function toggle() {
      if (visible) hide(); else show();
    }

    // 초기 표시
    show();

    // 사용자 입력 → 보이기 (마우스 이동, 터치, 키보드)
    const events = ["pointerdown", "pointermove", "keydown"];
    for (const ev of events) {
      root.addEventListener(ev, show, { passive: true });
    }

    return {
      show, hide, toggle,
      detach() {
        clearTimeout(timer);
        for (const ev of events) {
          root.removeEventListener(ev, show);
        }
      },
    };
  },
};

if (typeof window !== 'undefined' && window.CB_DEBUG) {
  console.log('[cb-share] core/auto-hide-controller loaded');
}
