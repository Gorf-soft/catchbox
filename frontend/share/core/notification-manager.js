/**
 * core/notification-manager.js — WS share_reaction / share_comment 청취 + state 반영.
 * INTERFACES.md §4 (WS 이벤트 타입), §5.
 *
 * 흐름:
 *   1. bootstrap → apiClient.subscribeWS(token, key, onMsg)
 *   2. share_reaction → state.reactions[photoId] 갱신
 *   3. share_comment  → state.comments[photoId] 추가 (중복 ID 방지)
 *   4. 본인 (guestId 일치) 이벤트는 optimistic update 와 동일 → 무시 (중복 차감 방지)
 *
 *   const stop = notificationManager.start(state);
 *   stop();   // unsubscribe
 */

import { apiClient }     from "./api-client.js";
import { guestIdentity } from "./guest-identity.js";

export const notificationManager = {
  /**
   * @param {{get: Function, set: Function}} state
   * @returns {() => void} stop
   */
  start(state) {
    const token = state.get("token");
    const key = state.get("key");
    if (!token || !key) return () => {};
    const myGid = guestIdentity.getId();

    return apiClient.subscribeWS(token, key, (msg) => {
      if (!msg || !msg.type) return;
      const m = msg.message || {};

      // 다른 share 토큰의 이벤트는 무시
      if (m.token && m.token !== token) return;
      if (m.key && m.key !== key) return;

      if (msg.type === "share_reaction") {
        const photoId = m.photoId;
        if (!photoId) return;
        const reactions = { ...(state.get("reactions") || {}) };
        const cur = reactions[photoId] || { count: 0, mine: false };
        let next;
        if (typeof m.count === "number") {
          // 백엔드가 보낸 count 신뢰
          next = { count: m.count, mine: m.guestId === myGid ? (m.action !== "remove") : cur.mine };
        } else {
          const delta = m.action === "add" ? 1 : -1;
          next = { count: Math.max(0, cur.count + delta), mine: cur.mine };
        }
        // 본인 이벤트는 이미 optimistic 으로 반영됨 — 카운트만 보정
        if (m.guestId === myGid) {
          next = { count: next.count, mine: m.action !== "remove" };
        }
        reactions[photoId] = next;
        state.set({ reactions });
        return;
      }

      if (msg.type === "share_comment") {
        const photoId = m.photoId;
        if (!photoId) return;
        const all = { ...(state.get("comments") || {}) };
        const list = [...(all[photoId] || [])];
        // 중복 id 제거 + 임시 ID (tmp_*) 교체
        const existing = list.findIndex(c => c.id === m.id);
        if (existing >= 0) list[existing] = { ...list[existing], ...m };
        else list.push({
          id: m.id,
          ts: m.ts,
          guestId: m.guestId,
          guestName: m.guestName,
          text: m.text,
          parentId: m.parentId || null,
        });
        all[photoId] = list;
        state.set({ comments: all });
        return;
      }

      if (msg.type === "share_visit") {
        // Phase F — 방문 알림 (트레이뷰)
        return;
      }
    });
  },
};

if (typeof window !== 'undefined' && window.CB_DEBUG) {
  console.log('[cb-share] core/notification-manager loaded');
}
