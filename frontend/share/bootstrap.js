/**
 * frontend/share/bootstrap.js
 *
 * 진입점 — 모든 모듈 import + 초기화.
 * Phase B: stub. Phase C 부터 실 동작.
 *
 * 흐름:
 *   1. URL parse (token, key)
 *   2. api.getMeta() → state 채움
 *   3. notice-modal: 비번/노크/만료 분기
 *   4. view-router.decideInitial(meta) → cover-view 활성
 *   5. notification-manager.subscribeWS()
 *   6. header-bar / action-bar / floating-menu mount
 *
 * 참고: INTERFACES.md §5 모듈 의존성.
 */

import { apiClient }            from './core/api-client.js';
import { stateStore }           from './core/state-store.js';
import { viewRouter }           from './core/view-router.js';
import { headerBar }            from './core/header-bar.js';
import { floatingMenu }         from './core/floating-menu.js';
import { scrollDetector }       from './core/scroll-detector.js';
import { autoHideController }   from './core/auto-hide-controller.js';
import { guestIdentity }        from './core/guest-identity.js';
import { notificationManager }  from './core/notification-manager.js';
import { noticeModal }          from './core/notice-modal.js';
import { selectMode }           from './core/select-mode.js';
import { subfolderStore }       from './core/subfolder-store.js';
import { knockPoller }          from './core/knock-poller.js';

import { coverView }            from './views/cover-view.js';
import { gridView }             from './views/grid-view.js';
import { fullscreenView }       from './views/fullscreen-view.js';

// 환경 디버그 헬퍼 (window.CB_DEBUG=true 로 활성화)
window.CB_DEBUG = window.CB_DEBUG || false;

console.log('[cb-share] bootstrap start · Phase B stub');

// Phase B — 빈 placeholder 만 마운트
const vc = document.getElementById('viewContainer');
if (vc) {
  vc.innerHTML = `
    <div class="placeholder">
      <div style="text-align:center; padding:40px; color:#94A3B8;">
        <div style="font-size:24px; margin-bottom:12px;">🚧</div>
        <div style="font-size:14px;">캐치박스 4K 원본앨범</div>
        <div style="font-size:11px; margin-top:8px; opacity:0.6;">Phase B skeleton · Phase C 에서 동작</div>
      </div>
    </div>
  `;
}

// Phase C 부터 실제 흐름:
// const url = new URL(location.href);
// const token = ...;
// const key = url.searchParams.get('k');
// const meta = await apiClient.getMeta(token, key);
// stateStore.set({ token, key, ...meta });
// viewRouter.switch(viewRouter.decideInitial(meta));
// notificationManager.subscribeWS(token, key);
