/**
 * core/box-uploader.js — 칸5-D-3: 공유박스 게스트 올리기.
 *
 * 🔴 모바일히어로(phone-send.js)의 _실제_ UI 를 그대로 이식:
 *   · chooser-overlay/chooser-menu 마크업 (phone-send.css 스타일)
 *   · sf-upload-modal 마크업 + box-upload.css (= mobile-hero inline <style> 그대로 추출)
 *   · 드라이버 함수(buildSlots/setSlot/_setProgress/showDoneReport) phone-send.js 그대로
 *   · UnifiedUploader 엔진(lib/uploader.js) = 10 워커 / 배치 / 50MB+ chunk
 *
 * 박스 전용 차이(맥락상 달라야 하는 것):
 *   · single/batch → /api/box/{key}/upload, chunked → /api/upload/* (kind="box")
 *   · 저장 = 받은파일함/{박스이름}/ + 박스 자동 추가 (백엔드)
 *   · 중복확인(precheck) 생략 / 완료 시 [공유 자랑] 버튼 없음(닫기만)
 */

const UI_SLOTS = 10;
const UI_THROTTLE_MS = 100;

// ── 의존 자산 로드 (엔진 + CSS) ──────────────────────────────
let _assetsP = null;
function _ensureAssets() {
  if (_assetsP) return _assetsP;
  _assetsP = new Promise((resolve, reject) => {
    // CSS (있으면 skip)
    const addCss = (href, id) => {
      if (document.getElementById(id)) return;
      const l = document.createElement("link");
      l.rel = "stylesheet"; l.href = href; l.id = id;
      document.head.appendChild(l);
    };
    addCss("/static/phone-send.css", "cbx-phone-send-css");
    addCss("/static/box-upload.css", "cbx-box-upload-css");
    if (window.UnifiedUploader) return resolve();
    const s = document.createElement("script");
    s.src = "/static/lib/uploader.js";
    s.onload = () => resolve();
    s.onerror = () => reject(new Error("engine_load_failed"));
    document.head.appendChild(s);
  });
  return _assetsP;
}

function _vibrate(p) { try { if (navigator.vibrate) navigator.vibrate(p); } catch (_) {} }
function _fmtBytesInt(n) {
  if (n < 1024) return n + " B";
  if (n < 1024 * 1024) return Math.round(n / 1024) + " KB";
  if (n < 1024 * 1024 * 1024) return Math.round(n / 1024 / 1024) + " MB";
  return Math.round(n / 1024 / 1024 / 1024) + " GB";
}
function _formatBytes(n) {
  if (n < 1024) return n + " B";
  if (n < 1024 * 1024) return (n / 1024).toFixed(1) + " KB";
  if (n < 1024 * 1024 * 1024) return (n / 1024 / 1024).toFixed(1) + " MB";
  return (n / 1024 / 1024 / 1024).toFixed(2) + " GB";
}
function _fmtSpeedNum(bps) {
  if (!bps || bps <= 0) return "0";
  const mb = bps / (1024 * 1024);
  if (mb >= 100) return mb.toFixed(0);
  return mb.toFixed(1);
}
function _fmtEta(remain, bps) {
  if (!bps || bps <= 0 || remain <= 0) return "계산 중...";
  let sec = Math.ceil(remain / bps);
  if (sec < 60) return "남은 시간 " + sec + "초";
  const m = Math.floor(sec / 60), s = sec % 60;
  if (m < 60) return s > 0 ? "남은 시간 " + m + "분 " + s + "초" : "남은 시간 " + m + "분";
  const h = Math.floor(m / 60), mm = m % 60;
  return "남은 시간 " + h + "시간 " + mm + "분";
}

function _esc(s) {
  return String(s ?? "").replace(/[&<>"']/g, c => ({
    "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
  }[c]));
}

function _remove(id) { const el = document.getElementById(id); if (el) el.remove(); }

// chooser SVG 아이콘 (mobile-hero 그대로)
const IC_PHOTO = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="3" y="5" width="18" height="14" rx="2"/><circle cx="9" cy="11" r="2"/><path d="M21 16l-4.5-4.5L9 19"/></svg>`;
const IC_FILE = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><polyline points="14 2 14 8 20 8"/><line x1="9" y1="13" x2="15" y2="13"/><line x1="9" y1="17" x2="15" y2="17"/></svg>`;
const IC_FOLDER = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M3 7a2 2 0 0 1 2-2h4l2 2h8a2 2 0 0 1 2 2v8a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7z"/><path d="M8 13h8"/></svg>`;

// ── 3버튼 선택 시트 (chooser-overlay/chooser-menu, phone-send.css) ──
export async function openBoxChooser(boxKey) {
  await _ensureAssets();
  _remove("hero-chooser-overlay");
  const ov = document.createElement("div");
  ov.className = "chooser-overlay";
  ov.id = "hero-chooser-overlay";
  ov.setAttribute("aria-hidden", "false");
  ov.innerHTML = `
    <div class="chooser-menu" role="dialog" aria-label="보내기 방식 선택">
      <div class="chooser-grip" aria-hidden="true"></div>
      <div class="chooser-title">올리기 방식 선택</div>
      <div class="chooser-grid">
        <button class="chooser-item" type="button" data-pick="photo">
          <span class="chi-icon" aria-hidden="true">${IC_PHOTO}</span>
          <span class="chi-title">사진</span>
        </button>
        <button class="chooser-item" type="button" data-pick="file">
          <span class="chi-icon" aria-hidden="true">${IC_FILE}</span>
          <span class="chi-title">파일</span>
        </button>
        <button class="chooser-item" type="button" data-pick="folder">
          <span class="chi-icon" aria-hidden="true">${IC_FOLDER}</span>
          <span class="chi-title">폴더</span>
        </button>
      </div>
      <button class="chooser-cancel" type="button">취소</button>
    </div>
    <input type="file" class="cbx-bup-in" data-in="photo" accept="image/*,video/*" multiple hidden>
    <input type="file" class="cbx-bup-in" data-in="file" multiple hidden>
    <input type="file" class="cbx-bup-in" data-in="folder" webkitdirectory multiple hidden>`;
  document.body.appendChild(ov);
  requestAnimationFrame(() => ov.classList.add("active"));
  const close = () => ov.remove();
  ov.addEventListener("click", (e) => { if (e.target === ov) close(); });
  ov.querySelector(".chooser-cancel").addEventListener("click", close);
  const inputs = {};
  ov.querySelectorAll(".cbx-bup-in").forEach(inp => {
    inputs[inp.dataset.in] = inp;
    inp.addEventListener("change", () => {
      const files = Array.from(inp.files || []);
      if (files.length) { close(); _startUpload(boxKey, files); }
    });
  });
  ov.querySelectorAll(".chooser-item").forEach(btn =>
    btn.addEventListener("click", () => inputs[btn.dataset.pick].click()));
}

// ── sf-upload-modal 주입 (mobile-hero 마크업 그대로) ─────────
function _mountModal() {
  _remove("hero-upload-overlay");
  const ov = document.createElement("div");
  ov.className = "sf-upload-modal";
  ov.id = "hero-upload-overlay";
  ov.innerHTML = `
    <div class="sf-upload-modal-card" role="status" aria-live="polite">
      <div class="sf-modal-brand"><span>CatchBox</span></div>
      <div class="sf-modal-status" id="hero-modal-status">⬆ 전송 중...</div>
      <div class="sf-hero-speed" id="hero-speed-single" style="display:none">
        <div class="sf-hero-speed-num" id="hero-speed-num">0</div>
        <div class="sf-hero-speed-unit">MB/s</div>
        <div class="sf-hero-speed-label" id="hero-speed-label">현재 전송 속도</div>
      </div>
      <div class="sf-hero-speed-pair" id="hero-speed-pair">
        <div class="sf-hero-speed-col">
          <div class="sf-hero-speed-col-num" id="hero-speed-pair-max">0</div>
          <div class="sf-hero-speed-col-unit">MB/s</div>
          <div class="sf-hero-speed-col-label">최고</div>
        </div>
        <div class="sf-hero-speed-pair-divider" aria-hidden="true"></div>
        <div class="sf-hero-speed-col">
          <div class="sf-hero-speed-col-num" id="hero-speed-pair-avg">0</div>
          <div class="sf-hero-speed-col-unit">MB/s</div>
          <div class="sf-hero-speed-col-label">평균</div>
        </div>
      </div>
      <div class="sf-progress-block" id="hero-progress-block">
        <div class="sf-upload-modal-bar-wrap" id="hero-upload-bar-wrap">
          <div class="sf-upload-modal-bar" id="hero-upload-bar"></div>
        </div>
        <div class="sf-upload-modal-meta" id="hero-upload-meta">0%</div>
      </div>
      <div class="sf-core-block" id="hero-core-block" style="display:none">
        <div class="sf-core-head">
          <div class="sf-core-label">10코어(Core) 가속 모드</div>
          <div class="sf-core-hint">파일을 여러 조각으로 나누어 동시 전송 합니다</div>
        </div>
        <div class="sf-upload-modal-slots" id="hero-upload-slots"></div>
      </div>
      <div class="sf-upload-modal-report" id="hero-upload-report"></div>
      <div class="sf-upload-modal-actions" id="hero-upload-actions">
        <button class="sf-upload-modal-close" id="hero-upload-close" type="button" aria-label="닫기">닫기</button>
      </div>
      <div class="sf-modal-watermark">catchbox.co.kr</div>
    </div>`;
  document.body.appendChild(ov);
  return ov;
}

// ── 전송 ─────────────────────────────────────────────────────
async function _startUpload(boxKey, files) {
  try { await _ensureAssets(); } catch (e) { return; }
  if (!window.UnifiedUploader) return;

  const ov = _mountModal();
  const $ = (id) => document.getElementById(id);
  const upBar = $("hero-upload-bar");
  const upMeta = $("hero-upload-meta");
  const upSlots = $("hero-upload-slots");
  const coreBlock = $("hero-core-block");
  const upReport = $("hero-upload-report");
  const upClose = $("hero-upload-close");

  // ── 드라이버 (phone-send.js 그대로) ──
  function buildSlots(count) {
    const visible = Math.min(UI_SLOTS, count);
    let html = "";
    for (let s = 0; s < visible; s++) {
      html += '<div class="sf-slot"><span class="sf-slot-num">' + (s + 1) + '</span>' +
        '<div class="sf-slot-bar-wrap"><div class="sf-slot-bar idle" id="hero-slot-bar-' + s + '"></div></div>' +
        '<span class="sf-slot-pct" id="hero-slot-pct-' + s + '">—</span></div>';
    }
    upSlots.innerHTML = html;
    upSlots.classList.add("active");
    if (coreBlock) coreBlock.style.display = "";
  }
  function setSlot(s, pct, state) {
    if (s == null || s < 0 || s >= UI_SLOTS) return;
    const bar = $("hero-slot-bar-" + s), pctEl = $("hero-slot-pct-" + s);
    if (bar) { bar.className = "sf-slot-bar" + (state ? " " + state : ""); bar.style.width = Math.max(0, Math.min(100, pct || 0)) + "%"; }
    if (pctEl) pctEl.textContent = (state === "idle") ? "—" : Math.round(pct || 0) + "%";
  }
  function clearSlots() { upSlots.classList.remove("active"); upSlots.innerHTML = ""; if (coreBlock) coreBlock.style.display = "none"; }
  function markCoreDone() { for (let i = 0; i < UI_SLOTS; i++) setSlot(i, 100, "done"); }

  function setProgress(title, pct) {
    ov.style.display = ""; ov.classList.remove("done");
    const st = $("hero-modal-status");
    if (st) { st.textContent = title; st.classList.remove("success", "error"); }
    $("hero-progress-block").style.display = "";
    $("hero-upload-bar-wrap").classList.remove("indeterminate");
    upBar.style.width = (pct || 0) + "%";
    upMeta.textContent = (pct || 0) + "%";
    upReport.classList.remove("active"); upReport.innerHTML = "";
    $("hero-speed-single").style.display = "none";
    $("hero-speed-pair").style.display = "";
    $("hero-speed-pair-max").textContent = "0";
    $("hero-speed-pair-avg").textContent = "0";
  }

  function showDoneReport(savedCount, totalB, stats, finalizing) {
    if (!finalizing) _vibrate([60, 40, 60]);
    ov.style.display = ""; ov.classList.add("done");
    clearSlots(); markCoreDone();
    $("hero-progress-block").style.display = "none";
    $("hero-upload-bar-wrap").classList.remove("indeterminate");
    const st = $("hero-modal-status");
    if (st) {
      st.classList.remove("error");
      if (finalizing) { st.textContent = "파일을 합치는 중입니다..."; st.classList.remove("success"); }
      else { st.textContent = "전송 완료"; st.classList.add("success"); }
    }
    const maxSpd = (stats.maxSpeed && stats.maxSpeed > 0) ? stats.maxSpeed : stats.avgSpeed;
    const avgSpd = stats.avgSpeed || 0;
    $("hero-speed-pair-max").textContent = _fmtSpeedNum(maxSpd);
    $("hero-speed-pair-avg").textContent = _fmtSpeedNum(avgSpd);
    $("hero-speed-single").style.display = "none";
    $("hero-speed-pair").style.display = "";
    upReport.innerHTML =
      '<div class="sf-rep-stats" style="grid-template-columns: repeat(3, 1fr);">' +
        '<div class="sf-rep-stat"><span class="sf-rep-stat-label">📦 파일</span><span class="sf-rep-stat-value">' + savedCount + '개</span></div>' +
        '<div class="sf-rep-stat"><span class="sf-rep-stat-label">💾 용량</span><span class="sf-rep-stat-value">' + _fmtBytesInt(totalB) + '</span></div>' +
        '<div class="sf-rep-stat"><span class="sf-rep-stat-label">⏱️ 시간</span><span class="sf-rep-stat-value">' + stats.elapsed.toFixed(1) + '초</span></div>' +
      '</div>';
    upReport.classList.add("active"); upReport.style.display = "";
    upClose.classList.remove("danger");
    upClose.disabled = !!finalizing;
    upClose.style.opacity = finalizing ? "0.55" : "";
    upClose.style.cursor = finalizing ? "wait" : "";
    upClose.textContent = finalizing ? "잠시만요..." : "닫기";
  }

  function showError(msg) {
    _vibrate(200);
    ov.style.display = ""; ov.classList.remove("done");
    const st = $("hero-modal-status");
    if (st) { st.textContent = msg; st.classList.remove("success"); st.classList.add("error"); }
    $("hero-progress-block").style.display = "none";
    clearSlots(); upReport.classList.remove("active"); upReport.innerHTML = "";
    upClose.disabled = false; upClose.textContent = "닫기";
  }

  // 닫기 → 박스 새로고침 (올린 파일 반영)
  upClose.addEventListener("click", () => { if (!upClose.disabled) location.reload(); });

  // ── 상태 ──
  const n = files.length;
  let totalBytes = 0; files.forEach(f => totalBytes += (f.size || 0));
  const fileSent = new Map();
  let completed = 0, failed = 0, savedTotal = 0;
  const startTime = Date.now();
  let transferEndedAt = 0, maxSpeed = 0, lastUI = 0, finalizingShown = false;
  const getLoaded = () => { let s = 0; fileSent.forEach(v => s += v); return s; };

  function updateUI(force) {
    const now = Date.now();
    if (!force && now - lastUI < UI_THROTTLE_MS) return;
    lastUI = now;
    const loaded = getLoaded();
    const pct = totalBytes > 0 ? Math.max(1, Math.round(loaded / totalBytes * 100)) : 1;
    const elapsed = (now - startTime) / 1000;
    const speed = elapsed > 0.2 ? loaded / elapsed : 0;
    if (speed > maxSpeed) maxSpeed = speed;
    const st = $("hero-modal-status");
    if (st && !ov.classList.contains("done")) {
      st.textContent = "전송 중 · " + (completed + failed) + "/" + n;
      st.classList.remove("success", "error");
    }
    $("hero-speed-pair-max").textContent = _fmtSpeedNum(maxSpeed);
    $("hero-speed-pair-avg").textContent = _fmtSpeedNum(speed);
    upBar.style.width = pct + "%";
    upMeta.textContent = pct + "% · " + _fmtEta(Math.max(0, totalBytes - loaded), speed);
  }

  buildSlots(UI_SLOTS);   // phone-send 와 동일 — 워커 10개 모두 표시
  setProgress("업로드 시작 · " + n + "개 (" + _formatBytes(totalBytes) + ")", 0);

  const BASE = `/api/box/${encodeURIComponent(boxKey)}`;
  const uploader = new window.UnifiedUploader({
    kind: "box",
    shareKey: boxKey,
    singleEndpoint: `${BASE}/upload`,
    chunkedStart: "/api/upload/start",
    chunkedChunk: "/api/upload/chunk",
    chunkedFinish: "/api/upload/finish",
    chunkedCancel: "/api/upload/cancel",
    singleFormBuilder: (file) => { const fd = new FormData(); fd.append("files", file); return fd; },
    batchFormBuilder: (fs) => { const fd = new FormData(); fs.forEach(f => fd.append("files", f)); return fd; },
    onProgress: (info) => {
      const slot = info.workerId;
      if (typeof slot === "number" && slot < UI_SLOTS) {
        const tt = info.taskTotal || 1, ts = info.taskSent || 0;
        setSlot(slot, Math.round(ts / tt * 100), "");
      }
      fileSent.set(info.file, info.sentBytes);
      if (!transferEndedAt && totalBytes > 0 && getLoaded() >= totalBytes) transferEndedAt = Date.now();
      updateUI(false);
    },
    onFileDone: (info) => {
      if (info.ok) { completed++; savedTotal++; fileSent.set(info.file, info.file.size || 0); }
      else { failed++; }
      const slot = info.workerId;
      if (typeof slot === "number" && slot < UI_SLOTS) setSlot(slot, 100, info.ok ? "done" : "aborted");
      if (!transferEndedAt && (completed + failed) >= n) transferEndedAt = Date.now();
      updateUI(true);
    },
    onFileFinalizing: () => {
      if (finalizingShown) return;
      finalizingShown = true;
      if (!transferEndedAt) transferEndedAt = Date.now();
      const el = (transferEndedAt - startTime) / 1000;
      const avg = el > 0 ? totalBytes / el : 0;
      showDoneReport((savedTotal + 1) || (completed + 1), totalBytes,
        { elapsed: el, maxSpeed: (maxSpeed > 0 ? maxSpeed : avg), avgSpeed: avg }, true);
    },
    onComplete: () => {
      updateUI(true);
      if (!transferEndedAt) transferEndedAt = Date.now();
      const el = (transferEndedAt - startTime) / 1000;
      const avg = el > 0 ? totalBytes / el : 0;
      const stats = { elapsed: el, maxSpeed: (maxSpeed > 0 ? maxSpeed : avg), avgSpeed: avg };
      if (failed === 0) showDoneReport(savedTotal || completed, totalBytes, stats, false);
      else if (completed > 0) showError(failed + "개 실패 (" + completed + "개 성공)");
      else showError("업로드 실패");
    },
    onError: (e) => { try { console.warn("[box-upload] engine error", e); } catch (_) {} },
  });

  files.forEach(f => uploader.add(f, { subfolder: "" }));
  uploader.start();
}
