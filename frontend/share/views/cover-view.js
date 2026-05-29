/**
 * views/cover-view.js — 1단계 표지.
 * INTERFACES.md §5 참고.
 */

import { apiClient } from "../core/api-client.js";

let _mounted = null;
let _subfoldersLoaded = false;
let _teardown = null;

function _esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[c]));
}

function _renderSubfolderTile(token, key, sub) {
  const previews = (sub.previewPhotos || []).slice(0, 4);
  const tiles = previews.map(p =>
    `<div class="sf-tile-mini"><img loading="lazy" src="${_esc(apiClient.getThumbUrl(token, key, p.path, 200))}" alt=""></div>`
  ).join("");
  return `
    <div class="subfolder" data-folder="${_esc(sub.id)}" data-name="${_esc(sub.name)}">
      <div class="sf-preview">${tiles || `<div class="sf-empty">📂</div>`}</div>
      <div class="sf-meta">
        <span class="sf-name">${_esc(sub.name)}</span>
        <span class="sf-count">${sub.photoCount}장</span>
      </div>
    </div>
  `;
}

export const coverView = {
  async mount(container, state, params = {}) {
    _mounted = container;
    const s = state.getAll();
    const { token, key, folderName, dateRange, allowUpload, coverPath } = s;
    const coverUrl = coverPath ? apiClient.getPhotoUrl(token, key, coverPath) : "";

    container.innerHTML = `
      <div class="cover-root">
        <div class="cover-photo" style="${coverUrl ? `background-image:url('${_esc(coverUrl)}')` : ''}"></div>
        <div class="cover-card">
          <h1 class="cover-title">${_esc(folderName) || "공유 앨범"}</h1>
          ${dateRange ? `<div class="cover-date">${_esc(dateRange)}</div>` : ''}
          <div class="cover-badge">⊕ 캐치박스로 공유됨</div>
          <div class="cover-actions">
            ${allowUpload ? `<button class="cover-btn primary" data-act="upload">⬆ 사진추가</button>` : ''}
            <button class="cover-btn" data-act="new-album">📁 앨범추가</button>
          </div>
        </div>
        <div class="cover-subfolders">
          <div class="cv-sf-title">📂 하위 폴더</div>
          <div class="cv-sf-grid" id="cv-sf-grid">
            <div class="placeholder">로딩…</div>
          </div>
        </div>
        <button class="cover-scroll-hint" data-act="enter-grid" type="button">
          <span class="cv-hint-arrow">↓</span>
          <span class="cv-hint-label">사진 전체보기</span>
        </button>
      </div>
    `;

    if (!_subfoldersLoaded) {
      try {
        const subs = await apiClient.getSubfolders(token, key);
        state.set({ subfolders: subs });
        _subfoldersLoaded = true;
      } catch (e) {
        console.warn("[cover] subfolders failed", e);
      }
    }
    const subs = state.get("subfolders") || [];
    const grid = container.querySelector("#cv-sf-grid");
    if (grid) {
      if (subs.length === 0) {
        grid.innerHTML = `<div class="cv-sf-empty">하위 폴더 없음</div>`;
      } else {
        grid.innerHTML = subs.map(s => _renderSubfolderTile(token, key, s)).join("");
        grid.querySelectorAll(".subfolder").forEach(el => {
          el.addEventListener("click", async (e) => {
            const folder = e.currentTarget.dataset.name;
            const { viewRouter } = await import("../core/view-router.js");
            state.set({ currentSubfolder: folder });
            viewRouter.switch("grid", { subfolder: folder });
          });
        });
      }
    }

    // ── grid 전환 트리거 4 종 ──────────────────────────────────
    //  1) scroll  — scrollY > 120 (긴 cover 일 때)
    //  2) wheel   — deltaY > 0 (PC 휠, 스크롤 없는 짧은 cover 도 작동)
    //  3) touch   — 아래로 swipe (모바일)
    //  4) hint 버튼 클릭 — 명시적 진입
    let _switched = false;
    const enterGrid = async () => {
      if (_switched) return;
      _switched = true;
      teardown();
      const { viewRouter } = await import("../core/view-router.js");
      viewRouter.switch("grid");
    };

    const scrollListener = () => {
      const scrollY = container.scrollTop || window.scrollY;
      if (scrollY > 120) enterGrid();
    };
    const wheelListener = (e) => {
      if (e.deltaY > 10) enterGrid();
    };
    let _touchStartY = 0;
    const touchStart = (e) => { _touchStartY = e.touches[0]?.clientY || 0; };
    const touchMove = (e) => {
      const y = e.touches[0]?.clientY || 0;
      if (_touchStartY - y > 40) enterGrid();  // 위로 40px 이상 swipe
    };

    function teardown() {
      container.removeEventListener("scroll", scrollListener);
      window.removeEventListener("scroll", scrollListener);
      container.removeEventListener("wheel", wheelListener);
      window.removeEventListener("wheel", wheelListener);
      container.removeEventListener("touchstart", touchStart);
      container.removeEventListener("touchmove", touchMove);
    }
    _teardown = teardown;

    container.addEventListener("scroll", scrollListener, { passive: true });
    window.addEventListener("scroll", scrollListener, { passive: true });
    container.addEventListener("wheel", wheelListener, { passive: true });
    window.addEventListener("wheel", wheelListener, { passive: true });
    container.addEventListener("touchstart", touchStart, { passive: true });
    container.addEventListener("touchmove", touchMove, { passive: true });

    container.querySelectorAll("[data-act]").forEach(btn => {
      btn.addEventListener("click", async (e) => {
        const act = e.currentTarget.dataset.act;
        if (act === "enter-grid") {
          enterGrid();
        } else if (act === "upload") {
          const { uploadModal } = await import("../components/upload-modal.js");
          if (uploadModal.open) uploadModal.open(state);
          else alert("업로드 (Phase 후속에서 통합)");
        } else if (act === "new-album") {
          const name = prompt("새 앨범 이름:");
          if (name && name.trim()) alert(`"${name}" 앨범 추가 (구현 예정)`);
        }
      });
    });
  },

  unmount() {
    if (_teardown) { try { _teardown(); } catch {} _teardown = null; }
    if (_mounted) { _mounted.innerHTML = ""; _mounted = null; }
  },
};
