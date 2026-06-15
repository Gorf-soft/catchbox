/**
 * views/places-view.js — 📍 장소 메뉴. GPS 도시별 타일 (구글포토식). 2026-06-16.
 *
 * places_summary(지명별 사진수+표지) → 타일. 클릭 → 격자에 그 장소 사진들(place 필터, 촬영일 타임라인).
 * 지명 = 역지오코딩 캐시(places). GPS 없는 사진(갤럭시 등)은 장소에 안 잡힘.
 * 타일 스타일은 공유박스(.sb-*) 재사용 — 새 CSS 0.
 */

import { apiClient } from "../core/api-client.js";
import { viewRouter } from "../core/view-router.js";
import { setLocalFilter } from "../core/local-adapter.js";

let _container = null;

function _esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

function _navActive(id) {
  document.querySelectorAll(".cbx-nav-item").forEach(b =>
    b.classList.toggle("is-active", b.dataset.id === id));
}

async function _render() {
  if (!_container) return;
  let places = [];
  try { const r = await apiClient.getPlaces(); places = (r && r.places) || []; }
  catch (e) { console.warn("[places] load failed", e); }

  const cards = places.map(p => `
    <div class="sb-card" data-name="${_esc(p.name)}">
      <button class="sb-cover" type="button" aria-label="${_esc(p.name)} 열기">
        ${p.coverUrl
          ? `<img src="${_esc(p.coverUrl)}" alt="" loading="lazy" onerror="this.style.opacity=0">`
          : `<span class="sb-ph">📍</span>`}
      </button>
      <div class="sb-cardfoot"><div class="sb-cardinfo">
        <div class="sb-name">${_esc(p.name)}</div>
        <div class="sb-meta">${p.count}장</div>
      </div></div>
    </div>`).join("");

  const empty = `<div class="sb-empty">아직 장소 정보가 없어요.<br>` +
    `GPS가 있는 사진(주로 아이폰)을 가져오면 자동으로 장소별로 모여요.<br>` +
    `<small>(설정 → 위치 ON · 지명은 백그라운드에서 채워져요)</small></div>`;

  _container.innerHTML = `
    <div class="sb-view">
      <div class="sb-head"><h2 class="sb-title">📍 장소</h2></div>
      <div class="sb-grid">${cards || empty}</div>
    </div>`;

  _container.querySelectorAll(".sb-card .sb-cover").forEach(b => b.addEventListener("click", () => {
    const name = b.closest(".sb-card")?.dataset.name;
    if (!name) return;
    setLocalFilter({ type: "media", view: "taken", place: name });   // 그 장소 사진들 = 촬영일 타임라인
    document.body.dataset.hubView = "taken";
    _navActive("places");
    viewRouter.switch("grid");
    window.scrollTo({ top: 0 });
  }));
}

export const placesView = {
  mount(container) { _container = container; _render(); },
  unmount() { if (_container) { _container.innerHTML = ""; _container = null; } },
};
