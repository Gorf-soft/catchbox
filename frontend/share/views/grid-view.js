/**
 * views/grid-view.js — 2단계 격자.
 * INTERFACES.md §5 참고.
 *
 * 사진 격자 (auto-fill columns, aspect-ratio 1:1) + 무한 스크롤.
 * 스크롤 ↑ → floating-menu (사진추가/선택저장/댓글기록 3개).
 * 사진 탭 → fullscreen-view.
 */

import { apiClient }    from "../core/api-client.js";
import { floatingMenu } from "../core/floating-menu.js";
import { thumbGridCell } from "../components/thumb-grid-cell.js";

let _mounted = null;
let _page = 1;
let _loading = false;
let _hasMore = true;
let _scrollHandler = null;
let _lastScrollTop = 0;

async function _loadMore(state) {
  if (_loading || !_hasMore) return;
  _loading = true;
  const token = state.get("token");
  const key = state.get("key");
  const subfolder = state.get("currentSubfolder");
  try {
    const { photos, hasMore } = await apiClient.getPhotos(token, key, {
      page: _page, limit: 50, subfolder,
    });
    const cur = state.get("photos") || [];
    const ids = new Set(cur.map(p => p.id));
    const merged = cur.concat(photos.filter(p => !ids.has(p.id)));
    state.set({ photos: merged, hasMore });
    _hasMore = hasMore;
    _page += 1;
  } catch (e) {
    console.warn("[grid] load failed", e);
    _hasMore = false;
  } finally {
    _loading = false;
  }
}

function _appendCells(container, token, key, photos, state) {
  const gridEl = container.querySelector(".gv-grid");
  if (!gridEl) return;
  const selectMode = !!state.get("selectMode");
  const selected = state.get("selected") || new Set();

  const html = photos.map(p => {
    // 백엔드 thumb endpoint 는 path 받음 (api-client.getThumbUrl signature)
    const thumbUrl = apiClient.getThumbUrl(token, key, p.path, 400);
    return thumbGridCell.render({
      photo: p,
      thumbUrl,
      selected: selected.has(p.id),
      selectMode,
    });
  }).join("");
  gridEl.insertAdjacentHTML("beforeend", html);

  gridEl.querySelectorAll(".gv-cell:not([data-bound])").forEach(el => {
    el.setAttribute("data-bound", "1");
    el.addEventListener("click", async (e) => {
      const photoId = e.currentTarget.dataset.photoId;
      // 선택 모드 — toggle
      if (state.get("selectMode")) {
        const sel = new Set(state.get("selected") || []);
        if (sel.has(photoId)) sel.delete(photoId);
        else sel.add(photoId);
        state.set({ selected: sel });
        e.currentTarget.classList.toggle("is-selected");
        const check = e.currentTarget.querySelector(".gv-check");
        if (check) check.textContent = sel.has(photoId) ? "✓" : "";
        return;
      }
      // 일반 — fullscreen 진입
      const all = (window._gridState || []).map(p => p.id);
      const idx = all.indexOf(photoId);
      const { viewRouter } = await import("../core/view-router.js");
      viewRouter.switch("fullscreen", { startIdx: Math.max(0, idx) });
    });
  });
}

export const gridView = {
  async mount(container, state, params = {}) {
    _mounted = container;
    _page = 1;
    _hasMore = true;
    _lastScrollTop = 0;
    state.set({ photos: [], scrollDirection: "idle" });

    container.innerHTML = `
      <div class="gv-root">
        <div class="gv-grid"></div>
        <div class="gv-loading" id="gv-loading" hidden>더 불러오는 중…</div>
        <div class="gv-end-of-list" id="gv-end" hidden>— 모두 봤어요 —</div>
      </div>
    `;

    // 초기 50장 + 즉시 렌더
    await _loadMore(state);
    const initial = state.get("photos") || [];
    window._gridState = initial;
    _appendCells(container, state.get("token"), state.get("key"), initial, state);

    if (!_hasMore) {
      const endEl = container.querySelector("#gv-end");
      if (endEl && initial.length > 0) endEl.hidden = false;
    }

    // floating menu 마운트 (3 버튼) — allowUpload 따라 ⬆ 자동 숨김
    const allowUpload = !!state.get("allowUpload");
    const fmRoot = document.getElementById("floatingMenu");
    floatingMenu.mount(fmRoot, async (act) => {
      if (act === "upload") {
        const { uploadModal } = await import("../components/upload-modal.js");
        if (uploadModal && uploadModal.open) uploadModal.open(state);
      } else if (act === "select") {
        const { selectMode } = await import("../core/select-mode.js");
        if (selectMode && selectMode.start) selectMode.start(state);
      } else if (act === "comments") {
        const { commentsFeed } = await import("../components/comments-feed.js");
        if (commentsFeed && commentsFeed.open) commentsFeed.open(state);
      }
    }, { allowUpload });

    // 스크롤 → lazy load + 방향 감지 (플로팅 메뉴)
    _scrollHandler = async (e) => {
      const target = e.target === document
        ? (document.scrollingElement || document.documentElement)
        : e.target;
      const scrollTop = target.scrollTop;
      const scrollHeight = target.scrollHeight;
      const clientHeight = target.clientHeight;

      // 방향 감지 (±2px threshold)
      let dir = state.get("scrollDirection") || "idle";
      if (scrollTop > _lastScrollTop + 2) dir = "down";
      else if (scrollTop < _lastScrollTop - 2) dir = "up";
      _lastScrollTop = scrollTop;

      if (dir !== state.get("scrollDirection")) {
        state.set({ scrollDirection: dir });
        // 플로팅 메뉴 보임/숨김 — ↑ 스크롤 + scrollTop > 200 일 때만
        if (dir === "up" && scrollTop > 200) {
          floatingMenu.show();
        } else {
          floatingMenu.hide();
        }
      }

      // 무한 스크롤 — 바닥에서 600px 이내
      if (scrollHeight - (scrollTop + clientHeight) < 600) {
        if (_hasMore && !_loading) {
          const loadingEl = container.querySelector("#gv-loading");
          if (loadingEl) loadingEl.hidden = false;
          const before = (state.get("photos") || []).length;
          await _loadMore(state);
          const after = (state.get("photos") || []);
          const added = after.slice(before);
          window._gridState = after;
          _appendCells(container, state.get("token"), state.get("key"), added, state);
          if (loadingEl) loadingEl.hidden = true;
          if (!_hasMore) {
            const endEl = container.querySelector("#gv-end");
            if (endEl) endEl.hidden = false;
          }
        }
      }
    };

    // viewContainer 와 window 양쪽 모두 청취 (실제 스크롤 컨테이너 환경 차이 대응)
    container.addEventListener("scroll", _scrollHandler, { passive: true });
    window.addEventListener("scroll", _scrollHandler, { passive: true });
  },

  unmount() {
    if (_mounted && _scrollHandler) {
      _mounted.removeEventListener("scroll", _scrollHandler);
    }
    if (_scrollHandler) {
      window.removeEventListener("scroll", _scrollHandler);
    }
    floatingMenu.unmount();
    if (_mounted) {
      _mounted.innerHTML = "";
      _mounted = null;
    }
    _scrollHandler = null;
    _page = 1;
    _hasMore = true;
    _loading = false;
  },
};
