/**
 * hwp-preview.js — @rhwp/core(MIT, Edward Kim) WASM 으로 HWP/HWPX 인앱 미리보기.
 *
 * 🔴 _뷰어 전용_ — @rhwp/editor 는 안 씀. HwpDocument.renderPageSvg(i) 로 페이지를 SVG 문자열로
 *   받아 그대로 주입(브라우저 네이티브 렌더). 편집/저장 기능 없음(캐치박스=뷰어/클라우드).
 * 🔴 lazy-load: HWP 를 _처음 열 때만_ 5.5MB WASM 을 init → 평소 시작 부담 0.
 * 🔴 measureTextWidth: WASM 이 텍스트 레이아웃(줄바꿈·정렬) 계산에 부르는 _필수 전역_ (rhwp README).
 *
 * 라이선스: vendor/rhwp/LICENSE (MIT). 버전 핀 = 0.7.15.
 */

let _initPromise = null;
let _HwpDocument = null;

// WASM 이 호출하는 필수 전역 — canvas 2d 로 폰트별 텍스트 폭 측정.
function _ensureMeasure() {
  if (globalThis.measureTextWidth) return;
  let ctx = null, lastFont = "";
  globalThis.measureTextWidth = (font, text) => {
    if (!ctx) ctx = document.createElement("canvas").getContext("2d");
    if (font !== lastFont) { ctx.font = font; lastFont = font; }
    return ctx.measureText(text).width;
  };
}

// 1회만 — WASM 모듈 import + init. 동시 호출 안전(프로미스 캐시).
function _ensureInit() {
  if (_initPromise) return _initPromise;
  _initPromise = (async () => {
    _ensureMeasure();
    const mod = await import("./rhwp.js");
    const wasmUrl = new URL("./rhwp_bg.wasm", import.meta.url);
    await mod.default({ module_or_path: wasmUrl });
    _HwpDocument = mod.HwpDocument;
  })().catch((e) => { _initPromise = null; throw e; });   // 실패 시 재시도 허용
  return _initPromise;
}

/**
 * HWP/HWPX 바이트를 container 에 페이지별 SVG 로 렌더. 반환 = 페이지 수.
 * 실패 시 throw (호출자가 안내 카드 표시).
 */
export async function renderHwp(bytes, container) {
  await _ensureInit();
  const doc = new _HwpDocument(new Uint8Array(bytes));
  try {
    const n = doc.pageCount();
    const frag = document.createDocumentFragment();
    for (let i = 0; i < n; i++) {
      const page = document.createElement("div");
      page.className = "hwp-page";
      page.innerHTML = doc.renderPageSvg(i);   // SVG 문자열 (CSS font-family 로 폰트 지정)
      frag.appendChild(page);
    }
    container.innerHTML = "";
    container.appendChild(frag);
    return n;
  } finally {
    try { doc.free(); } catch (_) {}   // WASM 메모리 즉시 해제(SVG 는 이미 추출됨)
  }
}
