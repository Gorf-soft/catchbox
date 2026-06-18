# xlsx/xls 인앱 미리보기 (SheetJS)

오피스 미설치 사용자도 엑셀(.xlsx/.xls)을 앱 안에서 본다(시트 탭 + 표). **뷰어 전용**(편집 X).

- `xlsx-preview.js` — 우리 래퍼(커밋됨). `renderXlsx(arrayBuffer, host)`.
- `xlsx.full.min.js` — SheetJS 커뮤니티 빌드 (Apache-2.0). **gitignore** (881KB) → 아래로 복원.

## 복원 (clone 후 빌드 전 1회)

```bash
curl -L -o frontend/share/vendor/xlsx/xlsx.full.min.js \
  https://cdn.jsdelivr.net/npm/xlsx@0.18.5/dist/xlsx.full.min.js
```

lazy-load(이 문서 열 때만 스크립트 주입) → 시작 속도/메모리 영향 0.
