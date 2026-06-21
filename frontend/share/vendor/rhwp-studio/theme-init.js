// 🔴 2026-06-22 CatchBox 패치: rhwp-studio 다크모드 미완성(아이콘이 어두운 배경에 묻혀 안 보임)
//   → _라이트모드 강제_ (HOP 와 동일 · Word/한글식 흰 종이). 원본은 system/저장값을 따름.
//   재미러 시 덮어쓰이지 않게 scripts/mirror_rhwp_studio.sh 가 이 파일을 다시 써넣음.
(() => {
  const root = document.documentElement;
  const effective = 'light';
  const scheme = 'only light';
  root.dataset.themeMode = 'light';
  root.dataset.themeEffective = effective;
  root.style.colorScheme = scheme;
  const m1 = document.querySelector('meta[name="color-scheme"]'); if (m1) m1.setAttribute('content', scheme);
  const m2 = document.querySelector('meta[name="theme-color"]'); if (m2) m2.setAttribute('content', '#f5f5f5');
  // 번들이 localStorage 설정을 읽고 다시 다크로 돌리지 않게 _라이트로 시드_.
  try {
    const s = JSON.parse(localStorage.getItem('rhwp-settings') || '{}');
    s.theme = Object.assign({}, s.theme, { mode: 'light' });
    localStorage.setItem('rhwp-settings', JSON.stringify(s));
  } catch (e) {}
})();
