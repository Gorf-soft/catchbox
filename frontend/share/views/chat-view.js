/**
 * views/chat-view.js — v1 로컬 허브 채팅 뷰.
 *
 * 🔴 영속 iframe (속도) + _준비 전 숨김_ (연결 페인 깜빡임 제거) + 검정 배경 (hub 디자인 일치). 2026-06-05
 *   - iframe 을 _한 번만_ 만들어 고정 호스트(#cbx-chat-host)로 두고 show/hide → 재진입 즉시.
 *   - iframe 은 _로드+채팅 전환 완료까지 visibility:hidden_ → /tray-view 기본 '연결' 페인이
 *     깜빡이지 않고 바로 채팅만 보임.
 *   - embed CSS 로 헤더/좌측 nav + _채팅 외 페인(연결/공유/설정)_ 숨김 + 배경 #000.
 *
 *   (드롭 100% 위한 완전 de-iframe + tray-view 초기화 자체를 채팅만 돌리는 정리는 다음 단계.)
 */

let _host = null;
let _iframe = null;
let _loaded = false;
let _statusTimer = null;

// 🔵 2026-06-08: 우측 레일 폰 연결 상태 — /api/mobile-status (WS 접속 수) 폴링.
//   단일 패널(별도 연결됨 페이지 X). 상태가 바뀔 때만 QR 자동 접기(연결됨)/펼치기(미연결).
async function _pollMobileStatus() {
  if (!_host) return;
  try {
    const r = await fetch("/api/mobile-status", { cache: "no-store" });
    const j = await r.json();
    const on = (j.connected || 0) > 0;
    const dot = _host.querySelector("#cvr-dot");
    const txt = _host.querySelector("#cvr-status-txt");
    const chip = _host.querySelector("#cvr-chip");
    if (dot) dot.classList.toggle("on", on);
    if (chip) chip.classList.toggle("on", on);
    if (txt) txt.textContent = on
      ? (j.device_name ? j.device_name + " 연결됨" : "폰 연결됨")
      : "연결 대기 중";
  } catch (e) { /* 무시 */ }
}

function _hubTheme() {
  return document.body.dataset.hubTheme === "light" ? "light" : "dark";
}
function _applyChatTheme(theme) {
  theme = theme === "light" ? "light" : "dark";
  if (!_iframe) return;
  try {
    const w = _iframe.contentWindow;
    if (!w || !w.document) return;
    const de = w.document.documentElement;
    de.setAttribute("data-theme", theme);
    // 🔴 2026-06-05: 배경/스크롤바를 테마별로 (embed CSS 가 var 사용). 라이트=기본(밝은) 스타일.
    const light = theme === "light";
    de.style.setProperty("--cbx-chat-bg", light ? "#ffffff" : "#000");
    de.style.setProperty("--cbx-chat-sb", light ? "#cbd0d8" : "#2c2c30");
    de.style.setProperty("--cbx-chat-sb-h", light ? "#b3bac4" : "#3c3c42");
    try { w.localStorage.setItem("cb-theme", theme); } catch (_) {}
  } catch (_) { /* 접근 불가(로드 전/교차출처) 무시 */ }
}
window.cbxSyncChatTheme = _applyChatTheme;

// iframe 내부 정리(채팅만 보이게 + 옛 드래그 레이어 숨김 + 검정 배경) → 끝나면 노출.
//   _로드 완료된 뒤_ 에만 호출 (about:blank 단계에서 노출하면 깜빡임 발생).
function _tuneIframeDoc() {
  if (!_iframe) return;
  try {
    const doc = _iframe.contentWindow.document;
    if (!doc) return;
    // 채팅 페인 자동 선택
    const chatNav = doc.querySelector('.nav-item[data-pane="chat"]');
    if (chatNav && !chatNav.classList.contains("active")) chatNav.click();
    if (!doc.getElementById("cbx-embed-css")) {
      const st = doc.createElement("style");
      st.id = "cbx-embed-css";
      st.textContent =
        "header.cb-drag-region{display:none!important;}" +
        "nav.side{display:none!important;}" +
        ".body{grid-template-columns:1fr!important;}" +
        // 🔴 채팅 외 페인(연결/공유/설정) 숨김 → 진입 시 '연결' 페인 깜빡임 제거.
        '.pane:not([data-pane="chat"]){display:none!important;}' +
        // 🔴 2026-06-05: send-empty-state(나와의 채팅 온보딩 카드 + QR) _숨김 해제_ —
        //   빈 채팅(최초 설치/대화 비운 후)에 온보딩+QR(/mobile/chat) 표시. 메시지 있으면
        //   tray-view 의 :has(.chat-row.tl-row) 규칙이 자동 숨김.
        // 옛 iframe 드래그 레이어 숨김 (드롭은 hub 단일 오버레이 전담)
        "#tdrop-hint{display:none!important;}#drop-overlay{display:none!important;}" +
        // 🔵 2026-06-08: 가운데 온보딩 QR 카드 숨김 — 우측 레일이 QR/이용방법 전담(더블 QR 제거).
        ".send-empty-state{display:none!important;}" +
        // 🔴 배경 = 테마 변수 (다크 #000 / 라이트 #fff). _applyChatTheme 가 --cbx-chat-bg 설정.
        'html,body,.window,.body,main,.pane[data-pane="chat"],.chat-layout,.chat-main,.chat-body{background:var(--cbx-chat-bg,#000)!important;}' +
        // 🔴 PC 채팅 미디어 크게 (채팅창이 넓어짐) — 묶음(2~4장)을 낱장과 _같은 폭_ + _세로(3/4)_ 셀로.
        //   옛 320px·4:3(가로) → 세로 스크린샷이 작게 잘리던 문제. 모바일(/mobile/chat)은 별도 페이지라 무관.
        '.pane[data-pane="chat"] .tl-thumb-grid{max-width:460px!important;gap:4px!important;}' +
        '.pane[data-pane="chat"] .tl-thumb-grid .tl-thumb-cell{aspect-ratio:3/4!important;}' +
        '.pane[data-pane="chat"] .tl-thumb-grid.single{max-width:460px!important;}' +
        '.pane[data-pane="chat"] .tl-thumb-grid.single .tl-thumb-cell{aspect-ratio:auto!important;}' +
        '.pane[data-pane="chat"] .tl-bubble:has(.tl-thumb-grid){max-width:480px!important;width:auto!important;}' +
        // 🔴 채팅 사진 = 노 프레임 (액자처럼 사진만 딱). 2026-06-05
        //   다크테마 규칙 ':root[data-theme=dark] .chat-row.right .chat-bubble'(명시도 0,5,0)이
        //   cyan 테두리를 !important 로 박아서, 더 높은 명시도(0,6,0)로 덮어야 함.
        ':root[data-theme="dark"] .chat-row .chat-bubble.tl-bubble:has(.tl-thumb-grid),' +
        '.pane[data-pane="chat"] .chat-row .chat-bubble.tl-bubble:has(.tl-thumb-grid)' +
        '{border:0!important;background:transparent!important;box-shadow:none!important;padding:0!important;}' +
        '.pane[data-pane="chat"] .tl-thumb-grid,.pane[data-pane="chat"] .tl-thumb-cell,.pane[data-pane="chat"] .tl-thumb-cell img,.pane[data-pane="chat"] .tl-thumb-cell video{border:0!important;outline:0!important;}' +
        // 영상 인라인 플레이어 — 첫 프레임 썸네일 + 클릭 재생 (2026-06-05)
        '.pane[data-pane="chat"] .tl-thumb-grid.single .tl-thumb-cell:has(video){aspect-ratio:auto!important;}' +
        '.pane[data-pane="chat"] .tl-thumb-cell video{display:block;width:100%!important;max-width:460px!important;max-height:520px!important;background:#000;border-radius:14px;}' +
        // 🔴 2026-06-12: 채팅 스크롤바 숨김(메신저식) — 우측 레일과 본문 사이 스크롤바 제거.
        //   스크롤 _기능_ 은 유지(휠/드래그), 시각적 막대만 0폭. (옛 10px 검정톤 스타일 폐기.)
        "::-webkit-scrollbar{width:0!important;height:0!important;}" +
        "::-webkit-scrollbar-thumb{background:transparent!important;}" +
        ".chat-body{scrollbar-width:none!important;-ms-overflow-style:none!important;}";
      doc.head.appendChild(st);
    }
    _applyChatTheme(_hubTheme());
  } catch (e) { /* 접근 불가 시 무시 */ }
  // 준비 끝 → iframe 노출 (연결 페인 깜빡임 없이 바로 채팅).
  try { _iframe.style.visibility = "visible"; } catch (_) {}
}

// 영속 호스트 + iframe 1회 생성 (lazy — 채팅 처음 열 때). 로드 완료까지 숨김.
function _ensureHost() {
  if (_host) return _host;
  const host = document.createElement("div");
  host.id = "cbx-chat-host";
  const iframe = document.createElement("iframe");
  iframe.className = "cv-iframe";
  iframe.title = "채팅";
  iframe.style.visibility = "hidden";   // 로드+채팅전환 완료까지 숨김 (연결 페인 안 보이게)
  iframe.addEventListener("load", () => { _loaded = true; _tuneIframeDoc(); });
  iframe.src = "/tray-view";   // 최초 1회만 로드 — 이후 유지
  host.appendChild(iframe);
  // 🔵 2026-06-07: 우측 상시 패널 — 폰 연결 QR(재접속·발견성·넓은 공간 해결) + 사용 예시 + 개인정보.
  //   기록이 쌓여도 QR 입구가 닫히지 않음(폰 창 잃어도 재스캔). 채팅 QR = ?dest=chat (→ /mobile/chat).
  // 🔵 2026-06-08: 우측 상시 패널 — 연결 상태별 분기(PACKET v1).
  //   미연결 = QR 중심 + 튜토리얼 카드 / 연결됨 = 컴팩트 + [폰 다시 연결]로 QR 재노출.
  //   QR 입구는 어느 상태에서도 닫히지 않음(폰 창 잃어도 재접속). 채팅 QR = ?dest=chat.
  const rail = document.createElement("div");
  rail.className = "cv-rail";
  rail.innerHTML =
    // 상태 + 🗑(대화 기록 비우기)
    '<div class="cvr-statusbar">' +
      '<span class="cvr-chip" id="cvr-chip">' +
        '<svg class="cvr-wifi" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M5 12.55a11 11 0 0 1 14.08 0"/><path d="M1.42 9a16 16 0 0 1 21.16 0"/><path d="M8.53 16.11a6 6 0 0 1 6.95 0"/><line x1="12" y1="20" x2="12.01" y2="20"/></svg>' +
        '<span class="cvr-dot" id="cvr-dot"></span>' +
        '<span class="cvr-status-txt" id="cvr-status-txt">연결 대기 중</span>' +
      '</span>' +
      '<button class="cvr-trash" id="cvr-trash" type="button" title="대화 기록 비우기" aria-label="대화 기록 비우기">' +
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polyline points="3 6 5 6 21 6"/><path d="M19 6l-1 14a2 2 0 0 1-2 2H8a2 2 0 0 1-2-2L5 6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/></svg>' +
      '</button>' +
    '</div>' +
    // QR — 항상 노출(접기 없음). 연결돼도 그대로, 배지만 반응.
    '<div class="cvr-qrwrap"><img class="cvr-qr" alt="폰 연결 QR"></div>' +
    // 이용방법 카드 3장 (하단)
    '<div class="cvr-cards">' +
      '<img class="cvr-card cvr-card-dark" src="/assets/chat-steps/step1-connect.png" alt="① 연결" loading="lazy">' +
      '<img class="cvr-card cvr-card-light" src="/assets/chat-steps/step1-connect2.png" alt="① 연결" loading="lazy">' +
      '<img class="cvr-card cvr-card-dark" src="/assets/chat-steps/step2-exchange.png" alt="② 주고받기" loading="lazy">' +
      '<img class="cvr-card cvr-card-light" src="/assets/chat-steps/step2-exchange2.png" alt="② 주고받기" loading="lazy">' +
      '<img class="cvr-card cvr-card-dark" src="/assets/chat-steps/step3-receive.png" alt="③ 바로 받기" loading="lazy">' +
      '<img class="cvr-card cvr-card-light" src="/assets/chat-steps/step3-receive2.png" alt="③ 바로 받기" loading="lazy">' +
    '</div>';
  host.appendChild(rail);
  // QR 이미지 로드 (?dest=chat → /mobile/chat)
  (async () => {
    let src = "/api/mobile/qr-image?dest=chat";
    try {
      const r = await fetch("/api/mobile/qrcode-info?dest=chat", { cache: "no-store" });
      const j = await r.json();
      if (j.qr_image_url) src = j.qr_image_url;
      // 🔴 2026-06-13: 공인 IP면 QR URL에 ?u=토큰 부착 → 외부 채팅 진입엔 외부공유 ON 필요.
      //   OFF면 자동으로 켜준다(공인IP라 안전). 사설/CGNAT는 ?u= 없음 → 같은 Wi-Fi로 되므로 미발동.
      if (j && typeof j.url === "string" && j.url.includes("?u=")) {
        try {
          const es = await fetch("/api/system/external-share/status", { cache: "no-store" }).then(x => x.json());
          if (es && es.enabled === false) {
            const v = await fetch("/api/system/external-share/verify", { method: "POST" }).then(x => x.json());
            if (v && v.reachable && window.cbxToast) window.cbxToast("폰 전송을 위해 외부 연결을 켰어요");
          }
        } catch (_) {}
      }
    } catch (e) { /* 폴백 src 사용 */ }
    const img = rail.querySelector(".cvr-qr");
    if (img) img.src = src;
  })();
  // 🗑 대화 기록 비우기 — 실제 파일 보존, timeline 만 비움. WS 가 iframe DOM 자동 정리.
  rail.querySelector("#cvr-trash").addEventListener("click", async () => {
    if (!window.confirm("대화 기록을 전부 지울까요?\n\n실제 파일은 보존됩니다 — 채팅 표시만 비워집니다.")) return;
    try { await fetch("/api/catchlink/clear", { method: "POST" }); } catch (e) {}
  });
  document.body.appendChild(host);
  _host = host;
  _iframe = iframe;
  return host;
}

export const chatView = {
  mount(container) {
    _ensureHost();
    _host.classList.add("show");
    if (container) container.innerHTML = "";   // 뷰 컨테이너는 비움 (채팅은 고정 호스트 오버레이)
    // 이미 로드됐으면 재진입 — 채팅 페인/테마 재확정 + 노출. (미로드면 load 핸들러가 처리)
    if (_loaded) _tuneIframeDoc();
    // 우측 레일 연결 상태 폴링 시작
    _pollMobileStatus();
    if (!_statusTimer) _statusTimer = setInterval(_pollMobileStatus, 4000);
  },
  unmount() {
    // iframe 은 _파괴하지 않음_ (재로드 방지) — 호스트만 숨김.
    if (_host) _host.classList.remove("show");
    if (_statusTimer) { clearInterval(_statusTimer); _statusTimer = null; }
  },
};
