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

let _container = null;
let _state = null;

// 사진 표시 상태
let _photos = [];
let _idx = 0;
let _imgEl = null;
let _videoEl = null;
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

// 키보드 / wheel / 리스너 정리용
let _onKeyDown = null;
let _onWheel = null;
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
function _photoPreviewUrl(p) {
  if (!p) return "";
  if (p.type === "video") return apiClient.getVideoUrl(_state.get("token"), _state.get("key"), p.path);
  return apiClient.getPhotoPreviewUrl(_state.get("token"), _state.get("key"), p.path);
}
function _photoOriginalUrl(p) {
  if (!p) return "";
  if (p.type === "video") return apiClient.getVideoUrl(_state.get("token"), _state.get("key"), p.path);
  return apiClient.getPhotoUrl(_state.get("token"), _state.get("key"), p.path);
}
// 호환 별칭
function _photoUrl(p) { return _photoPreviewUrl(p); }

// 2026-05-29: 사용자 명시 "하단 메뉴 지옥 같으니깐 없애버려"
//   → 푸터 _전면 제거_. 액션은 헤더 우측에 통합.
//   → 한 번 클릭 = UI 토글 (보임↔숨김), 3초 무동작 시 자동 숨김.
function _renderShell(folderName) {
  return `
    <div class="fs-root">
      <header class="fs-header">
        <button class="fs-close" data-act="close" aria-label="닫기">←</button>
        <div class="fs-title">${_esc(folderName || "캐치박스 4K 원본앨범")}</div>
        <div class="fs-meta" id="fs-meta"></div>
        <div class="fs-toolbar">
          <button class="fs-act fs-act-original" data-act="original" aria-label="4K 원본" id="fs-act-original">
            <span class="fs-act-icon">4K</span>
            <span class="fs-act-label">원본</span>
          </button>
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
          <button class="fs-act" data-act="upload" aria-label="사진 추가" id="fs-act-upload">
            <span class="fs-act-icon">⬆</span>
          </button>
          <button class="fs-act" data-act="more" aria-label="더보기">
            <span class="fs-act-icon">⋯</span>
          </button>
        </div>
      </header>

      <div class="fs-stage" id="fs-stage">
        <img class="fs-photo" id="fs-photo" alt="" draggable="false" hidden>
        <video class="fs-video" id="fs-video" controls autoplay playsinline preload="metadata" hidden></video>
        <button class="fs-arrow fs-arrow-prev" data-act="prev" aria-label="이전">‹</button>
        <button class="fs-arrow fs-arrow-next" data-act="next" aria-label="다음">›</button>
        <div class="fs-preload" id="fs-preload" hidden aria-hidden="true"></div>
      </div>
    </div>
  `;
}

// 줌/팬 transform 적용
function _applyTransform() {
  const target = _imgEl && !_imgEl.hidden ? _imgEl : null;
  if (!target) return;
  target.style.transform = `translate3d(${_tx}px, ${_ty}px, 0) scale(${_scale})`;
  target.style.transformOrigin = "center center";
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

// Phase G-2 decode-based preload + LRU
const _decoded = new Map();  // url → Promise<HTMLImageElement>
const DECODE_RADIUS = 2;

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
  const keep = new Set();
  const start = Math.max(0, _idx - DECODE_RADIUS);
  const end = Math.min(_photos.length - 1, _idx + DECODE_RADIUS);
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

  // LRU hit — 즉시 swap (방향성 prefetch 로 미리 받아둔 경우 ~0ms)
  if (_origLru.has(p.path)) {
    const cached = _origLru.get(p.path);
    // LRU 갱신
    _origLru.delete(p.path);
    _origLru.set(p.path, cached);
    cached.finally(() => {
      if (seq !== _origSeq) return;
      const cur = _photos[_idx];
      if (!cur || cur.path !== p.path) return;
      _origLoaded = true;
      _origLoading = false;
      if (_imgEl) _imgEl.src = url;
    });
    return;
  }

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

// 2026-05-29 (사용자 보고): "모바일에서 영상 끊김, PC 스트리밍 기분"
//   원인: status 확인용 fetch(Range:bytes=0-0) → src 박기 = _이중 fetch_.
//         모바일 native video 가 두 번째 fetch 부터 시작해야 함 → 느림 + 끊김.
//   v5 패턴 회복: 그냥 native <video src> 박고 끝. browser/OS 가 Range/buffer 자체 관리.
//   transcode 필요 영상은 video element 의 error 이벤트로 분기 (status 202).
async function _loadVideoWithStatus(p) {
  if (!_videoEl || !p) return;
  if (_videoRetryTimer) { clearTimeout(_videoRetryTimer); _videoRetryTimer = null; }

  const url = _photoOriginalUrl(p);

  // 1) 카드 숨기고 native 직결 — v5 처럼 src 만 박고 OS player 에게 맡김
  _hideVideoCard();
  _videoEl.hidden = false;
  // preload=metadata + playsinline 은 markup 에 이미 있음 — Safari/Chrome iOS 도 자동 인식
  // 2026-05-29 (사용자 요청): muted=false 기본. 카톡/SNS 영상도 소리 켜져있는 게 자연.
  //   Safari/Chrome 모바일 autoplay 정책: muted=false 면 첫 autoplay 차단될 수 있음.
  //   → 사용자가 controls ▶ 한 번 누르면 site 권한 승인 → 이후 영상 자동 소리 재생.
  _videoEl.muted = false;
  _videoEl.src = url;
  // load() 호출 안 함 — src 설정 즉시 자동 로드 시작 (load() 추가 호출 시 일부 모바일에서 reset 발생)
  const playP = _videoEl.play();
  if (playP && typeof playP.catch === "function") playP.catch(() => {
    // autoplay 차단 (Safari/Chrome 첫 진입) — controls ▶ 한 번 누르면 됨
  });

  // 2) error 이벤트로 transcode 분기 (HEVC 같은 비호환 영상만)
  //    once 옵션 — 이번 영상 한 번만 trap
  const onError = async () => {
    _videoEl.removeEventListener("error", onError);
    if (_photos[_idx]?.id !== p.id) return;
    // 진짜 transcode 중인지 status 확인 (1바이트만)
    let status = 0;
    try {
      const r = await fetch(url, {
        method: "GET", headers: { Range: "bytes=0-0" }, cache: "no-store",
      });
      status = r.status;
      try { r.body?.cancel(); } catch {}
    } catch {}
    if (_photos[_idx]?.id !== p.id) return;

    if (status === 202) {
      // 변환 중 / 큐 대기 — 카드 + 5초 후 재시도
      try { _videoEl.pause(); } catch {}
      _videoEl.removeAttribute("src");
      _videoEl.hidden = true;
      _showVideoCard("영상을 브라우저용으로 변환 중이에요.<br>잠시 후 자동 재생됩니다…");
      _videoRetryTimer = setTimeout(() => {
        if (_photos[_idx]?.id === p.id) _loadVideoWithStatus(p);
      }, 5000);
      return;
    }
    // 진짜 재생 실패 (코덱 비지원 / 손상)
    try { _videoEl.pause(); } catch {}
    _videoEl.removeAttribute("src");
    _videoEl.hidden = true;
    _showVideoCard("이 영상은 브라우저에서 바로 재생할 수 없어요.<br>⬇ 버튼으로 원본을 받아보세요.");
  };
  _videoEl.addEventListener("error", onError, { once: true });
}

function _updateArrows() {
  const prev = _container?.querySelector(".fs-arrow-prev");
  const next = _container?.querySelector(".fs-arrow-next");
  if (prev) prev.style.visibility = _idx > 0 ? "visible" : "hidden";
  if (next) next.style.visibility = _idx < _photos.length - 1 ? "visible" : "hidden";
}

// idx 변경 — 메인 진입점
function _goTo(newIdx) {
  if (!Number.isFinite(newIdx)) return;
  const clamped = Math.max(0, Math.min(_photos.length - 1, newIdx));
  if (clamped === _idx && _imgEl && _imgEl.src) return;
  _idx = clamped;
  _state.set({ currentPhotoIdx: _idx });

  const p = _photos[_idx];
  if (!p) return;

  _resetZoom(false);

  // photo vs video swap
  if (p.type === "video") {
    if (_imgEl) _imgEl.hidden = true;
    // Fix 2026-05-29 사용자 보고: 갤럭시 HEVC 영상 PC Chrome 에서 소리만 나옴.
    //   원인: video tag 가 변환 endpoint /video 에 직접 src 설정.
    //   변환 중 (202) 또는 ffprobe 결과 미도착이면 video 가 못 읽음 → 검정 화면.
    //   해결: probe + fetch HEAD-like 로 변환 상태 확인 → 200 이면 attach,
    //         202 면 "변환 중" 카드 + 5초 후 재시도.
    _loadVideoWithStatus(p);
  } else {
    if (_videoEl) {
      try { _videoEl.pause(); } catch {}
      _videoEl.removeAttribute("src");
      _videoEl.hidden = true;
    }
    if (_imgEl) {
      _imgEl.hidden = false;
      _imgEl.decoding = "async";
      _resetOriginalState();
      const previewUrl = _photoPreviewUrl(p);
      const originalUrl = _photoOriginalUrl(p);

      // ChatGPT 2차 자문 (2026-05-29): LRU 에 원본 이미 있으면 preview 건너뛰고 즉시 원본.
      //   PC 휠/키보드 빠른 넘김 시 prefetch 된 원본 = preview flash 없이 바로 표시.
      const lruHit = _origLru.get(p.path);
      if (lruHit) {
        // 인지: LRU 갱신
        _origLru.delete(p.path);
        _origLru.set(p.path, lruHit);
        // 즉시 원본 src — preview 단계 X (체감: "이미 원본")
        lruHit.finally(() => {
          if (_imgEl && _photos[_idx]?.id === p.id) {
            _imgEl.src = originalUrl;
            _origLoaded = true;
          }
        });
        _imgEl.src = originalUrl;
      } else {
        // LRU miss — 옛 정책: preview 먼저 표시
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
  }

  _updateMeta(p);
  _updateCounters(p.id);
  _updateArrows();
  _updatePreloadWindow();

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
  if (p.type !== "video" && _isDesktopOriginalEligible()) {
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

function _goNext() { _lastDir = "next"; _goTo(_idx + 1); }
function _goPrev() { _lastDir = "prev"; _goTo(_idx - 1); }

// 액션 dispatch
async function _onAction(act) {
  if (!_state) return;
  const p = _photos[_idx];

  if (act === "close") {
    const { viewRouter } = await import("../core/view-router.js");
    viewRouter.switch("grid");
    return;
  }
  if (act === "prev") { _goPrev(); return; }
  if (act === "next") { _goNext(); return; }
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
  if (act === "more") {
    alert("더보기 — 전체 저장 / 앨범 추가 (Phase 후속)");
  }
}

// ── Fix F (2026-05-29): Chrome 모바일 Fullscreen API 보조 ──
//   카톡 웹뷰는 무시당하므로 카톡 _아닐 때만_ 시도.
//   transient user activation 필요 — 사진 _클릭_ 직후 mount 흐름에서 호출.
//   실패해도 CSS overlay 가 fallback 으로 동작.
async function _tryNativeFullscreen(el) {
  try {
    if (document.fullscreenElement || document.webkitFullscreenElement) return true;
    if (!el) return false;
    const req = el.requestFullscreen || el.webkitRequestFullscreen
              || el.msRequestFullscreen;
    if (!req) return false;
    await req.call(el, { navigationUI: "hide" });
    return true;
  } catch {
    return false;
  }
}
function _exitNativeFullscreen() {
  try {
    if (document.fullscreenElement || document.webkitFullscreenElement) {
      const exit = document.exitFullscreen || document.webkitExitFullscreen
                || document.msExitFullscreen;
      if (exit) exit.call(document);
    }
  } catch {}
}

// ── UI 토글 (클릭 = 보임 ↔ 숨김) + 3초 무동작 자동 숨김 ──
function _showUi() {
  clearTimeout(_hideTimer);
  _container?.classList.add("is-ui-visible");
  // 3초 무동작 후 자동 숨김 (사용자 명시)
  _hideTimer = setTimeout(() => {
    if (_container) _container.classList.remove("is-ui-visible");
  }, 3000);
}
function _hideUi() {
  clearTimeout(_hideTimer);
  _container?.classList.remove("is-ui-visible");
}
function _toggleUi() {
  if (!_container) return;
  if (_container.classList.contains("is-ui-visible")) _hideUi();
  else _showUi();
}
// 옛 _scheduleHideControls alias (마우스 이동 등) — _showUi 로
const _scheduleHideControls = _showUi;

export const fullscreenView = {
  async mount(container, state, params = {}) {
    _container = container;
    _state = state;
    _photos = (window._gridState && window._gridState.length > 0)
      ? window._gridState
      : (state.get("photos") || []);
    _idx = Math.max(0, Math.min(_photos.length - 1, params.startIdx || 0));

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

    // Fix 2026-05-29 (사용자 보고 + ChatGPT/Codex 합의):
    //   카톡 풀스크린에서 frame 안 가려지는 문제 → sticky 패턴 + scroll spacer.
    //   body.kakao-fs 클래스 시 css 가 fixed → sticky 로 전환.
    const env = state.get("env") || {};
    if (env.isKakaoWebview) {
      document.body.classList.add("kakao-fs");
      // nudge — 카톡이 vertical gesture 감지 → frame 접힘 유도
      requestAnimationFrame(() => {
        try {
          const docEl = document.documentElement;
          const maxY = Math.max(0, docEl.scrollHeight - window.innerHeight - 1);
          if (maxY > 0) {
            window.scrollTo(0, Math.min(64, maxY));
            setTimeout(() => { try { window.scrollBy(0, 1); } catch {} }, 80);
          }
        } catch {}
      });
    } else {
      // 카톡 아님 — Chrome 모바일 등에서 Fullscreen API 보조 시도
      // (사용자 제스처 직후라 user activation 살아있음)
      _tryNativeFullscreen(container);
    }

    _imgEl = container.querySelector("#fs-photo");
    _videoEl = container.querySelector("#fs-video");
    _preloadHost = container.querySelector("#fs-preload");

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
    // 화살표 클릭 → 이전/다음 (stage 클릭 토글보다 먼저 capture)
    stage.addEventListener("click", (e) => {
      const arrowBtn = e.target.closest(".fs-arrow");
      if (arrowBtn) {
        e.stopPropagation();
        _onAction(arrowBtn.dataset.act);
        return;
      }
    }, true);

    // ── PC 휠: 일반 휠 = 이동, Ctrl/Meta+휠 = 줌 ───────────
    _onWheel = (e) => {
      if (e.ctrlKey || e.metaKey) {
        e.preventDefault();
        // 사용자 명시 (2026-05-29): Ctrl+wheel 첫 1회부터 원본 로딩 시작 (임계 폐기)
        _ensureOriginalLoaded("ctrl-wheel");
        const factor = e.deltaY < 0 ? 1.15 : 0.87;
        _scale = Math.max(1, Math.min(8, _scale * factor));
        if (_scale <= 1.01) { _tx = 0; _ty = 0; }
        _applyTransform();
        _scheduleHideControls();
        return;
      }
      // 줌 상태가 아니면 사진 이동 (휠 ↓ = 다음, 휠 ↑ = 이전)
      if (_scale <= 1.05) {
        if (Math.abs(e.deltaY) < 6) return; // 노이즈
        e.preventDefault();
        if (e.deltaY > 0) _goNext();
        else _goPrev();
      }
    };
    stage.addEventListener("wheel", _onWheel, { passive: false });

    // ── 줌 pan + 모바일 pinch (멀티터치) ─────────────────
    // ChatGPT 2차 자문 (2026-05-29): pinch scale > 1.03 시 _ensureOriginalLoaded("pinch")
    //   모바일 와우포인트 = "쨍한 프리뷰 → 확대 순간 원본 디테일 등장"
    const _pointers = new Map();   // pointerId → {x, y}
    let _pinchStartDist = 0, _pinchStartScale = 1;

    _imgEl.addEventListener("pointerdown", (e) => {
      _pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });
      try { _imgEl.setPointerCapture(e.pointerId); } catch {}

      if (_pointers.size === 2) {
        // 핀치 시작
        const pts = Array.from(_pointers.values());
        const dx = pts[1].x - pts[0].x;
        const dy = pts[1].y - pts[0].y;
        _pinchStartDist = Math.hypot(dx, dy) || 1;
        _pinchStartScale = _scale;
        _isPanning = false;
      } else if (_pointers.size === 1 && _scale > 1.05) {
        // 줌 상태 단일 드래그 = pan
        _isPanning = true;
        _panSx = e.clientX; _panSy = e.clientY;
        _panTx0 = _tx; _panTy0 = _ty;
        _imgEl.style.cursor = "grabbing";
      }
    });
    _imgEl.addEventListener("pointermove", (e) => {
      if (!_pointers.has(e.pointerId)) return;
      _pointers.set(e.pointerId, { x: e.clientX, y: e.clientY });

      if (_pointers.size === 2) {
        // 핀치
        const pts = Array.from(_pointers.values());
        const dx = pts[1].x - pts[0].x;
        const dy = pts[1].y - pts[0].y;
        const dist = Math.hypot(dx, dy) || 1;
        const newScale = Math.max(1, Math.min(8, _pinchStartScale * (dist / _pinchStartDist)));
        _scale = newScale;
        _applyTransform();
        // ChatGPT 권장: scale > 1.03 첫 순간 원본 로딩 시작
        if (newScale > 1.03) {
          _ensureOriginalLoaded("pinch");
        }
      } else if (_isPanning && _pointers.size === 1) {
        _tx = _panTx0 + (e.clientX - _panSx);
        _ty = _panTy0 + (e.clientY - _panSy);
        _applyTransform();
      }
    });
    const endPan = (e) => {
      _pointers.delete(e.pointerId);
      try { _imgEl.releasePointerCapture(e.pointerId); } catch {}
      if (_isPanning) {
        _isPanning = false;
        _imgEl.style.cursor = "";
      }
    };
    _imgEl.addEventListener("pointerup", endPan);
    _imgEl.addEventListener("pointercancel", endPan);

    // ── 클릭 토글 (UI 보임 ↔ 숨김) + 더블클릭 (줌 토글) ────
    // 사용자 명시 (2026-05-29):
    //   "한번 클릭하면 다 사라지고 풀스크린 사진만, 한번더 클릭하면 메뉴 hover"
    //   "사용자가 아무것도 안해도 3초뒤에 사라지라고"
    // 동작:
    //   single click → UI 토글 (보임↔숨김)
    //   double click → 줌 1↔2.5 토글 (사진만)
    let _clickTimer = null;
    function _scheduleSingleClickAction() {
      _clickTimer = setTimeout(() => {
        _clickTimer = null;
        _toggleUi();
      }, 220);
    }
    _imgEl.addEventListener("click", () => {
      const now = Date.now();
      if (now - _lastClickTs < 280) {
        // 더블클릭 — single 예약 취소 + 줌 토글
        _lastClickTs = 0;
        if (_clickTimer) { clearTimeout(_clickTimer); _clickTimer = null; }
        if (_scale > 1.05) { _scale = 1; _tx = 0; _ty = 0; }
        else {
          _scale = 2.5;
          // 사용자 명시: 더블탭 2x 확대 시 원본 즉시 로딩
          _ensureOriginalLoaded("double-tap");
        }
        if (_imgEl) _imgEl.style.transition = "transform 0.22s ease";
        _applyTransform();
        setTimeout(() => { if (_imgEl) _imgEl.style.transition = ""; }, 240);
      } else {
        _lastClickTs = now;
        // 220ms 뒤에 single click 으로 확정
        _scheduleSingleClickAction();
      }
    });
    // 비디오/배경 click → UI 토글
    stage.addEventListener("click", (e) => {
      if (e.target.closest(".fs-arrow") || e.target.closest(".fs-photo")) return;
      _toggleUi();
    });

    // ── 모바일 스와이프 ────────────────────────────────────
    stage.addEventListener("touchstart", (e) => {
      if (_scale > 1.05) return;
      if (e.touches.length !== 1) return;
      _touchActive = true;
      _touchStartX = e.touches[0].clientX;
      _touchStartY = e.touches[0].clientY;
    }, { passive: true });

    stage.addEventListener("touchend", (e) => {
      if (!_touchActive) return;
      _touchActive = false;
      const t = e.changedTouches[0];
      if (!t) return;
      const dx = t.clientX - _touchStartX;
      const dy = t.clientY - _touchStartY;
      if (Math.abs(dx) > 50 && Math.abs(dx) > Math.abs(dy) * 1.5) {
        if (dx < 0) _goNext(); else _goPrev();
      }
    }, { passive: true });

    // 마우스 이동 → 컨트롤 노출
    stage.addEventListener("mousemove", _scheduleHideControls);
    stage.addEventListener("pointerdown", _scheduleHideControls);

    // ── 키보드 ─────────────────────────────────────────────
    _onKeyDown = (e) => {
      if (e.key === "Escape") _onAction("close");
      else if (e.key === "ArrowLeft") _goPrev();
      else if (e.key === "ArrowRight") _goNext();
    };
    window.addEventListener("keydown", _onKeyDown);

    // ── 초기 진입 ─────────────────────────────────────────
    const upBtn = document.getElementById("fs-act-upload");
    if (upBtn) upBtn.style.display = state.get("allowUpload") ? "" : "none";

    // 4K 원본 버튼 — 영상이면 숨김 (idx 변경 시 _goTo 가 다시 처리)
    const origBtn = document.getElementById("fs-act-original");
    const p0 = _photos[_idx];
    if (origBtn) origBtn.style.display = (p0 && p0.type !== "video") ? "" : "none";

    _goTo(_idx);
    _scheduleHideControls();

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
    if (_onKeyDown) window.removeEventListener("keydown", _onKeyDown);
    clearTimeout(_hideTimer);
    if (_pcAutoTimer) { clearTimeout(_pcAutoTimer); _pcAutoTimer = null; }
    if (_videoRetryTimer) { clearTimeout(_videoRetryTimer); _videoRetryTimer = null; }
    // PC 원본 LRU 정리 (GC 유도)
    _origLru.clear();
    _lastDir = null;
    if (_videoCardEl) {
      try { _videoCardEl.remove(); } catch {}
      _videoCardEl = null;
    }
    if (_videoEl) {
      try { _videoEl.pause(); _videoEl.removeAttribute("src"); _videoEl.load(); } catch {}
    }
    // Fix E (2026-05-29): 카톡 sticky 모드 해제
    document.body.classList.remove("kakao-fs");
    // Fix F: Chrome 모바일 Fullscreen API 해제
    _exitNativeFullscreen();
    const hb = document.getElementById("headerBar");
    if (hb) hb.style.display = "";
    if (_container) {
      _container.classList.remove("is-fullscreen", "is-ui-visible");
      _container.innerHTML = "";
    }
    _container = null;
    _state = null;
    _photos = [];
    _idx = 0;
    _imgEl = null;
    _videoEl = null;
    _preloadHost = null;
    _scale = 1; _tx = 0; _ty = 0;
    _isPanning = false;
    _touchActive = false;
    _onKeyDown = null;
    _onWheel = null;
  },
};
