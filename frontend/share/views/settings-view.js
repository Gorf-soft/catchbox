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
let _extStatus = null;   // 외부공유 status 캐시 (포트포워딩 안내 값 채우기용)

// 📄 2026-06-19 오픈소스 고지 — 재배포(빌드)에 포함된 OSS. MIT/BSD/Apache=저작권 고지 필수,
//   ffmpeg/mpv/libheif=LGPL(소스 공개 의무)이라 출처 명시. rhwp(MIT, Edward Kim)는 출처 요청.
const _OSS_LIST = [
  ["화면 · 문서 도구", [
    ["highlight.js", "BSD-3-Clause", "© Ivan Sagalaev"],
    ["highlightjs-line-numbers.js", "MIT", "© Yauheni Pakala"],
    ["pdf-lib", "MIT", "© Andrew Dillon"],
    ["PDF.js", "Apache-2.0", "© Mozilla Foundation"],
    ["mammoth.js", "BSD-2-Clause", "© Michael Williamson"],
    ["SheetJS (xlsx)", "Apache-2.0", "© SheetJS LLC"],
    ["@rhwp/core", "MIT", "© Edward Kim · npm @rhwp/core"],
    ["Pretendard", "SIL OFL 1.1", "© Kil Hyung-jin"],
    ["justified-layout", "MIT", "© Flickr / SmugMug"],
  ]],
  ["코어", [
    ["FastAPI", "MIT", "© Sebastián Ramírez"],
    ["Starlette", "BSD-3-Clause", "© Encode OSS"],
    ["Uvicorn", "BSD-3-Clause", "© Encode OSS"],
    ["pywebview", "BSD-3-Clause", "© Roman Sirokov"],
    ["Pillow", "HPND (MIT-CMU)", "© Jeffrey A. Clark & contributors"],
    ["pillow-heif", "BSD-3-Clause", "© Alexander Piskun"],
    ["pystray", "LGPL-3.0", "© Moses Palmér"],
    ["qrcode", "BSD", "© Lincoln Loop"],
  ]],
  ["미디어 (LGPL · 소스 공개)", [
    ["FFmpeg", "LGPL-2.1+", "소스: ffmpeg.org"],
    ["mpv / libmpv", "LGPL-2.1+", "소스: mpv.io"],
    ["libheif", "LGPL-3.0", "소스: github.com/strukturag/libheif"],
  ]],
];

function _ossHtml() {
  return _OSS_LIST.map(([grp, items]) =>
    `<div class="cbx-oss-grp">${_esc(grp)}</div>` +
    items.map(([n, lic, who]) =>
      `<div class="cbx-oss-row"><span class="cbx-oss-n">${_esc(n)}</span>` +
      `<span class="cbx-oss-lic">${_esc(lic)}</span>` +
      `<span class="cbx-oss-who">${_esc(who)}</span></div>`).join("")
  ).join("") +
  `<p class="cbx-oss-foot">각 라이선스 전문은 해당 프로젝트 저장소에서 확인할 수 있습니다. ` +
  `LGPL 구성요소(FFmpeg·mpv·libheif)의 소스는 위 출처에서 받을 수 있습니다.</p>`;
}

// 정보 팝업 (오픈소스 / 약관 공용) — 스크롤 가능한 인앱 모달. 따로 페이지 X. 본문 요소 반환.
function _openInfoModal(title, bodyHtml) {
  document.getElementById("cbx-info-modal")?.remove();
  const ov = document.createElement("div");
  ov.className = "cbx-info-modal";
  ov.id = "cbx-info-modal";
  ov.innerHTML =
    `<div class="cbx-info-card" role="dialog" aria-modal="true">` +
    `<div class="cbx-info-bar"><span class="cbx-info-title">${_esc(title)}</span>` +
    `<button class="cbx-info-x" type="button" aria-label="닫기">✕</button></div>` +
    `<div class="cbx-info-body">${bodyHtml}</div></div>`;
  document.body.appendChild(ov);
  const close = () => { ov.remove(); document.removeEventListener("keydown", onKey); };
  const onKey = (e) => { if (e.key === "Escape") close(); };
  ov.querySelector(".cbx-info-x").addEventListener("click", close);
  ov.addEventListener("click", (e) => { if (e.target === ov) close(); });
  document.addEventListener("keydown", onKey);
  return ov.querySelector(".cbx-info-body");
}

// 약관/개인정보 = 설치파일과 동일 원본(installer/*.txt)을 /api/main/legal 로 받아 표시.
async function _openLegalModal(title, doc) {
  const body = _openInfoModal(title, `<div class="cbx-oss-foot">불러오는 중…</div>`);
  try {
    const r = await fetch(`/api/main/legal?doc=${encodeURIComponent(doc)}`, { cache: "no-store" });
    const j = await r.json();
    if (body) {
      body.innerHTML = (j && j.ok && j.text)
        ? `<pre class="cbx-legal">${_esc(j.text)}</pre>`
        : `<div class="cbx-oss-foot">문서를 불러올 수 없어요.</div>`;
    }
  } catch (_) {
    if (body) body.innerHTML = `<div class="cbx-oss-foot">문서를 불러올 수 없어요.</div>`;
  }
}

// 포트포워딩 안내 한 줄 (값 + 복사 버튼). sb-ext-* 스타일 재사용.
function _pfRow(label, val) {
  return `<div class="sb-ext-pfrow"><span class="sb-ext-pflab">${_esc(label)}</span>` +
    `<span class="sb-ext-pfval">${_esc(String(val))}</span>` +
    `<button class="sb-ext-pfcopy" type="button" data-v="${_esc(String(val))}" title="복사">⧉</button></div>`;
}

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
  try { _extStatus = await apiClient.getExternalStatus(); } catch (e) { _extStatus = null; }
  const extEnabled = !!(_extStatus && _extStatus.enabled);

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
        <h3 class="cbx-set-sec-title">🌐 외부 공유</h3>
        <label class="cbx-set-row cbx-set-toggle-row">
          <div class="cbx-set-main">
            <div class="cbx-set-label">외부 공유 사용</div>
            <div class="cbx-set-desc">${extEnabled
              ? "공개로 전환한 박스가 <b>인터넷에서</b> 열려요."
              : "꺼짐 — 인터넷 공개 안 됨. <b>같은 Wi-Fi</b> 가져오기·공유는 계속 작동해요."}</div>
          </div>
          <span class="cbx-switch"><input type="checkbox" id="set-extshare" ${extEnabled ? "checked" : ""}><span class="cbx-switch-sl"></span></span>
        </label>
        <div class="cbx-set-ext-guide" id="set-ext-guide" style="display:none; margin-top:10px; padding:12px 14px; border:1px solid rgba(128,128,128,.28); border-radius:10px;">
          <div class="cbx-set-desc" id="set-ext-intro" style="margin-bottom:8px"></div>
          <div class="sb-ext-pf" id="set-ext-pf"></div>
          <div class="cbx-set-desc" id="set-ext-msg" style="margin-top:8px"></div>
          <div class="cbx-set-acts" style="margin-top:10px"><button class="cbx-set-btn" id="set-ext-verify" type="button">다시 테스트</button></div>
        </div>
      </section>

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

      <section class="cbx-set-sec">
        <h3 class="cbx-set-sec-title">📄 약관 · 오픈소스</h3>
        <div class="cbx-set-row">
          <div class="cbx-set-main">
            <div class="cbx-set-label">서비스 이용약관</div>
            <div class="cbx-set-desc">캐치박스 이용 조건 안내</div>
          </div>
          <div class="cbx-set-acts"><button class="cbx-set-btn ghost" id="set-terms" type="button">보기</button></div>
        </div>
        <div class="cbx-set-row">
          <div class="cbx-set-main">
            <div class="cbx-set-label">개인정보처리방침</div>
            <div class="cbx-set-desc">개인정보 수집·이용 안내</div>
          </div>
          <div class="cbx-set-acts"><button class="cbx-set-btn ghost" id="set-privacy" type="button">보기</button></div>
        </div>
        <div class="cbx-set-row">
          <div class="cbx-set-main">
            <div class="cbx-set-label">오픈소스 라이선스</div>
            <div class="cbx-set-desc">캐치박스가 사용하는 오픈소스 고지</div>
          </div>
          <div class="cbx-set-acts"><button class="cbx-set-btn ghost" id="set-oss" type="button">보기</button></div>
        </div>
        <div class="cbx-set-row" style="border:0;padding-top:4px">
          <div class="cbx-set-desc" style="font-size:11.5px">© 2026 hanmacro · CatchBox</div>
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
  // 🌐 외부 공유 마스터 토글 + 연결 확인 (설정 메인 진입점)
  //   🔴 2026-06-13: 공인 IP(모뎀직결)면 포트포워딩 불가·불필요 → 안내 다르게(방화벽만, 연결 확인).
  const _isPriv = (ip) => /^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|127\.|169\.254\.)/.test(ip || "");
  const _fillGuide = () => {
    const pf = _c.querySelector("#set-ext-pf");
    const intro = _c.querySelector("#set-ext-intro");
    if (!pf) return;
    const ip = (_extStatus && _extStatus.local_ip) || "";
    const port = (_extStatus && _extStatus.local_port) || 8000;
    if (ip && !_isPriv(ip)) {
      // 공인 IP = 모뎀직결인데 테스트 실패 → 방화벽 의심(포트포워딩은 불필요)
      if (intro) intro.innerHTML = `이 PC는 <b>인터넷에 직접 연결</b>(공인 IP ${_esc(ip)})이라 포트포워딩은 필요 없어요. 외부에서 안 열렸다면 <b>Windows 방화벽</b>에서 캐치박스(포트 ${_esc(String(port))}) <b>인바운드 허용</b>을 확인한 뒤 <b>[다시 테스트]</b>를 누르세요. (설치본은 자동 허용)`;
      pf.innerHTML = "";
    } else {
      // 사설 IP = 공유기 뒤 → UPnP 또는 포트포워딩 안내
      if (intro) intro.innerHTML = `외부에서 아직 안 열려요. ① 공유기 <b>UPnP/IPv6</b>를 켜거나 ② <b>포트포워딩</b>(프로토콜 <b>TCP</b>)을 추가한 뒤 <b>[다시 테스트]</b>를 누르세요.`;
      pf.innerHTML = _pfRow("내부 IP", ip || "192.168.0.x") + _pfRow("내부 포트", port) + _pfRow("외부 포트", port);
      pf.querySelectorAll(".sb-ext-pfcopy").forEach(b => b.addEventListener("click", async () => {
        try { await navigator.clipboard.writeText(b.dataset.v); _toast("복사했어요 · " + b.dataset.v); } catch (_) {}
      }));
    }
  };
  const extToggle = _c.querySelector("#set-extshare");
  const extGuide = _c.querySelector("#set-ext-guide");
  const extMsg = _c.querySelector("#set-ext-msg");
  const extVerify = _c.querySelector("#set-ext-verify");

  // 🔴 2026-06-13 재설계: 토글 ON = 즉시 "연결 테스트"(진행+경과시간 표시).
  //   통과하면 ON 유지, 실패하면 OFF + 안내. (예전: ON 누르면 OFF로 되돌아가고 별도 [연결 확인]을 또 눌러야 함)
  let _extTimer = null;
  const _stopTimer = () => { if (_extTimer) { clearInterval(_extTimer); _extTimer = null; } };
  const _runTest = async () => {
    extToggle.disabled = true; if (extVerify) extVerify.disabled = true;
    const t0 = performance.now();
    const secs = () => Math.max(0, Math.round((performance.now() - t0) / 1000));
    if (extGuide) extGuide.style.display = "";
    const intro = _c.querySelector("#set-ext-intro");
    const pf = _c.querySelector("#set-ext-pf"); if (pf) pf.innerHTML = "";
    if (intro) intro.innerHTML = `🔄 실제로 외부에서 열리는지 <b>연결 테스트 중</b>이에요. 잠깐만 기다려 주세요…`;
    if (extMsg) extMsg.textContent = `테스트 중… ${secs()}초`;
    _stopTimer();
    _extTimer = setInterval(() => { if (extMsg) extMsg.textContent = `테스트 중… ${secs()}초`; }, 250);
    try {
      // 마스터 ON + 도달검증 + KV 등록. 공인 IP(모뎀직결)면 UPnP 탐지 스킵 → ~1초, 사설(UPnP)이면 더 걸림.
      const v = await apiClient.externalVerify();
      _stopTimer();
      if (v && v.reachable) { _toast(`외부 공유 켜짐 ✅ (${Math.max(1, secs())}초)`); _render(); return; }
      extToggle.checked = false; _fillGuide();
      if (extMsg) extMsg.textContent = (v && v.message) || `외부에서 아직 안 열려요 (${secs()}초). 아래를 확인한 뒤 다시 테스트하세요.`;
    } catch (e) {
      _stopTimer(); extToggle.checked = false; _fillGuide();
      if (extMsg) extMsg.textContent = "테스트 실패 — 잠시 후 다시 시도해 주세요.";
    } finally {
      _stopTimer(); extToggle.disabled = false; if (extVerify) extVerify.disabled = false;
    }
  };

  if (extToggle) extToggle.addEventListener("change", async () => {
    if (extToggle.checked) {
      await _runTest();   // 토글 ON = 연결 테스트 → 통과 시 ON 유지, 실패 시 OFF + 안내
    } else {
      // 끄기 — 전역 차단(공유박스·링크는 보존, 같은 Wi-Fi 는 계속 작동)
      extToggle.disabled = true;
      try { await apiClient.externalToggle(false); _toast("외부 공유 꺼짐"); if (extGuide) extGuide.style.display = "none"; }
      catch (e) { _toast("실패"); extToggle.checked = true; }
      extToggle.disabled = false;
    }
  });
  if (extVerify) extVerify.addEventListener("click", async () => {
    extToggle.checked = true;   // [다시 테스트] = 켜는 시도 재실행
    await _runTest();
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

  // 📄 약관 · 오픈소스 — 인앱 팝업 (따로 페이지 X)
  const terms = _c.querySelector("#set-terms");
  if (terms) terms.addEventListener("click", () => _openLegalModal("서비스 이용약관", "terms"));
  const privacy = _c.querySelector("#set-privacy");
  if (privacy) privacy.addEventListener("click", () => _openLegalModal("개인정보처리방침", "privacy"));
  const oss = _c.querySelector("#set-oss");
  if (oss) oss.addEventListener("click", () => _openInfoModal("오픈소스 라이선스", _ossHtml()));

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
