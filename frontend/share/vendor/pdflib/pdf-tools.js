// 🧰 PDF 도구 — pdf-lib(MIT) 100% 클라이언트. 합치기/분할/회전. 서버0(캐치박스 무료 정체성).
//   rhwp/mammoth 와 동일 lazy-load(이 도구 쓸 때만 ~525KB 주입) → 시작 비용 0.
let _p = null;
function _loadPdfLib() {
  if (typeof window !== "undefined" && window.PDFLib) return Promise.resolve(window.PDFLib);
  if (_p) return _p;
  _p = new Promise((resolve, reject) => {
    const s = document.createElement("script");
    s.src = new URL("./pdf-lib.min.js", import.meta.url).href;
    s.onload = () => resolve(window.PDFLib);
    s.onerror = () => reject(new Error("pdf-lib load failed"));
    document.head.appendChild(s);
  });
  return _p;
}

// 여러 PDF(arrayBuffer 배열) → 하나로 합본. 순서 = 배열 순서. 반환 Uint8Array.
export async function mergePdfs(buffers) {
  const { PDFDocument } = await _loadPdfLib();
  const out = await PDFDocument.create();
  for (const buf of buffers) {
    const src = await PDFDocument.load(buf, { ignoreEncryption: true });
    const pages = await out.copyPages(src, src.getPageIndices());
    pages.forEach((pg) => out.addPage(pg));
  }
  return out.save();   // Uint8Array
}

// 한 PDF 의 페이지 수.
export async function pdfPageCount(buffer) {
  const { PDFDocument } = await _loadPdfLib();
  const doc = await PDFDocument.load(buffer, { ignoreEncryption: true });
  return doc.getPageCount();
}

// 한 PDF → 지정 페이지(1-base 인덱스 배열)만 추출한 새 PDF. 반환 Uint8Array.
export async function extractPages(buffer, pageNumbers) {
  const { PDFDocument } = await _loadPdfLib();
  const src = await PDFDocument.load(buffer, { ignoreEncryption: true });
  const out = await PDFDocument.create();
  const idxs = pageNumbers.map((n) => n - 1).filter((i) => i >= 0 && i < src.getPageCount());
  const pages = await out.copyPages(src, idxs);
  pages.forEach((pg) => out.addPage(pg));
  return out.save();
}

// 한 PDF 의 모든 페이지를 회전(90/180/270°). 반환 Uint8Array.
export async function rotatePdf(buffer, degrees) {
  const { PDFDocument, degrees: deg } = await _loadPdfLib();
  const doc = await PDFDocument.load(buffer, { ignoreEncryption: true });
  const d = ((Number(degrees) || 0) % 360 + 360) % 360;
  doc.getPages().forEach((pg) => {
    const cur = pg.getRotation().angle || 0;
    pg.setRotation(deg((cur + d) % 360));
  });
  return doc.save();
}

// "1-3,5,8-10" 같은 범위 문자열 → 1-base 페이지 번호 배열(중복 제거·정렬·범위 클램프).
export function parsePageRanges(str, maxPage) {
  const out = new Set();
  for (const tok of String(str || "").split(/[,\s]+/)) {
    if (!tok) continue;
    const m = /^(\d+)(?:-(\d+))?$/.exec(tok.trim());
    if (!m) continue;
    let a = parseInt(m[1], 10), b = m[2] ? parseInt(m[2], 10) : a;
    if (a > b) [a, b] = [b, a];
    for (let i = a; i <= b; i++) if (i >= 1 && i <= maxPage) out.add(i);
  }
  return [...out].sort((x, y) => x - y);
}

// ── PDF 압축 (래스터화) ──────────────────────────────────────────
//   pdf.js 로 각 페이지를 캔버스에 렌더 → 낮은 화질 JPEG 재인코딩 → pdf-lib 로 PDF 재조립.
//   🔴 글자가 _그림_ 이 됨(선택/검색 불가). 스캔본·사진 많은 PDF(=실제로 큰 것)에 효과적.
//   text 위주 PDF 는 효과 적거나 오히려 커질 수 있음 → 호출부가 before/after 비교해 안내.
let _pj = null;
function _loadPdfJs() {
  if (typeof window !== "undefined" && window.pdfjsLib) return Promise.resolve(window.pdfjsLib);
  if (_pj) return _pj;
  _pj = new Promise((resolve, reject) => {
    const s = document.createElement("script");
    s.src = new URL("../pdfjs/pdf.min.js", import.meta.url).href;
    s.onload = () => {
      try {
        window.pdfjsLib.GlobalWorkerOptions.workerSrc =
          new URL("../pdfjs/pdf.worker.min.js", import.meta.url).href;
      } catch (_) {}
      resolve(window.pdfjsLib);
    };
    s.onerror = () => reject(new Error("pdf.js load failed"));
    document.head.appendChild(s);
  });
  return _pj;
}

// 화질 프리셋: scale=렌더 배율(=DPI/72), quality=JPEG 품질.
export const COMPRESS_PRESETS = {
  low:  { scale: 1.0, quality: 0.5,  label: "작게" },
  mid:  { scale: 1.5, quality: 0.62, label: "중간" },
  high: { scale: 2.0, quality: 0.8,  label: "선명" },
};

export async function compressPdf(buffer, { scale = 1.5, quality = 0.62, onProgress } = {}) {
  const pdfjsLib = await _loadPdfJs();
  const { PDFDocument } = await _loadPdfLib();
  const task = pdfjsLib.getDocument({ data: new Uint8Array(buffer.slice(0)) });
  const pdf = await task.promise;
  const out = await PDFDocument.create();
  const n = pdf.numPages;
  for (let i = 1; i <= n; i++) {
    const page = await pdf.getPage(i);
    const base = page.getViewport({ scale: 1 });        // 원본 물리 크기(pt) 보존
    const vp = page.getViewport({ scale });             // 렌더 해상도
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.floor(vp.width));
    canvas.height = Math.max(1, Math.floor(vp.height));
    const ctx = canvas.getContext("2d");
    ctx.fillStyle = "#fff"; ctx.fillRect(0, 0, canvas.width, canvas.height);  // JPEG=불투명
    await page.render({ canvasContext: ctx, viewport: vp }).promise;
    const blob = await new Promise((r) => canvas.toBlob(r, "image/jpeg", quality));
    const bytes = new Uint8Array(await blob.arrayBuffer());
    const jpg = await out.embedJpg(bytes);
    const pg = out.addPage([base.width, base.height]);
    pg.drawImage(jpg, { x: 0, y: 0, width: base.width, height: base.height });
    canvas.width = canvas.height = 0;                   // 비트맵 즉시 해제(메모리 누적 방지)
    if (onProgress) onProgress(i, n);
  }
  try { await pdf.cleanup(); } catch (_) {}
  return out.save();
}

// ── PDF → JPG (페이지마다 JPEG 1장) ──────────────────────────────
//   🆕 2026-06-22 네이버 'PDFJPG변환' PC 22,400/월 — 전면 기능. pdf.js 로 각 페이지를 캔버스에 렌더
//   → JPEG blob. 반환 [{page, blob, w, h}]. scale=화질 배율(2=선명·인쇄급), quality=JPEG 품질.
export async function pdfToJpegs(buffer, { scale = 2.0, quality = 0.92, onProgress } = {}) {
  const pdfjsLib = await _loadPdfJs();
  const task = pdfjsLib.getDocument({ data: new Uint8Array(buffer.slice(0)) });
  const pdf = await task.promise;
  const n = pdf.numPages;
  const out = [];
  try {
    for (let i = 1; i <= n; i++) {
      const page = await pdf.getPage(i);
      const vp = page.getViewport({ scale });
      const canvas = document.createElement("canvas");
      canvas.width = Math.max(1, Math.floor(vp.width));
      canvas.height = Math.max(1, Math.floor(vp.height));
      const ctx = canvas.getContext("2d");
      ctx.fillStyle = "#fff"; ctx.fillRect(0, 0, canvas.width, canvas.height);  // JPEG=불투명 흰 배경
      await page.render({ canvasContext: ctx, viewport: vp }).promise;
      const blob = await new Promise((r) => canvas.toBlob(r, "image/jpeg", quality));
      if (blob) out.push({ page: i, blob, w: canvas.width, h: canvas.height });
      canvas.width = canvas.height = 0;                   // 비트맵 즉시 해제(메모리 누적 방지)
      if (onProgress) onProgress(i, n);
    }
  } finally {
    try { await pdf.cleanup(); } catch (_) {}
  }
  return out;
}

// ── 이미지(JPG/PNG) → PDF (이미지마다 1페이지) ──────────────────
//   🆕 2026-06-22 네이버 'JPGPDF변환' 22,500/월. images = [{bytes:Uint8Array, type:'jpg'|'png'}].
//   pdf-lib embedJpg/embedPng — 이미지 원본 그대로 임베드(재인코딩 0). 페이지=이미지 픽셀 크기.
export async function imagesToPdf(images, { onProgress } = {}) {
  const { PDFDocument } = await _loadPdfLib();
  const doc = await PDFDocument.create();
  let n = 0;
  for (let i = 0; i < images.length; i++) {
    const { bytes, type } = images[i];
    let img = null;
    try { img = (type === "png") ? await doc.embedPng(bytes) : await doc.embedJpg(bytes); }
    catch (_) {   // 타입 오판 시 반대로 1회 재시도
      try { img = (type === "png") ? await doc.embedJpg(bytes) : await doc.embedPng(bytes); }
      catch (_) { img = null; }
    }
    if (!img) continue;   // 임베드 불가 이미지는 건너뜀
    const page = doc.addPage([img.width, img.height]);
    page.drawImage(img, { x: 0, y: 0, width: img.width, height: img.height });
    n++;
    if (onProgress) onProgress(n, images.length);
  }
  if (!n) throw new Error("no embeddable images");
  return doc.save();
}

// ── SVG 페이지 → PDF (HWP/HWPX → PDF 변환) ───────────────────────
//   rhwp 가 페이지별로 렌더한 <svg> 요소들을 흰 배경 캔버스에 래스터(시스템 폰트 사용)→
//   JPEG → pdf-lib 페이지로 조립. 🔴 글자가 _그림_ 이 됨(선택/검색 X)이지만, 한글 미설치 PC 에서도
//   동일하게 보이는 PDF 확보(읽기·공유용). scale=화질 배율(2=선명), quality=JPEG 품질.
export async function svgElementsToPdf(svgEls, { scale = 2, quality = 0.92, onProgress } = {}) {
  const { PDFDocument } = await _loadPdfLib();
  const out = await PDFDocument.create();
  const n = svgEls.length;
  for (let i = 0; i < n; i++) {
    const el = svgEls[i];
    // 크기 결정 — width/height 속성 → viewBox → 렌더 rect 순.
    let w = parseFloat(el.getAttribute("width")) || 0;
    let h = parseFloat(el.getAttribute("height")) || 0;
    if (!w || !h) {
      const vb = (el.getAttribute("viewBox") || "").split(/[\s,]+/).map(Number);
      if (vb.length === 4) { w = w || vb[2]; h = h || vb[3]; }
    }
    if (!w || !h) { const r = el.getBoundingClientRect(); w = w || r.width; h = h || r.height; }
    w = Math.max(1, Math.round(w)); h = Math.max(1, Math.round(h));
    // 직렬화 + 명시 크기/xmlns 주입(<img> 래스터 안정).
    const clone = el.cloneNode(true);
    clone.setAttribute("xmlns", "http://www.w3.org/2000/svg");
    clone.setAttribute("width", String(w));
    clone.setAttribute("height", String(h));
    const svgStr = new XMLSerializer().serializeToString(clone);
    const jpg = await _rasterizeSvg(svgStr, w, h, scale, quality);
    const img = await out.embedJpg(jpg);
    const pg = out.addPage([w, h]);
    pg.drawImage(img, { x: 0, y: 0, width: w, height: h });
    if (onProgress) onProgress(i + 1, n);
  }
  return out.save();
}

async function _rasterizeSvg(svgStr, w, h, scale, quality) {
  const blob = new Blob([svgStr], { type: "image/svg+xml;charset=utf-8" });
  const url = URL.createObjectURL(blob);
  try {
    const img = await new Promise((res, rej) => {
      const im = new Image();
      im.onload = () => res(im);
      im.onerror = () => rej(new Error("svg raster 실패"));
      im.src = url;
    });
    const canvas = document.createElement("canvas");
    canvas.width = Math.max(1, Math.round(w * scale));
    canvas.height = Math.max(1, Math.round(h * scale));
    const ctx = canvas.getContext("2d");
    ctx.fillStyle = "#fff"; ctx.fillRect(0, 0, canvas.width, canvas.height);  // JPEG=불투명 흰 배경
    ctx.drawImage(img, 0, 0, canvas.width, canvas.height);
    const jblob = await new Promise((r) => canvas.toBlob(r, "image/jpeg", quality));
    const bytes = new Uint8Array(await jblob.arrayBuffer());
    canvas.width = canvas.height = 0;   // 비트맵 즉시 해제
    return bytes;
  } finally { URL.revokeObjectURL(url); }
}
