"""
2026-05-26: 트레이뷰 본체 로고 (#cbx-logo SVG, currentColor=#38BDF8) →
multi-size ICO 생성. 바탕화면 / 작업관리자 / 트레이 통일 아이콘.

원본: v1/frontend/tray-view.html line 2465 (symbol#cbx-logo)
컬러: --cb-accent #38BDF8 (다크 테마, 단색, 그라데이션 X)
"""
from pathlib import Path
import resvg_py
from PIL import Image
import io

HERE = Path(__file__).parent

# 트레이뷰 SVG path 그대로. fill=#38BDF8 단색.
SVG = '''<?xml version="1.0" encoding="UTF-8"?>
<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 600 600" width="1024" height="1024">
  <g transform="translate(0,600) scale(0.1,-0.1)" fill="#38BDF8">
    <path d="M2934 4640 c-29 -9 -1017 -597 -1109 -660 -57 -39 -91 -97 -105 -180 -7 -45 -10 -284 -8 -760 3 -644 4 -698 21 -735 24 -52 60 -89 127 -129 711 -426 1058 -630 1083 -637 46 -13 99 -11 146 6 22 8 227 125 454 261 226 136 473 283 547 327 149 87 180 114 180 156 0 37 -19 53 -182 151 -114 69 -141 81 -164 76 -15 -4 -219 -120 -453 -258 -334 -197 -434 -252 -461 -252 -28 0 -111 45 -425 233 -214 128 -403 246 -420 262 l-30 29 0 555 0 555 25 24 c14 14 203 131 420 260 310 185 402 236 429 236 28 0 122 -52 447 -245 226 -135 425 -250 443 -256 22 -8 40 -8 61 0 50 17 297 170 304 187 13 35 6 81 -16 101 -23 20 -1037 623 -1128 670 -52 27 -138 38 -186 23z"/>
    <path d="M2683 3702 c-172 -103 -313 -189 -313 -193 0 -11 634 -380 647 -375 12 5 429 251 566 334 31 19 57 38 57 41 0 8 -622 381 -635 381 -6 0 -150 -85 -322 -188z"/>
    <path d="M2330 2997 l0 -354 292 -174 c161 -96 298 -175 305 -177 9 -3 12 70 10 349 l-2 353 -275 163 c-151 90 -287 171 -302 179 l-28 15 0 -354z"/>
    <path d="M3378 3172 l-298 -177 0 -352 c0 -194 3 -353 8 -353 4 1 140 80 302 178 l295 177 3 353 c1 193 -1 352 -5 351 -5 0 -142 -80 -305 -177z"/>
  </g>
</svg>
'''

# 1) SVG → high-res PNG (2048×2048, alpha 보존)
#   2026-05-26 fix: viewBox 0~600 중 path 가 X:182~398, Y:136~367 _중앙 일부_ 만
#   차지 → 트레이 14×14 영역에서 너무 작게 보임. alpha bbox 로 crop 후 정사각화.
svg_render = SVG.replace('width="1024"', 'width="2048"').replace('height="1024"', 'height="2048"')
png_bytes = resvg_py.svg_to_bytes(svg_string=svg_render)
raw = Image.open(io.BytesIO(bytes(png_bytes))).convert("RGBA")

# Alpha 픽셀 bbox 로 여백 제거
bbox = raw.getbbox()
if bbox:
    cropped = raw.crop(bbox)
else:
    cropped = raw

# 정사각형 캔버스 + 안티앨리어스 안전 패딩 (2%, 한 변당 약 20px @1024)
w, h = cropped.size
side = max(w, h)
pad = int(side * 0.02)
canvas = side + pad * 2
img1024_full = Image.new("RGBA", (canvas, canvas), (0, 0, 0, 0))
img1024_full.paste(cropped, (pad + (side - w) // 2, pad + (side - h) // 2))
img1024 = img1024_full.resize((1024, 1024), Image.LANCZOS)

# 원본 PNG 저장 (소스)
src_png = HERE / "tray-icon-source-cyan.png"
img1024.save(src_png, "PNG")
print(f"[ok]{src_png.name} ({src_png.stat().st_size} bytes)")

# 2) Multi-size ICO (Windows 표준 사이즈)
# 256 = 작업관리자 / 큰 아이콘 보기
# 128 = 중간 보기
# 64  = 보통 보기
# 48  = 자세히 보기 / 시작 메뉴
# 32  = 작업표시줄 / 트레이 (DPI 1.5x)
# 16  = 트레이 (DPI 1x) / 작은 아이콘
sizes = [(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (16, 16)]

# PIL .save() 는 첫 이미지 + sizes 파라미터로 multi-size ICO 만듦.
# 단, 각 크기를 _직접 리사이즈_ 해서 dict 넘기는 게 품질 좋음.
def make_ico(out_path: Path):
    img1024.save(
        out_path,
        format="ICO",
        sizes=sizes,
        # bitmap_format=bmp 가 호환성 좋음 (PNG embed 는 Windows XP 안됨, 11 은 OK)
    )
    print(f"[ok]{out_path.name} ({out_path.stat().st_size} bytes)")

make_ico(HERE / "app.ico")
make_ico(HERE / "tray.ico")
# favicon.ico 도 같은 디자인 (웹 페이지용)
make_ico(HERE / "favicon.ico")

# app-icon.png (256×256 PNG, 일부 OS/도구가 별도로 참조)
img1024.resize((256, 256), Image.LANCZOS).save(HERE / "app-icon.png", "PNG")
print(f"[ok]app-icon.png (256x256)")

print("\nDone — 모두 동일 디자인 (#38BDF8 단색, 그라데이션 X)")
