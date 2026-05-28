/**
 * components/reaction-button.js — ❤ 좋아요 토글 (optimistic + WS 확인).
 * INTERFACES.md §5, §0-9.
 *
 * 사용처:
 *   - fullscreen-view 액션 footer ❤
 *   - 격자 셀 더블탭 (Phase 후속)
 *   - comments-feed (Phase C-4)
 *
 * 흐름:
 *   1. 현재 state.reactions[photoId].mine 검사
 *   2. mine=true 면 removeReaction, false 면 addReaction
 *   3. optimistic update: state 즉시 갱신 + UI 반영
 *   4. API 응답 → 카운트 보정
 *   5. WS 가 도착하면 notification-manager 가 다시 state.set (충돌 X)
 */

import { apiClient }    from "../core/api-client.js";
import { guestIdentity } from "../core/guest-identity.js";

export const reactionButton = {
  /**
   * @param {{get: Function, set: Function}} state
   * @param {string} photoId
   * @returns {Promise<{count: number, mine: boolean}>}
   */
  async toggle(state, photoId) {
    if (!photoId) return { count: 0, mine: false };
    const token = state.get("token");
    const key = state.get("key");
    const guestId = guestIdentity.getId();
    const guestName = guestIdentity.getName() || "익명";

    const reactions = { ...(state.get("reactions") || {}) };
    const cur = reactions[photoId] || { count: 0, mine: false };
    const willAdd = !cur.mine;

    // optimistic update
    const optimistic = {
      count: willAdd ? cur.count + 1 : Math.max(0, cur.count - 1),
      mine: willAdd,
    };
    reactions[photoId] = optimistic;
    state.set({ reactions });

    try {
      const r = willAdd
        ? await apiClient.addReaction(token, key, photoId, guestId, guestName)
        : await apiClient.removeReaction(token, key, photoId, guestId);

      // 서버 응답으로 보정
      const next = {
        count: Number.isFinite(r.count) ? r.count : optimistic.count,
        mine: typeof r.mine === "boolean" ? r.mine : willAdd,
      };
      const final = { ...(state.get("reactions") || {}) };
      final[photoId] = next;
      state.set({ reactions: final });
      return next;
    } catch (e) {
      // 롤백
      const rollback = { ...(state.get("reactions") || {}) };
      rollback[photoId] = cur;
      state.set({ reactions: rollback });
      console.warn("[reaction] toggle failed", e);
      return cur;
    }
  },
};

if (typeof window !== 'undefined' && window.CB_DEBUG) {
  console.log('[cb-share] components/reaction-button loaded');
}
