/**
 * core/local-shell.js — v1 로컬 허브 사이드바 셸 (Phase D-2a).
 *
 * PC hub(/main) 전용 무채색 사이드바. 게스트 공유엔 안 뜸 (로컬 모드에서만 설치).
 * 디자인: 2026-06-01 범위 재정의 — System Blue 아님, 무채색 content-first.
 *   다크=흰 포인트 / 라이트=검정 포인트, 이모지 회색조, 버튼 안 튐 (구글포토 톤).
 *
 * D-2a 범위:
 *   - 사이드바 골격 (7 고정 메뉴 _항상 노출_ = 절대규칙) + 하단 유틸(가져오기/채팅)
 *   - 접기(collapse) + 테마(다크/라이트) 구조 — localStorage 영속 (원래 D-5, 골격에 미리 박음)
 *   - 📷🎬🎵📄 매체 4메뉴 → setLocalFilter + viewRouter.switch("grid") _실작동_
 *   - ⭐📦🗑·가져오기·채팅 = 보이되 "다음 단계" 토스트 (가짜 동작 X — 절대규칙대로 노출만)
 */

import { apiClient }     from "./api-client.js";
import { stateStore }    from "./state-store.js";
import { viewRouter }    from "./view-router.js";
import { setLocalFilter, getLocalFilter } from "./local-adapter.js";
import { shareCart }     from "./share-cart.js";

const COLLAPSE_KEY = "cbx_hub_collapsed";
const THEME_KEY    = "cbx_hub_theme";   // 'dark' | 'light'

// 매체 4메뉴(실작동) + 구분선 + 즐겨찾기/내박스/삭제함(다음 단계)
const ITEMS = [
  // 🕘최근 = 올린 순(added) — 타임라인(촬영일순) 도입 후에도 업로드 확인용. 상단 고정.
  { id: "recent", ico: "🕘", label: "최근",  filter: { type: "media", view: "recent" } },
  { id: "photo", ico: "📷", label: "사진",     type: "media" },   // 사진+영상 (구글포토식)
  { id: "video", ico: "🎬", label: "영상",     type: "video" },   // 영상만
  { id: "audio", ico: "🎵", label: "음악",     type: "audio", list: true },
  { id: "doc",   ico: "📄", label: "문서",     type: "doc",   list: true },
  { divider: true },
  { id: "fav",      ico: "⭐", label: "즐겨찾기", filter: { favorite: true } },
  { id: "box",      ico: "📦", label: "내 박스",   view: "box" },
  { id: "sharebox", ico: "🔗", label: "공유박스",  view: "sharebox" },
  { id: "trash",    ico: "🗑", label: "삭제함",    filter: { view: "trash" } },
];
// 하단 유틸 (다음 단계 — D-2d/D-2e 에서 배선)
const BOTTOM = [
  { id: "import", ico: "＋", label: "가져오기", soon: true },
  { id: "chat",   ico: "💬", label: "채팅",     view: "chat" },
];

let _installed = false;

function _toast(msg) {
  let t = document.getElementById("cbx-toast");
  if (!t) { t = document.createElement("div"); t.id = "cbx-toast"; document.body.appendChild(t); }
  t.textContent = msg;
  t.classList.add("show");
  clearTimeout(t._timer);
  t._timer = setTimeout(() => t.classList.remove("show"), 1700);
}

// ── 선택 액션 바 (하단 플로팅, 선택한 게 있을 때만) — 2026-06-02 선택(중립) 모델 ──
//   ➤담기 → 중립 "선택". 선택한 묶음에 여러 동사: 공유박스 만들기(주) | 다운로드 · 삭제함(약/확인).
//   구글포토식 — 선택은 중립, 목적지(공유/다운/삭제)는 그 다음. 그리드 셀 인터랙션은 그대로.
function _installShareCartBar() {
  let bar = document.getElementById("cbx-cart-bar");
  if (!bar) {
    bar = document.createElement("div");
    bar.id = "cbx-cart-bar";
    bar.innerHTML =
      `<span class="cbx-cart-count">✓ <b>0</b>개 선택</span>` +
      `<div class="cbx-cart-acts">` +
        `<button class="cbx-cart-clear" type="button">선택 해제</button>` +
        `<button class="cbx-cart-make" type="button">공유박스 만들기</button>` +
        `<span class="cbx-cart-sep" aria-hidden="true"></span>` +
        `<button class="cbx-cart-icon cbx-cart-fav" type="button" aria-label="즐겨찾기에 추가" title="즐겨찾기에 추가">⭐</button>` +
        `<button class="cbx-cart-icon cbx-cart-download" type="button" aria-label="다운로드 폴더로 저장" title="다운로드 폴더로 저장">⬇</button>` +
        `<button class="cbx-cart-icon cbx-cart-trash" type="button" aria-label="삭제함으로 이동" title="삭제함으로 이동">🗑</button>` +
      `</div>`;
    document.body.appendChild(bar);
    bar.querySelector(".cbx-cart-clear").addEventListener("click", () => shareCart.clear());
    bar.querySelector(".cbx-cart-make").addEventListener("click", _openShareCreate);
    bar.querySelector(".cbx-cart-fav").addEventListener("click", _bulkFavorite);
    bar.querySelector(".cbx-cart-download").addEventListener("click", _openDownloadDialog);
    bar.querySelector(".cbx-cart-trash").addEventListener("click", _bulkTrash);
  }
  const countEl = bar.querySelector(".cbx-cart-count b");
  shareCart.subscribe((ids, mode) => {
    if (countEl) countEl.textContent = ids.length;
    bar.classList.toggle("show", ids.length > 0);
    // 선택 모드 = body 클래스 (격자 셀 전체 클릭 토글 커서). grid-view 가 클릭 처리.
    document.body.classList.toggle("cbx-cart-mode", !!mode);
  });
  // Esc = 선택 모드 해제 (선택 자체는 유지 → 사진 다시 열어볼 수 있음). 모달 열렸을 땐 모달이 먼저.
  if (!window._cbxCartEsc) {
    window._cbxCartEsc = (e) => {
      if (e.key === "Escape" && shareCart.mode()
          && !document.getElementById("cbx-share-modal")
          && !document.getElementById("cbx-confirm-modal")) {
        shareCart.setMode(false);
      }
    };
    window.addEventListener("keydown", window._cbxCartEsc);
  }
}

function _escHtml(s) {
  return String(s).replace(/[&<>"]/g, c => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]));
}

// ⬇ 다운로드 = 저장 위치 먼저 묻기 (기본 다운로드 폴더 / 폴더 선택). 하이브리드.
function _openDownloadDialog() {
  const ids = shareCart.ids();
  if (!ids.length) { _toast("먼저 선택하세요"); return; }
  document.getElementById("cbx-confirm-modal")?.remove();
  const m = document.createElement("div");
  m.id = "cbx-confirm-modal";
  m.innerHTML =
    `<div class="cbx-sm-card">` +
      `<div class="cbx-sm-title">${ids.length}개 다운로드</div>` +
      `<div class="cbx-sm-sub">어디에 저장할까요?</div>` +
      `<div class="cbx-dl-acts">` +
        `<button class="cbx-sm-ok cbx-dl-default" type="button">다운로드 폴더에 저장</button>` +
        `<button class="cbx-dl-pick" type="button">폴더 선택…</button>` +
      `</div>` +
      `<div class="cbx-sm-acts"><button class="cbx-sm-cancel cbx-dl-cancel" type="button">취소</button></div>` +
    `</div>`;
  document.body.appendChild(m);
  const close = () => { m.remove(); document.removeEventListener("keydown", onKey, true); };
  function onKey(e) { if (e.key === "Escape") close(); }
  document.addEventListener("keydown", onKey, true);
  m.addEventListener("click", (e) => { if (e.target === m) close(); });
  m.querySelector(".cbx-dl-cancel").addEventListener("click", close);
  m.querySelector(".cbx-dl-default").addEventListener("click", () => { close(); _runBulkDownload(ids, null); });
  m.querySelector(".cbx-dl-pick").addEventListener("click", async () => {
    let path = null;
    try {
      if (window.pywebview && window.pywebview.api && window.pywebview.api.pick_folder) {
        path = await window.pywebview.api.pick_folder("저장할 폴더 선택");
      }
    } catch (e) { console.warn("[dl] pick_folder failed", e); }
    if (!path) return;          // 폴더 선택 취소 → 대화창 유지
    close();
    _runBulkDownload(ids, path);
  });
}

async function _runBulkDownload(ids, dest) {
  _toast(`다운로드 중… (${ids.length}개)`);
  let r;
  try { r = await apiClient.bulkDownload(ids, dest); }
  catch (e) { console.warn("[dl] bulkDownload throw", e); _toast("다운로드 실패"); return; }
  if (!r || !r.ok) { _toast("다운로드 실패"); return; }
  _downloadDoneDialog(r);
}

// 저장 완료 안내 (삭제처럼 명확한 창) + [폴더 열기].
function _downloadDoneDialog(r) {
  const dest = r.dest || "";
  const folderName = (dest.split(/[\\/]/).filter(Boolean).pop()) || "다운로드 폴더";
  const failMsg = r.failed ? ` (${r.failed}개는 저장 못 함)` : "";
  document.getElementById("cbx-confirm-modal")?.remove();
  const m = document.createElement("div");
  m.id = "cbx-confirm-modal";
  m.innerHTML =
    `<div class="cbx-sm-card">` +
      `<div class="cbx-sm-title">저장 완료</div>` +
      `<div class="cbx-sm-sub"><b>${_escHtml(folderName)}</b> 폴더에 ${r.count}개를 저장했어요${failMsg}.</div>` +
      `<div class="cbx-sm-acts">` +
        `<button class="cbx-sm-cancel cbx-done-close" type="button">확인</button>` +
        `<button class="cbx-sm-ok cbx-done-open" type="button">폴더 열기</button>` +
      `</div>` +
    `</div>`;
  document.body.appendChild(m);
  const close = () => m.remove();
  m.addEventListener("click", (e) => { if (e.target === m) close(); });
  m.querySelector(".cbx-done-close").addEventListener("click", close);
  m.querySelector(".cbx-done-open").addEventListener("click", () => {
    close();
    try { if (apiClient.openFolder && r.dest) apiClient.openFolder(r.dest); } catch (_) {}
  });
}

// 선택분 일괄 즐겨찾기 추가 — 흰 별 즉시 표시(리로드 없이, 선택은 유지).
async function _bulkFavorite() {
  const ids = shareCart.ids();
  if (!ids.length) { _toast("먼저 선택하세요"); return; }
  try {
    const r = await apiClient.bulkSetFavorite(ids, true);
    const n = (r && r.count) || 0;
    const idset = new Set(ids.map(String));
    (window._gridState || []).forEach(p => { if (idset.has(String(p.id))) p.isFavorite = true; });
    document.querySelectorAll(".gv-cell").forEach(el => {
      if (idset.has(String(el.dataset.photoId)) && !el.querySelector(".gv-fav-star")) {
        const star = document.createElement("div");
        star.className = "gv-fav-star"; star.textContent = "★";
        el.appendChild(star);
      }
    });
    _toast(`⭐ 즐겨찾기에 추가 · ${n}개`);
  } catch (e) { console.warn("[bulk-fav]", e); _toast("즐겨찾기 실패"); }
}

// 선택분 일괄 삭제함 이동 — 🔴 반드시 확인창(오발 방지). 30일 복구 가능.
function _bulkTrash() {
  const ids = shareCart.ids();
  if (!ids.length) { _toast("먼저 선택하세요"); return; }
  _confirmDialog({
    title: "삭제함으로 옮길까요?",
    body: `${ids.length}개를 삭제함으로 이동합니다.<br>30일간 보관되며 언제든 복구할 수 있어요.`,
    okLabel: "삭제함으로 이동",
    danger: true,
    onOk: async () => {
      try {
        const r = await apiClient.bulkSetHidden(ids, true);
        const n = (r && r.count) || 0;
        shareCart.clear();
        _toast(`삭제함으로 옮겼어요 · ${n}개 (30일 보관)`);
        // 현재 뷰 새로고침 → 삭제된 항목 사라짐 (fullscreen 이면 격자로).
        const cur = stateStore.get("view");
        viewRouter.switch(cur && cur !== "fullscreen" ? cur : "grid");
      } catch (e) { _toast("삭제 실패"); }
    },
  });
}

// 공용 확인창 — danger=true 면 빨강 확인 버튼. Enter 로 확정 안 함(오발 방지), Esc=취소.
function _confirmDialog({ title, body, okLabel = "확인", danger = false, onOk }) {
  document.getElementById("cbx-confirm-modal")?.remove();
  const m = document.createElement("div");
  m.id = "cbx-confirm-modal";
  m.innerHTML =
    `<div class="cbx-sm-card">` +
      `<div class="cbx-sm-title">${title}</div>` +
      `<div class="cbx-sm-sub">${body}</div>` +
      `<div class="cbx-sm-acts">` +
        `<button class="cbx-sm-cancel" type="button">취소</button>` +
        `<button class="cbx-sm-ok${danger ? " cbx-sm-danger" : ""}" type="button">${okLabel}</button>` +
      `</div>` +
    `</div>`;
  document.body.appendChild(m);
  const close = () => { m.remove(); document.removeEventListener("keydown", onKey, true); };
  function onKey(e) { if (e.key === "Escape") close(); }   // Enter 미바인딩 = 오발 방지
  m.addEventListener("click", (e) => { if (e.target === m) close(); });
  m.querySelector(".cbx-sm-cancel").addEventListener("click", close);
  m.querySelector(".cbx-sm-ok").addEventListener("click", () => { close(); try { onOk && onOk(); } catch (_) {} });
  document.addEventListener("keydown", onKey, true);
}

// 공유박스 만들기 모달 (담은 묶음 → 이름 → /main/share/create)
function _openShareCreate() {
  const ids = shareCart.ids();
  if (!ids.length) { _toast("먼저 담아주세요"); return; }
  document.getElementById("cbx-share-modal")?.remove();
  const m = document.createElement("div");
  m.id = "cbx-share-modal";
  m.innerHTML =
    `<div class="cbx-sm-card">` +
      `<div class="cbx-sm-title">공유박스 만들기</div>` +
      `<div class="cbx-sm-sub">${ids.length}개 담음</div>` +
      `<input class="cbx-sm-input" type="text" maxlength="60" placeholder="박스 이름 (예: 엄마 환갑 사진)">` +
      `<div class="cbx-sm-acts">` +
        `<button class="cbx-sm-cancel" type="button">취소</button>` +
        `<button class="cbx-sm-ok" type="button">만들기</button>` +
      `</div>` +
    `</div>`;
  document.body.appendChild(m);
  const input = m.querySelector(".cbx-sm-input");
  setTimeout(() => { try { input.focus(); } catch (_) {} }, 30);
  const close = () => m.remove();
  m.addEventListener("click", (e) => { if (e.target === m) close(); });
  m.querySelector(".cbx-sm-cancel").addEventListener("click", close);
  const submit = async () => {
    const name = input.value.trim() || "공유박스";
    const okBtn = m.querySelector(".cbx-sm-ok");
    okBtn.disabled = true; okBtn.textContent = "만드는 중…";
    try {
      const r = await apiClient.createShare(name, ids);
      if (r && r.ok) {
        shareCart.clear();
        close();
        _toast(`‘${name}’ 공유박스 생성됨 (${r.count}개)`);
        // 만든 박스 바로 보이게 공유박스 메뉴로 이동 (nav 클릭 = _setActive+switch).
        document.querySelector('.cbx-nav-item[data-id="sharebox"]')?.click();
      } else {
        okBtn.disabled = false; okBtn.textContent = "만들기"; _toast("생성 실패");
      }
    } catch (e) {
      okBtn.disabled = false; okBtn.textContent = "만들기"; _toast("생성 실패");
    }
  };
  m.querySelector(".cbx-sm-ok").addEventListener("click", submit);
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter") submit();
    else if (e.key === "Escape") close();
  });
}

// OS 타이틀바 다크/라이트 동기화 (Win32 DWM — Python 브릿지).
//   pywebview 창에서만 작동, 브라우저(?local=1)는 무시. api 준비 전이면 ready 대기.
function _applyTitlebar(isDark) {
  const call = () => {
    try {
      if (window.pywebview && window.pywebview.api && window.pywebview.api.set_dark_titlebar) {
        window.pywebview.api.set_dark_titlebar(isDark);
      }
    } catch (e) { /* 브라우저 모드 — 무시 */ }
  };
  if (window.pywebview && window.pywebview.api) call();
  else window.addEventListener("pywebviewready", call, { once: true });
}

// 테마 적용 = body 속성 + 영속 + OS 타이틀바까지 한 번에.
function _applyTheme(theme) {            // 'dark' | 'light'
  document.body.dataset.hubTheme = theme;
  localStorage.setItem(THEME_KEY, theme);
  _applyTitlebar(theme !== "light");
  // 채팅 iframe(tray-view) 도 같은 테마로 동기화 (마운트 중일 때만 효과). (2026-06-02)
  try { if (window.cbxSyncChatTheme) window.cbxSyncChatTheme(theme); } catch (e) {}
}

// ＋가져오기 → 폰에서 (QR 모달). 같은 Wi-Fi 폰 카메라로 스캔 → /mobile 진입. (Phase D-2d-2)
async function _openImportQr() {
  const old = document.getElementById("cbx-qr-modal");
  if (old) old.remove();
  const back = document.createElement("div");
  back.id = "cbx-qr-modal";
  back.className = "cbx-modal-back";
  back.innerHTML =
    `<div class="cbx-modal-card">` +
    `<button class="cbx-modal-close" type="button" aria-label="닫기">×</button>` +
    `<div class="cbx-qr-title">폰에서 가져오기</div>` +
    `<div class="cbx-qr-sub">같은 Wi-Fi 에서 폰 카메라로<br>아래 QR 을 스캔하세요</div>` +
    `<div class="cbx-qr-img"><img alt="QR" /></div>` +
    `<div class="cbx-qr-url">불러오는 중…</div>` +
    `</div>`;
  document.body.appendChild(back);
  const close = () => back.remove();
  back.addEventListener("mousedown", (e) => { if (e.target === back) close(); });
  back.querySelector(".cbx-modal-close").addEventListener("click", close);
  document.addEventListener("keydown", function esc(e) {
    if (e.key === "Escape") { close(); document.removeEventListener("keydown", esc); }
  });
  try {
    const r = await fetch("/api/mobile/qrcode-info", { cache: "no-store" });
    const j = await r.json();
    back.querySelector(".cbx-qr-img img").src = j.qr_image_url || "/api/mobile/qrcode";
    back.querySelector(".cbx-qr-url").textContent = j.url || "";
  } catch (e) {
    back.querySelector(".cbx-qr-img img").src = "/api/mobile/qrcode";
    back.querySelector(".cbx-qr-url").textContent = "";
  }
}

function _navItem({ id, ico, label, soon }) {
  const btn = document.createElement("button");
  btn.className = "cbx-nav-item" + (soon ? " is-soon" : "");
  btn.type = "button";
  btn.dataset.id = id;
  btn.title = label;
  btn.innerHTML =
    `<span class="cbx-nav-ico">${ico}</span><span class="cbx-nav-label">${label}</span>`;
  return btn;
}

export function installLocalShell() {
  if (_installed) return;
  _installed = true;

  // CSS 주입 (로컬 모드만 — 게스트 공유는 로드 안 함)
  if (!document.getElementById("cbx-shell-css")) {
    const link = document.createElement("link");
    link.id = "cbx-shell-css";
    link.rel = "stylesheet";
    link.href = "/static/share/styles/local-shell.css";
    document.head.appendChild(link);
  }

  // 저장된 테마/접힘 복원 (격자 렌더 _전_ 에 적용 → 깜빡임 방지)
  const _savedTheme = localStorage.getItem(THEME_KEY) || "dark";
  document.body.dataset.hubTheme = _savedTheme;
  _applyTitlebar(_savedTheme !== "light");   // OS 타이틀바도 초기 동기화
  document.body.classList.toggle("cbx-rail-collapsed",
    localStorage.getItem(COLLAPSE_KEY) === "1");

  // ── DOM ──
  const aside = document.createElement("aside");
  aside.className = "cbx-sidebar";

  // 브랜드 + 접기 토글
  const brand = document.createElement("div");
  brand.className = "cbx-brand";
  const collapseBtn = document.createElement("button");
  collapseBtn.className = "cbx-rail-btn";
  collapseBtn.type = "button";
  collapseBtn.title = "사이드바 접기/펼치기";
  collapseBtn.textContent = "☰";
  const brandText = document.createElement("span");
  brandText.className = "cbx-brand-text";
  brandText.textContent = "캐치박스";
  brand.append(collapseBtn, brandText);

  // 네비 (매체 + 구분선 + 즐겨찾기/내박스/삭제함)
  const nav = document.createElement("nav");
  nav.className = "cbx-nav";
  ITEMS.forEach(it => {
    if (it.divider) {
      const d = document.createElement("div");
      d.className = "cbx-divider";
      nav.appendChild(d);
      return;
    }
    nav.appendChild(_navItem(it));
  });

  const spacer = document.createElement("div");
  spacer.className = "cbx-nav-spacer";

  // 하단 유틸 + 테마 토글
  const bottom = document.createElement("div");
  bottom.className = "cbx-bottom";
  BOTTOM.forEach(it => bottom.appendChild(_navItem(it)));

  // 설정 (자주 안 쓰는 기능 = 펼침형. 지금은 테마. 추후 항목 추가).
  const settingsBtn = _navItem({ id: "settings", ico: "⚙", label: "설정" });
  bottom.appendChild(settingsBtn);

  aside.append(brand, nav, spacer, bottom);
  document.body.appendChild(aside);

  // ── 이벤트 ──
  collapseBtn.addEventListener("click", () => {
    const now = document.body.classList.toggle("cbx-rail-collapsed");
    localStorage.setItem(COLLAPSE_KEY, now ? "1" : "0");
    // 콘텐츠 폭이 바뀌므로 격자 재배치(justified-layout) 유도 = resize 발화.
    //   즉시 1회 + 트랜지션(0.18s) 종료 후 1회 보정.
    window.dispatchEvent(new Event("resize"));
    setTimeout(() => window.dispatchEvent(new Event("resize")), 220);
  });

  // 설정 팝오버 (테마 선택). 사이드바 overflow:hidden 회피 위해 body 에 부착.
  const pop = document.createElement("div");
  pop.className = "cbx-settings-pop";
  pop.hidden = true;
  pop.innerHTML =
    `<div class="cbx-pop-title">화면 테마</div>` +
    `<button class="cbx-pop-opt" type="button" data-theme="dark"><span class="cbx-nav-ico">🌙</span>다크 모드</button>` +
    `<button class="cbx-pop-opt" type="button" data-theme="light"><span class="cbx-nav-ico">☀️</span>라이트 모드</button>`;
  document.body.appendChild(pop);

  const _syncPopActive = () => {
    const cur = document.body.dataset.hubTheme === "light" ? "light" : "dark";
    pop.querySelectorAll(".cbx-pop-opt").forEach(o =>
      o.classList.toggle("is-active", o.dataset.theme === cur));
  };
  const _onOutside = (e) => {
    if (!pop.contains(e.target) && !settingsBtn.contains(e.target)) _closePop();
  };
  function _closePop() {
    pop.hidden = true;
    document.removeEventListener("mousedown", _onOutside, true);
  }
  settingsBtn.addEventListener("click", () => {
    if (pop.hidden) {
      _syncPopActive();
      pop.hidden = false;
      setTimeout(() => document.addEventListener("mousedown", _onOutside, true), 0);
    } else {
      _closePop();
    }
  });
  pop.querySelectorAll(".cbx-pop-opt").forEach(opt => {
    opt.addEventListener("click", () => {
      _applyTheme(opt.dataset.theme === "light" ? "light" : "dark");
      _syncPopActive();
      _closePop();
    });
  });

  const _setActive = (id) => {
    aside.querySelectorAll(".cbx-nav-item").forEach(b =>
      b.classList.toggle("is-active", b.dataset.id === id));
  };

  const _onItem = (it) => async () => {
    if (it.soon) { _toast("‘" + it.label + "’ 은(는) 다음 단계에서 연결돼요"); return; }
    if (it.view) {                       // 채팅 등 별도 라우터 뷰 (필터 아님)
      _setActive(it.id);
      await viewRouter.switch(it.view);
      return;
    }
    const f = it.filter ? it.filter : { type: it.type };
    setLocalFilter(f);
    // 풀스크린 🗑/↩ 버튼이 현재 뷰를 알도록 (삭제함이면 복구 모드).
    document.body.dataset.hubView = f.view || "";
    _setActive(it.id);
    // 문서/음악(list:true) = 리스트 뷰, 사진/영상 = 격자.
    await viewRouter.switch(it.list ? "doclist" : "grid");
    window.scrollTo({ top: 0 });   // 필터 바꾸면 위부터
  };

  [...ITEMS, ...BOTTOM].forEach(it => {
    if (it.divider || it.id === "import") return;   // import 는 아래 팝오버로 별도 처리
    const btn = aside.querySelector(`.cbx-nav-item[data-id="${it.id}"]`);
    if (btn) btn.addEventListener("click", _onItem(it));
  });

  // ＋가져오기 팝오버 (폰 QR / 폴더). settings 팝오버와 같은 패턴, 버튼 위에 띄움.
  const importBtn = aside.querySelector('.cbx-nav-item[data-id="import"]');
  if (importBtn) {
    importBtn.classList.remove("is-soon");   // 이제 실제 동작
    const ipop = document.createElement("div");
    ipop.className = "cbx-settings-pop cbx-import-pop";
    ipop.hidden = true;
    ipop.innerHTML =
      `<div class="cbx-pop-title">가져오기</div>` +
      `<button class="cbx-pop-opt" type="button" data-imp="phone"><span class="cbx-nav-ico">📱</span>폰에서 (QR)</button>` +
      `<button class="cbx-pop-opt" type="button" data-imp="folder"><span class="cbx-nav-ico">📁</span>폴더 가져오기</button>`;
    document.body.appendChild(ipop);

    const _closeImp = () => { ipop.hidden = true; document.removeEventListener("mousedown", _onOutImp, true); };
    const _onOutImp = (e) => { if (!ipop.contains(e.target) && !importBtn.contains(e.target)) _closeImp(); };
    importBtn.addEventListener("click", () => {
      if (ipop.hidden) {
        const r = importBtn.getBoundingClientRect();   // 버튼 바로 위에 앵커
        ipop.style.left = Math.round(r.left) + "px";
        ipop.style.bottom = Math.round(window.innerHeight - r.top + 6) + "px";
        ipop.hidden = false;
        setTimeout(() => document.addEventListener("mousedown", _onOutImp, true), 0);
      } else { _closeImp(); }
    });

    // 폰에서 (QR) — 같은 Wi-Fi 폰 카메라로 스캔 → /mobile 진입
    ipop.querySelector('[data-imp="phone"]').addEventListener("click", () => {
      _closeImp();
      _openImportQr();
    });

    // 폴더 가져오기 — 네이티브 선택창 → add_source + 스캔 → 사진(홈)으로 격자 재로드
    ipop.querySelector('[data-imp="folder"]').addEventListener("click", async () => {
      _closeImp();
      if (!(window.pywebview && window.pywebview.api && window.pywebview.api.pick_folder)) {
        _toast("폴더 선택은 앱에서만 돼요"); return;
      }
      let path = null;
      try { path = await window.pywebview.api.pick_folder("사진 폴더 선택"); }
      catch (e) { console.warn("[hub] pick_folder failed", e); }
      if (!path) return;   // 취소
      _toast("폴더 추가 중…");
      try {
        const r = await apiClient.addSource(path);
        if (r && r.ok) {
          _toast(`‘${r.label}’ 추가됨 (${r.scanned}장)`);
          setLocalFilter({ type: "media" });
          document.body.dataset.hubView = "";
          _setActive("photo");
          await viewRouter.switch("grid");
          window.scrollTo({ top: 0 });
        } else if (r && r.error === "inside_existing") {
          _toast(`‘${r.label}’ 박스에 이미 포함된 폴더예요`);
        } else if (r && r.error === "contains_existing") {
          _toast(`이미 추가된 ‘${r.label}’ 를 포함하는 폴더예요`);
        } else {
          _toast(r && r.error === "not_a_dir" ? "폴더가 아니에요" : "폴더 추가 실패");
        }
      } catch (e) { console.warn("[hub] addSource failed", e); _toast("폴더 추가 실패"); }
    });
  }

  // 기본 활성 = 사진 (어댑터 기본 필터 type=photo 와 일치)
  _setActive("photo");

  _installShareCartBar();

  // 채팅 도착 시 백엔드(_summon_hub_for_chat)가 evaluate_js 로 호출 → 채팅 뷰로 전환.
  //   이미 채팅 뷰면 skip (iframe 재로드 방지).
  window.cbxShowChat = () => {
    const chatBtn = aside.querySelector('.cbx-nav-item[data-id="chat"]');
    if (chatBtn && chatBtn.classList.contains("is-active")) return;
    _setActive("chat");
    viewRouter.switch("chat");
  };

  // 창 포커스/가시성 복귀 시 1회 재스캔 → 변경 있으면 격자 갱신.
  //   🔴 배경 감시 데몬 아님 (사용자 행동=복귀 시점만). 3초 쓰로틀.
  //   풀스크린 감상 중이면 뷰 안 끊음 (닫을 때 어차피 격자 새로고침됨).
  let _lastRescan = (typeof performance !== "undefined") ? performance.now() : 0;
  const _rescanOnReturn = async () => {
    const now = (typeof performance !== "undefined") ? performance.now() : Date.now();
    if (now - _lastRescan < 3000) return;
    _lastRescan = now;
    try {
      const r = await apiClient.rescan();
      if (r && r.changed && !document.querySelector(".fs-root")) {
        await viewRouter.switch("grid");
      }
    } catch (e) { /* 무시 */ }
  };
  window.addEventListener("focus", _rescanOnReturn);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") _rescanOnReturn();
  });

  // Phase D-final-2: 모바일 히어로 도착 시 백엔드(_mobile_chat_upload)가 evaluate_js 로 호출.
  //   채팅의 "도착 즉시 썸네일" 출구를 그리드에 동일 적용 (WS 대신 evaluate_js = 검증된 경로).
  //   - 이미 사진 그리드면 → _재로드 없이_ 맨 앞에 prepend (실시간 차오름).
  //   - 다른 페이지/필터면 → 사진으로 전환 (DB 최신이라 새 사진이 위에 뜸).
  // 🔴 Phase D-final 안정화: 전송 완료 시 _백엔드_(_do_arrival_flush)가 창 소환 후 이걸 호출.
  //   rescan(DB 최신) + 사진 그리드 렌더. 전송완료 판정/창소환은 백엔드가 담당
  //   (창 숨김 시 프론트 setTimeout 이 throttle 돼 불안정 → 백엔드 디바운스로 옮김).
  window.cbxArrivalFlush = async () => {
    try { await apiClient.rescan(); } catch (e) { /* 무시 */ }
    const f = getLocalFilter() || {};
    // 🔴 도착 후엔 '최근'(올린 순)으로 — 타임라인(촬영일순) 도입 후에도 새 사진이 _항상 위_ 에 떠서
    //   업로드 확인이 보장됨 (과거 사진 올려도 사라진 듯 보이지 않게).
    const onRecentGrid = stateStore.get("view") === "grid" && f.view === "recent";
    if (!onRecentGrid) {
      setLocalFilter({ type: "media", view: "recent" });
      document.body.dataset.hubView = "recent";
      _setActive("recent");
    }
    try { await viewRouter.switch("grid"); } catch (e) { /* 무시 */ }  // 재로드 → 새 사진 위(DB 최신)
    window.scrollTo({ top: 0 });
  };
}
