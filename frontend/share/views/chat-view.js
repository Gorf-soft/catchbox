/**
 * views/chat-view.js — v1 로컬 허브 채팅 뷰.
 *
 * 🔴 2026-06-05: _영속 iframe_ 으로 전환 (속도 개선).
 *   기존엔 채팅 메뉴 누를 때마다 iframe 을 _새로 만들어_ /tray-view 를 통째로 재로드 →
 *   매번 느리게 떴음. 이제 iframe 을 _한 번만_ 만들어 hub 위에 고정 호스트(#cbx-chat-host)로
 *   두고 보일 때만 show → 두 번째부터 즉시 표시 (재로드 0, WS·타임라인 유지).
 *
 *   (드롭 100% 를 위한 완전 de-iframe 은 다음 단계 — 채팅 CSS 가 tray-view 인라인에 깊게
 *    얽혀 있어 단계적으로 진행.)
 *
 * 같은 출처(localhost)라 iframe 내부 제어 가능 (tray-view 원본은 안 건드림, 주입만).
 */

let _host = null;
let _iframe = null;

function _hubTheme() {
  return document.body.dataset.hubTheme === "light" ? "light" : "dark";
}
// 채팅 iframe(tray-view) 테마 동기화 — 같은 출처라 내부 <html data-theme> 직접 set.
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
// hub 테마 토글 시 local-shell._applyTheme 가 호출.
window.cbxSyncChatTheme = _applyChatTheme;

// iframe 내부 정리(채팅 페인만 보이게 + 옛 드래그 레이어 숨김) — load 마다 + 재진입 시.
function _tuneIframeDoc() {
  if (!_iframe) return;
  try {
    const doc = _iframe.contentWindow.document;
    if (!doc) return;
    // 채팅 페인 자동 선택 (아직 아니면)
    const chatNav = doc.querySelector('.nav-item[data-pane="chat"]');
    if (chatNav && !chatNav.classList.contains("active")) chatNav.click();
    // tray-view 자체 헤더 + 좌측 nav 숨김 → 채팅만 (hub 사이드바가 네비 담당)
    if (!doc.getElementById("cbx-embed-css")) {
      const st = doc.createElement("style");
      st.id = "cbx-embed-css";
      st.textContent =
        "header.cb-drag-region{display:none!important;}" +
        "nav.side{display:none!important;}" +
        ".body{grid-template-columns:1fr!important;}" +
        ".send-empty-state{display:none!important;}" +
        // 옛 iframe 드래그 레이어 숨김 — 드롭은 hub 단일 오버레이가 전담.
        "#tdrop-hint{display:none!important;}#drop-overlay{display:none!important;}";
      doc.head.appendChild(st);
    }
    _applyChatTheme(_hubTheme());
  } catch (e) { /* 접근 불가 시 사용자가 iframe 내 [채팅] 클릭 */ }
}

// 영속 호스트 + iframe 1회 생성 (lazy — 채팅 처음 열 때).
function _ensureHost() {
  if (_host) return _host;
  const host = document.createElement("div");
  host.id = "cbx-chat-host";
  const iframe = document.createElement("iframe");
  iframe.className = "cv-iframe";
  iframe.title = "채팅";
  iframe.addEventListener("load", _tuneIframeDoc);
  iframe.src = "/tray-view";   // 최초 1회만 로드 — 이후 유지
  host.appendChild(iframe);
  document.body.appendChild(host);
  _host = host;
  _iframe = iframe;
  return host;
}

export const chatView = {
  mount(container) {
    _ensureHost();
    _host.classList.add("show");
    // 뷰 컨테이너는 비워둠 — 채팅은 고정 호스트 오버레이로 표시(재로드 방지).
    if (container) container.innerHTML = "";
    // 재진입 시 채팅 페인/테마 재확정 (이미 로드된 경우).
    _tuneIframeDoc();
  },
  unmount() {
    // iframe 은 _파괴하지 않음_ (재로드 방지) — 호스트만 숨김.
    if (_host) _host.classList.remove("show");
  },
};
