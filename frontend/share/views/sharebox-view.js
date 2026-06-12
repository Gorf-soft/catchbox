/**
 * views/sharebox-view.js — 🔗 공유박스 메뉴 (만들어진 박스 목록). 2026-06-02 (칸3).
 *
 * 담기로 만든 박스들을 카드로 관리: 표지·이름·항목수 + 이름변경/삭제.
 *   (담는 곳은 둘러보는 화면들. 여기는 _결과물 관리_.)
 *   공유 링크·QR·게스트 보기 = 칸4(LAN)·칸5(외부 CF) 에서 연결.
 */

import { apiClient } from "../core/api-client.js";

let _container = null;
// 🔴 2026-06-11 개편: 구글 포토식 4탭 (공개여부로 분리). 기본 = all(모두).
//   all=전부 / mine=비공개 manual / auto=자동 하이라이트 / pub=공개(외부) 전환된 것.
let _tab = "all";
// 🔴 2026-06-13: 외부 공유 마스터 상태. OFF면 공개 박스도 인터넷에서 안 열림(미들웨어가 /expired 차단)
//   → 배지를 "🌐 공개"가 아니라 "⏸ 공유꺼짐"으로 표기. 로드 실패 시 기본 true(공개 박스를 오인 표기 안 함).
let _extEnabled = true;

function _esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}
function _fmtDate(epoch) {
  if (!epoch) return "";
  try {
    const d = new Date(epoch * 1000);
    return `${d.getMonth() + 1}월 ${d.getDate()}일`;
  } catch (_) { return ""; }
}
function _toast(msg) {
  let t = document.getElementById("cbx-toast");
  if (!t) { t = document.createElement("div"); t.id = "cbx-toast"; document.body.appendChild(t); }
  t.textContent = msg;
  t.classList.add("show");
  clearTimeout(t._timer);
  t._timer = setTimeout(() => t.classList.remove("show"), 1600);
}

// 🔴 2026-06-11 #4: 사진 메뉴의 _가상_ 하이라이트(getHighlights/getMemories)도 공유박스에 모음.
//   하이라이트는 클릭 전엔 실제 share 가 없어(클릭 시 /highlight-share 로 생성) listShares 에 안 잡힘.
//   → 여기서 가상 스토리를 직접 불러와 '하이라이트' 탭에 표시. 클릭=사진 메뉴와 _똑같이_ materialize→새창.
// 공개/비공개/공유꺼짐 배지. 공개인데 마스터 OFF면 "⏸ 공유꺼짐"(눌러서 다시 켜기).
function _visBadgeHtml(pub) {
  if (pub && !_extEnabled) {
    return `<button class="sb-vis-toggle is-off" type="button" data-vis data-extoff="1"
      title="외부 공유가 전체 꺼져 있어요 — 눌러서 다시 켜기">⏸ 공유꺼짐</button>`;
  }
  return `<button class="sb-vis-toggle ${pub ? "is-pub" : "is-priv"}" type="button" data-vis
    title="${pub ? "공개 중 — 눌러서 비공개로" : "비공개 — 눌러서 외부 공개로"}">${pub ? "🌐 공개" : "🔒 비공개"}</button>`;
}
function _shareCardHtml(s) {
  const pub = !!s.isPublic;
  // 🔑=비밀번호, 📤=업로드 허용 (비공개/공개는 아래 클릭 배지가 표시).
  const extra = `${s.count}개${s.hasPassword ? " · 🔑" : ""}${s.allowUpload ? " · 📤" : ""}`;
  return `
    <div class="sb-card${pub ? " is-public" : ""}" data-kind="share" data-id="${s.id}" data-key="${_esc(s.key)}" data-name="${_esc(s.name)}"
         data-pub="${pub ? 1 : 0}" data-haspw="${s.hasPassword ? 1 : 0}" data-upload="${s.allowUpload ? 1 : 0}">
      <button class="sb-cover" type="button" aria-label="${_esc(s.name)} 열기">
        ${s.coverUrl ? `<img src="${_esc(s.coverUrl)}" alt="" loading="lazy">` : `<span class="sb-ph">📦</span>`}
      </button>
      ${_visBadgeHtml(pub)}
      <div class="sb-cardfoot">
        <div class="sb-cardinfo">
          <div class="sb-name">${_esc(s.name)}</div>
          <div class="sb-meta">${extra}</div>
        </div>
        <button class="sb-menu-btn" type="button" aria-label="더보기">⋮</button>
      </div>
    </div>`;
}
function _hlCardHtml(c) {
  const cover = c.coverId != null ? `/api/main/thumb?id=${c.coverId}&size=preview` : "";
  // data-id/key 는 아직 없음(클릭/메뉴 시 materialize 로 채움). 항목 id 는 data-ids 에 보관.
  return `
    <div class="sb-card sb-card-hl" data-kind="hl" data-pub="0" data-story="${_esc(c.storyId)}" data-name="${_esc(c.name)}"
         data-ids="${_esc(JSON.stringify(c.ids || []))}">
      <button class="sb-cover" type="button" aria-label="${_esc(c.name)} 열기">
        ${cover ? `<img src="${cover}" alt="" loading="lazy" onerror="this.style.opacity=0">` : `<span class="sb-ph">✨</span>`}
      </button>
      <button class="sb-vis-toggle is-priv" type="button" data-vis title="비공개 — 눌러서 외부 공개로">🔒 비공개</button>
      <div class="sb-cardfoot">
        <div class="sb-cardinfo">
          <div class="sb-name">${_esc(c.name)}</div>
          <div class="sb-meta">✨ 하이라이트 ${c.count}장</div>
        </div>
        <button class="sb-menu-btn" type="button" aria-label="더보기">⋮</button>
      </div>
    </div>`;
}

// 사진 메뉴와 _똑같은_ 하이라이트를 받음: 촬영일(view=taken) 월별 스토리 + 회상 카드.
//   apiClient.getHighlights()는 stale _filter(삭제함 등 갔다오면 trash) 의존 → 명시 파라미터로 직접 fetch.
async function _fetchStories() {
  const stories = [];
  try {
    const r = await fetch("/api/main/highlights?type=media&view=taken", { cache: "no-store" });
    const j = await r.json();
    (j.groups || []).forEach(g => (g.stories || []).forEach(s => stories.push(s)));
  } catch (_) {}
  try {
    const r = await fetch("/api/main/memories", { cache: "no-store" });
    const j = await r.json();
    (j.cards || []).forEach(c => stories.push(c));
  } catch (_) {}
  return stories;
}

async function _render() {
  if (!_container) return;
  if (_tab === "auto") _tab = "all";   // 하이라이트 탭 폐기 → 잔존 상태 정리
  // 🔴 2026-06-13: 하이라이트 탭/카드 제거 — 공유박스는 _실제 공유박스(수동)_ 만.
  //   하이라이트(자동·GPS 부정확)는 _사진 메뉴_ 에서 보고, 공유는 거기서 박스로 담은 뒤 여기서.
  let shareCards = [];
  try {
    const sd = await Promise.resolve(apiClient.listShares?.()).catch(() => ({ shares: [] }));
    shareCards = (((sd && sd.shares) || []).filter(s => !s.isAuto))
      .map(s => ({ ...s, isPublic: !!s.isPublic }));
  } catch (e) { console.warn("[sharebox] load failed", e); }

  // 외부 공유 마스터 상태 — OFF면 공개 박스 배지를 "공유꺼짐"으로 표기.
  try { const es = await apiClient.getExternalStatus(); _extEnabled = !(es && es.enabled === false); }
  catch (_) { _extEnabled = true; }

  const lists = {
    all:  shareCards.map(s => ["share", s]),
    mine: shareCards.filter(s => !s.isPublic).map(s => ["share", s]),
    pub:  shareCards.filter(s => s.isPublic).map(s => ["share", s]),
  };
  const cnt = k => (lists[k] || []).length;
  const list = lists[_tab] || lists.all;
  const cards = list.map(([, c]) => _shareCardHtml(c)).join("");

  const emptyMsg = {
    pub: "외부 공개된 박스가 없어요.<br>박스 표지의 <b>🔒 비공개</b> 배지를 눌러 공개로 전환하세요.",
  }[_tab] || "공유박스가 아직 없어요.<br>사진이나 파일에서 <b>＋담기</b>로 만들어보세요.";

  _container.innerHTML = `
    <div class="sb-view">
      <div class="sb-head"><h2 class="sb-title">🔗 공유박스</h2></div>
      <div class="sb-tabs">
        <button class="sb-tab${_tab === "all" ? " on" : ""}" data-tab="all" type="button">모두 ${cnt("all")}</button>
        <button class="sb-tab${_tab === "mine" ? " on" : ""}" data-tab="mine" type="button">내 박스 ${cnt("mine")}</button>
        <button class="sb-tab${_tab === "pub" ? " on" : ""}" data-tab="pub" type="button">🌐 공유박스 ${cnt("pub")}</button>
      </div>
      <div class="sb-grid">${cards || `<div class="sb-empty">${emptyMsg}</div>`}</div>
    </div>`;
  _bind();
  _container.querySelectorAll(".sb-tab").forEach(b =>
    b.addEventListener("click", () => { _tab = b.dataset.tab; _render(); }));
}

function _openQr(key, name, opts) {
  opts = opts || {};
  const published = !!opts.published;
  const sid = opts.id;                  // 박스 id 있으면 옵션 2개(비번·올리기) 인라인
  const hasPw0 = !!opts.hasPassword;
  const up0 = !!opts.allowUpload;
  document.getElementById("cbx-confirm-modal")?.remove();
  const m = document.createElement("div");
  m.id = "cbx-confirm-modal";
  m.innerHTML =
    `<div class="cbx-sm-card">` +
      `<div class="cbx-sm-title">${published ? "🌐 공개됐어요" : _esc(name || "공유박스")}</div>` +
      `<div class="cbx-sm-sub sb-qr-sub">${published ? `“${_esc(name || "공유박스")}” — 폰 카메라로 스캔하거나 링크를 전달하세요` : "폰 카메라로 스캔하거나 링크를 전달하세요"}</div>` +
      `<div class="sb-qrbox"><img src="/api/main/share/qr?key=${encodeURIComponent(key)}" alt="QR"></div>` +
      `<div class="sb-qr-url">불러오는 중…</div>` +
      (sid ?
        `<div class="sb-qr-opts" style="text-align:left; margin-top:6px; padding-top:12px; border-top:1px solid rgba(128,128,128,.22); display:flex; flex-direction:column; gap:9px;">` +
          `<label style="display:flex; align-items:center; gap:8px; font-size:13px; cursor:pointer;"><input type="checkbox" class="sb-qr-upload" ${up0 ? "checked" : ""}> 📤 게스트가 사진·파일 올리기 허용</label>` +
          `<label style="display:flex; align-items:center; gap:8px; font-size:13px; cursor:pointer;"><input type="checkbox" class="sb-qr-pwon" ${hasPw0 ? "checked" : ""}> 🔒 비밀번호 보호</label>` +
          `<input class="sb-qr-pw sb-set-pw" type="text" inputmode="text" autocomplete="off" maxlength="8" placeholder="4~8자리 영문/숫자 · Enter 로 저장" style="${hasPw0 ? "" : "display:none"}">` +
          `<div class="sb-qr-opt-msg" style="font-size:12px; min-height:14px; color:var(--rail-sub);"></div>` +
        `</div>`
      : "") +
      `<div class="cbx-sm-acts">` +
        `<button class="cbx-sm-cancel sb-qr-close" type="button">닫기</button>` +
        `<button class="cbx-sm-ok sb-qr-copy" type="button">링크 복사</button>` +
      `</div>` +
    `</div>`;
  document.body.appendChild(m);
  const close = () => { m.remove(); document.removeEventListener("keydown", onKey, true); };
  function onKey(e) { if (e.key === "Escape") close(); }
  document.addEventListener("keydown", onKey, true);
  m.addEventListener("click", (e) => { if (e.target === m) close(); });
  m.querySelector(".sb-qr-close").addEventListener("click", close);
  let _url = "";
  apiClient.getShareLink(key).then(r => {
    _url = (r && r.url) || "";
    const u = m.querySelector(".sb-qr-url"); if (u) u.textContent = _url;
    const sub = m.querySelector(".sb-qr-sub");
    if (sub && r) sub.textContent = r.is_public
      ? "🌐 외부 인터넷 어디서나 폰 카메라로 스캔하거나 링크를 전달하세요"
      : "📶 같은 Wi-Fi 에서 폰 카메라로 스캔하거나 링크를 전달하세요";
  }).catch(() => {});
  m.querySelector(".sb-qr-copy").addEventListener("click", async () => {
    if (!_url) { _toast("주소를 불러오는 중…"); return; }
    try { await navigator.clipboard.writeText(_url); _toast("링크를 복사했어요"); }
    catch (e) { _toast("복사 실패"); }
  });
  // 🔴 2026-06-13: 공개됐어요 팝업에 옵션 2개 인라인 — 즉시 저장(로컬 정책, KV 쓰기 0).
  if (sid) {
    const up = m.querySelector(".sb-qr-upload");
    const pwon = m.querySelector(".sb-qr-pwon");
    const pwin = m.querySelector(".sb-qr-pw");
    const omsg = m.querySelector(".sb-qr-opt-msg");
    const _setMsg = (t, err) => { if (omsg) { omsg.textContent = t; omsg.style.color = err ? "#ff6b6b" : "var(--rail-sub)"; } };
    const _save = async (o, okMsg) => {
      try {
        const r = await apiClient.setShareOptions(sid, o);
        if (r && r.ok) { _setMsg(okMsg || "저장됐어요"); _render(); return true; }
        _setMsg((r && r.message) || "저장 실패", true);
      } catch (_) { _setMsg("저장 실패", true); }
      return false;
    };
    if (up) up.addEventListener("change", () => _save({ allow_upload: up.checked }, up.checked ? "📤 올리기 허용됨" : "올리기 꺼짐"));
    if (pwon) pwon.addEventListener("change", async () => {
      if (pwon.checked) { pwin.style.display = ""; pwin.focus(); }
      else { pwin.style.display = "none"; pwin.value = ""; await _save({ password: "" }, "비밀번호 해제됨"); }
    });
    if (pwin) {
      const savePw = async () => {
        const v = (pwin.value || "").trim();
        if (!v) return;
        if (!/^[A-Za-z0-9]{4,8}$/.test(v)) { _setMsg("비밀번호는 4~8자리 영문/숫자", true); return; }
        if (await _save({ password: v }, "🔒 비밀번호 저장됨")) pwin.blur();
      };
      pwin.addEventListener("keydown", (e) => { if (e.key === "Enter") { e.preventDefault(); savePw(); } });
      pwin.addEventListener("blur", savePw);
    }
  }
}

// 간단 안내 (CGNAT 등 포트포워딩으로도 안 되는 경우).
function _openVisSimple(info) {
  document.getElementById("cbx-confirm-modal")?.remove();
  const m = document.createElement("div");
  m.id = "cbx-confirm-modal";
  m.innerHTML =
    `<div class="cbx-sm-card">` +
      `<div class="cbx-sm-title">${info.icon} ${_esc(info.title)}</div>` +
      `<div class="cbx-sm-sub" style="white-space:pre-line">${_esc(info.body)}</div>` +
      `<div class="cbx-sm-acts"><button class="cbx-sm-ok sb-vis-close" type="button">확인</button></div>` +
    `</div>`;
  document.body.appendChild(m);
  const close = () => { m.remove(); document.removeEventListener("keydown", onKey, true); };
  function onKey(e) { if (e.key === "Escape") close(); }
  document.addEventListener("keydown", onKey, true);
  m.addEventListener("click", (e) => { if (e.target === m) close(); });
  m.querySelector(".sb-vis-close")?.addEventListener("click", close);
}

// ⏸ 공유꺼짐 배지 클릭 → 외부 공유 전체를 다시 켜기(연결 테스트). 통과하면 모든 공개 박스가 열림.
function _actReenableExternal(name) {
  document.getElementById("cbx-confirm-modal")?.remove();
  const m = document.createElement("div");
  m.id = "cbx-confirm-modal";
  m.innerHTML =
    `<div class="cbx-sm-card">` +
      `<div class="cbx-sm-title">🌐 외부 공유가 꺼져 있어요</div>` +
      `<div class="cbx-sm-sub">“${_esc(name || "이 박스")}”는 <b>공개</b>로 설정돼 있지만, 외부 공유가 <b>전체 꺼짐</b> 상태라 인터넷에서 안 열려요.<br>다시 켤까요? (모든 공개 박스가 인터넷에서 열립니다)</div>` +
      `<div class="sb-reext-msg" style="font-size:12px;min-height:14px;margin-top:8px;color:var(--rail-sub)"></div>` +
      `<div class="cbx-sm-acts">` +
        `<button class="cbx-sm-cancel sb-reext-close" type="button">닫기</button>` +
        `<button class="cbx-sm-ok sb-reext-on" type="button">외부 공유 켜기</button>` +
      `</div>` +
    `</div>`;
  document.body.appendChild(m);
  const close = () => { m.remove(); document.removeEventListener("keydown", onKey, true); };
  function onKey(e) { if (e.key === "Escape") close(); }
  document.addEventListener("keydown", onKey, true);
  m.addEventListener("click", (e) => { if (e.target === m) close(); });
  m.querySelector(".sb-reext-close")?.addEventListener("click", close);
  const onBtn = m.querySelector(".sb-reext-on");
  const msg = m.querySelector(".sb-reext-msg");
  onBtn?.addEventListener("click", async () => {
    onBtn.disabled = true;
    const t0 = performance.now();
    const secs = () => Math.max(0, Math.round((performance.now() - t0) / 1000));
    if (msg) msg.textContent = `외부 연결 테스트 중… ${secs()}초`;
    const tmr = setInterval(() => { if (msg) msg.textContent = `외부 연결 테스트 중… ${secs()}초`; }, 250);
    try {
      const v = await apiClient.externalVerify();   // 마스터 ON + 도달검증 + KV 등록 (공인IP면 ~1초)
      clearInterval(tmr);
      if (v && v.reachable) { close(); _toast(`외부 공유 켜짐 ✅ (${Math.max(1, secs())}초)`); _render(); return; }
      if (msg) msg.textContent = (v && v.message) || "외부에서 안 열려요. 설정 → 외부 공유에서 확인하세요.";
    } catch (_) { clearInterval(tmr); if (msg) msg.textContent = "실패 — 설정에서 다시 시도해 주세요."; }
    onBtn.disabled = false;
  });
}

function _pfRow(label, val) {
  return `<div class="sb-ext-pfrow"><span class="sb-ext-pflab">${_esc(label)}</span>` +
    `<span class="sb-ext-pfval">${_esc(String(val))}</span>` +
    `<button class="sb-ext-pfcopy" type="button" data-v="${_esc(String(val))}" title="복사">⧉</button></div>`;
}

// 🔧 외부 자동 연결 실패 — 두 가지 해결법(UPnP/IPv6 · 포트포워딩) + 수동모드 + 연결확인 + 카페.
//   (tray-view 공유 pane 의 ms-help UI 이식. 2026-06-05) ctx={id,key,name} 으로 해결 후 재공개 시도.
async function _openVisFail(reason, ctx) {
  ctx = ctx || {};
  // CGNAT = 포트포워딩으로도 외부 도달 불가 → 간단 안내만.
  if (reason === "cgnat") {
    return _openVisSimple({ icon: "📶", title: "이 인터넷에선 외부 공개가 안 돼요",
      body: "통신사 공유망·카페 Wi-Fi 등에선 외부에서 직접 닿을 수 없어요.\n같은 Wi-Fi 에 연결된 기기끼리는 🔗 링크·📱 QR 로 그대로 열립니다." });
  }
  let st = null;
  try { st = await apiClient.getExternalStatus(); } catch (_) {}
  const ip = (st && st.local_ip) || "192.168.0.x";
  const port = (st && st.local_port) || 8000;
  const gw = /^\d+\.\d+\.\d+\.\d+$/.test(ip) ? ip.replace(/\.\d+$/, ".1") : "192.168.0.1";
  // 🔴 2026-06-13: 공인 IP(모뎀직결)면 포트포워딩 불가·불필요 → 방화벽 안내. 사설이면 공유기 안내.
  const _isPub = !!st && !!(st.local_ip) && !/^(10\.|192\.168\.|172\.(1[6-9]|2\d|3[01])\.|127\.|169\.254\.)/.test(st.local_ip);
  const methodsHtml = _isPub
    ? `<div class="cbx-sm-sub">이 PC는 <b>인터넷에 직접 연결</b>(공인 IP)돼 있어 <b>포트포워딩이 필요 없어요.</b> 아래 <b>[연결 확인]</b>만 누르면 됩니다.</div>` +
      `<div class="sb-ext-method"><div class="sb-ext-mbody">혹시 안 되면 <b>Windows 방화벽</b>에서 캐치박스(포트 8000) 인바운드 허용을 확인하세요. (설치본은 자동 설정됩니다.)</div></div>`
    : `<div class="cbx-sm-sub">지금도 <b>같은 Wi-Fi</b> 에선 🔗 링크·📱 QR 로 열려요. 외부 인터넷 공개는 아래 둘 중 하나로 돼요.</div>` +
      `<div class="sb-ext-method"><div class="sb-ext-mhead"><b>① 공유기 UPnP/IPv6 켜기</b> <span class="sb-ext-badge">추천</span></div>` +
        `<div class="sb-ext-mbody">공유기 설정(예: <b>${_esc(gw)}</b>)에서 <b>UPnP</b> 또는 <b>IPv6</b> 메뉴를 <b>사용함</b>으로 바꾸세요.<br>포트포워딩 없이 자동 연결돼요.</div></div>` +
      `<div class="sb-ext-method"><div class="sb-ext-mhead"><b>② 공유기 포트포워딩 설정</b></div>` +
        `<div class="sb-ext-mbody">공유기 <b>포트포워딩</b> 메뉴에 아래 규칙을 추가하세요. 프로토콜은 <b>TCP</b>.<br>완료한 뒤 아래 <b>[연결 확인]</b> 을 누르면 외부에서 실제로 열리는지 확인해요.</div>` +
        `<div class="sb-ext-pf">${_pfRow("내부 IP", ip)}${_pfRow("내부 포트", port)}${_pfRow("외부 포트", port)}</div></div>`;

  document.getElementById("cbx-confirm-modal")?.remove();
  const m = document.createElement("div");
  m.id = "cbx-confirm-modal";
  m.innerHTML =
    `<div class="cbx-sm-card sb-ext-card">` +
      `<div class="cbx-sm-title">🔧 외부 자동 연결을 못 했어요</div>` +
      methodsHtml +
      `<div class="sb-ext-msg"></div>` +
      `<div class="cbx-sm-acts">` +
        `<button class="cbx-sm-cancel sb-ext-close" type="button">닫기</button>` +
        `<button class="cbx-sm-ok sb-ext-retry" type="button">연결 확인</button>` +
      `</div>` +
      `<button type="button" class="sb-ext-cafe" data-url="https://cafe.naver.com/catchbox">캐치박스 공식 카페 cafe.naver.com/catchbox</button>` +
    `</div>`;
  document.body.appendChild(m);
  const msg = m.querySelector(".sb-ext-msg");
  const close = () => { m.remove(); document.removeEventListener("keydown", onKey, true); };
  function onKey(e) { if (e.key === "Escape") close(); }
  document.addEventListener("keydown", onKey, true);
  m.addEventListener("click", (e) => { if (e.target === m) close(); });
  m.querySelector(".sb-ext-close").addEventListener("click", close);
  // 복사 버튼
  m.querySelectorAll(".sb-ext-pfcopy").forEach(b => b.addEventListener("click", async () => {
    try { await navigator.clipboard.writeText(b.dataset.v); _toast("복사했어요 · " + b.dataset.v); } catch (_) {}
  }));
  // 카페 열기 (외부 브라우저)
  m.querySelector(".sb-ext-cafe").addEventListener("click", (e) => {
    try { window.open(e.currentTarget.dataset.url, "_blank"); } catch (_) {}
  });
  // 🔵 연결 확인 = 외부 도달 _실측 검증_ (재탐지 + CF 엣지에서 publicIP:port → /healthz 도달 테스트).
  //   실제로 열릴 때만 공개 확정. 옛 "수동 모드 적용"(무조건 신뢰) 버튼은 폐기 (2026-06-05).
  const _verifyPublish = async (btn) => {
    if (!ctx.id) { close(); return; }
    btn.disabled = true; const t0 = btn.textContent; btn.textContent = "확인 중…";
    if (msg) msg.textContent = "외부에서 실제로 열리는지 확인 중… (최대 10초)";
    try {
      const v = await apiClient.externalVerify();
      if (!v || !v.reachable) {
        if (msg) msg.textContent = (v && v.message)
          || "외부에서 아직 포트가 안 열려요. 공유기 포트포워딩을 확인하고 다시 눌러주세요.";
        btn.disabled = false; btn.textContent = t0; return;
      }
      // 외부 도달 검증됨 → 공개 확정.
      const r = await apiClient.setShareVisibility(ctx.id, true);
      if (r && r.ok && r.is_public) {
        close(); _render(); _openQr(ctx.key, ctx.name, { published: true }); return;
      }
      if (msg) msg.textContent = "외부 연결은 확인됐는데 공개 처리에 실패했어요. 다시 시도해 주세요.";
    } catch (_) {
      if (msg) msg.textContent = "확인 실패 — 잠시 후 다시 시도해 주세요.";
    }
    btn.disabled = false; btn.textContent = t0;
  };
  m.querySelector(".sb-ext-retry").addEventListener("click", (e) => _verifyPublish(e.currentTarget));
}

// ⚙ 박스 설정 — 비번 + 올리기 (칸5-D)
function _openSettings(id, name, hasPw, allowUpload) {
  document.getElementById("cbx-confirm-modal")?.remove();
  const m = document.createElement("div");
  m.id = "cbx-confirm-modal";
  m.innerHTML =
    `<div class="cbx-sm-card sb-set-card">` +
      `<div class="cbx-sm-title">⚙️ ${_esc(name || "공유박스")} 설정</div>` +
      `<label class="sb-set-row">` +
        `<input type="checkbox" class="sb-set-pwon" ${hasPw ? "checked" : ""}> 🔒 비밀번호 보호` +
      `</label>` +
      `<input class="sb-set-pw" type="text" inputmode="text" autocomplete="off" maxlength="8" ` +
        `placeholder="${hasPw ? "변경하려면 새 비번 (비우면 유지)" : "4~8자리 영문/숫자"}" ${hasPw ? "" : "style='display:none'"}>` +
      `<div class="sb-set-hint">게스트가 링크를 열 때 이 비번을 입력해야 해요.</div>` +
      `<label class="sb-set-row" style="margin-top:14px">` +
        `<input type="checkbox" class="sb-set-upload" ${allowUpload ? "checked" : ""}> 📤 게스트가 사진·파일 올리기 허용` +
      `</label>` +
      `<div class="sb-set-err"></div>` +
      `<div class="cbx-sm-acts">` +
        `<button class="cbx-sm-cancel sb-set-close" type="button">취소</button>` +
        `<button class="cbx-sm-ok sb-set-save" type="button">저장</button>` +
      `</div>` +
    `</div>`;
  document.body.appendChild(m);
  const pwOn = m.querySelector(".sb-set-pwon");
  const pwIn = m.querySelector(".sb-set-pw");
  const upload = m.querySelector(".sb-set-upload");
  const err = m.querySelector(".sb-set-err");
  const close = () => { m.remove(); document.removeEventListener("keydown", onKey, true); };
  function onKey(e) { if (e.key === "Escape") close(); }
  document.addEventListener("keydown", onKey, true);
  m.addEventListener("click", (e) => { if (e.target === m) close(); });
  m.querySelector(".sb-set-close").addEventListener("click", close);
  pwOn.addEventListener("change", () => {
    pwIn.style.display = pwOn.checked ? "" : "none";
    if (pwOn.checked) pwIn.focus();
  });
  m.querySelector(".sb-set-save").addEventListener("click", async () => {
    err.textContent = "";
    const opts = {};
    if (!pwOn.checked) {
      opts.password = "";                       // 비번 제거
    } else {
      const v = (pwIn.value || "").trim();
      if (v) {
        if (!/^[A-Za-z0-9]{4,8}$/.test(v)) { err.textContent = "비밀번호는 4~8자리 영문/숫자"; return; }
        opts.password = v;                      // 새 비번
      } else if (!hasPw) {
        err.textContent = "비밀번호를 입력하세요"; return;   // 처음 켜는데 비움
      }                                         // 기존 비번 유지 = password 안 보냄
    }
    opts.allow_upload = upload.checked;
    const btn = m.querySelector(".sb-set-save");
    btn.disabled = true;
    try {
      const r = await apiClient.setShareOptions(id, opts);
      if (!r || !r.ok) { err.textContent = (r && r.message) || "저장 실패"; btn.disabled = false; return; }
      close();
      _toast("설정을 저장했어요");
      _render();
    } catch (e) { err.textContent = "저장 실패"; btn.disabled = false; }
  });
}

// 스토리당 고정 hl_ 키로 _실제_ 공유박스 생성(idempotent). 카드 dataset 에 id/key 채움.
async function _materializeHl(card) {
  const d = card.dataset;
  if (d.key) return d.key;
  let ids = [];
  try { ids = JSON.parse(d.ids || "[]"); } catch (_) {}
  try {
    const r = await (await fetch("/api/main/highlight-share", {
      method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ storyId: d.story, name: d.name, ids }),
    })).json();
    if (r && r.ok && r.key) { d.key = r.key; if (r.id != null) d.id = String(r.id); return r.key; }
  } catch (_) {}
  return null;
}
// 하이라이트 카드 열기 = 사진 메뉴 _hlOpen 과 _동일_ (materialize → 박스 새창).
async function _hlOpenCard(card) {
  const key = await _materializeHl(card);
  if (!key) { _toast("이 하이라이트를 열 수 없어요"); return; }
  try {
    if (window.pywebview && window.pywebview.api && window.pywebview.api.open_box_window) {
      window.pywebview.api.open_box_window(key);
    } else {
      window.open(`/box/${encodeURIComponent(key)}`, "cbxBox", "width=1100,height=820");
    }
  } catch (_) {}
}

function _bind() {
  if (!_container) return;
  // 표지 클릭 = 박스(앨범) _새창_ 으로 열기 (구글 포토식). hl=materialize 후 열기 / share=박스 라우트.
  _container.querySelectorAll(".sb-card .sb-cover").forEach(b => b.addEventListener("click", () => {
    const card = b.closest(".sb-card"); if (!card) return;
    if (card.dataset.kind === "hl") { _hlOpenCard(card); return; }
    const key = card.dataset.key;
    if (key) { try { window.open("/box/" + encodeURIComponent(key), "_blank"); } catch (_) {} }
  }));
  // 🔘 공개/비공개 배지 = _1클릭_ 토글 (구 ⋮→메뉴→공개로 3클릭 대체). hl 은 materialize 후.
  _container.querySelectorAll(".sb-vis-toggle[data-vis]").forEach(b => b.addEventListener("click", async (e) => {
    e.stopPropagation();
    const card = b.closest(".sb-card"); if (!card) return;
    const d = card.dataset;
    // 공개인데 외부 공유 전체 꺼짐 → 공개↔비공개 토글 대신 "다시 켜기" 안내
    if (b.dataset.extoff === "1") { _actReenableExternal(d.name); return; }
    if (d.kind === "hl") { if (!(await _materializeHl(card))) { _toast("처리 실패"); return; } }
    _actVisibility(d.id, d.key, d.name, d.pub === "1", d.haspw === "1", d.upload === "1");
  }));
  // ⋮ 더보기 = 공유 옵션(비번·업로드)·링크·QR·이름변경·삭제. (공개 전환은 위 배지로 이관)
  _container.querySelectorAll(".sb-menu-btn").forEach(b => b.addEventListener("click", (e) => {
    e.stopPropagation(); _openCardMenu(b.closest(".sb-card"));
  }));
}

// 카드 ⋮ 메뉴 (구글 포토 ⋮ 처럼). 액션은 _아래 추출 핸들러_ 로 위임 → 로직 100% 동일.
function _openCardMenu(card) {
  if (!card) return;
  document.querySelectorAll(".sb-menu").forEach(el => el.remove());
  const d = card.dataset;
  const isHl = d.kind === "hl";
  const pub = d.pub === "1";
  const menu = document.createElement("div");
  menu.className = "sb-menu";
  // 하이라이트(자동)는 공유/링크만 — 이름변경·삭제·설정은 메타로 자동 재생성돼 의미 없음.
  // 공개/비공개 전환은 카드 배지로 이관 → ⋮ 는 공유 옵션·링크·QR·이름·삭제만.
  menu.innerHTML = isHl
    ? `<button data-a="copy">🔗 링크 복사</button>` +
      `<button data-a="qr">📱 QR 코드</button>`
    : `<button data-a="set">🔒 공유 옵션 (비밀번호·올리기 허용)</button>` +
      `<button data-a="copy">🔗 링크 복사</button>` +
      `<button data-a="qr">📱 QR 코드</button>` +
      `<button data-a="rename">✏️ 이름 변경</button>` +
      `<button data-a="del" class="sb-menu-del">🗑️ 삭제</button>`;
  card.appendChild(menu);
  const close = () => { menu.remove(); document.removeEventListener("click", onDoc, true); document.removeEventListener("keydown", onKey, true); };
  const onDoc = (e) => { if (!menu.contains(e.target) && !e.target.closest(".sb-menu-btn")) close(); };
  const onKey = (e) => { if (e.key === "Escape") close(); };
  setTimeout(() => { document.addEventListener("click", onDoc, true); document.addEventListener("keydown", onKey, true); }, 0);
  menu.addEventListener("click", async (e) => {
    const a = e.target.closest("[data-a]"); if (!a) return;
    e.stopPropagation(); const act = a.dataset.a; close();
    // hl 은 id/key 가 아직 없음 → materialize 로 실제 share 생성 후 _기존 핸들러 그대로_.
    if (isHl) { if (!(await _materializeHl(card))) { _toast("처리 실패"); return; } }
    if (act === "vis") _actVisibility(d.id, d.key, d.name, pub);
    else if (act === "copy") _actCopy(d.key);
    else if (act === "qr") _openQr(d.key, d.name, { id: d.id, hasPassword: d.haspw === "1", allowUpload: d.upload === "1" });
    else if (act === "set") _openSettings(d.id, d.name, d.haspw === "1", d.upload === "1");
    else if (act === "rename") _actRename(card);
    else if (act === "del") _actDel(d.id);
  });
}

// ── 추출 핸들러 (기존 _bind 로직 그대로 — 공개로 플로우 보존) ──
async function _actVisibility(id, key, name, isPub, hasPw, allowUpload) {
  const toPublic = !isPub;
  if (toPublic) _toast("외부 연결 확인 중… (1~3초)");
  try {
    const r = await apiClient.setShareVisibility(id, toPublic);
    if (!r || !r.ok) { _toast("전환 실패"); return; }
    _render();   // 카드 상태(🌐/🔒) 갱신 → 🔗·📱 도 자동으로 맞는 링크
    if (!toPublic) _toast("비공개로 바꿨어요 (같은 Wi-Fi 에서만)");
    else if (r.is_public) _openQr(key, name, { published: true, id, hasPassword: hasPw, allowUpload });  // 공개 성공 → QR + 옵션
    else _openVisFail(r.reason, { id, key, name });                   // 외부 도달 불가 → 해결법 모달
  } catch (e) { _toast("전환 실패"); }
}
async function _actCopy(key) {
  try {
    const r = await apiClient.getShareLink(key);
    if (r && r.url) { await navigator.clipboard.writeText(r.url); _toast(r.is_public ? "🌐 외부 링크를 복사했어요" : "🔗 링크를 복사했어요 (같은 Wi-Fi)"); }
    else _toast("링크 생성 실패");
  } catch (e) { _toast("복사 실패"); }
}
async function _actDel(id) {
  if (!confirm("이 공유박스를 삭제할까요?\n원본 파일은 그대로예요 (묶음만 사라집니다).")) return;
  try { const r = await apiClient.removeShare(id); _toast(r && r.ok ? "공유박스를 삭제했어요" : "삭제 실패"); }
  catch (e) { _toast("삭제 실패"); }
  _render();
}
function _actRename(card) {
  const id = card.dataset.id;
  const nameEl = card.querySelector(".sb-name");
  if (!nameEl) return;
  const cur = nameEl.textContent;
  const input = document.createElement("input");
  input.className = "sb-rename-input"; input.type = "text"; input.maxLength = 60; input.value = cur;
  nameEl.replaceWith(input); input.focus(); input.select();
  let done = false;
  const save = async () => {
    if (done) return; done = true;
    const nv = input.value.trim() || cur;
    try { await apiClient.renameShare(id, nv); } catch (e) { /* noop */ }
    _render();
  };
  input.addEventListener("keydown", (e) => { if (e.key === "Enter") save(); else if (e.key === "Escape") { done = true; _render(); } });
  input.addEventListener("blur", save);
}

export const shareBoxView = {
  mount(container) { _container = container; _render(); },
  unmount() { if (_container) { _container.innerHTML = ""; _container = null; } },
};
