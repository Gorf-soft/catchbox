#!/usr/bin/env bash
# rhwp-studio(한글 편집기) 배포본 미러 — 큰 바이너리(폰트·WASM)는 git 제외라 이 스크립트로 복원.
#   소스/라이선스: https://github.com/edwardkim/rhwp (MIT). 배포본: https://edwardkim.github.io/rhwp/
set -e
DEST="$(cd "$(dirname "$0")/.." && pwd)/frontend/share/vendor/rhwp-studio"
BASE="https://edwardkim.github.io/rhwp"
mkdir -p "$DEST"
dl(){ local f="$1"; [ -f "$DEST/$f" ] && return 0; mkdir -p "$DEST/$(dirname "$f")"; curl -s -L -o "$DEST/$f" "$BASE/$f" || true; }
# 1차: SW precache 목록
curl -s "$BASE/sw.js" | grep -oE "(assets|fonts|icons|images)/[^\"]+\.(js|css|wasm|woff2|png|svg)|index\.html|theme-init\.js|manifest\.webmanifest|favicon\.ico|rhwp\.js" | sort -u | while read -r f; do dl "$f"; done
# 2차: 받은 index.html + JS/CSS 안의 /rhwp/ 절대참조 재스캔(canvaskit wasm·아이콘 스프라이트 등 누락분)
for i in 1 2; do
  grep -ohrE "/rhwp/[A-Za-z0-9_./-]+\.(js|css|wasm|woff2|png|svg|json|ico)|url\(/rhwp/[^)]+\)" "$DEST"/index.html "$DEST"/assets/*.js "$DEST"/assets/*.css 2>/dev/null \
    | sed -E 's/url\((\/rhwp\/[^)]+)\)/\1/; s#^/rhwp/##' | sort -u | while read -r f; do dl "$f"; done
done
# 🔴 SW 무력화(임베드 시 불필요·iframe 충돌 방지)
echo "/* CatchBox: rhwp-studio 임베드 — 서비스워커 비활성화 */" > "$DEST/registerSW.js"
# 🔴 다크모드 미완성(아이콘 묻힘) → 라이트 강제(CatchBox 임베드용).
cat > "$DEST/theme-init.js" <<'TJS'
(() => {
  const root = document.documentElement;
  root.dataset.themeMode='light'; root.dataset.themeEffective='light'; root.style.colorScheme='only light';
  const m1=document.querySelector('meta[name="color-scheme"]'); if(m1)m1.setAttribute('content','only light');
  const m2=document.querySelector('meta[name="theme-color"]'); if(m2)m2.setAttribute('content','#f5f5f5');
  try{const s=JSON.parse(localStorage.getItem('rhwp-settings')||'{}');s.theme=Object.assign({},s.theme,{mode:'light'});localStorage.setItem('rhwp-settings',JSON.stringify(s));}catch(e){}
})();
TJS
# 🔤 로컬 글꼴 — studio 내장 감지함수(detect/get/supported, 빌드별 난독화 이름)를 window.__rhwpFonts 로
#   노출(CatchBox 가 queryLocalFonts 폴리필 주입 후 자동감지 호출). 재미러 시 이름이 바뀌므로 _동적 추출_.
JS=$(ls "$DEST"/assets/index-*.js 2>/dev/null | head -1)
if [ -n "$JS" ] && ! grep -q "__rhwpFonts" "$JS"; then
  DET=$(grep -oE "async function [A-Za-z0-9_$]+\(\)\{if\([A-Za-z0-9_$]+\)return [A-Za-z0-9_$]+;if\(!" "$JS" | grep -oE "function [A-Za-z0-9_$]+" | sed 's/function //' | head -1)
  GET=$(grep -oE "function [A-Za-z0-9_$]+\(\)\{return [A-Za-z0-9_$]+\?\?\[\]\}" "$JS" | grep -oE "function [A-Za-z0-9_$]+" | sed 's/function //' | head -1)
  SUP=$(grep -oE "function [A-Za-z0-9_$]+\(\)\{return typeof window.queryLocalFonts==" "$JS" | grep -oE "function [A-Za-z0-9_$]+" | sed 's/function //' | head -1)
  if [ -n "$DET" ] && [ -n "$GET" ] && [ -n "$SUP" ]; then
    printf '\n;try{window.__rhwpFonts={detect:%s,get:%s,supported:%s}}catch(e){}\n' "$DET" "$GET" "$SUP" >> "$JS"
    echo "로컬글꼴 노출 패치: detect=$DET get=$GET supported=$SUP"
  else
    echo "⚠️ 로컬글꼴 함수명 추출 실패 — doc-list-view _enableLocalFonts 가 작동하려면 수동 패치 필요"
  fi
fi
echo "미러 완료: $(du -sh "$DEST" | cut -f1)"
