# docx 인앱 미리보기 (mammoth.js)

오피스 미설치 사용자도 워드(.docx)를 앱 안에서 본다. **뷰어 전용**(편집 X).

- `docx-preview.js` — 우리 래퍼(커밋됨). `renderDocx(arrayBuffer, host)`.
- `mammoth.browser.min.js` — mammoth.js UMD 빌드 (MIT). **gitignore** (642KB) → 아래로 복원.

## 복원 (clone 후 빌드 전 1회)

```bash
curl -L -o frontend/share/vendor/docx/mammoth.browser.min.js \
  https://cdn.jsdelivr.net/npm/mammoth@1.8.0/mammoth.browser.min.js
```

lazy-load(이 문서 열 때만 스크립트 주입) → 시작 속도/메모리 영향 0.
