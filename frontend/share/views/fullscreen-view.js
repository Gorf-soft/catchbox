/**
 * views/fullscreen-view.js — 3단계 풀스크린 뷰.
 * INTERFACES.md §5, §0-12 (압축 X), §0-13 (무한 줌).
 *
 * 구조:
 *   ┌─[← 닫기]  캐치박스 4K 원본앨범          [3000×4000 · 5.3MB ℹ]─┐
 *   │                                                                  │
 *   │                                                                  │
 *   │              <원본 4K 사진/영상 — pinch-zoom>                    │
 *   │                                                                  │
 *   │                                                                  │
 *   ├─다이얼 (모바일=하단 가로 / PC=우측 세로)──────────────────────┤
 *   ├─❤ 8       💬 3       ⬆        ⬇        ⋯─────────────────────┤
 *   └──────────────────────────────────────────────────────────────────┘
 *
 * 사용자 결정:
 *   - 카톡 웹뷰는 자체 frame 자동 숨김 (스크롤 ↑) → 우리는 우리 UI 만
 *   - 5 버튼 자리 = ❤ 💬 ⬆ ⬇ ⋯ (부록 A 확정)
 *   - 더블탭 → ❤ 좋아요 토글 (구글 포토 식)
 *   - ⬇ = download-handler (Chrome 차단 회피)
 *   - ⋯ 더보기 = "전체 저장 / 앨범 추가" (Phase 후속)
 *
 * 모듈:
 *   - photo-strip (CSS scroll-snap horizontal)
 *   - pinch-zoom  (각 슬라이드 <img> 에 attach)
 *   - dial-strip  (양방향 동기)
 *   - resolution-badge (우상단)
 *   - media-player (영상)
 *   - auto-hide-controller (3초 후 숨김)
 *   - reaction-button + counter (Phase C-4)
 *   - comment-sheet (Phase C-4)
 */

import { apiClient }         from "../core/api-client.js";
import { autoHideController } from "../core/auto-hide-controller.js";
import { photoStrip }         from "../components/photo-strip.js";
import { dialStrip }          from "../components/dial-strip.js";
import { pinchZoom }          from "../components/pinch-zoom.js";
import { resolutionBadge }    from "../components/resolution-badge.js";

let _mounted = null;
let _state = null;
let _strip = null;
let _dial = null;
let _autoHide = null;
let _pzInstances = new Map();   // photoId → zoom instance
let _onKeyDown = null;

function _esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[c]));
}

function _isPC(state) {
  const env = state.get("env") || {};
  return !!env.isPC;
}

function _renderShell(folderName) {
  return `
    <div class="fs-root">
      <header class="fs-header">
        <button class="fs-close" data-act="close" aria-label="닫기">←</button>
        <div class="fs-title">${_esc(folderName || "캐치박스 4K 원본앨범")}</div>
        <div class="fs-meta" id="fs-meta"></div>
      </header>

      <div class="fs-stage" id="fs-stage"></div>

      <div class="fs-dial-slot" id="fs-dial-slot"></div>

      <footer class="fs-actions" id="fs-actions">
        <button class="fs-act" data-act="like"     aria-label="좋아요">
          <span class="fs-act-icon">❤</span>
          <span class="fs-act-count" id="fs-like-count">0</span>
        </button>
        <button class="fs-act" data-act="comment"  aria-label="댓글">
          <span class="fs-act-icon">💬</span>
          <span class="fs-act-count" id="fs-comment-count">0</span>
        </button>
        <button class="fs-act" data-act="upload"   aria-label="사진 추가" id="fs-act-upload">
          <span class="fs-act-icon">⬆</span>
        </button>
        <button class="fs-act" data-act="download" aria-label="내려받기">
          <span class="fs-act-icon">⬇</span>
        </button>
        <button class="fs-act" data-act="more"     aria-label="더보기">
          <span class="fs-act-icon">⋯</span>
        </button>
      </footer>
    </div>
  `;
}

async function _onAction(act) {
  if (!_state || !_mounted) return;
  const photos = window._gridState || _state.get("photos") || [];
  const idx = _state.get("currentPhotoIdx") || 0;
  const p = photos[idx];

  if (act === "close") {
    const { viewRouter } = await import("../core/view-router.js");
    viewRouter.switch("grid");
    return;
  }
  if (act === "like" && p) {
    try {
      const { reactionButton } = await import("../components/reaction-button.js");
      if (reactionButton && reactionButton.toggle) {
        await reactionButton.toggle(_state, p.id);
        _updateCounters(p.id);
      }
    } catch (e) {
      console.warn("[fullscreen] like failed", e);
    }
    return;
  }
  if (act === "comment" && p) {
    try {
      const { commentSheet } = await import("../components/comment-sheet.js");
      if (commentSheet && commentSheet.open) commentSheet.open(_state, p.id);
    } catch (e) {
      console.warn("[fullscreen] comment failed", e);
    }
    return;
  }
  if (act === "upload") {
    const { uploadModal } = await import("../components/upload-modal.js");
    if (uploadModal && uploadModal.open) uploadModal.open(_state);
    return;
  }
  if (act === "download" && p) {
    try {
      const { downloadHandler } = await import("../components/download-handler.js");
      if (downloadHandler && downloadHandler.downloadOne) {
        await downloadHandler.downloadOne(_state.get("token"), _state.get("key"), p);
      } else {
        // fallback: 직접 attachment URL 열기
        const url = apiClient.getPhotoUrlOriginal(_state.get("token"), _state.get("key"), p.path);
        location.href = url;
      }
    } catch (e) {
      console.warn("[fullscreen] download failed", e);
    }
    return;
  }
  if (act === "more") {
    alert("더보기 — 전체 저장 / 앨범 추가 (Phase 후속)");
  }
}

function _updateMeta(photo) {
  const el = document.getElementById("fs-meta");
  if (!el || !photo) return;
  el.innerHTML = resolutionBadge.render({
    width:    photo.width,
    height:   photo.height,
    type:     photo.type,
    duration: photo.duration,
    bytes:    photo.bytes,
  });
}

function _updateCounters(photoId) {
  if (!_state) return;
  const reactions = _state.get("reactions") || {};
  const comments = _state.get("comments") || {};
  const likeCount = (reactions[photoId] && reactions[photoId].count) || 0;
  const cmCount = (comments[photoId] && comments[photoId].length) || 0;
  const likeEl = document.getElementById("fs-like-count");
  const cmEl = document.getElementById("fs-comment-count");
  if (likeEl) likeEl.textContent = String(likeCount);
  if (cmEl) cmEl.textContent = String(cmCount);
  // ❤ 누른 상태 마커
  const likeBtn = document.querySelector('.fs-act[data-act="like"]');
  if (likeBtn) likeBtn.classList.toggle("is-mine", !!(reactions[photoId] && reactions[photoId].mine));
}

function _attachZoomToCurrent() {
  if (!_strip) return;
  const strip = _strip.getStrip();
  const slide = strip.querySelector(`.ps-slide[data-idx="${_state.get("currentPhotoIdx") || 0}"]`);
  if (!slide) return;
  const media = slide.querySelector(".ps-media");
  if (!media) return;
  const photoId = slide.dataset.photoId;
  if (_pzInstances.has(photoId)) return;
  // 영상엔 줌 적용 X (브라우저 native control)
  if (slide.dataset.type === "video") return;

  const pz = pinchZoom.attach(media, {
    maxScale: 4,
    onZoomChange: (s) => {
      if (_strip && _strip.setZoomLock) _strip.setZoomLock(s > 1.05);
    },
  });
  _pzInstances.set(photoId, pz);
}

function _onIdxChange(idx) {
  if (!_state) return;
  _state.set({ currentPhotoIdx: idx });

  const photos = window._gridState || _state.get("photos") || [];
  const p = photos[idx];
  if (p) {
    _updateMeta(p);
    _updateCounters(p.id);
  }

  // upload 버튼 — allowUpload 따라 표시
  const upBtn = document.getElementById("fs-act-upload");
  if (upBtn) upBtn.style.display = _state.get("allowUpload") ? "" : "none";

  // 다이얼 active 동기화
  if (_dial && _dial.setActive) _dial.setActive(idx);

  // 줌 attach
  _attachZoomToCurrent();
}

export const fullscreenView = {
  async mount(container, state, params = {}) {
    _mounted = container;
    _state = state;
    _pzInstances = new Map();

    const photos = window._gridState || state.get("photos") || [];
    if (photos.length === 0) {
      container.innerHTML = `
        <div class="placeholder">
          <div style="text-align:center;padding:40px;">
            <div style="font-size:24px;margin-bottom:12px;">📷</div>
            <div>사진이 없어요</div>
          </div>
        </div>`;
      return;
    }

    const folderName = state.get("folderName") || "캐치박스 4K 원본앨범";
    const startIdx = Math.max(0, Math.min(photos.length - 1, params.startIdx || 0));
    state.set({ currentPhotoIdx: startIdx, view: "fullscreen" });

    container.innerHTML = _renderShell(folderName);
    container.classList.add("is-fullscreen");

    // 풀스크린 진입 시 헤더바 / floating menu 숨김 (외부 컨테이너)
    const hb = document.getElementById("headerBar");
    if (hb) hb.style.display = "none";
    const fm = document.getElementById("floatingMenu");
    if (fm) fm.hidden = true;

    // photo-strip
    const stage = container.querySelector("#fs-stage");
    _strip = photoStrip.mount(stage, {
      token: state.get("token"),
      key: state.get("key"),
      photos,
      startIdx,
      onIdxChange: _onIdxChange,
    });

    // dial-strip — orientation: PC=vertical / mobile=horizontal
    const dialSlot = container.querySelector("#fs-dial-slot");
    const orientation = _isPC(state) ? "vertical" : "horizontal";
    dialSlot.classList.toggle("ds-slot-vertical", orientation === "vertical");
    _dial = dialStrip.mount(dialSlot, {
      token: state.get("token"),
      key: state.get("key"),
      photos,
      orientation,
      startIdx,
      onIdxChange: (idx) => {
        if (_strip && _strip.goTo) _strip.goTo(idx);
      },
    });

    // 액션 footer 클릭
    const footer = container.querySelector("#fs-actions");
    footer.addEventListener("click", (e) => {
      const btn = e.target.closest(".fs-act");
      if (!btn) return;
      _onAction(btn.dataset.act);
    });

    // 헤더 닫기
    container.querySelector(".fs-close").addEventListener("click", () => _onAction("close"));

    // 키보드 ← → Esc
    _onKeyDown = (e) => {
      const photos2 = window._gridState || _state.get("photos") || [];
      let idx = _state.get("currentPhotoIdx") || 0;
      if (e.key === "Escape") { _onAction("close"); }
      else if (e.key === "ArrowLeft" && idx > 0) {
        idx -= 1;
        _strip && _strip.goTo && _strip.goTo(idx);
      }
      else if (e.key === "ArrowRight" && idx < photos2.length - 1) {
        idx += 1;
        _strip && _strip.goTo && _strip.goTo(idx);
      }
    };
    window.addEventListener("keydown", _onKeyDown);

    // 자동 숨김 (3초)
    _autoHide = autoHideController.attach({
      root: container,
      onShow: () => container.classList.add("is-ui-visible"),
      onHide: () => container.classList.remove("is-ui-visible"),
      delay: 3000,
    });

    // 더블탭 → ❤ 좋아요 (구글 포토 식)
    const stageEl = container.querySelector("#fs-stage");
    let lastTap = 0;
    stageEl.addEventListener("pointerup", (e) => {
      // 줌 상태에선 더블탭 = 줌 토글 (pinch-zoom 이 처리)
      const photos2 = window._gridState || _state.get("photos") || [];
      const p = photos2[_state.get("currentPhotoIdx") || 0];
      if (!p) return;
      const pz = _pzInstances.get(p.id);
      if (pz && pz.scale > 1.05) return;
      const now = Date.now();
      if (now - lastTap < 280) {
        _onAction("like");
        lastTap = 0;
      } else {
        lastTap = now;
      }
    });

    // 초기 setup
    _onIdxChange(startIdx);

    // 소셜 feed lazy 로딩 (Phase C-4 백엔드 연동)
    try {
      const feed = await apiClient.getSocialFeed(state.get("token"), state.get("key"));
      if (feed && feed.reactions) state.set({ reactions: feed.reactions });
      if (feed && feed.comments)  state.set({ comments: feed.comments });
      _updateCounters((window._gridState || state.get("photos"))[startIdx]?.id || "");
    } catch (e) {
      // backend 없으면 0 으로 표시 (Phase C-4 가 만들 endpoint)
      console.debug("[fullscreen] social feed unavailable", e?.message);
    }
  },

  unmount() {
    if (_onKeyDown) window.removeEventListener("keydown", _onKeyDown);
    if (_autoHide && _autoHide.detach) _autoHide.detach();
    if (_strip && _strip.unmount) _strip.unmount();
    if (_dial && _dial.unmount) _dial.unmount();
    for (const pz of _pzInstances.values()) {
      try { pz.detach(); } catch {}
    }
    _pzInstances.clear();

    // 헤더바 복귀
    const hb = document.getElementById("headerBar");
    if (hb) hb.style.display = "";

    if (_mounted) {
      _mounted.classList.remove("is-fullscreen", "is-ui-visible");
      _mounted.innerHTML = "";
      _mounted = null;
    }
    _state = null;
    _strip = null;
    _dial = null;
    _autoHide = null;
    _onKeyDown = null;
  },
};
