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

// 현재 사이드바 필터 (Phase D 셸이 setLocalFilter 로 갱신; 지금은 기본 photo).
let _filter = { type: "photo" };
export function setLocalFilter(f) {
  _filter = Object.assign({ type: null, view: null, favorite: false, source: null }, f || {});
}
export function getLocalFilter() { return _filter; }

export function installLocalAdapter() {
  if (_installed) return;
  _installed = true;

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
      totalBytes: 0,
      coverPhotoId: null,
      coverPath: null,
    };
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
    }));
    return { photos, hasMore: !!j.hasMore, total: j.total || 0 };
  };

  // ── URL 빌더 (path 자리 = item_id) ─────────────────────
  apiClient.getThumbUrl = (t, k, path, size = 400) =>
    `/api/main/thumb?id=${ID(path)}${size === "preview" ? "&size=preview" : ""}`;
  apiClient.getPhotoPreviewUrl = (t, k, path) =>
    `/api/main/thumb?id=${ID(path)}&size=preview`;
  apiClient.getPhotoUrl = (t, k, path) =>
    `/api/main/stream?id=${ID(path)}`;
  apiClient.getPhotoUrlOriginal = (t, k, path) =>
    `/api/main/stream?id=${ID(path)}&download=1`;
  apiClient.getVideoUrl = (t, k, path) =>
    `/api/main/stream?id=${ID(path)}`;
  apiClient.getVideoSpriteUrl = () => "";  // 영상 포스터 = Phase E (지금 셀이 🎬 placeholder)

  // ── 소셜 = no-op (로컬엔 게스트 없음, v1 잠재움) ──────────
  apiClient.getSocialFeed = async () => ({ ok: true, reactions: {}, comments: [] });
  apiClient.addReaction = async () => ({ ok: true });
  apiClient.removeReaction = async () => ({ ok: true });
  apiClient.postComment = async () => ({ ok: true });
  apiClient.deleteComment = async () => ({ ok: true });
  apiClient.subscribeWS = () => (() => {});  // WS 구독 no-op (실시간은 Phase E)
}
