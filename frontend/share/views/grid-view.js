/**
 * views/grid-view.js — _랜딩 뷰_ (구글 포토식).
 * INTERFACES.md §5.
 *
 * 옛 cover-view 의 gate 제거 (2026-05-29 사용자 결정: "사진 전체보기를 눌러야
 * 격자가 나오는게 어디있어"). 앨범명/날짜/배지/하위폴더를 헤더로, 그 아래에
 * 사진 격자 — 한 페이지 안에 모두.
 *
 * 사진 탭 → fullscreen-view.
 * 스크롤 ↑ → floating-menu (사진추가/선택저장/댓글기록 3개).
 */

import { apiClient }       from "../core/api-client.js";
import { getLocalFilter }  from "../core/local-adapter.js";
import { floatingMenu }    from "../core/floating-menu.js";
import { thumbGridCell }   from "../components/thumb-grid-cell.js";
import { justifiedLayout } from "../core/justified-layout.js";
import { shareCart }       from "../core/share-cart.js";

// 로컬 hub 에서만 ＋담기 노출 (게스트 격자엔 없음)
const _isLocalHub = () => document.body.classList.contains("cbx-local");

// 풀스크린 진입 시 격자 상태 스냅샷 → 닫고 돌아올 때 _스크롤·로드상태 복원_ (맨위로 X). 2026-06-02
let _savedSnapshot = null;
function _filterSig(state) {
  let f = "{}";
  try { f = JSON.stringify(getLocalFilter() || {}); } catch (_) {}
  const sub = (state && state.get && state.get("currentSubfolder")) || "";
  return f + "|" + sub;
}

// 전달(공유박스 담기) 아이콘 — "이 사진을 전달" 의미. 담김=체크.
// 선택 아이콘 — 구글포토식. 비선택=빈 원(좌상단, hover 시), 선택=파란 체크 원 + 사진 축소. (2026-06-03)
const SELECT_SVG = '<svg viewBox="0 0 24 24" width="24" height="24" fill="none"><circle cx="12" cy="12" r="9.5" fill="rgba(0,0,0,0.22)" stroke="#fff" stroke-width="1.6"/></svg>';
const CHECK_SVG  = '<svg viewBox="0 0 24 24" width="24" height="24"><circle cx="12" cy="12" r="11" fill="#1a73e8"/><path d="M10.2 16.4l-3.4-3.4 1.3-1.3 2.1 2.1 4.9-4.9 1.3 1.3z" fill="#fff"/></svg>';

// 즐겨찾기 흰 별(좌하단) 표시 동기화 — DOM 요소로(구글 방식). 노란 테두리 폐기.
function _syncFavStar(cell, isFav) {
  let star = cell.querySelector(".gv-fav-star");
  if (isFav && !star) {
    star = document.createElement("div");
    star.className = "gv-fav-star";
    star.textContent = "★";
    cell.appendChild(star);
  } else if (!isFav && star) {
    star.remove();
  }
}

// 담기(선택) 변경 시 현재 격자 동기화 (비우기/만들기 후 갱신 + 즐겨찾기 별 재확정).
shareCart.subscribe(() => {
  document.querySelectorAll(".gv-cell .gv-cart").forEach(btn => {
    const cell = btn.parentElement;
    const pid = cell && cell.dataset.photoId;
    const inn = !!(pid && shareCart.has(pid));
    btn.classList.toggle("in", inn);
    btn.innerHTML = inn ? CHECK_SVG : SELECT_SVG;
    if (cell) {
      cell.classList.toggle("in-cart", inn);   // 선택 = 사진 축소 (CSS)
      const p = (window._gridState || []).find(x => String(x.id) === String(pid));
      _syncFavStar(cell, !!(p && p.isFavorite));
    }
  });
});

let _mounted = null;
let _state = null;   // mount 시 보관 — prependItems(실시간 차오름) 에서 사용
let _page = 1;
let _loading = false;
let _hasMore = true;
let _scrollHandler = null;
let _lastScrollTop = 0;
let _onResize = null;

function _esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[c]));
}

// ── 날짜 그룹 (구글 포토식 타임라인) ──────────────────────────────
//   사진(홈)=촬영일(taken) / 최근=추가일(added). _같은 격자_, 정렬키+레이블만 다름.
//   백엔드 order 도 view=="taken" → 촬영순 / 그 외 → 추가순 (api_main.main_photos) 와 정합.
const _DOW = ["일요일", "월요일", "화요일", "수요일", "목요일", "금요일", "토요일"];
function _groupMode() {
  try { return (getLocalFilter() || {}).view === "taken" ? "taken" : "added"; }
  catch (_) { return "added"; }
}
function _tsOf(p, mode) {
  // 사진(taken): 촬영일 없거나 0(날짜미상=다운받은 영상 등)이면 0 → '날짜 미상'(추가일로 안 떨어뜨림).
  if (mode === "taken") {
    const t = Number(p.takenAt);
    return (t && t > 0) ? t : 0;
  }
  return Number(p.addedAt || p.takenAt || 0);
}
function _dayStart(d) { return new Date(d.getFullYear(), d.getMonth(), d.getDate()).getTime(); }
// 🔴 2026-06-05: 사진(홈)=_일별_ 그룹(구글포토식, 날짜+위치). 월은 별도 큰 divider 로.
//   최근(added)=추가일 일별("오늘 추가됨"). _dateLabel = day 섹션 헤더 텍스트.
function _dateLabel(tsSec, mode) {
  if (!tsSec) return "날짜 미상";
  const d = new Date(tsSec * 1000);
  if (isNaN(d.getTime())) return "날짜 미상";
  const now = new Date();
  const diffDays = Math.round((_dayStart(now) - _dayStart(d)) / 86400000);
  const sfx = mode === "added" ? " 추가됨" : "";
  if (diffDays <= 0) return "오늘" + sfx;
  if (diffDays === 1) return "어제" + sfx;
  if (diffDays >= 2 && diffDays <= 6) return _DOW[d.getDay()] + sfx;
  const sameYear = d.getFullYear() === now.getFullYear();
  const M = d.getMonth() + 1, D = d.getDate(), dow = _DOW[d.getDay()][0];   // 요일 1글자(화/수…)
  // 일별 — "9월 30일 (화)" / 작년 이전이면 연도 포함. (월 divider 가 연·월 맥락 제공)
  const base = sameYear ? `${M}월 ${D}일 (${dow})` : `${d.getFullYear()}. ${M}. ${D} (${dow})`;
  return base + sfx;
}
// 월 divider 키/라벨 — 사진(홈) 타임라인에서 월 경계마다 큰 구분선 (하이라이트 카드·장소묶음 자리).
function _monthKey(tsSec) {
  if (!tsSec) return "unknown";   // 0/없음 = 날짜 미상 (1970 으로 안 빠지게)
  const d = new Date(tsSec * 1000);
  return isNaN(d.getTime()) ? "unknown" : `${d.getFullYear()}-${d.getMonth() + 1}`;
}
function _monthLabel(tsSec) {
  if (!tsSec) return "날짜 미상";
  const d = new Date(tsSec * 1000);
  if (isNaN(d.getTime())) return "날짜 미상";
  return `${d.getFullYear()}년 ${d.getMonth() + 1}월`;
}
// 한 셀 HTML — _appendCells / prependItems 공용.
function _cellHtml(p, token, key, selected, selectMode) {
  const thumbUrl = p.type === "video"
    ? apiClient.getVideoSpriteUrl(token, key, p.path, 0)
    : apiClient.getThumbUrl(token, key, p.path, 800);
  return thumbGridCell.render({ photo: p, thumbUrl, selected, selectMode });
}
// 컨테이너(.gv-grid) 안의 모든 날짜 섹션 격자 재배치 (리사이즈/복원).
function _relayoutAll(gridEl) {
  if (!gridEl) return;
  gridEl.querySelectorAll(".gv-sec-grid").forEach(g => _applyJustifiedLayout(g));
}

// ── 칸4-C: 공유박스 혼합 앨범 — 사진 격자 아래 '파일' 리스트 섹션 (게스트 cbx-box) ──
function _fmtSize(n) {
  n = Number(n) || 0;
  if (n < 1024) return n + " B";
  if (n < 1024 * 1024) return (n / 1024).toFixed(0) + " KB";
  if (n < 1024 * 1024 * 1024) return (n / (1024 * 1024)).toFixed(1) + " MB";
  return (n / (1024 * 1024 * 1024)).toFixed(2) + " GB";
}
function _fileIcon(filename, type) {
  const ext = String(filename || "").split(".").pop().toLowerCase();
  if (type === "audio" || ["mp3", "m4a", "wav", "flac", "aac", "ogg"].includes(ext)) return "🎵";
  if (["zip", "rar", "7z", "tar", "gz", "alz"].includes(ext)) return "📦";
  if (ext === "pdf") return "📕";
  if (["xls", "xlsx", "csv", "ods"].includes(ext)) return "📊";
  if (["ppt", "pptx", "odp"].includes(ext)) return "📑";
  if (["hwp", "hwpx", "doc", "docx", "rtf", "odt", "txt", "md"].includes(ext)) return "📄";
  return "📄";
}
async function _appendBoxFiles(container) {
  if (typeof apiClient.getFiles !== "function") return;
  let files = [];
  try { files = await apiClient.getFiles(); } catch (e) { return; }
  if (!files || !files.length) return;
  const root = container.querySelector(".gv-root");
  if (!root) return;
  root.querySelector(".gv-files")?.remove();   // 중복 방지(재마운트)
  // 🔴 HTTP '안전하지 않은 다운로드 차단' 회피 — download 속성 X, _새 탭 열기_(target=_blank).
  //   다운로드가 아니라 탐색(navigation)이라 차단 안 걸림. 새 탭에서 브라우저/OS 가
  //   알아서 표시(pdf·이미지·텍스트) 하거나 사용자가 저장. inline stream URL 사용.
  const rows = files.map(f => {
    const url = apiClient.getPhotoUrl ? apiClient.getPhotoUrl(null, null, f.id) : "#";
    return `<a class="gv-file" href="${url}" target="_blank" rel="noopener">` +
      `<span class="gv-file-ico">${_fileIcon(f.filename, f.type)}</span>` +
      `<span class="gv-file-name">${_esc(f.filename || "파일")}</span>` +
      `<span class="gv-file-size">${_fmtSize(f.size)}</span>` +
      `<span class="gv-file-dl">↗</span>` +
    `</a>`;
  }).join("");
  const sec = document.createElement("div");
  sec.className = "gv-files";
  sec.innerHTML = `<div class="gv-files-head">📎 파일 ${files.length}개</div>` +
                  `<div class="gv-files-list">${rows}</div>`;
  root.appendChild(sec);
}

function _renderHeader(state) {
  const folderName = state.get("folderName") || "공유 앨범";
  const dateRange = state.get("dateRange") || "";
  const allowUpload = !!state.get("allowUpload");
  const subs = state.get("subfolders") || [];
  return `
    <header class="gv-header">
      <h1 class="gv-folder">${_esc(folderName)}</h1>
      ${dateRange ? `<div class="gv-date">${_esc(dateRange)}</div>` : ''}
      <a class="gv-badge" href="https://catchbox.co.kr" target="_blank" rel="noopener">⊕ 캐치박스로 공유됨</a>
      ${allowUpload ? `<button class="gv-upload" type="button">📤 사진·파일 올리기</button>` : ''}
      ${subs.length > 0 ? `
        <div class="gv-subfolders-chip">
          <button class="gv-chip is-active" data-sub="">전체</button>
          ${subs.map(s => `<button class="gv-chip" data-sub="${_esc(s.name)}">📁 ${_esc(s.name)}</button>`).join("")}
        </div>
      ` : ''}
    </header>
  `;
}

async function _loadMore(state) {
  if (_loading || !_hasMore) return;
  _loading = true;
  const token = state.get("token");
  const key = state.get("key");
  const subfolder = state.get("currentSubfolder");
  try {
    const { photos, hasMore } = await apiClient.getPhotos(token, key, {
      page: _page, limit: 50, subfolder,
    });
    const cur = state.get("photos") || [];
    const ids = new Set(cur.map(p => p.id));
    const merged = cur.concat(photos.filter(p => !ids.has(p.id)));
    state.set({ photos: merged, hasMore });
    _hasMore = hasMore;
    _page += 1;
  } catch (e) {
    console.warn("[grid] load failed", e);
    _hasMore = false;
  } finally {
    _loading = false;
  }
}

// 날짜 그룹 섹션 단위로 셀 추가 (구글 포토식 타임라인). photos = _이어붙일_ 항목(정렬됨).
//   각 날짜 그룹 = <div.gv-sec><div.gv-sec-head>레이블</div><div.gv-sec-grid>셀…</div></div>.
//   justified-layout 은 _섹션별_ 로 돌림 → 날짜 경계가 줄을 끊음 (구글과 동일).
//   2026-05-30 영상 sprite/800px WebP 정책은 _cellHtml 로 이동, 동일 유지.
function _appendCells(container, token, key, photos, state) {
  const gridEl = container.querySelector(".gv-grid");
  if (!gridEl) return;
  const selectMode = !!state.get("selectMode");
  const selected = state.get("selected") || new Set();
  const mode = _groupMode();
  const monthDividers = (mode === "taken");   // 🔴 사진(홈)만 월 구분선 (하이라이트·장소 자리)

  const touched = new Set();
  // 이어붙이기 — 마지막 day 섹션 + 마지막 월 divider 상태 복원 (스크롤 더보기).
  let lastSec = (gridEl.lastElementChild && gridEl.lastElementChild.classList.contains("gv-sec"))
    ? gridEl.lastElementChild : null;
  let lastLabel = lastSec ? lastSec.dataset.label : null;
  let lastMonthKey = null;
  if (monthDividers) {
    const months = gridEl.querySelectorAll(".gv-month");
    if (months.length) lastMonthKey = months[months.length - 1].dataset.mk;
  }

  for (const p of photos) {
    const ts = _tsOf(p, mode);
    // 월 경계 → 큰 divider (사진홈만). 월 바뀌면 day 섹션도 새로 시작.
    if (monthDividers) {
      const mk = _monthKey(ts);
      if (mk !== lastMonthKey) {
        const md = document.createElement("div");
        md.className = "gv-month";
        md.dataset.mk = mk;
        md.innerHTML = `<span class="gv-month-title">${_esc(_monthLabel(ts))}</span>`;
        gridEl.appendChild(md);
        lastMonthKey = mk;
        lastSec = null; lastLabel = null;
      }
    }
    const label = _dateLabel(ts, mode);
    if (!lastSec || lastLabel !== label) {
      lastSec = document.createElement("div");
      lastSec.className = "gv-sec";
      lastSec.dataset.label = label;
      // .gv-sec-loc = 위치(장소) 자리 — 역지오코딩 도입 시 채움 (지금은 비어 렌더 0).
      lastSec.innerHTML = `<div class="gv-sec-head"><span class="gv-sec-day">${_esc(label)}</span>` +
        `<span class="gv-sec-loc"></span></div><div class="gv-sec-grid"></div>`;
      gridEl.appendChild(lastSec);
      lastLabel = label;
    }
    const secGrid = lastSec.querySelector(".gv-sec-grid");
    secGrid.insertAdjacentHTML("beforeend", _cellHtml(p, token, key, selected.has(p.id), selectMode));
    touched.add(secGrid);
  }

  // 이번에 바뀐 섹션만 justified 재배치 (수천 장에서 O(n²) 방지)
  touched.forEach(g => _applyJustifiedLayout(g));

  _bindCells(gridEl, state);
  _fillDurations(container);   // 영상 시간 배지 채우기 (보이는 영상만, fire-and-forget)
}

// 영상 길이 배지 채우기 — duration 없는 영상 셀만 배치 조회 후 우상단 배지 갱신.
function _fmtDur(sec) {
  sec = Number(sec) || 0;
  if (sec <= 0) return "";
  const m = Math.floor(sec / 60);
  const s = Math.floor(sec % 60).toString().padStart(2, "0");
  return `${m}:${s}`;
}
async function _fillDurations(container) {
  if (typeof apiClient.getDurations !== "function") return;
  const need = [];
  container.querySelectorAll(".gv-cell.is-video").forEach(el => {
    const pid = el.dataset.photoId;
    const p = (window._gridState || []).find(x => String(x.id) === String(pid));
    if (p && (!p.duration || p.duration <= 0)) need.push(pid);
  });
  if (!need.length) return;
  let map = {};
  try { map = await apiClient.getDurations(need); } catch (e) { return; }
  Object.entries(map).forEach(([id, dur]) => {
    const p = (window._gridState || []).find(x => String(x.id) === String(id));
    if (p) p.duration = dur;
    const sel = (window.CSS && CSS.escape) ? CSS.escape(id) : id;
    const badge = container.querySelector(`.gv-cell[data-photo-id="${sel}"] .gv-duration`);
    if (badge) badge.textContent = _fmtDur(dur) + " ▶";
  });
}

// ── 격자 hover 미리보기 (구글포토식, 2026-06-06) — 코덱 기준 + 캐시 다리 ──
//   h264/미상 = raw 5초 / HEVC = 변환 스트림(짧은 클립은 끝까지 완주해 캐시 채움 → 클릭 즉시).
//   single-slot: /api/main/transcode 가 이전 변환 kill. 디바운스로 격자 위 마우스 통과는 무시.
let _hoverVid = null;
let _hoverTimer = null;
let _hoverCellId = null;
let _hoverSpin = null;         // 변환 생성 중 스피너 (셀 위)
let _hoverSpinRaf = 0;         // 스피너 회전 rAF 핸들
let _hoverSpinAngle = 0;
const _HOVER_DELAY = 150;      // 즉각 반응 (휙 지나가기만 거르는 최소 디바운스). 사전생성 후 더 낮춰도 됨.
const _HOVER_PREVIEW_SEC = 5;  // 모든 영상 미리보기 길이 (통일)

// 🔴 스피너 회전 = JS rAF (CSS 애니메이션은 Windows '애니메이션 끄기'면 OS가 막아 안 돎).
function _spinTick() {
  if (!_hoverSpin) { _hoverSpinRaf = 0; return; }
  _hoverSpinAngle = (_hoverSpinAngle + 10) % 360;
  _hoverSpin.style.transform = `translate(-50%, -50%) rotate(${_hoverSpinAngle}deg)`;
  _hoverSpinRaf = requestAnimationFrame(_spinTick);
}
function _showHoverSpin(cell) {
  _clearHoverSpin();
  const s = document.createElement("div");
  s.className = "gv-hover-spin";
  cell.appendChild(s);
  _hoverSpin = s;
  _hoverSpinAngle = 0;
  _hoverSpinRaf = requestAnimationFrame(_spinTick);
}

function _ensureHoverVid() {
  if (_hoverVid) return _hoverVid;
  const v = document.createElement("video");
  v.className = "gv-hover-vid";
  v.muted = true;
  v.playsInline = true;
  v.setAttribute("playsinline", "");
  v.preload = "none";
  v.loop = true;
  // 5초 캡 루프 통일 — raw(h264) 긴 영상도 앞 5초만 반복 (변환 클립은 이미 5초라 캡 0).
  v.addEventListener("timeupdate", () => {
    if (v._capSec && v.currentTime > v._capSec) { try { v.currentTime = 0; } catch {} }
  });
  // HEVC 클립 = 수동 반복 (ended → 처음으로). 🔴 _완전 버퍼된_ 경우만 (캐시 클립).
  //   라이브 스트림(미캐시, duration 불명)은 반복 안 함 → currentTime=0 재요청·ffmpeg 폭증 방지.
  v.addEventListener("ended", () => {
    if (!v._manualLoop || _hoverCellId == null) return;
    try {
      const b = v.buffered;
      const full = isFinite(v.duration) && b.length > 0 &&
                   b.end(b.length - 1) >= (v.duration - 0.3);
      if (full) { v.currentTime = 0; const p = v.play(); if (p && p.catch) p.catch(() => {}); }
    } catch {}
  });
  _hoverVid = v;
  return v;
}

function _clearHoverSpin() {
  if (_hoverSpinRaf) { cancelAnimationFrame(_hoverSpinRaf); _hoverSpinRaf = 0; }
  if (_hoverSpin) {
    try { _hoverSpin.remove(); } catch {}
    _hoverSpin = null;
  }
}

function _stopHoverPreview() {
  if (_hoverTimer) { clearTimeout(_hoverTimer); _hoverTimer = null; }
  _hoverCellId = null;
  _clearHoverSpin();
  if (_hoverVid) {
    try { _hoverVid.pause(); } catch {}
    _hoverVid.removeAttribute("src");
    try { _hoverVid.load(); } catch {}   // 진행 중 변환 스트림 끊김 → 백엔드 ffmpeg kill
    if (_hoverVid.parentElement) {
      try { _hoverVid.parentElement.removeChild(_hoverVid); } catch {}
    }
  }
}

function _startHoverPreview(cell, state) {
  const pid = cell.dataset.photoId;
  const p = (window._gridState || []).find(x => String(x.id) === String(pid));
  if (!p || p.type !== "video") return;
  const token = state.get("token"), key = state.get("key");
  const needsTc = p.needsTranscode;
  // 🔴 모든 HEVC = 5초 클립으로 통일 (짧은 영상 전체변환 폐기 — 풀듀레이션 hover 강요 + 캐시 불안정).
  //   풀스크린은 클릭 시 본 변환(사용자 합의: 미리 봤으니 잠깐 대기 OK).
  let src = "";
  if (needsTc === true && typeof apiClient.getVideoPreviewClipUrl === "function") {
    src = apiClient.getVideoPreviewClipUrl(token, key, p.path, _HOVER_PREVIEW_SEC);
  } else {
    src = apiClient.getVideoUrl(token, key, p.path);            // h264/미상 → raw (5초 캡)
  }
  if (!src) return;

  const v = _ensureHoverVid();
  _hoverCellId = pid;
  try { v.poster = apiClient.getVideoSpriteUrl(token, key, p.path, 0); } catch {}
  // h264 raw = seekable 5초 캡 loop. HEVC = loop 금지(라이브스트림 재요청 버그) → 대신 _수동 반복_
  //   (ended → currentTime=0, 완전 버퍼/캐시라 재요청·ffmpeg 없음).
  v.loop = (needsTc !== true);
  v._manualLoop = (needsTc === true);
  v._capSec = (needsTc === true) ? 0 : _HOVER_PREVIEW_SEC;
  v.src = src;
  cell.appendChild(v);
  const pp = v.play();
  if (pp && typeof pp.catch === "function") pp.catch(() => {});

  // 변환 생성 중 스피너 — 캐시 히트(즉시)면 안 뜨게 150ms 지연 후, 첫 프레임에 제거.
  _clearHoverSpin();
  const spinTimer = setTimeout(() => {
    if (_hoverCellId !== pid) return;                     // 이미 떠남 → 안 띄움
    if (!_hoverVid || _hoverVid.readyState >= 3) return;  // 이미 재생 가능 → 불필요
    _showHoverSpin(cell);
  }, 150);
  const onPlaying = () => { clearTimeout(spinTimer); _clearHoverSpin(); };
  v.addEventListener("playing", onPlaying, { once: true });
  v.addEventListener("error", onPlaying, { once: true });
}

// 셀 클릭 바인딩 (미바인딩만) — _appendCells / prependItems 공용.
function _bindCells(gridEl, state) {
  gridEl.querySelectorAll(".gv-cell:not([data-bound])").forEach(el => {
    el.setAttribute("data-bound", "1");
    // 영상 셀 = hover 미리보기 (로컬 hub 전용, 디바운스). 선택/담기 모드 땐 안 함.
    if (_isLocalHub() && el.classList.contains("is-video")) {
      el.addEventListener("mouseenter", () => {
        if (state.get("selectMode")) return;
        if (shareCart.mode && shareCart.mode()) return;
        if (_hoverTimer) clearTimeout(_hoverTimer);
        _hoverTimer = setTimeout(() => _startHoverPreview(el, state), _HOVER_DELAY);
      });
      el.addEventListener("mouseleave", () => { _stopHoverPreview(); });
    }
    // 로컬: ⭐즐겨찾기 = _테두리 색만_ (버튼 X, 토글은 풀스크린) + 전달(담기) 버튼.
    if (_isLocalHub()) {
      const pid = el.dataset.photoId;
      const p0 = (window._gridState || []).find(x => String(x.id) === String(pid));
      // 즐겨찾기 = 흰 별(좌하단), 구글 방식 (노란 테두리 폐기)
      _syncFavStar(el, !!(p0 && p0.isFavorite));
      // 선택(담기) — 좌상단 원형. hover 노출, 선택=파란 체크 + 사진 축소.
      if (!el.querySelector(".gv-cart")) {
        const cbtn = document.createElement("button");
        cbtn.type = "button";
        cbtn.className = "gv-cart" + (shareCart.has(pid) ? " in" : "");
        cbtn.title = "선택 (공유·다운로드·삭제)";
        cbtn.innerHTML = shareCart.has(pid) ? CHECK_SVG : SELECT_SVG;
        cbtn.addEventListener("click", (e) => {
          e.stopPropagation();
          shareCart.setMode(true);          // 원 클릭 = 선택 모드 진입 (이후 셀 전체 클릭 토글)
          const now = shareCart.toggle(pid);
          el.classList.toggle("in-cart", now);
        });
        el.appendChild(cbtn);
        if (shareCart.has(pid)) el.classList.add("in-cart");
      }
    }
    el.addEventListener("click", async (e) => {
      const photoId = e.currentTarget.dataset.photoId;
      _stopHoverPreview();   // 풀스크린 진입 등 = hover 미리보기 정리 (변환 스트림은 풀스크린이 캐시로 이어받음)
      // 담기 모드: 썸네일 아무 곳이나 클릭 = 담기 토글 (작은 버튼 조준 불필요).
      if (_isLocalHub() && shareCart.mode()) {
        const now = shareCart.toggle(photoId);
        e.currentTarget.classList.toggle("in-cart", now);
        return;
      }
      if (state.get("selectMode")) {
        const sel = new Set(state.get("selected") || []);
        if (sel.has(photoId)) sel.delete(photoId);
        else sel.add(photoId);
        state.set({ selected: sel });
        e.currentTarget.classList.toggle("is-selected");
        const check = e.currentTarget.querySelector(".gv-check");
        if (check) check.textContent = sel.has(photoId) ? "✓" : "";
        return;
      }
      // 영상도 사진처럼 _풀스크린 뷰어_ 로 진입 (뷰어가 영상이면 mpv 임베드 재생).
      //   → 사진·영상 통합 네비게이션(다음/이전) + 좌상단 ← 로 닫기.
      const all = (window._gridState || []).map(p => p.id);
      const idx = all.indexOf(photoId);
      // 풀스크린 닫고 돌아올 때 현재 위치로 복귀하도록 스냅샷 저장.
      _savedSnapshot = {
        photos: (window._gridState || []).slice(),
        page: _page, hasMore: _hasMore,
        filterSig: _filterSig(state),
        scroll: window.scrollY || window.pageYOffset || 0,
      };
      const { viewRouter } = await import("../core/view-router.js");
      viewRouter.switch("fullscreen", { startIdx: Math.max(0, idx) });
    });
  });
}

// 2026-05-30 (3 AI 만장일치): containerWidth 안정화.
//   gridEl.clientWidth 는 scrollbar 유무/소수점/sub-pixel 에 따라 1-15px 흔들림.
//   getBoundingClientRect + floor + 1px safety = scrollbar 출몰 무한 루프 차단.
function _getStableGridWidth(gridEl) {
  const rect = gridEl.getBoundingClientRect();
  const w = Math.floor(rect.width || gridEl.clientWidth || 1200);
  return Math.max(1, w - 1);
}

// ── justified-layout 적용 ─────────────────────────────────────
// gridEl 의 모든 .gv-cell 에 대해 row-justified 위치/크기 계산
// width/height (또는 aspectRatio) 가 사진 metadata 에 없으면 4:3 가정 (fallback)
function _applyJustifiedLayout(gridEl) {
  if (!gridEl) return;
  const cells = Array.from(gridEl.querySelectorAll(".gv-cell"));
  if (cells.length === 0) return;
  const photos = window._gridState || [];
  const containerWidth = _getStableGridWidth(gridEl);
  const isMobile = containerWidth < 600;
  const isTablet = containerWidth >= 600 && containerWidth < 1200;
  // Fix 2026-05-29 (사용자 발견 + ChatGPT/Codex 2차 자문):
  //   "한줄에 2개나 3개 고정 시키지말고 화면크기에 맞게 조절하는게 나은것 같습니다"
  //   maxItemsPerRow 제거 → 자연 justified row 알고리즘.
  //
  // ChatGPT Codex 권장값 (414px 폰 기준):
  //   targetRowHeight ≈ width*0.55 = 228px → 풍경 1장, 정사각 2장, 세로 2~3장 자연 혼합
  const targetRowHeight = isMobile
    ? Math.min(250, Math.max(210, Math.round(containerWidth * 0.55)))
    : isTablet ? 280
    : Math.min(320, Math.max(240, Math.round(containerWidth * 0.22)));
  const gap = isMobile ? 3 : isTablet ? 4 : 5;
  const tolerance = isMobile ? 0.28 : isTablet ? 0.25 : 0.22;

  // photoId → photo metadata 빠른 lookup
  const byId = new Map();
  for (const p of photos) byId.set(p.id, p);

  // cells 순서대로 dimensions 수집
  const items = cells.map(cell => {
    const p = byId.get(cell.dataset.photoId);
    if (p && p.width && p.height) {
      return { width: p.width, height: p.height };
    }
    return { aspectRatio: 4 / 3 };
  });

  const result = justifiedLayout(items, {
    containerWidth,
    targetRowHeight,
    gap,
    // Fix 2026-05-29: maxItemsPerRow 제거 — 자연 알고리즘 (사용자 발견 + ChatGPT/Codex)
    maxItemsPerRow: 0,
    // 2026-05-30 (3 AI 만장일치): wide cell 단독 row 는 _모바일 전용_.
    //   PC 에서 16:9 영상 단독 = 1200×675px 너무 큼 + 800px sprite 흐림 부각.
    //   PC 는 wideRatioThreshold=0 (비활성) → 자연 알고리즘 2-3열 자연 묶음.
    //   모바일은 1.55 (16:9 영상만 단독, 4:3 풍경은 묶음).
    wideRatioThreshold: isMobile ? 1.55 : 0,
    maxRowHeight: isMobile
      ? Math.round(containerWidth * 0.72)
      : 360,
    minRowHeight: Math.round(targetRowHeight * 0.68),
    // 🔴 허브 = 구글포토식(마지막 줄 안 늘림). 공유앨범 = 꽉 채우기 유지.
    naturalLastRow: _isLocalHub(),
  });

  for (let i = 0; i < cells.length; i++) {
    const box = result.boxes[i];
    if (!box) continue;
    const cell = cells[i];
    cell.style.position = "absolute";
    cell.style.left = box.x + "px";
    cell.style.top = box.y + "px";
    cell.style.width = box.w + "px";
    cell.style.height = box.h + "px";
  }
  gridEl.style.height = result.containerHeight + "px";
}

// resize → 재계산 (윈도우 리사이즈 시 격자 재배치)
let _resizeRafId = null;
function _scheduleRelayout(gridEl) {
  if (_resizeRafId) cancelAnimationFrame(_resizeRafId);
  _resizeRafId = requestAnimationFrame(() => {
    _relayoutAll(gridEl);
    _resizeRafId = null;
  });
}

// Fix 2026-05-29: _wireVideoSpriteRotation 함수 _전면 폐기_.
//   사용자 명시: "유튜브처럼 하려고 하지말고 그냥 1장만 스틸 이미지로 썸네일 보여주세요"
//   영상 cell 의 첫 sprite (idx=0) 만 표시 — _appendCells 가 이미 그렇게 설정.

export const gridView = {
  async mount(container, state, params = {}) {
    _mounted = container;
    _state = state;
    // 풀스크린에서 돌아왔고 필터가 같으면 _복원 모드_ (로드된 목록·스크롤) → 맨위로 안 감.
    const restoring = !!(_savedSnapshot && _isLocalHub()
                         && _savedSnapshot.filterSig === _filterSig(state));
    _page = restoring ? _savedSnapshot.page : 1;
    _hasMore = restoring ? _savedSnapshot.hasMore : true;
    _lastScrollTop = 0;
    state.set({ photos: restoring ? _savedSnapshot.photos.slice() : [], scrollDirection: "idle" });

    // 하위 폴더 메타가 아직 없으면 1회 fetch (cover-view 의 책임을 흡수)
    if (!state.get("subfolders") || state.get("subfolders").length === 0) {
      try {
        const subs = await apiClient.getSubfolders(state.get("token"), state.get("key"));
        state.set({ subfolders: subs });
      } catch (e) {
        console.warn("[grid] subfolders fetch failed", e);
      }
    }

    container.innerHTML = `
      <div class="gv-root">
        ${_renderHeader(state)}
        <div class="gv-grid"></div>
        <div class="gv-loading" id="gv-loading" hidden>더 불러오는 중…</div>
        <div class="gv-end-of-list" id="gv-end" hidden>— 모두 봤어요 —</div>
      </div>
    `;

    // 칸5-D-3: 게스트 올리기 = 모바일히어로 업로더 이식 (3버튼 chooser + UnifiedUploader).
    //   allow_upload 박스만 헤더에 버튼 노출. 클릭 → box-uploader 의 선택 시트.
    const upBtn = container.querySelector(".gv-upload");
    if (upBtn && typeof apiClient.uploadGuestFiles === "function") {
      upBtn.addEventListener("click", async () => {
        try {
          const [{ openBoxChooser }, { getBoxKey }] = await Promise.all([
            import("../core/box-uploader.js"),
            import("../core/box-adapter.js"),
          ]);
          const key = getBoxKey();
          if (key) openBoxChooser(key);
        } catch (e) { console.warn("[grid] box uploader open failed", e); }
      });
    }

    // 하위 폴더 chip 클릭 → 격자 필터
    container.querySelectorAll(".gv-chip").forEach(chip => {
      chip.addEventListener("click", async (e) => {
        const sub = e.currentTarget.dataset.sub || null;
        state.set({ currentSubfolder: sub, photos: [] });
        _page = 1; _hasMore = true;
        const gridEl = container.querySelector(".gv-grid");
        if (gridEl) gridEl.innerHTML = "";
        await _loadMore(state);
        const photos = state.get("photos") || [];
        window._gridState = photos;
        _appendCells(container, state.get("token"), state.get("key"), photos, state);
        // 활성 chip 토글
        container.querySelectorAll(".gv-chip").forEach(c => c.classList.remove("is-active"));
        e.currentTarget.classList.add("is-active");
      });
    });

    // 초기 렌더 — 복원이면 저장된 _전체_ 목록, 아니면 page1 로드
    let initial;
    if (restoring) {
      initial = _savedSnapshot.photos.slice();
    } else {
      await _loadMore(state);
      initial = state.get("photos") || [];
    }
    window._gridState = initial;
    _appendCells(container, state.get("token"), state.get("key"), initial, state);

    // 🔴 칸5-S-4: 빈 화면 규칙 — 로컬 허브가 _전역 0개_ 면 히어로(온보딩)로,
    //   콘텐츠는 있는데 _이 분류만_ 0개면 간단 안내. (빈 검은 화면 dead-end 제거.)
    if (!restoring && initial.length === 0 && _isLocalHub()) {
      let total = 0;
      try { const m = await apiClient.getMeta(); total = m.total || 0; } catch (_) {}
      if (total === 0) {
        const { viewRouter } = await import("../core/view-router.js");
        await viewRouter.switch("import", { empty: true });
        return;
      }
      const gridEl = container.querySelector(".gv-grid");
      if (gridEl) gridEl.innerHTML = `<div class="gv-empty-msg">이 분류엔 아직 항목이 없어요.</div>`;
    }

    if (!_hasMore) {
      const endEl = container.querySelector("#gv-end");
      if (endEl && initial.length > 0) endEl.hidden = false;
    }

    // 칸4-C: 공유박스 게스트(혼합 앨범) — 사진 격자 아래 '파일' 섹션. (cbx-box 에서만)
    if (document.body.classList.contains("cbx-box")) _appendBoxFiles(container);

    // 복원: 레이아웃 후 스크롤 위치 되돌리기 (맨위로 X). 더블 rAF 로 layout flush 후.
    if (restoring) {
      const sc = _savedSnapshot.scroll || 0;
      requestAnimationFrame(() => requestAnimationFrame(() => {
        try { window.scrollTo(0, sc); } catch (_) {}
      }));
    }
    _savedSnapshot = null;   // 1회용

    // floating menu
    const allowUpload = !!state.get("allowUpload");
    const fmRoot = document.getElementById("floatingMenu");
    floatingMenu.mount(fmRoot, async (act) => {
      if (act === "upload") {
        const { uploadModal } = await import("../components/upload-modal.js");
        if (uploadModal && uploadModal.open) uploadModal.open(state);
      } else if (act === "select") {
        const { selectMode } = await import("../core/select-mode.js");
        if (selectMode && selectMode.start) selectMode.start(state);
      } else if (act === "comments") {
        const { commentsFeed } = await import("../components/comments-feed.js");
        if (commentsFeed && commentsFeed.open) commentsFeed.open(state);
      }
    }, { allowUpload });

    _scrollHandler = async (e) => {
      const target = e.target === document
        ? (document.scrollingElement || document.documentElement)
        : e.target;
      const scrollTop = target.scrollTop;
      const scrollHeight = target.scrollHeight;
      const clientHeight = target.clientHeight;

      let dir = state.get("scrollDirection") || "idle";
      if (scrollTop > _lastScrollTop + 2) dir = "down";
      else if (scrollTop < _lastScrollTop - 2) dir = "up";
      _lastScrollTop = scrollTop;

      if (dir !== state.get("scrollDirection")) {
        state.set({ scrollDirection: dir });
        if (dir === "up" && scrollTop > 200) floatingMenu.show();
        else floatingMenu.hide();
      }

      if (scrollHeight - (scrollTop + clientHeight) < 600) {
        if (_hasMore && !_loading) {
          const loadingEl = container.querySelector("#gv-loading");
          if (loadingEl) loadingEl.hidden = false;
          const before = (state.get("photos") || []).length;
          await _loadMore(state);
          const after = (state.get("photos") || []);
          const added = after.slice(before);
          window._gridState = after;
          _appendCells(container, state.get("token"), state.get("key"), added, state);
          if (loadingEl) loadingEl.hidden = true;
          if (!_hasMore) {
            const endEl = container.querySelector("#gv-end");
            if (endEl) endEl.hidden = false;
          }
        }
      }
    };

    container.addEventListener("scroll", _scrollHandler, { passive: true });
    window.addEventListener("scroll", _scrollHandler, { passive: true });

    // 윈도우 리사이즈 → 격자 재배치
    _onResize = () => {
      const gridEl = container.querySelector(".gv-grid");
      if (gridEl) _scheduleRelayout(gridEl);
    };
    window.addEventListener("resize", _onResize, { passive: true });
  },

  // 실시간 차오름 (Phase D-final-2) — WS 도착 아이템을 _재로드 없이_ 격자 맨 앞에 끼움.
  //   채팅의 "도착 즉시 썸네일" 출구를 그리드에 동일 적용. items = 어댑터 포맷(id/path/type/...).
  prependItems(items) {
    if (!_mounted || !_state) return;
    const gridEl = _mounted.querySelector(".gv-grid");
    if (!gridEl) return;
    const existing = new Set((window._gridState || []).map(p => String(p.id)));
    const fresh = (items || []).filter(p => p && !existing.has(String(p.id)));
    if (!fresh.length) return;
    // 최신이 위 → _gridState 앞에 추가
    window._gridState = [...fresh, ...(window._gridState || [])];
    _state.set({ photos: window._gridState });
    const token = _state.get("token"), key = _state.get("key");
    const selectMode = !!_state.get("selectMode");
    const mode = _groupMode();

    // fresh 를 날짜 라벨 런으로 묶기 (순서 유지) → 섹션 경계 맞춰 _맨 앞_ 에 삽입.
    const runs = [];
    for (const p of fresh) {
      const label = _dateLabel(_tsOf(p, mode), mode);
      if (!runs.length || runs[runs.length - 1].label !== label) runs.push({ label, photos: [p] });
      else runs[runs.length - 1].photos.push(p);
    }
    const firstSec = (gridEl.firstElementChild && gridEl.firstElementChild.classList
                      && gridEl.firstElementChild.classList.contains("gv-sec"))
                     ? gridEl.firstElementChild : null;
    // 마지막 run 이 기존 첫 섹션과 같은 라벨이면 그 섹션 앞쪽에 합침 (날짜 경계 유지).
    const mergeSec = (firstSec && runs.length && firstSec.dataset.label === runs[runs.length - 1].label)
                     ? firstSec : null;
    const touched = new Set();
    runs.forEach((run, ri) => {
      const cells = run.photos.map(p => _cellHtml(p, token, key, false, selectMode)).join("");
      if (ri === runs.length - 1 && mergeSec) {
        const g = mergeSec.querySelector(".gv-sec-grid");
        g.insertAdjacentHTML("afterbegin", cells);
        touched.add(g);
      } else {
        const sec = document.createElement("div");
        sec.className = "gv-sec";
        sec.dataset.label = run.label;
        sec.innerHTML = `<div class="gv-sec-head">${_esc(run.label)}</div><div class="gv-sec-grid"></div>`;
        gridEl.insertBefore(sec, firstSec);   // firstSec null 이면 append
        const g = sec.querySelector(".gv-sec-grid");
        g.insertAdjacentHTML("beforeend", cells);
        touched.add(g);
      }
    });
    touched.forEach(g => _applyJustifiedLayout(g));
    _bindCells(gridEl, _state);
    const endEl = _mounted.querySelector("#gv-end");
    if (endEl) endEl.hidden = true;
  },

  unmount() {
    _stopHoverPreview();   // hover 미리보기 영상/변환 정리
    if (_mounted && _scrollHandler) {
      _mounted.removeEventListener("scroll", _scrollHandler);
    }
    if (_scrollHandler) {
      window.removeEventListener("scroll", _scrollHandler);
    }
    if (_onResize) {
      window.removeEventListener("resize", _onResize);
      _onResize = null;
    }
    floatingMenu.unmount();
    if (_mounted) {
      _mounted.innerHTML = "";
      _mounted = null;
    }
    _state = null;
    _scrollHandler = null;
    _page = 1;
    _hasMore = true;
    _loading = false;
  },
};
