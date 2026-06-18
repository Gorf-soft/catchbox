// 📊 xlsx/xls 인앱 미리보기 래퍼 — SheetJS(xlsx.full.min.js, Apache-2.0)로 워크북 → HTML 표.
//   rhwp/mammoth 와 동일하게 _lazy_ 로드(~880KB, 열 때만) → 시작 비용 0. 뷰어 전용(편집 X).
//   여러 시트는 상단 탭으로 전환. .xls(구형 바이너리)도 SheetJS 가 읽음.
let _p = null;
function _loadXLSX() {
  if (typeof window !== "undefined" && window.XLSX) return Promise.resolve(window.XLSX);
  if (_p) return _p;
  _p = new Promise((resolve, reject) => {
    const s = document.createElement("script");
    s.src = new URL("./xlsx.full.min.js", import.meta.url).href;
    s.onload = () => resolve(window.XLSX);
    s.onerror = () => reject(new Error("xlsx load failed"));
    document.head.appendChild(s);
  });
  return _p;
}

export async function renderXlsx(arrayBuffer, host) {
  const XLSX = await _loadXLSX();
  const wb = XLSX.read(new Uint8Array(arrayBuffer), { type: "array" });
  host.innerHTML = "";
  const names = wb.SheetNames || [];
  if (!names.length) { host.innerHTML = '<div class="dl-pv-msg">(빈 통합문서)</div>'; return; }

  const tabs = document.createElement("div"); tabs.className = "xl-tabs";
  const body = document.createElement("div"); body.className = "xl-body";
  names.forEach((name, i) => {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "xl-tab" + (i === 0 ? " active" : "");
    btn.textContent = name;
    const sheet = document.createElement("div");
    sheet.className = "xl-sheet";
    sheet.hidden = (i !== 0);
    // sheet_to_html = 셀 병합·서식 일부 보존한 <table>.
    sheet.innerHTML = XLSX.utils.sheet_to_html(wb.Sheets[name], { editable: false, header: "" });
    btn.addEventListener("click", () => {
      tabs.querySelectorAll(".xl-tab").forEach(b => b.classList.remove("active"));
      body.querySelectorAll(".xl-sheet").forEach(s => { s.hidden = true; });
      btn.classList.add("active");
      sheet.hidden = false;
    });
    tabs.appendChild(btn);
    body.appendChild(sheet);
  });
  // 시트 1개뿐이면 탭 숨김(군더더기 제거).
  if (names.length > 1) host.appendChild(tabs);
  host.appendChild(body);
}
