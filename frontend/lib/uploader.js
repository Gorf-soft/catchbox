/**
 * CatchBox MVP — UnifiedUploader (Phase 6-C15, 2026-05-24)
 *
 * 3개 분산 업로드 경로 (mobile/share/phone-send) 통합 클라이언트.
 *
 * 핵심:
 *   - 50MB 임계 — 미만 single POST, 이상 chunked (병렬 워커)
 *   - 항상 _fast 모드_ (10 workers / 16MB chunk) — 고정.
 *
 * ★ Phase 6-C15 (2026-05-24): adaptive hysteresis 완전 폐기.
 *   사용자: "감지 로직 신뢰 못 함. 고속인데 가끔 LTE 로 인식, 가끔 5G 로 인식."
 *   원인:
 *     - TCP slow start / 작은 파일 single overhead / server lag 등으로 측정값 노이즈
 *     - localStorage 가 과거 잘못된 측정 기억
 *     - sticky safe 가 잘못된 측정에도 과민 반응
 *   결정: mode 감지 _완전 폐기_. 항상 fast. 단순 = 신뢰.
 *   저속 사용자도 16MB chunk × 10 worker 로 _작동은 함_ (retry 자동).
 *   향후 _실제 chunk size 영향 데이터_ 모이면 그때 재도입 검토.
 *   - 실패 chunk 3회 retry (exponential backoff 1s/2s/4s)
 *   - AbortController 로 사용자 중단 가능
 *
 * 콜백 (모두 옵션):
 *   onProgress({ file, sentBytes, totalBytes, percent, throughput, mode })
 *   onFileDone({ file, ok, result, error })
 *   onModeChange(mode)  // 'fast' | 'safe'
 *   onComplete({ total, success, failed, skipped, durationMs })
 *   onError(err)
 *
 * 사용법:
 *   const up = new UnifiedUploader({
 *     kind: 'mobile_chat' | 'share_v5',
 *     singleEndpoint: '/api/v4/mobile/chat/upload',
 *     singleFormBuilder: (file, meta) => formData,  // < 50MB 용
 *     shareKey: 'abc',                              // share_v5 만
 *     onProgress, onFileDone, onComplete, onModeChange,
 *   });
 *   up.add(file, { subfolder: '내폴더' });
 *   up.start();
 */

(function (global) {
  'use strict';

  // ─── 상수 ───────────────────────────────────────────────────────────
  // Phase 6-C15 (2026-05-24): 모드 감지 폐기 — fast 만.
  const THRESHOLD_CHUNKED = 50 * 1024 * 1024;       // 50MB+ = chunked
  const CHUNK_SIZE        = 16 * 1024 * 1024;       // 16MB 고정
  const WORKERS           = 10;                     // 10 워커 고정
  // Phase 6-B1 (2026-05-25): 작은 파일 batch 모드 — 옛 D2 직전 batch 5초 복원.
  //   500장 사진 = 500 POST → 50 묶음 1 POST 로 HTTP 셋업 오버헤드 10배 감소.
  const BATCH_FILES_MAX   = 10;                     // 묶음당 최대 파일 수
  // 🔴 P2 (2026-06-10): 80→48MB. 서버 spool 임계 20MB 상향과 짝 — 사진 배치가 디스크 spool
  //   없이 RAM 파싱되게 하되, 워커 6개 동시 시 피크 RAM(6×48≈290MB) 캡. 처리량 영향 미미.
  const BATCH_BYTES_MAX   = 48 * 1024 * 1024;       // 묶음 총 용량 48MB

  const RETRY_MAX         = 3;
  const RETRY_BASE_MS     = 1000;  // 1s, 2s, 4s exponential

  // ─── 유틸 ───────────────────────────────────────────────────────────
  function mbps(bytes, ms) {
    if (!ms || ms <= 0) return 0;
    return (bytes / 1024 / 1024) / (ms / 1000);
  }

  function sleep(ms) {
    return new Promise((r) => setTimeout(r, ms));
  }

  // ─── 주요 클래스 ───────────────────────────────────────────────────
  class UnifiedUploader {
    constructor(opts) {
      opts = opts || {};
      this.kind = opts.kind || 'mobile_chat';
      this.singleEndpoint = opts.singleEndpoint || '/api/v4/mobile/chat/upload';
      this.singleFormBuilder = opts.singleFormBuilder || null;  // (file, meta) => FormData
      this.shareKey = opts.shareKey || null;
      this.sharePassword = opts.sharePassword || null;

      // Phase 6-D2 (2026-05-24): mobile_chat chunked start 도 single endpoint 와
      //   같은 분기 정보 (보내기 메뉴 vs 채팅) + 사용자 액션 ID 가 필요.
      //   → backend 의 _post_finish_mobile_chat 이 from_send 면 timeline append skip.
      //   → upload_session_id 같으면 backend catchlink 가 10초 윈도우로 자동 머지.
      this.fromSend = !!opts.fromSend;
      this.uploadSessionId = opts.uploadSessionId || '';

      this.chunkedStart  = opts.chunkedStart  || '/api/upload/start';
      this.chunkedChunk  = opts.chunkedChunk  || '/api/upload/chunk';
      this.chunkedFinish = opts.chunkedFinish || '/api/upload/finish';
      this.chunkedCancel = opts.chunkedCancel || '/api/upload/cancel';

      this.onProgress    = opts.onProgress    || function () {};
      this.onFileDone    = opts.onFileDone    || function () {};
      // Phase 6-C12 (2026-05-24): chunked _마무리 단계_ (server concat 대기) 콜백.
      //   1.3GB = ~5초, 10GB = ~30초 걸리는 concat 단계에서 사용자에게 "마무리 중..." 표시 가능.
      this.onFileFinalizing = opts.onFileFinalizing || function () {};
      this.onComplete    = opts.onComplete    || function () {};
      this.onModeChange  = opts.onModeChange  || function () {};
      this.onError       = opts.onError       || function () {};

      // precheck 콜백 — (file) => Promise<bool skip>. true 반환 시 스킵.
      this.precheckSkip  = opts.precheckSkip  || null;

      // Phase 6-B1 (2026-05-25): 작은 파일 batch 모드 옵션.
      //   batchFormBuilder 가 정의된 호출처만 batch 활성.
      //   batchFormBuilder(files[], metas[]) → FormData — N 파일 묶음 POST.
      this.batchFormBuilder = opts.batchFormBuilder || null;
      this.batchMaxFiles    = opts.batchMaxFiles    || BATCH_FILES_MAX;
      this.batchMaxBytes    = opts.batchMaxBytes    || BATCH_BYTES_MAX;
      this._batchBuffer     = [];  // 도달 전 작은 파일 모음

      // Phase 6-C15 (2026-05-24): mode 감지 _완전 폐기_. 항상 fast.
      this.mode = 'fast';

      // 워커 + 큐
      this.queue = [];          // pending 파일들 [{file, meta}]
      this.tasks = [];          // pending 작업들 (single 파일 또는 chunk)
      this.activeWorkers = 0;
      this.maxWorkers = WORKERS;
      this.chunkSize = CHUNK_SIZE;

      // 통계
      this.stats = { total: 0, success: 0, failed: 0, skipped: 0 };
      this._startedAt = 0;
      this._abortController = new AbortController();
      this._abortFlag = false;
      this._running = false;

      // 진행률 추적 — 파일별
      this._fileBytes = new Map();    // file → sentBytes
      this._fileTotal = new Map();    // file → totalBytes
    }

    // ─── 공개 API ────────────────────────────────────────────────────
    add(file, meta) {
      if (!file) return;
      this.queue.push({ file, meta: meta || {} });
      this.stats.total++;
    }

    addMany(files, meta) {
      const arr = Array.isArray(files) ? files : Array.from(files);
      arr.forEach((f) => this.add(f, meta));
    }

    async start() {
      if (this._running) return;
      this._running = true;
      this._startedAt = Date.now();
      this._abortFlag = false;
      try {
        // precheck — skip 처리
        if (this.precheckSkip) {
          for (let i = this.queue.length - 1; i >= 0; i--) {
            const { file } = this.queue[i];
            try {
              const skip = await this.precheckSkip(file);
              if (skip) {
                this.queue.splice(i, 1);
                this.stats.skipped++;
                this._fileTotal.set(file, file.size || 0);
                this._fileBytes.set(file, file.size || 0);
                this.onFileDone({ file, ok: true, skipped: true });
              }
            } catch (_) {}
          }
        }
        // 2026-05-29 final: adaptive batchMaxFiles _재폐기_ (사용자 분석 정확).
        //   사용자 가설: "1MB×10장=10MB multipart → 1 워커, 10 워커 동시 = 100MB/s.
        //                500장도 5초만에 보내졌던거고. 지금 10개 묶음이 빠져있네."
        //   진단: adaptive=ceil(smallCount/10) 이 _100장 미만_ 일 때 묶음 _1~9_ 로 줄임.
        //         5장 → batchMaxFiles=1 → 5 batches × 1file = _묶음 효과 없음_.
        //         사용자 "10개 묶음 빠짐" 정확히 이것.
        //   결정: batchMaxFiles _항상_ BATCH_FILES_MAX (10) — 10 묶음 보장.
        //         "10 Core 광고 정합" (5장 = 5 슬롯) 은 _별도 UI 트릭_ 으로 후속.
        //         실제 throughput 우선 — multipart 10 files = 1 connection 효율 최대.
        //   매트릭스 (사용자 의도):
        //     5장   → 1 batch × 5 files (1 워커, multipart 5MB)
        //     10장  → 1 batch × 10 files (1 워커, multipart 10MB)
        //     50장  → 5 batches × 10 files (5 워커 동시)
        //     100장 → 10 batches × 10 files (10 워커 동시 = 100MB/s)
        //     500장 → 50 batches × 10 files (10 워커 × 5 라운드)
        // → batchMaxFiles 동적 조정 제거. 기본값 (BATCH_FILES_MAX=10) 유지.
        // 큐의 모든 파일 → tasks 로 풀어 등록 (lazy chunk)
        for (const item of this.queue) {
          this._fileTotal.set(item.file, item.file.size || 0);
          this._fileBytes.set(item.file, 0);
          this._enqueueFile(item);
        }
        // Phase 6-B1: batch buffer 남은 것 강제 flush (마지막 묶음 < 10개여도)
        this._flushBatchIfReady(true);
        this.queue = [];
        await this._drain();
      } finally {
        this._running = false;
        const durationMs = Date.now() - this._startedAt;
        this.onComplete({
          total: this.stats.total,
          success: this.stats.success,
          failed: this.stats.failed,
          skipped: this.stats.skipped,
          durationMs,
        });
      }
    }

    abort() {
      this._abortFlag = true;
      try { this._abortController.abort(); } catch (_) {}
      // 활성 xhr 즉시 끊기 (xhr.abort() 는 fetch AbortController 와 무관 — 별도 처리)
      if (this._activeXhrs) {
        for (const xhr of this._activeXhrs) {
          try { xhr.abort(); } catch (_) {}
        }
        this._activeXhrs.clear();
      }
      // 진행 중 chunked 세션 cancel (best-effort)
      if (this._activeChunkedSession) {
        const sid = this._activeChunkedSession;
        fetch(this.chunkedCancel, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ session_id: sid }),
        }).catch(() => {});
        this._activeChunkedSession = null;
      }
    }

    // ─── 모드 결정 폐기 (Phase 6-C15) ────────────────────────────────
    //   항상 fast (10 워커 × 16MB). _recordThroughput / _switchMode 모두 폐기.
    //   onModeChange 콜백은 시그너처 호환 위해 유지하되 _발화 안 함_.
    _recordThroughput(_bytes, _ms) {
      // no-op (mode 감지 폐기)
    }

    // ─── 큐 + 워커 ───────────────────────────────────────────────────
    _enqueueFile(item) {
      const fileSize = item.file.size || 0;
      if (fileSize >= THRESHOLD_CHUNKED) {
        // 큰 파일 = chunked 시작 task (start 후 chunk task 들 동적 생성)
        this.tasks.push({ type: 'chunked_init', item });
        return;
      }
      // 작은 파일:
      //   - batchFormBuilder 정의됨 → batch buffer 에 모음 (Phase 6-B1)
      //   - 정의 안 됨 → 옛 single POST (호환성)
      if (this.batchFormBuilder) {
        this._batchBuffer.push(item);
        this._flushBatchIfReady(false);
      } else {
        this.tasks.push({ type: 'single', item });
      }
    }

    // Phase 6-B1 (2026-05-25): batch buffer flush.
    //   force=true : 남은 buffer 전부 비움 (start() 끝에서 호출)
    //   force=false: 도달 시에만 (10개 또는 80MB)
    _flushBatchIfReady(force) {
      const buf = this._batchBuffer;
      if (!buf || buf.length === 0) return;
      let totalBytes = 0;
      for (const it of buf) totalBytes += it.file.size || 0;
      const reachedCount = buf.length >= this.batchMaxFiles;
      const reachedBytes = totalBytes >= this.batchMaxBytes;
      if (!force && !reachedCount && !reachedBytes) return;
      // task 생성 + buffer 비움
      this.tasks.push({ type: 'batch', items: buf.slice() });
      this._batchBuffer = [];
    }

    async _drain() {
      // Phase 6-C15: 항상 WORKERS (10) 만큼 풀 생성. gating 없음.
      const promises = [];
      for (let i = 0; i < WORKERS; i++) {
        promises.push(this._workerLoop(i));
      }
      await Promise.all(promises);
    }

    async _workerLoop(workerId) {
      while (!this._abortFlag) {
        const task = this.tasks.shift();
        if (!task) {
          // 큐 비어도 _다른 워커가 task 처리 중_ 이면 대기 (chunked_init 결과 대기).
          if (this.activeWorkers === 0) break;
          await sleep(50);
          continue;
        }
        this.activeWorkers++;
        try {
          await this._processTask(task, workerId);
        } catch (e) {
          this.onError(e);
        } finally {
          this.activeWorkers--;
        }
      }
    }

    async _processTask(task, workerId) {
      if (task.type === 'single') {
        await this._uploadSingle(task.item, workerId);
      } else if (task.type === 'batch') {
        await this._uploadBatch(task.items, workerId);
      } else if (task.type === 'chunked_init') {
        await this._chunkedInit(task.item, workerId);
      } else if (task.type === 'chunked_part') {
        await this._chunkedPart(task, workerId);
      }
    }

    // ─── XHR 헬퍼 — fetch 와 달리 upload.onprogress 가 _실시간_ 발화 ──
    // 2026-05-24: fetch 는 multipart 업로드 진행률 콜백을 제공하지 않음 → 0/100% jump.
    //   사용자 피드백 ("진행률 막대가 안 움직임") 으로 xhr 회귀.
    // Phase 6-C10 Fix 3 (2026-05-24): AbortSignal listener cleanup (양쪽 자문 합의).
    //   `{ once: true }` 는 _abort 발화 시_ 만 자동 제거. 정상 완료 시 listener 가
    //   signal 객체에 그대로 남아 누적 → 500장 업로드 시 메모리 누적.
    //   cleanup() 에서 명시적 removeEventListener.
    _xhrUpload({ url, body, workerId, taskKey, totalBytes, onProgressBytes, signal }) {
      const self = this;
      return new Promise((resolve, reject) => {
        const xhr = new XMLHttpRequest();
        if (!this._activeXhrs) this._activeXhrs = new Set();
        this._activeXhrs.add(xhr);
        const onAbort = () => { try { xhr.abort(); } catch (_) {} };
        const cleanup = () => {
          this._activeXhrs.delete(xhr);
          // Phase 6-C10 Fix 3: 정상 완료/실패 시도 listener 정리
          if (signal) {
            try { signal.removeEventListener('abort', onAbort); } catch (_) {}
          }
        };

        // AbortController.signal 와 통합 — abort() 호출 시 xhr.abort()
        if (signal) {
          if (signal.aborted) { onAbort(); cleanup(); return reject(new Error('aborted')); }
          signal.addEventListener('abort', onAbort);
        }

        xhr.open('POST', url);
        // 진행률 — totalBytes 가 알려져 있으면 그대로, 아니면 e.total
        xhr.upload.onprogress = (e) => {
          if (!onProgressBytes) return;
          const total = totalBytes || (e.lengthComputable ? e.total : 0);
          const sent = e.loaded || 0;
          try { onProgressBytes({ workerId, taskKey, sent, total }); } catch (_) {}
        };
        xhr.onload = () => {
          cleanup();
          if (xhr.status >= 200 && xhr.status < 300) {
            let json = {};
            try { json = JSON.parse(xhr.responseText || '{}'); } catch (_) {}
            resolve({ ok: true, status: xhr.status, json });
          } else {
            resolve({ ok: false, status: xhr.status, json: null });
          }
        };
        xhr.onerror = () => { cleanup(); reject(new Error('xhr_error')); };
        xhr.onabort = () => { cleanup(); reject(new Error('aborted')); };
        xhr.send(body);
      });
    }

    // ─── single POST (< 50MB) ────────────────────────────────────────
    async _uploadSingle(item, workerId) {
      const { file, meta } = item;
      const taskKey = 'single:' + (meta.path || file.name);
      let formData;
      try {
        if (typeof this.singleFormBuilder === 'function') {
          formData = this.singleFormBuilder(file, meta);
        } else {
          // 기본 빌더 — files[] + subfolder
          formData = new FormData();
          formData.append('files', file, file.name);
          if (meta.subfolder) formData.append('subfolder', meta.subfolder);
        }
      } catch (e) {
        this.stats.failed++;
        this.onFileDone({ file, ok: false, error: e });
        return;
      }
      // 원본 파일 날짜 (2026-06-08) — 어떤 빌더를 쓰든 중앙에서 1개 부착.
      //   서버가 저장 후 mtime 을 되돌려 '오늘'/연속촬영 오인 버그 해결.
      try { formData.append('last_modified', String(file.lastModified || 0)); } catch (_) {}

      const total = file.size || 0;
      // 워커 활동 시각화 — 새 task 시작 알림 (slot 점유)
      try {
        this.onProgress({
          file, workerId, taskKey,
          sentBytes: 0, totalBytes: total, percent: 0,
          taskSent: 0, taskTotal: total,
          throughput: 0, mode: this.mode,
        });
      } catch (_) {}

      let attempt = 0;
      while (attempt <= RETRY_MAX) {
        if (this._abortFlag) {
          this.stats.failed++;
          this.onFileDone({ file, ok: false, error: new Error('aborted'), workerId });
          return;
        }
        const t0 = Date.now();
        try {
          const res = await this._xhrUpload({
            url: this.singleEndpoint,
            body: formData,
            workerId, taskKey,
            totalBytes: total,
            signal: this._abortController.signal,
            onProgressBytes: (info) => {
              // 실시간 진행 — file 전체 진행률 갱신
              this._fileBytes.set(file, info.sent);
              this.onProgress({
                file,
                workerId: info.workerId,
                taskKey: info.taskKey,
                sentBytes: info.sent,
                totalBytes: total,
                percent: total ? (info.sent / total * 100) : 0,
                taskSent: info.sent,
                taskTotal: info.total || total,
                throughput: 0,
                mode: this.mode,
              });
            },
          });
          const ms = Date.now() - t0;
          if (!res.ok) throw new Error('HTTP ' + res.status);
          // throughput 측정 — fileSize 기준
          this._recordThroughput(total, ms);
          // 진행률 = 100% (확정)
          this._fileBytes.set(file, total);
          this.onProgress({
            file, workerId, taskKey,
            sentBytes: total, totalBytes: total, percent: 100,
            taskSent: total, taskTotal: total,
            throughput: mbps(total, ms),
            mode: this.mode,
          });
          this.stats.success++;
          this.onFileDone({ file, ok: true, result: res.json, workerId, taskKey });
          return;
        } catch (e) {
          attempt++;
          if (attempt > RETRY_MAX || this._abortFlag) {
            this.stats.failed++;
            this.onFileDone({ file, ok: false, error: e, workerId, taskKey });
            return;
          }
          const wait = RETRY_BASE_MS * Math.pow(2, attempt - 1);
          await sleep(wait);
        }
      }
    }

    // ─── batch POST (작은 파일 N개 묶음 1 POST, Phase 6-B1) ─────────────
    //   옛 D2 직전 batch (BATCH_FILES=10, BATCH_MAX_BYTES=80MB) 패턴을
    //   UnifiedUploader 안에 흡수. 500장 5초 복원.
    //
    //   호출처는 batchFormBuilder(files[], metas[]) 콜백만 제공:
    //     batchFormBuilder: (files, metas) => FormData
    //
    //   onProgress 시뮬: 묶음 XHR 의 진척률을 _각 파일별로 균등 분배_ —
    //     호출처의 UI 콜백 (slot 진행률 등) 이 _개별 파일 기준_ 으로 작성됐어도
    //     기존과 동일하게 작동.
    //
    //   onFileDone: 묶음 응답 받으면 _각 파일별로 N번_ 콜백 (ok=true).
    //     실패 시 _각 파일별로_ failed.
    async _uploadBatch(items, workerId) {
      const files = items.map((it) => it.file);
      const metas = items.map((it) => it.meta || {});
      const taskKey = 'batch:' + files.length + ':' + (files[0] && files[0].name || '');

      // batchFormBuilder 호출 (호출처 책임)
      let formData;
      try {
        formData = this.batchFormBuilder(files, metas);
      } catch (e) {
        // 빌더 실패 → 모든 파일 fail
        for (const file of files) {
          this.stats.failed++;
          try { this.onFileDone({ file, ok: false, error: e, workerId, taskKey }); } catch (_) {}
        }
        return;
      }
      // 원본 파일 날짜 (2026-06-08) — files 와 _같은 순서_ 로 평행 부착(서버가 인덱스로 매칭).
      try { for (const f of files) formData.append('last_modified', String(f.lastModified || 0)); } catch (_) {}

      // 묶음 총 bytes
      let totalBytes = 0;
      for (const f of files) totalBytes += f.size || 0;

      // task 시작 — 워커 활동 시각화 (각 파일별 0%)
      for (let i = 0; i < files.length; i++) {
        try {
          this.onProgress({
            file: files[i], workerId, taskKey,
            sentBytes: 0, totalBytes: files[i].size || 0, percent: 0,
            taskSent: 0, taskTotal: totalBytes,
            throughput: 0, mode: this.mode,
          });
        } catch (_) {}
      }

      // 재시도 루프 (single 과 동일 패턴)
      let attempt = 0;
      while (attempt <= RETRY_MAX) {
        if (this._abortFlag) {
          for (const file of files) {
            this.stats.failed++;
            try { this.onFileDone({ file, ok: false, error: new Error('aborted'), workerId, taskKey }); } catch (_) {}
          }
          return;
        }
        const t0 = Date.now();
        try {
          const res = await this._xhrUpload({
            url: this.singleEndpoint,
            body: formData,
            workerId, taskKey,
            totalBytes,
            signal: this._abortController.signal,
            onProgressBytes: (info) => {
              // 묶음 sent → 각 파일별 균등 분배 (size 가중치)
              const ratio = totalBytes > 0 ? (info.sent / totalBytes) : 0;
              for (let i = 0; i < files.length; i++) {
                const fSize = files[i].size || 0;
                const fSent = Math.min(fSize, Math.round(fSize * ratio));
                this._fileBytes.set(files[i], fSent);
                try {
                  this.onProgress({
                    file: files[i],
                    workerId: info.workerId,
                    taskKey: info.taskKey,
                    sentBytes: fSent,
                    totalBytes: fSize,
                    percent: fSize ? (fSent / fSize * 100) : 0,
                    taskSent: info.sent,
                    taskTotal: info.total || totalBytes,
                    throughput: 0,
                    mode: this.mode,
                  });
                } catch (_) {}
              }
            },
          });
          const ms = Date.now() - t0;
          if (!res.ok) throw new Error('HTTP ' + res.status);
          this._recordThroughput(totalBytes, ms);
          // 모든 파일 100% + onFileDone (성공)
          const throughput = mbps(totalBytes, ms);
          for (let i = 0; i < files.length; i++) {
            const fSize = files[i].size || 0;
            this._fileBytes.set(files[i], fSize);
            try {
              this.onProgress({
                file: files[i], workerId, taskKey,
                sentBytes: fSize, totalBytes: fSize, percent: 100,
                taskSent: totalBytes, taskTotal: totalBytes,
                throughput: throughput,
                mode: this.mode,
              });
            } catch (_) {}
            this.stats.success++;
            try { this.onFileDone({ file: files[i], ok: true, result: res.json, workerId, taskKey }); } catch (_) {}
          }
          return;
        } catch (e) {
          attempt++;
          if (attempt > RETRY_MAX || this._abortFlag) {
            for (const file of files) {
              this.stats.failed++;
              try { this.onFileDone({ file, ok: false, error: e, workerId, taskKey }); } catch (_) {}
            }
            return;
          }
          const wait = RETRY_BASE_MS * Math.pow(2, attempt - 1);
          await sleep(wait);
        }
      }
    }

    // ─── chunked: init (50MB+) ───────────────────────────────────────
    async _chunkedInit(item, _workerId) {
      const { file, meta } = item;
      // Phase 6-C6 (2026-05-24): chunk_size 를 _시작 시점_ 에 _고정_ (CRITICAL).
      //   사용자 통찰 (정확): "chunk size 가 진행 중 8MB↔16MB 로 바뀌면 안되는건지?"
      //   → YES. mode 변경 시 this.chunkSize 가 갱신되면 _이미 진행 중 chunk task_ 의
      //   offset 계산이 어긋남 (offset = index * this.chunkSize) → server 의 _part_<idx>_
      //   사이즈와 client 가 보낸 데이터 사이즈가 다름 → concat 시 size mismatch.
      //   해결: 시작 시점 chunkSize 를 ctx 에 캐싱, _chunkedPart 가 ctx.chunkSize 사용.
      const initChunkSize = this.chunkSize;
      const total_chunks = Math.ceil((file.size || 0) / initChunkSize);
      const body = {
        kind: this.kind,
        subfolder: meta.subfolder || '',
        share_key: this.shareKey || undefined,
        share_password: this.sharePassword || undefined,
        from_send: this.fromSend,
        upload_session_id: this.uploadSessionId || '',
        files: [{
          // 폴더 보내기 = webkitRelativePath("폴더/파일") 를 파일명으로 → 서버가 하위폴더 복원.
          //   (2026-06-08: 청크 영상이 폴더 무시하고 받은파일함 root 에 저장되던 버그 수정)
          filename: file.webkitRelativePath || file.name,
          size: file.size,
          total_chunks,
          chunk_size: initChunkSize,
          last_modified: file.lastModified || 0,   // 원본 날짜 보존 (2026-06-08)
        }],
      };
      let json;
      try {
        const res = await fetch(this.chunkedStart, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(body),
          signal: this._abortController.signal,
          cache: 'no-store',
        });
        if (!res.ok) throw new Error('HTTP ' + res.status);
        json = await res.json();
        if (!json.ok) throw new Error(json.error || 'start_failed');
      } catch (e) {
        this.stats.failed++;
        this.onFileDone({ file, ok: false, error: e });
        return;
      }
      const sessionId = json.session_id;
      // 🔴 폴더 업로드 버그 fix (2026-06-10): start 에 보낸 filename 키와 _동일하게_ 조회.
      //   서버는 file_ids[보낸 filename] 으로 키잉하는데, 위(604행)에서 filename=webkitRelativePath
      //   로 보냄(2026-06-08 폴더 보존). 여기 lookup 은 file.name 그대로라 폴더 업로드 = undefined
      //   → no_session → 청크 0개 즉시 실패(대용량 영상 폴더 보내기 전멸). 키를 일치시킴.
      const fileId = json.file_ids[file.webkitRelativePath || file.name];
      if (!sessionId || !fileId) {
        this.stats.failed++;
        this.onFileDone({ file, ok: false, error: new Error('no_session') });
        return;
      }
      this._activeChunkedSession = sessionId;

      // chunk task 들 큐에 push
      // Phase 6-C5 (2026-05-24): completedChunks 단일 카운터 → success/failed 분리.
      //   이전 버그: 일부 chunk retry 실패 시에도 다른 chunk 들이 successChunks 만 셈 →
      //   totalChunks 도달 → finish 호출 → server 측 missing part 발견 → size mismatch.
      // Phase 6-C6 (2026-05-24): chunkSize 도 ctx 에 보관 (위 init 주석 참조).
      const ctx = {
        item, sessionId, fileId, totalChunks: total_chunks,
        chunkSize: initChunkSize,  // 시작 시점 고정 — mode 변경 시에도 불변
        successChunks: 0,
        failedChunks: 0,
        settled: false,
      };
      for (let i = 0; i < total_chunks; i++) {
        this.tasks.push({ type: 'chunked_part', ctx, index: i });
      }
    }

    // ─── chunked: 단일 part 전송 ─────────────────────────────────────
    async _chunkedPart(task, workerId) {
      const { ctx, index } = task;
      const { item, sessionId, fileId } = ctx;
      const { file } = item;
      // Phase 6-C6: this.chunkSize (mode 따라 가변) 대신 _ctx.chunkSize_ (시작 시점 고정).
      //   진행 중 mode 변경 시에도 offset 계산이 어긋나지 않음.
      const fileChunkSize = ctx.chunkSize || this.chunkSize;
      const offset = index * fileChunkSize;
      const end = Math.min(offset + fileChunkSize, file.size);
      const blob = file.slice(offset, end);
      const total = file.size || 0;
      const taskKey = 'chunk:' + fileId + ':' + index;
      const chunkSize = blob.size;

      // 워커 활동 시각화 — 새 chunk task 시작 (slot 점유 / 갱신)
      try {
        const baseSent = this._fileBytes.get(file) || 0;
        this.onProgress({
          file, workerId, taskKey,
          sentBytes: baseSent,
          totalBytes: total,
          percent: total ? (baseSent / total * 100) : 0,
          taskSent: 0,
          taskTotal: chunkSize,
          throughput: 0,
          mode: this.mode,
        });
      } catch (_) {}

      let attempt = 0;
      let lastErr = null;
      let success = false;
      while (attempt <= RETRY_MAX) {
        if (this._abortFlag) {
          lastErr = new Error('aborted');
          break;
        }
        const fd = new FormData();
        fd.append('session_id', sessionId);
        fd.append('file_id', fileId);
        fd.append('chunk_index', String(index));
        fd.append('data', blob);

        const t0 = Date.now();
        try {
          const res = await this._xhrUpload({
            url: this.chunkedChunk,
            body: fd,
            workerId, taskKey,
            totalBytes: chunkSize,
            signal: this._abortController.signal,
            onProgressBytes: (info) => {
              const baseSent = (this._fileBytes.get(file) || 0);
              const visible = Math.min(total, baseSent + info.sent);
              this.onProgress({
                file,
                workerId: info.workerId,
                taskKey: info.taskKey,
                sentBytes: visible,
                totalBytes: total,
                percent: total ? (visible / total * 100) : 0,
                taskSent: info.sent,
                taskTotal: info.total || chunkSize,
                throughput: 0,
                mode: this.mode,
              });
            },
          });
          const ms = Date.now() - t0;
          if (!res.ok) throw new Error('HTTP ' + res.status);
          const json = res.json || {};
          if (!json.ok) throw new Error(json.error || 'chunk_failed');

          // throughput 측정 → adaptive 모드 결정
          this._recordThroughput(chunkSize, ms);

          // 진행률 — 이 chunk 완료 누적
          const sent = (this._fileBytes.get(file) || 0) + chunkSize;
          this._fileBytes.set(file, sent);
          this.onProgress({
            file, workerId, taskKey,
            sentBytes: sent,
            totalBytes: total,
            percent: total ? (sent / total * 100) : 0,
            taskSent: chunkSize,
            taskTotal: chunkSize,
            throughput: mbps(chunkSize, ms),
            mode: this.mode,
          });
          success = true;
          break;
        } catch (e) {
          lastErr = e;
          attempt++;
          if (attempt > RETRY_MAX || this._abortFlag) break;
          const wait = RETRY_BASE_MS * Math.pow(2, attempt - 1);
          await sleep(wait);
        }
      }

      // ─── settle 처리: success / failed 카운터 갱신, 모든 chunk 마무리 시 file 결과 1회 발화 ───
      if (success) {
        ctx.successChunks++;
      } else {
        ctx.failedChunks++;
      }
      const done = ctx.successChunks + ctx.failedChunks >= ctx.totalChunks;
      if (done && !ctx.settled) {
        ctx.settled = true;
        if (ctx.failedChunks > 0) {
          // 부분 실패 — _절대_ finish 호출하지 않음 (size mismatch 방지).
          // server 측 임시 chunk 정리: cancel best-effort.
          fetch(this.chunkedCancel, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ session_id: ctx.sessionId }),
          }).catch(() => {});
          this.stats.failed++;
          this.onFileDone({
            file, ok: false,
            error: lastErr || new Error('chunk_retry_exhausted'),
            workerId, taskKey,
            failedChunks: ctx.failedChunks,
            totalChunks: ctx.totalChunks,
          });
        } else {
          // 전체 chunk 성공 → finish 호출
          await this._chunkedFinish(ctx, workerId);
        }
      }
    }

    async _chunkedFinish(ctx, workerId) {
      const { item, sessionId, fileId } = ctx;
      const { file, meta } = item;
      // Phase 6-C12: 마무리 단계 진입 알림 — UI 가 "마무리 중" 표시 가능.
      //   server 가 N MB chunk 들을 concat 하는 데 1.3GB=~5초, 10GB=~30초 소요.
      try { console.log('[UnifiedUploader] _chunkedFinish START', { sessionId, fileId, file: file.name }); } catch (_) {}
      try {
        this.onFileFinalizing({ file, workerId });
      } catch (_) {}

      // Phase 6-C17 (2026-05-24): _chunkedFinish stuck 방지 _60초 timeout_.
      //   기존: fetch 가 영원히 pending 가능 (server 응답 누락 / 모바일 백그라운드 timeout 등)
      //   → onFileDone 안 발화 → onComplete 안 발화 → _showDoneReport(false) 안 호출
      //   → 완료 화면 영원히 안 뜸.
      //   해결: 60초 timeout. 응답 안 오면 _abort → catch_ 로 흘러 onFileDone(ok=false)
      //   → onComplete _확실히_ 호출 → 사용자 에러 화면 봄 (stuck 보다 나음).
      const finishCtrl = new AbortController();
      const timeoutId = setTimeout(() => {
        try { console.warn('[UnifiedUploader] _chunkedFinish TIMEOUT (60s)'); } catch (_) {}
        try { finishCtrl.abort(); } catch (_) {}
      }, 60000);
      // 사용자 abort 도 함께 전파
      const userAbort = () => { try { finishCtrl.abort(); } catch (_) {} };
      if (this._abortController.signal) {
        if (this._abortController.signal.aborted) userAbort();
        else this._abortController.signal.addEventListener('abort', userAbort, { once: true });
      }

      try {
        try { console.log('[UnifiedUploader] _chunkedFinish fetch start'); } catch (_) {}
        const res = await fetch(this.chunkedFinish, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({
            session_id: sessionId,
            file_id: fileId,
            subfolder: meta.subfolder || '',
          }),
          signal: finishCtrl.signal,
          cache: 'no-store',
        });
        clearTimeout(timeoutId);
        try { console.log('[UnifiedUploader] _chunkedFinish fetch ok', { status: res.status }); } catch (_) {}
        if (!res.ok) throw new Error('HTTP ' + res.status);
        const json = await res.json();
        try { console.log('[UnifiedUploader] _chunkedFinish json', json); } catch (_) {}
        if (!json.ok) throw new Error(json.error || 'finish_failed');

        this.stats.success++;
        this.onFileDone({ file, ok: true, result: json, workerId });
        try { console.log('[UnifiedUploader] _chunkedFinish onFileDone OK'); } catch (_) {}
      } catch (e) {
        clearTimeout(timeoutId);
        try { console.warn('[UnifiedUploader] _chunkedFinish error', e); } catch (_) {}
        this.stats.failed++;
        this.onFileDone({ file, ok: false, error: e, workerId });
      }
    }
  }

  // ─── 글로벌 노출 ────────────────────────────────────────────────────
  global.UnifiedUploader = UnifiedUploader;
  global.UnifiedUploaderConsts = {
    THRESHOLD_CHUNKED,
    CHUNK_SIZE,
    WORKERS,
    BATCH_FILES_MAX,
    BATCH_BYTES_MAX,
    RETRY_MAX,
    RETRY_BASE_MS,
  };
})(typeof window !== 'undefined' ? window : globalThis);
