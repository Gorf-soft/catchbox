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
  // Phase G-2 (2026-05-29): 풀스크린 첫 표시용 1600px preview WebP
  getPhotoPreviewUrl(token, key, photoPath) {
    return this.getThumbUrl(token, key, photoPath, "preview");
  },
  getVideoUrl(token, key, photoPath) {
    // 2026-05-30 (ChatGPT + Gemini 자문 일치): /video (transcode 분기) 폐기.
    //   옛 share_player.html 패턴 회복 — /stream 직결 + native <video src>.
    //   Range request / 버퍼링 / 하드웨어 디코딩 / preload 정책 모두 OS 가 처리.
    //   HEVC 같은 비호환 영상은 video element 의 error 이벤트로 fallback 안내.
    //   "지원 안 되는 영상까지 어떻게든 보이게" 시도 안 함 (MVP 정책).
    return `/api/share/${encodeURIComponent(token)}/stream?k=${encodeURIComponent(key)}&rel=${encodeURIComponent(photoPath)}`;
  },
  getVideoSpriteUrl(token, key, photoPath, idx = 0) {
    return `/api/share/${encodeURIComponent(token)}/video-sprite?k=${encodeURIComponent(key)}&rel=${encodeURIComponent(photoPath)}&idx=${idx}`;
  },
  // 2026-05-30 (사용자 요청): 유튜브식 hover 휘리릭 미리보기 (animated WebP).
  getVideoPreviewAnimUrl(token, key, photoPath) {
    return `/api/share/${encodeURIComponent(token)}/video-preview-anim?k=${encodeURIComponent(key)}&rel=${encodeURIComponent(photoPath)}`;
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
  // Phase G-1 P0-3 (2026-05-29): 옛 /api/ws/progress 는 LAN Token Gate 로 외부 차단.
  //   외부 게스트도 share_reaction / share_comment 실시간 받으려면
  //   /api/v5/share/social/ws?token=&key= 로 share 방 구독.
  subscribeWS(token, key, onMessage) {
    const proto = location.protocol === "https:" ? "wss:" : "ws:";
    const wsUrl = `${proto}//${location.host}/api/v5/share/social/ws`
      + `?token=${encodeURIComponent(token)}`
      + `&key=${encodeURIComponent(key)}`;
    let ws = null, stopped = false, retryTimer = null, pingTimer = null;
    function connect() {
      if (stopped) return;
      try { ws = new WebSocket(wsUrl); } catch { schedReconn(); return; }
      ws.onmessage = (ev) => { try { onMessage(JSON.parse(ev.data)); } catch {} };
      ws.onclose = () => { ws = null; clearInterval(pingTimer); schedReconn(); };
      ws.onopen = () => {
        // keep-alive ping (서버는 receive_text 만 함)
        pingTimer = setInterval(() => {
          try { ws && ws.readyState === 1 && ws.send("ping"); } catch {}
        }, 25000);
      };
    }
    function schedReconn() {
      if (stopped) return;
      clearTimeout(retryTimer);
      retryTimer = setTimeout(connect, 2000);
    }
    connect();
    return () => {
      stopped = true;
      clearTimeout(retryTimer);
      clearInterval(pingTimer);
      try { ws && ws.close(); } catch {}
    };
  },
};
