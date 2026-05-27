# catchbox Worker (v1, 2026-05-28)

`catchbox.co.kr/*` 모든 라우트를 단일 Worker 가 처리.

## URL 구조

```
catchbox.co.kr/                       → 랜딩 페이지
catchbox.co.kr/api/register           → PC token+IP 등록 (POST)
catchbox.co.kr/api/og-meta/{token}    → 공유링크 OG meta 등록 (PUT)
catchbox.co.kr/s/{token}?k={key}      → KV 조회 → PC IP 로 302 redirect
                                        (+ OG bot UA 감지 시 정적 OG HTML 응답)
```

## 봇 차단 (이번 새 시작의 핵심)

- 옛 `*.catchbox.co.kr/*` 와일드카드 라우트 폐기 → CT log trigger 제거 → 봇 자동 스캔 99% 차단
- path scanner 패턴 (`.env`, `actuator`, `wp-config` 등) 즉시 404 → KV/fetch 비용 0

## KV namespaces

| binding | id | 용도 |
|---|---|---|
| TOKEN_IP_MAP | `05b1a8ba170244dabb9f0bf03f584e61` | token → "IP:port" |
| OG_META | `62198eff867e47e6967f2270a23771a4` | token → OG meta JSON |

## 배포

```bash
cd C:\SearchMong\v1\workers\catchbox
npx wrangler deploy
```

## 테스트 (배포 후)

```bash
# 1. KV PUT (PC 가 등록한 척)
npx wrangler kv key put --remote --namespace-id=05b1a8ba170244dabb9f0bf03f584e61 \
  "testtoken" '{"v":2,"origin":"175.207.47.120:8000","ts":1716901200000}'

# 2. 브라우저로 https://catchbox.co.kr/s/testtoken?k=abc123 → 302 redirect 확인

# 3. OG bot UA 시뮬레이션
curl -A "KakaoTalk/1.0" https://catchbox.co.kr/s/testtoken
# → 정적 OG HTML 응답 (PC fetch 안 함)
```

## 옛 인프라 정리 체크리스트

- [ ] Worker `catchbox-router` 라우트 해제 (`*.catchbox.co.kr/*`)
- [ ] DNS `*.catchbox.co.kr` wildcard A/AAAA 레코드 삭제
- [ ] KV `7eeaf8c9a6c640acb8343ddba2492588` 옛 namespace 삭제 (옛 token 데이터)
- [ ] KV `acad2feb9cfc44259efb8317c4968060` 옛 namespace 삭제 (v1/webpage 잔재)
- [ ] `C:\SearchMong\v1\webpage\` 디렉토리 삭제
