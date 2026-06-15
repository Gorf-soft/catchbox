/**
 * core/justified-layout.js — Flickr 식 row-justified 격자 알고리즘.
 *
 * 사용자 요청 (2026-05-29): Flickr justified-layout 적용. 라이브러리 자체는
 * browserify UMD 라 ES module 환경 통합 번거로워 동일 알고리즘 직접 작성.
 * 30~50줄 + 검증된 로직.
 *
 *   const result = justifiedLayout(items, {
 *     containerWidth: 1200,
 *     targetRowHeight: 280,
 *     gap: 4,
 *     maxRowHeight: 420,    // 마지막 row 가 너무 커지지 않게
 *   });
 *   // result.boxes = [{x, y, w, h, index}, ...]
 *   // result.containerHeight = number
 *
 * items: { width, height } 또는 { aspectRatio: number } 의 배열.
 *
 * 알고리즘:
 *   1. 현재 row 에 사진 누적
 *   2. row 의 자연 너비 (Σ(aspectRatio × targetRowHeight) + gaps) 가 containerWidth 도달/초과 시 row 마감
 *   3. row 의 실제 row-height = (containerWidth - gaps) / Σ(aspectRatio)
 *   4. 각 사진 width = rowHeight × aspectRatio
 *   5. 마지막 _불완전 row_ 는 maxRowHeight 까지 (Flickr 의 widow handling 유사)
 *
 * 모바일 1열 모드: 자동으로 사진 하나당 하나의 row 가 됨 (targetRowHeight 보다 가로 좁아서).
 */

export function justifiedLayout(items, options = {}) {
  const containerWidth = options.containerWidth || 1200;
  const targetRowHeight = options.targetRowHeight || 280;
  const gap = options.gap ?? 4;
  const maxRowHeight = options.maxRowHeight || Math.round(targetRowHeight * 1.5);
  const minRowHeight = options.minRowHeight || Math.round(targetRowHeight * 0.7);
  // Phase G-4 (2026-05-29 ChatGPT Codex 권장): 모바일 row 최대 N장 강제.
  //   targetRowHeight 만으론 보장 불가. 모바일에서 maxItemsPerRow: 2 로 깔끔히 컷.
  const maxItemsPerRow = options.maxItemsPerRow || 0;   // 0 = 무제한
  // 2026-05-30 (사용자 보고): "30% 정도는 1줄에 1개씩 보여줬으면"
  //   가로 (16:9 영상 등) cell 은 2개 묶으면 너무 작아져 보임.
  //   aspect ratio >= wideRatioThreshold 면 _단독 row_.
  //   세로 사진 (aspect < 1) 은 그대로 묶음 — 자연 패턴 유지.
  const wideRatioThreshold = options.wideRatioThreshold || 0;  // 0 = 비활성
  // 2026-06-06: 마지막(불완전) row 를 _자연 폭·좌측 정렬_ (구글포토식). 허브 전용.
  //   false(공유앨범) = 옛 동작: 마지막 셀을 containerWidth 까지 늘려 꽉 채움.
  const naturalLastRow = options.naturalLastRow || false;

  const boxes = [];
  let row = [];
  let y = 0;

  function ratioOf(it) {
    if (typeof it.aspectRatio === "number" && it.aspectRatio > 0) return it.aspectRatio;
    if (it.width && it.height && it.width > 0 && it.height > 0) {
      return it.width / it.height;
    }
    // 미상: 4:3 가정
    return 4 / 3;
  }

  function flushRow(isLast = false) {
    if (row.length === 0) return;
    const totalGap = gap * (row.length - 1);
    const ratioSum = row.reduce((s, it) => s + ratioOf(it.item), 0);
    if (ratioSum <= 0) return;

    let rowHeight;
    // 🔴 2026-06-16 버그fix: rowHeight 가 maxRowHeight 로 _깎이면_ 자연폭이 containerWidth 를 못 채움
    //   → 그런 행의 마지막 셀을 containerWidth 로 clamp 하면 가로로 쭉 늘어남(넓은 모니터 + 단독 와이드
    //   사진에서 "한 장이 가로로 길게 찌그러짐"). max-cap 된 행은 폭 clamp 하지 말고 자연폭(좌측정렬).
    let maxCapped = false;
    if (isLast) {
      // 마지막 row 는 justified 하지 않음 (작은 사진들이 화면 가득 늘어나지 않게)
      rowHeight = Math.min(maxRowHeight, Math.max(minRowHeight, targetRowHeight));
    } else {
      rowHeight = (containerWidth - totalGap) / ratioSum;
      // 좁은 열로 사진이 너무 크게 stretch 되는 케이스 제한
      if (rowHeight > maxRowHeight) { rowHeight = maxRowHeight; maxCapped = true; }
      if (rowHeight < minRowHeight) rowHeight = minRowHeight;
    }

    // 2026-05-30 (3 AI 만장일치): 마지막 cell 폭 clamp (justified row 한정).
    //   각 cell Math.round 가 누적되어 row 가 containerWidth 1~3px 초과 →
    //   가로 스크롤바 출몰 → layout 떨림 무한 루프. 마지막 cell 만 containerWidth - x 로 강제.
    //   🔴 2026-06-06: _불완전(마지막) row_ 엔 clamp 안 함 — 구글포토식으로 자연 폭·좌측 정렬
    //   (영상 1~2개인 날이 화면 가득 늘어나던 문제). 끝맺고 다음줄, 빈 공간은 그대로 둠.
    let x = 0;
    for (let idx = 0; idx < row.length; idx++) {
      const entry = row[idx];
      const isLastInRow = idx === row.length - 1;
      const boxX = Math.round(x);
      // 허브(naturalLastRow) 의 마지막 row 만 자연 폭, 그 외엔 마지막 셀로 폭 정확히 채움.
      const clampThisCell = isLastInRow && !(isLast && naturalLastRow) && !maxCapped;
      const w = clampThisCell
        ? Math.max(1, containerWidth - boxX)               // 폭 정확히 채움 (justified)
        : Math.round(rowHeight * ratioOf(entry.item));      // 자연 폭 (안 늘림)
      boxes.push({
        x: boxX,
        y: Math.round(y),
        w,
        h: Math.round(rowHeight),
        index: entry.index,
      });
      x += w + gap;
    }
    y += rowHeight + gap;
    row = [];
  }

  for (let i = 0; i < items.length; i++) {
    const it = items[i];
    const itRatio = ratioOf(it);
    // 2026-05-30: wide cell (16:9 영상 등) 단독 row 처리.
    //   _현재 cell_ 이 wide 면 → 기존 row 마감 + 이 cell 단독 row 푸시.
    if (wideRatioThreshold > 0 && itRatio >= wideRatioThreshold) {
      // 1) 기존 row 있으면 먼저 flush (불완전 row 처리)
      if (row.length > 0) flushRow(false);
      // 2) wide cell 단독 row — containerWidth 채우기 (rowHeight = width/ratio)
      row.push({ item: it, index: i });
      flushRow(false);
      continue;
    }
    row.push({ item: it, index: i });
    const ratioSum = row.reduce((s, r) => s + ratioOf(r.item), 0);
    const naturalWidth = ratioSum * targetRowHeight + gap * (row.length - 1);
    // Phase G-4: maxItemsPerRow 도달 또는 naturalWidth 도달 → flush
    const reachCount = maxItemsPerRow && row.length >= maxItemsPerRow;
    if (naturalWidth >= containerWidth || reachCount) {
      flushRow(false);
    }
  }
  flushRow(true);

  return {
    boxes,
    containerHeight: y > 0 ? y - gap : 0,
  };
}
