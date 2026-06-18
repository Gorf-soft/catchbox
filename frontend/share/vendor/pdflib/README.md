# PDF 도구 (pdf-lib)

PDF 합치기/분할/회전 — 100% 클라이언트(서버0, 캐치박스 무료 정체성). 검색량 최대어(PDF합치기 7.6만).

- `pdf-tools.js` — 우리 래퍼(커밋됨). `mergePdfs(buffers[])`, `extractPages(buf, pageNumbers[])`, `pdfPageCount(buf)`.
- `pdf-lib.min.js` — pdf-lib (MIT). **gitignore** (525KB) → 아래로 복원.

## 복원 (clone 후 빌드 전 1회)

```bash
curl -L -o frontend/share/vendor/pdflib/pdf-lib.min.js \
  https://cdn.jsdelivr.net/npm/pdf-lib@1.17.1/dist/pdf-lib.min.js
```

lazy-load(도구 쓸 때만 스크립트 주입) → 시작 속도/메모리 영향 0.
