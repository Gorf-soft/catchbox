/**
 * views/places-view.js — 📍 장소 메뉴. GPS 도시별 타일 (구글포토식). 2026-06-16.
 *
 * places_summary(지명별 사진수+표지) → 타일. 클릭 → 격자에 그 장소 사진들(place 필터, 촬영일 타임라인).
 * 지명 = 역지오코딩 캐시(places). 백그라운드 지오코딩이 채워지므로 pending>0 면 '정리 중' 표시 + 5초 자동 갱신.
 * 타일 스타일은 공유박스(.sb-*) 재사용 — 새 CSS 0.
 */

import { apiClient } from "../core/api-client.js";
import { viewRouter } from "../core/view-router.js";
import { setLocalFilter } from "../core/local-adapter.js";

let _container = null;
let _pollTimer = null;
let _pollCount = 0;   // 자동 갱신 횟수 — 안전 캡(무한루프 방지)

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
  let places = [], pending = 0;
  try {
    const r = await apiClient.getPlaces();
    places = (r && r.places) || [];
    pending = (r && r.pending) || 0;
  } catch (e) { console.warn("[places] load failed", e); }
  if (!_container) return;   // 그새 unmount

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

  // 빈 상태 — '정리 중'(지오코딩 진행) vs '진짜 GPS 없음' 구분.
  const empty = places.length ? "" : (pending > 0
    ? `<div class="sb-empty">📍 장소를 정리하는 중이에요…<br>` +
      `GPS 사진 <b>${pending}곳</b>의 위치를 지명으로 바꾸는 중이에요. (자동으로 채워져요)</div>`
    : `<div class="sb-empty">아직 장소 정보가 없어요.<br>` +
      `GPS가 있는 사진(주로 아이폰)을 가져오면 자동으로 장소별로 모여요.<br>` +
      `<small>(설정 → 위치 ON)</small></div>`);

  // 🔴 2026-06-18 상단 '📍 장소' 헤더 행 _제거_ (사용자: 공간 차지·안 예쁨 — 사이드바에 이미 메뉴명 있음).
  //   정리 중(지오코딩)일 때만 작은 진행 줄을 그리드 위에 살짝(평소엔 아무것도 없이 그리드만).
  const progressLine = (pending > 0 && places.length)
    ? `<div style="padding:2px 4px 12px;font-size:13px;opacity:.6">📍 장소 정리 중 ${pending}곳…</div>` : "";

  _container.innerHTML = `
    <div class="sb-view">
      ${progressLine}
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

  // 🔄 아직 정리 중이면 5초 후 다시 — 지명 채워지는 대로 타일 늘어남(라이브).
  //   멈춤: ①pending=0(완료) ②unmount(메뉴 떠남) ③최대 24회(~2분, 막힌 경우 안전 정지·재진입 시 재개).
  clearTimeout(_pollTimer);
  if (pending > 0 && _container && _pollCount < 24) {
    _pollCount++;
    _pollTimer = setTimeout(_render, 5000);
  }
}

export const placesView = {
  mount(container) { _container = container; _pollCount = 0; _render(); },
  unmount() {
    clearTimeout(_pollTimer); _pollTimer = null;
    if (_container) { _container.innerHTML = ""; _container = null; }
  },
};
