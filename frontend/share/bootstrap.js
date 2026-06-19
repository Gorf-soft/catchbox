/**
 * frontend/share/bootstrap.js — 진입점.
 * INTERFACES.md §5 흐름.
 *
 * URL: /static/share/index.html?token=XXX&k=YYY
 * 또는 /album/{token}?k={key}  (Phase F backend 라우트)
 */

import { apiClient }           from "./core/api-client.js";
import { stateStore }          from "./core/state-store.js";
import { viewRouter }          from "./core/view-router.js";
import { headerBar }           from "./core/header-bar.js";
import { guestIdentity }       from "./core/guest-identity.js";
import { notificationManager } from "./core/notification-manager.js";

// ?debug=1 로 디버그 로그 켜기 (콘솔 타이핑 불필요 — 크롬 paste 차단 우회).
window.CB_DEBUG = window.CB_DEBUG
  || new URL(location.href).searchParams.get("debug") === "1";
console.log("[cb-share] bootstrap start", window.CB_DEBUG ? "(DEBUG ON)" : "");

// URL parse
function parseUrl() {
  const u = new URL(location.href);
  // /album/{token}?k={key}  /share/{token}?k={key}  /share/{token}/files?k=  /share/{token}/player?k=
  // 또는 /static/share/index.html?token=&k= (옛 호환)
  const m = u.pathname.match(/\/(?:album|share)\/([a-z0-9]+)(?:\/(?:files|player))?\/?$/i);
  const token = (m && m[1]) || u.searchParams.get("token") || "";
  const key = u.searchParams.get("k") || u.searchParams.get("key") || "";
  return { token, key };
}

async function bootstrap() {
  stateStore.detectEnv();

  // v1 로컬 허브 모드: path=/main 또는 ?local=1 → 로컬 어댑터 설치.
  //   apiClient 메서드를 런타임 교체 → token/key 대신 /api/main/* (item_id 기반).
  //   게스트 공유 SPA(grid/fullscreen)를 그대로 재사용 (0줄 수정).
  const _u = new URL(location.href);
  const isLocal = _u.pathname === "/main" || _u.searchParams.get("local") === "1";
  if (isLocal) {
    const { installLocalAdapter } = await import("./core/local-adapter.js");
    installLocalAdapter();
    // Phase D-2a: 무채색 사이드바 셸 (접기/테마 + 매체 4필터). 격자 렌더 전에 설치.
    const { installLocalShell } = await import("./core/local-shell.js");
    installLocalShell();
    // Phase D-2c-pre: 진입 시 1회 재스캔 → 새로고침=항상 최신 (격자 로드 전).
    try { await apiClient.rescan(); } catch (e) { console.warn("[hub] rescan failed", e); }
  }

  // 칸4 (2026-06-02): 공유박스 게스트 모드 — /box/{key}. token/key 대신 key 로 박스만 봄.
  //   box-adapter 가 apiClient 를 /api/box/{key}/* 로 교체 (읽기전용). 사이드바 없음.
  const boxMatch = _u.pathname.match(/^\/box\/([A-Za-z0-9_\-]+)\/?$/);
  const isBox = !isLocal && !!boxMatch;
  if (isBox) {
    const { installBoxAdapter } = await import("./core/box-adapter.js");
    installBoxAdapter(boxMatch[1]);
  }

  const { token, key } = parseUrl();

  // 게스트(token/key) 모드인데 token/key 없으면 안내 후 종료 (로컬/박스 모드는 통과)
  if (!isLocal && !isBox && (!token || !key)) {
    document.getElementById("viewContainer").innerHTML = `
      <div class="placeholder">
        <div style="text-align:center;padding:40px;">
          <div style="font-size:24px;margin-bottom:12px;">🔗</div>
          <div>유효한 공유 링크가 아니에요</div>
          <div style="font-size:11px;color:#94A3B8;margin-top:8px;">token / k 파라미터 필요</div>
        </div>
      </div>`;
    return;
  }

  // 게스트 식별 (로컬 모드에선 무의미하지만 무해)
  const guestId = guestIdentity.getId();
  const guestName = guestIdentity.getName();
  stateStore.set({ token, key, guestId, guestName });

  // WS 청취 — token/key 게스트 모드만 (로컬·박스는 소셜 없음 → 건너뜀)
  if (!isLocal && !isBox) {
    try { notificationManager.start(stateStore); } catch (e) {
      console.warn("[bootstrap] WS subscribe failed", e);
    }
  }

  let _localEmpty = false;   // 로컬 빈 라이브러리(첫 실행) → 가져오기 온보딩 진입
  let _boxLocked = false;    // 칸5-D: 비번 박스 미통과 → 비번 화면
  try {
    const meta = await apiClient.getMeta(token, key);
    if (isBox && meta.locked) _boxLocked = true;
    stateStore.set({
      folderName: meta.folder,
      dateRange: meta.dateRange,
      allowUpload: meta.allowUpload,
      hasPassword: meta.hasPassword,
      requireOtp: meta.requireOtp,
      photoCount: meta.photoCount,
      videoCount: meta.videoCount,
      totalBytes: meta.totalBytes,
      coverPhotoId: meta.coverPhotoId,
      coverPath: meta.coverPath,
    });
    if (isLocal && (meta.total || 0) === 0) _localEmpty = true;
  } catch (e) {
    console.error("[bootstrap] getMeta failed", e);
    if (!isLocal) {
      document.getElementById("viewContainer").innerHTML = `
        <div class="placeholder">
          <div style="text-align:center;padding:40px;">
            <div style="font-size:24px;margin-bottom:12px;">😿</div>
            <div>앨범을 불러올 수 없어요</div>
            <div style="font-size:11px;color:#94A3B8;margin-top:8px;">호스트 PC 가 꺼져있거나 만료된 링크일 수 있어요</div>
          </div>
        </div>`;
      return;
    }
    // 로컬 모드는 빈 라이브러리도 진입 가능 — 계속 진행
  }

  // 헤더 — token/key 게스트 모드만 (로컬=사이드바 셸 / 박스=읽기전용, 그리드 gv-header 가 박스명 표시)
  if (!isLocal && !isBox) {
    const headerEl = document.getElementById("headerBar");
    headerBar.mount(headerEl, async (act) => {
      if (act === "upload") {
        const { uploadModal } = await import("./components/upload-modal.js");
        if (uploadModal.open) uploadModal.open(stateStore);
      } else if (act === "select") {
        const { selectMode } = await import("./core/select-mode.js");
        if (selectMode.start) selectMode.start(stateStore);
        else alert("선택 모드 (Phase 후속)");
      } else if (act === "comments") {
        const { commentsFeed } = await import("./components/comments-feed.js");
        if (commentsFeed.open) commentsFeed.open(stateStore);
        else alert("댓글기록 (Phase C-4)");
      } else if (act === "more") {
        alert("더보기 — 전체 저장 / 사진 선택 / 앨범 추가 (Phase 후속)");
      } else if (act === "toggle") {
        alert("햄버거 메뉴 (좁은 화면) Phase 후속");
      }
    });
  }

  // 뷰 라우터 init + 진입
  const vc = document.getElementById("viewContainer");

  // 칸5-D: 비번 박스 잠김 → 비번 화면 (그리드 렌더 전에 차단).
  if (_boxLocked) {
    const { renderBoxPasswordScreen } = await import("./core/box-adapter.js");
    renderBoxPasswordScreen(vc, stateStore.get("folderName"));
    return;
  }

  viewRouter.init(vc);
  // 🔵 2026-06-19 ?open=1 = 파일연결로 소환된 창 → _초기 격자 마운트 스킵_ → cbxOpenFile 이 바로
  //   풀스크린/뷰어를 엶 ('메인 먼저 떴다가 풀스크린' 깜빡임 제거 + 격자 마운트 시간 절약).
  //   (사이드바는 그대로라 만약 열기 실패해도 메뉴 클릭으로 복구 가능.)
  const _pendingOpen = (location.search || "").includes("open=1");
  // 로컬 첫 실행(사진 0장) → 가져오기 온보딩. 그 외 = grid (구글 포토식).
  if (_localEmpty) {
    await viewRouter.switch("import", { empty: true });
  } else if (!_pendingOpen) {
    await viewRouter.switch(viewRouter.decideInitial({}));
  }
  // 🔵 초기 뷰 마운트 _완료_ 신호 — open-file 드레인이 이걸 기다려야 cbxOpenFile 의 fullscreen
  //   전환이 _초기 grid 마운트에 덮이지 않음_. (?open=1 이면 격자 스킵해 더 빨리 셋)
  try { window.cbxReady = true; } catch (_) {}
}

bootstrap().catch(e => {
  console.error("[bootstrap] fatal", e);
});
