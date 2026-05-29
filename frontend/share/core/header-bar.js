/**
 * core/header-bar.js — "캐치박스 4K 원본앨범" + 4메뉴.
 * 좁은 화면 (≤380px) = [≡] 햄버거.
 * INTERFACES.md §5 참고.
 */

import { stateStore } from "./state-store.js";

let _root = null;
let _onMenuClick = null;

const MENU_ITEMS = [
  { id: "upload",        label: "사진추가",      icon: "⬆" },
  { id: "select",        label: "선택저장",      icon: "☑" },
  { id: "comments",      label: "댓글기록",      icon: "❤" },
  { id: "more",          label: "더보기",        icon: "⋯" },
];

// Phase G-1 P0-4 (2026-05-29): folderName XSS 방지 — escape 필수
function _esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[c]));
}

function _render() {
  if (!_root) return;
  const env = stateStore.get("env") || {};
  const view = stateStore.get("view");
  const useHamburger = env.isMini === true;
  const folderName = stateStore.get("folderName") || "";
  const title = (view === "fullscreen")
    ? `← ${_esc(folderName)}`
    : "캐치박스 4K 원본앨범";

  _root.innerHTML = `
    <div class="hb-title">${title}</div>
    <nav class="hb-menu" data-mode="${useHamburger ? 'hamburger' : 'inline'}">
      ${useHamburger
        ? `<button class="hb-menu-toggle" data-act="toggle" aria-label="메뉴">≡</button>`
        : MENU_ITEMS.map(m => `
            <button class="hb-menu-item" data-act="${m.id}" aria-label="${m.label}">
              <span class="hb-menu-icon">${m.icon}</span>
              <span class="hb-menu-text">${m.label}</span>
            </button>
          `).join("")
      }
    </nav>
  `;

  _root.querySelectorAll("[data-act]").forEach(btn => {
    btn.addEventListener("click", (e) => {
      const act = e.currentTarget.dataset.act;
      if (_onMenuClick) _onMenuClick(act);
    });
  });
}

export const headerBar = {
  mount(rootEl, onMenuClick) {
    _root = rootEl;
    _onMenuClick = onMenuClick;
    _render();
    stateStore.subscribe((keys) => {
      if (keys.includes("env") || keys.includes("view") || keys.includes("folderName")) _render();
    });
  },
  render: _render,
};
