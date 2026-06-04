/**
 * views/chat-view.js — v1 로컬 허브 채팅 뷰 (Phase D-2e).
 *
 * 🔴 재구현 0 — 기존에 완성된 채팅(/tray-view: 입력·사진·라이트박스·실시간 전부 동작)을
 *    hub 콘텐츠 영역에 iframe 으로 _그대로_ 띄운다. (사용자: "이 화면을 갖다 넣어")
 *    같은 출처(localhost)라 로드 후 채팅 페인 nav 를 자동 클릭 → 바로 채팅으로 진입.
 *
 * D-2e-1 = 임베드 성공까지. (이후 tray-view nav 정리 등은 다음 단계)
 */

let _mounted = null;
let _iframe = null;

// 현재 hub 테마 ('dark'|'light') — local-shell 이 body.dataset.hubTheme 으로 관리.
function _hubTheme() {
  return document.body.dataset.hubTheme === "light" ? "light" : "dark";
}
// 채팅 iframe(tray-view) 테마 동기화 — 같은 출처라 내부 <html data-theme> 직접 set.
//   tray-view 는 :root[data-theme] + localStorage 'cb-theme' 로 다크/라이트 swap.
function _applyChatTheme(theme) {
  theme = theme === "light" ? "light" : "dark";
  if (!_iframe) return;
  try {
    const w = _iframe.contentWindow;
    if (!w || !w.document) return;
    w.document.documentElement.setAttribute("data-theme", theme);
    try { w.localStorage.setItem("cb-theme", theme); } catch (_) {}
  } catch (_) { /* 접근 불가(로드 전/교차출처) 무시 */ }
}
// hub 테마 토글 시 local-shell._applyTheme 가 호출 (iframe 마운트 중에만 효과).
window.cbxSyncChatTheme = _applyChatTheme;

export const chatView = {
  mount(container, state, params = {}) {
    _mounted = container;
    const iframe = document.createElement("iframe");
    _iframe = iframe;
    iframe.className = "cv-iframe";
    iframe.src = "/tray-view";
    iframe.title = "채팅";
    iframe.addEventListener("load", () => {
      // 같은 출처 → iframe 내부 제어 (tray-view 원본은 안 건드림, 주입만)
      try {
        const doc = iframe.contentWindow.document;
        // 1) 채팅 페인 자동 선택
        const chatNav = doc.querySelector('.nav-item[data-pane="chat"]');
        if (chatNav) chatNav.click();
        // 2) tray-view 자체 헤더 + 좌측 nav 숨김 → 채팅만 (hub 사이드바가 네비 담당)
        if (!doc.getElementById("cbx-embed-css")) {
          const st = doc.createElement("style");
          st.id = "cbx-embed-css";
          st.textContent =
            "header.cb-drag-region{display:none!important;}" +
            "nav.side{display:none!important;}" +
            // .body 는 grid (nav폭 + 1fr). nav 숨기면 main 이 좁은 첫칸으로 감 → 1칸으로.
            ".body{grid-template-columns:1fr!important;}" +
            // 진입 시 온보딩 카드(나와의 채팅+QR) 깜빡임 제거 (사용자 요청 2026-06-01).
            ".send-empty-state{display:none!important;}" +
            // 🔴 2026-06-05: 옛 iframe 드래그 레이어 숨김 — 드롭은 hub 단일 오버레이가 전담
            //   (iframe 은 드래그 중 pointer-events:none 로 투명화됨). 레이스/유실 원인 제거.
            "#tdrop-hint{display:none!important;}#drop-overlay{display:none!important;}";
          doc.head.appendChild(st);
        }
        // 3) hub 테마(다크/라이트)와 동기화
        _applyChatTheme(_hubTheme());
      } catch (e) { /* 접근 불가 시 사용자가 iframe 내 [채팅] 클릭 */ }
    });
    container.innerHTML = "";
    container.appendChild(iframe);
  },

  unmount() {
    if (_mounted) { _mounted.innerHTML = ""; _mounted = null; }
    _iframe = null;
  },
};
