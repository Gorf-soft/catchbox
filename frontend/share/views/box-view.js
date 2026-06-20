/**
 * views/box-view.js — 📦 내 박스 = 탐색기 드릴다운 (네이버 마이박스 "내 파일" 식). 칸5-S-5 (2026-06-05).
 *
 * 루트 = 등록된 출처(받은파일함/채팅/연결 폴더) 폴더 목록 + ＋폴더 추가.
 * 폴더 클릭 → 그 안의 하위폴더 + 파일 (rel 기반 드릴다운, breadcrumb 으로 상위 이동).
 * 파일 = 체크박스 선택(전체/개별) → 하단 바(공유박스 만들기·즐겨찾기·다운로드·삭제) = shareCart 재사용.
 *   파일 클릭(체크 아님): 사진·영상 = 앱 내 풀스크린 / 문서·음악·기타 = 윈도우 기본앱.
 * 정렬 = 폴더 먼저 + 최신순(mtime). 리스트 보기 한 가지. (PC 환경 — 탐색기 기능은 윈도우가 담당)
 */

import { apiClient } from "../core/api-client.js";
import { viewRouter } from "../core/view-router.js";
import { shareCart } from "../core/share-cart.js";
import { stateStore } from "../core/state-store.js";

let _container = null;
let _src = null;     // 현재 소스 {id,label,path} (null=루트). 모듈 보존 → 풀스크린 복귀 시 위치 유지.
let _dir = "";       // 현재 상대 폴더
let _unsub = null;
let _folders = [];   // 현재 폴더 목록 (ids 포함 — 폴더 선택용)
let _files = [];     // 현재 파일 목록

function _folderSelected(f) {
  return (f.ids || []).length > 0 && f.ids.every(id => shareCart.has(String(id)));
}
function _allSelected() {
  const n = _files.length + _folders.length;
  if (n === 0) return false;
  return _files.every(it => shareCart.has(String(it.id))) && _folders.every(_folderSelected);
}

function _extChip(filename) {
  const m = /\.([^.\\/]+)$/.exec(filename || "");
  const ext = (m ? m[1] : "FILE").toUpperCase().slice(0, 4);
  return `<span class="bx-ext">${_esc(ext)}</span>`;
}

function _esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}
function _toast(m) { try { window.cbxToast && window.cbxToast(m); } catch (_) {} }
function _navActive() {
  document.querySelectorAll(".cbx-nav-item").forEach(b =>
    b.classList.toggle("is-active", b.dataset.id === "box"));
}
function _fmtSize(n) {
  n = n || 0;
  if (n < 1024) return n + " B";
  if (n < 1024 * 1024) return (n / 1024).toFixed(0) + " KB";
  if (n < 1024 * 1024 * 1024) return (n / 1024 / 1024).toFixed(1) + " MB";
  return (n / 1024 / 1024 / 1024).toFixed(2) + " GB";
}
function _fmtDate(sec) {
  if (!sec) return "";
  try {
    const d = new Date(sec * 1000);
    const p = (x) => String(x).padStart(2, "0");
    return `${d.getFullYear()}.${p(d.getMonth() + 1)}.${p(d.getDate())}`;
  } catch (_) { return ""; }
}

// ── 루트: 출처 폴더 목록 ──────────────────────────────────────
// 깔끔한 라인 아이콘 (이모지 대체)
const _ICO = {
  folder: '<svg viewBox="0 0 24 24" width="22" height="22" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z"/></svg>',
  photo: '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round"><rect x="3" y="4" width="18" height="16" rx="2"/><circle cx="8.5" cy="9" r="1.4" fill="currentColor" stroke="none"/><path d="M4 16l4.5-4 3.5 3 3-2.5L20 16"/></svg>',
  video: '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round"><rect x="3" y="5" width="18" height="14" rx="2"/><path d="M10 9l5 3-5 3z" fill="currentColor" stroke="none"/></svg>',
  audio: '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M9 18V6l10-2v12"/><circle cx="6.5" cy="18" r="2.5"/><circle cx="16.5" cy="16" r="2.5"/></svg>',
  doc: '<svg viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round"><path d="M6 3h8l4 4v14a0 0 0 0 1 0 0H6a0 0 0 0 1 0 0z"/><path d="M14 3v4h4"/></svg>',
  star: '<svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round"><path d="M12 3.5l2.6 5.3 5.9.9-4.3 4.1 1 5.8L12 17.9 6.8 19.6l1-5.8L3.5 9.7l5.9-.9z"/></svg>',
  share: '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M9 13.5l6-3M9 13.5a2.5 2.5 0 1 1-2.5-2.5M9 13.5a2.5 2.5 0 1 0-2.5 2.5M15 10.5a2.5 2.5 0 1 0 2.5-2.5M15 16.5a2.5 2.5 0 1 0 2.5 2.5M15 16.5l-6-3"/></svg>',
  trash: '<svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"><path d="M4 7h16M9 7V5a1 1 0 0 1 1-1h4a1 1 0 0 1 1 1v2M6 7l1 13a1 1 0 0 0 1 1h8a1 1 0 0 0 1-1l1-13"/></svg>',
};

function _typeChips(counts) {
  const c = counts || {};
  const defs = [["photo", "사진"], ["video", "영상"], ["audio", "음악"], ["doc", "문서"]];
  const chips = defs.filter(([k]) => (c[k] || 0) > 0)
    .map(([k, label]) => `<span class="bx-chip" title="${label} ${c[k]}개">${_ICO[k]}<span>${c[k]}</span></span>`)
    .join("");
  return chips || `<span class="bx-chip bx-chip-empty">0개</span>`;
}

async function _renderRoot() {
  let data = { sources: [] };
  try { data = await apiClient.getSources(); } catch (e) {}
  const srcs = (data && data.sources) || [];
  const rows = srcs.map(s => `
    <div class="bx-row bx-folder" data-src="${s.id}" data-label="${_esc(s.label)}" data-path="${_esc(s.path)}">
      <span class="bx-ico">${_ICO.folder}</span>
      <div class="bx-main">
        <div class="bx-name">${_esc(s.label)}${s.exists ? "" : ` <span class="bx-warn">연결 안 됨</span>`}</div>
        <div class="bx-sub">${_esc(s.path)}</div>
        <div class="bx-chips">${_typeChips(s.counts)}</div>
      </div>
      <div class="bx-acts">
        <button class="bx-fav" data-id="${s.id}" data-label="${_esc(s.label)}" type="button" title="이 폴더 전체를 즐겨찾기에 추가">${_ICO.star}</button>
        <button class="bx-share" data-id="${s.id}" data-label="${_esc(s.label)}" type="button" title="이 폴더를 공유박스로 만들기">${_ICO.share}</button>
        ${s.isDefault ? "" : `<button class="bx-rm" data-id="${s.id}" type="button" title="연결 해제">${_ICO.trash}</button>`}
      </div>
    </div>`).join("");
  _container.innerHTML = `
    <div class="bx-view">
      <div class="bx-head">
        <h2 class="bx-title">📦 내 박스</h2>
        <div class="bx-head-acts">
          <button class="bx-import" id="bx-import" type="button">⬆ 폰에서 가져오기</button>
          <button class="bx-add" id="bx-add" type="button">＋ 폴더 추가</button>
        </div>
      </div>
      <div class="bx-list">${rows || `<div class="bx-empty">등록된 폴더가 없어요.<br>＋ 폴더 추가로 시작해 보세요.</div>`}</div>
      <div class="bx-foot">폴더는 경로만 연결돼요 (복사 0, 원본 그대로). 연결 해제해도 원본 파일은 안 지워져요.</div>
    </div>`;
  _bindRoot();
}

function _bindRoot() {
  _container.querySelector("#bx-add")?.addEventListener("click", _pickFolder);
  // 폰에서 가져오기 → 가져오기 메뉴로 이동 (사이드바 nav 클릭 = active + 뷰 전환)
  _container.querySelector("#bx-import")?.addEventListener("click", () => {
    document.querySelector('.cbx-nav-item[data-id="import"]')?.click();
  });
  _container.querySelectorAll(".bx-folder").forEach(row => {
    row.addEventListener("click", (e) => {
      if (e.target.closest(".bx-rm") || e.target.closest(".bx-share") || e.target.closest(".bx-fav")) return;
      _src = { id: Number(row.dataset.src), label: row.dataset.label, path: row.dataset.path };
      _dir = "";
      _render();
    });
  });
  // ⭐ 폴더 통째 즐겨찾기 추가 — 그 폴더 보이는 항목 전체를 즐겨찾기로. (2026-06-20)
  _container.querySelectorAll(".bx-fav").forEach(b => b.addEventListener("click", async (e) => {
    e.stopPropagation();
    const label = b.dataset.label || "폴더";
    b.disabled = true;
    try {
      const r = await apiClient.favoriteSource(b.dataset.id, true);
      if (r && r.ok) { b.classList.add("on"); _toast(`‘${label}’ ${r.changed}개를 즐겨찾기에 추가했어요`); }
      else _toast("즐겨찾기 추가 실패");
    } catch (_) { _toast("즐겨찾기 추가 실패"); }
    b.disabled = false;
  }));
  // 🔗 폴더 통째 공유박스 만들기 (기본폴더 포함) — 즐겨찾기 없이 폴더를 바로 공유. (2026-06-05)
  _container.querySelectorAll(".bx-share").forEach(b => b.addEventListener("click", async (e) => {
    e.stopPropagation();
    const sid = b.dataset.id, label = b.dataset.label;
    b.disabled = true;
    let ids = [];
    try { const r = await apiClient.getSourceItemIds(sid); ids = (r && r.ids) || []; }
    catch (_) {}
    b.disabled = false;
    if (!ids.length) { _toast("빈 폴더예요 — 공유할 파일이 없어요"); return; }
    if (window.cbxOpenShareCreate) window.cbxOpenShareCreate(ids, label);
    else _toast("공유박스 만들기를 열 수 없어요");
  }));
  _container.querySelectorAll(".bx-rm").forEach(b => b.addEventListener("click", async (e) => {
    e.stopPropagation();
    if (!confirm("이 폴더 연결을 해제할까요?\n원본 파일은 그대로예요 (목록에서만 빠집니다).")) return;
    try { await apiClient.removeSource(b.dataset.id); _toast("연결을 해제했어요"); }
    catch (e) { _toast("해제 실패"); }
    _renderRoot();
  }));
}

async function _pickFolder() {
  if (!(window.pywebview && window.pywebview.api && window.pywebview.api.pick_folder)) {
    _toast("폴더 선택은 앱에서만 돼요"); return;
  }
  let path = null;
  try { path = await window.pywebview.api.pick_folder("폴더 선택"); } catch (e) {}
  if (!path) return;
  _toast("폴더 추가 중…");
  try {
    const r = await apiClient.addSource(path);
    if (r && r.ok) { _toast(`‘${r.label}’ 추가됨 (${r.scanned}개)`); _renderRoot(); }
    else if (r && r.error === "inside_existing") _toast("이미 포함된 폴더예요");
    else if (r && r.error === "contains_existing") _toast("이미 추가된 폴더를 포함해요");
    else _toast(r && r.error === "not_a_dir" ? "폴더가 아니에요" : "폴더 추가 실패");
  } catch (e) { _toast("폴더 추가 실패"); }
}

// ── 폴더 안: 하위폴더 + 파일 ──────────────────────────────────
async function _renderFolder() {
  let d = {};
  try { d = await apiClient.browse(_src.id, _dir); } catch (e) {}
  if (!d || !d.ok) { _src = null; _dir = ""; _renderRoot(); return; }
  const folders = d.folders || [];
  const files = d.files || [];
  _folders = folders; _files = files;

  let crumb = `<button class="bx-crumb" data-crumb="__root">📦 내 박스</button>`
    + ` › <button class="bx-crumb" data-crumb="">${_esc(_src.label)}</button>`;
  (d.breadcrumb || []).forEach(c => {
    crumb += ` › <button class="bx-crumb" data-crumb="${_esc(c.dir)}">${_esc(c.name)}</button>`;
  });

  const folderRows = folders.map((f, i) => `
    <div class="bx-row bx-folder" data-dir="${_esc((_dir ? _dir + "/" : "") + f.name)}">
      <label class="bx-check"><input type="checkbox" class="bx-cb-folder" data-idx="${i}" ${_folderSelected(f) ? "checked" : ""}></label>
      <span class="bx-ico">📁</span>
      <div class="bx-main"><div class="bx-name">${_esc(f.name)}</div></div>
      <div class="bx-meta">${f.count}개</div>
      <div class="bx-meta bx-date">${_fmtDate(f.mtime)}</div>
    </div>`).join("");

  const fileRows = files.map(it => {
    const id = String(it.id);
    const media = (it.type === "photo" || it.type === "video");
    const ico = media
      ? `<img class="bx-thumb" src="${_esc(it.thumbUrl)}" alt="" loading="lazy">`
      : (it.type === "audio"
          ? `<span class="bx-ico">🎵</span>`
          : _extChip(it.filename));   // 문서·기타 = 확장자 칩 (📎 폐기)
    return `
    <div class="bx-row bx-file" data-id="${id}" data-type="${it.type}">
      <label class="bx-check"><input type="checkbox" class="bx-cb" data-id="${id}" ${shareCart.has(id) ? "checked" : ""}></label>
      ${ico}
      <div class="bx-main"><div class="bx-name">${_esc(it.filename)}</div></div>
      <div class="bx-meta">${_fmtSize(it.size)}</div>
      <div class="bx-meta bx-date">${_fmtDate(it.mtime)}</div>
    </div>`;
  }).join("");

  const hasItems = (folders.length + files.length) > 0;
  _container.innerHTML = `
    <div class="bx-view">
      <div class="bx-crumbs">${crumb}</div>
      ${hasItems ? `<label class="bx-selall"><input type="checkbox" id="bx-selall" ${_allSelected() ? "checked" : ""}> 전체 선택</label>` : ""}
      <div class="bx-list">
        ${folderRows}${fileRows}
        ${(folders.length + files.length) === 0 ? `<div class="bx-empty">빈 폴더예요.</div>` : ""}
      </div>
    </div>`;
  _bindFolder(files);
}

function _bindFolder(files) {
  _container.querySelectorAll(".bx-crumb").forEach(b => b.addEventListener("click", () => {
    const c = b.dataset.crumb;
    if (c === "__root") { _src = null; _dir = ""; _render(); return; }
    _dir = c; _render();
  }));
  // 폴더: 이름/행 클릭=드릴다운 (체크박스는 제외)
  _container.querySelectorAll(".bx-folder[data-dir]").forEach(row =>
    row.addEventListener("click", (e) => {
      if (e.target.closest(".bx-check")) return;
      _dir = row.dataset.dir; _render();
    }));
  // 파일: 이름/행 클릭=열기 (체크박스 제외)
  _container.querySelectorAll(".bx-file").forEach(row => {
    row.addEventListener("click", (e) => {
      if (e.target.closest(".bx-check")) return;
      _openFile(row.dataset.id, row.dataset.type, files);
    });
  });
  // 개별 파일 선택
  _container.querySelectorAll(".bx-cb").forEach(cb => cb.addEventListener("change", () => {
    const id = cb.dataset.id;
    if (cb.checked) { shareCart.setMode(true); shareCart.add(id); }
    else shareCart.remove(id);
    _syncSelAll();
  }));
  // 폴더 선택 = 하위 전체 item id 토글
  _container.querySelectorAll(".bx-cb-folder").forEach(cb => cb.addEventListener("change", () => {
    const f = _folders[Number(cb.dataset.idx)];
    if (!f) return;
    if (cb.checked) { shareCart.setMode(true); (f.ids || []).forEach(id => shareCart.add(String(id))); }
    else (f.ids || []).forEach(id => shareCart.remove(String(id)));
    _syncSelAll();
  }));
  // 전체 선택 = 파일 + 폴더(하위 전체)
  const selAll = _container.querySelector("#bx-selall");
  if (selAll) selAll.addEventListener("change", () => {
    const on = selAll.checked;
    if (on) shareCart.setMode(true);
    files.forEach(it => on ? shareCart.add(String(it.id)) : shareCart.remove(String(it.id)));
    _folders.forEach(f => (f.ids || []).forEach(id => on ? shareCart.add(String(id)) : shareCart.remove(String(id))));
  });
}

function _syncSelAll() {
  const selAll = _container && _container.querySelector("#bx-selall");
  if (selAll) selAll.checked = _allSelected();
}

// 파일 열기: 미디어=앱 내 풀스크린 / 그 외=윈도우 기본앱
async function _openFile(id, type, files) {
  if (type === "photo" || type === "video") {
    const media = (files || []).filter(it => it.type === "photo" || it.type === "video");
    const list = media.map(it => ({
      id: String(it.id), path: String(it.id), type: it.type,
      filename: it.filename, size: it.size, isFavorite: !!it.isFavorite,
    }));
    const idx = Math.max(0, list.findIndex(p => p.id === String(id)));
    window._gridState = list;
    stateStore.set({ photos: list, hasMore: false });
    await viewRouter.switch("fullscreen", { startIdx: idx, returnView: "box" });
  } else {
    try { const r = await apiClient.openFile(id); if (!(r && r.ok)) _toast("열 수 없어요"); }
    catch (e) { _toast("열 수 없어요"); }
  }
}

function _render() {
  if (!_container) return;
  _navActive();
  if (_src) _renderFolder(); else _renderRoot();
}

export const boxView = {
  mount(container, state, params = {}) {
    _container = container;
    // 🔴 항상 첫 페이지(루트)에서 시작 — 단, 사진 보고 풀스크린에서 돌아온 경우(restore)만 위치 유지. (2026-06-05)
    if (!params || !params.restore) { _src = null; _dir = ""; }
    _unsub = shareCart.subscribe(() => {
      if (!_container || !_src) return;
      const ids = shareCart.ids();
      _container.querySelectorAll(".bx-cb").forEach(cb => { cb.checked = ids.includes(cb.dataset.id); });
      _container.querySelectorAll(".bx-cb-folder").forEach(cb => {
        const f = _folders[Number(cb.dataset.idx)];
        cb.checked = !!(f && _folderSelected(f));
      });
      _syncSelAll();
    });
    _render();
  },
  unmount() {
    if (_unsub) { try { _unsub(); } catch (_) {} _unsub = null; }
    if (_container) { _container.innerHTML = ""; _container = null; }
  },
};
