/**
 * views/grid-view.js — _랜딩 뷰_ (구글 포토식).
 * INTERFACES.md §5.
 *
 * 옛 cover-view 의 gate 제거 (2026-05-29 사용자 결정: "사진 전체보기를 눌러야
 * 격자가 나오는게 어디있어"). 앨범명/날짜/배지/하위폴더를 헤더로, 그 아래에
 * 사진 격자 — 한 페이지 안에 모두.
 *
 * 사진 탭 → fullscreen-view.
 * 스크롤 ↑ → floating-menu (사진추가/선택저장/댓글기록 3개).
 */

import { apiClient }       from "../core/api-client.js";
import { floatingMenu }    from "../core/floating-menu.js";
import { thumbGridCell }   from "../components/thumb-grid-cell.js";
import { justifiedLayout } from "../core/justified-layout.js";

let _mounted = null;
let _page = 1;
let _loading = false;
let _hasMore = true;
let _scrollHandler = null;
let _lastScrollTop = 0;
let _onResize = null;

function _esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[c]));
}

function _renderHeader(state) {
  const folderName = state.get("folderName") || "공유 앨범";
  const dateRange = state.get("dateRange") || "";
  const allowUpload = !!state.get("allowUpload");
  const subs = state.get("subfolders") || [];
  return `
    <header class="gv-header">
      <h1 class="gv-folder">${_esc(folderName)}</h1>
      ${dateRange ? `<div class="gv-date">${_esc(dateRange)}</div>` : ''}
      <div class="gv-badge">⊕ 캐치박스로 공유됨</div>
      ${subs.length > 0 ? `
        <div class="gv-subfolders-chip">
          <button class="gv-chip is-active" data-sub="">전체</button>
          ${subs.map(s => `<button class="gv-chip" data-sub="${_esc(s.name)}">📁 ${_esc(s.name)}</button>`).join("")}
        </div>
      ` : ''}
    </header>
  `;
}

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

  // 2026-05-29: 모바일 1열 = 사진 크게 → preview (1600px) 사용 (DPR 2x retina 선명)
  //   PC 다열 = 400px (충분)
  // 영상 cell: sprite idx=0 (대표 프레임) — 이후 hover/inview 시 0↔N 순환 (유튜브식)
  const isMobile = window.innerWidth < 600;
  const thumbSize = isMobile ? "preview" : 400;
  const html = photos.map(p => {
    const thumbUrl = p.type === "video"
      ? apiClient.getVideoSpriteUrl(token, key, p.path, 0)
      : apiClient.getThumbUrl(token, key, p.path, thumbSize);
    return thumbGridCell.render({
      photo: p,
      thumbUrl,
      selected: selected.has(p.id),
      selectMode,
    });
  }).join("");
  gridEl.insertAdjacentHTML("beforeend", html);

  // justified-layout 으로 row 단위 위치/크기 계산 (Flickr / 구글 포토식)
  _applyJustifiedLayout(gridEl);

  gridEl.querySelectorAll(".gv-cell:not([data-bound])").forEach(el => {
    el.setAttribute("data-bound", "1");
    el.addEventListener("click", async (e) => {
      const photoId = e.currentTarget.dataset.photoId;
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
      const all = (window._gridState || []).map(p => p.id);
      const idx = all.indexOf(photoId);
      const { viewRouter } = await import("../core/view-router.js");
      viewRouter.switch("fullscreen", { startIdx: Math.max(0, idx) });
    });
  });

  // 영상 cell: hover (PC) / viewport (모바일) → sprite idx 순환 (유튜브식)
  _wireVideoSpriteRotation(gridEl, token, key);
}

// ── justified-layout 적용 ─────────────────────────────────────
// gridEl 의 모든 .gv-cell 에 대해 row-justified 위치/크기 계산
// width/height (또는 aspectRatio) 가 사진 metadata 에 없으면 4:3 가정 (fallback)
function _applyJustifiedLayout(gridEl) {
  if (!gridEl) return;
  const cells = Array.from(gridEl.querySelectorAll(".gv-cell"));
  if (cells.length === 0) return;
  const photos = window._gridState || [];
  const containerWidth = gridEl.clientWidth || 1200;
  const isMobile = containerWidth < 600;
  const isTablet = containerWidth >= 600 && containerWidth < 1200;
  // Phase G-4 (2026-05-29 ChatGPT Codex 권장값):
  //   모바일 — 큰 사진 + maxItemsPerRow: 2 강제 (사용자 "한 줄 최대 2장")
  //   PC     — 너무 커지지 않게 cap 320px (containerWidth*0.30 = 1440 에서 432 너무 큼)
  const targetRowHeight = isMobile
    ? Math.min(340, Math.max(280, Math.round(containerWidth * 0.82)))
    : isTablet ? 280
    : Math.min(320, Math.max(240, Math.round(containerWidth * 0.22)));
  const gap = isMobile ? 3 : isTablet ? 4 : 5;
  const tolerance = isMobile ? 0.28 : isTablet ? 0.25 : 0.22;

  // photoId → photo metadata 빠른 lookup
  const byId = new Map();
  for (const p of photos) byId.set(p.id, p);

  // cells 순서대로 dimensions 수집
  const items = cells.map(cell => {
    const p = byId.get(cell.dataset.photoId);
    if (p && p.width && p.height) {
      return { width: p.width, height: p.height };
    }
    return { aspectRatio: 4 / 3 };
  });

  const result = justifiedLayout(items, {
    containerWidth,
    targetRowHeight,
    gap,
    // 모바일 maxItemsPerRow: 2 — 사용자 명시 "한 줄 최대 2장" 강제
    maxItemsPerRow: isMobile ? 2 : 0,
    // landscape 단독 row 가 너무 크지 않게 컨테이너의 72~85%
    maxRowHeight: Math.round(containerWidth * (isMobile ? 0.85 : 0.72)),
    minRowHeight: Math.round(targetRowHeight * 0.6),
  });

  for (let i = 0; i < cells.length; i++) {
    const box = result.boxes[i];
    if (!box) continue;
    const cell = cells[i];
    cell.style.position = "absolute";
    cell.style.left = box.x + "px";
    cell.style.top = box.y + "px";
    cell.style.width = box.w + "px";
    cell.style.height = box.h + "px";
  }
  gridEl.style.height = result.containerHeight + "px";
}

// resize → 재계산 (윈도우 리사이즈 시 격자 재배치)
let _resizeRafId = null;
function _scheduleRelayout(gridEl) {
  if (_resizeRafId) cancelAnimationFrame(_resizeRafId);
  _resizeRafId = requestAnimationFrame(() => {
    _applyJustifiedLayout(gridEl);
    _resizeRafId = null;
  });
}

// ── 영상 sprite 순환 (유튜브 hover 미리보기) ─────────────────
const _spriteProbeCache = new Map();   // path → { count }
function _wireVideoSpriteRotation(gridEl, token, key) {
  const cells = gridEl.querySelectorAll(".gv-cell.is-video:not([data-vsprite])");
  cells.forEach(cell => {
    cell.setAttribute("data-vsprite", "1");
    const img = cell.querySelector("img");
    const path = cell.dataset.path;
    if (!img || !path) return;

    let intervalId = null;
    let curIdx = 0;
    let probed = false;

    async function probe() {
      if (probed) return _spriteProbeCache.get(path) || { count: 1 };
      probed = true;
      let count = 1;
      try {
        const r = await apiClient.getVideoProbe(token, key, path);
        if (r && r.ok) {
          const d = r.duration || 0;
          if (d <= 30) count = 1;
          else if (d <= 180) count = 2;
          else count = 4;
        }
      } catch {}
      const entry = { count };
      _spriteProbeCache.set(path, entry);
      return entry;
    }

    async function start() {
      const { count } = await probe();
      if (count <= 1) return;
      if (intervalId) return;
      curIdx = 0;
      intervalId = setInterval(() => {
        curIdx = (curIdx + 1) % count;
        img.src = apiClient.getVideoSpriteUrl(token, key, path, curIdx);
      }, 900);
    }
    function stop() {
      if (intervalId) {
        clearInterval(intervalId);
        intervalId = null;
      }
      curIdx = 0;
      img.src = apiClient.getVideoSpriteUrl(token, key, path, 0);
    }

    // PC hover
    cell.addEventListener("mouseenter", start);
    cell.addEventListener("mouseleave", stop);

    // 모바일 viewport
    if ("IntersectionObserver" in window) {
      const io = new IntersectionObserver(entries => {
        for (const e of entries) {
          if (e.isIntersecting) start();
          else stop();
        }
      }, { threshold: 0.6 });
      io.observe(cell);
    }
  });
}

export const gridView = {
  async mount(container, state, params = {}) {
    _mounted = container;
    _page = 1;
    _hasMore = true;
    _lastScrollTop = 0;
    state.set({ photos: [], scrollDirection: "idle" });

    // 하위 폴더 메타가 아직 없으면 1회 fetch (cover-view 의 책임을 흡수)
    if (!state.get("subfolders") || state.get("subfolders").length === 0) {
      try {
        const subs = await apiClient.getSubfolders(state.get("token"), state.get("key"));
        state.set({ subfolders: subs });
      } catch (e) {
        console.warn("[grid] subfolders fetch failed", e);
      }
    }

    container.innerHTML = `
      <div class="gv-root">
        ${_renderHeader(state)}
        <div class="gv-grid"></div>
        <div class="gv-loading" id="gv-loading" hidden>더 불러오는 중…</div>
        <div class="gv-end-of-list" id="gv-end" hidden>— 모두 봤어요 —</div>
      </div>
    `;

    // 하위 폴더 chip 클릭 → 격자 필터
    container.querySelectorAll(".gv-chip").forEach(chip => {
      chip.addEventListener("click", async (e) => {
        const sub = e.currentTarget.dataset.sub || null;
        state.set({ currentSubfolder: sub, photos: [] });
        _page = 1; _hasMore = true;
        const gridEl = container.querySelector(".gv-grid");
        if (gridEl) gridEl.innerHTML = "";
        await _loadMore(state);
        const photos = state.get("photos") || [];
        window._gridState = photos;
        _appendCells(container, state.get("token"), state.get("key"), photos, state);
        // 활성 chip 토글
        container.querySelectorAll(".gv-chip").forEach(c => c.classList.remove("is-active"));
        e.currentTarget.classList.add("is-active");
      });
    });

    // 초기 50장 + 즉시 렌더
    await _loadMore(state);
    const initial = state.get("photos") || [];
    window._gridState = initial;
    _appendCells(container, state.get("token"), state.get("key"), initial, state);

    if (!_hasMore) {
      const endEl = container.querySelector("#gv-end");
      if (endEl && initial.length > 0) endEl.hidden = false;
    }

    // floating menu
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

    _scrollHandler = async (e) => {
      const target = e.target === document
        ? (document.scrollingElement || document.documentElement)
        : e.target;
      const scrollTop = target.scrollTop;
      const scrollHeight = target.scrollHeight;
      const clientHeight = target.clientHeight;

      let dir = state.get("scrollDirection") || "idle";
      if (scrollTop > _lastScrollTop + 2) dir = "down";
      else if (scrollTop < _lastScrollTop - 2) dir = "up";
      _lastScrollTop = scrollTop;

      if (dir !== state.get("scrollDirection")) {
        state.set({ scrollDirection: dir });
        if (dir === "up" && scrollTop > 200) floatingMenu.show();
        else floatingMenu.hide();
      }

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

    container.addEventListener("scroll", _scrollHandler, { passive: true });
    window.addEventListener("scroll", _scrollHandler, { passive: true });

    // 윈도우 리사이즈 → 격자 재배치
    _onResize = () => {
      const gridEl = container.querySelector(".gv-grid");
      if (gridEl) _scheduleRelayout(gridEl);
    };
    window.addEventListener("resize", _onResize, { passive: true });
  },

  unmount() {
    if (_mounted && _scrollHandler) {
      _mounted.removeEventListener("scroll", _scrollHandler);
    }
    if (_scrollHandler) {
      window.removeEventListener("scroll", _scrollHandler);
    }
    if (_onResize) {
      window.removeEventListener("resize", _onResize);
      _onResize = null;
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
