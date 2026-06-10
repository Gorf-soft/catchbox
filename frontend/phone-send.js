(function () {
      "use strict";

      // 토큰 검증 제거 — mvp LAN-only middleware 신뢰 (사용자 결정 ① A, 2026-05-20)

      // Phase 6-U26 (2026-05-26): 가상 subfolder + localStorage + 새 폴더 만들기 _전면 폐기_.
      //   이전 currentFolder/LS_LAST_FOLDER/LS_RECENT_FOLDERS 가 기기마다 다른 가상 이름을
      //   생성해 PC 설정과 불일치 + 디스크 실제 폴더와 매칭 안 되는 문제 발생.
      //   새 정책: 사용자가 Windows 탐색기에서 폴더 만들고, 모바일은 _save_path_default 자체를_
      //   _직접 변경_ (POST /api/system/save-paths/set). PC 트레이뷰와 자동 동기화.
      //   ⇒ subfolder 폼 필드는 항상 빈 값. base 가 곧 최종 저장 경로.

      var CONCURRENCY     = 10;    // 동시 워커 수 (묶음 10과 배수 일치, 마지막 라운드 자원 낭비 X)
      var UI_SLOTS        = 10;    // UI 표시 슬롯 수 (워커 수와 동일 — 모두 시각화)
      var UI_THROTTLE_MS  = 100;   // 진행률 UI 업데이트 스로틀
      var MIN_VISIBLE_MS  = 1500;  // 진행 화면 최소 노출
      var DONE_VISIBLE_MS = 6000;  // (현재 미사용 — 자동 닫기 비활성)

      // ───── 묶음 업로드 (작은 파일 다수 multipart 오버헤드 감소) ─────
      var BATCH_FILES      = 10;                 // 묶음당 _최대_ 파일 수 (워커 수와 배수 일치)
      var BATCH_MAX_BYTES  = 80 * 1024 * 1024;   // 묶음 총 용량 80MB
      var SOLO_FILE_BYTES  = 50 * 1024 * 1024;   // 단독 묶음 임계 (>50MB)
      // 2026-05-29: 워커 수 (lib/uploader.js 의 WORKERS=10 과 일치).
      //   적응 chunk size 계산에 사용 — 사진 수가 워커 수보다 _적을 때_
      //   각 워커가 1장씩 받도록 분배 → "10 Core Multi Uploader" 광고 정합.
      var WORKER_SLOTS     = 10;

      document.addEventListener("DOMContentLoaded", function () {
        var chooserOv = document.getElementById("hero-chooser-overlay");
        var heroQuick = document.getElementById("hero-input-quick");
        var heroBulk  = document.getElementById("hero-input-bulk");
        var heroFolder = document.getElementById("hero-input-folder");  // 2026-05-31 폴더 보내기
        // Phase 6-D3 (2026-05-24): DOM 구조 = share_files 의 sf-upload-modal 와 일치.
        //   변수명은 phone-send 호출처 호환 (upOv, upBar, upMeta, upSlots, upReport, upClose) 유지.
        //   추가: upBarWrap (indeterminate 클래스 토글용).
        var upOv      = document.getElementById("hero-upload-overlay");
        var upBarWrap = document.getElementById("hero-upload-bar-wrap");
        var upBar     = document.getElementById("hero-upload-bar");
        var upMeta    = document.getElementById("hero-upload-meta");
        var upSlots   = document.getElementById("hero-upload-slots");
        var upReport  = document.getElementById("hero-upload-report");
        var upClose   = document.getElementById("hero-upload-close");
        var upShare   = document.getElementById("hero-upload-share");  // 2026-05-31 공유
        var _lastReport = null;  // 전송 완료 통계 보관 (공유 텍스트 생성용)
        var coreBlock = document.getElementById("hero-core-block");

        // 업로드 상태 (전역)
        var uploadCtx = null;  // { aborted, activeXhrs, ... }
        var _sendCancelled = false;  // 2026-05-31: 준비/중복확인 단계 중지용 (uploadCtx 생기기 전)

        function vibrate(pattern) {
          try { if (navigator.vibrate) navigator.vibrate(pattern); } catch (_) {}
        }

        // 2026-05-31: 용량 _소수점 없는_ 표시 (전송완료 카드/모달용). KB 미만만 그대로.
        function _fmtBytesInt(n) {
          if (n < 1024) return n + " B";
          if (n < 1024 * 1024) return Math.round(n / 1024) + " KB";
          if (n < 1024 * 1024 * 1024) return Math.round(n / 1024 / 1024) + " MB";
          return Math.round(n / 1024 / 1024 / 1024) + " GB";
        }
        function formatBytes(n) {
          if (n < 1024) return n + " B";
          if (n < 1024 * 1024) return (n / 1024).toFixed(1) + " KB";
          if (n < 1024 * 1024 * 1024) return (n / 1024 / 1024).toFixed(1) + " MB";
          return (n / 1024 / 1024 / 1024).toFixed(2) + " GB";
        }

        function openSendChooser() {
          chooserOv.classList.add("active");
          chooserOv.setAttribute("aria-hidden", "false");
        }
        function closeSendChooser() {
          chooserOv.classList.remove("active");
          chooserOv.setAttribute("aria-hidden", "true");
        }

        // Phase 6-D3 (2026-05-24): share_files.js 의 _buildSlots / _setSlot / _clearSlots 패턴 적용.
        //   DOM ID 만 hero- prefix (share_files 는 sf- prefix). 함수명은 phone-send 호출처 호환 유지.
        function buildSlots(count) {
          var visible = Math.min(UI_SLOTS, count);
          var html = "";
          for (var s = 0; s < visible; s++) {
            html +=
              '<div class="sf-slot">' +
                '<span class="sf-slot-num">' + (s + 1) + '</span>' +
                '<div class="sf-slot-bar-wrap"><div class="sf-slot-bar idle" id="hero-slot-bar-' + s + '"></div></div>' +
                '<span class="sf-slot-pct" id="hero-slot-pct-' + s + '">—</span>' +
              '</div>';
          }
          upSlots.innerHTML = html;
          upSlots.classList.add("active");
          if (coreBlock) coreBlock.style.display = "";
        }
        function setSlot(s, pct, state) {
          if (s == null || s < 0 || s >= UI_SLOTS) return;
          var bar = document.getElementById("hero-slot-bar-" + s);
          var pctEl = document.getElementById("hero-slot-pct-" + s);
          if (bar) {
            bar.className = "sf-slot-bar" + (state ? " " + state : "");
            bar.style.width = Math.max(0, Math.min(100, pct || 0)) + "%";
          }
          if (pctEl) pctEl.textContent = (state === "idle") ? "—" : Math.round(pct || 0) + "%";
        }
        function clearSlots() {
          upSlots.classList.remove("active");
          upSlots.innerHTML = "";
          if (coreBlock) coreBlock.style.display = "none";
        }
        function _markCoreDone() {
          for (var i = 0; i < UI_SLOTS; i++) setSlot(i, 100, "done");
        }

        // ───── 진행 화면 (share_files.js _setProgress 패턴) ─────
        function _setProgress(title, pct, done) {
          upOv.style.display = "";
          if (done) upOv.classList.add("done"); else upOv.classList.remove("done");
          var statusEl = document.getElementById("hero-modal-status");
          var progressBlock = document.getElementById("hero-progress-block");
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
          // Phase 6-U18 (2026-05-25): 듀얼 카드 _통일_ + 새 세션 0 리셋 (이전 결과 잔상 제거).
          var heroSingleEl = document.getElementById("hero-speed-single");
          var heroPairEl = document.getElementById("hero-speed-pair");
          var pairMaxEl = document.getElementById("hero-speed-pair-max");
          var pairAvgEl = document.getElementById("hero-speed-pair-avg");
          if (heroSingleEl) heroSingleEl.style.display = "none";
          if (heroPairEl) heroPairEl.style.display = "";
          if (pairMaxEl) pairMaxEl.textContent = "0";
          if (pairAvgEl) pairAvgEl.textContent = "0";
        }
        function _setProgressIndeterminate(title) {
          upOv.style.display = "";
          upOv.classList.remove("done");
          var statusEl = document.getElementById("hero-modal-status");
          var progressBlock = document.getElementById("hero-progress-block");
          if (statusEl) {
            statusEl.textContent = title;
            statusEl.classList.remove("success", "error");
          }
          if (progressBlock) progressBlock.style.display = "";
          upBarWrap.classList.add("indeterminate");
          upBar.style.width = "";
          upMeta.textContent = "";
          upReport.classList.remove("active");
          upReport.innerHTML = "";
          clearSlots();
          // Phase 6-U18 (2026-05-25): 준비 단계에서도 듀얼 카드 통일 + 0 리셋 (잔상 제거).
          var heroSingleEl = document.getElementById("hero-speed-single");
          var heroPairEl = document.getElementById("hero-speed-pair");
          var pairMaxEl = document.getElementById("hero-speed-pair-max");
          var pairAvgEl = document.getElementById("hero-speed-pair-avg");
          if (heroSingleEl) heroSingleEl.style.display = "none";
          if (heroPairEl) heroPairEl.style.display = "";
          if (pairMaxEl) pairMaxEl.textContent = "0";
          if (pairAvgEl) pairAvgEl.textContent = "0";
        }

        // 2026-05-31: 사용자 요청 — "대용량 분석" 등 순환 마이크로카피 제거.
        //   "곧 전송을 시작합니다" 하나만 (단일). idx 가 0 에 고정되어 순환 X.
        var INDETERM_STEPS = [
          "🚀 곧 전송을 시작합니다",
        ];
        var indetermInterval = null;
        function startIndeterminateSteps() {
          stopIndeterminateSteps();
          var idx = 0;
          _setProgressIndeterminate(INDETERM_STEPS[idx]);
          indetermInterval = setInterval(function () {
            idx = Math.min(idx + 1, INDETERM_STEPS.length - 1);
            var statusEl = document.getElementById("hero-modal-status");
            if (statusEl) statusEl.textContent = INDETERM_STEPS[idx];
          }, 2500);
        }
        function stopIndeterminateSteps() {
          if (indetermInterval) {
            clearInterval(indetermInterval);
            indetermInterval = null;
          }
          if (upBarWrap) upBarWrap.classList.remove("indeterminate");
        }
        function _hideUpload() {
          stopIndeterminateSteps();
          upOv.style.display = "none";
          upOv.classList.remove("done");
          upReport.classList.remove("active");
          upReport.innerHTML = "";
          upBarWrap.classList.remove("indeterminate");
          upBar.style.width = "0%";
          clearSlots();
          if (upShare) upShare.style.display = "none";  // 2026-05-31 공유 버튼 숨김
          upClose.classList.remove("danger");
          upClose.textContent = "닫기";
          upClose.disabled = false;
          upClose.style.opacity = "";
          upClose.style.cursor = "";
          var statusEl = document.getElementById("hero-modal-status");
          var heroNumEl = document.getElementById("hero-speed-num");
          var progressBlock = document.getElementById("hero-progress-block");
          if (statusEl) {
            statusEl.classList.remove("success", "error");
            statusEl.textContent = "";
          }
          if (heroNumEl) heroNumEl.textContent = "0";
          if (progressBlock) progressBlock.style.display = "";
          // Phase 6-U18 (2026-05-25): 모달 닫을 때 duel 카드 숫자도 0 리셋 (이중 안전망).
          var pairMaxEl = document.getElementById("hero-speed-pair-max");
          var pairAvgEl = document.getElementById("hero-speed-pair-avg");
          if (pairMaxEl) pairMaxEl.textContent = "0";
          if (pairAvgEl) pairAvgEl.textContent = "0";
        }

        // ───── 스파크라인 SVG (평균 속도 가이드라인 포함) ─────
        function buildSparklineSvg(samples, avgValue) {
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

          // 평균 속도 가이드라인 (점선) — 사용자가 _안정성_ 인지 가능
          var avgLine = "";
          if (avgValue && avgValue > 0 && avgValue <= maxV) {
            var avgY = h - pad - (avgValue / maxV) * (h - pad * 2);
            avgLine =
              '<line x1="' + pad + '" y1="' + avgY.toFixed(1) +
              '" x2="' + (w - pad) + '" y2="' + avgY.toFixed(1) +
              '" stroke="#94a3b8" stroke-width="1" stroke-dasharray="3,3" />';
          }

          return '' +
            '<svg viewBox="0 0 ' + w + ' ' + h + '" preserveAspectRatio="none" xmlns="http://www.w3.org/2000/svg">' +
              '<defs><linearGradient id="sg" x1="0" y1="0" x2="0" y2="1">' +
                '<stop offset="0%" stop-color="#f59e0b" stop-opacity="0.45"/>' +
                '<stop offset="100%" stop-color="#f59e0b" stop-opacity="0"/>' +
              '</linearGradient></defs>' +
              '<polygon points="' + area + '" fill="url(#sg)" stroke="none"/>' +
              avgLine +
              '<polyline points="' + line + '" stroke="#f59e0b" stroke-width="2" fill="none" stroke-linecap="round" stroke-linejoin="round"/>' +
            '</svg>';
        }

        // ───── 완료 리포트 (share_files.js _showDoneReport 패턴) ─────
        //   hero 큰 숫자 = _최고 속도_ (사용자가 _빠르다_ 느끼는 톤). 평균은 sub.
        //   3 stat = 용량 / 시간 / 파일.
        function _fmtSpeedNum(bytesPerSec) {
          if (!bytesPerSec || bytesPerSec <= 0) return "0";
          var mb = bytesPerSec / (1024 * 1024);
          if (mb >= 100) return mb.toFixed(0);
          if (mb >= 10) return mb.toFixed(1);
          return mb.toFixed(1);
        }
        // Phase 6-U17 (2026-05-25): 진행 화면 _남은 시간_ 포맷터.
        //   이전 코드는 "0/1개" (잘못된 총 파일 개수) 를 표시 — 사용자 요청으로 ETA 로 복원.
        function _fmtEta(remainingBytes, bytesPerSec) {
          if (!bytesPerSec || bytesPerSec <= 0 || remainingBytes <= 0) return "계산 중...";
          var sec = Math.ceil(remainingBytes / bytesPerSec);
          if (sec < 60) return "남은 시간 " + sec + "초";
          var m = Math.floor(sec / 60), s = sec % 60;
          if (m < 60) return s > 0 ? "남은 시간 " + m + "분 " + s + "초"
                                   : "남은 시간 " + m + "분";
          var h = Math.floor(m / 60), mm = m % 60;
          return "남은 시간 " + h + "시간 " + mm + "분";
        }
        // 2026-06-08: 완료 카드 소요시간 포맷 — 소수점 제거 + 분초 표기.
        //   246초 → "4분 6초", 90초 → "1분 30초", 45초 → "45초", 60분 초과 → "61분"(시간단위 X).
        function _fmtDuration(sec) {
          sec = Math.round(sec || 0);
          if (sec < 60) return sec + "초";
          if (sec < 3600) {
            var m = Math.floor(sec / 60), s = sec % 60;
            return s ? (m + "분 " + s + "초") : (m + "분");
          }
          return Math.floor(sec / 60) + "분";
        }
        // Phase 6-P3 fix (2026-05-25): share_files.js _showDoneReport 패턴 정확 답습.
        //   chunk 전송 끝 → finalizing=true 로 _이 화면 즉시 표시_ + "파일을 합치는 중"
        //   server concat 끝 → finalizing=false 로 _같은 화면_ 재호출 + "전송 완료"
        //   _옛 P3 (전송 중 화면에 합치는 중 표시) 폐기_ — 사용자 의도와 다름.
        function showDoneReport(savedCount, totalBytes, stats, finalizing) {
          if (!finalizing) { vibrate([60, 40, 60]); }
          upOv.style.display = "";
          upOv.classList.add("done");
          clearSlots();
          _markCoreDone();

          // 진행 영역 숨김
          var progressBlock = document.getElementById("hero-progress-block");
          if (progressBlock) progressBlock.style.display = "none";
          upBarWrap.classList.remove("indeterminate");
          // 상태 라벨 — finalizing 분기
          var statusEl = document.getElementById("hero-modal-status");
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

          // Phase 6-P3 (2026-05-25): 최고/평균 _나란히_ 두 column.
          //   옛 (단일 큰 숫자 + 작은 sub) → 두 숫자 동등 위계.
          //   진행 중 hero-speed-single 숨김 → 완료 hero-speed-pair 표시.
          var heroPairEl = document.getElementById("hero-speed-pair");
          var heroSingleEl = document.getElementById("hero-speed-single");
          var pairMaxEl = document.getElementById("hero-speed-pair-max");
          var pairAvgEl = document.getElementById("hero-speed-pair-avg");
          var maxSpd = (stats.maxSpeed && stats.maxSpeed > 0) ? stats.maxSpeed : stats.avgSpeed;
          var avgSpd = stats.avgSpeed || 0;
          if (pairMaxEl) pairMaxEl.textContent = _fmtSpeedNum(maxSpd);
          if (pairAvgEl) pairAvgEl.textContent = _fmtSpeedNum(avgSpd);
          if (heroSingleEl) heroSingleEl.style.display = "none";
          if (heroPairEl) heroPairEl.style.display = "";

          // 3 stat (용량 / 시간 / 파일)
          var skipCard = (stats && stats.skippedCount && stats.skippedCount > 0)
            ? '<div class="sf-rep-stat" style="grid-column: 1 / -1;"><span class="sf-rep-stat-label">⏭️ 중복 스킵</span><span class="sf-rep-stat-value">' + stats.skippedCount + '개 (이미 PC 에 있음)</span></div>'
            : '';
          // 🔴 전송 실패 카드 — 중복 스킵 칸과 같은 자리에 _사유_ 표시 (사용자 요청).
          var fi = (stats && stats.failedInfo && stats.failedInfo.count > 0) ? stats.failedInfo : null;
          var failCard = fi
            ? '<div class="sf-rep-stat" style="grid-column: 1 / -1; background: rgba(248,113,113,0.13); border-color: rgba(248,113,113,0.3);">' +
                '<span class="sf-rep-stat-label">⚠️ 전송 실패</span>' +
                '<span class="sf-rep-stat-value" style="color:#FCA5A5;">' + fi.count + '개 · ' + fi.reason + '</span></div>'
            : '';
          // 2026-05-31: 순서 = 파일 → 용량 → 시간 (이미지 카드와 통일). 용량 소수점 X.
          upReport.innerHTML =
            '<div class="sf-rep-stats" style="grid-template-columns: repeat(3, 1fr);">' +
              '<div class="sf-rep-stat"><span class="sf-rep-stat-label">📦 파일</span><span class="sf-rep-stat-value">' + savedCount + '개</span></div>' +
              '<div class="sf-rep-stat"><span class="sf-rep-stat-label">💾 용량</span><span class="sf-rep-stat-value">' + _fmtBytesInt(totalBytes) + '</span></div>' +
              '<div class="sf-rep-stat"><span class="sf-rep-stat-label">⏱️ 시간</span><span class="sf-rep-stat-value">' + _fmtDuration(stats.elapsed) + '</span></div>' +
              skipCard + failCard +
              (fi ? '<button id="hero-resend-failed" type="button" style="grid-column:1/-1; margin-top:4px; padding:11px; border:0; border-radius:12px; background:#5558D9; color:#fff; font-size:14px; font-weight:700; cursor:pointer;">실패한 ' + fi.count + '개 다시 보내기</button>' : '') +
            '</div>';
          upReport.classList.add("active");
          upReport.style.display = "";
          // 실패분 수동 재전송 — 처음부터 다시(_doUpload 가 precheck 로 중복 스킵).
          if (fi) {
            var _rb = document.getElementById("hero-resend-failed");
            if (_rb) _rb.onclick = function () {
              upReport.innerHTML = ""; upReport.classList.remove("active");
              _doUpload(fi.files, 0);
            };
          }

          // 닫기 버튼 — finalizing 분기
          upClose.classList.remove("danger");
          upClose.disabled = !!finalizing;
          upClose.style.opacity = finalizing ? "0.55" : "";
          upClose.style.cursor = finalizing ? "wait" : "";
          upClose.textContent = finalizing ? "잠시만요..." : "닫기";

          // 2026-05-31: 공유 버튼 — 전송 _완전 완료_ (finalizing=false) 시만 노출.
          if (upShare) {
            if (finalizing) {
              upShare.style.display = "none";
            } else {
              _lastReport = {
                count: savedCount,
                bytes: totalBytes,
                elapsed: stats.elapsed || 0,
                maxSpeed: maxSpd,
                avgSpeed: avgSpd,
              };
              upShare.style.display = "";
            }
          }
          // Phase 6-U17 (2026-05-25): _파일 더 보내기_ 버튼 폐기.
          //   이유: 모달 재사용 시 startTime/maxSpeed/speedHistory 등이 이전 인스턴스
          //   변수에 잡혀 _이전 속도 기록 잔상_ + 새 측정 안 됨 버그. 1버튼이 단순함.
          // 자동 닫기 X — 사용자가 닫기 버튼 누를 때까지 리포트 유지
        }

        function showErrorState(msg) {
          vibrate(200);
          upOv.style.display = "";
          upOv.classList.remove("done");
          var statusEl = document.getElementById("hero-modal-status");
          var heroNumEl = document.getElementById("hero-speed-num");
          var heroLabelEl = document.getElementById("hero-speed-label");
          var progressBlock = document.getElementById("hero-progress-block");
          if (statusEl) {
            statusEl.textContent = msg;
            statusEl.classList.remove("success");
            statusEl.classList.add("error");
          }
          if (heroNumEl) heroNumEl.textContent = "—";
          if (heroLabelEl) heroLabelEl.textContent = "오류";
          if (progressBlock) progressBlock.style.display = "none";
          clearSlots();
          upBar.style.width = "0%";
          upMeta.textContent = "0%";
          upReport.classList.remove("active");
          upReport.innerHTML = "";
          if (upShare) upShare.style.display = "none";  // 2026-05-31 공유 버튼 숨김
          upClose.classList.remove("danger");
          upClose.disabled = false;
          upClose.style.opacity = "";
          upClose.style.cursor = "";
          upClose.textContent = "닫기";
          setTimeout(_hideUpload, 2500);
        }

        // ───── 업로드 메인 ─────
        function startHeroUpload(fileList) {
          if (!fileList || fileList.length === 0) return;
          var files = Array.from(fileList);  // FileList live 회피 (스냅샷)

          // 2026-05-31: "곧 전송을 시작합니다" indeterminate 화면을 _그대로 유지_.
          //   기존엔 여기서 stopIndeterminateSteps() + "✓ 선택됨 N개 준비 중" 으로 _전환_
          //   → 사용자: "팝업 2개 뜬 것 같다 (곧 전송 → 선택됨 준비중)". 중간 상태 제거.
          //   중복 확인도 이 화면에서 진행 → 끝나면 _doUploadActual 이 "전송 중" 으로 전환.
          //   rAF 제거: 폴더 통째 선택 후 포커스 전환 시 rAF throttle → 멈춤 버그.
          _sendCancelled = false;
          upClose.classList.add("danger");
          upClose.textContent = "중지";
          setTimeout(function () { _doUpload(files); }, 50);
        }

        // 파일 목록 → 묶음 (작은 파일 묶음 + 큰 파일 단독).
        // 2026-05-29 final: adaptive chunk 재폐기 (사용자 분석 정확).
        //   실제 동작은 lib/uploader.js — 이 함수는 호출 없는 legacy 잔재.
        //   사용자 의도 "10개씩 묶음" 통일.
        function buildBatches(files) {
          var batches = [];
          var current = [];
          var currentBytes = 0;
          for (var i = 0; i < files.length; i++) {
            var f = files[i];
            var size = f.size || 0;
            // 큰 파일 = 단독 묶음 (병렬 효과 유지)
            if (size >= SOLO_FILE_BYTES) {
              if (current.length > 0) {
                batches.push(current);
                current = []; currentBytes = 0;
              }
              batches.push([f]);
              continue;
            }
            // BATCH_FILES (10) 또는 BATCH_MAX_BYTES (80MB) 도달 시 새 묶음
            if (current.length >= BATCH_FILES ||
                (current.length > 0 && currentBytes + size > BATCH_MAX_BYTES)) {
              batches.push(current);
              current = []; currentBytes = 0;
            }
            current.push(f);
            currentBytes += size;
          }
          if (current.length > 0) batches.push(current);
          return batches;
        }

        // 2026-05-31: 업로드가 _서버에 보내는 파일명_ 과 동일한 키.
        //   폴더 보내기 (webkitdirectory) 파일은 FormData 가 webkitRelativePath
        //   ("폴더/파일.jpg") 를 multipart filename 으로 전송 → 백엔드 저장명도 그것 기반.
        //   precheck 도 _같은 키_ 를 써야 중복 매칭됨. (사진/파일 보내기는 relativePath
        //   없어서 f.name = basename → 그대로 일치.)
        function _uploadName(f) {
          return f.webkitRelativePath || f.name;
        }

        // 🔴 2026-06-11: 전송 실패 자동 재전송 — 네트워크 일시 끊김(전송 도중 WS drop 확인)으로
        //   일부 배치가 실패하던 문제. 실패분을 _doUpload 로 재호출하면 precheck 가 _이미 도착한_
        //   파일(false-failure)은 스킵(중복 0), 진짜 안 온 것만 재전송 → "실패 0" 보장.
        var MAX_RESEND_PASS = 4;   // 초기 + 재전송 4회 = 사실상 네트워크 복구까지
        function _failReason(err) {
          var m = (err && (err.message || String(err))) || "";
          var code = (m.match(/\b([45]\d\d)\b/) || [])[1];
          if (/abort/i.test(m)) return "전송이 끊김 (네트워크 불안정)";
          if (code && code[0] === "4") return "요청 거부 (HTTP " + code + ")";
          if (code && code[0] === "5") return "서버 오류 (HTTP " + code + ")";
          if (/HTTP 0|xhr_error|network|Failed to fetch|timeout/i.test(m)) return "네트워크 끊김 (Wi-Fi 불안정)";
          return "네트워크 불안정";
        }

        function _doUpload(filesOriginal, pass, orig) {
          if (_sendCancelled) return;
          pass = pass || 0;
          var items = filesOriginal.map(function (f) {
            return { name: _uploadName(f), size: f.size || 0 };
          });
          // 2026-05-31: 중복 체크 시작 → "🔍 중복 체크 중입니다" (indeterminate 유지).
          //   순환 텍스트 정지 (interval clear) 후 새 텍스트 고정.
          stopIndeterminateSteps();
          _setProgressIndeterminate("🔍 중복 체크 중입니다");

          fetch("/api/mobile-chat/precheck", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            // Phase 6-U24 (2026-05-26): 보내기 메뉴 = save_path_default 기준 검사
            // Phase 6-U26: subfolder 항상 빈 값 — base 자체가 곧 저장 경로.
            body: JSON.stringify({ subfolder: "", items: items, from_send: true }),
            cache: "no-store"
          })
          .then(function (r) {
            if (!r.ok) throw new Error("precheck failed");
            return r.json();
          })
          .then(function (data) {
            if (_sendCancelled) return;
            var skipSet = new Set(data.skip || []);
            var files = filesOriginal.filter(function (f) { return !skipSet.has(_uploadName(f)); });
            // 🔴 재전송 패스(pass>0): 전체 스킵 = 실패로 셌던 게 _실은 다 도착_(false-failure)
            //   → 진짜 실패 0. 원본 통계로 정상 완료 화면.
            if (files.length === 0 && pass > 0 && orig) {
              showDoneReport(orig.savedCount, orig.totalBytes, orig.stats, false);
              return;
            }
            if (files.length === 0) {
              // 전체 스킵 — 완료 화면 바로 (share_files 패턴: statusEl + success class)
              vibrate([60, 40, 60]);
              upOv.style.display = "";
              upOv.classList.add("done");
              var statusEl = document.getElementById("hero-modal-status");
              if (statusEl) {
                statusEl.classList.remove("error");
                statusEl.classList.add("success");
                statusEl.textContent = "모두 이미 있는 파일이에요 (" + skipSet.size + "개 스킵)";
              }
              var progressBlock = document.getElementById("hero-progress-block");
              if (progressBlock) progressBlock.style.display = "none";
              clearSlots();
              upBarWrap.classList.remove("indeterminate");
              upBar.style.width = "100%";
              upMeta.textContent = "100%";
              upReport.classList.remove("active");
              upReport.innerHTML = "";
              upClose.classList.remove("danger");
              upClose.disabled = false;
              upClose.textContent = "닫기";
              // Phase 6-U18 (2026-05-25): 전체 스킵 = _전송 안 한 케이스_ — 속도 카드 자체 숨김.
              //   이전: 카드를 그대로 두면 _이전 전송_ 의 max/avg 잔상이 보임 (사용자 보고 버그 1).
              var heroSingleEl2 = document.getElementById("hero-speed-single");
              var heroPairEl2 = document.getElementById("hero-speed-pair");
              if (heroSingleEl2) heroSingleEl2.style.display = "none";
              if (heroPairEl2) heroPairEl2.style.display = "none";
              return;
            }
            if (skipSet.size > 0) {
              _setProgress("✓ " + skipSet.size + "개 스킵 · " + files.length + "개 업로드 시작", 0, false);
              setTimeout(function () { _doUploadActual(files, skipSet.size, pass, orig); }, 800);
            } else {
              _doUploadActual(files, skipSet.size, pass, orig);
            }
          })
          .catch(function () {
            // precheck 실패 시 안전한 폴백: 전체 업로드
            _doUploadActual(filesOriginal, 0, pass, orig);
          });
        }

        // Phase 6-D2 (2026-05-24): UnifiedUploader 통합 (share_files.js 패턴).
        //   사용자: "모바일 첫화면 보내기는 share_files.js 와 동일 패턴으로 적용"
        //   ≥50MB 자동 chunked (10×16MB), <50MB single POST. UI = 10 slot bar 유지.
        //   기존 batch (10개 묶음 1 POST) 폐기 — UnifiedUploader 는 1 파일 1 request.
        //   같은 upload_session_id 면 backend 가 catchlink 머지 (보내기는 from_send=1 이라
        //   채팅 timeline append 자체를 skip — 전송내역 카드는 _post_finish_mobile_chat
        //   가 broadcast).
        function _doUploadActual(files, skippedCount, pass, orig) {
          if (_sendCancelled) return;
          pass = pass || 0;
          var n = files.length;
          if (n === 0) return;
          var totalBytes = 0;
          for (var i = 0; i < n; i++) totalBytes += files[i].size || 0;

          if (!window.UnifiedUploader) {
            showErrorState("UnifiedUploader 로드 실패 (페이지 새로고침)");
            return;
          }

          // 2026-05-31: indeterminate "곧 전송을 시작합니다" → determinate "전송 중" 전환.
          //   (이 시점 = 실제 업로드 시작. 중간 "선택됨/중복확인중" 글씨 상태 없이 곧바로.)
          //   _setProgress 가 indeterminate 클래스 제거 → 막대그래프가 _움직이게_ 됨.
          stopIndeterminateSteps();
          _setProgress("전송 중 · 0/" + n, 0, false);

          // UI 슬롯 10 (UnifiedUploader 내부 워커 수 = WORKERS 와 일치)
          buildSlots(UI_SLOTS);

          // 통계 + 진행률 트래킹
          var startTime = Date.now();
          var maxSpeed = 0, speedHistory = [], lastSampledBytes = 0;
          var completed = 0, failed = 0, savedTotal = 0;
          var failedFiles = [];       // 이번 패스에서 실패한 File 객체 (자동 재전송 대상)
          var lastFailReason = "";    // 마지막 실패 사유 (리포트 표시용)
          var fileSent = new Map();   // file → sentBytes
          var lastUI = 0;
          // Phase 6-P3 fix (2026-05-25): share_files.js 패턴 — finalizing 진입 후
          //   진행 중 UI 갱신 차단 (전송 완료 다이얼로그 가 _되돌아가지 않게_).
          var finalizingShown = false;
          // Phase 6-U19 (2026-05-25): _네트워크 전송_ 종료 시각 고정 (concat 시간 제외).
          //   chunked finalizing 진입 시점 또는 마지막 onFileDone 시점 중 _먼저 발생_ 한 쪽.
          //   onComplete 시점의 (now - startTime) 은 _전송 + 서버 concat_ 합산 → 평균 속도
          //   오염 (사용자 보고: 32초 전송 / 42.3초로 누적 / 평균 114→86.1 MB/s).
          var transferEndedAt = null;

          function getLoaded() {
            var sum = 0;
            fileSent.forEach(function (v) { sum += v; });
            return sum;
          }
          function updateUI(force) {
            // Phase 6-P3 fix: finalizing 후엔 _진행 중 UI_ 안 갱신 (전송완료 화면 보존)
            if (finalizingShown) return;
            var now = Date.now();
            if (!force && now - lastUI < UI_THROTTLE_MS) return;
            lastUI = now;
            var loaded = getLoaded();
            var pct = totalBytes > 0 ? Math.max(1, Math.round(loaded / totalBytes * 100)) : 1;
            var elapsed = (now - startTime) / 1000;
            var speed = elapsed > 0.2 ? loaded / elapsed : 0;
            if (speed > maxSpeed) maxSpeed = speed;

            // share_files 패턴: status = "전송 중 · X/N", bar = pct
            // Phase 6-U18 (2026-05-25): 진행 중에도 _최고 + 평균_ 듀얼 표시 (사용자 의도).
            //   이전 (single 큰 숫자 + label) → 모든 화면 pair 통일.
            var statusEl = document.getElementById("hero-modal-status");
            if (statusEl) {
              statusEl.textContent = "전송 중 · " + (completed + failed) + "/" + n;
              statusEl.classList.remove("success", "error");
            }
            var heroSingleEl = document.getElementById("hero-speed-single");
            var heroPairEl = document.getElementById("hero-speed-pair");
            var pairMaxEl = document.getElementById("hero-speed-pair-max");
            var pairAvgEl = document.getElementById("hero-speed-pair-avg");
            if (heroSingleEl) heroSingleEl.style.display = "none";
            if (heroPairEl) heroPairEl.style.display = "";
            if (pairMaxEl) pairMaxEl.textContent = _fmtSpeedNum(maxSpeed);
            if (pairAvgEl) pairAvgEl.textContent = _fmtSpeedNum(speed);
            upBar.style.width = pct + "%";
            // Phase 6-U17 (2026-05-25): "0/1개" (총 파일 개수 잘못 표시) → 남은 시간.
            var remaining = Math.max(0, totalBytes - loaded);
            upMeta.textContent = pct + "% · " + _fmtEta(remaining, speed);
          }

          // 2026-06-08: 모든 _바이트_ 전송 완료(네트워크 끝)인데 아직 안 끝난 파일이 있으면
          //   = 50MB+ 청크 영상 concat(합치기) 진행 중 → "파일 합치는 중" 모달로 전환.
          //   최종 "전송 완료" 카드/개수/시간은 onComplete(모든 concat 끝) 에서 확정.
          //   🔴 옛 버그: onFileFinalizing(첫 청크 1개) 에서 완료 다이얼로그를 띄워 ~70%에
          //      전송완료로 튀고, 시간이 청크 전송분 빠진 채 짧게(246초) 표시되던 문제.
          function maybeShowMerging() {
            if (finalizingShown) return;
            if (totalBytes <= 0) return;
            if (getLoaded() < totalBytes) return;        // 아직 전송 중
            if ((completed + failed) >= n) return;        // 이미 다 끝남 → onComplete 가 최종 처리
            finalizingShown = true;
            if (sampler) { clearInterval(sampler); sampler = null; }
            if (!transferEndedAt) transferEndedAt = Date.now();
            var transferElapsed = (transferEndedAt - startTime) / 1000;
            var avgSpeed = transferElapsed > 0 ? totalBytes / transferElapsed : 0;
            var fixedMaxSpeed = (maxSpeed && maxSpeed > 0) ? maxSpeed : avgSpeed;
            showDoneReport(n, totalBytes, {        // 모든 바이트 올라감 = n개 전송 완료, 합치는 중
              elapsed: transferElapsed, maxSpeed: fixedMaxSpeed, avgSpeed: avgSpeed,
              speedHistory: speedHistory, skippedCount: skippedCount || 0,
            }, true);  // finalizing=true → "파일을 합치는 중입니다..."
          }

          // 1초 속도 샘플링 (스파크라인용)
          var sampler = setInterval(function () {
            if (!uploadCtx || uploadCtx.aborted) return;
            var loaded = getLoaded();
            var delta = loaded - lastSampledBytes;
            lastSampledBytes = loaded;
            speedHistory.push(delta);
            if (delta > maxSpeed) maxSpeed = delta;
          }, 1000);

          // 한 사용자 액션 ID — chunked finish 도 같은 머지 그룹.
          //   보내기는 from_send=1 이라 채팅 timeline append 자체가 skip 되지만,
          //   전송내역 카드는 single endpoint 도 같은 upload_session_id 시
          //   동일 액션으로 그룹화 (api_mobile_chat 의 _save_transfer_session).
          var uploadSessionId = "us_" + Date.now().toString(36) + "_" +
                                Math.random().toString(36).slice(2, 8);

          var uploader = new window.UnifiedUploader({
            kind: "mobile_chat",
            singleEndpoint: "/api/mobile-chat/upload",
            fromSend: true,                       // 보내기 메뉴 = 채팅 timeline skip
            uploadSessionId: uploadSessionId,
            singleFormBuilder: function (file, meta) {
              var fd = new FormData();
              // 폴더 보내기 = webkitRelativePath 를 파일명으로 명시 → 서버가 하위폴더 복원.
              fd.append("files", file, file.webkitRelativePath || file.name);
              if (meta.subfolder) fd.append("subfolder", meta.subfolder);
              fd.append("from_send", "1");
              fd.append("upload_session_id", uploadSessionId);
              return fd;
            },
            // Phase 6-B2 (2026-05-25): 작은 파일 batch 모드 — 옛 D2 직전 5초 복원.
            //   500장 사진 = 50 묶음 × 1 POST. backend 가 이미 files[] multipart 지원.
            //   Phase 6-U26: subfolder 미사용 — base 자체가 저장 경로. from_send=1 만.
            batchFormBuilder: function (files, _metas) {
              var fd = new FormData();
              fd.append("from_send", "1");
              fd.append("upload_session_id", uploadSessionId);
              // 폴더 보내기 = webkitRelativePath 를 파일명으로 명시 → 서버가 하위폴더 복원.
              for (var i = 0; i < files.length; i++) {
                fd.append("files", files[i], files[i].webkitRelativePath || files[i].name);
              }
              return fd;
            },
            onProgress: function (info) {
              if (_sendCancelled || (uploadCtx && uploadCtx.aborted)) return;
              var slot = info.workerId;
              if (typeof slot === "number" && slot < UI_SLOTS) {
                var taskTotal = info.taskTotal || 1;
                var taskSent = info.taskSent || 0;
                var pct = Math.round(taskSent / taskTotal * 100);
                setSlot(slot, pct, "");
              }
              fileSent.set(info.file, info.sentBytes);
              // Phase 6-U19+ (2026-06-02): 순수 전송시간 = 모든 _바이트_ 전송 완료 순간 고정.
              //   onFileDone(서버 응답=저장 후) / onFileFinalizing(concat 직전) 보다 _빠른_
              //   "바이트 전부 올라간" 시점 → 서버 저장·합치기(concat) 시간 모두 제외.
              //   (가장 먼저 잡히는 freeze 가 이김 — !transferEndedAt 가드.)
              if (!transferEndedAt && totalBytes > 0 && getLoaded() >= totalBytes) {
                transferEndedAt = Date.now();
              }
              updateUI(false);
              maybeShowMerging();
            },
            onFileDone: function (info) {
              if (_sendCancelled || (uploadCtx && uploadCtx.aborted)) return;
              if (info.ok) {
                completed++;
                savedTotal++;
                fileSent.set(info.file, info.file.size || 0);
              } else {
                failed++;
                if (info.file) failedFiles.push(info.file);
                lastFailReason = _failReason(info.error);
              }
              var slot = info.workerId;
              if (typeof slot === "number" && slot < UI_SLOTS) {
                setSlot(slot, 100, info.ok ? "done" : "aborted");
              }
              // Phase 6-U19 (2026-05-25): 모든 파일 done = _네트워크 전송 종료_ 시점.
              //   single/batch 모드는 onFileFinalizing 안 거치므로 여기서 transferEndedAt 고정.
              //   chunked 모드는 이미 onFileFinalizing 에서 고정됐을 것 → 덮어쓰지 X.
              if (!transferEndedAt && (completed + failed) >= n) {
                transferEndedAt = Date.now();
              }
              updateUI(true);
              maybeShowMerging();
            },
            // Phase 6-P3 fix (2026-05-25): share_files.js onFileFinalizing 패턴 정확 답습.
            //   chunk 전송 끝 → _완료 다이얼로그 자체_ 즉시 표시 (finalizing=true).
            //   _전송 중 화면에 메시지만 변경_ 옛 P3 폐기 — 사용자 의도와 다름.
            //   사용자: "업로드 완료 즉시 전송완료 팝업 + 속도 보이고, 초록 전송완료
            //   배지 자리에 '파일을 합치는 중' 표시되다가 _완료 배지_ 로 바뀌어야 한다"
            // 2026-06-08 재설계: 청크 _1개_ 의 concat 진입(onFileFinalizing)에서 완료 화면을
            //   띄우던 옛 로직 제거 — 여러 영상이 있으면 첫 영상에서 조기 완료로 튐.
            //   "파일 합치는 중"은 _모든 바이트_ 전송 후(maybeShowMerging) 한 번만. 여기선
            //   이 파일 바이트 완료만 확정하고 전체 완료 여부를 다시 점검.
            onFileFinalizing: function (info) {
              if (_sendCancelled || (uploadCtx && uploadCtx.aborted)) return;
              if (info && info.file) fileSent.set(info.file, info.file.size || 0);
              maybeShowMerging();
            },
            onComplete: function () {
              if (sampler) { clearInterval(sampler); sampler = null; }
              // 2026-05-31: 중지됨 → 완료 화면 안 뜨게 (abortAll 이 _sendCancelled set).
              if (_sendCancelled) { uploadCtx = null; return; }
              updateUI(true);
              var ctxLocal = uploadCtx;
              uploadCtx = null;
              if (ctxLocal && ctxLocal.aborted) return;

              // 2026-06-08: 사용자 의도 = 화면에 보이는 _실제 총 소요시간_ (청크 전송 + concat
              //   합치기까지 포함). 옛 U19 는 concat 제외라 27GB 전송이 6분인데 4분으로 짧게
              //   나오던 문제 → 시작~완전완료(onComplete) 벽시계로 통일.
              var realElapsed = (Date.now() - startTime) / 1000;
              var avgSpeed = realElapsed > 0 ? totalBytes / realElapsed : 0;
              // 0.2초 이하 빠른 전송 시 maxSpeed 미샘플링(0) → avg 로 보정.
              var fixedMaxSpeed = (maxSpeed && maxSpeed > 0) ? maxSpeed : avgSpeed;
              var stats = {
                elapsed: realElapsed,
                maxSpeed: fixedMaxSpeed,
                avgSpeed: avgSpeed,
                speedHistory: speedHistory,
                skippedCount: skippedCount || 0,
              };
              // 원본(첫 전송) 표시값 — 재전송 패스에서도 최종 리포트는 _이것_ 사용
              //   (재전송은 실패분 몇 개라 작음 → 원본 개수/속도/시간을 보존).
              var origInfo = orig || { savedCount: n, totalBytes: totalBytes, stats: stats };
              if (failed === 0) {
                // 전송 완료 (재전송 패스면 = 못 받았던 것까지 모두 도착 → 실패 0)
                showDoneReport(origInfo.savedCount, origInfo.totalBytes, origInfo.stats, false);
              } else if (pass < MAX_RESEND_PASS) {
                // 🔴 실패분 자동 재전송 — _doUpload 가 precheck 로 이미 도착분(false-failure) 스킵
                //   → 중복 0, 진짜 안 온 것만 다시. 네트워크 복구되면 다음 패스에서 실패 0.
                var failObjs = failedFiles.slice();
                _setProgressIndeterminate("⟳ 못 받은 " + failObjs.length + "개 다시 보내는 중...");
                setTimeout(function () { _doUpload(failObjs, pass + 1, origInfo); }, 1200);
              } else {
                // 재시도 소진 — 그래도 _정상 완료 화면_ + 실패 카드(사유) + 재전송 버튼
                var fStats = origInfo.stats;
                fStats.failedInfo = { count: failedFiles.length, reason: lastFailReason || "네트워크 불안정",
                                      files: failedFiles.slice() };
                showDoneReport(Math.max(0, origInfo.savedCount - failedFiles.length),
                               origInfo.totalBytes, fStats, false);
              }
            },
            onError: function (e) {
              try { console.warn("[phone-send] uploader error:", e); } catch (_) {}
            },
          });

          // Phase 6-U26 (2026-05-26): subfolder 항상 빈 값. base = save_path_default.
          for (var k = 0; k < files.length; k++) {
            uploader.add(files[k], { subfolder: "" });
          }

          uploadCtx = {
            aborted: false,
            uploader: uploader,
            workers: UI_SLOTS,
            sampler: sampler,
            getCompleted: function () { return completed; },
            getFailed: function () { return failed; },
            n: n,
          };

          _setProgress(
            "업로드 시작 · " + n + "개 (" + formatBytes(totalBytes) + ")",
            0, false
          );

          uploader.start();
        }

        function abortAll() {
          if (!uploadCtx || uploadCtx.aborted) return;
          // 2026-05-31: 중지 후 uploader 콜백 (onComplete 등) 이 _완료 화면_ 띄우는 버그 fix.
          //   uploadCtx=null 로 만들면 `uploadCtx && aborted` 가드가 무력화됨 → 영속 플래그로.
          _sendCancelled = true;
          var ctx = uploadCtx;
          ctx.aborted = true;
          if (ctx.uploader) {
            try { ctx.uploader.abort(); } catch (_) {}
          }
          if (ctx.sampler) { try { clearInterval(ctx.sampler); } catch (_) {} ctx.sampler = null; }
          uploadCtx = null;

          // 슬롯 모두 회색 처리
          for (var s = 0; s < (ctx.workers || UI_SLOTS); s++) {
            var bar = document.getElementById("slot-bar-" + s);
            if (bar) bar.classList.add("aborted");
          }

          var completedCount = ctx.getCompleted ? ctx.getCompleted() : 0;
          var statusEl = document.getElementById("hero-modal-status");
          if (statusEl) {
            statusEl.textContent = "⛔ 중지됨 · " + completedCount + "개 완료";
            statusEl.classList.remove("success");
            statusEl.classList.add("error");
          }
          upClose.classList.remove("danger");
          upClose.textContent = "닫기";
          vibrate(200);
          setTimeout(_hideUpload, 1500);
        }

        // ───── 이벤트 핸들러 ─────
        upClose.addEventListener("click", function () {
          if (uploadCtx && !uploadCtx.aborted) {
            abortAll();
          } else {
            // 2026-05-31: 준비/중복확인 단계 (uploadCtx 생기기 전) 중지 — 플래그로
            //   precheck .then 이후 _doUploadActual 진입 차단.
            _sendCancelled = true;
            stopIndeterminateSteps();
            _hideUpload();
          }
        });

        // 2026-05-31: 공유 버튼 — 전송 결과를 _이미지 카드_ 로 "찰칵" (속도테스트 결과 공유 오마쥬).
        //   canvas 로 결과 카드 PNG 생성 → navigator.share({files}) (HTTPS) / 다운로드 폴백.
        //   텍스트 공유는 "없어보인다" 사용자 피드백 → 이미지로 전환.
        function _shareToast(msg) {
          var orig = upShare.getAttribute("data-orig") || upShare.textContent;
          upShare.setAttribute("data-orig", orig);
          upShare.textContent = msg;
          setTimeout(function () { upShare.textContent = orig; }, 1600);
        }

        // 찰칵 — 화면 플래시 + 진동 (스크린샷 느낌)
        function _shutterFlash() {
          vibrate(40);
          var f = document.createElement("div");
          f.style.cssText = "position:fixed;inset:0;background:#fff;z-index:2147483600;" +
            "opacity:0;pointer-events:none;transition:opacity 90ms ease;";
          document.body.appendChild(f);
          requestAnimationFrame(function () {
            f.style.opacity = "0.85";
            setTimeout(function () {
              f.style.opacity = "0";
              setTimeout(function () { try { document.body.removeChild(f); } catch (_) {} }, 120);
            }, 70);
          });
        }

        // 메인 히어로 로고 (#cbx-logo SVG 심볼) → Image 로드 (브랜드 색).
        function _loadLogoImage() {
          return new Promise(function (resolve) {
            try {
              var sym = document.getElementById("cbx-logo");
              if (!sym) { resolve(null); return; }
              var inner = sym.innerHTML.replace(/currentColor/g, "#38BDF8");
              var vb = sym.getAttribute("viewBox") || "0 0 600 600";
              var svg = '<svg xmlns="http://www.w3.org/2000/svg" viewBox="' + vb +
                        '" width="180" height="180">' + inner + '</svg>';
              var img = new Image();
              img.onload = function () { resolve(img); };
              img.onerror = function () { resolve(null); };
              img.src = "data:image/svg+xml;charset=utf-8," + encodeURIComponent(svg);
            } catch (_) { resolve(null); }
          });
        }

        // 전송완료 결과를 _이미지 카드_ (PNG Blob) 로 — 모달 톤 (다크 + cyan/green) 재현.
        async function _buildResultCard(r) {
          var logo = await _loadLogoImage();
          var W = 1080, H = 1080;
          var cv = document.createElement("canvas");
          cv.width = W; cv.height = H;
          var x = cv.getContext("2d");

          // 배경 (다크) + 카드 패널
          x.fillStyle = "#0b0f14";
          x.fillRect(0, 0, W, H);
          var pad = 80, cw = W - pad * 2, ch = H - pad * 2;
          var grad = x.createLinearGradient(pad, pad, pad, pad + ch);
          grad.addColorStop(0, "#141b24");
          grad.addColorStop(1, "#0f1620");
          _roundRect(x, pad, pad, cw, ch, 40);
          x.fillStyle = grad; x.fill();
          x.lineWidth = 2; x.strokeStyle = "rgba(56,189,248,0.25)"; x.stroke();

          var cx = W / 2;

          // ── 로고 + "CatchBox" pill (메인 히어로 .brand 와 동일 — 둥근 테두리 박스) ──
          var brandCY = pad + 120;          // 브랜드 그룹 세로 중심
          var logoSize = 90;                // 로고 15% ↑
          // 영문 "CatchBox" — catchbox.co.kr 도메인 + MB/s 단위와 톤 일치 (한글 버전은
          // textBaseline 메트릭 차이로 정렬 미세 안 맞아 영문 확정, 2026-05-31).
          x.font = "800 52px -apple-system, sans-serif";
          var brandText = "CatchBox";
          var tw = x.measureText(brandText).width;
          var gapLT = 4;                    // 로고-텍스트 밀착 (gap 0)
          var padL = 28;                    // pill 좌 패딩
          var padR = 28 + Math.round(tw * 0.10);  // 우측 10% 더 늘림 (텍스트 우측 여백)
          var contentW = (logo ? logoSize + gapLT : 0) + tw;
          var pillH = logoSize + 24;
          var pillW = contentW + padL + padR;
          var pillX = cx - pillW / 2;
          var pillY = brandCY - pillH / 2;
          _roundRect(x, pillX, pillY, pillW, pillH, pillH / 2);
          x.fillStyle = "rgba(20,27,36,0.92)";
          x.fill();
          x.lineWidth = 2;
          x.strokeStyle = "rgba(56,189,248,0.35)";
          x.stroke();
          // 로고 (세로 중앙) + 텍스트 (세로 중앙 — baseline middle)
          var ix = pillX + padL;
          if (logo) {
            x.drawImage(logo, ix, brandCY - logoSize / 2, logoSize, logoSize);
            ix += logoSize + gapLT;
          }
          x.textAlign = "left";
          x.textBaseline = "middle";
          x.fillStyle = "#38BDF8";
          x.fillText(brandText, ix, brandCY + 4);
          x.textBaseline = "alphabetic";    // baseline 복원
          x.textAlign = "center";           // ★ align 복원 — 속도 숫자 밀림 버그 fix
          // (서브 카피 "PC와 무선으로..." 는 _하단_ 으로 이동 — pill 과 겹침 방지)

          // ── 속도 두 숫자 (그라데이션) ──
          var spdGrad = x.createLinearGradient(cx - 300, 0, cx + 300, 0);
          spdGrad.addColorStop(0, "#38BDF8");
          spdGrad.addColorStop(1, "#4ade80");
          x.fillStyle = spdGrad;
          x.font = "800 150px -apple-system, sans-serif";
          x.fillText(_fmtSpeedNum(r.maxSpeed || r.avgSpeed || 0), cx - 200, pad + 420);
          x.fillText(_fmtSpeedNum(r.avgSpeed || 0), cx + 200, pad + 420);
          x.fillStyle = "#67E8F9";
          x.font = "700 40px -apple-system, sans-serif";
          x.fillText("MB/s", cx - 200, pad + 478);
          x.fillText("MB/s", cx + 200, pad + 478);
          x.fillStyle = "#94a3b8";
          x.font = "500 34px -apple-system, 'Noto Sans KR', sans-serif";
          x.fillText("최고", cx - 200, pad + 532);
          x.fillText("평균", cx + 200, pad + 532);

          // ── 3 stat: 파일 → 용량 → 시간 (용량 소수점 X) ──
          var statY = pad + 660;
          var cols = [
            ["📦", (r.count || 0) + "개", "파일"],
            ["💾", _fmtBytesInt(r.bytes || 0), "용량"],
            ["⏱️", (r.elapsed || 0).toFixed(1) + "초", "시간"],
          ];
          var colW = cw / 3;
          x.textAlign = "center";
          for (var i = 0; i < cols.length; i++) {
            var ccx = pad + colW * i + colW / 2;
            x.fillStyle = "#cbd5e1";
            x.font = "600 36px -apple-system, 'Noto Sans KR', sans-serif";
            x.fillText(cols[i][0] + " " + cols[i][2], ccx, statY);
            x.fillStyle = "#f1f5f9";
            x.font = "800 56px -apple-system, 'Noto Sans KR', sans-serif";
            x.fillText(cols[i][1], ccx, statY + 70);
          }

          // ── 하단 — 도메인 + 슬로건 ──
          x.fillStyle = "#67E8F9";
          x.font = "700 44px -apple-system, sans-serif";
          x.fillText("catchbox.co.kr", cx, pad + ch - 110);
          x.fillStyle = "#94a3b8";
          x.font = "600 34px -apple-system, 'Noto Sans KR', sans-serif";
          x.fillText("PC와 무선으로 간편하게 공유하세요", cx, pad + ch - 55);

          return new Promise(function (resolve) {
            cv.toBlob(function (blob) { resolve(blob); }, "image/png");
          });
        }
        function _roundRect(x, l, t, w, h, r) {
          x.beginPath();
          x.moveTo(l + r, t);
          x.arcTo(l + w, t, l + w, t + h, r);
          x.arcTo(l + w, t + h, l, t + h, r);
          x.arcTo(l, t + h, l, t, r);
          x.arcTo(l, t, l + w, t, r);
          x.closePath();
        }

        if (upShare) {
          upShare.addEventListener("click", async function () {
            _shutterFlash();
            var r = _lastReport || {};
            var blob;
            try { blob = await _buildResultCard(r); } catch (_) { blob = null; }
            if (!blob) { _shareToast("이미지 생성 실패"); return; }

            // 2026-05-31: 파일명 timestamp (이름 겹침 방지). YYYYMMDD_HHMMSS.
            var _d = new Date();
            var _p = function (v) { return (v < 10 ? "0" : "") + v; };
            var ts = "" + _d.getFullYear() + _p(_d.getMonth() + 1) + _p(_d.getDate()) +
                     "_" + _p(_d.getHours()) + _p(_d.getMinutes()) + _p(_d.getSeconds());
            var fileName = "catchbox_" + ts + ".png";
            var file = new File([blob], fileName, { type: "image/png" });

            // ① OS 공유 시트로 _이미지_ 공유 (HTTPS/secure 시) — 카톡 등
            if (navigator.canShare && navigator.canShare({ files: [file] }) && navigator.share) {
              navigator.share({ files: [file], title: "캐치박스 무선 전송" })
                .catch(function () { /* 취소 무시 */ });
              return;
            }
            // ② 폴백 (http LAN) — PNG 다운로드 → 갤러리 저장 → 카톡에서 사진 첨부
            try {
              var url = URL.createObjectURL(blob);
              var a = document.createElement("a");
              a.href = url; a.download = fileName;
              document.body.appendChild(a); a.click();
              document.body.removeChild(a);
              setTimeout(function () { URL.revokeObjectURL(url); }, 4000);
              _shareToast("✓ 이미지 저장됨");
            } catch (_) {
              _shareToast("저장 실패");
            }
          });
        }

        heroQuick.addEventListener("change", function (e) {
          closeSendChooser();
          startHeroUpload(e.target.files);
          try { heroQuick.value = ""; } catch (_) {}
        });
        heroBulk.addEventListener("change", function (e) {
          closeSendChooser();
          startHeroUpload(e.target.files);
          try { heroBulk.value = ""; } catch (_) {}
        });
        // 2026-05-31: 폴더 보내기 — webkitdirectory 통째 (갤럭시 100/500 우회).
        //   files 는 webkitRelativePath 보유 (예: "배경화면/IMG_8057.JPG").
        //   현재는 flat 업로드 (startHeroUpload 그대로). 폴더명 보존은 후속.
        if (heroFolder) {
          heroFolder.addEventListener("change", function (e) {
            closeSendChooser();
            startHeroUpload(e.target.files);
            try { heroFolder.value = ""; } catch (_) {}
          });
        }

        chooserOv.querySelectorAll(".chooser-item[data-auto]").forEach(function (el) {
          el.addEventListener("click", function () {
            var type = el.getAttribute("data-auto") || "";

            // Phase 6-P9 (2026-05-25): iOS Safari 사진첩 picker (PHPickerViewController)
            //   는 user gesture context 가 엄격함 — input.click() _직전_ 에 DOM 조작이
            //   많이 끼면 _확인 버튼 disable_ 됨 (확인 못 누름).
            //   파일함 (UIDocumentPickerViewController) 은 덜 엄격해서 OK.
            //   해결: input.click() 을 _가장 먼저_ 호출 + 나머지 DOM 조작은 setTimeout(,0)
            //   으로 다음 task 로 미뤄 gesture chain 보존.
            //   ※ Android Chrome 은 gesture 덜 엄격해서 무영향.
            if (type === "quick") heroQuick.click();
            else if (type === "bulk") heroBulk.click();
            else if (type === "folder" && heroFolder) heroFolder.click();

            // 2026-05-29 revert (사용자 보고): _준비중 화면 안 보임_ 회귀.
            //   옛 553a923 흐름 복원 — chooser 클릭 즉시 indeterminate 모달 + 단계별
            //   마이크로카피 ("📷 파일 선택 중..." / "📦 사진 정보 분석 중..." / 등).
            //   → 파일 선택 화면 닫혔을 때 _이미_ 캐치박스 화면이 보이게 됨
            //   → OS 메타데이터 로딩 8~10초 동안 "뭔가 진행 중" 시각화
            //   (picker 모달이 위에 떠 있으므로 setTimeout 다음 task 처리 무관)
            //   Phase 6-U62 의 _picker 안 떠도 모달 떠_ 부작용은 _빈 화면_ 보다 경미.
            setTimeout(function () {
              closeSendChooser();
              startIndeterminateSteps();
              upClose.classList.add("danger");
              upClose.textContent = "중지";
            }, 0);
          });
        });
        document.addEventListener("keydown", function (e) {
          if (e.key === "Escape") {
            if (uploadCtx && !uploadCtx.aborted) abortAll();
            else closeSendChooser();
          }
        });

        var sendCard = document.getElementById("card-send");
        sendCard.addEventListener("click", openSendChooser);
        sendCard.addEventListener("keydown", function (e) {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            openSendChooser();
          }
        });

        // 가져오기 카드 → /receive 페이지 이동 (같은 세션 토큰 유지)
        var receiveCard = document.getElementById("card-receive");
        function goReceive() {
          window.location.href = "/box/mobile-sent";
        }
        if (receiveCard) {
          receiveCard.addEventListener("click", goReceive);
          receiveCard.addEventListener("keydown", function (e) {
            if (e.key === "Enter" || e.key === " ") {
              e.preventDefault();
              goReceive();
            }
          });
        }

        // ───── 저장 폴더 모달 ─────
        var folderRow       = document.getElementById("folder-row");
        var folderPath      = document.getElementById("folder-path");
        var folderChangeBtn = document.getElementById("folder-change-btn");
        var folderModalOv   = document.getElementById("folder-modal-overlay");
        // Phase 6-U26: fmRecentList / fmNewInput / fmNewBtn 폐기 — HTML 에서 삭제됨.
        //   localStorage 의 LS_LAST_FOLDER 복원도 폐기 — save_path_default 자체가 곧 경로.

        // Phase 6-U25 (2026-05-26): _저장 폴더_ 카드의 base 표시를 _PC 트레이뷰 설정_
        //   (save_path_default) 와 동기화. 이전: "Downloads\CatchBox" 하드코딩으로
        //   사용자가 D:\테스트 로 변경해도 모바일 히어로에 반영 안 됐던 버그.
        // Phase 6-U27 (2026-05-26): PC base = 최상위 경계. 모바일은 base 1단계 하위만 선택.
        //   표시 = 마지막 2 segment (`Downloads\CatchBox`, `테스트\제주도여행`).
        //   _baseDir = PC 설정 base (album 무시), _effectivePath = 실제 저장 경로 (base/album).
        var _baseDir = "";          // PC base (모달 진입 위치)
        var _effectivePath = "Downloads\\CatchBox";  // 실제 저장 경로

        function _normalizeWin(p) { return String(p || "").replace(/\//g, "\\"); }

        // Phase 6-U29 (2026-05-26): _shortPath — Downloads\CatchBox 가 _브랜드 단위_ 라
        //   그 패턴 포함 시 _Downloads\CatchBox\X_ 형식 유지. 그 외엔 마지막 2 segment.
        function _shortPath(absPath) {
          if (!absPath) return "Downloads\\CatchBox";
          var win = _normalizeWin(absPath);
          var idx = win.toLowerCase().indexOf("downloads\\catchbox");
          if (idx >= 0) return win.slice(idx);
          var parts = win.split("\\").filter(Boolean);
          if (parts.length <= 2) return win;
          return parts.slice(-2).join("\\");
        }

        function _refreshBaseDir() {
          return fetch("/api/system/save-paths", { cache: "no-store" })
            .then(function (r) { return r.json(); })
            .then(function (data) {
              if (data && data.ok && data.default) {
                _baseDir = _normalizeWin(data.default.base || "");
                _effectivePath = _normalizeWin(data.default.effective || "");
                updateFolderDisplay();
              }
            })
            .catch(function () {});
        }
        _refreshBaseDir();

        function updateFolderDisplay() {
          folderPath.textContent = _shortPath(_effectivePath);
        }
        updateFolderDisplay();

        function escapeHtml(s) {
          return String(s)
            .replace(/&/g, "&amp;").replace(/</g, "&lt;").replace(/>/g, "&gt;")
            .replace(/"/g, "&quot;").replace(/'/g, "&#39;");
        }

        // ───── 폴더 선택 모달 (1단계 하위만, 상위로/탐색 폐기) ─────
        var fmBaseItem    = document.getElementById("fm-base-item");
        var fmBaseDisplay = document.getElementById("fm-base-display");
        var fmChildren    = document.getElementById("fm-children-list");

        // Phase 6-U28 (2026-05-26): 사용자 명시 — 빈 list / 안내 텍스트 모두 제거.
        //   선택할 폴더 없으면 "기본" 만 보이고 취소 가능.
        function _renderChildren(data) {
          if (!data || !data.ok || !data.children || data.children.length === 0) {
            fmChildren.innerHTML = "";
            return;
          }
          // 현재 album 인 항목 표시 + selected
          var html = "";
          var curAlbum = _normalizeWin(_effectivePath);
          for (var i = 0; i < data.children.length; i++) {
            var c = data.children[i];
            var fullWin = _normalizeWin(c.full_path);
            var isSel = (fullWin === curAlbum);
            html +=
              '<button type="button" class="fm-item' + (isSel ? ' selected' : '') +
                '" data-path="' + escapeHtml(c.full_path) + '">' +
                '<span class="fm-item-icon">📁</span>' +
                '<span class="fm-item-body">' + escapeHtml(c.name) + '</span>' +
              '</button>';
          }
          fmChildren.innerHTML = html;
        }
        function _fetchChildren() {
          fmChildren.innerHTML = "";
          fetch("/api/system/base-dir/list" + (_baseDir ? "?path=" + encodeURIComponent(_baseDir) : ""),
                { cache: "no-store" })
            .then(function (r) { return r.json(); })
            .then(_renderChildren)
            .catch(function () { _renderChildren({ ok: false }); });
        }
        function _setSavePath(absPath) {
          return fetch("/api/system/save-paths/set", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ kind: "default", path: absPath }),
          })
            .then(function (r) { return r.json(); })
            .then(function (data) {
              if (data && data.ok) {
                _effectivePath = _normalizeWin(data.effective || absPath);
                updateFolderDisplay();
                closeFolderModal();
              } else {
                alert("저장 경로 변경 실패: " + ((data && data.error) || "?"));
              }
            })
            .catch(function (e) { alert("네트워크 오류: " + e.message); });
        }

        function openFolderModal() {
          folderModalOv.classList.add("active");
          folderModalOv.setAttribute("aria-hidden", "false");
          // "기본" 항목 라벨 = PC base 의 마지막 2 segment + selected 표시
          if (fmBaseDisplay) fmBaseDisplay.textContent = _shortPath(_baseDir);
          if (fmBaseItem) {
            var isBaseSel = !_effectivePath || (_normalizeWin(_effectivePath) === _normalizeWin(_baseDir));
            fmBaseItem.classList.toggle("selected", isBaseSel);
          }
          _fetchChildren();
        }
        function closeFolderModal() {
          folderModalOv.classList.remove("active");
          folderModalOv.setAttribute("aria-hidden", "true");
        }

        folderRow.addEventListener("click", openFolderModal);
        folderRow.addEventListener("keydown", function (e) {
          if (e.key === "Enter" || e.key === " ") {
            e.preventDefault();
            openFolderModal();
          }
        });
        folderChangeBtn.addEventListener("click", function (e) {
          e.stopPropagation();
          openFolderModal();
        });

        // "기본" 클릭 = album="" (base 직접 저장)
        if (fmBaseItem) {
          fmBaseItem.addEventListener("click", function () {
            if (_baseDir) _setSavePath(_baseDir);
          });
        }
        // 하위 폴더 클릭 = album 변경 + 즉시 닫기 (탐색 폐기 — 1단계만이라 의미 없음)
        fmChildren.addEventListener("click", function (e) {
          var item = e.target.closest(".fm-item[data-path]");
          if (item) _setSavePath(item.getAttribute("data-path"));
        });

        window.addEventListener("pageshow", function (e) {
          if (e.persisted) _hideUpload();
          _refreshBaseDir();
        });
      });
    })();