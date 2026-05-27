# CatchBox MVP — 새 세션 인수인계 문서

> **⚠️ 새 세션 Claude 에게:**
> 이 파일이 **현재 활성 프로젝트** 입니다 (`C:\SearchMong\catchbox-mvp`).
> v5 (`C:\SearchMong\v5`) 와 catchbox-v1 (`C:\SearchMong\catchbox-v1`) 은 _참조용 보존_ — 코드 변경 금지.
> 모든 작업은 `catchbox-mvp` 에서 진행.

---

## ⚠️ 절대 혼동 금지 규칙

### QR 코드 2종 — 엔드포인트 다름 (Phase 6-U90b)

| 위치 | 백엔드 endpoint | QR 타겟 URL | 사용자 동선 |
|---|---|---|---|
| **연결 pane** (`#qr-slot`) | `/api/mobile/qr-image` | `/mobile` | 히어로 → 보내기/채팅 선택 |
| **채팅 pane** (`#chat-intro-qr-img`) | `/api/mobile/qr-image?dest=chat` | `/mobile/chat` | 바로 채팅 진입 |

- _src 절대 공유 금지_. 각 pane 의 QR 은 _다른 endpoint 호출_.
- backend `api_mobile.py` 의 `qrcode-info` / `qr-image` 둘 다 `?dest=chat` query 받음.
- 옛 사고 (Phase 6-U45): 두 QR 이 _같은 src_ 사용 → 채팅 QR 도 `/mobile` 로 가는 버그. 사용자 명시 후 분리.

---

## 0. 🎯 MVP 정체성 — _빨리 출시하고 사용자 피드백 받자_

### 한 줄 정의
> **"내 PC 가 우리 가족의 무료 클라우드. 잡아오는 박스, 캐치박스."**

### MVP 의 _작전상 후퇴_

catchbox-v1 (V6 Universal Web App + Drive 진공청소기 + 3-mode backend) 은 _이상적_ 이지만 _완성도 도달까지 너무 김_. 사용자 0명 상태에서 한 달째 만들고 있는 건 _가설 검증 부재_.

**MVP 결정** (2026-05-02):
- v5 의 P2P 공유 + 모바일 인프라를 _그대로_ 사용
- 브랜드만 catchmong → catchbox 으로 통일
- Cloudflare Worker / KV / DNS / Pages 는 catchbox-v1 에서 이미 배포된 것 활용

→ **1주 내 출시 → 사용자 5~10명 → 진짜 피드백 → 다음 결정**.

---

## 1. 🏗️ 아키텍처 (v5 동일, 변경 없음)

```
┌────────────────────────────────────────┐
│   pywebview Window (네이티브 창)          │
│   Chromium SPA (app.html + app-v4-*.js) │
│              ↕ HTTP (localhost:19153)   │
│   FastAPI + uvicorn                    │
└────────────────────────────────────────┘
        ↕ LAN                      ↕ Internet
     ┌─────┐                     ┌─────────────┐
     │ 폰  │ /mobile 웹뷰           │ Cloudflare  │
     └─────┘                     │ Pages/Worker │
                                 │ KV (catchbox)│
                                 └─────────────┘
```

기술 스택:
- Frontend: pywebview Chromium SPA + Vanilla JS (`app-v4-*.js` 모듈)
- Backend: FastAPI + uvicorn (port 19153)
- Mobile: `/mobile` 웹뷰 (mobile.html + mobile.js)
- Cloud: Cloudflare Pages (catchbox.co.kr) + Workers + KV
- Distribution: PyInstaller → Inno Setup 설치 파일

---

## 2. 👥 사용자 모델 — V5 그대로

### ① PC 호스트 (진짜 고객)
- PC + 인터넷 공유기 보유, 캐치박스 설치
- 가치: 무제한 용량 + 무로그인 + 무광고

### ② 공유링크 수신자 (바이럴)
- 카톡으로 링크 받은 사람
- 가치: 앱 설치 X, 즉시 보기/담기

> ③ 모바일 Drive 체험 모드는 **MVP 에서 제외**. catchbox-v1 의 V6 작업으로 나중에 합류.

---

## 3. 🌐 URL 구조 (V5 그대로 유지)

```
catchbox.co.kr/                         ← 메인 랜딩 (Cloudflare Pages)
catchbox.co.kr/s/{user_token}?k={key}   ← 공유 링크 (Worker → PC)
catchbox.co.kr/privacy.html
catchbox.co.kr/terms.html
```

⚠ catchbox-v1 의 subdomain 형식 (`{token}.catchbox.co.kr/{key}`) 은 _MVP 에서 미사용_. v5 형식 그대로 출시.

### Cloudflare Worker (functions/s/[token].js)
- KV `{user_token}` → `{IP}:{port}` 조회 후 `?k=` 쿼리 forward
- 코드는 webpage/functions/s/[token].js (그대로)

### KV namespace
- 이름: `CATCHBOX_TOKEN_IP_MAP`
- ID: `7eeaf8c9a6c640acb8343ddba2492588` (catchbox-v1 에서 발급된 것 재사용)
- Account: `e0a0c017b25ec76aedd9d34c9caa17d5`

---

## 4. 🔒 V5 공유 모델 (변경 없음)

`data/catchbox_share.json` (V6 에서 catchmong → catchbox 리네임됨):
```json
{
  "version": 1,
  "user_token": "abc123x7",
  "links": [
    {
      "key": "Xy7Q9aB2",
      "scope": "src_xxx/여행사진",
      "label": "기본",
      "password": null,
      "allow_upload": false,
      "allow_download": true,
      "expires_at": null,
      "max_access_count": null,
      "current_access_count": 0,
      "require_otp": false
    }
  ]
}
```

보안 옵션 (V5 정의 그대로):
- 🔒 비밀번호 (4~8자 영숫자)
- 📤 파일 받기 허용 (격리된 inbox)
- 📥 내려받기 허용
- ⏱ 유효기간 (1/7/30/90일)
- 🔢 접근 횟수 (2/10/50/100회)
- 🔔 노크 (OTP)
- 🛌 절전 모드 차단

---

## 5. 📦 컴포넌트 인벤토리

### 백엔드 (`backend/`)
| 모듈 | 역할 | MVP 활성? |
|---|---|---|
| api.py | FastAPI 진입 | ✅ |
| api_share_v5.py | V5 share API | ✅ |
| api_catchbox.py | 폴더/파일 view API | ✅ |
| api_mobile.py | 모바일 카드 API | ✅ |
| api_catchlink.py | 채팅 timeline | ✅ |
| api_preview.py | OG 메타 fetch + 레거시 stub | ✅ |
| api_mobile_chat.py | 모바일 채팅 WS | ✅ |
| api_share.py | V4 호환 (필요시) | ⚠ 호출처 거의 없음 |
| share_store_v5.py | catchbox_share.json CRUD | ✅ |
| direct_share.py | 외부 IP 결정 (UPnP/IPv6) | ✅ |
| cloudflare_kv.py | KV sync | ✅ |

### 프론트엔드 (`frontend/`)
| 파일 | 역할 |
|---|---|
| app.html | pywebview 메인 (6메뉴 구조, 2026-05-08 재구성) |
| app-v4-core.js | 공통/네비게이션 (switchView) |
| app-v4-phone.js | 모바일 가져오기 (구 캐치폰) |
| app-v4-box.js | 내 캐치박스 (폴더/파일) + sp5 보안 popup |
| app-v4-tube.js | 모바일 보내기 (구 캐치링크, 채팅+OG) |
| app-v4-share.js | **공유 관리** (2026-05-08 신설, V4.Share) |
| app-v4-home.js | **홈 대시보드** (2026-05-08 신설, V4.Home) |
| app-v4-tutorial.js | **첫 실행 튜토리얼** (2026-05-08 신설, V4.Tutorial) |
| app-v4-tv.js | 캐치TV (mockup, 미사용) |
| share_files.html/js | 게스트 공유 페이지 |
| mobile.html/js | 모바일 메인 |

> ⚠ **2026-05-08 발견·정정**: `app-v4-*.js` 파일들은 원래 v5 에만 있었고 catchbox-mvp 로 복사 누락. 이번 세션에서 v5 → catchbox-mvp 로 복사 + 신규 3개 모듈 추가. **v5 원본은 변경 금지** (참조용).

### 웹페이지 (`webpage/` — Cloudflare Pages)
| 파일 | 역할 |
|---|---|
| index.html | 메인 랜딩 |
| privacy.html | 개인정보처리방침 |
| terms.html | 이용약관 |
| share-relay.html | 공유 래퍼 (필요시) |
| functions/s/[token].js | Worker (KV → IP forward) |
| wrangler.toml | Cloudflare 설정 |

---

## 7. 🚀 출시 체크리스트

### 코드
- [x] v5 → catchbox-mvp 복사 + 리브랜딩
- [x] CLAUDE.md 갱신
- [x] 6메뉴 구조 + 홈 대시보드 + 공유 관리 + 튜토리얼 (2026-05-08)
- [x] **Smoke test (자동)** — 백엔드 146 routes 정상, JS brace 균형 OK
- [x] **GUI 검증** — 6메뉴/튜토리얼/공유 카드 동작 확인 완료 (사용자 스크린샷 3장)
- [ ] 폴더 등록 → 공유링크 발급 → 게스트 진입 한 사이클 E2E 검증
- [ ] 빌드 (`build.py` 또는 `searchmong.spec` → PyInstaller)
- [ ] Inno Setup (`installer/CatchBox_Setup.iss`) 으로 .exe 생성

### Cloudflare
- [ ] DNS `catchbox.co.kr` Pages 연결 확인
- [ ] Worker `webpage/functions/s/[token].js` 배포 확인
- [ ] KV `7eeaf8c9...` binding 확인
- [ ] `wrangler pages deploy webpage --project-name=catchbox` 한 번 실행

### 마케팅
- [ ] Google Ads 계정 (예산 ₩30만/월 시작)
- [ ] 공식 Twitter/Instagram 계정
- [ ] 데모 영상 (1분 이하, "내 PC 가 가족 클라우드" 시연)

### 첫 사용자 5~10명
- [ ] 가족/지인 베타 → 피드백 수집
- [ ] _버그가 아닌 패턴_ 발견 → 우선순위화

---

## 8. ⚠ 환경 / 주의사항

### 환경
- OS: Windows 11 Korean
- Python: 3.10.11
- Shell: Git Bash (POSIX 경로)
- 작업 디렉토리: `C:\SearchMong\catchbox-mvp`

### 검증 명령
```bash
cd /c/SearchMong/catchbox-mvp
python -c "from backend import api; print(len(api.router.routes))"  # routes 개수 확인
python main.py                                                       # 백엔드 실행
```

### 절대 금지
1. v5 / catchbox-v1 코드 변경 X (참조용)
2. catchmong.co.kr 도메인 연결 시도 X (폐기)
3. data/ 디렉토리 git 추가 X (사용자 비밀 데이터)

### 배포 (출시 전)
```bash
# 백엔드 빌드 (PyInstaller)
cd /c/SearchMong/catchbox-mvp
python build.py

# Inno Setup → .exe (사용자 설치 파일)
# Inno Setup Compiler 로 installer/CatchBox_Setup.iss 컴파일

# 웹페이지 배포 (Cloudflare Pages)
cd /c/SearchMong/catchbox-mvp/webpage
wrangler pages deploy . --project-name=catchbox --branch=main --commit-dirty=true
```

---

## 9. 🔮 향후 (Post-MVP)

V6 (catchbox-v1 작업 분기) 가 _이미 완성_ 한 것들:
- Universal Web App (catchbox.co.kr/app, ③ Drive 모드 진입점)
- Cloudflare Worker `catchbox-router` (subdomain 라우팅)
- Cloudflare Worker `catchbox-alias` (별칭 등록 API)
- Drive 진공청소기 일부 (`backend/drive_vacuum.py`)
- Google OAuth 흐름

→ MVP 출시 후 사용자 피드백 받으며 catchbox-v1 의 V6 컴포넌트를 _선택적으로_ 합류.

캐치 패밀리 장기 비전:
- 캐치박스 (V1 — 가족 클라우드, 현재 MVP)
- 캐치튜브 (V2 — 폐쇄형 유튜브 스킨)
- 캐치링크 (V3 — 채팅 + 메모)
- 캐치딜 (V4 — 가족 거래/할인)

---

## 10. 💬 사용자 커뮤니케이션

- 한국어로 답변
- 사용자 = 한국 시장 깊은 이해 + 디자인/마케팅 결정권자
- 보조: Gemini = 사용자 시각 자문, ChatGPT = QA
- Claude = 설계/코딩 전권 (memory `feedback_design_authority.md` 참조)
- 큰 변경은 agent 위임 (Agent tool, 적절한 subagent_type)

---

## 11. 📜 catchbox-mvp 출범 결정 (2026-05-02)

**문제 인식**:
- catchbox-v1 의 V6 작업이 한 달째 진행 중, 사용자 0명
- Universal Web App 구조는 _이상적_ 이지만 _가설 검증 부재_ — 사용자가 그걸 정말 원하는지 모름
- 완성도 100% 추구 vs MVP 출시 후 학습 의 선택

**결정**:
- v5 의 검증된 P2P 공유 + 모바일 인프라 _그대로_
- 브랜드 catchmong → catchbox 일괄 변경
- 1주 내 출시 → 5~10명 사용자 확보 → 진짜 피드백 → 다음 단계 결정

→ **catchbox-mvp = "v5 의 catchbox 브랜드 + clean 채팅 UI + 출시 가능 상태"**

---

## 12. 🚫 무설치 WebRTC 체험 _시도 폐기_ (2026-05-04)

**시도**: catchbox.co.kr/quick/ — 설치 없이 폰 → PC 사진 전송 (WebRTC + FileSystem Access API)

**구현됐던 것**:
- Cloudflare Worker 시그널링 (`api.catchbox.co.kr/signal/*`)
- KV namespace `CATCHBOX_SIGNAL` (race-safe, 개별 키 + list)
- `/quick/index.html` + `quick.js` (PC/폰 자동 분기, QR, WebRTC P2P)

**폐기 사유** (2026-05-04 결정):

1. **LAN 직결 보장 불가**
   - Chrome 의 mDNS 숨김 (보안 정책) → host candidate 매칭 실패
   - 양쪽이 server reflexive (srflx) candidate 로만 연결 → NAT hairpin 통해 _라우터 NAT 두 번_
   - 결과: SendAnywhere 수준의 _느린 속도_ (5~15 Mbps), LAN 직결 (100~500 Mbps) 못 함

2. **Cloudflare 무료 한도 즉시 초과**
   - 시그널링 polling: 한 세션당 220+ Worker requests
   - 사용자 30명 × 세션 3 / 일 = _free tier 1000 KV writes/day_ 초과
   - 대중 서비스 시 _과금 또는 차단_ — 캐치박스 무료 정체성 훼손

3. **캐치박스 정체성과 충돌**
   - "한 번 설치, 평생 무료, 무제한 / 무압축 / 무광고" 가 핵심 차별점
   - 무설치 체험은 _서버 의존_ (시그널링) → "내 PC = 서버" 정체성 희석

**결정**: 폐기. _데스크탑 exe 단일 방식_ 으로 롤백.

**삭제된 자원**:
- `webpage/quick/` (디렉토리)
- `workers/catchbox-signaling/` (디렉토리)
- Cloudflare Worker `catchbox-signaling`
- Cloudflare KV namespace `CATCHBOX_SIGNAL` (`dac478443116404f848246b6c9e6f467`)
- `_redirects`: `/quick/*` → `/` (옛 링크 리다이렉트)

**향후 방향**:
- _무조건 데스크탑 exe 설치_ (Windows .exe via Inno Setup)
- LAN 내부 폰 → PC 전송도 _데스크탑 앱_ 의 QR 모드 사용 (현재 구조 그대로 — 빠르고 안정)
- 외부 가족 공유도 _데스크탑 앱_ 의 받기/보기 링크
- _서버 의존_ 시나리오 X — 캐치박스 = 내 PC 가 진짜 서버

**교훈**:
- _LAN 직결을 보장 못 하는 상황_ 에서는 _체험판_ 시도 금지
- 비용 시뮬레이션을 _코드 작성 전_ 에 정확히 (특히 polling 호출 수)
- "무설치 체험" 매력적이지만 _캐치박스 핵심 가치_ 를 _희석_ 하는지 먼저 검토

---

## 13. ✅ MVP 출시 _최종 방향_ (2026-05-04 확정)

**진입 흐름** (하나뿐):
```
catchbox.co.kr → "Windows 무료 다운로드"
  → catchbox-setup.exe 설치
  → 자동 실행 → pywebview 창
  → 폴더 등록 → 받기/보기 링크 발급 → 카톡 공유
```

**코드는 완성됨** (catchbox-mvp 디렉토리):
- 백엔드 FastAPI (port 8000) ✅
- 프론트엔드 pywebview SPA ✅
- 모바일 receive (`/box`) ✅
- 게스트 share UI (`share_files.html`) ✅
- OG preview 유지 ✅
- catchbox 브랜딩 ✅

**남은 출시 작업**:
1. PyInstaller 빌드 (`build.py`)
2. Inno Setup 인스톨러 (`installer/CatchBox_Setup.iss`)
3. 캐치몽 마스코트 자산 적용 (catchbox-v1/assets/new/ 의 마스터 시트)
4. Cloudflare Worker `catchbox-router` (외부 공유링크 — 옛 작업 그대로)
5. 디자인 시안 ChatGPT 보강 (시안 4 모바일 수신자 / 시안 5 랜딩 히어로)
6. 첫 사용자 5~10명 베타

---

_Last updated: 2026-05-08 · 6메뉴 UI · 홈 대시보드 · 공유 관리 · 튜토리얼 추가_

---

## 14. 🎨 UI 진화 (2026-05-08) — 6메뉴 구조 + 클라우드 허브 컨셉

### 정체성 진화
> **"우리의 사진이 모이는 박스 + 박스 통합 관리 메타 레이어"**

- 단순 파일 전송 → **개인 NAS + 공유 앨범** (영구 저장 + 공유 + 감상)
- "넷플릭스 프로필" 비유: 가족박스 / 회사박스 / 동호회박스 (Phase 2)
- PC 폴더 + 외부 클라우드 URL 통합 (Phase 2, 박스별 백업 주소 매핑)

### 메뉴 구조 (5 → 6)

```
┌─[홈]─┊─[내 캐치박스]─[모바일 가져오기]─[모바일 보내기]─[공유]─┊─[설정]─┐
└──────────────────────────────────────────────────────────────────────────┘
```

| 메뉴 | view id | data-mod | API | 역할 |
|---|---|---|---|---|
| 홈 | view-home | home | /api/v5/share/links | 크롬 첫화면 스타일 폴더 그리드 |
| 내 캐치박스 | view-catchbox | catchbox | /api/v4/box/* | 폴더/파일 관리 + 공유 발급 |
| 모바일 가져오기 | view-catchphone | catchphone | /api/v4/phone | QR LAN 직결 폰→PC |
| 모바일 보내기 | view-catchtube | catchtube | (chat) | 채팅 UI · PC→폰 송신 |
| **공유** | view-share | share | /api/v5/share/links | **신설**: 공유 카드 한눈에 관리 |
| 설정 | view-settings | settings | (config) | 환경 설정 |

### 첫 실행 튜토리얼 (V4.Tutorial)

6 페이지 모달, localStorage 기반 상태 관리:
- `catchbox_tutorial_seen`=true → 자동 노출 X (도움말 버튼으로만)
- `catchbox_tutorial_dnt`=YYYY-MM-DD → 그날 하루 노출 X
- 페이지: 환영 → 폴더추가 → 모바일가져오기 → 모바일보내기 → 공유 → 시작
- ESC / 백드롭 클릭 / × / 건너뛰기 모두 닫기, ← → 키로 페이지 이동
- 홈 대시보드 우상단 [📚 도움말] 버튼으로 수동 재호출

### 공유 관리 (V4.Share)

```
┌─ 통계: [전체 N]  [활성 N(녹색)]  [정지 N(빨강)]    [🔄 새로고침]  [+ 새 공유 추가]
├─ 공유 카드 N 개
│  └─ [활성] 폴더이름                  [📋] [📱] [⚙] [⏸] [🗑]
│     공유 URL
│     🔒 비밀번호 / 📤 업로드 / ⏱ 만료 / 🔢 횟수 / 🔔 노크
└─ 빈 상태 안내
```

**액션 5개**:
- 📋 `copy` — navigator.clipboard
- 📱 `qr` — qrcode.js CDN 으로 클라이언트 캔버스 렌더 (240×240)
- ⚙ `settings` — V4.Box._nav 임시 설정 → switchView('view-catchbox') → 220ms 후 V4.SharePopupV5.open(link)
- ⏸/▶ `toggle` — POST /api/share/toggle
- 🗑 `remove` — POST /api/share/remove (confirm 필수)

### 홈 대시보드 (V4.Home)

크롬 첫화면 스타일 폴더 그리드. **메인 히어로 카피 제거** (사용자 요청 2026-05-08).
- 활성 공유 폴더 = 폴더 타일 (📁, 노랑 그라데이션)
- 클라우드 URL = 클라우드 타일 (☁️, 파랑 그라데이션, **Phase 2 활성화 예정**)
- ＋ 추가 타일 (점선, 클릭 시 → view-catchbox)
- 빈 상태일 때만 안내 박스 노출

### Phase 2 (출시 후 우선순위)

- **이름 박스 라우팅**: `catchbox.co.kr/박스이름` → catchbox-router Worker
- **고유id.catchbox.co.kr 오프라인 페이지**: PC OFF 시 공유 폴더 목록 표시 (백업 주소로 **바로 redirect 금지** — 캐치박스 보안 설정 우회 방지)
- **박스별 백업 주소**: 사용자 클라우드 URL 등록 (Dropbox File Request / Google Forms / TeraBox 등). 비로그인 업로드 가능한 URL 만 의미 있음.
- **테라박스 추천인 프로그램** 통합 (부수 수익 채널)
- **클라우드 URL 타일** 활성화 (홈 대시보드)
- **catchbox.co.kr 랜딩 페이지** 재작성 (PC 앱 캡쳐 후)

### 신규 자산 (2026-05-08)

- `frontend/app-v4-share.js` (12.8 KB)
- `frontend/app-v4-home.js` (3.8 KB)
- `frontend/app-v4-tutorial.js` (5.5 KB)
- `app.html` 인라인 `<style>` 블록 (share view + dashboard + tutorial + share-qr 모달, 약 300 라인)
- qrcode.js CDN: `https://cdn.jsdelivr.net/npm/qrcode@1.5.3/build/qrcode.min.js`

### 이번 라운드에서 폐기/이동된 컴포넌트

- 홈 image-first hero (hero-home-combined.png + 3 hotspot) → **제거**, 대시보드로 대체
- 이미지 카드 3개 (card-catchphone.png 등) → **미사용** (자산은 보존)

---

## 15. 🪟 Phase 5 — 탐색기 우클릭 공유 메뉴 (2026-05-22 확정, 개발 예정)

### 의도 (사용자 명시, 2회 정정 후 확정)

> **Send Anywhere 식 레지스트리 우클릭 컨텍스트 메뉴**.
> Windows 11 기본 공유 시트 통합 X, 옛 V4.Share UI 도 아님.

세 가지 진입점 모두 **기존 `/api/v5/share/create`** 호출 → **기존 Cloudflare KV 토큰 방식** 그대로 → `qriqwopq.catchbox.co.kr/{token}` URL 발급. _백엔드 신규 API 없음_.

### 진입점 3가지

| # | 진입점 | UI |
|---|---|---|
| ① | **탐색기 우클릭** → "캐치박스로 공유" | 별도 모달 pywebview 윈도우 (320×480, frameless) |
| ② | **트레이 좌클릭** → 공유 pane | 3단 구성 (가능상태 / 드롭영역 / 링크목록) |
| ③ | **채팅창 개별 파일 우클릭** → "이 파일만 공유" | ① 과 동일한 모달 윈도우 |

### 4가지 핵심 결정 (사용자 확정)

| # | 결정 | 선택 |
|---|---|---|
| 공유 생성 뷰 위치 | **B** = 별도 모달 pywebview 윈도우 (320×480) |
| 메뉴 명칭 | **"캐치박스로 공유"** |
| 트레이 공유 pane 구성 | **C** = 3단 (가능상태 / 드롭영역 / 링크목록) |
| UI 폼 | **SharePopupV5 그대로 재사용** 후 필요 시 변경 |
| (추가) | 채팅창 개별파일 공유하기 |

### 자동 실행 + 콜드 스타트 대처 (B 옵션)

탐색기 우클릭 시 캐치박스가 _안 켜져 있어도_ Windows 가 `CatchBox.exe --share "%1"` 자동 실행. 단, 콜드 스타트가 1~3초 걸려 사용자가 "안 되나?" 의심 → **Windows 시작 프로그램 자동 등록** (옵트인 토글, 기본 OFF) 채택.

| 옵션 | 메모리 | 즉시 응답 | 기본값 |
|---|---|---|---|
| 자동 시작 ON | 트레이 상주 | 거의 즉시 모달 (~0.1초) | OFF |
| 자동 시작 OFF | 콜드 스타트 (~1-3초) | 가벼운 스플래시 ("공유 준비 중...") 후 모달 | OFF (Send Anywhere 도 ON 권장 패턴) |

### 구현 단계 (7-step)

1. **`backend/shell_integration.py` 신규**
   - `winreg` HKCU 키 install / uninstall
   - `HKCU\Software\Classes\*\shell\CatchBoxShare\command` = `"CatchBox.exe" --share "%1"`
   - `HKCU\Software\Classes\Directory\shell\CatchBoxShare\command` (폴더용)
   - `autostart_enable/disable` (`HKCU\...\Run` 토글)
   - 첫 실행 시 자동 install
2. **`main.py` CLI 인자 `--share <path>`**
   - 싱글 인스턴스 락 (named mutex)
   - 락 있음 → IPC (`POST /api/system/share-request`) → 새 프로세스 즉시 종료
   - 락 없음 → 정상 부팅 후 공유 모달 진입
3. **`POST /api/system/share-request` 엔드포인트**
   - body: `{ "path": "..." }`
   - 메인 스레드 큐에 path push → 공유 모달 띄움
4. **공유 모달 pywebview 윈도우** (320×480, frameless, easy_drag=True)
   - 받은 path 표시 (썸네일 / 메타데이터)
   - 추가 파일 드래그 / Ctrl+V 로 더 담기
5. **SharePopupV5 폼 재사용**
   - 비밀번호 / 만료 / 접근횟수 / 노크 / 업로드 허용 옵션
   - "링크 만들기" → `POST /api/v5/share/create` → 토큰 반환
6. **URL + QR 결과 화면**
   - `qriqwopq.catchbox.co.kr/{token}` 표시
   - QR 코드 캔버스 렌더 (qrcode.js)
   - 클립보드 복사 / 카톡 공유 / 닫기
7. **e2e 검증**
   - 탐색기 우클릭 → 콜드 스타트 → 모달 → 링크 발급 → 카톡 공유 → 모바일 수신

### 트레이 좌클릭 공유 pane 재구성 (3단)

```
┌─ ① 외부 공유 가능 상태 ───────────────────┐
│  ✓ UPnP 자동 연결됨 (포트 19153)              │
│  ✓ IPv6 직결 가능                            │
│  · 터널 폴백 (필요 시)                       │
└──────────────────────────────────────────┘
┌─ ② 여기로 드래그하거나 붙여넣으세요 ────────┐
│        [📥]                                  │
│  파일이나 폴더를 끌어다 놓으세요               │
│  또는 Ctrl+V                                 │
└──────────────────────────────────────────┘
┌─ ③ 발급된 링크 목록 (V4.Share placeholder) ─┐
│  · 활성 N · 정지 N                           │
│  카드 1: 폴더이름   [📋][📱][⚙][⏸][🗑]      │
│  카드 2: ...                                 │
└──────────────────────────────────────────┘
```

### 명시적으로 _안 하는 것_

- ❌ Windows 11 기본 공유 시트 (Share Target API) 통합
- ❌ MSIX Sparse Manifest
- ❌ 옛 V4.Share UI 를 _메인 진입점_ 으로 사용 (③ placeholder 만 유지)
- ❌ 새 백엔드 API 추가 (`/api/v5/share/create` 가 다 해줌)
- ❌ 사용자 디스크 파일 복사 / 이동 / 삭제 (path-based passthrough — Phase 1~2 정책 유지)

### Cloudflare KV 토큰 방식 = 무변경 확인 (2026-05-22 사용자 명시 질문)

- `share_store_v5.py` 그대로
- `POST /api/v5/share/create` 그대로
- `qriqwopq.catchbox.co.kr` 서브도메인 그대로
- KV `CATCHBOX_TOKEN_IP_MAP` (`7eeaf8c9a6c640acb8343ddba2492588`) 그대로
- `user_token` → `IP:port` 매핑 그대로
- UPnP / IPv6 / frp 신뢰 폴백 그대로

→ Phase 5 작업 범위 = _순전히 프론트엔드 + Windows 쉘 통합_ (백엔드는 1번 신규 모듈 + 1번 신규 엔드포인트만)

### 관련 메모리

- `project_shell_share_menu_intent.md` — 의도 + 7단계 + 백엔드 무변경 확인
- `feedback_never_delete_user_files.md` — 절대 규칙 (path-based, 복사/삭제 금지)
- `project_catchbox_identity_pivot.md` — UPnP/IPv6/터널 신뢰 메커니즘

---

_Last updated: 2026-05-22 · Phase 5 공유 메뉴 7단계 + 자동시작 B 옵션 확정_

---

## 16. ✅ Phase 5.5 — Cloudflare proxy via nip.io (2026-05-22 _완성·라이브_)

### 최종 동작 (라이브 상태)

```
[게스트 브라우저]
  ↓ https://qriqwopq.catchbox.co.kr/{shortKey}
[CF Worker]
  ↓ KV 조회 → 302 redirect to canonical /share/{token}?k=...  (같은 도메인 유지)
[게스트 브라우저]
  ↓ https://qriqwopq.catchbox.co.kr/share/qriqwopq?k=...
[CF Worker]
  ↓ passthrough pattern 매칭 (/share/{token}, /api/share/{token}, /api/v5/*, /static/*, /assets/*)
  ↓ fetch via nip.io: http://175-207-47-120.nip.io:8080/share/qriqwopq?k=...
[PC FastAPI :8080]
  ↓ share_files.html 200 OK
[CF Worker]
  ↓ 헤더 위생 + Location rewrite + X-CatchBox-Router: proxy
[게스트 브라우저] → 자물쇠 ✓ + catchbox.co.kr 유지 + 파일 그리드

[After — Phase 5.5]
게스트 → https://qriqwopq.catchbox.co.kr/I1leVQHE
   ↓ Worker fetch + proxy (302 안 따라가고 _다시 fetch_)
PC FastAPI → 200 OK HTML (절대 raw IP 박지 말 것)
   ↓ Worker proxy 응답 그대로
게스트 → catchbox.co.kr 유지, 자물쇠, HTTPS, IP 0 노출
```

### 한 번에 해결되는 것들

| 문제 | 해결 |
|---|---|
| URL 바에 raw IP 노출 | ✓ `qriqwopq.catchbox.co.kr` 유지 |
| "Not secure" 빨간 경고 | ✓ 자물쇠 아이콘 (CF TLS termination) |
| Mixed content 차단 | ✓ 모두 HTTPS |
| WebSocket `ws://` 차단 | ✓ `wss://` (Phase 6 채팅 전제) |
| 호스트 IP 노출 → DDoS/스캔 표적 | ✓ Cloudflare 가림 |
| PC TLS 인증서 관리 | ✓ 불필요 (CF 책임) |
| 통신사 SMS raw IP 필터링 | ✓ 도메인 통과 |
| 카톡 OG 미리보기 깨짐 | ✓ 정상 |
| PWA 설치 시 secure context | ✓ HTTPS 라 됨 |

### 비용 구조 (왜 가능한가)

**Cloudflare = "데이터 옮기는 회사" 가 아니라 "라우팅·보안 파는 회사"**:

```
KV (제어)        — 1000 쓰기/일, 10만 읽기/일 무료 / $5: 1M·10M /월
Workers (logic)  — 10만 req/일 무료 / $5: 1000만 req/월, $0.30/M 추가
대역폭 (data)    — 💥 _완전 무료 무제한_
```

스트리밍 100GB 파일도 Worker CPU ~5ms 만 사용. _request 만_ 카운트, 대역폭 0원.

**catchbox 라이브 모델 비용 비율** (PC 일일 활성 × ~25원):

| 활성 PC | 월 매출 | CF 비용 | 비율 |
|---|---|---|---|
| 1만 | 750만원 | $5 | **0.087%** |
| 10만 | 7,500만원 | ~$25 | 0.043% |
| 100만 | 7억 5천만원 | ~$200~500 | 0.07% |
| 1000만 | 75억 | ~$5,000 | 0.087% |

→ **모든 규모 0.1% 이하**. 디스코드 (매출 30~40% 인프라) 와 수익률 차원이 다름.

### 듀얼 모드 (반드시 유지)

| 영역 | URL | 비용 | 비고 |
|---|---|---|---|
| **LAN 내부** (폰↔PC 같은 와이파이) | `http://192.168.x.x:8080/mobile` | 0 (request X, 대역폭 X) | HTTP 그대로, 사용자 자신의 폰 |
| **외부 게스트** (낯선 사람 링크) | `https://qriqwopq.catchbox.co.kr/{token}` | request 만, 대역폭 0 | HTTPS 무조건 (신뢰감 = 전부) |

**⚠ LAN 트래픽을 CF 로 보내지 말 것** — 쓸데없이 request 차감 + 속도 저하. _듀얼 라우팅_ 유지.

### 외부 접속 티어 전략 (2026-05-22 사용자 확정)

99% 사용자는 _완전 무료_, 1% 만 _유료 구독_:

| 티어 | 방법 | 비용 (사용자) | 비용 (우리) |
|---|---|---|---|
| **1** | UPnP 자동 (iptime/ASUS/Netgear 90%) | 0 | 0 |
| **2** | 수동 포트포워딩 학습 | 0 | 0 |
| **3** | iptime 2만원 공유기 교체 (SKT/KT/LG 기본 UPnP 없는 경우) | 1회 2만원 | 0 |
| **4** | 우리 릴레이 서버 + Python WS 터널 + _월 구독료_ | 월 5천~1만원 | 우리 대역폭 부담 → _구독료 상쇄_ |

티어 4 만 우리 인프라 부담, _구독료로 흑자_. 99% 무료 + 1% 유료 = _마진 매우 양호_.

[[feedback_catchbox_trust_rule]] 정합: frp/SSH-R 같은 _해킹툴 카테고리_ 절대 X, _자체 구현 Python WS 터널_ 만.

### 구체 작업 (1~2일)

**1. Worker 수정** — `workers/catchbox-router/dist/index.js`

```javascript
// tryForward 개선
async function tryForward(origin, path, request) {
  const r = await fetch(`http://${origin}${path}`, {
    method: request.method,
    headers: filterHeaders(request.headers),
    body: request.body,
    redirect: "follow",  // ← 변경: PC 의 302 자동 따라가서 최종 응답만 proxy
    signal: ...
  });
  return new Response(r.body, {
    status: r.status,
    headers: filterResponseHeaders(r.headers)
  });
}

// 새 경로 핸들러 추가
if (path.startsWith("/file/") || path.startsWith("/thumb/") || path.startsWith("/ws/")) {
  return tryForward(kv.origin, path + url.search, request);
}

// WebSocket 업그레이드 처리 (Phase 6 채팅 대비)
if (request.headers.get("Upgrade") === "websocket") {
  return fetch(`ws://${kv.origin}${path}`, request);  // CF Workers 표준 WS proxy
}
```

**2. PC FastAPI 수정** = _불필요_ 로 판명
backend 가 _이미 깨끗_:
- `main.py:1421` `/share/{token}` = `FileResponse(share_files.html)` 200 (redirect 0건)
- `share_files.js:8` `BASE = location.host` (상대 호스트, raw IP 안 박음)
- 모든 OG URL = `https://catchbox.co.kr/...` (공개 도메인)

→ Phase 5.5 = _Worker 측 수정만_ 으로 완결.

**3. 발견된 1003 차단 + nip.io 우회**

첫 배포 시 production 깨짐 (403 + `error code: 1003`). 진단:
- Worker 코드 자체 정상 실행 (X-Catchbox-Router 헤더 확인)
- `cfOrigin;dur=0` = PC 까지 도달 못함
- **Cloudflare Workers 정책: raw IP fetch 차단** ([Workers Known Issues 공식 문서](https://developers.cloudflare.com/workers/platform/known-issues/#fetch-to-ip-addresses))

해결 — **nip.io wildcard DNS trick**:
```javascript
function ipToNipDomain(origin) {
  const [host, port] = origin.split(':');
  if (!/^(?:\d{1,3}\.){3}\d{1,3}$/.test(host)) return origin;
  const safeIp = host.replace(/\./g, '-');
  return port ? `${safeIp}.nip.io:${port}` : `${safeIp}.nip.io`;
}
// 175.207.47.120 → 175-207-47-120.nip.io
// CF 가 hostname 으로 인식 → 1003 안 뜸. nip.io 가 DNS 단계에서 원래 IP 로 해석.
```

**4. 발견된 share_files.js TOKEN 추출 문제 + 302 redirect**

short-key `/{key}` 로 접근하면 `share_files.js` 의 `TOKEN = pathParts[2]` 가 undefined → API 호출 깨짐. 해결: Worker 가 canonical URL 로 302:
```javascript
const canonical = `https://${token}.catchbox.co.kr/share/${token}?k=${encodeURIComponent(resolvedKey)}`;
return Response.redirect(canonical, 302);
```

**5. 테스트 (전부 ✓)**

- ✅ 기존 share 링크가 catchbox.co.kr 도메인 유지 (raw IP 안 보임)
- ✅ 자물쇠 ✓ (HTTPS)
- ✅ share_files.html + 파일 그리드 정상 표시
- ✅ Server-Timing: cfWorker;dur=10 (정상 응답)
- ✅ 폰 LAN 접속 (`192.168.0.7:8080/mobile`) 은 _그대로 LAN HTTP 직결_

**6. 배포 + 롤백**

```bash
cd workers/catchbox-router
npx wrangler deploy
# 최종 버전: 1eff0fb3-e735-4efb-ac06-a25185f6491c

# 롤백 (옵션 A — 로컬 백업)
copy /Y index.js.bak.20260521 index.js
npx wrangler deploy

# 롤백 (옵션 B — CF 대시보드)
# Workers & Pages → catchbox-router → Deployments → 이전 버전 → Rollback
```

### 절대 금지 (회귀 방지)

- ❌ **Cloudflare Tunnel** (`cloudflared`) — _무료 = 개인용 한정_ TOS. 100+ 비즈니스 사용자 = Business plan ($200+/월) 강제. catchbox 의 _라이브 수익 모델_ 과 정면 충돌. Workers + KV 가 정답.
- ❌ **Workers `fetch()` 로 raw IP URL** — 1003 차단 (공식). 반드시 `ipToNipDomain()` 같은 hostname wrapper 경유.
- ❌ **PC 측 raw IP 절대경로** HTML 안에 박지 말 것 — mixed content + IP 노출.

### 비용 모델 (검증)

```
nip.io DNS 쿼리       → $0 (100만 사용자 사용해도 무료)
Cloudflare 대역폭     → $0 (Workers/KV/proxy 모두 무료)
Cloudflare KV         → $5/월 paid (1M 쓰기 + 10M 읽기)
Cloudflare Workers req → 유일한 비용 변수
```

| 활성 PC | 월 매출 | 캐시 후 일일 Worker req | 월 CF 비용 |
|---|---|---|---|
| 1만 | 750만원 | ~750K | $5 |
| 10만 | 7500만원 | ~7.5M | $5~25 |
| 100만 | 7.5억 | ~75M | $200~500 |
| 1000만 | 75억 | ~750M | $5000+ |

매출 대비 0.07~0.1% (캐시 미적용 시 약 5~10배 증가).

### 후속 Phase

- ✅ **Phase 5.5b — WebP Sprite Sheet** (2026-05-22 완료, commits 532573d/add7159/cad3102/1e033c3) — _외부 AI 자문 Round 1+1.5+1.6 합의된 사양_:
  ```javascript
  const PHASE_5_5B_SPEC = {
    spriteThumbsPerPage: 50,        // 10×5 grid, 160px, ~350KB WebP
    thumbPixelSize: 160,
    webpQuality: 70,
    initialLoadStrategy: "B",       // /list?page=N&limit=50 응답에 sprite_url
    lazyLoadRootMargin: "500px",
    maxConcurrentSpriteFetches: 1,
    spriteTimeoutMs: 10000,
    fallbackPolicy: {
      spriteFail: "visible_tiles_individual_thumb",  // viewport ~10개만 폴백
      webpUnsupported: "jpeg_sprite",
      manifest: "paged_50_items",
    }
  };
  ```
  - Worker req 1000장 기준 `1015 → 25` (40배 감소)
  - 한국 보수적 환경 (50% 5년 폰 + 1Mbps LTE) 안전
  - 적용 범위: backend sprite endpoint + WebP 썸네일 + frontend CSS sprite + ZIP GET 방식 + ETag/immutable + ?k= 권한 검증
  - 자세히: `project_phase_5_5_full_proxy.md` _Phase 5.5b 섹션_
- **Phase 5** (탐색기 우클릭 공유 메뉴) — Phase 5.5 완성으로 _진행 가능 상태_. [[project_shell_share_menu_intent]]
- **Phase 6** (Chat-first 진입점) — Round 2 자문 진행 중. WSS 는 Phase 5.5 stub 으로 이미 준비됨.
- **Phase 5.5c** (자체 wildcard DNS, 1만+ PC 도달 시) — nip.io 외부 의존 제거. Bind/PowerDNS on Synology NAS or Vultr $6/월.

### 듀얼 모드 (반드시 유지)

| 영역 | URL | 비용 |
|---|---|---|
| LAN (폰 ↔ PC 같은 와이파이) | http://192.168.x.x:8080/mobile | 0 |
| 외부 게스트 | https://qriqwopq.catchbox.co.kr/{token} | Worker req만 |

**⚠ LAN 트래픽을 CF 통과시키면 쓸데없이 req 차감 + 속도 저하** — 절대 X.

### 외부 AI 자문 진행 중 (2026-05-22)

- **Round 1** — `C:\tmp\catchbox_phase_5_5_review_round1.zip` — 파일 처리 아키텍처 (path-only 검증 + 1000 URL → 묶음 가능성)
- **Round 2** (예정) — 캐시 튜닝, 비용 폭증 대응, chat-first vs album-first 효용 비교

### 관련 메모리

- `project_phase_5_5_full_proxy.md` — 완성 상세 (Worker 코드 변경 5곳 + 진단 시그니처)
- `feedback_cloudflare_workers_ip_fetch.md` — **절대 규칙**: raw IP fetch 금지 + nip.io 패턴 필수
- `project_cloudflare_cost_model.md` — Workers + KV + 무료 대역폭 비용 우위
- `project_catchbox_identity_pivot.md` — Tunnel TOS 회귀 금지 추가
- `project_shell_share_menu_intent.md` — Phase 5 (지금 진행 가능)
- `feedback_catchbox_trust_rule.md` — frp/SSH-R 금지
- `feedback_never_delete_user_files.md` — path-only 모델의 기반

---

_Last updated: 2026-05-22 · Phase 5.5 _완성_ — Workers + KV + nip.io HTTPS proxy 라이브. 1003 차단 우회 + canonical URL 302 + sub-resource passthrough. 후속: 5.5b 캐시 → 5 (공유 메뉴) → 6 (chat-first) → 5.5c (자체 DNS)_

