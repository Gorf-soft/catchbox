/**
 * views/fullscreen-view.js — 풀스크린 사진/영상 뷰어.
 * INTERFACES.md §5 + 사용자 결정 (2026-05-29 재설계).
 *
 * 사용자 명시 (2026-05-29):
 *   - 다이얼 스크럽 _전면 폐기_ (구글 포토에도 없음, 협의된 적 없음)
 *   - PC: 마우스 휠 ↓ = 다음, ↑ = 이전 (단, Ctrl+휠 = 줌)
 *   - PC: 사진 좌/우 floating 화살표
 *   - 모바일: 스와이프 = 이동, 좌/우 floating 화살표
 *   - 줌: Ctrl + 휠 ↑ = 줌인, Ctrl + 휠 ↓ = 줌아웃
 *   - 줌 상태: 좌클릭 드래그 = pan
 *   - 더블클릭 = 기본 사이즈 토글
 *   - 사진은 _브라우저 안에서 최대화_ (object-fit: contain), 원본 그대로는 _다운로드만_
 *   - 한번에 다 로드 X. 현재 ± 2~3 만 preload (lazy)
 *
 * 5 액션 버튼 (footer) — 부록 A 그대로:
 *   ❤ 좋아요 / 💬 댓글 / ⬆ 사진추가 / ⬇ 내려받기 / ⋯ 더보기
 */

import { apiClient }      from "../core/api-client.js";
import { resolutionBadge } from "../components/resolution-badge.js";
import { shareCart }      from "../core/share-cart.js";

// 선택(중립) 아이콘 — 단일 체크(✓ 선택 가능) / 더블 체크(✓✓ 선택됨). 그리드와 동일. (2026-06-02)
const SELECT_SVG = '<svg viewBox="0 0 24 24" width="18" height="18" fill="currentColor" aria-hidden="true"><path d="M9 16.17L4.83 12l-1.42 1.41L9 19 21 7l-1.41-1.41z"/></svg>';
const CHECK_SVG  = '<svg viewBox="0 0 24 24" width="20" height="18" fill="currentColor" aria-hidden="true"><path d="M18 7l-1.41-1.41-6.34 6.34 1.41 1.41L18 7zm4.24-1.41L11.66 16.17 7.48 12l-1.41 1.41L11.66 19l12-12-1.42-1.42zM.41 13.41L6 19l1.41-1.41L1.83 12 .41 13.41z"/></svg>';

let _container = null;
let _state = null;

// 사진 표시 상태
let _photos = [];
let _idx = 0;
let _returnView = "grid";   // 칸5-S-5: 닫기 복귀 뷰 (탐색기에서 열면 "box")

// 풀스크린 이어-로딩 — 격자 lazy-load(50장) 한계 돌파 (2026-06-02 버그수정)
const _FS_PAGE_SIZE = 50;
let _fsNextPage = 1;
let _fsHasMore = false;
let _fsLoadingMore = false;
let _imgEl = null;
let _videoEl = null;
let _infoCtx = null;   // 📷 정보패널 최신 {p, info} — 복사/카드/전체EXIF 위임 핸들러용
let _preloadHost = null;
const PRELOAD_RADIUS = 3;

// 줌/팬 상태
let _scale = 1;
let _tx = 0;
let _ty = 0;
let _isPanning = false;
let _panSx = 0, _panSy = 0;
let _panTx0 = 0, _panTy0 = 0;
let _lastClickTs = 0;

// 터치/스와이프 상태
let _touchStartX = 0;
let _touchStartY = 0;
let _touchActive = false;

// 터치 제스처 (2026-06-02 모바일 안정화) — tap/double-tap/pan/pinch/swipe 통합.
let _lastTouchTs = 0;     // 합성 mouse 이벤트 무시용 (touch 직후 mousemove/click 차단)
let _gesture = "";        // "" | "control" | "pan" | "pinch" | "swipe"
let _tStartX = 0, _tStartY = 0, _tStartT = 0, _tMoved = false;
let _panStartX = 0, _panStartY = 0, _panStartTx = 0, _panStartTy = 0;
let _pinchDist0 = 0, _pinchScale0 = 1;
let _lastTapT = 0, _tapTimer = null;

// 키보드 / wheel / 리스너 정리용
let _onKeyDown = null;
let _onWheel = null;
let _onPanMove = null;   // 줌 상태 좌클릭 드래그 = 팬 (2026-06-02 버그수정)
let _onPanUp = null;
let _panMoved = false;   // 드래그로 실제 이동했는지 → 직후 click(메뉴토글) 무시용
let _nativeFs = false;   // pywebview 창 전체화면(Enter) 상태 — JS 가 추적(w.fullscreen 불안정)
let _hideTimer = null;

function _esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;"
  }[c]));
}

// Phase G-2 (2026-05-29 사용자 명시 채택):
//   "표지에서 터치해서 풀스크린화면 요청했을때 처음부터 원본을 보여주지 않고
//    확대하면 원본을 확대시켜준다는거 너무 맞는 말이야. 내가 이미지뷰어 만들때도 그렇게 했었어"
// 흐름:
//   1) 풀스크린 진입 시 → 1600px preview 표시 (~200~400 KB, 즉시)
//   2) 줌 scale ≥ 1.8x → 원본 4K 백그라운드 fetch + img.decode() 완료 후 src 교체
//   3) 다운로드 ⬇ → 원본 stream attachment (Chrome 차단 회피)
//   4) preload: 현재 ± 2 사진 preview 만 메모리 디코드 (5장 LRU)
// 🆕 2026-06-22 로컬(C:) 비-HEIC 사진은 _프리뷰를 만들지 않고 원본 직접_ 표시(원본 보유 = 캐치박스 정체성).
//   → 프리뷰 on-demand 생성 0(PNG→JPG 재인코딩·캐시 GB 폭증 제거). 외장(ext)·HEIC·영상은 프리뷰 유지.
function _isHeic(p) { return /\.hei[cf]$/i.test((p && p.filename) || ""); }
function _prefersOriginal(p) {
  return !!(p && p.type !== "video" && !p.ext && !_isHeic(p));
}
function _photoPreviewUrl(p) {
  if (!p) return "";
  if (p.type === "video") return apiClient.getVideoUrl(_state.get("token"), _state.get("key"), p.path);
  if (_prefersOriginal(p)) return apiClient.getPhotoUrl(_state.get("token"), _state.get("key"), p.path);  // 로컬=원본
  return apiClient.getPhotoPreviewUrl(_state.get("token"), _state.get("key"), p.path);                    // 외장/HEIC=프리뷰
}
function _photoOriginalUrl(p) {
  if (!p) return "";
  if (p.type === "video") return apiClient.getVideoUrl(_state.get("token"), _state.get("key"), p.path);
  return apiClient.getPhotoUrl(_state.get("token"), _state.get("key"), p.path);
}
// 호환 별칭
function _photoUrl(p) { return _photoPreviewUrl(p); }
// 🔵 오프라인(분리) 스틸/클립 URL — 어댑터 빌더 경유(hub=/main, 박스=/box/{key}). 보안+박스 클립 지원.
function _stillUrl(p) {
  try { return apiClient.getPhotoPreviewUrl(_state.get("token"), _state.get("key"), p.path); }
  catch (_) { return `/api/main/thumb?id=${encodeURIComponent(p.id)}&size=preview`; }
}
function _clipUrl(p) {
  if (typeof apiClient.getVideoPreviewClipUrl === "function")
    return apiClient.getVideoPreviewClipUrl(_state.get("token"), _state.get("key"), p.path, 5);
  return `/api/main/transcode?id=${encodeURIComponent(p.id)}&clip=5`;
}

// 2026-05-29: 사용자 명시 "하단 메뉴 지옥 같으니깐 없애버려"
//   → 푸터 _전면 제거_. 액션은 헤더 우측에 통합.
//   → 한 번 클릭 = UI 토글 (보임↔숨김), 3초 무동작 시 자동 숨김.
function _renderShell(folderName) {
  // Phase D-2b: 로컬 hub 전용 ⭐즐겨찾기/🗑삭제 버튼 (게스트엔 미렌더).
  const isLocal = document.body.classList.contains("cbx-local");
  // 🔵 2026-06-07: 우상단 1차 축소 — 즐겨찾기·확대·전체화면만 노출.
  //   선택·정보·삭제·다운로드·원본위치 = 더보기(⋯)로 이동(삭제 오클릭 방지). 게스트 버튼은 CSS로 숨김.
  const localActs = isLocal ? `
          <button class="fs-act fs-act-keep" data-act="keep" aria-label="받은파일함에 담기" id="fs-act-keep" title="이 외부 파일을 받은파일함에 담아 목록에 추가" style="display:none">
            <span class="fs-act-icon">📥</span>
          </button>
          <button class="fs-act fs-act-fav" data-act="favorite" aria-label="즐겨찾기" id="fs-act-fav">
            <span class="fs-act-icon">☆</span>
          </button>
          <button class="fs-act fs-act-trash" data-act="trash" aria-label="삭제함으로 이동" id="fs-act-trash" title="삭제함으로 이동">
            <span class="fs-act-icon">🗑</span>
          </button>
          <button class="fs-act fs-act-zoom" data-act="zoom" aria-label="확대/축소">
            <span class="fs-act-icon">🔍</span>
          </button>
          <button class="fs-act fs-act-fullscreen" data-act="fullscreen" aria-label="전체화면" id="fs-act-fullscreen" title="전체화면 (Enter)">
            <span class="fs-act-icon"><svg viewBox="0 0 24 24" width="17" height="17" fill="currentColor" aria-hidden="true"><path d="M7 14H5v5h5v-2H7v-3zm-2-4h2V7h3V5H5v5zm12 7h-3v2h5v-5h-2v3zM14 5v2h3v3h2V5h-5z"/></svg></span>
          </button>` : "";
  return `
    <div class="fs-root">
      <header class="fs-header">
        <button class="fs-close" data-act="close" aria-label="뒤로"><svg viewBox="0 0 24 24" width="24" height="24" fill="currentColor" aria-hidden="true"><path d="M20 11H7.83l5.59-5.59L12 4l-8 8 8 8 1.41-1.41L7.83 13H20v-2z"/></svg></button>
        <div class="fs-title">${_esc(folderName || "캐치박스 4K 원본앨범")}</div>
        <div class="fs-meta" id="fs-meta"></div>
        <div class="fs-toolbar">
          <button class="fs-act fs-act-original" data-act="original" aria-label="4K 원본" id="fs-act-original">
            <span class="fs-act-icon">4K</span>
            <span class="fs-act-label">원본</span>
          </button>
          <button class="fs-act fs-act-preview" data-act="preview-info" id="fs-act-preview" aria-label="프리뷰 표시 중" title="원본이 연결돼 있지 않아 프리뷰로 감상 중이에요 (외장하드 등 연결 시 원본)" style="display:none">
            <span class="fs-act-icon">🖼️</span>
          </button>${localActs}
          <button class="fs-act" data-act="like" aria-label="좋아요">
            <span class="fs-act-icon">❤</span>
            <span class="fs-act-count" id="fs-like-count">0</span>
          </button>
          <button class="fs-act" data-act="comment" aria-label="댓글">
            <span class="fs-act-icon">💬</span>
            <span class="fs-act-count" id="fs-comment-count">0</span>
          </button>
          <button class="fs-act" data-act="download" aria-label="내려받기">
            <span class="fs-act-icon">⬇</span>
          </button>
          <button class="fs-act fs-act-landscape" data-act="landscape" aria-label="가로/세로 전환" title="가로/세로 전환">
            <span class="fs-act-icon"><svg viewBox="0 0 24 24" width="17" height="17" fill="currentColor" aria-hidden="true"><path d="M16.48 2.52c3.27 1.55 5.61 4.72 5.97 8.48h1.5C23.44 4.84 18.29 0 12 0l-.66.03 3.81 3.81 1.33-1.32zm-6.25-.77c-.59-.59-1.54-.59-2.12 0L1.75 8.11c-.59.59-.59 1.54 0 2.12l12.02 12.02c.59.59 1.54.59 2.12 0l6.36-6.36c.59-.59.59-1.54 0-2.12L10.23 1.75zm4.6 19.44L2.81 9.17l6.36-6.36 12.02 12.02-6.36 6.36zm-7.31.29C4.25 19.94 1.91 16.76 1.55 13H.05C.56 19.16 5.71 24 12 24l.66-.03-3.81-3.81-1.33 1.32z"/></svg></span>
          </button>
          <button class="fs-act fs-act-fsguest" data-act="fullscreen" aria-label="전체화면" title="전체화면">
            <span class="fs-act-icon"><svg viewBox="0 0 24 24" width="17" height="17" fill="currentColor" aria-hidden="true"><path d="M7 14H5v5h5v-2H7v-3zm-2-4h2V7h3V5H5v5zm12 7h-3v2h5v-5h-2v3zM14 5v2h3v3h2V5h-5z"/></svg></span>
          </button>
          <button class="fs-act" data-act="upload" aria-label="사진 추가" id="fs-act-upload">
            <span class="fs-act-icon">⬆</span>
          </button>
          <button class="fs-act fs-act-srclink" data-act="srclink" aria-label="출처 링크 열기" title="출처 링크 열기" id="fs-act-srclink" style="display:none">
            <span class="fs-act-icon">🔗</span>
          </button>
          <button class="fs-act" data-act="more" aria-label="더보기">
            <span class="fs-act-icon">⋯</span>
          </button>
        </div>
      </header>

      <div class="fs-stage" id="fs-stage">
        <img class="fs-photo" id="fs-photo" alt="" draggable="false" hidden>
        <video class="fs-video" id="fs-video" controls autoplay playsinline preload="metadata" hidden></video>
        <!-- 🩹 손상/열 수 없는 사진 안내 (원본은 보존, 표시만) -->
        <div class="fs-broken" id="fs-broken" hidden>
          <svg viewBox="0 0 24 24" width="56" height="56" aria-hidden="true">
            <path fill="none" stroke="currentColor" stroke-width="1.4" stroke-linejoin="round"
                  d="M3 5.5A1.5 1.5 0 0 1 4.5 4h15A1.5 1.5 0 0 1 21 5.5v13A1.5 1.5 0 0 1 19.5 20h-15A1.5 1.5 0 0 1 3 18.5z"/>
            <circle cx="8.5" cy="9" r="1.5" fill="currentColor"/>
            <path fill="none" stroke="currentColor" stroke-width="1.4" stroke-linecap="round"
                  d="M4 16l4.5-4 3 2.5M14 13l2.5-2L20 14"/>
            <path fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" d="M16 16l5 5M21 16l-5 5"/>
          </svg>
          <div class="fs-broken-title">이 사진은 열 수 없어요</div>
          <div class="fs-broken-sub">파일이 손상되었어요. 원본을 다시 복사하면 자동으로 복구돼요.</div>
          <div class="fs-broken-name" id="fs-broken-name"></div>
        </div>
        <!-- 🔴 영상 = libmpv 가 헤더 아래 ~ 재생바 위에 임베드 렌더. 컨트롤바(HTML 고정)는
             영상 _아래_(mpv 밖)라 항상 클릭 가능. mpv 마우스 입력 불가 → OSC 미사용. -->
        <div class="fs-vbar" id="fs-vbar">
          <button class="fs-vbtn fs-vpp" data-vact="playpause" title="재생/정지">❚❚</button>
          <button class="fs-vbtn" data-vact="prev" title="이전 영상">⏮</button>
          <button class="fs-vbtn" data-vact="next" title="다음 영상">⏭</button>
          <button class="fs-vbtn" data-vact="capture" title="이 장면 사진으로 저장">📷</button>
          <button class="fs-vbtn" data-vact="rotate" title="화면 회전">⟳</button>
          <span class="fs-vtime fs-vcur">0:00</span>
          <input class="fs-vseek" type="range" min="0" max="1000" value="0">
          <span class="fs-vtime fs-vdur">0:00</span>
          <button class="fs-vbtn fs-vspeed" data-vact="speed" title="재생 속도">1x</button>
          <button class="fs-vbtn fs-vnorm" data-vact="normalize" title="안정적인 볼륨 — 큰/작은 음량을 비슷하게, 갑자기 튀는 소리 방지">안정적인 볼륨</button>
          <button class="fs-vbtn fs-vmute" data-vact="mute" title="음소거">🔊</button>
          <input class="fs-vvol" type="range" min="0" max="100" value="100">
          <button class="fs-vbtn fs-vfull" data-vact="fullscreen" title="전체화면 (Enter)"><svg viewBox="0 0 24 24" width="17" height="17" fill="currentColor" aria-hidden="true"><path d="M7 14H5v5h5v-2H7v-3zm-2-4h2V7h3V5H5v5zm12 7h-3v2h5v-5h-2v3zM14 5v2h3v3h2V5h-5z"/></svg></button>
        </div>
        <button class="fs-arrow fs-arrow-prev" data-act="prev" aria-label="이전">‹</button>
        <button class="fs-arrow fs-arrow-next" data-act="next" aria-label="다음">›</button>
        <div class="fs-preload" id="fs-preload" hidden aria-hidden="true"></div>
      </div>
    </div>
  `;
}

// 줌/팬 transform 적용
//   ⚠️ fullscreen.css 의 .fs-photo{transform:none !important}(핀치줌 폐기 잔재) 가
//      인라인 transform 을 이김 → setProperty 의 'important' priority 로 되이김
//      (인라인 !important > 외부 !important). scale=1 일 땐 none 으로 되돌려 누적 방지.
function _applyTransform() {
  const target = _imgEl && !_imgEl.hidden ? _imgEl : null;
  if (!target) return;
  if (_scale <= 1.001 && _tx === 0 && _ty === 0) {
    target.style.removeProperty("transform");   // 기본 상태 = CSS none 으로 복귀
  } else {
    target.style.setProperty(
      "transform",
      `translate3d(${_tx}px, ${_ty}px, 0) scale(${_scale})`,
      "important",
    );
  }
  target.style.transformOrigin = "center center";
  target.style.cursor = (_scale > 1.05) ? "grab" : "";   // 확대 시 잡기 커서
}

// 팬 범위 제한 — 확대 이미지가 화면 밖으로 완전히 빠지지 않게.
//   transformOrigin=center 라 이동 한계 = (확대크기 - 무대크기)/2.
function _clampPan() {
  if (!_imgEl || _imgEl.hidden) return;
  const stage = _imgEl.parentElement;
  if (!stage) return;
  const sw = stage.clientWidth, sh = stage.clientHeight;
  const rect = _imgEl.getBoundingClientRect();   // 변환 후 화면상 크기(=확대크기)
  const maxX = Math.max(0, (rect.width - sw) / 2);
  const maxY = Math.max(0, (rect.height - sh) / 2);
  _tx = Math.max(-maxX, Math.min(maxX, _tx));
  _ty = Math.max(-maxY, Math.min(maxY, _ty));
}

function _resetZoom(animate = true) {
  _scale = 1; _tx = 0; _ty = 0;
  if (_imgEl) {
    if (animate) {
      _imgEl.style.transition = "transform 0.22s ease";
      setTimeout(() => { if (_imgEl) _imgEl.style.transition = ""; }, 240);
    }
    _applyTransform();
  }
}

// ── 터치 제스처 헬퍼 (모바일) ──────────────────────────────
function _touchDist(a, b) {
  return Math.hypot(a.clientX - b.clientX, a.clientY - b.clientY);
}
// 더블탭 줌 토글 — 탭한 지점을 중심 쪽으로 끌어와 확대(전문 뷰어 느낌).
function _toggleZoomAt(cx, cy) {
  const p = _photos[_idx];
  if (!p || p.type === "video" || !_imgEl) return;
  if (_scale > 1.05) {
    _scale = 1; _tx = 0; _ty = 0;
  } else {
    _scale = 2.5;
    _ensureOriginalLoaded("double-tap");
    const stage = _imgEl.parentElement;
    if (stage) {
      const r = stage.getBoundingClientRect();
      const offX = cx - (r.left + r.width / 2);
      const offY = cy - (r.top + r.height / 2);
      _tx = -offX * (_scale - 1);
      _ty = -offY * (_scale - 1);
    }
  }
  _imgEl.style.transition = "transform 0.22s ease";
  _clampPan();
  _applyTransform();
  setTimeout(() => { if (_imgEl) _imgEl.style.transition = ""; }, 240);
}
// 모바일 탭 = UI 토글. 보이면 숨김 / 숨겨졌으면 표시 + 3초 후 자동숨김.
//   (헤더 깜빡임 버그 해결: 합성 mouse 이벤트 차단 + 단일 경로 토글.)
function _toggleUiTouch() {
  if (!_container) return;
  clearTimeout(_hideTimer);
  if (_container.classList.contains("is-ui-visible")) {
    _container.classList.remove("is-ui-visible");
  } else {
    _container.classList.add("is-ui-visible");
    _hideTimer = setTimeout(() => {
      if (_container) _container.classList.remove("is-ui-visible");
    }, 3000);
  }
}

// Phase G-2 decode-based preload + LRU
const _decoded = new Map();  // url → Promise<HTMLImageElement>
// 🔴 2026-06-11: 로컬 사용자(대역폭0·디스크직결)는 빠른 전진 스크롤이 잦음 → 프리페치 윈도우
//   확대 + _전진 비대칭_. 옛 ±2(3장)는 빠른 스크롤서 매번 미디코드 셀에 막혔음.
//   프리뷰 AVIF(~200~400KB) 디코드라 8+3 장도 메모리 부담 적음(_trimDecodedCache 가 경계).
const DECODE_AHEAD = 8;
const DECODE_BEHIND = 3;

function _preloadDecoded(url) {
  if (!url) return null;
  if (_decoded.has(url)) return _decoded.get(url);
  const img = new Image();
  img.decoding = "async";
  img.src = url;
  const p = (img.decode ? img.decode() : new Promise((res, rej) => {
    img.onload = res; img.onerror = rej;
  })).then(() => img).catch(() => img);
  _decoded.set(url, p);
  return p;
}
function _trimDecodedCache(keepUrls) {
  for (const url of Array.from(_decoded.keys())) {
    if (!keepUrls.has(url)) _decoded.delete(url);
  }
}

function _updatePreloadWindow() {
  if (!_state) return;
  // 🆕 로컬 원본 모드는 디코드 비트맵이 무거움(원본 수MB) → preload 윈도우 축소(메모리 보호).
  //   프리뷰(외장/HEIC)는 가벼워 기존 ±8/±3 유지(빠른 전진 스크롤).
  const _orig = _prefersOriginal(_photos[_idx]);
  const ahead = _orig ? 3 : DECODE_AHEAD;
  const behind = _orig ? 1 : DECODE_BEHIND;
  const keep = new Set();
  const start = Math.max(0, _idx - behind);
  const end = Math.min(_photos.length - 1, _idx + ahead);
  for (let i = start; i <= end; i++) {
    const p = _photos[i];
    if (!p || p.type === "video") continue;
    const url = _photoPreviewUrl(p);
    keep.add(url);
    _preloadDecoded(url);
  }
  _trimDecodedCache(keep);
}

// 사용자 명시 (2026-05-29) — share_files.js 패턴을 v6 에 적용:
//   "사용자가 '원본을 보고 싶다'는 의도를 보이는 첫 순간에 바로 원본 로딩 시작"
//   "Ctrl+wheel 첫 1회부터", "더블탭", "pinch scale > 1.03", "원본 버튼" 4 트리거.
//   임계 1.8 폐기 → reason 으로 들어오면 _즉시_ 원본 로딩.
//
// ChatGPT 자문 (2026-05-29 추가) — PC vs 모바일 이원화:
//   "모바일은 빠른 4K급 프리뷰, PC는 원본 감상 우선"
//   PC eligible → 300ms 뒤 current 원본 자동 swap + 방향성 next/prev 1장 prefetch.
//   LRU 최대 3장 (DSLR 4K decoded = 96MB, 무제한 캐시 금지).

// sequence id: 다음 사진으로 넘어가면 _origSeq 증가 → 이전 사진의 늦은 load 무시.
let _origSeq = 0;
let _origPath = null;
let _origLoading = false;
let _origLoaded = false;

// PC 원본 LRU: path → Promise<HTMLImageElement (decoded)>
// ChatGPT 2차 자문 (2026-05-29): "PC 는 더 공격적으로". 옛 3 → 7 (deviceMemory 분기).
//   DSLR 4K decoded ~96 MB × 7 = 670 MB. 8GB+ PC 안전, 4GB 폰/저사양 PC 는 3 유지.
const _origLru = new Map();
const _ORIG_LRU_MAX = (() => {
  try { return (navigator.deviceMemory || 8) >= 8 ? 7 : 3; }
  catch { return 7; }
})();
const _PC_PREFETCH_AHEAD = 3;   // 진행 방향 앞 3장
const _PC_PREFETCH_BEHIND = 1;  // 뒤 1장 (휴 되돌리기)
const _PC_AUTO_DELAY = 300;     // ms — preview 표시 후 원본 자동 시작 지연
let _pcAutoTimer = null;
let _lastDir = null;            // 'next' / 'prev' / null

// ChatGPT 권장 환경 판별
function _isDesktopOriginalEligible() {
  try {
    const fine = window.matchMedia("(pointer: fine) and (hover: hover)").matches;
    const wide = window.innerWidth >= 900;
    const conn = navigator.connection || navigator.mozConnection || navigator.webkitConnection;
    if (conn && conn.saveData) return false;
    if (conn && conn.effectiveType && /2g|3g/.test(conn.effectiveType)) return false;
    return fine && wide;
  } catch {
    return false;
  }
}

// LRU 에 entry 추가 (oldest 제거)
function _lruSet(key, value) {
  if (_origLru.has(key)) _origLru.delete(key);
  _origLru.set(key, value);
  while (_origLru.size > _ORIG_LRU_MAX) {
    const oldestKey = _origLru.keys().next().value;
    _origLru.delete(oldestKey);
  }
}

// 특정 사진의 원본 백그라운드 fetch + LRU 저장 (현재 표시와 무관)
function _prefetchOriginalForPhoto(photo) {
  if (!photo || photo.type === "video") return null;
  const key = photo.path;
  if (_origLru.has(key)) {
    // LRU 갱신
    const cached = _origLru.get(key);
    _origLru.delete(key);
    _origLru.set(key, cached);
    return cached;
  }
  const url = apiClient.getPhotoUrl(_state.get("token"), _state.get("key"), photo.path);
  const img = new Image();
  img.decoding = "async";
  try { img.fetchPriority = "low"; } catch {}  // 방향성 prefetch 는 낮은 우선순위
  const p = (img.decode ? (img.src = url, img.decode()) : new Promise((res, rej) => {
    img.onload = res; img.onerror = rej; img.src = url;
  })).then(() => img).catch(() => img);
  _lruSet(key, p);
  return p;
}

function _resetOriginalState() {
  _origSeq++;
  _origPath = null;
  _origLoading = false;
  _origLoaded = false;
}

function _ensureOriginalLoaded(reason) {
  const p = _photos[_idx];
  if (!p || p.type === "video") return;
  if (_origLoaded || _origLoading) return;
  if (!_imgEl || _imgEl.hidden) return;

  _origLoading = true;
  _origPath = p.path;
  const seq = _origSeq;
  const url = _photoOriginalUrl(p);

  // 🔴 2026-06-17: 옛 'LRU hit → 즉시 _imgEl.src=url' 빠른길 _제거_. 그게 오프라인서 원본 404 를
  //   바로 보이는 img 에 꽂아 엑박 깜빡임을 냈음. 이제 _항상_ 아래 안전경로(별도 Image 로 (re)load →
  //   _성공 시에만_ 스왑). 온라인은 원본이 HTTP 캐시(LRU prefetch)라 ~즉시, 오프라인은 실패→스왑 안 함.
  const hi = new Image();
  hi.decoding = "async";
  // 사용자 의도 명시 (button/ctrl-wheel/double-tap) 면 high, auto-pc 면 medium
  try { hi.fetchPriority = (reason === "auto-pc") ? "auto" : "high"; } catch {}
  const done = (hi.decode ? (hi.src = url, hi.decode()) : new Promise((res, rej) => {
    hi.onload = res; hi.onerror = rej; hi.src = url;
  }));
  // LRU 에도 저장 (다음에 prev 로 돌아왔을 때 hit)
  _lruSet(p.path, done.then(() => hi).catch(() => hi));
  done.then(() => {
    if (seq !== _origSeq) return;
    const cur = _photos[_idx];
    if (!cur || cur.path !== p.path) return;
    _origLoaded = true;
    _origLoading = false;
    if (_imgEl) _imgEl.src = url;
  }).catch(() => {
    if (seq !== _origSeq) return;
    _origLoading = false;
  });
}

function _updateMeta(p) {
  const el = document.getElementById("fs-meta");
  if (!el || !p) return;
  el.innerHTML = resolutionBadge.render({
    width: p.width,
    height: p.height,
    type: p.type,
    duration: p.duration,
    bytes: p.bytes,
  });
}

function _updateCounters(photoId) {
  if (!_state) return;
  const reactions = _state.get("reactions") || {};
  const comments = _state.get("comments") || {};
  const likeCount = (reactions[photoId] && reactions[photoId].count) || 0;
  const cmCount = (comments[photoId] && comments[photoId].length) || 0;
  const likeEl = document.getElementById("fs-like-count");
  const cmEl = document.getElementById("fs-comment-count");
  if (likeEl) likeEl.textContent = String(likeCount);
  if (cmEl) cmEl.textContent = String(cmCount);
  const likeBtn = document.querySelector('.fs-act[data-act="like"]');
  if (likeBtn) likeBtn.classList.toggle("is-mine", !!(reactions[photoId] && reactions[photoId].mine));
}

// ── Fix 2026-05-29: HEVC 영상 변환 상태 인지 + 카드 표시 + 재시도 ──
let _videoRetryTimer = null;
let _videoCardEl = null;
// 🔴 2026-06-05: raw 우선 + '소리만(프레임 0)' 실측 시에만 progressive 변환 폴백.
let _videoFrameTimer = null;       // 프레임 감지 setTimeout 핸들
let _videoOnTimeUpdate = null;     // 현재 영상의 timeupdate 리스너 (정리용)
let _videoOnError = null;          // 현재 영상의 error 리스너 (정리용)

function _showVideoCard(message) {
  const stage = _container?.querySelector("#fs-stage");
  if (!stage) return;
  if (!_videoCardEl) {
    _videoCardEl = document.createElement("div");
    _videoCardEl.className = "fs-video-card";
    stage.appendChild(_videoCardEl);
  }
  _videoCardEl.innerHTML = `
    <div class="fs-video-card-inner">
      <div class="fs-video-card-icon">🎬</div>
      <div class="fs-video-card-text">${message}</div>
    </div>
  `;
  _videoCardEl.hidden = false;
}
function _hideVideoCard() {
  if (_videoCardEl) _videoCardEl.hidden = true;
}

// ── 🔴 libmpv 임베드 영상 재생 (풀스크린 뷰어 _안_) ──────────────────────
//   mpv = 헤더 아래 ~ _고정 재생바 위_ 에 네이티브 렌더(꽉 참, 리사이즈 없음).
//   컨트롤바 = HTML 고정(영상 아래, mpv 밖이라 항상 클릭 가능): ⏮ ⟲5 ❚❚ 5⟳ ⏭ 시크 볼륨.
//   좌상단 ←(헤더)=닫기, 키보드 ←→=이전/다음. mpv 는 마우스 입력 못 받음 → 클릭재생·휠 X.
//   로컬 hub 전용. mpv 실패 시 transcode 폴백.
let _mpvPollTimer = null;
let _mpvDragging = false;
let _mpvActive = false;
let _mpvOnResize = null;
let _mpvLastRectKey = "";   // 마지막으로 mpv 에 보낸 rect (변경 시에만 갱신 → 최대화/복원 자동 추종)
const _MPV_SPEEDS = [1, 1.25, 1.5, 2, 0.5];   // 재생 속도 순환
let _mpvSpeedIdx = 0;
let _mpvNorm = (() => { try { return localStorage.getItem("cbx_norm") === "1"; } catch (e) { return false; } })();  // 음량 평탄화 토글(지속)
let _mpvFsBusy = false;     // 전체화면 전환 중 = rect 동기화 일시중단 (교차-스레드 SetWindowPos 행 방지)
let _mpvFsTimer = null;
let _mpvFsHidden = false;   // 전체화면 전환 동안 mpv 창 win_hide 상태 (정착 후 재표시)
// 🔴 2026-06-12 fit-rect (회귀수정판): 현재 영상 _표시 치수_ (회전·종횡비 보정).
//   ⚠ play 시점엔 _항상 0_ (= mpv rect 풀폭, 검증된 옛 동작 그대로 → 즉각 재생, 절대규칙).
//   재생 시작 후 player-state 의 vw/vh 가 _2회 연속 동일_ 로 확정됐을 때만 채워져
//   fit-rect 가 1회 적용된다(풀폭→fit 은 검은 여백 소유권만 mpv→HTML 이동 = 시각 변화 0).
//   옛 DB 시드(p.width/height)는 VO 초기화 중 리사이즈 경합(첫 재생 2~3초 렉, C)과
//   전환 중 이전 영상 치수 혼입(rect 진동, A)의 원인이라 폐기.
let _mpvVidW = 0;
let _mpvVidH = 0;
let _mpvPlaySeq = 0;                      // play/stop 전환 토큰 — 낡은 폴 틱·늦은 응답 무효화
let _mpvDimCandW = 0, _mpvDimCandH = 0;   // vw/vh 안정화(2회 연속 동일) 후보
const _MPV_HEADER = 52;   // 상단 헤더 높이 — 영상은 그 아래부터 (헤더가 영상 위에 보이도록 자리 확보)
const _MPV_BAR = 56;      // 하단 고정 재생바 높이

// 🔴 전체화면 토글은 창 구조가 격하게 바뀌어, 그 사이 mpv 창에 SetWindowPos 를 날리면
//   메인(pywebview) 스레드와 교차-스레드 데드락(행)이 남. → 전환 동안 동기화를 멈추고
//   ~0.9초 뒤 정착되면 한 번만 맞춤. (mpv 비활성이면 아무것도 안 함)
//   hideDuring=true: 전환 동안 mpv 자식 창을 win_hide — 전환 중 동기 메시지 표적 자체를
//   제거(행 위험 최소화) + 옛 크기 프레임 잔상 방지. 정착 후 rect 먼저 → 재표시 순서.
function _mpvGuardFsTransition(hideDuring) {
  if (!_mpvActive) return;
  _mpvFsBusy = true;
  if (hideDuring && !_mpvFsHidden) {
    _mpvFsHidden = true;
    _mpvPost("/api/main/player-cmd", { action: "win_hide" });
  }
  if (_mpvFsTimer) clearTimeout(_mpvFsTimer);
  _mpvFsTimer = setTimeout(async () => {
    _mpvFsBusy = false;
    const rc = _mpvRect();
    if (rc && _mpvActive) {
      _mpvLastRectKey = rc.join(",");
      await _mpvPost("/api/main/player-rect", { rect: rc });   // ① 새 레이아웃 fit-rect 먼저
    }
    if (_mpvFsHidden) {
      _mpvFsHidden = false;
      if (_mpvActive) _mpvPost("/api/main/player-cmd", { action: "win_show" });  // ② 그 다음 재표시
    }
    _updateArrowLayout();
  }, 900);
}

function _mpvInjectCss() {
  if (document.getElementById("fs-mpv-css")) return;
  const el = document.createElement("style");
  el.id = "fs-mpv-css";
  el.textContent = `
    .fs-vbar { display:none; }
    body.cbx-local .fs-vbar.show {
      position:absolute; left:0; right:0; bottom:0; height:${_MPV_BAR}px; z-index:25;
      display:flex; align-items:center; gap:8px; padding:0 16px;
      background:rgba(16,16,18,0.98); color:#fff; user-select:none; }
    body.cbx-local .fs-vbtn { background:none; border:none; color:#fff; font-size:16px; line-height:1;
      cursor:pointer; padding:7px 9px; border-radius:7px; }
    body.cbx-local .fs-vbtn:hover { background:rgba(255,255,255,0.16); }
    body.cbx-local .fs-vclose { font-size:19px; margin-right:2px; }
    body.cbx-local .fs-vtime { font-size:12.5px; color:#dcdcdc; font-variant-numeric:tabular-nums;
      min-width:42px; text-align:center; }
    body.cbx-local .fs-vseek { flex:1 1 auto; accent-color:#ff3b30; height:4px; cursor:pointer; }
    body.cbx-local .fs-vvol { width:88px; accent-color:#fff; cursor:pointer; }
    body.cbx-local .fs-vspeed { font-size:13px; min-width:38px; font-variant-numeric:tabular-nums; }
    body.cbx-local .fs-vnorm { font-size:12.5px; opacity:0.55; white-space:nowrap; }
    body.cbx-local .fs-vnorm.on { opacity:1; background:rgba(255,59,48,0.30); color:#fff; }
    body.cbx-local .fs-vfull svg { display:block; }
  `;
  document.head.appendChild(el);
}

async function _mpvPost(url, body) {
  try {
    const r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body || {}) });
    return await r.json();
  } catch (e) { return null; }
}

// 영상 _가용 박스_ (CSS px) — 상단 헤더 아래 ~ 하단 고정 재생바 위.
//   헤더 자리를 늘 비워둠 → 헤더가 영상 위에 보임(사진과 동일 정책, mpv airspace 회피).
//   🔴 정보 패널 열리면 그 폭만큼 우측을 비워 영상이 패널을 안 덮게(사이드바식) — 기존 분기 보존.
function _mpvBox() {
  const stage = _container?.querySelector("#fs-stage");
  if (!stage) return null;
  const r = stage.getBoundingClientRect();
  const top = r.top + _MPV_HEADER;
  const h = Math.max(1, r.height - _MPV_HEADER - _MPV_BAR);
  let w = r.width;
  const panel = document.getElementById("fs-info-panel");
  if (panel && panel.classList.contains("is-open")) {
    const pw = panel.getBoundingClientRect().width || 320;
    w = Math.max(1, r.width - pw - 10);   // 우측 패널 폭 + 10px 여백(패널 그림자/DPI 반올림 침범 방지)
  }
  return { l: r.left, t: top, w, h, stage: r };
}

// 🔴 2026-06-12 fit-rect (CSS px) — 가용 박스 안에서 영상 _표시 비율_ contain.
//   mpv 는 자기 rect 를 꽉 채우므로 영상 표시 크기는 옛 풀폭 rect 와 _동일_ (안 줄어듦).
//   대신 레터박스(검은 여백)가 mpv 밖 = stage HTML(검정) 소관이 되어 chevron 이 보인다.
//   치수 미상(로드 전·메타 없음) = 박스 풀폭 폴백(옛 동작 그대로).
function _mpvFitBox() {
  const b = _mpvBox();
  if (!b) return null;
  if (_mpvVidW > 0 && _mpvVidH > 0) {
    const s = Math.min(b.w / _mpvVidW, b.h / _mpvVidH);
    const fw = Math.max(1, _mpvVidW * s);
    const fh = Math.max(1, _mpvVidH * s);
    return { l: b.l + (b.w - fw) / 2, t: b.t + (b.h - fh) / 2, w: fw, h: fh, box: b };
  }
  return { l: b.l, t: b.t, w: b.w, h: b.h, box: b };
}

// mpv 에 보낼 영상 영역 rect (물리 px).
// 🔴 2026-06-12 되돌림: 영상은 _항상 풀폭_ (fit-rect 폐기). fit-rect 로 영상별 다른 크기
//   리사이즈가 mpv VO(D3D11 스왑체인) 초기화와 경합 → 첫 진입 2~3초 렉 + 출렁임.
//   raw 즉각 재생(절대규칙) > 영상 사이드 화살표 → 영상 화살표 포기, mpv rect 고정 = 즉시 재생.
//   (사진 화살표·풀스크린 버튼은 유지. 영상 넘기기는 휠·재생바 ⏮⏭.)
function _mpvRect() {
  const b = _mpvBox();
  if (!b) return null;
  const dpr = window.devicePixelRatio || 1;
  return [Math.round(b.l * dpr), Math.round(b.t * dpr),
          Math.round(Math.max(1, b.w) * dpr), Math.round(Math.max(1, b.h) * dpr)];
}

function _mpvFmt(t) {
  t = Math.max(0, Math.floor(Number(t) || 0));
  const m = Math.floor(t / 60), s = t % 60;
  return m + ":" + String(s).padStart(2, "0");
}

function _mpvWireBar() {
  const bar = _container?.querySelector("#fs-vbar");
  if (!bar || bar.dataset.wired) return;
  bar.dataset.wired = "1";
  const seek = bar.querySelector(".fs-vseek");
  const vol = bar.querySelector(".fs-vvol");
  const mute = bar.querySelector(".fs-vmute");
  bar.querySelectorAll("[data-vact]").forEach(b => b.addEventListener("click", (e) => {
    e.stopPropagation();
    const a = b.dataset.vact;
    if (a === "prev") _onAction("prev");
    else if (a === "next") _onAction("next");
    else if (a === "fullscreen") _onAction("fullscreen");   // ⛶ 재생바 우측 끝 — 헤더 ⛶/Enter 와 동일 경로
    else if (a === "playpause") _mpvPost("/api/main/player-cmd", { action: "pause_toggle" });
    else if (a === "rotate") { const cur = _photos[_idx]; if (cur) _mpvPost("/api/main/player-rotate", { id: Number(cur.id) }); }
    else if (a === "capture") _mpvCapture();
    else if (a === "normalize") {
      _mpvNorm = !_mpvNorm;
      try { localStorage.setItem("cbx_norm", _mpvNorm ? "1" : "0"); } catch (e) {}
      b.classList.toggle("on", _mpvNorm);
      _mpvPost("/api/main/player-cmd", { action: "normalize", value: _mpvNorm ? 1 : 0 });
    }
    else if (a === "speed") {
      _mpvSpeedIdx = (_mpvSpeedIdx + 1) % _MPV_SPEEDS.length;
      const sp = _MPV_SPEEDS[_mpvSpeedIdx];
      b.textContent = sp + "x";
      _mpvPost("/api/main/player-cmd", { action: "speed", value: sp });
    }
    else if (a === "mute") {
      const on = Number(vol.value) > 0;
      vol.value = on ? 0 : 100; mute.textContent = on ? "🔇" : "🔊";
      _mpvPost("/api/main/player-cmd", { action: "volume", value: Number(vol.value) });
    }
  }));
  seek.addEventListener("input", () => { _mpvDragging = true; });
  seek.addEventListener("change", () => {
    const dur = Number(seek.dataset.dur || 0);
    _mpvPost("/api/main/player-cmd", { action: "seek_to", value: (seek.value / 1000) * dur });
    _mpvDragging = false;
  });
  vol.addEventListener("input", () => {
    mute.textContent = Number(vol.value) > 0 ? "🔊" : "🔇";
    _mpvPost("/api/main/player-cmd", { action: "volume", value: Number(vol.value) });
  });
}

async function _mpvPlay(p) {
  if (!document.body.classList.contains("cbx-local")) return false;
  _mpvInjectCss();
  const bar = _container?.querySelector("#fs-vbar");
  if (!bar) return false;
  _mpvWireBar();
  bar.classList.add("show");            // 하단 고정 바 표시 (상단 헤더는 사진과 동일하게 자동숨김)
  // 🔴 2026-06-12 회귀수정(C 첫재생 렉 · A 출렁임): play 시점 rect = _풀폭 박스_ (옛 검증 동작).
  //   ① dims=0 → _mpvRect() 가 풀폭 폴백 = 정지→재생 진입 시 SetWindowPos 가 위치 no-op
  //      → VO 초기화가 리사이즈 경합 없이 진행 → 즉각 재생 (회귀 전과 동일 경로).
  //   ② 이전 영상 폴을 _요청 전에_ 정지 — await 중 옛 폴이 이전 영상 vw/vh 를 덮어써
  //      rect 가 튀던 진동(A) 차단. ③ seq 토큰 — 전환 뒤 도착한 늦은 응답 무효화.
  _mpvVidW = 0; _mpvVidH = 0;
  _mpvDimCandW = 0; _mpvDimCandH = 0;
  const mySeq = ++_mpvPlaySeq;
  if (_mpvPollTimer) { clearInterval(_mpvPollTimer); _mpvPollTimer = null; }
  // 🔵 2026-06-07: 채팅 영상은 nativePath(절대경로) 로 재생 — 인덱스 id 없이 mpv 직접.
  const _playBody = p.nativePath
    ? { path: p.nativePath, rect: _mpvRect() }
    : { id: Number(p.id), rect: _mpvRect() };
  const r = await _mpvPost("/api/main/play-native", _playBody);
  if (mySeq !== _mpvPlaySeq) return true;   // 대기 중 다른 항목으로 전환됨 — 이 재생 배선은 무효
  if (!r || !r.played) {                // 폴백 시 바 숨김
    bar.classList.remove("show");
    return false;
  }
  _mpvActive = true;
  _mpvLastRectKey = (_mpvRect() || []).join(",");   // play 시 보낸 rect 기준
  _updateArrowLayout();   // 영상 chevron 은 dims 미확정 동안 숨김(mpv 풀폭) — 확정 시 재배치
  // 재생 속도 1x 로 리셋 (인스턴스 재사용이라 이전 영상 속도가 남음)
  _mpvSpeedIdx = 0;
  const _spbtn = bar.querySelector(".fs-vspeed");
  if (_spbtn) _spbtn.textContent = "1x";
  _mpvPost("/api/main/player-cmd", { action: "speed", value: 1 });
  // 음량 평탄화 상태 적용(지속 설정) + 버튼 표시
  const _nbtn = bar.querySelector(".fs-vnorm");
  if (_nbtn) _nbtn.classList.toggle("on", _mpvNorm);
  _mpvPost("/api/main/player-cmd", { action: "normalize", value: _mpvNorm ? 1 : 0 });

  const seek = bar.querySelector(".fs-vseek");
  const pp = bar.querySelector(".fs-vpp");
  if (_mpvPollTimer) clearInterval(_mpvPollTimer);
  _mpvPollTimer = setInterval(async () => {
    if (!_mpvActive || mySeq !== _mpvPlaySeq) return;
    // 🔴 창 크기/위치 변화 자동 추종 (최대화·복원·이동·전체화면). resize 이벤트 누락/지연 보정.
    _mpvSyncRect();
    let s = null;
    try { s = await (await fetch("/api/main/player-state")).json(); } catch (e) {}
    if (!s || !s.ok) return;
    if (mySeq !== _mpvPlaySeq) return;   // fetch 동안 전환됨 — 늦은 응답의 신호 무시
    // 🔴 2026-06-12 되돌림: vw/vh 기반 fit-rect 재적용 _제거_. 영상 로드 중 리사이즈가
    //   VO 초기화와 경합해 첫 진입 렉을 유발 → mpv rect 는 _mpvRect()(풀폭, 창 크기 변화만 추종).
    bar.querySelector(".fs-vcur").textContent = _mpvFmt(s.time);
    bar.querySelector(".fs-vdur").textContent = _mpvFmt(s.duration);
    seek.dataset.dur = s.duration;
    if (!_mpvDragging && s.duration > 0) seek.value = Math.round((s.time / s.duration) * 1000);
    pp.textContent = s.pause ? "▶" : "❚❚";
    // 🔴 2026-06-11 #3c: mpv _영상 위_ 휠/ESC 신호 처리. mpv 네이티브 창이 HTML stage 위에
    //   떠 있어 영상 위 휠이 stage 핸들러에 안 닿음 → mpv 가 WHEEL_UP/DOWN·ESC 를 받아
    //   _nav_request/_close_request 로 신호(player-state.nav/close)하는데, 옛 폴링은 이를
    //   _읽지 않아_(게다가 state()가 읽고 리셋하니 영영 유실) 영상 위 휠로 넘기기가 안 됐음.
    //   이제 신호를 실제로 실행 → 영상 화면 위에서도 휠로 다음/이전, ESC 로 닫기 동작.
    if (s.nav) { if (s.nav > 0) _goNext(); else _goPrev(); return; }
    if (s.close) { _onAction("close"); return; }
  }, 250);
  return true;
}

// 현재 rect 를 계산해 직전과 다르면 mpv 에 반영 (변경 없으면 호출 안 함 → 깜빡임/부하 없음).
function _mpvSyncRect(force) {
  if (!_mpvActive || _mpvFsBusy) return;   // 전체화면 전환 중엔 동기화 중단(행 방지)
  const rc = _mpvRect();
  if (!rc) return;
  const key = rc.join(",");
  if (!force && key === _mpvLastRectKey) return;
  _mpvLastRectKey = key;
  _mpvPost("/api/main/player-rect", { rect: rc });
  _updateArrowLayout();   // rect 가 실제로 바뀐 순간에만 chevron 재배치 (폴링 250ms 마다 X)
}

// 현재 재생 프레임 → 사진 저장 (받은파일함/캡처). 토스트로 결과 안내.
async function _mpvCapture() {
  const p = _photos[_idx];
  if (!p || p.type !== "video") return;
  if (p.nativePath || p.id == null) { _fsToast("이 영상은 캡처할 수 없어요"); return; }
  const r = await _mpvPost("/api/main/player-capture", { id: Number(p.id) });
  if (r && r.ok) _fsToast("사진으로 저장됨 📷");
  else _fsToast("저장 실패");
}

function _mpvStop() {
  if (!_mpvActive && !_mpvPollTimer) return;
  _mpvActive = false;
  _mpvDragging = false;
  _mpvPlaySeq++;                // 진행 중 play 응답·낡은 폴 무효화 (전환 레이스 차단)
  _mpvVidW = 0; _mpvVidH = 0;   // fit-rect 치수 리셋 (다음 영상은 풀폭으로 시작)
  _mpvDimCandW = 0; _mpvDimCandH = 0;
  _mpvFsHidden = false;
  if (_mpvPollTimer) { clearInterval(_mpvPollTimer); _mpvPollTimer = null; }
  _mpvPost("/api/main/player-cmd", { action: "stop" });
  const bar = _container?.querySelector("#fs-vbar");
  if (bar) bar.classList.remove("show");
}

// 변환 폴백 URL (로컬 허브 전용). 게스트 박스엔 어댑터에 없음 → "" → 폴백 불가(카드).
function _videoTranscodeUrl(p) {
  if (!p || p.type !== "video") return "";
  if (typeof apiClient.getVideoTranscodeUrl !== "function") return "";
  try {
    return apiClient.getVideoTranscodeUrl(_state.get("token"), _state.get("key"), p.path);
  } catch { return ""; }
}

// 현재 영상의 리스너/타이머 정리 (다른 영상/뒤로가기 전환 시).
function _cleanupVideoDetect() {
  if (_videoFrameTimer) { clearTimeout(_videoFrameTimer); _videoFrameTimer = null; }
  if (_videoEl && _videoOnTimeUpdate) {
    try { _videoEl.removeEventListener("timeupdate", _videoOnTimeUpdate); } catch {}
  }
  if (_videoEl && _videoOnError) {
    try { _videoEl.removeEventListener("error", _videoOnError); } catch {}
  }
  _videoOnTimeUpdate = null;
  _videoOnError = null;
  // 오프라인 클립 재생(루프·무음) 잔여 상태가 다음 정상 영상에 새지 않게 리셋.
  if (_videoEl) { try { _videoEl.loop = false; _videoEl.muted = false; } catch (_) {} }
}

// 🔴 2026-06-05 (사용자 승인): 영상 재생 = _코덱 기준 미리 갈림길_.
//   p.needsTranscode: true = hevc 등 비호환 → _곧바로_ progressive 변환
//                     false = h264 계열 → raw 네이티브 직결
//                     null/undefined = vcodec 미상(아직 EXIF 백필 전) → raw-first + '프레임 0' 감지 폴백
//   미리 결정하므로 '네이티브 돌려보고 안되면 전환'의 지연·검정 플래시가 없음.
//   변환 중 UI = 썸네일 poster(검정 배경), 회색 스피너 X.
async function _loadVideoWithStatus(p) {
  if (!_videoEl || !p) return;
  if (_videoRetryTimer) { clearTimeout(_videoRetryTimer); _videoRetryTimer = null; }
  _cleanupVideoDetect();

  const rawUrl = _photoOriginalUrl(p);     // /api/main/stream?id=
  const tcUrl = _videoTranscodeUrl(p);     // /api/main/transcode?id= (없으면 "")
  const pid = p.id;
  const known = p.needsTranscode;          // true / false / null|undefined(미상)
  let transcoding = false;

  // poster = 영상 첫 프레임 썸네일 — 변환 전환 중에도 _검정 대신 썸네일_.
  try {
    const token = _state.get("token");
    const key = _state.get("key");
    if (token && key && p.path) {
      _videoEl.poster = apiClient.getVideoSpriteUrl(token, key, p.path, 0);
    }
  } catch {}

  _hideVideoCard();
  _videoEl.hidden = false;
  _videoEl.muted = false;

  // 변환 경로로 전환 (poster 유지 → 첫 프레임 도착까지 썸네일, 회색 스피너 없음).
  const switchToTranscode = () => {
    if (transcoding) return;
    if (_photos[_idx]?.id !== pid) return;
    if (!tcUrl) {  // 폴백 경로 없음(게스트) → 안내 카드
      _showVideoCard(
        "이 브라우저에서 바로 재생할 수 없는 영상이에요.<br>" +
        "⬇ 버튼으로 원본을 받아 다른 플레이어에서 열어보세요."
      );
      return;
    }
    transcoding = true;
    if (_videoFrameTimer) { clearTimeout(_videoFrameTimer); _videoFrameTimer = null; }
    try { _videoEl.pause(); } catch {}
    _videoEl.src = tcUrl;
    const pp = _videoEl.play();
    if (pp && typeof pp.catch === "function") pp.catch(() => {});
  };

  // '소리만' 감지(미상 코덱 전용): 영상 프레임 0 인데 재생(시간 진행)은 되는 상태 = 디코드 불가.
  const decodedFrames = () => {
    try {
      if (typeof _videoEl.getVideoPlaybackQuality === "function") {
        return _videoEl.getVideoPlaybackQuality().totalVideoFrames;
      }
      if (typeof _videoEl.webkitDecodedFrameCount === "number") {
        return _videoEl.webkitDecodedFrameCount;
      }
    } catch {}
    return -1;  // 측정 불가 → 폴백 안 함(raw 유지)
  };
  const checkFrames = () => {
    if (transcoding) return;
    if (_photos[_idx]?.id !== pid) return;
    if (_videoEl.currentTime <= 0.15) return;   // 재생이 진행돼야(소리 등) 판정
    const df = decodedFrames();
    const noVideoTrack = (_videoEl.videoWidth === 0 && _videoEl.readyState >= 2);
    if (df === 0 || noVideoTrack) switchToTranscode();   // 소리만 → 변환 폴백
  };

  // error: raw 단계면 변환 폴백 시도 / 변환 단계면 진짜 실패 → 카드.
  _videoOnError = () => {
    if (_photos[_idx]?.id !== pid) return;
    if (!transcoding) { switchToTranscode(); return; }
    try { _videoEl.pause(); } catch {}
    _videoEl.removeAttribute("src");
    _videoEl.hidden = true;
    _showVideoCard(
      "이 영상은 바로 재생할 수 없어요.<br>" +
      "⬇ 버튼으로 원본을 받아 다른 플레이어에서 열어보세요."
    );
  };
  _videoEl.addEventListener("error", _videoOnError);

  // ── 코덱 미리 판단으로 갈림길 ──
  if (known === true && tcUrl) {
    // hevc 등 비호환 = 곧바로 progressive (raw 시도·감지 없음 → 지연·검정 0)
    switchToTranscode();
    return;
  }

  // h264(false) 또는 미상(null) → raw 네이티브 시도
  _videoEl.src = rawUrl;
  const playP = _videoEl.play();
  if (playP && typeof playP.catch === "function") playP.catch(() => {
    // autoplay 차단 — controls ▶ 누르면 됨, poster 표시.
  });

  if (known === false) return;  // 알려진 h264 = 감지 불필요(문제 시 error 핸들러가 폴백)

  // 미상(null) → raw-first + '프레임 0' 감지 폴백 (백필이 vcodec 채우면 다음부턴 즉시 결정)
  _videoOnTimeUpdate = () => { checkFrames(); };
  _videoEl.addEventListener("timeupdate", _videoOnTimeUpdate);
  _videoFrameTimer = setTimeout(checkFrames, 900);   // timeupdate 안 와도 안전망 1회
}

function _updateArrows() {
  const prev = _container?.querySelector(".fs-arrow-prev");
  const next = _container?.querySelector(".fs-arrow-next");
  // 루프 네비게이션 — 사진 2장 이상이면 양방향 항상 가능(끝↔처음 순환).
  const many = _photos.length > 1;
  if (prev) prev.style.visibility = many ? "visible" : "hidden";
  if (next) next.style.visibility = many ? "visible" : "hidden";
}

// ── chevron 배치 (2026-06-12 회귀수정판 — 크기 고정·일관) ────────────────────
//   사용자 피드백(B): "영상마다 크기 다른 게 거슬림 + 최대화해도 안 바뀜"
//   → 여백 버킷(44/36/28/26px) _폐기_. chevron = _항상 44px_, 화면 끝 16px 고정(구글포토식).
//     사진/게스트<video> = HTML 위라 미디어와 살짝 겹쳐도 항상 보임 → 무조건 표시.
//     영상(mpv)          = OS 네이티브 창이 HTML 을 덮음 → chevron 은 _레터박스(HTML 소유)_
//                          에서만 보일 수 있음. 여백 < 64px(44+여유)이면 그쪽만 숨김
//                          (네비는 zone 클릭·휠·재생바 ⏮⏭ 그대로). 리사이즈/최대화 시
//                          _mpvOnResize → 재계산 → 여백 생기면 다시 나타남(재적응).
//   🔴 클릭 zone(_navZoneAt 30%)·hover 방향성(is-zone-*)·자동숨김은 _불변_ — 순수 시각만.
//   CSS 변수(--fs-chev-size/prev/next) + is-chev-*-off 클래스 → fullscreen.css 가 소비.
//   (cbx-box 게스트는 box-adapter 가 ::after{content:none} + 실물 버튼 — 영향 없음.)
const _CHEV_SIZE = 44;
function _updateArrowLayout() {
  if (!_container) return;
  const stage = _container.querySelector("#fs-stage");
  if (!stage) return;
  const r = stage.getBoundingClientRect();
  if (r.width < 10 || r.height < 10) return;
  let hidePrev = false, hideNext = false;
  let offR = 16;            // next chevron 우측 오프셋 — 정보패널 열림 시(영상) 패널 안쪽으로
  const cur = _photos[_idx];
  if (cur && cur.type === "video" && _mpvActive) {
    const MIN_GAP = _CHEV_SIZE + 20;
    const f = _mpvFitBox();
    if (f && _mpvVidW > 0 && _mpvVidH > 0) {
      const gL = Math.max(0, f.l - r.left);
      const boxRight = f.box.l + f.box.w;
      const gR = Math.max(0, boxRight - (f.l + f.w));
      hidePrev = gL < MIN_GAP;
      hideNext = gR < MIN_GAP;
      offR = Math.round(Math.max(0, r.right - boxRight) + 16);   // 패널 밑에 안 깔리게
    } else {
      hidePrev = hideNext = true;   // 치수 미확정(로드 직후) = mpv 풀폭 → HTML 여백 없음
    }
  }
  const st = _container.style;
  st.setProperty("--fs-chev-size", _CHEV_SIZE + "px");
  st.setProperty("--fs-chev-prev", "16px");
  st.setProperty("--fs-chev-next", offR + "px");
  _container.classList.toggle("is-chev-prev-off", hidePrev);
  _container.classList.toggle("is-chev-next-off", hideNext);
}

// ── 좌/우 navigation zone 판정 (2026-06-12 재설계 v2) ──────────────────────
//   🔴 v1 실패 교훈: .fs-arrow 버튼 hit-test 는 주입 CSS(pointer-events:none)·z-order·
//   네이티브 창(mpv) 에 너무 취약. → 클릭/탭 좌표를 _stage 기준으로 직접 판정_.
//   기하 = 옛 .fs-arrow 박스와 동일: 좌/우 30% 폭, 상단 헤더띠·하단 96px 컨트롤띠 제외.
//   반환: "prev" | "next" | "" (중앙/띠/줌 중/단일 항목).
function _navZoneAt(clientX, clientY) {
  if (_photos.length < 2) return "";          // 1장 = 네비게이션 무의미
  if (_scale > 1.05) return "";               // 확대 중 = 팬/줌 모드 (zone 비활성)
  const stage = _container?.querySelector("#fs-stage");
  if (!stage) return "";
  const r = stage.getBoundingClientRect();
  const headerEl = _container?.querySelector(".fs-header");
  const topGuard = headerEl ? headerEl.getBoundingClientRect().bottom : (r.top + 64);
  if (clientY < topGuard || clientY > r.bottom - 96) return "";   // 헤더/컨트롤 띠
  const x = (clientX - r.left) / Math.max(1, r.width);
  if (x <= 0.30) return "prev";
  if (x >= 0.70) return "next";
  return "";
}

// Phase D-2b: 로컬 ⭐즐겨찾기/🗑삭제 버튼 상태 — 사진 전환마다 갱신.
//   게스트엔 버튼이 없어 모두 no-op (id 못 찾음). 삭제함 뷰에선 🗑 → ↩(복구).
// 🆕 2026-06-21 풀스크린 '받은파일함에 담기' — ephemeral 외부 사진/영상을 _그때_ 복사+인덱싱(의도적 추가).
async function _fsKeepFile(p) {
  if (!p || !p._ephemeralPath) return;
  try {
    const r = await fetch("/api/main/keep-file", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path: p._ephemeralPath }),
    });
    const j = await r.json();
    if (j && j.ok) {
      _fsToast("받은파일함에 담았어요" + (j.name ? " · " + j.name : ""));
      p._ephemeralPath = null;            // 더는 ephemeral 아님(중복 담기 방지)
      if (j.id != null) p.id = j.id;
      _updateLocalActs(p);                // 담기 버튼 숨기고 즐겨찾기/삭제 복원
      try { window.cbxInvalidateGridCache?.(); } catch (_) {}
    } else { _fsToast("담기 실패"); }
  } catch (_) { _fsToast("담기 실패"); }
}

function _updateLocalActs(p) {
  // 🆕 2026-06-21 ephemeral(외부 미인덱싱) = 라이브러리에 없음 → 즐겨찾기/삭제/선택 숨기고 '📥 담기'만.
  const _eph = !!(p && p._ephemeralPath);
  const keepBtn = document.getElementById("fs-act-keep");
  if (keepBtn) keepBtn.style.display = _eph ? "" : "none";
  ["fs-act-fav", "fs-act-trash", "fs-act-cart"].forEach(id => {
    const b = document.getElementById(id);
    if (b) b.style.display = _eph ? "none" : "";
  });
  if (_eph) return;   // ephemeral 은 아래 id 기반 상태 갱신 불필요(버튼 숨김)
  const favBtn = document.getElementById("fs-act-fav");
  if (favBtn && p) {
    const on = !!p.isFavorite;
    favBtn.classList.toggle("is-on", on);
    const ic = favBtn.querySelector(".fs-act-icon");
    if (ic) ic.textContent = on ? "★" : "☆";
  }
  const trashBtn = document.getElementById("fs-act-trash");
  if (trashBtn) {
    const inTrash = document.body.dataset.hubView === "trash";
    const ic = trashBtn.querySelector(".fs-act-icon");
    if (ic) ic.textContent = inTrash ? "↩" : "🗑";
    trashBtn.setAttribute("aria-label", inTrash ? "복구" : "삭제함으로 이동");
  }
  // 🔗 출처 링크 버튼 — 이미지에 박힌 URL(삼성 인터넷 웹캡처 등) 이 있을 때만 노출.
  //   🔴 hidden 속성은 .fs-act{display:flex} 에 덮여 무시됨 → style.display 로 토글(인라인 우선).
  const linkBtn = document.getElementById("fs-act-srclink");
  if (linkBtn) linkBtn.style.display = (p && p.srcUrl) ? "" : "none";
  _updateCartBtn(p);
}

// 공유박스 담기 버튼 상태 — 현재 사진이 장바구니에 있으면 ✓(담김), 아니면 ➤.
function _updateCartBtn(p) {
  const btn = document.getElementById("fs-act-cart");
  if (!btn) return;
  const inCart = !!(p && shareCart.has(p.id));
  btn.classList.toggle("is-on", inCart);
  const ic = btn.querySelector(".fs-act-icon");
  if (ic) ic.innerHTML = inCart ? CHECK_SVG : SELECT_SVG;
  btn.setAttribute("aria-label", inCart ? "선택 해제" : "선택");
  btn.setAttribute("title", inCart ? "선택됨 (눌러서 해제)" : "선택 (공유·다운로드·삭제)");
}

// 로컬 토스트 — local-shell.css 의 #cbx-toast 재사용 (로컬 모드에만 로드됨).
function _fsToast(msg) {
  let t = document.getElementById("cbx-toast");
  if (!t) { t = document.createElement("div"); t.id = "cbx-toast"; document.body.appendChild(t); }
  t.textContent = msg;
  // 🔴 영상 재생 중엔 mpv 가 하단을 덮으므로 토스트를 상단(헤더 영역, mpv 밖)에 → 안 가려짐.
  if (_mpvActive) { t.style.top = "14px"; t.style.bottom = "auto"; }
  else { t.style.top = ""; t.style.bottom = ""; }
  t.classList.add("show");
  clearTimeout(t._timer);
  t._timer = setTimeout(() => t.classList.remove("show"), 1600);
}

// 삭제/복구 후 현재 항목을 _photos 에서 빼고 다음으로 (없으면 격자로 닫기).
function _removeCurrentAndAdvance() {
  _photos.splice(_idx, 1);
  if (_state) _state.set({ photos: _photos });
  if (_photos.length === 0) { _onAction("close"); return; }
  const target = Math.min(_idx, _photos.length - 1);
  _idx = -1;                 // _goTo 의 동일-idx 가드 우회 → 강제 재렌더
  _goTo(target);
}

// idx 변경 — 메인 진입점
// 🖼️ 오프라인 감상 (2026-06-16) — 원본 없는 항목: 우상단 프리뷰 아이콘 + 영상은 포스터 스틸.
function _setPreviewIcon(show) {
  const el = document.getElementById("fs-act-preview");
  if (el) el.style.display = show ? "" : "none";
}
function _showVideoStill(p) {
  // 영상 원본 없음 → 포스터(캐시)를 사진처럼 스틸로. mpv/video 정지.
  try { _mpvStop(); } catch (_) {}
  if (_videoEl) { try { _videoEl.pause(); } catch (_) {} _videoEl.removeAttribute("src"); _videoEl.hidden = true; }
  if (_imgEl) {
    _imgEl.hidden = false;
    _imgEl.style.transform = "";
    _imgEl.src = _stillUrl(p);   // 영상 포스터(캐시) — hub/박스 공용 빌더
  }
}
function _playOfflineClip(p) {
  // 🔴 2026-06-16: 원본 없어도(외장하드 분리) _이미 구운 5초 클립_ 이 있으면 루프·무음 재생.
  //   클립 캐시 없으면 video onerror → 포스터 스틸 폴백. (백엔드가 캐시히트면 원본 없이 서빙)
  if (!_videoEl) { _showVideoStill(p); return; }
  try { _mpvStop(); } catch (_) {}
  _cleanupVideoDetect();
  if (_imgEl) _imgEl.hidden = true;
  _videoEl.hidden = false;
  _videoEl.loop = true;
  _videoEl.muted = true;
  _videoEl.poster = _stillUrl(p);
  const _fb = function () {
    if (_photos[_idx] && _photos[_idx].id === p.id) _showVideoStill(p);
  };
  _videoEl.addEventListener("error", _fb, { once: true });
  try { _videoEl.pause(); } catch (_) {}
  _videoEl.src = _clipUrl(p);
  const pp = _videoEl.play();
  if (pp && pp.catch) pp.catch(function () {});
}
function _showPhotoStill(p) {
  // 🔴 사진 원본 없음(외장하드 분리) → 캐시 스틸 표시(검정 방지).
  //   🔴 2026-06-17: size=preview 로 요청 → 백엔드가 2048 프리뷰(구워졌으면)를 주고,
  //   없으면 400 격자 썸네일로 _스스로_ 폴백(api_main pv2048→400→404). 옛 버그=size 없이
  //   요청해 _항상 400_ 으로 덮어써, 구워둔 2048 을 작은 썸네일로 떨어뜨렸음(눈썩음).
  if (_imgEl) {
    _imgEl.hidden = false;
    _imgEl.style.transform = "";
    _imgEl.src = _stillUrl(p);
  }
}
async function _refreshPreviewIcon(p) {
  _setPreviewIcon(false);
  let exists = true;
  try { exists = await apiClient.itemExists(p.id); } catch (_) {}
  if (_photos[_idx]?.id !== p.id) return;   // 그새 넘어갔으면 무시
  _setPreviewIcon(!exists);
  if (!exists && p.type !== "video") _showPhotoStill(p);   // 오프라인 = 작은 캐시 썸네일
}

function _goTo(newIdx) {
  if (!Number.isFinite(newIdx)) return;
  const clamped = Math.max(0, Math.min(_photos.length - 1, newIdx));
  if (clamped === _idx && _imgEl && _imgEl.src) return;
  _idx = clamped;
  _state.set({ currentPhotoIdx: _idx });

  // 끝 10장 이내로 들어오면 다음 페이지 미리 로딩 (격자 lazy-load 한계 돌파)
  if (_fsHasMore && !_fsLoadingMore && _idx >= _photos.length - 10) {
    _fsLoadMore();
  }

  const p = _photos[_idx];
  if (!p) return;

  _resetZoom(false);
  _setPreviewIcon(false);   // 🖼️ 네비 즉시 아이콘 초기화 (아래 존재확인이 다시 켬)

  // photo vs video swap
  if (p.type === "video") {
    if (_imgEl) _imgEl.hidden = true;
    // 🔴 영상 = libmpv 임베드(HEVC 부드러움, 변환 0). 🖼️ 단 원본 없으면(외장하드 분리) 포스터 스틸 + 아이콘.
    (async () => {
      // 🔵 2026-06-19 채팅 영상(nativePath = 인덱스에 없는 절대경로) = id 가 null 이라 itemExists(null)
      //   이 false → offline 클립(없음)으로 새서 검정/X박스 되던 버그. 존재확인 _스킵_ 하고 바로 mpv.
      if (p.nativePath) {
        const ok = await _mpvPlay(p);
        if (_photos[_idx]?.id !== p.id) return;
        if (!ok) _fsToast("재생할 수 없는 영상입니다");
        return;
      }
      // 🔴 방어: 어댑터에 itemExists 없으면(과거 box 버그) undefined 호출=동기 throw → 재생블록 사망.
      const exists = (typeof apiClient.itemExists === "function")
        ? await apiClient.itemExists(p.id).catch(() => true) : true;
      if (_photos[_idx]?.id !== p.id) return;
      if (!exists) { _playOfflineClip(p); _setPreviewIcon(true); return; }   // 원본 없음 = 구운 5초 클립 재생(없으면 스틸 폴백) + 아이콘
      const ok = await _mpvPlay(p);
      if (_photos[_idx]?.id !== p.id) return;
      if (!ok) _loadVideoWithStatus(p);
    })();
  } else {
    _mpvStop();   // 영상→사진 전환 = mpv 정지
    if (_videoEl) {
      _cleanupVideoDetect();   // 영상→사진 전환 = 감지 리스너/타이머 정리 (변환 스트림도 src 제거로 끊김)
      try { _videoEl.pause(); } catch {}
      _videoEl.removeAttribute("src");
      _videoEl.hidden = true;
    }
    // 🩹 손상/열 수 없는 사진 — 이미지 로드 자체를 건너뛰고 안내 오버레이만. (원본 보존)
    //   return 하지 않음 → 화살표·프리로드(이웃 항목)는 정상 동작. 이미지 로드만 스킵.
    const _brokenEl = _container?.querySelector("#fs-broken");
    if (_brokenEl) {
      if (p.broken) {
        const nm = _brokenEl.querySelector("#fs-broken-name");
        if (nm) nm.textContent = p.filename || "";
        _brokenEl.hidden = false;
      } else {
        _brokenEl.hidden = true;
      }
    }
    if (p.broken && _imgEl) {
      _imgEl.hidden = true; _imgEl.onerror = null; _imgEl.removeAttribute("src");
    } else if (_imgEl) {
      _imgEl.hidden = false;
      _imgEl.decoding = "async";
      _resetOriginalState();
      // 🔴 2026-06-16: 프리뷰/원본 로드 실패(외장하드 분리 등) → 작은 격자 썸네일로 즉시 폴백(검정·깨진아이콘 방지).
      _imgEl.dataset.fb = "";
      _imgEl.onerror = () => {
        const cur = _photos[_idx];
        if (!cur || cur.type === "video" || _imgEl.dataset.fb === "1") return;
        _imgEl.dataset.fb = "1";   // 한 번만 폴백
        // 🆕 2026-06-22: 원본 로드 실패 시 폴백 = _작은 썸_(이미 있음) — 프리뷰(2048) on-demand 생성 방지(로컬 굽기 폐지).
        _imgEl.src = `/api/main/thumb?id=${encodeURIComponent(cur.id)}`;
      };
      const previewUrl = _photoPreviewUrl(p);
      // 🔴 2026-06-17: _항상 프리뷰(캐시 2048) 먼저_ 표시. 원본 업그레이드는 _ensureOriginalLoaded 가
      //   원본을 _성공적으로 (re)load 한 뒤에만_ 스왑 → 오프라인(외장하드 분리)서 원본 404 여도 _imgEl 은
      //   프리뷰 유지 = 깜빡임(엑박) 0. (옛 LRU 즉시-원본 스왑이 오프라인 깜빡임의 주범. 온라인은 원본이
      //   HTTP 캐시/LRU 라 _ensureOriginalLoaded 업그레이드가 ~즉시.)
      const cached = _decoded.get(previewUrl);
      if (cached) {
        cached.finally(() => {
          if (_imgEl && _photos[_idx]?.id === p.id) _imgEl.src = previewUrl;
        });
        _imgEl.src = previewUrl;
      } else {
        _imgEl.src = previewUrl;
      }
    }
  }

  _updateMeta(p);
  _updateCounters(p.id);
  _updateLocalActs(p);     // ⭐/🗑 상태 (로컬 전용, 게스트 no-op)
  _updateArrows();
  _updatePreloadWindow();
  if (p.type !== "video" && !p.broken) _refreshPreviewIcon(p);   // 🖼️ 사진 원본 없으면 프리뷰 아이콘 (영상·손상 제외)
  // 정보 패널이 열려 있으면 새 항목 메타로 갱신(슬라이드 재생 없이 내용만)
  if (document.getElementById("fs-info-panel")) _openInfoPanel(p);

  // 4K 원본 버튼 — 영상이면 숨김, 사진이면 표시 + loading 상태 reset
  const origBtn = document.getElementById("fs-act-original");
  if (origBtn) {
    origBtn.style.display = (p.type !== "video") ? "" : "none";
    origBtn.classList.remove("is-loading");
  }

  // ChatGPT 2차 자문 (2026-05-29): PC eligible 면 자동 원본 swap + 방향성 prefetch
  //   "PC는 원본 감동을 선제적으로 — 다음 3장 ahead + 1장 behind"
  //   stagger 300ms 분산으로 네트워크 burst 방지.
  if (_pcAutoTimer) { clearTimeout(_pcAutoTimer); _pcAutoTimer = null; }
  if (p.type !== "video" && !p.broken && _isDesktopOriginalEligible()) {
    // 1. 현재 사진 원본 — 이미 LRU hit 되어 표시 중이면 timer 불필요
    if (!_origLoaded && !_origLru.has(p.path)) {
      _pcAutoTimer = setTimeout(() => {
        _ensureOriginalLoaded("auto-pc");
      }, _PC_AUTO_DELAY);
    } else if (_origLru.has(p.path) && !_origLoaded) {
      // LRU hit but not yet displayed — 즉시 ensure (sequence id 가드)
      _ensureOriginalLoaded("lru-hit");
    }

    // 2. 방향성 prefetch — next 3장 + prev 1장 (또는 양쪽 1장씩 — 방향 미정 시)
    const dir = _lastDir;
    const indices = [];
    if (dir === "next") {
      for (let i = 1; i <= _PC_PREFETCH_AHEAD; i++) {
        if (_idx + i < _photos.length) indices.push(_idx + i);
      }
      for (let i = 1; i <= _PC_PREFETCH_BEHIND; i++) {
        if (_idx - i >= 0) indices.push(_idx - i);
      }
    } else if (dir === "prev") {
      for (let i = 1; i <= _PC_PREFETCH_AHEAD; i++) {
        if (_idx - i >= 0) indices.push(_idx - i);
      }
      for (let i = 1; i <= _PC_PREFETCH_BEHIND; i++) {
        if (_idx + i < _photos.length) indices.push(_idx + i);
      }
    } else {
      // 첫 진입 — 양쪽 1장씩만
      if (_idx + 1 < _photos.length) indices.push(_idx + 1);
      if (_idx - 1 >= 0) indices.push(_idx - 1);
    }

    // stagger 300ms — burst 방지
    const schedule = window.requestIdleCallback || ((cb) => setTimeout(cb, 600));
    indices.forEach((idx, i) => {
      const target = _photos[idx];
      if (!target) return;
      setTimeout(() => {
        // 다른 사진으로 넘어갔어도 LRU 에 미리 채워두는 건 OK (방향성)
        if (_state) schedule(() => _prefetchOriginalForPhoto(target), { timeout: 2000 });
      }, i * 300);
    });
  }
}

// 풀스크린 이어-로딩 — 격자가 보여준 50장 끝에서 다음 페이지를 직접 받아 _photos 에 append.
//   (버그: 격자 lazy-load 가 50장만 줘서 풀스크린 다음 이동이 막혔음. 2026-06-02)
//   격자와 동일한 apiClient.getPhotos 재사용(같은 _filter) + 격자 상태 동기화.
async function _fsLoadMore() {
  if (_fsLoadingMore || !_fsHasMore || !_state) return;
  _fsLoadingMore = true;
  try {
    const { photos, hasMore } = await apiClient.getPhotos(
      _state.get("token"), _state.get("key"),
      { page: _fsNextPage, limit: _FS_PAGE_SIZE, subfolder: _state.get("currentSubfolder") },
    );
    const existing = new Set(_photos.map(p => p.id));
    const fresh = (photos || []).filter(p => !existing.has(p.id));
    if (fresh.length) {
      _photos = _photos.concat(fresh);
      if (_state) _state.set({ photos: _photos, hasMore });
      window._gridState = _photos;   // 격자와 동기화(돌아갔을 때 일관)
      _updateArrows();               // 다음 화살표 다시 노출
    }
    _fsHasMore = !!hasMore;
    _fsNextPage += 1;
  } catch (e) {
    console.warn("[fullscreen] load more failed", e);
    _fsHasMore = false;
  } finally {
    _fsLoadingMore = false;
  }
}

// 반디뷰식 루프 네비게이션 — 끝/처음에서 안 끊기고 안내 후 순환 (2026-06-02 사용자 요청).
async function _goNext() {
  _lastDir = "next";
  if (_idx < _photos.length - 1) { _goTo(_idx + 1); return; }
  // 마지막 로딩분 끝 — 더 받을 게 있으면 받아서 진행
  if (_fsHasMore) {
    await _fsLoadMore();
    if (_idx < _photos.length - 1) { _goTo(_idx + 1); return; }
    if (_fsHasMore) return;   // 아직 더 있다고 표시되면 루프 보류(희귀)
  }
  // 진짜 끝 → 처음으로 순환 (도착 페이지 기준 토스트)
  if (_photos.length > 1) {
    _fsToast("첫 페이지입니다");
    _goTo(0);
  }
}
function _goPrev() {
  _lastDir = "prev";
  if (_idx > 0) { _goTo(_idx - 1); return; }
  // 첫 사진에서 이전 → 마지막으로 순환.
  //   🔴 단 _전체가 다 로드된 경우만_ (lazy 로딩 중엔 _photos.length-1 이 '로드된 마지막'
  //   일 뿐 진짜 끝이 아님 → 50번째를 끝으로 오인하는 버그. 2026-06-02 수정).
  if (_fsHasMore) { _fsToast("첫 페이지입니다"); return; }
  if (_photos.length > 1) {
    _fsToast("마지막 페이지입니다");
    _goTo(_photos.length - 1);
  }
}

// 반디뷰식 _프레임 없는_ 전체화면 — pywebview toggle_fullscreen 브리지. (2026-06-02)
//   창 자체를 frameless 전체화면 토글 + body.cbx-native-fs 로 사이드바·담기바 숨겨
//   사진이 화면 가장자리까지. 상태는 _nativeFs 로 JS 추적(w.fullscreen 버전 불안정).
function _fsToggleBridge() {
  return !!(window.pywebview && window.pywebview.api && window.pywebview.api.toggle_fullscreen);
}
function _toggleNativeFullscreen() {
  // 🔴 mpv(네이티브 영상)는 _별도 스레드 소유 자식 창_ 이라, pywebview 프레임리스 전체화면
  //   전환 중 그 자식 창으로 가는 _동기 메시지_ 가 데드락(앱 행)을 만들 수 있다.
  //   2026-06-12 (재생바 ⛶ 추가): 전면 차단(토스트) 대신 _안전 전환 절차_ 로 허용 —
  //   ① rect 동기화 일시중단 + ② 전환 동안 mpv 자식 창 win_hide(동기 메시지 표적 제거)
  //   → (hide 가 백엔드에 닿을 ~120ms 뒤) 토글 → ③ ~0.9초 정착 후 fit-rect 재동기화 + win_show.
  const doToggle = () => {
    if (_fsToggleBridge()) {
      try { window.pywebview.api.toggle_fullscreen(); } catch (_) {}
      _nativeFs = !_nativeFs;
      document.body.classList.toggle("cbx-native-fs", _nativeFs);
    } else {
      // 브라우저(?local=1) 폴백 — HTML Fullscreen API
      if (document.fullscreenElement) { try { document.exitFullscreen(); } catch (_) {} _updateFsBtnIcon(); return; }
      const el = (_container && _container.querySelector(".fs-root")) || document.documentElement;
      try { el.requestFullscreen && el.requestFullscreen(); } catch (_) {}
    }
    _updateFsBtnIcon();
  };
  if (_mpvActive) {
    _mpvGuardFsTransition(true);     // rect 동기화 중단 + win_hide 요청
    setTimeout(doToggle, 120);       // win_hide 가 실제 반영된 뒤 창 전환(레이스 차단)
    return;
  }
  doToggle();
}
function _exitNativeFullscreen() {
  // 🔴 전체화면 해제 전환도 동기화 중단 + mpv 창 숨김(행 방지) — 진입과 동일 절차.
  const doExit = () => {
    if (_nativeFs) {
      if (_fsToggleBridge()) { try { window.pywebview.api.toggle_fullscreen(); } catch (_) {} }
      _nativeFs = false;
      document.body.classList.remove("cbx-native-fs");
    }
    if (document.fullscreenElement) { try { document.exitFullscreen(); } catch (_) {} }
    _updateFsBtnIcon();
  };
  if (_mpvActive && _inNativeFs()) {
    _mpvGuardFsTransition(true);     // rect 동기화 중단 + win_hide
    setTimeout(doExit, 120);         // hide 반영 후 창 전환 (unmount 경로는 _mpvStop 선행 → 즉시)
    return;
  }
  doExit();
}
function _inNativeFs() { return _nativeFs || !!document.fullscreenElement; }

// 화면 가로/세로 전환 (모바일) — 폰을 돌린 것처럼 가로 고정 ↔ 해제.
//   방향(Screen Orientation) API 는 _전체화면 상태_ 에서만 lock 가능 → 함께 처리.
//   🔴 iOS(사파리/웹뷰)는 웹의 강제 회전을 OS 차원에서 막음 → 안내 토스트.
//   안드로이드 크롬/카톡/텔레그램 등은 정상 (제스처도 함께 회전돼 자연스러움).
async function _toggleLandscape() {
  if (_mpvActive) { _fsToast("영상은 창 최대화(□) 버튼으로 크게 볼 수 있어요"); return; }   // 🔴 영상+전체화면=행 차단
  const root = (_container && _container.querySelector(".fs-root")) || document.documentElement;
  const req = root.requestFullscreen || root.webkitRequestFullscreen;
  const orient = (typeof screen !== "undefined") ? screen.orientation : null;
  try {
    if (document.fullscreenElement) {
      // 이미 전체화면(가로) → 해제: 방향 잠금 풀고 전체화면 종료 → 세로 복귀
      try { orient && orient.unlock && orient.unlock(); } catch (_) {}
      await document.exitFullscreen();
      return;
    }
    if (!req) throw new Error("no-fullscreen");
    await req.call(root);
    if (orient && orient.lock) {
      await orient.lock("landscape");   // 진짜 가로 고정
    } else {
      throw new Error("no-orientation");
    }
  } catch (e) {
    _fsToast("이 브라우저는 가로 고정을 지원하지 않아요. 폰을 가로로 돌려주세요 📱↔");
  }
}

// 전체화면 버튼 아이콘: 평소=키우기(코너 브래킷), 전체화면 중=줄이기. (유튜브식)
const _FS_ICON_ENTER = '<svg viewBox="0 0 24 24" width="17" height="17" fill="currentColor" aria-hidden="true"><path d="M7 14H5v5h5v-2H7v-3zm-2-4h2V7h3V5H5v5zm12 7h-3v2h5v-5h-2v3zM14 5v2h3v3h2V5h-5z"/></svg>';
const _FS_ICON_EXIT  = '<svg viewBox="0 0 24 24" width="17" height="17" fill="currentColor" aria-hidden="true"><path d="M5 16h3v3h2v-5H5v2zm3-8H5v2h5V5H8v3zm6 11h2v-3h3v-2h-5v5zm2-11V5h-2v5h5V8h-3z"/></svg>';
function _updateFsBtnIcon() {
  const on = _inNativeFs();
  const btn = document.getElementById("fs-act-fullscreen");
  if (btn) {
    const ic = btn.querySelector(".fs-act-icon");
    if (ic) ic.innerHTML = on ? _FS_ICON_EXIT : _FS_ICON_ENTER;
    btn.setAttribute("aria-label", on ? "전체화면 끄기" : "전체화면");
    btn.setAttribute("title", on ? "전체화면 끄기 (Esc)" : "전체화면 (Enter)");
  }
  // 재생바 ⛶ (영상 mpv 전용) — 같은 상태로 동기화
  const vbtn = _container?.querySelector(".fs-vfull");
  if (vbtn) {
    vbtn.innerHTML = on ? _FS_ICON_EXIT : _FS_ICON_ENTER;
    vbtn.setAttribute("title", on ? "전체화면 끄기 (Esc)" : "전체화면 (Enter)");
  }
}

// 액션 dispatch
async function _onAction(act) {
  if (!_state) return;
  const p = _photos[_idx];

  // 🆕 2026-06-21 ephemeral(외부 미인덱싱) '받은파일함에 담기' + 라이브러리 액션 가드.
  if (act === "keep") { _fsKeepFile(p); return; }
  if (p && p._ephemeralPath && (act === "favorite" || act === "trash" || act === "like" || act === "comment")) {
    _fsToast("외부 파일이에요 — 📥 담기 후 사용할 수 있어요");
    return;
  }

  if (act === "close") {
    _mpvStop();   // 🔴 mpv 영상 정지 (← 닫기)
    const { viewRouter } = await import("../core/view-router.js");
    const back = _returnView || "grid";
    // 🆕 2026-06-23 외부로 연 사진/영상(cbxOpenFile) = _하던 작업으로 복귀_ (최근추가 점프 X).
    //   local-shell 이 저장한 컨텍스트(이전 뷰·문서 오버레이)로 복원. cbxRestoreMediaReturn 이 switch 수행.
    if (back === "__media_return__") {
      if (window.cbxRestoreMediaReturn) { try { window.cbxRestoreMediaReturn(); return; } catch (_) {} }
      viewRouter.switch("grid", { restore: true });   // 폴백
      return;
    }
    // 🔴 2026-06-17: 격자로 뒤로갈 때도 restore — 스켈레톤 재fetch 없이 캐시 목록 즉시 복원(EXIF 중 4초 지연 해소).
    //   (사이드바로 새로 들어가는 건 이 경로 아님 → fresh fetch 유지.)
    viewRouter.switch(back, (back === "box" || back === "grid") ? { restore: true } : {});
    return;
  }
  if (act === "prev") { _goPrev(); return; }
  if (act === "next") { _goNext(); return; }
  if (act === "preview-info") { _openInfoPanel(p); return; }   // 🖼️ 프리뷰 아이콘 = 파일정보 열기
  if (act === "srclink") {
    // 🔗 이미지 출처 URL 을 기본 브라우저로 (웹뷰 안 X). http(s) 만 서버가 허용.
    if (p && p.srcUrl && apiClient.openUrl) {
      apiClient.openUrl(p.srcUrl);
      _fsToast("출처 링크를 브라우저에서 열어요");
    }
    return;
  }
  if (act === "original" && p && p.type !== "video") {
    // 사용자 명시: "원본화질을 숨은 기능으로 만들지 않는 것" — 헤더 명시 버튼
    _ensureOriginalLoaded("button");
    // 토스트 — 토글 시각 피드백
    const btn = document.getElementById("fs-act-original");
    if (btn) {
      btn.classList.add("is-loading");
      // 1.5초 뒤 자동 해제 (load 끝나면 _ensureOriginalLoaded 가 src 교체)
      setTimeout(() => btn && btn.classList.remove("is-loading"), 1500);
    }
    return;
  }
  if (act === "like" && p) {
    try {
      const { reactionButton } = await import("../components/reaction-button.js");
      if (reactionButton && reactionButton.toggle) {
        await reactionButton.toggle(_state, p.id);
        _updateCounters(p.id);
      }
    } catch (e) { console.warn("[fullscreen] like failed", e); }
    return;
  }
  if (act === "comment" && p) {
    try {
      const { commentSheet } = await import("../components/comment-sheet.js");
      if (commentSheet && commentSheet.open) commentSheet.open(_state, p.id);
    } catch (e) { console.warn("[fullscreen] comment failed", e); }
    return;
  }
  if (act === "upload") {
    const { uploadModal } = await import("../components/upload-modal.js");
    if (uploadModal && uploadModal.open) uploadModal.open(_state);
    return;
  }
  if (act === "download" && p) {
    // 로컬: 백엔드가 Downloads 폴더로 복사 (pywebview <a download> 무시 회피).
    if (apiClient.downloadToDownloads) {
      try {
        const r = await apiClient.downloadToDownloads(p.path);
        _fsToast(r && r.ok ? `다운로드 폴더에 저장됨 · ${r.name}` : "다운로드 실패");
      } catch (e) { console.warn("[fullscreen] download failed", e); _fsToast("다운로드 실패"); }
      return;
    }
    // 게스트(실제 브라우저): 기존 <a download>
    try {
      const url = apiClient.getPhotoUrlOriginal(_state.get("token"), _state.get("key"), p.path);
      const a = document.createElement("a");
      a.href = url;
      a.download = p.path.split("/").pop() || "photo";
      document.body.appendChild(a);
      a.click();
      a.remove();
    } catch (e) { console.warn("[fullscreen] download failed", e); }
    return;
  }
  if (act === "reveal" && p && apiClient.revealOriginal) {
    try {
      const r = await apiClient.revealOriginal(p.id);
      if (!r || !r.ok) _fsToast("원본 위치를 열 수 없어요 (이동/삭제됐을 수 있음)");
    } catch (e) { console.warn("[fullscreen] reveal failed", e); }
    return;
  }
  if (act === "favorite" && p && apiClient.setFavorite) {
    try {
      const next = !p.isFavorite;
      await apiClient.setFavorite(p.id, next);
      p.isFavorite = next;
      _updateLocalActs(p);
      _fsToast(next ? "⭐ 즐겨찾기에 추가" : "즐겨찾기 해제");
    } catch (e) { console.warn("[fullscreen] favorite failed", e); }
    return;
  }
  if (act === "trash" && p && apiClient.setHidden) {
    const inTrash = document.body.dataset.hubView === "trash";
    try {
      await apiClient.setHidden(p.id, !inTrash);   // 일반→숨김 / 삭제함→복구
      try { window.cbxInvalidateGridCache?.(); } catch (_) {}   // 인덱스 변함 → 격자 캐시 무효(복귀 시 최신)
      _fsToast(inTrash ? "복구했어요" : "삭제함으로 옮겼어요 (30일 보관)");
      _removeCurrentAndAdvance();
    } catch (e) { console.warn("[fullscreen] trash failed", e); }
    return;
  }
  if (act === "zoom" && p && p.type !== "video") {
    // 더블클릭 토글과 동일: 맞춤(1x) ↔ 확대(2.5x).
    if (_scale > 1.05) { _scale = 1; _tx = 0; _ty = 0; }
    else { _scale = 2.5; _ensureOriginalLoaded("zoom-btn"); }
    _applyTransform();
    return;
  }
  if (act === "info" && p) {
    _openInfoPanel(p);
    return;
  }
  if (act === "fullscreen") {
    // 유튜브식 ⛶ 버튼 = Enter 키와 동일 (일반 사용자용 진입점).
    _toggleNativeFullscreen();
    return;
  }
  if (act === "landscape") {
    _toggleLandscape();   // 화면 가로/세로 전환 (방향 API + 전체화면)
    return;
  }
  if (act === "cart" && p) {
    // 전달(➤) = 이 사진을 선택/해제 토글. 풀스크린 유지(여러 장 연속 선택) → 닫고 하단 바에서 동작 선택.
    const now = shareCart.toggle(p.id);
    _updateCartBtn(p);
    _fsToast(now ? `✓ 선택 · ${shareCart.count()}개` : "선택 해제");
    return;
  }
  if (act === "more") {
    if (document.body.classList.contains("cbx-local")) { _toggleMoreMenu(); return; }
    alert("더보기 — 전체 저장 / 앨범 추가 (Phase 후속)");
  }
}

// Phase D-2b: 더보기 드롭다운 (로컬). 현재 = 원본 내려받기. 추후 항목 추가.
function _toggleMoreMenu() {
  // 🔴 영상(mpv)은 WebView2 위의 OS 네이티브 창이라 z-index 무효 → top:52px 의 드롭다운을
  //   덮어버린다. 메뉴가 열리는 동안만 영상 창을 숨겨(재생은 유지) HTML 메뉴가 보이게 한다.
  const _mpvShow = () => { if (_mpvActive) _mpvPost("/api/main/player-cmd", { action: "win_show" }); };
  const _mpvHide = () => { if (_mpvActive) _mpvPost("/api/main/player-cmd", { action: "win_hide" }); };
  const existing = document.getElementById("fs-more-menu");
  if (existing) { existing.remove(); _mpvShow(); return; }   // 토글로 닫기
  const p = _photos[_idx];
  const inCart = !!(p && shareCart.has(p.id));
  const inTrash = document.body.dataset.hubView === "trash";
  const menu = document.createElement("div");
  menu.id = "fs-more-menu";
  menu.className = "fs-more-menu";
  menu.innerHTML = `
    <button class="fs-more-item" type="button" data-more="cart">${inCart ? "선택 해제" : "선택"}</button>
    <button class="fs-more-item" type="button" data-more="info">파일 정보</button>
    <button class="fs-more-item" type="button" data-more="download">다운로드 폴더에 저장</button>
    <button class="fs-more-item" type="button" data-more="reveal">원본 위치 열기</button>
    <button class="fs-more-item fs-more-danger" type="button" data-more="trash">${inTrash ? "삭제함에서 복구" : "삭제함으로 이동"}</button>`;
  document.body.appendChild(menu);
  _mpvHide();
  ["cart", "info", "download", "reveal", "trash"].forEach((act) => {
    const el = menu.querySelector(`[data-more="${act}"]`);
    // 🔴 win_show 를 먼저 → 그 뒤 액션 실행. "파일 정보"는 패널이 열리며 스스로 rect 를 다시
    //   카브하므로(=영상이 패널 옆에 보임), 영상 창이 표시 상태여야 한다.
    if (el) el.addEventListener("click", () => { menu.remove(); _mpvShow(); _onAction(act); });
  });
  setTimeout(() => {
    const close = (e) => {
      if (!menu.contains(e.target)) { menu.remove(); _mpvShow(); document.removeEventListener("mousedown", close, true); }
    };
    document.addEventListener("mousedown", close, true);
  }, 0);
}

// Phase D-2b: 파일 정보 패널 (우측 슬라이드). DB 메타 + 현재 1장 EXIF.
function _fmtBytes(n) {
  if (!n && n !== 0) return "—";
  if (n < 1024) return n + " B";
  if (n < 1024 * 1024) return (n / 1024).toFixed(1) + " KB";
  if (n < 1024 * 1024 * 1024) return (n / (1024 * 1024)).toFixed(1) + " MB";
  return (n / (1024 * 1024 * 1024)).toFixed(2) + " GB";
}
function _fmtDate(epoch) {
  if (!epoch) return "—";
  try {
    const d = new Date(epoch * 1000);
    const p = (x) => String(x).padStart(2, "0");
    return `${d.getFullYear()}.${p(d.getMonth() + 1)}.${p(d.getDate())} ${p(d.getHours())}:${p(d.getMinutes())}`;
  } catch { return "—"; }
}
async function _openInfoPanel(p) {
  let data = { info: {}, exif: {} };
  try {
    if (apiClient.getItemInfo) data = await apiClient.getItemInfo(p.id);
  } catch (e) { console.warn("[fullscreen] info fetch failed", e); }
  if (_photos[_idx]?.id !== p.id) return;   // 탐색이 더 진행됐으면 무시(레이스 방지)
  const info = data.info || {};
  const exif = data.exif || {};

  const row = (k, v) => v ? `<div class="fs-info-row"><div class="fs-info-k">${k}</div><div class="fs-info-v">${_esc(String(v))}</div></div>` : "";
  const dims = (info.width && info.height) ? `${info.width} × ${info.height}` : "";
  const typeLabel = { photo: "사진", video: "영상", audio: "음악", doc: "문서", other: "기타" }[info.type] || info.type || "";
  // 영상 메타 (mpv 추출 — DB 캐시)
  const _fmtDur = (s) => {
    s = Math.max(0, Math.floor(Number(s) || 0));
    const h = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), x = s % 60;
    const p = (n) => String(n).padStart(2, "0");
    return h ? `${h}:${p(m)}:${p(x)}` : `${m}:${p(x)}`;
  };
  const isVid = info.type === "video";
  const durStr = (isVid && info.duration) ? _fmtDur(info.duration) : "";
  const fpsStr = (isVid && info.fps) ? `${Math.round(Number(info.fps) * 100) / 100} fps` : "";
  const codecStr = (isVid && info.vcodec) ? String(info.vcodec).toUpperCase() : "";

  const isPhoto = info.type === "photo";
  // 📷 컨텍스트 저장 — 위임 클릭 핸들러(복사·카드·전체EXIF)가 최신 데이터 읽음 (탐색해도 갱신).
  _infoCtx = { p, info };

  // 📷 EXIF — 그룹화(카메라·렌즈 / 노출 / 이미지). 백엔드 read_core 결과(반디뷰급+).
  const _groupHtml = (g) => (g && g.rows && g.rows.length)
    ? `<div class="fs-info-sec">${_esc(g.title)}</div>` + g.rows.map(([k, v]) => row(k, v)).join("")
    : "";
  let exifRows = "";
  if (isPhoto && Array.isArray(info.exifGroups) && info.exifGroups.length) {
    exifRows = info.exifGroups.map(_groupHtml).join("");
  } else if (exif.camera || exif.datetime || exif.fnumber || exif.iso) {
    exifRows = `<div class="fs-info-sec">EXIF</div>` +    // 폴백(구버전)
      row("카메라", exif.camera) + row("촬영 일시", exif.datetime) +
      row("조리개", exif.fnumber ? ("f/" + exif.fnumber) : "") + row("ISO", exif.iso);
  }

  // 📋 복사 / 🖼️ 카드 — 동호인 커뮤니티 공유. _GPS 제외_ (집 위치 노출 방지).
  const copyBar = (isPhoto && info.exifCopy)
    ? `<div class="fs-info-actions">` +
        `<button type="button" class="fs-info-btn" data-act="copy-text">📋 정보 복사</button>` +
        `<button type="button" class="fs-info-btn fs-info-btn-card" data-act="copy-card">🖼️ 카드로 복사</button>` +
      `</div>`
    : "";

  // 📍 위치 — GPS 좌표(DMS) + 장소 + 지도 아웃링크. _패널 표시 전용_ (복사/카드엔 안 들어감).
  const _btnStyle = "padding:5px 12px;border-radius:8px;border:1px solid rgba(128,128,128,.4);background:transparent;color:inherit;cursor:pointer;font-size:13px";
  const hasGeo = info.gpsLat != null && info.gpsLon != null;
  const geoHtml = hasGeo
    ? `<div class="fs-info-sec">📍 위치</div>` +
      row("좌표", info.gpsDms || "") +
      row("장소", info.place || "") +
      `<div class="fs-info-row"><div class="fs-info-v" style="display:flex;gap:8px;margin-top:6px;flex-wrap:wrap">` +
        `<button type="button" class="fs-map-btn" data-map="naver" data-lat="${info.gpsLat}" data-lon="${info.gpsLon}" style="${_btnStyle}">네이버 지도</button>` +
        `<button type="button" class="fs-map-btn" data-map="google" data-lat="${info.gpsLat}" data-lon="${info.gpsLon}" style="${_btnStyle}">구글 지도</button>` +
      `</div></div>`
    : "";

  // 📁 파일 위치 — 원본 + (있으면) 작은썸·큰썸(압축본) 위치 바로가기. 압축본 필요할 때.
  const _miniLoc = (which, label) =>
    `<div class="fs-info-row fs-info-loc-mini" data-id="${_esc(String(p.id))}" data-which="${which}" title="탐색기에서 위치 열기">` +
      `<div class="fs-info-v">${label}</div></div>`;
  const locHtml = p.path
    ? `<div class="fs-info-sec">📁 파일 위치</div>` +
      `<div class="fs-info-row fs-info-loc" data-id="${_esc(String(p.id))}" data-which="orig" style="cursor:pointer" title="원본 폴더 열기">` +
        `<div class="fs-info-v" style="word-break:break-all;text-decoration:underline;opacity:.92">${_esc(p.path)}</div></div>` +
      (info.exists === false
        ? `<div class="fs-info-row"><div class="fs-info-v" style="color:#f0a35c;font-size:12px">원본 미연결 — 위 위치(외장하드 등) 연결 시 원본 재생·확대</div></div>` : "") +
      (info.cacheSmall ? _miniLoc("small", "📦 작은 썸네일(압축본) 위치 열기") : "") +
      (info.cacheLarge ? _miniLoc("large", "🖼️ 큰 썸네일(2048·압축본) 위치 열기") : "")
    : "";

  // 🔗 출처 URL — 갤럭시 스크린샷 등에 박힌 딥링크(SEF capurl). 클릭 = 기본 브라우저로 열기. (2026-06-17)
  const srcHtml = p.srcUrl
    ? `<div class="fs-info-sec">🔗 출처</div>` +
      `<div class="fs-info-row fs-info-src" data-src-url="${_esc(p.srcUrl)}" style="cursor:pointer" title="브라우저로 열기">` +
        `<div class="fs-info-v" style="word-break:break-all;text-decoration:underline;opacity:.92;color:#5b8cff">${_esc(p.srcUrl)}</div></div>`
    : "";

  // 🔬 전체 EXIF 더보기 — 클릭 시점에만 IFD/XMP 전체 덤프 계산(미리 X).
  const moreBar = isPhoto
    ? `<div class="fs-info-more">` +
        `<button type="button" class="fs-info-more-btn" data-act="exif-full">전체 EXIF 더보기 ▾</button>` +
        `<div class="fs-info-full" hidden></div>` +
      `</div>`
    : "";

  const resoVal = isPhoto ? (info.imageInfo || dims) : dims;
  const bodyHtml = `
      ${row("파일명", info.filename)}
      ${row("종류", typeLabel)}
      ${row("해상도", resoVal)}
      ${row("길이", durStr)}
      ${row("프레임레이트", fpsStr)}
      ${row("코덱", codecStr)}
      ${row("크기", _fmtBytes(info.size))}
      ${row("날짜", _fmtDate(info.takenAt))}
      ${copyBar}
      ${exifRows}
      ${geoHtml}
      ${locHtml}
      ${srcHtml}
      ${moreBar}`;

  // 이미 열려 있으면 내용만 교체(슬라이드 재생 X) — 탐색 중 갱신.
  const existing = document.getElementById("fs-info-panel");
  if (existing) {
    const body = existing.querySelector(".fs-info-body");
    if (body) body.innerHTML = bodyHtml;
    existing.classList.add("is-open");
    if (_mpvActive) _mpvSyncRect(true);
    return;
  }

  const panel = document.createElement("div");
  panel.id = "fs-info-panel";
  panel.className = "fs-info-panel";
  panel.innerHTML = `
    <div class="fs-info-head">
      <div class="fs-info-title">파일 정보</div>
      <button class="fs-info-close" type="button" aria-label="닫기">×</button>
    </div>
    <div class="fs-info-body">${bodyHtml}</div>`;
  document.body.appendChild(panel);
  requestAnimationFrame(() => {
    panel.classList.add("is-open");
    if (_mpvActive) _mpvSyncRect(true);   // 영상 우측 폭 줄여 패널 자리 확보(안 가림)
  });
  const _close = () => {
    panel.classList.remove("is-open");
    setTimeout(() => panel.remove(), 200);
    if (_mpvActive) _mpvSyncRect(true);   // 영상 다시 꽉 차게
  };
  panel.querySelector(".fs-info-close").addEventListener("click", _close);
  // 📍 지도 버튼 + 📁 위치 클릭 — 위임(패널에 1회)이라 내용 교체돼도 유지.
  panel.addEventListener("click", (e) => {
    const b = e.target.closest && e.target.closest(".fs-map-btn");
    if (b) {
      const lat = b.dataset.lat, lon = b.dataset.lon;
      const url = b.dataset.map === "naver"
        ? `https://map.naver.com/p/search/${lat},${lon}`
        : `https://www.google.com/maps?q=${lat},${lon}`;
      try { window.open(url, "_blank"); } catch (_) {}
      return;
    }
    // 📁 위치 열기 — 원본 / 작은썸(small) / 큰썸(large). data-which 로 분기.
    const loc = e.target.closest && (e.target.closest(".fs-info-loc") || e.target.closest(".fs-info-loc-mini"));
    if (loc && loc.dataset.id && apiClient.revealOriginal) {
      const which = loc.dataset.which || "orig";
      apiClient.revealOriginal(loc.dataset.id, which)
        .then(r => { if (!r || !r.ok) _fsToast(which === "orig" ? "폴더를 열 수 없어요 (외장하드 등 연결 필요)" : "썸네일이 아직 안 만들어졌어요"); })
        .catch(() => _fsToast("폴더를 열 수 없어요"));
      return;
    }
    // 📋 정보 복사 — GPS 제외 텍스트 + — CatchBox.
    const ct = e.target.closest && e.target.closest('[data-act="copy-text"]');
    if (ct) { _copyExifText(); return; }
    // 🖼️ 카드로 복사 — 사진+EXIF+로고 이미지 (GPS 제외).
    const cc = e.target.closest && e.target.closest('[data-act="copy-card"]');
    if (cc) { _copyExifCard(cc); return; }
    // 🔬 전체 EXIF 더보기 — 클릭 시점에만 계산.
    const ef = e.target.closest && e.target.closest('[data-act="exif-full"]');
    if (ef) { _toggleExifFull(ef); return; }
    // 🔗 출처 URL 클릭 → 기본 브라우저로 열기 (링크 버튼과 동일 경로).
    const src = e.target.closest && e.target.closest(".fs-info-src");
    if (src && src.dataset.srcUrl && apiClient.openUrl) {
      apiClient.openUrl(src.dataset.srcUrl);
    }
  });
}

// 📋 EXIF 텍스트 복사 (GPS 제외 — 백엔드 exifCopy 가 이미 위치 빼고 — CatchBox 서명 포함).
async function _copyExifText() {
  const info = _infoCtx && _infoCtx.info;
  const txt = info && info.exifCopy;
  if (!txt) { _fsToast("복사할 정보가 없어요"); return; }
  try {
    await navigator.clipboard.writeText(txt);
    _fsToast("정보를 복사했어요 — 어디든 붙여넣기");
  } catch (_) {
    // 폴백: textarea
    try {
      const ta = document.createElement("textarea");
      ta.value = txt; ta.style.position = "fixed"; ta.style.opacity = "0";
      document.body.appendChild(ta); ta.select();
      document.execCommand("copy"); ta.remove();
      _fsToast("정보를 복사했어요");
    } catch (e2) { _fsToast("복사 실패"); }
  }
}

// 🔬 전체 EXIF 더보기 토글 — 펼칠 때만 /main/exif-full 호출(LAZY).
async function _toggleExifFull(btn) {
  const wrap = btn.parentElement;
  const box = wrap && wrap.querySelector(".fs-info-full");
  if (!box) return;
  if (!box.hidden) {   // 접기
    box.hidden = true; btn.textContent = "전체 EXIF 더보기 ▾"; return;
  }
  const p = _infoCtx && _infoCtx.p;
  if (!p) return;
  btn.textContent = "전체 EXIF 불러오는 중…";
  let data = { groups: [], xmp: null };
  try { if (apiClient.getExifFull) data = await apiClient.getExifFull(p.id); } catch (_) {}
  if (!_infoCtx || _infoCtx.p?.id !== p.id) return;   // 탐색 진행됐으면 무시
  const groups = (data && data.groups) || [];
  let html = "";
  for (const g of groups) {
    html += `<div class="fs-full-grp">${_esc(g.name)}</div>`;
    for (const [k, v] of (g.rows || [])) {
      html += `<div class="fs-full-row"><span class="fs-full-k">${_esc(k)}</span><span class="fs-full-v">${_esc(v)}</span></div>`;
    }
  }
  if (data && data.xmp) {
    html += `<div class="fs-full-grp">XMP</div><pre class="fs-full-xmp">${_esc(data.xmp)}</pre>`;
  }
  if (!html) html = `<div class="fs-full-row"><span class="fs-full-v" style="opacity:.6">추가 EXIF 정보가 없어요</span></div>`;
  box.innerHTML = html;
  box.hidden = false;
  btn.textContent = "전체 EXIF 접기 ▴";
}

// 🖼️ EXIF 카드 복사 — 사진 + EXIF + CatchBox 로고를 한 장 이미지로. GPS 제외.
async function _copyExifCard(btn) {
  const ctx = _infoCtx;
  if (!ctx || !ctx.info) { _fsToast("카드를 만들 수 없어요"); return; }
  const old = btn.textContent;
  btn.textContent = "카드 만드는 중…"; btn.disabled = true;
  try {
    const blob = await _renderExifCard(ctx.p, ctx.info);
    if (!blob) throw new Error("no blob");
    let copied = false;
    try {
      if (window.ClipboardItem && navigator.clipboard && navigator.clipboard.write) {
        await navigator.clipboard.write([new ClipboardItem({ "image/png": blob })]);
        copied = true;
      }
    } catch (_) { copied = false; }
    // 다운로드도 항상 제공(붙여넣기 안 되는 환경 대비 + 보관용)
    try {
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = `CatchBox_${(ctx.info.filename || "photo").replace(/\.[^.]+$/, "")}.png`;
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 4000);
    } catch (_) {}
    _fsToast(copied ? "카드를 복사했어요 — 커뮤니티에 붙여넣기 (저장본도 받음)" : "카드를 저장했어요");
  } catch (e) {
    console.warn("[fullscreen] card build failed", e);
    _fsToast("카드 생성 실패");
  } finally {
    btn.textContent = old; btn.disabled = false;
  }
}

function _loadImg(src) {
  return new Promise((res, rej) => {
    const im = new Image();
    im.onload = () => res(im);
    im.onerror = rej;
    im.src = src;
  });
}

// 🖼️ EXIF 카드 캔버스 렌더 → PNG blob. 사진(2048 프리뷰) + EXIF + CatchBox 로고. GPS 제외.
async function _renderExifCard(p, info) {
  const card = info.exifCard || {};
  const previewUrl = _photoPreviewUrl(p) || `/api/main/thumb?id=${encodeURIComponent(p.id)}`;  // 🆕 로컬=원본(프리뷰 생성 방지)
  let img;
  try { img = await _loadImg(previewUrl); }
  catch (_) {
    try { img = await _loadImg(`/api/main/thumb?id=${encodeURIComponent(p.id)}`); }
    catch (e) { return null; }
  }
  const iw = img.naturalWidth || 1, ih = img.naturalHeight || 1;
  const W = 1200, pad = 44;
  let drawW = W - pad * 2, drawH = Math.round(drawW * ih / iw);
  const maxH = 780;
  if (drawH > maxH) { drawH = maxH; drawW = Math.round(maxH * iw / ih); }
  const photoX = Math.round((W - drawW) / 2), photoY = pad;

  const FONT = " 'Malgun Gothic', system-ui, sans-serif";
  const lines = [];
  if (card.model) lines.push({ t: card.model, f: "700 36px", c: "#F2F4F8", h: 50 });
  if (card.lens) lines.push({ t: card.lens, f: "400 23px", c: "#9AA3B2", h: 34 });
  const settings = (card.settings && card.settings.length) ? card.settings.join("    ·    ") : "";
  if (settings) lines.push({ t: settings, f: "600 27px", c: "#7C9CFF", h: 42 });
  const meta = [card.datetime, card.dims].filter(Boolean).join("    ·    ");
  if (meta) lines.push({ t: meta, f: "400 19px", c: "#717A89", h: 30 });
  if (!lines.length) lines.push({ t: info.filename || "사진", f: "700 32px", c: "#F2F4F8", h: 46 });

  const fpTop = 32, fpBottom = 64;   // 로고 자리 확보(하단)
  const footerH = fpTop + lines.reduce((a, l) => a + l.h, 0) + fpBottom;
  const H = photoY + drawH + footerH;

  const dpr = 2;
  const cv = document.createElement("canvas");
  cv.width = W * dpr; cv.height = H * dpr;
  const ctx = cv.getContext("2d");
  ctx.scale(dpr, dpr);
  ctx.fillStyle = "#0E1117"; ctx.fillRect(0, 0, W, H);
  ctx.fillStyle = "#000"; ctx.fillRect(photoX, photoY, drawW, drawH);
  ctx.drawImage(img, photoX, photoY, drawW, drawH);
  ctx.strokeStyle = "rgba(255,255,255,.08)"; ctx.lineWidth = 1;
  ctx.strokeRect(photoX + 0.5, photoY + 0.5, drawW - 1, drawH - 1);

  ctx.textBaseline = "top";
  let ty = photoY + drawH + fpTop;
  const maxTextW = W - pad * 2 - 40;
  for (const l of lines) {
    ctx.font = l.f + FONT;
    ctx.fillStyle = l.c;
    let t = l.t;
    if (ctx.measureText(t).width > maxTextW) {
      while (t.length > 1 && ctx.measureText(t + "…").width > maxTextW) t = t.slice(0, -1);
      t += "…";
    }
    ctx.fillText(t, pad, ty);
    ty += l.h;
  }
  // CatchBox 로고 + 워드마크 (우하단 서명)
  _drawCatchBoxLogo(ctx, W, H, pad);

  return await new Promise((res) => cv.toBlob(res, "image/png"));
}

// cbx-logo 심볼(viewBox 0 0 678 712) — 블루베리 #5558D9. 우하단에 로고+CatchBox 워드마크.
function _drawCatchBoxLogo(ctx, W, H, pad) {
  const sizePx = 38;
  const word = "CatchBox";
  ctx.font = "700 25px 'Malgun Gothic', system-ui, sans-serif";
  const wordW = ctx.measureText(word).width;
  const gap = 11;
  const totalW = sizePx + gap + wordW;
  const x = W - pad - totalW;
  const y = H - pad + 4 - sizePx;   // 하단 패딩 안쪽

  const s = sizePx / 712;
  ctx.save();
  ctx.translate(x, y);
  ctx.scale(s, s);
  ctx.fillStyle = "#5558D9";
  ctx.fill(new Path2D("M338 23 L615 183 L535 230 L338 116 L142 229 L142 457 L338 570 L535 457 L615 503 L338 663 L61 503 L61 183 Z"));
  ctx.strokeStyle = "#5558D9"; ctx.lineWidth = 30; ctx.lineCap = "round"; ctx.lineJoin = "round";
  ctx.stroke(new Path2D("M164 243 L338 343 L512 243 M338 343 L338 544"));
  ctx.restore();

  ctx.font = "700 25px 'Malgun Gothic', system-ui, sans-serif";
  ctx.fillStyle = "#C9CCE8";
  ctx.textBaseline = "middle";
  ctx.fillText(word, x + sizePx + gap, y + sizePx / 2 + 1);
  ctx.textBaseline = "top";
}

// 2026-05-30 (3 AI 만장일치): Fullscreen API 호출 폐기.
//   PC 에서 강제 화면 전체 전환 = 사용자 제어권 침해 (브라우저 창 통제권 박탈).
//   카톡/모바일도 자체 UI 가 알아서 처리. 우리 코드 끼어들지 않음.
//   _tryNativeFullscreen / _exitNativeFullscreen 함수 _완전 폐기_.

// ── UI 토글 (클릭 = 보임 ↔ 숨김) + 3초 무동작 자동 숨김 ──
// 2026-05-30 (사용자 명시): _showUi 두 가지 모드 분리.
//   _showUiAutoHide(): 화살표 영역 click 시 — 메뉴 잠시 보였다 3초 후 자동 사라짐
//   _toggleUiPersistent(): 중앙 영역 click 시 — 메뉴 토글, 자동 hide 없음
//     보임 상태에서 한 번 더 누르면 사라짐 (사용자 명시: "한번더 누르면 사라져")
function _showUiAutoHide() {
  clearTimeout(_hideTimer);
  _container?.classList.add("is-ui-visible");
  // 2026-06-02 사용자: 헤더 기본 숨김 + 마우스 hover 시 표시, 무동작 2.5초 후 자동숨김
  //   (영상플레이어식 — show-on-move + idle-hide. 옛 toggle-on-move 버그와 다름.)
  _hideTimer = setTimeout(() => {
    if (_container) _container.classList.remove("is-ui-visible");
  }, 2500);
}
function _hideUi() {
  clearTimeout(_hideTimer);
  _container?.classList.remove("is-ui-visible");
}
function _toggleUiPersistent() {
  if (!_container) return;
  // 로컬 허브 모드(2026-06-01): 헤더 _항상 노출+클릭_. single-click 토글 무력화.
  //   게스트의 "중앙 클릭→메뉴 토글" 모델은 폰 감상용 / 로컬은 PC 큰화면이라
  //   헤더 상시 클릭이 자연스러움. 토글이 헤더를 숨겨 "보이는데 안 눌림" + 더블클릭 줌
  //   타이밍 꼬임의 원인. 로컬은 is-ui-visible 항상 유지 → 헤더 클릭 + 줌 둘 다 정상.
  //   게스트 영향 0 (cbx-local 클래스는 로컬 어댑터만 추가).
  if (document.body.classList.contains("cbx-local")) {
    _showUiAutoHide();   // 로컬: 클릭도 보였다 자동숨김 (hover 모델과 일관)
    return;
  }
  clearTimeout(_hideTimer);  // 자동 hide timer 제거 (영구 상태)
  if (_container.classList.contains("is-ui-visible")) {
    _container.classList.remove("is-ui-visible");
  } else {
    _container.classList.add("is-ui-visible");
  }
}
// 옛 호출 호환 — _showUi / _toggleUi alias
const _showUi = _showUiAutoHide;
const _toggleUi = _toggleUiPersistent;

export const fullscreenView = {
  async mount(container, state, params = {}) {
    _container = container;
    _state = state;
    _mpvInjectCss();   // 🔴 재생바 CSS(기본 숨김) 항상 주입 — 사진으로 시작해도 바가 잘못 노출 안 됨
    _mpvLastRectKey = "";
    // 🔴 단일 영상(채팅 HEVC → mpv) = params.items 로 명시 전달 → _gridState 안 건드림.
    const _explicitItems = Array.isArray(params.items) && params.items.length ? params.items : null;
    _photos = _explicitItems
      ? _explicitItems
      : (window._gridState && window._gridState.length > 0)
        ? window._gridState
        : (state.get("photos") || []);
    _idx = Math.max(0, Math.min(_photos.length - 1, params.startIdx || 0));
    _returnView = params.returnView || "grid";   // 칸5-S-5: 탐색기 복귀 지원

    // 이어-로딩 상태 초기화 — 격자가 hasMore 면 풀스크린이 이어서 받음.
    //   (guest 가 전체목록 한번에 넘기면 hasMore!==true → 추가 로딩 안 함. 단일 영상도 X.)
    _fsHasMore = _explicitItems ? false : (state.get("hasMore") === true);
    _fsNextPage = Math.floor(_photos.length / _FS_PAGE_SIZE) + 1;
    _fsLoadingMore = false;

    if (_photos.length === 0) {
      container.innerHTML = `<div class="placeholder">사진이 없어요</div>`;
      return;
    }

    const folderName = state.get("folderName") || "캐치박스 4K 원본앨범";
    state.set({ currentPhotoIdx: _idx, view: "fullscreen" });

    container.innerHTML = _renderShell(folderName);
    container.classList.add("is-fullscreen", "is-ui-visible");

    // 헤더바 / floating menu 숨김 (풀스크린 진입 시)
    const hb = document.getElementById("headerBar");
    if (hb) hb.style.display = "none";
    const fm = document.getElementById("floatingMenu");
    if (fm) fm.hidden = true;

    // 2026-05-30 (3 AI 만장일치): kakao-fs sticky + Fullscreen API 모두 _폐기_.
    //   카톡 / Chrome 모바일 / PC 모두 _옛 share_files.html lightbox 패턴 그대로_:
    //   position:fixed; inset:0 로 overlay 띄우고 끝. browser/OS 자체 동작에 맡김.
    //   body overflow 도 안 잠금 — 카톡 frame 접힘 동작 유지.

    _imgEl = container.querySelector("#fs-photo");
    _videoEl = container.querySelector("#fs-video");
    _preloadHost = container.querySelector("#fs-preload");

    // 적응형 chevron — 미디어 로드 완료 시 실제 표시 rect(자연비)로 재계산.
    //   (요소는 unmount 의 innerHTML="" 로 함께 파괴 → 리스너 누수 없음.
    //    preview→원본 src 교체는 같은 비율이라 재계산 무해.)
    _imgEl.addEventListener("load", _updateArrowLayout);
    _videoEl.addEventListener("loadedmetadata", _updateArrowLayout);

    const stage = container.querySelector("#fs-stage");
    const headerEl = container.querySelector(".fs-header");

    // 헤더 클릭 → 닫기 / 액션 버튼 / 메타 영역 등
    headerEl.addEventListener("click", (e) => {
      const closeBtn = e.target.closest(".fs-close");
      if (closeBtn) { _onAction("close"); return; }
      const actBtn = e.target.closest(".fs-act");
      if (actBtn) {
        e.stopPropagation();
        _onAction(actBtn.dataset.act);
        return;
      }
    });
    // 2026-06-12 재설계 v2 — 좌표 zone navigation (카톡 앨범식 + 구글포토 chevron):
    //     좌측 30% click/tap → prev / 우측 30% → next (즉시, 더블클릭 대기 없음)
    //     중앙 40% → 메뉴 toggle / 더블클릭·더블탭 → zoom (기존 그대로)
    //   🔴 .fs-arrow 버튼 hit-test 폐기 — 클릭은 stage 좌표로 _navZoneAt 이 판정.
    //     (v1 실패: local-adapter 주입 pointer-events:none 이 버튼 클릭을 사진으로 흘려보냄.
    //      좌표 판정은 이미지/영상/video-card _무엇이 클릭을 받아도_ 동작 — 구조적으로 강건.)
    //   chevron(.fs-arrow::after) 은 순수 시각. cbx-box 만 box-adapter 가 실물 버튼으로 사용.

    // zone/화살표 click — capture phase 에서 가로채기 (single click 즉시 처리)
    stage.addEventListener("click", (e) => {
      if (e.target.closest(".fs-vbar")) return;        // 재생바(시크/볼륨 input) 보호
      const arrowBtn = e.target.closest(".fs-arrow");  // cbx-box 의 실물 원형 버튼 경로
      if (arrowBtn) {
        e.stopPropagation();
        _onAction(arrowBtn.dataset.act);  // prev / next
        _showUiAutoHide();
        return;
      }
      if (Date.now() - _lastTouchTs < 800) return;     // 터치 합성 click 무시 (탭은 touchend 가 zone 처리)
      const zone = _navZoneAt(e.clientX, e.clientY);
      if (zone) {
        e.stopPropagation();              // bubble(중앙 토글/더블클릭 줌) 차단
        _onAction(zone);                  // "prev" / "next"
        _showUiAutoHide();                // 메뉴 잠시 보였다 자동 사라짐
      }
    }, true);

    // PC 휠 = 이전/다음 사진 이동 (한국 사용자 핵심 패턴 — 절대 유지).
    //   Ctrl+휠 = 줌 인/아웃 (2026-06-01 추가). Ctrl 없으면 _기존 동작 100% 동일_.
    _onWheel = (e) => {
      if (e.ctrlKey) {
        // ── Ctrl+휠 = 줌 ──
        e.preventDefault();
        const p = _photos[_idx];
        if (window.CB_DEBUG) console.log("[zoom] ctrl+wheel", {hasP: !!p, type: p?.type, hasImg: !!_imgEl, imgHidden: _imgEl?.hidden, scale: _scale});
        if (!p || p.type === "video" || !_imgEl) return;
        const STEP = 0.15;
        const prev = _scale;
        _scale = Math.min(5, Math.max(1, _scale + (e.deltaY < 0 ? STEP : -STEP)));
        if (_scale <= 1.01) { _scale = 1; _tx = 0; _ty = 0; }  // 1배 복귀 시 팬 리셋
        if (_scale !== prev) {
          if (_scale > 1.05) _ensureOriginalLoaded("ctrl-wheel");
          _applyTransform();
        }
        return;
      }
      // ── 기본 휠 = 이전/다음 (Ctrl 없을 때, 기존 그대로) ──
      if (Math.abs(e.deltaY) < 6) return;
      e.preventDefault();
      if (e.deltaY > 0) _goNext();
      else _goPrev();
    };
    stage.addEventListener("wheel", _onWheel, { passive: false });

    // 중앙 영역 click + 더블클릭 zoom — bubble phase 에서 처리
    let _clickTimer = null;
    stage.addEventListener("click", (e) => {
      if (Date.now() - _lastTouchTs < 800) return;  // 터치 합성 click 무시 (모바일은 touchend 가 처리)
      if (e.target.closest(".fs-arrow")) return;  // 화살표는 위 capture 에서 처리됨
      if (_navZoneAt(e.clientX, e.clientY)) return;  // 좌/우 zone 은 capture 가 처리 (이중 방어)
      if (_panMoved) { _panMoved = false; return; }  // 팬 드래그 직후 click(메뉴토글) 무시
      const now = Date.now();
      if (now - _lastClickTs < 280) {
        // 더블클릭/더블탭 — single 예약 취소 + zoom 토글
        _lastClickTs = 0;
        if (_clickTimer) { clearTimeout(_clickTimer); _clickTimer = null; }
        const p = _photos[_idx];
        if (p && p.type !== "video" && _imgEl) {
          if (_scale > 1.05) {
            _scale = 1; _tx = 0; _ty = 0;   // 줌 아웃 시 팬도 리셋
          } else {
            _scale = 2.5;
            _ensureOriginalLoaded("double-tap");
          }
          // _applyTransform 와 일관 (translate+scale) — Ctrl+휠 줌과 충돌 방지.
          _imgEl.style.transition = "transform 0.22s ease";
          _applyTransform();
          setTimeout(() => { if (_imgEl) _imgEl.style.transition = ""; }, 240);
        }
        return;
      }
      _lastClickTs = now;
      // 280ms 후 single click 확정 — 중앙 영역 메뉴 toggle (자동 hide 없음)
      _clickTimer = setTimeout(() => {
        _clickTimer = null;
        _toggleUiPersistent();
      }, 280);
    });

    // ── PC 좌클릭 드래그 = 팬 (확대 상태에서만) ──────────
    //   2026-06-02 버그수정: 팬 상태변수(_isPanning/_panSx…)만 선언돼 있고
    //   실제 드래그 핸들러가 미배선이라 "확대 후 이동 불가" 였음. 여기서 배선.
    stage.addEventListener("mousedown", (e) => {
      if (e.button !== 0) return;                              // 좌클릭만
      if (_scale <= 1.05 || !_imgEl || _imgEl.hidden) return;  // 확대 상태에서만
      if (e.target.closest(".fs-arrow") || e.target.closest(".fs-header")) return;
      _isPanning = true;
      _panMoved = false;
      _panSx = e.clientX; _panSy = e.clientY;
      _panTx0 = _tx; _panTy0 = _ty;
      _imgEl.style.transition = "";          // 드래그 중 transition 끔(즉시 추종)
      _imgEl.style.cursor = "grabbing";
      e.preventDefault();                    // 이미지 기본 드래그(ghost) 방지
    });
    _onPanMove = (e) => {
      if (!_isPanning) return;
      const dx = e.clientX - _panSx;
      const dy = e.clientY - _panSy;
      if (Math.abs(dx) > 3 || Math.abs(dy) > 3) _panMoved = true;
      _tx = _panTx0 + dx;
      _ty = _panTy0 + dy;
      _clampPan();
      _applyTransform();
    };
    _onPanUp = () => {
      if (!_isPanning) return;
      _isPanning = false;
      if (_imgEl) _imgEl.style.cursor = (_scale > 1.05) ? "grab" : "";
    };
    window.addEventListener("mousemove", _onPanMove);
    window.addEventListener("mouseup", _onPanUp);

    // ── 모바일 터치 제스처 (2026-06-02 안정화) ───────────────
    //   1손가락: 탭=UI토글 / 더블탭=줌토글 / (줌 상태)드래그=팬 / (기본)스와이프=이전·다음
    //   2손가락: 핀치=줌 인·아웃. 헤더/화살표 위 터치는 'control' = 네이티브 클릭에 맡김.
    stage.addEventListener("touchstart", (e) => {
      _lastTouchTs = Date.now();
      // 헤더/화살표 버튼 위 터치 → 제스처 X, 네이티브 click 동작 (뒤로/다운로드/화살표).
      if (e.target.closest(".fs-header") || e.target.closest(".fs-arrow")) {
        _gesture = "control";
        return;
      }
      if (e.touches.length === 2) {
        _gesture = "pinch";
        _pinchDist0 = _touchDist(e.touches[0], e.touches[1]);
        _pinchScale0 = _scale;
        if (_imgEl) _imgEl.style.transition = "";
        e.preventDefault();
        return;
      }
      if (e.touches.length === 1) {
        const t = e.touches[0];
        _tStartX = t.clientX; _tStartY = t.clientY; _tStartT = Date.now();
        _tMoved = false;
        if (_scale > 1.05) {
          _gesture = "pan";
          _panStartX = t.clientX; _panStartY = t.clientY;
          _panStartTx = _tx; _panStartTy = _ty;
          if (_imgEl) _imgEl.style.transition = "";
        } else {
          _gesture = "swipe";
        }
      }
    }, { passive: false });

    stage.addEventListener("touchmove", (e) => {
      _lastTouchTs = Date.now();
      if (_gesture === "pinch" && e.touches.length === 2) {
        e.preventDefault();
        if (_pinchDist0 > 0) {
          const p = _photos[_idx];
          if (!p || p.type === "video" || !_imgEl) return;
          let s = _pinchScale0 * (_touchDist(e.touches[0], e.touches[1]) / _pinchDist0);
          _scale = Math.min(5, Math.max(1, s));
          if (_scale <= 1.02) { _scale = 1; _tx = 0; _ty = 0; }
          else _ensureOriginalLoaded("pinch");
          _clampPan();
          _applyTransform();
        }
        return;
      }
      if (_gesture === "pan" && e.touches.length === 1) {
        e.preventDefault();                       // 페이지 스크롤/당겨서새로고침 방지
        const t = e.touches[0];
        if (Math.abs(t.clientX - _tStartX) > 3 || Math.abs(t.clientY - _tStartY) > 3) _tMoved = true;
        _tx = _panStartTx + (t.clientX - _panStartX);
        _ty = _panStartTy + (t.clientY - _panStartY);
        _clampPan();
        _applyTransform();
        return;
      }
      if (_gesture === "swipe" && e.touches.length === 1) {
        const t = e.touches[0];
        if (Math.abs(t.clientX - _tStartX) > 8 || Math.abs(t.clientY - _tStartY) > 8) _tMoved = true;
      }
    }, { passive: false });

    stage.addEventListener("touchend", (e) => {
      _lastTouchTs = Date.now();
      const g = _gesture;
      _gesture = "";
      if (g === "control") return;                 // 버튼 탭 → 네이티브 click 처리
      if (g === "pinch") {
        if (e.touches.length === 0 && _scale <= 1.05) _resetZoom(true);
        return;
      }
      if (g === "pan") return;                      // 팬 종료

      // 1손가락 swipe/tap 판정
      const t = e.changedTouches[0];
      if (!t) return;
      const dx = t.clientX - _tStartX;
      const dy = t.clientY - _tStartY;
      const dt = Date.now() - _tStartT;

      if (!_tMoved && dt < 300) {
        // ── 탭 (이동 없음) → zone 네비 / 더블탭 줌 / 단일탭 UI 토글 ──
        e.preventDefault();                         // 합성 click 차단 (중복 처리 방지)
        // 좌/우 30% zone 탭 = 즉시 이전/다음 (카톡식 — 더블탭 대기 없이 연속 탭 넘기기 가능)
        const zone = _navZoneAt(t.clientX, t.clientY);
        if (zone) {
          if (_tapTimer) { clearTimeout(_tapTimer); _tapTimer = null; }
          _lastTapT = 0;
          _onAction(zone);
          _showUiAutoHide();
          return;
        }
        const now = Date.now();
        if (now - _lastTapT < 300) {                // 더블탭
          _lastTapT = 0;
          if (_tapTimer) { clearTimeout(_tapTimer); _tapTimer = null; }
          _toggleZoomAt(t.clientX, t.clientY);
        } else {                                     // 단일탭 (더블탭 대기 후 확정)
          _lastTapT = now;
          _tapTimer = setTimeout(() => {
            _tapTimer = null; _lastTapT = 0;
            _toggleUiTouch();
          }, 300);
        }
        return;
      }
      // ── 스와이프 (이동, 줌 아님) → 이전/다음 ──
      if (_scale <= 1.05 && Math.abs(dx) >= 50 && Math.abs(dx) >= Math.abs(dy) * 1.3) {
        e.preventDefault();
        if (dx < 0) _goNext(); else _goPrev();
      }
    }, { passive: false });

    // 2026-06-02 (사용자): 마우스 움직이면 헤더 표시 + 무동작 2.5초 후 자동숨김 (PC 전용).
    //   🔴 터치 직후 합성 mousemove(≈800ms 내) 는 무시 → 헤더 깜빡임 버그 차단.
    const fsRoot = container.querySelector(".fs-root");
    if (fsRoot) fsRoot.addEventListener("mousemove", (e) => {
      if (Date.now() - _lastTouchTs < 800) return;   // 터치 합성 이벤트 차단
      _showUiAutoHide();
      // 방향성 chevron (2026-06-12 v2): 마우스가 있는 쪽 zone 클래스만 부여 →
      //   CSS @media(hover:hover) 가 is-ui-visible AND is-zone-* 일 때 그쪽 chevron 만 표시.
      const zone = _navZoneAt(e.clientX, e.clientY);
      container.classList.toggle("is-zone-prev", zone === "prev");
      container.classList.toggle("is-zone-next", zone === "next");
    });

    // ── 키보드 ─────────────────────────────────────────────
    _onKeyDown = (e) => {
      // 입력칸 포커스 중엔 가로채지 않음
      const t = e.target;
      const typing = t && (t.tagName === "INPUT" || t.tagName === "TEXTAREA" || t.isContentEditable);
      if (typing) return;
      if (e.key === "Enter") {           // Enter = 프레임 없는 전체화면 토글
        e.preventDefault();
        _toggleNativeFullscreen();
      } else if (e.key === "Escape" || e.key === "Backspace") {
        e.preventDefault();              // Backspace 브라우저 뒤로가기 방지
        if (_inNativeFs()) _exitNativeFullscreen();   // 전체화면 중이면 해제만(뷰어 유지)
        else _onAction("close");
      } else if (e.key === "ArrowLeft") _goPrev();
      else if (e.key === "ArrowRight") _goNext();
    };
    window.addEventListener("keydown", _onKeyDown);

    // 창 리사이즈/최대화/복원 → mpv 영상 영역 + chevron 레이아웃 갱신.
    //   즉시 + 레이아웃 정착 후(애니메이션) 재보정. (사진도 chevron 은 재배치 필요.)
    _mpvOnResize = () => {
      _updateArrowLayout();
      setTimeout(_updateArrowLayout, 150);
      if (!_mpvActive) return;
      _mpvSyncRect(true);                       // force 경로도 내부에서 chevron 재배치 포함
      setTimeout(() => _mpvSyncRect(true), 120);
      setTimeout(() => _mpvSyncRect(true), 320);
    };
    window.addEventListener("resize", _mpvOnResize);


    // ── 초기 진입 ─────────────────────────────────────────
    const upBtn = document.getElementById("fs-act-upload");
    if (upBtn) upBtn.style.display = state.get("allowUpload") ? "" : "none";

    // 4K 원본 버튼 — 영상이면 숨김 (idx 변경 시 _goTo 가 다시 처리)
    const origBtn = document.getElementById("fs-act-original");
    const p0 = _photos[_idx];
    if (origBtn) origBtn.style.display = (p0 && p0.type !== "video") ? "" : "none";

    _goTo(_idx);
    _showUiAutoHide();  // 진입 시 메뉴 잠시 보였다 3초 후 자동 사라짐

    // 소셜 feed lazy 로딩
    try {
      const { guestIdentity } = await import("../core/guest-identity.js");
      const feed = await apiClient.getSocialFeed(
        state.get("token"), state.get("key"), guestIdentity.getId(),
      );
      if (feed && feed.reactions) state.set({ reactions: feed.reactions });
      if (feed && feed.comments) state.set({ comments: feed.comments });
      _updateCounters(_photos[_idx]?.id || "");
    } catch (e) {
      console.debug("[fullscreen] social feed unavailable", e?.message);
    }
  },

  unmount() {
    // 🆕 2026-06-23 세로 사진으로 창을 세로 전환했었으면 닫을 때 가로 창 복원(없었으면 no-op).
    try { window.pywebview && window.pywebview.api && window.pywebview.api.doc_portrait_exit && window.pywebview.api.doc_portrait_exit(); } catch (_) {}
    _mpvStop();                // 🔴 mpv 영상 정지 (어떤 경로로 닫혀도)
    if (_mpvOnResize) { window.removeEventListener("resize", _mpvOnResize); _mpvOnResize = null; }
    if (_mpvFsTimer) { clearTimeout(_mpvFsTimer); _mpvFsTimer = null; } _mpvFsBusy = false;
    _mpvFsHidden = false;
    _mpvVidW = 0; _mpvVidH = 0;
    _mpvDimCandW = 0; _mpvDimCandH = 0;
    // 적응형 chevron CSS 변수 정리 — 컨테이너는 다른 뷰가 재사용
    if (_container) {
      _container.style.removeProperty("--fs-chev-size");
      _container.style.removeProperty("--fs-chev-prev");
      _container.style.removeProperty("--fs-chev-next");
    }
    _exitNativeFullscreen();   // 전체화면 중 닫으면 함께 해제
    if (_onKeyDown) window.removeEventListener("keydown", _onKeyDown);
    if (_onPanMove) window.removeEventListener("mousemove", _onPanMove);
    if (_onPanUp) window.removeEventListener("mouseup", _onPanUp);
    clearTimeout(_hideTimer);
    if (_pcAutoTimer) { clearTimeout(_pcAutoTimer); _pcAutoTimer = null; }
    if (_videoRetryTimer) { clearTimeout(_videoRetryTimer); _videoRetryTimer = null; }
    // PC 원본 LRU 정리 (GC 유도)
    _origLru.clear();
    // 🆕 2026-06-22 디코드된 프리뷰 비트맵 캐시도 비움 — 영속 iframe/standby 모델이라
    //   안 비우면 직전 윈도우 ~11장 디코드본이 회수 안 되고 누적(재진입 시 어차피 재디코드 → 부작용 0).
    _decoded.clear();
    _lastDir = null;
    if (_videoCardEl) {
      try { _videoCardEl.remove(); } catch {}
      _videoCardEl = null;
    }
    if (_videoEl) {
      _cleanupVideoDetect();   // 풀스크린 닫기 = 감지 리스너/타이머 정리
      try { _videoEl.pause(); _videoEl.removeAttribute("src"); _videoEl.load(); } catch {}
    }
    // 2026-05-30 (3 AI 만장일치): kakao-fs / Fullscreen API 폐기됨 — unmount 정리 불필요.
    const hb = document.getElementById("headerBar");
    if (hb) hb.style.display = "";
    if (_container) {
      _container.classList.remove("is-fullscreen", "is-ui-visible", "is-zone-prev", "is-zone-next",
                                  "is-chev-prev-off", "is-chev-next-off");
      _container.innerHTML = "";
    }
    _container = null;
    _state = null;
    _photos = [];
    _idx = 0;
    _fsHasMore = false;
    _fsLoadingMore = false;
    _fsNextPage = 1;
    _imgEl = null;
    _videoEl = null;
    _preloadHost = null;
    _scale = 1; _tx = 0; _ty = 0;
    _isPanning = false;
    _panMoved = false;
    _touchActive = false;
    _onKeyDown = null;
    _onWheel = null;
    _onPanMove = null;
    _onPanUp = null;
  },
};
