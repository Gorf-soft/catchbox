// app-v4-share.js — 공유 관리 모듈 (2026-05-08 신설)
// view-share 패널이 활성화될 때 /api/v5/share/links 를 불러와서 목록·통계를 갱신.
// 정지/재개 (toggle), 삭제 (remove), 설정 변경(아직 placeholder) 액션을 제공.
//
// 사용:
//   - view-share 진입 시 V4.Share.activate() 가 자동 호출 (app-v4-core.js switchView 훅)
//   - 새로고침/+추가 버튼은 inline onclick 으로 V4.Share.refresh() 호출
(function () {
  'use strict';
  const W = window;
  W.V4 = W.V4 || {};

  // 2026-05-13: V5 endpoint 로 통일.
  //   기존엔 LIST 만 V5 이고 TOGGLE/REMOVE 는 V4 legacy 였는데, V5 link 의 key 를
  //   V4 store 에서 찾으니 항상 not_found → "삭제 실패: 삭제 실패" 토스트가 발생했음.
  //   V5 store 는 key 만 매칭 → 폴더 unmount 후 orphan link 도 안전하게 삭제 가능.
  const API_LIST   = '/api/v5/share/links';
  const API_UPDATE = '/api/v5/share/links/update';   // toggle 도 update 로 위임
  const API_REMOVE = '/api/v5/share/links/remove';

  let _state = {
    loaded: false,
    loading: false,
    links: [],
    user_token: null,
    // 2026-05-13 (UX POLISH v1.0): 필터 상태 — all / active / paused / expired
    filter: 'all',
    // Phase 5-R13 (2026-05-23): 다중 선택용 key set
    selected: new Set(),
    // Phase 5-R20 (2026-05-23): 마스터 스위치 상태 — false 면 모든 카드 = "외부 차단" 회색
    masterEnabled: true,
  };

  function _esc(s) {
    return String(s == null ? '' : s)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function _formatExpiry(ts) {
    if (!ts) return '무제한';
    try {
      const d = new Date(ts * 1000);
      const now = Date.now();
      const diff = d.getTime() - now;
      if (diff < 0) return '만료됨';
      const days = Math.floor(diff / (1000 * 60 * 60 * 24));
      if (days >= 1) return `D-${days}`;
      const hours = Math.floor(diff / (1000 * 60 * 60));
      if (hours >= 1) return `${hours}시간 후`;
      return '곧 만료';
    } catch (e) { return '–'; }
  }

  // Phase 6-D9-i (2026-05-25): 공유 기간 select 매칭용.
  //   link.expires_at (Unix ts) → 남은 일수에 _가까운_ 옵션 값 (1/7/30/90) 반환.
  //   없거나 만료됐으면 null.
  function _matchExpiresDays(ts) {
    if (!ts) return null;
    const remainSec = ts - Math.floor(Date.now() / 1000);
    if (remainSec <= 0) return null;
    const remainDays = remainSec / 86400;
    // 가장 가까운 옵션 선택 (올림에 가까운 _최소 만족_ 옵션)
    if (remainDays <= 1.5)  return 1;
    if (remainDays <= 18)   return 7;   // 7~30 사이는 7
    if (remainDays <= 60)   return 30;
    return 90;
  }

  function _statusOf(link) {
    // Phase 5-R20 (2026-05-23): 마스터 OFF (external_share_enabled=false) 면 모든 카드 = blocked.
    //   사용자 오해 "OFF 했는데 카드는 활성?" 방지.
    if (_state.masterEnabled === false) return 'blocked';
    if (!link.allow_download && !link.allow_upload) return 'paused';
    if (link.expires_at && link.expires_at * 1000 < Date.now()) return 'expired';
    if (link.max_access_count && link.current_access_count >= link.max_access_count) return 'exhausted';
    return 'active';
  }

  // 2026-05-15: 카톡으로 보내기 QR 툴팁 — sp5-qr-tooltip 의 동일 마크업·CSS 재사용.
  //   공유 관리 카드에는 sp5 처럼 .sp5-qr-wrap 같은 positioning 컨테이너가 없으므로,
  //   <body> 에 한 번 lazy-create 한 뒤 클릭한 버튼의 좌표 기준으로 띄운다.
  let _qrTipEl = null;
  function _ensureQrTooltip() {
    if (_qrTipEl) return _qrTipEl;
    const el = document.createElement('div');
    // sp5-qr-tooltip 클래스 재사용 → 폰트/색/스텝 리스트 모두 동일.
    // position:absolute 는 그대로지만, 이 인스턴스는 body 직속 → top/left 를 JS 로 지정.
    el.className = 'sp5-qr-tooltip';
    el.id = 'share-mgmt-qr-tooltip';
    el.style.right = 'auto';  // sp5 에선 right:0 — 여기선 left 기반 좌표 사용
    el.innerHTML = `
      <div class="sp5-qr-tooltip-title">📲 모바일 캐치박스로 전달됨</div>
      <img class="sp5-qr-tooltip-img" src="/api/mobile/qr-image"
           alt="모바일 캐치박스 QR" loading="lazy">
      <ol class="sp5-qr-tooltip-steps">
        <li>QR 스캔 → 폰의 <b>캐치박스 채팅</b> 열림</li>
        <li>이미 전달된 주소를 <b>길게 누르기</b></li>
        <li><b>공유</b> 누르고 → <b>카톡 선택</b></li>
      </ol>
      <div class="sp5-qr-tooltip-foot">주소를 복사해서 직접 전달도 OK</div>
    `;
    // 자기 클릭은 무시 (이미지 보려는 의도)
    el.addEventListener('click', function(e) { e.stopPropagation(); });
    document.body.appendChild(el);
    _qrTipEl = el;

    // 외부 클릭으로 닫기 (한 번만 바인딩)
    document.addEventListener('click', function(e) {
      if (!_qrTipEl || !_qrTipEl.classList.contains('show')) return;
      // 트리거 버튼 자체 클릭은 별도 토글 로직이 처리
      if (_qrTipAnchor && (e.target === _qrTipAnchor || _qrTipAnchor.contains(e.target))) return;
      if (e.target === _qrTipEl || _qrTipEl.contains(e.target)) return;
      _hideQrTooltip();
    });
    // ESC 로 닫기
    document.addEventListener('keydown', function(e) {
      if (e.key === 'Escape' && _qrTipEl && _qrTipEl.classList.contains('show')) {
        _hideQrTooltip();
      }
    });
    return el;
  }
  let _qrTipAnchor = null;
  function _showQrTooltip(btn) {
    const el = _ensureQrTooltip();
    _qrTipAnchor = btn;
    // QR 이미지 cache-bust 가볍게 — IP 가 바뀌었을 수 있으니 매번 새로 불러옴
    const img = el.querySelector('.sp5-qr-tooltip-img');
    if (img) {
      const baseSrc = '/api/mobile/qr-image';
      img.src = baseSrc + '?t=' + Date.now();
    }
    // 위치 계산 — 버튼 아래, 화면 우측 끝에서 12px 여유
    const r = btn.getBoundingClientRect();
    const tipWidth = 240;     // CSS .sp5-qr-tooltip width
    const margin = 12;
    let left = r.right - tipWidth + window.scrollX;
    if (left < margin) left = margin;
    if (left + tipWidth > window.innerWidth - margin) {
      left = window.innerWidth - tipWidth - margin;
    }
    const top = r.bottom + 10 + window.scrollY;
    el.style.left = left + 'px';
    el.style.top = top + 'px';
    el.classList.add('show');
    // 화살표 위치를 버튼 가운데로 조정 (CSS 의 right:18px 고정값을 override)
    // ::before 는 직접 못 만지므로 CSS var 로 — 간단히 그냥 두자 (기본 위치도 자연스러움)
  }
  function _hideQrTooltip() {
    if (_qrTipEl) _qrTipEl.classList.remove('show');
    _qrTipAnchor = null;
  }

  function _renderEmpty() {
    const list = document.getElementById('share-mgmt-list');
    const empty = document.getElementById('share-mgmt-empty');
    const loading = document.getElementById('share-mgmt-loading');
    if (loading) loading.style.display = 'none';
    if (empty) empty.style.display = 'flex';
    // 기존 카드들 제거
    if (list) {
      list.querySelectorAll('.share-card').forEach(el => el.remove());
    }
  }

  function _renderLoading() {
    const empty = document.getElementById('share-mgmt-empty');
    const loading = document.getElementById('share-mgmt-loading');
    if (empty) empty.style.display = 'none';
    if (loading) loading.style.display = 'flex';
  }

  // 2026-05-15 (UX POLISH v1.1): 폴더명만 표시. "사진 받는 링크" suffix 폐기.
  //   1순위 share.name (사용자가 명시 지정) → 없으면
  //   2순위 folderName (그대로). 중복 시 생성일 오름차순으로 " 2", " 3" 접미.
  function _buildCardTitles(links) {
    const baseCount = {};
    const ordered = (links || []).slice().sort((a, b) => {
      const ta = a.created_at || 0;
      const tb = b.created_at || 0;
      return ta - tb;
    });
    const titles = {};  // key → title
    ordered.forEach(l => {
      if (l.name) {
        titles[l.key] = l.name;
        return;
      }
      const base = l.label || l.rel || l.scope || '(이름 없음)';
      const seq = (baseCount[base] || 0) + 1;
      baseCount[base] = seq;
      titles[l.key] = seq === 1 ? base : `${base} ${seq}`;
    });
    return titles;
  }

  function _formatCreatedAt(ts) {
    if (!ts) return '';
    try {
      const d = new Date(ts * 1000);
      const y = d.getFullYear();
      const m = String(d.getMonth() + 1).padStart(2, '0');
      const day = String(d.getDate()).padStart(2, '0');
      return `${y}.${m}.${day} 생성`;
    } catch (e) { return ''; }
  }

  function _renderList(links) {
    const list = document.getElementById('share-mgmt-list');
    const empty = document.getElementById('share-mgmt-empty');
    const loading = document.getElementById('share-mgmt-loading');
    if (loading) loading.style.display = 'none';
    if (empty) empty.style.display = 'none';
    if (!list) return;

    // 기존 카드 제거 후 다시 렌더
    list.querySelectorAll('.share-card').forEach(el => el.remove());

    if (!links || links.length === 0) {
      _renderEmpty();
      return;
    }

    // 필터 적용
    const visible = links.filter(l => {
      if (_state.filter === 'all') return true;
      return _statusOf(l) === _state.filter;
    });

    if (visible.length === 0) {
      // 전체 0 은 아니지만 현재 필터에 해당 없음 — 빈 메시지
      const card = document.createElement('div');
      card.className = 'share-mgmt-empty';
      card.style.display = 'flex';
      const labelMap = { active: '활성', paused: '정지', expired: '만료' };
      const label = labelMap[_state.filter] || '';
      card.innerHTML = `
        <div class="share-empty-title">'${label}' 상태인 링크가 없어요</div>
        <div class="share-empty-sub">다른 탭을 눌러보세요.</div>
      `;
      list.appendChild(card);
      return;
    }

    const titles = _buildCardTitles(links);

    visible.forEach(link => {
      const status = _statusOf(link);
      const statusLabel = {
        active: '활성',
        paused: '정지',
        expired: '만료',
        exhausted: '횟수 초과',
        blocked: '차단',
      }[status] || status;
      const url = link.url || '';
      const title = titles[link.key] || link.label || '폴더';

      // 메타 정보 (확장 시 표시) — Phase 6-D9-f (2026-05-25): 라벨 일괄 통일
      const metaItems = [];
      metaItems.push(link.allow_upload ? '📤 업로드 허용' : '📥 내려받기만');
      if (link.password) metaItems.push('🔒 암호 설정');
      metaItems.push(`⏱ ${_formatExpiry(link.expires_at)}`);
      const accessLabel = link.max_access_count
        ? `🔢 ${link.current_access_count || 0}/${link.max_access_count}회`
        : `🔢 ${link.current_access_count || 0}회`;
      metaItems.push(accessLabel);
      if (link.require_otp) metaItems.push('🔔 접속 요청 승인');
      const createdLabel = _formatCreatedAt(link.created_at);
      if (createdLabel) metaItems.push(createdLabel);

      // 액션 버튼 — 상태별
      const isPaused = (status === 'paused');
      const isExpired = (status === 'expired' || status === 'exhausted');
      const copyDisabled = isExpired ? 'disabled' : '';
      const toggleLabel = isPaused ? '▶ 다시 열기' : '⏸ 정지';
      const isChecked = _state.selected.has(link.key);

      const card = document.createElement('div');
      card.className = 'share-card share-card-' + status + (isChecked ? ' is-selected' : '');
      card.dataset.key = link.key || '';
      // Phase 5-R13 (2026-05-23): 한 줄 헤더 + 클릭/▼ 시 펼침. 체크박스 = 다중 선택.
      // Phase 5-R13b (2026-05-23): 카톡 버튼 제거 (채팅 메시지로 결과 받음).
      // 옵션 = inline 폼 토글 (옛 메인 SharePopupV5 의존 X).
      card.innerHTML = `
        <div class="share-card-head" data-act="expand">
          <input type="checkbox" class="share-card-check" data-act="select" ${isChecked ? 'checked' : ''}>
          <span class="share-card-status share-status-${status}">${_esc(statusLabel)}</span>
          <span class="share-card-name">📁 ${_esc(title)}</span>
          <span class="share-card-caret">▾</span>
        </div>
        <div class="share-card-body">
          <button type="button" class="share-card-url" title="${_esc(url)}" data-act="open-url"><code>${_esc(url)}</code></button>
          <div class="share-card-actions">
            <button class="share-card-btn" data-act="copy" ${copyDisabled}>📋 복사</button>
            <button class="share-card-btn" data-act="folder" title="파일 위치 열기">📂 폴더</button>
            <button class="share-card-btn" data-act="settings">⚙ 옵션</button>
            <button class="share-card-btn" data-act="toggle">${toggleLabel}</button>
            <button class="share-card-btn danger" data-act="remove">🗑 삭제</button>
          </div>
          <div class="share-card-meta">
            ${metaItems.map(m => `<span class="share-meta-item">${_esc(m)}</span>`).join('')}
          </div>
          <div class="share-card-opts" data-key="${_esc(link.key || '')}" style="display:none">
            <div class="share-opt-row">
              <span class="share-opt-label">🔒 암호 설정</span>
              <input type="checkbox" class="share-opt-tog" data-opt="pw-toggle" ${link.password ? 'checked' : ''}>
            </div>
            <div class="share-opt-row" data-opt-row="pw" style="${link.password ? '' : 'display:none'}">
              <span class="share-opt-label">4–8자 영문/숫자</span>
              <input type="text" class="share-opt-pw" data-opt="pw" maxlength="8" value="${_esc(link.password || '')}" placeholder="a1b2c3" autocomplete="off">
            </div>
            <div class="share-opt-row">
              <span class="share-opt-label">📤 업로드 허용</span>
              <input type="checkbox" class="share-opt-tog" data-opt="upload" ${link.allow_upload ? 'checked' : ''}>
            </div>
            <div class="share-opt-row">
              <span class="share-opt-label">⏱ 공유 기간 제한</span>
              <select class="share-opt-sel" data-opt="expires">
                <option value="">미설정</option>
                <option value="1"${_matchExpiresDays(link.expires_at) === 1 ? ' selected' : ''}>1일</option>
                <option value="7"${_matchExpiresDays(link.expires_at) === 7 ? ' selected' : ''}>7일</option>
                <option value="30"${_matchExpiresDays(link.expires_at) === 30 ? ' selected' : ''}>30일</option>
                <option value="90"${_matchExpiresDays(link.expires_at) === 90 ? ' selected' : ''}>90일</option>
              </select>
            </div>
            <div class="share-opt-row">
              <span class="share-opt-label">🔢 접근 횟수 제한</span>
              <select class="share-opt-sel" data-opt="max">
                <option value="">미설정</option>
                <option value="10"${link.max_access_count === 10 ? ' selected' : ''}>10회</option>
                <option value="50"${link.max_access_count === 50 ? ' selected' : ''}>50회</option>
                <option value="100"${link.max_access_count === 100 ? ' selected' : ''}>100회</option>
              </select>
            </div>
            <div class="share-opt-row">
              <span class="share-opt-label">🔔 접속 요청 승인</span>
              <input type="checkbox" class="share-opt-tog" data-opt="knock" ${link.require_otp ? 'checked' : ''}>
            </div>
          </div>
        </div>
      `;
      list.appendChild(card);
    });

    // 이벤트 위임
    list.querySelectorAll('.share-card').forEach(card => {
      // 헤더 클릭 — 펼침 토글 (단, 체크박스 / 액션 버튼 클릭은 제외)
      const head = card.querySelector('.share-card-head');
      if (head) head.addEventListener('click', _onCardHeadClick);
      // 액션 버튼들
      card.querySelectorAll('.share-card-btn').forEach(btn => {
        btn.addEventListener('click', _onCardAction);
      });
      // 체크박스
      const check = card.querySelector('.share-card-check');
      if (check) check.addEventListener('change', _onCardCheckChange);
      // Phase 5-R13c/d: URL 박스 (이제 <button>) 클릭 → 브라우저 열기.
      //   <button class="share-card-btn"> 와 클래스가 다르므로 위 forEach 에는 안 잡힘 — 별도 binding.
      const urlEl = card.querySelector('button.share-card-url[data-act="open-url"]');
      if (urlEl) urlEl.addEventListener('click', _onCardAction);
      // Phase 5-R13b: inline 옵션 폼 이벤트 (실시간 update)
      const optsEl = card.querySelector('.share-card-opts');
      if (optsEl) {
        const key = optsEl.dataset.key || card.dataset.key;
        const $pwT = optsEl.querySelector('[data-opt="pw-toggle"]');
        const $pwR = optsEl.querySelector('[data-opt-row="pw"]');
        const $pw  = optsEl.querySelector('[data-opt="pw"]');
        const $up  = optsEl.querySelector('[data-opt="upload"]');
        const $exp = optsEl.querySelector('[data-opt="expires"]');
        const $max = optsEl.querySelector('[data-opt="max"]');
        const $kn  = optsEl.querySelector('[data-opt="knock"]');
        if ($pwT) $pwT.addEventListener('change', () => {
          if ($pwT.checked) {
            if ($pwR) $pwR.style.display = '';
            if ($pw) $pw.focus();
          } else {
            if ($pwR) $pwR.style.display = 'none';
            if ($pw) { $pw.value = ''; $pw.classList.remove('invalid'); }
            _updateLinkOpt(key, { password: null }, '🔓 암호 해제');
          }
        });
        if ($pw) {
          let _t = null;
          $pw.addEventListener('input', () => {
            clearTimeout(_t);
            _t = setTimeout(() => {
              const v = ($pw.value || '').trim();
              if (!v) return;
              if (!/^[A-Za-z0-9]{4,8}$/.test(v)) {
                $pw.classList.add('invalid');
                return;
              }
              $pw.classList.remove('invalid');
              _updateLinkOpt(key, { password: v }, '🔒 암호 적용');
            }, 400);
          });
        }
        if ($up) $up.addEventListener('change', () => {
          _updateLinkOpt(key, { allow_upload: $up.checked },
            $up.checked ? '📤 업로드 허용' : '📥 업로드 차단');
        });
        if ($exp) $exp.addEventListener('change', () => {
          const days = parseInt($exp.value, 10);
          const expiresAt = days > 0 ? Math.floor(Date.now()/1000) + days * 86400 : null;
          _updateLinkOpt(key, { expires_at: expiresAt },
            days > 0 ? `⏱ ${days}일 후 만료` : '⏱ 기간 제한 해제');
        });
        if ($max) $max.addEventListener('change', () => {
          const n = parseInt($max.value, 10);
          _updateLinkOpt(key, { max_access_count: n > 0 ? n : null },
            n > 0 ? `🔢 ${n}회 제한` : '🔢 횟수 제한 해제');
        });
        if ($kn) $kn.addEventListener('change', () => {
          _updateLinkOpt(key, { require_otp: $kn.checked },
            $kn.checked ? '🔔 접속 요청 승인 ON' : '🔕 접속 요청 승인 OFF');
        });
      }
    });

    _renderBulkBar();
  }

  // Phase 5-R13b: 옵션 1개 update — 토스트만 표시 (refresh 안 함, link 객체에 in-place 반영)
  async function _updateLinkOpt(key, patch, toastMsg) {
    if (!key) return;
    try {
      const r = await fetch(API_UPDATE, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ key, ...patch }),
      });
      const j = await r.json();
      if (!j.ok) throw new Error(j.error || 'update 실패');
      // _state.links 안에 in-place 반영 (re-render 없이 다음 펼침에서 정확한 값)
      const link = _state.links.find(l => l.key === key);
      if (link && j.link) Object.assign(link, j.link);
      if (W.showToast && toastMsg) W.showToast(toastMsg);
    } catch (e) {
      console.warn('[V4.Share] option update failed', e);
      if (W.showToast) W.showToast('변경 실패 — 잠시 후 다시 시도해 주세요');
    }
  }

  // Phase 5-R13 (2026-05-23): 헤더 클릭 핸들러 — 펼침 토글 + 체크박스 클릭 격리
  function _onCardHeadClick(ev) {
    // 체크박스 본인이 클릭됐으면 펼침 X — change 핸들러가 별도로 처리
    if (ev.target.classList.contains('share-card-check')) return;
    const card = ev.currentTarget.closest('.share-card');
    if (!card) return;
    card.classList.toggle('is-expanded');
  }

  // Phase 5-R13: 체크박스 변경 — 다중 선택 set 갱신 + bulk-bar 표시
  function _onCardCheckChange(ev) {
    const card = ev.currentTarget.closest('.share-card');
    if (!card) return;
    const key = card.dataset.key;
    if (!key) return;
    if (ev.currentTarget.checked) {
      _state.selected.add(key);
      card.classList.add('is-selected');
    } else {
      _state.selected.delete(key);
      card.classList.remove('is-selected');
    }
    _renderBulkBar();
  }

  // Phase 5-R13: bulk-bar 표시/숨김 + 카운트 + 활성/정지 버튼 동적
  function _renderBulkBar() {
    const bar = document.getElementById('share-bulk-bar');
    const cnt = document.getElementById('share-bulk-count');
    if (!bar || !cnt) return;
    const n = _state.selected.size;
    if (n === 0) {
      bar.classList.remove('show');
      return;
    }
    bar.classList.add('show');
    cnt.textContent = `${n}개 선택`;

    // 일괄 정지/활성 버튼 — 선택 카드들의 상태 보고 표시 분기
    const links = (_state.links || []).filter(l => _state.selected.has(l.key));
    const hasActive = links.some(l => _statusOf(l) === 'active');
    const hasPaused = links.some(l => _statusOf(l) === 'paused');
    const $pause = document.getElementById('share-bulk-pause');
    const $resume = document.getElementById('share-bulk-resume');
    if ($pause) $pause.style.display = hasActive ? '' : 'none';
    if ($resume) $resume.style.display = hasPaused ? '' : 'none';
  }

  function _renderStats(links) {
    const counts = { all: 0, active: 0, paused: 0, expired: 0 };
    (links || []).forEach(l => {
      counts.all += 1;
      const s = _statusOf(l);
      if (s === 'active') counts.active += 1;
      else if (s === 'paused') counts.paused += 1;
      else if (s === 'expired' || s === 'exhausted') counts.expired += 1;
    });
    const setNum = (id, v) => {
      const el = document.getElementById(id);
      if (el) el.textContent = String(v);
    };
    setNum('share-count-all', counts.all);
    setNum('share-count-active', counts.active);
    setNum('share-count-paused', counts.paused);
    setNum('share-count-expired', counts.expired);

    // 필터 칩 활성 상태 갱신
    const chips = document.querySelectorAll('#share-filter-chips .share-chip');
    chips.forEach(c => {
      const f = c.dataset.filter;
      c.classList.toggle('is-active', f === _state.filter);
    });
  }

  // 필터 칩 클릭
  function _onChipClick(ev) {
    const f = ev.currentTarget.dataset.filter || 'all';

    // Phase 5-R23 (2026-05-24): [전체 N] 칩 클릭 = _토글_ 전체 셀렉트.
    //   한 번 누르면 모든 카드 체크 → bulk-bar 표시 (일괄 정지/삭제 가능).
    //   같은 상태에서 다시 누르면 전체 해제.
    //   사용자 의도: "한 번에 일괄 작업 빠르게".
    if (f === 'all') {
      const allKeys = (_state.links || []).map(l => l.key);
      const allSelected = allKeys.length > 0 &&
                          allKeys.every(k => _state.selected.has(k));
      if (allSelected) {
        _state.selected.clear();
      } else {
        _state.selected = new Set(allKeys);
      }
      _state.filter = f;
      _renderStats(_state.links);
      _renderList(_state.links);
      _renderBulkBar();
      return;
    }

    _state.filter = f;
    _renderStats(_state.links);
    _renderList(_state.links);
  }

  async function _onCardAction(ev) {
    const btn = ev.currentTarget;
    const card = btn.closest('.share-card');
    if (!card) return;
    const key = card.dataset.key;
    const act = btn.dataset.act;
    if (!key) return;

    if (act === 'open-url') {
      // Phase 5-R13c (2026-05-23): URL 클릭 → OS 기본 브라우저로 열기 (pywebview 안에서 X)
      const url = card.querySelector('.share-card-url code')?.textContent || '';
      if (!url) return;
      try {
        await fetch('/api/open-url', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ url }),
        });
      } catch (e) {
        console.warn('[V4.Share] open-url failed', e);
      }
      return;
    }
    if (act === 'folder') {
      // Phase 5-R13c (2026-05-23): 공유 폴더를 탐색기로 열기
      try {
        const r = await fetch('/api/v5/share/links/open-folder', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ key }),
        });
        const j = await r.json();
        if (!j.ok) {
          if (W.showToast) W.showToast(j.message || '폴더를 열 수 없어요');
        }
      } catch (e) {
        console.warn('[V4.Share] open-folder failed', e);
        if (W.showToast) W.showToast('폴더 열기 실패');
      }
      return;
    }
    if (act === 'copy') {
      // 만료된 링크는 복사 버튼이 disabled 상태 — 버튼 onclick 자체가 안 옴
      const url = card.querySelector('.share-card-url code')?.textContent || '';
      try {
        await navigator.clipboard.writeText(url);
        if (W.showToast) W.showToast('🔗 링크를 복사했어요');
      } catch (e) {
        console.error('[V4.Share] copy failed:', e);
        if (W.showToast) W.showToast('링크를 복사하지 못했어요. 잠시 후 다시 시도해 주세요.');
      }
      return;
    }
    if (act === 'kakao') {
      // 2026-05-15: 카톡으로 보내기 — sp5 popup (app-v4-box.js:1043~) 과 동일 로직 + QR 툴팁 표시.
      //   1) /api/v5/share/links/republish → 모바일 캐치박스 채팅에 링크 카드 한 번 더 push.
      //   2) 버튼 옆에 QR 툴팁 띄움 → 폰으로 즉시 스캔해 카톡 공유 가능.
      //   ★ sp5-qr-tooltip 과 동일한 CSS 클래스 재사용 — 모양 100% 일치.
      // 같은 버튼 두 번째 클릭 → 토글 닫기 (sp5 의 qrTip.classList.toggle 동작과 동일).
      const tipOpen = _qrTipEl && _qrTipEl.classList.contains('show') && _qrTipAnchor === btn;
      if (tipOpen) { _hideQrTooltip(); return; }
      try {
        const r = await fetch('/api/v5/share/links/republish', {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ key: key }),
        });
        if (!r.ok) throw new Error('HTTP ' + r.status);
        if (W.showToast) W.showToast('📲 모바일 캐치박스로 링크를 전달했어요');
        _showQrTooltip(btn);
      } catch (e) {
        console.error('[V4.Share] kakao push failed:', e);
        if (W.showToast) W.showToast('전달에 실패했어요. 모바일이 연결돼 있는지 확인해 주세요.');
      }
      return;
    }
    if (act === 'settings') {
      // Phase 5-R13b (2026-05-23): inline 옵션 폼 토글 (옛 SharePopupV5 + 옛 메인 의존 X).
      const opts = card.querySelector('.share-card-opts');
      if (opts) {
        opts.style.display = (opts.style.display === 'none' || !opts.style.display) ? '' : 'none';
      }
      return;
    }
    if (act === 'toggle') {
      // V5 model: paused = (allow_download && allow_upload) 모두 false.
      // resume = allow_download 만 true 로 (upload 는 사용자가 다시 켜야 안전).
      const link = _state.links.find(l => l.key === key);
      const wasPaused = link && !link.allow_download && !link.allow_upload;
      const patch = wasPaused
        ? { key: key, allow_download: true,  allow_upload: false }
        : { key: key, allow_download: false, allow_upload: false };
      try {
        const r = await fetch(API_UPDATE, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify(patch),
        });
        const j = await r.json();
        if (!j.ok) throw new Error(j.error || j.message || 'toggle 실패');
        if (W.showToast) W.showToast(wasPaused ? '▶ 공유를 다시 열었어요' : '⏸ 공유를 잠시 닫았어요');
        await V4.Share.refresh();
      } catch (e) {
        console.error('[V4.Share] toggle failed:', e);
        if (W.showToast) W.showToast('공유 상태를 바꾸지 못했어요. 잠시 후 다시 시도해 주세요.');
      }
      return;
    }
    if (act === 'remove') {
      if (!confirm('이 공유 링크를 삭제하시겠습니까?\n받은 사람들은 더 이상 접속할 수 없게 됩니다.')) return;
      try {
        const r = await fetch(API_REMOVE, {
          method: 'POST',
          headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ key: key }),
        });
        const j = await r.json();
        // V5 remove_link 는 키가 없으면 ok=false 반환. 그런 경우도 사용자에겐 "이미 사라진
        // 링크입니다" 로 친절하게 안내하고 목록 새로고침으로 마무리.
        if (!j.ok) {
          if (W.showToast) W.showToast('이미 사라진 링크예요. 목록을 새로고침합니다.');
          await V4.Share.refresh();
          return;
        }
        if (W.showToast) W.showToast('🗑 공유 링크를 삭제했어요');
        await V4.Share.refresh();
      } catch (e) {
        console.error('[V4.Share] remove failed:', e);
        if (W.showToast) W.showToast('공유 링크를 삭제하지 못했어요. 잠시 후 다시 시도해 주세요.');
      }
      return;
    }
  }

  // ── 공유 링크 QR 모달 ───────────────────────────────────────
  function _openQrModal(url) {
    if (!url) { if (W.showToast) W.showToast('URL 이 없습니다'); return; }
    const bd = document.getElementById('share-qr-bd');
    const canvas = document.getElementById('share-qr-canvas');
    const urlText = document.getElementById('share-qr-url-text');
    if (!bd || !canvas) return;

    urlText.textContent = url;

    if (W.QRCode && typeof W.QRCode.toCanvas === 'function') {
      W.QRCode.toCanvas(canvas, url, {
        width: 240, margin: 1,
        color: { dark: '#0f172a', light: '#ffffff' },
        errorCorrectionLevel: 'M',
      }, function (err) {
        if (err) console.warn('[V4.Share] QR draw failed', err);
      });
    } else {
      // qrcode.js 미로드 시 fallback
      const ctx = canvas.getContext('2d');
      ctx.clearRect(0, 0, canvas.width, canvas.height);
      ctx.fillStyle = '#fef3c7'; ctx.fillRect(0, 0, canvas.width, canvas.height);
      ctx.fillStyle = '#92400e'; ctx.font = '12px sans-serif'; ctx.textAlign = 'center';
      ctx.fillText('QR 라이브러리 로드 실패', canvas.width / 2, canvas.height / 2);
    }
    bd.classList.add('show');
  }

  function _closeQrModal() {
    const bd = document.getElementById('share-qr-bd');
    if (bd) bd.classList.remove('show');
  }

  // ── 공유 카드 [⚙] 설정 변경 → sp5 popup ────────────────────
  function _openSettingsForLink(link) {
    if (!link) return;
    // 1) scope 파싱: "src_xxx/rel/path" → folderId + rel
    const scope = link.scope || '';
    const parts = scope.split('/');
    const folderId = link.source_id || parts[0] || '';
    const rel = link.rel || parts.slice(1).join('/') || '';

    // 2) V4.Box._nav 임시 설정 (sp5 popup 이 폴더 컨텍스트를 요구)
    if (W.V4 && W.V4.Box) {
      W.V4.Box._nav = W.V4.Box._nav || {};
      W.V4.Box._nav.folderId = folderId;
      W.V4.Box._nav.rel = rel;
      W.V4.Box._nav.name = link.label || rel || '폴더';
    }

    // 3) 내 캐치박스 view 로 전환
    if (typeof W.switchView === 'function') {
      W.switchView('view-catchbox', 'catchbox');
    }

    // 4) sp5 popup 노출 (existingLink 패스 → API 재호출 없이 즉시)
    setTimeout(function () {
      try {
        if (W.V4 && W.V4.SharePopupV5 && typeof W.V4.SharePopupV5.open === 'function') {
          W.V4.SharePopupV5.open(link);
        } else if (W.showToast) {
          W.showToast('설정 화면을 열 수 없습니다');
        }
      } catch (e) {
        console.warn('[V4.Share] settings popup failed', e);
        if (W.showToast) W.showToast('설정 화면 실패: ' + (e.message || 'error'));
      }
    }, 220);
  }

  async function refresh() {
    if (_state.loading) return;
    _state.loading = true;
    _renderLoading();
    try {
      // Phase 5-R20 (2026-05-23): 마스터 스위치 상태 병렬 조회 — 카드 status 결정에 사용
      const [r, mr] = await Promise.all([
        fetch(API_LIST),
        fetch('/api/system/external-share/status', { cache: 'no-store' }).catch(() => null),
      ]);
      const j = await r.json();
      if (!j.ok) throw new Error(j.error || 'load 실패');
      _state.links = j.links || [];
      _state.user_token = j.user_token || null;
      _state.loaded = true;
      // master enabled 추출 (실패 시 true 로 가정 — 기존 동작 유지)
      try {
        if (mr && mr.ok) {
          const ms = await mr.json();
          _state.masterEnabled = !(ms && ms.enabled === false);
        }
      } catch (_) { _state.masterEnabled = true; }
      _renderStats(_state.links);
      _renderList(_state.links);
    } catch (e) {
      console.error('[V4.Share] load failed', e);
      _renderEmpty();
      const list = document.getElementById('share-mgmt-list');
      const empty = document.getElementById('share-mgmt-empty');
      if (empty) {
        empty.querySelector('.share-empty-title').textContent = '불러오기 실패';
        empty.querySelector('.share-empty-sub').textContent = '네트워크 또는 백엔드 상태를 확인하세요. (' + (e.message || 'error') + ')';
      }
    } finally {
      _state.loading = false;
    }
  }

  function activate() {
    // view-share 가 활성화될 때 호출됨 (switchView 훅 또는 inline).
    // 2026-05-16: 캐시 정책 변경 — 매번 fresh fetch.
    //   이전엔 _state.loaded 이면 cached _state.links 만 _renderStats. 그래서 사용자가
    //   "내 캐치박스" 에서 공유 링크를 파기하고 "공유 관리" 메뉴로 돌아오면 삭제된 카드가
    //   여전히 노출되는 버그 (다른 view 의 변경이 반영 안 됨).
    //   refresh() 는 single GET → 비용 미미. 항상 최신 상태로 동기화.
    refresh();
  }

  W.V4.Share = {
    activate: activate,
    refresh: refresh,
    _state: _state, // debug
    _openQrModal: _openQrModal,
  };

  // QR 모달 이벤트 + 필터 칩 이벤트 바인딩 (DOMContentLoaded 후)
  document.addEventListener('DOMContentLoaded', function () {
    const closeBtn = document.getElementById('share-qr-close');
    if (closeBtn) closeBtn.addEventListener('click', _closeQrModal);
    const bd = document.getElementById('share-qr-bd');
    if (bd) {
      bd.addEventListener('click', function (ev) {
        if (ev.target === bd) _closeQrModal();
      });
    }
    document.addEventListener('keydown', function (ev) {
      if (ev.key === 'Escape') {
        const _bd = document.getElementById('share-qr-bd');
        if (_bd && _bd.classList.contains('show')) _closeQrModal();
      }
    });
    // 2026-05-13 (UX POLISH v1.0): 필터 칩
    document.querySelectorAll('#share-filter-chips .share-chip').forEach(c => {
      c.addEventListener('click', _onChipClick);
    });

    // Phase 5-R13 (2026-05-23): bulk-bar 버튼 핸들러
    const $bulkPause = document.getElementById('share-bulk-pause');
    const $bulkResume = document.getElementById('share-bulk-resume');
    const $bulkDelete = document.getElementById('share-bulk-delete');
    const $bulkCancel = document.getElementById('share-bulk-cancel');
    if ($bulkPause) $bulkPause.addEventListener('click', () => _bulkAction('pause'));
    if ($bulkResume) $bulkResume.addEventListener('click', () => _bulkAction('resume'));
    if ($bulkDelete) $bulkDelete.addEventListener('click', () => _bulkAction('delete'));
    if ($bulkCancel) $bulkCancel.addEventListener('click', () => {
      _state.selected.clear();
      _renderList(_state.links);
    });
  });

  // Phase 5-R13: 일괄 동작 — 선택된 keys 에 대해 N번 update/remove 호출
  async function _bulkAction(action) {
    const keys = Array.from(_state.selected);
    if (keys.length === 0) return;
    if (action === 'delete') {
      if (!confirm(`선택한 ${keys.length}개 링크를 정말 삭제하시겠어요?`)) return;
    }
    for (const key of keys) {
      try {
        if (action === 'delete') {
          await fetch(API_REMOVE, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ key }),
          });
        } else if (action === 'pause') {
          await fetch(API_UPDATE, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ key, allow_download: false }),
          });
        } else if (action === 'resume') {
          await fetch(API_UPDATE, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ key, allow_download: true }),
          });
        }
      } catch (e) {
        console.warn('[V4.Share] bulk action failed for', key, e);
      }
    }
    _state.selected.clear();
    // Phase 5-R15c (2026-05-23): selected.clear() 만으로는 bulk-bar 안 사라짐.
    //   refresh() 가 _renderStats / _renderList 만 호출하고 _renderBulkBar 안 부름.
    //   직접 호출해서 bar 강제 갱신 (size === 0 이면 hide).
    _renderBulkBar();
    if (W.showToast) {
      const label = action === 'delete' ? '삭제' : action === 'pause' ? '정지' : '활성';
      W.showToast(`${keys.length}개 링크 ${label} 완료`);
    }
    await refresh();
  }

  // app-v4-core.js 의 switchView 가 'share' 모듈로 진입할 때 자동 활성화시키기 위해
  // global 함수를 monkey-patch (core 가 먼저 로드된 다음에 실행되어야 함)
  document.addEventListener('DOMContentLoaded', function () {
    const orig = W.switchView;
    if (typeof orig !== 'function') return;
    W.switchView = function (viewId, modKey) {
      const r = orig.apply(this, arguments);
      if (viewId === 'view-share') {
        try { activate(); } catch (e) { console.error('[V4.Share] activate failed', e); }
      }
      return r;
    };
  });
})();
