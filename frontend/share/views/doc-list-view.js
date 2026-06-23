/**
 * views/doc-list-view.js — 📄 문서 / 🎵 음악 리스트 뷰 (클라우드 표준). 2026-06-02.
 *
 * 사진/영상은 격자(grid-view), 문서/음악은 _리스트_ (파일명 읽어야 하니까).
 *   행: [☆ 즐겨찾기] [타입 배지] [파일명] [수정날짜] [크기] [⋯]
 *   행 클릭: 문서 = 윈도우 기본앱(out-link, os.startfile) / 음악 = _인라인 스트리밍 재생_
 *            (무거운 미디어앱·광고 대신 잠깐 미리듣기). 게스트는 다운로드/스트림.
 *   ⋯ : 다운로드 · 원본 위치 열기.  확장자 칩(문서 전용)으로 필터.
 *
 * 🔴 단일 컴포넌트 — hub(로컬)·게스트 공유가 같이 씀(데이터 출처만 다름, 따로 안 만듦).
 * 무채색 규칙: 컬러 이모지 대신 텍스트 배지(PDF/HWP/XLS/♪).
 */

import { apiClient } from "../core/api-client.js";
import { getLocalFilter } from "../core/local-adapter.js";
import { shareCart } from "../core/share-cart.js";

// 전달(공유박스 담기) 아이콘 — 격자와 동일 (의미: 이 파일을 전달).
// 🔴 2026-06-18 (사용자): 문서엔 즐겨찾기 X. 우측 '담기' 아이콘 = 실제로는 _선택상자_ → 모양도 선택상자로.
//   미선택=빈 사각, 선택=accent 채운 사각+흰 체크. (FWD/CHECK 이름 유지 = 사용처 3곳 자동 반영)
const FWD_SVG = '<svg viewBox="0 0 24 24" width="17" height="17" fill="none" stroke="currentColor" stroke-width="2"><rect x="4" y="4" width="16" height="16" rx="3.5"/></svg>';
const CHECK_SVG = '<svg viewBox="0 0 24 24" width="17" height="17"><rect x="4" y="4" width="16" height="16" rx="3.5" fill="currentColor"/><path d="M8.4 12.3l2.4 2.4 4.8-5.1" fill="none" stroke="#fff" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"/></svg>';

// 담기 변경 시 리스트의 전달 버튼 동기화 (비우기/만들기 후)
shareCart.subscribe(() => {
  document.querySelectorAll(".dl-row .dl-cart").forEach(btn => {
    const id = btn.closest(".dl-row") && btn.closest(".dl-row").dataset.id;
    const inn = !!(id && shareCart.has(id));
    btn.classList.toggle("in", inn);
    btn.innerHTML = inn ? CHECK_SVG : FWD_SVG;
    // 🔵 2026-06-23 선택된 행은 액션 래퍼 계속 펼침(hover 아니어도 체크 보이게)
    const act = btn.closest(".dl-actions");
    if (act) act.classList.toggle("has-sel", inn);
  });
});

let _container = null;
let _state = null;
let _items = [];
let _page = 1, _hasMore = true, _loading = false;
// 🔴 2026-06-18 마운트 세대 — 재로드/선택/뒤로가기로 재마운트 시 _이전 mount 의 await(_loadMore) 가
//   늦게 끝나 빈 _items 로 _render → 빈화면 뜨던 버그. 세대 비교로 stale 폐기.
let _gen = 0;
let _chip = "all";
let _q = "";              // 🆕 2026-06-18 검색어 (음악처럼 클라이언트 필터 — 파일명/폴더 매칭)
let _sortKey = "date";   // date | name | size | type (MYBOX 식 정렬)
let _newDocSeq = 1;      // HWP 새 문서 탭 고유 id 카운터

// 🎨 2026-06-22 CatchBox 스타일 라인 아이콘(24x24·stroke=currentColor) — 뷰어 헤더 버튼용(이모지 대체).
const _ICONS = {
  open:   '<path d="M4 20h16a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.7-.9l-.8-1.2A2 2 0 0 0 7.9 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z"/>',
  newdoc: '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8Z"/><path d="M14 2v6h6"/><path d="M12 11v6"/><path d="M9 14h6"/>',
  print:  '<path d="M6 9V3h12v6"/><path d="M6 18H4a2 2 0 0 1-2-2v-4a2 2 0 0 1 2-2h16a2 2 0 0 1 2 2v4a2 2 0 0 1-2 2h-2"/><rect x="6" y="14" width="12" height="8" rx="1"/>',
  save:   '<path d="M19 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h11l5 5v11a2 2 0 0 1-2 2Z"/><path d="M17 21v-8H7v8"/><path d="M7 3v5h8"/>',
  merge:  '<rect x="3" y="3" width="12" height="12" rx="2"/><rect x="9" y="9" width="12" height="12" rx="2"/>',
  zip:    '<rect x="2" y="4" width="20" height="5" rx="1"/><path d="M4 9v9a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9"/><path d="M10 13h4"/>',
  split:  '<circle cx="6" cy="6" r="3"/><circle cx="6" cy="18" r="3"/><path d="M20 4 8.1 15.9"/><path d="M14.5 14.5 20 20"/><path d="M8.1 8.1 12 12"/>',
  rotate: '<path d="M21 12a9 9 0 1 1-3-6.7L21 8"/><path d="M21 3v5h-5"/>',
  download: '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><path d="M7 10l5 5 5-5"/><path d="M12 15V3"/>',
  keep:   '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><path d="M12 3v12"/><path d="M8 11l4 4 4-4"/>',
  image:  '<rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="9" cy="9" r="2"/><path d="m21 15-3.1-3.1a2 2 0 0 0-2.8 0L6 21"/>',
};
function _ic(name) {
  return `<svg class="dl-ic" viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${_ICONS[name] || ""}</svg>`;
}
let _sortDir = "desc";   // desc(최신/큰/역순) | asc
let _scrollHandler = null;
let _audio = null;       // 공유 <audio> (음악 미리듣기)
let _playingId = null;
let _onPvKey = null;     // 미리보기 Esc 핸들러

// 브라우저(Chromium)가 직접 열 수 있는 텍스트류 → 인앱 미리보기 (PDF 는 별도 처리)
// 🎨 2026-06-19 색상강조(highlight.js) 텍스트/코드 뷰어로 여는 확장자 (EditPlus 식).
//   (csv/tsv 는 위에서 격자로 먼저 분기 → 여기 와도 무해.)
const TEXT_EXTS = new Set([
  "txt", "md", "markdown", "log", "ini", "conf", "env", "srt", "vtt", "ass", "csv",
  "json", "xml", "yml", "yaml", "toml",
  "html", "htm", "css", "scss", "less", "vue",
  "js", "mjs", "cjs", "jsx", "ts", "tsx",
  "py", "rb", "go", "rs", "java", "kt", "c", "h", "cpp", "cc", "cs",
  "php", "swift", "sh", "bash", "ps1", "bat", "sql", "lua", "r", "pl",
]);

const PAGE = 200;        // 문서는 보통 적음 → 큰 페이지로 칩 필터 누락 최소화

// 확장자 → 문서 칩 그룹
const DOC_CHIPS = [
  { id: "all",   label: "전체",   exts: null },
  { id: "pdf",   label: "PDF",    exts: ["pdf"] },
  { id: "hwp",   label: "한글",   exts: ["hwp", "hwpx"] },
  { id: "word",  label: "워드",   exts: ["doc", "docx", "rtf", "odt"] },
  { id: "excel", label: "엑셀",   exts: ["xls", "xlsx", "csv", "ods"] },
  { id: "ppt",   label: "PPT",    exts: ["ppt", "pptx", "odp"] },
  { id: "zip",   label: "압축",   exts: ["zip", "rar", "7z", "tar", "gz", "alz"] },
  { id: "txt",   label: "텍스트", exts: ["txt", "md", "srt", "vtt"] },
  { id: "etc",   label: "기타",   exts: null },   // 🆕 인식된 문서가 아닌 나머지(other) — .exe/.html/.dat 등
];

// 🆕 "인식된 문서" 확장자 집합 = 위 칩들의 합집합. 전체(all)는 이것만, 기타(etc)는 이 밖의 것.
//   (백엔드는 여전히 doc+other 다 내려줌 — 칩이 재분류. 시스템 정크는 스캔에서 이미 빠짐.)
const RECOGNIZED_DOC_EXTS = new Set(
  DOC_CHIPS.flatMap(c => c.exts || []));

function _esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}
function _ext(name) { const m = /\.([^.]+)$/.exec(name || ""); return m ? m[1].toLowerCase() : ""; }
function _fmtBytes(n) {
  if (!n && n !== 0) return "—";
  if (n < 1024) return n + " B";
  if (n < 1048576) return (n / 1024).toFixed(0) + " KB";
  if (n < 1073741824) return (n / 1048576).toFixed(1) + " MB";
  return (n / 1073741824).toFixed(2) + " GB";
}
function _fmtDate(epoch) {
  if (!epoch) return "";
  try {
    const d = new Date(epoch * 1000);
    const p = (x) => String(x).padStart(2, "0");
    return `${d.getFullYear()}.${p(d.getMonth() + 1)}.${p(d.getDate())}`;
  } catch (_) { return ""; }
}
// 🆕 2026-06-18 수정날짜가 _오늘_ 이면 NEW 배지(문서 전체 적용 — 캡쳐·합치기·압축 등 갓 생긴 파일).
function _isToday(epoch) {
  if (!epoch) return false;
  try {
    const d = new Date(epoch * 1000), now = new Date();
    return d.getFullYear() === now.getFullYear() && d.getMonth() === now.getMonth() && d.getDate() === now.getDate();
  } catch (_) { return false; }
}
function _badge(name, type) {
  if (type === "audio") return "♪";
  const e = _ext(name);
  if (e === "hwp" || e === "hwpx") return "HWP";
  if (e === "docx" || e === "doc") return "DOC";
  if (e === "xlsx" || e === "xls" || e === "csv") return "XLS";
  if (e === "pptx" || e === "ppt") return "PPT";
  if (["zip", "rar", "7z", "tar", "gz", "alz"].includes(e)) return "ZIP";
  return (e || "FILE").slice(0, 4).toUpperCase();
}

// 🎨 2026-06-19 배지 색상 종류(절제된 틴트) — 강하게 인식되는 타입만 색, 텍스트/코드/기타는 무채색.
function _badgeKind(name, type) {
  if (type === "audio") return "audio";
  const e = _ext(name);
  if (e === "pdf") return "pdf";
  if (e === "hwp" || e === "hwpx") return "hwp";
  if (e === "docx" || e === "doc") return "doc";
  if (e === "xlsx" || e === "xls" || e === "csv" || e === "tsv") return "xls";
  if (e === "pptx" || e === "ppt") return "ppt";
  if (["zip", "rar", "7z", "tar", "gz", "alz"].includes(e)) return "zip";
  return "etc";   // 텍스트·md·코드·기타 = 슬레이트 솔리드(B = 모든 배지 컬러)
}

// #cbx-toast 재사용
function _toast(msg) {
  let t = document.getElementById("cbx-toast");
  if (!t) { t = document.createElement("div"); t.id = "cbx-toast"; document.body.appendChild(t); }
  t.textContent = msg;
  t.classList.add("show");
  clearTimeout(t._timer);
  t._timer = setTimeout(() => t.classList.remove("show"), 1600);
}

function _isAudioMode() { return (getLocalFilter() || {}).type === "audio"; }

function _filtered() {
  let arr;
  // 전체 = 인식된 문서 확장자만 (정체불명 other 는 기타 칩으로).
  if (_chip === "all") arr = _items.filter(it => RECOGNIZED_DOC_EXTS.has(_ext(it.filename)));
  // 기타 = 어떤 문서 그룹에도 안 드는 나머지 (.exe/.html/.dat 등 — 스캔서 정크는 이미 빠짐).
  else if (_chip === "etc") arr = _items.filter(it => !RECOGNIZED_DOC_EXTS.has(_ext(it.filename)));
  else {
    const grp = DOC_CHIPS.find(c => c.id === _chip);
    if (!grp || !grp.exts) arr = _items;
    else { const set = new Set(grp.exts); arr = _items.filter(it => set.has(_ext(it.filename))); }
  }
  // 🆕 검색 — 파일명·상위폴더 매칭 (대소문자 무시). 음악 메뉴와 동일한 즉석 클라이언트 필터.
  const q = _q.trim().toLowerCase();
  if (q) arr = arr.filter(it => (it.filename || "").toLowerCase().includes(q) || (it.folder || "").toLowerCase().includes(q));
  return arr;
}

// MYBOX 식 정렬 (대한민국 표준)
function _sorted(list) {
  const dir = _sortDir === "asc" ? 1 : -1;
  const arr = list.slice();
  arr.sort((a, b) => {
    let r;
    if (_sortKey === "name") r = (a.filename || "").localeCompare(b.filename || "", "ko");
    else if (_sortKey === "size") r = (a.size || 0) - (b.size || 0);
    else if (_sortKey === "type") r = _ext(a.filename).localeCompare(_ext(b.filename));
    else r = (a.takenAt || a.addedAt || 0) - (b.takenAt || b.addedAt || 0);  // date
    if (r === 0) r = (a.filename || "").localeCompare(b.filename || "", "ko");
    return r * dir;
  });
  return arr;
}

async function _loadMore() {
  if (_loading || !_hasMore || !_state) return;
  _loading = true;
  try {
    const { photos, hasMore } = await apiClient.getPhotos(
      _state.get("token"), _state.get("key"), { page: _page, limit: PAGE });
    const seen = new Set(_items.map(i => i.id));
    _items = _items.concat((photos || []).filter(p => !seen.has(p.id)));
    _hasMore = !!hasMore;
    _page += 1;
  } catch (e) {
    console.warn("[doclist] load failed", e);
    _hasMore = false;
  } finally {
    _loading = false;
  }
}

function _rowHtml(it) {
  const playing = (String(it.id) === String(_playingId));
  const badge = (it.type === "audio" && playing) ? "⏸" : _badge(it.filename, it.type);
  const bkind = _badgeKind(it.filename, it.type);
  return `
    <div class="dl-row${playing ? " is-playing" : ""}" data-id="${it.id}" data-type="${_esc(it.type)}">
      <span class="dl-badge${bkind ? " dl-bk-" + bkind : ""}">${_esc(badge)}</span>
      <span class="dl-name" title="${_esc(it.filename)}">
        <span class="dl-fline">
          <span class="dl-fname">${_esc(it.filename)}</span>
          ${_isToday(it.takenAt || it.addedAt) ? `<span class="dl-new">NEW</span>` : ""}
        </span>
        ${it.folder ? `<span class="dl-folder">📂 ${_esc(it.folder)}</span>` : ""}
      </span>
      <span class="dl-date">${_fmtDate(it.takenAt || it.addedAt)}</span>
      <span class="dl-size">${_fmtBytes(it.size)}</span>
      <span class="dl-actions${shareCart.has(it.id) ? " has-sel" : ""}">
        <button class="dl-cart${shareCart.has(it.id) ? " in" : ""}" data-act="cart" aria-label="담기" title="공유박스에 담기 (전달)">${shareCart.has(it.id) ? CHECK_SVG : FWD_SVG}</button>
        <button class="dl-more" data-act="more" aria-label="더보기">⋯</button>
      </span>
    </div>`;
}

// 🔴 2026-06-18: shell(툴바·검색창) _1회_ 빌드 + 리스트는 _renderList 로 따로 갱신.
//   음악 메뉴 패턴 — 검색 입력 중 헤더를 안 다시 그려 _포커스 유지_.
function _render() {
  if (!_container) return;
  const audioMode = _isAudioMode();
  const chips = audioMode ? "" : `
    <div class="dl-chips">
      ${DOC_CHIPS.map(c => `<button class="dl-chip${c.id === _chip ? " on" : ""}" data-chip="${c.id}" type="button">${c.label}</button>`).join("")}
    </div>`;
  // 🆕 검색창 — 음악처럼 즉석 클라이언트 필터(파일명·폴더). 음악탭(audioMode)엔 미표시.
  const search = audioMode ? "" : `<input class="dl-search" type="search" placeholder="문서 이름 검색" value="${_esc(_q)}" aria-label="문서 검색">`;
  // 🔵 2026-06-19 정렬 기준+방향을 _한 드롭다운_ 으로 통합(헤더 폭 절약 → 기본 사이즈 1줄).
  const _sv = `${_sortKey}:${_sortDir}`;
  const _so = (k, label) =>
    `<option value="${k}:desc"${_sv === k + ":desc" ? " selected" : ""}>${label} ↓</option>` +
    `<option value="${k}:asc"${_sv === k + ":asc" ? " selected" : ""}>${label} ↑</option>`;
  // 접힌 상태 표시는 항상 "정렬" — select 텍스트는 투명, 라벨을 덮어씌움(목록·기능은 그대로).
  const sortCtl = `
    <span class="dl-sort-wrap">
      <select class="dl-sort-key" aria-label="정렬">
        ${_so("date", "수정 날짜")}${_so("name", "이름")}${_so("size", "크기")}${_so("type", "종류")}
      </select>
      <span class="dl-sort-face">정렬 ▾</span>
    </span>`;
  // 🆕 2026-06-18 PDF 도구 = _드롭다운 1버튼_(헤더에 버튼 무한정 못 넣음 — 사용자 결정).
  //   합치기/압축/나누기/회전을 메뉴에 모음. 검색량 최대 클러스터(합치기 76k·편집 24k·변환 15k·분할 5k).
  const pdfCount = audioMode ? 0 : _items.filter(it => _ext(it.filename) === "pdf").length;
  const pdfTool = pdfCount >= 1 ? `<button class="dl-pdftool" data-pdf-menu type="button" title="PDF 합치기·압축·나누기·회전">📄 PDF 도구 ▾</button>` : "";
  // 🔵 2026-06-19 ＋열기 = 네이티브 파일선택 → 뷰어로 열기(음악 ＋앨범추가처럼 우측 끝 주버튼). 음악탭엔 미표시.
  const openBtn = audioMode ? "" : `<button class="dl-open" data-open-file type="button">＋ 열기</button>`;
  // 🆕 2026-06-22 HWP 새 문서 = 문서 안 열어도 빈 한글문서 바로 생성(편집기 새 탭). 음악탭엔 미표시.
  const newHwpBtn = audioMode ? "" : `<button class="dl-newhwp" data-new-hwp type="button" title="새 한글(HWP) 문서 만들기">${_ic("newdoc")} 새 문서</button>`;
  // 우측 그룹 순서: 검색 · 정렬 · PDF도구 · 새문서 · ＋열기 (＋열기 최우측)
  _container.innerHTML = `
    <div class="dl-view">
      <div class="dl-toolbar">
        ${chips || "<span></span>"}
        <div class="dl-tools">
          ${search}
          ${sortCtl}
          ${pdfTool}
          ${newHwpBtn}
          ${openBtn}
        </div>
      </div>
      <div class="dl-list"></div>
    </div>`;
  _bindShell();
  _renderList();
}

// 🔗 2026-06-19 ＋열기 — 네이티브 파일선택 → /main/open-file(C안) → 목록 갱신 + 첫 파일 뷰어로.
async function _pickAndOpen() {
  let paths = [];
  try {
    if (window.pywebview && window.pywebview.api && window.pywebview.api.pick_file) {
      const r = await window.pywebview.api.pick_file("파일 열기");
      if (r) paths = Array.isArray(r) ? r : [r];
    }
  } catch (e) { console.warn("[doclist] pick_file", e); }
  if (!paths.length) return;
  let first = null;
  for (const p of paths) {
    try {
      const resp = await fetch("/api/main/open-file", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path: p }),
      });
      const j = await resp.json();
      if (j && j.ok && j.item && !first) first = j.item;
    } catch (e) { console.warn("[doclist] open-file", e); }
  }
  try { window.cbxInvalidateGridCache && window.cbxInvalidateGridCache(); } catch (_) {}
  try { _reloadDocs(); } catch (_) {}
  if (first && window.cbxOpenFile) window.cbxOpenFile(first);
}

// .dl-list 만 갱신 (검색·칩·정렬·스크롤 시) — 검색창 포커스 안 잃음.
function _renderList() {
  const listEl = _container && _container.querySelector(".dl-list");
  if (!listEl) return;
  const audioMode = _isAudioMode();
  const rows = _sorted(_filtered()).map(_rowHtml).join("");
  const empty = `<div class="dl-empty">${_q.trim() ? "검색 결과가 없어요." : (audioMode ? "음악이 없어요." : "문서가 없어요.")}</div>`;
  listEl.innerHTML = rows || empty;
  _bindRows();
}

// 문서 _전체_ 페이지 로드 보장 (칩/검색이 전부 대상). _items 무진전이면 중단(안전).
//   🔴 마운트 중 재마운트되면(_gen 변화) 즉시 중단 — stale 로드 폐기.
async function _ensureAllLoaded() {
  const g = _gen;
  while (_hasMore) {
    const before = _items.length;
    await _loadMore();
    if (g !== _gen) return;
    if (_items.length === before) break;
  }
}

// 툴바(칩·검색·정렬·스크롤) 핸들러 — shell 빌드 시 _1회_.
function _bindShell() {
  _container.querySelectorAll(".dl-chip").forEach(b => b.addEventListener("click", () => {
    _chip = b.dataset.chip;
    _container.querySelectorAll(".dl-chip").forEach(x => x.classList.toggle("on", x.dataset.chip === _chip));
    _renderList();
  }));
  const keySel = _container.querySelector(".dl-sort-key");
  if (keySel) keySel.addEventListener("change", () => {
    const [k, d] = keySel.value.split(":");
    _sortKey = k; _sortDir = (d === "asc" ? "asc" : "desc"); _renderList();
  });
  const pdfBtn = _container.querySelector("[data-pdf-menu]");
  if (pdfBtn) pdfBtn.addEventListener("click", (e) => { e.stopPropagation(); _openPdfMenu(pdfBtn); });
  const openBtn = _container.querySelector("[data-open-file]");
  if (openBtn) openBtn.addEventListener("click", _pickAndOpen);
  const newHwpBtn = _container.querySelector("[data-new-hwp]");
  if (newHwpBtn) newHwpBtn.addEventListener("click", () => {
    // 문서 안 열어도 새 한글문서 생성 — 고유 id 로 매번 새 탭.
    const id = "__newhwp__" + (_newDocSeq++);
    _openDocTab({ id, filename: "새 문서.hwp", _newDoc: true }, "hwp", _buildHwpPane);
  });
  const search = _container.querySelector(".dl-search");
  if (search) search.addEventListener("input", (e) => {
    _q = e.target.value;   // 전체가 이미 로드돼 있으므로 즉석 필터만.
    _renderList();
  });
  // 🔴 2026-06-18 인피니트 스크롤 _제거_ (문서는 마운트 때 전부 로드). 칩/검색 결과가 항상 완전.
  if (_scrollHandler) { window.removeEventListener("scroll", _scrollHandler); _scrollHandler = null; }
}

// 행(.dl-row) 핸들러 — 리스트 갱신마다 재바인딩.
function _bindRows() {
  _container.querySelectorAll(".dl-row").forEach(row => {
    const id = row.dataset.id;
    const type = row.dataset.type;
    const item = _items.find(i => String(i.id) === String(id));
    // 🔴 2026-06-18: 문서엔 즐겨찾기 X → 별 제거. 우측 선택상자(cart)로 선택→공유박스 담기만.
    row.querySelector('[data-act="more"]').addEventListener("click", (e) => {
      e.stopPropagation();
      _openMore(item, e.currentTarget);
    });
    row.querySelector('[data-act="cart"]').addEventListener("click", (e) => {
      e.stopPropagation();
      const btn = e.currentTarget;
      const now = shareCart.toggle(id);
      btn.classList.toggle("in", now);
      btn.innerHTML = now ? CHECK_SVG : FWD_SVG;
    });
    row.addEventListener("click", () => _activate(item, type));
  });
}

// 행 기본 동작: 문서=기본앱 / 음악=인라인 스트림 재생
async function _activate(item, type) {
  if (!item) return;
  // 음악: 로컬 hub 는 🎵 음악 메뉴 → 별도 창(여기 안 옴). 게스트/문서뷰 = HTML5 인라인 미리듣기.
  if (type === "audio") { _toggleAudio(item); return; }
  // PDF·텍스트 = 브라우저가 직접 열 수 있음 → _인앱 미리보기_ (무거운 외부앱 회피, 게스트도 됨).
  const e = _ext(item.filename);
  // 🆕 2026-06-19 CSV/TSV = 메모장식 텍스트 말고 _격자(표)_ 로 — SheetJS 가 CSV 도 파싱(엑셀과 동일 뷰).
  //   (TEXT_EXTS 보다 먼저 분기 — csv 가 텍스트로 빠지지 않게.)
  if (e === "csv" || e === "tsv") { _openOfficePreview(item, "csv"); return; }
  // 🔴 2026-06-18: 텍스트는 iframe(미디어 stream)로 열면 빈 화면(다운로드 디스포지션/한글 인코딩)
  //   → 직접 fetch 해서 <pre> 로 렌더(UTF-8 실패 시 euc-kr 폴백). PDF 만 iframe(크로미움 내장 뷰어).
  if (TEXT_EXTS.has(e)) { _openTextPreview(item); return; }
  if (e === "pdf") { _openPreview(item); return; }
  // 🆕 한글(HWP/HWPX) = rhwp WASM 으로 _인앱 미리보기_ (한글 안 깔려도 봄 — 한국시장 차별화).
  if (e === "hwp" || e === "hwpx") { _openHwpPreview(item); return; }
  // 🆕 2026-06-18 오피스 인앱 미리보기 — 오피스 안 깔린 사람도 봄(lazy-load OSS). docx=mammoth / xls·xlsx=SheetJS.
  //   (.doc 구형 바이너리·pptx 는 lib 미지원/무거움 → 아래 기본앱/다운로드 폴백.)
  if (e === "docx") { _openOfficePreview(item, "docx"); return; }
  if (e === "xlsx" || e === "xls") { _openOfficePreview(item, "xlsx"); return; }
  // 한글/오피스/압축 = 브라우저 못 엶 → 로컬: 기본앱 / 게스트: 다운로드
  if (apiClient.openFile) {
    try {
      const r = await apiClient.openFile(item.id);
      if (!r || !r.ok) _toast("열 수 없어요 (이동/삭제됐을 수 있음)");
    } catch (e) { console.warn("[doclist] open failed", e); }
  } else if (apiClient.getPhotoUrlOriginal) {
    const a = document.createElement("a");
    a.href = apiClient.getPhotoUrlOriginal(_state.get("token"), _state.get("key"), item.path);
    a.download = item.filename || "file";
    document.body.appendChild(a); a.click(); a.remove();
  }
}

function _toggleAudio(item) {
  const id = String(item.id);
  if (!_audio) {
    _audio = new Audio();
    _audio.addEventListener("ended", () => { _playingId = null; _render(); });
    _audio.addEventListener("error", () => {
      _playingId = null; _render();
      _toast("이 형식은 미리듣기가 안 돼요 — ⋯로 다운로드/열기");
    });
  }
  if (_playingId === id) {            // 같은 곡 → 정지
    _audio.pause(); _playingId = null; _render(); return;
  }
  // 다른 곡 → 스트림 재생 (/main/stream — getVideoUrl 이 stream URL)
  _audio.src = apiClient.getVideoUrl(_state.get("token"), _state.get("key"), item.path);
  _audio.play().then(() => { _playingId = id; _render(); })
    .catch(() => { _playingId = null; _render(); _toast("재생할 수 없어요"); });
}

// 🆕 2026-06-21 문서 풀스크린 = _탭_ 모델 (브라우저식). 여러 문서를 띄워놓고 왔다갔다 비교.
//   .dl-pv 오버레이 1개 = 상단 탭 스트립(.dl-pv-tabs) + 패널 영역(.dl-pv-panes).
//   문서 1개 = 자기 pane(헤더 바 + 내용)을 가지고, 활성 탭만 표시(나머지 숨김) → 전환 즉시·재로딩 없음.
//   같은 문서 다시 열면 새 탭 대신 그 탭으로 전환. 탭 ✕ = 그 문서만, ← = 뷰어 전체 닫기.
let _tabs = [];          // { id, kind, item, paneEl }
let _activeTab = null;   // 활성 탭 id (String(item.id))

function _extBadge(name) {
  const e = _ext(name);
  if (e === "pdf") return "PDF";
  if (e === "hwp" || e === "hwpx") return "HWP";
  if (e === "docx" || e === "doc") return "DOC";
  if (e === "xlsx" || e === "xls") return "XLS";
  if (e === "csv" || e === "tsv") return "CSV";
  return (e || "TXT").toUpperCase().slice(0, 4);
}

// 오버레이 셸(탭 스트립 + 패널 영역) — 없으면 생성, 숨겨져 있으면 다시 표시(탭은 유지).
//   ← / Esc / 배경 = 숨김(목록으로, 탭 유지). 완전 종료는 마지막 탭 닫거나 프로그램 종료 시.
function _ensureDocOverlay() {
  let ov = document.getElementById("dl-pv");
  if (ov) { ov.style.display = ""; return ov; }   // 숨겨둔 뷰어 복원(탭 그대로)
  ov = document.createElement("div");
  ov.className = "dl-pv"; ov.id = "dl-pv";
  // 🆕 2026-06-21 단일 상단바: [← 뒤로] [탭들] ──── [활성 탭 액션(PDF저장·인쇄·⬇/담기)]
  ov.innerHTML = `<div class="dl-pv-topbar">
      <button class="dl-pv-close" type="button" aria-label="문서 뷰어 닫기" title="목록으로 (탭 유지)">←</button>
      <div class="dl-pv-tabs" role="tablist"></div>
      <span class="dl-pv-spacer"></span>
      <div class="dl-pv-actions"></div>
    </div>
    <div class="dl-pv-panes"></div>`;
  document.body.appendChild(ov);
  ov.querySelector(".dl-pv-close").addEventListener("click", _userCloseDoc);
  ov.addEventListener("click", (e) => { if (e.target === ov) _userCloseDoc(); });
  _onPvKey = (e) => { if (e.key === "Escape" && ov.style.display !== "none") _userCloseDoc(); };
  window.addEventListener("keydown", _onPvKey);
  return ov;
}
// ← 뒤로(목록으로) — 뷰어만 숨기고 탭/내용은 그대로 보존. 다른 문서 열면 그대로 복원 + 새 탭 추가.
function _hideDocOverlay() {
  const ov = document.getElementById("dl-pv");
  if (ov) ov.style.display = "none";
}
// 🆕 2026-06-23 숨겨둔 문서 오버레이 _다시 표시_ (사진 풀스크린 뒤로가기로 문서 뷰어 복귀 시).
//   활성 탭이 세로 포맷이면 창도 A4 세로 재진입(닫을 때 _winPortraitExit 가 복원).
function _showDocOverlay() {
  const ov = document.getElementById("dl-pv");
  if (!ov) return;
  ov.style.display = "";
  const tab = _tabs.find(t => t.id === _activeTab);
  if (tab && _isPortraitKind(tab.kind, tab.item)) _winPortraitEnter();
}
// 🆕 2026-06-22 파일연결로 소환된 창(?open=1)은 _초기 메인 뷰 마운트를 스킵_ → 오버레이 밑이 빔.
//   그 상태로 닫으면 빈 화면(먹통)이라, 메인 뷰가 안 떠 있으면 문서 hub 로 착지시킨다.
function _ensureHubBehind() {
  try { if (!window.__cbxHubView && window.cbxGoDocsHub) window.cbxGoDocsHub(); } catch (_) {}
}
// 사용자가 ← / Esc / 배경클릭으로 _닫을 때_ 만 hub 착지(다른 파일 열며 숨기는 cbxCloseDocOverlay 는 제외).
function _userCloseDoc() { _hideDocOverlay(); _winPortraitExit(); _ensureHubBehind(); }

// 탭 스트립 다시 그림(탭 1개여도 표시 — 추가로 띄울 수 있음을 알려줌).
function _renderTabStrip() {
  const ov = document.getElementById("dl-pv");
  if (!ov) return;
  const strip = ov.querySelector(".dl-pv-tabs");
  strip.innerHTML = _tabs.map(t => `
    <div class="dl-pv-tab${t.id === _activeTab ? " active" : ""}" data-tab="${_esc(t.id)}" role="tab" title="${_esc(t.item.filename)}">
      <span class="dl-pv-tab-badge">${_esc(_extBadge(t.item.filename))}</span>
      <span class="dl-pv-tab-name">${_esc(t.item.filename)}</span>
      <button class="dl-pv-tab-x" type="button" aria-label="탭 닫기" title="탭 닫기">✕</button>
    </div>`).join("");
  strip.querySelectorAll(".dl-pv-tab").forEach(el => {
    const id = el.dataset.tab;
    el.addEventListener("click", (e) => {
      if (e.target.closest(".dl-pv-tab-x")) { e.stopPropagation(); _closeDocTab(id); return; }
      _switchTab(id);
    });
  });
}

function _switchTab(id) {
  _activeTab = id;
  const ov = document.getElementById("dl-pv");
  if (!ov) return;
  ov.querySelectorAll(".dl-pv-pane").forEach(p => p.classList.toggle("active", p.dataset.tab === id));
  ov.querySelectorAll(".dl-pv-tab").forEach(t => t.classList.toggle("active", t.dataset.tab === id));
  _renderActions();   // 우측 액션(PDF저장·인쇄·⬇/담기)을 활성 탭 종류에 맞게 갱신
}

// 상단바 우측 액션 영역 = _활성 탭_ 의 종류별 버튼(도구·인쇄·⬇/담기). 탭 전환마다 갱신.
function _renderActions() {
  const ov = document.getElementById("dl-pv");
  if (!ov) return;
  const box = ov.querySelector(".dl-pv-actions");
  if (!box) return;
  const tab = _tabs.find(t => t.id === _activeTab);
  if (!tab) { box.innerHTML = ""; return; }
  box.innerHTML = _actionsHTML(tab.kind, tab.item);
  _wireActions(box, tab);
}

// 🆕 2026-06-23 HWP 편집 탭의 _저장 안 됨_ 판별 — 스튜디오(rhwp)의 beforeunload 가드가 dirty 일 때만
//   preventDefault 하므로, 합성 beforeunload 를 iframe(same-origin)에 보내 defaultPrevented 로 실제
//   수정 상태를 읽는다(키입력 추정보다 정확). HOP 처럼 닫을 때 저장 확인.
function _hwpTabDirty(tab) {
  if (!tab || tab.kind !== "hwp") return false;
  try {
    const ifr = tab.paneEl && tab.paneEl._rhwpEditor && tab.paneEl._rhwpEditor.element;
    const win = ifr && ifr.contentWindow;
    if (!win) return false;
    const ev = new win.Event("beforeunload", { cancelable: true });
    win.dispatchEvent(ev);
    return !!ev.defaultPrevented;
  } catch (_) { return false; }
}

// 저장하시겠어요? — 저장 / 저장 안 함 / 취소. onProceed = 실제 닫기 진행.
function _confirmSaveClose(tab, onProceed) {
  document.getElementById("dl-savreq")?.remove();
  const ov = document.createElement("div");
  ov.id = "dl-savreq";
  ov.style.cssText = "position:fixed;inset:0;z-index:2000;background:rgba(0,0,0,.5);display:flex;align-items:center;justify-content:center";
  const nm = _esc((tab.item && tab.item.filename) || "문서");
  ov.innerHTML = `
    <div style="background:var(--rail-bg,#1c1c20);color:var(--rail-text,#eee);border:1px solid var(--rail-border,#333);border-radius:14px;padding:22px 24px;max-width:380px;width:90%;box-shadow:0 20px 60px rgba(0,0,0,.5)">
      <div style="font-size:16px;font-weight:800;margin-bottom:8px">변경 내용을 저장할까요?</div>
      <div style="font-size:13.5px;opacity:.82;line-height:1.5;margin-bottom:20px"><b>${nm}</b><br>저장하지 않으면 편집한 내용이 사라져요.</div>
      <div style="display:flex;gap:8px;justify-content:flex-end">
        <button class="dl-sav-cancel" type="button" style="padding:9px 14px;border-radius:8px;border:1px solid var(--rail-border,#444);background:transparent;color:inherit;cursor:pointer;font-weight:600">취소</button>
        <button class="dl-sav-discard" type="button" style="padding:9px 14px;border-radius:8px;border:1px solid var(--rail-border,#444);background:transparent;color:inherit;cursor:pointer;font-weight:600">저장 안 함</button>
        <button class="dl-sav-save" type="button" style="padding:9px 18px;border-radius:8px;border:0;background:#5558D9;color:#fff;cursor:pointer;font-weight:700">저장</button>
      </div>
    </div>`;
  document.body.appendChild(ov);
  const close = () => ov.remove();
  ov.addEventListener("click", (e) => { if (e.target === ov) close(); });   // 배경 클릭 = 취소(닫지 않음)
  ov.querySelector(".dl-sav-cancel").addEventListener("click", close);
  ov.querySelector(".dl-sav-discard").addEventListener("click", () => { close(); onProceed(); });
  ov.querySelector(".dl-sav-save").addEventListener("click", async () => {
    const b = ov.querySelector(".dl-sav-save"); b.disabled = true; b.textContent = "저장 중…";
    let ok = false;
    try { ok = await _saveHwp(tab.item, tab.paneEl); } catch (_) {}
    close();
    if (ok) onProceed();   // 저장 성공 시에만 닫기(저장 대화상자 취소하면 탭 유지)
  });
}

function _closeDocTab(id) {
  const tab = _tabs.find(t => t.id === id);
  if (tab && _hwpTabDirty(tab)) { _confirmSaveClose(tab, () => _doCloseDocTab(id)); return; }   // 🆕 저장 확인
  _doCloseDocTab(id);
}
function _doCloseDocTab(id) {
  const i = _tabs.findIndex(t => t.id === id);
  if (i < 0) return;
  const [t] = _tabs.splice(i, 1);
  try { t.paneEl?._rhwpEditor?.destroy?.(); } catch (_) {}   // 한글 편집기 iframe·리스너 정리
  t.paneEl?.remove();                    // iframe/렌더 즉시 해제
  if (!_tabs.length) { _destroyDocOverlay(); return; }   // 마지막 탭 → 완전 종료
  if (_activeTab === id) _activeTab = _tabs[Math.min(i, _tabs.length - 1)].id;  // 이웃으로 전환
  _renderTabStrip();
  _switchTab(_activeTab);
}

// 새 문서 탭 열기(또는 이미 열린 문서면 그 탭으로 전환). buildFn(pane, item) = 종류별 pane 채우기.
function _openDocTab(item, kind, buildFn) {
  // 🆕 2026-06-21 ephemeral(외부 미인덱싱)은 id 가 없어 _경로_ 를 탭 키로(여러 외부 문서 동시 열기 시 충돌 방지).
  const id = item && item._ephemeralPath ? "eph:" + item._ephemeralPath : String(item.id);
  const ov = _ensureDocOverlay();
  if (_tabs.some(t => t.id === id)) { _switchTab(id); _renderTabStrip(); return; }
  const pane = document.createElement("div");
  pane.className = "dl-pv-pane";
  pane.dataset.tab = id;
  ov.querySelector(".dl-pv-panes").appendChild(pane);
  _tabs.push({ id, kind, item, paneEl: pane });
  try { buildFn(pane, item); } catch (e) { console.warn("[doclist] build pane failed", e); }
  _activeTab = id;
  _renderTabStrip();
  _switchTab(id);
  // 🆕 2026-06-22 PDF·HWP·DOCX(세로 포맷) 열림 → 창을 A4 세로 비율로(폰 가로↔세로 자동전환의 PC판).
  //   닫을 때 _winPortraitExit 가 원래 가로 창 복원. (xlsx·csv·text=가로 → 진입 안 함)
  if (_isPortraitKind(kind, item)) _winPortraitEnter();
}

// 세로(A4) 포맷 판정 — PDF·HWP/HWPX·DOC/DOCX 는 세로. 엑셀·CSV·텍스트는 가로(진입 안 함).
function _isPortraitKind(kind, item) {
  if (kind === "pdf" || kind === "hwp") return true;
  if (kind === "office") { const e = _ext(item && item.filename); return e === "docx" || e === "doc"; }
  return false;
}
async function _winPortraitEnter() {
  try {
    const api = window.pywebview && window.pywebview.api;
    if (!api || !api.doc_portrait_enter) return;
    const ok = await api.doc_portrait_enter();   // 최대화·설정OFF면 false → 패딩 안 줌
    if (ok) document.getElementById("dl-pv")?.classList.add("portrait");   // 본문 양옆 여백(가로 숨통)
  } catch (_) {}
}
function _winPortraitExit() {
  try { document.getElementById("dl-pv")?.classList.remove("portrait"); } catch (_) {}
  try { const api = window.pywebview && window.pywebview.api; api && api.doc_portrait_exit && api.doc_portrait_exit(); } catch (_) {}
}

// 🆕 2026-06-21 ephemeral(외부 미인덱싱) 판정 — _ephemeralPath 있으면 경로 뷰어 전용 항목.
function _isEphemeral(item) { return !!(item && item._ephemeralPath); }
// 스트림 URL — ephemeral 이면 경로 기반(open-file-stream·loopback), 아니면 id 기반(getVideoUrl).
function _streamUrl(item) {
  if (item && item._ephemeralPath) {
    return "/api/main/open-file-stream?path=" + encodeURIComponent(item._ephemeralPath);
  }
  return apiClient.getVideoUrl(_state.get("token"), _state.get("key"), item.path);
}

// 🆕 2026-06-21 상단바 우측 _액션 버튼들_(종류별 도구 + 인쇄 + ⬇/담기). 닫기·탭은 상단바에 따로 있음.
//   ephemeral = 아직 라이브러리에 없음 → ⬇ 대신 '📥 받은파일함에 담기'. PDF 도구(id 필요)는 숨김.
function _actionsHTML(kind, item) {
  const eph = _isEphemeral(item);
  let tools = "";
  if (kind === "pdf" && !eph) {
    tools = `
      <button class="dl-pv-tool" type="button" data-tool="merge" title="다른 PDF와 합치기">${_ic("merge")} 합치기</button>
      <button class="dl-pv-tool" type="button" data-tool="compress" title="용량 줄이기">${_ic("zip")} 압축</button>
      <button class="dl-pv-tool" type="button" data-tool="split" title="페이지 빼내기">${_ic("split")} 나누기</button>
      <button class="dl-pv-tool" type="button" data-tool="rotate" title="회전">${_ic("rotate")} 회전</button>`;
  } else if (kind === "hwp") {
    // 🆕 2026-06-22 한글 편집기: 열기 · 새 문서 · 저장. 저장=편집기 내장 저장(저장 위치 선택 대화상자).
    tools = `
      <button class="dl-pv-tool dl-pv-hwp-open" type="button" title="다른 HWP/HWPX 파일 열기">${_ic("open")} 열기</button>
      <button class="dl-pv-tool dl-pv-hwp-new" type="button" title="새 한글 문서 만들기">${_ic("newdoc")} 새 문서</button>
      <button class="dl-pv-tool dl-pv-hwp-pdf" type="button" title="PDF로 내보내기 (인쇄 대화상자 → 'PDF로 저장')">${_ic("print")} PDF</button>
      <button class="dl-pv-save" type="button" title="저장 (저장 위치 선택)">${_ic("save")} 저장</button>`;
  }
  // 인쇄 — client-side 렌더 뷰어(워드/엑셀/텍스트)에 인쇄. PDF=크로미움 내장 뷰어 / HWP=편집기 자체 인쇄(파일 메뉴) → 제외.
  const printBtn = (kind === "office" || kind === "text")
    ? `<button class="dl-pv-tool dl-pv-print" type="button" title="인쇄(프린터·PDF로 저장)">${_ic("print")} 인쇄</button>` : "";
  // 🆕 HWP 는 ⬇/담기 제거(저장으로 충분 — 중복·혼동 방지).
  const right = (kind === "hwp") ? ""
    : (eph
        ? `<button class="dl-pv-keep" type="button" title="이 파일을 받은파일함에 담아 목록에 추가">${_ic("keep")} 받은파일함에 담기</button>`
        // 🆕 2026-06-22 PDF = 저장버튼을 _JPG 저장_(PDF→JPG 변환, 네이버 22.4k 수요)으로. 원본은 라이브러리에 있음.
        : (kind === "pdf"
            ? `<button class="dl-pv-tojpg" type="button" title="이 PDF를 JPG 이미지로 저장 (페이지마다 1장 · 원본과 같은 폴더)">${_ic("image")} JPG 저장</button>`
            : `<button class="dl-pv-dl" type="button" aria-label="다운로드" title="원본 다운로드">${_ic("download")}</button>`));
  return `${tools}${printBtn}${right}`;
}

// 🆕 2026-06-21 인쇄 — rhwp(공식 인쇄 API 없음·README 권장: SVG 를 DOM 에 넣고 브라우저 인쇄 + 인쇄 CSS).
//   숨김 iframe 에 렌더된 콘텐츠(HWP=SVG 페이지 / 워드·엑셀·텍스트=HTML)만 복제 후 인쇄 → 뷰어 UI 안 섞임.
//   WebView2 에서 window.open 팝업보다 iframe.print() 가 안정적.
function _printPane(pane, title) {
  const host = pane && pane.querySelector(".dl-pv-hwp, .dl-pv-office, .dl-pv-code-host");
  if (!host || !host.innerHTML.trim() || host.querySelector(".dl-pv-msg")) {
    _toast("아직 불러오는 중이에요 — 잠시 후 다시"); return;
  }
  document.getElementById("dl-print-frame")?.remove();
  const ifr = document.createElement("iframe");
  ifr.id = "dl-print-frame";
  ifr.setAttribute("aria-hidden", "true");
  ifr.style.cssText = "position:fixed;right:0;bottom:0;width:0;height:0;border:0;visibility:hidden;";
  document.body.appendChild(ifr);
  const d = ifr.contentDocument || (ifr.contentWindow && ifr.contentWindow.document);
  if (!d) { _toast("인쇄 준비 실패"); ifr.remove(); return; }
  d.open();
  d.write(
    '<!DOCTYPE html><html><head><meta charset="utf-8"><title>' + _esc(title || "문서") + '</title>' +
    '<style>' +
      '@page{margin:10mm}' +
      'html,body{margin:0;padding:0;background:#fff;color:#111;font-family:"Malgun Gothic","맑은 고딕",Pretendard,sans-serif}' +
      '.hwp-page{display:block;margin:0 auto 0;page-break-after:always;break-after:page}' +
      '.hwp-page:last-child{page-break-after:auto;break-after:auto}' +
      '.hwp-page svg{display:block;width:100%;height:auto}' +
      'img{max-width:100%;height:auto}' +
      '.xl-tabs{display:none}.xl-sheet{display:block!important;margin:0 0 14px}' +
      'table{border-collapse:collapse;max-width:100%}td,th{border:1px solid #ccc;padding:4px 8px;font-size:12px}' +
      'pre,.dl-code{white-space:pre-wrap;word-break:break-word;font-family:Consolas,"D2Coding",monospace;font-size:12px;margin:0}' +
      '.hljs-ln-numbers{display:none}' +   /* 줄번호는 인쇄서 제외(가독성) */
    '</style></head><body>' + host.innerHTML + '</body></html>'
  );
  d.close();
  let done = false;
  const run = () => {
    if (done) return; done = true;
    try { ifr.contentWindow.focus(); ifr.contentWindow.print(); }
    catch (e) { console.warn("[doclist] print failed", e); _toast("인쇄를 열 수 없어요"); }
  };
  try { ifr.contentWindow.onload = run; } catch (_) {}
  setTimeout(run, 500);                                  // load 못 받아도 폴백 인쇄
  setTimeout(() => { try { ifr.remove(); } catch (_) {} }, 60000);   // 인쇄 후 정리
}

async function _pvDownload(item) {
  if (!apiClient.downloadToDownloads) return;
  try { const r = await apiClient.downloadToDownloads(item.id); _toast(r && r.ok ? `다운로드 폴더에 저장됨 · ${r.name}` : "다운로드 실패"); }
  catch (_) { _toast("다운로드 실패"); }
}

// 🆕 2026-06-21 '받은파일함에 담기' — ephemeral 로 보던 외부 파일을 _그때_ 복사+인덱싱(의도적 추가).
async function _keepFile(item, btn) {
  if (!item || !item._ephemeralPath) return;
  if (btn) { btn.disabled = true; btn.textContent = "담는 중…"; }
  try {
    const r = await fetch("/api/main/keep-file", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: item._ephemeralPath }),
    });
    const j = await r.json();
    if (j && j.ok) {
      _toast("받은파일함에 담았어요" + (j.name ? " · " + j.name : ""));
      item._ephemeralPath = null;            // 더는 ephemeral 아님(중복 담기 방지)
      if (btn) { btn.textContent = "✓ 담김"; btn.disabled = true; }
      try { _reloadDocs(); } catch (_) {}    // 문서 목록에 새로 뜨게(NEW)
    } else {
      _toast("담기 실패"); if (btn) { btn.disabled = false; btn.textContent = "📥 받은파일함에 담기"; }
    }
  } catch (_) {
    _toast("담기 실패"); if (btn) { btn.disabled = false; btn.textContent = "📥 받은파일함에 담기"; }
  }
}

// 상단바 우측 액션 버튼 배선 — box=.dl-pv-actions, tab={item,kind,paneEl}.
function _wireActions(box, tab) {
  const item = tab.item, kind = tab.kind, pane = tab.paneEl;
  box.querySelector(".dl-pv-dl")?.addEventListener("click", () => _pvDownload(item));
  const _keepBtn = box.querySelector(".dl-pv-keep");
  if (_keepBtn) _keepBtn.addEventListener("click", () => _keepFile(item, _keepBtn));
  box.querySelector(".dl-pv-print")?.addEventListener("click", () => _printPane(pane, item && item.filename));
  if (kind === "pdf") {
    box.querySelectorAll(".dl-pv-tool[data-tool]").forEach(b => b.addEventListener("click", () => {
      const t = b.dataset.tool;
      if (t === "merge") _openPdfMerge();
      else if (t === "compress") _openPdfCompress(item.id);
      else if (t === "split") _openPdfSplit(item.id);
      else if (t === "rotate") _openPdfRotate(item.id);
    }));
    box.querySelector(".dl-pv-tojpg")?.addEventListener("click", (e) => _pdfToJpgConvert(item, e.currentTarget));   // 🆕 PDF→JPG
  } else if (kind === "hwp") {
    box.querySelector(".dl-pv-save")?.addEventListener("click", () => _saveHwp(item, pane));
    box.querySelector(".dl-pv-hwp-open")?.addEventListener("click", () => _hwpOpenFile(pane));
    box.querySelector(".dl-pv-hwp-new")?.addEventListener("click", () => _hwpNewDoc());
    box.querySelector(".dl-pv-hwp-pdf")?.addEventListener("click", () => _exportHwpPdf(pane));
  }
}

// PDF·텍스트 인앱 미리보기 (Chromium 내장 뷰어 — 외부앱 X). src = /main/stream (raw inline). 게스트도 동일.
function _buildPdfPane(pane, item) {
  const url = _streamUrl(item);
  pane.innerHTML = `<iframe class="dl-pv-frame" src="${_esc(url)}" title="${_esc(item.filename)}"></iframe>`;
}
function _openPreview(item) { _openDocTab(item, "pdf", _buildPdfPane); }
// 완전 종료 — 모든 탭/오버레이 제거(마지막 탭 닫힘 / 외부에서 다른 파일 열기 / 프로그램 종료).
function _destroyDocOverlay() {
  if (_onPvKey) { window.removeEventListener("keydown", _onPvKey); _onPvKey = null; }
  try { _tabs.forEach(t => { try { t.paneEl?._rhwpEditor?.destroy?.(); } catch (_) {} }); } catch (_) {}
  document.getElementById("dl-pv")?.remove();
  _tabs = []; _activeTab = null;
  _winPortraitExit();   // 🆕 세로 모드였으면 가로 창 복원
  _ensureHubBehind();   // 🆕 마지막 탭 닫음 → 밑에 뷰 없으면(파일연결 실행) 문서 hub 착지
}
// 🔵 2026-06-19 cbxOpenFile(파일연결/더블클릭)이 _다른 파일을 열 때_ 기존 문서 오버레이를
//   동기로 닫게 전역 노출 (안 그러면 새 풀스크린/문서가 문서 뒤에 가려짐).
//   🆕 2026-06-21 숨김만(탭 유지) — 외부 파일 보고 돌아오면 열어둔 문서 탭 그대로.
try { window.cbxCloseDocOverlay = _hideDocOverlay; } catch (_) {}
try { window.cbxShowDocOverlay = _showDocOverlay; } catch (_) {}

// 🔴 2026-06-18: 텍스트 인앱 미리보기 — iframe 대신 직접 fetch → <pre> 렌더. 한글 txt 가 cp949/euc-kr
//   인 경우가 많아 UTF-8 디코드 실패 시 euc-kr 로 폴백(둘 다 Chromium 내장). 빈 화면/모지바케 방지.
async function _buildTextPane(pane, item) {
  const url = _streamUrl(item);
  pane.innerHTML = `<div class="dl-pv-code-host"><div class="dl-pv-msg">불러오는 중…</div></div>`;
  const host = pane.querySelector(".dl-pv-code-host");
  try {
    const resp = await fetch(url, { cache: "no-store" });
    const buf = await resp.arrayBuffer();
    if (!pane.isConnected) return;   // 로딩 중 탭/뷰어 닫힘 → 중단
    let text;
    try { text = new TextDecoder("utf-8", { fatal: true }).decode(buf); }
    catch (_) {
      try { text = new TextDecoder("euc-kr").decode(buf); }
      catch (_2) { text = new TextDecoder("utf-8").decode(buf); }   // 최후: 깨져도 표시
    }
    if (host) {
      try {
        // 🎨 2026-06-19 EditPlus/VSCode 식 색상강조 + 줄번호 (highlight.js lazy-load).
        const { renderCode } = await import("../vendor/hljs/hljs-preview.js");
        await renderCode(text || "(빈 파일)", _ext(item.filename), host);
      } catch (e) {
        console.warn("[doclist] hljs 실패 → 평문 폴백", e);
        host.innerHTML = "";
        const pre = document.createElement("pre");
        pre.className = "dl-code";
        pre.textContent = text || "(빈 파일)";
        host.appendChild(pre);
      }
    }
  } catch (err) {
    console.warn("[doclist] text preview failed", err);
    if (host) host.innerHTML = '<div class="dl-pv-msg">열 수 없습니다 — 이동/삭제됐을 수 있어요</div>';
  }
}
function _openTextPreview(item) { _openDocTab(item, "text", _buildTextPane); }

// 🆕 한글(HWP/HWPX) 인앱 미리보기 — rhwp WASM(뷰어 전용)으로 페이지별 SVG 렌더.
//   _openPreview 와 같은 오버레이(닫기·이름·다운로드) + iframe 대신 SVG 스크롤 영역.
// 🆕 2026-06-19 HWP/HWPX → PDF 저장 — 화면에 렌더된 SVG 페이지들을 래스터→pdf-lib 로 PDF 생성 후
//   _원본과 같은 폴더_(near_id)에 저장(감시폴더라 문서 목록에 NEW 로 즉시 뜸). 한글 미설치 PC 도 읽힘.
async function _saveHwpAsPdf(item, hostId) {
  const host = document.getElementById(hostId);
  const svgs = host ? [...host.querySelectorAll("svg")] : [];
  if (!svgs.length) { _toast("아직 문서를 불러오는 중이에요 — 잠시 후 다시"); return; }
  _toast("PDF로 변환 중…");
  try {
    const { svgElementsToPdf } = await import("../vendor/pdflib/pdf-tools.js");
    const out = await svgElementsToPdf(svgs);
    const outName = (item.filename || "문서").replace(/\.hwpx?$/i, "") + ".pdf";
    const fd = new FormData();
    fd.append("file", new Blob([out], { type: "application/pdf" }), outName);
    fd.append("filename", outName);
    if (item && item.id != null) fd.append("near_id", String(item.id));   // 원본 폴더에 저장(ephemeral=id없음→받은함 기본)
    const r = await fetch("/api/main/save-upload", { method: "POST", body: fd });
    const j = await r.json();
    _toast(j && j.ok ? `PDF로 저장됨 · ${j.name}` : "변환 실패");
    if (j && j.ok) _reloadDocs();
  } catch (e) {
    console.warn("[doclist] hwp->pdf failed", e);
    _toast("PDF 변환 실패 — 다시 시도해 주세요");
  }
}

// 🆕 2026-06-22 HWP = _뷰어 폐기, 풀 편집기(rhwp-studio)로 교체_ — 열면 바로 한컴-한글급 편집화면.
//   자체 호스팅 studio(/rhwp/)를 iframe 임베드(오프라인·외부의존0). loadFile 로 문서 즉시 로드.
async function _buildHwpPane(pane, item) {
  // _newDoc = 빈 새 문서(blank 템플릿). 그 외는 원본 바이트 스트림(ephemeral=경로 / 인덱싱=id).
  const url = (item && item._newDoc) ? "/rhwp/blank.hwp" : _streamUrl(item);
  pane.innerHTML = `<div class="dl-pv-hwp-host"><div class="dl-pv-msg">한글 편집기 불러오는 중…<br><span style="opacity:.7">(처음 한 번 엔진 로드 — 잠시만요)</span></div></div>`;
  const host = pane.querySelector(".dl-pv-hwp-host");
  try {
    const resp = await fetch(url, { cache: "no-store" });
    if (!resp.ok) throw new Error("stream " + resp.status);
    const buf = await resp.arrayBuffer();
    if (!pane.isConnected) return;   // 로딩 중 탭/뷰어 닫힘 → 중단
    // 🔴 2026-06-22 편집기 _라이트모드 강제_ — studio 다크모드 미완성(아이콘이 어두운 배경에 묻힘).
    //   iframe(/rhwp/)은 같은 origin이라 localStorage 공유 → 부모에서 미리 시드해 두면 studio 가 라이트로 뜸.
    try {
      const s = JSON.parse(localStorage.getItem("rhwp-settings") || "{}");
      s.theme = Object.assign({}, s.theme, { mode: "light" });
      // 🔤 최근 사용 글꼴 누적 OFF — 드롭다운 하단에 쌓이고 열 때 스크롤이 하단으로 가는 불편 제거.
      //   끄면 현재 선택 글꼴 위치로 열림(사용자: 최근글꼴 기능 불필요).
      s.font = Object.assign({}, s.font, { showRecentFonts: false });
      localStorage.setItem("rhwp-settings", JSON.stringify(s));
    } catch (_) {}
    const { createEditor } = await import("../vendor/rhwp-editor/editor.js");
    host.innerHTML = "";
    const editor = await createEditor(host, { studioUrl: "/rhwp/" });
    if (!pane.isConnected) { try { editor.destroy(); } catch (_) {} return; }
    pane._rhwpEditor = editor;   // 💾 저장 시 사용 + 탭 닫을 때 정리
    _enableLocalFonts(editor);   // 🔤 PC 설치 폰트 자동감지(HOP 방식 — 백엔드 GDI 열거를 폴리필 주입)
    await editor.loadFile(buf, item.filename || "document.hwp");
  } catch (err) {
    console.warn("[doclist] hwp editor failed", err);
    if (host) host.innerHTML = `<div class="dl-pv-msg">한글 편집기를 불러오지 못했어요.<br>⬇ 로 받아서 한글에서 열어보세요.</div>`;
  }
}

// 📂 열기 — 다른 HWP/HWPX 를 골라 _현재 편집기_ 에 로드(파일 선택창 → loadFile).
function _hwpOpenFile(pane) {
  const editor = pane && pane._rhwpEditor;
  if (!editor) { _toast("편집기를 불러오는 중이에요 — 잠시 후"); return; }
  const inp = document.createElement("input");
  inp.type = "file"; inp.accept = ".hwp,.hwpx"; inp.style.display = "none";
  inp.addEventListener("change", async () => {
    const f = inp.files && inp.files[0]; inp.remove();
    if (!f) return;
    try { _toast("불러오는 중…"); await editor.loadFile(await f.arrayBuffer(), f.name); }
    catch (e) { console.warn("[doclist] hwp open", e); _toast("열 수 없어요"); }
  });
  document.body.appendChild(inp); inp.click();
}

// 📄 새 문서 — 빈 한글 문서를 _새 탭_으로 연다(현재 탭 내용 유지). blank 템플릿은 _buildHwpPane(_newDoc)에서 로드.
function _hwpNewDoc() {
  const id = "__newhwp__" + (_newDocSeq++);
  _openDocTab({ id, filename: "새 문서.hwp", _newDoc: true }, "hwp", _buildHwpPane);
}

// 🔤 로컬 글꼴 자동감지 — WebView2 는 window.queryLocalFonts(Local Font Access API)를 구현/허용하지
//   않아 편집기가 PC 폰트를 못 봄(HOP 는 Tauri 네이티브로 열거). 동일하게 백엔드 GDI(`/main/local-fonts`)
//   열거 목록을 편집기 iframe 에 queryLocalFonts _폴리필_ 로 주입 → studio 내장 감지(__rhwpFonts.detect)를
//   자동 호출. 시스템 폰트는 OS 가 이름으로 렌더하므로 바이트 불필요(메타데이터만).
function _enableLocalFonts(editor) {
  const ifr = editor && editor.element;
  const win = ifr && ifr.contentWindow;
  if (!win) return;
  win.queryLocalFonts = async function () {
    try {
      const r = await fetch("/api/main/local-fonts", { cache: "no-store" });
      const list = await r.json();
      return (list || []).map(function (f) {
        return {
          family: f.family,
          fullName: f.fullName || f.family,
          postscriptName: f.postscriptName || f.family,
          style: f.style || "normal",
        };
      });
    } catch (e) { console.warn("[doclist] local-fonts fetch", e); return []; }
  };
  // studio 내장 감지 자동 호출(번들이 window.__rhwpFonts.detect 노출). 로드 직후라 약간의 재시도.
  let tries = 0;
  const tick = function () {
    if (!ifr.isConnected) return;   // 🆕 탭 닫힘(iframe 분리) → 폴링 중단(클로저·win 누수 방지)
    tries++;
    try {
      if (win.__rhwpFonts && typeof win.__rhwpFonts.detect === "function") {
        win.__rhwpFonts.detect().catch(function () {});
        return;
      }
    } catch (_) {}
    if (tries < 40) setTimeout(tick, 150);
  };
  setTimeout(tick, 100);
}

// 🖨 PDF 내보내기 — studio 자체 PDF 메뉴가 없어, 편집기의 각 페이지 SVG(getPageSvg)를 모아
//   인쇄 대화상자로(→ 'PDF로 저장' 선택 = PDF 내보내기, 또는 실제 프린터). 페이지 렌더는 편집기 자체 출력.
async function _exportHwpPdf(pane) {
  const editor = pane && pane._rhwpEditor;
  if (!editor) { _toast("편집기를 불러오는 중이에요 — 잠시 후"); return; }
  try {
    _toast("PDF 준비 중…");
    const pc = await editor.pageCount();
    const n = (typeof pc === "number") ? pc : ((pc && pc.pageCount) || 0);
    if (!n) { _toast("페이지를 읽을 수 없어요"); return; }
    const pages = [];
    for (let i = 0; i < n; i++) {
      let svg = await editor.getPageSvg(i);
      if (svg && typeof svg !== "string") svg = svg.svg || svg.data || "";
      if (svg) pages.push(svg);
    }
    if (!pages.length) { _toast("PDF 내보내기 실패"); return; }
    const ifr = document.createElement("iframe");
    ifr.setAttribute("aria-hidden", "true");
    ifr.style.cssText = "position:fixed;left:-99999px;top:0;width:1px;height:1px;border:0;";
    document.body.appendChild(ifr);
    const d = ifr.contentDocument;
    d.open();
    d.write(
      '<!DOCTYPE html><html><head><meta charset="utf-8"><title>PDF</title><style>' +
      "@page{margin:0}html,body{margin:0;padding:0}" +
      ".pg{page-break-after:always;break-after:page}.pg:last-child{page-break-after:auto;break-after:auto}" +
      ".pg svg{display:block;width:100%;height:auto}" +
      "</style></head><body>" +
      pages.map(function (s) { return '<div class="pg">' + s + "</div>"; }).join("") +
      "</body></html>"
    );
    d.close();
    setTimeout(function () {
      try { ifr.contentWindow.focus(); ifr.contentWindow.print(); }
      catch (e) { console.warn("[doclist] pdf print", e); }
      setTimeout(function () { try { ifr.remove(); } catch (_) {} }, 60000);
    }, 400);
  } catch (e) { console.warn("[doclist] hwp pdf", e); _toast("PDF 내보내기 실패"); }
}

// 💾 저장 — rhwp 내장 저장과 동일(showSaveFilePicker = 저장 위치 선택 대화상자). _편집본 접미사 없이 원본 파일명.
//   🔒 사용자가 저장 위치/이름을 _직접_ 고르는 '다른 이름으로 저장' 흐름이라 데이터 보호 OK(자동 덮어쓰기 아님).
async function _saveHwp(item, pane) {
  const editor = pane && pane._rhwpEditor;
  if (!editor) { _toast("편집기를 불러오는 중이에요 — 잠시 후 다시"); return false; }
  try {
    const out = await editor.exportHwp();   // Uint8Array (HWP)
    if (!out || !out.length) { _toast("저장 실패(빈 결과)"); return false; }
    const name = (item.filename || "문서.hwp").replace(/\.hwpx$/i, ".hwp");
    const blob = new Blob([out], { type: "application/x-hwp" });
    if (window.showSaveFilePicker) {   // 저장 위치 선택 대화상자(편집기 내장과 동일)
      let handle;
      try {
        handle = await window.showSaveFilePicker({
          suggestedName: name,
          types: [{ description: "한글 문서", accept: { "application/x-hwp": [".hwp"] } }],
        });
      } catch (e) { if (e && e.name === "AbortError") return false; throw e; }   // 취소
      const w = await handle.createWritable();
      await w.write(blob);
      await w.close();
      _toast("저장됨");
    } else {   // 폴백: 다운로드
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob); a.download = name; a.click();
      setTimeout(function () { try { URL.revokeObjectURL(a.href); } catch (_) {} }, 5000);
      _toast("저장됨");
    }
    return true;
  } catch (e) { console.warn("[doclist] hwp save", e); _toast("저장 실패"); return false; }
}
function _openHwpPreview(item) { _openDocTab(item, "hwp", _buildHwpPane); }

// 🆕 오피스(docx/xlsx/csv) 인앱 미리보기 — 탭 pane + lazy-load OSS 렌더.
async function _buildOfficePane(pane, item, kind) {
  const url = _streamUrl(item);  // ephemeral=경로 / 인덱싱=id 스트림 (원본 바이트)
  const loading = kind === "csv" ? "표로 불러오는 중…" : kind === "xlsx" ? "엑셀 문서 불러오는 중…" : "워드 문서 불러오는 중…";
  pane.innerHTML = `<div class="dl-pv-office"><div class="dl-pv-msg">${loading}</div></div>`;
  const host = pane.querySelector(".dl-pv-office");
  try {
    const resp = await fetch(url, { cache: "no-store" });
    if (!resp.ok) throw new Error("stream " + resp.status);
    const buf = await resp.arrayBuffer();
    if (!pane.isConnected) return;   // 로딩 중 탭/뷰어 닫힘 → 중단
    if (kind === "xlsx" || kind === "csv") {
      const { renderXlsx } = await import("../vendor/xlsx/xlsx-preview.js");
      await renderXlsx(buf, host);   // SheetJS 가 CSV 도 자동 파싱 → 동일 격자 뷰
    } else {
      const { renderDocx } = await import("../vendor/docx/docx-preview.js");
      await renderDocx(buf, host);
    }
  } catch (err) {
    console.warn("[doclist] office preview failed", err);
    if (host) host.innerHTML = `<div class="dl-pv-msg">이 문서는 미리보기를 못했어요.<br>⬇ 로 받아서 열어보세요.</div>`;
  }
}
function _openOfficePreview(item, kind) { _openDocTab(item, "office", (p, it) => _buildOfficePane(p, it, kind)); }

// 🆕 2026-06-18 PDF 합치기 — pdf-lib(로컬). 선택 순서대로 합본 → Downloads 저장. (검색량 최대어 76k)
let _mergeOrder = [];   // 선택된 PDF id (선택/정렬 순서)
function _pdfItems() { return _sorted(_items.filter(it => _ext(it.filename) === "pdf")); }

function _openPdfMerge() {
  document.getElementById("dl-pdf")?.remove();
  _mergeOrder = [];
  const ov = document.createElement("div");
  ov.className = "dl-pdf"; ov.id = "dl-pdf";
  ov.innerHTML = `
    <div class="dl-pdf-card">
      <div class="dl-pdf-head">
        <span class="dl-pdf-title">🔗 PDF 합치기</span>
        <button class="dl-pdf-x" type="button" aria-label="닫기">✕</button>
      </div>
      <div class="dl-pdf-sub">합칠 PDF를 <b>순서대로</b> 클릭하세요. 위/아래로 순서를 바꿀 수 있어요.</div>
      <div class="dl-pdf-list"></div>
      <div class="dl-pdf-foot">
        <span class="dl-pdf-count">0개 선택</span>
        <button class="dl-pdf-go" type="button" disabled>합치기</button>
      </div>
    </div>`;
  document.body.appendChild(ov);
  ov.querySelector(".dl-pdf-x").addEventListener("click", () => ov.remove());
  ov.addEventListener("click", (e) => { if (e.target === ov) ov.remove(); });
  ov.querySelector(".dl-pdf-go").addEventListener("click", _doMerge);
  _renderMergeList();
}

function _renderMergeList() {
  const listEl = document.querySelector("#dl-pdf .dl-pdf-list");
  if (!listEl) return;
  const pdfs = _pdfItems();
  listEl.innerHTML = pdfs.map(it => {
    const pos = _mergeOrder.indexOf(String(it.id));
    const on = pos >= 0;
    return `
      <div class="dl-pdf-row${on ? " on" : ""}" data-id="${it.id}">
        <span class="dl-pdf-ord">${on ? (pos + 1) : ""}</span>
        <span class="dl-pdf-name" title="${_esc(it.filename)}">${_esc(it.filename)}</span>
        <span class="dl-pdf-size">${_fmtBytes(it.size)}</span>
        <span class="dl-pdf-mv">
          <button class="dl-pdf-up" data-act="up" title="위로"${on && pos > 0 ? "" : " disabled"}>↑</button>
          <button class="dl-pdf-dn" data-act="dn" title="아래로"${on && pos >= 0 && pos < _mergeOrder.length - 1 ? "" : " disabled"}>↓</button>
        </span>
      </div>`;
  }).join("") || `<div class="dl-pdf-empty">PDF가 없어요.</div>`;
  // 행 클릭 = 선택 토글 / ↑↓ = 순서 변경
  listEl.querySelectorAll(".dl-pdf-row").forEach(row => {
    const id = row.dataset.id;
    row.addEventListener("click", (e) => {
      const act = e.target.dataset.act;
      if (act === "up" || act === "dn") {
        e.stopPropagation();
        const i = _mergeOrder.indexOf(id);
        if (i < 0) return;
        const j = act === "up" ? i - 1 : i + 1;
        if (j < 0 || j >= _mergeOrder.length) return;
        [_mergeOrder[i], _mergeOrder[j]] = [_mergeOrder[j], _mergeOrder[i]];
      } else {
        const i = _mergeOrder.indexOf(id);
        if (i >= 0) _mergeOrder.splice(i, 1); else _mergeOrder.push(id);
      }
      _renderMergeList();
    });
  });
  const cnt = document.querySelector("#dl-pdf .dl-pdf-count");
  if (cnt) cnt.textContent = `${_mergeOrder.length}개 선택`;
  const go = document.querySelector("#dl-pdf .dl-pdf-go");
  if (go) go.disabled = _mergeOrder.length < 2;
}

async function _doMerge() {
  const go = document.querySelector("#dl-pdf .dl-pdf-go");
  if (!go || _mergeOrder.length < 2) return;
  go.disabled = true; go.textContent = "합치는 중…";
  try {
    const buffers = [];
    for (const id of _mergeOrder) {
      const it = _items.find(x => String(x.id) === String(id));
      if (!it) continue;
      const url = apiClient.getVideoUrl(_state.get("token"), _state.get("key"), it.path);
      const resp = await fetch(url, { cache: "no-store" });
      if (!resp.ok) throw new Error("fetch " + resp.status);
      buffers.push(await resp.arrayBuffer());
    }
    const { mergePdfs } = await import("../vendor/pdflib/pdf-tools.js");
    const out = await mergePdfs(buffers);
    // 저장: 백엔드 save-upload(WebView2 가 <a download> 무시하므로 PC 백엔드가 직접 씀).
    //   🔴 near_id=1번 PDF → 그 _원본 폴더_ 에 저장 → 감시폴더라 바로 문서 목록에 뜸(NEW 배지).
    const fd = new FormData();
    const blob = new Blob([out], { type: "application/pdf" });
    // 🔴 2026-06-18: 결과명 = _1번 PDF 원본이름_catchbox.pdf (옛 '합본.pdf' 는 여러 개면 구분 불가).
    const firstIt = _items.find(x => String(x.id) === String(_mergeOrder[0]));
    const outName = ((firstIt && firstIt.filename) || "문서.pdf").replace(/\.pdf$/i, "") + "_catchbox.pdf";
    fd.append("file", blob, outName);
    fd.append("filename", outName);
    fd.append("near_id", String(_mergeOrder[0]));
    const r = await fetch("/api/main/save-upload", { method: "POST", body: fd });
    const j = await r.json();
    document.getElementById("dl-pdf")?.remove();
    _toast(j && j.ok ? `합쳤어요 · ${j.name}` : "합치기 실패");
    if (j && j.ok) _reloadDocs();   // 재스캔→목록 새로고침(합본 즉시 표시)
  } catch (err) {
    console.warn("[doclist] pdf merge failed", err);
    go.disabled = false; go.textContent = "합치기";
    _toast("합치기 실패 — PDF가 손상됐을 수 있어요");
  }
}

// 🔴 2026-06-18 합치기/압축 후 재스캔→목록 새로고침 — 새로 만든 PDF가 _즉시_ 목록에 뜨게(NEW 배지).
async function _reloadDocs() {
  const g = ++_gen;   // 진행 중 로드 무효화 + 재마운트/언마운트 감지
  _items = []; _page = 1; _hasMore = true; _loading = false;
  try { await apiClient.rescan(); } catch (_) {}   // 새 파일 인덱싱(요청 시점 1회 스캔)
  await _ensureAllLoaded();
  if (g !== _gen || !_container) return;
  _render();
}

// 🆕 2026-06-18 PDF 압축 — pdf.js 렌더 → JPEG 재인코딩 → pdf-lib 재조립(래스터화·로컬).
let _zipSel = null;       // 선택한 PDF id (단일)
let _zipQ = "mid";        // low | mid | high

function _openPdfCompress(presetId) {
  document.getElementById("dl-pdf")?.remove();
  _zipSel = presetId ? String(presetId) : null; _zipQ = "mid";
  const ov = document.createElement("div");
  ov.className = "dl-pdf"; ov.id = "dl-pdf";
  ov.innerHTML = `
    <div class="dl-pdf-card">
      <div class="dl-pdf-head">
        <span class="dl-pdf-title">🗜 PDF 압축</span>
        <button class="dl-pdf-x" type="button" aria-label="닫기">✕</button>
      </div>
      <div class="dl-pdf-sub">용량 줄일 PDF를 고르세요. <b>스캔본·사진 PDF에 효과적</b>이에요.<br>
        ⚠️ 압축하면 글자가 그림으로 바뀌어 선택·검색은 안 돼요.</div>
      <div class="dl-pdf-list"></div>
      <div class="dl-pdf-q">
        화질
        <button class="dl-q" data-q="low" type="button">작게</button>
        <button class="dl-q on" data-q="mid" type="button">중간</button>
        <button class="dl-q" data-q="high" type="button">선명</button>
      </div>
      <div class="dl-pdf-foot">
        <span class="dl-pdf-count">PDF를 고르세요</span>
        <button class="dl-pdf-go" type="button" disabled>압축하기</button>
      </div>
    </div>`;
  document.body.appendChild(ov);
  ov.querySelector(".dl-pdf-x").addEventListener("click", () => ov.remove());
  ov.addEventListener("click", (e) => { if (e.target === ov) ov.remove(); });
  ov.querySelectorAll(".dl-q").forEach(b => b.addEventListener("click", () => {
    _zipQ = b.dataset.q;
    ov.querySelectorAll(".dl-q").forEach(x => x.classList.toggle("on", x.dataset.q === _zipQ));
  }));
  ov.querySelector(".dl-pdf-go").addEventListener("click", _doCompress);
  _renderZipList();
}

function _renderZipList() {
  const listEl = document.querySelector("#dl-pdf .dl-pdf-list");
  if (!listEl) return;
  const pdfs = _pdfItems();
  listEl.innerHTML = pdfs.map(it => `
      <div class="dl-pdf-row${String(it.id) === String(_zipSel) ? " on" : ""}" data-id="${it.id}">
        <span class="dl-pdf-ord">${String(it.id) === String(_zipSel) ? "●" : "○"}</span>
        <span class="dl-pdf-name" title="${_esc(it.filename)}">${_esc(it.filename)}</span>
        <span class="dl-pdf-size">${_fmtBytes(it.size)}</span>
      </div>`).join("") || `<div class="dl-pdf-empty">PDF가 없어요.</div>`;
  listEl.querySelectorAll(".dl-pdf-row").forEach(row => {
    row.addEventListener("click", () => {
      _zipSel = (String(_zipSel) === row.dataset.id) ? null : row.dataset.id;   // 단일 토글
      _renderZipList();
    });
  });
  const sel = _items.find(x => String(x.id) === String(_zipSel));
  const cnt = document.querySelector("#dl-pdf .dl-pdf-count");
  if (cnt) cnt.textContent = sel ? `${sel.filename}` : "PDF를 고르세요";
  const go = document.querySelector("#dl-pdf .dl-pdf-go");
  if (go) go.disabled = !_zipSel;
}

async function _doCompress() {
  const go = document.querySelector("#dl-pdf .dl-pdf-go");
  const it = _items.find(x => String(x.id) === String(_zipSel));
  if (!go || !it) return;
  go.disabled = true; go.textContent = "압축 중…";
  try {
    const url = apiClient.getVideoUrl(_state.get("token"), _state.get("key"), it.path);
    const resp = await fetch(url, { cache: "no-store" });
    if (!resp.ok) throw new Error("fetch " + resp.status);
    const buf = await resp.arrayBuffer();
    const origSize = buf.byteLength;
    const { compressPdf, COMPRESS_PRESETS } = await import("../vendor/pdflib/pdf-tools.js");
    const preset = COMPRESS_PRESETS[_zipQ] || COMPRESS_PRESETS.mid;
    const out = await compressPdf(buf, {
      scale: preset.scale, quality: preset.quality,
      onProgress: (i, n) => { if (go) go.textContent = `압축 중… ${i}/${n}`; },
    });
    const newSize = out.byteLength;
    // 효과 없음(글자 PDF) — 오히려 커지면 원본 유지 안내.
    if (newSize >= origSize * 0.95) {
      document.getElementById("dl-pdf")?.remove();
      _toast(`별로 안 줄어요 (${_fmtBytes(origSize)}→${_fmtBytes(newSize)}) — 글자 위주 PDF라 효과가 적어요`);
      return;
    }
    const baseName = (it.filename || "문서.pdf").replace(/\.pdf$/i, "") + "_catchbox.pdf";
    const fd = new FormData();
    fd.append("file", new Blob([out], { type: "application/pdf" }), baseName);
    fd.append("filename", baseName);
    fd.append("near_id", String(it.id));   // 🔴 원본 PDF 폴더에 저장 → 바로 문서 목록에 뜸(NEW)
    const r = await fetch("/api/main/save-upload", { method: "POST", body: fd });
    const j = await r.json();
    document.getElementById("dl-pdf")?.remove();
    const pct = Math.round((1 - newSize / origSize) * 100);
    _toast(j && j.ok
      ? `압축 완료 · ${_fmtBytes(origSize)} → ${_fmtBytes(newSize)} (${pct}%↓)`
      : "압축 실패");
    if (j && j.ok) _reloadDocs();   // 재스캔→목록 새로고침(압축본 즉시 표시)
  } catch (err) {
    console.warn("[doclist] pdf compress failed", err);
    go.disabled = false; go.textContent = "압축하기";
    _toast("압축 실패 — PDF가 손상됐거나 암호가 걸렸을 수 있어요");
  }
}

// 🆕 2026-06-22 PDF → JPG 변환 — 각 페이지를 JPEG 래스터 → _원본 PDF와 같은 폴더_ 저장(near_id →
//   문서/사진 목록에 즉시 NEW). 1페이지=1장, 여러 페이지면 _p1,_p2…. (네이버 'PDFJPG변환' PC 22.4k)
//   반환 = 저장된 장수(0=실패). btn 있으면 진행률 표시.
async function _pdfToJpgConvert(item, btn) {
  if (!item || !item.id) return 0;
  const orig = btn ? btn.innerHTML : "";
  const busy = (t) => { if (btn) { btn.disabled = true; btn.innerHTML = t; } };
  busy("변환 중…");
  try {
    const url = apiClient.getVideoUrl(_state.get("token"), _state.get("key"), item.path);
    const resp = await fetch(url, { cache: "no-store" });
    if (!resp.ok) throw new Error("fetch " + resp.status);
    const buf = await resp.arrayBuffer();
    const { pdfToJpegs } = await import("../vendor/pdflib/pdf-tools.js");
    const pages = await pdfToJpegs(buf, { scale: 2.0, quality: 0.92,
      onProgress: (i, n) => busy(`변환 중… ${i}/${n}`) });
    if (!pages.length) throw new Error("no pages");
    const base = (item.filename || "문서.pdf").replace(/\.pdf$/i, "");
    const multi = pages.length > 1;
    const pad = String(pages.length).length;   // 페이지 번호 0-패딩(정렬용): 01,02…
    let saved = 0, folder = null;
    for (const pg of pages) {
      const name = multi ? `${base}_${String(pg.page).padStart(pad, "0")}.jpg` : `${base}.jpg`;
      const fd = new FormData();
      fd.append("file", pg.blob, name);
      fd.append("filename", name);
      fd.append("near_id", String(item.id));   // 원본 PDF 폴더 기준
      fd.append("subdir", base);                // 🆕 파일명 폴더에 모아 저장
      try {
        const r = await fetch("/api/main/save-upload", { method: "POST", body: fd });
        const j = await r.json();
        if (j && j.ok) { saved++; if (!folder && j.dir) folder = j.dir; }
      } catch (_) {}
      if (btn) busy(`저장 중… ${saved}/${pages.length}`);
    }
    // 🆕 완료 피드백 = _폴더 열기_(가장 확실) + 토스트. (변환 끝나도 반응 없어 답답하던 것 해소)
    if (saved && folder) {
      try {
        await fetch("/api/main/open-folder", {
          method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ path: folder }),
        });
      } catch (_) {}
    }
    _toast(saved ? `JPG ${saved}장 저장 완료 · '${base}' 폴더를 열었어요` : "변환 실패");
    if (saved) _reloadDocs();
    return saved;
  } catch (err) {
    console.warn("[doclist] pdf→jpg failed", err);
    _toast("JPG 변환 실패 — PDF가 손상됐거나 암호가 걸렸을 수 있어요");
    return 0;
  } finally {
    if (btn) { btn.disabled = false; btn.innerHTML = orig; }
  }
}

// 🆕 PDF → JPG 변환 — 드롭다운/문서메뉴용 PDF 선택 다이얼로그(압축 패턴 재사용, 단일 선택).
function _openPdfToJpg(presetId) {
  document.getElementById("dl-pdf")?.remove();
  let sel = presetId ? String(presetId) : null;
  const ov = document.createElement("div");
  ov.className = "dl-pdf"; ov.id = "dl-pdf";
  ov.innerHTML = `
    <div class="dl-pdf-card">
      <div class="dl-pdf-head"><span class="dl-pdf-title">🖼 PDF → JPG 변환</span><button class="dl-pdf-x" type="button" aria-label="닫기">✕</button></div>
      <div class="dl-pdf-sub">JPG 이미지로 바꿀 PDF를 고르세요. <b>페이지마다 JPG 1장</b>으로 저장돼요.<br>저장 위치 = <b>원본 PDF와 같은 폴더</b>.</div>
      <div class="dl-pdf-list"></div>
      <div class="dl-pdf-foot"><span class="dl-pdf-count">PDF를 고르세요</span><button class="dl-pdf-go" type="button" disabled>JPG로 변환</button></div>
    </div>`;
  document.body.appendChild(ov);
  ov.querySelector(".dl-pdf-x").addEventListener("click", () => ov.remove());
  ov.addEventListener("click", (e) => { if (e.target === ov) ov.remove(); });
  const listEl = ov.querySelector(".dl-pdf-list");
  const go = ov.querySelector(".dl-pdf-go");
  const cnt = ov.querySelector(".dl-pdf-count");
  const render = () => {
    const pdfs = _pdfItems();
    listEl.innerHTML = pdfs.map(it => `
        <div class="dl-pdf-row${String(it.id) === String(sel) ? " on" : ""}" data-id="${it.id}">
          <span class="dl-pdf-ord">${String(it.id) === String(sel) ? "●" : "○"}</span>
          <span class="dl-pdf-name" title="${_esc(it.filename)}">${_esc(it.filename)}</span>
          <span class="dl-pdf-size">${_fmtBytes(it.size)}</span>
        </div>`).join("") || `<div class="dl-pdf-empty">PDF가 없어요.</div>`;
    listEl.querySelectorAll(".dl-pdf-row").forEach(row => row.addEventListener("click", () => {
      sel = (String(sel) === row.dataset.id) ? null : row.dataset.id; render();
    }));
    const s = _items.find(x => String(x.id) === String(sel));
    if (cnt) cnt.textContent = s ? s.filename : "PDF를 고르세요";
    if (go) go.disabled = !sel;
  };
  go.addEventListener("click", async () => {
    const it = _items.find(x => String(x.id) === String(sel));
    if (!it) return;
    const n = await _pdfToJpgConvert(it, go);
    if (n) ov.remove();   // 성공 시 닫기(실패면 유지 → 재시도)
  });
  render();
}

// 🆕 2026-06-22 JPG → PDF 만들기 — 이미지 여러 장을 골라 1개 PDF로(검색량 22.5k). 고른 순서=페이지 순서.
//   소스가 PDF가 아니라 _이미지 파일_ 이므로 OS 파일선택(여러 장) → 합쳐 PDF → Downloads 저장 + 폴더 열기.
function _openJpgToPdf() {
  document.getElementById("dl-pdf")?.remove();
  let files = [];
  const ov = document.createElement("div");
  ov.className = "dl-pdf"; ov.id = "dl-pdf";
  ov.innerHTML = `
    <div class="dl-pdf-card">
      <div class="dl-pdf-head"><span class="dl-pdf-title">🖼 JPG → PDF 만들기</span><button class="dl-pdf-x" type="button" aria-label="닫기">✕</button></div>
      <div class="dl-pdf-sub">이미지(JPG·PNG)를 골라 <b>한 개의 PDF</b>로 합쳐요. <b>고른 순서</b>대로 페이지가 돼요.</div>
      <div class="dl-pdf-list"><div class="dl-pdf-empty">아래 ‘＋ 이미지 고르기’로 사진을 고르세요.</div></div>
      <div class="dl-pdf-q"><button class="dl-q on dl-jpg-pick" type="button">＋ 이미지 고르기</button></div>
      <div class="dl-pdf-foot"><span class="dl-pdf-count">이미지를 고르세요</span><button class="dl-pdf-go" type="button" disabled>PDF 만들기</button></div>
    </div>
    <input class="dl-jpg-input" type="file" accept="image/jpeg,image/png,image/*" multiple style="display:none">`;
  document.body.appendChild(ov);
  ov.querySelector(".dl-pdf-x").addEventListener("click", () => ov.remove());
  ov.addEventListener("click", (e) => { if (e.target === ov) ov.remove(); });
  const input = ov.querySelector(".dl-jpg-input");
  const listEl = ov.querySelector(".dl-pdf-list");
  const go = ov.querySelector(".dl-pdf-go");
  const cnt = ov.querySelector(".dl-pdf-count");
  const render = () => {
    listEl.innerHTML = files.length ? files.map((f, i) => `
        <div class="dl-pdf-row" data-i="${i}">
          <span class="dl-pdf-ord">${i + 1}</span>
          <span class="dl-pdf-name" title="${_esc(f.name)}">${_esc(f.name)}</span>
          <span class="dl-pdf-size">${_fmtBytes(f.size)}</span>
          <span class="dl-jpg-del" data-i="${i}" title="빼기" style="cursor:pointer;padding:0 8px;opacity:.6">✕</span>
        </div>`).join("") : `<div class="dl-pdf-empty">아래 ‘＋ 이미지 고르기’로 사진을 고르세요.</div>`;
    listEl.querySelectorAll(".dl-jpg-del").forEach(x => x.addEventListener("click", (e) => {
      e.stopPropagation(); files.splice(Number(x.dataset.i), 1); render();
    }));
    if (cnt) cnt.textContent = files.length ? `${files.length}장 → PDF 1개` : "이미지를 고르세요";
    if (go) go.disabled = !files.length;
  };
  ov.querySelector(".dl-jpg-pick").addEventListener("click", () => input.click());
  input.addEventListener("change", () => {
    const add = Array.from(input.files || []).filter(f => /^image\//.test(f.type) || /\.(jpe?g|png|webp|gif|bmp)$/i.test(f.name));
    files = files.concat(add); input.value = ""; render();
  });
  go.addEventListener("click", async () => { if (files.length && await _jpgToPdfMake(files, go)) ov.remove(); });
  render();
}

// File(이미지) → JPEG/PNG bytes (지원 외 포맷은 캔버스로 JPEG 변환). 반환 {bytes, type} 또는 null.
async function _imgFileToBytes(file) {
  const isJpg = /jpe?g$/i.test(file.type) || /\.jpe?g$/i.test(file.name);
  const isPng = /png$/i.test(file.type) || /\.png$/i.test(file.name);
  try {
    if (isJpg) return { bytes: new Uint8Array(await file.arrayBuffer()), type: "jpg" };
    if (isPng) return { bytes: new Uint8Array(await file.arrayBuffer()), type: "png" };
    // webp/gif/bmp 등 → 캔버스로 JPEG 변환(흰 배경)
    const url = URL.createObjectURL(file);
    const img = await new Promise((res, rej) => { const im = new Image(); im.onload = () => res(im); im.onerror = rej; im.src = url; });
    const canvas = document.createElement("canvas");
    canvas.width = img.naturalWidth || img.width; canvas.height = img.naturalHeight || img.height;
    const ctx = canvas.getContext("2d");
    ctx.fillStyle = "#fff"; ctx.fillRect(0, 0, canvas.width, canvas.height);
    ctx.drawImage(img, 0, 0);
    URL.revokeObjectURL(url);
    const blob = await new Promise((r) => canvas.toBlob(r, "image/jpeg", 0.92));
    canvas.width = canvas.height = 0;
    return blob ? { bytes: new Uint8Array(await blob.arrayBuffer()), type: "jpg" } : null;
  } catch (_) { return null; }
}

async function _jpgToPdfMake(files, btn) {
  const orig = btn ? btn.innerHTML : "";
  const busy = (t) => { if (btn) { btn.disabled = true; btn.innerHTML = t; } };
  busy("준비 중…");
  try {
    const images = [];
    for (let i = 0; i < files.length; i++) {
      busy(`이미지 처리… ${i + 1}/${files.length}`);
      const im = await _imgFileToBytes(files[i]);
      if (im) images.push(im);
    }
    if (!images.length) throw new Error("no images");
    busy("PDF 만드는 중…");
    const { imagesToPdf } = await import("../vendor/pdflib/pdf-tools.js");
    const out = await imagesToPdf(images, { onProgress: (i, n) => busy(`PDF… ${i}/${n}`) });
    const name = `이미지_${images.length}장.pdf`;
    const fd = new FormData();
    fd.append("file", new Blob([out], { type: "application/pdf" }), name);
    fd.append("filename", name);
    const r = await fetch("/api/main/save-upload", { method: "POST", body: fd });
    const j = await r.json();
    if (j && j.ok && j.dir) {
      try { await fetch("/api/main/open-folder", { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ path: j.dir }) }); } catch (_) {}
    }
    _toast(j && j.ok ? `PDF 완성 · 이미지 ${images.length}장 → ${j.name} (폴더 열림)` : "PDF 만들기 실패");
    return j && j.ok ? images.length : 0;
  } catch (err) {
    console.warn("[doclist] jpg→pdf failed", err);
    _toast("PDF 만들기 실패 — 이미지를 다시 확인해주세요");
    return 0;
  } finally {
    if (btn) { btn.disabled = false; btn.innerHTML = orig; }
  }
}

// 🆕 PDF 도구 드롭다운 — 헤더 버튼 아래 메뉴(합치기/압축/나누기/회전).
function _openPdfMenu(anchorEl) {
  document.getElementById("dl-pdfmenu")?.remove();
  const pdfN = _pdfItems().length;
  const menu = document.createElement("div");
  menu.id = "dl-pdfmenu";
  menu.className = "fs-more-menu";
  menu.innerHTML =
    (pdfN >= 2 ? `<button class="fs-more-item" type="button" data-t="merge">🔗&nbsp; PDF 합치기</button>` : "") +
    `<button class="fs-more-item" type="button" data-t="tojpg">🖼&nbsp; PDF → JPG 변환</button>` +
    `<button class="fs-more-item" type="button" data-t="img2pdf">🖼&nbsp; JPG → PDF 만들기</button>` +
    `<button class="fs-more-item" type="button" data-t="compress">🗜&nbsp; PDF 압축 (용량 줄이기)</button>` +
    `<button class="fs-more-item" type="button" data-t="split">✂️&nbsp; PDF 나누기 (페이지 추출)</button>` +
    `<button class="fs-more-item" type="button" data-t="rotate">🔄&nbsp; PDF 회전</button>`;
  document.body.appendChild(menu);
  const r = anchorEl.getBoundingClientRect();
  menu.style.position = "fixed";
  menu.style.top = `${Math.min(r.bottom + 6, window.innerHeight - 200)}px`;
  menu.style.left = `${Math.max(8, r.left)}px`;
  const open = { tojpg: _openPdfToJpg, img2pdf: _openJpgToPdf, merge: _openPdfMerge, compress: _openPdfCompress, split: _openPdfSplit, rotate: _openPdfRotate };
  menu.querySelectorAll(".fs-more-item").forEach(b => b.addEventListener("click", () => {
    menu.remove(); (open[b.dataset.t] || (() => {}))();
  }));
  setTimeout(() => {
    const close = (e) => { if (!menu.contains(e.target)) { menu.remove(); document.removeEventListener("mousedown", close, true); } };
    document.addEventListener("mousedown", close, true);
  }, 0);
}

// 🆕 PDF 나누기 — 단일 PDF + 페이지 범위 추출(extractPages). 결과는 원본 폴더 저장.
async function _openPdfSplit(presetId) {
  document.getElementById("dl-pdf")?.remove();
  let sel = presetId ? String(presetId) : null, range = "";
  const ov = document.createElement("div");
  ov.className = "dl-pdf"; ov.id = "dl-pdf";
  ov.innerHTML = `
    <div class="dl-pdf-card">
      <div class="dl-pdf-head"><span class="dl-pdf-title">✂️ PDF 나누기</span><button class="dl-pdf-x" type="button">✕</button></div>
      <div class="dl-pdf-sub">PDF를 고르고 <b>빼낼 페이지</b>를 적으세요. 예: <b>1-3, 5, 8-10</b></div>
      <div class="dl-pdf-list"></div>
      <div class="dl-pdf-q">페이지 <input class="dl-pdf-range" type="text" placeholder="예: 1-3, 5" value=""></div>
      <div class="dl-pdf-foot"><span class="dl-pdf-count">PDF를 고르세요</span><button class="dl-pdf-go" type="button" disabled>나누기</button></div>
    </div>`;
  document.body.appendChild(ov);
  ov.querySelector(".dl-pdf-x").addEventListener("click", () => ov.remove());
  ov.addEventListener("click", (e) => { if (e.target === ov) ov.remove(); });
  const rangeEl = ov.querySelector(".dl-pdf-range");
  const refresh = () => {
    const listEl = ov.querySelector(".dl-pdf-list");
    listEl.innerHTML = _pdfItems().map(it => `
      <div class="dl-pdf-row${String(it.id) === String(sel) ? " on" : ""}" data-id="${it.id}">
        <span class="dl-pdf-ord">${String(it.id) === String(sel) ? "●" : "○"}</span>
        <span class="dl-pdf-name" title="${_esc(it.filename)}">${_esc(it.filename)}</span>
        <span class="dl-pdf-size">${_fmtBytes(it.size)}</span>
      </div>`).join("") || `<div class="dl-pdf-empty">PDF가 없어요.</div>`;
    listEl.querySelectorAll(".dl-pdf-row").forEach(row => row.addEventListener("click", () => {
      sel = (String(sel) === row.dataset.id) ? null : row.dataset.id; refresh();
    }));
    const it = _items.find(x => String(x.id) === String(sel));
    ov.querySelector(".dl-pdf-count").textContent = it ? it.filename : "PDF를 고르세요";
    ov.querySelector(".dl-pdf-go").disabled = !(sel && rangeEl.value.trim());
  };
  rangeEl.addEventListener("input", refresh);
  ov.querySelector(".dl-pdf-go").addEventListener("click", () => _doSplit(sel, rangeEl.value));
  refresh();
}

async function _doSplit(id, rangeStr) {
  const go = document.querySelector("#dl-pdf .dl-pdf-go");
  const it = _items.find(x => String(x.id) === String(id));
  if (!go || !it) return;
  go.disabled = true; go.textContent = "나누는 중…";
  try {
    const url = apiClient.getVideoUrl(_state.get("token"), _state.get("key"), it.path);
    const buf = await (await fetch(url, { cache: "no-store" })).arrayBuffer();
    const { extractPages, parsePageRanges, pdfPageCount } = await import("../vendor/pdflib/pdf-tools.js");
    const max = await pdfPageCount(buf);
    const pages = parsePageRanges(rangeStr, max);
    if (!pages.length) { go.disabled = false; go.textContent = "나누기"; _toast(`1~${max} 사이 페이지를 적어주세요`); return; }
    const out = await extractPages(buf, pages);
    const outName = (it.filename || "문서.pdf").replace(/\.pdf$/i, "") + "_catchbox.pdf";
    const fd = new FormData();
    fd.append("file", new Blob([out], { type: "application/pdf" }), outName);
    fd.append("filename", outName);
    fd.append("near_id", String(it.id));
    const j = await (await fetch("/api/main/save-upload", { method: "POST", body: fd })).json();
    document.getElementById("dl-pdf")?.remove();
    _toast(j && j.ok ? `${pages.length}쪽 빼냈어요 · ${j.name}` : "나누기 실패");
    if (j && j.ok) _reloadDocs();
  } catch (err) {
    console.warn("[doclist] pdf split failed", err);
    go.disabled = false; go.textContent = "나누기";
    _toast("나누기 실패 — PDF가 손상됐을 수 있어요");
  }
}

// 🆕 PDF 회전 — 단일 PDF 전체 페이지 회전. 결과는 원본 폴더 저장.
async function _openPdfRotate(presetId) {
  document.getElementById("dl-pdf")?.remove();
  let sel = presetId ? String(presetId) : null, deg = 90;
  const ov = document.createElement("div");
  ov.className = "dl-pdf"; ov.id = "dl-pdf";
  ov.innerHTML = `
    <div class="dl-pdf-card">
      <div class="dl-pdf-head"><span class="dl-pdf-title">🔄 PDF 회전</span><button class="dl-pdf-x" type="button">✕</button></div>
      <div class="dl-pdf-sub">PDF를 고르고 회전 각도를 선택하세요(모든 페이지).</div>
      <div class="dl-pdf-list"></div>
      <div class="dl-pdf-q">방향
        <button class="dl-q on" data-d="90" type="button">↻ 90°</button>
        <button class="dl-q" data-d="180" type="button">180°</button>
        <button class="dl-q" data-d="270" type="button">↺ 270°</button>
      </div>
      <div class="dl-pdf-foot"><span class="dl-pdf-count">PDF를 고르세요</span><button class="dl-pdf-go" type="button" disabled>회전</button></div>
    </div>`;
  document.body.appendChild(ov);
  ov.querySelector(".dl-pdf-x").addEventListener("click", () => ov.remove());
  ov.addEventListener("click", (e) => { if (e.target === ov) ov.remove(); });
  ov.querySelectorAll(".dl-q").forEach(b => b.addEventListener("click", () => {
    deg = parseInt(b.dataset.d, 10);
    ov.querySelectorAll(".dl-q").forEach(x => x.classList.toggle("on", x === b));
  }));
  const refresh = () => {
    const listEl = ov.querySelector(".dl-pdf-list");
    listEl.innerHTML = _pdfItems().map(it => `
      <div class="dl-pdf-row${String(it.id) === String(sel) ? " on" : ""}" data-id="${it.id}">
        <span class="dl-pdf-ord">${String(it.id) === String(sel) ? "●" : "○"}</span>
        <span class="dl-pdf-name" title="${_esc(it.filename)}">${_esc(it.filename)}</span>
        <span class="dl-pdf-size">${_fmtBytes(it.size)}</span>
      </div>`).join("") || `<div class="dl-pdf-empty">PDF가 없어요.</div>`;
    listEl.querySelectorAll(".dl-pdf-row").forEach(row => row.addEventListener("click", () => {
      sel = (String(sel) === row.dataset.id) ? null : row.dataset.id; refresh();
    }));
    const it = _items.find(x => String(x.id) === String(sel));
    ov.querySelector(".dl-pdf-count").textContent = it ? it.filename : "PDF를 고르세요";
    ov.querySelector(".dl-pdf-go").disabled = !sel;
  };
  ov.querySelector(".dl-pdf-go").addEventListener("click", () => _doRotate(sel, deg));
  refresh();
}

async function _doRotate(id, deg) {
  const go = document.querySelector("#dl-pdf .dl-pdf-go");
  const it = _items.find(x => String(x.id) === String(id));
  if (!go || !it) return;
  go.disabled = true; go.textContent = "회전 중…";
  try {
    const url = apiClient.getVideoUrl(_state.get("token"), _state.get("key"), it.path);
    const buf = await (await fetch(url, { cache: "no-store" })).arrayBuffer();
    const { rotatePdf } = await import("../vendor/pdflib/pdf-tools.js");
    const out = await rotatePdf(buf, deg);
    const outName = (it.filename || "문서.pdf").replace(/\.pdf$/i, "") + "_catchbox.pdf";
    const fd = new FormData();
    fd.append("file", new Blob([out], { type: "application/pdf" }), outName);
    fd.append("filename", outName);
    fd.append("near_id", String(it.id));
    const j = await (await fetch("/api/main/save-upload", { method: "POST", body: fd })).json();
    document.getElementById("dl-pdf")?.remove();
    _toast(j && j.ok ? `${deg}° 회전했어요 · ${j.name}` : "회전 실패");
    if (j && j.ok) _reloadDocs();
  } catch (err) {
    console.warn("[doclist] pdf rotate failed", err);
    go.disabled = false; go.textContent = "회전";
    _toast("회전 실패 — PDF가 손상됐을 수 있어요");
  }
}

// ⋯ 더보기: 다운로드 / 원본 위치 열기
function _openMore(item, anchorEl) {
  document.getElementById("dl-more-menu")?.remove();
  if (!item) return;
  const menu = document.createElement("div");
  menu.id = "dl-more-menu";
  menu.className = "fs-more-menu";   // 풀스크린 더보기 메뉴 스타일 재사용
  const revealItem = apiClient.revealOriginal
    ? `<button class="fs-more-item" type="button" data-m="reveal">📂&nbsp; 원본 위치 열기</button>` : "";
  menu.innerHTML =
    `<button class="fs-more-item" type="button" data-m="download">⬇&nbsp; 다운로드 폴더에 저장</button>` + revealItem;
  document.body.appendChild(menu);
  // 위치 — 버튼 근처
  const r = anchorEl.getBoundingClientRect();
  menu.style.position = "fixed";
  menu.style.top = `${Math.min(r.bottom + 4, window.innerHeight - 100)}px`;
  menu.style.right = `${Math.max(8, window.innerWidth - r.right)}px`;

  menu.querySelector('[data-m="download"]').addEventListener("click", async () => {
    menu.remove();
    if (apiClient.downloadToDownloads) {
      try { const r = await apiClient.downloadToDownloads(item.id); _toast(r && r.ok ? `다운로드 폴더에 저장됨 · ${r.name}` : "다운로드 실패"); }
      catch (e) { _toast("다운로드 실패"); }
    }
  });
  menu.querySelector('[data-m="reveal"]')?.addEventListener("click", async () => {
    menu.remove();
    try { const r = await apiClient.revealOriginal(item.id); if (!r || !r.ok) _toast("원본 위치를 열 수 없어요"); }
    catch (e) { /* noop */ }
  });
  setTimeout(() => {
    const close = (e) => { if (!menu.contains(e.target)) { menu.remove(); document.removeEventListener("mousedown", close, true); } };
    document.addEventListener("mousedown", close, true);
  }, 0);
}

export const docListView = {
  // 🔗 2026-06-18 파일연결/드롭 — 문서/음악을 _현재 뷰와 무관하게_ 오버레이로 엶.
  //   뷰어들이 _state(token/key)에 의존하므로 미마운트면 전달받은 state 로 채움(로컬=null OK).
  openItem(item, state) {
    if (!_state && state) _state = state;
    try { _activate(item, item && item.type ? item.type : "doc"); } catch (e) { console.warn("[doclist] openItem", e); }
  },
  async mount(container, state) {
    const myGen = ++_gen;
    _container = container;
    _state = state;
    _items = []; _page = 1; _hasMore = true; _loading = false; _chip = "all"; _q = "";
    // 🔴 2026-06-18 로드 동안은 라우터 스피너 유지(빈 셸 '문서가 없어요' 깜빡임 방지). 로드 후 1회 렌더.
    //   문서는 _전부_ 로드(인피니트 스크롤 X) — 칩·검색이 전체 대상으로 즉시 동작.
    await _ensureAllLoaded();
    if (myGen !== _gen) return;   // 그 사이 재마운트/언마운트 → stale 폐기(빈화면 방지)
    // 🔴 칸5-S-4: 전역 0개면 히어로(온보딩)로 — 음악/문서도 dead-end 방지. 분류만 비면 기존 메시지.
    if ((_items || []).length === 0) {
      let total = 0;
      try { const m = await apiClient.getMeta(); total = m.total || 0; } catch (_) {}
      if (myGen !== _gen) return;
      if (total === 0) {
        const { viewRouter } = await import("../core/view-router.js");
        await viewRouter.switch("import", { empty: true });
        return;
      }
    }
    if (myGen !== _gen) return;
    _render();                 // 🔴 전체 로드 후 _툴바 포함_ 재렌더 — PDF 합치기/압축 버튼은
                               //   _items 의 PDF 개수로 노출되므로(로드 전엔 0개) 여기서 다시 그려야 보임.
  },
  unmount() {
    _gen++;                    // 🔴 in-flight mount 폐기(빈화면 방지)
    if (_scrollHandler) { window.removeEventListener("scroll", _scrollHandler); _scrollHandler = null; }
    if (_audio) { try { _audio.pause(); } catch (_) {} _audio.src = ""; _audio = null; }
    _playingId = null;
    _hideDocOverlay();   // 🆕 2026-06-21 다른 메뉴로 가도 열어둔 문서 탭은 _보존_(숨김만). 다시 문서 열면 복원.
    document.getElementById("dl-more-menu")?.remove();
    document.getElementById("dl-pdf")?.remove();
    if (_container) { _container.innerHTML = ""; _container = null; }
    _state = null; _items = [];
  },
};
