# rhwp (vendored) — HWP/HWPX 인앱 미리보기

`@rhwp/core` (MIT, © Edward Kim) — Rust + WebAssembly HWP/HWPX **뷰어**. 한글 안 깔려도 브라우저/WebView2 에서 HWP 를 렌더(페이지→SVG). 편집(`@rhwp/editor`)은 안 씀.

- 버전 핀: **0.7.15**
- 출처: npm `@rhwp/core` → `rhwp.js`, `rhwp_bg.wasm`, `LICENSE`
- 래퍼: `hwp-preview.js` (measureTextWidth 등록 + lazy init + 페이지별 SVG 렌더)
- 사용처: `views/doc-list-view.js` 의 `_openHwpPreview` (.hwp/.hwpx 클릭 시)

## 🔴 rhwp_bg.wasm 은 git 에서 제외됨 (바이너리 정책)

5.5MB WASM 바이너리라 커밋 안 함. 작업트리엔 있어야 빌드(build.py 가 frontend 통째 번들)에 포함됨.
없으면(클린 체크아웃 등) 아래로 복원:

```bash
cd C:/tmp && npm pack @rhwp/core@0.7.15
tar -xzf rhwp-core-0.7.15.tgz
cp package/rhwp_bg.wasm package/rhwp.js  C:/SearchMong/v1/frontend/share/vendor/rhwp/
```
