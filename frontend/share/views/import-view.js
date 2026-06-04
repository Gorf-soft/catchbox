/**
 * views/import-view.js — 가져오기 / 온보딩 페이지. (2026-06-03)
 *
 * 사진이 없을 때 첫 화면 + 사이드바 '가져오기' 메뉴 공용.
 *   ① 폰에서(QR)  ② 드래그앤드롭(파일 → 받은파일함)  ③ 폴더 선택(경로 연결, 복사 0)
 *
 * 🔴 path-only 모델: 폴더는 pick_folder(네이티브)로 _경로만_ 등록(복사 0).
 *   브라우저(WebView2) 드롭은 OS 경로를 못 줘서 — 드롭은 _파일_ 만 받아 받은파일함에
 *   업로드(의도적 추가). 폴더 드롭은 '폴더 선택'으로 안내. (17GB 사본 사건 회피.)
 */

import { apiClient } from "../core/api-client.js";
import { viewRouter } from "../core/view-router.js";

function _toast(msg) {
  let t = document.getElementById("cbx-toast");
  if (!t) { t = document.createElement("div"); t.id = "cbx-toast"; document.body.appendChild(t); }
  t.textContent = msg;
  t.classList.add("show");
  clearTimeout(t._timer);
  t._timer = setTimeout(() => t.classList.remove("show"), 1800);
}

function _navActive(id) {
  document.querySelectorAll(".cbx-nav-item").forEach(b =>
    b.classList.toggle("is-active", b.dataset.id === id));
}

// 추가 후 '최근'으로 이동 → 방금 넣은 게 맨 위에 보임.
async function _goRecent() {
  try {
    const { setLocalFilter } = await import("../core/local-adapter.js");
    setLocalFilter({ type: "media", view: "recent" });
    document.body.dataset.hubView = "recent";
    _navActive("recent");
    await viewRouter.switch("grid");
    window.scrollTo({ top: 0 });
  } catch (e) { console.warn("[import] goRecent failed", e); }
}

async function _pickFolder() {
  if (!(window.pywebview && window.pywebview.api && window.pywebview.api.pick_folder)) {
    _toast("폴더 선택은 앱에서만 돼요"); return;
  }
  let path = null;
  try { path = await window.pywebview.api.pick_folder("사진 폴더 선택"); }
  catch (e) { console.warn("[import] pick_folder failed", e); }
  if (!path) return;
  _toast("폴더 추가 중…");
  try {
    const r = await apiClient.addSource(path);
    if (r && r.ok) { _toast(`‘${r.label}’ 추가됨 (${r.scanned}장)`); _goRecent(); }
    else if (r && r.error === "inside_existing") _toast(`‘${r.label}’ 박스에 이미 포함된 폴더예요`);
    else if (r && r.error === "contains_existing") _toast(`이미 추가된 ‘${r.label}’ 를 포함하는 폴더예요`);
    else _toast(r && r.error === "not_a_dir" ? "폴더가 아니에요" : ("폴더 추가 실패: " + ((r && r.error) || "응답없음")));
  } catch (e) { console.warn("[import] addSource failed", e); _toast("폴더 추가 실패: " + (e && e.message || e)); }
}

export const importView = {
  async mount(container, state, params = {}) {
    let empty = !!params.empty;
    // 칸5-S-4: 가져오기 메뉴로 들어와도 허브가 전역 0개면 히어로 노출 (첫인상 일관).
    if (!empty) {
      try { const m = await apiClient.getMeta(); if ((m.total || 0) === 0) empty = true; }
      catch (_) {}
    }
    _navActive("import");
    // 🔴 칸5-S-4 (2026-06-04): 첫 인상 = 히어로/튜토리얼 (보여줄 사진 0개일 때).
    const heroHtml = empty ? `
        <div class="ivh-hero">
          <div class="ivh-badge">CatchBox</div>
          <h1 class="ivh-headline">내 PC가,<br>우리 가족의 클라우드</h1>
          <p class="ivh-tagline">사진·영상·파일을 폰과 PC 사이로 1초 만에.<br>무제한 · 무압축 · 무광고 — 내 컴퓨터가 곧 서버.</p>
          <div class="ivh-features">
            <div class="ivh-feat"><span class="ivh-feat-ico">📱</span><div class="ivh-feat-t">폰↔PC 1초 전송</div><div class="ivh-feat-d">10코어 가속, 원본 그대로</div></div>
            <div class="ivh-feat"><span class="ivh-feat-ico">🔗</span><div class="ivh-feat-t">공유박스</div><div class="ivh-feat-d">링크로 가족·친구와 · 비번·올리기</div></div>
            <div class="ivh-feat"><span class="ivh-feat-ico">💬</span><div class="ivh-feat-t">채팅</div><div class="ivh-feat-d">나에게 보내기처럼 빠른 메모·파일</div></div>
          </div>
        </div>` : "";
    container.innerHTML = `
      <div class="iv-root${empty ? " iv-onboarding" : ""}">
        ${heroHtml}
        <div class="iv-head">
          <div class="iv-title">${empty ? "지금 시작하기" : "캐치박스에 추가하기"}</div>
          <div class="iv-sub">폰에서 보내거나 · 끌어다 놓거나 · 폴더를 연결하세요</div>
        </div>
        <div class="iv-cards">
          <div class="iv-card iv-qr">
            <div class="iv-card-title">📱 폰에서 가져오기</div>
            <div class="iv-qrbox"><img class="iv-qr-img" alt="QR"></div>
            <div class="iv-card-sub">같은 Wi-Fi 에서 폰 카메라로 스캔</div>
            <div class="iv-qr-url"></div>
            <button class="iv-copy-btn" type="button">URL 복사</button>
          </div>
          <div class="iv-card iv-drop" id="iv-drop">
            <div class="iv-drop-ico">📂</div>
            <div class="iv-card-title">끌어다 놓기 · 폴더 선택</div>
            <div class="iv-card-sub">사진·파일·폴더를 창에 끌어다 놓거나<br>아래 버튼으로 폴더를 연결하세요</div>
            <button class="iv-folder-btn" type="button">폴더 선택</button>
          </div>
        </div>
      </div>`;

    // QR 로드 + URL 복사
    let _qrUrl = "";
    (async () => {
      try {
        const r = await fetch("/api/mobile/qrcode-info", { cache: "no-store" });
        const j = await r.json();
        const img = container.querySelector(".iv-qr-img");
        if (img) img.src = j.qr_image_url || "/api/mobile/qrcode";
        _qrUrl = j.url || "";
        const u = container.querySelector(".iv-qr-url");
        if (u) u.textContent = _qrUrl;
      } catch (e) {
        const img = container.querySelector(".iv-qr-img");
        if (img) img.src = "/api/mobile/qrcode";
      }
    })();
    const copyBtn = container.querySelector(".iv-copy-btn");
    if (copyBtn) copyBtn.addEventListener("click", async () => {
      if (!_qrUrl) { _toast("주소를 불러오는 중…"); return; }
      try { await navigator.clipboard.writeText(_qrUrl); _toast("주소를 복사했어요"); }
      catch (e) { _toast("복사 실패 — 주소를 길게 눌러 복사하세요"); }
    });

    container.querySelector(".iv-folder-btn").addEventListener("click", _pickFolder);
    // 🔴 드래그앤드롭은 _창 전체_ 에서 pywebview(Python)가 실제 OS 경로로 처리(path-only).
    //   여기 브라우저 File 기반 드롭은 경로를 못 얻어 폐기 — local-shell 오버레이 + main.py 핸들러.
  },
  unmount() {},
};
