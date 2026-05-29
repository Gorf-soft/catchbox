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

function buildOgHtml(token, key, meta) {
  // Phase E v6 (2026-05-29): 정체성 통일.
  //   title       = "{folder} · {dateRange} 📷"  (동적)
  //   description = 모든 share 동일 (정적, INTERFACES.md §0-1)
  //                 "캐치박스 4K 원본앨범 / 사진도 영상도, / 찍은 그대로 공유하세요."
  //   image       = 1280×640 (2:1) sprite — summary_large_image 큰 카드 트리거
  //
  //   옛 5분기 카피 풀 + count/size/type 표시 _전면 폐기_.
  //   사용자 결정: "쌩눈으로 보고 눈뽕이 오면 홍보 다 된 겁니다" — 정체성 통일이 핵심.

  const folder = (meta && meta.folder) || '캐치박스 4K 원본앨범';
  const dateRange = (meta && typeof meta.date_range === 'string' && meta.date_range.trim())
    ? meta.date_range.trim()
    : '';

  const titleText = dateRange
    ? `${folder} · ${dateRange} 📷`
    : `${folder} 📷`;

  // 정적 description (3줄, INTERFACES.md §0-1, 부록 B-2)
  const descText = '캐치박스 4K 원본앨범\n사진도 영상도,\n찍은 그대로 공유하세요.';

  const title = htmlEscape(titleText);
  const safeDesc = htmlEscape(descText);
  const shareUrl = `https://catchbox.co.kr/s/${htmlEscape(token)}?k=${htmlEscape(key)}`;

  // 1280×640 (2:1) sprite — summary_large_image 트리거.
  // 썸네일 없으면 정적 캐치박스 로고로 폴백.
  const hasThumb = meta && typeof meta.thumb_b64 === 'string' && meta.thumb_b64.length > 0;
  const ogImageUrl = hasThumb
    ? `https://catchbox.co.kr/og-image/${encodeURIComponent(token)}/${encodeURIComponent(key)}`
    : 'https://catchbox.co.kr/og-share.png?v=20260516';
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
<p><a href="${shareUrl}">캐치박스 4K 원본앨범 열기 →</a></p>
<p style="margin-top:40px;padding:20px;background:#f0f9ff;border-left:4px solid #38BDF8;font-size:14px;color:#475569">
사진도 영상도 압축 없이 — 찍은 그대로 4K 원본을 공유합니다.<br>
업로드 / 댓글 / 좋아요 — 카톡 앨범에 없는 3가지.
</p>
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

    // 0. 봇 path scanner 즉시 차단 (KV / fetch 비용 0)
    if (isScannerProbe(pathname)) {
      return new Response('Not found', { status: 404 });
    }

    // 0-b. Pages 자산 proxy (2026-05-28 v1).
    //   backend 가 catchbox.co.kr/expired 등 redirect 사용 중 → Worker route 가
    //   catchbox.co.kr/* 가로채므로 명시적 화이트리스트로 Pages 자산 응답.
    //   목적: PC OFF / 만료 / 비밀번호 잘못 / 약관 / 개인정보 페이지 유지.
    //   확장: Pages 에 새 자산 추가 시 이 화이트리스트에 추가.
    const PAGES_PROXY_PATHS = new Set([
      // 안내 페이지
      '/expired', '/offline', '/privacy', '/terms',
      '/privacy.html', '/terms.html',
      // 정적 이미지 자산 (OG fallback 로고 등) — 2026-05-28 v1
      //   영상/파일/혼합 분기 OG 카드의 og:image 폴백.
      //   사진 분기는 KV thumb_b64 → /og-image 라우트로 동적 응답.
      '/og-share.png', '/og.png', '/logo.png', '/favicon.ico',
    ]);
    if (PAGES_PROXY_PATHS.has(pathname)) {
      const upstream = `https://catchbox.pages.dev${pathname}`;
      try {
        const r = await fetch(upstream, {
          cf: { cacheTtl: 300, cacheEverything: true },
        });
        // 응답 헤더 유지 (Content-Type 등) — Pages 가 정확한 헤더 보냄
        return new Response(r.body, { status: r.status, headers: r.headers });
      } catch (e) {
        return new Response('Page proxy failed', { status: 502 });
      }
    }

    // 1. 메인 페이지
    if (pathname === '/' || pathname === '') {
      return new Response(LANDING_HTML, {
        headers: {
          'content-type': 'text/html; charset=UTF-8',
          'cache-control': 'public, max-age=300',
        },
      });
    }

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
    if (ogImageMatch && method === 'GET') {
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

    // 5. GET /s/{token}?k={key} — 공유링크 진입
    const shareMatch = pathname.match(/^\/s\/([a-z0-9]+)\/?$/i);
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
        console.log(`[og-bot] ${ua.slice(0,40)} → /s/${token}?k=${key} folder="${meta?.folder || '(none)'}"`);
        return new Response(buildOgHtml(token, key, meta), {
          headers: {
            'content-type': 'text/html; charset=UTF-8',
            'cache-control': 'public, max-age=600',
          },
        });
      }

      // 5-2. 일반 브라우저 → KV 조회 → PC IP redirect
      const kvRaw = await env.TOKEN_IP_MAP.get(token);
      if (!kvRaw) {
        // 2026-05-28 v1: 인라인 HTML 대신 Pages /offline 으로 redirect.
        //   Pages 자산이 System Blue v2 디자인 + 일러스트 + OG 메타 모두 갖춤.
        //   PAGES_PROXY_PATHS 화이트리스트가 /offline 처리 (cacheTtl 300s).
        return Response.redirect('https://catchbox.co.kr/offline', 302);
      }

      let origin;
      try { origin = JSON.parse(kvRaw).origin; }
      catch { origin = kvRaw; }
      if (!origin) return new Response('Origin missing', { status: 500 });

      // 2026-05-28 v1 + Fix 2 (2026-05-29): KV stale 방어 — PC alive probe (nip.io 우회).
      //   증상: PC 가 정상 종료 안 됨 (강제 꺼짐 / 네트워크 단절) → KV origin 남음 →
      //         Worker 가 PC IP 로 redirect → 폰이 TCP 연결 실패 → 브라우저 빈 검은 화면.
      //   해결: redirect 전에 PC 의 /healthz probe. ON 이면 정상 redirect.
      //         OFF/timeout 이면 /offline 안내 페이지로 redirect.
      //
      // Fix 2 (2026-05-29): 1.5초 → 3초 + 1회 retry.
      //   한국 통신사 LTE/5G RTT 100~300ms, 부팅 직후 PC CPU 부하 (PIL/ffmpeg/sprite 생성) 시
      //   /healthz 응답 지연 → 1.5초 초과 false alarm → /offline 잘못 보이는 버그 fix.
      //   첫 시도 실패 시 200ms 대기 후 1회 retry — 일시 패킷 손실 / SYN drop 방어.
      //   비용: PC ON 정상 case = 추가 0~50ms (probe 빠름), PC OFF case = 최대 6.2초 (3+0.2+3).
      const [probeHost, probePort] = origin.split(':');
      const safeHost = /^(?:\d{1,3}\.){3}\d{1,3}$/.test(probeHost)
        ? probeHost.replace(/\./g, '-') + '.nip.io'
        : probeHost;
      const probeUrl = `http://${safeHost}:${probePort}/healthz`;
      async function _probeOnce(timeoutMs) {
        try {
          const controller = new AbortController();
          const tid = setTimeout(() => controller.abort(), timeoutMs);
          const r = await fetch(probeUrl, { method: 'GET', signal: controller.signal });
          clearTimeout(tid);
          return r.ok;
        } catch {
          return false;
        }
      }
      let alive = await _probeOnce(3000);
      if (!alive) {
        // 일시 패킷 손실 / 부팅 부하 — 200ms 대기 후 1회 더
        await new Promise(res => setTimeout(res, 200));
        alive = await _probeOnce(3000);
      }
      if (!alive) {
        console.log(`[probe] PC unreachable: ${token} origin=${origin} → /offline`);
        return Response.redirect('https://catchbox.co.kr/offline', 302);
      }

      // Phase F v6 (2026-05-29): 옛 /share/{token} → 새 /album/{token} 으로 redirect.
      //   PC 라우트 둘 다 활성 — /share 는 옛 share_files.html, /album 은 v6 앨범.
      //   카톡/모든 신규 게스트는 v6 앨범으로 자동 진입.
      //   옛 직접 링크 (북마크 등) 는 /share 그대로 — 호환성 유지.
      const redirectUrl = `http://${origin}/album/${token}?k=${encodeURIComponent(key)}`;
      console.log(`[redirect] /s/${token} → ${redirectUrl} (probe OK, v6)`);
      return Response.redirect(redirectUrl, 302);
    }

    // 6. 그 외 → 404
    return new Response('Not found', { status: 404 });
  },
};
