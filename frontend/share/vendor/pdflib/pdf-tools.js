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
