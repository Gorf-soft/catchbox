#!/usr/bin/env bash
# rhwp-studio(한글 편집기) 배포본 미러 — 큰 바이너리(폰트·WASM)는 git 제외라 이 스크립트로 복원.
#   소스/라이선스: https://github.com/edwardkim/rhwp (MIT). 배포본: https://edwardkim.github.io/rhwp/
set -e
DEST="$(dirname "$0")/../frontend/share/vendor/rhwp-studio"
BASE="https://edwardkim.github.io/rhwp"
mkdir -p "$DEST/assets" "$DEST/fonts" "$DEST/icons"
SWLIST=$(curl -s "$BASE/sw.js" | grep -oE "(assets|fonts|icons)/[^\"]+\.(js|css|wasm|woff2|png)|index\.html|theme-init\.js|manifest\.webmanifest|favicon\.ico|rhwp\.js")
MAINJS=$(curl -s "$BASE/" | grep -oE "assets/index-[A-Za-z0-9_-]+\.js" | head -1)
WASMS=$(curl -s "$BASE/$MAINJS" | grep -oE "assets/[A-Za-z0-9_-]+\.(wasm|js)")
printf "%s\n%s\n" "$SWLIST" "$WASMS" | sort -u | grep -v '^$' | while IFS= read -r f; do
  mkdir -p "$DEST/$(dirname "$f")"; curl -s -L -o "$DEST/$f" "$BASE/$f"
done
# 🔴 SW 무력화(임베드 시 불필요·iframe 충돌 방지)
echo "/* CatchBox: rhwp-studio 임베드 — 서비스워커 비활성화 */" > "$DEST/registerSW.js"
echo "미러 완료: $(du -sh "$DEST" | cut -f1)"
# 🔴 다크모드 미완성(아이콘 묻힘) → 라이트 강제(CatchBox 임베드용). 위 미러가 원본 theme-init 을 받으므로 덮어씀.
cat > "$DEST/theme-init.js" <<'TJS'
(() => {
  const root = document.documentElement;
  root.dataset.themeMode = 'light'; root.dataset.themeEffective = 'light';
  root.style.colorScheme = 'only light';
  const m1 = document.querySelector('meta[name="color-scheme"]'); if (m1) m1.setAttribute('content','only light');
  const m2 = document.querySelector('meta[name="theme-color"]'); if (m2) m2.setAttribute('content','#f5f5f5');
  try { const s = JSON.parse(localStorage.getItem('rhwp-settings')||'{}'); s.theme=Object.assign({},s.theme,{mode:'light'}); localStorage.setItem('rhwp-settings',JSON.stringify(s)); } catch(e){}
})();
TJS
