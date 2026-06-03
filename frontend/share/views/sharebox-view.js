/**
 * views/sharebox-view.js — 🔗 공유박스 메뉴 (만들어진 박스 목록). 2026-06-02 (칸3).
 *
 * 담기로 만든 박스들을 카드로 관리: 표지·이름·항목수 + 이름변경/삭제.
 *   (담는 곳은 둘러보는 화면들. 여기는 _결과물 관리_.)
 *   공유 링크·QR·게스트 보기 = 칸4(LAN)·칸5(외부 CF) 에서 연결.
 */

import { apiClient } from "../core/api-client.js";

let _container = null;

function _esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}
function _fmtDate(epoch) {
  if (!epoch) return "";
  try {
    const d = new Date(epoch * 1000);
    return `${d.getMonth() + 1}월 ${d.getDate()}일`;
  } catch (_) { return ""; }
}
function _toast(msg) {
  let t = document.getElementById("cbx-toast");
  if (!t) { t = document.createElement("div"); t.id = "cbx-toast"; document.body.appendChild(t); }
  t.textContent = msg;
  t.classList.add("show");
  clearTimeout(t._timer);
  t._timer = setTimeout(() => t.classList.remove("show"), 1600);
}

async function _render() {
  if (!_container) return;
  let data = { shares: [] };
  try { data = await apiClient.listShares(); }
  catch (e) { console.warn("[sharebox] load failed", e); }
  const shares = (data && data.shares) || [];

  const cards = shares.map(s => `
    <div class="sb-card" data-id="${s.id}">
      <div class="sb-cover">${s.coverUrl ? `<img src="${_esc(s.coverUrl)}" alt="" loading="lazy">` : "<span>📦</span>"}</div>
      <div class="sb-main">
        <div class="sb-name">${_esc(s.name)}</div>
        <div class="sb-meta">${s.count}개 · ${_fmtDate(s.createdAt)}</div>
      </div>
      <div class="sb-acts">
        <button class="sb-copy" data-key="${_esc(s.key)}" type="button" aria-label="링크 복사" title="LAN 링크 복사">🔗</button>
        <button class="sb-qr" data-key="${_esc(s.key)}" data-name="${_esc(s.name)}" type="button" aria-label="QR" title="QR 코드">📱</button>
        <button class="sb-rename" data-id="${s.id}" type="button" aria-label="이름 변경" title="이름 변경">✏️</button>
        <button class="sb-del" data-id="${s.id}" type="button" aria-label="삭제" title="삭제">🗑️</button>
      </div>
    </div>`).join("");

  _container.innerHTML = `
    <div class="sb-view">
      <div class="sb-head"><h2 class="sb-title">🔗 공유박스</h2></div>
      <div class="sb-list">${cards || `<div class="sb-empty">아직 공유박스가 없어요.<br>사진이나 파일에서 <b>＋담기</b>로 만들어보세요.</div>`}</div>
      <div class="sb-foot">같은 Wi-Fi 에서 🔗 링크·📱 QR 로 바로 열려요. (외부 공유는 다음 단계) · 삭제해도 원본은 그대로.</div>
    </div>`;
  _bind();
}

function _openQr(key, name) {
  document.getElementById("cbx-confirm-modal")?.remove();
  const m = document.createElement("div");
  m.id = "cbx-confirm-modal";
  m.innerHTML =
    `<div class="cbx-sm-card">` +
      `<div class="cbx-sm-title">${_esc(name || "공유박스")}</div>` +
      `<div class="cbx-sm-sub">같은 Wi-Fi 에서 폰 카메라로 스캔하거나 링크를 전달하세요</div>` +
      `<div class="sb-qrbox"><img src="/api/main/share/qr?key=${encodeURIComponent(key)}" alt="QR"></div>` +
      `<div class="sb-qr-url">불러오는 중…</div>` +
      `<div class="cbx-sm-acts">` +
        `<button class="cbx-sm-cancel sb-qr-close" type="button">닫기</button>` +
        `<button class="cbx-sm-ok sb-qr-copy" type="button">링크 복사</button>` +
      `</div>` +
    `</div>`;
  document.body.appendChild(m);
  const close = () => { m.remove(); document.removeEventListener("keydown", onKey, true); };
  function onKey(e) { if (e.key === "Escape") close(); }
  document.addEventListener("keydown", onKey, true);
  m.addEventListener("click", (e) => { if (e.target === m) close(); });
  m.querySelector(".sb-qr-close").addEventListener("click", close);
  let _url = "";
  apiClient.getShareLink(key).then(r => {
    _url = (r && r.url) || "";
    const u = m.querySelector(".sb-qr-url"); if (u) u.textContent = _url;
  }).catch(() => {});
  m.querySelector(".sb-qr-copy").addEventListener("click", async () => {
    if (!_url) { _toast("주소를 불러오는 중…"); return; }
    try { await navigator.clipboard.writeText(_url); _toast("링크를 복사했어요"); }
    catch (e) { _toast("복사 실패"); }
  });
}

function _bind() {
  if (!_container) return;

  _container.querySelectorAll(".sb-copy").forEach(b => b.addEventListener("click", async () => {
    try {
      const r = await apiClient.getShareLink(b.dataset.key);
      if (r && r.url) { await navigator.clipboard.writeText(r.url); _toast("LAN 링크를 복사했어요"); }
      else _toast("링크 생성 실패");
    } catch (e) { _toast("복사 실패"); }
  }));

  _container.querySelectorAll(".sb-qr").forEach(b => b.addEventListener("click", () => {
    _openQr(b.dataset.key, b.dataset.name);
  }));

  _container.querySelectorAll(".sb-del").forEach(b => b.addEventListener("click", async () => {
    if (!confirm("이 공유박스를 삭제할까요?\n원본 파일은 그대로예요 (묶음만 사라집니다).")) return;
    try {
      const r = await apiClient.removeShare(b.dataset.id);
      _toast(r && r.ok ? "공유박스를 삭제했어요" : "삭제 실패");
    } catch (e) { _toast("삭제 실패"); }
    _render();
  }));

  _container.querySelectorAll(".sb-rename").forEach(b => b.addEventListener("click", () => {
    const card = b.closest(".sb-card");
    const nameEl = card && card.querySelector(".sb-name");
    if (!nameEl) return;
    const cur = nameEl.textContent;
    const input = document.createElement("input");
    input.className = "sb-rename-input";
    input.type = "text";
    input.maxLength = 60;
    input.value = cur;
    nameEl.replaceWith(input);
    input.focus(); input.select();
    let done = false;
    const save = async () => {
      if (done) return; done = true;
      const nv = input.value.trim() || cur;
      try { await apiClient.renameShare(b.dataset.id, nv); } catch (e) { /* noop */ }
      _render();
    };
    input.addEventListener("keydown", (e) => {
      if (e.key === "Enter") save();
      else if (e.key === "Escape") { done = true; _render(); }
    });
    input.addEventListener("blur", save);
  }));
}

export const shareBoxView = {
  mount(container) { _container = container; _render(); },
  unmount() { if (_container) { _container.innerHTML = ""; _container = null; } },
};
