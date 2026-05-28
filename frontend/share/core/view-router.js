/**
 * core/view-router.js — cover / grid / fullscreen 전환 컨트롤러.
 * INTERFACES.md §5 참고.
 */

import { stateStore } from "./state-store.js";

let _currentMount = null;
let _container = null;

export const viewRouter = {
  init(containerEl) {
    _container = containerEl;
  },

  /** type 감지 → 기본 뷰 (사용자 결정: 사진/혼합 → cover, 영상/파일 → files-like) */
  decideInitial(meta) {
    // 표지 진입을 기본으로 (구글 포토식)
    return "cover";
  },

  async switch(viewName, params = {}) {
    if (!_container) return;
    // unmount 현재
    if (_currentMount && _currentMount.unmount) {
      try { _currentMount.unmount(); } catch {}
    }
    _container.innerHTML = "";

    // dynamic import (코드 분할)
    let viewModule;
    if (viewName === "cover") {
      ({ coverView: viewModule } = await import("../views/cover-view.js"));
    } else if (viewName === "grid") {
      ({ gridView: viewModule } = await import("../views/grid-view.js"));
    } else if (viewName === "fullscreen") {
      ({ fullscreenView: viewModule } = await import("../views/fullscreen-view.js"));
    } else {
      _container.innerHTML = `<div class="placeholder">알 수 없는 뷰: ${viewName}</div>`;
      return;
    }

    stateStore.set({ view: viewName });
    _currentMount = viewModule;
    if (viewModule.mount) {
      viewModule.mount(_container, stateStore, params);
    }
  },
};
