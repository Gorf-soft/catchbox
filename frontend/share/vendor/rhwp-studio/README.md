# rhwp-studio (vendored) — 한글(HWP/HWPX) 풀 편집기

캐치박스 HWP 뷰어를 _대체_하는 임베드 편집기. iframe(`/rhwp/`)으로 띄우고 `@rhwp/editor`(../rhwp-editor)
래퍼의 `loadFile`/`exportHwp`(postMessage)로 제어. 오프라인·외부의존0(자체 호스팅).

- 소스/라이선스: https://github.com/edwardkim/rhwp — **MIT** (Edward Kim). LICENSE 는 THIRD_PARTY 참조.
- 배포본: https://edwardkim.github.io/rhwp/ (v0.7.x)
- 🔴 **큰 바이너리(`fonts/*.woff2`, `assets/*.wasm`, 총 ~28MB)는 .gitignore 제외** — 복원:
  ```
  bash scripts/mirror_rhwp_studio.sh
  ```
- `registerSW.js` 는 _의도적으로 비움_(임베드 시 서비스워커 불필요·iframe 충돌 방지).
