"""🎨 2026-06-19 캐치박스 파일유형 아이콘 생성 — 카테고리별 .ico (C-큐브 로고 + 카테고리 색).
탐색기에서 캐치박스 기본앱 파일을 카테고리별로 구별(유형명 + 색 아이콘). Pillow 만 사용.
출력: assets/filetype_icons/cbx_<category>.ico (+ _preview.png 몽타주).
재생성: python scripts/gen_filetype_icons.py
"""
from pathlib import Path
from PIL import Image, ImageDraw

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "assets" / "filetype_icons"
OUT.mkdir(parents=True, exist_ok=True)

# 카테고리 → 색 (시안 승인본, 2026-06-19)
CATEGORIES = {
    "image": "#5558D9",   # 사진 — 블루베리(브랜드)
    "video": "#F97316",   # 영상 — 오렌지
    "audio": "#A855F7",   # 음악 — 퍼플
    "pdf":   "#DC2626",   # PDF — 레드
    "hwp":   "#0D9488",   # 한글 — 틸
    "doc":   "#64748B",   # 문서 — 슬레이트
    "code":  "#16A34A",   # 코드 — 그린
}

# C-큐브 로고 (mobile.html #cbx-logo, viewBox 678×712)
FRAME = [(338, 23), (615, 183), (535, 230), (338, 116), (142, 229), (142, 457),
         (338, 570), (535, 457), (615, 503), (338, 663), (61, 503), (61, 183)]
Y_SEGMENTS = [[(164, 243), (338, 343), (512, 243)], [(338, 343), (338, 544)]]
Y_POINTS = [(164, 243), (512, 243), (338, 343), (338, 544)]   # 라운드 캡용
Y_STROKE = 30                                                  # 로고 좌표계 기준

R = 1024                  # 렌더 해상도(다운샘플로 AA)
LOGO_FRAC = 0.80          # 타일 대비 로고 높이 비율 (tray.ico=82% 기준 — 2026-06-19 사용자 요청)
ICO_SIZES = [(256, 256), (128, 128), (64, 64), (48, 48), (32, 32), (24, 24), (16, 16)]


def _hex(c):
    c = c.lstrip("#")
    return (int(c[0:2], 16), int(c[2:4], 16), int(c[4:6], 16), 255)


def _make(color_hex):
    img = Image.new("RGBA", (R, R), (0, 0, 0, 0))
    d = ImageDraw.Draw(img)
    d.rounded_rectangle((0, 0, R - 1, R - 1), radius=int(R * 0.18), fill=_hex(color_hex))
    # 로고 변환: 가운데 정렬
    scale = (LOGO_FRAC * R) / 712.0
    logo_w, logo_h = 678 * scale, 712 * scale
    offx, offy = (R - logo_w) / 2.0, (R - logo_h) / 2.0
    def tx(p): return (p[0] * scale + offx, p[1] * scale + offy)
    # 프레임(흰 채움) — 이 단일 폐곡선이 육각 큐브 링을 만듦
    d.polygon([tx(p) for p in FRAME], fill=(255, 255, 255, 255))
    # Y 와이어 (흰 선 + 라운드 캡)
    w = max(2, int(Y_STROKE * scale))
    for seg in Y_SEGMENTS:
        d.line([tx(p) for p in seg], fill=(255, 255, 255, 255), width=w, joint="curve")
    rad = w / 2.0
    for p in Y_POINTS:
        cx, cy = tx(p)
        d.ellipse((cx - rad, cy - rad, cx + rad, cy + rad), fill=(255, 255, 255, 255))
    return img


def main():
    imgs = {}
    for key, color in CATEGORIES.items():
        img = _make(color)
        base = img.resize((256, 256), Image.LANCZOS)
        ico = OUT / f"cbx_{key}.ico"
        base.save(ico, format="ICO", sizes=ICO_SIZES)
        imgs[key] = img.resize((96, 96), Image.LANCZOS)
        print(f"  {ico.name}")
    # 미리보기 몽타주 (어두운 배경)
    pad, sz = 18, 96
    n = len(imgs)
    mont = Image.new("RGBA", (pad + n * (sz + pad), sz + pad * 2), (24, 24, 27, 255))
    for i, (key, im) in enumerate(imgs.items()):
        mont.alpha_composite(im, (pad + i * (sz + pad), pad))
    prev = OUT / "_preview.png"
    mont.save(prev)
    print(f"  {prev.name}")
    print(f"완료 → {OUT}")


if __name__ == "__main__":
    main()
