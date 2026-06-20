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

// rel("a/b/file.zip") → 직속 상위 폴더명("b"). 최상위면 "". 동명 문서 구분용.
function _parentFolder(rel) {
  const parts = String(rel || "").replace(/\\/g, "/").split("/").filter(Boolean);
  return parts.length >= 2 ? parts[parts.length - 2] : "";
}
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

    /* 풀스크린 클릭 포커스 외곽선 제거 (hub 와 동일) */
    body.cbx-box .fs-root button:focus:not(:focus-visible) { outline: none; }
    body.cbx-box .fs-photo:focus, body.cbx-box .fs-stage:focus { outline: none; }

    /* 좌우 플로팅 화살표 (모바일) — 작은 원형 버튼. UI 표시(탭)와 함께 보였다 3초 후 숨김.
       기본 30% 투명 영역(센터 탭/스와이프 가로채던) 대신 가장자리 작은 버튼으로 교체. */
    body.cbx-box .fs-arrow {
      top: 50% !important; bottom: auto !important; transform: translateY(-50%) !important;
      width: 46px !important; height: 46px !important;
      display: flex !important; align-items: center; justify-content: center;
      border-radius: 50% !important;
      background: rgba(0,0,0,0.42) !important; color: #fff !important;
      font-size: 26px !important; line-height: 1 !important;
      opacity: 0 !important; pointer-events: none !important;
      transition: opacity .18s ease !important;
    }
    body.cbx-box .fs-arrow-prev { left: 10px !important; right: auto !important; }
    body.cbx-box .fs-arrow-next { right: 10px !important; left: auto !important; }
    body.cbx-box .is-ui-visible .fs-arrow { opacity: 1 !important; pointer-events: auto !important; }
    /* 2026-06-12: 전역 fullscreen.css 가 ::after 원형 chevron 을 새로 그림 — 박스의
       실물 원형 버튼(raw ‹ › glyph)과 _이중 chevron_ 충돌 → 박스에선 ::after 끔. */
    body.cbx-box .fs-arrow::after { content: none !important; }

    /* 어수선한 옛 툴바 정리: 메타 배지·원본토글·소셜·업로드·더보기 숨김.
       게스트 = [⛶ 전체화면][⬇ 다운로드]만. */
    body.cbx-box .fs-meta,
    body.cbx-box .fs-act-original,
    body.cbx-box .fs-act[data-act="like"],
    body.cbx-box .fs-act[data-act="comment"],
    body.cbx-box .fs-act[data-act="upload"],
    body.cbx-box .fs-act[data-act="more"] { display: none !important; }
    body.cbx-box .fs-act-fsguest,
    body.cbx-box .fs-act-landscape { display: flex !important; }   /* 게스트 = 가로전환 + 전체화면 버튼 공통 노출 */
    body.cbx-box .fs-toolbar { gap: 4px; }
    body.cbx-box .fs-toolbar .fs-act { min-width: 0; padding: 6px 8px; }

    /* 칸4-C: 혼합 앨범 하단 '파일' 섹션 (사진 격자 아래). 다크 배경 기준. */
    body.cbx-box .gv-files { margin: 4px 0 48px; padding: 0 12px; }
    body.cbx-box .gv-files-head {
      font-size: 14px; font-weight: 700; color: #e8e8e8;
      padding: 18px 4px 10px; margin-top: 8px;
      border-top: 1px solid rgba(255,255,255,0.10);
    }
    body.cbx-box .gv-file {
      display: flex; align-items: center; gap: 11px;
      padding: 11px 8px; border-radius: 9px;
      text-decoration: none; color: #e8e8e8;
    }
    body.cbx-box .gv-file:active, body.cbx-box .gv-file:hover { background: rgba(255,255,255,0.08); }
    body.cbx-box .gv-file-ico { font-size: 20px; width: 26px; text-align: center; flex: none; }
    body.cbx-box .gv-file-name { flex: 1 1 auto; min-width: 0; font-size: 14px;
      overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    body.cbx-box .gv-file-size { font-size: 12px; opacity: 0.55; flex: none; }
    body.cbx-box .gv-file-dl { font-size: 15px; opacity: 0.55; flex: none; }

    /* 칸5-D-2/5-D-4: 게스트 올리기 버튼 — "캐치박스로 공유됨" 배지와 _같은 pill 톤_ 으로 정렬.
       배지=정보(반투명 accent), 올리기=accent 액션. 둘 다 둥근 pill, 같은 줄 가운데 정렬. */
    body.cbx-box .gv-badge {
      vertical-align: middle; margin: 0 4px 14px;
      text-decoration: none; cursor: pointer;
    }
    body.cbx-box .gv-upload {
      display: inline-block; vertical-align: middle; margin: 0 4px 14px;
      padding: 4px 14px; border: 0; border-radius: 999px;
      font-size: 11px; font-weight: 700; cursor: pointer; color: #0F172A;
      /* 모바일히어로 "채팅 보내기" 버튼과 동일 톤 (sky→indigo→lavender) */
      background: linear-gradient(135deg, #38BDF8 0%, #818CF8 50%, #A78BFA 100%);
      transition: filter .12s ease;
    }
    body.cbx-box .gv-upload:hover { filter: brightness(1.08); }
    body.cbx-box .gv-upload:active { filter: brightness(0.94); }
    body.cbx-box .gv-upload:disabled { opacity: .6; cursor: default; }
    /* 🔵 2026-06-19 전체 다운로드(ZIP) — 올리기와 같은 pill 톤, 같은 줄 정렬. */
    body.cbx-box .gv-dlall {
      display: inline-block; vertical-align: middle; margin: 0 4px 14px;
      padding: 4px 14px; border: 0; border-radius: 999px;
      font-size: 11px; font-weight: 700; cursor: pointer; color: #0F172A;
      background: linear-gradient(135deg, #38BDF8 0%, #818CF8 50%, #A78BFA 100%);
      transition: filter .12s ease;
    }
    body.cbx-box .gv-dlall:hover { filter: brightness(1.08); }
    body.cbx-box .gv-dlall:active { filter: brightness(0.94); }
    body.cbx-box .gv-dlall.busy { opacity: .65; cursor: default; }

    /* 칸5-D: 게스트 비번 화면 (다크) */
    .cbx-pw-screen { min-height: 70vh; display: flex; align-items: center; justify-content: center; padding: 24px; }
    .cbx-pw-card { width: 100%; max-width: 320px; text-align: center; }
    .cbx-pw-ico { font-size: 40px; margin-bottom: 10px; }
    .cbx-pw-title { font-size: 18px; font-weight: 700; color: #f1f1f1; margin-bottom: 4px;
      overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    .cbx-pw-sub { font-size: 13px; color: #9aa0a6; margin-bottom: 18px; }
    .cbx-pw-input { width: 100%; box-sizing: border-box; padding: 13px 14px; font-size: 16px;
      text-align: center; letter-spacing: 2px; border-radius: 10px; border: 1px solid #3a3a3a;
      background: #1b1b1b; color: #f1f1f1; outline: none; }
    .cbx-pw-input:focus { border-color: #6aa9ff; }
    .cbx-pw-err { min-height: 18px; font-size: 12px; color: #ff7a7a; margin: 8px 0; }
    .cbx-pw-btn { width: 100%; padding: 13px; font-size: 15px; font-weight: 700; border: 0;
      border-radius: 10px; background: #f1f1f1; color: #111; cursor: pointer; }
    .cbx-pw-btn:disabled { opacity: .55; cursor: default; }
  `;
  document.head.appendChild(el);
}

// 칸5-D: 게스트 비번 입력 화면. 성공 시 cookie 발급 → location.reload 로 해제 진입.
export function renderBoxPasswordScreen(container, boxName) {
  const esc = (s) => String(s ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
  container.innerHTML = `
    <div class="cbx-pw-screen"><div class="cbx-pw-card">
      <div class="cbx-pw-ico">🔒</div>
      <div class="cbx-pw-title">${esc(boxName || "공유박스")}</div>
      <div class="cbx-pw-sub">비밀번호를 입력하세요</div>
      <input class="cbx-pw-input" type="password" inputmode="text" autocomplete="off" maxlength="8" placeholder="비밀번호">
      <div class="cbx-pw-err"></div>
      <button class="cbx-pw-btn" type="button">열기</button>
    </div></div>`;
  const input = container.querySelector(".cbx-pw-input");
  const btn = container.querySelector(".cbx-pw-btn");
  const err = container.querySelector(".cbx-pw-err");
  setTimeout(() => input && input.focus(), 50);
  const submit = async () => {
    const pw = (input.value || "").trim();
    if (!pw) { input.focus(); return; }
    btn.disabled = true; err.textContent = "";
    const r = await apiClient.verifyBoxPassword(pw);
    if (r && r.ok) { location.reload(); return; }   // cookie 발급됨 → 재진입 시 잠금 해제
    err.textContent = (r && r.error === "wrong_password") ? "비밀번호가 틀렸어요" : "확인에 실패했어요";
    btn.disabled = false; input.select();
  };
  btn.addEventListener("click", submit);
  input.addEventListener("keydown", (e) => { if (e.key === "Enter") submit(); });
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
      allowUpload: !!g.allowUpload,    // 칸5-D
      hasPassword: !!g.hasPassword,    // 칸5-D
      locked: !!g.locked,              // 칸5-D: 비번 미통과 = 잠김
      requireOtp: false,
      photoCount: groups.photo || 0,
      videoCount: groups.video || 0,
      totalBytes: 0,
      coverPhotoId: null,
      coverPath: null,
    };
  };
  apiClient.getSubfolders = async () => [];

  // 칸5-D-2: 게스트 업로드 (allow_upload 박스만) → 받은파일함 저장 + 박스에 추가.
  apiClient.uploadGuestFiles = async (files) => {
    const fd = new FormData();
    (files || []).forEach(f => fd.append("files", f));
    const r = await fetch(`${BASE}/upload`, { method: "POST", body: fd });
    return await r.json();
  };

  // 칸5-D: 게스트 비번 검증 → 성공 시 서버가 cookie 발급.
  apiClient.verifyBoxPassword = async (password) => {
    try {
      const r = await fetch(`${BASE}/verify-password`, {
        method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ password: String(password || "") }),
      });
      return await r.json();
    } catch (e) { return { ok: false, error: "network" }; }
  };

  // 칸4-C: 파일(문서+기타+음악) 목록 — 혼합 앨범의 하단 '파일' 섹션용. (사진/영상은 격자)
  apiClient.getFiles = async () => {
    try {
      const r = await fetch(`${BASE}/photos?type=files&limit=500`, { cache: "no-store" });
      const j = await r.json();
      return (j && j.items) || [];
    } catch (e) { return []; }
  };

  // ── 리스트 ──────────────────────────────────────────────
  const _discIds = new Set();   // 🔵 호스트 외장하드 분리된 영상 id → Clip 배지 + 5초 클립만(itemExists=false)
  apiClient.getPhotos = async (token, key, opts = {}) => {
    const u = new URL(`${BASE}/photos`, location.origin);
    const f = _filter || {};
    if (f.type) u.searchParams.set("type", f.type);
    u.searchParams.set("page", String(opts.page || 1));
    u.searchParams.set("limit", String(opts.limit || 50));
    const r = await fetch(u.toString(), { cache: "no-store" });
    const j = await r.json();
    const photos = (j.items || []).map((it) => {
      if (it.disconnected) _discIds.add(String(it.id));
      return {
        id: String(it.id),       // ★ 문자열 통일 (DOM dataset 비교)
        path: String(it.id),     // ★ path 자리에 id → URL 빌더가 ?id= 로 사용
        type: it.type,
        width: it.width,
        height: it.height,
        duration: it.duration,
        size: it.size,
        filename: it.filename,
        isFavorite: false,
        folder: _parentFolder(it.rel), // 📂 문서 리스트 동명 파일 구분용 (상위 폴더명만)
        takenAt: it.takenAt,
        addedAt: it.addedAt,
        disconnected: !!it.disconnected,   // 🔵 분리 영상 → Clip 배지
      };
    });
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
  // 🔵 2026-06-20 게스트 5초 클립 — hover/풀스크린이 이걸 쓰면 호스트 외장하드 분리돼도 클립 재생.
  apiClient.getVideoPreviewClipUrl = (t, k, path) =>
    `${BASE}/clip?id=${ID(path)}`;

  // ── 읽기전용: owner 액션 no-op (게스트는 박스만 봄) ──────
  apiClient.setFavorite = async () => ({ ok: false });
  apiClient.setHidden = async () => ({ ok: false });
  apiClient.getItemInfo = async () => ({ ok: false });
  apiClient.rescan = async () => ({ ok: true });
  // 🔴 2026-06-17: 박스 항목은 _서버에 있음_ → 항상 true. 이게 없어서 풀스크린이 itemExists 를
  //   undefined 호출(동기 throw) → 영상 재생 블록이 통째로 죽어 _하이라이트 영상 전부 재생 안 됨_.
  //   (오프라인 클립은 로컬 전용 개념. 박스는 stream 시도 → 실패 시 _loadVideoWithStatus 에러카드.)
  //   🔵 2026-06-20: 분리된 외장하드 영상만 false → 풀스크린이 _playOfflineClip(5초 클립) 분기.
  //   나머지는 true(서버에 원본 있음). 분리 영상은 원본 못 읽으니 클립이 유일한 재생.
  apiClient.itemExists = async (idLike) => !_discIds.has(String(idLike));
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
