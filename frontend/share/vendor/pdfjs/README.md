# pdf.js (PDF 압축용 렌더러)

PDF 압축(래스터화)에서 각 페이지를 캔버스에 렌더하는 데 사용. 압축 로직은 `../pdflib/pdf-tools.js`의 `compressPdf`.

- `pdf.min.js` (377KB) + `pdf.worker.min.js` (1.1MB) — pdfjs-dist 3.11.174 legacy UMD (Apache-2.0). **gitignore** → 복원.

## 복원 (clone 후 빌드 전 1회)

```bash
curl -L -o frontend/share/vendor/pdfjs/pdf.min.js \
  https://cdn.jsdelivr.net/npm/pdfjs-dist@3.11.174/legacy/build/pdf.min.js
curl -L -o frontend/share/vendor/pdfjs/pdf.worker.min.js \
  https://cdn.jsdelivr.net/npm/pdfjs-dist@3.11.174/legacy/build/pdf.worker.min.js
```

lazy-load(압축 쓸 때만) → 시작 속도/메모리 영향 0.
