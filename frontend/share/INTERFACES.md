# 캐치박스 공유 앨범 v6 — 인터페이스 정의

> **Phase A 산출물** (코드 X, 문서 1개).
> 모든 Phase 의 _참고 진실의 원천_. 인터페이스 바뀌면 _여기 먼저_ 수정.

---

## 🌟 정체성 (사용자 슬로건)

> **"카톡 30년 전 SXGA 인질에서 → 캐치박스 4K 원본앨범 시대로."**

---

## 0. 정책 결정 (사용자 확정)

| # | 정책 | 값 |
|---|---|---|
| 1 | OG description | **정적** — 모든 share 동일 (`캐치박스 4K 원본앨범 / 사진도 영상도, / 찍은 그대로 공유하세요`) |
| 2 | OG title | **동적** — `{폴더명} · {시작일}~{종료일} 📷` |
| 3 | OG image (sprite) | 1280×640 (2:1) · 1~6장 · WebP Q85 · ~80~150 KB · _4K 정체성 시각 증명_ |
| 4 | 카피 풀 (5분기 55개) | **폐기** — Phase E 에서 코드 정리 |
| 5 | 용량/파일수 표시 | **없음** — KV payload 최소화 |
| 6 | KV TTL | **무제한** — 옛 7일 자동 만료 폐기 |
| 7 | KV 정리 | **공유 link 파기 시 DELETE 만** — 개인정보보호법 정합 |
| 8 | 카톡 캐시 후 | 카톡 캐시는 그대로, 클릭하면 `/expired` 안내 |
| 9 | 댓글/좋아요 저장 | PC 파일 (jsonl) + WS broadcast (KV X) |
| 10 | 게스트 식별 | cookie 닉네임 30일 |
| 11 | 영상 코덱 변환 | ffmpeg essentials (lazy + cache) |
| 12 | 원본 화질 | **압축 X** — 폰/카메라 원본 그대로 전송 |
| 13 | 핀치 줌 | **무한** (4K 사진은 4000px 까지) |
| 14 | 하위 폴더 | **1 단계만** — 더 깊이 들어가지 않음 |
| 15 | 댓글 답글 | **무한 꼬리** |
| 16 | 차별화 배지 | **없음** — 눈뽕이 마케팅 |

---

## 1. api-client.js 메서드 시그니처

모든 메서드 `Promise<T>` 반환. 에러는 `throw`.

### 폴더 / 메타

```typescript
api.getMeta(token: string, key: string): Promise<AlbumMeta>
// 응답: { folder, dateRange, allowUpload, hasPassword, photos: PhotoMeta[], subfolders: Subfolder[] }

api.getSubfolder(token: string, key: string, subId: string): Promise<{ photos: PhotoMeta[] }>

api.createSubfolder(token: string, key: string, name: string): Promise<Subfolder>
// 게스트도 가능 (사용자 결정 "여러 사람이 사진 올려도 표지에 안 섞임")
```

### 사진 / 영상 URL (download-handler.js 와 연동)

```typescript
api.getPhotoUrl(token: string, key: string, photoId: string): string
// 원본 4K (압축 0). content-disposition: inline → 브라우저 표시

api.getPhotoUrlOriginal(token: string, key: string, photoId: string): string
// 저장용 (content-disposition: attachment + 차단 회피 헤더)

api.getThumbUrl(token: string, key: string, photoId: string, size: number): string
// 격자용 lazy 썸네일 (400/800px)

api.getVideoStreamUrl(token: string, key: string, vidId: string): string
// HEVC 자동 변환 (lazy + cache)

api.getVideoSpriteUrl(token: string, key: string, vidId: string): string
// 영상 다중 sprite (다이얼·격자 오버레이용)
```

### 다운로드

```typescript
api.downloadPhoto(token: string, key: string, photoId: string): Promise<void>
// download-handler.js 의 Chrome 차단 회피 로직

api.downloadZip(token: string, key: string, photoIds?: string[]): Promise<void>
// 전체 또는 선택 (큰 파일 자동 chunked)
```

### 업로드 (allow_upload=true 만)

```typescript
api.upload(
  token: string, key: string,
  files: File[],
  options: { subfolderId?: string; onProgress?: Function; }
): Promise<UploadResult>
// lib/uploader.js UnifiedUploader 재사용
// 모든 환경 (모바일/PC) 동일 인터페이스
```

### 소셜 (Phase 5 신규)

```typescript
api.addReaction(token, key, photoId): Promise<{ count: number }>
api.removeReaction(token, key, photoId): Promise<{ count: number }>

api.postComment(
  token, key, photoId, text,
  options: { parentId?: string; }
): Promise<Comment>

api.deleteComment(token, key, commentId): Promise<void>
// 게스트 본인 댓글만 (guestId 검증)

api.getSocialFeed(token, key): Promise<{
  reactions: { [photoId]: { count, mine: boolean } },
  comments:  { [photoId]: Comment[] }
}>
// 댓글기록 모아보기 (구글 포토 식)
```

### 게스트 식별

```typescript
api.getGuestId(): string
// localStorage 의 guestId, 없으면 자동 생성

api.getGuestName(): string | null
api.setGuestName(name: string): void
// cookie 30일 (catchbox_guest_name)
```

### WS

```typescript
api.subscribeWS(
  token: string, key: string,
  onMessage: (msg: WSMessage) => void
): () => void  // unsubscribe
```

---

## 2. State Store 키

```typescript
interface AlbumState {
  // 환경 (init 1회)
  env: {
    isMobile: boolean;
    isTablet: boolean;
    isPC: boolean;
    isKakaoWebview: boolean;
    isiOS: boolean;
    hasTouch: boolean;
    screenWidth: number;
  };

  // 현재 뷰
  view: 'cover' | 'grid' | 'fullscreen' | 'comments';

  // 폴더 메타 (api.getMeta 결과)
  token: string;
  key: string;
  folderName: string;       // "벚꽃여행"
  dateRange: string;        // "24년 10월 2일~6일"
  allowUpload: boolean;
  hasPassword: boolean;

  // 사진/영상 데이터
  photos: PhotoMeta[];
  subfolders: Subfolder[];
  currentSubfolder: string | null;

  // 풀스크린
  currentPhotoIdx: number;
  zoomLevel: number;        // 1.0 = 원본, 4.0 = 4배 (무한)

  // 게스트
  guestId: string;
  guestName: string | null;

  // 소셜
  reactions: { [photoId: string]: { count: number; mine: boolean } };
  comments:  { [photoId: string]: Comment[] };
  socialFeedLoaded: boolean;

  // UI 상태
  uiVisible: boolean;       // 헤더/푸터 표시
  selectMode: boolean;
  selected: Set<string>;    // photoId
  scrollDirection: 'up' | 'down' | 'idle';
  commentSheetOpen: boolean;
  commentSheetPhotoId: string | null;
}
```

### 타입 정의

```typescript
interface PhotoMeta {
  id: string;              // 안정 ID (path 해시)
  path: string;            // 상대 path (호스트 PC 안)
  type: 'photo' | 'video';
  width: number;
  height: number;
  duration?: number;       // 영상만 (초)
  bytes: number;
  taken_at?: number;       // EXIF (Unix ts)
  modified_at: number;     // 파일 mtime
}

interface Subfolder {
  id: string;
  name: string;
  photoCount: number;
  previewPhotos: { id: string; path: string }[];  // 첫 4장
}

interface Comment {
  id: string;
  ts: number;
  guestId: string;
  guestName: string;
  text: string;
  parentId?: string;       // 답글 꼬리
  deleted?: boolean;
}

type WSMessage =
  | { type: 'share_reaction'; message: ReactionEvent }
  | { type: 'share_comment'; message: CommentEvent }
  | { type: 'share_visit'; message: VisitEvent };
```

---

## 3. Backend API 라우트

### 기존 (유지)

- `GET /api/share/{token}/feed?k={key}` — 파일 리스트
- `GET /api/share/{token}/list?k={key}&page=N&limit=50` — 페이지네이션
- `GET /api/share/{token}/info?k={key}` — 메타
- `POST /api/v5/share/upload` — 업로드 (allow_upload)
- `POST /api/v5/share/verify-password`
- `POST /api/v5/share/knock/request`
- `GET /api/v5/share/knock/status`

### 신규 (Phase 5 — 공유 앨범 v6)

```
GET  /api/v5/share/album/meta?token=&key=
  → { folder, dateRange, allowUpload, hasPassword, photoCount, videoCount }

GET  /api/v5/share/album/subfolders?token=&key=
  → [{ id, name, photoCount, previewPhotos: [first 4] }, ...]

POST /api/v5/share/album/subfolder
  body: { token, key, name }
  → { id, name }

GET  /api/v5/share/album/photos?token=&key=&subfolder=&page=&limit=
  → { photos: [{ id, path, type, width, height, duration?, bytes, taken_at }], hasMore }
```

### 소셜 (Phase 5 신규)

```
GET    /api/v5/share/social/feed?token=&key=
  → { reactions: {...}, comments: {...} }
  헤더: X-Guest-Id (mine 판정)

POST   /api/v5/share/social/reaction
  body: { token, key, photoId, action: 'add'|'remove' }
  헤더: X-Guest-Id, X-Guest-Name
  → { count: number }
  side effect: catchbox_share_social.jsonl append + WS broadcast

POST   /api/v5/share/social/comment
  body: { token, key, photoId, text, parentId? }
  헤더: X-Guest-Id, X-Guest-Name
  → Comment
  side effect: catchbox_share_social.jsonl append + WS broadcast

DELETE /api/v5/share/social/comment/{id}
  헤더: X-Guest-Id (작성자만)
  → { ok }
```

### 다운로드 / 스트리밍

```
GET /file/{token}/{photoPath}?k={key}
  → 원본 (사용자 결정: 압축 X)
  Content-Disposition: inline

GET /file/{token}/{photoPath}?k={key}&download=1
  → 원본 + download-handler 헤더 (Chrome 차단 회피)

GET /thumb/{token}/{photoPath}?k={key}&size=400|800
  → 격자용 썸네일

GET /video/{token}/{path}?k={key}
  → HEVC 자동 변환 (lazy + cache)

GET /video-sprite/{token}/{path}?k={key}
  → 영상 다중 sprite (영상 길이 따라 N장)

GET /zip/{token}?k={key}&photos=id1,id2,...
  → 선택 ZIP (전체면 photos 생략)
```

---

## 4. WS 이벤트 타입

`catchlink_new` broadcast 의 새 `message.type`:

```typescript
// 좋아요
{
  type: 'share_reaction',
  message: {
    id: string;
    ts: number;
    token: string;
    key: string;
    photoId: string;
    photoPath: string;        // 트레이뷰 썸네일용
    guestId: string;
    guestName: string;
    action: 'add' | 'remove';
  }
}

// 댓글
{
  type: 'share_comment',
  message: {
    id: string;
    ts: number;
    token: string;
    key: string;
    photoId: string;
    photoPath: string;
    guestId: string;
    guestName: string;
    text: string;
    parentId?: string;        // 답글 꼬리
  }
}

// 방문 (옵션 — Phase 6)
{
  type: 'share_visit',
  message: {
    ts: number;
    token: string;
    key: string;
    guestId: string;
    guestName: string;
  }
}
```

---

## 5. 모듈 의존성 다이어그램

```
index.html
  ├── core/api-client.js              ← 모든 fetch
  ├── core/state-store.js             ← 단일 진실의 원천
  ├── core/view-router.js             ← cover/grid/fullscreen/comments 전환
  └── (init) → bootstrap

bootstrap
  ├── api.getMeta() → state.set(meta)
  ├── view-router.decideInitial(state) → cover-view 활성
  └── api.subscribeWS() → notification-manager

────────────────────────────

header-bar.js
  ├── read: state.folderName, state.env
  └── emit: view-router.toggleMenu(), select-mode.start(), comment-feed.open()

floating-menu.js
  ├── subscribe: scroll-detector.direction
  └── show only when 'up'

scroll-detector.js
  ├── window.scroll event
  └── state.set({ scrollDirection })

auto-hide-controller.js
  ├── timer 3초
  └── state.set({ uiVisible: false })

guest-identity.js
  ├── localStorage / cookie 읽기/쓰기
  └── state.set({ guestId, guestName })

notification-manager.js
  ├── subscribe: api.subscribeWS
  └── on share_reaction / share_comment → state.set(reactions / comments)

select-mode.js
  ├── state.set({ selectMode: true })
  └── grid-view 가 selected Set 표시

subfolder-store.js
  ├── api.getSubfolder
  └── state.set({ photos })

────────────────────────────

views/cover-view.js
  ├── render: 표지 사진 + 폴더명 + 날짜 + 배지 + 사진추가/앨범추가 + 하위폴더 grid
  ├── uses: subfolder-tile, share-info badges
  └── scroll ↓ → view-router.switch('grid')

views/grid-view.js
  ├── render: 격자 (가로 2/줄, 세로 4/줄)
  ├── uses: thumb-grid-cell, date-divider, video-sprite
  ├── 클릭 → view-router.switch('fullscreen', photoIdx)
  └── 스크롤 ↑ → floating-menu visible

views/fullscreen-view.js
  ├── render: 원본 사진 + 다이얼 + 헤더 + 우하단 ❤️ 💬 카운터
  ├── uses: photo-strip, dial-strip, resolution-badge, pinch-zoom,
  │         media-player, reaction-button, reaction-counter, comment-sheet
  ├── swipe / 화살표 키 → currentPhotoIdx 갱신
  └── ❤️ 더블탭 → reaction-button.toggle

────────────────────────────

components/photo-strip.js
  ├── CSS scroll-snap (가로 swipe)
  └── IntersectionObserver → state.currentPhotoIdx

components/dial-strip.js
  ├── 모바일 = 가로 / PC = 세로 (media query)
  ├── 양방향 scroll 동기화 with photo-strip
  └── 노란 테두리 = 현재

components/media-player.js
  ├── codec 검사
  └── HEVC → /video/{...} (lazy transcode)

components/reaction-button.js
  ├── 클릭 / 더블탭 사진 → api.addReaction / removeReaction
  └── optimistic update + WS 확인

components/comment-sheet.js
  ├── 모바일 = 우→좌 슬라이딩 풀스크린
  ├── PC = 우측 사이드
  ├── 헤더: [× 닫기] + 폴더명
  └── uses: comment-thread, comment-input, comments-feed

components/comment-thread.js
  ├── 무한 답글 꼬리 (parentId 트리)
  └── 들여쓰기 시각

components/comments-feed.js
  ├── 모든 사진의 댓글/좋아요 시간 역순
  └── 사진 썸네일 옆 댓글 텍스트

components/upload-modal.js
  └── lib/uploader.js UnifiedUploader 재사용

components/download-handler.js
  └── 옛 share_files.js 의 Chrome 차단 회피 로직 그대로 이전

components/pinch-zoom.js
  ├── PointerEvent + transform: scale()
  └── 최대 = 원본 native pixel ratio (4000px = 4배 가능)

components/resolution-badge.js
  └── [3000×4000 ℹ️] 표기 (사진/영상 모두)

components/subfolder-tile.js
  ├── 4장 미니 grid 미리보기
  └── 클릭 → state.currentSubfolder + view-router.switch('grid')

────────────────────────────

styles/responsive.css
  @media (max-width: 768px) → 모바일 layout
  @media (min-width: 769px) → PC layout
  @media (max-width: 380px) → 아이폰 미니 [≡] 햄버거
```

---

## 6. 파일 저장 구조 (PC backend)

```
data/
├── catchbox_share.json                # share_store_v5 (기존)
├── catchbox_share_social.jsonl  🆕   # 댓글/좋아요 append-only
├── catchbox_share_subfolders.jsonl 🆕 # 하위 폴더 메타
└── catchbox_share_guests.json   🆕   # guestId → guestName 매핑
```

### catchbox_share_social.jsonl 포맷

```jsonl
{"type":"reaction","id":"r_xxx","ts":1779999000,"token":"c0l18fhh","key":"b9IvS1Mc","photoId":"p_abc","guestId":"g_xyz","guestName":"영희","action":"add"}
{"type":"comment","id":"c_xxx","ts":1779999100,"token":"c0l18fhh","key":"b9IvS1Mc","photoId":"p_abc","guestId":"g_xyz","guestName":"영희","text":"예쁘다 ㅎㅎ"}
{"type":"comment","id":"c_yyy","ts":1779999200,"token":"c0l18fhh","key":"b9IvS1Mc","photoId":"p_abc","guestId":"g_zzz","guestName":"한성욱","text":"고마워요","parentId":"c_xxx"}
```

→ catchlink jsonl 패턴 100% 동일 (검증된 구조 재사용)

---

## 7. KV 정책 (사용자 결정)

| 항목 | 옛 (v5) | 새 (v6) |
|---|---|---|
| TTL | 86400 * 7 (7일) | **무한** (`expirationTtl` 생략) |
| 정리 | 자동 만료 | **공유 link 파기 시 DELETE 만** |
| 개인정보 | 7일 후 자동 삭제 | **수동 삭제 + 사용자 통제** (개인정보보호법 정합) |
| 카톡 캐시 후 | 우리 KV 삭제 → 카드 깨짐 | 카톡 캐시 그대로 → 클릭 시 `/expired` 안내 |

### KV payload v6

```json
{
  "folder": "벚꽃여행",
  "date_range": "24년 10월 2일~6일",
  "thumb_b64": "<sprite 1280x640 6장 WebP Q85, ~80~150KB>"
}
```

옛 필드 (`count`, `size_mb`, `type`, `copy`) **제거**.

---

## 8. OG 메타 v6 — Worker 응답

```html
<meta property="og:title"       content="벚꽃여행 · 24년 10월 2일~6일 📷">
<meta property="og:description" content="캐치박스 4K 원본앨범
사진도 영상도,
찍은 그대로 공유하세요.">
<meta property="og:image"       content="https://catchbox.co.kr/og-image/{token}/{key}">
<meta property="og:image:width"  content="1280">
<meta property="og:image:height" content="640">
<meta property="og:url"         content="https://catchbox.co.kr/s/{token}?k={key}">
<meta property="og:site_name"   content="캐치박스">
<meta name="twitter:card"       content="summary_large_image">
```

`og:image:width` + 1280×640 (2:1) → 카톡 `summary_large_image` 큰 카드 자동 트리거.

---

## 9. 화질 정책 — 사용자 결정

| 영역 | 처리 |
|---|---|
| **원본 사진** | 압축 X. 폰 4000×3000 그대로 전송 |
| **격자 썸네일** | 400px / 800px WebP (lazy, ratio 유지) |
| **풀스크린** | 원본 직접 표시 (썸네일 X) |
| **핀치 줌 한도** | _원본 native pixel ratio_ (4000px 사진 = 4배 zoom) |
| **OG sprite** | **1280×640 WebP Q85** (한급 ↑) |
| **다이얼 미니 썸네일** | 100px × 60px (작아도 인식 가능) |
| **영상 sprite** | 4장 — 영상 길이 0~30s = 1장, 30s~3분 = 2장, 3분+ = 4장 |
| **하위 폴더 미리보기** | 첫 4장 × 200px 미니 grid |

---

## 10. 라우팅 / Phase 적용 순서

| Phase | 작업 | 의존성 |
|---|---|---|
| A | INTERFACES.md (이 문서) | — |
| B | Skeleton 폴더 + stub | A |
| C-1 | CoverView | B |
| C-2 | GridView | B |
| C-3 | FullscreenView | B |
| C-4 | 댓글/좋아요 | B + backend social API |
| D | ffmpeg essentials + HEVC + 영상 sprite | — (병렬 가능) |
| E | OG v6 + 카피 풀 폐기 + 화질 한급 + KV TTL 무한 | — (병렬 가능) |
| F | WS 통합 + 베타 검증 | A~E 전부 |

---

## 부록 A. 카톡 모방 폐기 시점

| 항목 | 옛 결정 | 새 결정 |
|---|---|---|
| 카톡 모방 100% | 했음 (v3) | **폐기** (v6 — 구글 포토 기반) |
| 5 버튼 자리 = ⬇⬆🗑✨⋯ | 카톡 매칭 | ❌ |
| 5 버튼 자리 = ❤️💬⬆⬇⋯ | **확정** | ✅ |
| 영상으로 만들기 pill | 제거 | 영구 제거 |
| 이미지 편집 (꾸미기) | 제거 | 영구 제거 |
| 광고/배너 | 0 | 0 |
| 차별화 배지 | — | **0** (사용자 명시 "눈뽕이 마케팅") |

## 부록 B. 캐치박스 정체성 3 슬로건

> **1. "캐치박스 4K 원본앨범"** (대표 슬로건, 모든 OG)
> 
> **2. "사진도 영상도, 찍은 그대로 공유하세요."** (OG description 고정)
> 
> **3. "카톡에 없는 3가지: 업로드, 댓글, 좋아요."** (FAQ / 랜딩)

---

_Last updated: 2026-05-29 · Phase A 완료_
