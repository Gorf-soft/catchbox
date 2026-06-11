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

async function _render() {
  if (!_container) return;
  let data = { shares: [] };
  try { data = await apiClient.listShares(); }
  catch (e) { console.warn("[sharebox] load failed", e); }
  const all = (data && data.shares) || [];
  // 탭 필터 (공개여부로 분리 — 구글식). all=전부 / mine=비공개 manual / auto=하이라이트 / pub=공개.
  const f = {
    all: () => true,
    mine: s => !s.isAuto && !s.isPublic,
    auto: s => !!s.isAuto,
    pub: s => !!s.isPublic,
  };
  const cnt = k => all.filter(f[k]).length;
  const shares = all.filter(f[_tab] || f.all);

  const cards = shares.map(s => {
    const pub = !!s.isPublic;
    const badges = `${s.count}개${pub ? " · 🌐 공개" : ""}${s.hasPassword ? " · 🔒" : ""}${s.allowUpload ? " · 📤" : ""}`;
    // 카드 전체에 데이터 부착 → 클릭(열기)·⋮메뉴 모두 여기서 읽음 (기존 핸들러 그대로 재사용).
    return `
    <div class="sb-card${pub ? " is-public" : ""}" data-id="${s.id}" data-key="${_esc(s.key)}" data-name="${_esc(s.name)}"
         data-pub="${pub ? 1 : 0}" data-haspw="${s.hasPassword ? 1 : 0}" data-upload="${s.allowUpload ? 1 : 0}" data-auto="${s.isAuto ? 1 : 0}">
      <button class="sb-cover" type="button" aria-label="${_esc(s.name)} 열기">
        ${s.coverUrl ? `<img src="${_esc(s.coverUrl)}" alt="" loading="lazy">` : `<span>${s.isAuto ? "✨" : "📦"}</span>`}
        ${pub ? `<span class="sb-cover-badge" title="외부 공개">🌐</span>` : ""}
      </button>
      <div class="sb-cardfoot">
        <div class="sb-cardinfo">
          <div class="sb-name">${_esc(s.name)}</div>
          <div class="sb-meta">${badges}</div>
        </div>
        <button class="sb-menu-btn" type="button" aria-label="더보기">⋮</button>
      </div>
    </div>`;
  }).join("");

  const emptyMsg = {
    auto: "자동 하이라이트가 아직 없어요.<br>사진 타임라인의 <b>추억 카드</b>를 열면 여기 모여요.",
    pub: "외부 공개된 박스가 없어요.<br>박스의 <b>⋮ → 공개로</b> 로 외부 인터넷에 열 수 있어요.",
    mine: "비공개 박스가 없어요.<br>사진·파일에서 <b>＋담기</b>로 만들어보세요.",
    all: "아직 공유박스가 없어요.<br>사진이나 파일에서 <b>＋담기</b>로 만들어보세요.",
  }[_tab] || "아직 없어요.";

  _container.innerHTML = `
    <div class="sb-view">
      <div class="sb-head"><h2 class="sb-title">🔗 공유박스</h2></div>
      <div class="sb-tabs">
        <button class="sb-tab${_tab === "all" ? " on" : ""}" data-tab="all" type="button">모두 ${cnt("all")}</button>
        <button class="sb-tab${_tab === "mine" ? " on" : ""}" data-tab="mine" type="button">내 박스 ${cnt("mine")}</button>
        <button class="sb-tab${_tab === "auto" ? " on" : ""}" data-tab="auto" type="button">✨ 하이라이트 ${cnt("auto")}</button>
        <button class="sb-tab${_tab === "pub" ? " on" : ""}" data-tab="pub" type="button">🌐 공유박스 ${cnt("pub")}</button>
      </div>
      <div class="sb-grid">${cards || `<div class="sb-empty">${emptyMsg}</div>`}</div>
      <div class="sb-foot">🔒 비공개 = 같은 Wi-Fi 에서만 · 🌐 공개 = 외부 인터넷에서도 열려요 · 삭제해도 원본은 그대로.</div>
    </div>`;
  _bind();
  _container.querySelectorAll(".sb-tab").forEach(b =>
    b.addEventListener("click", () => { _tab = b.dataset.tab; _render(); }));
}

function _openQr(key, name, opts) {
  const published = !!(opts && opts.published);
  document.getElementById("cbx-confirm-modal")?.remove();
  const m = document.createElement("div");
  m.id = "cbx-confirm-modal";
  m.innerHTML =
    `<div class="cbx-sm-card">` +
      `<div class="cbx-sm-title">${published ? "🌐 공개됐어요" : _esc(name || "공유박스")}</div>` +
      `<div class="cbx-sm-sub sb-qr-sub">${published ? `“${_esc(name || "공유박스")}” — 폰 카메라로 스캔하거나 링크를 전달하세요` : "폰 카메라로 스캔하거나 링크를 전달하세요"}</div>` +
      `<div class="sb-qrbox"><img src="/api/main/share/qr?key=${encodeURIComponent(key)}" alt="QR"></div>` +
      `<div class="sb-qr-url">불러오는 중…</div>` +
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

  document.getElementById("cbx-confirm-modal")?.remove();
  const m = document.createElement("div");
  m.id = "cbx-confirm-modal";
  m.innerHTML =
    `<div class="cbx-sm-card sb-ext-card">` +
      `<div class="cbx-sm-title">🔧 외부 자동 연결을 못 했어요</div>` +
      `<div class="cbx-sm-sub">지금도 <b>같은 Wi-Fi</b> 에선 🔗 링크·📱 QR 로 열려요. 외부 인터넷 공개는 아래 둘 중 하나로 돼요.</div>` +
      `<div class="sb-ext-method">` +
        `<div class="sb-ext-mhead"><b>① 공유기 UPnP/IPv6 켜기</b> <span class="sb-ext-badge">추천</span></div>` +
        `<div class="sb-ext-mbody">공유기 설정(예: <b>${_esc(gw)}</b>)에서 <b>UPnP</b> 또는 <b>IPv6</b> 메뉴를 <b>사용함</b>으로 바꾸세요.<br>포트포워딩 없이 자동 연결돼요.</div>` +
      `</div>` +
      `<div class="sb-ext-method">` +
        `<div class="sb-ext-mhead"><b>② 공유기 포트포워딩 설정</b></div>` +
        `<div class="sb-ext-mbody">공유기 <b>포트포워딩</b> 메뉴에 아래 규칙을 추가하세요. 프로토콜은 <b>TCP</b>.<br>완료한 뒤 아래 <b>[연결 확인]</b> 을 누르면 외부에서 실제로 열리는지 확인해요.</div>` +
        `<div class="sb-ext-pf">${_pfRow("내부 IP", ip)}${_pfRow("내부 포트", port)}${_pfRow("외부 포트", port)}</div>` +
      `</div>` +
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

function _bind() {
  if (!_container) return;
  // 표지 클릭 = 박스(앨범) _새창_ 으로 열기 (구글 포토식). 게스트 박스 라우트 재사용.
  _container.querySelectorAll(".sb-card .sb-cover").forEach(b => b.addEventListener("click", () => {
    const key = b.closest(".sb-card")?.dataset.key;
    if (key) { try { window.open("/box/" + encodeURIComponent(key), "_blank"); } catch (_) {} }
  }));
  // ⋮ 더보기 = 카드 액션 메뉴 (공개로/링크/QR/설정/이름변경/삭제 — _기존 로직 그대로_).
  _container.querySelectorAll(".sb-menu-btn").forEach(b => b.addEventListener("click", (e) => {
    e.stopPropagation(); _openCardMenu(b.closest(".sb-card"));
  }));
}

// 카드 ⋮ 메뉴 (구글 포토 ⋮ 처럼). 액션은 _아래 추출 핸들러_ 로 위임 → 로직 100% 동일.
function _openCardMenu(card) {
  if (!card) return;
  document.querySelectorAll(".sb-menu").forEach(el => el.remove());
  const d = card.dataset;
  const pub = d.pub === "1";
  const menu = document.createElement("div");
  menu.className = "sb-menu";
  menu.innerHTML =
    `<button data-a="vis">${pub ? "🔒 비공개로 전환" : "🌐 공개로 전환"}</button>` +
    `<button data-a="copy">🔗 링크 복사</button>` +
    `<button data-a="qr">📱 QR 코드</button>` +
    `<button data-a="set">⚙️ 설정 (비번·올리기)</button>` +
    `<button data-a="rename">✏️ 이름 변경</button>` +
    `<button data-a="del" class="sb-menu-del">🗑️ 삭제</button>`;
  card.appendChild(menu);
  const close = () => { menu.remove(); document.removeEventListener("click", onDoc, true); document.removeEventListener("keydown", onKey, true); };
  const onDoc = (e) => { if (!menu.contains(e.target) && !e.target.closest(".sb-menu-btn")) close(); };
  const onKey = (e) => { if (e.key === "Escape") close(); };
  setTimeout(() => { document.addEventListener("click", onDoc, true); document.addEventListener("keydown", onKey, true); }, 0);
  menu.addEventListener("click", (e) => {
    const a = e.target.closest("[data-a]"); if (!a) return;
    e.stopPropagation(); const act = a.dataset.a; close();
    if (act === "vis") _actVisibility(d.id, d.key, d.name, pub);
    else if (act === "copy") _actCopy(d.key);
    else if (act === "qr") _openQr(d.key, d.name);
    else if (act === "set") _openSettings(d.id, d.name, d.haspw === "1", d.upload === "1");
    else if (act === "rename") _actRename(card);
    else if (act === "del") _actDel(d.id);
  });
}

// ── 추출 핸들러 (기존 _bind 로직 그대로 — 공개로 플로우 보존) ──
async function _actVisibility(id, key, name, isPub) {
  const toPublic = !isPub;
  if (toPublic) _toast("외부 연결 확인 중… (1~3초)");
  try {
    const r = await apiClient.setShareVisibility(id, toPublic);
    if (!r || !r.ok) { _toast("전환 실패"); return; }
    _render();   // 카드 상태(🌐/🔒) 갱신 → 🔗·📱 도 자동으로 맞는 링크
    if (!toPublic) _toast("비공개로 바꿨어요 (같은 Wi-Fi 에서만)");
    else if (r.is_public) _openQr(key, name, { published: true });   // 공개 성공 → QR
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
