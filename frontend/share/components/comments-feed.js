/**
 * components/comments-feed.js — 모든 사진의 댓글/좋아요 모아보기 (구글 포토 식).
 * INTERFACES.md §5.
 *
 * 사용자 결정:
 *   "구글 포토는 댓글 달린 사진과 하트 달린 사진을 모아서 한곳에서 보여줍니다"
 *
 * 흐름:
 *   1. 헤더 메뉴 ❤ 댓글기록 → commentsFeed.open(state)
 *   2. 전체 social feed 가져옴
 *   3. photoId 별로 group + 시간 역순
 *   4. 사진 썸네일 옆 댓글 텍스트 (구글 포토 layout)
 *   5. 항목 클릭 → fullscreen + 해당 photoId
 */

import { apiClient }     from "../core/api-client.js";
import { guestIdentity } from "../core/guest-identity.js";

let _root = null;
let _state = null;

function _esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[c]));
}

function _fmtTime(ts) {
  if (!Number.isFinite(ts)) return "";
  const diff = Date.now() / 1000 - ts;
  if (diff < 60) return "방금 전";
  if (diff < 3600) return `${Math.floor(diff / 60)}분 전`;
  if (diff < 86400) return `${Math.floor(diff / 3600)}시간 전`;
  const d = new Date(ts * 1000);
  return `${d.getMonth() + 1}월 ${d.getDate()}일`;
}

function _findPhoto(photoId) {
  const photos = window._gridState || _state.get("photos") || [];
  return photos.find(p => p.id === photoId);
}

function _renderItem(photo, items, token, key) {
  if (!photo) return "";
  const thumbUrl = apiClient.getThumbUrl(token, key, photo.path, 400);
  const newestTs = items.reduce((m, it) => Math.max(m, it.ts || 0), 0);
  const myGid = guestIdentity.getId();

  return `
    <div class="cf-item" data-photo-id="${_esc(photo.id)}">
      <div class="cf-thumb">
        <img src="${_esc(thumbUrl)}" alt="" loading="lazy">
      </div>
      <div class="cf-detail">
        <div class="cf-time">${_fmtTime(newestTs)}</div>
        ${items.map(it => {
          // Phase G-5 P1-1: feed 가 mine: bool 만 응답
          const itMine = !!(it.mine || (it.guestId && it.guestId === myGid));
          if (it.kind === "reaction") {
            return `<div class="cf-row cf-row-react ${itMine ? 'is-mine' : ''}">
              <span class="cf-name">${_esc(it.guestName)}</span>
              <span class="cf-text">❤ 좋아요를 눌렀어요</span>
            </div>`;
          }
          return `<div class="cf-row cf-row-cm ${itMine ? 'is-mine' : ''}">
            <span class="cf-name">${_esc(it.guestName)}</span>
            <span class="cf-text">${_esc(it.text)}</span>
          </div>`;
        }).join("")}
      </div>
    </div>
  `;
}

async function _renderAll() {
  if (!_root || !_state) return;
  const token = _state.get("token");
  const key = _state.get("key");

  const listEl = _root.querySelector(".cf-list");
  if (!listEl) return;
  listEl.innerHTML = `<div class="cf-loading">불러오는 중…</div>`;

  let feed;
  try {
    feed = await apiClient.getSocialFeed(token, key, guestIdentity.getId());
  } catch (e) {
    listEl.innerHTML = `<div class="cf-empty">아직 댓글이나 좋아요가 없어요</div>`;
    return;
  }
  const reactions = feed?.reactions || {};
  const comments = feed?.comments || {};

  // photoId 별로 합치고 시간순
  const merged = new Map();
  for (const [pid, r] of Object.entries(reactions)) {
    if (!r || r.count <= 0) continue;
    if (!merged.has(pid)) merged.set(pid, []);
    merged.get(pid).push({ kind: "reaction", ts: Math.floor(Date.now() / 1000), guestId: "", guestName: `${r.count}명` });
  }
  for (const [pid, arr] of Object.entries(comments)) {
    for (const c of arr) {
      if (c.deleted) continue;
      if (!merged.has(pid)) merged.set(pid, []);
      merged.get(pid).push({ kind: "comment", ...c });
    }
  }

  if (merged.size === 0) {
    listEl.innerHTML = `<div class="cf-empty">아직 댓글이나 좋아요가 없어요</div>`;
    return;
  }

  // photoId 별 newest ts 로 정렬
  const photoOrder = Array.from(merged.entries())
    .map(([pid, items]) => ({
      pid, items,
      newest: items.reduce((m, it) => Math.max(m, it.ts || 0), 0),
    }))
    .sort((a, b) => b.newest - a.newest);

  const html = photoOrder.map(({ pid, items }) => {
    items.sort((a, b) => b.ts - a.ts);
    return _renderItem(_findPhoto(pid), items, token, key);
  }).join("");
  listEl.innerHTML = html || `<div class="cf-empty">아직 댓글이나 좋아요가 없어요</div>`;

  // 항목 클릭 → fullscreen
  listEl.querySelectorAll(".cf-item").forEach(el => {
    el.addEventListener("click", async (e) => {
      const photoId = el.dataset.photoId;
      const photos = window._gridState || _state.get("photos") || [];
      const idx = photos.findIndex(p => p.id === photoId);
      if (idx < 0) return;
      commentsFeed.close();
      const { viewRouter } = await import("../core/view-router.js");
      viewRouter.switch("fullscreen", { startIdx: idx });
    });
  });
}

export const commentsFeed = {
  /** @param {{get: Function, set: Function}} state */
  async open(state) {
    _state = state;
    let host = document.getElementById("commentsFeedRoot");
    if (!host) {
      host = document.createElement("div");
      host.id = "commentsFeedRoot";
      host.className = "comments-feed";
      document.body.appendChild(host);
    }
    _root = host;
    _root.hidden = false;
    _root.innerHTML = `
      <div class="cf-backdrop"></div>
      <aside class="cf-panel">
        <header class="cf-header">
          <button class="cf-close" aria-label="닫기">×</button>
          <div class="cf-title">댓글기록</div>
        </header>
        <div class="cf-list"></div>
      </aside>
    `;
    requestAnimationFrame(() => _root.classList.add("is-open"));
    _root.querySelector(".cf-close").addEventListener("click", () => commentsFeed.close());
    _root.querySelector(".cf-backdrop").addEventListener("click", () => commentsFeed.close());

    await _renderAll();
  },

  close() {
    if (!_root) return;
    _root.classList.remove("is-open");
    setTimeout(() => {
      if (_root) { _root.hidden = true; _root.innerHTML = ""; }
      _root = null;
      _state = null;
    }, 240);
  },
};

if (typeof window !== 'undefined' && window.CB_DEBUG) {
  console.log('[cb-share] components/comments-feed loaded');
}
