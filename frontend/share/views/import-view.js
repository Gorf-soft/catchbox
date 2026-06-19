/**
 * views/import-view.js — ＋추가 (가져오기/온보딩). (2026-06-19 재구성)
 *
 * ＋추가 클릭 → _3버튼 선택_ (바로 페이지 진입 X):
 *   ① 폰에서 가져오기 → QR 페이지(번호 가이드)
 *   ② 내 컴퓨터 폴더 추가 → 네이티브 폴더 선택(복사 0, path-only)
 *   ③ 드래그 앤 드롭 → 테두리 하이라이트 드롭존 안내 (실제 드롭은 창 전체 pywebview 핸들러)
 *
 * 🔴 path-only 모델: 폴더는 pick_folder(네이티브)로 _경로만_ 등록(복사 0).
 */

import { apiClient } from "../core/api-client.js";
import { viewRouter } from "../core/view-router.js";

let _container = null;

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

// 추가 후 사진(촬영일)으로 이동.
async function _goPhotos() {
  try {
    const { setLocalFilter } = await import("../core/local-adapter.js");
    setLocalFilter({ type: "media", view: "taken" });
    document.body.dataset.hubView = "taken";
    _navActive("photo");
    await viewRouter.switch("grid");
    window.scrollTo({ top: 0 });
  } catch (e) { console.warn("[import] goPhotos failed", e); }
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
    if (r && r.ok) { _toast(`‘${r.label}’ 추가됨 (${r.scanned}장)`); _goPhotos(); }
    else if (r && r.error === "inside_existing") _toast(`‘${r.label}’ 박스에 이미 포함된 폴더예요`);
    else if (r && r.error === "contains_existing") _toast(`이미 추가된 ‘${r.label}’ 를 포함하는 폴더예요`);
    else if (r && r.error === "drive_root") _toast("드라이브 전체(C:\\)는 추가할 수 없어요 — 사진이 있는 폴더를 골라주세요");
    else if (r && r.error === "system_folder") _toast("시스템 폴더(Windows·Program Files 등)는 추가할 수 없어요 — 사진 폴더를 골라주세요");
    else _toast(r && r.error === "not_a_dir" ? "폴더가 아니에요" : ("폴더 추가 실패: " + ((r && r.error) || "응답없음")));
  } catch (e) { console.warn("[import] addSource failed", e); _toast("폴더 추가 실패: " + (e && e.message || e)); }
}

// QR 이미지 로드 (+ 공인IP면 외부연결 자동 ON — 기존 로직 유지).
async function _loadQr() {
  try {
    const r = await fetch("/api/mobile/qrcode-info", { cache: "no-store" });
    const j = await r.json();
    const img = _container && _container.querySelector(".iv-qr-img");
    if (img) img.src = j.qr_image_url || "/api/mobile/qrcode";
    if (j && typeof j.url === "string" && j.url.includes("?u=")) {
      try {
        const es = await apiClient.getExternalStatus();
        if (es && es.enabled === false) {
          const v = await apiClient.externalVerify();
          if (v && v.reachable) _toast("폰 전송을 위해 외부 연결을 켰어요");
        }
      } catch (_) {}
    }
  } catch (e) {
    const img = _container && _container.querySelector(".iv-qr-img");
    if (img) img.src = "/api/mobile/qrcode";
  }
}

// ── 화면 3종 ───────────────────────────────────────────────
function _renderChoose() {
  _container.innerHTML = `
    <div class="iv-root">
      <div class="iv-head">
        <h2 class="iv-h">＋ 추가</h2>
        <p class="iv-sub">사진·파일을 캐치박스로 — 원본 그대로, 복사 없이. 방법을 골라주세요.</p>
      </div>
      <div class="iv-choose">
        <button class="iv-opt" data-opt="phone" type="button">
          <span class="iv-opt-ico">📱</span>
          <span class="iv-opt-t">폰에서 가져오기</span>
          <span class="iv-opt-d">QR 스캔 · 앱·로그인 없이 원본 그대로</span>
        </button>
        <button class="iv-opt" data-opt="folder" type="button">
          <span class="iv-opt-ico">📁</span>
          <span class="iv-opt-t">내 컴퓨터 폴더 추가</span>
          <span class="iv-opt-d">PC·외장하드 폴더를 복사 없이 연결</span>
        </button>
        <button class="iv-opt" data-opt="drop" type="button">
          <span class="iv-opt-ico">🖱️</span>
          <span class="iv-opt-t">드래그 앤 드롭</span>
          <span class="iv-opt-d">사진·폴더를 끌어다 놓아 추가</span>
        </button>
      </div>
    </div>`;
  _container.querySelectorAll(".iv-opt").forEach(b => b.addEventListener("click", () => {
    const opt = b.dataset.opt;
    if (opt === "phone") _renderPhone();
    else if (opt === "folder") _pickFolder();
    else if (opt === "drop") _renderDrag();
  }));
}

function _renderPhone() {
  _container.innerHTML = `
    <div class="iv-root">
      <button class="iv-back" type="button">← 뒤로</button>
      <div class="iv-qrbox"><img class="iv-qr-img" alt="QR"></div>
      <div class="iv-head">
        <h2 class="iv-h">폰 사진을 PC로 가져오기</h2>
        <p class="iv-sub">같은 Wi-Fi에서 원본 그대로 빠르게 · 앱·로그인 없음</p>
      </div>
      <ol class="iv-steps">
        <li><span class="iv-step-n">1</span>폰에서 카메라를 열어주세요</li>
        <li><span class="iv-step-n">2</span>같은 Wi-Fi에서 위 QR 코드를 스캔하세요</li>
        <li><span class="iv-step-n">3</span>폰에서 가져올 사진을 선택하세요</li>
      </ol>
    </div>`;
  _container.querySelector(".iv-back").addEventListener("click", _renderChoose);
  _loadQr();
}

function _renderDrag() {
  _container.innerHTML = `
    <div class="iv-root">
      <button class="iv-back" type="button">← 뒤로</button>
      <div class="iv-dropbig">
        <span class="iv-dropbig-ico">📥</span>
        <div class="iv-dropbig-t">여기에 끌어다 놓으세요</div>
        <div class="iv-dropbig-d">사진·영상·문서 파일이나 폴더를<br>창 아무 곳에나 끌어다 놓으면 바로 추가돼요</div>
        <div class="iv-dropbig-ready">● 드롭 준비됨</div>
      </div>
    </div>`;
  _container.querySelector(".iv-back").addEventListener("click", _renderChoose);
}

export const importView = {
  async mount(container, state, params = {}) {
    _navActive("import");
    _container = container;
    if (params.mode === "phone") _renderPhone();
    else if (params.mode === "drop") _renderDrag();
    else _renderChoose();
    // 🔴 실제 드래그앤드롭(OS 경로)은 창 전체 pywebview(Python) 핸들러가 처리 — 여기 안내는 시각만.
  },
  unmount() { _container = null; },
};
