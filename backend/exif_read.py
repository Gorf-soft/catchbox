"""📷 2026-06-20 사진 EXIF 풍부 추출 — 반디뷰급+ 정보창 / 복사 / 카드용.

원칙
  - LAZY: 정보 패널을 _열 때_ 그 1장만 파일을 연다(미리 로딩 X). 대량 배경 스캔 금지 규칙과 무관.
  - 새 의존성 0: 이미 번들된 Pillow 만 사용. 반디뷰가 보여주는 렌즈/노출/측광/WB 등은 전부
    표준 EXIF 태그라 PIL `getexif().get_ifd()` 로 읽힘. (MakerNote 독자영역은 반디뷰조차
    'undefined data' 로 안 풀어줌 → 우리도 스킵.)
  - read_core(): 패널·복사·카드용 _친화 라벨 + 포맷_ (사람이 읽는 값).
  - read_full(): '전체 EXIF 더보기' — IFD0/Exif/GPS/Interop 원시 태그 + XMP 원문.

복사/카드에서 GPS 는 _제외_ (집 위치 노출 방지) — gps 는 패널 표시 전용으로만 반환.
"""
from __future__ import annotations

from pathlib import Path
from typing import Optional
import logging

logger = logging.getLogger("catchbox.exif")

# ── EXIF enum → 한국어 친화 라벨 ─────────────────────────────────
_EXPOSURE_PROGRAM = {
    0: "정의 안 됨", 1: "수동(M)", 2: "표준 프로그램(P)", 3: "조리개 우선(A/Av)",
    4: "셔터 우선(S/Tv)", 5: "크리에이티브(피사계심도)", 6: "액션(고속 셔터)",
    7: "인물", 8: "풍경",
}
_METERING = {
    0: "알 수 없음", 1: "평균", 2: "중앙 중점", 3: "스팟", 4: "멀티 스팟",
    5: "평가(다분할)", 6: "부분", 255: "기타",
}
_WHITE_BALANCE = {0: "자동", 1: "수동"}
_EXPOSURE_MODE = {0: "자동", 1: "수동", 2: "오토 브라케팅"}
_COLOR_SPACE = {1: "sRGB", 2: "Adobe RGB", 65535: "Uncalibrated"}
_SCENE_CAPTURE = {0: "표준", 1: "풍경", 2: "인물", 3: "야경"}
_LIGHT_SOURCE = {
    0: "미상", 1: "주광", 2: "형광등", 3: "텅스텐", 4: "플래시", 9: "맑음",
    10: "흐림", 11: "그늘", 17: "표준광 A", 18: "표준광 B", 19: "표준광 C",
}
_CONTRAST = {0: "표준", 1: "낮음(연함)", 2: "높음(강함)"}
_SATURATION = {0: "표준", 1: "낮음", 2: "높음"}
_SHARPNESS = {0: "표준", 1: "약하게", 2: "강하게"}
# Orientation(0x0112) → 회전 라벨. 반디뷰 관례에 맞춤(8='Left-bottom'→'90° CW').
_ORIENTATION = {
    1: "정상", 2: "좌우 반전", 3: "180°", 4: "상하 반전",
    5: "90° CW + 반전", 6: "90° CCW", 7: "90° CCW + 반전", 8: "90° CW",
}


def _rat(v) -> Optional[float]:
    """IFDRational/tuple/숫자 → float (0 분모 안전)."""
    try:
        if v is None:
            return None
        if isinstance(v, (tuple, list)) and len(v) == 2:
            n, d = v
            return float(n) / float(d) if d else None
        return float(v)
    except Exception:
        return None


def _clean_str(v) -> Optional[str]:
    try:
        if v is None:
            return None
        if isinstance(v, bytes):
            v = v.decode("utf-8", "ignore")
        s = str(v).strip().strip("\x00").strip()
        return s or None
    except Exception:
        return None


def _fmt_exposure(sec: Optional[float]) -> Optional[str]:
    if not sec or sec <= 0:
        return None
    if sec >= 1:
        return f"{sec:.1f}초".replace(".0초", "초")
    return f"1/{round(1.0 / sec)}초"


def _fmt_flash(v) -> Optional[str]:
    """Flash(0x9209) 비트필드 → 친화 라벨."""
    try:
        n = int(v)
    except Exception:
        return None
    base = "발광" if (n & 0x1) else "발광 안 함"
    mode = (n >> 3) & 0x3   # 1=강제발광 2=강제끄기 3=자동
    extra = {1: "강제 발광 모드", 2: "강제 끄기 모드", 3: "자동"}.get(mode)
    parts = [base]
    if extra:
        parts.append(extra)
    if n & 0x40:
        parts.append("적목감소")
    return " · ".join(parts)


def _fmt_datetime(s) -> Optional[str]:
    """'2019:03:15 12:48:53' → '2019/03/15 12:48:53' (날짜 콜론만 슬래시)."""
    if not s:
        return s
    import re as _r
    m = _r.match(r"^(\d{4}):(\d{2}):(\d{2})(.*)$", str(s))
    return f"{m.group(1)}/{m.group(2)}/{m.group(3)}{m.group(4)}" if m else s


def _dedup_model(make, model) -> Optional[str]:
    """'Canon' + 'Canon EOS 600D' → 'Canon EOS 600D' (제조사 중복 제거)."""
    if make and model and model.lower().startswith(make.lower()):
        return model
    return " ".join(x for x in [make, model] if x) or None


def _fmt_bias(ev: Optional[float]) -> Optional[str]:
    if ev is None:
        return None
    return f"{ev:+.2f} EV".replace("+0.00", "0.00")


def _gps_dms(deg: Optional[float], ref_pos: str, ref_neg: str) -> Optional[str]:
    if deg is None:
        return None
    sign = ref_pos if deg >= 0 else ref_neg
    deg = abs(deg)
    d = int(deg)
    m = int((deg - d) * 60)
    s = (deg - d - m / 60) * 3600
    return f"{sign} {d}°{m:02d}'{s:05.2f}\""


def _image_info_str(img) -> str:
    """'5184×3456 (JPEG, YUV422, sRGB/Display P3)' 형식."""
    w, h = img.size
    parts = []
    fmt = (getattr(img, "format", None) or "").upper()
    if fmt:
        parts.append(fmt if fmt != "JPEG" else "JPEG")
    # 크로마 서브샘플링 (JPEG)
    try:
        if fmt == "JPEG":
            from PIL.JpegImagePlugin import get_sampling
            s = get_sampling(img)
            parts.append({0: "YUV444", 1: "YUV422", 2: "YUV420"}.get(s, ""))
    except Exception:
        pass
    # 컬러 프로파일 — ICC description 우선, 없으면 EXIF ColorSpace
    prof = None
    try:
        icc = img.info.get("icc_profile")
        if icc:
            from PIL import ImageCms
            import io as _io
            p = ImageCms.ImageCmsProfile(_io.BytesIO(icc))
            prof = ImageCms.getProfileDescription(p)
            prof = (prof or "").strip() or None
            # 'Display P3' 등 짧게
            if prof and "Display P3" in prof:
                prof = "Display P3"
            elif prof and "sRGB" in prof:
                prof = "sRGB"
    except Exception:
        prof = None
    if prof:
        parts.append(prof)
    parts = [p for p in parts if p]
    tail = (" (" + ", ".join(parts) + ")") if parts else ""
    return f"{w}×{h}{tail}"


def read_core(path: Path) -> dict:
    """패널/복사/카드용 친화 EXIF. 실패해도 부분 dict.

    반환:
      image_info: '5184×3456 (JPEG, YUV422, sRGB)'
      width/height
      groups: [{title, rows:[[k,v],...]}]  — 카메라 / 노출 / 이미지 (GPS 제외)
      copyFields: [[k,v],...]  — 텍스트 복사용 (GPS 제외, 순서 = 반디뷰 유사)
      card: {model, lens, settings:[...], datetime, dims, software}  — 이미지 카드용
      gps: {text, lat, lon, alt} | None  — 패널 표시 _전용_ (복사/카드 제외)
      camera/lens/fnumber/iso/datetime: 하위호환 flat
    """
    out: dict = {"groups": [], "copyFields": [], "card": {}, "gps": None}
    try:
        from PIL import Image
    except Exception:
        return out
    try:
        with Image.open(str(path)) as img:
            out["width"], out["height"] = img.size
            out["image_info"] = _image_info_str(img)
            raw = img.getexif()
            ifd0 = raw or {}
            exif = {}
            gps = {}
            try:
                exif = raw.get_ifd(0x8769) if raw else {}
            except Exception:
                exif = {}
            try:
                gps = raw.get_ifd(0x8825) if raw else {}
            except Exception:
                gps = {}

            # ── 값 추출 ──
            make = _clean_str(ifd0.get(0x010F))
            model = _clean_str(ifd0.get(0x0110))
            software = _clean_str(ifd0.get(0x0131))
            artist = _clean_str(ifd0.get(0x013B))
            copyright_ = _clean_str(ifd0.get(0x8298))
            orient = ifd0.get(0x0112)
            lens = _clean_str(exif.get(0xA434))
            body_sn = _clean_str(exif.get(0xA431))
            lens_sn = _clean_str(exif.get(0xA435))

            f_number = _rat(exif.get(0x829D))
            exp_time = _rat(exif.get(0x829A))
            iso = exif.get(0x8827)
            if isinstance(iso, (tuple, list)):
                iso = iso[0] if iso else None
            focal = _rat(exif.get(0x920A))
            focal35 = exif.get(0xA405)
            bias = _rat(exif.get(0x9204))
            prog = exif.get(0x8822)
            metering = exif.get(0x9207)
            flash = exif.get(0x9209)
            wb = exif.get(0xA403)
            exp_mode = exif.get(0xA402)
            color_space = exif.get(0xA001)
            scene = exif.get(0xA406)
            dto = _clean_str(exif.get(0x9003)) or _clean_str(exif.get(0x9004)) \
                or _clean_str(ifd0.get(0x0132))
            offset = _clean_str(exif.get(0x9011)) or _clean_str(exif.get(0x9010))

            datetime_disp = _fmt_datetime(dto)
            if datetime_disp and offset:
                datetime_disp = f"{datetime_disp} ({offset})"

            # ── 카메라 그룹 ──
            cam_rows = []
            if make:
                cam_rows.append(["제조사", make])
            if model:
                cam_rows.append(["모델", model])
            if lens:
                cam_rows.append(["렌즈", lens])
            if software:
                cam_rows.append(["소프트웨어", software])
            if body_sn:
                cam_rows.append(["바디 S/N", body_sn])
            if lens_sn:
                cam_rows.append(["렌즈 S/N", lens_sn])
            if artist:
                cam_rows.append(["작가", artist])
            if copyright_:
                cam_rows.append(["저작권", copyright_])
            if cam_rows:
                out["groups"].append({"title": "카메라 · 렌즈", "icon": "camera", "rows": cam_rows})

            # ── 노출 그룹 ──
            exp_rows = []

            def _add(k, v):
                if v not in (None, ""):
                    exp_rows.append([k, v])

            _add("조리개", f"ƒ/{f_number:g}" if f_number else None)
            _add("셔터 속도", _fmt_exposure(exp_time))
            _add("ISO", str(iso) if iso else None)
            _add("노출 보정", _fmt_bias(bias))
            _add("초점 거리", f"{focal:g}mm" if focal else None)
            _add("35mm 환산", f"{int(focal35)}mm" if focal35 else None)
            _add("노출 모드", _EXPOSURE_PROGRAM.get(prog) if prog is not None else None)
            _add("측광", _METERING.get(metering) if metering is not None else None)
            _add("플래시", _fmt_flash(flash) if flash is not None else None)
            _add("화이트밸런스", _WHITE_BALANCE.get(wb) if wb is not None else None)
            if exp_mode is not None and exp_mode in _EXPOSURE_MODE:
                _add("측정 모드", _EXPOSURE_MODE.get(exp_mode))
            if scene is not None and scene in _SCENE_CAPTURE:
                _add("장면", _SCENE_CAPTURE.get(scene))
            if exp_rows:
                out["groups"].append({"title": "노출", "icon": "exposure", "rows": exp_rows})

            # ── 이미지 그룹 ──
            img_rows = [["해상도", out.get("image_info") or f"{out['width']}×{out['height']}"]]
            if color_space is not None and color_space in _COLOR_SPACE:
                img_rows.append(["색 공간", _COLOR_SPACE.get(color_space)])
            if orient is not None and orient in _ORIENTATION and orient != 1:
                img_rows.append(["회전", _ORIENTATION.get(orient)])
            if datetime_disp:
                img_rows.append(["촬영 시각", datetime_disp])
            out["groups"].append({"title": "이미지", "icon": "image", "rows": img_rows})

            # ── 복사용 필드 (GPS 제외, 반디뷰 유사 순서) ──
            cf = out["copyFields"]
            if make:
                cf.append(["카메라 제조사", make])
            if model:
                cf.append(["카메라 모델명", model])
            if lens:
                cf.append(["렌즈", lens])
            if software:
                cf.append(["소프트웨어", software])
            if copyright_:
                cf.append(["저작권", copyright_])
            if datetime_disp:
                cf.append(["촬영 시각", datetime_disp])
            if flash is not None:
                cf.append(["플래시", _fmt_flash(flash)])
            if focal:
                cf.append(["초점 거리", f"{focal:g} mm"])
            if focal35:
                cf.append(["35mm 환산", f"{int(focal35)} mm"])
            if exp_time:
                cf.append(["노출 시간", _fmt_exposure(exp_time)])
            if bias is not None:
                cf.append(["노출 보정", _fmt_bias(bias)])
            if f_number:
                cf.append(["조리개 값", f"ƒ/{f_number:g}"])
            if iso:
                cf.append(["ISO 감도", str(iso)])
            if prog is not None and prog in _EXPOSURE_PROGRAM:
                cf.append(["노출 방식", _EXPOSURE_PROGRAM.get(prog)])
            if metering is not None and metering in _METERING:
                cf.append(["측광 방식", _METERING.get(metering)])
            if orient is not None and orient in _ORIENTATION:
                cf.append(["회전 정보", _ORIENTATION.get(orient)])

            # ── 카드용 요약 ──
            settings = []
            if f_number:
                settings.append(f"ƒ/{f_number:g}")
            if exp_time:
                settings.append(_fmt_exposure(exp_time))
            if iso:
                settings.append(f"ISO {iso}")
            if focal:
                settings.append(f"{focal:g}mm")
            out["card"] = {
                "model": _dedup_model(make, model),
                "lens": lens,
                "settings": settings,
                "datetime": datetime_disp,
                "dims": out.get("image_info"),
                "software": software,
            }

            # ── GPS (패널 전용, 복사/카드 제외) ──
            if gps:
                try:
                    lat = _gps_to_deg(gps.get(2), gps.get(1))
                    lon = _gps_to_deg(gps.get(4), gps.get(3))
                    alt = _rat(gps.get(6))
                    if lat is not None and lon is not None:
                        txt = f"{_gps_dms(lat, 'N', 'S')}, {_gps_dms(lon, 'E', 'W')}"
                        if alt:
                            txt += f", {alt:.0f}m"
                        out["gps"] = {"text": txt, "lat": lat, "lon": lon,
                                      "alt": (round(alt) if alt else None)}
                except Exception:
                    pass

            # 하위호환 flat
            out["camera"] = _dedup_model(make, model)
            out["lens"] = lens
            out["datetime"] = datetime_disp
            out["fnumber"] = f_number
            out["iso"] = iso
    except Exception as e:
        logger.debug("[exif_read] core fail %s (%s)", path.name, e)
    return out


def _gps_to_deg(coord, ref) -> Optional[float]:
    try:
        if not coord:
            return None
        d = _rat(coord[0]) or 0
        m = _rat(coord[1]) or 0
        s = _rat(coord[2]) or 0
        val = d + m / 60 + s / 3600
        r = _clean_str(ref)
        if r in ("S", "W"):
            val = -val
        return val
    except Exception:
        return None


def build_copy_text(info: dict, core: dict) -> str:
    """텍스트 복사용 블록 — GPS 제외 + '— CatchBox' 서명.
    info = /main/info 의 info(파일명/크기/날짜), core = read_core 결과."""
    lines = []
    fn = info.get("filename")
    if fn:
        lines.append(f"파일 이름: {fn}")
    size = info.get("size")
    if size:
        lines.append(f"파일 크기: {_human_size(size)}")
    ii = core.get("image_info")
    if ii:
        lines.append(f"이미지 정보: {ii}")
    if core.get("copyFields"):
        lines.append("")
        for k, v in core["copyFields"]:
            if v:
                lines.append(f"{k}: {v}")
    lines.append("")
    lines.append("— CatchBox")
    return "\n".join(lines)


def _human_size(n) -> str:
    try:
        n = float(n)
    except Exception:
        return ""
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.1f}{unit}".replace(".0", "") if unit != "B" else f"{int(n)}B"
        n /= 1024
    return ""


# ── 전체 EXIF 더보기 — IFD 원시 덤프 + XMP ──────────────────────
def read_full(path: Path) -> dict:
    """'전체 EXIF 더보기' — IFD0/Exif/GPS/Interop 모든 태그(이름:값) + XMP 원문.
    클릭 시점에만 계산(미리 X). 반환 {groups:[{name, rows:[[tag,val]]}], xmp:str|None}."""
    res = {"groups": [], "xmp": None}
    try:
        from PIL import Image, ExifTags
    except Exception:
        return res
    try:
        with Image.open(str(path)) as img:
            raw = img.getexif()
            if not raw:
                return res
            tagname = ExifTags.TAGS
            gpsname = ExifTags.GPSTAGS

            def _val(v):
                try:
                    if isinstance(v, bytes):
                        if len(v) > 64:
                            return f"({len(v)} bytes)"
                        return v.decode("utf-8", "ignore").strip("\x00") or f"({len(v)} bytes)"
                    if isinstance(v, (tuple, list)) and len(v) == 2 and \
                            all(isinstance(x, (int, float)) for x in v):
                        d = v[1]
                        return f"{v[0]}/{d}" if d else str(v[0])
                    s = str(v).strip().strip("\x00")
                    return s[:200]
                except Exception:
                    return ""

            def _rows(d, names):
                rows = []
                for tag, v in d.items():
                    nm = names.get(tag, f"0x{tag:04X}")
                    val = _val(v)
                    if val != "":
                        rows.append([nm, val])
                return rows

            r0 = _rows(raw, tagname)
            if r0:
                res["groups"].append({"name": "IFD0 (기본)", "rows": r0})
            try:
                ex = raw.get_ifd(0x8769)
                if ex:
                    res["groups"].append({"name": "Exif IFD (촬영)", "rows": _rows(ex, tagname)})
            except Exception:
                pass
            try:
                gp = raw.get_ifd(0x8825)
                if gp:
                    res["groups"].append({"name": "GPS IFD (위치)", "rows": _rows(gp, gpsname)})
            except Exception:
                pass
            try:
                io_ = raw.get_ifd(0xA005)
                if io_:
                    res["groups"].append({"name": "Interop IFD", "rows": _rows(io_, tagname)})
            except Exception:
                pass
            # XMP 원문
            try:
                xmp = img.info.get("xmp")
                if isinstance(xmp, bytes):
                    xmp = xmp.decode("utf-8", "ignore")
                if xmp:
                    res["xmp"] = xmp.strip()[:8000]
            except Exception:
                pass
    except Exception as e:
        logger.debug("[exif_read] full fail %s (%s)", path.name, e)
    return res
