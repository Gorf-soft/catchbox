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

// 사이드바 묶음 (🔴 2026-06-16 콘텐츠 우선 개편 — 개인 사진관 정체성):
//   ① 가져오기(상단 단독, 다음 단계서 +버튼화) — 매일 안 쓰지만 발견성 위해 상단
//   ② 갤러리(사진/영상/음악/문서) — 사진=촬영일 타임라인이 홈/기본착지 (앱의 얼굴)
//   ③ 컬렉션(즐겨찾기/공유박스) — (장소는 빌드#4서 추가)
//   ④ 하단 워크플로우(최근 추가 / 나에게 보내기=채팅) — 가끔 쓰는 고급기능 데모트
//   ⑤ 바닥: 여유공간(구름) + [설정][내박스][삭제함] (마이박스식)
// 🔵 2026-06-19 유튜브식 _라인 SVG 아이콘_ (이모지=채워진 글리프라 뚱뚱 → stroke 라인). currentColor 상속.
const _SVG = (inner) => `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${inner}</svg>`;
const _ICONS = {
  photo:    _SVG('<rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="8.5" cy="8.5" r="1.5"/><path d="m21 15-4.5-4.5L5 21"/>'),
  video:    _SVG('<rect x="2" y="6" width="14" height="12" rx="2"/><path d="m22 8-6 4 6 4V8Z"/>'),
  audio:    _SVG('<path d="M9 18V5l12-2v13"/><circle cx="6" cy="18" r="3"/><circle cx="18" cy="16" r="3"/>'),
  doc:      _SVG('<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6"/><path d="M16 13H8M16 17H8M10 9H8"/>'),
  places:   _SVG('<path d="M21 10c0 7-9 13-9 13s-9-6-9-13a9 9 0 0 1 18 0Z"/><circle cx="12" cy="10" r="3"/>'),
  fav:      _SVG('<path d="m12 2 3.09 6.26L22 9.27l-5 4.87 1.18 6.88L12 17.77l-6.18 3.25L7 14.14 2 9.27l6.91-1.01L12 2z"/>'),
  sharebox: _SVG('<path d="M10 13a5 5 0 0 0 7.54.54l3-3a5 5 0 0 0-7.07-7.07l-1.72 1.71"/><path d="M14 11a5 5 0 0 0-7.54-.54l-3 3a5 5 0 0 0 7.07 7.07l1.71-1.71"/>'),
  import:   _SVG('<circle cx="12" cy="12" r="9"/><path d="M12 8v8M8 12h8"/>'),
  chat:     _SVG('<path d="M21 11.5a8.38 8.38 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.38 8.38 0 0 1-3.8-.9L3 21l1.9-5.7a8.38 8.38 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.38 8.38 0 0 1 3.8-.9h.5a8.48 8.48 0 0 1 8 8v.5Z"/>'),
  recent:   _SVG('<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3.5 2"/>'),
  settings: _SVG('<circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 0 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 0 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 0 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9a1.65 1.65 0 0 0 1.51 1H21a2 2 0 0 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1Z"/>'),
  box:      _SVG('<path d="M21 16V8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16z"/><path d="m3.3 7 8.7 5 8.7-5"/><path d="M12 22V12"/>'),
  trash:    _SVG('<path d="M3 6h18"/><path d="M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6m3 0V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/><path d="M10 11v6M14 11v6"/>'),
  storage:  _SVG('<path d="M17.5 19a4.5 4.5 0 0 0 0-9 6 6 0 0 0-11.6-1.5A4 4 0 0 0 6 18.5h11.5Z"/>'),
};

// 🔵 2026-06-19 "추가"(구 가져오기) = 상단 단독 → 하단 묶음(NAV_BOTTOM)으로 이동. ico = _ICONS 키.
const NAV_IMPORT = [];
const NAV_GALLERY = [
  { id: "photo", ico: "photo", label: "사진", filter: { type: "media", view: "taken" } },
  { id: "video", ico: "video", label: "영상", filter: { type: "video", view: "taken" } },
  { id: "audio", ico: "audio", label: "음악", type: "audio", list: true },
  { id: "doc",   ico: "doc",   label: "문서", type: "doc",   list: true },
];
const NAV_COLLECT = [
  { id: "places",   ico: "places",   label: "장소", view: "places" },
  { id: "fav",      ico: "fav",      label: "즐겨찾기", filter: { favorite: true, type: "media" } },
  { id: "sharebox", ico: "sharebox", label: "공유박스",  view: "sharebox" },
];
// 🔵 2026-06-19 하단 묶음: 추가 → 최근 추가 → 나에게 보내기 (사용자 순서)
const NAV_BOTTOM = [
  { id: "import", ico: "import", label: "추가", view: "import" },
  { id: "recent", ico: "recent", label: "최근 추가", filter: { type: "media", view: "added" } },
  { id: "chat",   ico: "chat",   label: "나에게 보내기", view: "chat" },
];
// 하단 한 줄(설정/내박스/삭제함 — 네이버 마이박스식 3버튼, 2026-06-08)
const BOTTOM_ROW = [
  { id: "settings", ico: "settings", label: "설정" },
  { id: "box",      ico: "box",      label: "내박스", view: "box" },
  { id: "trash",    ico: "trash",    label: "삭제함", filter: { view: "trash" } },
];
// 전체 메뉴(이벤트 배선용 — import/settings 는 팝오버라 별도)
const ALL_NAV = [...NAV_IMPORT, ...NAV_GALLERY, ...NAV_COLLECT, ...NAV_BOTTOM, ...BOTTOM_ROW];

let _installed = false;

function _toast(msg) {
  let t = document.getElementById("cbx-toast");
  if (!t) { t = document.createElement("div"); t.id = "cbx-toast"; document.body.appendChild(t); }
  t.textContent = msg;
  t.classList.add("show");
  clearTimeout(t._timer);
  t._timer = setTimeout(() => t.classList.remove("show"), 1700);
}
// pywebview(Python drop 핸들러)가 결과 안내에 호출 — 전역 노출.
try { window.cbxToast = _toast; } catch (_) {}

// ── 선택 액션 바 (하단 플로팅, 선택한 게 있을 때만) — 2026-06-02 선택(중립) 모델 ──
//   ➤담기 → 중립 "선택". 선택한 묶음에 여러 동사: 공유박스 만들기(주) | 다운로드 · 삭제함(약/확인).
//   구글포토식 — 선택은 중립, 목적지(공유/다운/삭제)는 그 다음. 그리드 셀 인터랙션은 그대로.
function _installShareCartBar() {
  let bar = document.getElementById("cbx-cart-bar");
  if (!bar) {
    bar = document.createElement("div");
    bar.id = "cbx-cart-bar";
    // 🔴 2026-06-12 재설계: 회색 투명 바 + _무채색 SVG 아이콘 통일_ (옛 텍스트버튼+컬러이모지 혼재 폐기).
    //   X(선택해제) | N개 선택 | +(공유박스 만들기) | ★(즐겨찾기) | 🗑(삭제함). 다운로드는 제거.
    const _ico = {
      close: '<svg viewBox="0 0 24 24" width="20" height="20" fill="currentColor" aria-hidden="true"><path d="M18.3 5.71L12 12.01 5.7 5.7 4.29 7.11l6.3 6.3-6.3 6.3 1.41 1.41 6.3-6.3 6.3 6.3 1.41-1.41-6.3-6.3 6.3-6.3z"/></svg>',
      plus: '<svg viewBox="0 0 24 24" width="20" height="20" fill="currentColor" aria-hidden="true"><path d="M19 13h-6v6h-2v-6H5v-2h6V5h2v6h6z"/></svg>',
      star: '<svg viewBox="0 0 24 24" width="20" height="20" fill="currentColor" aria-hidden="true"><path d="M12 17.27L18.18 21l-1.64-7.03L22 9.24l-7.19-.61L12 2 9.19 8.63 2 9.24l5.46 4.73L5.82 21z"/></svg>',
      trash: '<svg viewBox="0 0 24 24" width="20" height="20" fill="currentColor" aria-hidden="true"><path d="M6 19c0 1.1.9 2 2 2h8c1.1 0 2-.9 2-2V7H6zm3-9h2v7H9zm4 0h2v7h-2zM15.5 4l-1-1h-5l-1 1H5v2h14V4z"/></svg>',
      restore: '<svg viewBox="0 0 24 24" width="20" height="20" fill="currentColor" aria-hidden="true"><path d="M13 3a9 9 0 00-9 9H1l3.89 3.89.07.14L9 12H6a7 7 0 117 7 6.94 6.94 0 01-4.95-2.05l-1.42 1.42A9 9 0 1013 3z"/></svg>',
      empty: '<svg viewBox="0 0 24 24" width="20" height="20" fill="currentColor" aria-hidden="true"><path d="M15 16h4v2h-4zm0-8h7v2h-7zm0 4h6v2h-6zM3 18c0 1.1.9 2 2 2h6c1.1 0 2-.9 2-2V8H3zM14 5h-3l-1-1H6L5 5H2v2h12z"/></svg>',
    };
    bar.innerHTML =
      `<button class="cbx-cart-icon cbx-cart-clear" type="button" aria-label="선택 해제" title="선택 해제">${_ico.close}</button>` +
      `<span class="cbx-cart-count"><b>0</b>개 선택</span>` +
      `<div class="cbx-cart-acts">` +
        // 일반 메뉴
        `<button class="cbx-cart-icon cbx-cart-make" type="button" aria-label="공유박스 만들기" title="공유박스 만들기">${_ico.plus}</button>` +
        `<button class="cbx-cart-icon cbx-cart-fav" type="button" aria-label="즐겨찾기에 추가" title="즐겨찾기에 추가">${_ico.star}</button>` +
        `<button class="cbx-cart-icon cbx-cart-trash" type="button" aria-label="삭제함으로 이동" title="삭제함으로 이동">${_ico.trash}</button>` +
        // 삭제함 뷰 전용 (CSS 가 .is-trash 일 때만 노출)
        `<button class="cbx-cart-icon cbx-cart-restore" type="button" aria-label="복원" title="복원 (다시 보이게)">${_ico.restore}</button>` +
        `<button class="cbx-cart-icon cbx-cart-empty" type="button" aria-label="비우기" title="비우기 (캐치박스에서만 숨김 / 휴지통으로 이동)">${_ico.empty}</button>` +
      `</div>`;
    document.body.appendChild(bar);
    bar.querySelector(".cbx-cart-clear").addEventListener("click", () => shareCart.clear());
    bar.querySelector(".cbx-cart-make").addEventListener("click", () => _openShareCreate());
    bar.querySelector(".cbx-cart-fav").addEventListener("click", _bulkFavorite);
    bar.querySelector(".cbx-cart-trash").addEventListener("click", _bulkTrash);
    bar.querySelector(".cbx-cart-restore").addEventListener("click", _bulkRestore);
    bar.querySelector(".cbx-cart-empty").addEventListener("click", _openEmptyChoice);
  }
  const countEl = bar.querySelector(".cbx-cart-count b");
  shareCart.subscribe((ids, mode) => {
    if (countEl) countEl.textContent = ids.length;
    bar.classList.toggle("show", ids.length > 0);
    // 삭제함 뷰 = 복원/비우기 노출(일반 액션 숨김). 그 외 = 일반 액션.
    bar.classList.toggle("is-trash", document.body.dataset.hubView === "trash");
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

// ── 💾 저장 공간 (2026-06-03) — 타입별 용량 + 받은파일함 드라이브 여유 ──
const _GB = 1024 * 1024 * 1024;
function _fmtBytes(n) {
  n = Number(n) || 0;
  if (n < 1024) return n + " B";
  if (n < 1024 * 1024) return (n / 1024).toFixed(0) + " KB";
  if (n < _GB) return (n / (1024 * 1024)).toFixed(1) + " MB";
  return (n / _GB).toFixed(2) + " GB";
}
function _diskLow(d) {
  return !!(d && d.total > 0 && (d.free < 10 * _GB || d.free / d.total < 0.08));
}
function _fmtCount(n) { return String(Number(n) || 0).replace(/\B(?=(\d{3})+(?!\d))/g, ","); }
async function _refreshStorageWidget() {
  if (typeof apiClient.getStorage !== "function") return;
  let r;
  try { r = await apiClient.getStorage(); } catch (e) { return; }
  if (!r || !r.ok) return;
  // 사이드바 메뉴 수량 배지 (사진/영상/음악/문서) — 저장 모달과 _같은_ 데이터.
  const g = r.groups || {};
  const cmap = { photo: g.photo, video: g.video, audio: g.audio, doc: g.doc };
  for (const id in cmap) {
    const el = document.querySelector(`.cbx-nav-count[data-count-id="${id}"]`);
    if (el) { const c = cmap[id] && cmap[id].count; el.textContent = c ? _fmtCount(c) : ""; }
  }
  // 저장 위젯(받은파일함 드라이브 여유)
  const w = document.querySelector(".cbx-storage");
  if (!w) return;
  const sub = w.querySelector(".cbx-storage-sub");
  const fill = w.querySelector(".cbx-storage-fill");
  const d = r.disk;
  if (d && d.total > 0) {
    if (fill) fill.style.width = Math.min(100, Math.round(d.used / d.total * 100)) + "%";
    if (sub) sub.textContent = "여유 " + (d.free >= _GB ? Math.round(d.free / _GB) + " GB" : _fmtBytes(d.free));   // 🔵 2026-06-19 정수 GB(소수점 제거)
    w.classList.toggle("is-low", _diskLow(d));
  }
}
async function _openStoragePanel() {
  document.getElementById("cbx-storage-modal")?.remove();
  const m = document.createElement("div");
  m.id = "cbx-storage-modal";
  m.innerHTML =
    `<div class="cbx-sm-card">` +
      `<div class="cbx-sm-title">저장 공간</div>` +
      `<div class="cbx-st-body">불러오는 중…</div>` +
      `<div class="cbx-sm-acts"><button class="cbx-sm-ok cbx-st-close" type="button">확인</button></div>` +
    `</div>`;
  document.body.appendChild(m);
  const close = () => { m.remove(); document.removeEventListener("keydown", onKey, true); };
  function onKey(e) { if (e.key === "Escape") close(); }
  document.addEventListener("keydown", onKey, true);
  m.addEventListener("click", (e) => { if (e.target === m) close(); });
  m.querySelector(".cbx-st-close").addEventListener("click", close);

  let r;
  try { r = await apiClient.getStorage(); } catch (e) { r = null; }
  const body = m.querySelector(".cbx-st-body");
  if (!body) return;
  if (!r || !r.ok) { body.textContent = "불러오기 실패"; return; }
  const d = r.disk, g = r.groups || {}, t = r.total || { count: 0, bytes: 0 };
  let diskHtml = "";
  if (d && d.total > 0) {
    const usedPct = Math.min(100, Math.round(d.used / d.total * 100));
    const low = _diskLow(d);
    diskHtml =
      `<div class="cbx-st-disk${low ? " is-low" : ""}">` +
        `<div class="cbx-st-disk-head">${low ? "⚠️ " : "💾 "}받은파일함 드라이브</div>` +
        `<div class="cbx-st-diskbar"><span style="width:${usedPct}%"></span></div>` +
        `<div class="cbx-st-disk-sub">여유 <b>${_fmtBytes(d.free)}</b> / 전체 ${_fmtBytes(d.total)}</div>` +
        (low ? `<div class="cbx-st-warn">디스크 여유 공간이 부족해요. 대량 업로드 전 정리하세요.</div>` : "") +
      `</div>`;
  }
  const row = (ico, label, o) =>
    `<div class="cbx-st-row"><span class="cbx-st-ico">${ico}</span>` +
    `<span class="cbx-st-name">${label}</span>` +
    `<span class="cbx-st-cnt">${(o && o.count) || 0}개</span>` +
    `<span class="cbx-st-size">${_fmtBytes((o && o.bytes) || 0)}</span></div>`;
  const libHtml =
    `<div class="cbx-st-lib">` +
      row("📷", "사진", g.photo) + row("🎬", "영상", g.video) +
      row("🎵", "음악", g.audio) + row("📄", "문서", g.doc) +
      `<div class="cbx-st-row cbx-st-total"><span class="cbx-st-ico"></span>` +
        `<span class="cbx-st-name">합계</span><span class="cbx-st-cnt">${t.count}개</span>` +
        `<span class="cbx-st-size">${_fmtBytes(t.bytes)}</span></div>` +
    `</div>`;
  const note = `<div class="cbx-st-note">폴더 가져오기는 용량을 쓰지 않아요(참조만). 폰·게스트 업로드만 받은파일함에 저장됩니다.</div>`;
  body.innerHTML = diskHtml + libHtml + note;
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

// 선택분 일괄 즐겨찾기 추가 — 🔴 즐겨찾기 = 사진·영상 앨범 전용 (2026-06-05).
//   미디어만 별표, 파일(문서·음악·기타)은 건너뜀. 미디어가 하나도 없으면 안내만(버튼은 살아있되 헛돌지 않음).
// 🔴 2026-06-12: 즐겨찾기 = _토글_. 선택분이 _전부_ 즐겨찾기면 전체 해제, 아니면(섞임/없음) 전체 추가.
//   → 첫 클릭=전체 추가 → 다시=전체 해제 → 다시=전체 추가 (사용자 결정). 섞인 경우는 추가로 정렬.
async function _bulkFavorite() {
  const ids = shareCart.ids();
  if (!ids.length) { _toast("먼저 선택하세요"); return; }
  const idset = new Set(ids.map(String));
  const media = (window._gridState || []).filter(
    p => idset.has(String(p.id)) && (p.type === "photo" || p.type === "video"));
  const allFav = media.length > 0 && media.every(p => p.isFavorite);
  const toFav = !allFav;   // 전부 즐겨찾기 → 해제 / 섞임·없음 → 전체 추가
  try {
    const r = await apiClient.bulkSetFavorite(ids, toFav);
    const n = (r && r.count) || 0;
    const skipped = (r && r.skipped) || 0;
    if (n === 0 && toFav) { _toast("사진·영상만 즐겨찾기할 수 있어요"); return; }
    (window._gridState || []).forEach(p => {
      if (idset.has(String(p.id)) && (p.type === "photo" || p.type === "video")) p.isFavorite = toFav;
    });
    document.querySelectorAll(".gv-cell").forEach(el => {
      if (!idset.has(String(el.dataset.photoId))) return;
      const star = el.querySelector(".gv-fav-star");
      if (toFav && !star) {
        const s = document.createElement("div");
        s.className = "gv-fav-star"; s.textContent = "★";
        el.appendChild(s);
      } else if (!toFav && star) {
        star.remove();
      }
    });
    if (toFav) _toast(skipped ? `⭐ 사진·영상 ${n}개 즐겨찾기 (파일 ${skipped}개 제외)` : `⭐ 즐겨찾기에 추가 · ${n}개`);
    else _toast(`☆ 즐겨찾기 해제 · ${n}개`);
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
        try { window.cbxInvalidateGridCache?.(); } catch (_) {}   // 인덱스 변함 → 뷰 캐시 무효
        // 현재 뷰 새로고침 → 삭제된 항목 사라짐 (fullscreen 이면 격자로).
        const cur = stateStore.get("view");
        viewRouter.switch(cur && cur !== "fullscreen" ? cur : "grid");
        _refreshStorageWidget();   // 삭제로 수량/용량 변함 → 메뉴 배지·여유공간 갱신
      } catch (e) { _toast("삭제 실패"); }
    },
  });
}

// 삭제함/복원/비우기 후 공통 새로고침 — 인덱스 변함 → 캐시 무효 + 현재 뷰 재렌더 + 용량 배지.
//   🔴 2026-06-16: 삭제 후 스크롤 _제자리 유지_ (재렌더가 맨 위로 튕기던 문제). 보던 위치에서 계속 작업.
function _afterTrashRefresh() {
  try { window.cbxInvalidateGridCache?.(); } catch (_) {}
  const cur = stateStore.get("view");
  const sy = window.scrollY || 0;   // 삭제 전 스크롤 위치
  const p = viewRouter.switch(cur && cur !== "fullscreen" ? cur : "grid");
  if (sy > 0) {
    // 격자 재렌더(비동기 스켈레톤)로 높이가 잡힐 때까지 몇 프레임 복원 시도 → 위치 고정되면 멈춤.
    Promise.resolve(p).then(() => {
      let tries = 0;
      const restore = () => {
        window.scrollTo({ top: sy });
        if (++tries < 30 && Math.abs((window.scrollY || 0) - sy) > 2) requestAnimationFrame(restore);
      };
      requestAnimationFrame(restore);
    });
  }
  _refreshStorageWidget();
}

// 🔴 2026-06-12 삭제함 뷰: ↩ 복원 = 다시 보이게 (is_hidden=false).
async function _bulkRestore() {
  const ids = shareCart.ids();
  if (!ids.length) { _toast("먼저 선택하세요"); return; }
  try {
    const r = await apiClient.bulkSetHidden(ids, false);
    shareCart.clear();
    _toast(`복원했어요 · ${(r && r.count) || 0}개`);
    _afterTrashRefresh();
  } catch (e) { _toast("복원 실패"); }
}

// 🔴 2026-06-12 삭제함 뷰: 비우기 = _사용자 선택_ (캐치박스에서만 숨김 / Windows 휴지통 이동).
function _openEmptyChoice() {
  const ids = shareCart.ids();
  if (!ids.length) { _toast("먼저 선택하세요"); return; }
  const n = ids.length;
  document.getElementById("cbx-confirm-modal")?.remove();
  const m = document.createElement("div");
  m.id = "cbx-confirm-modal";
  m.innerHTML =
    `<div class="cbx-sm-card cbx-empty-card">` +
      `<div class="cbx-sm-title">삭제함 비우기 · ${n}개</div>` +
      `<div class="cbx-sm-sub">어떻게 비울까요?</div>` +
      `<button class="cbx-empty-opt cbx-empty-hide" type="button">` +
        `<div class="cbx-empty-opt-t">캐치박스에서만 숨기기</div>` +
        `<div class="cbx-empty-opt-d">원본 파일은 그대로 두고 캐치박스 목록에서만 숨깁니다.</div>` +
      `</button>` +
      `<button class="cbx-empty-opt cbx-empty-recycle" type="button">` +
        `<div class="cbx-empty-opt-t">원본 파일 삭제</div>` +
        `<div class="cbx-empty-opt-d">PC는 Windows 휴지통으로(복구 가능), 외장하드는 영구 삭제됩니다.</div>` +
      `</button>` +
      `<div class="cbx-sm-acts"><button class="cbx-sm-cancel cbx-empty-cancel" type="button">취소</button></div>` +
    `</div>`;
  document.body.appendChild(m);
  const close = () => { m.remove(); document.removeEventListener("keydown", onKey, true); };
  function onKey(e) { if (e.key === "Escape") close(); }
  document.addEventListener("keydown", onKey, true);
  m.addEventListener("click", (e) => { if (e.target === m) close(); });
  m.querySelector(".cbx-empty-cancel").addEventListener("click", close);
  // ① 캐치박스에서만 숨기기 (원본 불변, 안전)
  m.querySelector(".cbx-empty-hide").addEventListener("click", async () => {
    close();
    try {
      const r = await apiClient.bulkDismiss(ids);
      shareCart.clear();
      _toast(`캐치박스에서 숨겼어요 · ${(r && r.count) || 0}개 (원본은 그대로)`);
      _afterTrashRefresh();
    } catch (e) { _toast("처리 실패"); }
  });
  // ② 원본 파일 삭제 — 드라이브별로 휴지통(NTFS) / 영구삭제(exFAT 외장하드) 자동 분기. (2026-06-16)
  //    Windows 탐색기처럼: 휴지통 되는 곳은 "휴지통으로?", 안 되는 외장하드는 "복구불가 영구삭제?".
  m.querySelector(".cbx-empty-recycle").addEventListener("click", async () => {
    close();
    let plan;
    try { plan = await apiClient.deleteClassify(ids); }
    catch (e) { _toast("삭제 준비 실패"); return; }
    const rec = (plan && plan.recycle) || [];
    const perm = (plan && plan.permanent) || [];
    const drives = (plan && plan.permanentDrives) || [];

    const finish = async () => {
      try {
        let moved = 0, failed = 0;
        if (rec.length)  { const a = await apiClient.bulkRecycle(rec);          moved += (a && a.count) || 0; failed += (a && a.failed) || 0; }
        if (perm.length) { const b = await apiClient.bulkDeletePermanent(perm); moved += (b && b.count) || 0; failed += (b && b.failed) || 0; }
        shareCart.clear();
        _toast(failed ? `${moved}개 삭제 (${failed}개 실패 — 권한/사용중)` : `${moved}개 삭제했어요`);
        _afterTrashRefresh();
      } catch (e) { _toast("삭제 실패"); }
    };

    if (perm.length && !rec.length) {
      // 전부 외장하드(휴지통 없음) → 복구불가 영구삭제 단번 확인
      _confirmDialog({
        title: "복구 불가 — 영구 삭제할까요?",
        body: `선택한 원본 ${perm.length}개는 <b>${drives.join(", ") || "외장하드"}</b>에 있어 ` +
          `Windows 휴지통을 지원하지 않습니다.<br>` +
          `<b style="color:#E5675C">바로 영구 삭제되며 복구할 수 없습니다.</b>`,
        okLabel: "영구 삭제", danger: true, onOk: finish,
      });
    } else if (rec.length && !perm.length) {
      // 전부 PC(NTFS) → 휴지통(복구 가능)
      _confirmDialog({
        title: "원본을 휴지통으로 옮길까요?",
        body: `선택한 <b>원본 파일</b> ${rec.length}개를 Windows 휴지통으로 옮깁니다.<br>` +
          `휴지통에서 복원하면 원본이 다시 살아나 캐치박스에도 표시됩니다.`,
        okLabel: "휴지통으로 이동", danger: true, onOk: finish,
      });
    } else {
      // 혼합 (PC + 외장하드)
      _confirmDialog({
        title: "원본 파일을 삭제할까요?",
        body: `PC <b>${rec.length}개</b>는 Windows 휴지통으로(복구 가능),<br>` +
          `외장하드(<b>${drives.join(", ")}</b>) <b>${perm.length}개</b>는 ` +
          `<b style="color:#E5675C">영구 삭제(복구 불가)</b>됩니다.`,
        okLabel: "삭제", danger: true, onOk: finish,
      });
    }
  });
}

// 공용 확인창 — danger=true 면 빨강 확인 버튼. Enter 로 확정 안 함(오발 방지), Esc=취소.
function _confirmDialog({ title, body, okLabel = "확인", cancelLabel = "취소", danger = false,
                         onOk, extraLabel = "", onExtra, onCancel }) {
  document.getElementById("cbx-confirm-modal")?.remove();
  const m = document.createElement("div");
  m.id = "cbx-confirm-modal";
  m.innerHTML =
    `<div class="cbx-sm-card">` +
      `<div class="cbx-sm-title">${title}</div>` +
      `<div class="cbx-sm-sub">${body}</div>` +
      `<div class="cbx-sm-acts">` +
        // 🆕 선택적 3번째 버튼(예: '이 드라이브 안 묻기') — 좌측으로 밀어 부차 액션 분리.
        (extraLabel ? `<button class="cbx-sm-extra" type="button" style="margin-right:auto;background:none;border:none;color:var(--cbx-text-3,#888);font-size:.85em;cursor:pointer">${extraLabel}</button>` : "") +
        `<button class="cbx-sm-cancel" type="button">${cancelLabel}</button>` +
        `<button class="cbx-sm-ok${danger ? " cbx-sm-danger" : ""}" type="button">${okLabel}</button>` +
      `</div>` +
    `</div>`;
  document.body.appendChild(m);
  // 🔵 2026-06-19 finish(which): OK/취소/extra 어느 경로든 1회만 닫고 콜백. 취소(닫기/Esc/배경)=onCancel.
  let _resolved = false;
  const finish = (which) => {
    if (_resolved) return; _resolved = true;
    m.remove(); document.removeEventListener("keydown", onKey, true);
    try {
      if (which === "ok") onOk && onOk();
      else if (which === "extra") onExtra && onExtra();
      else onCancel && onCancel();
    } catch (_) {}
  };
  function onKey(e) { if (e.key === "Escape") finish("cancel"); }   // Enter 미바인딩 = 오발 방지
  m.addEventListener("click", (e) => { if (e.target === m) finish("cancel"); });
  m.querySelector(".cbx-sm-cancel").addEventListener("click", () => finish("cancel"));
  m.querySelector(".cbx-sm-ok").addEventListener("click", () => finish("ok"));
  if (extraLabel) m.querySelector(".cbx-sm-extra")?.addEventListener("click", () => finish("extra"));
  document.addEventListener("keydown", onKey, true);
}

// 공유박스 만들기 모달 (묶음 → 이름 → /main/share/create)
//   idsArg 없으면 = 선택(shareCart) 기반(하단 바). idsArg 주면 = 그 묶음 그대로(내 박스 폴더 통째 공유).
//   defaultName = 이름 입력 기본값(폴더명 등).
function _openShareCreate(idsArg, defaultName) {
  const fromCart = !idsArg;
  const ids = idsArg && idsArg.length ? idsArg.map(String) : shareCart.ids();
  if (!ids.length) { _toast(fromCart ? "먼저 담아주세요" : "빈 폴더예요"); return; }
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
  if (defaultName) input.value = String(defaultName).slice(0, 60);
  setTimeout(() => { try { input.focus(); input.select(); } catch (_) {} }, 30);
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
        if (fromCart) shareCart.clear();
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
// 🔗 2026-06-18 파일연결/드롭 — 도착한 아이템({id,type,path,filename})을 타입별 뷰어로 엶.
//   사진/영상=풀스크린, 문서/음악=doc-list-view 오버레이(lazy import). pywebview 드롭 핸들러 +
//   (Phase 2b) --open IPC 가 이 함수를 evaluate_js 로 호출.
try {
  window.cbxOpenFile = (item) => {
    try {
      // 🆕 2026-06-21 ephemeral(외부 미인덱싱) = id 없이 _path_ 만. 인덱싱 항목만 id 필수.
      const _eph = !!item.ephemeral;
      if (!_eph && item.id == null) return;
      // "방금 파일 뷰어를 열었다" 표식 — 드롭이 풀스크린/문서 뷰어를 여는 동시에 cbxArrivalFlush 가
      //   최근추가로 _튕기는_ 것 차단(레이스 무관). 드롭 = 풀스크린/뷰어만.
      try { window.__cbxViewerOpenedAt = Date.now(); } catch (_) {}
      // 🔴 로컬 모드 규칙: 인덱싱 항목은 URL 빌더가 _path 자리를 id_ 로 사용 → id 로 정규화.
      //   🆕 ephemeral: path="eph:<디스크경로>" 센티넬 → 어댑터 URL 빌더가 open-file-stream 으로 라우팅(사진/영상).
      //      _ephemeralPath=실경로(문서 뷰어가 직접 사용). 미디어는 previewUrl 등도 명시(직접 id= 쓰는 곳 대비).
      let it;
      if (_eph) {
        const _real = String(item.path);
        const _ephUrl = "/api/main/open-file-stream?path=" + encodeURIComponent(_real);
        it = { _ephemeralPath: _real, path: "eph:" + _real, type: item.type, filename: item.filename || "", ephemeral: true,
               previewUrl: _ephUrl, thumbUrl: _ephUrl, streamUrl: _ephUrl, downloadUrl: _ephUrl };
      } else {
        it = { id: String(item.id), path: String(item.id), type: item.type, filename: item.filename || "" };
      }
      if (it.type === "photo" || it.type === "video") {
        // 🆕 2026-06-23 뒤로가기 = _하던 작업으로 복귀_. 사진 열기 _전_ 컨텍스트 저장(이전 뷰·문서 오버레이·필터·사이드바).
        //   → 풀스크린 뒤로가기 때 최근추가로 점프하지 말고 _원래 있던 곳_(문서 뷰어/문서 메뉴 등)으로 복원.
        try {
          const _ov0 = document.getElementById("dl-pv");
          window.__cbxMediaReturn = {
            view: window.__cbxHubView || "grid",
            docVisible: !!(_ov0 && getComputedStyle(_ov0).display !== "none"),
            filter: (() => { try { return getLocalFilter(); } catch (_) { return null; } })(),
            navId: ((document.querySelector(".cbx-nav-item.active") || {}).dataset || {}).id || null,
          };
        } catch (_) { window.__cbxMediaReturn = null; }
        // 🔵 새 파일을 풀스크린으로 열 때 _기존 문서 오버레이 숨김_ — 안 그러면 풀스크린이 문서 뒤에 가려짐.
        //   (복귀 시 cbxRestoreMediaReturn 이 다시 표시. 문서를 열 땐 숨기지 않음 — openItem 이 _탭으로 추가_ 하므로.)
        try { window.cbxCloseDocOverlay && window.cbxCloseDocOverlay(); } catch (_) {}
        // 🆕 2026-06-23 세로 사진이면 창을 세로로(반디뷰식, _열 때만_). 가로 사진·영상이면 가로 복원.
        //   사진 치수는 Image probe(open-file-stream)로 자연크기 확인. (좌우로 넘길 땐 안 바뀜 — 풀스크린이 유지)
        (function () {
          const _api = window.pywebview && window.pywebview.api;
          const _exit = () => { try { _api && _api.doc_portrait_exit && _api.doc_portrait_exit(); } catch (_) {} };
          const _dp = String((item && item.path) || it._ephemeralPath || "");
          if (it.type === "photo" && _dp && _api && _api.media_portrait_enter) {
            const im = new Image();
            im.onload = () => { try { (im.naturalHeight > im.naturalWidth * 1.15) ? _api.media_portrait_enter(im.naturalWidth, im.naturalHeight) : _exit(); } catch (_) { _exit(); } };
            im.onerror = _exit;
            im.src = "/api/main/open-file-stream?path=" + encodeURIComponent(_dp);
          } else { _exit(); }   // 영상·경로없음 = 가로
        })();
        // 🔵 2026-06-19 풀스크린은 _뷰 전환_ 이라, standby 새 창의 _초기 grid 마운트_ 와 레이스 →
        //   grid 가 덮어 '첫화면만' 뜨던 버그. 풀스크린(.fs-root)이 뜰 때까지 짧게 재시도(self-heal).
        const _openFs = (items, startIdx) => {
          const _go = () => { try { viewRouter.switch("fullscreen", { items, startIdx, returnView: "__media_return__" }); } catch (_) {} };
          _go();
          let _t = 0;
          const _tick = () => {
            if (document.querySelector(".fs-root")) return;   // 풀스크린 떴음 → 끝
            if (_t++ > 8) return;
            _go();
            setTimeout(_tick, 250);
          };
          setTimeout(_tick, 250);
        };
        // 🆕 2026-06-22 _같은 폴더_ 형제 사진/영상 로드 → 폴더 뷰어식 연속 보기(다음/이전 가능).
        //   open-file 가 준 _실제 디스크 경로_(item.path) 로 폴더 스캔. 실패·단독이면 단일로 폴백.
        const _diskPath = String((item && item.path) || it._ephemeralPath || "");
        if (_diskPath) {
          fetch("/api/main/folder-images?path=" + encodeURIComponent(_diskPath), { cache: "no-store" })
            .then(r => r.json())
            .then(j => {
              const sibs = (j && j.ok && Array.isArray(j.items)) ? j.items.filter(f => f.type === it.type) : [];
              if (sibs.length > 1) {
                const items = sibs.map(f => {
                  const u = "/api/main/open-file-stream?path=" + encodeURIComponent(f.path);
                  return { _ephemeralPath: f.path, path: "eph:" + f.path, type: f.type, filename: f.filename,
                           ephemeral: true, previewUrl: u, thumbUrl: u, streamUrl: u, downloadUrl: u };
                });
                let si = items.findIndex(x => x._ephemeralPath === _diskPath);
                if (si < 0) si = 0;
                _openFs(items, si);
              } else {
                _openFs([it], 0);   // 폴더에 형제 없음 → 단일
              }
            })
            .catch(() => _openFs([it], 0));
        } else {
          _openFs([it], 0);
        }
        return;
      }
      if (it.type === "audio") {
        // 🔵 2026-06-19 음악 = _음악 플레이어 창_ 에서 재생 (grid 인라인 재생 폐기 — 사용자 요청).
        //   musiclib 의 _play 와 동일: audio-playreq(재생) + open_music_window(플레이어 창).
        try {
          fetch("/api/main/audio-playreq", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ id: Number(it.id) }),
          }).catch(() => {});
        } catch (_) {}
        try {
          if (window.pywebview && window.pywebview.api && window.pywebview.api.open_music_window)
            window.pywebview.api.open_music_window();
        } catch (_) {}
        return;
      }
      // 문서·기타 = doc-list-view 의 통합 _activate (오버레이). 뷰 전환 레이스 없음(standby 안전).
      import("../views/doc-list-view.js")
        .then(m => m.docListView && m.docListView.openItem(it, stateStore))
        .catch(e => console.warn("[cbxOpenFile] doc open failed", e));
    } catch (e) { console.warn("[cbxOpenFile] ", e); }
  };
} catch (_) {}
// 🆕 2026-06-22 문서 뷰어 _닫기_ 시 밑에 메인 뷰가 없으면(파일연결로 소환된 창=초기 격자 스킵) 문서 hub 로
//   착지. 안 그러면 오버레이만 닫혀 빈 화면(먹통). doc-list-view 가 사용자 닫기에서 호출.
try {
  window.cbxGoDocsHub = () => {
    try {
      setLocalFilter({ type: "doc" });
      try { document.body.dataset.hubView = ""; } catch (_) {}
      try { document.querySelectorAll(".cbx-nav-item").forEach(b => b.classList.toggle("active", b.dataset.id === "doc")); } catch (_) {}
      viewRouter.switch("doclist");
    } catch (_) {}
  };
} catch (_) {}
// 🆕 2026-06-23 풀스크린(외부로 연 사진/영상) _뒤로가기_ = 하던 작업으로 복귀. cbxOpenFile 이 저장한
//   __cbxMediaReturn(이전 뷰·문서 오버레이·필터·사이드바)으로 복원 → 최근추가 점프 방지.
try {
  window.cbxRestoreMediaReturn = () => {
    const r = window.__cbxMediaReturn; window.__cbxMediaReturn = null;
    try { if (r && r.filter) setLocalFilter(r.filter); } catch (_) {}
    try { if (r && r.navId) document.querySelectorAll(".cbx-nav-item").forEach(b => b.classList.toggle("active", b.dataset.id === r.navId)); } catch (_) {}
    // 이전 뷰로 복귀(풀스크린 언마운트). fullscreen/없음이면 grid.
    const _v = (r && r.view && r.view !== "fullscreen") ? r.view : "grid";
    try { viewRouter.switch(_v, { restore: true }); } catch (_) {}
    // 문서 오버레이가 떠 있었으면 다시 표시(탭·세로모드 유지) — 밑 뷰 위에 덮음.
    if (r && r.docVisible) {
      try {
        if (window.cbxShowDocOverlay) window.cbxShowDocOverlay();
        else { const ov = document.getElementById("dl-pv"); if (ov) ov.style.display = ""; }
      } catch (_) {}
    }
  };
} catch (_) {}
// 내 박스(폴더 통째 공유)에서 호출 — 폴더의 item id 묶음 + 폴더명.
try { window.cbxOpenShareCreate = (ids, name) => _openShareCreate(ids, name); } catch (_) {}
// 🗑 음악 라이브러리 등 다른 뷰가 쓰는 공통 확인창(삭제함으로 보내기 등).
try { window.cbxConfirm = (opts) => _confirmDialog(opts || {}); } catch (_) {}
// 사이드바 수량 배지·여유공간 갱신 (음악 삭제 등 인덱스 변경 후).
try { window.cbxRefreshStorage = () => _refreshStorageWidget(); } catch (_) {}

// 🆕 2026-06-18 메뉴명 옆 굽기 스피너 — 굽을 게 남은 동안 표시, 다 끝나면 사라짐(=쾌적 신호).
//   🔴 버그fix: index-status 가 stage 의 'working' 을 _pop_ 하고 'status'(done/active/queued)로 줌 →
//   'working' 보면 항상 false라 스피너가 안 떴음. status==='active'(현재 처리중) + top-level
//   photo_pending/av_pending 로 판정. (busyUser 숨김 제거 — 사용자가 _확인_ 하려고 만지면 더 안 보여서.)
let _navSpinTimer = null;
async function _navSpinTick() {
  let d = null;
  try { d = await apiClient.getIndexStatus(); } catch (_) {}
  d = d || {};
  // 🔴 2026-06-18: 각 단계의 _live_(지금 실제로 일하는 중) 플래그로 판정. status('active')는 첫
  //   working 단계만 켜져서 preview(ffmpeg)가 photo 와 동시에 돌아도 안 떴음 → live 로 각각 켬.
  const stLive = {};
  (d.stages || []).forEach(s => { stLive[s.id] = !!s.live; });
  const live = (id) => !!stLive[id];
  // 카테고리 ← 단계 매핑 (av=영상+음악 / thumb=사진·영상 공용 prewarm / preview=영상 클립굽기).
  // 🔴 키 = 메뉴 nav id(DOM data-spin-id). 백엔드 stage 와 이름 다른 것 주의:
  //   메뉴 "places"(복수) ↔ stage "place"(단수) / 영상 = vthumb(영상 포스터)+preview(클립).
  const cat = {
    photo: live("photo") || live("thumb"),                  // thumb = 사진 작은 썸(영상 분리됨)
    video: live("av") || live("vthumb") || live("preview"), // vthumb=영상 포스터, preview=영상 클립
    audio: live("av"),
    places: live("place"),   // 🆕 장소 정리(역지오코딩) 중 → 장소 메뉴 스피너
    doc: false,              // 문서는 굽기 없음
  };
  for (const id of ["photo", "video", "audio", "places", "doc"]) {
    const el = document.querySelector(`.cbx-nav-spin[data-spin-id="${id}"]`);
    if (el) el.hidden = !cat[id];
  }
}
function _startNavSpin() {
  if (_navSpinTimer) return;
  _navSpinTick();
  _navSpinTimer = setInterval(_navSpinTick, 2000);   // 로컬 COUNT 쿼리라 가벼움
}
try { window.cbxStartNavSpin = () => _startNavSpin(); } catch (_) {}

// 🔴 2026-06-18: hub 활동 하트비트 — 사용자가 _허브를 만지는 동안_(스크롤/휠/포인터/키) 굽기(ffmpeg/
//   prewarm)를 멈추게 한다. 격자 스크롤 시 썸네일이 이미 캐시면 thumb 엔드포인트를 안 거쳐(=fetch 0)
//   백엔드가 '사용중'인 걸 몰랐음 → 풀스크린만 멈추고 스크롤은 안 멈추던 버그. 이 ping 으로 보장.
//   throttle 1.2s (서버 idle 임계 5s 보다 짧아 연속 사용 중엔 항상 idle 아님 = 굽기 멈춤).
let _lastActivePing = 0;
function _pingActive() {
  let now = 0;
  try { now = performance.now(); } catch (_) { now = 0; }
  if (now - _lastActivePing < 1200) return;
  _lastActivePing = now;
  try { fetch("/api/main/ping-active", { cache: "no-store", keepalive: true }).catch(() => {}); } catch (_) {}
}
let _activeBound = false;
function _bindActivityHeartbeat() {
  if (_activeBound) return;
  _activeBound = true;
  // capture:true → 격자 내부 스크롤 컨테이너의 스크롤까지 잡음(버블 안 해도).
  ["scroll", "wheel", "pointerdown", "keydown", "pointermove"].forEach(ev => {
    try { document.addEventListener(ev, _pingActive, { capture: true, passive: true }); } catch (_) {}
  });
}
try { window.cbxPingActive = () => _pingActive(); } catch (_) {}

// 🔴 채팅(iframe) HEVC 영상 → 부모 허브가 mpv 풀스크린 뷰어로 재생(WebView2 HEVC 불가 대응). 2026-06-07
//   단일 item 만 넘김(params.items) → _gridState 안 건드림. 닫으면 채팅으로 복귀.
try {
  window.cbxPlayVideoNative = (id) => {
    if (id == null) return;
    const item = { id: String(id), path: String(id), type: "video" };
    viewRouter.switch("fullscreen", { items: [item], startIdx: 0, returnView: "chat" });
  };
} catch (_) {}

// 🔵 2026-06-07: PC 채팅 영상(인덱스에 없음) = 절대경로로 mpv 풀스크린 재생.
//   인덱싱/HEVC 판별 불필요 — hub 영상과 동일하게 libmpv 가 전부 처리. 닫으면 채팅 복귀.
try {
  window.cbxPlayChatVideo = (path) => {
    if (!path) return;
    const name = String(path).split(/[\\/]/).pop() || "영상";
    const item = { id: null, type: "video", nativePath: String(path), filename: name, name };
    viewRouter.switch("fullscreen", { items: [item], startIdx: 0, returnView: "chat" });
  };
} catch (_) {}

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
  // 🔵 2026-06-23 뷰포트(문서) 스크롤바가 index.html 의 color-scheme:dark 탓에 _라이트에서도 검정_ 으로
  //   뜨던 것 fix. 자손 ::-webkit-scrollbar(흰 트랙)와 달리 _뷰포트 스크롤바_ 는 루트 color-scheme 을 따름.
  //   + html/body 하드코딩 배경(#000)도 테마 따라가게 → 콘텐츠 미커버 우측 빈영역이 검게 보이던 것 해결.
  try {
    const _lt = (theme === "light");
    document.documentElement.style.colorScheme = _lt ? "light" : "dark";
    document.documentElement.style.background = _lt ? "#ffffff" : "#000000";
  } catch (_) {}
  localStorage.setItem(THEME_KEY, theme);
  _applyTitlebar(theme !== "light");
  // 채팅 iframe(tray-view) 도 같은 테마로 동기화 (마운트 중일 때만 효과). (2026-06-02)
  try { if (window.cbxSyncChatTheme) window.cbxSyncChatTheme(theme); } catch (e) {}
}
// 칸5-S-2: 설정 뷰가 테마 변경 시 호출.
try { window.cbxApplyTheme = _applyTheme; } catch (e) {}

// ＋가져오기 → 폰에서 (QR 모달). 같은 Wi-Fi 폰 카메라로 스캔 → /mobile 진입. (Phase D-2d-2)
// 창 전체 드롭 오버레이 — 시각만(실제 OS 경로 추출/추가는 pywebview Python _bind_hub_drop_handler).
//   tray-view 의 검증된 패턴 재사용: JS 는 navigation 차단 + 오버레이, Python 이 path-only 추가.
// 채팅 임베드 iframe — 드래그 중엔 _투명화(pointer-events:none)_ 해서 드롭이 hub 문서로 떨어지게.
//   (iframe 안에선 pywebview 가 파일 경로를 못 줌 + 옛 드래그 레이어가 가로채던 문제 근본 차단.) 2026-06-05
function _chatIframe() { return document.querySelector("iframe.cv-iframe"); }
function _dropOverlayActivate() {
  const ov = document.getElementById("cbx-drop-overlay");
  if (ov) ov.classList.add("active");
  const ifr = _chatIframe();
  if (ifr) ifr.style.pointerEvents = "none";
}
function _dropOverlayDeactivate() {
  const ov = document.getElementById("cbx-drop-overlay");
  if (ov) ov.classList.remove("active");
  const ifr = _chatIframe();
  if (ifr) ifr.style.pointerEvents = "";   // 드래그 끝 → 채팅 클릭 복구
}
function _installDropOverlay() {
  if (document.getElementById("cbx-drop-overlay")) return;
  const ov = document.createElement("div");
  ov.id = "cbx-drop-overlay";
  ov.innerHTML = `<div class="cbx-drop-inner">📥 여기에 놓아 추가</div>`;
  document.body.appendChild(ov);
  let t = null;
  const hasFiles = (e) => e.dataTransfer && e.dataTransfer.types &&
    Array.prototype.indexOf.call(e.dataTransfer.types, "Files") >= 0;
  // 🔴 dragenter 에서 _즉시_ 활성 + dropEffect=copy (마우스 이동 없이도 바로 드롭존). 2026-06-05
  window.addEventListener("dragenter", (e) => {
    e.preventDefault();
    if (hasFiles(e)) {
      try { e.dataTransfer.dropEffect = "copy"; } catch (_) {}
      _dropOverlayActivate();
      clearTimeout(t);
      t = setTimeout(_dropOverlayDeactivate, 500);
    }
  });
  window.addEventListener("dragover", (e) => {
    e.preventDefault();
    try { e.dataTransfer.dropEffect = "copy"; } catch (_) {}
    if (hasFiles(e)) {
      _dropOverlayActivate();
      // 드래그가 _멈추면_(창 밖 이탈 등) 자동 숨김 + iframe 클릭 복구.
      clearTimeout(t);
      t = setTimeout(_dropOverlayDeactivate, 500);
    }
  });
  window.addEventListener("dragleave", (e) => {
    if (e.relatedTarget === null) { clearTimeout(t); t = setTimeout(_dropOverlayDeactivate, 80); }
  });
  window.addEventListener("drop", (e) => { e.preventDefault(); clearTimeout(t); _dropOverlayDeactivate(); });
}

// 🔵 2026-06-19 ＋추가 = 버튼 위 팝오버(크롬 ＋메뉴식) 4선택 (폰QR/폴더/파일/드래그). 페이지 진입 X.
function _afterAdd() {
  try { window.cbxInvalidateGridCache && window.cbxInvalidateGridCache(); } catch (_) {}
  try { _refreshStorageWidget(); } catch (_) {}
  try { if (stateStore.get("view") === "grid") viewRouter.switch("grid"); } catch (_) {}
}
async function _addFolderDialog() {
  if (!(window.pywebview && window.pywebview.api && window.pywebview.api.pick_folder)) { _toast("폴더 선택은 앱에서만 돼요"); return; }
  let path = null;
  try { path = await window.pywebview.api.pick_folder("사진 폴더 선택"); } catch (_) {}
  if (!path) return;
  _toast("폴더 추가 중…");
  try {
    const r = await apiClient.addSource(path);
    if (r && r.ok) { _toast(`‘${r.label}’ 추가됨 (${r.scanned}장)`); _afterAdd(); }
    else if (r && r.error === "drive_root") _toast("드라이브 전체는 추가할 수 없어요 — 사진 폴더를 골라주세요");
    else if (r && r.error === "system_folder") _toast("시스템 폴더는 추가할 수 없어요");
    else _toast("폴더 추가 실패: " + ((r && r.error) || "응답없음"));
  } catch (e) { _toast("폴더 추가 실패"); }
}
async function _addFilesDialog() {
  if (!(window.pywebview && window.pywebview.api && window.pywebview.api.add_files_dialog)) { _toast("파일 추가는 앱에서만 돼요"); return; }
  _toast("파일 추가 중…");
  try {
    const r = await window.pywebview.api.add_files_dialog();
    if (r && r.ok && r.count) { _toast(`파일 ${r.count}개 추가됨`); _afterAdd(); }
    else if (!(r && r.ok)) _toast("파일 추가 실패");
  } catch (e) { _toast("파일 추가 실패"); }
}
async function _loadQrInto(img) {
  if (!img) return;
  try {
    const r = await fetch("/api/mobile/qrcode-info", { cache: "no-store" });
    const j = await r.json();
    img.src = j.qr_image_url || "/api/mobile/qrcode";
    if (j && typeof j.url === "string" && j.url.includes("?u=")) {
      try {
        const es = await apiClient.getExternalStatus();
        if (es && es.enabled === false) {
          const v = await apiClient.externalVerify();
          if (v && v.reachable) _toast("폰 전송을 위해 외부 연결을 켰어요");
        }
      } catch (_) {}
    }
  } catch (e) { img.src = "/api/mobile/qrcode"; }
}
function _openQrModal() {
  document.getElementById("cbx-qr-modal")?.remove();
  const m = document.createElement("div");
  m.id = "cbx-qr-modal"; m.className = "cbx-qr-modal";
  m.innerHTML =
    `<div class="cbx-qrm-card">` +
      `<button class="cbx-qrm-x" type="button" aria-label="닫기">✕</button>` +
      `<div class="cbx-qrm-qrbox"><img class="cbx-qrm-img" alt="QR"></div>` +
      `<h2 class="cbx-qrm-t">폰 사진을 PC로 가져오기</h2>` +
      `<p class="cbx-qrm-sub">같은 Wi-Fi에서 원본 그대로 빠르게 · 앱·로그인 없음</p>` +
      `<ol class="cbx-qrm-steps">` +
        `<li><span class="cbx-qrm-n">1</span>폰에서 카메라를 열어주세요</li>` +
        `<li><span class="cbx-qrm-n">2</span>같은 Wi-Fi에서 위 QR 코드를 스캔하세요</li>` +
        `<li><span class="cbx-qrm-n">3</span>폰에서 가져올 사진을 선택하세요</li>` +
      `</ol>` +
    `</div>`;
  document.body.appendChild(m);
  const close = () => { m.remove(); document.removeEventListener("keydown", onKey, true); };
  const onKey = (e) => { if (e.key === "Escape") close(); };
  m.addEventListener("click", (e) => { if (e.target === m) close(); });
  m.querySelector(".cbx-qrm-x").addEventListener("click", close);
  document.addEventListener("keydown", onKey, true);
  _loadQrInto(m.querySelector(".cbx-qrm-img"));
}
function _showDropInvite() {
  const ov = document.getElementById("cbx-drop-overlay");
  if (!ov) { _toast("창에 파일을 끌어다 놓으면 추가돼요"); return; }
  const inner = ov.querySelector(".cbx-drop-inner");
  ov.classList.add("active", "inviting");
  if (inner) inner.innerHTML = "📥 사진·영상·문서·폴더를<br>여기로 끌어다 놓으세요<br><span class=\"cbx-drop-ready\">● 준비됨 · 클릭하면 닫힘</span>";
  const close = () => {
    ov.classList.remove("active", "inviting");
    if (inner) inner.innerHTML = "📥 여기에 놓아 추가";
    ov.removeEventListener("click", close);
    document.removeEventListener("keydown", onKey, true);
  };
  const onKey = (e) => { if (e.key === "Escape") close(); };
  ov.addEventListener("click", close);
  document.addEventListener("keydown", onKey, true);
}
function _showAddPopover(anchor) {
  document.getElementById("cbx-add-pop")?.remove();
  const pop = document.createElement("div");
  pop.id = "cbx-add-pop"; pop.className = "cbx-add-pop";
  const _ap = {
    phone: _SVG('<rect x="5" y="2" width="14" height="20" rx="2.5"/><path d="M11 18h2"/>'),
    folder: _SVG('<path d="M4 20h16a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-8l-2-2H4a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2Z"/>'),
    file: _SVG('<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6"/><path d="M9 14h6M9 17h4"/>'),
    drop: _SVG('<path d="M3 3l7 17 2-7 7-2L3 3z"/>'),
  };
  pop.innerHTML =
    `<button class="cbx-ap-item" data-act="phone" type="button"><span class="cbx-ap-ico">${_ap.phone}</span>폰에서 가져오기</button>` +
    `<button class="cbx-ap-item" data-act="folder" type="button"><span class="cbx-ap-ico">${_ap.folder}</span>폴더 추가</button>` +
    `<button class="cbx-ap-item" data-act="file" type="button"><span class="cbx-ap-ico">${_ap.file}</span>파일 추가</button>` +
    `<button class="cbx-ap-item" data-act="drop" type="button"><span class="cbx-ap-ico">${_ap.drop}</span>드래그 앤 드롭</button>`;
  document.body.appendChild(pop);
  const r = anchor.getBoundingClientRect();
  pop.style.left = Math.round(r.right + 8) + "px";
  pop.style.top = Math.round(r.top) + "px";
  requestAnimationFrame(() => {
    const pr = pop.getBoundingClientRect();
    if (pr.bottom > window.innerHeight - 8) pop.style.top = Math.max(8, window.innerHeight - pr.height - 8) + "px";
    if (pr.right > window.innerWidth - 8) pop.style.left = Math.max(8, Math.round(r.left - pr.width - 8)) + "px";
  });
  const close = () => { pop.remove(); document.removeEventListener("click", outside, true); document.removeEventListener("keydown", onKey, true); };
  const outside = (e) => { if (!pop.contains(e.target) && !anchor.contains(e.target)) close(); };
  const onKey = (e) => { if (e.key === "Escape") close(); };
  pop.querySelectorAll(".cbx-ap-item").forEach(b => b.addEventListener("click", () => {
    const act = b.dataset.act; close();
    if (act === "phone") _openQrModal();
    else if (act === "folder") _addFolderDialog();
    else if (act === "file") _addFilesDialog();
    else if (act === "drop") _showDropInvite();
  }));
  setTimeout(() => { document.addEventListener("click", outside, true); document.addEventListener("keydown", onKey, true); }, 0);
}

// 🔴 채팅(iframe) 드롭 우회 (2026-06-05) — iframe 안에선 pywebview 가 파일 경로를 못 줌.
//   채팅 iframe 에 드래그가 들어오면(app-v4-tube → window.cbxChatDragEnter) _기존_ 전체 드롭
//   오버레이(#cbx-drop-overlay.active)를 강제 활성화 → pointer-events:auto 로 iframe 을 덮어
//   드롭이 _hub 문서_ 에서 일어나게 함 → pywebview hub drop 핸들러가 경로 추출
//   (view=chat → /pc-to-mobile/drop-paths = 채팅 참조 + 폰 전송).
//   원래 이 오버레이는 hub 창이 dragover 를 받을 때만 켜졌는데, iframe 에 곧장 드래그하면
//   hub 가 dragover 를 못 받아 안 켜지던 게 '채팅 드롭 안 됨'의 원인이었음.
try {
  window.cbxChatDragEnter = () => {
    try {
      if (stateStore.get("view") !== "chat") return;
      // iframe 을 즉시 투명화(pointer-events:none) + hub 오버레이 활성 → 드롭이 hub 문서로.
      //   이후 dragover/drop/dragleave 는 hub window 핸들러가 받아 수명 관리 + iframe 복구.
      _dropOverlayActivate();
    } catch (_) {}
  };
} catch (_) {}

function _navItem({ id, ico, label, soon }) {
  const btn = document.createElement("button");
  btn.className = "cbx-nav-item" + (soon ? " is-soon" : "");
  btn.type = "button";
  btn.dataset.id = id;
  btn.title = label;
  // 사진/영상/음악/문서 = 저장공간 데이터 기준 수량 배지(우측). _refreshStorageWidget 가 채움.
  // 🔵 2026-06-19 사진/영상/음악/문서 우측 수량 배지 _제거_ (사용자: 의미 없음 + 유튜브식 깔끔).
  // 🔴 2026-06-12: '나에게 보내기'(chat) 우측 ⧉ 새창 버튼 — 채팅을 미니창으로 빼고 본체는 트레이로.
  const popout = (id === "chat");
  btn.innerHTML =
    `<span class="cbx-nav-ico">${_ICONS[ico] || ico}</span><span class="cbx-nav-label">${label}</span>` +
    (popout ? `<span class="cbx-nav-popout" role="button" tabindex="-1" aria-label="새 창으로 빼기" title="새 창으로 — 채팅만 띄우고 본체는 트레이로">⧉</span>` : "");
  if (popout) {
    const po = btn.querySelector(".cbx-nav-popout");
    if (po) {
      const _fire = (e) => {
        e.stopPropagation(); e.preventDefault();
        try {
          if (window.pywebview && window.pywebview.api && window.pywebview.api.popout_chat) {
            window.pywebview.api.popout_chat();
          }
        } catch (_) {}
      };
      po.addEventListener("click", _fire);
    }
  }
  return btn;
}

// ───────────────────────────────────────────────────────────────────────────
// 🛠️ 백그라운드 작업현황 위젯 — 항상 보이는 fixed 칩 + "예약작업 내역" 펼침.
//   사용자(2026-06-16): 스크롤해도 안 사라지게 + 현재·다음 작업을 끝날 때까지 계속 표시.
let _bgworkTimer = null;
let _bgworkOpen = false;       // 작업 목록 펼침 상태(사용자 토글, 세션 유지)
function _bgEsc(s) {
  return String(s == null ? "" : s).replace(/[<>&"]/g, c =>
    ({ "<": "&lt;", ">": "&gt;", "&": "&amp;", '"': "&quot;" }[c]));
}
function _bgCountText(s) {
  // 단계별 남은량 텍스트. EXIF=‘N장/개 남음’, 굽기=‘만든수/전체’.
  if (typeof s.current === "number" && typeof s.total === "number" && s.total > 0) {
    return `${s.current.toLocaleString()} / ${s.total.toLocaleString()}`;
  }
  if (typeof s.count === "number" && s.count > 0) {
    return `${s.count.toLocaleString()}${s.unit || ""} 남음`;
  }
  return "";
}
function _renderBgwork(data) {
  const root = document.getElementById("cbx-bgwork");
  if (!root) return;
  const busy = !!(data && data.busy);
  if (!busy) { root.hidden = true; return; }
  root.hidden = false;
  const stages = (data && data.stages) || [];
  const active = stages.find(s => s.status === "active");
  // 접힌 머리 — 현재 작업 + 남은량
  const curLabel = active ? `${active.label}` : "정리 중";
  const curCount = active ? _bgCountText(active) : "";
  const head = root.querySelector(".cbx-bgwork-cur");
  if (head) head.textContent = curCount ? `${curLabel} · ${curCount}` : `${curLabel}…`;
  const tgl = root.querySelector(".cbx-bgwork-toggle");
  if (tgl) tgl.textContent = _bgworkOpen ? "접기 ⌄" : "예약작업 내역 ›";
  // 펼친 목록 — 전체 단계 큐
  const list = root.querySelector(".cbx-bgwork-list");
  if (list) {
    list.hidden = !_bgworkOpen;
    if (_bgworkOpen) {
      list.innerHTML = stages.map(s => {
        const ic = s.status === "done" ? "✓" : (s.status === "active" ? "⏳" : "·");
        let right;
        if (s.status === "done") right = "완료";
        else if (s.status === "active") right = _bgCountText(s) || "진행 중";
        else right = "대기 중";
        const hint = s.status === "active" && s.hint ? `<small class="cbx-bgwork-hint">${_bgEsc(s.hint)}</small>` : "";
        return `<div class="cbx-bgwork-row" data-status="${s.status}">` +
                 `<span class="cbx-bgwork-ic">${ic}</span>` +
                 `<span class="cbx-bgwork-lbl">${_bgEsc(s.label)}${hint}</span>` +
                 `<span class="cbx-bgwork-rt">${_bgEsc(right)}</span>` +
               `</div>`;
      }).join("");
    }
  }
}
async function _bgworkTick() {
  let data = null;
  try { data = await apiClient.getIndexStatus(); } catch (_) {}
  _renderBgwork(data);
  // busy=빠르게(2.5s), idle=느리게(8s) 폴링 — 추가/도착 후 새 작업 곧 잡힘.
  const busy = !!(data && data.busy);
  if (_bgworkTimer) clearTimeout(_bgworkTimer);
  _bgworkTimer = setTimeout(_bgworkTick, busy ? 2500 : 8000);
}
function _installProgressWidget() {
  if (document.getElementById("cbx-bgwork")) return;
  const w = document.createElement("div");
  w.id = "cbx-bgwork";
  w.className = "cbx-bgwork";
  w.hidden = true;
  w.innerHTML =
    `<button class="cbx-bgwork-head" type="button" title="백그라운드 정리 작업">` +
      `<span class="cbx-bgwork-spin" aria-hidden="true"></span>` +
      `<span class="cbx-bgwork-cur">정리 중…</span>` +
      `<span class="cbx-bgwork-toggle">예약작업 내역 ›</span>` +
    `</button>` +
    `<div class="cbx-bgwork-list" hidden></div>`;
  document.body.appendChild(w);
  w.querySelector(".cbx-bgwork-head").addEventListener("click", () => {
    _bgworkOpen = !_bgworkOpen;
    _bgworkTick();   // 즉시 다시 그림
  });
  // 추가/도착/재스캔 후 즉시 새로고침용 훅
  try { window.cbxRefreshBgWork = () => _bgworkTick(); } catch (_) {}
  _bgworkTick();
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
  // 🔵 2026-06-20 첫 실행(저장값 없음) = _윈도우 OS 테마_ 따라감(표준 방식). 사용자가 설정 토글로
  //   바꾸면 그 값이 저장돼 우선. 설치 때 테마 안 물어도 평소 쓰던 테마로 매끄럽게 시작.
  let _savedTheme = localStorage.getItem(THEME_KEY);
  if (_savedTheme !== "light" && _savedTheme !== "dark") {
    try {
      _savedTheme = (window.matchMedia && window.matchMedia("(prefers-color-scheme: light)").matches)
        ? "light" : "dark";
    } catch (_) { _savedTheme = "dark"; }
  }
  document.body.dataset.hubTheme = _savedTheme;
  try {   // 🔵 2026-06-23 뷰포트 스크롤바 + html/body 배경 라이트=흰색(초기 부팅)
    const _lt0 = (_savedTheme === "light");
    document.documentElement.style.colorScheme = _lt0 ? "light" : "dark";
    document.documentElement.style.background = _lt0 ? "#ffffff" : "#000000";
  } catch (_) {}
  _applyTitlebar(_savedTheme !== "light");   // OS 타이틀바도 초기 동기화
  document.body.classList.toggle("cbx-rail-collapsed",
    localStorage.getItem(COLLAPSE_KEY) === "1");

  // ── DOM ──
  const aside = document.createElement("aside");
  aside.className = "cbx-sidebar";

  // 🔵 2026-06-19 상단 = ☰ 접기 + 🔷로고 + 캐치박스 (유튜브 PC앱식 배열).
  const brand = document.createElement("div");
  brand.className = "cbx-brand";
  // ☰ 접기/펼치기 (명시 버튼 — 옛날엔 로고 클릭=접기였는데 숨은 기능이라 분리).
  const collapseBtn = document.createElement("button");
  collapseBtn.className = "cbx-rail-btn cbx-hamburger";
  collapseBtn.type = "button";
  collapseBtn.title = "사이드바 접기/펼치기";
  collapseBtn.setAttribute("aria-label", "사이드바 접기/펼치기");
  collapseBtn.innerHTML =
    '<svg width="24" height="24" viewBox="0 0 24 24" fill="none" aria-hidden="true">' +
    '<path d="M3 6h18M3 12h18M3 18h18" stroke="currentColor" stroke-width="2" stroke-linecap="round"/></svg>';
  // 🔷 로고(블루 타일 + 흰 심볼) — 클릭=새로고침.
  const logoBtn = document.createElement("button");
  logoBtn.className = "cbx-rail-btn cbx-brand-logo";
  logoBtn.type = "button";
  logoBtn.title = "새로고침 — 최신 상태로 + 메모리 정리";
  logoBtn.setAttribute("aria-label", "캐치박스 새로고침");
  logoBtn.innerHTML =
    '<svg width="22" height="22" viewBox="0 0 678 712" aria-hidden="true">' +
    '<path d="M338 23 L615 183 L535 230 L338 116 L142 229 L142 457 L338 570 L535 457 L615 503 L338 663 L61 503 L61 183 Z" fill="currentColor"/>' +
    '<path d="M164 243 L338 343 L512 243 M338 343 L338 544" fill="none" stroke="currentColor" stroke-width="30" stroke-linecap="round" stroke-linejoin="round"/>' +
    '</svg>';
  logoBtn.addEventListener("click", () => { try { location.reload(); } catch (_) {} });
  const brandText = document.createElement("span");
  brandText.className = "cbx-brand-text";
  brandText.textContent = "CatchBox";
  // 🔴 캐치박스 텍스트 클릭 = 전체 새로고침 (메모리 회수 + 최신 데이터). 2026-06-10
  brandText.style.cursor = "pointer";
  brandText.title = "새로고침 — 최신 상태로 + 메모리 정리";
  brandText.addEventListener("click", () => { try { location.reload(); } catch (_) {} });
  brand.append(collapseBtn, logoBtn, brandText);

  // 네비 — 4묶음: ①워크플로우 ②갤러리 ③컬렉션 (구분선으로 묶음 분리)
  const nav = document.createElement("nav");
  nav.className = "cbx-nav";
  const _divider = () => { const d = document.createElement("div"); d.className = "cbx-divider"; return d; };
  NAV_GALLERY.forEach(it => nav.appendChild(_navItem(it)));
  nav.appendChild(_divider());
  NAV_COLLECT.forEach(it => nav.appendChild(_navItem(it)));
  nav.appendChild(_divider());
  NAV_BOTTOM.forEach(it => nav.appendChild(_navItem(it)));

  const spacer = document.createElement("div");
  spacer.className = "cbx-nav-spacer";

  // ── 하단 (마이박스식 2줄): ☁️여유공간 한 줄 + [설정][삭제함] 한 줄 ──
  const bottom = document.createElement("div");
  bottom.className = "cbx-bottom";

  // ☁️ 저장 공간 위젯 — 받은파일함 드라이브 여유 + 클릭 시 상세 패널. (2026-06-03)
  const storage = document.createElement("button");
  storage.type = "button";
  storage.className = "cbx-storage";
  storage.title = "저장 공간";
  storage.innerHTML =
    `<span class="cbx-nav-ico">${_ICONS.storage}</span>` +
    `<span class="cbx-storage-body">` +
      `<span class="cbx-storage-sub">저장 공간</span>` +
      `<span class="cbx-storage-bar"><span class="cbx-storage-fill"></span></span>` +
    `</span>`;
  storage.addEventListener("click", _openStoragePanel);

  // [설정][삭제함] 한 줄
  const row = document.createElement("div");
  row.className = "cbx-bottom-row";
  const settingsBtn = _navItem({ id: "settings", ico: "settings", label: "설정" });
  const boxBtn = _navItem(BOTTOM_ROW.find(x => x.id === "box"));
  const trashBtn = _navItem(BOTTOM_ROW.find(x => x.id === "trash"));
  row.append(settingsBtn, boxBtn, trashBtn);

  bottom.append(storage, row);

  aside.append(brand, nav, spacer, bottom);
  document.body.appendChild(aside);
  _refreshStorageWidget();   // 여유공간 비동기 로드
  // 🔴 2026-06-18 메뉴 스피너 폴링 _제거_ (사용자: 빠른데 스피너가 '느리다' 인식 → 역효과).
  _bindActivityHeartbeat();  // hub 만지는 동안(스크롤/포인터) — EXIF 영상패스 양보 핸드셰이크

  // ── 이벤트 ──
  collapseBtn.addEventListener("click", () => {
    const now = document.body.classList.toggle("cbx-rail-collapsed");
    localStorage.setItem(COLLAPSE_KEY, now ? "1" : "0");
    // 콘텐츠 폭이 바뀌므로 격자 재배치(justified-layout) 유도 = resize 발화.
    //   즉시 1회 + 트랜지션(0.18s) 종료 후 1회 보정.
    window.dispatchEvent(new Event("resize"));
    setTimeout(() => window.dispatchEvent(new Event("resize")), 220);
  });

  // ⚙ 설정 = 전용 뷰 (칸5-S-2: 옛 테마 팝오버 폐기 → 설정 뷰에 테마·저장경로·자동실행·알림 등).
  settingsBtn.addEventListener("click", async () => {
    _setActive("settings");
    await viewRouter.switch("settings");
  });

  const _setActive = (id) => {
    aside.querySelectorAll(".cbx-nav-item").forEach(b =>
      b.classList.toggle("is-active", b.dataset.id === id));
  };

  const _onItem = (it) => async () => {
    if (it.soon) { _toast("‘" + it.label + "’ 은(는) 다음 단계에서 연결돼요"); return; }
    // 🎵 음악 = hub 내부 라이브러리(폴더=재생목록). 재생은 별도 플레이어 창(라이브러리에서 염).
    if (it.id === "audio") {
      _setActive(it.id);
      document.body.dataset.hubView = "";
      await viewRouter.switch("musiclib");
      window.scrollTo({ top: 0 });
      return;
    }
    // 🗑 삭제함 = 내박스식 탭 리스트 뷰(사진/영상/음악/문서). 선택→복원/비우기 = 기존 shareCart 툴바.
    if (it.id === "trash") {
      setLocalFilter({ view: "trash" });
      document.body.dataset.hubView = "trash";
      _setActive(it.id);
      await viewRouter.switch("trash");
      window.scrollTo({ top: 0 });
      return;
    }
    if (it.view) {                       // 채팅 등 별도 라우터 뷰 (필터 아님)
      document.body.dataset.hubView = "";   // 삭제함 떠나면 복원/비우기 모드 해제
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

  ALL_NAV.forEach(it => {
    if (it.id === "settings") return;   // 설정은 팝오버라 별도 처리
    const btn = aside.querySelector(`.cbx-nav-item[data-id="${it.id}"]`);
    if (!btn) return;
    // 🔵 2026-06-19 ＋추가 = 페이지 진입 대신 _버튼 위 팝오버_(폰QR/폴더/파일/드래그).
    if (it.id === "import") { btn.addEventListener("click", () => _showAddPopover(btn)); return; }
    btn.addEventListener("click", _onItem(it));
  });

  // 가져오기 = 전용 페이지(import-view). 팝오버 폐기 → _onItem(view:"import") 가 라우팅.

  // 기본 활성 = 사진 (어댑터 기본 필터 type=media 와 일치). 빈 라이브러리면 bootstrap 이 import 로 진입.
  _setActive("photo");

  _installShareCartBar();
  _installDropOverlay();   // 창 전체 드롭 시각 오버레이 (실제 추가는 pywebview Python)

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
      // 🔵 2026-06-08: 채팅 뷰면 격자(최근)로 끊지 않음 — 채팅 첨부 사진이 채팅 폴더에
      //   인덱싱돼도 '나에게 보내기'를 벗어나 최근으로 튀던 버그 fix. (채팅 첨부 = 라이브러리 도착 아님)
      //   nav active(동기 설정) + stateStore.view(비동기) 둘 다 확인 → 포커스 레이스 방지.
      if (r && r.changed) {
        try { window.cbxInvalidateGridCache?.(); } catch (_) {}                 // 인덱스 변함 → 뷰 캐시 무효
        try { await _refreshStorageWidget(); } catch (_) {}                      // 🔴 2026-06-16 버그fix: 삭제/추가 후 사이드바 카운트도 갱신
      }
      // 🔴 2026-06-18 (사용자 결정): 포커스 복귀 재스캔 시 _그리드로 강제 이동 안 함_. 옛 동작은
      //   _어느 메뉴에 있든_ switch("grid") 로 튕겨, 문서/음악 보다가 _캡쳐 한 번_ 하면(포커스 복귀+
      //   새 파일 감지) 무거운 사진 그리드로 강제 이동→멈춤. 이제 _이미 사진 그리드를 보고 있을 때만_
      //   제자리 새로고침(다른 메뉴는 데이터만 갱신, 화면은 그대로).
      if (r && r.changed && stateStore.get("view") === "grid"
          && !document.querySelector(".fs-root")) {
        await viewRouter.switch("grid");
      }
    } catch (e) { /* 무시 */ }
  };
  window.addEventListener("focus", _rescanOnReturn);
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState === "visible") _rescanOnReturn();
  });

  // 💾 외장하드/USB 자동 인식 (2026-06-16) — _새로 등장한_ 드라이브 감지 → '추가할까요?' 팝업.
  //   🔴 확장가능: 특정 글자 하드코딩 X. '시작 시 드라이브 집합' vs '지금' 비교 → 새 것만(C:·CD·네트워크는 백엔드서 제외).
  //   C:만 있는 PC=외장하드 D: 새로 등장 / D:파티션 있는 PC=D:는 시작부터라 무시, 외장하드 E: 등장 → 글자 무관 감지.
  let _knownDrives = null;
  let _srcConn = null;                 // {"D:": true/false} — source 드라이브 연결상태(직전 poll)
  let _reconnecting = false;           // 재연결 재스캔 진행 중(중복 방지)
  let _reconnectPrompt = false;        // 🔵 2026-06-19 재연결 '연결할까요?' 확인창 떠있음(중복 방지)
  const _driveDismissed = new Set();   // 이번 세션 한 번 물어본 드라이브(예/아니오 무관, 재팝업 방지)
  const _escD = (s) => String(s || "").replace(/[<>&"]/g, c => ({ "<": "&lt;", ">": "&gt;", "&": "&amp;", '"': "&quot;" }[c]));
  async function _pollDrives() {
    let drives = [], sourceDrives = [];
    try {
      const r = await fetch("/api/main/drives", { cache: "no-store" });
      const j = await r.json();
      drives = (j && j.drives) || [];
      sourceDrives = (j && j.sourceDrives) || [];
    } catch (_) { return; }
    const cur = new Set(drives.map(d => d.letter));
    const firstRun = (_knownDrives === null);

    // ── 🔌 source 외장하드 연결/해제 감지 (첫 호출은 baseline 만) ──
    const conn = {};
    sourceDrives.forEach(s => { conn[s.letter] = !!s.connected; });
    if (!firstRun && _srcConn) {
      for (const letter in conn) {
        if (_srcConn[letter] === true && conn[letter] === false) _onSourceDisconnect(letter);
        else if (_srcConn[letter] === false && conn[letter] === true) _onSourceReconnect(letter);
      }
    }
    _srcConn = conn;

    if (firstRun) {
      _knownDrives = cur;
      // 🆕 2026-06-17: 최초 실행 시 _이미 꽂혀 있는_ 미등록 드라이브도 한 번 안내(첫 사용자 외장하드).
      //   옛 코드는 첫 호출을 baseline 으로만 써서 시작부터 꽂힌 외장하드는 영영 안 물었음(사용자 지적).
      //   '안 묻기'(declined)는 백엔드가 /main/drives 에서 이미 걸러냄.
      const present = drives.find(d => !d.isSource && !_driveDismissed.has(d.letter));
      if (present) _promptDrive(present);
      return;
    }
    const fresh = drives.find(d => !_knownDrives.has(d.letter) && !d.isSource && !_driveDismissed.has(d.letter));
    _knownDrives = cur;                                          // 분리된 것도 반영
    if (fresh) _promptDrive(fresh);
  }
  // 🔌 외장하드 분리 — 메시지만(재스캔 X = 불필요한 재로딩 방지). 캐시 썸네일로 계속 감상.
  function _onSourceDisconnect(letter) {
    _driveNotice(`🔌 ${letter} 분리됨 · 썸네일은 계속 표시`, { kind: "off", autohide: 6000 });
    // 🔴 분리 = 카운트/격자 갱신 (C 불변, D는 캐시된 만큼으로). 재스캔은 안 함(불필요한 재로딩 방지).
    try { window.cbxInvalidateGridCache?.(); } catch (_) {}
    try { _refreshStorageWidget(); } catch (_) {}          // 사이드바 카운트 즉시 갱신
    try { window.cbxRefreshBgWork?.(); } catch (_) {}       // 진행 위젯 총량 갱신
    // 격자가 떠 있으면 다시 그려 분리된 미캐시 항목 숨김 (풀스크린/채팅 중이면 방해 X)
    if (stateStore.get("view") === "grid" && !document.querySelector(".fs-root")) {
      try { viewRouter.switch("grid"); } catch (_) {}
    }
  }
  // 🔌 외장하드 재연결 — 메시지 + 재스캔 + 준비되면 새로고침.
  // 🔵 2026-06-19 (사용자 요청): 외장하드 _재연결_ 시에도 _항상 "연결할까요?" 확인_.
  //   외장하드 자주 꽂는 사람이 매번 자동 스캔/작업 도는 게 귀찮을 수 있어 → [연결] 눌러야 진행.
  async function _onSourceReconnect(letter) {
    if (_reconnecting || _reconnectPrompt) return;   // 재스캔 중 or 확인창 떠있으면 중복 방지
    _reconnectPrompt = true;
    _confirmDialog({
      title: `🔌 ${_escD(letter)} 연결됨`,
      body: `<b>${_escD(letter)}</b> 드라이브가 다시 연결됐어요. 사진·영상을 불러올까요?<br>` +
            `<small>(못 끝낸 정리·미리보기 작업을 이어서 진행해요)</small>`,
      okLabel: "연결",
      cancelLabel: "건너뛰기",
      onCancel: () => {
        _reconnectPrompt = false;
        _driveNotice(`🔌 ${letter} 건너뜀 · 캐시로 계속 감상`, { kind: "off", autohide: 4000 });
      },
      onOk: async () => {
        _reconnectPrompt = false;
        _reconnecting = true;
        _driveNotice(`🔌 ${letter} 연결됨 · 사진 준비 중…`, { kind: "on", autohide: 0, spin: true });
        try { await apiClient.rescan(); } catch (_) {}
        try { window.cbxInvalidateGridCache?.(); } catch (_) {}
        try { await _refreshStorageWidget(); } catch (_) {}
        try { window.cbxRefreshBgWork?.(); } catch (_) {}            // 새 항목 정리작업 → 위젯 갱신
        // 풀스크린/채팅 중이 아니면 그리드 새로고침(준비된 사진 반영)
        if (!document.querySelector(".fs-root") && stateStore.get("view") !== "chat") {
          try { await viewRouter.switch("grid"); } catch (_) {}
        }
        _driveNotice(`✅ ${letter} 준비 완료 — 새 사진이 반영됐어요`, { kind: "on", autohide: 4000 });
        _reconnecting = false;
      },
    });
  }
  // 연결/해제 알림 — 작업현황 위젯 자리(우하단)에 표시.
  function _driveNotice(msg, opts = {}) {
    let n = document.getElementById("cbx-drive-notice");
    if (!n) {
      n = document.createElement("div");
      n.id = "cbx-drive-notice";
      n.className = "cbx-drive-notice";
      document.body.appendChild(n);
    }
    n.innerHTML = (opts.spin ? `<span class="cbx-dn-spin"></span>` : "") +
                  `<span>${_escD(msg)}</span>`;
    n.dataset.kind = opts.kind || "";
    n.classList.add("show");
    clearTimeout(n._timer);
    if (opts.autohide) n._timer = setTimeout(() => n.classList.remove("show"), opts.autohide);
  }
  function _promptDrive(d) {
    _driveDismissed.add(d.letter);   // 이번 세션 재팝업 X ('나중에' = 다음 실행 때 다시 물음)
    const name = d.label ? `${_escD(d.label)} (${d.letter})` : `${d.letter} 드라이브`;
    const ico = d.type === "removable" ? "🔌 USB" : "💾 외장하드";
    _confirmDialog({
      title: `${ico} 발견`,
      body: `<b>${name}</b> 에서 사진·영상을 발견했어요. 캐치박스에 추가할까요?<br>` +
            `<small>(원본은 그대로, 참조만 — 분리해도 캐시로 계속 감상)</small>`,
      okLabel: "추가",
      cancelLabel: "나중에",
      extraLabel: "이 드라이브는 안 묻기",
      // 🆕 '안 묻기' = 볼륨시리얼을 백엔드에 영속 기억(다음 실행에도 안 물음).
      onExtra: async () => {
        try {
          await fetch("/api/main/drive-decline", {
            method: "POST", headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ serial: d.volume_serial || "", drive: d.letter }),
          });
        } catch (_) {}
        _toast(`${d.letter} 드라이브는 다시 묻지 않을게요`);
      },
      onOk: async () => {
        _toast("추가 중…");
        try {
          const r = await apiClient.addSource(d.root);
          if (r && r.ok) {
            _toast(`‘${r.label}’ 추가됨 (${r.scanned}장)`);
            // 🔴 2026-06-18 (사용자 결정): 폴더 추가 후 _최근추가로 자동 이동 안 함_(자동이동 전면 해제).
            //   데이터·카운트만 갱신하고 화면은 그대로. 그리드 보고 있으면 제자리 새로고침.
            try { window.cbxInvalidateGridCache?.(); } catch (_) {}
            try { await _refreshStorageWidget(); } catch (_) {}   // 사이드바 카운트 즉시 갱신
            try { window.cbxRefreshBgWork?.(); } catch (_) {}     // 새 정리작업 → 위젯 갱신
            if (stateStore.get("view") === "grid") {
              try { await viewRouter.switch("grid"); } catch (_) {}
            }
          } else { _toast("추가 실패: " + ((r && r.error) || "응답없음")); }
        } catch (e) { _toast("추가 실패"); }
      },
    });
  }
  setInterval(_pollDrives, 5000);   // 5초마다 — 드라이브 열거는 가벼움
  _pollDrives();

  // 🔴 2026-06-17 작업현황 위젯 _제거_ (사용자 결정): 캐시작업은 원래 안 보여주는 게 맞음.
  //   JPG 전환으로 굽기가 5~8분이라 UI 불필요, 5초 클립 돌면 다 된 신호. 정지버튼도 불필요
  //   (멈춤은 모바일 전송 중 arrival_check 만). C:\ 통째 마운트 막혀있어 폭주 위험도 없음.
  //   _installProgressWidget() 미호출 → window.cbxRefreshBgWork 미정의 → 다른 곳의 ?.() 은 안전 no-op.

  // Phase D-final-2: 모바일 히어로 도착 시 백엔드(_mobile_chat_upload)가 evaluate_js 로 호출.
  //   채팅의 "도착 즉시 썸네일" 출구를 그리드에 동일 적용 (WS 대신 evaluate_js = 검증된 경로).
  //   - 이미 사진 그리드면 → _재로드 없이_ 맨 앞에 prepend (실시간 차오름).
  //   - 다른 페이지/필터면 → 사진으로 전환 (DB 최신이라 새 사진이 위에 뜸).
  // 🔴 Phase D-final 안정화: 전송 완료 시 _백엔드_(_do_arrival_flush)가 창 소환 후 이걸 호출.
  //   rescan(DB 최신) + 사진 그리드 렌더. 전송완료 판정/창소환은 백엔드가 담당
  //   (창 숨김 시 프론트 setTimeout 이 throttle 돼 불안정 → 백엔드 디바운스로 옮김).
  window.cbxArrivalFlush = async () => {
    try { await apiClient.rescan(); } catch (e) { /* 무시 */ }
    try { window.cbxInvalidateGridCache?.(); } catch (_) {}   // 새 도착분 → 뷰 캐시 무효
    try { window.cbxRefreshBgWork?.(); } catch (_) {}         // 도착 = 새 정리작업 → 위젯 즉시 갱신
    try { await _refreshStorageWidget(); } catch (_) {}       // 🔴 2026-06-16 버그fix: 도착 후 사이드바 카운트 갱신
    // 🔵 2026-06-19 (사용자 요청 부활): _전송 완료_ 시 방금 받은 분류로 이동 → 도착 확인.
    //   DB added_at 기준 최근 도착 타입을 조회: 사진/영상 하나라도 → 최근추가, 아니면 문서→문서 / 음악→음악.
    //   (cbxArrivalFlush 는 _모바일 전송 완료_ 에만 호출 — 캡쳐 자동저장은 _rescanOnReturn 별도라 안 튐.)
    let _types = [];
    try {
      const r = await fetch("/api/main/recent-types?within=300", { cache: "no-store" });
      const j = await r.json();
      _types = (j && j.types) || [];
    } catch (_) {}
    const _nav = (id) => aside.querySelector(`.cbx-nav-item[data-id="${id}"]`);
    // 🆕 2026-06-21 사용자가 _뭔가 보고 있는 중_이면 도착 분류로 _이동하지 않음_:
    //   ① 문서 탭 뷰어(#dl-pv)  ② 사진/영상 풀스크린(.fs-root / view=fullscreen)
    //   ③ 방금(≤6초) cbxOpenFile 로 연 뷰어(드롭→풀스크린과 플러시의 레이스 차단).
    //   → 드래그앤드롭으로 파일 추가하면 _풀스크린만_ 뜨고 최근추가로 튕기지 않음.
    //     (보던 게 없을 때만 = 모바일 전송처럼만 최근추가/문서/음악으로 안내.)
    const _docViewerOpen = (() => { const ov = document.getElementById("dl-pv"); return !!ov && ov.style.display !== "none"; })();
    const _fullscreenOpen = (() => { try { return stateStore.get("view") === "fullscreen" || !!document.querySelector(".fs-root"); } catch (_) { return false; } })();
    const _justOpenedViewer = (() => { try { return (Date.now() - (window.__cbxViewerOpenedAt || 0)) < 6000; } catch (_) { return false; } })();
    const _viewerOpen = _docViewerOpen || _fullscreenOpen || _justOpenedViewer;
    try {
      if (_viewerOpen) { /* 보는 중 — 이동하지 않음 */ }
      else if (_types.includes("photo") || _types.includes("video")) _nav("recent")?.click();
      else if (_types.includes("doc")) _nav("doc")?.click();
      else if (_types.includes("audio")) _nav("audio")?.click();
      else if (stateStore.get("view") === "grid") await viewRouter.switch("grid");
    } catch (e) { /* 무시 */ }
    _refreshStorageWidget();   // 업로드로 디스크 사용량 변함 → 여유공간 갱신
  };
}
