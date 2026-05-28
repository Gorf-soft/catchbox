/**
 * core/api-client.js — Phase C-1+ 구현.
 * INTERFACES.md §1 참고.
 */

async function _get(path, params = {}) {
  const url = new URL(path, location.origin);
  for (const [k, v] of Object.entries(params)) {
    if (v !== undefined && v !== null && v !== "") url.searchParams.set(k, v);
  }
  const r = await fetch(url.toString(), { credentials: "same-origin", cache: "no-store" });
  if (!r.ok) throw new Error(`HTTP ${r.status} on ${path}`);
  return r.json();
}

async function _post(path, body = {}, headers = {}) {
  const r = await fetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json", ...headers },
    body: JSON.stringify(body),
    credentials: "same-origin",
  });
  if (!r.ok) throw new Error(`HTTP ${r.status} on ${path}`);
  return r.json();
}

export const apiClient = {
  // ── 폴더 / 메타 ────────────────────────────────────────
  async getMeta(token, key) {
    const j = await _get("/api/v5/share/album/meta", { token, key });
    if (!j.ok) throw new Error(j.error || "meta_failed");
    return j;
  },

  async getSubfolders(token, key) {
    const j = await _get("/api/v5/share/album/subfolders", { token, key });
    if (!j.ok) throw new Error(j.error || "subfolders_failed");
    return j.subfolders || [];
  },

  async getPhotos(token, key, opts = {}) {
    const j = await _get("/api/v5/share/album/photos", {
      token, key,
      page: opts.page || 1,
      limit: opts.limit || 50,
      subfolder: opts.subfolder || "",
    });
    if (!j.ok) throw new Error(j.error || "photos_failed");
    return { photos: j.photos, hasMore: j.hasMore, total: j.total };
  },

  // ── 사진 / 영상 URL ────────────────────────────────────
  // 백엔드 endpoints (api_share.py):
  //   /api/share/{token}/stream?k=&rel=             — 원본 (inline)
  //   /api/share/{token}/stream?k=&rel=&download=1  — 원본 (attachment)
  //   /api/share/{token}/thumb?k=&rel=&size=400     — 격자 썸네일
  //   /api/share/{token}/thumb?k=&rel=&size=preview — 라이트박스용 1600px
  getPhotoUrl(token, key, photoPath) {
    return `/api/share/${encodeURIComponent(token)}/stream?k=${encodeURIComponent(key)}&rel=${encodeURIComponent(photoPath)}`;
  },
  getPhotoUrlOriginal(token, key, photoPath) {
    return `/api/share/${encodeURIComponent(token)}/stream?k=${encodeURIComponent(key)}&rel=${encodeURIComponent(photoPath)}&download=1`;
  },
  getThumbUrl(token, key, photoPath, size = 400) {
    const sizeParam = size === "preview" ? "preview" : String(size);
    return `/api/share/${encodeURIComponent(token)}/thumb?k=${encodeURIComponent(key)}&rel=${encodeURIComponent(photoPath)}&size=${sizeParam}`;
  },
  getVideoUrl(token, key, photoPath) {
    // Phase D: /video endpoint 가 HEVC 자동 변환 (h264 패스스루)
    return `/api/share/${encodeURIComponent(token)}/video?k=${encodeURIComponent(key)}&rel=${encodeURIComponent(photoPath)}`;
  },
  getVideoSpriteUrl(token, key, photoPath, idx = 0) {
    return `/api/share/${encodeURIComponent(token)}/video-sprite?k=${encodeURIComponent(key)}&rel=${encodeURIComponent(photoPath)}&idx=${idx}`;
  },
  async getVideoProbe(token, key, photoPath) {
    return _get(`/api/share/${encodeURIComponent(token)}/video-probe`, { k: key, rel: photoPath });
  },

  // ── 소셜 (Phase C-4) ───────────────────────────────────
  // guestId / guestName 은 호출자가 명시 또는 guestIdentity 헬퍼가 채움.
  async addReaction(token, key, photoId, guestId, guestName) {
    return _post("/api/v5/share/social/reaction",
      { token, key, photoId, action: "add" },
      { "X-Guest-Id": guestId, "X-Guest-Name": guestName || "익명" });
  },
  async removeReaction(token, key, photoId, guestId) {
    return _post("/api/v5/share/social/reaction",
      { token, key, photoId, action: "remove" },
      { "X-Guest-Id": guestId });
  },
  async postComment(token, key, photoId, text, guestId, guestName, parentId = null) {
    return _post("/api/v5/share/social/comment",
      { token, key, photoId, text, parentId },
      { "X-Guest-Id": guestId, "X-Guest-Name": guestName || "익명" });
  },
  async deleteComment(token, key, commentId, guestId) {
    const r = await fetch(`/api/v5/share/social/comment/${encodeURIComponent(commentId)}`, {
      method: "DELETE",
      headers: { "X-Guest-Id": guestId },
      credentials: "same-origin",
    });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    return r.json();
  },
  async getSocialFeed(token, key, guestId = "") {
    const headers = guestId ? { "X-Guest-Id": guestId } : {};
    const url = new URL("/api/v5/share/social/feed", location.origin);
    url.searchParams.set("token", token);
    url.searchParams.set("key", key);
    const r = await fetch(url.toString(), { headers, credentials: "same-origin", cache: "no-store" });
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    return r.json();
  },

  // ── WS ─────────────────────────────────────────────────
  subscribeWS(token, key, onMessage) {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const wsUrl = `${proto}//${location.host}/api/ws/progress`;
    let ws = null, stopped = false, retryTimer = null;
    function connect() {
      if (stopped) return;
      try { ws = new WebSocket(wsUrl); } catch { schedReconn(); return; }
      ws.onmessage = (ev) => { try { onMessage(JSON.parse(ev.data)); } catch {} };
      ws.onclose = () => { ws = null; schedReconn(); };
    }
    function schedReconn() {
      if (stopped) return;
      clearTimeout(retryTimer);
      retryTimer = setTimeout(connect, 2000);
    }
    connect();
    return () => { stopped = true; clearTimeout(retryTimer); try { ws && ws.close(); } catch {} };
  },
};
