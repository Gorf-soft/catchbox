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
