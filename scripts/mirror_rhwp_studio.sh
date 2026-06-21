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
# 🔤 함초롬(CDN webfont) → CatchBox 번들 폰트 치환 + 대표글꼴 프리셋 교체(오프라인 OK + 함초롬 제거).
#   재미러 시 빌드별로 패턴이 바뀔 수 있어 best-effort(0회면 경고).
python - "$DEST" <<'PYEOF' || echo "⚠️ 폰트 치환 스킵(python 없음/패턴 변경) — 수동 확인 필요"
import sys, glob
d = sys.argv[1]
js = glob.glob(d + "/assets/index-*.js")
if not js: sys.exit(0)
js = js[0]
s = open(js, encoding='utf-8').read()
repls = [
  ('var M=`https://cdn.jsdelivr.net/gh/projectnoonnu/noonfonts_2104@1.0/HANBatang.woff`,N=`https://cdn.jsdelivr.net/gh/projectnoonnu/noonfonts_four@1.0/HCRDotum.woff`',
   'var M=`fonts/NanumMyeongjo-Regular.woff2`,N=`fonts/Pretendard-Regular.woff2`'),
  ('file:M,format:`woff`', 'file:M,format:`woff2`'),
  ('file:N,format:`woff`', 'file:N,format:`woff2`'),
  ('{name:`함초롬`,korean:`함초롬바탕`,english:`함초롬바탕`,chinese:`함초롬바탕`,japanese:`함초롬바탕`,other:`함초롬바탕`,symbol:`함초롬바탕`,user:`함초롬바탕`}',
   '{name:`나눔명조`,korean:`나눔명조`,english:`나눔명조`,chinese:`나눔명조`,japanese:`나눔명조`,other:`나눔명조`,symbol:`나눔명조`,user:`나눔명조`}'),
  ('{name:`함초롬돋움`,korean:`함초롬돋움`,english:`함초롬돋움`,chinese:`함초롬돋움`,japanese:`함초롬돋움`,other:`함초롬돋움`,symbol:`함초롬돋움`,user:`함초롬돋움`}',
   '{name:`Pretendard`,korean:`Pretendard`,english:`Pretendard`,chinese:`Pretendard`,japanese:`Pretendard`,other:`Pretendard`,symbol:`Pretendard`,user:`Pretendard`}'),
  # 로컬글꼴 optgroup 을 대표글꼴 바로 뒤가 아니라 _맨 끝_에 append (정적 한글폰트가 상단에 오게 — 드롭다운이 하단으로 안 감)
  ('let n=this.fontName.querySelector(`optgroup[label="대표 글꼴"]`);n?.nextSibling?this.fontName.insertBefore(t,n.nextSibling):this.fontName.insertBefore(t,this.fontName.firstChild)',
   'this.fontName.appendChild(t)'),
]
for old, new in repls:
    if s.count(old) == 0:
        print("  ⚠️ 폰트치환 패턴 0회:", old[:30])
    s = s.replace(old, new)
open(js, 'w', encoding='utf-8').write(s)
print("  함초롬→CatchBox 폰트 치환 완료")
# index.html 정적 옵션에서 함초롬바탕/돋움 제거(상업이용 불가 — 기본 선택목록 제외, 설치자만 로컬글꼴로)
import os
idx = os.path.join(d, "index.html")
if os.path.exists(idx):
    ih = open(idx, encoding='utf-8').read()
    for opt in ['        <option value="함초롬바탕">함초롬바탕</option>\n',
                '        <option value="함초롬돋움">함초롬돋움</option>\n']:
        ih = ih.replace(opt, '')
    open(idx, 'w', encoding='utf-8').write(ih)
    print("  index.html 함초롬 기본옵션 제거")
PYEOF
echo "미러 완료: $(du -sh "$DEST" | cut -f1)"
