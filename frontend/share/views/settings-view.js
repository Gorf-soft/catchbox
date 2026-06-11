/**
 * views/settings-view.js — ⚙ 허브 설정 (칸5-S-2, 2026-06-04).
 *
 * tray-view 설정 중 _필요한 것만_ 새 허브에 맞춰 이식:
 *   📁 저장 경로 (받은파일함 / 채팅 · 변경·기본값)
 *   ⚙ 시스템 (Windows 자동 실행 / 🔔 알림)
 *   🎨 화면 (다크/라이트 — 팝오버에서 이관)
 *   🛠 지원 (로그 내보내기 / 공식 카페)
 *   ℹ️ 정보 (앱 버전 — 인스톨러 후 정비, 지금은 자리만)
 */

import { apiClient } from "../core/api-client.js";

let _c = null;

function _esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}
function _toast(m) { try { window.cbxToast && window.cbxToast(m); } catch (_) {} }
function _fmtBytes(n) {
  n = Number(n) || 0;
  if (n < 1024) return n + " B";
  if (n < 1024 * 1024) return (n / 1024).toFixed(0) + " KB";
  if (n < 1024 * 1024 * 1024) return (n / (1024 * 1024)).toFixed(1) + " MB";
  return (n / (1024 * 1024 * 1024)).toFixed(2) + " GB";
}

const CAFE_URL = "https://cafe.naver.com/catchbox";

async function _render() {
  if (!_c) return;
  // 데이터 로드 (저장경로 + config)
  let paths = {}, cfg = {};
  try { paths = await apiClient.getSavePaths(); } catch (e) {}
  try { const r = await apiClient.getAppConfig(); cfg = (r && r.config) || {}; } catch (e) {}

  const inboxPath = (paths.default && paths.default.effective) || "—";
  const chatPath = (paths.chat && paths.chat.effective) || "—";
  const inboxDefault = !!(paths.default && paths.default.is_default);
  const chatDefault = !!(paths.chat && paths.chat.is_default);
  const autostart = !!cfg.autostart_enabled;
  const notify = cfg.notifications_enabled !== false;   // 기본 ON. 🔴 트레이 메뉴와 _같은 키_
                                                        //   (옛 chat_notify_enabled=유령키 → 트레이 미동기화 버그). /api/config 가 트레이 자동 갱신.
  const theme = (document.body.dataset.hubTheme === "light") ? "light" : "dark";

  _c.innerHTML = `
    <div class="cbx-set-view">
      <div class="cbx-set-head"><h2 class="cbx-set-title">⚙ 설정</h2></div>

      <section class="cbx-set-sec">
        <h3 class="cbx-set-sec-title">📁 저장 경로</h3>
        <div class="cbx-set-row">
          <div class="cbx-set-main">
            <div class="cbx-set-label">받은파일함</div>
            <div class="cbx-set-desc">폰 ‘보내기’ · 게스트 올리기 파일이 저장돼요.</div>
            <div class="cbx-set-path" id="set-path-default">${_esc(inboxPath)}</div>
          </div>
          <div class="cbx-set-acts">
            <button class="cbx-set-btn" data-pick="default" type="button">변경</button>
            <button class="cbx-set-btn ghost" data-reset="default" type="button" ${inboxDefault ? "style='display:none'" : ""}>기본값</button>
          </div>
        </div>
        <div class="cbx-set-row">
          <div class="cbx-set-main">
            <div class="cbx-set-label">채팅</div>
            <div class="cbx-set-desc">채팅으로 주고받은 파일이 저장돼요.</div>
            <div class="cbx-set-path" id="set-path-chat">${_esc(chatPath)}</div>
          </div>
          <div class="cbx-set-acts">
            <button class="cbx-set-btn" data-pick="chat" type="button">변경</button>
            <button class="cbx-set-btn ghost" data-reset="chat" type="button" ${chatDefault ? "style='display:none'" : ""}>기본값</button>
          </div>
        </div>
      </section>

      <section class="cbx-set-sec">
        <h3 class="cbx-set-sec-title">⚙ 시스템</h3>
        <label class="cbx-set-row cbx-set-toggle-row">
          <div class="cbx-set-main">
            <div class="cbx-set-label">Windows 시작 시 자동 실행</div>
            <div class="cbx-set-desc">PC 켤 때 캐치박스가 자동으로 트레이에 상주해요.</div>
          </div>
          <span class="cbx-switch"><input type="checkbox" id="set-autostart" ${autostart ? "checked" : ""}><span class="cbx-switch-sl"></span></span>
        </label>
        <label class="cbx-set-row cbx-set-toggle-row">
          <div class="cbx-set-main">
            <div class="cbx-set-label">🔔 채팅 도착 알림</div>
            <div class="cbx-set-desc">채팅·파일이 도착하면 작업표시줄이 깜빡여요. (창을 가로채지 않아요)</div>
          </div>
          <span class="cbx-switch"><input type="checkbox" id="set-notify" ${notify ? "checked" : ""}><span class="cbx-switch-sl"></span></span>
        </label>
      </section>

      <section class="cbx-set-sec">
        <h3 class="cbx-set-sec-title">🎨 화면</h3>
        <div class="cbx-set-row">
          <div class="cbx-set-main">
            <div class="cbx-set-label">테마</div>
            <div class="cbx-set-desc">다크 / 라이트 모드</div>
          </div>
          <div class="cbx-set-acts">
            <button class="cbx-set-seg ${theme === "dark" ? "is-on" : ""}" data-theme="dark" type="button">🌙 다크</button>
            <button class="cbx-set-seg ${theme === "light" ? "is-on" : ""}" data-theme="light" type="button">☀️ 라이트</button>
          </div>
        </div>
      </section>

      <section class="cbx-set-sec">
        <h3 class="cbx-set-sec-title">🛠 지원</h3>
        <div class="cbx-set-row">
          <div class="cbx-set-main">
            <div class="cbx-set-label">로그 내보내기</div>
            <div class="cbx-set-desc">문제가 생겼을 때 로그를 묶어 내보내요. 개발자에게 전달해 주세요.</div>
          </div>
          <div class="cbx-set-acts"><button class="cbx-set-btn ghost" id="set-export-logs" type="button">📦 내보내기</button></div>
        </div>
        <div class="cbx-set-row">
          <div class="cbx-set-main">
            <div class="cbx-set-label">📢 공식 카페</div>
            <div class="cbx-set-desc">사용법·문의·업데이트 소식</div>
          </div>
          <div class="cbx-set-acts"><button class="cbx-set-btn ghost" id="set-cafe" type="button">🚀 방문</button></div>
        </div>
      </section>

      <section class="cbx-set-sec">
        <h3 class="cbx-set-sec-title">🗂 캐시</h3>
        <div class="cbx-set-row">
          <div class="cbx-set-main">
            <div class="cbx-set-label">미리보기·썸네일 캐시</div>
            <div class="cbx-set-desc">영상 미리보기·썸네일을 저장해 빠르게 보여줘요. 비워도 <b>원본은 안전</b>하고, 볼 때 다시 만들어져요.</div>
            <div class="cbx-set-path" id="set-cache-size">계산 중…</div>
          </div>
          <div class="cbx-set-acts">
            <button class="cbx-set-btn" id="set-cache-clear" type="button">캐시 비우기</button>
          </div>
        </div>
      </section>

      <section class="cbx-set-sec">
        <h3 class="cbx-set-sec-title">ℹ️ 정보 · 업데이트</h3>
        <div class="cbx-set-row">
          <div class="cbx-set-main">
            <div class="cbx-set-label">앱 버전 <span id="set-cur-ver">v1.0.0</span></div>
            <div class="cbx-set-desc">GitHub 최신 릴리즈와 대조해 새 버전이 있으면 바로 설치할 수 있어요.</div>
            <div class="cbx-set-path" id="set-update-status" style="display:none"></div>
          </div>
          <div class="cbx-set-acts">
            <button class="cbx-set-btn ghost" id="set-check-update" type="button">업데이트 확인</button>
            <button class="cbx-set-btn" id="set-do-update" type="button" style="display:none">지금 설치</button>
          </div>
        </div>
      </section>
    </div>`;
  _bind();
}

function _bind() {
  // 저장경로 변경(폴더 선택 대화상자)
  _c.querySelectorAll("[data-pick]").forEach(b => b.addEventListener("click", async () => {
    const kind = b.dataset.pick;
    b.disabled = true;
    try {
      const r = await apiClient.pickSavePath(kind);
      if (r && r.ok) { _toast("저장 경로를 바꿨어요"); _render(); return; }
      if (r && r.cancelled) { b.disabled = false; return; }
      _toast((r && r.error) || "변경 실패"); b.disabled = false;
    } catch (e) { _toast("변경 실패"); b.disabled = false; }
  }));
  // 저장경로 기본값
  _c.querySelectorAll("[data-reset]").forEach(b => b.addEventListener("click", async () => {
    try { const r = await apiClient.resetSavePath(b.dataset.reset);
      _toast(r && r.ok ? "기본값으로 되돌렸어요" : "실패"); _render();
    } catch (e) { _toast("실패"); }
  }));
  // 자동 실행
  const auto = _c.querySelector("#set-autostart");
  if (auto) auto.addEventListener("change", async () => {
    try { const r = await apiClient.setAutostart(auto.checked);
      _toast((r && r.success) ? (auto.checked ? "자동 실행 켜짐" : "자동 실행 꺼짐") : "실패");
    } catch (e) { _toast("실패"); auto.checked = !auto.checked; }
  });
  // 알림
  const notify = _c.querySelector("#set-notify");
  if (notify) notify.addEventListener("change", async () => {
    try { await apiClient.setAppConfig({ notifications_enabled: notify.checked });
      _toast(notify.checked ? "알림 켜짐" : "알림 꺼짐");
    } catch (e) { _toast("실패"); notify.checked = !notify.checked; }
  });
  // 테마
  _c.querySelectorAll("[data-theme]").forEach(b => b.addEventListener("click", () => {
    const t = b.dataset.theme;
    try { window.cbxApplyTheme && window.cbxApplyTheme(t); } catch (e) {}
    _c.querySelectorAll("[data-theme]").forEach(o => o.classList.toggle("is-on", o.dataset.theme === t));
  }));
  // 로그 내보내기
  const elog = _c.querySelector("#set-export-logs");
  if (elog) elog.addEventListener("click", async () => {
    elog.disabled = true; elog.textContent = "내보내는 중…";
    try {
      const r = await apiClient.exportLogs();
      if (r && (r.ok || r.success) && r.path) {
        // 내보낸 파일 위치를 탐색기로 열어줌 (사용자가 바로 찾도록).
        const folder = String(r.path).replace(/[\\/][^\\/]*$/, "");
        try { apiClient.openFolder && await apiClient.openFolder(folder); } catch (_) {}
        _toast("로그를 내보냈어요 — 폴더를 열었어요");
      } else {
        _toast("내보내기 실패");
      }
    } catch (e) { _toast("내보내기 실패"); }
    elog.disabled = false; elog.textContent = "📦 내보내기";
  });
  // 공식 카페
  const cafe = _c.querySelector("#set-cafe");
  if (cafe) cafe.addEventListener("click", () => { try { window.open(CAFE_URL, "_blank"); } catch (e) {} });

  // 업데이트 확인 — GitHub 최신 릴리즈 대조 (/api/check-update → /api/do-update)
  const chk = _c.querySelector("#set-check-update");
  const doBtn = _c.querySelector("#set-do-update");
  const upStatus = _c.querySelector("#set-update-status");
  const curVer = _c.querySelector("#set-cur-ver");
  let _updateUrl = "";
  if (chk) chk.addEventListener("click", async () => {
    chk.disabled = true; chk.textContent = "확인 중…";
    if (upStatus) upStatus.style.display = "none";
    if (doBtn) doBtn.style.display = "none";
    try {
      const r = await apiClient.checkUpdate();
      if (curVer && r && r.current_version) curVer.textContent = r.current_version;
      if (!r || r.success === false) {
        if (upStatus) { upStatus.style.display = ""; upStatus.style.color = ""; upStatus.textContent = "확인 실패 — 잠시 후 다시 시도해 주세요"; }
      } else if (r.update_available && r.download_url) {
        _updateUrl = r.download_url;
        if (upStatus) { upStatus.style.display = ""; upStatus.style.color = "var(--accent, #FF8A65)"; upStatus.textContent = `🎉 새 버전 ${r.latest_version} 이 나왔어요 (현재 ${r.current_version})`; }
        if (doBtn) doBtn.style.display = "";
      } else {
        if (upStatus) { upStatus.style.display = ""; upStatus.style.color = ""; upStatus.textContent = `✓ 최신 버전이에요 (${r.current_version || "v1.0.0"})`; }
      }
    } catch (e) { if (upStatus) { upStatus.style.display = ""; upStatus.textContent = "확인 실패"; } }
    chk.disabled = false; chk.textContent = "업데이트 확인";
  });
  if (doBtn) doBtn.addEventListener("click", async () => {
    if (!_updateUrl) return;
    doBtn.disabled = true; doBtn.textContent = "다운로드 중…";
    try {
      const r = await apiClient.doUpdate(_updateUrl);
      if (r && r.success) { _toast("설치 프로그램을 실행했어요 — 곧 자동으로 업데이트됩니다"); doBtn.textContent = "설치 시작됨"; }
      else { _toast((r && r.error) || "업데이트 실패"); doBtn.disabled = false; doBtn.textContent = "지금 설치"; }
    } catch (e) { _toast("업데이트 실패"); doBtn.disabled = false; doBtn.textContent = "지금 설치"; }
  });

  // 캐시 용량 조회 + 비우기
  const sizeEl = _c.querySelector("#set-cache-size");
  const loadCacheSize = async () => {
    if (!sizeEl) return;
    try { const r = await apiClient.getCacheInfo(); sizeEl.textContent = (r && r.ok) ? _fmtBytes(r.bytes) : "—"; }
    catch (e) { sizeEl.textContent = "—"; }
  };
  loadCacheSize();
  const clr = _c.querySelector("#set-cache-clear");
  if (clr) clr.addEventListener("click", async () => {
    clr.disabled = true; clr.textContent = "비우는 중…";
    try {
      const r = await apiClient.clearCache();
      if (r && r.ok) { _toast(`캐시를 비웠어요 — ${_fmtBytes(r.freed)} 확보`); await loadCacheSize(); }
      else _toast("실패");
    } catch (e) { _toast("실패"); }
    clr.disabled = false; clr.textContent = "캐시 비우기";
  });
}

export const settingsView = {
  mount(container) { _c = container; _render(); },
  unmount() { if (_c) { _c.innerHTML = ""; _c = null; } },
};
