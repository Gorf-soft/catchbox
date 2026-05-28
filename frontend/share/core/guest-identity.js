/**
 * core/guest-identity.js — 게스트 식별 (localStorage guestId + cookie 닉네임).
 * INTERFACES.md §0-10, §1 (api.getGuestId/Name/setName).
 *
 * 사용자 결정 (2026-05-28):
 *   - guestId  = localStorage 영구 (브라우저 단위 자동 생성)
 *   - guestName = cookie 30일 (사용자 입력)
 *   - 댓글/좋아요 시 header X-Guest-Id, X-Guest-Name 자동 부착
 */

const LS_KEY = "catchbox_guest_id";
const COOKIE_NAME = "catchbox_guest_name";
const COOKIE_TTL_SEC = 30 * 24 * 60 * 60;  // 30일

function _newGuestId() {
  // 12자 hex — 충돌 확률 무시할 만한 수준
  const arr = new Uint8Array(8);
  if (typeof crypto !== "undefined" && crypto.getRandomValues) {
    crypto.getRandomValues(arr);
  } else {
    for (let i = 0; i < 8; i++) arr[i] = Math.floor(Math.random() * 256);
  }
  return "g_" + Array.from(arr).map(b => b.toString(16).padStart(2, "0")).join("");
}

function _getCookie(name) {
  const parts = (document.cookie || "").split(";");
  for (const p of parts) {
    const [k, ...rest] = p.trim().split("=");
    if (k === name) return decodeURIComponent(rest.join("="));
  }
  return null;
}

function _setCookie(name, value, ttlSec) {
  const exp = new Date(Date.now() + ttlSec * 1000).toUTCString();
  document.cookie = `${name}=${encodeURIComponent(value)}; expires=${exp}; path=/; SameSite=Lax`;
}

export const guestIdentity = {
  getId() {
    let id = "";
    try { id = localStorage.getItem(LS_KEY) || ""; } catch {}
    if (!id) {
      id = _newGuestId();
      try { localStorage.setItem(LS_KEY, id); } catch {}
    }
    return id;
  },

  getName() {
    return _getCookie(COOKIE_NAME);
  },

  setName(name) {
    const v = String(name || "").trim().slice(0, 40);
    if (!v) return false;
    _setCookie(COOKIE_NAME, v, COOKIE_TTL_SEC);
    return true;
  },

  clear() {
    try { localStorage.removeItem(LS_KEY); } catch {}
    _setCookie(COOKIE_NAME, "", 0);
  },
};

if (typeof window !== 'undefined' && window.CB_DEBUG) {
  console.log('[cb-share] core/guest-identity loaded');
}
