/**
 * Cloudflare Worker — catchbox (v1, 2026-05-28 새 시작)
 *
 * 단일 도메인 catchbox.co.kr/* 모든 라우트 처리.
 * 옛 *.catchbox.co.kr 와일드카드 폐기 → CT log trigger 제거 → 봇 99% 차단.
 *
 * ─── 라우트 ───
 *   GET  /                                 → "곧 오픈합니다" 랜딩
 *   POST /api/register                     → PC token+IP 등록 (KV PUT)
 *   DELETE /api/register/{token}           → PC OFF 시 등록 해제 (KV DELETE)
 *   PUT  /api/og-meta/{token}/{key}        → 공유링크별 OG meta 등록
 *   DELETE /api/og-meta/{token}/{key}      → 공유링크 삭제 시 OG meta 정리
 *   GET  /s/{token}?k={key}                → KV 조회 후 PC IP 로 302 redirect
 *                                            (+ OG bot UA 감지 시 정적 OG HTML)
 *   GET  /api/probe?host=&port=&secret=    → 외부 도달 검증 (nip.io 경유 /healthz fetch)
 *   봇 path (.env, actuator 등)            → 즉시 404 (KV / fetch 0)
 *
 * ─── KV ───
 *   TOKEN_IP_MAP  → {token}: {"v":2, "origin":"IP:port", "ts":...}
 *   OG_META       → {token}:{key}: {"folder", "date_range", "thumb_b64", "ts"}
 *                   (Phase E v6: 옛 count/size_mb/type/copy 필드 미사용 — 정체성 통일)
 *                   TTL 무한 — 사용자가 공유 link 파기할 때 DELETE 만 (개인정보보호법 정합)
 */

// ════════════════════════════════════════════════════════════════════════
// 패턴 / 상수
// ════════════════════════════════════════════════════════════════════════

const TOKEN_PATTERN = /^[a-z0-9]{6,16}$/i;
const KEY_PATTERN = /^[a-zA-Z0-9_-]{4,40}$/;

// 봇 secret scanner path — 즉시 404
const SCANNER_PATHS = [
  /\.env([.-]|$)/i,
  /\.(aws|ssh|git|npmrc|tfvars|tfstate|key|pem|crt|p12|pfx)(\.|$)/i,
  /\/(credentials|secrets?|config|settings|appsettings|application|database|aws|gcp|firebase|google|private|service-account|api[_-]?keys?|secret)\.(json|yml|yaml|env|ini|properties|php|js|txt|key|conf|xml|toml)$/i,
  /\/(dump|backup|db|database|pg_dump|mysqldump|backups?)\.(sql|zip|gz|tar\.gz|tar\.bz2|tgz|7z|sql\.gz)$/i,
  /\/(docker-compose|Dockerfile|Jenkinsfile|kubernetes|k8s|helm|azure-pipelines|terraform|deploy|infra|infrastructure)/i,
  /\/(actuator|profiler|debug|test|info|phpinfo|trace|heapdump|threaddump|configprops|logfile|sessions)(\.\w+)?$/i,
  /\/wp-(config|admin|login|content)/i,
  /\.(htpasswd|htaccess)$/i,
  /\/(id_rsa|private\.key|\.ssh|\.aws|\.azure|\.gcloud|\.docker|\.config|\.github|\.vscode|\.circleci|\.buildkite|\.gitlab-ci)/i,
  /\/(WEB-INF|META-INF|bootstrap\/cache|application\/config)/i,
  /\/(server|access|debug|error|application|logs?)\.log/i,
  /\.(zip|tar\.gz|tar\.bz2|7z|rar|bak|swp|orig|tmp|old|backup)$/i,
  /\.(php|asp|aspx|jsp|cgi)(\?|$)/i,
];

// OG bot User-Agent — 카톡 / 페북 / 트위터 / 라인 등 미리보기 fetch.
//
// 중요 (2026-05-28): _봇_ 키워드만 잡도록 정밀화.
//   옛 패턴 `KakaoTalk` 단일 매칭은 _카톡 인앱 브라우저_ (UA = `KakaoTalk/9.x.x ...`)
//   까지 봇으로 분류 → 사용자가 카톡에서 링크 누르면 PC 사진 그리드 대신 OG 메타
//   안내 페이지만 보이는 버그. 카톡 봇 UA 는 `kakaotalk-scrap/1.0` 으로 명시되어
//   있어서 -scrap 만 매칭하면 인앱 사용자와 깔끔히 분리.
//
//   다른 봇도 동일 원칙 (KakaoTalk 외 다른 *Bot 들은 이미 'bot' 키워드 포함).
const OG_BOT_UA = /kakaotalk-scrap|facebookexternalhit|Facebot|Twitterbot|LinkedInBot|Slackbot|Discordbot|TelegramBot|SkypeUriPreview|Pinterestbot|Embedly|NaverBot|YetiBot|DaumBot|line-poker|catchbox-internal-og/i;

// ════════════════════════════════════════════════════════════════════════
// 유틸
// ════════════════════════════════════════════════════════════════════════

function isScannerProbe(pathname) {
  return SCANNER_PATHS.some(re => re.test(pathname));
}
function isOgBot(ua) {
  return OG_BOT_UA.test(ua || '');
}
function htmlEscape(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'
  }[c]));
}
function jsonResponse(obj, status = 200) {
  return new Response(JSON.stringify(obj), {
    status,
    headers: { 'content-type': 'application/json; charset=UTF-8' },
  });
}
function formatSize(sizeMB) {
  if (!sizeMB || sizeMB < 0) return '';
  if (sizeMB < 1) return `${(sizeMB * 1024).toFixed(1)} KB`;
  if (sizeMB < 1024) return `${sizeMB.toFixed(1)} MB`;
  return `${(sizeMB / 1024).toFixed(1)} GB`;
}

// 🔴 2026-06-11: apex 가 Pages 홈페이지를 _직결_ 서빙 (리다이렉트 0, 단일 정식 도메인).
//   동적 라우트(api/album/box/og-image)에 안 걸린 GET/HEAD 는 전부 Pages 로 프록시 →
//   홈페이지 index.html + 자산(favicon/assets/og/privacy/terms/offline)이 catchbox.co.kr 에서 그대로.
async function proxyToPages(url) {
  const upstream = `https://catchbox.pages.dev${url.pathname}${url.search}`;
  try {
    const r = await fetch(upstream, { cf: { cacheTtl: 300, cacheEverything: true } });
    return new Response(r.body, { status: r.status, headers: r.headers });
  } catch (e) {
    return new Response('Page proxy failed', { status: 502 });
  }
}

/**
 * SHA-256 hex hash — Worker 의 register_secret 검증용.
 * PC 측에 raw secret 만 보관, Worker KV 에는 hash 만 저장.
 * → 리버스 엔지니어링으로 추출돼도 _자기 PC 의 secret_ 만 노출 (다른 사용자 무관).
 * → Cloudflare API token / namespace_id / account_id _PC 측 미보관_.
 */
async function sha256Hex(text) {
  const buf = await crypto.subtle.digest('SHA-256', new TextEncoder().encode(text));
  return Array.from(new Uint8Array(buf), b => b.toString(16).padStart(2, '0')).join('');
}

/**
 * KV TOKEN_IP_MAP 의 secret 검증.
 * 등록된 token 의 secret_hash 와 요청 secret 의 hash 가 일치하는지.
 * 토큰 squatting 공격 방어 + 다른 사용자 데이터 보호.
 */
async function verifySecret(env, token, secret) {
  if (!secret || typeof secret !== 'string' || secret.length < 32) {
    return { ok: false, status: 400, error: 'secret required (32+ chars)' };
  }
  const reqHash = await sha256Hex(secret);
  const existing = await env.TOKEN_IP_MAP.get(token);
  if (!existing) {
    // 첫 등록 — 검증 통과 (KV PUT 시 hash 저장됨)
    return { ok: true, firstTime: true, reqHash };
  }
  try {
    const data = JSON.parse(existing);
    if (!data.secret_hash) {
      // 옛 형식 (secret_hash 없음) — 일단 통과 (migrate)
      return { ok: true, reqHash };
    }
    if (data.secret_hash !== reqHash) {
      return { ok: false, status: 403, error: 'secret mismatch' };
    }
    return { ok: true, reqHash, existing: data };
  } catch {
    return { ok: false, status: 500, error: 'kv parse error' };
  }
}

// ════════════════════════════════════════════════════════════════════════
// 메인 랜딩 — "곧 오픈합니다"
// ════════════════════════════════════════════════════════════════════════

const LANDING_HTML = `<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>캐치박스 — 곧 오픈합니다</title>
<meta name="theme-color" content="#070B14">
<meta property="og:type" content="website">
<meta property="og:title" content="캐치박스 — 곧 오픈합니다">
<meta property="og:description" content="PC와 폰의 1초 연결. catchbox.co.kr">
<meta property="og:url" content="https://catchbox.co.kr/">
<style>
  *{margin:0;padding:0;box-sizing:border-box}
  html,body{height:100%}
  body{
    font-family:-apple-system,BlinkMacSystemFont,"Apple SD Gothic Neo","Malgun Gothic",sans-serif;
    background:#070B14;color:#F8FAFC;
    display:flex;align-items:center;justify-content:center;
    font-size:18px;letter-spacing:-0.02em;
  }
  span{
    background:linear-gradient(135deg,#38BDF8 0%,#22D3EE 50%,#22C55E 100%);
    -webkit-background-clip:text;background-clip:text;-webkit-text-fill-color:transparent;
    font-weight:800;
  }
</style>
</head>
<body><span>곧 오픈합니다</span></body>
</html>`;

// ════════════════════════════════════════════════════════════════════════
// OG HTML 빌드 — 카톡 봇이 받는 응답
// ════════════════════════════════════════════════════════════════════════

function fmtBytesOg(n) {
  n = n || 0;
  if (n < 1024) return n + 'B';
  if (n < 1024 * 1024) return Math.round(n / 1024) + 'KB';
  if (n < 1024 * 1024 * 1024) return (n / 1024 / 1024).toFixed(1) + 'MB';
  return (n / 1024 / 1024 / 1024).toFixed(1) + 'GB';   // 소수점 1자리
}

// 칸5-OG (2026-06-04): 공유박스 description — {타입 N개}·{용량}·공유박스{ 🔒암호}{ · 📤올리기}.
//   🔴 조건 있을 때만 추가, 없으면 생략 (누구나/대체 문구 X — 일관성). 카톡은 ~35자에서 자름.
function buildBoxDesc(meta) {
  const tt = (meta && meta.type_text) || '파일';
  const count = (meta && meta.count) || 0;
  const unit = (tt === '사진') ? '장' : '개';
  const size = fmtBytesOg(meta && meta.total_size);
  let s = `${tt} ${count}${unit} · ${size} · 공유박스`;
  if (meta && meta.has_password) s += ' 🔒암호';
  if (meta && meta.allow_upload) s += ' · 📤올리기';
  return s;
}

function buildOgHtml(token, key, meta, kind) {
  // kind: 'album' (기본) | 'box' (공유박스, 칸5-C 2026-06-04) — shareUrl path 만 분기.
  //   ⚠️ OG 카피 재설계(타입별 이모지 + count·size·설정)는 별도 칸 — 지금은 공통 카피 재사용.
  const pathSeg = (kind === 'box') ? 'box' : 'album';
  // Phase E v6 (2026-05-29): 정체성 통일.
  //   title       = "{folder} · {dateRange} 📷"  (동적)
  //   description = 모든 share 동일 (정적, INTERFACES.md §0-1)
  //                 "캐치박스 4K 원본앨범 / 사진도 영상도, / 찍은 그대로 공유하세요."
  //   image       = 1280×640 (2:1) sprite — summary_large_image 큰 카드 트리거
  //
  //   옛 5분기 카피 풀 + count/size/type 표시 _전면 폐기_.
  //   사용자 결정: "쌩눈으로 보고 눈뽕이 오면 홍보 다 된 겁니다" — 정체성 통일이 핵심.

  // 칸5-OG: 공유박스(is_box)는 타입 이모지 + count·용량·설정 카드. 앨범은 기존 정적 카피.
  const isBox = (kind === 'box') && meta && meta.is_box;
  const folder = (meta && meta.folder) || (isBox ? '공유박스' : '캐치박스 4K 원본앨범');
  const dateRange = (meta && typeof meta.date_range === 'string' && meta.date_range.trim())
    ? meta.date_range.trim()
    : '';

  let titleText, descText;
  if (isBox) {
    const emoji = (meta && meta.type_emoji) || '📷';
    titleText = dateRange ? `${folder} · ${dateRange} ${emoji}` : `${folder} ${emoji}`;
    descText = buildBoxDesc(meta);
  } else {
    // 앨범 = 정적 (INTERFACES.md §0-1)
    titleText = dateRange ? `${folder} · ${dateRange} 📷` : `${folder} 📷`;
    descText = '캐치박스 4K 원본앨범\n사진도 영상도,\n찍은 그대로 공유하세요.';
  }

  const title = htmlEscape(titleText);
  const safeDesc = htmlEscape(descText);
  const shareUrl = `https://catchbox.co.kr/${pathSeg}/${htmlEscape(token)}?k=${htmlEscape(key)}`;

  // 1280×640 (2:1) sprite — summary_large_image 트리거.
  // 썸네일 없으면 정적 캐치박스 로고로 폴백.
  const hasThumb = meta && typeof meta.thumb_b64 === 'string' && meta.thumb_b64.length > 0;
  const ogImageUrl = hasThumb
    ? `https://catchbox.co.kr/og-image/${encodeURIComponent(token)}/${encodeURIComponent(key)}`
    : 'https://catchbox.co.kr/og-share.png?v=20260611';
  const twitterCard = hasThumb ? 'summary_large_image' : 'summary';

  return `<!DOCTYPE html>
<html lang="ko">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta property="og:type" content="website">
<meta property="og:title" content="${title}">
<meta property="og:description" content="${safeDesc}">
<meta property="og:url" content="${shareUrl}">
<meta property="og:site_name" content="캐치박스">
<meta property="og:image" content="${ogImageUrl}">
${hasThumb ? `<meta property="og:image:width" content="1280">
<meta property="og:image:height" content="640">` : ''}
<meta name="twitter:card" content="${twitterCard}">
<meta name="twitter:title" content="${title}">
<meta name="twitter:description" content="${safeDesc}">
<meta name="twitter:image" content="${ogImageUrl}">
<title>${title} · 캐치박스</title>
</head>
<body>
<h1>${title}</h1>
<p>${safeDesc.replace(/\n/g, '<br>')}</p>
<p><a href="${shareUrl}">${isBox ? htmlEscape(folder) + ' 열기 →' : '캐치박스 4K 원본앨범 열기 →'}</a></p>
${isBox ? '' : `<p style="margin-top:40px;padding:20px;background:#f0f9ff;border-left:4px solid #38BDF8;font-size:14px;color:#475569">
사진도 영상도 압축 없이 — 찍은 그대로 4K 원본을 공유합니다.<br>
업로드 / 댓글 / 좋아요 — 카톡 앨범에 없는 3가지.
</p>`}
</body>
</html>`;
}

// ════════════════════════════════════════════════════════════════════════
// 메인 핸들러
// ════════════════════════════════════════════════════════════════════════

export default {
  async fetch(request, env, ctx) {
    const url = new URL(request.url);
    const pathname = url.pathname;
    const method = request.method;

    // 0. www → apex 301 (단일 정식 도메인 catchbox.co.kr — 사용자 결정 2026-06-11).
    //   광고/SEO 정식 호스트 = apex. www 로 들어온 사람만 1회 redirect (광고는 apex 직결이라 무영향).
    if (url.hostname === 'www.catchbox.co.kr') {
      return Response.redirect(`https://catchbox.co.kr${pathname}${url.search}`, 301);
    }

    // 0-a. 봇 path scanner 즉시 차단 (KV / fetch 비용 0)
    if (isScannerProbe(pathname)) {
      return new Response('Not found', { status: 404 });
    }

    // ── item-4 다운로드 (2026-06-14) ─────────────────────────────────
    // 항상 켜진 CF + R2(egress 무료)로 다운로드 — NAS 다운타임에도 다운로드 안 끊김(광고비 보호).
    // (1) GET /download?ct=토큰 → R2 스텁(서명본 1개)을 'CatchBox_Setup_<토큰>.exe' 로 rename 해 내림.
    //     파일 수정/재서명 0 — 헤더(Content-Disposition)로 파일명만 토큰 붙여 바꿈 = 평판 유지.
    if (pathname === '/download') {
      const token = (url.searchParams.get('ct') || '').replace(/[^A-Za-z0-9\-]/g, '').slice(0, 40);
      const obj = await env.STUB.get('CatchBox_Setup.exe');
      if (!obj) return new Response('stub not found', { status: 404 });
      // 🆕 완료 다운로드 카운트(비차단) — 실제 파일 서빙 = 버튼클릭(intent)과 구분.
      //   NAS 에서 DISTINCT token 으로 세므로 range/재요청 중복 안 됨. NAS 다운타임에도 다운로드 안 끊김.
      if (token) ctx.waitUntil(fetch('https://police.synology.me:8443/track/download_served', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ token }),
      }).catch(() => {}));
      const fname = token ? `CatchBox_Setup_${token}.exe` : 'CatchBox_Setup.exe';
      return new Response(obj.body, {
        headers: {
          'Content-Type': 'application/octet-stream',
          'Content-Disposition': `attachment; filename="${fname}"`,
          'Cache-Control': 'no-store',
        },
      });
    }
    // (2) POST /click → NAS 로 프록시(토큰 발급+키워드 매핑은 NAS 저장). same-origin → CORS 불필요.
    if (pathname === '/click') {
      const body = method === 'POST' ? await request.text() : '{}';
      const resp = await fetch('https://police.synology.me:8443/click', {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body,
      });
      return new Response(await resp.text(), {
        status: resp.status,
        headers: { 'Content-Type': 'application/json' },
      });
    }

    // (apex `/` 홈페이지 + 모든 정적 자산 = 맨 아래 catch-all 에서 Pages 로 프록시.
    //   동적 라우트(register/og-meta/og-image/album/box/probe)를 _먼저_ 매칭한 뒤 폴백.)

    // 2. POST /api/register — PC 가 token+IP 등록 (secret 검증)
    if (pathname === '/api/register' && method === 'POST') {
      let body;
      try { body = await request.json(); }
      catch { return jsonResponse({ error: 'invalid json' }, 400); }

      const { token, origin, secret } = body;
      if (!token || !origin) return jsonResponse({ error: 'token, origin required' }, 400);
      if (!TOKEN_PATTERN.test(token)) return jsonResponse({ error: 'invalid token' }, 400);
      if (!/^[\w.-]+:\d+$/.test(origin)) return jsonResponse({ error: 'invalid origin' }, 400);

      // secret 검증 — 토큰 squatting 방어
      const v = await verifySecret(env, token, secret);
      if (!v.ok) return jsonResponse({ error: v.error }, v.status);

      await env.TOKEN_IP_MAP.put(token, JSON.stringify({
        v: 2,
        origin,
        secret_hash: v.reqHash,
        ts: Date.now(),
      }));
      console.log(`[register] PUT ${token} → ${origin} ${v.firstTime ? '(first)' : ''}`);
      return jsonResponse({ ok: true, token });
    }

    // 3. DELETE /api/register/{token} — PC OFF 시 (secret 검증)
    const unregMatch = pathname.match(/^\/api\/register\/([a-z0-9]+)$/i);
    if (unregMatch && method === 'DELETE') {
      const token = unregMatch[1];
      if (!TOKEN_PATTERN.test(token)) return jsonResponse({ error: 'invalid token' }, 400);

      let body;
      try { body = await request.json(); } catch { body = {}; }
      const { secret } = body;

      // 이미 등록 안 됨 → 무해하게 ok 응답
      const existing = await env.TOKEN_IP_MAP.get(token);
      if (!existing) return jsonResponse({ ok: true, already_gone: true });

      // 등록되어 있으면 secret 검증
      const v = await verifySecret(env, token, secret);
      if (!v.ok) return jsonResponse({ error: v.error }, v.status);

      await env.TOKEN_IP_MAP.delete(token);
      console.log(`[register] DELETE ${token}`);
      return jsonResponse({ ok: true });
    }

    // 4. /api/og-meta/{token}/{key} — 공유링크별 OG meta 관리 (secret 검증)
    const ogMatch = pathname.match(/^\/api\/og-meta\/([a-z0-9]+)\/([a-zA-Z0-9_-]+)$/);
    if (ogMatch) {
      const [, token, key] = ogMatch;
      if (!TOKEN_PATTERN.test(token) || !KEY_PATTERN.test(key)) {
        return jsonResponse({ error: 'invalid token/key' }, 400);
      }
      const kvKey = `${token}:${key}`;

      // PUT/DELETE 모두 body 에서 secret 추출 + 검증
      let payload;
      try { payload = await request.json(); } catch { payload = {}; }
      const { secret, ...metaBody } = payload;

      // secret 검증 — register 된 token 만 OG meta 조작 가능
      const v = await verifySecret(env, token, secret);
      if (!v.ok) return jsonResponse({ error: v.error }, v.status);
      // 첫 등록 안 된 token 은 og-meta 못 만짐 (register 먼저 필요)
      if (v.firstTime) return jsonResponse({ error: 'token not registered' }, 404);

      if (method === 'PUT') {
        // Phase E v6 (2026-05-29): TTL 무한 (expirationTtl 생략).
        //   INTERFACES.md §0-6, §0-7, §7: 개인정보보호법 정합 — 사용자가 수동 삭제할 때만 KV 제거.
        //   옛 7일 자동 만료는 _옛 v5 결정_ 이지만 카톡 캐시는 그대로라 카드 깨지면 사용자 혼란.
        //   v6: 공유 link 파기 (POST /api/v5/share/links/remove) 시 DELETE 트리거 → KV 정리.
        //   payload 한급 ↑: 1280×640 sprite (~80~150 KB → b64 ~110~200 KB, KV 1MB 한도 안전).
        await env.OG_META.put(kvKey, JSON.stringify(metaBody));
        const thumbSize = metaBody.thumb_b64 ? `+thumb_b64(${metaBody.thumb_b64.length}b)` : '';
        console.log(`[og-meta] PUT ${kvKey} folder="${metaBody.folder || ''}"${thumbSize}`);
        return jsonResponse({ ok: true });
      }
      if (method === 'DELETE') {
        await env.OG_META.delete(kvKey);
        console.log(`[og-meta] DELETE ${kvKey}`);
        return jsonResponse({ ok: true });
      }
      return jsonResponse({ error: 'method not allowed' }, 405);
    }

    // 4-b. GET /og-image/{token}/{key} — KV OG_META.thumb_b64 → image/webp (2026-05-28 v1)
    //   사진 폴더 공유 시 PC backend 가 첫 사진을 400×400 WebP base64 로 KV PUT.
    //   카톡/텔레그램 봇이 og:image URL 따라와 fetch → 이미지 응답.
    //   edge cache 7일 → 카톡 캐시 7일과 정합, 재요청 시 KV read 0.
    //   썸네일 없으면 404 → 카톡이 og:image fallback (정적 로고) 사용.
    const ogImageMatch = pathname.match(/^\/og-image\/([a-z0-9]+)\/([a-zA-Z0-9_-]+)$/);
    if (ogImageMatch && (method === 'GET' || method === 'HEAD')) {
      const [, token, key] = ogImageMatch;
      if (!TOKEN_PATTERN.test(token) || !KEY_PATTERN.test(key)) {
        return new Response('Invalid token/key', { status: 400 });
      }
      const raw = await env.OG_META.get(`${token}:${key}`);
      if (!raw) return new Response('Not found', { status: 404 });
      try {
        const meta = JSON.parse(raw);
        if (!meta.thumb_b64) return new Response('No thumbnail', { status: 404 });
        // base64 → Uint8Array
        const binary = atob(meta.thumb_b64);
        const bytes = new Uint8Array(binary.length);
        for (let i = 0; i < binary.length; i++) bytes[i] = binary.charCodeAt(i);
        return new Response(bytes, {
          headers: {
            'content-type': 'image/webp',
            'cache-control': 'public, max-age=604800, immutable',  // 7일
          },
        });
      } catch (e) {
        return new Response('Parse error', { status: 500 });
      }
    }

    // 5. GET /album/{token}?k={key} — 공유링크 진입 (semantic URL, 2026-05-30 청소).
    //    옛 /s/{token} 패스 완전 폐기 — 사용자 0명 출시 전 대청소.
    //    미래 확장: /file/{token}, /video/{token}, /chat/{token} 동일 패턴.
    const shareMatch = pathname.match(/^\/album\/([a-z0-9]+)\/?$/i);
    if (shareMatch && method === 'GET') {
      const token = shareMatch[1];
      if (!TOKEN_PATTERN.test(token)) return new Response('Invalid token', { status: 400 });

      const key = url.searchParams.get('k') || '';
      const ua = request.headers.get('user-agent') || '';

      // 5-1. OG bot — 정적 OG HTML (PC fetch 0)
      if (isOgBot(ua)) {
        let meta = null;
        if (key && KEY_PATTERN.test(key)) {
          const ogRaw = await env.OG_META.get(`${token}:${key}`);
          if (ogRaw) {
            try { meta = JSON.parse(ogRaw); } catch {}
          }
        }
        console.log(`[og-bot] ${ua.slice(0,40)} → /album/${token}?k=${key} folder="${meta?.folder || '(none)'}"`);
        return new Response(buildOgHtml(token, key, meta), {
          headers: {
            'content-type': 'text/html; charset=UTF-8',
            'cache-control': 'public, max-age=600',
          },
        });
      }

      // 5-2. 일반 브라우저 → KV 조회 → PC IP redirect (path 그대로 forward)
      const kvRaw = await env.TOKEN_IP_MAP.get(token);
      if (!kvRaw) {
        return Response.redirect('https://catchbox.co.kr/offline', 302);
      }

      let origin;
      try { origin = JSON.parse(kvRaw).origin; }
      catch { origin = kvRaw; }
      if (!origin) return new Response('Origin missing', { status: 500 });

      // probe 폐기 (사용자 진단): Worker = KV 조회 + redirect 만. PC 가 모든 판단.
      // path 그대로 forward — Worker rewrite 부채 0. 미래 /file/, /video/ 동일.
      const redirectUrl = `http://${origin}/album/${token}?k=${encodeURIComponent(key)}`;
      console.log(`[redirect] /album/${token} → ${redirectUrl}`);
      return Response.redirect(redirectUrl, 302);
    }

    // 5-b. GET /box/{token}?k={key} — 공유박스 외부 진입 (칸5-C, 2026-06-04).
    //    token = user_token (KV 조회용), key = 박스 key. PC /box/{key} 로 302.
    //    /album 과 동일 구조 — KV 는 user_token 단위(박스별 KV 쓰기 0).
    const boxMatch = pathname.match(/^\/box\/([a-z0-9]+)\/?$/i);
    if (boxMatch && method === 'GET') {
      const token = boxMatch[1];
      if (!TOKEN_PATTERN.test(token)) return new Response('Invalid token', { status: 400 });

      const key = url.searchParams.get('k') || '';
      const ua = request.headers.get('user-agent') || '';

      // 5b-1. OG bot — 정적 OG HTML (박스 meta, PC fetch 0)
      if (isOgBot(ua)) {
        let meta = null;
        if (key && KEY_PATTERN.test(key)) {
          const ogRaw = await env.OG_META.get(`${token}:${key}`);
          if (ogRaw) { try { meta = JSON.parse(ogRaw); } catch {} }
        }
        console.log(`[og-bot] ${ua.slice(0,40)} → /box/${token}?k=${key} folder="${meta?.folder || '(none)'}"`);
        return new Response(buildOgHtml(token, key, meta, 'box'), {
          headers: {
            'content-type': 'text/html; charset=UTF-8',
            'cache-control': 'public, max-age=600',
          },
        });
      }

      // 5b-2. 일반 브라우저 → KV 조회 → PC /box/{key} redirect
      const kvRaw = await env.TOKEN_IP_MAP.get(token);
      if (!kvRaw) {
        return Response.redirect('https://catchbox.co.kr/offline', 302);
      }
      let origin;
      try { origin = JSON.parse(kvRaw).origin; }
      catch { origin = kvRaw; }
      if (!origin) return new Response('Origin missing', { status: 500 });
      if (!key || !KEY_PATTERN.test(key)) return new Response('Invalid key', { status: 400 });

      const redirectUrl = `http://${origin}/box/${encodeURIComponent(key)}`;
      console.log(`[redirect] /box/${token} → ${redirectUrl}`);
      return Response.redirect(redirectUrl, 302);
    }

    // 5-c. GET /api/probe?host=&port=&secret= — 외부 도달 검증 (2026-06-05).
    //   PC 가 "내 공인 IP:port 가 _바깥에서_ 실제로 열려있나?" 를 묻는다.
    //   Worker(= CF 엣지 = 진짜 외부 관점)가 nip.io 경유로 PC /healthz 를 fetch.
    //   200 + CatchBox 시그니처 확인 → reachable. LAN 안에서 검증 못 하던 _수동
    //   포트포워딩_ 의 실제 개방 여부를 메운다. (옛 redirect-only Worker 의 공백)
    //   raw IP fetch 금지(1003) → nip.io wrapper 필수. 사설/루프백 IP 거부(SSRF 방지).
    if (pathname === '/api/probe' && method === 'GET') {
      const host = (url.searchParams.get('host') || '').trim();
      const portRaw = (url.searchParams.get('port') || '').trim();
      const secret = url.searchParams.get('secret') || '';

      // secret 게이트 — PC register_secret(token_urlsafe(24)≈32자) 재사용. 무작위 호출 차단.
      if (typeof secret !== 'string' || secret.length < 20) {
        return jsonResponse({ ok: false, error: 'secret required' }, 400);
      }
      // IPv4 만 지원 (수동 포트포워딩 = IPv4). IPv6/hostname 미지원.
      if (!/^(?:\d{1,3}\.){3}\d{1,3}$/.test(host)) {
        return jsonResponse({ ok: false, error: 'ipv4 host required' }, 400);
      }
      const octs = host.split('.').map(Number);
      if (octs.some(o => o > 255)) {
        return jsonResponse({ ok: false, error: 'bad ip' }, 400);
      }
      // 사설/루프백/링크로컬/CGNAT 거부 — SSRF 방지 + 어차피 외부 도달 불가.
      const [a, b] = octs;
      const isNonPublic =
        a === 0 || a === 10 || a === 127 ||
        (a === 169 && b === 254) ||
        (a === 172 && b >= 16 && b <= 31) ||
        (a === 192 && b === 168) ||
        (a === 100 && b >= 64 && b <= 127);  // CGNAT 100.64/10
      if (isNonPublic) {
        return jsonResponse({ ok: true, reachable: false, error: 'non_public_ip' }, 200);
      }
      const port = parseInt(portRaw, 10);
      if (!Number.isInteger(port) || port < 1 || port > 65535) {
        return jsonResponse({ ok: false, error: 'bad port' }, 400);
      }

      // raw IP → nip.io hostname (175.207.47.120 → 175-207-47-120.nip.io)
      const nipHost = `${host.replace(/\./g, '-')}.nip.io`;
      const probeUrl = `http://${nipHost}:${port}/healthz`;
      const startMs = Date.now();
      try {
        const r = await fetch(probeUrl, {
          method: 'GET',
          headers: { 'user-agent': 'catchbox-probe/1.0' },
          redirect: 'manual',
          signal: AbortSignal.timeout(5000),
        });
        const latency = Date.now() - startMs;
        let bodyText = '';
        try { bodyText = (await r.text()).slice(0, 120); } catch {}
        // CatchBox 시그니처 — 아무 열린 포트가 아니라 _진짜 우리 PC_ 인지 확인.
        //   현 /healthz = JSON {"service":"catchbox"} (body 매칭) / 옛 stub = X-CatchBox-Alive 헤더.
        const alive = r.headers.get('X-CatchBox-Alive') === '1' || /catchbox/i.test(bodyText);
        console.log(`[probe] ${host}:${port} → status=${r.status} alive=${alive} ${latency}ms`);
        return jsonResponse({
          ok: true,
          reachable: r.status === 200 && alive,
          status_code: r.status,
          alive,
          latency_ms: latency,
        });
      } catch (e) {
        const latency = Date.now() - startMs;
        const err = (e && e.name === 'TimeoutError') ? 'timeout' : ((e && e.message) || 'fetch_failed');
        console.log(`[probe] ${host}:${port} → ERROR ${err} ${latency}ms`);
        return jsonResponse({ ok: true, reachable: false, error: err, latency_ms: latency }, 200);
      }
    }

    // 6. 그 외 GET/HEAD → Pages 직결 프록시 (홈페이지 `/` + favicon/assets/og/privacy/terms/offline).
    //   동적 라우트에 안 걸린 정적 요청만 여기 도달. Pages 가 없는 경로는 자체 404 응답.
    if (method === 'GET' || method === 'HEAD') {
      return proxyToPages(url);
    }

    // 7. 그 외 메서드 → 404
    return new Response('Not found', { status: 404 });
  },
};
