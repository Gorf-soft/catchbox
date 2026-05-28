/**
 * core/floating-menu.js — 격자 뷰 스크롤 ↑ 시 노출되는 3-버튼 플로팅 메뉴.
 * INTERFACES.md §5 (모듈 의존성), grid-view.js 가 mount(rootEl, onAction) 호출.
 *
 * 버튼 (3개, ⋯ 더보기 _제외_ — 부록 A 참조):
 *   ⬆ 사진추가    (action="upload")
 *   ☑ 선택저장   (action="select")
 *   ❤ 댓글기록   (action="comments")
 *
 * 사용자 결정 (2026-05-28):
 *   - 격자 뷰에서만 노출. 위로 스크롤할 때 fade in.
 *   - allowUpload=false 폴더면 ⬆ 자동 숨김 (state.allowUpload 참조 X — mount 시점 props 로)
 *   - PC/모바일 공통 — 우하단 floating action button (FAB) 스택.
 */

const ITEMS = [
  { act: "upload",   icon: "⬆", label: "사진추가",   requiresUpload: true },
  { act: "select",   icon: "☑", label: "선택저장",   requiresUpload: false },
  { act: "comments", icon: "❤", label: "댓글기록",   requiresUpload: false },
];

let _root = null;
let _onAction = null;
let _clickHandler = null;

function _esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[c]));
}

function _render(allowUpload) {
  const items = ITEMS.filter(it => !it.requiresUpload || allowUpload);
  return `
    <div class="fm-stack">
      ${items.map(it => `
        <button class="fm-btn" data-act="${_esc(it.act)}" aria-label="${_esc(it.label)}">
          <span class="fm-icon">${it.icon}</span>
          <span class="fm-label">${_esc(it.label)}</span>
        </button>
      `).join("")}
    </div>
  `;
}

export const floatingMenu = {
  /**
   * @param {HTMLElement} rootEl — `#floatingMenu` (index.html)
   * @param {(act: 'upload'|'select'|'comments') => void} onAction
   * @param {{ allowUpload?: boolean }} [opts]
   */
  mount(rootEl, onAction, opts = {}) {
    if (!rootEl) return;
    _root = rootEl;
    _onAction = onAction;
    const allowUpload = opts.allowUpload !== false; // 기본 true (grid-view 가 결정)
    _root.innerHTML = _render(allowUpload);
    _root.hidden = true;
    _root.classList.remove("fm-visible");

    _clickHandler = (e) => {
      const btn = e.target.closest(".fm-btn");
      if (!btn) return;
      const act = btn.dataset.act;
      if (act && typeof _onAction === "function") _onAction(act);
    };
    _root.addEventListener("click", _clickHandler);
  },

  show() {
    if (!_root) return;
    _root.hidden = false;
    requestAnimationFrame(() => _root.classList.add("fm-visible"));
  },

  hide() {
    if (!_root) return;
    _root.classList.remove("fm-visible");
  },

  unmount() {
    if (_root && _clickHandler) _root.removeEventListener("click", _clickHandler);
    if (_root) {
      _root.innerHTML = "";
      _root.hidden = true;
      _root.classList.remove("fm-visible");
    }
    _root = null;
    _onAction = null;
    _clickHandler = null;
  },
};

if (typeof window !== 'undefined' && window.CB_DEBUG) {
  console.log('[cb-share] core/floating-menu loaded');
}
