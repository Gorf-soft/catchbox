/**
 * core/box-adapter.js — 칸4: 공유박스 게스트 어댑터 (읽기전용).
 *
 * /box/{key} 진입 시 apiClient 를 런타임 교체 → /api/box/{key}/* 호출.
 *   게스트 공유 SPA(grid/fullscreen)를 그대로 재사용 (뷰 0줄 수정).
 *   token/key 게스트 모드와 달리 _key 하나로 박스 항목만 본다.
 *
 * 읽기전용: 즐겨찾기/삭제/업로드/소셜 = no-op. 보기 + 다운로드(브라우저)만.
 *   downloadToDownloads/openFile/reveal 는 _정의 안 함_ → fullscreen 이
 *   게스트 <a download>(getPhotoUrlOriginal) 경로를 타서 게스트 기기에 저장.
 *
 * 🔴 id 타입 통일(String) — 로컬 어댑터와 동일한 4.8 버그 회피.
 */

import { apiClient } from "./api-client.js";

let _installed = false;
let _key = "";
// 그리드 기본 = media(사진+영상). 문서/파일은 칸4-C 혼합 섹션이 type=doc 로 따로 가져옴.
let _filter = { type: "media" };

export function setBoxFilter(f) { _filter = Object.assign({ type: "media" }, f || {}); }
export function getBoxFilter() { return _filter; }
export function getBoxKey() { return _key; }

// 게스트 전용 CSS — 소셜/업로드 잔재 숨김 (사이드바는 애초에 설치 안 함).
//   gv-badge("⊕ 캐치박스로 공유됨")는 _유지_ (게스트에게 브랜딩 — 바이럴 루프).
function _injectBoxCss() {
  if (document.getElementById("cbx-box-css")) return;
  document.body.classList.add("cbx-box");
  const el = document.createElement("style");
  el.id = "cbx-box-css";
  // 🔴 hub(cbx-local)와 _동일한_ 풀스크린 뷰어 폴리시를 게스트에도 적용 (코드 단일 유지).
  //   local-shell.css 의 cbx-local 규칙들을 cbx-box 로 미러. 게스트 차이: 다운로드는 유지.
  el.textContent = `
    /* 게스트 잔재 숨김 (사이드바는 애초에 미설치) */
    body.cbx-box #floatingMenu { display: none !important; }

    /* 풀스크린 뷰어 보정 (hub 와 동일) — 옛 투명 화살표 레이어 제거 + 클릭 포커스 외곽선 제거 */
    body.cbx-box .fs-arrow { display: none !important; }
    body.cbx-box .fs-root button:focus:not(:focus-visible) { outline: none; }
    body.cbx-box .fs-photo:focus, body.cbx-box .fs-stage:focus { outline: none; }

    /* 어수선한 옛 툴바 정리: 메타 배지·소셜·업로드·더보기 숨김.
       게스트는 [4K 원본][⬇ 다운로드]만 남겨 깔끔하게 (소유자 컨트롤은 cbx-local 전용이라 애초 미표시). */
    body.cbx-box .fs-meta,
    body.cbx-box .fs-act[data-act="like"],
    body.cbx-box .fs-act[data-act="comment"],
    body.cbx-box .fs-act[data-act="upload"],
    body.cbx-box .fs-act[data-act="more"] { display: none !important; }
    body.cbx-box .fs-toolbar { gap: 4px; }
    body.cbx-box .fs-toolbar .fs-act { min-width: 0; padding: 6px 8px; }
  `;
  document.head.appendChild(el);
}

export function installBoxAdapter(key) {
  if (_installed) return;
  _installed = true;
  _key = String(key || "");
  _injectBoxCss();

  const ID = (p) => encodeURIComponent(String(p));
  const BASE = `/api/box/${encodeURIComponent(_key)}`;

  // ── 메타 ────────────────────────────────────────────────
  apiClient.getMeta = async () => {
    // 잘못/만료된 key → throw → bootstrap 이 "앨범을 불러올 수 없어요" 안내.
    const r = await fetch(`${BASE}/meta`, { cache: "no-store" });
    if (!r.ok) throw new Error("box_not_found");
    const g = await r.json();
    if (!g || g.ok === false) throw new Error("box_error");
    const groups = g.groups || {};
    return {
      ok: true,
      folder: g.name || "공유박스",
      dateRange: "",
      allowUpload: false,
      hasPassword: false,
      requireOtp: false,
      photoCount: groups.photo || 0,
      videoCount: groups.video || 0,
      totalBytes: 0,
      coverPhotoId: null,
      coverPath: null,
    };
  };
  apiClient.getSubfolders = async () => [];

  // ── 리스트 ──────────────────────────────────────────────
  apiClient.getPhotos = async (token, key, opts = {}) => {
    const u = new URL(`${BASE}/photos`, location.origin);
    const f = _filter || {};
    if (f.type) u.searchParams.set("type", f.type);
    u.searchParams.set("page", String(opts.page || 1));
    u.searchParams.set("limit", String(opts.limit || 50));
    const r = await fetch(u.toString(), { cache: "no-store" });
    const j = await r.json();
    const photos = (j.items || []).map((it) => ({
      id: String(it.id),       // ★ 문자열 통일 (DOM dataset 비교)
      path: String(it.id),     // ★ path 자리에 id → URL 빌더가 ?id= 로 사용
      type: it.type,
      width: it.width,
      height: it.height,
      duration: it.duration,
      size: it.size,
      filename: it.filename,
      isFavorite: false,
      takenAt: it.takenAt,
      addedAt: it.addedAt,
    }));
    return { photos, hasMore: !!j.hasMore, total: j.total || 0 };
  };

  // ── URL 빌더 (path 자리 = item_id, key 경로) ─────────────
  apiClient.getThumbUrl = (t, k, path, size = 400) =>
    `${BASE}/thumb?id=${ID(path)}${size === "preview" ? "&size=preview" : ""}`;
  apiClient.getPhotoPreviewUrl = (t, k, path) =>
    `${BASE}/thumb?id=${ID(path)}&size=preview`;
  apiClient.getPhotoUrl = (t, k, path) =>
    `${BASE}/stream?id=${ID(path)}`;
  apiClient.getPhotoUrlOriginal = (t, k, path) =>
    `${BASE}/stream?id=${ID(path)}&download=1`;   // 게스트 다운로드 = 브라우저 attachment
  apiClient.getVideoUrl = (t, k, path) =>
    `${BASE}/stream?id=${ID(path)}`;
  apiClient.getVideoSpriteUrl = (t, k, path) =>
    `${BASE}/thumb?id=${ID(path)}`;

  // ── 읽기전용: owner 액션 no-op (게스트는 박스만 봄) ──────
  apiClient.setFavorite = async () => ({ ok: false });
  apiClient.setHidden = async () => ({ ok: false });
  apiClient.getItemInfo = async () => ({ ok: false });
  apiClient.rescan = async () => ({ ok: true });
  //  downloadToDownloads/openFile/revealOriginal 는 _정의 안 함_
  //  → fullscreen 다운로드가 게스트 <a download> 경로(getPhotoUrlOriginal) 사용.

  // ── 소셜 = no-op ────────────────────────────────────────
  apiClient.getSocialFeed = async () => ({ ok: true, reactions: {}, comments: [] });
  apiClient.addReaction = async () => ({ ok: true });
  apiClient.removeReaction = async () => ({ ok: true });
  apiClient.postComment = async () => ({ ok: true });
  apiClient.deleteComment = async () => ({ ok: true });
  apiClient.subscribeWS = () => (() => {});
}
