// 📄 docx 인앱 미리보기 래퍼 — mammoth.js(UMD, MIT)로 docx → 시맨틱 HTML 변환.
//   rhwp 패턴과 동일하게 _lazy_ 로드(이 파일을 열 때만 ~640KB 스크립트 주입) → 시작 비용 0.
//   뷰어 전용(편집 X). 사용자 _자기 문서_ 라 XSS 위험 낮지만 출력은 mammoth 가 생성한 제한된 HTML.
let _p = null;
function _loadMammoth() {
  if (typeof window !== "undefined" && window.mammoth) return Promise.resolve(window.mammoth);
  if (_p) return _p;
  _p = new Promise((resolve, reject) => {
    const s = document.createElement("script");
    s.src = new URL("./mammoth.browser.min.js", import.meta.url).href;
    s.onload = () => resolve(window.mammoth);
    s.onerror = () => reject(new Error("mammoth load failed"));
    document.head.appendChild(s);
  });
  return _p;
}

// arrayBuffer → host 안에 HTML 렌더. 표/목록/제목 등 보존.
export async function renderDocx(arrayBuffer, host) {
  const mammoth = await _loadMammoth();
  const result = await mammoth.convertToHtml({ arrayBuffer });
  const page = document.createElement("div");
  page.className = "docx-page";
  page.innerHTML = result.value || "<p>(빈 문서)</p>";
  host.innerHTML = "";
  host.appendChild(page);
}
