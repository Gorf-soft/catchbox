/**
 * core/view-router.js — cover / grid / fullscreen 전환 컨트롤러.
 * INTERFACES.md §5 참고.
 */

import { stateStore } from "./state-store.js";

let _currentMount = null;
let _container = null;
let _switchSeq = 0;   // 🔴 2026-06-18 전환 세대 — 동시 switch(빠른 메뉴 클릭) 레이스 방지.

export const viewRouter = {
  init(containerEl) {
    _container = containerEl;
  },

  /** 진입 시 첫 뷰 — 격자 (구글 포토식, cover gate 폐기 2026-05-29) */
  decideInitial(meta) {
    return "grid";
  },

  async switch(viewName, params = {}) {
    if (!_container) return;
    // 🔴 2026-06-18 전환 세대 — 이 switch 호출의 토큰. await import 사이 _더 최신_ switch 가
    //   시작되면(빠른 메뉴 클릭) 이 호출은 mount 를 _포기_ → grid/doclist 가 서로 컨테이너를
    //   덮어쓰던 '문서 눌렀는데 사진 그리드' '진입 중 튕김' 레이스 해결.
    const mySeq = ++_switchSeq;
    // unmount 현재
    if (_currentMount && _currentMount.unmount) {
      try { _currentMount.unmount(); } catch {}
    }
    // 🔴 메뉴 전환 = 검정 화면 대신 스피너 (fresh build 라 매 전환마다 빈 화면 노출).
    //   각 뷰의 mount 가 container.innerHTML 을 채우면 자동으로 교체됨. (2026-06-10)
    _container.innerHTML = `<div class="cb-loading-overlay"><div class="cb-spinner"></div></div>`;

    // dynamic import (코드 분할)
    let viewModule;
    if (viewName === "cover") {
      ({ coverView: viewModule } = await import("../views/cover-view.js"));
    } else if (viewName === "grid") {
      ({ gridView: viewModule } = await import("../views/grid-view.js"));
    } else if (viewName === "fullscreen") {
      ({ fullscreenView: viewModule } = await import("../views/fullscreen-view.js"));
    } else if (viewName === "chat") {
      ({ chatView: viewModule } = await import("../views/chat-view.js"));
    } else if (viewName === "box") {
      ({ boxView: viewModule } = await import("../views/box-view.js"));
    } else if (viewName === "doclist") {
      ({ docListView: viewModule } = await import("../views/doc-list-view.js"));
    } else if (viewName === "musiclib") {
      ({ musicLibraryView: viewModule } = await import("../views/music-library-view.js"));
    } else if (viewName === "trash") {
      ({ trashView: viewModule } = await import("../views/trash-view.js"));
    } else if (viewName === "sharebox") {
      ({ shareBoxView: viewModule } = await import("../views/sharebox-view.js"));
    } else if (viewName === "places") {
      ({ placesView: viewModule } = await import("../views/places-view.js"));
    } else if (viewName === "import") {
      ({ importView: viewModule } = await import("../views/import-view.js"));
    } else if (viewName === "settings") {
      ({ settingsView: viewModule } = await import("../views/settings-view.js"));
    } else {
      _container.innerHTML = `<div class="placeholder">알 수 없는 뷰: ${viewName}</div>`;
      return;
    }

    // 🔴 import 대기 동안 더 최신 switch 가 시작됐으면 이 mount 폐기(컨테이너 덮어쓰기 방지).
    if (mySeq !== _switchSeq) return;

    stateStore.set({ view: viewName });
    try { window.__cbxHubView = viewName; } catch (_) {}   // pywebview drop 핸들러가 뷰별 분기에 사용
    _currentMount = viewModule;
    if (viewModule.mount) {
      viewModule.mount(_container, stateStore, params);
    }
  },
};
