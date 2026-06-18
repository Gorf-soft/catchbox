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
let _sortDir = "desc";   // desc(최신/큰/역순) | asc
let _scrollHandler = null;
let _audio = null;       // 공유 <audio> (음악 미리듣기)
let _playingId = null;
let _onPvKey = null;     // 미리보기 Esc 핸들러

// 브라우저(Chromium)가 직접 열 수 있는 텍스트류 → 인앱 미리보기 (PDF 는 별도 처리)
const TEXT_EXTS = new Set(["txt", "md", "csv", "log", "json", "xml", "ini", "srt", "vtt", "ass", "yml", "yaml"]);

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
  return `
    <div class="dl-row${playing ? " is-playing" : ""}" data-id="${it.id}" data-type="${_esc(it.type)}">
      <span class="dl-badge">${_esc(badge)}</span>
      <span class="dl-name" title="${_esc(it.filename)}">
        <span class="dl-fname">${_esc(it.filename)}</span>
        ${it.folder ? `<span class="dl-folder">📂 ${_esc(it.folder)}</span>` : ""}
      </span>
      <span class="dl-date">${_fmtDate(it.takenAt || it.addedAt)}</span>
      <span class="dl-size">${_fmtBytes(it.size)}</span>
      <button class="dl-cart${shareCart.has(it.id) ? " in" : ""}" data-act="cart" aria-label="담기" title="공유박스에 담기 (전달)">${shareCart.has(it.id) ? CHECK_SVG : FWD_SVG}</button>
      <button class="dl-more" data-act="more" aria-label="더보기">⋯</button>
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
  const dirTitle = _sortDir === "desc" ? "내림차순" : "오름차순";
  const sortCtl = `
    <div class="dl-sort">
      <select class="dl-sort-key" aria-label="정렬 기준">
        <option value="date"${_sortKey === "date" ? " selected" : ""}>수정 날짜</option>
        <option value="name"${_sortKey === "name" ? " selected" : ""}>이름</option>
        <option value="size"${_sortKey === "size" ? " selected" : ""}>크기</option>
        <option value="type"${_sortKey === "type" ? " selected" : ""}>종류</option>
      </select>
      <button class="dl-sort-dir" type="button" aria-label="정렬 방향" title="${dirTitle}">${_sortDir === "desc" ? "↓" : "↑"}</button>
    </div>`;
  _container.innerHTML = `
    <div class="dl-view">
      <div class="dl-toolbar">
        ${chips || "<span></span>"}
        ${search}
        ${sortCtl}
      </div>
      <div class="dl-list"></div>
      <div class="dl-more-hint" hidden>아래로 스크롤하면 더 불러와요…</div>
    </div>`;
  _bindShell();
  _renderList();
}

// .dl-list 만 갱신 (검색·칩·정렬·스크롤 시) — 검색창 포커스 안 잃음.
function _renderList() {
  const listEl = _container && _container.querySelector(".dl-list");
  if (!listEl) return;
  const audioMode = _isAudioMode();
  const rows = _sorted(_filtered()).map(_rowHtml).join("");
  const empty = `<div class="dl-empty">${_q.trim() ? "검색 결과가 없어요." : (audioMode ? "음악이 없어요." : "문서가 없어요.")}</div>`;
  listEl.innerHTML = rows || empty;
  const hint = _container.querySelector(".dl-more-hint");
  if (hint) hint.hidden = !(_hasMore && !_q.trim());   // 검색 중엔 전체 로드됨 → 힌트 숨김
  _bindRows();
}

// 검색 시 _전체_ 페이지 로드 보장 (음악처럼 전부 대상으로 검색). _items 무진전이면 중단(안전).
async function _ensureAllLoaded() {
  while (_hasMore) {
    const before = _items.length;
    await _loadMore();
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
  if (keySel) keySel.addEventListener("change", () => { _sortKey = keySel.value; _renderList(); });
  const dirBtn = _container.querySelector(".dl-sort-dir");
  if (dirBtn) dirBtn.addEventListener("click", () => {
    _sortDir = _sortDir === "desc" ? "asc" : "desc";
    dirBtn.textContent = _sortDir === "desc" ? "↓" : "↑";
    dirBtn.title = _sortDir === "desc" ? "내림차순" : "오름차순";
    _renderList();
  });
  const search = _container.querySelector(".dl-search");
  if (search) search.addEventListener("input", async (e) => {
    _q = e.target.value;
    if (_q.trim() && _hasMore) await _ensureAllLoaded();   // 검색=전체 대상
    _renderList();
  });
  // 스크롤 더보기 (검색 중 아닐 때만)
  if (_scrollHandler) window.removeEventListener("scroll", _scrollHandler);
  _scrollHandler = () => {
    if (!_hasMore || _loading || _q.trim()) return;
    const nearBottom = window.innerHeight + window.scrollY >= document.body.scrollHeight - 600;
    if (nearBottom) _loadMore().then(() => _renderList());
  };
  window.addEventListener("scroll", _scrollHandler, { passive: true });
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

// PDF·텍스트 인앱 미리보기 오버레이 (Chromium 내장 뷰어 — 외부앱 X).
//   src = /main/stream (raw inline). 게스트 모드도 같은 stream URL 로 동작.
function _openPreview(item) {
  _closePreview();
  const url = apiClient.getVideoUrl(_state.get("token"), _state.get("key"), item.path);
  const ov = document.createElement("div");
  ov.className = "dl-pv";
  ov.id = "dl-pv";
  ov.innerHTML = `
    <div class="dl-pv-bar">
      <button class="dl-pv-close" type="button" aria-label="닫기">←</button>
      <span class="dl-pv-name">${_esc(item.filename)}</span>
      <button class="dl-pv-dl" type="button" aria-label="다운로드">⬇</button>
    </div>
    <iframe class="dl-pv-frame" src="${_esc(url)}" title="${_esc(item.filename)}"></iframe>`;
  document.body.appendChild(ov);
  ov.querySelector(".dl-pv-close").addEventListener("click", _closePreview);
  ov.querySelector(".dl-pv-dl").addEventListener("click", async () => {
    if (apiClient.downloadToDownloads) {
      try { const r = await apiClient.downloadToDownloads(item.id); _toast(r && r.ok ? `다운로드 폴더에 저장됨 · ${r.name}` : "다운로드 실패"); }
      catch (_) { _toast("다운로드 실패"); }
    }
  });
  ov.addEventListener("click", (e) => { if (e.target === ov) _closePreview(); });  // 배경 클릭 닫기
  _onPvKey = (e) => { if (e.key === "Escape") _closePreview(); };
  window.addEventListener("keydown", _onPvKey);
}
function _closePreview() {
  if (_onPvKey) { window.removeEventListener("keydown", _onPvKey); _onPvKey = null; }
  document.getElementById("dl-pv")?.remove();
}

// 🔴 2026-06-18: 텍스트 인앱 미리보기 — iframe 대신 직접 fetch → <pre> 렌더. 한글 txt 가 cp949/euc-kr
//   인 경우가 많아 UTF-8 디코드 실패 시 euc-kr 로 폴백(둘 다 Chromium 내장). 빈 화면/모지바케 방지.
async function _openTextPreview(item) {
  _closePreview();
  const url = apiClient.getVideoUrl(_state.get("token"), _state.get("key"), item.path);
  const ov = document.createElement("div");
  ov.className = "dl-pv";
  ov.id = "dl-pv";
  ov.innerHTML = `
    <div class="dl-pv-bar">
      <button class="dl-pv-close" type="button" aria-label="닫기">←</button>
      <span class="dl-pv-name">${_esc(item.filename)}</span>
      <button class="dl-pv-dl" type="button" aria-label="다운로드">⬇</button>
    </div>
    <pre class="dl-pv-text">불러오는 중…</pre>`;
  document.body.appendChild(ov);
  const pre = ov.querySelector(".dl-pv-text");
  ov.querySelector(".dl-pv-close").addEventListener("click", _closePreview);
  ov.querySelector(".dl-pv-dl").addEventListener("click", async () => {
    if (apiClient.downloadToDownloads) {
      try { const r = await apiClient.downloadToDownloads(item.id); _toast(r && r.ok ? `다운로드 폴더에 저장됨 · ${r.name}` : "다운로드 실패"); }
      catch (_) { _toast("다운로드 실패"); }
    }
  });
  ov.addEventListener("click", (e) => { if (e.target === ov) _closePreview(); });
  _onPvKey = (e) => { if (e.key === "Escape") _closePreview(); };
  window.addEventListener("keydown", _onPvKey);
  try {
    const resp = await fetch(url, { cache: "no-store" });
    const buf = await resp.arrayBuffer();
    let text;
    try { text = new TextDecoder("utf-8", { fatal: true }).decode(buf); }
    catch (_) {
      try { text = new TextDecoder("euc-kr").decode(buf); }
      catch (_2) { text = new TextDecoder("utf-8").decode(buf); }   // 최후: 깨져도 표시
    }
    if (pre) pre.textContent = text || "(빈 파일)";
  } catch (err) {
    console.warn("[doclist] text preview failed", err);
    if (pre) pre.textContent = "(열 수 없습니다 — 이동/삭제됐을 수 있어요)";
  }
}

// 🆕 한글(HWP/HWPX) 인앱 미리보기 — rhwp WASM(뷰어 전용)으로 페이지별 SVG 렌더.
//   _openPreview 와 같은 오버레이(닫기·이름·다운로드) + iframe 대신 SVG 스크롤 영역.
async function _openHwpPreview(item) {
  _closePreview();
  const url = apiClient.getVideoUrl(_state.get("token"), _state.get("key"), item.path);  // /stream (원본 바이트)
  const ov = document.createElement("div");
  ov.className = "dl-pv";
  ov.id = "dl-pv";
  ov.innerHTML = `
    <div class="dl-pv-bar">
      <button class="dl-pv-close" type="button" aria-label="닫기">←</button>
      <span class="dl-pv-name">${_esc(item.filename)}</span>
      <button class="dl-pv-dl" type="button" aria-label="다운로드">⬇</button>
    </div>
    <div class="dl-pv-hwp" id="dl-pv-hwp"><div class="dl-pv-msg">한글 문서 불러오는 중…</div></div>`;
  document.body.appendChild(ov);
  ov.querySelector(".dl-pv-close").addEventListener("click", _closePreview);
  ov.querySelector(".dl-pv-dl").addEventListener("click", async () => {
    if (apiClient.downloadToDownloads) {
      try { const r = await apiClient.downloadToDownloads(item.id); _toast(r && r.ok ? `다운로드 폴더에 저장됨 · ${r.name}` : "다운로드 실패"); }
      catch (_) { _toast("다운로드 실패"); }
    }
  });
  ov.addEventListener("click", (e) => { if (e.target === ov) _closePreview(); });
  _onPvKey = (e) => { if (e.key === "Escape") _closePreview(); };
  window.addEventListener("keydown", _onPvKey);

  const host = ov.querySelector("#dl-pv-hwp");
  try {
    const resp = await fetch(url, { cache: "no-store" });
    if (!resp.ok) throw new Error("stream " + resp.status);
    const buf = await resp.arrayBuffer();
    if (!document.getElementById("dl-pv")) return;   // 로딩 중 닫힘 → 중단
    const { renderHwp } = await import("../vendor/rhwp/hwp-preview.js");
    await renderHwp(buf, host);
  } catch (err) {
    console.warn("[doclist] hwp preview failed", err);
    if (host) host.innerHTML = `<div class="dl-pv-msg">이 한글 문서는 미리보기를 못했어요.<br>⬇ 로 받아서 한글에서 열어보세요.</div>`;
  }
}

// 🆕 오피스(docx/xlsx) 인앱 미리보기 — HWP 와 같은 오버레이 + lazy-load OSS 렌더.
async function _openOfficePreview(item, kind) {
  _closePreview();
  const url = apiClient.getVideoUrl(_state.get("token"), _state.get("key"), item.path);  // /stream 원본 바이트
  const loading = kind === "xlsx" ? "엑셀 문서 불러오는 중…" : "워드 문서 불러오는 중…";
  const ov = document.createElement("div");
  ov.className = "dl-pv";
  ov.id = "dl-pv";
  ov.innerHTML = `
    <div class="dl-pv-bar">
      <button class="dl-pv-close" type="button" aria-label="닫기">←</button>
      <span class="dl-pv-name">${_esc(item.filename)}</span>
      <button class="dl-pv-dl" type="button" aria-label="다운로드">⬇</button>
    </div>
    <div class="dl-pv-office" id="dl-pv-office"><div class="dl-pv-msg">${loading}</div></div>`;
  document.body.appendChild(ov);
  ov.querySelector(".dl-pv-close").addEventListener("click", _closePreview);
  ov.querySelector(".dl-pv-dl").addEventListener("click", async () => {
    if (apiClient.downloadToDownloads) {
      try { const r = await apiClient.downloadToDownloads(item.id); _toast(r && r.ok ? `다운로드 폴더에 저장됨 · ${r.name}` : "다운로드 실패"); }
      catch (_) { _toast("다운로드 실패"); }
    }
  });
  ov.addEventListener("click", (e) => { if (e.target === ov) _closePreview(); });
  _onPvKey = (e) => { if (e.key === "Escape") _closePreview(); };
  window.addEventListener("keydown", _onPvKey);

  const host = ov.querySelector("#dl-pv-office");
  try {
    const resp = await fetch(url, { cache: "no-store" });
    if (!resp.ok) throw new Error("stream " + resp.status);
    const buf = await resp.arrayBuffer();
    if (!document.getElementById("dl-pv")) return;   // 로딩 중 닫힘 → 중단
    if (kind === "xlsx") {
      const { renderXlsx } = await import("../vendor/xlsx/xlsx-preview.js");
      await renderXlsx(buf, host);
    } else {
      const { renderDocx } = await import("../vendor/docx/docx-preview.js");
      await renderDocx(buf, host);
    }
  } catch (err) {
    console.warn("[doclist] office preview failed", err);
    if (host) host.innerHTML = `<div class="dl-pv-msg">이 문서는 미리보기를 못했어요.<br>⬇ 로 받아서 열어보세요.</div>`;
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
  async mount(container, state) {
    const myGen = ++_gen;
    _container = container;
    _state = state;
    _items = []; _page = 1; _hasMore = true; _loading = false; _chip = "all";
    _render();                 // 빈 상태 즉시
    await _loadMore();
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
    _render();
  },
  unmount() {
    _gen++;                    // 🔴 in-flight mount 폐기(빈화면 방지)
    if (_scrollHandler) { window.removeEventListener("scroll", _scrollHandler); _scrollHandler = null; }
    if (_audio) { try { _audio.pause(); } catch (_) {} _audio.src = ""; _audio = null; }
    _playingId = null;
    _closePreview();
    document.getElementById("dl-more-menu")?.remove();
    if (_container) { _container.innerHTML = ""; _container = null; }
    _state = null; _items = [];
  },
};
