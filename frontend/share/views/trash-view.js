/**
 * views/trash-view.js — 🗑 삭제함 = 내박스(box-view)식 리스트 + 상단 타입 탭(사진/영상/음악/문서).
 *
 * 삭제함은 is_hidden=1 항목 모음(원본 파일 불변, 30일 보관). 사진 격자로 보면 음악·문서가
 * 썸네일이 깨져 안 보이므로, 내박스처럼 _리스트 + 타입 탭_ 으로 보여 모든 타입을 식별·복원 가능하게.
 *   행 = [체크박스][썸네일/아이콘][이름][크기][날짜]  (.bx-* 클래스 = 내박스와 동일 룩)
 *   선택 → 하단 shareCart 툴바의 복원(↩)·비우기 액션(local-shell, is-trash 모드) 재사용.
 */

import { shareCart } from "../core/share-cart.js";

let _container = null;
let _unsub = null;
let _tab = "photo";                 // photo | video | audio | doc (모듈 보존 → 복원 후 재마운트 시 탭 유지)
let _items = [];
let _hasMore = false;
const _counts = { photo: 0, video: 0, audio: 0, doc: 0 };

const _TABS = [
  ["photo", "📷 사진"], ["video", "🎬 영상"], ["audio", "🎵 음악"], ["doc", "📄 문서"],
];

function _esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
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
function _extChip(filename) {
  const m = /\.([^.\\/]+)$/.exec(filename || "");
  const ext = (m ? m[1] : "FILE").toUpperCase().slice(0, 4);
  return `<span class="bx-ext">${_esc(ext)}</span>`;
}
function _navActive() {
  document.querySelectorAll(".cbx-nav-item").forEach(b =>
    b.classList.toggle("is-active", b.dataset.id === "trash"));
}
function _emptyMsg() {
  return ({
    photo: "삭제한 사진이 없어요.", video: "삭제한 영상이 없어요.",
    audio: "삭제한 음악이 없어요.", doc: "삭제한 문서가 없어요.",
  })[_tab] || "삭제함이 비어 있어요.";
}

async function _loadCounts() {
  const rs = await Promise.all(_TABS.map(([t]) =>
    fetch(`/api/main/photos?type=${t}&view=trash&limit=1`).then(r => r.json()).catch(() => null)));
  _TABS.forEach(([t], i) => { _counts[t] = (rs[i] && rs[i].total) || 0; });
}
async function _loadItems() {
  let r = null;
  try { r = await (await fetch(`/api/main/photos?type=${_tab}&view=trash&limit=500`)).json(); } catch (e) {}
  _items = (r && r.items) || [];
  _hasMore = !!(r && r.hasMore);
}

function _rowHtml(it) {
  const id = String(it.id);
  let ico;
  if (it.type === "photo" || it.type === "video") {
    ico = `<img class="bx-thumb" src="${_esc(it.thumbUrl)}" alt="" loading="lazy" onerror="this.style.visibility='hidden'">`;
  } else if (it.type === "audio") {
    // 앨범아트 → 실패 시 🎵 아이콘으로 교체(깨진 이미지 방지, 인라인이라 캐시 실패도 처리)
    ico = `<img class="bx-thumb" src="/api/main/albumart?id=${id}" alt="" loading="lazy" onerror="this.replaceWith(Object.assign(document.createElement('span'),{className:'bx-ico',textContent:'🎵'}))">`;
  } else {
    ico = _extChip(it.filename);
  }
  return `<div class="bx-row bx-file" data-id="${id}">
    <label class="bx-check"><input type="checkbox" class="tv-cb" data-id="${id}" ${shareCart.has(id) ? "checked" : ""}></label>
    ${ico}
    <div class="bx-main"><div class="bx-name">${_esc(it.filename)}</div></div>
    <div class="bx-meta">${_fmtSize(it.size)}</div>
    <div class="bx-meta bx-date">${_fmtDate(it.addedAt || it.takenAt)}</div>
  </div>`;
}

function _render() {
  if (!_container) return;
  const tabs = _TABS.map(([id, l]) =>
    `<button class="tv-tab${_tab === id ? " on" : ""}" data-tab="${id}">${l}<span class="tv-cnt">${_counts[id] || 0}</span></button>`).join("");
  const rows = _items.map(_rowHtml).join("");
  _container.innerHTML = `
    <div class="bx-view tv-view">
      <div class="bx-head"><h2 class="bx-title">🗑 삭제함</h2></div>
      <div class="tv-tabs">${tabs}</div>
      ${_items.length ? `<label class="bx-selall"><input type="checkbox" id="tv-selall"> 전체 선택</label>` : ""}
      <div class="bx-list">${rows || `<div class="bx-empty">${_emptyMsg()}</div>`}</div>
      <div class="bx-foot">${_hasMore
        ? "최근 500개만 표시돼요 — 복원하거나 비우면 더 보여요."
        : "삭제함 항목은 30일간 보관돼요. 선택 후 ↩ 복원하면 다시 보이고, 비우면 캐치박스에서만 숨기거나 Windows 휴지통으로 옮길 수 있어요. (원본 파일은 ‘휴지통으로 이동’ 전까지 그대로)"}</div>
    </div>`;
  _bind();
}

function _onCb(cb) {
  const id = cb.dataset.id;
  if (cb.checked) { shareCart.setMode(true); shareCart.add(id); }
  else shareCart.remove(id);
  _syncSelAll();
}
function _syncSelAll() {
  const selAll = _container && _container.querySelector("#tv-selall");
  if (selAll) selAll.checked = _items.length > 0 && _items.every(it => shareCart.has(String(it.id)));
}

function _bind() {
  // 탭 전환
  _container.querySelectorAll(".tv-tab").forEach(b => b.addEventListener("click", async () => {
    if (_tab === b.dataset.tab) return;
    _tab = b.dataset.tab;
    await _loadItems();
    _render();
  }));
  // 행 클릭(체크박스 외) = 선택 토글
  _container.querySelectorAll(".bx-row").forEach(row => row.addEventListener("click", (e) => {
    if (e.target.closest(".bx-check")) return;
    const cb = row.querySelector(".tv-cb"); if (!cb) return;
    cb.checked = !cb.checked; _onCb(cb);
  }));
  _container.querySelectorAll(".tv-cb").forEach(cb => cb.addEventListener("change", () => _onCb(cb)));
  // 전체 선택
  const selAll = _container.querySelector("#tv-selall");
  if (selAll) selAll.addEventListener("change", () => {
    const on = selAll.checked;
    if (on) shareCart.setMode(true);
    _items.forEach(it => { const id = String(it.id); on ? shareCart.add(id) : shareCart.remove(id); });
    _container.querySelectorAll(".tv-cb").forEach(cb => { cb.checked = on; });
  });
}

export const trashView = {
  async mount(container, state) {
    _container = container;
    document.body.dataset.hubView = "trash";   // 하단 shareCart 툴바가 복원/비우기 모드로 (is-trash)
    _navActive();
    _unsub = shareCart.subscribe(() => {
      if (!_container) return;
      const ids = shareCart.ids();
      _container.querySelectorAll(".tv-cb").forEach(cb => { cb.checked = ids.includes(cb.dataset.id); });
      _syncSelAll();
    });
    _container.innerHTML = `<div class="bx-view"><div class="bx-empty">불러오는 중…</div></div>`;
    await Promise.all([_loadCounts(), _loadItems()]);
    _render();
  },
  unmount() {
    if (_unsub) { try { _unsub(); } catch (_) {} _unsub = null; }
    if (_container) { _container.innerHTML = ""; _container = null; }
  },
};
