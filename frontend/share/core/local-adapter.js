/**
 * core/local-adapter.js — v1 로컬 허브 데이터소스 어댑터.
 *
 * "공통 뷰어 모듈 계약"의 첫 실물 (2026-05-31 기획):
 *   뷰(grid-view/fullscreen-view)는 apiClient 를 통해서만 데이터/URL 을 얻는다.
 *   여기서 apiClient 메서드를 _런타임 교체_ → token/key 게스트 모드 대신
 *   로컬 /api/main/* 호출. **뷰 코드는 한 줄도 안 고침.**
 *   (게스트 공유=token+key+rel / 로컬 허브=item_id. 같은 뷰, 다른 출처.)
 *
 * 🔴 어제(4.8) 버그 2개 박제 → 회피:
 *   ① id 타입: grid-view:120 `map(p=>p.id)` vs :109 `dataset.photoId`(문자열) →
 *      indexOf -1 → 클릭 시 항상 첫번째만 열림. → **id 를 String 으로 반환**해 통일.
 *   ② path 자리: 뷰는 URL 빌더에 `p.path` 를 넘김 → path 자리에 _id_ 를 넣고,
 *      URL 빌더가 그 id 로 /api/main/...?id= 를 만든다.
 */

import { apiClient } from "./api-client.js";

let _installed = false;

// rel("a/b/file.zip") → 직속 상위 폴더명("b"). 최상위면 "" (소스 루트). 동명 문서 구분용.
function _parentFolder(rel) {
  const parts = String(rel || "").replace(/\\/g, "/").split("/").filter(Boolean);
  return parts.length >= 2 ? parts[parts.length - 2] : "";
}

// 현재 사이드바 필터 (Phase D 셸이 setLocalFilter 로 갱신; 지금은 기본 photo).
let _filter = { type: "media", view: "taken" };   // 📷사진 = 사진+영상, 촬영일 타임라인 (2026-06-05)
export function setLocalFilter(f) {
  // 🔴 story = 하이라이트(추억) hub 내부 보기. 사이드바(사진/영상/장소)가 setLocalFilter 로 새 필터를
  //   주면 story 가 빠져 _자동 해제_ → 전체로 복귀. getSkeleton 은 story 무시(전체 media 반환) → 그리드가 필터.
  _filter = Object.assign({ type: null, view: null, favorite: false, source: null, place: null, story: null }, f || {});
}
export function getLocalFilter() { return _filter; }

// 로컬 모드 전용 CSS — 게스트 잔재 숨김 + 풀스크린 헤더 클릭 fix.
//   별도 파일 안 만들고 동적 주입 (로컬 모드일 때만 로드).
function _injectLocalCss() {
  if (document.getElementById("cbx-local-css")) return;
  document.body.classList.add("cbx-local");
  const el = document.createElement("style");
  el.id = "cbx-local-css";
  el.textContent = `
    /* 게스트 전용 잔재 숨김 (로컬엔 게스트 없음 — v1 소셜 잠재움) */
    body.cbx-local #floatingMenu { display: none !important; }   /* 선택저장/댓글기록 */
    body.cbx-local .gv-badge { display: none !important; }        /* "⊕ 캐치박스로 공유됨" */
    body.cbx-local .fs-act[data-act="like"],
    body.cbx-local .fs-act[data-act="comment"],
    body.cbx-local .fs-act[data-act="upload"] { display: none !important; }  /* 풀스크린 좋아요/댓글/업로드 */

    /* 풀스크린 헤더 = 로컬은 항상 클릭 가능 (게스트의 "중앙 눌러 토글" 모델 불필요).
       원래: .is-fullscreen .fs-header { pointer-events:none } → is-ui-visible 일 때만 auto.
       로컬: PC 큰 화면이라 헤더 상시 노출+클릭이 자연스러움. fullscreen JS 0줄 수정. */
    body.cbx-local .view-container.is-fullscreen .fs-header { pointer-events: auto !important; }

    /* 🔴 2026-06-12: 옛 "body.cbx-local .fs-arrow { pointer-events:none !important }" 삭제.
       (2026-06-01 "빈영역 클릭 비활성" 결정의 잔재 — 사용자가 구글포토식 화살표를 다시
       원하면서 정반대 요구가 됐는데, 이 JS 주입 규칙이 살아남아 화살표 클릭이 전부
       사진으로 통과하던 풀스크린 v1 실패의 직접 원인이었음.)
       v2 는 클릭을 stage 좌표 zone 판정(fullscreen-view.js _navZoneAt)으로 받으므로
       .fs-arrow 는 전역 CSS 에서 이미 pointer-events:none(순수 시각) — 여기서 건드릴 것 없음. */
    /* 줌 잠금 해제는 _applyTransform 의 setProperty(...,'important') 가 처리
       (CSS .fs-photo{transform:none !important} 를 인라인 !important 로 이김). */
  `;
  document.head.appendChild(el);
}

export function installLocalAdapter() {
  if (_installed) return;
  _installed = true;

  _injectLocalCss();

  const ID = (p) => encodeURIComponent(String(p));  // p = item_id (문자열화됨)

  // ── 메타 ────────────────────────────────────────────────
  apiClient.getMeta = async () => {
    let g = {};
    try {
      const r = await fetch("/api/main/meta", { cache: "no-store" });
      g = await r.json();
    } catch (e) { /* 빈 라이브러리도 진입 가능 */ }
    const groups = g.groups || {};
    return {
      ok: true,
      folder: "내 캐치박스",
      dateRange: "",
      allowUpload: false,   // 로컬은 게스트 업로드 개념 없음 (드롭은 네이티브 — Phase D)
      hasPassword: false,
      requireOtp: false,
      photoCount: groups.photo || 0,
      videoCount: groups.video || 0,
      total: g.total || 0,             // 빈 라이브러리(첫 실행) 판정용
      totalBytes: 0,
      coverPhotoId: null,
      coverPath: null,
    };
  };
  // 📥 PC 업로드(드래그앤드롭/온보딩) — 파일을 받은파일함에 저장. (2026-06-03)
  apiClient.uploadFiles = async (fileList) => {
    const fd = new FormData();
    for (const f of (fileList || [])) fd.append("files", f, f.name);
    const r = await fetch("/api/main/upload", { method: "POST", body: fd });
    return r.json();
  };

  apiClient.getSubfolders = async () => [];  // 출처 박스 트리는 Phase D 사이드바

  // ── 리스트 ──────────────────────────────────────────────
  apiClient.getPhotos = async (token, key, opts = {}) => {
    const u = new URL("/api/main/photos", location.origin);
    const f = _filter || {};
    if (f.type) u.searchParams.set("type", f.type);
    u.searchParams.set("page", String(opts.page || 1));
    u.searchParams.set("limit", String(opts.limit || 50));
    if (f.source != null) u.searchParams.set("source", String(f.source));
    if (f.view) u.searchParams.set("view", f.view);
    if (f.place) u.searchParams.set("place", f.place);
    if (f.favorite) u.searchParams.set("favorite", "true");
    const r = await fetch(u.toString(), { cache: "no-store" });
    const j = await r.json();
    const photos = (j.items || []).map((it) => ({
      id: String(it.id),       // ★ 버그① 회피: 문자열 (DOM dataset 과 비교 통일)
      path: String(it.id),     // ★ 버그② 회피: path 자리에 id → URL 빌더가 ?id= 로 사용
      type: it.type,
      width: it.width,
      height: it.height,
      duration: it.duration,
      size: it.size,
      filename: it.filename,
      isFavorite: !!it.isFavorite,   // ⭐ 풀스크린 별 버튼 상태 (Phase D-2b)
      folder: _parentFolder(it.rel), // 📂 문서 리스트 동명 파일 구분용 (상위 폴더명만)
      takenAt: it.takenAt,           // 문서 리스트 날짜 표시용 (=mtime)
      addedAt: it.addedAt,
      needsTranscode: it.needsTranscode,   // 🔴 true=hevc 곧바로 변환 / false=h264 raw / null=감지폴백
      broken: !!it.broken,                 // 🩹 손상/열 수 없는 사진 → placeholder
    }));
    return { photos, hasMore: !!j.hasMore, total: j.total || 0 };
  };

  // 🔴 가상 타임라인 뼈대 — 현재 필터의 _전체_ 항목을 초경량으로 한 번에.
  //   썸네일이 id 기반이라 path 불필요. width/height 로 섹션 높이를 미리 계산(연도 스크럽).
  //   풀스크린이 쓰는 필드(isFavorite/needsTranscode)까지 담아 페이징 없이 전체 네비 가능.
  // 🔴 2026-06-13 P1-5: 백그라운드 인덱싱 진행률(진행률 배너용). {items, photo_pending, av_pending}.
  apiClient.getIndexStatus = async () => {
    try { const r = await fetch("/api/main/index-status", { cache: "no-store" }); return r.json(); }
    catch (e) { return null; }
  };
  apiClient.getSkeleton = async () => {
    const u = new URL("/api/main/photo-skeleton", location.origin);
    const f = _filter || {};
    if (f.type) u.searchParams.set("type", f.type);
    if (f.source != null) u.searchParams.set("source", String(f.source));
    if (f.view) u.searchParams.set("view", f.view);
    if (f.place) u.searchParams.set("place", f.place);
    if (f.favorite) u.searchParams.set("favorite", "true");
    const r = await fetch(u.toString(), { cache: "no-store" });
    const j = await r.json();
    const taken = (f.view === "taken");
    return (j.items || []).map((it) => ({
      id: String(it.id),
      path: String(it.id),       // URL 빌더가 ?id= 로 사용
      type: it.type,
      width: it.w, height: it.h,
      duration: it.duration,
      takenAt: taken ? it.t : undefined,    // 촬영일 모드: raw(없으면 0→'날짜 미상')
      addedAt: taken ? undefined : it.t,
      isFavorite: !!it.fav,
      needsTranscode: it.nt,
      placeKey: it.pk || null,   // GPS ~1km 격자(내부 그룹핑용). null=위치없음.
      srcUrl: it.u || null,      // 이미지에 박힌 출처 URL(삼성 인터넷 웹캡처 등) → 링크 버튼. 대부분 null.
      anim: it.anim || 0,        // 🔴 2026-06-17 움짤(애니 GIF/WebP) — 이걸 안 실어서 배지·hover 안 뜨던 버그.
      broken: !!it.b,            // 🩹 손상/열 수 없는 사진 → placeholder
      disconnected: !!it.disc,   // 🔵 분리된 외장하드 항목 → 영상 Clip 배지 + 5초 클립만 재생
      ext: !!it.ext,             // 🆕 외장(비-C:) → 풀스크린 프리뷰 사용 / 없으면(C:) 원본 직접
    }));
  };

  // 이미지 출처 URL 을 기본 브라우저로 열기 (웹뷰 안 X). http(s) 만 서버가 허용.
  apiClient.openUrl = async (url) => {
    try {
      await fetch("/api/main/open-url", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ url: String(url || "") }),
      });
    } catch (e) { /* 무시 */ }
  };

  // 🌟 월별 하이라이트 스토리 — 백엔드 휴리스틱 선별(메타데이터). 그리드 월 구분선 아래 카드.
  apiClient.getHighlights = async () => {
    const u = new URL("/api/main/highlights", location.origin);
    const f = _filter || {};
    if (f.type) u.searchParams.set("type", f.type);
    if (f.source != null) u.searchParams.set("source", String(f.source));
    if (f.view) u.searchParams.set("view", f.view);
    if (f.place) u.searchParams.set("place", f.place);
    if (f.favorite) u.searchParams.set("favorite", "true");
    try {
      const r = await fetch(u.toString(), { cache: "no-store" });
      const j = await r.json();
      return j.groups || [];
    } catch (e) { return []; }
  };

  // 🧠 최상단 회상 카드 — '몇 년 전 오늘' 등 (메타 휴리스틱). 격자 맨 위. (2026-06-10)
  apiClient.getMemories = async () => {
    try {
      const r = await fetch("/api/main/memories", { cache: "no-store" });
      const j = await r.json();
      return j.cards || [];
    } catch (e) { return []; }
  };

  // ── URL 빌더 (path 자리 = item_id) ─────────────────────
  // 🆕 2026-06-21 ephemeral(외부 미인덱싱) 항목 = path 가 "eph:<디스크경로>" 센티넬 → 경로 스트림(open-file-stream)
  //   으로 라우팅(복사·인덱싱 0). 썸네일/프리뷰/포스터도 _원본_ 으로 서빙(단일 풀스크린이라 충분). loopback 전용.
  const _EPH = (path) => {
    const s = String(path == null ? "" : path);
    return s.startsWith("eph:")
      ? "/api/main/open-file-stream?path=" + encodeURIComponent(s.slice(4))
      : null;
  };
  apiClient.getThumbUrl = (t, k, path, size = 400) =>
    _EPH(path) || `/api/main/thumb?id=${ID(path)}${size === "preview" ? "&size=preview" : ""}`;
  apiClient.getPhotoPreviewUrl = (t, k, path) =>
    _EPH(path) || `/api/main/thumb?id=${ID(path)}&size=preview`;   // 1600px — 즉시 표시용(깜빡임 0)
  // 🔴 2026-06-02: 'inline 보기 원본' = _진짜 원본_ stream (로컬=디스크라 즉시).
  //   브라우저가 못 여는 HEIC 등은 백엔드 stream 이 풀해상도 webp 로 자동 변환(api_main).
  //   → fullscreen 기계장치(preview 즉시 → 원본 자동 swap, 데스크탑 한정)가
  //     _진짜 원본_ 으로 작동. 폰은 데스크탑 게이트로 preview 유지(원본 자동로드 X).
  //   (옛 설계: 원본 inline 을 preview 로 흡수 → PC 주인이 자기 원본 못 보던 모순. 폐기.)
  apiClient.getPhotoUrl = (t, k, path) =>
    _EPH(path) || `/api/main/stream?id=${ID(path)}`;
  // 다운로드(attachment)는 raw 원본 파일 그대로 (HEIC 도 .heic 원본).
  apiClient.getPhotoUrlOriginal = (t, k, path) =>
    _EPH(path) || `/api/main/stream?id=${ID(path)}&download=1`;
  apiClient.getVideoUrl = (t, k, path) =>
    _EPH(path) || `/api/main/stream?id=${ID(path)}`;
  // 🔴 progressive 변환 폴백 URL (HEVC 등 이 머신이 디코드 못 하는 영상 _전용_).
  //   raw 우선 — fullscreen 이 '소리만/프레임 0' 실측했을 때만 이 src 로 전환. 기본 src 아님.
  apiClient.getVideoTranscodeUrl = (t, k, path) =>
    _EPH(path) || `/api/main/transcode?id=${ID(path)}`;
  // 긴 영상 hover 미리보기 = 앞 5초만 변환한 _클립_ (작아서 금방 + 통째로 캐시).
  apiClient.getVideoPreviewClipUrl = (t, k, path, sec = 5) =>
    _EPH(path) || `/api/main/transcode?id=${ID(path)}&clip=${sec}`;
  // 캐시 용량 조회 / 비우기 (설정)
  apiClient.getCacheInfo = async () => {
    const r = await fetch("/api/main/cache-info", { cache: "no-store" });
    return r.json();
  };
  apiClient.clearCache = async () => {
    const r = await fetch("/api/main/cache-clear", { method: "POST" });
    return r.json();
  };
  // 🔴 영상 클릭 → libmpv 네이티브 임베드 재생. played===true 면 mpv가 창 안에서 재생 중.
  apiClient.playVideoNative = async (id) => {
    const r = await fetch("/api/main/play-native", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: Number(id) }),
    });
    return r.json();
  };
  // 영상 포스터 = /api/main/thumb (라우트가 video 면 ffmpeg 첫프레임 추출 → webp 캐시).
  apiClient.getVideoSpriteUrl = (t, k, path) => _EPH(path) || `/api/main/thumb?id=${ID(path)}`;

  // ── 로컬 액션 (즐겨찾기/삭제) — item_id POST (Phase D-2b) ──
  apiClient.setFavorite = async (id, value) => {
    const r = await fetch("/api/main/favorite", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: Number(id), value: !!value }),
    });
    return r.json();
  };
  apiClient.setHidden = async (id, value) => {
    const r = await fetch("/api/main/hidden", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: Number(id), value: !!value }),
    });
    return r.json();
  };
  // ⭐ 일괄 즐겨찾기 추가/해제 — 선택(다중) → 즐겨찾기. (2026-06-03)
  apiClient.bulkSetFavorite = async (idsLike, value) => {
    const r = await fetch("/api/main/bulk-favorite", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ids: (idsLike || []).map(Number), value: !!value }),
    });
    return r.json();
  };
  // ⏱ 영상 길이(초) 조회 — 격자에 보이는 영상만 (없으면 백엔드가 ffprobe 추출+저장). (2026-06-03)
  apiClient.getDurations = async (idsLike) => {
    const ids = (idsLike || []).map(String).join(",");
    if (!ids) return {};
    const r = await fetch(`/api/main/durations?ids=${encodeURIComponent(ids)}`, { cache: "no-store" });
    const j = await r.json();
    return (j && j.durations) || {};
  };
  // 🗑 일괄 삭제함 이동/복구 — 선택(다중) → 삭제함. idsLike = item_id 배열. (2026-06-02)
  apiClient.bulkSetHidden = async (idsLike, value) => {
    const r = await fetch("/api/main/bulk-hidden", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ids: (idsLike || []).map(Number), value: !!value }),
    });
    return r.json();
  };
  // 삭제함 '캐치박스에서만 숨기기' (즉시 격리영구화, 원본 불변).
  apiClient.bulkDismiss = async (idsLike) => {
    const r = await fetch("/api/main/bulk-dismiss", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ids: (idsLike || []).map(Number) }),
    });
    return r.json();
  };
  // 🔴 삭제함 'Windows 휴지통으로 이동' (실제 파일 이동·복구가능). 사용자 명시 선택 시만.
  apiClient.bulkRecycle = async (idsLike) => {
    const r = await fetch("/api/main/bulk-recycle", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ids: (idsLike || []).map(Number) }),
    });
    return r.json();
  };
  // 📍 장소 타일 — 지명별 사진수 + 표지. (2026-06-16)
  apiClient.getPlaces = async () => {
    const r = await fetch("/api/main/places", { cache: "no-store" });
    return r.json();
  };
  // 📍 place_key → 지명 맵 (격자 날짜헤더 라벨용). (2026-06-16)
  apiClient.getPlacesMap = async () => {
    try { const r = await fetch("/api/main/places-map", { cache: "no-store" }); const j = await r.json(); return (j && j.map) || {}; }
    catch (_) { return {}; }
  };
  // 🔴 삭제 전 분류 — 휴지통 가능(NTFS) vs 영구삭제만(exFAT 외장하드). (2026-06-16)
  apiClient.deleteClassify = async (idsLike) => {
    const r = await fetch("/api/main/delete-classify", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ids: (idsLike || []).map(Number) }),
    });
    return r.json();
  };
  // 🔴 영구 삭제 (복구 불가) — 휴지통 없는 드라이브 전용. 사용자 명시 확인 후만. (2026-06-16)
  apiClient.bulkDeletePermanent = async (idsLike) => {
    const r = await fetch("/api/main/bulk-delete-permanent", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ids: (idsLike || []).map(Number) }),
    });
    return r.json();
  };
  apiClient.getItemInfo = async (id) => {
    const r = await fetch(`/api/main/info?id=${encodeURIComponent(Number(id))}`, { cache: "no-store" });
    return r.json();
  };
  // 📍 원본 존재 여부 — 풀스크린 오프라인 감상(원본 없으면 프리뷰/스틸+아이콘). (2026-06-16)
  apiClient.itemExists = async (id) => {
    try {
      const r = await fetch(`/api/main/exists?id=${encodeURIComponent(Number(id))}`, { cache: "no-store" });
      const j = await r.json();
      return !!(j && j.exists);
    } catch (_) { return true; }   // 확인 실패 시 있다고 가정(기존 동작)
  };
  // 재스캔 — 새로고침/창 포커스 시 1회 (배경 데몬 아님). (Phase D-2c-pre)
  apiClient.rescan = async () => {
    const r = await fetch("/api/main/rescan", { method: "POST" });
    return r.json();
  };
  // 폴더 추가 — ＋가져오기 → 폴더 (pick_folder 경로 → add_source+스캔). (Phase D-2d)
  apiClient.addSource = async (path) => {
    const r = await fetch("/api/main/add-source", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path }),
    });
    return r.json();
  };
  // 💾 저장 공간 — 타입별 개수/용량 + 받은파일함 드라이브 여유공간. (2026-06-03)
  apiClient.getStorage = async () => {
    const r = await fetch("/api/main/storage", { cache: "no-store" });
    return r.json();
  };
  // 📦 내 박스 — 출처 목록(장수/연결여부/기본여부). (2026-06-02)
  apiClient.getSources = async () => {
    const r = await fetch("/api/main/sources", { cache: "no-store" });
    return r.json();
  };
  // 🔗 출처(폴더) 통째 공유 — 그 폴더의 모든 비숨김 item id. (2026-06-05)
  apiClient.getSourceItemIds = async (sourceId) => {
    const r = await fetch(`/api/main/source-items?source=${encodeURIComponent(Number(sourceId))}`, { cache: "no-store" });
    return r.json();
  };
  // 📦 내 박스 탐색기 — 소스의 폴더(dir) 직속 하위폴더+파일. (2026-06-05 칸5-S-5)
  apiClient.browse = async (sourceId, dir = "") => {
    const u = new URL("/api/main/browse", location.origin);
    u.searchParams.set("source", String(sourceId));
    if (dir) u.searchParams.set("dir", dir);
    const r = await fetch(u.toString(), { cache: "no-store" });
    return r.json();
  };
  // 출처 제거 — 인덱스만 삭제(원본 불변). idLike = source id.
  apiClient.removeSource = async (idLike) => {
    const r = await fetch("/api/main/remove-source", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: Number(idLike) }),
    });
    return r.json();
  };
  // ⭐ 폴더(소스) 통째 즐겨찾기 ON/OFF — 내박스 ★ 버튼. (2026-06-20)
  apiClient.favoriteSource = async (idLike, value = true) => {
    const r = await fetch("/api/main/source-favorite", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: Number(idLike), value: !!value }),
    });
    return r.json();
  };
  // ── 공유박스 (담기 → 박스). idsLike = item_id 배열. (2026-06-02 칸2/칸3) ──
  apiClient.createShare = async (name, idsLike) => {
    const r = await fetch("/api/main/share/create", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ name: name || "", ids: (idsLike || []).map(Number) }),
    });
    return r.json();
  };
  apiClient.listShares = async () => {
    const r = await fetch("/api/main/share/list", { cache: "no-store" });
    return r.json();
  };
  apiClient.removeShare = async (idLike) => {
    const r = await fetch("/api/main/share/remove", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: Number(idLike) }),
    });
    return r.json();
  };
  // 🔗 공유박스 LAN 링크 (복사·QR용). (2026-06-03 칸4-D)
  apiClient.getShareLink = async (key) => {
    const r = await fetch(`/api/main/share/link?key=${encodeURIComponent(key)}`, { cache: "no-store" });
    return r.json();
  };
  apiClient.renameShare = async (idLike, name) => {
    const r = await fetch("/api/main/share/rename", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: Number(idLike), name: name || "" }),
    });
    return r.json();
  };
  // 🌐 공유박스 공개/비공개 전환 + 마스터 자동유도 + 외부 도달 3갈래. (2026-06-04 칸5-B)
  //   응답: { ok, is_public, external_ready, reason, message, lan_url, public_url }
  apiClient.setShareVisibility = async (idLike, isPublic) => {
    const r = await fetch("/api/main/share/visibility", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: Number(idLike), is_public: !!isPublic }),
    });
    return r.json();
  };
  // 🌐 외부 공유 환경 상태 (내부IP/포트 + ready/reason) — 외부연결 실패 안내 UI용. (2026-06-05)
  apiClient.getExternalStatus = async () => {
    try { const r = await fetch("/api/system/external-share/status", { cache: "no-store" }); return r.json(); }
    catch (e) { return null; }
  };
  // 🔵 연결 확인 = 재탐지 + CF 엣지에서 publicIP:port 외부 도달 _실측_ → 통과 시에만 override 저장.
  //   (옛 externalManualApply = "수동 포트포워딩 했다" 무조건 신뢰 → 폐기. 검증된 verify 로 대체.)
  apiClient.externalVerify = async () => {
    try { const r = await fetch("/api/system/external-share/verify", { method: "POST" }); return r.json(); }
    catch (e) { return { ok: false, reachable: false, error: "network" }; }
  };
  // 🌐 외부 공유 마스터 ON/OFF 토글 (설정 메인 진입점, 2026-06-13). ON=도달 시도, OFF=전역 차단(링크 보존).
  apiClient.externalToggle = async (enabled) => {
    try {
      const r = await fetch("/api/system/external-share/toggle", {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ enabled: !!enabled }),
      });
      return r.json();
    } catch (e) { return { ok: false, enabled: false, error: "network" }; }
  };
  // ⚙ 허브 설정 (2026-06-04 칸5-S-2)
  apiClient.getSavePaths = async () => {
    const r = await fetch("/api/system/save-paths", { cache: "no-store" }); return r.json();
  };
  apiClient.pickSavePath = async (kind) => {
    const r = await fetch("/api/system/save-paths/pick", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ kind }) }); return r.json();
  };
  apiClient.resetSavePath = async (kind) => {
    const r = await fetch("/api/system/save-paths/reset", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ kind }) }); return r.json();
  };
  apiClient.getAppConfig = async () => {
    const r = await fetch("/api/config", { cache: "no-store" }); return r.json();
  };
  apiClient.setAppConfig = async (data) => {
    const r = await fetch("/api/config", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ data }) }); return r.json();
  };
  apiClient.setAutostart = async (enabled) => {
    const r = await fetch("/api/set-autostart", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ enabled: !!enabled }) }); return r.json();
  };
  // 자동 업데이트 — GitHub 최신 릴리즈 대조(/api/check-update) + 설치(/api/do-update).
  apiClient.checkUpdate = async () => {
    const r = await fetch("/api/check-update", { cache: "no-store" }); return r.json();
  };
  apiClient.doUpdate = async (download_url) => {
    const r = await fetch("/api/do-update", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ download_url }) }); return r.json();
  };
  apiClient.exportLogs = async () => {
    const r = await fetch("/api/export-logs", { method: "POST" }); return r.json();
  };

  // ⚙ 공유박스 보안옵션 — 비번(4~8 영숫자, ""=제거) + 올리기. (2026-06-04 칸5-D)
  //   opts: { password?: string, allow_upload?: boolean } — 준 칸만 변경.
  apiClient.setShareOptions = async (idLike, opts = {}) => {
    const body = { id: Number(idLike) };
    if (opts.password !== undefined) body.password = String(opts.password);
    if (opts.allow_upload !== undefined) body.allow_upload = !!opts.allow_upload;
    const r = await fetch("/api/main/share/options", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body),
    });
    return r.json();
  };
  // ⬇ 다운로드 — 원본을 Downloads 폴더로 복사 (pywebview <a download> 무시 회피). idLike = item_id.
  apiClient.downloadToDownloads = async (idLike) => {
    const r = await fetch("/api/main/download", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: Number(idLike) }),
    });
    return r.json();
  };
  // ⬇ 일괄 다운로드 — 선택분을 dest(없으면 Downloads)로 복사. (2026-06-02 선택 모델)
  apiClient.bulkDownload = async (idsLike, dest) => {
    const r = await fetch("/api/main/bulk-download", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ ids: (idsLike || []).map(Number), dest: dest || null }),
    });
    return r.json();
  };
  // 📂 폴더 열기 — 다운로드 완료 후 '폴더 열기'. (2026-06-02)
  apiClient.openFolder = async (path) => {
    const r = await fetch("/api/main/open-folder", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ path }),
    });
    return r.json();
  };
  // 📂 윈도우 기본앱으로 열기 — 문서/음악 행 클릭(라이트박스 X, out-link). (2026-06-02)
  apiClient.openFile = async (idLike) => {
    const r = await fetch("/api/main/open", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: Number(idLike) }),
    });
    return r.json();
  };
  // 📂 원본 위치 열기 — 탐색기에서 파일 선택된 채 폴더 열기. (2026-06-02)
  apiClient.revealOriginal = async (idLike, which) => {
    const r = await fetch("/api/main/reveal", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ id: Number(idLike), which: which || "orig" }),
    });
    return r.json();
  };
  // 🔬 전체 EXIF 더보기 — 클릭 시점에만 IFD/XMP 전체 덤프 계산.
  apiClient.getExifFull = async (idLike) => {
    try {
      const r = await fetch(`/api/main/exif-full?id=${encodeURIComponent(Number(idLike))}`, { cache: "no-store" });
      return r.json();
    } catch (_) { return { ok: false, groups: [] }; }
  };

  // ── 소셜 = no-op (로컬엔 게스트 없음, v1 잠재움) ──────────
  apiClient.getSocialFeed = async () => ({ ok: true, reactions: {}, comments: [] });
  apiClient.addReaction = async () => ({ ok: true });
  apiClient.removeReaction = async () => ({ ok: true });
  apiClient.postComment = async () => ({ ok: true });
  apiClient.deleteComment = async () => ({ ok: true });
  apiClient.subscribeWS = () => (() => {});  // WS 구독 no-op (실시간은 Phase E)
}
