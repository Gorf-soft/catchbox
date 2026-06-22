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
import { getLocalFilter, setLocalFilter }  from "../core/local-adapter.js";
import { floatingMenu }    from "../core/floating-menu.js";
import { thumbGridCell }   from "../components/thumb-grid-cell.js";
import { justifiedLayout } from "../core/justified-layout.js";
import { shareCart }       from "../core/share-cart.js";

// 로컬 hub 에서만 ＋담기 노출 (게스트 격자엔 없음)
const _isLocalHub = () => document.body.classList.contains("cbx-local");

// 풀스크린 진입 시 격자 상태 스냅샷 → 닫고 돌아올 때 _스크롤·로드상태 복원_ (맨위로 X). 2026-06-02
let _savedSnapshot = null;

// ── 구글포토식 뷰어 (2026-06-10) ────────────────────────────────────
//   세션 뷰 캐시(_viewCache) 폐기. 메뉴 떠나면 DOM·이미지 _완전 파괴_(메모리 회수),
//   재진입 시 fresh build(가상 렌더). 측정: justified-layout 7천 박스 5ms → "다다닥
//   재계산" 없음. 캐치박스 = 뷰어/렌즈, 데이터는 DB(skeleton API)에서 매번 가져옴.
//   유지: 양방향 가상화(_unrenderSection)·풀스크린 왕복 스크롤 복원(_savedSnapshot, 숫자만).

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
  _syncSecChecks();   // 날짜 헤더 원형 체크(그 날 전체 담김 여부) 갱신
});

// ── 🔴 2026-06-12: 날짜별 전체 선택 (구글 포토식) ─────────────────────────
//   사진 격자의 날짜 헤더에 원형 체크 → 클릭하면 _그 날 전체_ 를 담기(shareCart).
//   묶음(버스트) 100장을 한 번에 삭제함/공유로 보낼 때 핵심(낱장 클릭 = 날샘).
//   로컬 허브 전용. 기존 shareCart 에 통합 → 하단 선택 툴바·삭제·공유 그대로 재사용.
const _SECCHK_SVG = '<svg viewBox="0 0 24 24" width="21" height="21" aria-hidden="true"><circle cx="12" cy="12" r="9" fill="none" stroke="currentColor" stroke-width="2"/></svg>';
const _SECCHK_ON_SVG = '<svg viewBox="0 0 24 24" width="21" height="21" fill="currentColor" aria-hidden="true"><path d="M12 2a10 10 0 100 20 10 10 0 000-20zm-1.3 14.4L6.3 12l1.4-1.4 2.99 2.99 5.4-5.4 1.41 1.42-6.79 6.79z"/></svg>';

// 날짜 섹션 헤더 마크업 — 로컬 허브면 원형 체크 동반(공유 게스트엔 미렌더).
function _secHeadHtml(label, place) {
  const chk = _isLocalHub()
    ? `<button class="gv-sec-check" type="button" aria-label="이 날 전체 선택" title="이 날 사진 전체 선택">${_SECCHK_SVG}</button>`
    : "";
  return `<div class="gv-sec-head">${chk}<span class="gv-sec-day">${_esc(label)}</span>` +
    `<span class="gv-sec-loc">${place ? _esc(place) : ""}</span></div>`;
}

// 한 셀의 실제 photo id 들 — 버스트(묶음)면 멤버 _전체_ 펼침(100장 묶음 한방 삭제의 핵심).
//   _burst = members 배열(대표 members[0] 포함). 일반 셀 = 대표 1개.
function _cellAllIds(repId) {
  const p = (window._gridState || []).find(x => String(x.id) === String(repId));
  if (p && Array.isArray(p._burst) && p._burst.length) {
    return p._burst.map(m => String((m && m.id != null) ? m.id : m)).filter(Boolean);
  }
  return [String(repId)];
}

// 한 날짜 섹션의 모든 사진 id(버스트 펼침) → 전부 담겼으면 해제, 아니면 전부 담기(모드 진입).
function _onSecCheck(btn) {
  const sec = btn.closest(".gv-sec");
  if (!sec) return;
  const ids = [];
  sec.querySelectorAll(".gv-cell").forEach(c => {
    if (c.dataset.photoId) ids.push(..._cellAllIds(c.dataset.photoId));
  });
  if (!ids.length) return;
  const allIn = ids.every(id => shareCart.has(id));
  if (allIn) {
    shareCart.removeMany(ids);                       // 모두 담김 → 그 날(묶음 포함) 해제 (일괄=즉시)
  } else {
    shareCart.setMode(true);                         // 선택 모드 진입(하단 툴바 노출)
    shareCart.addMany(ids);                          // 그 날 전체(버스트 멤버까지) 일괄 담기 (즉시)
  }
  // 갱신은 shareCart.subscribe → _syncSecChecks 가 처리.
}

// 각 날짜 섹션 원형 체크 상태 = 그 섹션 셀이 _전부_ 담겼는지.
function _syncSecChecks() {
  document.querySelectorAll(".gv-sec").forEach(sec => {
    const btn = sec.querySelector(".gv-sec-check");
    if (!btn) return;
    const cells = sec.querySelectorAll(".gv-cell");
    let all = cells.length > 0;
    cells.forEach(c => { if (!shareCart.has(c.dataset.photoId)) all = false; });
    btn.classList.toggle("on", all);
    btn.innerHTML = all ? _SECCHK_ON_SVG : _SECCHK_SVG;
  });
}

// 위임(capture) — 재렌더/이어붙이기에도 안전. 셀 클릭과 충돌 없음(헤더 영역).
document.addEventListener("click", (e) => {
  const btn = e.target.closest && e.target.closest(".gv-sec-check");
  if (!btn) return;
  e.preventDefault(); e.stopPropagation();
  _onSecCheck(btn);
}, true);

// 🔵 2026-06-19 공유박스 전체 다운로드 — /api/box/{key}/zip.
//   🔴 HTTP(직결 IP)에서 zip 을 <a href> 로 받으면 크롬이 '안전하지 않은 다운로드' 차단 →
//   mobile.js 채팅 zip 과 동일하게 fetch→blob→createObjectURL 로 받아 회피(blob=안전 컨텍스트).
document.addEventListener("click", (e) => {
  const b = e.target.closest && e.target.closest(".gv-dlall");
  if (!b || b.classList.contains("busy")) return;
  e.preventDefault();
  const m = location.pathname.match(/\/box\/([^/?#]+)/);
  if (!m) return;
  b.classList.add("busy");
  const _t = b.textContent; b.textContent = "압축 준비 중…";
  const reset = () => { b.classList.remove("busy"); b.textContent = _t; };
  const fname = (document.querySelector(".gv-folder")?.textContent || "catchbox").trim() || "catchbox";
  fetch("/api/box/" + m[1] + "/zip", { cache: "no-store" })
    .then(r => { if (!r.ok) throw new Error("zip " + r.status); return r.blob(); })
    .then(blob => {
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url; a.download = fname + ".zip";
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(url), 5000);
      reset();
    })
    .catch(() => { reset(); alert("다운로드 실패 — 다시 시도해 주세요"); });
}, true);

// 1x1 투명 GIF — unmount 시 <img> 를 이걸로 덮어써 디코딩 비트맵 즉시 해제(src="" 는 페이지
//   URL 로 해석돼 헛 요청이 나가므로 데이터 URI 사용). 메뉴 전환 메모리 회수의 핵심 레버.
const _BLANK_PX = "data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///yH5BAEAAAAALAAAAAABAAEAAAIBRAA7";
let _mounted = null;
// 🔴 2026-06-18 마운트 세대 — view-router 가 컨테이너 element 를 _재사용_ 해서 element 동일성 가드론
//   '사진→영상' 같은 재마운트를 구분 못 함. getSkeleton await 중 다른 메뉴(문서 등)로 전환되면 stale
//   격자 빌드가 새 뷰를 덮어써 _빈화면_ 뜨던 버그 → 세대 비교로 in-flight 폐기.
let _mountSeq = 0;
let _state = null;   // mount 시 보관 — prependItems(실시간 차오름) 에서 사용
let _page = 1;
let _loading = false;
let _hasMore = true;
let _scrollHandler = null;
let _lastScrollTop = 0;
let _onResize = null;

// ── 가상 타임라인(로컬 허브 전용) 상태 ──────────────────────────
//   스켈레톤으로 전체 섹션 높이를 미리 잡고(전체 스크롤 길이 확정), 보이는 섹션만 셀 렌더.
//   게스트 공유박스는 스켈레톤 엔드포인트가 없어 기존 페이징 경로(_mountGuest) 유지.
let _virtual = false;          // 이번 mount 가 가상 모드인지
let _io = null;                // 섹션 가시성 감시 (지연 렌더/언렌더)
let _sections = [];            // [{sec, grid, items, boxes, rendered}]
let _packed = false;           // 🔴 구글식 패킹(촬영일 모드만) — 블록을 콘텐츠 너비로 flex-wrap
let _sectionByEl = null;       // sec element → 섹션 객체
let _scroller = null;          // 스크롤 컨테이너(null=뷰포트)
let _scrubberEl = null;        // 연도/월 스크러버 레일
let _placeMap = {};            // 📍 place_key → 지명 (날짜헤더 라벨용, 1회 로드)
let _scrubberHideTimer = null;
let _scrubMoveHandler = null;  // 우측 가장자리 hover 감지(레일 표시)
let _scrubDragging = false;    // 드래그 중(자동 숨김 보류)
let _scrubHovering = false;    // 레일 위 hover 중(커서 위치 연·월 미리보기)
let _scrubLine = null;         // 현재 위치 실선
let _scrubBubble = null;       // 연·월 말풍선(스크롤 추종 / hover 미리보기)
let _scrubBuckets = [];        // [{y, m, sec, top(스크롤오프셋), el(마커)}]
let _scrubRange = 1;           // 스크롤 가능 범위(px)
let _hlStories = {};           // storyId → {title, itemIds} (하이라이트 카드)
let _memStories = {};          // 회상 카드(몇 년 전 오늘 등) — _renderHighlights 의 _hlStories 리셋과 분리 (2026-06-10)
// 🔴 하이라이트/회상 카드 = 프로그램 켜는 동안 1회만 fetch (세션 캐시). 캐시 있으면 동기
//   렌더 → 메뉴 열 때마다 _불쑥불쑥_ 안 함(자리 잡힘). 새 사진 도착(prependItems) 시만 무효화.
//   (2026-06-10 사용자: "메뉴 열 때마다 갱신 X, 껏다 켤 때 1회면 충분")
let _highlightsCache = null;   // getHighlights() 결과 (groups)
let _memoriesCache = null;     // getMemories() 결과 (cards)
// 🔴 인덱스 변경(삭제·도착·복구) 시 호출 — 세션 캐시 무효화 → 다음 진입 때 하이라이트/회상
//   재fetch. local-shell/fullscreen 이 이미 window.cbxInvalidateGridCache?.() 로 호출 중(미정의
//   no-op 이었음 → 여기서 정의). _savedSnapshot 도 비워 stale 복원 방지.
try {
  window.cbxInvalidateGridCache = () => { _highlightsCache = null; _memoriesCache = null; _savedSnapshot = null; };
} catch (_) {}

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
// ── 연속촬영(버스트) 그룹핑 ──────────────────────────────────────
//   촬영시각(takenAt, 초 해상도)이 거의 붙어있는 사진 run 을 1개 커버로 접음.
//   백엔드 0변경 — 스켈레톤 리스트를 클라에서 묶기만. 촬영일(taken) 모드 전용
//   (최근=추가순이라 연속 프레임이 리스트상 인접하지 않음 → 묶지 않음).
const _BURST_GAP_SEC = 1.2;   // 인접 프레임 촬영시각 간격 임계(초). EXIF=초 해상도라 보통 0~1.
const _BURST_MIN = 4;         // 최소 묶음 장수(이하면 그냥 개별 표시).
// 🔴 2026-06-20 출시 결정: 버스트 묶기 _비활성_. 정확도가 낮고(EXIF 초해상도 한계) 묶인 멤버가
//   다음/이전 네비에서 빠져 "사진을 덜 불러왔나?" 불신을 유발(사용자). 모든 사진을 빠짐없이
//   1장=1셀로 보여주는 게 v1 신뢰에 우선. 코드는 보존 → 출시 후 정확도 개선 시 재활성.
const _BURST_ENABLED = false;
function _groupBursts(list, mode) {
  if (!_BURST_ENABLED) return list;   // ⏸ 출시 동안 OFF (모든 사진 개별 표시 + 네비 포함)
  if (mode !== "taken" || !Array.isArray(list) || list.length < _BURST_MIN) return list;
  const out = [];
  let i = 0;
  while (i < list.length) {
    const a = list[i];
    if (a && a.type !== "video" && Number(a.takenAt) > 0) {
      let j = i + 1;
      while (j < list.length) {
        const prev = list[j - 1], cur = list[j];
        if (!cur || cur.type === "video" || !(Number(cur.takenAt) > 0)) break;
        if (Math.abs(Number(cur.takenAt) - Number(prev.takenAt)) > _BURST_GAP_SEC) break;
        j++;
      }
      const runLen = j - i;
      if (runLen >= _BURST_MIN) {
        const members = list.slice(i, j);
        // 커버 = run 의 첫 프레임(표시 순). _burst 에 전체 멤버 보존(뷰어 스코프용).
        out.push({ ...members[0], _burst: members, _burstCount: runLen });
        i = j;
        continue;
      }
    }
    out.push(a);
    i++;
  }
  return out;
}

// 한 셀 HTML — _appendCells / prependItems 공용.
function _cellHtml(p, token, key, selected, selectMode) {
  // 🩹 손상 사진 = 썸네일 없음(빈칸) → placeholder. thumbUrl 비워 셀이 placeholder 렌더.
  const thumbUrl = p.broken
    ? null
    : (p.type === "video"
        ? apiClient.getVideoSpriteUrl(token, key, p.path, 0)
        : apiClient.getThumbUrl(token, key, p.path, 800));
  return thumbGridCell.render({ photo: p, thumbUrl, selected, selectMode, broken: !!p.broken, burstCount: (p._burst ? p._burst.length : 0) });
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
      ${document.body.classList.contains("cbx-box") ? `<button class="gv-dlall" type="button">⬇ 전체 다운로드</button>` : ''}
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
  // 🔴 2026-06-11: 게스트 공유박스(/box/{key})도 허브처럼 _구글식 패킹_ — 적은 날은 콘텐츠 너비로
  //   줄어 한 줄에 여러 날, 부분행이 풀폭으로 안 늘어남(사진 너무 가로로 길어지던 문제 해결).
  //   _isLocalHub()=false 라 기존엔 naturalLastRow off → 늘어남. (로컬은 _buildSkeletonSections 별경로.)
  if (!_isLocalHub()) { _packed = true; gridEl.classList.add("gv-packed"); }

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
      lastSec.innerHTML = _secHeadHtml(label, _placeMap[p.placeKey]) + `<div class="gv-sec-grid"></div>`;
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

// ── 게스트 공유박스(/box) 영상 미리보기 = 스크롤 자동재생 (모바일엔 hover 없음) ──
//   PC hover 대체: 화면 _중앙 밴드_에 든 영상 중 가장 중앙에 가까운 1개만 muted 자동재생.
//   _hoverVid 단일 엘리먼트 공유 → 항상 1개만 재생(데이터·배터리 절약). raw 스트림 직결
//   (모바일 크롬·WebView2가 HEVC 인라인 재생 → 변환 0). 5초 캡 루프는 _startHoverPreview 그대로.
// 마우스(hover) 가능한 PC인지 = 데스크탑 박스는 hub처럼 hover 미리보기, 터치(모바일)는 스크롤 자동재생.
const _canHover = () => { try { return !!(window.matchMedia && window.matchMedia("(hover: hover) and (pointer: fine)").matches); } catch { return false; } };
let _boxVidIO = null;          // 박스 영상 셀 가시성 감시 (중앙 밴드)
const _boxVisVids = new Set(); // 현재 중앙 밴드에 든 영상 셀들
function _pickCenteredBoxVid(state) {
  if (state && state.get && state.get("selectMode")) { _stopHoverPreview(); return; }
  if (!_boxVisVids.size) { if (_hoverCellId != null) _stopHoverPreview(); return; }
  const vh = _scroller ? _scroller.clientHeight : (window.innerHeight || 0);
  const baseTop = _scroller ? _scroller.getBoundingClientRect().top : 0;
  const centerY = baseTop + vh / 2;
  let best = null, bestDist = Infinity;
  for (const el of _boxVisVids) {
    if (!el.isConnected) { _boxVisVids.delete(el); continue; }
    const r = el.getBoundingClientRect();
    const d = Math.abs((r.top + r.height / 2) - centerY);
    if (d < bestDist) { bestDist = d; best = el; }
  }
  if (!best) { if (_hoverCellId != null) _stopHoverPreview(); return; }
  if (String(best.dataset.photoId) === String(_hoverCellId)) return;  // 이미 재생 중 → 유지
  _startHoverPreview(best, state);
}
function _observeBoxVideo(el, state) {
  if (!_boxVidIO) {
    // 뷰포트 세로 중앙 ~30% 밴드(위·아래 35% 잘라냄)에 들어온 영상만 후보.
    _boxVidIO = new IntersectionObserver((entries) => {
      for (const e of entries) {
        if (e.isIntersecting) _boxVisVids.add(e.target);
        else _boxVisVids.delete(e.target);
      }
      _pickCenteredBoxVid(state);
    }, { root: _scroller, rootMargin: "-35% 0px -35% 0px", threshold: 0 });
  }
  _boxVidIO.observe(el);
}
function _teardownBoxVideoIO() {
  if (_boxVidIO) { _boxVidIO.disconnect(); _boxVidIO = null; }
  _boxVisVids.clear();
}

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

// 🆕 2026-06-17 움짤 hover — 정적 썸네일을 _원본 GIF/WebP_ 로 swap(브라우저 네이티브 애니).
//   원본 없음(외장하드 분리)이면 onerror 로 썸네일 복귀(사라짐 방지). 클립·ffmpeg 불필요.
function _startAnimHover(cell, state) {
  const img = cell.querySelector("img");
  if (!img) return;
  const pid = cell.dataset.photoId;
  const p = (window._gridState || []).find(x => String(x.id) === String(pid));
  if (!p) return;
  if (!img.dataset.thumbSrc) img.dataset.thumbSrc = img.src;   // 정적 썸네일 백업
  const origUrl = apiClient.getPhotoUrl
    ? apiClient.getPhotoUrl(state.get("token"), state.get("key"), p.path) : null;
  if (!origUrl) return;
  img.onerror = function () { img.onerror = null; _stopAnimHover(cell); };  // 오프라인 = 썸네일 복귀
  img.src = origUrl;
}
function _stopAnimHover(cell) {
  const img = cell.querySelector("img");
  if (img && img.dataset.thumbSrc) { img.onerror = null; img.src = img.dataset.thumbSrc; }
}

function _startHoverPreview(cell, state) {
  const pid = cell.dataset.photoId;
  const p = (window._gridState || []).find(x => String(x.id) === String(pid));
  if (!p || p.type !== "video") return;
  const token = state.get("token"), key = state.get("key");
  const needsTc = p.needsTranscode;
  // 🔴 모든 HEVC = 5초 클립으로 통일 (짧은 영상 전체변환 폐기 — 풀듀레이션 hover 강요 + 캐시 불안정).
  //   풀스크린은 클릭 시 본 변환(사용자 합의: 미리 봤으니 잠깐 대기 OK).
  // 🔴 2026-06-17: _모든_ 영상 hover = 5초 클립(h264 도 raw 대신 클립). 외장하드 분리해도 작동
  //   (raw 는 원본 필요라 오프라인서 죽음; 클립은 경로기반 캐시라 분리 후에도 서빙). 미굽 클립은
  //   백엔드가 원본 있을 때 on-demand 생성. getVideoPreviewClipUrl 없으면(게스트 박스) raw 폴백.
  const usingClip = (typeof apiClient.getVideoPreviewClipUrl === "function");
  let src = usingClip
    ? apiClient.getVideoPreviewClipUrl(token, key, p.path, _HOVER_PREVIEW_SEC)
    : apiClient.getVideoUrl(token, key, p.path);               // 폴백(게스트) → raw 5초 캡
  if (!src) return;

  const v = _ensureHoverVid();
  _hoverCellId = pid;
  try { v.poster = apiClient.getVideoSpriteUrl(token, key, p.path, 0); } catch {}
  // 클립 = 수동 반복(ended→currentTime=0; 캐시/스트림 모두 안전, 재요청·ffmpeg 0). raw 폴백 = native loop + 5초 캡.
  v.loop = !usingClip;
  v._manualLoop = usingClip;
  v._capSec = usingClip ? 0 : _HOVER_PREVIEW_SEC;
  v.src = src;
  cell.appendChild(v);
  const pp = v.play();
  if (pp && typeof pp.catch === "function") pp.catch(() => {});

  // 🔴 2026-06-17: 스피너 _제거_(사용자) — 클립 미완성이면 그냥 포스터만 보이고 조용히 대기.
  //   어차피 prewarm 이 곧 구워 → 사용자가 스피너 돌며 기다릴 이유 없음. 준비되면 재생.
  _clearHoverSpin();
}

// 셀 클릭 바인딩 (미바인딩만) — _appendCells / prependItems 공용.
function _bindCells(gridEl, state) {
  gridEl.querySelectorAll(".gv-cell:not([data-bound])").forEach(el => {
    el.setAttribute("data-bound", "1");
    // 영상 셀 미리보기 — 입력 방식으로 분기 (선택/담기 모드 땐 안 함):
    //   · 로컬 hub(데스크탑) 또는 마우스 있는 PC 박스 → hover 시 5초 클립
    //   · 터치(모바일) 박스 → 스크롤 중앙 자동재생 (hover 없으니 대체)
    if (el.classList.contains("is-video")) {
      const hub = _isLocalHub();
      if (hub || _canHover()) {
        el.addEventListener("mouseenter", () => {
          if (state.get("selectMode")) return;
          if (hub && shareCart.mode && shareCart.mode()) return;
          if (_hoverTimer) clearTimeout(_hoverTimer);
          _hoverTimer = setTimeout(() => _startHoverPreview(el, state), _HOVER_DELAY);
        });
        el.addEventListener("mouseleave", () => { _stopHoverPreview(); });
      } else {
        _observeBoxVideo(el, state);   // 모바일 박스 = 스크롤 자동재생
      }
    }
    // 🆕 2026-06-17 움짤(애니 GIF/WebP) hover = 원본으로 swap → 브라우저 네이티브 애니(클립 불필요).
    //   오프라인(원본 없음)이면 onerror 로 썸네일 복귀. 데스크탑/마우스 PC 만.
    else if (el.classList.contains("is-anim") && (_isLocalHub() || _canHover())) {
      el.addEventListener("mouseenter", () => {
        if (state.get("selectMode")) return;
        if (_isLocalHub() && shareCart.mode && shareCart.mode()) return;
        _startAnimHover(el, state);
      });
      el.addEventListener("mouseleave", () => { _stopAnimHover(el); });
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
      // 🔴 풀스크린 뒤로가기 시 _보던 위치_ 복원. (2026-06-10)
      //   로컬 허브 = 스크롤 숫자만(7천 배열 복사 X → 메모리 0). 게스트 = 페이징 복원도.
      //   메뉴 _전환_ 은 filterSig 가 달라 restoring=false → 맨 위(의도). 풀스크린 왕복만 복원.
      if (_isLocalHub()) {
        _savedSnapshot = {
          filterSig: _filterSig(state),
          scroll: _scroller ? _scroller.scrollTop : (window.scrollY || window.pageYOffset || 0),
        };
      } else {
        _savedSnapshot = {
          photos: (window._gridState || []).slice(),
          page: _page, hasMore: _hasMore,
          filterSig: _filterSig(state),
          scroll: window.scrollY || window.pageYOffset || 0,
        };
      }
      const { viewRouter } = await import("../core/view-router.js");
      // 연속촬영 커버 클릭 = 그 묶음만 뷰어로 스코프(params.items) → 격자 목록 안 건드림.
      const cover = (window._gridState || []).find(x => String(x.id) === String(photoId));
      if (cover && Array.isArray(cover._burst) && cover._burst.length > 1) {
        viewRouter.switch("fullscreen", { items: cover._burst, startIdx: 0, returnView: "grid" });
        return;
      }
      const all = (window._gridState || []).map(p => p.id);
      const idx = all.indexOf(photoId);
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

// ── justified-layout 옵션 (격자/스켈레톤 공용) ───────────────────
//   Fix 2026-05-29 (사용자+ChatGPT/Codex): maxItemsPerRow 제거 → 자연 알고리즘.
//   targetRowHeight ≈ width*0.55(폰)/0.22(PC). wide 단독 row = 모바일 전용(2026-05-30 3 AI).
//   naturalLastRow: 허브=구글포토식(마지막 줄 안 늘림), 공유앨범=꽉 채우기.
function _layoutOpts(containerWidth) {
  const isMobile = containerWidth < 600;
  const isTablet = containerWidth >= 600 && containerWidth < 1200;
  const targetRowHeight = isMobile
    ? Math.min(250, Math.max(210, Math.round(containerWidth * 0.55)))
    : isTablet ? 280
    : Math.min(320, Math.max(240, Math.round(containerWidth * 0.22)));
  const gap = isMobile ? 3 : isTablet ? 4 : 5;
  return {
    containerWidth,
    targetRowHeight,
    gap,
    maxItemsPerRow: 0,
    wideRatioThreshold: isMobile ? 1.55 : 0,
    maxRowHeight: isMobile ? Math.round(containerWidth * 0.72) : 360,
    minRowHeight: Math.round(targetRowHeight * 0.68),
    naturalLastRow: _isLocalHub() || _packed,   // packed(허브·게스트박스) = 부분행 자연너비(안 늘림)
  };
}
// 스켈레톤 항목/사진객체 → justifiedLayout 입력(없으면 4:3).
// 🔴 2026-06-18 (사용자): 가로로 긴 이미지(파노라마·와이드 캡쳐)가 한 줄을 꽉 채워 늘어지는 것 방지.
//   격자 셀 _비율만_ 클램프(이미지는 object-fit:cover 로 채워 가운데만 보임) → 풀스크린에선 원본 비율.
const _GRID_MAX_AR = 2.4;   // 가로:세로 최대 2.4:1 (그 이상은 캡)
const _GRID_MIN_AR = 0.5;   // 세로:가로 최대 1:2 (그 이상 세로면 캡)
function _dimsOf(p) {
  if (!(p && p.width && p.height)) return { aspectRatio: 4 / 3 };
  const ar = p.width / p.height;
  if (ar > _GRID_MAX_AR) return { width: _GRID_MAX_AR, height: 1 };
  if (ar < _GRID_MIN_AR) return { width: _GRID_MIN_AR, height: 1 };
  return { width: p.width, height: p.height };
}

// ── justified-layout 적용 ─────────────────────────────────────
// gridEl 의 모든 .gv-cell 에 대해 row-justified 위치/크기 계산
function _applyJustifiedLayout(gridEl) {
  if (!gridEl) return;
  const cells = Array.from(gridEl.querySelectorAll(".gv-cell"));
  if (cells.length === 0) return;
  const photos = window._gridState || [];
  // packed = 섹션(gv-sec)이 width:auto 라 자기 너비를 못 씀 → _전체 격자_ 너비를 justified 타깃으로
  //   (행 계산은 풀폭, naturalLastRow 로 부분행만 자연너비 → 이후 섹션을 콘텐츠 너비로 줄임).
  const widthEl = _packed ? (gridEl.closest(".gv-grid") || gridEl) : gridEl;
  const containerWidth = _getStableGridWidth(widthEl);

  // photoId → photo metadata 빠른 lookup
  const byId = new Map();
  for (const p of photos) byId.set(p.id, p);

  // cells 순서대로 dimensions 수집
  const items = cells.map(cell => _dimsOf(byId.get(cell.dataset.photoId)));

  const result = justifiedLayout(items, _layoutOpts(containerWidth));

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
  // 🔴 packed(게스트 박스): 섹션을 _콘텐츠 너비_ 로 → flex-wrap 으로 적은 날 여러 개 나란히.
  if (_packed) {
    let w = 0;
    for (const b of result.boxes) { if (b) { const e = b.x + b.w; if (e > w) w = e; } }
    w = Math.ceil(w);
    gridEl.style.width = w + "px";
    const sec = gridEl.closest(".gv-sec");
    if (sec) sec.style.width = w + "px";
  }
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

// ══ 가상 타임라인 (로컬 허브 전용) ═══════════════════════════════
//   스켈레톤(전체 항목 메타)으로 날짜 섹션 높이를 미리 계산 → 전체 스크롤 길이 즉시 확정.
//   보이는 섹션만 IntersectionObserver 로 셀 렌더(나머지는 빈 높이만). 연도 스크럽 점프.

// gridEl 의 실제 스크롤 조상(없으면 뷰포트=null).
function _scrollerOf(el) {
  let n = el && el.parentElement;
  while (n && n !== document.body && n !== document.documentElement) {
    const s = getComputedStyle(n);
    if (/(auto|scroll)/.test(s.overflowY) && n.scrollHeight > n.clientHeight + 4) return n;
    n = n.parentElement;
  }
  return null;
}

// 스켈레톤 목록 → 날짜 섹션 DOM(헤더+빈 격자, 높이만 미리 계산)을 _전부_ 생성.
//   셀은 안 그림(_renderSection 이 가시 진입 시 채움). _sections 에 디스크립터 적재.
function _buildSkeletonSections(container, list) {
  const gridEl = container.querySelector(".gv-grid");
  if (!gridEl) return;
  gridEl.style.position = gridEl.style.position || "relative";
  gridEl.innerHTML = "";
  _sections = [];
  const mode = _groupMode();
  const monthDividers = (mode === "taken");
  // 🔴 구글식 패킹 = 촬영일 모드만. 최근(added)은 같은날 빡빡해서 제외(사용자 결정).
  _packed = (mode === "taken");
  gridEl.classList.toggle("gv-packed", _packed);
  const opts = _layoutOpts(_getStableGridWidth(gridEl));

  let lastMonthKey = null, curSec = null, curItems = null, curLabel = null, curStart = 0, curPlace = null;
  const flush = () => {
    if (!curSec) return;
    const result = justifiedLayout(curItems.map(_dimsOf), opts);
    const grid = curSec.querySelector(".gv-sec-grid");
    grid.style.height = result.containerHeight + "px";
    if (_packed) {   // 블록을 _콘텐츠 너비_ 로 → 적은 날은 좁아져 한 줄에 여러 날 패킹.
      let w = 0;
      for (const b of result.boxes) { const e = b.x + b.w; if (e > w) w = e; }
      w = Math.ceil(w);
      grid.style.width = w + "px";
      curSec.style.width = w + "px";
    }
    _sections.push({ sec: curSec, grid, items: curItems, boxes: result.boxes, rendered: false, startIndex: curStart });
  };
  list.forEach((p, i) => {
    const ts = _tsOf(p, mode);
    if (monthDividers) {
      const mk = _monthKey(ts);
      if (mk !== lastMonthKey) {   // 월 경계 = full-width divider → 5월/6월 절대 안 섞임.
        flush(); curSec = null; curLabel = null; curPlace = null;
        const md = document.createElement("div");
        md.className = "gv-month";
        md.dataset.mk = mk;
        md.innerHTML = `<span class="gv-month-title">${_esc(_monthLabel(ts))}</span>`;
        gridEl.appendChild(md);
        lastMonthKey = mk;
      }
    }
    const label = _dateLabel(ts, mode);
    // 장소 경계: _둘 다 위치값이 있고 다를 때만_ 분리(위치 없는 사진은 가르지 않음).
    const place = _packed ? (p.placeKey || null) : null;
    const placeBreak = _packed && curPlace && place && place !== curPlace;
    if (!curSec || curLabel !== label || placeBreak) {
      flush();
      curSec = document.createElement("div");
      curSec.className = "gv-sec";
      curSec.dataset.label = label;
      curSec.innerHTML = _secHeadHtml(label, _placeMap[p.placeKey]) + `<div class="gv-sec-grid"></div>`;
      gridEl.appendChild(curSec);
      curLabel = label; curItems = []; curStart = i; curPlace = place;
    }
    if (place) curPlace = place;   // 블록의 '알려진 장소' 갱신(다음 장소 경계 판정용)
    curItems.push(p);
  });
  flush();
}

// 섹션 셀 렌더 (가시 진입) — 기존 _cellHtml/_bindCells 재사용, 미리 계산한 boxes 적용.
function _renderSection(s) {
  if (!s || s.rendered) return;
  s.rendered = true;
  const token = _state.get("token"), key = _state.get("key");
  const selectMode = !!_state.get("selectMode");
  const selected = _state.get("selected") || new Set();
  s.grid.innerHTML = s.items.map(p => _cellHtml(p, token, key, selected.has(p.id), selectMode)).join("");
  const cells = s.grid.children;
  for (let i = 0; i < cells.length; i++) {
    const b = s.boxes[i]; if (!b) continue;
    const c = cells[i];
    c.style.position = "absolute";
    c.style.left = b.x + "px"; c.style.top = b.y + "px";
    c.style.width = b.w + "px"; c.style.height = b.h + "px";
  }
  _bindCells(s.grid, _state);
  _fillDurations(_mounted);
}
function _unrenderSection(s) {
  if (!s || !s.rendered) return;
  s.rendered = false;
  // 🔴 2026-06-17: 화면 밖으로 나간 섹션 = innerHTML="" 만 하면 <img> 는 떨어져 나가지만
  //   디코딩한 비트맵은 GC/크로미움 이미지캐시가 게으르게 잡고 있어 _머무는 중_ 작업메모리가
  //   계속 차오름(갈수록 느려짐). unmount(1755)와 동일하게 제거 _직전_ 1x1 로 덮어써 즉시 해제.
  //   재진입 시 _renderSection 이 어차피 셀을 새로 그리므로(929) 부작용/추가비용 0.
  try {
    const imgs = s.grid.querySelectorAll("img");
    for (let i = 0; i < imgs.length; i++) { imgs[i].removeAttribute("srcset"); imgs[i].src = _BLANK_PX; }
  } catch (_) {}
  s.grid.innerHTML = "";   // 높이는 유지(빈 자리) → 스크롤 길이 불변
}

// 🔴 2026-06-13: 새로 도착한 사진은 width/height(EXIF)가 아직 DB에 없어 4:3로 깔리고
//   썸네일이 엉뚱한 칸 모양에 늘어나 흐릿/찌그러져 보임(새로고침해야 정상). 썸네일이 로드되면
//   naturalWidth/Height 로 실제 치수를 알 수 있으니 채우고 _해당 섹션의 boxes까지_ 재계산 →
//   새로고침 없이 자동 교정 + 스크롤 away/back 에도 유지(s.boxes 갱신).
let _dimsFixTimer = null;
const _dimsFixDirty = new Set();
function _recomputeSection(s, gridEl) {
  if (!s || !gridEl) return;
  const opts = _layoutOpts(_getStableGridWidth(gridEl));
  const result = justifiedLayout(s.items.map(_dimsOf), opts);
  s.boxes = result.boxes;
  s.grid.style.height = result.containerHeight + "px";
  if (_packed) {
    let w = 0;
    for (const b of result.boxes) { const e = b.x + b.w; if (e > w) w = e; }
    w = Math.ceil(w);
    s.grid.style.width = w + "px";
    s.sec.style.width = w + "px";
  }
  if (s.rendered) {   // 렌더돼 있으면 셀 위치/크기 즉시 갱신
    const cells = s.grid.children;
    for (let i = 0; i < cells.length; i++) {
      const b = s.boxes[i]; if (!b) continue;
      const c = cells[i];
      c.style.left = b.x + "px"; c.style.top = b.y + "px";
      c.style.width = b.w + "px"; c.style.height = b.h + "px";
    }
  }
}
function _flushDimsFix() {
  _dimsFixTimer = null;
  for (const s of _dimsFixDirty) {
    const gridEl = s.grid && s.grid.closest(".gv-grid");
    if (gridEl) _recomputeSection(s, gridEl);
  }
  _dimsFixDirty.clear();
}
function _onThumbLoad(e) {
  const img = e.target;
  if (!img || img.tagName !== "IMG") return;
  const cell = img.closest && img.closest(".gv-cell");
  if (!cell) return;
  const p = (window._gridState || []).find(x => String(x.id) === String(cell.dataset.photoId));
  if (!p || p.type === "video" || (p.width && p.height)) return;   // 영상 sprite·기존 치수는 제외
  const w = img.naturalWidth, h = img.naturalHeight;
  if (!w || !h) return;
  p.width = w; p.height = h;                                        // 썸네일의 실제 치수 주입
  const secGrid = cell.closest(".gv-sec-grid");
  const s = secGrid && _sections.find(x => x.grid === secGrid);
  if (s) _dimsFixDirty.add(s);
  if (_dimsFixTimer) clearTimeout(_dimsFixTimer);
  _dimsFixTimer = setTimeout(_flushDimsFix, 120);   // 배치 로드 → 1회 재배치(디바운스)
}

// 가시 섹션만 렌더/언렌더 (root=실제 스크롤러, 위아래 1200px 선렌더).
function _setupSectionIO() {
  if (_io) { _io.disconnect(); _io = null; }
  _sectionByEl = new Map();
  _io = new IntersectionObserver((entries) => {
    for (const e of entries) {
      const s = _sectionByEl.get(e.target);
      if (!s) continue;
      if (e.isIntersecting) _renderSection(s);
      else _unrenderSection(s);
    }
  }, { root: _scroller, rootMargin: "1200px 0px 1200px 0px" });
  for (const s of _sections) { _sectionByEl.set(s.sec, s); _io.observe(s.sec); }
}

// 🆕 2026-06-23 [빈화면 버그 안전망] IntersectionObserver 의 _초기 비동기 콜백_ 이 (외부 사진→뒤로
//   등으로 격자가 첫 마운트되거나 창 리사이즈 직후) 상단 섹션을 못 칠하면 빈 격자가 뜬다.
//   → 마운트/스크롤복원 직후 _현재 보이는 섹션을 직접 렌더_ (옵저버와 독립. _renderSection 은 멱등이라
//   옵저버가 나중에 또 불러도 부작용 0). rootMargin(1200) 동일하게 선렌더.
function _renderVisibleSectionsNow() {
  try {
    if (!_scroller || !Array.isArray(_sections)) return;
    const sr = _scroller.getBoundingClientRect();
    const vh = _scroller.clientHeight || sr.height || window.innerHeight || 800;
    for (const s of _sections) {
      if (!s || s.rendered || !s.sec) continue;
      const r = s.sec.getBoundingClientRect();
      if ((r.bottom - sr.top) >= -1200 && (r.top - sr.top) <= vh + 1200) _renderSection(s);
    }
  } catch (_) {}
}

// 리사이즈 → 폭 변동에 맞춰 모든 섹션 높이 재계산(+렌더된 셀 재배치).
function _relayoutVirtual() {
  const gridEl = _mounted && _mounted.querySelector(".gv-grid");
  if (!gridEl || !_sections.length) return;
  const opts = _layoutOpts(_getStableGridWidth(gridEl));
  for (const s of _sections) {
    const result = justifiedLayout(s.items.map(_dimsOf), opts);
    s.boxes = result.boxes;
    s.grid.style.height = result.containerHeight + "px";
    if (_packed) {
      let w = 0;
      for (const b of result.boxes) { const e = b.x + b.w; if (e > w) w = e; }
      w = Math.ceil(w);
      s.grid.style.width = w + "px";
      s.sec.style.width = w + "px";
    }
    if (s.rendered) {
      const cells = s.grid.children;
      for (let i = 0; i < cells.length; i++) {
        const b = s.boxes[i]; if (!b) continue;
        const c = cells[i];
        c.style.left = b.x + "px"; c.style.top = b.y + "px";
        c.style.width = b.w + "px"; c.style.height = b.h + "px";
      }
    }
  }
  _scrubRecalc();   // 높이 변동 → 마커/범위 재계산
}

// ── 연도/월 스크러버 (구글 포토식, 픽셀/스크롤 기반) ──────────────
//   • 현재 위치 실선 + 스크롤하면 연·월 말풍선이 실선을 따라 이동
//   • 레일 위 hover 만 해도 그 위치의 연·월 미리보기(클릭 전에 어디로 갈지 보임)
//   • 드래그 = 연속 스크럽. 우측 가장자리 hover/스크롤 시 표시.
//   월=점(dot), 연도=라벨. 위치 = 각 달 첫 섹션의 _실제 스크롤 오프셋_ 비율.
function _scRange() {
  return _scroller
    ? Math.max(1, _scroller.scrollHeight - _scroller.clientHeight)
    : Math.max(1, (document.documentElement.scrollHeight || 0) - window.innerHeight);
}
function _scTop() {
  return _scroller ? _scroller.scrollTop : (window.scrollY || document.documentElement.scrollTop || 0);
}
function _scSet(y) { try { if (_scroller) _scroller.scrollTop = y; else window.scrollTo(0, y); } catch (_) {} }
function _elemOffset(el) {
  const base = _scroller ? _scroller.getBoundingClientRect().top : 0;
  return el.getBoundingClientRect().top - base + _scTop();
}
function _monthAtScroll(y) {
  let chosen = _scrubBuckets[0];
  for (const b of _scrubBuckets) { if (b.top <= y + 2) chosen = b; else break; }
  return chosen;
}
function _scrubArmHide() {
  if (_scrubberHideTimer) clearTimeout(_scrubberHideTimer);
  _scrubberHideTimer = setTimeout(() => {
    if (_scrubberEl && !_scrubDragging && !_scrubHovering) {
      _scrubberEl.classList.remove("show");
      if (_scrubBubble) _scrubBubble.classList.remove("show");
    }
  }, 1400);
}
function _scrubFlash() { if (!_scrubberEl) return; _scrubberEl.classList.add("show"); _scrubArmHide(); }
// 현재 스크롤 위치 → 실선 위치 + (hover/드래그 아니면) 말풍선=현재 연·월.
function _scrubUpdateCurrent() {
  if (!_scrubLine) return;
  const frac = Math.max(0, Math.min(1, _scTop() / _scrubRange));
  _scrubLine.style.top = (frac * 100) + "%";
  if (!_scrubHovering && !_scrubDragging) {
    const b = _monthAtScroll(_scTop());
    if (b) { _scrubBubble.textContent = `${b.y}년 ${b.m}월`; _scrubBubble.style.top = (frac * 100) + "%"; }
  }
}
// 스크롤 시 호출(메인 스크롤 핸들러에서) — 실선·말풍선 갱신 + 잠깐 표시.
function _scrubOnScroll() {
  if (!_scrubberEl) return;
  _scrubUpdateCurrent();
  _scrubberEl.classList.add("show");
  if (!_scrubHovering) _scrubBubble.classList.add("show");
  _scrubArmHide();
}
// 섹션 오프셋·범위 재계산 + 마커 위치 갱신(빌드/리사이즈 후). 높이는 스켈레톤서 확정이라 안정.
function _scrubRecalc() {
  if (!_scrubberEl || !_scrubBuckets.length) return;
  _scrubRange = _scRange();
  for (const b of _scrubBuckets) {
    b.top = _elemOffset(b.sec);
    if (b.el) b.el.style.top = (Math.max(0, Math.min(1, b.top / _scrubRange)) * 100).toFixed(3) + "%";
  }
  _scrubUpdateCurrent();
}

function _buildScrubber(container, list) {
  if (_scrubberEl) { _scrubberEl.remove(); _scrubberEl = null; }
  if (_scrubMoveHandler) { window.removeEventListener("mousemove", _scrubMoveHandler); _scrubMoveHandler = null; }
  _scrubBuckets = []; _scrubLine = null; _scrubBubble = null; _scrubHovering = false;
  const mode = _groupMode();
  const seenM = new Set();
  for (const s of _sections) {
    const ts = _tsOf(s.items[0], mode);
    if (!ts) continue;                          // 날짜 미상 = 스크러버 제외
    const d = new Date(ts * 1000);
    if (isNaN(d.getTime())) continue;
    const y = d.getFullYear(), m = d.getMonth() + 1, key = y + "-" + m;
    if (!seenM.has(key)) { seenM.add(key); _scrubBuckets.push({ y, m, sec: s.sec, top: 0, el: null }); }
  }
  if (_scrubBuckets.length < 2) { _scrubBuckets = []; return; }   // 한 달뿐이면 불필요

  const rail = document.createElement("div");
  rail.className = "gv-scrub";
  rail.innerHTML = `<div class="gv-scrub-hit"></div><div class="gv-scrub-line"></div><div class="gv-scrub-bubble"></div>`;
  let lastYear = null;
  for (const b of _scrubBuckets) {
    const el = document.createElement("span");
    if (b.y !== lastYear) { el.className = "gv-scrub-yr"; el.textContent = b.y; lastYear = b.y; }
    else { el.className = "gv-scrub-dot"; }
    rail.appendChild(el);
    b.el = el;
  }
  container.appendChild(rail);
  _scrubberEl = rail;
  _scrubLine = rail.querySelector(".gv-scrub-line");
  _scrubBubble = rail.querySelector(".gv-scrub-bubble");
  const hit = rail.querySelector(".gv-scrub-hit");

  const fracOf = (clientY) => {
    const r = rail.getBoundingClientRect();
    return Math.max(0, Math.min(1, (clientY - r.top) / (r.height || 1)));
  };
  // hover 미리보기 = 커서 위치의 연·월(스크롤 안 함).
  const preview = (clientY) => {
    const frac = fracOf(clientY);
    const b = _monthAtScroll(frac * _scrubRange);
    if (!b) return;
    _scrubBubble.textContent = `${b.y}년 ${b.m}월`;
    _scrubBubble.style.top = (frac * 100) + "%";
    _scrubBubble.classList.add("show");
  };
  // 드래그 = 연속 스크럽(실제 스크롤 이동).
  const scrubTo = (clientY) => { _scSet(fracOf(clientY) * _scrubRange); preview(clientY); };

  hit.addEventListener("pointerenter", () => { _scrubHovering = true; _scrubberEl.classList.add("show"); });
  hit.addEventListener("pointerleave", () => {
    if (_scrubDragging) return;
    _scrubHovering = false;
    _scrubBubble.classList.remove("show");
    _scrubArmHide();
  });
  hit.addEventListener("pointermove", (e) => { if (_scrubDragging) scrubTo(e.clientY); else preview(e.clientY); });
  hit.addEventListener("pointerdown", (e) => {
    _scrubDragging = true; _scrubHovering = true;
    _scrubberEl.classList.add("show", "dragging");
    try { hit.setPointerCapture(e.pointerId); } catch (_) {}
    scrubTo(e.clientY);
    e.preventDefault();
  });
  const endDrag = () => { _scrubDragging = false; _scrubHovering = false; _scrubberEl.classList.remove("dragging"); _scrubArmHide(); };
  hit.addEventListener("pointerup", endDrag);
  hit.addEventListener("pointercancel", endDrag);

  // 마우스가 우측 가장자리 → 레일 표시(content 안 가리게 window 에서 감지).
  _scrubMoveHandler = (e) => { if (e.clientX >= window.innerWidth - 72) _scrubFlash(); };
  window.addEventListener("mousemove", _scrubMoveHandler, { passive: true });

  // 레이아웃 확정 후 오프셋·마커 위치 계산.
  requestAnimationFrame(() => requestAnimationFrame(_scrubRecalc));
}

async function _mountLocal(container, state, params = {}) {
  const mySeq = ++_mountSeq;   // 이 마운트 세대 — await 후 더 새 마운트/언마운트면 폐기
  const sig = _filterSig(state);
  // 🔴 fresh build (뷰 캐시 폐기). 풀스크린 왕복(같은 필터)이면 스크롤 위치만 복원,
  //   메뉴 _전환_(다른 필터)이면 맨 위. DOM 보관 없음 = 메모리 0. (2026-06-10)
  const restoring = !!(_savedSnapshot && _savedSnapshot.filterSig === sig);
  const savedScroll = restoring ? (_savedSnapshot.scroll || 0) : 0;
  _savedSnapshot = null;
  _lastScrollTop = 0;
  let _cardsReady = null;   // 회상/하이라이트 비동기 삽입 완료 Promise (스크롤 2차 복원용)
  // 로컬 허브엔 공유앨범식 하위폴더 없음 → getSubfolders 생략(불필요한 지연 제거).

  container.innerHTML = `
    <div class="gv-root">
      ${_renderHeader(state)}
      <div class="gv-index-banner" id="gv-index-banner" hidden></div>
      <div class="gv-grid"></div>
    </div>`;
  // 🔴 격자 fetch+빌드 동안 검정 격자 대신 스피너 (셸이 view-router 스피너를 교체했으므로
  //   여기서 이어줌). 렌더 완료 시 _killSpin 으로 제거. (2026-06-10)
  const _spin = document.createElement("div");
  _spin.className = "cb-loading-overlay";
  _spin.innerHTML = `<div class="cb-spinner"></div>`;
  container.appendChild(_spin);
  const _killSpin = () => { try { _spin.remove(); } catch (_) {} };

  // 스켈레톤(전체 목록) 1회 로드 → 페이징 없음. 풀스크린도 이 전체 목록으로 네비.
  // 🔴 2026-06-17: 풀스크린 _뒤로가기(restore)_ 시엔 getSkeleton 재fetch _생략_ → 캐시된
  //   window._gridState 그대로 복원해 즉시 격자 표시. (EXIF 중엔 skeleton 읽기가 단일 DB락에
  //   6 EXIF워커 뒤로 막혀 ~4초 지연됐음. 이미 본 목록을 다시 받을 이유 0.)
  let list;
  if (params.restore && Array.isArray(window._gridState) && window._gridState.length) {
    list = window._gridState;
  } else {
    let raw = [];
    try { raw = await apiClient.getSkeleton(); }
    catch (e) { console.warn("[grid] skeleton load failed", e); }
    try { if (apiClient.getPlacesMap) _placeMap = await apiClient.getPlacesMap() || {}; } catch (_) {}
    // 🔴 2026-06-17 story(하이라이트) 모드 = 전체 media 스켈레톤을 story.ids 로 거름(hub 내부 보기).
    const _story = (getLocalFilter() || {}).story;
    if (_story && Array.isArray(_story.ids) && _story.ids.length) {
      const idset = new Set(_story.ids.map(String));
      raw = raw.filter(it => idset.has(String(it.id)));
    }
    // 연속촬영 묶음 = 커버 1장으로 접어서 격자/네비/스크럽 모두 동일 목록 사용(인덱스 정합).
    list = _groupBursts(raw, _groupMode());
    window._gridState = list;
  }
  state.set({ photos: list, hasMore: false, scrollDirection: "idle" });

  // 🔴 2026-06-18: getSkeleton await 동안 다른 메뉴(문서 등)로 전환됐으면 이 격자 빌드를 _폐기_ →
  //   stale 격자가 새 뷰를 덮어써 빈화면 뜨던 버그. (element 재사용이라 세대 비교가 정답.)
  if (mySeq !== _mountSeq) { _killSpin(); return; }

  // 빈 화면 규칙 (전역 0 → 온보딩 / 이 분류만 0 → 안내)
  if (list.length === 0) {
    let total = 0;
    try { const m = await apiClient.getMeta(); total = m.total || 0; } catch (_) {}
    if (total === 0) {
      _killSpin();
      const { viewRouter } = await import("../core/view-router.js");
      await viewRouter.switch("import", { empty: true });
      return;
    }
    const gridEl = container.querySelector(".gv-grid");
    if (gridEl) gridEl.innerHTML = `<div class="gv-empty-msg">이 분류엔 아직 항목이 없어요.</div>`;
  } else {
    const gridEl = container.querySelector(".gv-grid");
    _scroller = _scrollerOf(gridEl);
    _buildSkeletonSections(container, list);
    // 🔴 2026-06-17 story(하이라이트)/장소 모드 = 상단에 '← 전체' + 제목 바. 뒤로 = 원래 화면으로.
    //   (사이드바 사진/영상 클릭도 setLocalFilter 로 자동 해제 — 별도 처리 불필요.)
    //   🔴 2026-06-18 장소도 동일 패턴: '← 전체 (장소이름)' + 뒤로 가면 장소 타일로 복귀(일반 하이라이트 박스처럼).
    const _storyF = (getLocalFilter() || {}).story;
    const _placeF = (getLocalFilter() || {}).place;
    if (_storyF || _placeF) {
      const _barTitle = _storyF ? (_storyF.title || "추억") : _placeF;
      const _backToPlaces = !!_placeF && !_storyF;
      const root = container.querySelector(".gv-root");
      if (root && !root.querySelector(".gv-story-bar")) {
        const bar = document.createElement("div");
        bar.className = "gv-story-bar";
        bar.style.cssText = "display:flex;align-items:center;gap:12px;padding:12px 18px 4px;";
        bar.innerHTML = `<button type="button" class="gv-story-back" style="background:rgba(127,127,127,.16);border:none;border-radius:18px;padding:7px 14px;font-size:14px;cursor:pointer;color:inherit;">← 전체</button><span style="font-size:20px;font-weight:700;">${_esc(_barTitle)}</span>`;
        root.insertBefore(bar, gridEl);
        bar.querySelector(".gv-story-back").addEventListener("click", async () => {
          const { viewRouter } = await import("../core/view-router.js");
          if (_backToPlaces) {
            setLocalFilter({ type: "media", view: "taken" });   // 장소 필터 해제
            viewRouter.switch("places");                        // 장소 타일로 복귀
          } else {
            setLocalFilter({ type: "media", view: "taken" });   // story 해제 = 전체로
            viewRouter.switch("grid");
          }
        });
      }
    }
    // 썸네일 로드 시 치수 누락분(새 도착 사진 등) 자동 교정 — load 는 버블 안 해 capture 로 위임.
    gridEl.addEventListener("load", _onThumbLoad, true);
    // 🔴 2026-06-16: 그리드 안 배너 → 셸 전역 작업현황 위젯(#cbx-bgwork)으로 대체.
    //   (스크롤 시 사라지던 문제 + 모든 단계 큐 표시 요구 → local-shell._installProgressWidget)
    _setupSectionIO();
    // 🆕 옵저버 초기 콜백 누락(외부 사진→뒤로/창 리사이즈 직후) 대비 — 보이는 섹션 직접 렌더(안전망).
    requestAnimationFrame(() => { _renderVisibleSectionsNow(); requestAnimationFrame(_renderVisibleSectionsNow); });
    _buildScrubber(container, list);
    // 하이라이트/회상 카드 — 촬영일 타임라인에서만. 세션 캐시 있으면 _동기_ 렌더(불쑥 없이
    //   자리 잡힘), 없으면 1회 fetch→캐시→렌더(첫 진입만 비동기). 메뉴 열 때마다 재fetch X.
    //   🔴 2026-06-13: 영상 메뉴는 사진 회상 카드 제외(어색) — 사진 메뉴에서만.
    if (_groupMode() === "taken" && (getLocalFilter() || {}).type !== "video"
        && !(getLocalFilter() || {}).story && !(getLocalFilter() || {}).place) {   // 🔴 2026-06-18 장소 필터 시 하이라이트 숨김(전역 카드라 장소와 무관)
      if (_highlightsCache !== null && _memoriesCache !== null) {
        _renderHighlights(container, _highlightsCache);
        if (_memoriesCache.length) _renderMemories(container, _memoriesCache);
        _cardsReady = Promise.resolve();   // 이미 자리 잡힘
      } else {
        _cardsReady = Promise.all([
          apiClient.getHighlights().then(groups => {
            _highlightsCache = groups || [];
            if (_virtual && _mounted === container) _renderHighlights(container, _highlightsCache);
          }).catch(() => { _highlightsCache = _highlightsCache || []; }),
          // 🧠 최상단 회상 카드 (몇 년 전 오늘 등). 격자 맨 위.
          Promise.resolve(apiClient.getMemories?.()).then(cards => {
            _memoriesCache = cards || [];
            if (_memoriesCache.length && _virtual && _mounted === container) _renderMemories(container, _memoriesCache);
          }).catch(() => { _memoriesCache = _memoriesCache || []; }),
        ]);
      }
    }
  }

  // floatingMenu + 스크롤/리사이즈 핸들러
  _attachViewHandlers(container, state);

  // 스켈레톤 섹션 높이가 잡히고 IO 가 상단 셀을 칠한 뒤 스피너 제거 (검정 깜빡임 방지).
  requestAnimationFrame(() => requestAnimationFrame(_killSpin));

  // 🔴 풀스크린 뒤로가기 → 보던 위치로 복원 (fresh build 후 스크롤 점프 → IO 가 그 위치 렌더).
  //   회상/하이라이트 카드는 _비동기로 격자 위_ 에 삽입돼 높이를 바꾼다. savedScroll 은 카드가
  //   있던 레이아웃 기준이므로, 카드 삽입 _전_ 에만 복원하면 그 높이만큼 어긋나고(클램프 시 누적
  //   드리프트=반칸씩 밀림) → 1차(즉시·근사) + 카드 삽입 _후_ 2차(정확)로 두 번 복원. (2026-06-10)
  if (restoring && savedScroll) {
    const _restore = () => {
      try { if (_scroller) _scroller.scrollTop = savedScroll; else window.scrollTo(0, savedScroll); } catch (_) {}
      _renderVisibleSectionsNow();   // 🆕 복원 위치의 섹션도 직접 렌더(옵저버 누락 안전망)
    };
    requestAnimationFrame(() => requestAnimationFrame(_restore));           // 1차: 즉시(근사)
    if (_cardsReady) _cardsReady.then(() => requestAnimationFrame(_restore)); // 2차: 카드 삽입 후(정확)
  }
}

// floatingMenu + 스크롤/리사이즈 핸들러 설치 — 최초 빌드와 캐시 재개가 공유.
function _attachViewHandlers(container, state) {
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

  // 스크롤 = floatingMenu show/hide + 스크러버 표시 (페이징 없음 — IO 가 렌더 담당).
  _scrollHandler = (e) => {
    const target = e.target === document
      ? (document.scrollingElement || document.documentElement)
      : (e.target.scrollTop !== undefined ? e.target : (document.scrollingElement || document.documentElement));
    const scrollTop = target.scrollTop || window.scrollY || 0;
    let dir = state.get("scrollDirection") || "idle";
    if (scrollTop > _lastScrollTop + 2) dir = "down";
    else if (scrollTop < _lastScrollTop - 2) dir = "up";
    _lastScrollTop = scrollTop;
    if (dir !== state.get("scrollDirection")) {
      state.set({ scrollDirection: dir });
      if (dir === "up" && scrollTop > 200) floatingMenu.show();
      else floatingMenu.hide();
    }
    _scrubOnScroll();
  };
  container.addEventListener("scroll", _scrollHandler, { passive: true });
  window.addEventListener("scroll", _scrollHandler, { passive: true });

  // 리사이즈 → 섹션 높이 재계산
  _onResize = () => {
    if (_resizeRafId) cancelAnimationFrame(_resizeRafId);
    _resizeRafId = requestAnimationFrame(() => { _relayoutVirtual(); _resizeRafId = null; });
  };
  window.addEventListener("resize", _onResize, { passive: true });
}

// ── 월별 하이라이트 카드 (월 구분선 아래) ────────────────────────
//   백엔드 휴리스틱 스토리를 가로 카드로. 클릭 = 임시 공유박스 발급 → 별도 팝업 창(/box/{key}).
function _renderHighlights(container, groups) {
  if (!groups || !groups.length) return;
  const gridEl = container.querySelector(".gv-grid");
  if (!gridEl) return;
  // 🔴 추억 배너 2줄 중복 버그 fix (2026-06-10): 도착/재마운트로 두 번 이상 호출되면
  //   insertAdjacentElement 가 매번 새 .gv-hl 행을 쌓아 2줄이 됨. 재삽입 전 기존 행 제거 → idempotent.
  gridEl.querySelectorAll(".gv-hl").forEach(el => el.remove());
  _hlStories = {};
  for (const g of groups) {
    let month;
    try { month = gridEl.querySelector(`.gv-month[data-mk="${(window.CSS && CSS.escape) ? CSS.escape(g.key) : g.key}"]`); }
    catch (_) { month = null; }
    if (!month || !g.stories || !g.stories.length) continue;
    let cards = "";
    for (const s of g.stories) {
      _hlStories[s.id] = { title: s.title, itemIds: s.itemIds };
      const cover = (s.coverIds && s.coverIds[0]) ? `/api/main/thumb?id=${s.coverIds[0]}` : "";  // 🆕 작은 썸(2048 불필요·C: 프리뷰 생성 방지)
      cards += `<button class="gv-hl-card" type="button" data-story="${_esc(s.id)}">
        <img class="gv-hl-cover" loading="lazy" src="${cover}" onerror="this.style.opacity=0">
        <div class="gv-hl-grad"></div>
        <div class="gv-hl-meta"><div class="gv-hl-title">${_esc(s.title)}</div><div class="gv-hl-sub">하이라이트 ${s.count}장</div></div>
      </button>`;
    }
    const row = document.createElement("div");
    row.className = "gv-hl";
    row.innerHTML = _hlRowHtml(cards);
    month.insertAdjacentElement("afterend", row);   // 월 divider 바로 아래(첫 날짜 섹션 앞)
    row.querySelectorAll(".gv-hl-card").forEach(b => b.addEventListener("click", () => _hlOpen(b.dataset.story)));
    _bindHlArrows(row);
  }
  _scrubRecalc();   // 카드 줄 삽입으로 섹션 위치 바뀜 → 스크러버 오프셋 재계산
}
// 회상 카드(몇 년 전 오늘 등) — 격자 _맨 위_ 에 렌더. .gv-hl-card 스타일 재사용,
//   단 컨테이너는 .gv-mem (per-month _renderHighlights 의 .gv-hl 제거에 안 휩쓸리게). (2026-06-10)
function _renderMemories(container, cards) {
  const gridEl = container.querySelector(".gv-grid");
  if (!gridEl) return;
  gridEl.querySelectorAll(".gv-mem").forEach(el => el.remove());   // idempotent
  if (!cards || !cards.length) return;
  let html = "";
  for (const c of cards) {
    _memStories[c.id] = { title: c.title, itemIds: c.itemIds };
    const cover = (c.coverIds && c.coverIds[0]) ? `/api/main/thumb?id=${c.coverIds[0]}` : "";  // 🆕 작은 썸(2048 불필요·C: 프리뷰 생성 방지)
    html += `<button class="gv-hl-card" type="button" data-story="${_esc(c.id)}">
      <img class="gv-hl-cover" loading="lazy" src="${cover}" onerror="this.style.opacity=0">
      <div class="gv-hl-grad"></div>
      <div class="gv-hl-meta"><div class="gv-hl-title">${_esc(c.title)}</div><div class="gv-hl-sub">${c.count}장</div></div>
    </button>`;
  }
  const row = document.createElement("div");
  row.className = "gv-mem";
  row.innerHTML = _hlRowHtml(html);
  gridEl.insertBefore(row, gridEl.firstChild);   // 격자 맨 위
  row.querySelectorAll(".gv-hl-card").forEach(b => b.addEventListener("click", () => _hlOpen(b.dataset.story)));
  _bindHlArrows(row);
}

// 🔴 2026-06-11 #2: 하이라이트 배너 = 구글 포토식 _슬라이딩 화살표_ (스크롤바 폐기).
//   스크롤바가 카드 하단(얼굴)을 가로질러 보기 싫던 문제 → 스크롤바 숨김 + hover 시 ‹ › 노출.
function _hlRowHtml(cards) {
  return '<button class="gv-hl-arrow gv-hl-arrow-l is-hidden" type="button" aria-label="이전" tabindex="-1">‹</button>'
    + `<div class="gv-hl-scroll">${cards}</div>`
    + '<button class="gv-hl-arrow gv-hl-arrow-r" type="button" aria-label="다음" tabindex="-1">›</button>';
}
function _bindHlArrows(row) {
  const sc = row.querySelector(".gv-hl-scroll");
  if (!sc) return;
  const l = row.querySelector(".gv-hl-arrow-l"), r = row.querySelector(".gv-hl-arrow-r");
  const upd = () => {
    const max = sc.scrollWidth - sc.clientWidth - 2;
    if (l) l.classList.toggle("is-hidden", sc.scrollLeft <= 2);
    if (r) r.classList.toggle("is-hidden", max <= 0 || sc.scrollLeft >= max);
  };
  const step = () => Math.max(160, Math.round(sc.clientWidth * 0.8));
  if (l) l.addEventListener("click", (e) => { e.stopPropagation(); sc.scrollBy({ left: -step(), behavior: "smooth" }); });
  if (r) r.addEventListener("click", (e) => { e.stopPropagation(); sc.scrollBy({ left: step(), behavior: "smooth" }); });
  sc.addEventListener("scroll", upd, { passive: true });
  upd(); requestAnimationFrame(upd);   // 초기 + 레이아웃 후
}

async function _hlOpen(storyId) {
  const st = _hlStories[storyId] || _memStories[storyId];
  if (!st || !Array.isArray(st.itemIds) || !st.itemIds.length) return;
  // 🔴 2026-06-17 (사용자 결정): 웹페이지(/box) 대신 _hub 내부_ 그리드로 (장소 카드처럼).
  //   이유: 하이라이트를 본 사용자가 마음에 든 사진을 즐겨찾기·저장하거나 공유박스를 만들려면
  //   hub 관리 맥락 안에서 열려야 함. 외부 공유는 별도 흐름(선택모드 → 공유박스 만들기).
  //   story 를 로컬필터에 실어 그리드가 전체 media 스켈레톤을 story.ids 로 거른다(백엔드 불필요).
  try {
    setLocalFilter({ type: "media", view: "taken",
      story: { ids: st.itemIds.map(String), title: st.title || "추억" } });
    const { viewRouter } = await import("../core/view-router.js");
    viewRouter.switch("grid");
  } catch (e) {}
}

// 🔴 2026-06-13 P1-5: 백그라운드 인덱싱 진행률 배너. 사진/영상 보류 카운트가 줄어드는 걸 보여줘
//   P0-2(사진 먼저→영상 나중)가 눈에 보이고, "기다려야"가 아니라 "이미 쓸 수 있음"을 전달.
let _indexPollTimer = null;
function _stopIndexPoll() {
  if (_indexPollTimer) { clearInterval(_indexPollTimer); _indexPollTimer = null; }
}
function _startIndexPoll(container) {
  _stopIndexPoll();
  const banner = container && container.querySelector("#gv-index-banner");
  if (!banner) return;
  let idle = 0;
  const tick = async () => {
    let s = null;
    try { s = await apiClient.getIndexStatus(); } catch (_) {}
    if (!s) return;
    const pp = s.photo_pending || 0, av = s.av_pending || 0;
    if (pp > 0) {
      banner.textContent = `🗓 사진 정보 정리 중 · ${pp.toLocaleString()}장 남음 — 지금 바로 볼 수 있어요`;
      banner.hidden = false; idle = 0;
    } else if (av > 0) {
      banner.textContent = `🎬 영상·음악 정보 정리 중 · ${av.toLocaleString()}개 남음 — 지금 바로 볼 수 있어요`;
      banner.hidden = false; idle = 0;
    } else {
      banner.hidden = true;
      if (++idle >= 2) _stopIndexPoll();   // 둘 다 0 연속 = 유휴 → 폴링 중단(재마운트/도착 시 재개)
    }
  };
  tick();
  _indexPollTimer = setInterval(tick, 2500);
}

export const gridView = {
  async mount(container, state, params = {}) {
    _mounted = container;
    _state = state;
    // 🔴 로컬 허브 = 가상 타임라인(스켈레톤+지연렌더). 게스트 공유박스 = 기존 페이징 경로.
    _virtual = _isLocalHub();
    if (_virtual) { await _mountLocal(container, state, params); return; }
    // ↓↓↓ 이하 게스트(공유박스) 경로 — 기존 로직 그대로 ↓↓↓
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
    // 가상 모드(로컬 허브): 목록 앞에 끼우고 섹션 재구성(IO 가 보이는 것만 다시 렌더).
    if (_virtual) {
      window._gridState = [...fresh, ...(window._gridState || [])];
      _state.set({ photos: window._gridState });
      _buildSkeletonSections(_mounted, window._gridState);
      _setupSectionIO();
      _buildScrubber(_mounted, window._gridState);
      if (_groupMode() === "taken" && (getLocalFilter() || {}).type !== "video") {   // 영상 메뉴 회상 제외
        // 새 사진 도착 = 실제 변경 → 캐시 갱신(하이라이트는 지금 다시, 회상은 다음 진입 시).
        _memoriesCache = null;
        const cont = _mounted;
        apiClient.getHighlights().then(groups => {
          _highlightsCache = groups || [];
          if (_virtual && _mounted === cont) _renderHighlights(cont, _highlightsCache);
        }).catch(() => {});
      }
      const endEl = _mounted.querySelector("#gv-end");
      if (endEl) endEl.hidden = true;
      return;
    }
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
    _mountSeq++;           // 🔴 in-flight _mountLocal 폐기(빈화면 클로버 방지)
    _stopIndexPoll();      // 진행률 배너 폴링 정지 (P1-5)
    _stopHoverPreview();   // hover 미리보기 영상/변환 정리
    _teardownBoxVideoIO(); // 박스 스크롤 자동재생 IO 정리
    // 🔴 완전 파괴 (구글포토식 2026-06-10) — 메뉴 떠나면 DOM·이미지·데이터 전부 회수.
    //   재진입은 fresh build. IO/스크러버/핸들러 모두 정리.
    if (_io) { _io.disconnect(); _io = null; }
    _sectionByEl = null;
    _sections = [];
    if (_scrubberHideTimer) { clearTimeout(_scrubberHideTimer); _scrubberHideTimer = null; }
    if (_scrubMoveHandler) { window.removeEventListener("mousemove", _scrubMoveHandler); _scrubMoveHandler = null; }
    _scrubDragging = false; _scrubHovering = false;
    _scrubLine = null; _scrubBubble = null; _scrubBuckets = [];
    if (_scrubberEl) { _scrubberEl.remove(); _scrubberEl = null; }
    _hlStories = {}; _memStories = {};
    _scroller = null;
    _virtual = false;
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
      // 🔴 메뉴 전환 메모리 즉시 회수 (2026-06-10): innerHTML="" 만으론 Chromium 이 URL-keyed
      //   디코딩 비트맵을 유지(=벽). 제거 _직전_ 각 <img> 를 1x1 로 덮어써 그 요소의 디코딩
      //   데이터를 즉시 해제, <video>(hover/채팅)는 src 비우고 load() 로 버퍼 해제.
      try {
        _mounted.querySelectorAll("img").forEach(im => { im.removeAttribute("srcset"); im.src = _BLANK_PX; });
        _mounted.querySelectorAll("video").forEach(v => {
          try { v.pause(); } catch (_) {}
          v.removeAttribute("src"); v.removeAttribute("poster");
          try { v.load(); } catch (_) {}
        });
      } catch (_) {}
      _mounted.innerHTML = "";   // DOM 완전 파괴
      _mounted = null;
    }
    try { window._gridState = []; } catch (_) {}   // 데이터 배열도 비움 (다음 진입 = 재fetch)
    _state = null;
    _scrollHandler = null;
    _page = 1;
    _hasMore = true;
    _loading = false;
  },
};
