/**
 * 캐치박스 v2 모바일 채팅 — mobile.js
 * 보관형 채팅: 썸네일, 텍스트/링크, 복사/삭제, 히스토리 복원
 */
(function () {
  "use strict";

  // Phase 6-U50: LAN Token Gate bind 는 _별도 파일_ (lan-token-bind.js) 로 추출.
  //   mobile.html 의 <script> 첫 번째 로 로드 → uploader.js 보다 _먼저_ 적용.

  var $chat = document.getElementById("chat");
  var $plusBtn = document.getElementById("plus-btn");
  var $textarea = document.getElementById("chat-textarea");
  var $sendBtn = document.getElementById("send-btn");

  /* Phase 6-U110 (2026-05-27): 가짜 cursor blink _영구_ 표시 (메신저 톤 생동감).
     focus() 호출 X → 모바일 OS 키보드 자동 호출 안 됨.
     사용자가 textarea 터치 시 → native focus → CSS :focus-within 으로 가짜 cursor 자동 숨김
     (진짜 native cursor 표시). 클래스 제거 안 함 — blur 후 다시 가짜 cursor 재등장. */
  (function _bindCursorHint() {
    if (!$textarea) return;
    var wrap = $textarea.closest(".ci-input-wrap");
    if (!wrap) return;
    wrap.classList.add("is-cursor-hint");
  })();

  var BOT_NAME = "몽이";
  var WS_PATH = "/api/ws/mobile";
  var BASE = location.origin;
  var DEBUG = true;
  // v5.3 (2026-04-26): 더 strict 한 URL 매칭 — 공백/꺾쇠/따옴표 등에서 멈춤
  // (기존 [^\s]+ 는 한국어 텍스트가 URL 끝에 붙으면 함께 먹는 사례 발생)
  var URL_RE = /(https?:\/\/[^\s<>"'　]+)/gi;

  // v2.x: 리모컨 세션용 stable device_id (최초 1회 생성 후 localStorage 보관)
  var DEVICE_ID = (function(){
    try {
      var k = "catchbox_device_id";
      var v = localStorage.getItem(k);
      if (!v) {
        if (window.crypto && crypto.randomUUID) v = crypto.randomUUID();
        else v = "dev-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2,10);
        localStorage.setItem(k, v);
      }
      return v;
    } catch(_) {
      return "dev-" + Date.now().toString(36);
    }
  })();

  // v2.x: YouTube URL 판정
  // - 단일 영상: watch?v= 또는 youtu.be/<id>
  // - 채널/재생목록: 위를 제외한 모든 YouTube 도메인 URL (policy: PC-only)
  // v2.x: Shorts 및 music.youtube.com watch 도 단일 영상으로 인정
  //   - youtube.com/watch?v=ID            (+ www./m./music.)
  //   - youtu.be/ID
  //   - youtube.com/shorts/ID             (+ www./m.)
  var YT_SINGLE_RE = /^https?:\/\/(?:(?:www|m|music)\.)?(?:youtube\.com\/(?:watch\?[^#\s]*v=|shorts\/)|youtu\.be\/)[\w-]+/i;
  var YT_HOST_RE = /^https?:\/\/(?:[\w-]+\.)?(?:youtube\.com|youtu\.be)\//i;
  // v2.x: YouTube 라이브는 저장 불가 — 일반 링크처럼 프리뷰만 표시
  var YT_LIVE_RE = /^https?:\/\/(?:(?:www|m)\.)?youtube\.com\/live\//i;
  function _isYtSingleUrl(u) { return !!(u && YT_SINGLE_RE.test(u)); }
  function _isYtUrl(u) { return !!(u && YT_HOST_RE.test(u)); }
  function _isYtLiveUrl(u) { return !!(u && YT_LIVE_RE.test(u)); }
  function _isYtChannelOrPlaylistUrl(u) {
    // 라이브 URL 은 channel/playlist 안내 대상에서도 제외
    return _isYtUrl(u) && !_isYtSingleUrl(u) && !_isYtLiveUrl(u);
  }

  // v2.x: 활성 원격 다운로드 카드 추적 (task_id → DOM element id)
  var _remoteDlByTask = Object.create(null);
  // request_id (PC에서 task_id 확정 전 대응) → DOM element id
  var _remoteDlByReq = Object.create(null);

  var DL_DOMAINS = [
    "youtube.com","youtu.be","music.youtube.com","instagram.com","tiktok.com",
    "facebook.com","fb.watch","twitter.com","x.com","vimeo.com","dailymotion.com",
    "soundcloud.com","naver.com","kakao.com","sbs.co.kr","jtbc.co.kr","mbn.co.kr",
    "sooplive.com","afreecatv.com"
  ];

  function _isDlUrl(url) {
    try {
      var h = new URL(url).hostname.toLowerCase().replace(/^www\./,"").replace(/^m\./,"");
      for (var i = 0; i < DL_DOMAINS.length; i++)
        if (h === DL_DOMAINS[i] || h.endsWith("." + DL_DOMAINS[i])) return true;
    } catch(_){}
    return false;
  }

  // ── 유틸 ──
  function esc(s) { return String(s).replace(/&/g,"&amp;").replace(/</g,"&lt;").replace(/>/g,"&gt;").replace(/"/g,"&quot;"); }
  function fmtSize(b) {
    if (b<1024) return b+" B"; if (b<1048576) return (b/1024).toFixed(1)+" KB";
    if (b<1073741824) return (b/1048576).toFixed(1)+" MB"; return (b/1073741824).toFixed(2)+" GB";
  }
  function timeNow() {
    var d=new Date(),h=d.getHours(),m=d.getMinutes(),ap=h<12?"오전":"오후";
    if(h>12)h-=12;if(h===0)h=12; return ap+" "+h+":"+String(m).padStart(2,"0");
  }
  function _timeISO(iso) {
    try { var d=new Date(iso); if(isNaN(d.getTime()))return"";
      var h=d.getHours(),m=d.getMinutes(),ap=h<12?"오전":"오후";
      if(h>12)h-=12;if(h===0)h=12; return ap+" "+h+":"+String(m).padStart(2,"0");
    } catch(_){return"";}
  }
  // Phase 6-U91 (2026-05-27): scrollB 가 _프로그래밍적_ 으로 scrollTop 변경하면
  //   scroll event 가 발화돼 _body.chat-scrolling_ 토글 → 메시지 추가마다 헤더 깜빡임.
  //   _suppress flag_ 로 _다음 scroll event 1회_ 무시 (사용자 손가락 scroll 만 처리).
  // Phase 6-U94 (2026-05-27): _removeEmptyState 호출 _제거_ — CSS `:has()` 가 hide 처리.
  //   원인: 진입 직후 scrollB() 호출 → empty-state DOM 영구 제거 → 메시지 없어도 복원 X.
  //   외부 AI 답변 일치: JS remove 는 redundant, CSS hide 만으로 충분.
  var _suppressScrollUntil = 0;
  function scrollB() {
    _suppressScrollUntil = Date.now() + 80;  // 80ms 동안 들어오는 scroll event 무시
    requestAnimationFrame(function(){$chat.scrollTop=$chat.scrollHeight;});
  }

  function _renderLinked(text) {
    var e = esc(text);
    // v5.3 (2026-04-26): URL 추출 시 끝의 흔한 문장부호를 a 태그 _밖_ 으로 분리.
    //   "https://example.com." 처럼 끝에 점/괄호 있으면 점은 평문으로.
    e = e.replace(URL_RE, function(u){
      var trail = '';
      // 끝의 .,;:!?)>"' 를 떼어내서 평문으로 처리
      var m = /^(.+?)([.,;:!?)\]>"']+)$/.exec(u);
      if (m) { u = m[1]; trail = m[2]; }
      return '<a class="msg-link" href="' + u + '" target="_blank" rel="noopener">' + u + '</a>' + trail;
    });
    // 줄바꿈 명시적 <br> — \n 이 esc 후에도 보존되지만 HTML 디폴트 white-space 에서
    // 무시될 수 있으므로 명시 변환. URL 뒤 텍스트가 a 태그에 빨려들지 않도록 분리 보장.
    e = e.replace(/\r?\n/g, '<br>');
    return e;
  }

  // ── OG 프리뷰 fetch + 링크 버블 (텔레그램 스타일) ──
  var _mobOgId=0;
  function _fetchOgAndAppend(url, ogZoneId) {
    fetch(BASE+"/api/og-preview",{method:"POST",headers:{"Content-Type":"application/json"},body:JSON.stringify({url:url})})
      .then(function(r){return r.json();})
      .then(function(res){
        var zone=document.getElementById(ogZoneId); if(!zone)return;
        if(res.success&&res.data){
          zone.innerHTML=_buildMobOgHtml(res.data,url);
        } else {
          zone.innerHTML=""; // OG 실패 → 빈칸 (링크만 유지)
        }
        // v2.x: YouTube 단일 영상이면 원격 다운로드 액션 영역 장착
        _maybeMountRemoteDl(zone, url);
        scrollB();
      })
      .catch(function(){
        var zone=document.getElementById(ogZoneId); if(zone)zone.innerHTML="";
      });
  }

  // ── v2.x: 모바일 원격 다운로드 (리모컨 UI) ──────────────────────────
  // 제품 정책: 모바일 원격 다운로드는 YouTube 단일 영상/MP3/자막만.
  // 채널/재생목록은 PC 전용 — OG 프리뷰 + 안내 문구만 노출 (저장 버튼 없음).
  // v2.x: 기본값은 안전하게 720p, 상한은 PC와 동일한 범위(최대 4K)까지 허용.
  // MP3/자막은 quality를 비우고 전송하므로 여기 선택은 video 모드에만 영향.
  var MOB_DEFAULT_QUALITY = "720p";

  // V3 MOBILE-V3-UNIFY: 자동 다운로드 전역 토글
  //   - PC 기준 1개 설정(auto_catch_enabled)을 그대로 따른다.
  //   - 디바이스별 모바일 전용 토글 UI는 만들지 않는다.
  //   - dedupe 는 반드시 WeakSet<area DOM> — 같은 URL 재입력은 재발동해야 하므로 URL 기반 금지.
  var _mobAutoCatchEnabled = true;                    // 초기값은 ON, init 시 서버에서 동기화
  var _mobAutoCatchFired   = new WeakSet();           // per-card/per-render dedupe
  function _fetchAutoCatchFlag() {
    try {
      fetch(BASE + "/api/auto-catch").then(function(r){ return r.json(); }).then(function(res){
        if (res && typeof res.enabled === "boolean") _mobAutoCatchEnabled = res.enabled;
      }).catch(function(){});
    } catch(_) {}
  }
  var MOB_QUALITY_CHOICES = ["360p","480p","720p","1080p","1440p","2160p","best"];
  var MOB_QUALITY_LABELS = {
    "360p": "360p",
    "480p": "480p",
    "720p": "720p (기본)",
    "1080p": "1080p (FHD)",
    "1440p": "1440p (2K)",
    "2160p": "2160p (4K)",
    "best":  "최고 화질"
  };

  function _mountQualityBadge(zone, area, url) {
    // YouTube 단일 영상만 대상. OG 썸네일 우측 상단에 품질 배지를 띄운다.
    if (!_isYtSingleUrl(url)) return;
    var imgBox = zone.querySelector(".og-card-img");
    if (!imgBox) return;
    if (imgBox.querySelector(".quality-badge")) return;
    imgBox.style.position = "relative";
    var badge = document.createElement("button");
    badge.type = "button";
    badge.className = "quality-badge";
    badge.textContent = MOB_DEFAULT_QUALITY;
    badge.setAttribute("aria-label", "화질 선택");
    badge.addEventListener("click", function(ev){
      ev.stopPropagation();
      ev.preventDefault();
      _openQualityPicker(badge, area);
    });
    imgBox.appendChild(badge);
  }

  function _openQualityPicker(badge, area) {
    var current = (area && area.dataset.quality) || badge.textContent || MOB_DEFAULT_QUALITY;
    var overlay = document.createElement("div");
    overlay.className = "quality-modal-overlay active";
    var inner =
      '<div class="quality-modal" role="dialog">' +
        '<div class="quality-modal-title">화질 선택</div>' +
        '<div class="quality-modal-sub">영상 다운로드에만 적용됩니다</div>';
    for (var i = 0; i < MOB_QUALITY_CHOICES.length; i++) {
      var q = MOB_QUALITY_CHOICES[i];
      var lbl = MOB_QUALITY_LABELS[q] || q;
      inner += '<button type="button" class="quality-opt'+(q===current?' active':'')+
               '" data-q="'+q+'">'+lbl+'</button>';
    }
    inner += '<button type="button" class="quality-cancel">취소</button></div>';
    overlay.innerHTML = inner;
    function close(){ if(overlay.parentNode) overlay.parentNode.removeChild(overlay); }
    overlay.addEventListener("click", function(ev){
      if (ev.target === overlay) { close(); return; }
      var opt = ev.target.closest ? ev.target.closest(".quality-opt") : null;
      if (opt) {
        var q = opt.getAttribute("data-q");
        badge.textContent = q;
        if (area) area.dataset.quality = q;
        close();
        return;
      }
      if (ev.target.closest && ev.target.closest(".quality-cancel")) close();
    });
    document.body.appendChild(overlay);
  }

  function _maybeMountRemoteDl(zone, url) {
    if (!zone) return;
    // 이미 장착돼 있으면 스킵 (재진입 방지)
    if (
      zone.querySelector(".remote-dl-area") ||
      zone.querySelector(".remote-dl-notice")
    ) return;
    // v2.x: YouTube 라이브는 저장 불가 — 일반 링크처럼 프리뷰만. 어떤 액션도 장착하지 않음.
    if (_isYtLiveUrl(url)) return;
    // 채널/재생목록 → PC-only 안내만
    if (_isYtChannelOrPlaylistUrl(url)) {
      var notice = document.createElement("div");
      notice.className = "remote-dl-notice";
      notice.innerHTML =
        '<span class="rdl-notice-icon">💻</span>' +
        '<span class="rdl-notice-text"><b>채널·재생목록 전체 저장은 PC 캐치박스에서 지원합니다.</b></span>';
      zone.appendChild(notice);
      return;
    }
    if (!_isYtSingleUrl(url)) return;
    var area = document.createElement("div");
    area.className = "remote-dl-area";
    area.dataset.url = url;
    area.dataset.quality = MOB_DEFAULT_QUALITY;  // v2.x: 기본 720p
    area.innerHTML =
      '<div class="remote-dl-actions">' +
        '<button type="button" class="remote-dl-btn video" data-mode="video">⬇ 영상</button>' +
        '<button type="button" class="remote-dl-btn audio" data-mode="audio">🎵 MP3</button>' +
        '<button type="button" class="remote-dl-btn transcript" data-mode="transcript">📝 자막</button>' +
      '</div>' +
      '<div class="remote-dl-hint-off" style="display:none;">PC 연결 시 저장 가능</div>' +
      '<div class="remote-dl-status"><div class="rdl-label">대기 중</div><div class="rdl-bar"><div class="rdl-bar-fill"></div></div></div>';
    zone.appendChild(area);
    // 클릭 핸들러 — 영역 기준으로 위임 (OG 카드 onclick(window.open)과 이벤트 전파 차단)
    area.addEventListener("click", function(ev){
      var btn = ev.target.closest ? ev.target.closest(".remote-dl-btn") : null;
      if (!btn || btn.disabled) return;
      ev.stopPropagation();
      ev.preventDefault();
      _startRemoteDl(btn.getAttribute("data-mode"), url, area);
    });
    _refreshRemoteDlArea(area);
    // OG 썸네일에 화질 선택 배지(영상 전용)
    _mountQualityBadge(zone, area, url);

    // V3 MOBILE-V3-UNIFY: 단일 YouTube / Shorts 자동 캐치
    //   - PC 전역 설정(_mobAutoCatchEnabled) 이 OFF 면 진입 차단
    //   - PC 미연결 시 진입 차단 (_connState !== "ok")
    //   - 이미 진행 중인 카드(area.dataset.taskId) 진입 차단
    //   - per-card dedupe: WeakSet<area>. 같은 URL 재입력은 새 area 가 생기므로 재발동 가능.
    //   - 항상 "video" 모드. mp3/자막은 수동 버튼으로만.
    try {
      if (
        _mobAutoCatchEnabled &&
        _connState === "ok" &&
        !area.dataset.taskId &&
        !_mobAutoCatchFired.has(area)
      ) {
        _mobAutoCatchFired.add(area);
        _log("[AutoCatch] single YouTube →", url);
        _startRemoteDl("video", url, area);
      }
    } catch (e) {
      _log("[AutoCatch] error:", e);
    }
  }

  function _refreshRemoteDlArea(area) {
    if (!area) return;
    // 이미 진행/완료 상태면 연결 상태 변화와 무관 — 그대로 둠
    var status = area.querySelector(".remote-dl-status");
    if (status && status.classList.contains("active")) return;
    var connected = (_connState === "ok");
    var btns = area.querySelectorAll(".remote-dl-btn");
    for (var i = 0; i < btns.length; i++) btns[i].disabled = !connected;
    var hint = area.querySelector(".remote-dl-hint-off");
    if (hint) hint.style.display = connected ? "none" : "block";
  }

  function _refreshAllRemoteDlAreas() {
    var areas = document.querySelectorAll(".remote-dl-area");
    for (var i = 0; i < areas.length; i++) _refreshRemoteDlArea(areas[i]);
  }

  function _genReqId() {
    if (window.crypto && crypto.randomUUID) return "mob-" + crypto.randomUUID();
    return "mob-" + Date.now().toString(36) + "-" + Math.random().toString(36).slice(2, 10);
  }

  function _rdlSetStatus(area, label, opts) {
    if (!area) return;
    var status = area.querySelector(".remote-dl-status");
    var actions = area.querySelector(".remote-dl-actions");
    var hint = area.querySelector(".remote-dl-hint-off");
    if (actions) actions.style.display = "none";
    if (hint) hint.style.display = "none";
    if (!status) return;
    status.classList.add("active");
    status.classList.remove("done","error");
    var lbl = status.querySelector(".rdl-label");
    var fill = status.querySelector(".rdl-bar-fill");
    if (lbl) lbl.textContent = label;
    var pct = (opts && typeof opts.pct === "number") ? opts.pct : null;
    if (fill && pct !== null) fill.style.width = Math.max(0, Math.min(100, pct)) + "%";
    if (opts && opts.done) { status.classList.add("done"); if (fill) fill.style.width = "100%"; }
    if (opts && opts.error) { status.classList.add("error"); if (fill) fill.style.width = "100%"; }
  }

  function _startRemoteDl(mode, url, area) {
    if (!area || !mode || !url) return;
    if (_connState !== "ok") { showToast("PC와 연결 후 다시 시도해주세요"); return; }
    var reqId = _genReqId();
    area.dataset.requestId = reqId;
    _remoteDlByReq[reqId] = area;
    // v2.x: 영상 모드에만 화질 적용. MP3/자막은 빈 문자열로 PC 기본값 사용.
    var quality = (mode === "video") ? (area.dataset.quality || MOB_DEFAULT_QUALITY) : "";
    _rdlSetStatus(area, "PC에 요청 중...", { pct: 0 });
    fetch(BASE + "/api/mobile-remote-download", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ url: url, mode: mode, quality: quality, request_id: reqId }),
    }).then(function(r){ return r.json(); }).then(function(res){
      if (!res || !res.success) {
        _rdlSetStatus(area, "❌ " + ((res && res.error) || "요청 실패"), { error: true });
        delete _remoteDlByReq[reqId];
        return;
      }
      if (res.task_id) {
        area.dataset.taskId = res.task_id;
        _remoteDlByTask[res.task_id] = area;
      }
      _rdlSetStatus(area, "PC에서 다운로드 준비 중...", { pct: 3 });
    }).catch(function(err){
      _log("remote-dl fetch err:", err);
      _rdlSetStatus(area, "❌ 네트워크 오류", { error: true });
      delete _remoteDlByReq[reqId];
    });
  }

  function _rdlModeLabel(mode) {
    if (mode === "audio") return "MP3";
    if (mode === "transcript") return "자막";
    return "영상";
  }

  // V3 FIX (Packet D): file_send 도착 확인용 5초 fallback 타이머
  //   - key: task_id || request_id
  //   - completed 이벤트가 와도 즉시 area 매핑을 제거하지 않고 5초 대기
  //   - 5초 내 file_send 가 렌더되면 타이머는 _markRemoteFileSendRendered 에서 해제
  //   - 5초를 넘기면 "파일 도착을 확인하지 못했어요" 오류/복구 카드 렌더
  var _remoteArriveTimers = {};

  function _clearArriveTimer(key){
    if(!key) return;
    var tid = _remoteArriveTimers[key];
    if(tid){ clearTimeout(tid); delete _remoteArriveTimers[key]; }
  }

  function _scheduleArriveTimeout(data, area){
    var key = data.task_id || data.request_id || "";
    if(!key) return;
    _clearArriveTimer(key);
    var snap = {
      task_id: data.task_id || "",
      request_id: data.request_id || "",
      source_url: (area && area.dataset && area.dataset.url) || data.source_url || "",
      mode: data.mode || "video",
    };
    _remoteArriveTimers[key] = setTimeout(function(){
      delete _remoteArriveTimers[key];
      // 5초가 지나서도 file_send 가 도착하지 않은 경우 → 오류 톤 카드
      _renderRemoteArriveTimeout(snap);
      // area 매핑 최종 정리
      if(snap.task_id) delete _remoteDlByTask[snap.task_id];
      if(snap.request_id) delete _remoteDlByReq[snap.request_id];
    }, 5000);
  }

  function _renderRemoteArriveTimeout(snap){
    // 성공 카드처럼 보이면 안 된다 — 오류/복구 톤으로만 렌더
    var urlAttr = esc(snap.source_url || "");
    var html =
      '<div class="remote-arrive-timeout" data-source-url="'+urlAttr+'">' +
        '<div class="rdl-err-icon">⚠️</div>' +
        '<div class="rdl-err-body">' +
          '<div class="rdl-err-title">파일 도착을 확인하지 못했어요</div>' +
          '<div class="rdl-err-sub">PC 다운로드는 끝났지만, 모바일로 파일이 전달되지 않았습니다.</div>' +
          (snap.source_url
            ? '<button class="rdl-retry-btn" data-retry-url="'+urlAttr+'" data-retry-mode="'+esc(snap.mode||"video")+'">다시 받기</button>'
            : '') +
        '</div>' +
      '</div>';
    addBotMsg(html);
  }

  function _renderRemoteSendError(data){
    var url = (data && data.source_url) || "";
    var urlAttr = esc(url);
    var errTxt = esc(data && data.error ? data.error : "파일 전송에 실패했어요");
    var html =
      '<div class="remote-arrive-timeout" data-source-url="'+urlAttr+'">' +
        '<div class="rdl-err-icon">⚠️</div>' +
        '<div class="rdl-err-body">' +
          '<div class="rdl-err-title">파일 전송에 실패했어요</div>' +
          '<div class="rdl-err-sub">'+errTxt+'</div>' +
          (url
            ? '<button class="rdl-retry-btn" data-retry-url="'+urlAttr+'" data-retry-mode="'+esc((data&&data.mode)||"video")+'">다시 받기</button>'
            : '') +
        '</div>' +
      '</div>';
    addBotMsg(html);
  }

  function _handleRemoteDlEvent(data) {
    // task_id 우선, 없으면 request_id로 fallback
    var area = (data.task_id && _remoteDlByTask[data.task_id]) ||
               (data.request_id && _remoteDlByReq[data.request_id]) || null;

    // failed(stage=send) 는 area 가 이미 사라졌을 수 있으므로 area 없이도 처리
    if (!area && data.type !== "remote_download_failed") return;

    // task_id가 처음 도착했을 때 매핑 보강
    if (area && data.task_id && !_remoteDlByTask[data.task_id]) {
      _remoteDlByTask[data.task_id] = area;
      area.dataset.taskId = data.task_id;
    }
    var modeLbl = _rdlModeLabel(data.mode || "video");
    switch (data.type) {
      case "remote_download_queued":
        _rdlSetStatus(area, "PC에서 " + modeLbl + " 준비 중...", { pct: 5 });
        break;
      case "remote_download_progress": {
        var p = typeof data.progress === "number" ? data.progress : 0;
        var tail = (data.speed ? " · " + data.speed : "");
        _rdlSetStatus(area, "PC에서 다운로드 중 · " + Math.floor(p) + "%" + tail, { pct: p });
        break;
      }
      case "remote_download_sending_back":
        _rdlSetStatus(area, "파일 전송 중...", { pct: 98 });
        break;
      case "remote_download_completed":
        // v2.x: OG 카드 상태는 "PC 작업 상태"만 표현. 모바일 도착은 file_send 카드에서 표시.
        _rdlSetStatus(area, "✅ PC 다운로드 완료", { done: true });
        // V3 FIX: 매핑을 즉시 지우지 말고, file_send 도착 확인용 5초 타이머 가동.
        //         file_send 가 먼저/나중에 도착하면 _markRemoteFileSendRendered 에서 해제 + 정리.
        _scheduleArriveTimeout(data, area);
        break;
      case "remote_download_failed": {
        var isSendStage = (data.stage === "send");
        if (area) {
          _rdlSetStatus(
            area,
            isSendStage ? "❌ 파일 전송 실패" : ("❌ 실패" + (data.error ? " · " + data.error : "")),
            { error: true }
          );
        }
        // send 단계 실패는 별도 오류 카드도 렌더
        if (isSendStage) {
          _clearArriveTimer(data.task_id || data.request_id || "");
          _renderRemoteSendError(data);
        }
        if (data.task_id) delete _remoteDlByTask[data.task_id];
        if (data.request_id) delete _remoteDlByReq[data.request_id];
        break;
      }
    }
  }

  // HTML 엔티티 디코딩 (OG 태그에서 &#39; &amp; 등이 올 수 있음)
  function _decEnt(str) {
    if(!str)return"";
    var ta=document.createElement("textarea"); ta.innerHTML=str; return ta.value;
  }

  var _SHOP_TYPES={"coupang":1,"gmarket":1,"11st":1};

  function _buildMobOgHtml(og, rawUrl) {
    var ogUrl=(og&&og.url)||rawUrl||"";
    var domain=esc(_decEnt((og&&og.domain)||""));
    var title=esc(_decEnt((og&&og.title)||""));
    var desc=esc(_decEnt((og&&og.description)||""));
    var imgSrc=(og&&og.image)||"";
    var price=esc(_decEnt((og&&og.price)||""));
    var brand=esc(_decEnt((og&&og.brand)||""));
    var siteType=(og&&og.site_type)||"";
    var pvLevel=(og&&og.preview_level)||"";
    // 유용한 정보가 하나라도 있으면 카드 렌더 (relaxed condition)
    // 쇼핑몰은 domain+siteType만 있어도 minimal 카드 표시
    var hasContent=title||desc||imgSrc||price;
    var isShopMin=!hasContent&&(siteType in _SHOP_TYPES)&&domain;
    if(!hasContent&&!isShopMin) return "";
    var su=esc(ogUrl);
    var isMin=(pvLevel==="minimal");
    var h='<div class="og-card'+(isMin?' og-card-minimal':'')+'" onclick="window.open(\''+su+'\',\'_blank\')">';
    if(imgSrc) h+='<div class="og-card-img"><img src="'+esc(imgSrc)+'" onerror="this.parentElement.style.display=\'none\'" /></div>';
    h+='<div class="og-card-body">';
    if(domain) h+='<div class="og-card-domain">'+domain+'</div>';
    if(title) h+='<div class="og-card-title">'+title+'</div>';
    if(desc) h+='<div class="og-card-desc">'+desc+'</div>';
    if(price) h+='<div class="og-card-price">'+price+(brand?' · '+brand:'')+'</div>';
    else if(brand) h+='<div class="og-card-price">'+brand+'</div>';
    h+='</div></div>';
    return h;
  }

  function _addLinkBubble(url, isUser, timeStr, sid) {
    var t=timeStr||timeNow();
    var id=sid||("mob-link-"+(++_mobOgId));
    var ogZoneId=id+"-og";
    var cls=isUser?"msg-row user":"msg-row";
    var bblCls=isUser?"msg-card":"msg-card";
    var su=esc(url);
    var row=document.createElement("div"); row.className=cls; row.dataset.sid=sid||""; row.id=id;
    row.innerHTML='<div class="'+bblCls+' link-bubble">'+
      '<a class="link-bubble-url" href="'+su+'" target="_blank" rel="noopener">'+su+'</a>'+
      '<div id="'+ogZoneId+'" class="link-bubble-og"><div class="og-loading"><span class="mob-dots">...</span></div></div>'+
      '</div><span class="msg-time">'+t+'</span>';
    $chat.appendChild(row); scrollB();
    _fetchOgAndAppend(url, ogZoneId);
    return id;
  }

  // 텍스트+URL 혼합 메시지 — 텍스트 표시 + 첫 번째 URL의 OG 카드
  function _addMsgWithOg(text, url, isUser, timeStr, sid) {
    var t=timeStr||timeNow();
    var id=sid||("mob-mixed-"+(++_mobOgId));
    var ogZoneId=id+"-og";
    var cls=isUser?"msg-row user":"msg-row";
    var bblCls=isUser?"msg-card":"msg-card";
    var row=document.createElement("div"); row.className=cls; row.dataset.sid=sid||""; row.id=id;
    row.innerHTML='<div class="'+bblCls+' link-bubble">'+
      '<div class="link-bubble-text">'+_renderLinked(text)+'</div>'+
      '<div id="'+ogZoneId+'" class="link-bubble-og"><div class="og-loading"><span class="mob-dots">...</span></div></div>'+
      '</div><span class="msg-time">'+t+'</span>';
    $chat.appendChild(row); scrollB();
    _fetchOgAndAppend(url, ogZoneId);
    return id;
  }

  // ── 토스트 ──
  var _toastTimer;
  function showToast(msg) {
    var t=document.getElementById("toast"); if(!t)return;
    t.textContent=msg; t.classList.add("show");
    clearTimeout(_toastTimer);
    _toastTimer=setTimeout(function(){t.classList.remove("show");},1800);
  }

  // ── 이미지 모달 (라이트박스: 단일/묶음 통합, 좌우 네비) ──
  var $imgModal=document.getElementById("img-modal");
  var $imgModalImg=document.getElementById("img-modal-img");
  var $imgModalPrev=document.getElementById("img-modal-prev");
  var $imgModalNext=document.getElementById("img-modal-next");
  var $imgModalCounter=document.getElementById("img-modal-counter");
  // 2026-05-23: 헤더에 [카운터 · 저장 · 전체 저장 · 닫기] — "선택/선택 저장" 제거.
  //   사용자 결정: 다운로드 동선 단순화. 단일은 [저장], 다수는 [전체 저장 (ZIP)].
  var $imgModalCounterTop = document.getElementById("img-modal-counter-top");
  var $imgModalDl = document.getElementById("img-modal-dl");
  var $imgModalDlAll = document.getElementById("img-modal-dlall");
  var _lbList = [];     // 현재 라이트박스 사진 배열
  var _lbIdx = 0;       // 현재 인덱스

  // ── 다운로드 헬퍼 (share_files 의 downloadFile 과 동일 패턴) ──
  //   웹에서 "갤러리 즉시 저장" 보장하는 표준 API 없음 → 단순 <a download> 만 사용.
  //   카톡/Safari/Chrome 각자의 다운로드 폴더 동작에 맡김.
  function _lbExtractName(src, fallbackIdx) {
    try {
      var clean = src.split("?")[0].split("#")[0];
      var name = clean.substring(clean.lastIndexOf("/") + 1);
      // blob: URL 은 path 가 UUID — _name 폴백.
      if (name && name.indexOf("blob:") !== 0) return decodeURIComponent(name);
    } catch (_) {}
    return "image_" + (fallbackIdx + 1);
  }
  // _lbList[idx] = {src, name, msgRef?} → src/name/msgRef 추출 헬퍼
  function _lbSrcOf(idx) {
    var it = _lbList[idx];
    if (!it) return "";
    return (typeof it === "string") ? it : it.src;
  }
  function _lbNameOf(idx) {
    var it = _lbList[idx];
    if (it && typeof it === "object" && it.name) return it.name;
    return _lbExtractName(_lbSrcOf(idx), idx);
  }
  function _lbMsgRefOf(idx) {
    var it = _lbList[idx];
    if (it && typeof it === "object" && it.msgRef) return it.msgRef;
    return _parseMsgRef(_lbSrcOf(idx));
  }
  // 라이트박스의 모든 (또는 일부) 항목에서 공통 msg_id 와 해당 indices 수집.
  //   ZIP API 가 1개 msg_id 만 받음 — 모든 항목이 같은 msg_id 여야 함.
  //   같은 _galleries[gid] 의 항목은 _thumbGrid 한 번 호출 = 한 msg_id 가정.
  function _lbCollectZipRefs(targetIdxs) {
    var msgId = null;
    var indices = [];
    for (var i = 0; i < targetIdxs.length; i++) {
      var ref = _lbMsgRefOf(targetIdxs[i]);
      if (!ref) return null;  // 하나라도 blob URL 이면 ZIP 불가
      if (msgId === null) msgId = ref.msg_id;
      else if (msgId !== ref.msg_id) return null;  // 메시지 섞이면 ZIP 불가
      indices.push(ref.idx);
    }
    return msgId ? { msg_id: msgId, indices: indices } : null;
  }
  function _lbDownloadOne(idx) {
    var src = _lbSrcOf(idx);
    if (!src) return;
    var a = document.createElement("a");
    a.href = src;
    a.download = _lbNameOf(idx);
    // 모바일 인앱 브라우저 호환 — target="_blank" 없이 단순 a click 가 가장 안정적.
    a.style.display = "none";
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
  }
  function _lbDownloadCurrent() {
    if (!_lbList.length) return;
    _lbDownloadOne(_lbIdx);
    showToast("저장 시작");
  }
  // ZIP 다운로드 — share_files 의 /share/{token}/zip 패턴, catchlink 버전.
  //   모바일 브라우저는 단순 a[download] 다중 호출 차단 (특히 인앱·iOS) →
  //   2장 이상 일괄 저장은 _서버 ZIP_ 이 유일한 안정 경로.
  function _lbDownloadZip(targetIdxs, labelN) {
    var refs = _lbCollectZipRefs(targetIdxs);
    if (!refs) {
      // blob URL (업로드 직후 새로고침 전) — 새로고침 안내
      showToast("새로고침 후 다시 시도해 주세요");
      return;
    }
    showToast("📦 ZIP 준비 중 · " + labelN + "장");
    fetch("/api/catchlink/zip", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(refs),
    })
    .then(function(r){
      if (!r.ok) throw new Error("zip http " + r.status);
      return r.blob();
    })
    .then(function(blob){
      var url = URL.createObjectURL(blob);
      var a = document.createElement("a");
      a.href = url;
      a.download = "CatchBox_" + labelN + "장.zip";
      a.style.display = "none";
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      setTimeout(function(){ URL.revokeObjectURL(url); }, 1000);
      showToast("다운로드 시작 · " + labelN + "장");
    })
    .catch(function(){
      showToast("ZIP 다운로드 실패");
    });
  }
  function _lbDownloadAll() {
    var all = [];
    for (var i = 0; i < _lbList.length; i++) all.push(i);
    if (all.length === 0) return;
    if (all.length === 1) {
      _lbDownloadOne(0);
      showToast("저장 시작");
      return;
    }
    _lbDownloadZip(all, all.length);
  }
  function _lbUpdateActions() {
    // 카운터 (헤더 + 하단 두 곳)
    var counterTxt = (_lbIdx + 1) + ' / ' + _lbList.length;
    if ($imgModalCounterTop) $imgModalCounterTop.textContent = counterTxt;
    $imgModalCounter.textContent = counterTxt;
    // "전체 저장" 은 _lbList 가 2장 이상일 때만 (1장은 "저장" 으로 충분)
    if ($imgModalDlAll) {
      $imgModalDlAll.style.display = (_lbList.length >= 2) ? "" : "none";
    }
  }

  function _lbShow(idx) {
    if (!_lbList.length) return;
    if (idx < 0) idx = 0;
    if (idx >= _lbList.length) idx = _lbList.length - 1;
    _lbIdx = idx;
    $imgModalImg.src = _lbSrcOf(idx);
    $imgModalPrev.disabled = (idx === 0);
    $imgModalNext.disabled = (idx === _lbList.length - 1);
    _lbUpdateActions();
  }
  function _lbClose() {
    $imgModal.classList.remove("active");
    $imgModal.classList.remove("has-nav");
    $imgModalImg.src = "";
    _lbList = [];
  }
  function _lbOpen(list, idx) {
    _lbList = list.slice();
    if (_lbList.length > 1) $imgModal.classList.add("has-nav");
    else $imgModal.classList.remove("has-nav");
    _lbShow(idx || 0);
    $imgModal.classList.add("active");
  }

  document.getElementById("img-modal-close").addEventListener("click", _lbClose);
  $imgModalPrev.addEventListener("click", function(e){ e.stopPropagation(); _lbShow(_lbIdx - 1); });
  $imgModalNext.addEventListener("click", function(e){ e.stopPropagation(); _lbShow(_lbIdx + 1); });
  $imgModalDl.addEventListener("click", function(e){ e.stopPropagation(); _lbDownloadCurrent(); });
  if ($imgModalDlAll) {
    $imgModalDlAll.addEventListener("click", function(e){ e.stopPropagation(); _lbDownloadAll(); });
  }
  $imgModal.addEventListener("click", function(e){
    // 배경/이미지 탭으로 닫기. 네비/헤더 버튼은 자체 stopPropagation.
    if (e.target === $imgModal || e.target === $imgModalImg) _lbClose();
  });
  // 키보드 좌우 ← →, ESC
  document.addEventListener("keydown", function(e){
    if (!$imgModal.classList.contains("active")) return;
    if (e.key === "Escape") _lbClose();
    else if (e.key === "ArrowLeft") _lbShow(_lbIdx - 1);
    else if (e.key === "ArrowRight") _lbShow(_lbIdx + 1);
  });
  // 터치 스와이프 (좌→우 = prev, 우→좌 = next)
  var _lbTouchX = 0;
  $imgModalImg.addEventListener("touchstart", function(e){ _lbTouchX = e.touches[0].clientX; }, {passive: true});
  $imgModalImg.addEventListener("touchend", function(e){
    var dx = e.changedTouches[0].clientX - _lbTouchX;
    if (Math.abs(dx) < 40) return;  // 단순 탭/홀드는 무시
    _lbShow(_lbIdx + (dx < 0 ? 1 : -1));
  }, {passive: true});

  function openImgModal(src, name) {
    _lbOpen([{ src: src, name: name || "" }], 0);
  }

  // ── 메시지 렌더링 ──
  var _msgIdCounter=0;

  function _makeMsgId(sessionId) { return sessionId || ("msg-"+(++_msgIdCounter)); }

  // Phase 6-U82 (2026-05-27): tl-row + tl-bubble 클래스 추가 — renderCatchlinkMessage
  //   와 동일 패턴. _이전_ msg-card 만 = 흰 배경 (PC 트레이뷰 blue-50 과 다름). 새로고침 시
  //   renderCatchlinkMessage 가 그리는 카드는 정상 (tl-bubble 있음). 즉시 추가도 통일.
  function addBotMsg(html,timeStr,sid) {
    var t=timeStr||timeNow(); var id=_makeMsgId(sid);
    var row=document.createElement("div"); row.className="msg-row tl-row"; row.dataset.sid=sid||"";
    row.id=id;
    row.innerHTML='<div class="msg-card tl-bubble">'+html+'</div><span class="msg-time tl-meta">'+t+'</span>';
    $chat.appendChild(row); scrollB();
  }

  function addUserMsg(html,timeStr,sid) {
    var t=timeStr||timeNow(); var id=_makeMsgId(sid);
    var row=document.createElement("div"); row.className="msg-row user tl-row"; row.dataset.sid=sid||"";
    row.id=id;
    row.innerHTML='<div class="msg-card tl-bubble">'+html+'</div><span class="msg-time tl-meta">'+t+'</span>';
    $chat.appendChild(row); scrollB();
  }

  // ── 이미지 썸네일 렌더 ──
  // 2026-05-21: src = 화면 표시용 (thumb_url 가능), fullSrc = 클릭 시 라이트박스에 띄울 풀 URL.
  //   fullSrc 미지정 시 src 와 동일 (기존 호출처 호환).
  // 2026-05-23: data-name 추가 — 라이트박스에서 다운로드 시 원본 파일명 보존.
  //   blob URL 은 path 에 파일명 없음 → name 없이 저장하면 "image_1" 같은 폴백.
  function _thumbSingle(src, name, size, fullSrc) {
    var clickUrl = fullSrc || src;
    var dataName = name ? ' data-name="'+esc(name)+'"' : '';
    return '<div class="thumb-single"><img src="'+esc(src)+'" data-full="'+esc(clickUrl)+'"'+dataName+' alt="" loading="lazy" decoding="async" onclick="window._openImg(this.dataset.full, this.dataset.name)" /></div>'+
      '<div class="thumb-meta">'+esc(name)+(size?' · '+fmtSize(size):'')+'</div>';
  }

  // 2026-06-05: 영상 = 썸네일(첫 프레임) + 인라인 재생. (코덱 문제 해결 → hub 처럼 video src 직접 재생)
  //   preload="metadata" → 브라우저가 첫 프레임을 poster 로 표시(영상 디코딩 최소). 클릭=재생.
  function _videoSingle(url, name, size) {
    var full = url || '';
    if (full && !/^https?:/.test(full)) full = BASE + full;
    return '<div class="thumb-single"><video src="'+esc(full)+'#t=0.1" preload="metadata" playsinline controls></video></div>'+
      '<div class="thumb-meta">'+esc(name||'영상')+(size?' · '+fmtSize(size):'')+'</div>';
  }

  // 1B-fix-3 (2026-04-18): 4장 초과 시 +N 오버레이가 이미지 onclick 을 차단해
  //   4번째 이후 사진을 볼 수 없던 버그 수정. 오버레이 자체에 onclick 을 걸어
  //   전체 이미지 갤러리 모달을 띄운다 (gid 로 원본 배열 참조).
  window._galleries = window._galleries || {};

  // 2026-05-23: 서버 URL `/api/catchlink/file/{msg_id}/{idx}` 파싱 — ZIP 다운로드용 msgRef 추출.
  function _parseMsgRef(src) {
    if (typeof src !== "string") return null;
    var m = src.match(/\/api\/catchlink\/file\/([A-Za-z0-9_\-]+)\/(\d+)(?:[?#]|$)/);
    if (!m) return null;
    return { msg_id: m[1], idx: parseInt(m[2], 10) };
  }

  function _allocGid() {
    return 'g' + Date.now() + '_' + Math.floor(Math.random()*10000);
  }

  function _thumbGrid(sources, total, gidOverride) {
    var gid = gidOverride || _allocGid();
    // 2026-05-21: sources = [{src: full URL, thumb?: thumbnail URL, name?: 원본 파일명}, ...]
    //   gallery (라이트박스 네비) 는 full URL 기준. 표시는 thumb 우선 (없으면 full).
    // 2026-05-23: name + msgRef 도 저장 — name 은 다운로드 파일명, msgRef 는 ZIP API 키.
    window._galleries[gid] = sources.map(function(s){
      return {
        src: s.src,
        name: s.name || "",
        msgRef: s.msgRef || _parseMsgRef(s.src),  // 서버 URL 이면 자동 파싱
      };
    });
    var isBundle = total >= 5;
    var show = isBundle ? sources.slice(0,1) : sources.slice(0,4);
    var html = '<div class="thumb-grid' + (isBundle ? ' bundle' : '') + '">';
    for (var i=0;i<show.length;i++) {
      var isOverflow = isBundle ? (i === 0) : (i===3 && total>4);
      var handler = isBundle
        ? "window._openAlbum('" + gid + "')"
        : "window._openGalleryAt('" + gid + "', " + i + ")";
      var displayUrl = show[i].thumb || show[i].src;  // 썸네일 우선
      html += '<div class="thumb-grid-cell" onclick="'+handler+'">';
      html += '<img src="'+esc(displayUrl)+'" alt="" loading="lazy" decoding="async" />';
      if (isOverflow) {
        // Phase 6-U71 (2026-05-26): bundle = 본인 포함 총 개수 (사용자 의도).
        //   _이전_ total-1 = 본인 제외 → 500장 업로드 시 "+499" 표시 (헷갈림).
        //   _이제_ total 그대로 = "+500장" (전체 개수). 4장 이하 그리드는 마지막 셀의
        //   +N 패턴 유지 (이미 보이는 3장 + 추가 N장).
        var more = isBundle ? total : (total - 4);
        html += '<div class="thumb-grid-more">+' + more + '장</div>';
      }
      html += '</div>';
    }
    html+='</div>';
    return html;
  }

  window._openImg = function(src, name) { openImgModal(src, name); };

  // 2026-05-21: 갤러리 인덱스로 라이트박스 열기 (좌우 네비 가능).
  //   4장 이하 그리드 셀에서 직접 호출.
  window._openGalleryAt = function(gid, idx) {
    var srcs = (window._galleries || {})[gid];
    if (!srcs || !srcs.length) return;
    _lbOpen(srcs, idx || 0);
  };
  // 하위호환 — 기존 호출처는 idx 0 부터 시작.
  window._openGallery = function(gid) { window._openGalleryAt(gid, 0); };

  // 2026-05-21: 5장 이상 묶음 — 앨범 그리드 먼저 보여주고 탭한 사진의 인덱스로 라이트박스.
  //   100장 보낼 때 라이트박스에서 next 100번 누르는 일 없게.
  window._openAlbum = function(gid) {
    var srcs = (window._galleries || {})[gid];
    if (!srcs || !srcs.length) return;
    var overlay = document.createElement('div');
    overlay.className = 'gallery-modal-overlay active';
    var imgsHtml = '';
    for (var i = 0; i < srcs.length; i++) {
      // srcs[i] = {src, name} (2026-05-23) 또는 legacy string (안전 폴백)
      var s = (typeof srcs[i] === "string") ? srcs[i] : srcs[i].src;
      imgsHtml += '<img data-idx="'+i+'" src="'+esc(s)+'" alt="" loading="lazy" />';
    }
    overlay.innerHTML =
      '<div class="gallery-modal-inner">' +
        '<button class="gallery-modal-close" type="button" aria-label="닫기">&times;</button>' +
        '<div class="gallery-modal-hint">탭해서 크게 보기 ('+srcs.length+'장)</div>' +
        '<div class="gallery-grid">' + imgsHtml + '</div>' +
      '</div>';
    function _closeAlbum() {
      if (overlay.parentNode) overlay.parentNode.removeChild(overlay);
    }
    overlay.addEventListener('click', function(e){
      if (e.target === overlay || e.target.classList.contains('gallery-modal-close')) _closeAlbum();
    });
    // 이미지 탭 → 그 인덱스로 라이트박스 (앨범은 닫음)
    var imgs = overlay.querySelectorAll('.gallery-grid img');
    for (var j = 0; j < imgs.length; j++) {
      imgs[j].addEventListener('click', function(e){
        e.stopPropagation();
        var idx = parseInt(this.getAttribute('data-idx'), 10) || 0;
        _closeAlbum();
        window._openGalleryAt(gid, idx);
      });
    }
    document.body.appendChild(overlay);
  };

  // ── 서버 이미지 URL ──
  function _inboxUrl(savedPath, fileName) {
    // savedPath = "C:\...\data\mobile_inbox\subfolder" → inbox 상대경로 추출
    var idx = savedPath.replace(/\\/g,"/").indexOf("mobile_inbox/");
    if (idx===-1) idx = savedPath.replace(/\\/g,"/").indexOf("mobile_inbox");
    var rel = "";
    if (idx!==-1) {
      rel = savedPath.replace(/\\/g,"/").substring(idx+"mobile_inbox/".length);
    }
    if (rel && !rel.endsWith("/")) rel += "/";
    return BASE + "/api/mobile-chat/inbox-file/" + encodeURIComponent(rel + fileName).replace(/%2F/g,"/");
  }

  // ── 파일 카드 (비이미지) — 2단계 UX: 저장 전 / 저장 완료 ──
  // V3 STEP5: /api/mobile/download/{encoded_rel}?... → rel 디코드
  //   실패 시 null 반환. 저장/기기에서 열기 로직에는 영향 없음.
  function _extractRelFromMobileDownloadUrl(url) {
    if (!url) return null;
    try {
      var s = String(url);
      var noQs = s.split("?")[0].split("#")[0];
      var marker = "/api/mobile/download/";
      var idx = noQs.indexOf(marker);
      if (idx < 0) return null;
      var encRel = noQs.slice(idx + marker.length);
      if (!encRel) return null;
      // 슬래시 보존 경로 단위 디코드
      return encRel.split("/").map(function (seg) {
        try { return decodeURIComponent(seg); } catch (_) { return seg; }
      }).join("/");
    } catch (_) { return null; }
  }

  // V3 STEP5: 확장자 기반 playable 판정. CatchBoxPlayer 가 있으면 위임.
  function _isPlayableName(name) {
    try {
      if (window.CatchBoxPlayer && typeof CatchBoxPlayer.isPlayable === "function") {
        return !!CatchBoxPlayer.isPlayable(name);
      }
    } catch (_) {}
    return false;
  }

  // V3 STEP5: 재생 버튼 클릭 → 오버레이 플레이어. 자동재생 금지.
  window._mobPlayInline = function (cid) {
    try {
      var card = document.getElementById(cid);
      if (!card) return;
      var rel = card.getAttribute("data-rel") || "";
      if (!rel) {
        var url = card.getAttribute("data-url") || "";
        rel = _extractRelFromMobileDownloadUrl(url) || "";
      }
      if (!rel) { console.warn("[VaultPlayer] rel 추출 실패"); return; }
      var nameEl = card.querySelector(".file-card-name");
      var title  = nameEl ? (nameEl.getAttribute("title") || nameEl.textContent || "") : "";
      if (window.CatchBoxPlayer && typeof CatchBoxPlayer.open === "function") {
        CatchBoxPlayer.open(rel, title);
      } else {
        console.warn("[VaultPlayer] CatchBoxPlayer not loaded");
      }
    } catch (err) {
      console.warn("[VaultPlayer] _mobPlayInline error", err);
    }
  };

  var _fileCardSeq = 0;
  // Phase 6-U67/U72 (2026-05-26): 텔레그램 스타일 한 줄 카드.
  //   thumbUrl = 이미지면 아이콘 자리에 썸네일.
  //   clickHandler = JS expression (예: "window._openGalleryAt('gid',0)") — 이미지 파일이
  //                  카드면 라이트박스 진입. 없으면 url 로 <a target=_blank> 폴백.
  function _fileCard(name, size, url, thumbUrl, clickHandler) {
    var hasUrl = !!(url && url !== '#');
    var safeUrl = esc(url || "#");
    var safeName = esc(name || "");
    var ext = "";
    if (name && name.indexOf(".") >= 0) {
      ext = (name.split(".").pop() || "").toUpperCase();
      if (ext.length > 6) ext = "";
    }
    var sizeText = size ? fmtSize(size) : "";
    var metaText = "";
    if (sizeText && ext) metaText = sizeText + " · " + ext;
    else if (sizeText) metaText = sizeText;
    else if (ext) metaText = ext;

    var iconHtml;
    if (thumbUrl) {
      iconHtml = '<img src="'+esc(thumbUrl)+'" alt="" loading="lazy">';
    } else {
      iconHtml =
        '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round">' +
          '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/>' +
          '<polyline points="14 2 14 8 20 8"/>' +
        '</svg>';
    }

    var bodyHtml =
      '<span class="file-card-icon" aria-hidden="true">'+iconHtml+'</span>' +
      '<span class="file-card-body">' +
        '<span class="file-card-name" title="'+safeName+'">'+safeName+'</span>' +
        (metaText ? '<span class="file-card-meta">'+esc(metaText)+'</span>' : '') +
      '</span>';

    // Phase 6-U74 (2026-05-26): data-name = _finishUpload 가 backend 응답 url 부여 매칭용.
    var dataAttr = ' data-name="' + safeName + '"';

    // Phase 6-U79 (2026-05-26): 외부 AI 가 진단한 "DOM 교체 후 target=_blank" 콤보 중
    //   실제 원인은 _client_name (폰 원본) vs PC 저장 이름 (_(N) 자동 추가) 매칭 실패_ 였음.
    //   target=_blank 자체는 무관 — Phase 6-U80 에서 client_name 매칭 fix 후 정상 작동.
    //   같은 탭 navigation 은 뒤로 가기 시 캐시 이슈로 채팅 사라짐 → 새 탭 (_blank) 복원.
    //   _이제_ 처음부터 <a> 로 렌더 (DOM 교체 회피) + target=_blank 유지.

    // clickHandler 우선 — 이미지 라이트박스 (자체 onclick 처리, navigation 아님)
    if (clickHandler) {
      return '<div class="file-card-inner" role="button" tabindex="0"' + dataAttr +
        ' onclick="'+clickHandler+'">' + bodyHtml + '</div>';
    }
    if (hasUrl) {
      // href 있음 — 새 탭 (뒤로 가기 시 채팅 보존)
      return '<a class="file-card-inner"' + dataAttr +
        ' href="'+safeUrl+'" target="_blank" rel="noopener">' + bodyHtml + '</a>';
    }
    // href 없음 — placeholder anchor (클릭해도 navigation 안 함, 시각만 유지)
    return '<a class="file-card-inner"' + dataAttr + '>' + bodyHtml + '</a>';
  }

  // 저장 클릭 후 UI 전환: "📁 파일 도착 / ⬇ 저장하기" → "✔ 저장 완료 / 📂 기기에서 열기"
  // v2.x MOBILE-OPEN-DEVICE-FILE v1.0:
  //   웹앱은 OS 파일 탐색기를 직접 열 수 없으므로, input[type=file] 기반
  //   시스템 파일 선택기를 호출해 사용자가 방금 저장한 파일로 바로 접근할 수 있게 한다.
  //   - 다운로드 URL 재사용 금지
  //   - mobile-explorer 이동 금지
  //   - 저장 전(다운로드) / 저장 후(기기 파일 선택) 동작 완전 분리
  // v2.x MOBILE-OPEN-DEVICE-FILE v1.2: 파일 형식별 저장 완료 UX 분기.
  //   - video    → 버튼 "📂 영상 미리보기" (media picker: video/*)
  //   - image    → 버튼 "📷 사진 보기"       (media picker: image/*)
  //   - subtitle → 버튼 "📄 자막 열기"       (document picker)
  //   - document → 버튼 "📄 문서 열기"       (document picker)
  //   - audio    → 버튼 없음. 텍스트 안내("🎵 음악앱을 실행해 보세요")로 대체.
  // 핵심: MP3 는 웹에서 직접 열지 않는다. OS 음악앱으로 위임하는 것이 가장 자연스럽다.
  function _pickOpenStrategy(ext) {
    ext = (ext || "").toLowerCase();
    if (/^(mp4|mov|mkv|webm|avi|m4v|3gp)$/.test(ext)) {
      return { kind: "video", accept: "video/*", label: "📂 영상 미리보기" };
    }
    if (/^(jpg|jpeg|png|gif|webp|bmp|heic|heif)$/.test(ext)) {
      return { kind: "image", accept: "image/*", label: "📷 사진 보기" };
    }
    // audio 는 버튼 자체를 만들지 않음 — 텍스트 안내로 대체
    if (/^(mp3|m4a|wav|flac|aac|ogg|opus|wma)$/.test(ext)) {
      return { kind: "audio" };
    }
    if (/^(srt|vtt|txt|md|log|csv)$/.test(ext)) {
      return { kind: "subtitle", accept: ".srt,.vtt,.txt,.md,.log,.csv", label: "📄 자막 열기" };
    }
    if (/^(pdf|docx|doc|hwp|pptx|ppt|xlsx|xls|rtf|odt)$/.test(ext)) {
      return {
        kind: "document",
        accept: ".pdf,.docx,.doc,.hwp,.pptx,.ppt,.xlsx,.xls,.rtf,.odt",
        label: "📄 문서 열기",
      };
    }
    return { kind: "document", accept: "*/*", label: "📂 파일 열기" };
  }

  function _getCardExt(card) {
    if (!card) return "";
    var nameEl = card.querySelector(".file-card-name");
    var fname = nameEl ? (nameEl.getAttribute("title") || nameEl.textContent || "") : "";
    return (fname.split(".").pop() || "").toLowerCase();
  }

  window._mobOpenDeviceFile = function(cid) {
    var card = document.getElementById(cid);
    var strat = _pickOpenStrategy(_getCardExt(card));
    // 안전망: audio 는 파일 선택기를 절대 띄우지 않는다
    if (strat.kind === "audio" || !strat.accept) return;

    var input = document.createElement("input");
    input.type = "file";
    input.accept = strat.accept;
    input.style.display = "none";
    document.body.appendChild(input);
    input.addEventListener("change", function(){
      try { document.body.removeChild(input); } catch(e) {}
    });
    input.click();
    setTimeout(function(){
      if (input.parentNode) {
        try { input.parentNode.removeChild(input); } catch(e) {}
      }
    }, 60000);
  };

  window._mobMarkFileSaved = function(cid) {
    // 브라우저의 기본 download 동작은 그대로 수행되고, 이후 UI만 전환한다.
    setTimeout(function(){
      var card = document.getElementById(cid);
      if (!card) return;
      card.classList.add("saved"); // 연한 초록 배경 + border
      var lbl = card.querySelector(".file-card-label");
      if (lbl) { lbl.textContent = "✔ 저장 완료"; lbl.classList.add("done"); }

      var strat = _pickOpenStrategy(_getCardExt(card));
      var actions = card.querySelector(".file-card-actions");
      if (!actions) return;

      // V3 STEP5: 저장 후에도 재생 버튼은 유지한다 (Vault 스트리밍 재생은
      //           기기 로컬 파일과 독립적이므로 저장 전/후 동일하게 가능).
      var playBtnHtml = "";
      var relForPlay = card.getAttribute("data-rel") || "";
      if (relForPlay) {
        playBtnHtml =
          '<button type="button" class="download-btn play" ' +
          'onclick="window._mobPlayInline(\''+cid+'\')">▶ 재생</button>';
      }

      if (strat.kind === "audio") {
        // 버튼 없음 — 텍스트 안내로 대체 (OS 음악앱으로 위임)
        actions.innerHTML =
          playBtnHtml +
          '<div class="file-card-hint">' +
            '🎵 음악앱을 실행해 보세요' +
            '<span class="file-card-hint-sub">최근 항목에서 바로 확인할 수 있어요</span>' +
          '</div>';
      } else {
        var label = strat.label || "📂 파일 열기";
        actions.innerHTML =
          playBtnHtml +
          '<button type="button" class="download-btn open" ' +
          'onclick="window._mobOpenDeviceFile(\''+cid+'\')">'+label+'</button>';
      }
    }, 100);
    return true; // 기본 동작(다운로드) 유지 — 저장 전 1회만
  };

  // Phase 6-U86 v2 (2026-05-27): 스크롤 중에만 날짜 헤더 표시.
  //   chat scroll event → body.chat-scrolling 토글, 800ms 정지 시 fade out.
  // Phase 6-U91 (2026-05-27): scrollB() 가 프로그래밍적 scroll 시 _suppressScrollUntil_ 로
  //   해당 event 무시 (사용자 손가락 scroll 만 처리). 메시지 추가마다 헤더 깜빡임 fix.
  (function _bindChatScrollFlag(){
    if (!$chat) return;
    var _scrollTimer = null;
    $chat.addEventListener("scroll", function(){
      // 프로그래밍 scroll 으로 인한 event 는 무시
      if (Date.now() < _suppressScrollUntil) return;
      document.body.classList.add("chat-scrolling");
      if (_scrollTimer) clearTimeout(_scrollTimer);
      _scrollTimer = setTimeout(function(){
        document.body.classList.remove("chat-scrolling");
      }, 800);
    }, { passive: true });
  })();

  // ── 날짜 구분선 (Phase 6-U86 2026-05-27) ──
  //   형식: "5월 27일" (요일/연도 제거 — 단순화).
  //   sticky pill 형태로 ─── M월 D일 ─── 표시 (CSS ::before / ::after 가 dash).
  // Phase 6-U92 (2026-05-27): dataset.day 부여 — 중복 가드용 식별자.
  function addDateDiv(d, dayKey) {
    d = d || new Date();
    var el = document.createElement("div");
    el.className = "date-divider";
    el.textContent = (d.getMonth()+1) + "월 " + d.getDate() + "일";
    if (dayKey) el.dataset.day = dayKey;
    $chat.appendChild(el);
  }

  // Phase 6-U86 v2 (2026-05-27): 2-4장 grid 의 첫 이미지가 _세로형_ 이면 .portrait 클래스.
  //   첫 이미지의 naturalWidth/Height 측정 후 height > width*1.15 면 세로로 인식.
  //   bundle (5+) 은 16:9 유지 (이미 정사각 아닌 가로 비율).
  function _detectPortraitGrid(rootEl) {
    if (!rootEl || !rootEl.querySelectorAll) return;
    var grids = rootEl.querySelectorAll('.thumb-grid:not(.bundle)');
    if (!grids.length) return;
    grids.forEach(function(g){
      var firstImg = g.querySelector('img');
      if (!firstImg) return;
      function _check(){
        var nw = firstImg.naturalWidth, nh = firstImg.naturalHeight;
        if (nw > 0 && nh > nw * 1.15) g.classList.add('portrait');
      }
      if (firstImg.complete && firstImg.naturalWidth > 0) _check();
      else firstImg.addEventListener('load', _check, { once: true });
    });
  }

  // 메시지 추가 직전 호출 — ts 의 _날짜_ 가 이전 메시지와 다르면 날짜 헤더 자동 삽입.
  //   초기 로드 (loadChatHistory) 와 실시간 추가 (catchlink_new) 양쪽 대응.
  // Phase 6-U92 (2026-05-27): _lastMsgDay 캐시 + DOM 안 같은 dayKey 있는지 가드 (이중 안전).
  //   원인: catchlink_clear 시 .date-divider 잔존 → 다음 메시지 시 중복 추가 → 2개 보임 (사용자 확진).
  var _lastMsgDay = "";
  function _maybeInsertDateHeader(tsSec) {
    var d = new Date((tsSec || 0) * 1000);
    if (!tsSec || isNaN(d.getTime())) return;
    var dayKey = d.getFullYear() + "-" + (d.getMonth()+1) + "-" + d.getDate();
    if (dayKey === _lastMsgDay) return;
    // 추가 안전망: DOM 안 이미 같은 dayKey 의 date-divider 있으면 skip + 캐시만 갱신
    if ($chat.querySelector('.date-divider[data-day="'+dayKey+'"]')) {
      _lastMsgDay = dayKey;
      return;
    }
    _lastMsgDay = dayKey;
    addDateDiv(d, dayKey);
  }

  // ── CTA dismiss ──
  var _ctaDismissed=false;
  function _dismissCTA() {
    if(_ctaDismissed)return; var a=document.getElementById("onboarding-cta-area"); if(!a)return;
    _ctaDismissed=true; a.classList.add("dismissing");
    a.addEventListener("transitionend",function(){a.remove();},{once:true});
  }

  // ── 온보딩 ──
  // Phase 6-U20 (2026-05-26): 빈 채팅 시 큰 "PC로 파일 보내기" / "PC에서 가져오기"
  //   CTA 버튼 제거 (사용자 요청). 채팅 입력바의 + 버튼 으로 충분히 진입 가능.
  function showOnboarding() {
    /* no-op — 사용자가 채팅 입력바 + 버튼으로 chooser 진입 */
  }

  // ── 히스토리 복원 ──
  // V3-CHAT-PERSISTENCE-REMOVE: 모바일 채팅도 앱 시작 시 항상 새 세션으로 시작.
  //   - transfer_sessions.jsonl 파일 자체는 유지(전송 기록 패널용)
  //   - 단, 이 파일로 채팅 버블을 재구성하는 복원 로직은 중단
  //   - 이전 링크 카드 부활로 인한 auto-catch 재발동을 구조적으로 차단
  var _historyLoaded=false;

  async function loadChatHistory() {
    // Phase 1C v3 step 4 (2026-04-18): catchlink 공유 타임라인 로드.
    // PC·모바일 같은 /api/catchlink/timeline 사용 — "나에게 채팅" 스타일 통합 로그.
    try {
      var resp = await fetch(BASE + "/api/catchlink/timeline?limit=100");
      if (!resp.ok) { _log("timeline HTTP " + resp.status); return; }
      var j = await resp.json();
      var msgs = (j && j.messages) || [];
      if (msgs.length === 0) return;
      _historyLoaded = true;
      msgs.forEach(function(m){ renderCatchlinkMessage(m, /*silent*/true); });
      // Stage 3 (2026-04-18): 최하단 스크롤 — 이미지 lazy load 보정.
      scrollB();
      requestAnimationFrame(scrollB);
      setTimeout(scrollB, 300);
      document.querySelectorAll('.thumb-grid-cell img, .thumb-single img').forEach(function(img){
        if (!img.complete) img.addEventListener('load', scrollB, { once: true });
      });
    } catch(e) {
      _log("loadChatHistory(timeline) failed:", e.message);
    }
  }

  function renderCatchlinkMessage(m, silent) {
    if (!m || !m.id) return;
    // v4.11.0 (2026-04-23): 채널 새 영상 피드는 PC 전용 (origin="system") — 모바일 숨김.
    if (m.type === "channel_new_batch" || m.origin === "system") return;
    // 2026-05-21: 백엔드 시간 윈도우 통합 (append_file_arrival) 시 동일 id 가 다시 broadcast 됨.
    //   기존 row 가 있으면 replaceWith 로 갱신 (이전: return 으로 skip → 묶음 업데이트 누락).
    var _existingRow = document.querySelector('.msg-row[data-mid="'+m.id+'"]');

    // Phase 6-U86 (2026-05-27): origin 이모지 (💻/📱) 폐기. 시간만 표시.
    var tsDate = new Date((m.ts||0)*1000);
    var tsLabel = tsDate.toLocaleTimeString("ko-KR", {hour:"numeric", minute:"2-digit"});
    // 시간 inline (텍스트 마지막 줄 끝 float) / overlay (미디어 카드 우하단 absolute) 분기.
    //   text/url 단독 = inline. OG 카드 / image / file / upload = overlay.
    var _hasOg = !!(m.og && (m.og.title || m.og.image));
    var _useInline = (m.type === "text" || m.type === "url") && !_hasOg;
    var _timeInlineHtml  = '<span class="msg-time-inline">'+tsLabel+'</span>';
    var _timeOverlayHtml = '<span class="msg-time-overlay">'+tsLabel+'</span>';

    var row = document.createElement("div");
    row.className = "msg-row user tl-row"; // 모두 user(오른쪽) — Saved Messages 스타일
    row.setAttribute("data-mid", m.id);

    var inner = '';
    if (m.type === "text") {
      // v5.3 (2026-04-26): text + URL 혼합 메시지에도 OG 카드 자동 렌더.
      //   백엔드가 m.og 자동 부착 → 여기서 _buildMobOgHtml 호출.
      //   Phase 6-U86: OG 없으면 _tl-body 끝에_ inline 시간 (float trick).
      var _textHtml = _renderLinked(String(m.content||''));
      var body_;
      if (_useInline) {
        body_ = '<div class="tl-body">'+_textHtml+_timeInlineHtml+'</div>';
      } else {
        body_ = '<div class="tl-body">'+_textHtml+'</div>';
        try { body_ += _buildMobOgHtml(m.og, m.og.url || ''); }
        catch(e) { console.debug('[mob] og render failed:', e); }
      }
      inner = body_;
    } else if (m.type === "url") {
      // v5.2 (2026-04-26): 백엔드가 og-preview 미리 fetch → m.og 에 메타 저장.
      //   Phase 6-U86: url _단독_ = inline, url + OG = overlay.
      var u = String(m.content||'');
      var _linkHtml = '<a class="msg-link" href="'+esc(u)+'" target="_blank" rel="noopener">'+esc(u)+'</a>';
      var body_;
      if (_useInline) {
        body_ = '<div class="tl-body">'+_linkHtml+_timeInlineHtml+'</div>';
      } else {
        body_ = '<div class="tl-body">'+_linkHtml+'</div>';
        try { body_ += _buildMobOgHtml(m.og, u); }
        catch(e) { console.debug('[mob] og render failed:', e); }
      }
      inner = body_;
    } else if (m.type === "image" || m.type === "file") {
      var c = m.content || {};
      var files = c.files || [];
      var total = c.count || files.length;
      var sizeTxt = c.total_size ? fmtSize(c.total_size) : '';
      // Stage 5-E (2026-04-19): file 타입도 영상이면 썸네일 + controls 카드로 표시.
      //   PC-initiated YT 다운로드가 자동 전송되면 용자 여기서 바로 재생 가능.
      var firstF = files[0] || {};
      var firstMime = (firstF.mime || '').toLowerCase();
      var firstName = (firstF.name || '').toLowerCase();
      var firstIsVideo = firstMime.indexOf('video/') === 0
        || /\.(mp4|webm|mov|mkv|m4v)(\?|$)/i.test(firstName);
      var firstIsImage = firstMime.indexOf('image/') === 0
        || /\.(jpe?g|png|gif|webp|avif|bmp)(\?|$)/i.test(firstName);

      if (m.type === "image" && files.length >= 1) {
        // 2026-05-21: thumb_url (영구 캐시) 우선 표시, url (1h 메모리) 은 클릭/네비 용도.
        var imgFiles = files.filter(function(f){ return (f.mime||'').indexOf('image/')===0; });
        if (imgFiles.length === 1) {
          var imf0 = imgFiles[0];
          var imfFull = imf0.url || '';
          var imfThumb = imf0.thumb_url || imfFull;
          inner = '<div class="tl-body">'+_thumbSingle(imfThumb, imf0.name, imf0.size, imfFull)+'</div>';
        } else if (imgFiles.length > 1) {
          var srcs = imgFiles.map(function(f){ return { src: f.url||'', thumb: f.thumb_url||'', name: f.name||'' }; });
          inner = '<div class="tl-body">'+_thumbGrid(srcs, imgFiles.length)+
                  '<div class="thumb-meta">'+imgFiles.length+'장'+(sizeTxt?' · '+sizeTxt:'')+'</div></div>';
        }
      } else if (files.length === 1 && firstIsImage && firstF.url) {
        // Phase 6-U66 (2026-05-26): 영상 분기 폐기 — 일반 파일 카드 흐름으로 통합.
        //   사용자 명시: "갤럭시 고급 영상 포맷 → PC 코덱 없이는 미리보기 못 함.
        //   양방향 영상은 일반 파일 카드 (이름 + 크기 + 다운로드) 동일 처리".
        // 단일 이미지 (mime 누락으로 type='file' 로 잘못 분류된 케이스)
        var _fbThumb = firstF.thumb_url || firstF.url;
        inner = '<div class="tl-body">'+_thumbSingle(_fbThumb, firstF.name, firstF.size, firstF.url)+'</div>';
      } else if (files.length === 1 && firstIsVideo && firstF.url) {
        // 2026-06-05: 단일 영상 = 인라인 <video> (썸네일 첫프레임 + 클릭 재생). 옛 파일카드 폐기.
        inner = '<div class="tl-body">'+_videoSingle(firstF.url, firstF.name, firstF.size)+'</div>';
      } else if (files.length === 1 && firstF.url
                 && ((firstMime.indexOf('audio/') === 0)
                     || /\.(mp3|m4a|aac|wav|flac|ogg|opus)(\?|$)/i.test(firstName))) {
        // v5.4 (2026-04-27): 단일 오디오 파일 — 앨범커버 + 인라인 audio 컨트롤.
        var aUrl = firstF.url;
        if (!/^https?:/.test(aUrl)) aUrl = BASE + aUrl;
        var atUrl = firstF.thumb_url || '';
        if (atUrl && !/^https?:/.test(atUrl)) atUrl = BASE + atUrl;
        var aSizeTxt = sizeTxt ? ' · ' + sizeTxt : '';
        var aName = esc(firstF.name || '오디오');
        var coverHtml = atUrl
          ? '<img class="tl-audio-cover" src="'+esc(atUrl)+'" alt="" loading="lazy" onerror="this.style.display=\'none\'">'
          : '<div class="tl-audio-cover tl-audio-cover-fallback">🎵</div>';
        inner = '<div class="tl-body">'
          + '<div class="tl-audio-card">'
          +   coverHtml
          +   '<div class="tl-audio-meta">'
          +     '<div class="tl-audio-title">'+aName+'</div>'
          +     '<div class="tl-audio-sub">MP3'+aSizeTxt+'</div>'
          +     '<audio class="tl-audio-player" controls preload="metadata" src="'+esc(aUrl)+'"></audio>'
          +   '</div>'
          + '</div>'
          + '</div>';
      } else {
        // Phase 6-U73 (2026-05-26): 혼합/파일만 — 사용자 규칙.
        //   사진 4 이하 + 파일 N개 = 사진 각각 (작은 file 카드, 썸네일 아이콘) + 파일 stack.
        //   사진 5+    + 파일 N개 = thumbGrid bundle (첫 사진 + +N장) + 파일 stack.
        //   별도 카드 ("외 +N개") 만들지 않음 — 기존 thumbGrid bundle 패턴 재사용.
        var imgsM = [];
        var nonImgsM = [];
        for (var ix = 0; ix < files.length; ix++) {
          var ff = files[ix] || {};
          var mm = (ff.mime || '').toLowerCase();
          var nn = (ff.name || '').toLowerCase();
          var isImg = mm.indexOf('image/') === 0
            || /\.(jpe?g|png|gif|webp|avif|bmp)$/i.test(nn);
          if (isImg) imgsM.push(ff);
          else nonImgsM.push(ff);
        }

        var htmlMix = '<div class="tl-body">';

        if (imgsM.length >= 5) {
          // 사진 5+ → thumbGrid bundle (첫 사진 + +N장)
          var srcsBundle = imgsM.map(function(f){
            return { src: f.url || '', thumb: f.thumb_url || '', name: f.name || '' };
          });
          htmlMix += _thumbGrid(srcsBundle, imgsM.length);
        } else if (imgsM.length >= 1) {
          // 사진 1~4 → 각 사진 = 작은 file 카드 (썸네일 아이콘) + 라이트박스 진입
          var mixGid = _allocGid();
          window._galleries[mixGid] = imgsM.map(function(f){
            return { src: f.url || '', name: f.name || '', msgRef: _parseMsgRef(f.url || '') };
          });
          for (var iim = 0; iim < imgsM.length; iim++) {
            var im = imgsM[iim];
            var imThumb = im.thumb_url || im.url || '';
            var clickH = "window._openGalleryAt('"+mixGid+"',"+iim+")";
            htmlMix += _fileCard(im.name, im.size, im.url || '', imThumb, clickH);
          }
        }

        // 일반 파일 stack — 영상이면 인라인 <video>, 아니면 파일 카드. (2026-06-07)
        //   단일 영상은 위 분기에서 처리되지만, 영상+포스터/다중 첨부면 여기로 옴 → 인라인 처리 누락 fix.
        for (var jf = 0; jf < nonImgsM.length; jf++) {
          var nf = nonImgsM[jf];
          var nfMime = (nf.mime || '').toLowerCase();
          var nfName = (nf.name || '').toLowerCase();
          var nfIsVideo = nfMime.indexOf('video/') === 0
            || /\.(mp4|webm|mov|mkv|m4v)(\?|$)/i.test(nfName);
          if (nfIsVideo && nf.url) {
            htmlMix += _videoSingle(nf.url, nf.name, nf.size);
          } else {
            htmlMix += _fileCard(nf.name, nf.size, nf.url || '');
          }
        }

        htmlMix += '</div>';
        inner = htmlMix;
      }
    } else if (m.type === "upload_complete") {
      // Phase 6-U9 (2026-05-25): 정수 용량 + 헤더 간결 + 속도 컴팩트.
      var c = m.content || {};
      var savedCount = c.saved_count || 0;
      // Phase 6-U19 (2026-05-25): 반올림 해제 — 3.56 GB 가 4 GB 로 정보 오염.
      //   KB/MB 정수 유지, GB 만 소수점 1자리. CSS 가로 padding 축소로 5자 안전.
      function fmtSizeInt(n) {
        if (!n) return '—';
        if (n < 1024) return n + ' B';
        if (n < 1024 * 1024) return Math.round(n / 1024) + ' KB';
        if (n < 1024 * 1024 * 1024) return Math.round(n / 1024 / 1024) + ' MB';
        return (n / 1024 / 1024 / 1024).toFixed(1) + ' GB';
      }
      var sizeTxt = fmtSizeInt(c.total_size);
      var elapsedTxt = c.elapsed_sec ? c.elapsed_sec.toFixed(1) + '초' : '—';
      var maxMbps = (c.max_speed_bps || 0) / (1024 * 1024);
      var avgMbps = (c.avg_speed_bps || 0) / (1024 * 1024);
      function fmtSpd(mb) {
        if (mb >= 100) return mb.toFixed(0);
        return mb.toFixed(1);
      }
      var maxStr = fmtSpd(maxMbps);
      var avgStr = fmtSpd(avgMbps);
      var subfolder = c.subfolder || '';
      var pathDisplay = 'Downloads\\CatchBox' + (subfolder ? '\\' + esc(subfolder) : '');
      inner =
        '<div class="tl-body">' +
          '<div class="up-rep-card">' +
            '<div class="up-rep-head">🎯 나이스캐치</div>' +
            '<div class="up-rep-speed">' +
              '<div class="up-rep-speed-col">' +
                '<div class="up-rep-speed-num">' + maxStr + '</div>' +
                '<div class="up-rep-speed-unit">MB/s</div>' +
                '<div class="up-rep-speed-label">최고</div>' +
              '</div>' +
              '<div class="up-rep-speed-divider" aria-hidden="true"></div>' +
              '<div class="up-rep-speed-col">' +
                '<div class="up-rep-speed-num">' + avgStr + '</div>' +
                '<div class="up-rep-speed-unit">MB/s</div>' +
                '<div class="up-rep-speed-label">평균</div>' +
              '</div>' +
            '</div>' +
            '<div class="up-rep-stats">' +
              '<div class="up-rep-stat">' +
                '<span class="up-rep-stat-label">💾 용량</span>' +
                '<span class="up-rep-stat-value">' + sizeTxt + '</span>' +
              '</div>' +
              '<div class="up-rep-stat">' +
                '<span class="up-rep-stat-label">⏱ 시간</span>' +
                '<span class="up-rep-stat-value">' + elapsedTxt + '</span>' +
              '</div>' +
              '<div class="up-rep-stat">' +
                '<span class="up-rep-stat-label">📦 파일</span>' +
                '<span class="up-rep-stat-value">' + savedCount + '개</span>' +
              '</div>' +
            '</div>' +
            '<div class="up-rep-path" title="' + pathDisplay + '">📁 ' + pathDisplay + '</div>' +
          '</div>' +
        '</div>';
    } else {
      inner = '<div class="tl-body">['+esc(m.type||'?')+']</div>';
    }

    // Phase 6-U69 (2026-05-26): _inject_file_urls 가 _아직 디스크 저장 안 된 파일_ 을 skip 하면
    //   inner = '<div class="tl-body"></div>' (빈) 또는 undefined. 그걸로 _existingRow.replaceWith()
    //   하면 _완성 자기 row_ 가 _빈 row_ 로 교체 → 사용자: "보였다 사라짐, 새로고침 시 다시 보임".
    //   가드: inner 가 _의미 있는 컨텐츠_ 가 없으면 (빈 tl-body) replaceWith skip.
    var _innerHasContent = inner && inner.replace(/\s/g, '').length > 35;
    //                                 ↑ '<div class="tl-body"></div>' = 30자 + 공백
    if (!_innerHasContent && _existingRow) {
      // 기존 자기 row 보존 — 다음 broadcast (전체 files) 까지 기다림
      return;
    }
    // Phase 6-U86 (2026-05-27): 외부 시간 라벨 / 이모지 폐기 — 모두 말풍선 _안_.
    //   _useInline 케이스는 .tl-body 안에 이미 _timeInlineHtml 들어감.
    //   그 외 (이미지/파일/OG 카드) 는 .msg-card 우하단 absolute overlay 추가.
    var _bubbleHtml = '<div class="msg-card tl-bubble">' + inner +
                      (_useInline ? '' : _timeOverlayHtml) +
                      '</div>';
    row.innerHTML = _bubbleHtml;
    if (_existingRow) {
      _existingRow.replaceWith(row);
    } else {
      // Phase 6-U94 (2026-05-27): _removeEmptyState 호출 폐기 — CSS `:has()` 가 hide 처리.
      // 신규 추가 — 날짜 헤더 자동 삽입 (이전 메시지와 _다른 날_ 이면 헤더)
      _maybeInsertDateHeader(m.ts);
      $chat.appendChild(row);
    }
    // Phase 6-U86 v2: 그리드 portrait 감지 (첫 이미지 load 후 .portrait 클래스)
    _detectPortraitGrid(row);
    // Phase 6-U87 v3 (2026-05-27): 이미지 lazy load 후 _높이 변경_ → 스크롤 다시 END.
    //   사용자 보고: "새 사진 도착 시 윗부분만 보이고 매번 직접 스크롤 내려야".
    //   1차 scrollB (즉시), 2차 scrollB (각 이미지 load 시).
    if (!silent) {
      scrollB();
      row.querySelectorAll('img').forEach(function(img){
        if (!img.complete) img.addEventListener('load', scrollB, { once: true });
      });
    }
  }

  function renderSession(s) {
    var t=_timeISO(s.created_at); var dir=s.direction||""; var type=s.type||"file";
    var cat=s.category||"document"; var sid=s.session_id||"";

    // 텍스트
    if(type==="text") {
      var txt=_renderLinked(s.text||s.name||"");
      if(dir==="mobile_to_pc") addUserMsg(txt,t,sid);
      else addBotMsg(txt,t,sid);
      return;
    }
    // 링크 → 텔레그램 스타일 링크+OG 버블
    if(type==="link") {
      var url=s.url||""; var text=s.text||url;
      var isUser=(dir==="mobile_to_pc");
      if(url && text===url) {
        _addLinkBubble(url, isUser, t, sid);
      } else if(url) {
        _addMsgWithOg(text, url, isUser, t, sid);
      } else if(isUser) {
        addUserMsg(_renderLinked(text),t,sid);
      } else {
        addBotMsg(_renderLinked(text),t,sid);
      }
      return;
    }
    // 파일
    var files=s.files||[]; var count=s.count||0; var totalSize=s.total_size||0;
    var savedPath=s.saved_path||"";

    if(dir==="mobile_to_pc") {
      if(cat==="image"&&files.length>0) {
        // 이미지 썸네일
        var imgFiles=files.filter(function(f){return f.category==="image";});
        var nonImg=files.filter(function(f){return f.category!=="image";});
        var html="";
        if(imgFiles.length===1){
          html+=_thumbSingle(_inboxUrl(savedPath,imgFiles[0].name),imgFiles[0].name,imgFiles[0].size);
        } else if(imgFiles.length>1){
          var srcs=imgFiles.map(function(f){return{src:_inboxUrl(savedPath,f.name), name:f.name||''};});
          html+=_thumbGrid(srcs,imgFiles.length);
          html+='<div class="thumb-meta">'+imgFiles.length+'장'+(totalSize?' · '+fmtSize(totalSize):'')+'</div>';
        }
        for(var ni=0;ni<nonImg.length;ni++) html+=_fileCard(nonImg[ni].name,nonImg[ni].size,"");
        addUserMsg(html,t,sid);
      } else if(cat==="video"&&files.length>0) {
        // 동영상 썸네일
        var vidH2="";
        for(var vj=0;vj<files.length;vj++){
          vidH2+=_fileCard("🎬 "+files[vj].name,files[vj].size,"");
        }
        if(files.length>1) vidH2+='<div class="thumb-meta">동영상 '+files.length+'개'+(totalSize?' · '+fmtSize(totalSize):'')+'</div>';
        addUserMsg(vidH2,t,sid);
      } else {
        // 비이미지 파일
        var nm=esc(s.name||"파일");
        addUserMsg('📤 '+nm+(totalSize?'<br><span style="font-size:13px;color:rgba(0,0,0,0.5);">'+fmtSize(totalSize)+'</span>':''),t,sid);
      }
    } else if(dir==="pc_to_mobile") {
      var fn=esc(s.name||"파일");
      // 콘텐츠 타입 기준 통일 렌더 (방향 무관)
      if(cat==="image"&&files.length>0) {
        var imgF=files.filter(function(f){return f.category==="image";});
        var nonImgF=files.filter(function(f){return f.category!=="image";});
        var h2="";
        if(imgF.length===1){
          h2+=_thumbSingle(_inboxUrl(savedPath,imgF[0].name),imgF[0].name,imgF[0].size);
        } else if(imgF.length>1){
          var srcs2=imgF.map(function(f){return{src:_inboxUrl(savedPath,f.name), name:f.name||''};});
          h2+=_thumbGrid(srcs2,imgF.length);
          h2+='<div class="thumb-meta">'+imgF.length+'장'+(totalSize?' · '+fmtSize(totalSize):'')+'</div>';
        }
        for(var nj=0;nj<nonImgF.length;nj++) h2+=_fileCard(nonImgF[nj].name,nonImgF[nj].size,"");
        addBotMsg(h2,t,sid);
      } else if(cat==="video"&&files.length>0) {
        // v2.x: 복원 시에도 video 파일에 다운로드 버튼 부여
        var vidH="";
        for(var vi=0;vi<files.length;vi++){
          var rf=files[vi];
          var rUrl=rf.url ? (/^https?:/.test(rf.url)?rf.url:(BASE+rf.url)) : "";
          vidH+=_fileCard("🎬 "+rf.name, rf.size, rUrl);
        }
        addBotMsg(vidH,t,sid);
      } else {
        // 비이미지/비비디오 파일: 단일 파일이면 files[0].url 우선
        var sf0=(files && files[0]) || {};
        var sfUrl=sf0.url ? (/^https?:/.test(sf0.url)?sf0.url:(BASE+sf0.url)) : (s.url||"");
        addBotMsg(_fileCard(fn, totalSize||sf0.size, sfUrl),t,sid);
      }
    }
  }

  function _dlCard(url) {
    var su=esc(url); var dm="";
    try{dm=new URL(url).hostname.replace(/^www\./,"");}catch(_){}
    return '<div class="mob-dl-card"><a class="mob-dl-url" href="'+su+'" target="_blank" rel="noopener">'+su+'</a>'+
      '<div class="mob-dl-domain">'+esc(dm)+'</div></div>';
  }

  // ── 텍스트 전송 ──
  function sendTextMessage() {
    var raw=$textarea.value; var text=raw.trim(); if(!text)return;
    var urlM=text.match(URL_RE); var hasUrl=urlM&&urlM.length>0; var firstUrl=hasUrl?urlM[0]:"";
    // Phase 1C v3 revised (2026-04-18): 사전 clientId → data-mid 로 즉시 심어 race 해소.
    var clientId = "mcli_" + Date.now().toString(36) + "_" + Math.random().toString(36).slice(2, 7);
    // Phase 6-U96 (2026-05-27): _local row 추가 직전_ date-divider 자동 삽입.
    //   _이전_ self-row 가 data-mid 로 stamp → broadcast 시 _existingRow 매칭 → replaceWith only
    //   → _maybeInsertDateHeader 안 호출 → _보낸 쪽_ 에 date-divider 안 생김 (사용자 보고).
    _maybeInsertDateHeader(Date.now() / 1000);
    var localRow;
    if(hasUrl && text===firstUrl) {
      _addLinkBubble(firstUrl, true);
      localRow = $chat.lastElementChild;
    } else if(hasUrl) {
      _addMsgWithOg(text, firstUrl, true);
      localRow = $chat.lastElementChild;
    } else {
      addUserMsg(_renderLinked(text));
      localRow = $chat.lastElementChild;
    }
    if (localRow && localRow.classList) {
      localRow.classList.add("tl-row");
      localRow.setAttribute("data-mid", clientId);
    }
    $textarea.value=""; _autoResize(); _toggleSendBtn(); _dismissCTA();
    var p=hasUrl?{type:"link_send",text:text,url:firstUrl}:{type:"text_send",text:text};
    _wsSend(p);

    // timeline 영구화 — 서버에 id 명시해 POST (race 무관하게 dedupe 보장)
    (async function(){
      try {
        var type = hasUrl && text === firstUrl ? "url" : "text";
        await fetch(BASE + "/api/catchlink/post", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ type: type, content: text, origin: "mobile", id: clientId })
        });
      } catch(e) { _log("post memo failed:", e.message); }
    })();
  }

  function _autoResize(){$textarea.style.height="auto";$textarea.style.height=Math.min($textarea.scrollHeight,80)+"px";}
  function _toggleSendBtn(){if($textarea.value.trim())$sendBtn.classList.add("active");else $sendBtn.classList.remove("active");}

  // ── Notification (Phase 6-D9-an, 2026-05-25) ──
  // 사용자 요청: \"모바일 채팅 페이지에 기존 알림 모두 제거. http라서 알림 하려면
  // 보안알림 승인창도 뜨고 별로야.\"
  // - Notification API (requestPermission / new Notification) 전부 제거
  // - 알림 사운드 (_playNotifySound) 호출 제거
  // - 안 읽은 메시지 title 카운트 (_incrementUnread) 도 제거 — 완전 조용히
  // 호출처는 그대로 두고 함수만 no-op.
  function _reqNotif(){ /* no-op */ }
  function _showNotif(_t, _b){ /* no-op — 사용자 요청 알림 일체 제거 */ }
  // 옛 _requestNotifPermission IIFE 제거 — 보안 승인창 자동 트리거 없음.

  // v5.2 (2026-04-26): 안 읽은 메시지 카운트 (v2 패턴 차용).
  //   - 백그라운드 탭이면 카운트 +1, 탭 제목에 "(N) 캐치박스" 식.
  //   - 탭 다시 보이면 자동 리셋.
  //   - 깜빡임 X, 정적 표시 → 사용자에게 거슬리지 않음.
  var _unreadCount = 0;
  var _origTitle = document.title;
  function _updateUnreadTitle(){
    if (_unreadCount > 0){
      var n = _unreadCount > 99 ? "99+" : String(_unreadCount);
      document.title = "(" + n + ") " + _origTitle;
    } else {
      document.title = _origTitle;
    }
  }
  function _incrementUnread(){
    if (document.visibilityState === "visible") return;
    _unreadCount++;
    _updateUnreadTitle();
  }
  function _resetUnread(){
    if (_unreadCount === 0) return;
    _unreadCount = 0;
    _updateUnreadTitle();
  }
  document.addEventListener("visibilitychange", function(){
    if (document.visibilityState === "visible") {
      _resetUnread();
      // 2026-05-28 fix: 페이지 백그라운드 → 활성 전환 시 누락 메시지 sync.
      //   증상: 채팅창 내려놓은 동안 PC 에서 공유링크 만들면 모바일에 안 보임,
      //         새로고침해야 보임. 원인: 폰 OS 가 백그라운드 WS 끊고, 활성화
      //         되어도 _그 사이 broadcast 된 catchlink_new_ 누락.
      //   renderCatchlinkMessage 가 mid 중복 시 replaceWith → 재호출 안전.
      try { loadChatHistory(); } catch(_) {}
    }
  });
  // 사용자가 페이지 클릭/스크롤하면 _읽음_ 처리
  document.addEventListener("click", _resetUnread);
  document.addEventListener("scroll", _resetUnread, { passive: true });

  // ── V5 Phase 6.5 (2026-04-26): 알림음 (Web Audio API, 라이브러리 없음) ──
  // 카톡 스타일 "딩-동" 두 음. 약 350ms 총 재생.
  // 브라우저 자동재생 정책: 사용자 인터랙션(터치/클릭) 후에만 작동.
  // 모바일 채팅 페이지는 이미 로드/스크롤로 인터랙션이 발생한 상태라 정상.
  var _audioCtx = null;
  function _getAudioCtx() {
    if (_audioCtx) return _audioCtx;
    try {
      var Ctx = window.AudioContext || window.webkitAudioContext;
      if (Ctx) _audioCtx = new Ctx();
    } catch (_) { _audioCtx = null; }
    return _audioCtx;
  }
  function _playTone(freq, startSec, durationSec, ctx) {
    var osc = ctx.createOscillator();
    var gain = ctx.createGain();
    osc.connect(gain); gain.connect(ctx.destination);
    osc.type = "sine";
    osc.frequency.value = freq;
    var now = ctx.currentTime + startSec;
    // ADSR — 짧은 attack, 빠른 decay
    gain.gain.setValueAtTime(0.0001, now);
    gain.gain.exponentialRampToValueAtTime(0.18, now + 0.02);
    gain.gain.exponentialRampToValueAtTime(0.001, now + durationSec);
    osc.start(now);
    osc.stop(now + durationSec + 0.05);
  }
  function _playNotifySound() {
    try {
      var ctx = _getAudioCtx();
      if (!ctx) return;
      // suspended 상태면 resume 시도 (브라우저 정책)
      if (ctx.state === "suspended") { try { ctx.resume(); } catch (_) {} }
      // 두 음: 880Hz (A5) → 1175Hz (D6) — 카톡과 비슷한 톤
      _playTone(880,  0.00, 0.16, ctx);
      _playTone(1175, 0.16, 0.20, ctx);
    } catch (_) { /* 무음 폴백 OK */ }
  }

  // ── 파일 선택 ──
  var $chooserOverlay=document.getElementById("chooser-overlay");
  var $inputGallery=document.getElementById("fileInputGallery");
  var $inputFile=document.getElementById("fileInputFile");
  function openChooser(){if($chooserOverlay){try{_refreshChooserFromPc();}catch(_){}try{_refreshChatFolder();}catch(_){}$chooserOverlay.classList.add("active");}}
  function closeChooser(){if($chooserOverlay)$chooserOverlay.classList.remove("active");}
  if($chooserOverlay)$chooserOverlay.addEventListener("click",function(e){if(e.target===$chooserOverlay)closeChooser();});
  // Phase 6-U63 (2026-05-26): iOS Safari PHPickerViewController user gesture 보존.
  //   input.click() 을 _가장 먼저_ 호출, closeChooser 는 setTimeout 으로 다음 task 미룸.
  //   (phone-send.js 의 Phase 6-P9 패턴과 동일 — 사용자 보고: 사진첩 확인 버튼 씹힘.)
  var _gb=document.getElementById("chooser-gallery");
  if(_gb)_gb.addEventListener("click",function(){
    $inputGallery.click();
    setTimeout(function(){closeChooser();},0);
  });
  var _fb=document.getElementById("chooser-file");
  if(_fb)_fb.addEventListener("click",function(){
    $inputFile.click();
    setTimeout(function(){closeChooser();},0);
  });

  // Phase 6-U63 (2026-05-26): 채팅 저장 폴더 — save_path_chat 표시 + [변경].
  //   ⚠ mobile-hero 의 save_path_default 와 _완전 별도_ 키. 기본 = ~/Downloads/CatchBox/나와의 채팅.
  function _shortChatPath(win){
    if(!win)return "Downloads\\CatchBox\\나와의 채팅";
    win = String(win).replace(/\//g,"\\");
    var idx = win.toLowerCase().indexOf("downloads\\");
    if(idx >= 0) return win.slice(idx);
    var parts = win.split("\\").filter(Boolean);
    if(parts.length <= 2) return win;
    return parts.slice(-2).join("\\");
  }
  function _refreshChatFolder(){
    var pathEl = document.getElementById("chat-folder-path");
    if(!pathEl) return;
    fetch("/api/system/save-paths",{cache:"no-store"})
      .then(function(r){return r.ok ? r.json() : null;})
      .then(function(data){
        if(data && data.ok && data.chat){
          pathEl.textContent = _shortChatPath(data.chat.effective || "");
        }
      })
      .catch(function(){});
  }
  // Phase 6-U64 (2026-05-26): chat 폴더 변경 = mobile-hero 와 _완전 동일 UX_.
  //   _이전_ PC 다이얼로그 호출 (이질적). _이제_ 자체 모달 — 기본 + base 하위 1단계.
  //   "기본" = ${default.base}/나와의 채팅 (chat fallback).
  //   "하위" = ${default.base} 의 1단계 자식 폴더 목록.
  //   선택 시 /api/system/save-paths/set with kind="chat" + 절대경로.
  var _chatFolderModalOv = document.getElementById("chat-folder-modal-overlay");
  var _chatFmBaseItem    = document.getElementById("chat-fm-base-item");
  var _chatFmBaseDisplay = document.getElementById("chat-fm-base-display");
  var _chatFmChildren    = document.getElementById("chat-fm-children-list");
  var _chatBaseDir       = "";  // default.base (PC 설정 또는 fallback)
  var _chatEffectivePath = "";  // 현재 chat 폴더
  var _chatFallbackPath  = "";  // ${baseDir}/나와의 채팅

  function _normalizeWin(p){
    if(!p) return "";
    return String(p).replace(/\//g, "\\");
  }
  function _shortPath(win){
    if(!win) return "—";
    win = _normalizeWin(win);
    var idx = win.toLowerCase().indexOf("downloads\\");
    if(idx >= 0) return win.slice(idx);
    var parts = win.split("\\").filter(Boolean);
    if(parts.length <= 2) return win;
    return parts.slice(-2).join("\\");
  }
  function _escapeHtml(s){
    return String(s).replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
  }

  function _renderChatChildren(data){
    if(!_chatFmChildren) return;
    if(!data || !data.ok || !data.children || data.children.length === 0){
      _chatFmChildren.innerHTML = "";
      return;
    }
    var cur = _normalizeWin(_chatEffectivePath);
    var html = "";
    for(var i = 0; i < data.children.length; i++){
      var c = data.children[i];
      var fullWin = _normalizeWin(c.full_path);
      var isSel = (fullWin === cur);
      html +=
        '<button type="button" class="fm-item' + (isSel ? ' selected' : '') +
          '" data-path="' + _escapeHtml(c.full_path) + '">' +
          '<span class="fm-item-icon">📁</span>' +
          '<span class="fm-item-body">' + _escapeHtml(c.name) + '</span>' +
        '</button>';
    }
    _chatFmChildren.innerHTML = html;
  }

  function _fetchChatChildren(){
    if(!_chatFmChildren) return;
    _chatFmChildren.innerHTML = "";
    if(!_chatBaseDir) return;
    fetch("/api/system/base-dir/list?path=" + encodeURIComponent(_chatBaseDir), {cache:"no-store"})
      .then(function(r){return r.ok ? r.json() : null;})
      .then(_renderChatChildren)
      .catch(function(){_renderChatChildren({ok:false});});
  }

  function _setChatPath(absPath){
    return fetch("/api/system/save-paths/set",{
      method:"POST",
      headers:{"Content-Type":"application/json"},
      body: JSON.stringify({kind:"chat", path: absPath}),
    })
      .then(function(r){return r.json();})
      .then(function(d){
        if(d && d.ok){
          _chatEffectivePath = _normalizeWin(d.effective || absPath);
          var pathEl = document.getElementById("chat-folder-path");
          if(pathEl) pathEl.textContent = _shortPath(_chatEffectivePath);
          if(_chatFolderModalOv) _chatFolderModalOv.classList.remove("active");
          if(typeof showToast === "function") showToast("저장 폴더가 변경되었습니다");
        } else if(d && d.error){
          if(typeof showToast === "function") showToast(d.error);
        }
      })
      .catch(function(){
        if(typeof showToast === "function") showToast("폴더 변경 실패");
      });
  }

  function openChatFolderModal(){
    if(!_chatFolderModalOv) return;
    fetch("/api/system/save-paths",{cache:"no-store"})
      .then(function(r){return r.ok ? r.json() : null;})
      .then(function(data){
        if(!data || !data.ok) return;
        _chatEffectivePath = _normalizeWin(data.chat && data.chat.effective || "");
        // Phase 6-U65 (2026-05-26) fix: chat 모달의 children 은 _chat 폴더 자체_ 의 하위.
        //   _이전_ default.base 하위 (= ~/Downloads/CatchBox 전체) → mobile-hero 와 혼재.
        //   _이제_ chat.effective 의 하위만. "기본" = ~/Downloads/CatchBox/나와의 채팅 (chat fallback).
        var defaultBase = _normalizeWin(data.default && data.default.base || "");
        _chatFallbackPath = defaultBase ? (defaultBase + "\\나와의 채팅") : "";
        _chatBaseDir = _chatEffectivePath;  // children fetch 용 = 현재 chat 폴더
        // 기본 항목 표시 + selected
        if(_chatFmBaseDisplay) _chatFmBaseDisplay.textContent = _shortPath(_chatFallbackPath);
        if(_chatFmBaseItem){
          var isBaseSel = (_chatEffectivePath === _chatFallbackPath);
          _chatFmBaseItem.classList.toggle("selected", isBaseSel);
        }
        _chatFolderModalOv.classList.add("active");
        _chatFolderModalOv.setAttribute("aria-hidden","false");
        _fetchChatChildren();
      })
      .catch(function(){});
  }

  if(_chatFmBaseItem){
    _chatFmBaseItem.addEventListener("click",function(){
      if(_chatFallbackPath) _setChatPath(_chatFallbackPath);
    });
  }
  if(_chatFmChildren){
    _chatFmChildren.addEventListener("click",function(e){
      var btn = e.target.closest(".fm-item");
      if(!btn) return;
      var p = btn.getAttribute("data-path");
      if(p) _setChatPath(p);
    });
  }

  var _chatChangeBtn = document.getElementById("chat-folder-change-btn");
  if(_chatChangeBtn){
    _chatChangeBtn.addEventListener("click",function(e){
      e.stopPropagation();
      openChatFolderModal();
    });
  }
  // 폴더 row 자체 클릭도 모달 열기 (mobile-hero 와 동일)
  var _chatFolderRow = document.getElementById("chat-folder-row");
  if(_chatFolderRow){
    _chatFolderRow.addEventListener("click",function(e){
      if(e.target === _chatChangeBtn) return;  // 버튼 클릭은 위 핸들러가 처리
      openChatFolderModal();
    });
  }

  // WS save_path_changed broadcast 수신 시 chat 폴더 표시 갱신
  // (PC 트레이뷰에서 chat 폴더 변경했을 때)
  document.addEventListener("DOMContentLoaded", function(){
    setTimeout(_refreshChatFolder, 200);
  });
  // v2.x: PC 파일 탐색 (보조 기능) — + 버튼 내부에 항상 노출
  var _pb=document.getElementById("chooser-from-pc");
  if(_pb)_pb.addEventListener("click",function(){
    if(_connState!=="ok"){showToast("PC 연결 후 사용 가능합니다");return;}
    closeChooser();
    // 같은 탭에서 화면 전환 → 뒤로가기 시 채팅 복귀
    location.href="/mobile-explorer";
  });
  // V3 MOBILE-V3-UNIFY: CatchBox (큰 화면 재생) 진입 — + 메뉴 단 한 곳에만 노출
  //   - 새 탭으로 열어서 채팅 세션/소켓 상태를 유지
  //   - PWA 환경에서 새 창이 차단되면 같은 탭 fallback
  var _cbxBtn=document.getElementById("chooser-catchbox");
  if(_cbxBtn)_cbxBtn.addEventListener("click",function(){
    closeChooser();
    try {
      var w = window.open("/box", "_blank", "noopener");
      if (!w) location.href = "/box";
    } catch(_) { location.href = "/box"; }
  });
  function _refreshChooserFromPc(){
    var btn=document.getElementById("chooser-from-pc");
    var sub=document.getElementById("chooser-from-pc-sub");
    if(!btn)return;
    var ok=(_connState==="ok");
    if(ok){
      btn.classList.remove("disabled");
      if(sub)sub.textContent="내 PC 파일 탐색";
    } else {
      btn.classList.add("disabled");
      if(sub)sub.textContent="PC 연결 후 사용 가능";
    }
  }
  [$inputGallery,$inputFile].forEach(function(inp){if(inp)inp.addEventListener("change",function(e){handleUpload(e.target.files);});});

  // ── 파일 업로드 ──
  var _uploading=false; var _lastFiles=null; var _upIdC=0;

  function handleUpload(files) {
    if(!files||files.length===0)return; if(_uploading)return;
    _uploading=true; _lastFiles=Array.from(files);
    var count=files.length;
    var totalSize=Array.from(files).reduce(function(a,f){return a+f.size;},0);
    var mid="mob-up-"+(++_upIdC); var progId=mid+"-prog";

    // 이미지 감지 + ObjectURL 즉시 썸네일
    var imgFiles=[]; var nonImgFiles=[];
    for(var fi=0;fi<files.length;fi++){
      if(files[fi].type&&files[fi].type.startsWith("image/")) imgFiles.push(files[fi]);
      else nonImgFiles.push(files[fi]);
    }

    // 2026-05-23: gid 를 _명시적으로_ 미리 할당 — _finishUpload 가 msgRef 스탬프할 수 있게.
    //   imgFiles 의 _files 내 원본 인덱스_ 도 기록 → 서버 content.files 와 정합.
    var bubbleGid = null;
    var imgOrigIdxs = null;
    if(imgFiles.length>1){
      bubbleGid = _allocGid();
      imgOrigIdxs = [];
      for (var oi = 0; oi < files.length; oi++) {
        if (files[oi].type && files[oi].type.startsWith("image/")) imgOrigIdxs.push(oi);
      }
    }

    // Phase 6-U71/U72 (2026-05-26): 자기 row previewHtml 분기.
    //   _이미지만_ = 큰 썸네일 (thumbSingle / thumbGrid — 사진첩 시각).
    //   _혼합/파일만_ = file 카드 stack (이미지=작은 썸네일). 4 이하=각각, 5+=대표 + 외 +N개.
    var previewHtml = "";
    var _onlyImages = (imgFiles.length === files.length) && imgFiles.length >= 1;
    if (_onlyImages) {
      if (imgFiles.length === 1) {
        var objUrlSingle = URL.createObjectURL(imgFiles[0]);
        previewHtml = _thumbSingle(objUrlSingle, imgFiles[0].name, imgFiles[0].size);
      } else {
        var srcsP = imgFiles.map(function(f){
          return { src: URL.createObjectURL(f), name: f.name || '' };
        });
        previewHtml = _thumbGrid(srcsP, imgFiles.length, bubbleGid);
        previewHtml += '<div class="thumb-meta">'+imgFiles.length+'장 · '+fmtSize(totalSize)+'</div>';
      }
    } else {
      // Phase 6-U73 (2026-05-26): 자기 row 의 혼합 분기 — catchlink_new 와 동일 규칙.
      //   사진 5+ → thumbGrid bundle (첫 사진 + +N장).
      //   사진 1~4 → 각 사진 = 작은 file 카드 (ObjectURL 썸네일 아이콘).
      //   일반 파일 = file 카드 stack (항상 표시).
      if (imgFiles.length >= 5) {
        var pSrcsBundle = imgFiles.map(function(f){
          return { src: URL.createObjectURL(f), name: f.name || '' };
        });
        previewHtml += _thumbGrid(pSrcsBundle, imgFiles.length, bubbleGid);
      } else if (imgFiles.length >= 1) {
        // 1~4 사진은 각 file 카드 (썸네일 아이콘) — url 없음 (업로드 중)
        for (var pim = 0; pim < imgFiles.length; pim++) {
          var pimF = imgFiles[pim];
          var pimThumb = URL.createObjectURL(pimF);
          previewHtml += _fileCard(pimF.name, pimF.size, "", pimThumb);
        }
      }
      // 일반 파일 stack — 항상 표시
      for (var pnf = 0; pnf < nonImgFiles.length; pnf++) {
        var pnfF = nonImgFiles[pnf];
        previewHtml += _fileCard(pnfF.name, pnfF.size, "");
      }
    }

    // Phase 6-U86 v3 (2026-05-27): self-row 부터 _tl-row + tl-bubble_ 적용.
    //   _이전_ 옛 .msg-row.user / .msg-card 로 시작 → _finishUpload 가 tl-row/tl-bubble 추가
    //   하면서 _사이즈가 바뀜_ (사용자 보고: "처음 크게 → 나중 작게").
    //   _이제_ 처음부터 같은 클래스 → broadcast replaceWith 후와 _완전히 동일한 사이즈_.
    //   진행률 바 / % 텍스트는 thumb 위 absolute overlay 로 표시 (CSS .upload-progress 정의).
    var row=document.createElement("div"); row.className="msg-row user tl-row"; row.id=mid;
    row.innerHTML='<div class="msg-card tl-bubble" id="'+mid+'-bbl">'+previewHtml+
      '<div class="upload-progress" id="'+progId+'"><div class="upload-progress-fill" id="'+progId+'-fill"></div></div>'+
      '<div class="upload-pct" id="'+progId+'-pct">0%</div></div>';
    // Phase 6-U94 (2026-05-27): _removeEmptyState 호출 폐기 — CSS `:has()` 가 hide 처리.
    // 신규 추가 시 날짜 헤더 자동 삽입 (실시간 업로드 path)
    _maybeInsertDateHeader(Date.now() / 1000);
    $chat.appendChild(row); scrollB();
    // Phase 6-U86 v3: portrait 감지 _self-row 도_ 적용 — 업로드 직후부터 세로 길죽.
    _detectPortraitGrid(row);

    // Phase 6-D2 (2026-05-24): UnifiedUploader 통합 — UI 무변경.
    //   사용자: "채팅은 UI 바꾸지 마, 10워커 16MB 청크, 50MB 이하 통파일, 이상은 쪼개기"
    //   <50MB single POST (기존 /api/mobile-chat/upload), ≥50MB 자동 chunked (10×16MB).
    //   같은 upload_session_id → backend catchlink 가 10초 윈도우로 자동 머지 → UX 동일.
    //   subfolder 안 보냄 → backend default = "chat" (CatchBox/chat/).
    var uploadSessionId = "us_" + Date.now().toString(36) + "_" + Math.random().toString(36).slice(2, 8);
    var firstRespJSON = null;
    var batchFail = 0;  // _finishUpload 가 참조 — 실패 파일 수
    var fileSent = new Map();

    if (!window.UnifiedUploader) {
      _uploading = false;
      _showFail(mid, progId, "UnifiedUploader 로드 실패 (페이지 새로고침)");
      return;
    }

    function _renderProgress(){
      var loaded = 0;
      fileSent.forEach(function(v){ loaded += v; });
      var pct = totalSize > 0 ? Math.round(loaded / totalSize * 100) : 0;
      var fill = document.getElementById(progId + "-fill");
      var pctEl = document.getElementById(progId + "-pct");
      if (fill) fill.style.width = pct + "%";
      if (pctEl) pctEl.textContent = pct + "%";
    }

    var uploader = new window.UnifiedUploader({
      kind: "mobile_chat",
      singleEndpoint: BASE + "/api/mobile-chat/upload",
      fromSend: false,                      // chat 진입 = 채팅 timeline 합류
      uploadSessionId: uploadSessionId,     // chunked finish 도 같은 머지 그룹 사용
      singleFormBuilder: function(file, _meta) {
        var fd = new FormData();
        fd.append("upload_session_id", uploadSessionId);
        fd.append("files", file);
        return fd;
      },
      // Phase 6-B2 (2026-05-25): 작은 파일 batch 모드. 채팅 첨부 사진 다수 5초 모드.
      //   upload_session_id 는 묶음당 1번 (모든 파일 같은 세션).
      batchFormBuilder: function(files, _metas) {
        var fd = new FormData();
        fd.append("upload_session_id", uploadSessionId);
        for (var i = 0; i < files.length; i++) fd.append("files", files[i]);
        return fd;
      },
      onProgress: function(info){
        fileSent.set(info.file, info.sentBytes);
        _renderProgress();
      },
      onFileDone: function(info){
        if (info.ok) {
          // single endpoint 응답 또는 chunked _post_finish_mobile_chat 응답에서
          //   catchlink_msg_id 첫 등장 시 보존 → _finishUpload 가 row 에 stamp.
          if (info.result && info.result.catchlink_msg_id && !firstRespJSON) {
            firstRespJSON = info.result;
          }
          // skip 도 success 로 간주, progress 100% 채움
          fileSent.set(info.file, info.file.size || 0);
          _renderProgress();
        } else {
          batchFail++;
        }
      },
      onComplete: function(){
        _finishUpload();
      },
    });

    for (var fi2 = 0; fi2 < files.length; fi2++) {
      // subfolder 빈 값 → backend default "chat" 적용.
      //   사용자가 chat 폴더 _아닌_ 곳에 받고 싶으면 향후 chat UI 에 폴더 row 추가 필요.
      uploader.add(files[fi2], { subfolder: "" });
    }
    uploader.start();
    function _finishUpload(){
      _uploading = false;
      [$inputGallery,$inputFile].forEach(function(inp){if(inp)inp.value="";});
      if (batchFail === 0) {
        // 2026-05-21: 성공 → 진행바·% 텍스트·파일명/용량 모두 제거하고
        //   tl-row + tl-bubble 클래스 부여. CSS .msg-row.tl-row .tl-bubble:has(.thumb-single)
        //   규칙으로 자동으로 프레임 제거 + 메타 숨김 → 사진만 frame-less 로 표시.
        var rowEl = document.getElementById(mid);
        if (rowEl) {
          rowEl.classList.add("tl-row");
          var bbl = document.getElementById(mid + "-bbl");
          if (bbl) bbl.classList.add("tl-bubble");
          // 진행 elements 제거
          var progEl = document.getElementById(progId);
          if (progEl) progEl.remove();
          var pctEl = document.getElementById(progId + "-pct");
          if (pctEl) pctEl.remove();
          // 텍스트(예: "📤 file PC로 보내는 중...") 제거
          var txtEl = document.getElementById(mid + "-txt");
          if (txtEl) txtEl.remove();
          // thumb-meta 도 명시적으로 제거 (CSS 가 hide 하지만, 일관성)
          var metas = bbl ? bbl.querySelectorAll(".thumb-meta") : null;
          if (metas) for (var mi = 0; mi < metas.length; mi++) metas[mi].remove();
          // Phase 6-U86 (2026-05-27): 말풍선 안 overlay 시간 추가 (새 패턴).
          //   catchlink_new broadcast 가 도착해 replaceWith 되면 renderCatchlinkMessage 가
          //   서버 ts 기준 새 시간으로 다시 그림 — 그 사이 짧은 갭만 timeNow() 사용.
          if (bbl && !bbl.querySelector(".msg-time-overlay")) {
            var _ovr = document.createElement("span");
            _ovr.className = "msg-time-overlay";
            _ovr.textContent = timeNow();
            bbl.appendChild(_ovr);
          }
        }
        _dismissCTA();
        try {
          var clId = firstRespJSON && firstRespJSON.catchlink_msg_id;
          if (clId) {
            if (rowEl) rowEl.setAttribute("data-mid", clId);
            var dups = document.querySelectorAll('.msg-row[data-mid="' + clId + '"]');
            for (var di = 0; di < dups.length; di++) {
              if (dups[di] !== rowEl) dups[di].remove();
            }
            // Phase 6-U79 (2026-05-26): 자기 row 의 placeholder <a> 에 href 만 갱신.
            //   _이전_ div → a replaceChild — Android Chrome 의 layout cache 가 div 로 고정
            //   되어 _DOM 교체 후 새 a 도 클릭 무반응_ (외부 AI 진단 일치).
            //   _이제_ 처음부터 <a> 로 렌더 → href 만 setAttribute → DOM 노드 안 바뀜.
            //   target="_blank" 도 제거 → 같은 탭 navigation (Android popup blocker 회피).
            try {
              var respFiles = (firstRespJSON && firstRespJSON.files) || [];
              if (respFiles.length > 0 && rowEl) {
                // Phase 6-U80/U81 (2026-05-26): client_name (폰 원본) 우선, fallback name.
                //   _U81 추가_: 자기 row 의 _이미지 카드_ 는 라이트박스 진입, _일반 파일_ 만
                //   새 탭 navigation. 사용자 보고: "혼합 4 이하 사진 클릭 = 새 탭으로 뜸 →
                //   라이트박스 떠야".
                var nameToFile = {};
                for (var rfi = 0; rfi < respFiles.length; rfi++) {
                  var rf = respFiles[rfi];
                  if (!rf || !rf.url) continue;
                  if (rf.client_name) nameToFile[rf.client_name] = rf;
                  if (rf.name) nameToFile[rf.name] = rf;
                }

                // 자기 row 의 이미지 파일 수집 → 라이트박스 gid 등록
                var selfImgFiles = [];
                var imgRe = /\.(jpe?g|png|gif|webp|avif|bmp)$/i;
                for (var ri2 = 0; ri2 < respFiles.length; ri2++) {
                  var rf2 = respFiles[ri2];
                  if (!rf2 || !rf2.url) continue;
                  var nm2 = rf2.name || rf2.client_name || '';
                  if (imgRe.test(nm2)) {
                    selfImgFiles.push({
                      src: rf2.url,
                      name: nm2,
                      msgRef: _parseMsgRef(rf2.url),
                    });
                  }
                }
                var selfGid = '';
                if (selfImgFiles.length > 0) {
                  selfGid = _allocGid();
                  window._galleries[selfGid] = selfImgFiles;
                }

                var cards = rowEl.querySelectorAll('.file-card-inner[data-name]');
                cards.forEach(function(card){
                  if (card.tagName !== 'A') return;  // 라이트박스 div 카드 skip
                  if (card.getAttribute('href')) return;  // 이미 href 있음
                  var nm = card.getAttribute('data-name');
                  var matched = nameToFile[nm];
                  if (!matched || !matched.url) return;

                  var matchedName = matched.name || nm;
                  var isImg = imgRe.test(matchedName);

                  if (isImg && selfGid) {
                    // 이미지 → 라이트박스 진입 (gid + idx)
                    var imgIdx = 0;
                    for (var si = 0; si < selfImgFiles.length; si++) {
                      if (selfImgFiles[si].src === matched.url) { imgIdx = si; break; }
                    }
                    card.setAttribute('href', 'javascript:void(0)');
                    (function(gid, idx) {
                      card.addEventListener('click', function(e) {
                        e.preventDefault();
                        try { window._openGalleryAt(gid, idx); } catch(_){}
                      });
                    })(selfGid, imgIdx);
                  } else {
                    // 일반 파일 → 새 탭 navigation
                    card.setAttribute('href', matched.url);
                    card.setAttribute('target', '_blank');
                    card.setAttribute('rel', 'noopener');
                  }

                  // 이름 갱신 (PC 저장된 _(N) 포함된 이름으로)
                  if (matched.name && matched.name !== nm) {
                    var nameEl = card.querySelector('.file-card-name');
                    if (nameEl) {
                      nameEl.textContent = matched.name;
                      nameEl.setAttribute('title', matched.name);
                    }
                    card.setAttribute('data-name', matched.name);
                  }
                });
              }
            } catch (eu) {
              console.warn('[mobile] file card url assign failed:', eu);
            }
            // 2026-05-23: _galleries[bubbleGid] 의 blob URL entries 에 msgRef 스탬프 —
            //   이제 라이트박스 "전체/선택 저장" 이 새로고침 없이도 ZIP API 사용 가능.
            //   imgOrigIdxs[i] = i 번째 _이미지_ 의 원본 files[] 인덱스 = 서버 content.files idx.
            if (bubbleGid && imgOrigIdxs && window._galleries && window._galleries[bubbleGid]) {
              var gal = window._galleries[bubbleGid];
              for (var gi = 0; gi < gal.length; gi++) {
                if (gal[gi] && !gal[gi].msgRef && imgOrigIdxs[gi] != null) {
                  gal[gi].msgRef = { msg_id: clId, idx: imgOrigIdxs[gi] };
                }
              }
            }
          }
        } catch(_) {}
      } else {
        _showFail(mid, progId, "업로드 실패 (" + batchFail + "개 실패)");
      }
    }
    // 워커 시작 = uploader.start() 가 위에서 이미 발화됨 (UnifiedUploader 내부 10 워커 풀).
  }

  function _showFail(mid,progId,err){
    var txtEl=document.getElementById(mid+"-txt"); var fillEl=document.getElementById(progId+"-fill");
    var progEl=document.getElementById(progId); var pctEl=document.getElementById(progId+"-pct");
    if(txtEl)txtEl.textContent="❌ 전송 실패";
    if(fillEl){fillEl.style.width="100%";fillEl.style.background="#e74c3c";}
    if(progEl)progEl.classList.add("fail");
    if(pctEl)pctEl.innerHTML=esc(err)+'<br><button class="retry-btn" onclick="window._retryMobUpload()">다시 시도</button>';
    addBotMsg("파일 전송에 실패했어요 😢<br><span style='color:#e74c3c;font-size:14px;'>"+esc(err)+"</span>");
  }
  window._retryMobUpload=function(){if(_lastFiles&&_lastFiles.length>0)handleUpload(_lastFiles);};

  // ── Bottom Sheet (롱프레스) ──
  var _bsOverlay=document.getElementById("bs-overlay");
  var _bsTextView=document.getElementById("bs-text-view");
  var _bsCurrentSid="";
  var _bsCurrentText="";

  document.getElementById("bs-cancel-btn").addEventListener("click",_closeBS);
  _bsOverlay.addEventListener("click",function(e){if(e.target===_bsOverlay)_closeBS();});

  document.getElementById("bs-copy-btn").addEventListener("click",function(){
    if(_bsCurrentText){
      navigator.clipboard.writeText(_bsCurrentText).then(function(){showToast("복사되었습니다");}).catch(function(){showToast("복사 실패");});
    }
    _closeBS();
  });

  document.getElementById("bs-delete-btn").addEventListener("click",function(){
    var sid=_bsCurrentSid; _closeBS(); _openDeleteModal(sid);
  });

  function _closeBS(){_bsOverlay.classList.remove("active");_bsCurrentSid="";_bsCurrentText="";}

  function _openBS(sid,text,isImage) {
    _bsCurrentSid=sid; _bsCurrentText=text;
    if(isImage){
      _bsTextView.innerHTML='<div style="color:#8A95A5;font-size:14px;">이미지/동영상 메시지</div>';
    } else if(text.length>0){
      _bsTextView.textContent=text;
    } else {
      _bsTextView.innerHTML='<div style="color:#8A95A5;font-size:14px;">파일 메시지</div>';
    }
    _bsOverlay.classList.add("active");
  }

  // 1B-fix-2 (2026-04-18): 커스텀 롱프레스 제거.
  //   이유: Chrome 안드로이드 브라우저는 이미지 롱프레스 시 네이티브 메뉴
  //         ("이미지 복사", "이미지 다운로드", "새 탭에서 열기", "Google 렌즈")
  //         를 제공한다. 우리가 만든 하단시트와 충돌해 사용자가 네이티브
  //         이미지 저장/복사를 할 수 없었다.
  //         PWA 네이티브 앱 아닌 HTTP 환경에서는 navigator.clipboard 로 이미지
  //         복사도 제한적이라, 커스텀 UI 로 대체하기보다 브라우저 기본 동작을
  //         우선하는 편이 사용자 선택지가 더 많다.
  //   제거 대상: touchstart / touchend / touchmove 롱프레스 핸들러.
  //   _openBS / #bs-overlay 는 유지 (향후 버튼으로 명시적 호출할 수도).

  // 인라인 복사 버튼 (동적 바인딩)
  $chat.addEventListener("click",function(e){
    if(e.target.classList.contains("msg-copy-btn")){
      var row=e.target.closest(".msg-row");
      var bubble=row?row.querySelector(".msg-card"):null;
      var t=bubble?bubble.textContent.trim():"";
      if(t)navigator.clipboard.writeText(t).then(function(){showToast("복사되었습니다");}).catch(function(){});
      return;
    }
    // V3 FIX (Packet D): "다시 받기" 버튼 — URL 을 텍스트 입력창에 넣고 재전송
    var retryBtn = e.target.closest && e.target.closest(".rdl-retry-btn");
    if(retryBtn){
      var rUrl = retryBtn.getAttribute("data-retry-url") || "";
      if(!rUrl){ showToast("다시 받을 URL 정보가 없습니다"); return; }
      if($textarea){
        $textarea.value = rUrl;
        _autoResize(); _toggleSendBtn();
      }
      sendTextMessage();
    }
  });

  // ── 삭제 모달 ──
  var _delModal=document.getElementById("del-modal");
  var _delSid="";

  function _openDeleteModal(sid) {
    _delSid=sid;
    var pcCheck=document.getElementById("del-pc-check");
    var pcWrap=document.getElementById("del-pc-check-wrap");
    var offNote=document.getElementById("del-offline-note");
    pcCheck.checked=false;
    if(ws&&ws.readyState===WebSocket.OPEN){
      pcWrap.classList.remove("disabled"); offNote.style.display="none";
    } else {
      pcWrap.classList.add("disabled"); pcCheck.checked=false; offNote.style.display="block";
    }
    _delModal.classList.add("active");
  }

  // ─────────────────────────────────────────────────────────────────────────
  // Phase 6-U85 (2026-05-27): 개별 / 다중 메시지 삭제 (텔레그램식)
  //   - 길게 누름 (이미지 영역 제외) → 컨텍스트 시트 (삭제 / 선택 / 취소)
  //   - 선택 모드 진입 시 상단 액션바 + 클릭 = 토글 선택
  //   - 단일·다중 모두 확인 모달 후 백엔드 호출
  //   - 첨부 원본은 _절대_ 안 건드림. timeline 만 정리.
  // 길게 누름은 _이미지 셀_ 위에서는 잡지 않음 (Chrome Android 네이티브 메뉴 우선).
  // ─────────────────────────────────────────────────────────────────────────
  var _msgSelMode = false;
  var _msgSelIds = {}; // {mid: true}

  function _msgSelCount(){
    var n = 0; for (var k in _msgSelIds) if (_msgSelIds.hasOwnProperty(k)) n++; return n;
  }
  function _updateMsgSelBar(){
    var bar = document.getElementById("msg-sel-bar");
    var delBtn = document.getElementById("msg-sel-delete-btn");
    var cnt = document.getElementById("msg-sel-count");
    if (!bar) return;
    if (_msgSelMode){
      bar.classList.add("active");
      document.body.classList.add("msg-sel-mode");
      var n = _msgSelCount();
      if (cnt) cnt.textContent = n + "개";
      if (delBtn) delBtn.disabled = (n === 0);
    } else {
      bar.classList.remove("active");
      document.body.classList.remove("msg-sel-mode");
    }
  }
  function _enterMsgSelMode(initialMid){
    _msgSelMode = true;
    _msgSelIds = {};
    if (initialMid) _msgSelIds[initialMid] = true;
    document.querySelectorAll('.msg-row[data-mid]').forEach(function(row){
      if (_msgSelIds[row.dataset.mid]) row.classList.add('msg-selected');
      else row.classList.remove('msg-selected');
    });
    _updateMsgSelBar();
  }
  function _exitMsgSelMode(){
    _msgSelMode = false;
    _msgSelIds = {};
    document.querySelectorAll('.msg-row.msg-selected').forEach(function(r){ r.classList.remove('msg-selected'); });
    _updateMsgSelBar();
  }
  function _toggleMsgSel(mid){
    if (!mid) return;
    if (_msgSelIds[mid]){
      delete _msgSelIds[mid];
      var r1 = document.querySelector('.msg-row[data-mid="'+mid+'"]'); if (r1) r1.classList.remove('msg-selected');
    } else {
      _msgSelIds[mid] = true;
      var r2 = document.querySelector('.msg-row[data-mid="'+mid+'"]'); if (r2) r2.classList.add('msg-selected');
    }
    _updateMsgSelBar();
  }

  function _msgConfirmModal(message){
    return new Promise(function(resolve){
      var overlay = document.getElementById("msg-del-confirm");
      var body    = document.getElementById("msg-del-body");
      var okBtn   = document.getElementById("msg-del-ok");
      var caBtn   = document.getElementById("msg-del-cancel");
      if (!overlay || !okBtn || !caBtn){ resolve(false); return; }
      body.textContent = message || "삭제하시겠습니까?";
      overlay.classList.add("active");
      function _cleanup(v){
        overlay.classList.remove("active");
        okBtn.removeEventListener("click", _ok);
        caBtn.removeEventListener("click", _ca);
        overlay.removeEventListener("click", _bg);
        resolve(v);
      }
      function _ok(){ _cleanup(true); }
      function _ca(){ _cleanup(false); }
      function _bg(e){ if (e.target === overlay) _cleanup(false); }
      okBtn.addEventListener("click", _ok);
      caBtn.addEventListener("click", _ca);
      overlay.addEventListener("click", _bg);
    });
  }

  async function _deleteMsgOne(mid){
    if (!mid) return;
    var ok = await _msgConfirmModal("메시지 1개를 삭제하시겠습니까?");
    if (!ok) return;
    try {
      var r = await fetch(BASE + "/api/catchlink/msg/" + encodeURIComponent(mid), { method: "DELETE" });
      var d = await r.json();
      if (d && d.success){
        var el = document.querySelector('.msg-row[data-mid="'+mid+'"]');
        if (el) el.remove();
      } else {
        showToast((d && d.error) || "삭제 실패");
      }
    } catch (e){
      showToast("삭제 요청 실패");
    }
  }
  async function _deleteMsgsSelected(){
    var ids = Object.keys(_msgSelIds);
    if (!ids.length) return;
    var ok = await _msgConfirmModal("메시지 " + ids.length + "개를 삭제하시겠습니까?");
    if (!ok) return;
    try {
      var r = await fetch(BASE + "/api/catchlink/delete-batch", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ ids: ids })
      });
      var d = await r.json();
      if (d && d.success){
        (d.removed || []).forEach(function(mid){
          var el = document.querySelector('.msg-row[data-mid="'+mid+'"]');
          if (el) el.remove();
        });
        showToast((d.removed || []).length + "개 삭제됨");
      } else {
        showToast((d && d.error) || "삭제 실패");
      }
    } catch (e){
      showToast("삭제 요청 실패");
    } finally {
      _exitMsgSelMode();
    }
  }

  // ─────────────────────────────────────────────────────────────────────────
  // Phase 6-U85 v5 (2026-05-27): 메시지 long-press = _즉시 선택 모드 진입_.
  //   - 크롬 네이티브 메뉴는 차단 안 함 (URL 복사/텍스트 복사 등 그대로 작동).
  //   - 우리는 같은 시점에 _선택 모드_ + 해당 메시지 _사전 선택_.
  //   - 사용자가 크롬 메뉴 무시하고 우리 액션바 [복사][지우기][전체 지우기] 사용.
  // 시트(msg-ctx-overlay)는 폐기됨 — 액션바가 모든 액션 흡수.
  // ─────────────────────────────────────────────────────────────────────────

  // 전체 지우기 — clearTimeline 백엔드 호출. 확인 모달 후 진행.
  async function _clearAll(){
    var ok = await _msgConfirmModal("모든 대화내용을 비우시겠습니까?\n\n실제 파일은 보존됩니다.");
    if (!ok) return;
    try {
      var r = await fetch(BASE + "/api/catchlink/clear", { method: "POST" });
      var d = await r.json();
      if (d && d.success){
        // WS broadcast 가 자동으로 모든 tl-row 제거 (catchlink_clear 이벤트)
        showToast("대화내용을 비웠습니다 (" + (d.removed || 0) + "건)");
      } else {
        showToast((d && d.error) || "비우기 실패");
      }
    } catch (e){
      showToast("비우기 요청 실패");
    }
    _exitMsgSelMode();
  }

  // 선택된 메시지들의 텍스트/URL/파일명 추출 → 클립보드 복사 (개행 join).
  function _extractMsgText(row){
    if (!row) return "";
    // text/URL 버블 (.msg-card 안의 텍스트)
    var bubble = row.querySelector(".msg-card.tl-bubble, .msg-card");
    if (bubble) {
      // 이미지/파일카드 자식이 있으면 텍스트 본문 우선 추출, 없으면 파일명 시도
      var hasMedia = bubble.querySelector(".thumb-grid, .thumb-single, .tl-thumb-cell");
      var fileCard = bubble.querySelector(".file-card-name, .tl-file-card-row .file-card-name");
      if (!hasMedia && !fileCard) {
        var t = bubble.textContent.replace(/\s+\n/g, "\n").trim();
        if (t) return t;
      }
      if (fileCard) {
        var fname = fileCard.textContent.trim();
        return "[파일] " + fname;
      }
      if (hasMedia) {
        var n = row.querySelectorAll("img").length;
        return n > 0 ? ("[사진 " + n + "장]") : "[미디어]";
      }
    }
    // fallback
    return row.textContent.replace(/\s+/g, " ").trim();
  }

  async function _copyMsgsSelected(){
    var ids = Object.keys(_msgSelIds);
    if (!ids.length) { showToast("선택된 메시지 없음"); return; }
    var texts = [];
    ids.forEach(function(mid){
      var row = document.querySelector('.msg-row[data-mid="'+mid+'"]');
      var t = _extractMsgText(row);
      if (t) texts.push(t);
    });
    var joined = texts.join("\n");
    if (!joined) { showToast("복사할 내용 없음"); return; }
    // navigator.clipboard 는 secure context (HTTPS) 또는 localhost 만 동작.
    //   LAN HTTP 환경 fallback: hidden textarea + execCommand('copy').
    var ok = false;
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(joined);
        ok = true;
      }
    } catch (_){}
    if (!ok) {
      try {
        var ta = document.createElement("textarea");
        ta.value = joined;
        ta.style.position = "fixed";
        ta.style.left = "-9999px";
        document.body.appendChild(ta);
        ta.select();
        ok = document.execCommand && document.execCommand("copy");
        document.body.removeChild(ta);
      } catch (_){ ok = false; }
    }
    if (ok) showToast(ids.length + "개 복사됨");
    else showToast("복사 실패");
    _exitMsgSelMode();
  }

  // Phase 6-U85 v6 (2026-05-27): 메시지 long-press 핸들러 _완전 제거_.
  //   사용자 결정: 크롬 네이티브 (URL 복사·텍스트 복사·이미지 저장) 와 동시 발화 불가능
  //   (DOM 변경이 Chrome long-press 를 취소시킴). 따라서 모든 메시지 long-press 는
  //   크롬 네이티브에 전적으로 양보 → 선택 모드 진입점은 _헤더 ⋯ 메뉴_ 로 이동.
  //
  // 선택 모드 진입 = 헤더 ⋯ → "메시지 선택" 탭 (initialMid 없이 시작).
  // 선택 모드에서 메시지 탭 = 토글.
  (function _bindMsgSelectionTap(){
    var chat = $chat || document.getElementById("chat");
    if (!chat) return;
    chat.addEventListener("click", function(e){
      if (!_msgSelMode) return;
      var row = e.target.closest(".msg-row[data-mid]");
      if (!row) return;
      e.preventDefault();
      e.stopPropagation();
      _toggleMsgSel(row.dataset.mid);
    }, true);
  })();

  // Phase 6-U85 v7 (2026-05-27): chip 자체가 메뉴 트리거.
  //   #mob-conn-indicator (button) 클릭 → 드롭다운 토글. 별도 ⋯ 버튼 폐기.
  (function _bindChipMenu(){
    var btn = document.getElementById("mob-conn-indicator");
    var dd  = document.getElementById("header-menu-dropdown");
    var selectItem = document.getElementById("header-menu-select");
    var clearItem  = document.getElementById("header-menu-clear");
    if (!btn || !dd) return;

    var _outsideHandler = null;
    function _open(){
      dd.classList.add("active");
      btn.setAttribute("aria-expanded", "true");
      dd.setAttribute("aria-hidden", "false");
      setTimeout(function(){
        _outsideHandler = function(ev){
          if (!dd.contains(ev.target) && ev.target !== btn && !btn.contains(ev.target)) _close();
        };
        document.addEventListener("click", _outsideHandler, true);
      }, 0);
    }
    function _close(){
      dd.classList.remove("active");
      btn.setAttribute("aria-expanded", "false");
      dd.setAttribute("aria-hidden", "true");
      if (_outsideHandler){
        document.removeEventListener("click", _outsideHandler, true);
        _outsideHandler = null;
      }
    }
    function _toggle(){ dd.classList.contains("active") ? _close() : _open(); }

    btn.addEventListener("click", function(e){
      e.preventDefault();
      e.stopPropagation();
      _toggle();
    });
    if (selectItem) selectItem.addEventListener("click", function(e){
      e.preventDefault(); e.stopPropagation();
      _close();
      _enterMsgSelMode();  // initialMid 없이 — 빈 액션바로 진입, 사용자가 탭으로 선택
    });
    if (clearItem) clearItem.addEventListener("click", function(e){
      e.preventDefault(); e.stopPropagation();
      _close();
      _clearAll();
    });
  })();

  // 액션바 버튼 바인딩 — v7: 지우기만. 복사는 크롬 네이티브, 전체는 chip 메뉴.
  (function(){
    var caBtn  = document.getElementById("msg-sel-cancel-btn");
    var delBtn = document.getElementById("msg-sel-delete-btn");
    if (caBtn)  caBtn.addEventListener("click",  function(){ _exitMsgSelMode(); });
    if (delBtn) delBtn.addEventListener("click", function(){ _deleteMsgsSelected(); });
  })();

  document.getElementById("del-cancel-btn").addEventListener("click",function(){_delModal.classList.remove("active");_delSid="";});
  document.getElementById("del-confirm-btn").addEventListener("click",function(){
    if(!_delSid){_delModal.classList.remove("active");return;}
    var broadcastPc=document.getElementById("del-pc-check").checked;
    var confirmBtn=document.getElementById("del-confirm-btn");
    var sid=_delSid; _delSid="";
    // 버튼 로딩 상태
    confirmBtn.disabled=true; confirmBtn.textContent="삭제 중...";
    // DOM 즉시 제거 (낙관적 UI)
    var el=document.getElementById(sid);
    if(el){el.style.transition="opacity 0.2s";el.style.opacity="0";setTimeout(function(){el.remove();},220);}
    // API 호출
    fetch(BASE+"/api/transfer-sessions/"+encodeURIComponent(sid),{
      method:"DELETE",
      headers:{"Content-Type":"application/json"},
      body:JSON.stringify({broadcast_pc:broadcastPc})
    }).then(function(r){return r.json();}).then(function(d){
      if(d.success)showToast("삭제되었습니다");
      else showToast(d.error||"삭제 실패");
    }).catch(function(){showToast("삭제 요청 실패");}).finally(function(){
      _delModal.classList.remove("active");
      confirmBtn.disabled=false; confirmBtn.textContent="삭제";
    });
  });

  // ── WebSocket ──
  var ws=null; var wsRetry=0; var WS_MAX_RETRY=15; var _connState="init";
  var _wsPendingQueue=[];  // v2.6: 연결 전 전송 큐

  function _log(){if(!DEBUG)return;var a=Array.prototype.slice.call(arguments);a.unshift("[WS]");console.log.apply(console,a);}

  function _updateConnUI(state) {
    _connState=state; var $el=document.getElementById("mob-conn-indicator"); var $l=document.getElementById("mob-conn-label");
    if($el){
      $el.classList.remove("ok","fail","connecting");
      if(state==="ok"){$el.classList.add("ok");if($l)$l.textContent="연결됨";}
      else if(state==="connecting"){$el.classList.add("connecting");if($l)$l.textContent="연결 중";}
      else{$el.classList.add("fail");if($l)$l.textContent="연결 끊김";}
    }
    // v2.x: 연결 상태 변화 → 모든 원격 다운로드 액션 영역 재동기화
    _refreshAllRemoteDlAreas();
    // v2.x: 액션시트 "PC에서 가져오기" 항목 활성/비활성 동기화
    try{_refreshChooserFromPc();}catch(_){}
  }

  function connectWS() {
    if(ws&&(ws.readyState===WebSocket.OPEN||ws.readyState===WebSocket.CONNECTING)){_log("skip");return;}
    _updateConnUI("connecting");
    var proto=location.protocol==="https:"?"wss:":"ws:";
    var url=proto+"//"+location.host+WS_PATH; _log("→",url);
    try{ws=new WebSocket(url);}catch(e){_log("err:",e);_updateConnUI("fail");_schedReconn();return;}
    // Stage M01-S (2026-04-20): WS 초기 연결 타임아웃 5s → 10s.
    //   Wi-Fi 약한 환경 / 라우터 부하 상황에서 5s 내 handshake 완료가
    //   어려워 간헐적으로 연결 실패 → 페이지 미완성 상태. 10s 로 완화.
    var ot=setTimeout(function(){if(ws&&ws.readyState===WebSocket.CONNECTING){_updateConnUI("fail");try{ws.close();}catch(_){}}},10000);
    ws.onopen=function(){clearTimeout(ot);wsRetry=0;_log("open");_updateConnUI("ok");
      try{ws.send(JSON.stringify({type:"mobile_join",device_id:DEVICE_ID,device_name:"mobile"}));}catch(e){_log("join fail:",e);}
      _flushPendingQueue();_startKeepalive();
      _refreshAllRemoteDlAreas();
      // 2026-05-28 fix: WS 재연결 후 누락 메시지 sync (최초 connectWS 는 별도 loadChatHistory 호출 흐름이 이미 있어서 _historyLoaded 로 구분).
      //   WS 끊긴 동안 broadcast 된 catchlink_new 는 재연결 시 자동 복구되지 않으므로 timeline 재fetch 로 catch-up.
      //   renderCatchlinkMessage 의 mid 중복 → replaceWith 가드로 안전.
      if (_historyLoaded) { try { loadChatHistory(); } catch(_) {} }
    };
    ws.onmessage=function(e){try{var d=JSON.parse(e.data);_log("msg:",d.type);handleWSMsg(d);}catch(err){_log("parse err:",err);}};
    ws.onclose=function(ev){clearTimeout(ot);_stopKeepalive();_log("close:",ev.code);ws=null;_updateConnUI("fail");_schedReconn();};
    ws.onerror=function(){clearTimeout(ot);_updateConnUI("fail");};
  }
  // Stage M01-S (2026-04-20): 재시도 backoff 에 ±400ms 지터 추가.
  //   deterministic 2s/4s/6s 는 여러 폰/탭 동시 재연결 시 경합 유발 →
  //   jitter 로 부하 분산. 첫 재시도는 1.5s 부터 시작 (기존 2s).
  function _schedReconn(){
    if(wsRetry<WS_MAX_RETRY){
      wsRetry++;
      var base=Math.min(1500+(wsRetry-1)*1500, 10000); // 1.5s,3s,4.5s,6s,7.5s,9s,10s
      var jitter=(Math.random()-0.5)*800;              // ±400ms
      var d=Math.max(500, Math.round(base+jitter));
      _log("reconn in "+d+"ms (try "+wsRetry+"/"+WS_MAX_RETRY+")");
      setTimeout(connectWS,d);
    } else _log("max retries");
  }
  // v2.6: keepalive — 20초마다 ping, 응답 없으면 연결 끊고 재연결
  var _keepaliveTimer=null; var _pongReceived=true;
  function _startKeepalive(){_stopKeepalive();_pongReceived=true;_keepaliveTimer=setInterval(function(){
    if(!ws||ws.readyState!==WebSocket.OPEN){_stopKeepalive();return;}
    if(!_pongReceived){_log("keepalive timeout, reconnecting");try{ws.close();}catch(_){}return;}
    _pongReceived=false;
    try{ws.send(JSON.stringify({type:"ping"}));}catch(_){_log("ping fail");}
  },20000);}
  function _stopKeepalive(){if(_keepaliveTimer){clearInterval(_keepaliveTimer);_keepaliveTimer=null;}}
  // v2.6: WS 전송 + 큐 (연결 안 됐으면 큐에 넣고, 연결되면 자동 flush)
  function _wsSend(payload){
    if(ws&&ws.readyState===WebSocket.OPEN){try{ws.send(JSON.stringify(payload));_log("sent",payload.type);}catch(e){_log("send fail:",e);}}
    else{_wsPendingQueue.push(payload);_log("queued",payload.type,"(ws not ready)");}
  }
  function _flushPendingQueue(){
    while(_wsPendingQueue.length>0){
      var p=_wsPendingQueue.shift();
      try{ws.send(JSON.stringify(p));_log("flushed",p.type);}catch(e){_log("flush fail:",e);_wsPendingQueue.unshift(p);break;}
    }
  }
  async function _checkHTTP(){try{var r=await fetch(BASE+"/api/mobile-status");if(r.ok){if(ws&&ws.readyState===WebSocket.OPEN)return;if(_connState==="fail"&&wsRetry<WS_MAX_RETRY)connectWS();}}catch(_){}}

  // v2.x: 완료 카드 중복 방어 — 우선순위 session_id > task_id > request_id
  //   session_id가 비거나 바뀌어도 remote task 차원에서 한 번만 렌더링되도록
  //   3중 dedupe 맵을 유지한다.
  var _renderedFileSids = {};
  // Stage 5-A (2026-04-19): file_send/file_send_multi 로 그려진 session_id 를 짧게 기억.
  //   같은 session_id 를 가진 catchlink_new 이벤트는 skip → "3중 복제" 해결.
  //   file_send 카드가 재생/저장 버튼 포함하므로 그쪽이 우선.
  var _recentFileSendSids = new Set();
  function _markFileSendSid(sid) {
    if (!sid) return;
    _recentFileSendSids.add(sid);
    setTimeout(function(){ _recentFileSendSids.delete(sid); }, 10000);
  }
  var _renderedRemoteByTask = {};
  var _renderedRemoteByReq = {};

  function _isRemoteFileSendDup(data){
    if(data.session_id && _renderedFileSids[data.session_id]) return "session:"+data.session_id;
    if(data.task_id && _renderedRemoteByTask[data.task_id]) return "task:"+data.task_id;
    if(data.request_id && _renderedRemoteByReq[data.request_id]) return "req:"+data.request_id;
    return null;
  }

  function _markRemoteFileSendRendered(data){
    if(data.session_id) _renderedFileSids[data.session_id] = 1;
    if(data.task_id) _renderedRemoteByTask[data.task_id] = 1;
    if(data.request_id) _renderedRemoteByReq[data.request_id] = 1;
    // V3 FIX (Packet D): file_send 가 실제로 렌더된 시점에
    //   1) 5초 fallback 타이머 취소
    //   2) area 매핑 정리
    // 이 순서로 처리해서 "completed 가 먼저 와서 area 가 사라진다" 문제를 방지한다.
    var key = data.task_id || data.request_id || "";
    if(key) _clearArriveTimer(key);
    if(data.task_id && _remoteDlByTask[data.task_id]) delete _remoteDlByTask[data.task_id];
    if(data.request_id && _remoteDlByReq[data.request_id]) delete _remoteDlByReq[data.request_id];
  }

  function handleWSMsg(data) {
    if(data.type==="file_send"||data.type==="file_send_multi"){
      _log(data.type+":",data.name);
      // Stage 5-A: 이 session_id 로 오는 catchlink_new 는 skip 대상
      _markFileSendSid(data.session_id || "");
      // 3중 dedupe: 같은 session/task/request가 두 번 오면 조용히 스킵
      var dupKey = _isRemoteFileSendDup(data);
      if(dupKey){
        _log("dedupe file_send ("+dupKey+")");
        return;
      }
      _markRemoteFileSendRendered(data);
      var fCat=data.category||"document";
      var fFiles=data.files||[];
      var fPath=data.saved_path||"";
      var fSid=data.session_id||"";
      var fCount=data.count||fFiles.length||1;
      if(fCat==="image"&&fFiles.length>0){
        // 이미지 썸네일 — files[].url 우선, 없으면 _inboxUrl. thumb_url 있으면 표시용으로 우선.
        var imgF3=fFiles.filter(function(f){return f.category==="image";});
        var nonI3=fFiles.filter(function(f){return f.category!=="image";});
        var h3="";
        function _fUrl(f){return f.url||_inboxUrl(fPath,f.name);}
        if(imgF3.length===1){
          var sFull = _fUrl(imgF3[0]);
          var sThumb = imgF3[0].thumb_url || sFull;
          h3+=_thumbSingle(sThumb, imgF3[0].name, imgF3[0].size, sFull);
        } else if(imgF3.length>1){
          var srcs3=imgF3.map(function(f){return{src:_fUrl(f), thumb:f.thumb_url||"", name:f.name||""};});
          h3+=_thumbGrid(srcs3,imgF3.length);
        }
        for(var k=0;k<nonI3.length;k++) h3+=_fileCard(nonI3[k].name,nonI3[k].size,"");
        addBotMsg(h3,null,fSid);
        // 2026-05-21: 사진/썸네일 row 는 tl-row + tl-bubble 부착 →
        //   CSS .msg-row.tl-row .tl-bubble:has(.thumb-single|.thumb-grid) 가
        //   배경·테두리·shadow·padding 제거 + thumb-meta 숨김 → frame-less 사진만.
        var _lastRow = $chat.lastElementChild;
        if (_lastRow) {
          _lastRow.classList.add("tl-row");
          var _lastCard = _lastRow.querySelector(".msg-card");
          if (_lastCard) _lastCard.classList.add("tl-bubble");
        }
      } else if(fCat==="video"&&fFiles.length>0){
        // 2026-05-21: 영상 자동 디코딩 폐지 (GPU 부담). 파일 카드만 표시.
        //   클릭 시 OS 기본 플레이어 (_fileCard 의 href). thumb_url 있으면 이미지 poster.
        var vh="";
        for(var vi2=0;vi2<fFiles.length;vi2++){
          var vf=fFiles[vi2];
          var vUrl=vf.url ? (/^https?:/.test(vf.url)?vf.url:(BASE+vf.url)) : "";
          var vtUrl=vf.thumb_url ? (/^https?:/.test(vf.thumb_url)?vf.thumb_url:(BASE+vf.thumb_url)) : "";
          if (vtUrl) {
            vh += '<div class="msg-video-thumb"><img src="'+esc(vtUrl)+'" alt="" loading="lazy"></div>';
          }
          vh+=_fileCard("🎬 "+(vf.name||"동영상"), vf.size||0, vUrl);
        }
        addBotMsg(vh,null,fSid);
      } else {
        // fallback: 기존 파일 카드 — files[0].url 우선, 없으면 data.url
        var f0=fFiles[0]||{};
        var fbUrl=f0.url ? (/^https?:/.test(f0.url)?f0.url:(BASE+f0.url)) : (data.url||"");
        addBotMsg(_fileCard(data.name||f0.name||"파일", data.total_size||data.size||f0.size, fbUrl),null,fSid);
      }
      _showNotif("캐치박스","PC에서 파일 "+fCount+"개를 보냈어요");
    } else if(data.type==="auto_catch_changed"){
      if (typeof data.enabled === "boolean") {
        _mobAutoCatchEnabled = data.enabled;
        _log("[AutoCatch] global toggle →", _mobAutoCatchEnabled ? "ON" : "OFF");
      }
    } else if(data.type==="pc_text"){
      // V3 MOBILE-V3-UNIFY: PC↔모바일 채팅 동기화 OFF.
      // 백엔드는 더 이상 pc_text 를 브로드캐스트하지 않지만,
      // 구버전 호환/회귀 방지를 위해 분기는 삭제하지 않고 early-return 만 둔다.
      _log("pc_text ignored (chat-sync OFF)");
      return;
      // ↓ dead code (회귀 방지용 원본 유지)
      var pcSid=data.session_id||"";
      var pcTxt=data.text||"";
      var pcUrlM=pcTxt.match(URL_RE);
      if(pcUrlM&&pcUrlM[0]===pcTxt.trim()){
        // 순수 URL → 텔레그램 스타일 링크+OG 버블
        _addLinkBubble(pcTxt.trim(), false, null, pcSid);
      } else if(pcUrlM&&pcUrlM.length>0) {
        // 텍스트+URL 혼합 → 텍스트+OG
        _addMsgWithOg(pcTxt, pcUrlM[0], false, null, pcSid);
      } else {
        addBotMsg(_renderLinked(pcTxt),null,pcSid);
      }
      _showNotif("캐치박스",pcTxt.substring(0,100));
    } else if(data.type==="delete_session"){
      _log("delete_session:",data.session_id);
      var el=document.getElementById(data.session_id);
      if(el){el.style.transition="opacity 0.2s";el.style.opacity="0";setTimeout(function(){el.remove();},220);}
    } else if(data.type==="ping"){
      if(ws&&ws.readyState===WebSocket.OPEN)ws.send(JSON.stringify({type:"pong"}));
    } else if(data.type==="pong"){
      _pongReceived=true;
    } else if(
      data.type==="remote_download_queued" ||
      data.type==="remote_download_progress" ||
      data.type==="remote_download_sending_back" ||
      data.type==="remote_download_completed" ||
      data.type==="remote_download_failed"
    ){
      _handleRemoteDlEvent(data);
    }
    // Phase 1C v3 (2026-04-18): catchlink 통합 타임라인 이벤트.
    //   catchlink_new   → renderCatchlinkMessage (영구 로그)
    //   catchlink_delete → .msg-row[data-mid] 제거
    //   레거시 clipboard_from_pc 는 timeline 이 렌더하므로 silent drop.
    //   Stage 5-A (2026-04-19): file_send* 가 먼저 간 session_id 와 겹치는
    //   catchlink_new 는 skip. 이유: 같은 전송이 "풍부한 file_send 카드
    //   (재생/저장 버튼 포함)" + "timeline 카드" 로 두 번 그려지는 문제 해결.
    //   file_send 쪽 UI 가 우선.
    else if (data.type === "catchlink_new" && data.message) {
      var m = data.message;
      // v4.11.0 (2026-04-23): channel_new_batch 는 PC 전용 피드. 모바일 웹뷰에선
      //   브라우저 닫혀있으면 알림 못 받는 구조적 한계라 origin="system" 메시지 숨김.
      if (m.type === "channel_new_batch" || m.origin === "system") return;
      var sid = (m.content && m.content.session_id) || "";
      if (sid && _recentFileSendSids.has(sid)) {
        // 이미 file_send/file_send_multi 로 그려진 전송 — skip
        return;
      }
      renderCatchlinkMessage(m);
    }
    else if (data.type === "catchlink_delete" && data.id) {
      var el = document.querySelector('.msg-row[data-mid="'+data.id+'"]');
      if (el) el.remove();
    }
    // Stage 5-C (2026-04-19): 타임라인 전체 클리어 — PC 에서 🗑 눌렀을 때 폰도 함께 비움.
    // Phase 6-U92 (2026-05-27): .date-divider 도 함께 remove + _lastMsgDay reset.
    //   _이전_ msg-row 만 remove → date-divider 잔존 → 다음 메시지 시 중복 추가 → 2개 보임.
    else if (data.type === "catchlink_clear") {
      document.querySelectorAll('.msg-row.tl-row').forEach(function(el){ el.remove(); });
      document.querySelectorAll('#chat .date-divider').forEach(function(el){ el.remove(); });
      _lastMsgDay = "";
    }
    else if (data.type === "clipboard_from_pc") {
      // 레거시 이벤트 — 무시 (catchlink_new 가 렌더 담당)
      return;
    }
    // v5.2 (2026-04-26): share_link_created 카드 폐기. 이제 catchlink_new text 로 옴.
    //   사용자가 채팅에 도착한 URL 을 길게 눌러 OS 공유 시트로 카톡 직접 전송.
    // v5.2 (2026-04-26): 노크 (OTP) — 모바일에서도 [허용]/[거부] 가능.
    else if (data.type === "knock_request") {
      _renderKnockCardMobile(data);
      _showNotif("캐치박스", "🔔 친구가 입장하려 합니다 — 허용/거부 선택");
    }
    // Phase 5-R16 (2026-05-23): 다른 client (PC 또는 다른 모바일) 가 결정한 노크 → 여기 카드도 닫기.
    //   _markKnockCardDecidedMobile 은 _knockCards 에 없으면 noop 이라 idempotent.
    else if (data.type === "knock_decided") {
      if (data.knock_id) _markKnockCardDecidedMobile(data.knock_id, data.decision);
    }
  }

  // v5.2 (2026-04-26): 모바일 노크 카드 — PC 와 같은 동작
  var _knockCards = {};
  function _renderKnockCardMobile(payload) {
    var knockId = payload.knock_id;
    if (!knockId || _knockCards[knockId]) return;
    var folder = payload.folder_name || payload.label || "공유";
    var guestIp = payload.guest_ip || "?";
    var totalSec = payload.timeout_sec || 300;

    function _fmt(s) { var m=Math.floor(s/60), sec=s%60; return m+":"+(sec<10?"0"+sec:sec); }

    var html = ""
      + '<div class="msg-knock" data-knock-id="' + esc(knockId) + '">'
      + '  <div class="mk-head">'
      + '    <span class="mk-icon">🔔</span>'
      + '    <span class="mk-title">손님이 왔어요!</span>'
      + '  </div>'
      + '  <div class="mk-body">'
      + '    <div><b>' + esc(folder) + '</b> 폴더에 누가 들어오려 합니다.</div>'
      + '    <div class="mk-meta">📍 ' + esc(guestIp) + ' · 자동 거부까지 <span class="mk-secs">' + _fmt(totalSec) + '</span></div>'
      + '  </div>'
      + '  <div class="mk-actions">'
      + '    <button type="button" class="mk-btn mk-deny" data-knock-id="' + esc(knockId) + '">🚫 거부</button>'
      + '    <button type="button" class="mk-btn mk-allow" data-knock-id="' + esc(knockId) + '">✅ 허용</button>'
      + '  </div>'
      + '</div>';
    addBotMsg(html, null, "");

    var card = document.querySelector('.msg-knock[data-knock-id="' + knockId.replace(/"/g, '\\"') + '"]');
    if (!card) return;
    var secsEl = card.querySelector('.mk-secs');
    var secondsLeft = totalSec;
    var timer = setInterval(function() {
      secondsLeft--;
      if (secsEl) secsEl.textContent = _fmt(Math.max(0, secondsLeft));
      if (secondsLeft <= 0) {
        clearInterval(timer);
        _markKnockCardExpiredMobile(knockId);
      }
    }, 1000);
    _knockCards[knockId] = { card: card, timer: timer };

    // 클릭 핸들러
    card.querySelector('.mk-allow').addEventListener('click', function() { _decideKnockMobile(knockId, 'approved'); });
    card.querySelector('.mk-deny').addEventListener('click', function() { _decideKnockMobile(knockId, 'denied'); });
  }

  function _markKnockCardDecidedMobile(knockId, decision) {
    var entry = _knockCards[knockId];
    if (!entry) return;
    var card = entry.card;
    if (card) {
      card.classList.add('decided');
      card.classList.add(decision === 'approved' ? 'is-approved' : 'is-denied');
      var titleEl = card.querySelector('.mk-title');
      if (titleEl) titleEl.textContent = decision === 'approved' ? '✅ 입장 허용함' : '🚫 입장 거부함';
      var actions = card.querySelector('.mk-actions');
      if (actions) actions.style.display = 'none';
    }
    if (entry.timer) clearInterval(entry.timer);
    delete _knockCards[knockId];
  }
  function _markKnockCardExpiredMobile(knockId) {
    var entry = _knockCards[knockId];
    if (!entry) return;
    var card = entry.card;
    if (card) {
      card.classList.add('decided', 'is-denied');
      var titleEl = card.querySelector('.mk-title');
      if (titleEl) titleEl.textContent = '⏱ 시간 초과 (자동 거부)';
      var actions = card.querySelector('.mk-actions');
      if (actions) actions.style.display = 'none';
    }
    delete _knockCards[knockId];
  }
  function _decideKnockMobile(knockId, decision) {
    _markKnockCardDecidedMobile(knockId, decision);
    fetch('/api/v5/share/knock/decide', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ knock_id: knockId, decision: decision }),
    }).catch(function(e) { console.warn('[mob/knock] decide failed:', e); });
  }

  // v5.2 (2026-04-26): 카드 폐기. URL 텍스트 메시지로 통합. Web Share API 우회 불필요.
  //   사용자가 채팅 안 URL 을 길게 누르면 안드로이드 크롬이 자체 컨텍스트 메뉴 + "링크 공유"
  //   옵션 띄워서 카톡/텔레그램 등 직접 공유 가능. (네이티브 OS 동작.)

  // ── 이벤트 바인딩 ──
  $plusBtn.addEventListener("click",function(){openChooser();});
  $textarea.addEventListener("input",function(){_autoResize();_toggleSendBtn();});
  /* Phase 6-U109 (2026-05-27): Enter = 줄바꿈 (textarea 기본). _이전_ "Enter = 전송" 은
     모바일에서 Shift 키 없어 줄바꿈 불가능 버그. 전송은 send 버튼 click 전담 (카톡/텔레그램 패턴). */

  // Phase 1C-revised (2026-04-18): textarea 에 이미지 붙여넣기 → 자동 업로드.
  //   Chrome Android 는 HTTP 환경에서도 paste 이벤트의 clipboardData.items 접근이
  //   가능하다 (사용자 제스처 기반). navigator.clipboard.read() 와 달리 Secure
  //   Context 강제 없음. 텍스트 붙여넣기는 브라우저 기본 동작 그대로 두고 이미지만
  //   가로채서 handleUpload() 로 전달.
  $textarea.addEventListener("paste",function(e){
    try {
      var items = (e.clipboardData && e.clipboardData.items) || [];
      var images = [];
      for (var i=0; i<items.length; i++) {
        var it = items[i];
        if (it && it.kind === "file" && it.type && it.type.indexOf("image/") === 0) {
          var f = it.getAsFile();
          if (f) images.push(f);
        }
      }
      if (images.length > 0) {
        e.preventDefault();
        handleUpload(images);
      }
      // 이미지 없으면 기본 동작 그대로 — textarea 에 텍스트 채워짐.
    } catch(err) {
      console.warn("[mobile] paste handler failed:", err);
    }
  });
  $sendBtn.addEventListener("click",function(){sendTextMessage();});

  // Phase 1C v3 revised (2026-04-18): 📋 클립보드 버튼 제거됨. HTML 에서도 삭제.
  //   textarea 꾹 눌러 OS 붙여넣기 경로로 대체. 일반 메시지 전송은 기존 ↑ 버튼.

  // ── 초기화 ──
  _log("v2 init");
  (async function(){
    // Phase 6-U97 (2026-05-27): _addDateDiv() 호출 폐기_ — 옛 패턴 (페이지 진입 시 무조건
    //   today date-divider 추가) 이 _고정 헤더 1개 잔존_ 버그 원인.
    //   _이제_ 첫 메시지 시점 자동 추가 (Phase 6-U92, U96) 패턴으로 충분.
    //   대화 지운 후 진입 = 0 헤더, 첫 메시지 시 1 헤더 자동 추가.
    await loadChatHistory();
    if(!_historyLoaded) showOnboarding();
    // V3 MOBILE-V3-UNIFY: 전역 자동 캐치 설정 초기 동기화
    _fetchAutoCatchFlag();
    connectWS();
    _reqNotif();
    setTimeout(_checkHTTP,3000);
    setInterval(function(){if(!ws||ws.readyState!==WebSocket.OPEN){if(wsRetry>=WS_MAX_RETRY)wsRetry=0;connectWS();}},30000);
  })();

})();
