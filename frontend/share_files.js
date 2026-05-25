/**
 * CatchBox V4 — Guest Share View
 * v3: 통합 첫 화면 — 히어로 헤더 + 즉시 그리드 + 스와이프 뷰어 + 다운로드
 */
(function () {
  "use strict";

  var BASE = location.protocol + "//" + location.host;
  var $content  = document.getElementById("sf-content");
  var $toast    = document.getElementById("sf-toast");
  var $hero     = document.getElementById("sf-hero");
  var $header   = document.getElementById("sf-header");
  var $toolbar  = document.getElementById("sf-toolbar");
  var $selCount = document.getElementById("sf-sel-count");

  // Lightbox
  var $lightbox  = document.getElementById("sf-lightbox");
  var $lbImg     = document.getElementById("sf-lb-img");
  var $lbVideo   = document.getElementById("sf-lb-video");
  var $lbCounter = document.getElementById("sf-lb-counter");
  var $lbBody    = document.getElementById("sf-lb-body");
  var $lbCheck   = document.getElementById("sf-lb-check");
  var $lbDl      = document.getElementById("sf-lb-dl");
  var $lbDlSel   = document.getElementById("sf-lb-dlsel");

  // URL → token + rel + access key (V5)
  var pathParts = location.pathname.replace(/\/+$/, "").split("/");
  var TOKEN = pathParts[2] || "";
  var urlParams = new URLSearchParams(location.search);
  var currentRel = urlParams.get("rel") || "";
  var isRoot = !currentRel;

  // V5 (2026-04-26): access key — 모든 API 호출 + 내부 nav URL 에 ?k= 또는 &k= 부착.
  //   서버 측 _resolve_share 가 token=user_token 인 경우 ?k= 으로 link 매칭.
  var ACCESS_KEY = urlParams.get("k") || "";
  function kSep(hasQ) {
    if (!ACCESS_KEY) return "";
    return (hasQ ? "&" : "?") + "k=" + encodeURIComponent(ACCESS_KEY);
  }

  // State
  var allItems = [];
  var mediaItems = [];  // image + video 통합 (라이트박스용)
  var selectedSet = new Set();
  var selectMode = false;
  // 2026-05-23: sprite 시스템 폐기 (PC 직결 25 MB/s 후 단순 WebP thumb 으로 회귀).
  //   PAGE_SIZE 100 유지 — 페이지 nav 빈도 낮추는 의미 그대로.
  var PAGE_SIZE = 100;

  // ─────────────────────────────────────────────────────────────
  // 2026-05-14 (FFMPEG-ZERO v2.3): 영상 셀 native first-frame 미리보기.
  //   문제 (PC 크롬): 13개 영상 동시 preload 시 디코드 경쟁 → rVFC 4초 안에 fire 못 함.
  //   문제 (모바일): user gesture 전엔 frame 그리지 않음 → rVFC fire 안 함.
  //   해결:
  //     1) Lazy load — IntersectionObserver 로 보이는 셀만 src 부여 (동시성 제어)
  //     2) play() → pause() 트릭 — muted 자동재생 정책 통과 + 첫 프레임 강제 디코드
  //     3) seeked 또는 rVFC 둘 중 먼저 발화한 신호로 opacity 1
  //     4) 가드 8초 (워밍업 시간 고려), HEVC 면 결국 fire 안 함 → display:none
  // ─────────────────────────────────────────────────────────────
  var _sfVideoObserver = null;
  if (typeof IntersectionObserver === "function") {
    _sfVideoObserver = new IntersectionObserver(function (entries) {
      entries.forEach(function (entry) {
        if (!entry.isIntersecting) return;
        var v = entry.target;
        if (v.tagName !== "VIDEO") return;
        if (!v.getAttribute("src") && v.dataset.src) {
          v.setAttribute("src", v.dataset.src);
          v.removeAttribute("data-src");
          // observer 에서 해제 (한 번만 로드)
          _sfVideoObserver.unobserve(v);
        }
      });
    }, { rootMargin: "200px 0px", threshold: 0.01 });
  }

  function _sfBindLazyVideo(v) {
    if (!v || v.dataset.lazyBound === "1") return;
    v.dataset.lazyBound = "1";
    if (_sfVideoObserver) {
      _sfVideoObserver.observe(v);
    } else {
      // IntersectionObserver 미지원 (구형 브라우저) → 즉시 로드
      if (v.dataset.src) {
        v.setAttribute("src", v.dataset.src);
        v.removeAttribute("data-src");
      }
    }
  }

  window._sfVideoCellMetaLoaded = function (v) {
    if (!v) return;
    try {
      var dur = (v.duration && isFinite(v.duration)) ? v.duration : 0;
      var t = 0;
      if (dur > 4) t = Math.min(2, dur / 4);
      else if (dur > 1) t = Math.min(1, dur / 2);

      var marked = false;
      var showFrame = function (source) {
        if (marked || !v.isConnected) return;
        // HEVC 검증: seeked 가 fire 해도 totalVideoFrames === 0 이면 디코더 실패.
        //   rVFC 는 실제 프레임 렌더 시에만 fire 하므로 검증 불필요.
        if (source === "seeked" && typeof v.getVideoPlaybackQuality === "function") {
          try {
            var q = v.getVideoPlaybackQuality();
            if (!q || q.totalVideoFrames === 0) return;  // HEVC 추정 → skip
          } catch (_) {}
        }
        marked = true;
        v.style.opacity = "1";
        v.dataset.firstFrame = "1";
      };

      // 신호 1) rVFC — 실제 프레임 렌더 (가장 신뢰성 높음)
      if (typeof v.requestVideoFrameCallback === "function") {
        v.requestVideoFrameCallback(function () { showFrame("rvfc"); });
      }
      // 신호 2) seeked — seek 완료 (PC 크롬에서 rVFC 가 안 fire 하는 경우 백업)
      v.addEventListener("seeked", function () { showFrame("seeked"); }, { once: true });

      // seek 트리거 + play/pause 트릭으로 디코더 워밍업
      try { v.currentTime = t; } catch (_) {}
      try {
        v.muted = true;
        var pr = v.play();
        if (pr && typeof pr.then === "function") {
          pr.then(function () {
            // 짧게 재생 후 pause — 첫 프레임 강제 디코드
            setTimeout(function () { try { v.pause(); } catch (_) {} }, 120);
          }).catch(function () { /* autoplay 차단 — seeked 폴백 사용 */ });
        }
      } catch (_) {}
    } catch (_) {}
  };

  window._sfVideoCellFailed = function (v) {
    if (!v) return;
    try { v.style.display = "none"; } catch (_) {}
  };

  // 새로 추가된 <video> 셀에 8초 후 firstFrame 미설정 시 숨김 (HEVC 가드).
  function _sfScheduleVideoCellGuard(scope) {
    var root = scope || document;
    var vids = root.querySelectorAll
      ? root.querySelectorAll("video.sf-item-vid:not([data-guarded])")
      : [];
    for (var i = 0; i < vids.length; i++) {
      (function (v) {
        v.dataset.guarded = "1";
        _sfBindLazyVideo(v);
        setTimeout(function () {
          if (!v.isConnected) return;
          if (v.dataset.firstFrame === "1") return;
          try { v.style.display = "none"; } catch (_) {}
        }, 8000);
      })(vids[i]);
    }
  }

  var CAT_ICON = {
    video: "\uD83C\uDFAC", audio: "\uD83C\uDFB5",
    image: "\uD83D\uDDBC\uFE0F", subtitle: "\uD83D\uDCDD",
    document: "\uD83D\uDCC4", archive: "\uD83D\uDDC4\uFE0F",
    pdf: "\uD83D\uDCD5",
    other: "\uD83D\uDCC4", folder: "\uD83D\uDCC1"
  };

  // v5.4 (2026-04-27): 데이터 확장자별 아이콘 보완.
  //   백엔드는 image/video/audio/subtitle/other 만 보내므로 'other' 일 때
  //   확장자로 직관적 이모지 매핑 → 그리드에서 파일 종류 식별 용이.
  var EXT_ICON = {
    pdf: "\uD83D\uDCD5",
    zip: "\uD83D\uDDC4\uFE0F", rar: "\uD83D\uDDC4\uFE0F",
    "7z": "\uD83D\uDDC4\uFE0F", tar: "\uD83D\uDDC4\uFE0F", gz: "\uD83D\uDDC4\uFE0F",
    doc: "\uD83D\uDCDD", docx: "\uD83D\uDCDD", txt: "\uD83D\uDCDD",
    xls: "\uD83D\uDCCA", xlsx: "\uD83D\uDCCA", csv: "\uD83D\uDCCA",
    ppt: "\uD83D\uDCCA", pptx: "\uD83D\uDCCA",
    hwp: "\uD83D\uDCDD", hwpx: "\uD83D\uDCDD",
    exe: "\u2699\uFE0F", msi: "\u2699\uFE0F", apk: "\u2699\uFE0F",
    json: "\uD83D\uDCC4", xml: "\uD83D\uDCC4", html: "\uD83D\uDCC4",
    md: "\uD83D\uDCDD", log: "\uD83D\uDCDD"
  };
  function pickIcon(it) {
    if (it.kind === "folder") return CAT_ICON.folder;
    var byExt = EXT_ICON[(it.ext || "").toLowerCase()];
    if (byExt) return byExt;
    return CAT_ICON[it.category] || CAT_ICON.other;
  }

  // ── Utils ─────────────────────────────────────────────────────
  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }
  function toast(msg) {
    $toast.textContent = msg;
    $toast.classList.add("show");
    setTimeout(function () { $toast.classList.remove("show"); }, 2200);
  }
  function formatSize(bytes) {
    if (!bytes) return "";
    var k = 1024;
    if (bytes < k) return bytes + " B";
    if (bytes < k * k) return (bytes / k).toFixed(1) + " KB";
    if (bytes < k * k * k) return (bytes / k / k).toFixed(1) + " MB";
    return (bytes / k / k / k).toFixed(1) + " GB";
  }

  // ── API ───────────────────────────────────────────────────────
  function fetchList(rel, page) {
    return fetch(BASE + "/api/share/" + TOKEN + "/list?rel=" +
      encodeURIComponent(rel || "") + "&page=" + (page || 1) +
      "&page_size=" + PAGE_SIZE + kSep(true)).then(function (r) { return r.json(); });
  }
  function fetchInfo() {
    return fetch(BASE + "/api/share/" + TOKEN + "/info" + kSep(false)).then(function (r) { return r.json(); });
  }

  // ── URL helpers ───────────────────────────────────────────────
  function thumbUrl(item) {
    return "/api/share/" + TOKEN + "/thumb?rel=" + encodeURIComponent(item.rel || "") + kSep(true);
  }
  // 2026-05-17: 라이트박스용 preview URL (1600px). 원본 대비 5~30배 작아 LAN 에서 즉시 로드.
  function previewUrl(item) {
    return "/api/share/" + TOKEN + "/thumb?size=preview&rel=" + encodeURIComponent(item.rel || "") + kSep(true);
  }
  function streamUrl(item) {
    return "/api/share/" + TOKEN + "/stream?rel=" + encodeURIComponent(item.rel || "") + kSep(true);
  }

  // ── Download ──────────────────────────────────────────────────
  // 2026-05-16: ?download=1 추가 — 백엔드가 Content-Disposition: attachment 부여.
  //   이전엔 stream 응답이 video/mp4 inline 으로 떨어져 일부 브라우저가 새 탭에 재생
  //   시도 (특히 모바일) → 실제 저장 안 됨. download=1 로 강제 다운로드 모드.
  function downloadUrl(item) {
    return streamUrl(item) + "&download=1";
  }
  function downloadFile(item) {
    var a = document.createElement("a");
    a.href = downloadUrl(item);
    a.download = item.name || "download";
    a.style.display = "none";
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    toast(item.name + " 저장 시작");
  }

  function downloadZip(fileRels, folderRel) {
    // Phase 5.5b (2026-05-22, ChatGPT 권장):
    //   folder-only 다운로드 → GET <a href> (브라우저 native streaming, 메모리 0)
    //   selection (파일 N개) → 기존 POST blob() (선택은 보통 작아서 OK)
    if (!fileRels || fileRels.length === 0) {
      // folder 전체 — native GET download
      var fRel = folderRel || currentRel || "";
      var url = BASE + "/api/share/" + TOKEN + "/zip?folder=" +
        encodeURIComponent(fRel) + kSep(true);
      toast("ZIP 다운로드 시작");
      var a = document.createElement("a");
      a.href = url;
      a.download = "CatchBox.zip";
      a.style.display = "none";
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      return;
    }
    // selection — POST blob (기존 방식 유지, 보통 메모리 부담 작음)
    toast("ZIP 파일 준비 중...");
    fetch(BASE + "/api/share/" + TOKEN + "/zip" + kSep(false), {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ files: fileRels }),
    }).then(function (resp) {
      if (!resp.ok) throw new Error("zip failed");
      return resp.blob();
    }).then(function (blob) {
      var url = URL.createObjectURL(blob);
      var a = document.createElement("a");
      a.href = url;
      a.download = "CatchBox.zip";
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      URL.revokeObjectURL(url);
      toast("다운로드 완료!");
    }).catch(function () {
      toast("다운로드 실패");
    });
  }

  function downloadEachImage(rels) {
    // 이미지를 한 장씩 순차 다운로드 — 브라우저 기본 동작에 맡김.
    // 사용자 환경(크롬/카톡/텔레그램/Safari)이 각자의 저장 경로를 갖고
    // 있으므로 JS 에서 강제 분기하지 않는다.
    var total = rels.length, done = 0;
    toast(total + "장 저장 시작...");
    function next() {
      if (done >= total) { toast(total + "장 저장 완료!"); return; }
      var rel = rels[done];
      var item = findItem(rel);
      var a = document.createElement("a");
      a.href = streamUrl({ rel: rel });
      a.download = (item && item.name) || "image_" + (done + 1);
      a.style.display = "none";
      document.body.appendChild(a);
      a.click();
      document.body.removeChild(a);
      done++;
      setTimeout(next, 500);
    }
    next();
  }

  // ═══════════════════════════════════════════════════════════════
  // Header
  // ═══════════════════════════════════════════════════════════════

  // v4.11.14 (2026-04-25): 리디자인된 히어로 헤더 렌더링.
  //   · 제목은 HTML 에 하드코딩된 "캐치박스으로 공유된 보관함" 을 그대로 쓴다.
  //     MVP 는 폴더/파일 구분 없이 '보관함' 으로 통일 (사용자 결정).
  //   · 파일수 · 용량은 큰 숫자 카드가 아니라 제목 아래 **한 줄 소형 메타**
  //     로 강등 — "553개 파일 · 66.3MB" 스타일.
  //   · label 은 브라우저 탭 제목(window.title) 에만 반영하여 사용자가
  //     지정한 이름이 공유 링크 북마크 표시 이름으로 유지되도록.
  function showHero(label, totalCount, totalSize) {
    // 2026-05-22: 미니멀 HTML 로 전환하면서 sf-hero element 제거됨.
    // $hero 가 null 이어도 메타 텍스트는 sf-hero-meta-text (summary 안) 가 표시.
    if ($hero) $hero.style.display = "";
    // v4.11.15: summary 바 안으로 메타 이동.
    //   · sf-hero-meta-text 가 "N개 파일 · XX MB" 같은 요약을 담당.
    //   · "📦" 아이콘은 HTML 에 이미 있으므로 텍스트만 넣는다.
    //   · 파일 개수/용량 없으면 "보관함" 폴백.
    var parts = [];
    if (totalCount > 0) parts.push(totalCount + "개 파일");
    if (totalSize  > 0) parts.push(formatSize(totalSize));
    var metaTextEl = document.getElementById("sf-hero-meta-text");
    if (metaTextEl) {
      metaTextEl.innerHTML = parts.length
        ? parts.join('<span class="sf-meta-sep">·</span>').replace(/(\d+(?:\.\d+)?\s*(?:KB|MB|GB|B))/,
            '<span class="sf-meta-size">$1</span>')
        : (label || "보관함");
    }
    // 브라우저 탭: 사용자가 공유 시 지정한 라벨이 있으면 그걸 우선.
    document.title = (label ? label + " · " : "") + "캐치박스 공유 링크";
  }

  function showSubHeader(title) {
    $header.classList.add("show");
    document.getElementById("sf-title").textContent = title || "파일";
    document.title = title + " · CatchBox";
  }

  // ═══════════════════════════════════════════════════════════════
  // Render Grid
  // ═══════════════════════════════════════════════════════════════

  function renderItems(items) {
    if (!items || items.length === 0) {
      $content.innerHTML = '<div class="sf-empty">아직 파일이 없어요</div>';
      return;
    }
    allItems = items;
    mediaItems = items.filter(function (it) {
      return it.category === "image" || it.category === "video";
    });

    var html = '<div class="sf-grid" id="sf-grid">';
    for (var i = 0; i < items.length; i++) {
      html += renderItem(items[i]);
    }
    html += '</div>';
    $content.innerHTML = html;
    bindItemEvents();
  }

  function renderItem(it) {
    // 2026-05-23: sprite 폐기 → 단순 WebP thumb 으로 회귀 (PC 직결 25 MB/s).
    var isFolder = it.kind === "folder";
    var icon = pickIcon(it);
    var isImage = !isFolder && it.category === "image";
    var cls = "sf-item" + (isFolder ? " folder" : " file");
    // 이미지 아닌 file (영상/PDF/문서/압축/등) = 라벨 노출
    if (!isImage && !isFolder) cls += " non-media";
    if (selectMode) cls += " select-mode";
    if (selectedSet.has(it.rel)) cls += " selected";

    var thumbHtml;
    if (isFolder) {
      thumbHtml = '<div class="sf-item-icon">' + icon + '</div>';
    } else if (isImage) {
      // 이미지 = lazy WebP thumb (browser native lazy loading + CF/PC cache).
      thumbHtml = '<div class="sf-item-icon" style="position:absolute;inset:0">' + icon + '</div>' +
        '<img class="sf-item-thumb" src="' + esc(thumbUrl(it)) + '" alt="" loading="lazy" decoding="async" style="position:relative;z-index:1">';
    } else {
      // 영상 / 비미디어 (PDF/문서/압축/실행/오디오/자막) — 아이콘 + 확장자 배지.
      // 영상은 thumb 호출 X (생성 신뢰 낮음, 직접 라이트박스 진입 시 preview 만 호출).
      var extBadge = (it.ext) ? '<div class="sf-item-ext">' + esc(String(it.ext).toUpperCase()) + '</div>' : '';
      thumbHtml = '<div class="sf-item-icon">' + icon + extBadge + '</div>';
    }

    // 동영상 배지 (▷ 표시)
    var videoBadge = (it.category === "video") ? '<div class="sf-video-badge"></div>' : '';

    var label = '<div class="sf-item-label">' + esc(it.name) + '</div>';

    return '<div class="' + cls + '" data-rel="' + esc(it.rel) + '" data-kind="' +
      (isFolder ? "folder" : it.category) + '">' +
      '<div class="sf-item-check">✓</div>' +
      videoBadge + thumbHtml + label +
    '</div>';
  }

  function appendItems(items) {
    var grid = document.getElementById("sf-grid");
    if (!grid) return;
    for (var i = 0; i < items.length; i++) {
      var it = items[i];
      allItems.push(it);
      if (it.category === "image" || it.category === "video") mediaItems.push(it);
      var tmp = document.createElement("div");
      tmp.innerHTML = renderItem(it);
      grid.appendChild(tmp.firstChild);
    }
    bindItemEvents();
    // 2026-05-14 (FFMPEG-ZERO v2.2): 새로 추가된 영상 셀에 HEVC 가드 부여
    _sfScheduleVideoCellGuard(grid);
  }

  function bindItemEvents() {
    var items = document.querySelectorAll(".sf-item");
    for (var i = 0; i < items.length; i++) {
      if (items[i]._bound) continue;
      items[i]._bound = true;
      (function (el) {
        el.addEventListener("click", function () {
          var rel = el.getAttribute("data-rel");
          var kind = el.getAttribute("data-kind");
          if (selectMode) { toggleSelect(el, rel); return; }
          var item = findItem(rel);
          if (!item) return;
          if (kind === "folder") {
            var fRel = item.guest_rel || item.rel || "";
            location.href = "/share/" + TOKEN + "/files?rel=" + encodeURIComponent(fRel) + kSep(true);
          } else if (kind === "image" || kind === "video") {
            openLightbox(item);
          } else if (kind === "audio") {
            var backParam = encodeURIComponent(location.pathname + location.search);
            location.href = "/share/" + TOKEN + "/player?rel=" +
              encodeURIComponent(item.rel) + "&back=" + backParam + kSep(true);
          } else {
            downloadFile(item);
          }
        });
      })(items[i]);
    }
  }

  function findItem(rel) {
    for (var i = 0; i < allItems.length; i++) {
      if (allItems[i].rel === rel) return allItems[i];
    }
    return null;
  }

  // ═══════════════════════════════════════════════════════════════
  // Select Mode
  // ═══════════════════════════════════════════════════════════════

  function enterSelectMode() {
    selectMode = true;
    selectedSet.clear();
    document.getElementById("sf-btn-select").classList.add("active");
    document.getElementById("sf-btn-select").textContent = "선택 중";
    $toolbar.classList.add("show");
    updateSelectUI();
    var items = document.querySelectorAll(".sf-item.file");
    for (var i = 0; i < items.length; i++) items[i].classList.add("select-mode");
  }

  function exitSelectMode() {
    selectMode = false;
    selectedSet.clear();
    document.getElementById("sf-btn-select").classList.remove("active");
    document.getElementById("sf-btn-select").textContent = "선택";
    $toolbar.classList.remove("show");
    var items = document.querySelectorAll(".sf-item");
    for (var i = 0; i < items.length; i++) items[i].classList.remove("select-mode", "selected");
  }

  function toggleSelect(el, rel) {
    if (el.classList.contains("folder")) return;
    if (selectedSet.has(rel)) { selectedSet.delete(rel); el.classList.remove("selected"); }
    else { selectedSet.add(rel); el.classList.add("selected"); }
    updateSelectUI();
  }

  function selectAll() {
    var items = document.querySelectorAll(".sf-item.file");
    for (var i = 0; i < items.length; i++) {
      var rel = items[i].getAttribute("data-rel");
      selectedSet.add(rel);
      items[i].classList.add("selected");
    }
    updateSelectUI();
  }

  function updateSelectUI() {
    $selCount.textContent = selectedSet.size + "개 선택";
  }

  document.getElementById("sf-btn-select").addEventListener("click", function () {
    if (selectMode) exitSelectMode(); else enterSelectMode();
  });
  document.getElementById("sf-btn-dlall").addEventListener("click", function () {
    downloadZip([], currentRel);
  });
  document.getElementById("sf-btn-selall").addEventListener("click", selectAll);
  document.getElementById("sf-btn-dlsel").addEventListener("click", function () {
    if (selectedSet.size === 0) { toast("파일을 선택해 주세요"); return; }
    var rels = Array.from(selectedSet);
    // 이미지만 선택된 경우 → 한 장씩 갤러리 저장 (ZIP 없이)
    var allImage = rels.every(function (r) {
      var it = findItem(r);
      return it && it.category === "image";
    });
    if (allImage && rels.length <= 30) {
      downloadEachImage(rels);
    } else {
      downloadZip(rels, "");
    }
  });
  document.getElementById("sf-btn-cancel").addEventListener("click", exitSelectMode);

  // ═══════════════════════════════════════════════════════════════
  // Lightbox (Photo/Video Viewer + Swipe + Pinch Zoom + Select)
  // ═══════════════════════════════════════════════════════════════

  var lbIndex = 0;
  var lbSelected = new Set();  // 라이트박스 내 선택된 rel 집합
  // 2026-05-16 v4: 라이트박스 카운터 분모 sticky 값.
  //   openLightbox 시 1회 설정 (API 의 전체 미디어 개수 기준). 백그라운드 로드 중에도 안 바뀜.
  var _lbDenomSticky = 0;
  // API 응답의 total_media 캐시 (가장 최신 페이지 로드 시 갱신)
  var _lastListTotalMedia = 0;

  // ── 픽셀 델타 기반 정밀 줌 (비율 대신 절대 픽셀 차이로 자연스럽게) ──
  var zScale = 1, zPanX = 0, zPanY = 0;
  var _pinchDist0 = 0, _pinchScale0 = 1;
  var _touchStartX = 0, _touchStartY = 0;
  var _panStartX = 0, _panStartY = 0;
  var _swipeDx = 0, _isSwiping = false;
  var _lastTapTime = 0;

  // 줌 감도: 500px 핀치 = scale +1 (매우 점진적)
  var PINCH_PX_PER_UNIT = 500;

  function _resetZoom() {
    zScale = 1; zPanX = 0; zPanY = 0;
    $lbImg.style.transform = "";
  }

  function _applyTransform() {
    // transform-origin: center center 기준. translate 을 scale 뒤로 (pre-scale 좌표)
    $lbImg.style.transform = "scale(" + zScale + ") translate(" +
      (zPanX / zScale) + "px," + (zPanY / zScale) + "px)";
  }

  function _clampPan() {
    if (zScale <= 1.01) { zPanX = 0; zPanY = 0; return; }
    var bw = $lbBody.clientWidth, bh = $lbBody.clientHeight;
    var iw = $lbImg.naturalWidth || 1, ih = $lbImg.naturalHeight || 1;
    // object-fit:contain 기준 실제 표시 크기 (1 이하로만 축소, 1보다 크게 확대 안 함)
    var fitScale = Math.min(bw / iw, bh / ih, 1);
    var sw = iw * fitScale * zScale, sh = ih * fitScale * zScale;
    // 이미지가 뷰포트보다 크면 그 차이의 절반까지 패닝
    var maxPanX = Math.max(0, (sw - bw) / 2);
    var maxPanY = Math.max(0, (sh - bh) / 2);
    zPanX = Math.max(-maxPanX, Math.min(maxPanX, zPanX));
    zPanY = Math.max(-maxPanY, Math.min(maxPanY, zPanY));
  }

  function _pinchDist(t) {
    var dx = t[0].clientX - t[1].clientX;
    var dy = t[0].clientY - t[1].clientY;
    return Math.sqrt(dx * dx + dy * dy);
  }

  function _setZoomAroundPoint(newScale, screenX, screenY) {
    newScale = Math.max(1, Math.min(5, newScale));
    if (newScale === zScale) return;
    var rect = $lbBody.getBoundingClientRect();
    var cx = screenX - rect.left - rect.width / 2;
    var cy = screenY - rect.top - rect.height / 2;
    var d = newScale / zScale;
    zPanX = cx - (cx - zPanX) * d;
    zPanY = cy - (cy - zPanY) * d;
    zScale = newScale;
  }

  // ── 현재 미디어 종류에 따라 img/video 전환 ──
  function _showMedia(item) {
    _resetZoom();
    _hideHevcFallback();  // 이전 영상에서 발동된 fallback overlay 해제
    if (item.category === "video") {
      $lbImg.style.display = "none";
      $lbImg.removeAttribute("src");
      $lbVideo.style.display = "block";
      $lbVideo.style.opacity = "1";  // 다음 영상 대비 opacity 복원
      $lbVideo.muted = false;
      // 동영상 재생 중에는 스와이프 제스처가 비디오에 먹히므로
      // 모바일에서도 좌우 네비 버튼을 노출 — 탭으로 넘길 수 있게.
      $lightbox.classList.add("show-nav");

      // 2026-05-16 v2: 즉시 fallback 폐기. 모든 플랫폼에서 try-play-first.
      //   - Edge 에 Windows HEVC 확장 설치된 PC → 인라인 재생 ✅
      //   - Chrome 데스크탑 (HEVC 불가) → 'error' 이벤트 ~1초 → fallback
      //   - Android/iOS (하드웨어 디코더) → 인라인 재생 ✅
      //   - 그 외 silent-fail → 5초 frame-check fallback
      //   이전 즉시 fallback 은 사용자의 브라우저 능력을 무시하고 무조건 다운로드 강요 → 후퇴.
      {
        $lbVideo.src = streamUrl(item);
        $lbVideo.load();
        // 자동 재생 시도 — 모바일은 정책상 muted 아니면 거부할 수 있으므로
        // 1차로 소리 있는 재생을 시도하고 실패하면 muted 로 재시도.
        var _playP = $lbVideo.play();
        if (_playP && typeof _playP.catch === "function") {
          _playP.catch(function () {
            $lbVideo.muted = true;
            $lbVideo.play().catch(function () { /* 조용히 포기 — 사용자 탭 대기 */ });
          });
        }
        // rVFC 기반 frame-check 폴백 — 2026-05-16 v3: 5초 → 1.8초 단축.
        //   브라우저가 1.8초 안에 첫 프레임도 못 그리면 거의 확실히 디코딩 실패.
        //   사용자 대기 시간 크게 감소.
        var _frameRendered = false;
        var _onError = function () { _showHevcFallback(item, "error event"); };
        $lbVideo.addEventListener("error", _onError, { once: true });
        if (typeof $lbVideo.requestVideoFrameCallback === "function") {
          $lbVideo.requestVideoFrameCallback(function () { _frameRendered = true; });
        }
        setTimeout(function () {
          if (!$lightbox.classList.contains("show")) return;
          if (_frameRendered) return;
          _showHevcFallback(item, "no video frames decoded (HEVC)");
        }, 1800);
      }
    } else {
      $lbVideo.style.display = "none";
      $lbVideo.pause();
      $lbVideo.removeAttribute("src");
      $lbVideo.load();
      $lbImg.style.display = "block";
      $lightbox.classList.remove("show-nav");
      // 2026-05-17 v5: 원본(streamUrl, 5~15MB) 대신 preview(thumb?size=preview, ~300KB) 로드.
      //   - LAN 에서 거의 즉시 표시 (50~100ms)
      //   - 1600px 이면 4K 모니터에서도 충분한 품질
      //   - 원본은 다운로드 / 줌(zoom) 시에만 사용
      _showLoadingIndicator();
      $lbImg.onload = function () { _hideLoadingIndicator(); };
      $lbImg.onerror = function () { _hideLoadingIndicator(); };
      $lbImg.src = previewUrl(item);
    }
  }

  // 2026-05-17: 라이트박스 로딩 인디케이터 — 200ms 이상 걸리면 노출, 아니면 깜빡임 없음.
  var _loadingTimer = null;
  function _showLoadingIndicator() {
    _hideLoadingIndicator();
    _loadingTimer = setTimeout(function () {
      var ind = document.getElementById("sf-lb-loading");
      if (!ind) {
        ind = document.createElement("div");
        ind.id = "sf-lb-loading";
        ind.style.cssText = "position:absolute;top:50%;left:50%;transform:translate(-50%,-50%);"
          + "width:36px;height:36px;border:3px solid rgba(255,255,255,0.2);"
          + "border-top-color:rgba(255,255,255,0.7);border-radius:50%;"
          + "animation:sf-lb-spin 0.8s linear infinite;z-index:5;pointer-events:none;";
        // 스피너 keyframe 한 번만 주입
        if (!document.getElementById("sf-lb-spin-style")) {
          var st = document.createElement("style");
          st.id = "sf-lb-spin-style";
          st.textContent = "@keyframes sf-lb-spin{to{transform:translate(-50%,-50%) rotate(360deg)}}";
          document.head.appendChild(st);
        }
        var body = $lbBody || $lightbox;
        body.appendChild(ind);
      }
      ind.style.display = "block";
    }, 200);
  }
  function _hideLoadingIndicator() {
    if (_loadingTimer) { clearTimeout(_loadingTimer); _loadingTimer = null; }
    var ind = document.getElementById("sf-lb-loading");
    if (ind) ind.style.display = "none";
  }

  // ─────────────────────────────────────────────────────────────
  // 2026-05-14 (FFMPEG-ZERO v2.2): 라이트박스 HEVC fallback overlay.
  //   브라우저가 HEVC/H.265 디코딩 실패 시 검정화면 + 소리만 나옴 → 사용자 당황.
  //   "📥 다운로드해서 재생" 버튼으로 PC 기본 플레이어 위임.
  // ─────────────────────────────────────────────────────────────
  function _hideHevcFallback() {
    var fb = document.getElementById("sf-lb-hevc-fb");
    if (fb) fb.style.display = "none";
  }
  function _showHevcFallback(item, reason) {
    if (!$lightbox.classList.contains("show")) return;
    try {
      $lbVideo.pause();
      $lbVideo.style.opacity = "0.15";
    } catch (_) {}
    // 2026-05-16: 플랫폼별 안내 카피 — PC 는 "Windows 기본 플레이어",
    //   모바일은 "갤러리 앱으로 보기" 가 더 직관적.
    var IS_MOBILE_UA = /Android|iPhone|iPad|iPod/i.test(navigator.userAgent);
    var btnLabel = IS_MOBILE_UA
      ? "📥 갤러리 앱에서 보기"
      : "📥 윈도우 기본 플레이어로 보기";
    var helpLine = IS_MOBILE_UA
      ? "다운로드 후 갤러리/사진 앱에서 자동 재생됩니다"
      : "다운로드 후 Windows 기본 플레이어로 자동 재생";
    var fb = document.getElementById("sf-lb-hevc-fb");
    if (!fb) {
      fb = document.createElement("div");
      fb.id = "sf-lb-hevc-fb";
      fb.style.cssText = "position:absolute;inset:0;background:rgba(10,10,15,.92);"
        + "color:#fff;display:flex;flex-direction:column;align-items:center;"
        + "justify-content:center;gap:14px;text-align:center;padding:24px;z-index:6;"
        // 2026-05-16: pointer-events 가 자식 영역 외부엔 통과되도록 → 좌우 nav 버튼 클릭 가능
        + "pointer-events:auto;";
      fb.innerHTML =
        '<div style="font-size:48px">🎬</div>' +
        '<div style="font-size:16px;line-height:1.6;max-width:420px;">' +
          '이 영상은 브라우저에서 바로 재생할 수 없는 코덱이에요.<br>' +
          '<span style="opacity:.7;font-size:13px">(보통 HEVC / H.265)</span>' +
        '</div>' +
        '<button id="sf-lb-hevc-dl" style="background:#3b82f6;color:#fff;border:0;' +
        'padding:12px 22px;border-radius:8px;font-size:14px;cursor:pointer;font-weight:600">' +
        btnLabel + '</button>' +
        '<div id="sf-lb-hevc-help" style="font-size:11.5px;opacity:.6;margin-top:-4px">' +
        helpLine + '</div>';
      var body = $lbBody || $lightbox;
      body.appendChild(fb);
    } else {
      // 동일 element 재사용 시 라벨 갱신 (모바일/PC 전환되어도 정확히)
      var lblEl = fb.querySelector("#sf-lb-hevc-dl");
      if (lblEl) lblEl.textContent = btnLabel;
      var hlpEl = fb.querySelector("#sf-lb-hevc-help");
      if (hlpEl) hlpEl.textContent = helpLine;
    }
    console.info("[share_files] HEVC fallback shown — reason:", reason);
    fb.style.display = "flex";
    var btn = fb.querySelector("#sf-lb-hevc-dl");
    if (btn) {
      btn.onclick = function (e) {
        e.stopPropagation();
        downloadFile(item);
      };
    }
  }

  function _updateLbUI() {
    var item = mediaItems[lbIndex];
    if (!item) return;
    // 2026-05-16 v4: 카운터 분모는 sticky — 한 번 라이트박스 열리면 끝까지 같은 값.
    //   이전엔 mediaItems.length 직접 사용 → 백그라운드 페이지 로드마다 분모 증가
    //   (5/30 → 5/60 → 5/90...) → 사용자가 "사진 숫자만 바뀌네" 라고 인지.
    //   _lbDenomSticky 가 openLightbox 에서 expectedTotalMedia 로 한 번만 설정됨.
    var denom = (_lbDenomSticky > mediaItems.length) ? _lbDenomSticky : mediaItems.length;
    $lbCounter.textContent = (lbIndex + 1) + " / " + denom;
    // 선택 체크 상태 반영
    if (lbSelected.has(item.rel)) { $lbCheck.classList.add("selected"); $lbCheck.textContent = "☑"; }
    else { $lbCheck.classList.remove("selected"); $lbCheck.textContent = "☐"; }
    // 선택 저장 버튼 표시
    if (lbSelected.size > 0) {
      $lbDlSel.style.display = "";
      $lbDlSel.textContent = lbSelected.size + "장 저장";
      $lbDl.style.display = "none";
    } else {
      $lbDlSel.style.display = "none";
      $lbDl.style.display = "";
    }
  }

  // 2026-05-14 (FAST-SEEK v1.1): 비호환 코덱 (HEVC 등) 감지.
  //   백엔드가 썸네일 생성 시 ffmpeg stderr 에서 코덱 파싱 → API 응답 video_codec.
  //   라이트박스 진입 가드 X — 라이트박스 안에서 fallback overlay 로 표시해야
  //   사용자가 좌우 화살표로 다른 사진/영상 탐색 가능.
  var _INCOMPATIBLE_CODECS = { hevc: 1, h265: 1, hev1: 1, hvc1: 1 };
  function _isIncompatibleCodec(codec) {
    if (!codec) return false;
    return !!_INCOMPATIBLE_CODECS[String(codec).toLowerCase()];
  }

  function openLightbox(item) {
    lbSelected.clear();
    for (var i = 0; i < mediaItems.length; i++) {
      if (mediaItems[i].rel === item.rel) { lbIndex = i; break; }
    }
    // 2026-05-16 v4: 분모 sticky 값 설정 — API 의 total_media (전체 미디어 개수)
    //   를 우선. 없으면 현재 로드된 mediaItems.length (지금까지 본 만큼).
    //   백그라운드 페이지 로드로 mediaItems 가 자라도 _lbDenomSticky 는 안 변함.
    _lbDenomSticky = (_lastListTotalMedia > 0) ? _lastListTotalMedia : mediaItems.length;
    showLbCurrent();
    $lightbox.classList.add("show");
    document.body.style.overflow = "hidden";
    // 전체 페이지 미리 로드 — 카운터가 총 개수와 맞고, 스와이프가 끊기지 않도록.
    _lbEagerLoadAll();
  }

  // 라이트박스가 열려 있는 동안에는 sentinel 이 화면 밖이라 IntersectionObserver
  // 가 더 이상 트리거되지 않으므로 직접 loadNextPage 를 연쇄 호출해서 모든
  // 페이지를 백그라운드로 받아온다.
  function _lbEagerLoadAll() {
    if (!hasMore || isLoading || typeof loadNextPage !== "function") {
      _updateLbUI();
      return;
    }
    loadNextPage(function () {
      // 라이트박스가 여전히 열려 있고 남은 페이지가 있으면 계속 로드
      if ($lightbox.classList.contains("show") && hasMore) {
        _lbEagerLoadAll();
      } else {
        _updateLbUI();
      }
    });
  }

  function closeLightbox() {
    $lightbox.classList.remove("show");
    document.body.style.overflow = "";
    $lbImg.src = "";
    $lbVideo.pause();
    $lbVideo.removeAttribute("src");
    $lbVideo.load();
    $lbVideo.style.opacity = "1";  // 다음 영상 진입 시 정상 표시
    _hideHevcFallback();
    _resetZoom();
    lbSelected.clear();
  }

  function showLbCurrent() {
    if (lbIndex < 0 || lbIndex >= mediaItems.length) return;
    // 2026-05-16: 이전 아이템의 HEVC fallback overlay 가 떠있으면 숨김 — 다음 미디어가
    //   이미지/정상 영상일 때 까만 오버레이가 그대로 남는 버그 방지.
    _hideHevcFallback();
    // 2026-05-16 v4: 이전 사진에서 zoom/pan 된 transform 이 다음 사진에도 적용되어
    //   "다음 사진이 화면 밖으로 나가 보이지 않는" 버그 → 매번 reset.
    //   사용자 보고: "스크롤로 넘기면 카운터만 바뀌고 사진은 안 바뀜" 의 원인.
    _resetZoom();
    var item = mediaItems[lbIndex];
    _showMedia(item);
    _updateLbUI();
    // 좌우 끝 버튼 disabled 상태 — 시각 신호
    var $prev = document.getElementById("sf-lb-prev");
    var $next = document.getElementById("sf-lb-next");
    if ($prev) $prev.disabled = (lbIndex <= 0);
    if ($next) $next.disabled = (lbIndex >= mediaItems.length - 1);
    // 2026-05-17 v5: preload 도 preview URL 사용 (원본 X). 한 장당 ~300KB 만 사전 fetch.
    //   범위 3장 → 5장 확대. preview 가 작아 네트워크 부담 적음.
    for (var po = 1; po <= 5; po++) {
      var pi = lbIndex - po;
      if (pi >= 0 && mediaItems[pi] && mediaItems[pi].category === "image") {
        var pImg = new Image(); pImg.src = previewUrl(mediaItems[pi]);
      }
      var ni = lbIndex + po;
      if (ni < mediaItems.length && mediaItems[ni] && mediaItems[ni].category === "image") {
        var nImg = new Image(); nImg.src = previewUrl(mediaItems[ni]);
      }
    }
  }

  function lbPrev() { if (lbIndex > 0) { lbIndex--; showLbCurrent(); } }
  function lbNext() { if (lbIndex < mediaItems.length - 1) { lbIndex++; showLbCurrent(); } }

  // ── 저장: 브라우저 기본 다운로드만 사용 ──
  //   웹에서 "기본 갤러리에 바로 저장" 을 보장하는 표준 API 는 없다
  //   (네이티브 앱만 가능). navigator.share 는 OS 공유시트를 여는데
  //   일부 인앱 브라우저(카톡 등)는 데이터 요금 경고까지 띄운다. →
  //   가장 단순한 `<a download>` 로만 저장하고, 저장 경로 / 갤러리
  //   연동은 각 브라우저·채팅앱의 기본 동작에 맡긴다.
  function saveToGallery(item) {
    downloadFile(item);
  }

  function saveSelectedToGallery() {
    var rels = Array.from(lbSelected);
    if (rels.length === 0) return;
    downloadEachImage(rels);
    lbSelected.clear();
    _updateLbUI();
  }

  function toggleLbSelect() {
    var item = mediaItems[lbIndex];
    if (!item) return;
    if (lbSelected.has(item.rel)) lbSelected.delete(item.rel);
    else lbSelected.add(item.rel);
    _updateLbUI();
  }

  document.getElementById("sf-lb-close").addEventListener("click", closeLightbox);
  document.getElementById("sf-lb-prev").addEventListener("click", lbPrev);
  document.getElementById("sf-lb-next").addEventListener("click", lbNext);
  $lbCheck.addEventListener("click", toggleLbSelect);
  $lbDl.addEventListener("click", function () {
    var item = mediaItems[lbIndex];
    if (item) saveToGallery(item);
  });
  $lbDlSel.addEventListener("click", saveSelectedToGallery);

  document.addEventListener("keydown", function (e) {
    if (!$lightbox.classList.contains("show")) return;
    if (e.key === "Escape") closeLightbox();
    if (e.key === "ArrowLeft") lbPrev();
    if (e.key === "ArrowRight") lbNext();
  });

  // ── 터치 제스처: 픽셀 델타 기반 정밀 핀치줌 + 패닝 + 스와이프 ──
  $lbBody.addEventListener("touchstart", function (e) {
    // 비디오 재생 중엔 터치 제스처 비활성 (비디오 컨트롤 우선)
    if ($lbVideo.style.display === "block" && e.target === $lbVideo) return;
    var t = e.touches;
    if (t.length === 2) {
      _isSwiping = false;
      _pinchDist0 = _pinchDist(t);
      _pinchScale0 = zScale;
      _panStartX = zPanX;
      _panStartY = zPanY;
    } else if (t.length === 1) {
      _touchStartX = t[0].clientX;
      _touchStartY = t[0].clientY;
      _panStartX = zPanX;
      _panStartY = zPanY;
      _swipeDx = 0;
      _isSwiping = (zScale <= 1.05);
    }
  }, { passive: false });

  $lbBody.addEventListener("touchmove", function (e) {
    if ($lbVideo.style.display === "block") return;
    e.preventDefault();
    var t = e.touches;
    if (t.length === 2) {
      // 픽셀 델타 기반 — 손가락 사이 간격이 500px 변하면 scale +1
      var dist = _pinchDist(t);
      var deltaPx = dist - _pinchDist0;
      var newScale = _pinchScale0 + deltaPx / PINCH_PX_PER_UNIT;
      // 핀치 중심점 기준 줌
      var midX = (t[0].clientX + t[1].clientX) / 2;
      var midY = (t[0].clientY + t[1].clientY) / 2;
      _setZoomAroundPoint(newScale, midX, midY);
      _isSwiping = false;
      _clampPan();
      _applyTransform();
    } else if (t.length === 1) {
      var dx = t[0].clientX - _touchStartX;
      var dy = t[0].clientY - _touchStartY;
      if (zScale > 1.05) {
        // 패닝 — 스크린 좌표 1:1 이동
        zPanX = _panStartX + dx;
        zPanY = _panStartY + dy;
        _clampPan();
        _applyTransform();
      } else {
        _swipeDx = dx;
      }
    }
  }, { passive: false });

  $lbBody.addEventListener("touchend", function (e) {
    if (e.touches.length > 0) return;
    if (zScale <= 1.05) _resetZoom();
    if (_isSwiping && Math.abs(_swipeDx) > 50) {
      if (_swipeDx > 0) lbPrev(); else lbNext();
    }
    _isSwiping = false;
    _swipeDx = 0;
  });

  // ── 더블탭 줌 토글 (2x) ──
  $lbBody.addEventListener("click", function (e) {
    if (e.target === $lbBody) { closeLightbox(); return; }
    if (e.target.tagName === "VIDEO") return;  // 비디오 클릭은 제어로 넘김
    var now = Date.now();
    if (now - _lastTapTime < 300) {
      if (zScale > 1.05) {
        _resetZoom();
        _applyTransform();
      } else {
        _setZoomAroundPoint(2, e.clientX, e.clientY);
        _clampPan();
        _applyTransform();
      }
      _lastTapTime = 0;
    } else {
      _lastTapTime = now;
    }
  });

  // ── 데스크톱 마우스 휠 ──
  // v5.4 (2026-04-27): 기본 동작 = prev/next 네비게이션 (사용자 피드백).
  //   이전: wheel = zoom (Ctrl 무관) → 사진 갤러리에서 다음 사진 보려면 ▶ 클릭 필요
  //   변경:
  //     - wheel 단독: prev/next 네비게이션 (이미지/영상 모두)
  //     - Ctrl+wheel: zoom (이미지에만, 영상은 무시)
  //     - 영상 표시 중에도 wheel 네비게이션 허용 → 영상 만나도 다음으로 이동 가능
  //   debounce: 한 번 스와이프할 때 여러 노치가 한꺼번에 들어와도 1단계씩만 이동.
  var _wheelLockUntil = 0;
  $lbBody.addEventListener("wheel", function (e) {
    // Ctrl+휠 = 줌 (이미지에만, 영상은 비활성)
    if (e.ctrlKey) {
      if ($lbVideo.style.display === "block") return;  // 영상은 줌 X
      e.preventDefault();
      var step = e.deltaY > 0 ? -0.15 : 0.15;
      _setZoomAroundPoint(zScale + step, e.clientX, e.clientY);
      if (zScale <= 1.05) { _resetZoom(); }
      else { _clampPan(); _applyTransform(); }
      return;
    }
    // 일반 휠 = prev/next
    e.preventDefault();
    var now = Date.now();
    if (now < _wheelLockUntil) return;       // 한 노치당 1번만 (160ms 락)
    _wheelLockUntil = now + 160;
    if (e.deltaY > 0) lbNext();
    else lbPrev();
  }, { passive: false });

  // ═══════════════════════════════════════════════════════════════
  // Back button
  // ═══════════════════════════════════════════════════════════════

  document.getElementById("sf-back").addEventListener("click", function () {
    if (currentRel) {
      var parts = currentRel.split("/");
      parts.pop();
      var parentRel = parts.join("/");
      if (parentRel) {
        location.href = "/share/" + TOKEN + "/files?rel=" + encodeURIComponent(parentRel) + kSep(true);
      } else {
        location.href = "/share/" + TOKEN + kSep(false);
      }
    } else {
      history.back();
    }
  });

  // ═══════════════════════════════════════════════════════════════
  // Init
  // ═══════════════════════════════════════════════════════════════

  function init() {
    if (!TOKEN) {
      $content.innerHTML = '<div class="sf-empty">🔒 이 공유는 더 이상 열 수 없어요</div>';
      return;
    }

    $content.innerHTML = '<div class="sf-loading">불러오는 중...</div>';

    // 병렬: info(빠름) + list(페이지1)
    // 2026-05-16: info 는 서브폴더에서도 fetch — applyV5Permissions 가 업로드 배너
    //   노출 여부를 결정. 이전엔 root 에서만 fetch 해서 폴더 안 진입 시 + 보내기 안 보임.
    var infoP = fetchInfo();
    var listP = fetchList(currentRel, 1);

    Promise.all([infoP, listP]).then(function (results) {
      var info = results[0];
      var res = results[1];

      if (!res || !res.ok) {
        $content.innerHTML = '<div class="sf-empty">🔒 이 공유는 더 이상 열 수 없어요</div>';
        return;
      }
      // 2026-05-16 v4: 라이트박스 카운터 sticky 분모 캐시
      _lastListTotalMedia = (typeof res.total_media === "number") ? res.total_media : 0;

      // V5 (2026-04-26): 권한에 따라 업로드 패널 / 다운로드 버튼 표시 분기.
      if (info && info.ok) {
        applyV5Permissions(info);
      }

      // Header
      if (isRoot && info && info.ok) {
        var tc = res.total || res.items.length;
        var ts = 0;
        for (var i = 0; i < res.items.length; i++) ts += (res.items[i].size || 0);
        showHero(info.label, tc, ts);
      } else if (!isRoot) {
        // 서브폴더 — breadcrumb 마지막을 타이틀로
        var crumbs = res.breadcrumb || [];
        var title = crumbs.length > 0 ? crumbs[crumbs.length - 1].label : "파일";
        showSubHeader(title);
      }

      // Grid
      renderItems(res.items);

      // Infinite scroll
      if (res.has_more) {
        setupInfiniteScroll(res.page + 1);
      }

    }).catch(function (err) {
      console.error("[share]", err);
      $content.innerHTML = '<div class="sf-empty">오류가 발생했어요</div>';
    });
  }

  // ═══════════════════════════════════════════════════════════════
  // Infinite Scroll
  // ═══════════════════════════════════════════════════════════════

  var nextPage = 0;
  var isLoading = false;
  var hasMore = false;
  var $sentinel = null;
  var observer = null;

  function setupInfiniteScroll(startPage) {
    nextPage = startPage;
    hasMore = true;

    // 센티넬 요소 — 그리드 아래에 배치
    $sentinel = document.createElement("div");
    $sentinel.className = "sf-loading";
    $sentinel.id = "sf-sentinel";
    $content.appendChild($sentinel);

    // Intersection Observer
    if ("IntersectionObserver" in window) {
      observer = new IntersectionObserver(function (entries) {
        if (entries[0].isIntersecting && hasMore && !isLoading) {
          loadNextPage();
        }
      }, { rootMargin: "600px" });  // 뷰포트 600px 아래부터 미리 로드
      observer.observe($sentinel);
    } else {
      // fallback: 버튼
      $sentinel.innerHTML = '<button class="sf-more" onclick="window._sfLoadNext()">더 보기</button>';
      window._sfLoadNext = loadNextPage;
    }
  }

  function loadNextPage(cb) {
    if (isLoading || !hasMore) { if (cb) cb(); return; }
    isLoading = true;
    if ($sentinel) $sentinel.textContent = "불러오는 중...";

    fetchList(currentRel, nextPage).then(function (res) {
      isLoading = false;
      if (!res || !res.ok || !res.items || res.items.length === 0) {
        hasMore = false;
        if ($sentinel) $sentinel.textContent = "";
        if (cb) cb();
        return;
      }
      appendItems(res.items);
      // 라이트박스가 열린 상태면 카운터 갱신
      if ($lightbox.classList.contains("show")) _updateLbUI();
      if (res.has_more) {
        nextPage = res.page + 1;
        if ($sentinel) $sentinel.textContent = "";
      } else {
        hasMore = false;
        if ($sentinel) $sentinel.textContent = "";
        if (observer) observer.disconnect();
      }
      if (cb) cb();
    }).catch(function () {
      isLoading = false;
      if ($sentinel) $sentinel.textContent = "로드 실패";
      if (cb) cb();
    });
  }

  // ═══════════════════════════════════════════════════════════════
  // V5 (2026-04-26) — 게스트 업로드 + 권한 기반 UI
  // ═══════════════════════════════════════════════════════════════

  function applyV5Permissions(info) {
    // info.allow_upload 가 명시적으로 true 인 경우만 업로드 패널 노출.
    // (V4 share/info 응답엔 이 필드 없음 → 자동으로 hidden 유지.)
    // 2026-05-16: && isRoot 가드 제거 — 서브폴더 안에서도 + 보내기 노출되어야 함
    //   (사용자가 만든 폴더 안으로 진입해서 업로드하는 정상 흐름).
    var $up = document.getElementById("sf-upload");
    if ($up) {
      $up.style.display = (info.allow_upload === true) ? "" : "none";
    }
    // info.allow_download === false 면 [전체 저장] / [선택] 버튼 숨김.
    if (info.allow_download === false) {
      var $dlAll = document.getElementById("sf-btn-dlall");
      var $sel   = document.getElementById("sf-btn-select");
      if ($dlAll) $dlAll.style.display = "none";
      if ($sel) $sel.style.display = "none";
    }
  }

  function setupUpload() {
    var $zone = document.getElementById("sf-upload-zone");
    var $panel = document.getElementById("sf-upload");
    var $mkdir = document.getElementById("sf-upload-mkdir");
    var $inputGallery = document.getElementById("sf-input-gallery");
    var $inputFile = document.getElementById("sf-input-file");
    // 모달 (phone-send.js 의 hero-upload-* 와 동일 구조)
    var upOv = document.getElementById("sf-upload-modal");
    var upCard = upOv ? upOv.querySelector(".sf-upload-modal-card") : null;
    var upTitle = document.getElementById("sf-upload-modal-title");
    var upBar = document.getElementById("sf-upload-modal-bar");
    var upBarWrap = document.getElementById("sf-upload-modal-bar-wrap");
    var upMeta = document.getElementById("sf-upload-modal-meta");
    var upSlots = document.getElementById("sf-upload-modal-slots");
    var upReport = document.getElementById("sf-upload-modal-report");
    var upClose = document.getElementById("sf-upload-modal-close");
    // chooser (모바일용)
    var $chooserOv = document.getElementById("sf-chooser-overlay");
    var $chooserGallery = document.getElementById("sf-chooser-gallery");
    var $chooserFile = document.getElementById("sf-chooser-file");
    var $chooserNewFolder = document.getElementById("sf-chooser-newfolder");
    var $chooserCancel = document.getElementById("sf-chooser-cancel");
    if (!$zone || !$inputGallery || !$inputFile) return;

    function openChooser() { if ($chooserOv) $chooserOv.classList.add("active"); }
    function closeChooser() { if ($chooserOv) $chooserOv.classList.remove("active"); }

    // 폴더명 검증 — Windows/Linux 양쪽에서 안전한 이름만 허용.
    function _sanitizeFolderName(raw) {
      var s = String(raw || "").trim();
      if (!s) return "";
      // 윈도우 금지문자 + slash + 제어문자 제거
      s = s.replace(/[<>:"/\\|?*\x00-\x1f]/g, "");
      // 양 끝 . / 공백 제거
      s = s.replace(/^[. ]+|[. ]+$/g, "");
      if (s.length > 50) s = s.substring(0, 50);
      return s;
    }

    // 2026-05-22: PC vs 모바일 분기.
    //   PC = pointer:fine + hover:hover (마우스/트랙패드) → chooser 안 거치고 바로
    //        OS 의 _파일 선택 dialog_. 폴더 통째 업로드는 _드래그앤드랍_ 으로 지원.
    //        (chooser 의 "사진/파일/새 폴더" UI 는 모바일 터치 환경에 최적화.)
    //   모바일 = pointer:coarse → 기존 chooser (기존 UX 유지).
    function _isPCEnv() {
      return !!(window.matchMedia &&
                window.matchMedia("(pointer: fine) and (hover: hover)").matches);
    }

    // 보내기 버튼 클릭
    $zone.addEventListener("click", function (e) {
      e.preventDefault();
      if (_isPCEnv()) {
        // PC = OS picker 가 빠르게 닫힘 → indeterminate 짧게라도 띄움 (체감 자연스러움)
        _startIndeterminateSteps();
        $inputFile.click();  // OS 파일 선택 dialog
      } else {
        openChooser();
      }
    });
    // chooser 항목 — 빠르게 사진 보내기 (갤러리 즉시)
    //   2026-05-23: phone-send.js 와 동일하게 _startIndeterminateSteps_ 를 click 시점에
    //   켜서, OS picker 닫힌 직후 (5~10초 메타데이터 로딩) 사용자에게 "분석 중" 시각화.
    if ($chooserGallery) {
      $chooserGallery.addEventListener("click", function () {
        closeChooser();
        _startIndeterminateSteps();
        $inputGallery.click();
      });
    }
    // chooser 항목 — 여러 개 한꺼번에 보내기 (파일 매니저)
    if ($chooserFile) {
      $chooserFile.addEventListener("click", function () {
        closeChooser();
        _startIndeterminateSteps();
        $inputFile.click();
      });
    }
    // 새 폴더 만들기 핸들러 — 2026-05-22: PC 버튼 + 모바일 chooser 양쪽이 호출.
    function _promptMkdir() {
      var name = window.prompt(
        "새 폴더 이름을 입력해 주세요\n예: 제주여행, 가족사진, 엄마"
      );
      if (name === null) return;
      var clean = _sanitizeFolderName(name);
      if (!clean) { toast("폴더 이름을 입력해 주세요"); return; }
      closeChooser();
      toast("📂 폴더 만드는 중...");
      var parent = currentRel || "";
      fetch("/api/v5/share/mkdir" + kSep(false), {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ name: clean, parent: parent }),
      }).then(function (r) { return r.json(); }).then(function (j) {
        if (j && j.ok) {
          toast("📂 \"" + j.name + "\" 폴더가 만들어졌어요. 폴더를 열어서 사진을 올려보세요.");
          setTimeout(function () { location.reload(); }, 900);
        } else {
          toast("폴더 만들기 실패: " + ((j && j.error) || "오류"));
        }
      }).catch(function (e) {
        toast("폴더 만들기 실패 — 네트워크 오류");
        console.warn("[share_files] mkdir failed", e);
      });
    }
    if ($chooserNewFolder) {
      $chooserNewFolder.addEventListener("click", _promptMkdir);
    }
    if ($mkdir) {
      $mkdir.addEventListener("click", _promptMkdir);
    }
    if ($chooserCancel) {
      $chooserCancel.addEventListener("click", closeChooser);
    }
    if ($chooserOv) {
      $chooserOv.addEventListener("click", function (e) {
        if (e.target === $chooserOv) closeChooser();
      });
    }

    // 두 input 모두 같은 doUpload 로 처리.
    //   2026-05-16 v2: 현재 navigation rel (= 사용자가 진입한 폴더) 이 있으면 paths 에 prefix.
    //   사용자가 "제주여행" 폴더 안에서 + 보내기 → 파일이 "제주여행/사진.jpg" 로 저장됨.
    function _onChange(input) {
      if (input.files && input.files.length > 0) {
        var files = Array.from(input.files);
        var paths = [];
        if (currentRel) {
          for (var i = 0; i < files.length; i++) {
            paths.push(currentRel + "/" + files[i].name);
          }
        }
        doUpload(files, paths);
        input.value = "";  // 같은 파일 다시 선택 가능
      }
    }
    $inputGallery.addEventListener("change", function () { _onChange($inputGallery); });
    $inputFile.addEventListener("change", function () { _onChange($inputFile); });

    // 드래그앤드롭 — 2026-05-22: hero 배너 _전체 패널_ 을 드롭 영역으로 시각화.
    //   사용자 피드백: "파일이 웹에 버려지는 느낌" — 보내기 _버튼_ 만 강조되어
    //   영역 경계가 안 보임. → 패널 전체에 점선 outline + 색상 변화로 명확히.
    //   counter 패턴: 자식 element 사이 dragenter/leave 가 발화해도 깜빡임 X.
    var $dropTarget = $panel || $zone;
    var _dragCounter = 0;
    function _setDragVisual(on) {
      if ($panel) $panel.classList.toggle("drag-over", on);
      if ($zone)  $zone.classList.toggle("drag-over", on);
    }
    $dropTarget.addEventListener("dragenter", function (e) {
      e.preventDefault();
      _dragCounter++;
      if (_dragCounter === 1) _setDragVisual(true);
    });
    $dropTarget.addEventListener("dragover", function (e) {
      e.preventDefault();
      e.dataTransfer.dropEffect = "copy";
    });
    $dropTarget.addEventListener("dragleave", function (e) {
      _dragCounter = Math.max(0, _dragCounter - 1);
      if (_dragCounter === 0) _setDragVisual(false);
    });
    $dropTarget.addEventListener("drop", function (e) {
      e.preventDefault();
      _dragCounter = 0;
      _setDragVisual(false);
      var files = [];
      var paths = [];
      // Phase 6-C10 Fix 7 (2026-05-24): drag/drop 도 currentRel prefix 보정 (ChatGPT 2차).
      //   input change 핸들러는 currentRel + name 으로 path 만들지만 drop 은 file.name
      //   만 push 했음 → 서브폴더 진입 후 드래그 시 share root 에 저장되는 버그.
      var prefix = currentRel ? currentRel + "/" : "";
      var items = e.dataTransfer && e.dataTransfer.items;
      if (items && items.length > 0) {
        // FileList 단순화 — 폴더 드래그는 webkitGetAsEntry 가 필요하지만 1단계만 지원
        for (var i = 0; i < items.length; i++) {
          var file = items[i].getAsFile && items[i].getAsFile();
          if (file) {
            files.push(file);
            paths.push(prefix + file.name);
          }
        }
      } else if (e.dataTransfer && e.dataTransfer.files) {
        for (var j = 0; j < e.dataTransfer.files.length; j++) {
          files.push(e.dataTransfer.files[j]);
          paths.push(prefix + e.dataTransfer.files[j].name);
        }
      }
      if (files.length > 0) doUpload(files, paths);
    });

    // ─────────────────────────────────────────────────────────
    // 2026-05-23 Phase 6-C: UnifiedUploader 통합.
    //   기존 batch (10개 묶음 1 POST) 폐기 — UnifiedUploader 는 1 파일 1 request.
    //   50MB+ = chunked / 50MB- = single POST, adaptive hysteresis 자동 전환.
    //   UI 측 결정값 (slot 개수, throttle) 만 남기고 batch 상수 일체 제거.
    // ─────────────────────────────────────────────────────────
    var UI_SLOTS = 10;
    var UI_THROTTLE_MS = 100;
    var uploadCtx = null;  // 현재 진행 중인 업로드 컨텍스트

    function _fmtBytes(n) {
      if (n < 1024) return n + " B";
      if (n < 1024 * 1024) return (n / 1024).toFixed(1) + " KB";
      if (n < 1024 * 1024 * 1024) return (n / 1024 / 1024).toFixed(1) + " MB";
      return (n / 1024 / 1024 / 1024).toFixed(2) + " GB";
    }

    // Phase 6-C12 (2026-05-24): ETA 표시 — 사용자가 _얼마나 남았는지_ 알 수 있게.
    function _fmtTime(sec) {
      if (!sec || sec <= 0 || !isFinite(sec)) return "";
      sec = Math.round(sec);
      if (sec < 60) return sec + "초";
      if (sec < 3600) {
        var m = Math.floor(sec / 60);
        var s = sec % 60;
        return s > 0 ? m + "분 " + s + "초" : m + "분";
      }
      var h = Math.floor(sec / 3600);
      var rem = Math.round((sec % 3600) / 60);
      return rem > 0 ? h + "시간 " + rem + "분" : h + "시간";
    }

    // Phase 6-C19b (2026-05-24): _fmtSpeedNum 을 setupUpload _공용 scope_ 로 이동.
    //   ★ 8번 fix 시도가 실패한 _진짜 원인_ (ChatGPT + Gemini 합의 진단):
    //   기존엔 _doUploadActual _내부_ 에 정의 → _showDoneReport (한 단계 위 scope) 에서
    //   호출 시 ReferenceError → 그 줄 이후 모든 코드 미실행 (hero label / sub /
    //   report stats / 닫기 버튼 변경 등 _전부_).
    //   증상: "전송 완료" status 만 변경되고 _그 뒤_ 통계/닫기 모두 _안 변경_.
    function _fmtSpeedNum(bytesPerSec) {
      if (!bytesPerSec || bytesPerSec <= 0) return "0";
      var mb = bytesPerSec / 1024 / 1024;
      if (mb >= 100) return mb.toFixed(0);
      if (mb >= 10) return mb.toFixed(1);
      if (mb >= 1) return mb.toFixed(1);
      // 1MB/s 미만 = KB/s 단위지만 hero 는 MB 고정 (작은 숫자도 정확히)
      return mb.toFixed(2);
    }

    // Phase 6-C18 (2026-05-24): 옛 phone-send.js 스타일 막대 10개 복원 (telemetry).
    //   사용자: "어떤거는 느리고 어떤거는 빠르고 실제 속도가 반영" → 진짜 worker 매핑.
    //   _setSlot(workerId, pct, state) — worker 별 진행률 채움.
    var coreBlock = document.getElementById("sf-core-block");

    function _buildSlots(count) {
      // count = 워커 수 (10 고정). 각 slot 1줄 (번호 + bar + percent).
      var visible = Math.min(UI_SLOTS, count);
      var html = "";
      for (var s = 0; s < visible; s++) {
        html +=
          '<div class="sf-slot">' +
            '<span class="sf-slot-num">' + (s + 1) + '</span>' +
            '<div class="sf-slot-bar-wrap"><div class="sf-slot-bar idle" id="sf-slot-bar-' + s + '"></div></div>' +
            '<span class="sf-slot-pct" id="sf-slot-pct-' + s + '">—</span>' +
          '</div>';
      }
      upSlots.innerHTML = html;
      upSlots.classList.add("active");
      if (coreBlock) { coreBlock.style.display = ""; }
    }
    function _setSlot(s, pct, state) {
      if (s == null || s < 0 || s >= UI_SLOTS) return;
      var bar = document.getElementById("sf-slot-bar-" + s);
      var pctEl = document.getElementById("sf-slot-pct-" + s);
      if (bar) {
        bar.className = "sf-slot-bar" + (state ? " " + state : "");
        bar.style.width = Math.max(0, Math.min(100, pct || 0)) + "%";
      }
      if (pctEl) pctEl.textContent = (state === "idle") ? "—" : Math.round(pct || 0) + "%";
    }
    function _clearSlots() {
      upSlots.classList.remove("active");
      upSlots.innerHTML = "";
      if (coreBlock) { coreBlock.style.display = "none"; }
    }
    // Phase 6-C18: core/lane 잔재 정리용 alias (옛 호출처 호환)
    function _hideCoreBlock() { _clearSlots(); }
    function _markCoreDone() {
      // 완료 시 모든 slot 을 done 으로 표시
      for (var i = 0; i < UI_SLOTS; i++) _setSlot(i, 100, "done");
    }

    // Phase 6-C13: 새 UI 와 연결 — _modal status_ + _hero 숫자_ + _progress_block_ 동기화.
    function _setProgress(title, pct, done) {
      upOv.style.display = "";
      if (done) upOv.classList.add("done"); else upOv.classList.remove("done");
      // 옛 upTitle 은 hidden (CSS) → 새 status 에만 표시
      var statusEl = document.getElementById("sf-modal-status");
      var progressBlock = document.getElementById("sf-progress-block");
      if (statusEl) {
        statusEl.textContent = title;
        statusEl.classList.remove("success", "error");
      }
      if (progressBlock) progressBlock.style.display = "";
      upBarWrap.classList.remove("indeterminate");
      upBar.style.width = (pct || 0) + "%";
      upMeta.textContent = (pct || 0) + "%";
      upReport.classList.remove("active");
      upReport.innerHTML = "";
    }
    // 2026-05-23: phone-send.js 의 indeterminate 진행 화면 이식.
    //   OS 가 500장 사진 메타데이터 eager load 동안 (5~10초) 사용자 이탈 방지.
    function _setProgressIndeterminate(title) {
      upOv.style.display = "";
      upOv.classList.remove("done");
      var statusEl = document.getElementById("sf-modal-status");
      var progressBlock = document.getElementById("sf-progress-block");
      var heroNumEl = document.getElementById("sf-hero-speed-num");
      var heroLabelEl = document.getElementById("sf-hero-speed-label");
      if (statusEl) {
        statusEl.textContent = title;
        statusEl.classList.remove("success", "error");
      }
      if (heroNumEl) heroNumEl.textContent = "—";
      if (heroLabelEl) heroLabelEl.textContent = "준비 중...";
      if (progressBlock) progressBlock.style.display = "";
      upBarWrap.classList.add("indeterminate");
      upBar.style.width = "";  // CSS 가 진행 애니메이션 표시
      upMeta.textContent = "";
      upReport.classList.remove("active");
      upReport.innerHTML = "";
      _clearSlots();
    }
    var _indetermSteps = [
      "📷 파일 선택 중...",
      "📦 사진 정보 분석 중...",
      "💾 대용량 사진 준비 중... 조금만 더!",
      "🚀 곧 전송을 시작합니다",
    ];
    var _indetermTimer = null;
    function _startIndeterminateSteps() {
      _stopIndeterminateSteps();
      var idx = 0;
      _setProgressIndeterminate(_indetermSteps[idx]);
      upClose.classList.add("danger");
      upClose.textContent = "중지";
      upClose.onclick = function () { _abortUpload(); };
      _indetermTimer = setInterval(function () {
        idx = Math.min(idx + 1, _indetermSteps.length - 1);
        // Phase 6-C13: 새 상태 라벨 갱신
        var statusEl = document.getElementById("sf-modal-status");
        if (statusEl) statusEl.textContent = _indetermSteps[idx];
      }, 2500);
    }
    function _stopIndeterminateSteps() {
      if (_indetermTimer) {
        clearInterval(_indetermTimer);
        _indetermTimer = null;
      }
      if (upBarWrap) upBarWrap.classList.remove("indeterminate");
    }
    function _hideUpload() {
      _stopIndeterminateSteps();
      upOv.style.display = "none";
      upOv.classList.remove("done");
      upReport.classList.remove("active");
      upReport.innerHTML = "";
      upBarWrap.classList.remove("indeterminate");
      upBar.style.width = "0%";
      _clearSlots();
      upClose.classList.remove("danger");
      upClose.textContent = "닫기";
      // Phase 6-C13: 새 UI 정리
      var statusEl = document.getElementById("sf-modal-status");
      var heroNumEl = document.getElementById("sf-hero-speed-num");
      var progressBlock = document.getElementById("sf-progress-block");
      if (statusEl) {
        statusEl.classList.remove("success", "error");
        statusEl.textContent = "";
      }
      if (heroNumEl) heroNumEl.textContent = "0";
      if (progressBlock) progressBlock.style.display = "";
      // 옛 disabled 잔재 해제 (Phase 6-C12 finalizing 잔재)
      upClose.disabled = false;
      upClose.style.opacity = "";
      upClose.style.cursor = "";
    }

    // 스파크라인 SVG (phone-send.js 그대로)
    function _buildSparklineSvg(samples, avgValue) {
      if (!samples || samples.length < 2) return "";
      var maxV = Math.max.apply(null, samples);
      if (maxV <= 0) maxV = 1;
      var w = 280, h = 60, pad = 4;
      var step = (w - pad * 2) / (samples.length - 1);
      var pts = [];
      for (var i = 0; i < samples.length; i++) {
        var x = pad + i * step;
        var y = h - pad - (samples[i] / maxV) * (h - pad * 2);
        pts.push(x.toFixed(1) + "," + y.toFixed(1));
      }
      var line = pts.join(" ");
      var area = pad + "," + (h - pad) + " " + line + " " + (w - pad) + "," + (h - pad);
      var avgLine = "";
      if (avgValue && avgValue > 0 && avgValue <= maxV) {
        var avgY = h - pad - (avgValue / maxV) * (h - pad * 2);
        avgLine = '<line x1="' + pad + '" y1="' + avgY.toFixed(1) +
          '" x2="' + (w - pad) + '" y2="' + avgY.toFixed(1) +
          '" stroke="#94a3b8" stroke-width="1" stroke-dasharray="3,3" />';
      }
      return '' +
        '<svg viewBox="0 0 ' + w + ' ' + h + '" preserveAspectRatio="none" xmlns="http://www.w3.org/2000/svg">' +
          '<defs><linearGradient id="sf-sg" x1="0" y1="0" x2="0" y2="1">' +
            '<stop offset="0%" stop-color="#2563EB" stop-opacity="0.45"/>' +
            '<stop offset="100%" stop-color="#2563EB" stop-opacity="0"/>' +
          '</linearGradient></defs>' +
          '<polygon points="' + area + '" fill="url(#sf-sg)" stroke="none"/>' +
          avgLine +
          '<polyline points="' + line + '" stroke="#2563EB" stroke-width="2" fill="none" stroke-linecap="round" stroke-linejoin="round"/>' +
        '</svg>';
    }

    // Phase 6-C16 (2026-05-24): 완료 전환 안 되는 버그 _진짜_ fix + 강화된 디버그 로그.
    //   _showDoneReport(false) 호출 시:
    //   1) 모든 잔재 강제 reset (indeterminate / progress / sampler)
    //   2) core strip = done (성공 시) 또는 hide (단순 완료)
    //   3) upReport innerHTML + active 강제
    //   4) 닫기 버튼 명시 reset (danger 제거, disabled 해제, onclick 재바인딩)
    //   5) console.log 로 END 시점 상태 dump → 디버깅
    function _showDoneReport(savedCount, totalBytes, stats, uploadFolderRel, finalizing) {
      try { console.log('[share_files] _showDoneReport BEGIN', {
        savedCount: savedCount, totalBytes: totalBytes,
        maxSpeed: stats.maxSpeed, avgSpeed: stats.avgSpeed,
        finalizing: !!finalizing,
      }); } catch (_) {}

      upOv.style.display = "";
      upOv.classList.add("done");
      _clearSlots();

      // Phase 6-C16: core strip 완료 처리 (성공 시 done 톤, finalizing 동안엔 active 유지)
      if (!finalizing) {
        _markCoreDone();
      }

      // 진행률 / sampler / indeterminate 잔재 모두 해제
      var progressBlock = document.getElementById("sf-progress-block");
      if (progressBlock) progressBlock.style.display = "none";
      upBarWrap.classList.remove("indeterminate");

      // 상태 라벨 (Phase 6-C16: 이모지 제거 — success class 가 ::before 원형 체크)
      var statusEl = document.getElementById("sf-modal-status");
      if (statusEl) {
        statusEl.classList.remove("error");
        if (finalizing) {
          statusEl.textContent = "파일을 합치는 중입니다...";
          statusEl.classList.remove("success");
        } else {
          statusEl.textContent = "전송 완료";
          statusEl.classList.add("success");
        }
      }

      // ★ Hero — 최고 속도 (큰 숫자) + 평균 (sub)
      var heroNumEl = document.getElementById("sf-hero-speed-num");
      var heroLabelEl = document.getElementById("sf-hero-speed-label");
      var heroSubEl = document.getElementById("sf-hero-speed-sub");
      var displaySpeed = (stats.maxSpeed && stats.maxSpeed > 0) ? stats.maxSpeed : stats.avgSpeed;
      if (heroNumEl) heroNumEl.textContent = _fmtSpeedNum(displaySpeed);
      if (heroLabelEl) heroLabelEl.textContent = "최고 전송 속도";
      if (heroSubEl) {
        heroSubEl.innerHTML = "평균 <b>" + _fmtSpeedNum(stats.avgSpeed) + " MB/s</b>";
        heroSubEl.style.display = "";
      }

      // 3 stat 카드 (용량 / 시간 / 파일) — innerHTML + active 강제
      var skipCard = (stats && stats.skippedCount && stats.skippedCount > 0)
        ? '<div class="sf-rep-stat" style="grid-column: 1 / -1;"><span class="sf-rep-stat-label">⏭️ 중복 스킵</span><span class="sf-rep-stat-value">' + stats.skippedCount + '개 (이미 PC 에 있음)</span></div>'
        : '';
      upReport.innerHTML =
        '<div class="sf-rep-stats" style="grid-template-columns: repeat(3, 1fr);">' +
          '<div class="sf-rep-stat"><span class="sf-rep-stat-label">💾 용량</span><span class="sf-rep-stat-value">' + _fmtBytes(totalBytes) + '</span></div>' +
          '<div class="sf-rep-stat"><span class="sf-rep-stat-label">⏱️ 시간</span><span class="sf-rep-stat-value">' + stats.elapsed.toFixed(1) + '초</span></div>' +
          '<div class="sf-rep-stat"><span class="sf-rep-stat-label">📦 파일</span><span class="sf-rep-stat-value">' + savedCount + '개</span></div>' +
          skipCard +
        '</div>';
      upReport.classList.add("active");
      upReport.style.display = "";  // 강제 표시

      // ★ 닫기 버튼 — 명시적 reset (이전 _setProgress 의 "중지/danger" 잔재 청소)
      upClose.classList.remove("danger");
      upClose.disabled = !!finalizing;  // finalizing 만 disabled
      upClose.style.opacity = finalizing ? "0.55" : "";
      upClose.style.cursor = finalizing ? "wait" : "";
      upClose.textContent = finalizing ? "잠시만요..." : "닫기";
      if (finalizing) {
        upClose.onclick = null;
      } else {
        upClose.onclick = function () {
          upOv.style.display = "none";
          if (uploadFolderRel && uploadFolderRel !== currentRel) {
            var newParams = new URLSearchParams(location.search);
            newParams.set("rel", uploadFolderRel);
            location.search = newParams.toString();
          } else {
            location.reload();
          }
        };
      }

      // Phase 6-C16: END 시점 상태 dump — 사용자가 _완료 전환 안 됨_ 보고 시 진단
      try { console.log('[share_files] _showDoneReport END', {
        finalizing: !!finalizing,
        closeText: upClose.textContent,
        closeDisabled: upClose.disabled,
        closeHasDanger: upClose.classList.contains('danger'),
        reportActive: upReport.classList.contains('active'),
        reportChildCount: upReport.children.length,
        statusText: statusEl ? statusEl.textContent : '(null)',
        statusSuccess: statusEl ? statusEl.classList.contains('success') : false,
      }); } catch (_) {}
    }

    // Phase 6-C12 → 6-C13: 다이얼로그 _상태 전환_ — sf-modal-status + 닫기 버튼만 변경.
    //   finalizing=true: "📦 파일을 합치는 중입니다..." + 닫기 disabled
    //   finalizing=false: "✅ 전송 완료" + 닫기 enabled + 클릭 핸들러 연결
    function _updateDoneReportState(finalizing, uploadFolderRel) {
      var statusEl = document.getElementById("sf-modal-status");
      if (finalizing) {
        if (statusEl) {
          statusEl.textContent = "📦 파일을 합치는 중입니다...";
          statusEl.classList.remove("success", "error");
        }
        upClose.disabled = true;
        upClose.textContent = "잠시만요...";
        upClose.style.opacity = "0.55";
        upClose.style.cursor = "wait";
        upClose.onclick = null;
      } else {
        if (statusEl) {
          statusEl.textContent = "✅ 전송 완료";
          statusEl.classList.add("success");
          statusEl.classList.remove("error");
        }
        upClose.disabled = false;
        upClose.textContent = "닫기";
        upClose.style.opacity = "";
        upClose.style.cursor = "";
        upClose.onclick = function () {
          upOv.style.display = "none";
          if (uploadFolderRel && uploadFolderRel !== currentRel) {
            var newParams = new URLSearchParams(location.search);
            newParams.set("rel", uploadFolderRel);
            location.search = newParams.toString();
          } else {
            location.reload();
          }
        };
      }
    }

    function _showErrorState(msg) {
      upOv.style.display = "";
      upOv.classList.remove("done");
      var statusEl = document.getElementById("sf-modal-status");
      var heroNumEl = document.getElementById("sf-hero-speed-num");
      var heroLabelEl = document.getElementById("sf-hero-speed-label");
      var progressBlock = document.getElementById("sf-progress-block");
      if (statusEl) {
        statusEl.textContent = msg;
        statusEl.classList.remove("success");
        statusEl.classList.add("error");
      }
      if (heroNumEl) heroNumEl.textContent = "—";
      if (heroLabelEl) heroLabelEl.textContent = "오류";
      if (progressBlock) progressBlock.style.display = "none";
      _clearSlots();
      upBar.style.width = "0%";
      upMeta.textContent = "0%";
      upReport.classList.remove("active");
      upReport.innerHTML = "";
      upClose.classList.remove("danger");
      upClose.textContent = "닫기";
      upClose.disabled = false;
      upClose.style.opacity = "";
      upClose.style.cursor = "";
      upClose.onclick = _hideUpload;
    }

    // 파일 → 묶음 (작은 파일 묶음 + 큰 파일 단독, phone-send.js 그대로)
    function _buildBatches(files, paths) {
      var batches = [];
      var current = [], currentPaths = [], currentBytes = 0;
      for (var i = 0; i < files.length; i++) {
        var f = files[i];
        var p = paths[i] || f.name;
        var size = f.size || 0;
        if (size >= SOLO_FILE_BYTES) {
          if (current.length > 0) {
            batches.push({ files: current, paths: currentPaths });
            current = []; currentPaths = []; currentBytes = 0;
          }
          batches.push({ files: [f], paths: [p] });
          continue;
        }
        if (current.length >= BATCH_FILES ||
            (current.length > 0 && currentBytes + size > BATCH_MAX_BYTES)) {
          batches.push({ files: current, paths: currentPaths });
          current = []; currentPaths = []; currentBytes = 0;
        }
        current.push(f); currentPaths.push(p); currentBytes += size;
      }
      if (current.length > 0) batches.push({ files: current, paths: currentPaths });
      return batches;
    }

    // 2026-05-23: phone-send.js 패턴 — precheck 로 중복 스킵 후 _doUploadActual.
    //   서버: /api/v5/share/precheck → {skip: [name, ...]}
    //   네트워크 실패 시 안전 폴백 (전체 업로드).
    function doUpload(files, paths) {
      if (!ACCESS_KEY) { toast("업로드 불가 — 액세스 키 누락"); return; }
      var n = files.length;
      if (n === 0) { _stopIndeterminateSteps(); return; }

      // change 발화 → OS picker 닫힘. indeterminate 단계별 메시지 종료, 확정 모드.
      _stopIndeterminateSteps();
      _setProgress("📦 중복 확인 중 · " + n + "개", 0, false);
      upClose.classList.add("danger");
      upClose.textContent = "중지";
      upClose.onclick = function () { _abortUpload(); };

      var items = files.map(function (f) {
        return { name: f.name, size: f.size || 0 };
      });
      var precheckUrl = "/api/v5/share/precheck" + kSep(false);
      fetch(precheckUrl, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          current_rel: currentRel || "",
          items: items,
        }),
        cache: "no-store",
      })
      .then(function (r) {
        if (!r.ok) throw new Error("precheck http " + r.status);
        return r.json();
      })
      .then(function (data) {
        if (!data || !data.ok) {
          // 정상 응답이지만 ok:false (예: needs_password) → 전체 업로드 시도
          _doUploadActual(files, paths, 0);
          return;
        }
        var skipSet = {};
        var skipArr = data.skip || [];
        for (var i = 0; i < skipArr.length; i++) skipSet[skipArr[i]] = true;

        var filteredFiles = [];
        var filteredPaths = [];
        for (var j = 0; j < files.length; j++) {
          if (!skipSet[files[j].name]) {
            filteredFiles.push(files[j]);
            filteredPaths.push(paths[j] || files[j].name);
          }
        }
        var skippedCount = skipArr.length;
        if (filteredFiles.length === 0) {
          // 전체 스킵 — 완료 화면 바로
          upOv.classList.add("done");
          upTitle.style.display = "";
          upTitle.classList.add("success");
          upTitle.textContent = "ℹ️ 모두 이미 있는 파일이에요 (" + skippedCount + "개 스킵)";
          _clearSlots();
          upBarWrap.classList.remove("indeterminate");
          upBar.style.width = "100%";
          upMeta.textContent = "100%";
          upReport.classList.remove("active");
          upReport.innerHTML = "";
          upClose.classList.remove("danger");
          upClose.textContent = "닫기";
          upClose.onclick = _hideUpload;
          return;
        }
        if (skippedCount > 0) {
          _setProgress("✓ " + skippedCount + "개 스킵 · " + filteredFiles.length + "개 업로드 시작",
                       0, false);
          setTimeout(function () {
            _doUploadActual(filteredFiles, filteredPaths, skippedCount);
          }, 600);
        } else {
          _doUploadActual(filteredFiles, filteredPaths, 0);
        }
      })
      .catch(function () {
        // precheck 실패 — 안전 폴백 (전체 업로드)
        _doUploadActual(files, paths, 0);
      });
    }

    // ─────────────────────────────────────────────────────────────────
    // Phase 6-C (2026-05-23): UnifiedUploader 통합
    //   기존 _uploadBatch (XHR multipart batch) → UnifiedUploader 로 교체.
    //   특징:
    //     · 50MB+ 단일 파일 = chunked (16MB chunk · 병렬 워커)
    //     · 50MB- 파일 = single POST (/api/v5/share/upload) — 기존 endpoint 그대로
    //     · adaptive hysteresis: 외부 IP 5워커 / LAN 10워커 시작, 평균 속도 따라 자동 전환
    //     · onProgress/onFileDone 콜백으로 slot UI + 진행률 + 스파크라인 갱신
    //   ※ 기존 batch (10개 묶음 1 POST) 폐기 — UnifiedUploader 는 1 파일 1 request.
    //     CF Worker req 증가하지만 (1000장 → 1000 req) $0.30/1M 라서 무시 가능.
    //     LAN 직결은 CF 통과 안 함 (192.168.* 직결).
    // ─────────────────────────────────────────────────────────────────

    function _doUploadActual(files, paths, skippedCount) {
      var n = files.length;
      if (n === 0) return;
      if (!window.UnifiedUploader) {
        _showErrorState("UnifiedUploader 로드 실패 (페이지 새로고침)");
        return;
      }

      // Phase 6-C18 (2026-05-24): 이전 업로드 잔재 _완전 정리_.
      //   사용자 발견: 이전 onComplete 가 새 업로드 시작 후 늦게 발화 → 준비화면에
      //   "전송 완료" 신호가 새어들어옴. → 이전 uploader abort + 모달 강제 정리.
      if (uploadCtx) {
        try { if (uploadCtx.setAborted) uploadCtx.setAborted(); } catch (_) {}
        try { if (uploadCtx.uploader) uploadCtx.uploader.abort(); } catch (_) {}
        uploadCtx = null;
      }
      _clearSlots();
      var progressBlockReset = document.getElementById("sf-progress-block");
      if (progressBlockReset) progressBlockReset.style.display = "";
      upReport.classList.remove("active");
      upReport.innerHTML = "";

      // Phase 6-C18: ctx 고유 ID — 콜백이 _자신의 업로드_ 인지 검증
      var CTX_ID = Date.now() + '_' + Math.random().toString(36).slice(2, 8);
      function _isCurrentCtx() {
        return uploadCtx && uploadCtx.id === CTX_ID;
      }

      var totalBytes = 0;
      for (var i = 0; i < n; i++) totalBytes += files[i].size || 0;

      _setProgress("📦 " + n + "개 파일 (" + _fmtBytes(totalBytes) + ") 준비 중...", 0, false);
      upClose.classList.add("danger");
      upClose.textContent = "중지";
      upClose.onclick = function () { _abortUpload(); };

      // ── 슬롯 매핑: workerId 기반 (Phase 6-C3, 2026-05-24) ──
      // 사용자 정정 (2026-05-24): 환경 분기 X. 고속=10 워커 / 안정=5 워커 통일.
      //   처음엔 항상 고속 (10 슬롯) → 느려지면 모드 변경 시 슬롯 5개만 활성.
      //   slot = workerId. chunked 도 _chunk task 단위로 워커가 슬롯 차지_ →
      //   10 워커면 10 슬롯 모두 동시 진행 시각화.
      // chunked 파일: workerId 가 _이번 chunk_ 의 percent (taskSent / taskTotal) 로 표시.
      // single 파일: workerId 가 _파일 전체_ percent.
      var maxSlots = UI_SLOTS;  // 항상 10 슬롯 표시 (안정 모드면 6~10번은 idle 유지)
      _buildSlots(maxSlots);
      // worker → 현재 진행 중 taskKey (slot 갱신 가드)
      var workerTask = new Map();

      function paintWorkerProgress(workerId, taskSent, taskTotal, taskKey) {
        if (workerId === undefined || workerId < 0 || workerId >= UI_SLOTS) return;
        // 같은 워커가 새 task 잡으면 _slot 초기화 후 진행_
        if (workerTask.get(workerId) !== taskKey) {
          workerTask.set(workerId, taskKey);
          _setSlot(workerId, 0, "");
        }
        var pct = taskTotal > 0 ? Math.round(taskSent / taskTotal * 100) : 0;
        _setSlot(workerId, pct, pct >= 100 ? "done" : "");
      }
      function clearWorker(workerId) {
        if (workerId === undefined || workerId < 0 || workerId >= UI_SLOTS) return;
        workerTask.delete(workerId);
        _setSlot(workerId, 0, "idle");
      }

      // ── 진행률 / 통계 추적 ──
      var fileProgress = new Map();   // file → sentBytes
      var startTime = Date.now();
      var lastUIUpdate = 0;
      var savedTotal = 0;
      var savedBytes = 0;
      var maxSpeed = 0;
      var speedHistory = [];
      var lastSampledBytes = 0;
      var completed = 0;
      var failed = 0;
      var abortedFlag = false;
      // Phase 6-C15 (2026-05-24): currentMode + localStorage 폐기 (mode 감지 자체 폐기).
      // Phase 6-C12: chunked 의 _마무리 단계 (concat 대기)_ flag.
      var finalizingShown = false;

      function totalSent() {
        var sum = 0;
        fileProgress.forEach(function (v) { sum += v; });
        return sum;
      }

      // Phase 6-C13 (2026-05-24): Windows PC Manager 톤 — 큰 숫자 hero 중심.
      //   상단: 상태 라벨 (⬆ 전송 중 · N/M · 🚀 고속)
      //   가운데: 큰 MB/s 숫자 + 단위 + "현재 전송 속도" 라벨
      //   하단: 진행률 바 + "57% · ⏱ 약 16초 남음 · 0/1 파일"
      var statusEl = document.getElementById("sf-modal-status");
      var heroNumEl = document.getElementById("sf-hero-speed-num");
      var heroLabelEl = document.getElementById("sf-hero-speed-label");
      var progressBlock = document.getElementById("sf-progress-block");

      // Phase 6-C19b: _fmtSpeedNum 은 _setupUpload scope_ 로 이동됨 (위 _fmtTime 옆).
      //   이전엔 여기 inner function 으로 정의 → _showDoneReport 에서 ReferenceError →
      //   완료 화면 절반만 렌더링되던 버그의 _진짜 원인_.

      function updateUI(force) {
        // Phase 6-C14 fix: finalizing 다이얼로그가 떠있는 동안 updateUI 가 status 를
        //   "전송 중" 으로 _되돌리는_ 버그 → finalizingShown 면 _진행 중 UI 갱신 skip_.
        //   완료 후 _showDoneReport(false) 가 모든 상태 다시 세팅.
        if (finalizingShown) return;

        var now = Date.now();
        if (!force && now - lastUIUpdate < UI_THROTTLE_MS) return;
        lastUIUpdate = now;
        var loaded = totalSent();
        var pct = totalBytes > 0
          ? Math.max(1, Math.round(loaded / totalBytes * 100))
          : 1;
        var elapsed = (now - startTime) / 1000;
        var speed = elapsed > 0.2 ? loaded / elapsed : 0;
        if (speed > maxSpeed) maxSpeed = speed;

        // Phase 6-C16: 이모지 제거 — "전송 중 · 0/1" (success class 가 ::before 원형 체크 처리)
        if (statusEl) {
          statusEl.textContent = "전송 중 · " + (completed + failed) + "/" + n;
          statusEl.classList.remove("success", "error");
        }
        // 큰 hero — 실시간 속도 (진행 중엔 sub 숨김)
        if (heroNumEl) heroNumEl.textContent = _fmtSpeedNum(speed);
        if (heroLabelEl) heroLabelEl.textContent = "현재 전송 속도";
        var heroSubEl = document.getElementById("sf-hero-speed-sub");
        if (heroSubEl) heroSubEl.style.display = "none";

        // 진행률 바
        if (progressBlock) progressBlock.style.display = "";
        upBar.style.width = pct + "%";

        // 진행률 + ETA + 파일 개수 (한 줄)
        var etaStr = "";
        if (speed > 0 && totalBytes > 0 && loaded < totalBytes && elapsed > 1) {
          var remaining = totalBytes - loaded;
          etaStr = _fmtTime(remaining / speed);
        }
        var metaParts = [pct + "%"];
        if (etaStr) metaParts.push("⏱ 약 " + etaStr + " 남음");
        upMeta.textContent = metaParts.join("  ·  ");
      }

      // ── 1초 단위 속도 샘플링 (스파크라인용) ──
      var sampler = setInterval(function () {
        if (abortedFlag) return;
        var loaded = totalSent();
        var delta = loaded - lastSampledBytes;
        lastSampledBytes = loaded;
        speedHistory.push(delta);
        if (delta > maxSpeed) maxSpeed = delta;
      }, 1000);

      // ── UnifiedUploader 인스턴스 ──
      var uploader = new window.UnifiedUploader({
        kind: "share_v5",
        // single (< 50MB): 기존 /api/v5/share/upload 그대로 (current_rel + files + paths)
        singleEndpoint: "/api/v5/share/upload" + kSep(false),
        singleFormBuilder: function (file, meta) {
          var fd = new FormData();
          fd.append("current_rel", currentRel || "");
          fd.append("files", file, file.name);
          fd.append("paths", meta.path || file.name);
          return fd;
        },
        // Phase 6-B2 (2026-05-25): 작은 파일 batch 모드. 외부 공유 게스트가 사진
        //   다수 업로드 (allow_upload 활성) 시 5초 모드 적용.
        //   current_rel = 같은 폴더 전제 (다른 폴더는 호출처에서 _add 묶음으로 분리_).
        //   paths 는 _각 파일별_ N개 append (backend zip 같이 받음).
        batchFormBuilder: function (files, metas) {
          var fd = new FormData();
          fd.append("current_rel", currentRel || "");
          for (var i = 0; i < files.length; i++) {
            fd.append("files", files[i], files[i].name);
            fd.append("paths", (metas[i] && metas[i].path) || files[i].name);
          }
          return fd;
        },
        // chunked (50MB+): /api/upload/* (Phase 6-A 신규 endpoint)
        shareKey: ACCESS_KEY || null,
        // ※ 키 사이드 채널 (?k=) 은 kSep 에 박혀있지만 chunked endpoint 는
        //   _api_uploader_ 의 _resolve_target_share_v5 가 store 만 보고 권한 확인 (link.allow_upload)
        //   → 게스트 비번 검증은 _upload_start_ 호출 _전_ 페이지 진입 시 처리됨 (V5 share 기본 모델).
        onProgress: function (info) {
          if (abortedFlag) return;
          if (!_isCurrentCtx()) return;  // Phase 6-C18: 자신의 ctx 가 아니면 noop
          paintWorkerProgress(
            info.workerId,
            info.taskSent || 0,
            info.taskTotal || 1,
            info.taskKey || ""
          );
          fileProgress.set(info.file, info.sentBytes);
          updateUI(false);
        },
        onFileDone: function (info) {
          if (abortedFlag) return;
          if (!_isCurrentCtx()) return;  // Phase 6-C18 ownership
          if (info.skipped) {
            return;
          }
          if (info.ok) {
            completed++;
            savedTotal++;
            savedBytes += (info.file.size || 0);
            // 슬롯은 워커가 다음 task 잡으면 자동 갱신, 아니면 idle 처리
            clearWorker(info.workerId);
          } else {
            failed++;
            clearWorker(info.workerId);
            console.warn(
              "[share_files] upload failed:", info.file.name,
              "failedChunks=" + (info.failedChunks || "n/a") +
              "/" + (info.totalChunks || "n/a"),
              info.error
            );
          }
          updateUI(true);
        },
        // Phase 6-C12 (2026-05-24): 사용자 안 (A+B 결합) — chunk 전송 끝 _직후_
        //   다이얼로그 표시. server concat 동안 title 만 "📦 파일을 합치는 중..." 유지,
        //   onComplete (finish 응답) 시 같은 다이얼로그 title 만 "✅ 전송 완료" 로 변경.
        //   장점: 사용자가 _완료된 줄_ 즉시 인지 + 중지 실수 0 + 통계 즉시 확인.
        onFileFinalizing: function (info) {
          if (abortedFlag) return;
          if (!_isCurrentCtx()) return;  // Phase 6-C18 ownership
          if (finalizingShown) return;
          finalizingShown = true;
          if (sampler) { clearInterval(sampler); sampler = null; }
          var elapsed = (Date.now() - startTime) / 1000;
          var avgSpeed = elapsed > 0 ? totalBytes / elapsed : 0;
          var stats = {
            elapsed: elapsed,
            maxSpeed: maxSpeed,
            avgSpeed: avgSpeed,
            speedHistory: speedHistory,
            skippedCount: skippedCount || 0,
          };
          var uploadFolderRel = currentRel || "";
          // chunk 전송 끝났으므로 _이 시점에서 success 카운트 +1_ 로 가정 표시
          //   (concat 실패하면 onFileDone 에서 failed 카운트 정정)
          _showDoneReport(
            (savedTotal + 1) || (completed + 1),
            (savedBytes + (info.file.size || 0)) || totalBytes,
            stats,
            uploadFolderRel,
            true  // finalizing=true
          );
        },
        // Phase 6-C15: onModeChange 콜백 폐기 (mode 감지 자체 폐기 — 발화 안 됨).
        onError: function (e) {
          if (!_isCurrentCtx()) return;
          console.warn("[share_files] uploader error:", e);
        },
        onComplete: function (summary) {
          // Phase 6-C18: 자신의 ctx 가 아니면 (이전 업로드 잔재 콜백) noop
          try { console.log('[share_files] onComplete', {
            ctxId: CTX_ID,
            isCurrent: _isCurrentCtx(),
            summary: summary,
            completed: completed, failed: failed, n: n,
            abortedFlag: abortedFlag, finalizingShown: finalizingShown,
          }); } catch (_) {}
          if (!_isCurrentCtx()) {
            try { console.log('[share_files] onComplete IGNORED — stale ctx'); } catch (_) {}
            return;
          }

          if (sampler) { clearInterval(sampler); sampler = null; }
          updateUI(true);

          if (abortedFlag) {
            return;
          }

          var elapsed = (Date.now() - startTime) / 1000;
          var avgSpeed = elapsed > 0 ? totalBytes / elapsed : 0;
          var stats = {
            elapsed: elapsed,
            maxSpeed: maxSpeed,
            avgSpeed: avgSpeed,
            speedHistory: speedHistory,
            skippedCount: skippedCount || 0,
          };
          uploadCtx = null;
          [$inputGallery, $inputFile].forEach(function (inp) { if (inp) inp.value = ""; });
          var uploadFolderRel = currentRel || "";

          if (failed === 0) {
            // Phase 6-C14 fix: finalizing 화면에서 완료 화면 _확실히_ 전환.
            //   이전 (Phase 6-C12): _updateDoneReportState(false) 만 → status / 닫기 만 변경
            //   → hero/통계 그대로 = 사용자가 "전환 안 됨" 느낌
            //   지금: _showDoneReport(...false) 재호출 → 최종 통계로 완전 갱신.
            //   깜빡임 < 1프레임 (innerHTML 재설정만) — 신뢰감 우선.
            _showDoneReport(savedTotal || completed, savedBytes || totalBytes,
                            stats, uploadFolderRel, false);
            // Phase 6-U6 (2026-05-25): 외부공유 게스트 업로드 기록 카드 등록.
            //   PC chat 페인에 _누가_ _뭘_ 올렸는지 자동 등장 (보안 + 운영).
            //   guest 식별: share token (URL path) + share_label (currentRel).
            try {
              var guestPayload = {
                share_token: (typeof TOKEN !== "undefined" && TOKEN) ? TOKEN : "",
                share_label: currentRel || "",
              };
              fetch("/api/catchlink/upload-report", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({
                  source: "guest_upload",
                  saved_count: savedTotal || completed,
                  total_size: savedBytes || totalBytes,
                  elapsed_sec: stats.elapsed,
                  max_speed_bps: stats.maxSpeed,
                  avg_speed_bps: stats.avgSpeed,
                  subfolder: uploadFolderRel || "",
                  guest: guestPayload,
                }),
              }).catch(function () {});
            } catch (_) {}
          } else if (completed > 0) {
            _showErrorState(failed + "개 실패 (" + completed + "개 성공)");
          } else {
            _showErrorState("업로드 실패");
          }
        },
      });

      // Phase 6-C15 (2026-05-24): currentMode 동기화 폐기 (모드 감지 자체 폐기).

      // 파일 등록 — paths + subfolder 메타 같이 전달.
      // Phase 6-C10 Fix 1 (2026-05-24): chunked 흐름이 _currentRel 무시_ 하던 버그 수정.
      //   single POST 는 singleFormBuilder 가 paths 를 직접 multipart 에 넣어 사용 →
      //   기존대로 동작. chunked 는 uploader.js 의 _chunkedInit/_chunkedFinish 가
      //   meta.subfolder 만 보냄 → currentRel 를 subfolder 로 노출해야 서브폴더 저장.
      for (var k = 0; k < files.length; k++) {
        uploader.add(files[k], {
          path: paths[k] || files[k].name,
          subfolder: currentRel || "",
        });
      }

      // ctx 저장 — abort 핸들러가 참조 + ownership ID
      uploadCtx = {
        id: CTX_ID,  // Phase 6-C18: 콜백이 _자신의 업로드_ 검증용
        uploader: uploader,
        aborted: false,
        n: n,
        setAborted: function () { abortedFlag = true; },
        completed: function () { return completed; },
        failed: function () { return failed; },
      };

      _setProgress("업로드 시작 · " + n + "개 (" + _fmtBytes(totalBytes) + ")", 0, false);
      uploader.start();
    }

    function _abortUpload() {
      if (!uploadCtx || uploadCtx.aborted) { _hideUpload(); return; }
      if (!confirm("업로드를 중단하시겠어요?")) return;
      var ctx = uploadCtx;
      ctx.aborted = true;
      // Phase 6-C5: 순서 중요 — _먼저_ abortedFlag set (콜백 noop) → _이후_ uploader.abort()
      try { ctx.setAborted(); } catch (_) {}
      try { ctx.uploader.abort(); } catch (_) {}
      var doneCount = (typeof ctx.completed === "function") ? ctx.completed() : 0;
      var failCount = (typeof ctx.failed === "function") ? ctx.failed() : 0;
      var totalCount = ctx.n || 0;
      uploadCtx = null;

      // Phase 6-C16: core strip 비활성 (aborted 표시 X — telemetry 아님)
      _clearSlots();
      _hideCoreBlock();
      // 모달 표시 강제 + 잔재 정리
      upOv.style.display = "";
      upOv.classList.remove("done");
      upBarWrap.classList.remove("indeterminate");
      upReport.classList.remove("active");
      upReport.innerHTML = "";

      // Phase 6-C13: 상태 라벨 + hero 정리
      var statusEl = document.getElementById("sf-modal-status");
      var heroNumEl = document.getElementById("sf-hero-speed-num");
      var heroLabelEl = document.getElementById("sf-hero-speed-label");
      var progressBlock = document.getElementById("sf-progress-block");

      // 통계 명확하게 — 완료 / 실패 / 미전송 분리 표시 (Phase 6-C16: 이모지 제거)
      var pending = Math.max(0, totalCount - doneCount - failCount);
      var msgParts = ["중지됨"];
      msgParts.push(doneCount + "개 완료");
      if (failCount > 0) msgParts.push(failCount + "개 실패");
      if (pending > 0)   msgParts.push(pending + "개 미전송");
      if (statusEl) {
        statusEl.textContent = msgParts.join(" · ");
        statusEl.classList.remove("success");
        statusEl.classList.add("error");
      }
      if (heroNumEl) heroNumEl.textContent = "—";
      if (heroLabelEl) heroLabelEl.textContent = "중단됨";
      if (progressBlock) progressBlock.style.display = "none";

      upClose.classList.remove("danger");
      upClose.textContent = "닫기";
      upClose.disabled = false;
      upClose.style.opacity = "";
      upClose.style.cursor = "";
      upClose.onclick = _hideUpload;
    }
  }

  // setupUpload 는 init 후 1회 (DOM 안 사라지므로 OK)
  setupUpload();

  init();

})();
