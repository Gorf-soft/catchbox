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
