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

// 추가 후 사진(촬영일)으로 이동 — '최근' 메뉴 제거(2026-06-10).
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

export const importView = {
  async mount(container, state, params = {}) {
    _navActive("import");
    // 🔵 2026-06-19 ＋추가 = 폰QR / 폴더열기 / 드래그앤드롭 _3옵션 동등 카드_ (PC 사용자도 폴더·드롭 즉시 인지).
    container.innerHTML = `
      <div class="iv-root">
        <div class="iv-head">
          <h2 class="iv-h">＋ 추가</h2>
          <p class="iv-sub">사진·파일을 캐치박스로 — 원본 그대로, 복사 없이. 원하는 방법을 고르세요.</p>
        </div>
        <div class="iv-cards">
          <section class="iv-card iv-card-phone">
            <div class="iv-card-h"><span class="iv-card-ico">📱</span><span class="iv-card-t">폰에서 가져오기</span></div>
            <div class="iv-qrbox"><img class="iv-qr-img" alt="QR"></div>
            <p class="iv-card-d">같은 Wi-Fi에서 폰 카메라로 QR 스캔<br>앱·로그인 없이 원본 그대로 빠르게</p>
          </section>
          <section class="iv-card iv-card-folder" role="button" tabindex="0" aria-label="폴더·외장하드 열기">
            <div class="iv-card-h"><span class="iv-card-ico">📁</span><span class="iv-card-t">폴더·외장하드 열기</span></div>
            <div class="iv-card-cta">클릭해서 폴더 선택</div>
            <p class="iv-card-d">PC·외장하드·노트북 사진을<br>복사 없이 그 자리에서 바로 감상</p>
          </section>
          <section class="iv-card iv-card-drop">
            <div class="iv-card-h"><span class="iv-card-ico">🖱️</span><span class="iv-card-t">드래그 앤 드롭</span></div>
            <div class="iv-card-dropzone">파일을 여기로 끌어다 놓기</div>
            <p class="iv-card-d">창 아무 곳에나 끌어다 놓으면<br>바로 캐치박스에 들어와요</p>
          </section>
        </div>
      </div>`;

    // QR 이미지만 로드 — raw IP/URL 텍스트·복사 버튼 없음(선택지 없이 QR 스캔만 유도).
    (async () => {
      try {
        const r = await fetch("/api/mobile/qrcode-info", { cache: "no-store" });
        const j = await r.json();
        const img = container.querySelector(".iv-qr-img");
        if (img) img.src = j.qr_image_url || "/api/mobile/qrcode";
        // 🔴 2026-06-13: 공인 IP(모뎀직결)면 QR URL에 ?u=토큰이 붙음 → 외부 가져오기엔 외부공유 ON 필요.
        //   OFF면 폰이 QR 찍어도 튕기므로 자동으로 켜준다. 공인 IP라 안전(토큰게이트+공개박스0,
        //   포트는 설치 시점부터 이미 열림). 사설/CGNAT는 ?u= 없음 → 같은 Wi-Fi로 되므로 자동켜기 안 함.
        if (j && typeof j.url === "string" && j.url.includes("?u=")) {
          try {
            const es = await apiClient.getExternalStatus();
            if (es && es.enabled === false) {
              const v = await apiClient.externalVerify();   // 공인IP면 ~1초
              if (v && v.reachable) _toast("폰 전송을 위해 외부 연결을 켰어요");
            }
          } catch (_) {}
        }
      } catch (e) {
        const img = container.querySelector(".iv-qr-img");
        if (img) img.src = "/api/mobile/qrcode";
      }
    })();

    const folderCard = container.querySelector(".iv-card-folder");
    if (folderCard) {
      folderCard.addEventListener("click", _pickFolder);
      folderCard.addEventListener("keydown", (e) => {
        if (e.key === "Enter" || e.key === " ") { e.preventDefault(); _pickFolder(); }
      });
    }
    // 🔴 드래그앤드롭은 _창 전체_ 에서 pywebview(Python)가 실제 OS 경로로 처리(path-only).
    //   여기 브라우저 File 기반 드롭은 경로를 못 얻어 폐기 — local-shell 오버레이 + main.py 핸들러.
  },
  unmount() {},
};
