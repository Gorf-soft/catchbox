// 🎨 코드/텍스트 구문 강조 래퍼 — highlight.js(11.9, BSD-3) + 줄번호 플러그인.
//   rhwp/mammoth/SheetJS 와 동일하게 _lazy_ 로드(~125KB, 코드 파일 열 때만) → 시작 비용 0.
//   EditPlus/VSCode 식 색상 + 줄번호. 뷰어 전용. (.md/.html/.js/.py/.json/.css/.yaml 등)
let _p = null;
function _loadHljs() {
  if (typeof window !== "undefined" && window.hljs && window.hljs.lineNumbersBlock) {
    return Promise.resolve(window.hljs);
  }
  if (_p) return _p;
  _p = new Promise((resolve, reject) => {
    // 다크 테마 CSS 1회 주입 (github-dark — 허브 다크 배경과 어울림).
    if (!document.getElementById("hljs-theme-css")) {
      const link = document.createElement("link");
      link.id = "hljs-theme-css";
      link.rel = "stylesheet";
      link.href = new URL("./github-dark.min.css", import.meta.url).href;
      document.head.appendChild(link);
    }
    const s = document.createElement("script");
    s.src = new URL("./highlight.min.js", import.meta.url).href;
    s.onload = () => {
      // 줄번호 플러그인은 hljs 코어에 의존 → 코어 로드 _후_ 주입.
      const s2 = document.createElement("script");
      s2.src = new URL("./highlightjs-line-numbers.min.js", import.meta.url).href;
      s2.onload = () => resolve(window.hljs);
      s2.onerror = () => resolve(window.hljs);   // 줄번호 실패해도 색상 강조는 됨
      document.head.appendChild(s2);
    };
    s.onerror = () => reject(new Error("highlight.js load failed"));
    document.head.appendChild(s);
  });
  return _p;
}

// 확장자 → hljs 언어 힌트 (auto-detect 보조 — 짧은 파일 오판 방지).
const _EXT_LANG = {
  js: "javascript", mjs: "javascript", cjs: "javascript", jsx: "javascript",
  ts: "typescript", tsx: "typescript", py: "python", rb: "ruby", go: "go",
  rs: "rust", java: "java", kt: "kotlin", c: "c", h: "c", cpp: "cpp", cc: "cpp",
  cs: "csharp", php: "php", swift: "swift", sh: "bash", bash: "bash", zsh: "bash",
  ps1: "powershell", bat: "dos", html: "xml", htm: "xml", xml: "xml", vue: "xml",
  css: "css", scss: "scss", less: "less", json: "json", yml: "yaml", yaml: "yaml",
  toml: "ini", ini: "ini", conf: "ini", md: "markdown", markdown: "markdown",
  sql: "sql", lua: "lua", r: "r", pl: "perl",
};

// text → host 에 색상강조 + 줄번호로 렌더. ext 로 언어 힌트, 없으면 hljs auto-detect.
export async function renderCode(text, ext, host) {
  const hljs = await _loadHljs();
  try { hljs.configure({ ignoreUnescapedHTML: true }); } catch (_) {}
  host.innerHTML = "";
  const pre = document.createElement("pre");
  pre.className = "dl-code";
  const code = document.createElement("code");
  const lang = _EXT_LANG[(ext || "").toLowerCase()];
  if (lang && hljs.getLanguage && hljs.getLanguage(lang)) code.className = "language-" + lang;
  code.textContent = text;          // textContent = XSS 안전(파싱 X)
  pre.appendChild(code);
  host.appendChild(pre);
  try { hljs.highlightElement(code); } catch (_) {}
  try { if (hljs.lineNumbersBlock) hljs.lineNumbersBlock(code, { singleLine: true }); } catch (_) {}

  // 🔵 2026-06-19 읽기 위치용 _깜빡이는 커서_ — contenteditable 로 네이티브 캐럿을 띄우되,
  //   beforeinput/paste/drop + 편집 키를 막아 _편집은 불가, 클릭·방향키 이동만_ (읽기 전용).
  try {
    pre.setAttribute("contenteditable", "true");
    pre.setAttribute("spellcheck", "false");
    pre.addEventListener("beforeinput", (e) => e.preventDefault());
    pre.addEventListener("paste", (e) => e.preventDefault());
    pre.addEventListener("drop", (e) => e.preventDefault());
    pre.addEventListener("keydown", (e) => {
      const nav = ["ArrowUp", "ArrowDown", "ArrowLeft", "ArrowRight",
                   "Home", "End", "PageUp", "PageDown", "Escape", "Tab"];
      // Ctrl/Cmd 조합(복사·전체선택)·이동키만 허용, 나머지(타이핑·Enter·Backspace)는 차단.
      if (!(e.ctrlKey || e.metaKey || nav.includes(e.key))) e.preventDefault();
    });
    pre.focus({ preventScroll: true });   // 열자마자 커서 보이게(맨 앞)
  } catch (_) {}
}
