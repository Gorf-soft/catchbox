/**
 * components/pinch-zoom.js — 무한 핀치 줌 + 더블탭 토글 + PC 휠 줌.
 * INTERFACES.md §0-13 ("핀치 줌 = 무한, 4K 사진은 4000px 까지").
 *
 * PointerEvent 기반 (모바일 멀티터치 + PC 마우스/휠 + Mac trackpad 핀치 모두).
 * transform: translate3d + scale — GPU 가속.
 *
 *   const pz = pinchZoom.attach(imgEl, { maxScale: 4 });
 *   pz.reset();
 *   pz.detach();
 *
 * 줌 한도:
 *   - 4000px 사진 + 1000px 표시 → maxScale = 4 (사용자 결정)
 *   - 더블탭 → 1 ↔ 2.5 토글
 */

export const pinchZoom = {
  /**
   * @param {HTMLElement} target — <img> 또는 wrapper
   * @param {{
   *   minScale?: number,
   *   maxScale?: number,
   *   onZoomChange?: (scale: number) => void,
   * }} [opts]
   */
  attach(target, opts = {}) {
    const minScale = opts.minScale || 1;
    const maxScale = opts.maxScale || 4;
    const onZoomChange = opts.onZoomChange;

    let scale = 1, tx = 0, ty = 0;
    let startDist = 0, startScale = 1;
    let startMidX = 0, startMidY = 0;
    let startTx = 0, startTy = 0;
    const pointers = new Map();
    let lastTapTs = 0;

    function apply() {
      target.style.transform = `translate3d(${tx}px, ${ty}px, 0) scale(${scale})`;
      target.style.transformOrigin = "0 0";
      if (onZoomChange) onZoomChange(scale);
    }

    function reset() {
      scale = 1; tx = 0; ty = 0;
      target.style.transition = "transform 0.25s ease";
      apply();
      setTimeout(() => { target.style.transition = ""; }, 260);
    }

    function clampScale(s) {
      return Math.max(minScale, Math.min(maxScale, s));
    }

    function onPointerDown(e) {
      pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
      try { target.setPointerCapture(e.pointerId); } catch {}

      if (pointers.size === 2) {
        const pts = Array.from(pointers.values());
        const dx = pts[1].x - pts[0].x;
        const dy = pts[1].y - pts[0].y;
        startDist = Math.hypot(dx, dy) || 1;
        startScale = scale;
        startMidX = (pts[0].x + pts[1].x) / 2;
        startMidY = (pts[0].y + pts[1].y) / 2;
        startTx = tx; startTy = ty;
      } else if (pointers.size === 1) {
        startTx = tx; startTy = ty;
        startMidX = e.clientX; startMidY = e.clientY;
      }
    }

    function onPointerMove(e) {
      if (!pointers.has(e.pointerId)) return;
      pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });

      if (pointers.size === 2) {
        const pts = Array.from(pointers.values());
        const dx = pts[1].x - pts[0].x;
        const dy = pts[1].y - pts[0].y;
        const dist = Math.hypot(dx, dy) || 1;
        const ratio = dist / startDist;
        scale = clampScale(startScale * ratio);
        apply();
      } else if (pointers.size === 1 && scale > 1.01) {
        // 줌 상태에서 단일 드래그 = pan
        tx = startTx + (e.clientX - startMidX);
        ty = startTy + (e.clientY - startMidY);
        apply();
      }
      // 줌 안 됐으면 스와이프는 photo-strip 의 native scroll-snap 이 처리
    }

    function onPointerUp(e) {
      pointers.delete(e.pointerId);
      try { target.releasePointerCapture(e.pointerId); } catch {}

      // 더블탭 → 줌 토글
      if (pointers.size === 0) {
        const now = Date.now();
        if (now - lastTapTs < 280) {
          if (scale > 1.05) {
            scale = 1; tx = 0; ty = 0;
          } else {
            scale = clampScale(2.5);
          }
          target.style.transition = "transform 0.25s ease";
          apply();
          setTimeout(() => { target.style.transition = ""; }, 260);
          lastTapTs = 0;
        } else {
          lastTapTs = now;
        }
      }
    }

    function onWheel(e) {
      // PC 휠 / Mac trackpad 핀치 (ctrlKey/metaKey 신호)
      if (!e.ctrlKey && !e.metaKey) return;
      e.preventDefault();
      const delta = -e.deltaY * 0.01;
      scale = clampScale(scale * (1 + delta));
      apply();
    }

    target.style.touchAction = "none";
    target.addEventListener("pointerdown", onPointerDown);
    target.addEventListener("pointermove", onPointerMove);
    target.addEventListener("pointerup", onPointerUp);
    target.addEventListener("pointercancel", onPointerUp);
    target.addEventListener("wheel", onWheel, { passive: false });

    return {
      reset,
      get scale() { return scale; },
      detach() {
        target.removeEventListener("pointerdown", onPointerDown);
        target.removeEventListener("pointermove", onPointerMove);
        target.removeEventListener("pointerup", onPointerUp);
        target.removeEventListener("pointercancel", onPointerUp);
        target.removeEventListener("wheel", onWheel);
        target.style.transform = "";
        target.style.touchAction = "";
        target.style.transformOrigin = "";
      },
    };
  },
};

if (typeof window !== 'undefined' && window.CB_DEBUG) {
  console.log('[cb-share] components/pinch-zoom loaded');
}
