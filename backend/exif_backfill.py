"""
exif_backfill.py — 사진 EXIF 후작업 백필 (촬영일 타임라인 enabler).

배경 (2026-06-05 사용자 결정 A):
  사진(홈) = 추억 타임라인 → _촬영일(EXIF DateTimeOriginal)_ 순 정렬이 핵심.
  허브 스캔은 확장자 결정론(빠름)이라 EXIF 를 안 읽음 → taken_at 초기값 = mtime(복사시각).
  받은/복사 파일은 mtime 도 복사시각이라, 진짜 촬영일의 유일한 출처 = EXIF.

설계:
  - 부팅 스캔 _후_ 백그라운드 1회 패스. 파일당 _딱 한 번_ EXIF 읽고 DB(catchbox.db)에 캐시.
  - exif_scanned=1 마커 → 다음 실행부턴 재작업 0, DB 에서 바로 불러옴. 새 파일만 추가 처리.
  - 같은 패스에서 GPS 좌표(위/경도)도 확보 → 장소 묶음(Phase2) 때 5천 장 재스캔 0.
  - 사용 중 디스크 독점 방지: 배치 사이 짧은 yield.

path-only 원칙 유지: 원본 파일 _읽기만_, 절대 수정/이동 안 함.
"""

import logging
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Optional, Tuple

logger = logging.getLogger("catchbox.exif")

# 🔴 pregen 단일 실행 보장 — main_rescan 이 포커스/새로고침마다 호출돼도 _하나만_ 돌게.
#   (없으면 rescan 마다 새 스레드 → ffmpeg 수십개 동시 실행 → CPU 병목. 2026-06-06 버그.)
_PREGEN_RUN_LOCK = threading.Lock()

# 🔴 backfill 단일 실행 보장 (2026-06-08) — 부팅 시 _hub_boot_scan(main.py) 과
#   /main/rescan(프론트 로드) 이 _동시에_ run_exif_backfill 을 호출 → 같은 1456장 EXIF 를
#   2배로 디스크에서 읽어 첫 화면 검은 1분. 비차단 락으로 중복 호출은 즉시 skip.
_BACKFILL_RUN_LOCK = threading.Lock()

_PIL_SELFTEST_DONE = False
def _pil_selftest():
    """🔬 2026-06-17 진단: 빌드 앱에서 GIF 만 안 읽히는 _진짜 원인_ 을 로그로 박제(WARNING=INFO로그에 보임).
    dev OK / build 실패라 dev 단위테스트로 못 잡음 → 프로즌 런타임에서 직접 확인할 유일한 길."""
    global _PIL_SELFTEST_DONE
    if _PIL_SELFTEST_DONE:
        return
    _PIL_SELFTEST_DONE = True
    import io
    try:
        import PIL
        from PIL import Image
        logger.warning("[pil-selftest] Pillow=%s", getattr(PIL, "__version__", "?"))
        try:
            from PIL import GifImagePlugin  # noqa: F401
            logger.warning("[pil-selftest] GifImagePlugin import OK")
        except Exception as e:
            logger.warning("[pil-selftest] GifImagePlugin import FAIL: %r", e)
        try:
            Image.init()
            logger.warning("[pil-selftest] OPEN formats=%s", ",".join(sorted(Image.OPEN.keys())))
        except Exception as e:
            logger.warning("[pil-selftest] Image.init FAIL: %r", e)
        try:
            buf = io.BytesIO()
            Image.new("RGB", (4, 4), (1, 2, 3)).save(buf, "GIF")
            buf.seek(0)
            im = Image.open(buf); im.load()
            logger.warning("[pil-selftest] in-memory GIF open OK size=%s", im.size)
        except Exception as e:
            logger.warning("[pil-selftest] in-memory GIF open FAIL: %r", e)
    except Exception as e:
        logger.warning("[pil-selftest] crashed: %r", e)


# 🔴 일시적 EXIF 읽기 실패(복사 중·미동기화) 바운드 재시도 — id→누적실패. 캡 초과=손상 간주 마킹(무한루프 방지).
_IMG_READ_RETRY: dict = {}
_IMG_READ_RETRY_CAP = 8          # ×0.4s 배치간격 ≈ 3.2s = 대용량 파일 복사 완료 시간 확보
_FAILED_REQUEUE_DONE = False     # 부팅 1회만 — 굳어버린 실패 사진을 재큐

# EXIF 촬영일/GPS 가 들어있을 수 있는 확장자 (HEIC = pillow-heif 등록 시 지원).
_EXIF_EXTS = {".jpg", ".jpeg", ".heic", ".heif", ".tif", ".tiff"}


def _to_degrees(value, ref) -> Optional[float]:
    """EXIF GPS (도,분,초) rational 3-tuple + 방위(N/S/E/W) → 십진수 도."""
    try:
        import math
        d = float(value[0]); m = float(value[1]); s = float(value[2])
        deg = d + (m / 60.0) + (s / 3600.0)
        if str(ref).upper() in ("S", "W"):
            deg = -deg
        # 🔴 NaN/Inf 가드 (2026-06-11 Fable 진단) — 갤럭시는 GPS redaction 시 IFD 는 남기고
        #   값을 NaN 으로 채움 → NaN 이 DB 에 들어가면 JSON 직렬화/지도 그룹핑이 깨짐.
        if not math.isfinite(deg) or deg < -180 or deg > 180:
            return None
        return round(deg, 6)
    except Exception:
        return None


def _clean(s) -> Optional[str]:
    if s is None:
        return None
    t = str(s).strip().strip("\x00").strip()
    return t[:80] if t else None


# ── 출처 URL (삼성 인터넷 '웹 캡처' 등) 추출 — One UI 처럼 링크 버튼 노출용 ──────────
import re as _re
# http(s) URL — _URL-safe 문자셋만_ (RFC3986). 제어/바이너리/널 바이트에서 멈춤 → SEF 트레일러
#   같은 appended 바이너리에서 URL 뒤 쓰레기를 안 물어옴. 끝 punctuation/SEF 매직은 _pick_url 에서 trim.
_URL_RE = _re.compile(r"https?://[A-Za-z0-9\-._~:/?#@!$&*+,;=%]+", _re.IGNORECASE)
# XMP/메타 표준 네임스페이스 URL — 거의 모든 사진에 박혀 있어 _반드시_ 제외(오탐 방지).
_URL_NS_BLACKLIST = (
    "ns.adobe.com", "www.w3.org", "purl.org", "iptc.org", "cipa.jp",
    "ns.useplus.org", "schemas.android.com", "schemas.microsoft.com",
    "ns.google.com", "developer.android.com", "xmp.", "/ns/", "sRGB",
    "metadataworkinggroup.com", "ns.apple.com", "schemas/regions",
)

def _decode_xp(b) -> Optional[str]:
    """EXIF XPComment(0x9C9C) = UTF-16LE 바이트열."""
    try:
        if isinstance(b, (bytes, bytearray)):
            return bytes(b).decode("utf-16-le", "ignore").strip("\x00")
    except Exception:
        pass
    return None

def _decode_usercomment(b) -> Optional[str]:
    """EXIF UserComment(0x9286) = 8바이트 charset prefix(ASCII\\0\\0\\0 / UNICODE\\0) + 본문."""
    try:
        if isinstance(b, (bytes, bytearray)):
            raw = bytes(b)
            if raw[:8].startswith(b"UNICODE"):
                return raw[8:].decode("utf-16-be", "ignore").strip("\x00")
            return raw[8:].decode("utf-8", "ignore").strip("\x00") if len(raw) > 8 else raw.decode("latin-1", "ignore")
    except Exception:
        pass
    return None if b is None else str(b)

def _pick_url(*texts) -> Optional[str]:
    """후보 텍스트들에서 _진짜_ 출처 URL 1개 선택. 네임스페이스/너무 긴/도메인 없는 건 제외."""
    for t in texts:
        if not t:
            continue
        for m in _URL_RE.finditer(str(t)):
            u = m.group(0).rstrip(".,);]}'\"")
            # 삼성 SEF 트레일러 매직이 URL 바로 뒤에 붙는 경우 방어적으로 제거.
            for _tok in ("SEFT", "SEFH"):
                if u.endswith(_tok):
                    u = u[: -len(_tok)]
            if len(u) > 2048 or len(u) < 12:
                continue
            low = u.lower()
            if any(b in low for b in _URL_NS_BLACKLIST):
                continue
            # 도메인에 점 1개 이상 (http://localhost 류 제외)
            host = low.split("://", 1)[-1].split("/", 1)[0]
            if "." not in host:
                continue
            return u
    return None

def _extract_src_url(img, path: Path) -> Optional[str]:
    """이미지에 박힌 출처/딥링크 URL. 우선순위: PNG text → EXIF(설명/코멘트) → XMP → JPEG 꼬리(삼성 SEF).
    없으면 None. (삼성 인터넷 '웹 캡처' = JPEG 끝에 SEF 트레일러로 URL 보관.)"""
    # 1) PNG text 청크 (img.text / img.info — getexif 엔 안 들어옴)
    try:
        txt = getattr(img, "text", None)
        if txt:
            u = _pick_url(*[str(v) for v in txt.values()])
            if u:
                return u
    except Exception:
        pass
    # 2) EXIF: ImageDescription(0x010E), XPComment(0x9C9C), Exif sub-IFD UserComment(0x9286)
    try:
        exif = img.getexif()
        if exif:
            sub = {}
            try:
                sub = exif.get_ifd(0x8769)
            except Exception:
                sub = {}
            u = _pick_url(exif.get(0x010E), _decode_xp(exif.get(0x9C9C)),
                          _decode_usercomment(sub.get(0x9286)))
            if u:
                return u
    except Exception:
        pass
    # 3) XMP packet (원시 — 정규식 직접, defusedxml 회피)
    try:
        xmp = (getattr(img, "info", None) or {}).get("xmp")
        if xmp:
            u = _pick_url(xmp.decode("utf-8", "ignore") if isinstance(xmp, (bytes, bytearray)) else str(xmp))
            if u:
                return u
    except Exception:
        pass
    # 4) 삼성 SEF 트레일러 — 'Captured_App_Info' = base64 JSON {capurl} (갤럭시 갤러리 '출처로 이동'
    #    과 동일 데이터). 평문이 아니라 base64 라 _pick_url 로는 못 잡음 → 전용 파서. (2026-06-11 Fable)
    #    🔴 2026-06-17: PNG 도 포함 — 갤럭시 스크린샷을 PNG 로 저장해도 _동일한 SEF 트레일러_(IEND 뒤
    #    appended)에 capurl 이 들어감(실측: .png 도 SEFT/Captured_App_Info 보유). 옛 .jpg 전용 가드가
    #    PNG 스크린샷의 출처 링크를 못 잡던 버그. SEF 는 파일 끝 SEFT 매직으로 감지 → 포맷 무관 안전.
    if path.suffix.lower() in (".jpg", ".jpeg", ".png"):
        try:
            u = _extract_sef_url(path)
            if u:
                return u
        except Exception:
            pass
        # 폴백: 꼬리 64KB 평문 URL (base64 아닌 appended URL — 드묾)
        try:
            with open(path, "rb") as f:
                f.seek(0, 2)
                sz = f.tell()
                f.seek(max(0, sz - 65536))
                tail = f.read().decode("latin-1", "ignore")
            u = _pick_url(tail)
            if u:
                return u
        except Exception:
            pass
    return None


def _read_sef_records(path: Path) -> dict:
    """삼성 SEF 트레일러(JPEG EOI 뒤 appended)를 _레코드 단위_ 로 파싱 → {name: payload_bytes}.

    SEF 구조(Fable 검증, 모두 little-endian):
      EOF-4 = b'SEFT'; EOF-8 = u32 dir_block_len;
      SEFH @ (size-8-dirlen) = b'SEFH' + u32 version + u32 count
                              + count×(u32 type, u32 off_back, u32 record_len);
      각 레코드 @ (sefh_pos - off_back) = u32 type + u32 name_len + name(ASCII) + payload.

    레코드 종류 예: 'Captured_App_Info'(출처 URL base64 JSON), 'Samsung_Capture_Info'(='Screenshot'),
    'MCC_Data'(통신 국가 코드), 'Image_UTC_Data' 등. 실패하면 빈 dict (백필 안전).
    """
    import struct
    out: dict = {}
    try:
        with open(path, "rb") as f:
            f.seek(0, 2)
            size = f.tell()
            if size < 16:
                return out
            f.seek(size - 8)
            foot = f.read(8)
            if foot[4:8] != b"SEFT":
                return out
            dirlen = struct.unpack("<I", foot[0:4])[0]
            if not (0 < dirlen < min(size, 1 << 20)):
                return out
            sefh_pos = size - 8 - dirlen
            if sefh_pos < 0:
                return out
            f.seek(sefh_pos)
            head = f.read(dirlen)
            if head[0:4] != b"SEFH":
                return out
            count = struct.unpack("<I", head[8:12])[0] if len(head) >= 12 else 0
            off = 12
            for _i in range(min(count, 512)):
                if off + 12 > len(head):
                    break
                _t, off_back, rlen = struct.unpack("<III", head[off:off + 12])
                off += 12
                rec_pos = sefh_pos - off_back
                if rec_pos < 0 or rlen <= 8 or rlen > (1 << 20):
                    continue
                try:
                    f.seek(rec_pos)
                    rec = f.read(rlen)
                    if len(rec) < 8:
                        continue
                    name_len = struct.unpack("<I", rec[4:8])[0]
                    if name_len < 0 or 8 + name_len > len(rec) or name_len > 256:
                        continue
                    name = rec[8:8 + name_len].decode("ascii", "replace").strip("\x00")
                    payload = rec[8 + name_len:]
                    if name:
                        out[name] = payload
                except Exception:
                    continue
    except Exception:
        return out
    return out


def _extract_sef_url(path: Path) -> Optional[str]:
    """삼성 SEF 트레일러에서 출처 URL 추출. _read_sef_records 로 레코드를 읽고
    'Captured_App_Info'(base64 JSON {capurl}) 를 우선 디코드, 없으면 임의 레코드에서
    base64-JSON blob(eyJ…={\"…) 을 훑어 capurl/url 을 찾는다. One UI 변형에 견고."""
    import base64, json

    def _capurl_from_blob(blob: bytes) -> Optional[str]:
        for m in _re.finditer(rb"eyJ[A-Za-z0-9+/]+={0,2}", blob):
            try:
                j = json.loads(base64.b64decode(m.group(0) + b"==="))
            except Exception:
                continue
            if not isinstance(j, dict):
                continue
            for k in ("capurl", "capUrl", "url", "sourceUrl"):
                v = j.get(k)
                if isinstance(v, str) and v.strip().lower().startswith(("http://", "https://")) and len(v) <= 2048:
                    return v.strip()
        return None

    try:
        recs = _read_sef_records(path)
    except Exception:
        return None
    if not recs:
        return None
    # 1) 이름이 맞는 레코드 우선
    for nm in ("Captured_App_Info", "CaptureAppInfo"):
        if nm in recs:
            u = _capurl_from_blob(recs[nm])
            if u:
                return u
    # 2) 폴백: 모든 레코드를 base64-JSON 스캔
    for payload in recs.values():
        u = _capurl_from_blob(payload)
        if u:
            return u
    return None


# ── MCC(Mobile Country Code) → ISO 국가 코드 (삼성 SEF MCC_Data 매핑) ──────────────
#   대표 코드만 (KR/JP/US/CN/TW/HK/GB/FR/DE/TH/VN/SG + 흔한 것). 미상 → "MCC:{code}" 보존.
_MCC_TO_COUNTRY = {
    "450": "KR",                                  # South Korea
    "440": "JP", "441": "JP",                     # Japan
    "310": "US", "311": "US", "312": "US",        # USA
    "313": "US", "314": "US", "315": "US", "316": "US",
    "460": "CN", "461": "CN",                     # China
    "466": "TW",                                  # Taiwan
    "454": "HK",                                  # Hong Kong
    "234": "GB", "235": "GB",                     # United Kingdom
    "208": "FR",                                  # France
    "262": "DE",                                  # Germany
    "520": "TH",                                  # Thailand
    "452": "VN",                                  # Vietnam
    "525": "SG",                                  # Singapore
    "502": "MY",                                  # Malaysia
    "510": "ID",                                  # Indonesia
    "515": "PH",                                  # Philippines
    "404": "IN", "405": "IN", "406": "IN",        # India
    "505": "AU",                                  # Australia
    "302": "CA",                                  # Canada
    "724": "BR",                                  # Brazil
    "222": "IT", "214": "ES", "204": "NL",        # Italy/Spain/Netherlands
    "240": "SE", "242": "NO", "238": "DK",        # Sweden/Norway/Denmark
    "250": "RU", "255": "UA",                     # Russia/Ukraine
    "286": "TR", "425": "IL", "424": "AE",        # Turkey/Israel/UAE
}


def _mcc_to_country(code) -> Optional[str]:
    """MCC 숫자코드(문자열/바이트) → 'KR' 등 ISO 코드. 미상은 'MCC:{code}' 로 보존."""
    if code is None:
        return None
    try:
        if isinstance(code, (bytes, bytearray)):
            code = bytes(code).decode("ascii", "ignore")
        code = str(code).strip().strip("\x00")
        if not code.isdigit():
            return None
        return _MCC_TO_COUNTRY.get(code, "MCC:" + code)
    except Exception:
        return None


# ── 화면 캡처 파일명 패턴 (iOS/안드/삼성 갤러리 공통) ──────────────────────────────
_SCREENSHOT_NAME_RE = _re.compile(
    r"(screenshot|screen[\s_-]?cap|스크린샷|화면\s*캡(?:처|쳐))", _re.IGNORECASE)


def _apple_makernote_content_id(makernote) -> Optional[str]:
    """Apple MakerNote(Exif sub-IFD 0x927C) → ContentIdentifier UUID (tag 0x11) or None.

    구조(검증): b'Apple iOS\\x00\\x00\\x01MM' (prefix 14B) + BIG-endian mini-IFD.
      mini-IFD: u16 count + count×(u16 tag, u16 type, u32 cnt, 4B value/offset).
      tag 0x11 = ContentIdentifier (ASCII), 값은 MakerNote 시작 기준 offset 에 위치.
    경계검사·try/except 로 방어 — 손상/비-Apple 이면 None."""
    import struct
    try:
        if not isinstance(makernote, (bytes, bytearray)):
            return None
        mn = bytes(makernote)
        if not mn.startswith(b"Apple iOS\x00\x00\x01MM"):
            return None
        off = 14
        if off + 2 > len(mn):
            return None
        count = struct.unpack(">H", mn[off:off + 2])[0]
        off += 2
        for _i in range(min(count, 256)):
            if off + 12 > len(mn):
                break
            tag, _typ, cnt = struct.unpack(">HHI", mn[off:off + 8])
            valoff = mn[off + 8:off + 12]
            off += 12
            if tag == 0x11:
                voff = struct.unpack(">I", valoff)[0]
                if cnt <= 4:
                    raw = valoff[:cnt]
                else:
                    if voff < 0 or voff + cnt > len(mn):
                        return None
                    raw = mn[voff:voff + cnt]
                uuid = raw.decode("ascii", "ignore").strip("\x00").strip()
                # UUID 형태 (8-4-4-4-12) 가벼운 검증
                if _re.match(r"^[0-9A-Fa-f]{8}-[0-9A-Fa-f]{4}-[0-9A-Fa-f]{4}-"
                             r"[0-9A-Fa-f]{4}-[0-9A-Fa-f]{12}$", uuid):
                    return uuid.upper()
                return uuid if uuid else None
    except Exception:
        return None
    return None


def _count_xmp_faces(xmp_text: str) -> Optional[int]:
    """XMP 텍스트에서 mwg-rs RegionList 의 Face 영역 개수. RegionList 없으면 None."""
    if not xmp_text or "RegionList" not in xmp_text:
        return None
    try:
        # mwg-rs:Type="Face" (속성형) + <mwg-rs:Type>Face (요소형) 둘 다 카운트
        n = len(_re.findall(r'mwg-rs:Type\s*=\s*"Face"', xmp_text, _re.IGNORECASE))
        n += len(_re.findall(r'<mwg-rs:Type>\s*Face', xmp_text, _re.IGNORECASE))
        return n
    except Exception:
        return None


def _gps_altitude(gps) -> Optional[float]:
    """GPS IFD: tag6(GPSAltitude rational) signed by tag5(0=above/1=below sea) → meters."""
    try:
        import math
        alt = gps.get(6)
        if alt is None:
            return None
        val = float(alt)
        if not math.isfinite(val):
            return None
        ref = gps.get(5)
        below = False
        if isinstance(ref, (bytes, bytearray)):
            below = (len(ref) > 0 and ref[0] == 1)
        elif ref is not None:
            try:
                below = (int(ref) == 1)
            except Exception:
                below = False
        if below:
            val = -val
        return round(val, 3)
    except Exception:
        return None


def _gps_float(gps, tag) -> Optional[float]:
    """GPS IFD rational tag → float (heading/accuracy 등). NaN/Inf 가드."""
    try:
        import math
        v = gps.get(tag)
        if v is None:
            return None
        f = float(v)
        if not math.isfinite(f):
            return None
        return round(f, 3)
    except Exception:
        return None


def _file_offline_or_missing(path: Path) -> bool:
    """파일이 _지금 못 읽는_ 일시 상태인가 — OneDrive 온라인전용 placeholder(미동기화) 또는 부재.
    True면 EXIF/썸네일 실패가 _일시적_ 이라 보고 exif_scanned 마킹을 미뤄 _다음 부팅 재시도_.
    (로컬에 멀쩡한데 디코드만 실패=손상 → 마킹해 무한재시도 방지.) Windows 전용, 실패 시 False.
    🔴 2026-06-17: OneDrive 미동기화 GIF 가 bake 때 못 읽혀 dims None+썸네일 없음으로 영구 회색
    고착되던 버그(exif_scanned=1 굳힘) 방지."""
    import os as _os
    try:
        if not _os.path.exists(str(path)):
            return True   # 외장하드 분리/이동 = 다음에 돌아올 수 있음
        import ctypes
        attr = ctypes.windll.kernel32.GetFileAttributesW(str(path))
        if attr == 0xFFFFFFFF:
            return True
        FILE_ATTRIBUTE_OFFLINE = 0x1000
        RECALL_ON_OPEN = 0x40000
        RECALL_ON_DATA_ACCESS = 0x400000
        return bool(attr & (FILE_ATTRIBUTE_OFFLINE | RECALL_ON_OPEN | RECALL_ON_DATA_ACCESS))
    except Exception:
        return False


def extract_meta(path: Path) -> dict:
    """이미지 1회 열어 메타 추출 → {taken_at, gps_lat, gps_lon, width, height, cam_make, cam_model}.

    - width/height: _모든_ 사진(png 스크린샷 포함) — img.size, EXIF 방향(0x0112)으로 가로/세로 보정.
      → justified 그리드의 진짜 가로/세로 구분 근거. (이게 없어 4:3 기본으로 깔리던 문제 해결)
    - taken_at/gps/cam: EXIF 있는 포맷(jpg/heic/tif)만. 없으면 None.
    실패해도 빈 dict 가 아니라 부분값 반환 (size 만이라도).
    """
    out = {"taken_at": None, "gps_lat": None, "gps_lon": None,
           "width": None, "height": None, "cam_make": None, "cam_model": None,
           "src_url": None,
           # ── 확장 메타 (schema v17) ──
           "utc_offset": None, "gps_alt": None, "gps_heading": None,
           "gps_accuracy": None, "lens_model": None,
           "is_live_photo": None, "content_id": None,
           "has_hdr": None, "faces_count": None,
           "is_screenshot": None, "country": None, "is_animated": None}
    try:
        from PIL import Image
        with Image.open(str(path)) as img:
            w, h = img.size
            # 🆕 2026-06-17: 움짤(애니 GIF/WebP/APNG) 판정 — 격자 배지 + hover 시 원본 재생용. (같은 1회 open)
            try:
                out["is_animated"] = 1 if getattr(img, "is_animated", False) else 0
            except Exception:
                out["is_animated"] = 0
            # 출처 URL (삼성 인터넷 웹 캡처 등) — 같은 1회 open 패스에서 추출(추가 비용 ~0).
            try:
                out["src_url"] = _extract_src_url(img, path)
            except Exception:
                out["src_url"] = None
            exif = None
            try:
                exif = img.getexif()
            except Exception:
                exif = None
            # 방향 보정 — 5/6/7/8 은 90° 회전이라 표시 시 가로↔세로 뒤바뀜.
            orient = None
            if exif:
                try:
                    orient = exif.get(0x0112)
                except Exception:
                    orient = None
            if orient in (5, 6, 7, 8):
                w, h = h, w
            if w and h:
                out["width"], out["height"] = int(w), int(h)

            if exif and path.suffix.lower() in _EXIF_EXTS:
                # 촬영장비 (main IFD): Make(0x010F) / Model(0x0110)
                out["cam_make"] = _clean(exif.get(0x010F))
                out["cam_model"] = _clean(exif.get(0x0110))
                # 촬영일 — Exif sub-IFD(0x8769): DateTimeOriginal(0x9003)/Digitized(0x9004), 폴백 DateTime(0x0132)
                try:
                    sub = exif.get_ifd(0x8769)
                except Exception:
                    sub = {}
                raw_dt = (sub.get(0x9003) or sub.get(0x9004) or exif.get(0x0132))
                if raw_dt:
                    txt = str(raw_dt).strip()
                    for fmt in ("%Y:%m:%d %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
                        try:
                            out["taken_at"] = datetime.strptime(txt, fmt).timestamp()
                            break
                        except ValueError:
                            continue
                # GPS — GPSInfo IFD(0x8825): Ref/위도/Ref/경도 = tag 1/2/3/4
                try:
                    gps = exif.get_ifd(0x8825)
                except Exception:
                    gps = {}
                if gps:
                    out["gps_lat"] = _to_degrees(gps.get(2), gps.get(1))
                    out["gps_lon"] = _to_degrees(gps.get(4), gps.get(3))
                    # 확장 GPS: 고도(6,signed by 5) / 방위(17) / 수평정확도(31)
                    out["gps_alt"] = _gps_altitude(gps)
                    out["gps_heading"] = _gps_float(gps, 17)
                    out["gps_accuracy"] = _gps_float(gps, 31)

                # 확장 메타 (EXIF sub-IFD 0x8769 기반)
                # utc_offset: OffsetTimeOriginal(0x9011) → 폴백 OffsetTime(0x9010)
                try:
                    out["utc_offset"] = _normalize_offset(sub.get(0x9011) or sub.get(0x9010))
                except Exception:
                    out["utc_offset"] = None
                # lens_model: LensModel(0xA434)
                try:
                    lm = sub.get(0xA434)
                    out["lens_model"] = str(lm).strip().strip("\x00")[:120] if lm else None
                    if out["lens_model"] == "":
                        out["lens_model"] = None
                except Exception:
                    out["lens_model"] = None
                # is_live_photo + content_id: Apple MakerNote(0x927C) ContentIdentifier(tag 0x11)
                try:
                    mn = sub.get(0x927C)
                    if isinstance(mn, (bytes, bytearray)) and bytes(mn).startswith(b"Apple iOS"):
                        cid = _apple_makernote_content_id(mn)
                        if cid:
                            out["is_live_photo"] = 1
                            out["content_id"] = cid
                        else:
                            out["is_live_photo"] = 0   # Apple 인데 ContentIdentifier 없음 = 정지컷
                    # 비-Apple MakerNote → 라이브포토 여부 불명 → None 유지
                except Exception:
                    pass

            # ── 아래는 _모든 사진_ 공통 (PNG 스크린샷 등 비-EXIF 포함) ──────────────
            # XMP 텍스트 1회 디코드 (faces / hdr / dc:description-screenshot 용)
            xmp_text = None
            try:
                xmp_raw = (getattr(img, "info", None) or {}).get("xmp")
                if xmp_raw:
                    xmp_text = (xmp_raw.decode("utf-8", "ignore")
                                if isinstance(xmp_raw, (bytes, bytearray)) else str(xmp_raw))
            except Exception:
                xmp_text = None

            # faces_count: XMP mwg-rs RegionList 의 Face 영역 수. XMP 없으면 None.
            try:
                out["faces_count"] = _count_xmp_faces(xmp_text) if xmp_text else None
            except Exception:
                out["faces_count"] = None

            # has_hdr: MPO(Apple HDR 듀얼) 또는 XMP 에 hdrgainmap 토큰. 검사했으니 0/1 확정.
            try:
                hdr = 0
                if (getattr(img, "format", None) or "").upper() == "MPO":
                    hdr = 1
                elif xmp_text and "hdrgainmap" in xmp_text.lower():
                    hdr = 1
                out["has_hdr"] = hdr
            except Exception:
                out["has_hdr"] = None

            # 삼성 SEF 레코드 1회 읽기 (screenshot / MCC 국가). jpg/jpeg 만.
            sef = {}
            if path.suffix.lower() in (".jpg", ".jpeg"):
                try:
                    sef = _read_sef_records(path)
                except Exception:
                    sef = {}

            # country: 삼성 SEF MCC_Data → ISO 코드. 아이폰(MCC 없음) → None.
            try:
                out["country"] = _mcc_to_country(sef.get("MCC_Data")) if sef else None
            except Exception:
                out["country"] = None

            # is_screenshot: iOS ImageDescription / XMP dc:description / 삼성 SEF / 파일명.
            #   사진을 _직접 검사_ 했으므로 항상 0 또는 1 (None 아님).
            try:
                shot = 0
                # (1) iOS: ImageDescription(0x010E) == 'Screenshot' (PNG 포함 getexif)
                try:
                    desc = exif.get(0x010E) if exif else None
                    if desc and "screenshot" in str(desc).strip().lower():
                        shot = 1
                except Exception:
                    pass
                # (2) XMP dc:description == Screenshot
                if not shot and xmp_text:
                    m = _re.search(r"dc:description.*?>(.*?)<", xmp_text,
                                   _re.IGNORECASE | _re.DOTALL)
                    if m and "screenshot" in m.group(1).lower():
                        shot = 1
                    elif _re.search(r'dc:description\s*=\s*"[^"]*screenshot',
                                    xmp_text, _re.IGNORECASE):
                        shot = 1
                # (3) 삼성 SEF: Samsung_Capture_Info payload == b'Screenshot'
                if not shot and sef:
                    ci = sef.get("Samsung_Capture_Info")
                    if isinstance(ci, (bytes, bytearray)) and \
                            b"screenshot" in bytes(ci).lower():
                        shot = 1
                # (4) 파일명 패턴 (Screenshot_/스크린샷/screencap)
                if not shot and _SCREENSHOT_NAME_RE.search(path.name):
                    shot = 1
                out["is_screenshot"] = shot
            except Exception:
                out["is_screenshot"] = 0
    except Exception as e:
        logger.debug("[exif] read skip %s (%s)", path.name, e)
    return out


def _normalize_offset(v) -> Optional[str]:
    """EXIF OffsetTime 값을 '+09:00' 형태로 정규화. '+0900' → '+09:00'."""
    if v is None:
        return None
    try:
        s = str(v).strip().strip("\x00")
        if not s:
            return None
        # 콜론 없는 ±HHMM → ±HH:MM
        m = _re.match(r"^([+-])(\d{2}):?(\d{2})$", s)
        if m:
            return f"{m.group(1)}{m.group(2)}:{m.group(3)}"
        return s[:6] if _re.match(r"^[+-]\d{2}:\d{2}$", s) else None
    except Exception:
        return None


def _mp4_extra_meta(path: Path, track_fps=None) -> dict:
    """경량 MP4/MOV 박스 워크로 확장 메타 추출 (probe 가 안 주는 것만).
    반환 {utc_offset, cam_make, cam_model, is_slowmo}. 실패해도 부분/빈 dict (백필 안전).

    - moov-at-head / moov-at-end 모두 처리 (head ~2MB + tail ~2MB 만 읽어 mdat 스킵).
    - mdta keyed meta(keys+ilst) + udta(auth/smta/mdln) 파싱.
    - utc_offset: 'com.apple.quicktime.creationdate'(...+0900) 또는
      'com.samsung.android.utc_offset'(+0900) → '+09:00'.
    - cam_make/model: udta auth(='Galaxy S23 Ultra') + smta 내 mdln(='SM-S918N'),
      또는 mdta 'com.android.model'.
    - is_slowmo: 캡처fps('com.android.capture.fps' float / 애플 framereadout) 와
      트랙 fps 비교 — 트랙 fps≥100 또는 트랙fps ≫ 캡처fps 면 1, 아니면 0.
    """
    import struct

    CAP = 2_000_000

    def _read_chunks() -> bytes:
        try:
            with open(path, "rb") as f:
                f.seek(0, 2)
                size = f.tell()
                if size <= CAP * 2:
                    f.seek(0)
                    return f.read()
                f.seek(0)
                head = f.read(CAP)
                f.seek(size - CAP)
                tail = f.read(CAP)
                # head+tail — moov 가 어느 쪽에 있든 그 블록은 통째로 잡힘(보통 <2MB)
                return head + tail
        except Exception:
            return b""

    def _parse_meta(data, bstart, bend) -> dict:
        # QuickTime meta = version/flags 없음; ISO meta = 4B 있음 → 첫 자식으로 판별
        def ft(p):
            return data[p + 4:p + 8] if p + 8 <= bend else None
        p = bstart
        known = (b"hdlr", b"keys", b"ilst", b"mdta", b"dinf")
        if ft(p) not in known and ft(p + 4) in known:
            p += 4
        keys = None
        ilst = None
        while p + 8 <= bend:
            try:
                s = struct.unpack(">I", data[p:p + 4])[0]
            except Exception:
                break
            t = data[p + 4:p + 8]
            if s < 8 or p + s > bend:
                break
            if t == b"keys":
                try:
                    cnt = struct.unpack(">I", data[p + 12:p + 16])[0]
                    kp = p + 16
                    ks = []
                    for _i in range(min(cnt, 512)):
                        if kp + 8 > bend:
                            break
                        ksz = struct.unpack(">I", data[kp:kp + 4])[0]
                        if ksz < 8 or kp + ksz > bend:
                            break
                        ks.append(data[kp + 8:kp + ksz].decode("ascii", "replace"))
                        kp += ksz
                    keys = ks
                except Exception:
                    keys = None
            elif t == b"ilst":
                ilst = (p + 8, p + s)
            p += s
        meta = {}
        if keys and ilst:
            p, end = ilst
            while p + 8 <= end:
                try:
                    s = struct.unpack(">I", data[p:p + 4])[0]
                    idx = struct.unpack(">I", data[p + 4:p + 8])[0]
                except Exception:
                    break
                if s < 8:
                    break
                dp = p + 8
                if dp + 16 <= p + s:
                    try:
                        dsz = struct.unpack(">I", data[dp:dp + 4])[0]
                        payload = data[dp + 16:dp + min(dsz, s - 8)]
                        if 1 <= idx <= len(keys):
                            meta[keys[idx - 1]] = payload
                    except Exception:
                        pass
                p += s
        return meta

    def _parse_udta(data, bstart, bend) -> dict:
        ud = {}
        p = bstart
        while p + 8 <= bend:
            try:
                s = struct.unpack(">I", data[p:p + 4])[0]
            except Exception:
                break
            t = data[p + 4:p + 8]
            if s < 8 or p + s > bend:
                break
            body = data[p + 8:p + s]
            if t in (b"auth", b"smta", b"mdln", b"cami"):
                ud[t.decode("ascii", "replace")] = body
            p += s
        return ud

    mdta = {}
    udta = {}

    def _walk(data, start, end, depth=0):
        if depth > 8:
            return
        p = start
        while p + 8 <= end:
            try:
                s = struct.unpack(">I", data[p:p + 4])[0]
            except Exception:
                break
            t = data[p + 4:p + 8]
            hdr = 8
            if s == 1:
                try:
                    s = struct.unpack(">Q", data[p + 8:p + 16])[0]
                    hdr = 16
                except Exception:
                    break
            if s < 8 or p + s > end:
                break
            if t == b"meta":
                try:
                    mdta.update(_parse_meta(data, p + hdr, p + s))
                except Exception:
                    pass
            elif t == b"udta":
                try:
                    udta.update(_parse_udta(data, p + hdr, p + s))
                except Exception:
                    pass
            if t in (b"moov", b"udta", b"trak", b"mdia", b"minf"):
                _walk(data, p + hdr, p + s, depth + 1)
            p += s

    out = {"utc_offset": None, "cam_make": None, "cam_model": None, "is_slowmo": None}
    try:
        data = _read_chunks()
        if not data:
            return out
        # head+tail 를 이어붙였으므로 순차 워크는 경계에서 끊김 → 'moov' 박스를 _직접 탐색_
        # 후 그 박스만 워크 (moov-at-head/at-end 모두 커버). 'moov' 시그니처(=size 앞 4B)로 위치.
        searched = False
        idx = 0
        while True:
            mpos = data.find(b"moov", idx)
            if mpos < 4:
                if mpos < 0:
                    break
                idx = mpos + 4
                continue
            box_start = mpos - 4
            try:
                msz = struct.unpack(">I", data[box_start:box_start + 4])[0]
            except Exception:
                idx = mpos + 4
                continue
            if 8 <= msz <= len(data) - box_start:
                _walk(data, box_start, box_start + msz)
                searched = True
                break
            idx = mpos + 4
        if not searched:
            # 폴백: 통째 순차 워크 (작은 파일 / moov-at-head 정상 케이스)
            _walk(data, 0, len(data))
    except Exception:
        return out

    def _txt(b):
        try:
            return bytes(b).decode("utf-8", "ignore").strip("\x00").strip() if b is not None else None
        except Exception:
            return None

    # utc_offset
    try:
        cd = _txt(mdta.get("com.apple.quicktime.creationdate"))
        if cd:
            m = _re.search(r"([+-]\d{2}):?(\d{2})$", cd)
            if m:
                out["utc_offset"] = f"{m.group(1)}:{m.group(2)}"
        if not out["utc_offset"]:
            so = _txt(mdta.get("com.samsung.android.utc_offset"))
            if so:
                out["utc_offset"] = _normalize_offset(so)
    except Exception:
        pass

    # cam_make / cam_model (갤럭시 등 안드)
    try:
        model = None
        make = None
        # mdta 우선
        m_model = _txt(mdta.get("com.android.model")) or _txt(mdta.get("com.android.manufacturer"))
        # udta auth = 'Galaxy S23 Ultra' (앞 6B prefix 제거)
        auth = udta.get("auth")
        auth_txt = None
        if auth:
            try:
                # 4B version/flags + 2B lang/len prefix 후 텍스트 (관측). 비-ASCII 헤더 제거.
                auth_txt = _re.sub(r"^[\x00-\x1f]+", "",
                                   bytes(auth).decode("utf-8", "ignore")).strip("\x00").strip()
            except Exception:
                auth_txt = None
        # smta 안에 'mdln'<len><value> 형태로 모델명
        mdln_val = None
        for box in (udta.get("smta"), udta.get("mdln")):
            if not box:
                continue
            b = bytes(box)
            i = b.find(b"mdln")
            if i >= 0:
                seg = b[i + 4:]
                # 일부 변형은 4B 길이 prefix → ASCII 시작 위치 탐색
                mm = _re.search(rb"([A-Za-z][A-Za-z0-9_\- ]{2,40})", seg)
                if mm:
                    mdln_val = mm.group(1).decode("ascii", "ignore").strip()
            elif box is udta.get("mdln"):
                mm = _re.search(rb"([A-Za-z][A-Za-z0-9_\- ]{2,40})", b)
                if mm:
                    mdln_val = mm.group(1).decode("ascii", "ignore").strip()

        model = m_model or mdln_val or auth_txt
        if model:
            low = (auth_txt or model).lower()
            if "galaxy" in low or "samsung" in low or (mdln_val or "").upper().startswith("SM-"):
                make = "samsung"
            out["cam_model"] = model[:120]
            out["cam_make"] = make
    except Exception:
        pass

    # is_slowmo: 트랙 fps vs 캡처 fps
    try:
        cap_fps = None
        cf = mdta.get("com.android.capture.fps")
        if isinstance(cf, (bytes, bytearray)) and len(cf) >= 4:
            try:
                cap_fps = struct.unpack(">f", bytes(cf)[:4])[0]
            except Exception:
                cap_fps = None
            if cap_fps is None or cap_fps <= 0:
                # 일부는 ASCII 숫자
                t = _txt(cf)
                try:
                    cap_fps = float(t) if t else None
                except Exception:
                    cap_fps = None
        tf = None
        try:
            tf = float(track_fps) if track_fps else None
        except Exception:
            tf = None
        slow = None
        if tf is not None:
            slow = 0
            if tf >= 100:
                slow = 1
            elif cap_fps and cap_fps > 0 and tf >= cap_fps * 2.5:
                slow = 1
        out["is_slowmo"] = slow
    except Exception:
        pass

    return out


def _parse_iso_ts(s) -> Optional[float]:
    """ISO8601 → unix ts. 'Z'(UTC) 와 '+0900'(콜론 없는 오프셋, 아이폰 creationdate) 모두 처리.
    실패 시 None."""
    if not s:
        return None
    import re
    txt = str(s).strip().replace("Z", "+00:00")
    txt = re.sub(r"([+-]\d{2})(\d{2})$", r"\1:\2", txt)   # +0900 → +09:00 (fromisoformat 호환)
    try:
        return datetime.fromisoformat(txt).timestamp()
    except Exception:
        pass
    for fmt in ("%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%dT%H:%M:%S"):
        try:
            return datetime.strptime(str(s).strip()[:25], fmt).timestamp()
        except Exception:
            pass
    return None


def extract_video_meta(path: Path) -> dict:
    """영상 메타 → {taken_at, width, height, duration, vcodec, fps}. taken_at = creation_time(촬영일).
    🔴 추출 = mpv(libmpv) 전담. ffmpeg 내장이라 ffprobe 가 읽는 건 다 읽고 더 빠름 — 회전보정
    width/height + fps + GPS + 장비 + 진짜 촬영일(quicktime.creationdate). (2026-06-06 ffmpeg 제거)
    (영상은 EXIF 없어 creation_time/quicktime.creationdate 가 유일 날짜원.)"""
    out = {"taken_at": None, "width": None, "height": None,
           "duration": None, "vcodec": None, "fps": None,
           "gps_lat": None, "gps_lon": None, "cam_make": None, "cam_model": None,
           # ── 확장 메타 (schema v17) ──
           "utc_offset": None, "is_slowmo": None}

    try:
        from backend import native_player
        pm = native_player.probe_meta(str(path))
    except Exception as e:
        pm = {}
        logger.debug("[exif] mpv probe skip %s (%s)", path.name, e)
    if pm:
        out["width"] = pm.get("width")
        out["height"] = pm.get("height")
        out["duration"] = pm.get("duration")
        out["vcodec"] = pm.get("vcodec")
        out["fps"] = pm.get("fps")
        out["gps_lat"] = pm.get("gps_lat")
        out["gps_lon"] = pm.get("gps_lon")
        out["cam_make"] = pm.get("cam_make")
        out["cam_model"] = pm.get("cam_model")
        out["taken_at"] = _parse_iso_ts(pm.get("creation"))

    # ── MP4/MOV 박스 워크로 probe 가 못 준 확장 메타 보강 (utc_offset / 갤럭시 장비 / slowmo) ──
    try:
        track_fps = pm.get("fps") if pm else None
        extra = _mp4_extra_meta(path, track_fps)
    except Exception as e:
        extra = {}
        logger.debug("[exif] mp4 extra skip %s (%s)", path.name, e)
    if extra:
        # utc_offset / is_slowmo 는 probe 가 안 주는 신규 필드 → 그대로 채움
        if extra.get("utc_offset"):
            out["utc_offset"] = extra["utc_offset"]
        if extra.get("is_slowmo") is not None:
            out["is_slowmo"] = extra["is_slowmo"]
        # 장비: probe 가 못 채운 경우(갤럭시)만 보강 — 아이폰은 probe 값 유지(덮어쓰지 않음)
        if not out.get("cam_make") and extra.get("cam_make"):
            out["cam_make"] = extra["cam_make"]
        if not out.get("cam_model") and extra.get("cam_model"):
            out["cam_model"] = extra["cam_model"]

    # 🔴 다운받은 영상 = creation_time 없음 → mtime(다운로드시각)이 "오늘"로 오인됨.
    #   추출은 됐는데(width 있음) 촬영일이 없으면 taken_at=0(날짜 미상) 으로 _명시_ →
    #   타임라인 '오늘'이 아니라 '날짜 미상'(맨 아래)으로. (mtime fallback 차단.)
    if out["taken_at"] is None and out["width"] is not None:
        out["taken_at"] = 0
    return out


def extract_audio_meta(path: Path) -> dict:
    """음악 메타 → {duration, mtitle, martist}. mpv 태그 추출(표시·총시간용)."""
    out = {"duration": None, "mtitle": None, "martist": None}
    try:
        from backend import native_player
        pm = native_player.probe_audio_meta(str(path))
    except Exception as e:
        pm = {}
        logger.debug("[exif] audio probe skip %s (%s)", path.name, e)
    if pm:
        out["duration"] = pm.get("duration")
        out["mtitle"] = pm.get("title")
        out["martist"] = pm.get("artist")
    return out


def run_exif_backfill(hub_index, *, stop_check=None, batch: int = 150,
                      batch_pause: float = 0.4, types=None, idle_check=None) -> int:
    """exif_scanned=0 사진/영상/오디오를 배치로 처리. 파일당 1회 EXIF → set_exif(DB 캐시).

    stop_check(): True 반환 시 즉시 중단 (종료 시그널 등). 반환 = 처리한 항목 수.
    🔴 types=("photo",) 식으로 타입 한정 가능 (사진 우선 패스 → 영상/오디오 패스 분리, 2026-06-13).
    🔴 idle_check(): False(사용자 활동 중)면 양보·대기 (P0-3). 사진패스엔 미전달=항상 실행(가벼움·정렬 필수),
       영상/오디오패스에만 전달(mpv probe 무거움 → 사용 중엔 양보).
    """
    _pil_selftest()   # 🔬 GIF 디코딩 가능 여부를 프로즌 런타임에서 로그로 확인(1회)
    # 🔴 부팅 1회: 옛날에 _못 읽어_(width NULL) 굳은 사진을 재큐 → 이제 읽히면 성공(움짤 배지·썸네일 복구).
    #   사진 패스(types None 또는 photo 포함)에서만, 프로세스당 1회. 손상 파일은 바운드 재시도가 다시 마킹.
    global _FAILED_REQUEUE_DONE
    if not _FAILED_REQUEUE_DONE and (types is None or "photo" in tuple(types)):
        _FAILED_REQUEUE_DONE = True
        try:
            n = hub_index.requeue_failed_image_scans()
            if n:
                logger.info("[exif] 굳은 실패 사진 %d개 재큐(width NULL) → 재시도", n)
        except Exception:
            logger.debug("[exif] requeue failed-scans skip", exc_info=True)
    try:
        pending = hub_index.count_pending_exif(types)
    except Exception:
        pending = -1
    if pending == 0:
        return 0
    # 비차단 단일 실행 — 이미 다른 호출(부팅 스레드 vs rescan)이 돌면 즉시 양보.
    if not _BACKFILL_RUN_LOCK.acquire(blocking=False):
        logger.info("[exif] backfill already running — skip duplicate (pending=%s)", pending)
        return 0
    try:
        return _run_exif_backfill_inner(hub_index, stop_check, batch, batch_pause, pending, types, idle_check)
    finally:
        _BACKFILL_RUN_LOCK.release()


def _exif_workers() -> int:
    try:
        import os as _os
        from backend import baking_power
        full = max(2, min((_os.cpu_count() or 4) - 2, 4))   # 🔵 2026-06-20 6→4 캡(사용자 "max 4"): 썸/프리뷰와 일관 + 메모리 피크↓
        return baking_power.scale_workers(full)   # 사용 중=2 / idle·standby=4
    except Exception:
        return 4


def _exif_parallel(hub_index, stop_check, batch, batch_pause, types) -> int:
    """🔴 2026-06-16: 사진 EXIF 백필 _병렬_ (촬영일/해상도/GPS 빨리 채워 정렬·장소 빨리 정밀화).
    extract_meta=파일읽기+파싱(I/O 많아 GIL 일부 해제) → 병렬 효과. set_exif 는 _conn 락으로 직렬(안전)."""
    import concurrent.futures as _cf
    N = _exif_workers()

    def _one(it):
        try:
            t = it.get("type")
            if t == "video":
                m = extract_video_meta(Path(it["path"]))
            elif t == "audio":
                m = extract_audio_meta(Path(it["path"]))
            else:
                m = extract_meta(Path(it["path"]))
            # 🔴 2026-06-18: width=None(못 읽음)이어도 _이번 런에선 무조건 1회 마킹_.
            #   옛 '마킹 보류 후 재시도'는 같은 항목이 매 배치 재조회돼 _런 내 무한/폭주_(특히 OneDrive
            #   오프라인 파일은 CAP 도 없어 무한 루프 → progress 18,750·"멈추지 않고 증가")의 원인이었음.
            #   일시적 실패(복사중·OneDrive 미동기)는 부팅마다 requeue_failed_image_scans 가 _최대 3회_
            #   재시도(width NULL + scan_attempts<3, bound) → 그 안에 회복. 영구 실패는 3회 후 포기.
            hub_index.set_exif(it["id"], **m)
        except Exception:
            try:
                hub_index.set_exif(it["id"])   # 실패해도 마커 → 무한 재시도 방지
            except Exception:
                pass

    total = 0
    pool = _cf.ThreadPoolExecutor(max_workers=N)
    try:
        while True:
            if stop_check and stop_check():
                break
            try:
                rows = hub_index.items_pending_exif(batch, types)
            except Exception:
                logger.debug("[exif] pending query failed", exc_info=True)
                break
            if not rows:
                break
            list(pool.map(_one, rows))   # 배치 병렬 + 완료 대기(배리어)
            total += len(rows)
            logger.info("[exif] backfill progress: %d (workers=%d)", total, N)
            time.sleep(batch_pause)
    finally:
        pool.shutdown(wait=True)
    if total:
        logger.info("[exif] backfill done: %d items (촬영일/GPS DB 캐시)", total)
    return total


def _run_exif_backfill_inner(hub_index, stop_check, batch, batch_pause, pending, types=None, idle_check=None) -> int:
    logger.info("[exif] backfill start (pending=%s)", pending)
    # 🔴 2026-06-17: 사진·영상·음악 _전부 병렬_. probe_meta=호출마다 _fresh mpv 인스턴스_(native_player
    #   :809 새 MPV→terminate)라 병렬안전. 옛날엔 영상/오디오만 직렬+idle양보였는데(mpv 무겁다 판단) 그게
    #   _시간을 다 잡아먹음_(사용자). 풀스피드 결정대로 병렬화 → _exif_parallel 의 _one 이 타입별
    #   (extract_video/audio/meta) 라우팅. idle_check 인자는 호환 위해 남기되 미사용.
    return _exif_parallel(hub_index, stop_check, batch, batch_pause, types)


def run_video_pretranscode(hub_index, *, stop_check=None, arrival_check=None) -> int:
    """🔴 HEVC 영상 백그라운드 사전 변환 (2026-06-05) — '어떤 건 바로, 어떤 건 변환대기' 안정화.
    부팅 후 1회: 비-h264 영상을 미리 h264 캐시로 변환 → 모든 영상 _첫 재생부터 즉시_.
    - 한 번에 하나씩(순차), 이미 캐시된 건 skip, 전송 중이면 대기(디스크 경합 방지).
    - on-demand 재생과 _같은 per-file 락_ 으로 중복 변환 방지.
    arrival_check(): True 면 전송 중 → 변환 보류. stop_check(): True 면 종료.
    """
    try:
        from backend.api_share_video import (
            _ffmpeg_paths, _is_h264_compatible, _transcoded_path,
            _transcode_to_h264, _get_video_lock,
        )
    except Exception:
        return 0
    ffmpeg, _ffprobe = _ffmpeg_paths()
    if not ffmpeg:
        return 0
    try:
        rows = hub_index.videos_for_transcode()
    except Exception:
        logger.debug("[video] pretranscode query failed", exc_info=True)
        return 0
    # 변환 필요한 것만 (비-h264 + 캐시 없음)
    todo = []
    for r in rows:
        vcodec = (r.get("vcodec") or "").lower()
        if not vcodec or _is_h264_compatible(vcodec):
            continue
        p = Path(r["path"])
        if not p.is_file():
            continue
        dst = _transcoded_path(p)
        if dst.is_file() and dst.stat().st_size > 0:
            continue
        todo.append((p, dst))
    if not todo:
        return 0
    logger.info("[video] pretranscode start (%d HEVC 영상)", len(todo))
    done = 0
    for p, dst in todo:
        if stop_check and stop_check():
            break
        # 전송 중이면 끝날 때까지 대기 (디스크 읽기/쓰기 경합 방지).
        waited = 0
        while arrival_check and arrival_check() and waited < 600:
            if stop_check and stop_check():
                return done
            time.sleep(2.0); waited += 2
        try:
            lock = _get_video_lock(str(dst))   # on-demand 와 동일 락 → 중복 변환 방지
            with lock:
                if dst.is_file() and dst.stat().st_size > 0:
                    continue
                ok = _transcode_to_h264(ffmpeg, p, dst)
            if ok:
                done += 1
                logger.info("[video] pretranscode ok: %s (%d/%d)", p.name, done, len(todo))
        except Exception:
            logger.debug("[video] pretranscode skip %s", p.name, exc_info=True)
        time.sleep(0.5)   # CPU 숨 돌리기
    if done:
        logger.info("[video] pretranscode done: %d", done)
    return done


def _clip_workers() -> int:
    """🔴 2026-06-18 (사용자): 클립 굽기 = _직렬 1개_. 병렬(2~4 ffmpeg)이 PC 전체를 버벅이게 만들어
    "캐치박스가 느리다 → 다음부터 안 켬" 이탈 유발. ffmpeg 자체가 멀티스레드라 1개여도 충분, 게다가
    아래 ffmpeg 가 _저우선순위+스레드제한_ 으로 돌아 전경 작업 양보. 급한 건 hover 시 on-demand 생성."""
    return 1


def run_preview_pregen(hub_index, data_dir, *, arrival_check=None, idle_check=None) -> int:
    """🔴 HEVC 영상의 480p 5초 _미리보기 클립_ 을 백그라운드 순차 사전생성 (2026-06-06).
    → 격자 hover 시 0초 캐시 히트(변환 대기 없음). h264 는 raw 라 불필요(생성 안 함).
    경량(480p ultrafast ~1MB) + 낮은 우선순위 + 사용자 hover 변환 양보 + 전송 중 대기 +
    종료 시 즉시 중단. 이미 캐시된 건 skip → 보통 새 영상만 처리(증분).
    🔴 idle_check(): False(사용자 활동 중)면 양보·대기 (P0-3 — 클립 인코딩이 가장 무거움).
    🔴 단일 실행 보장(_PREGEN_RUN_LOCK) — 동시 호출되면 _하나만_ 돌고 나머지는 즉시 skip.
    🔵 2026-06-20: 사진 굽기(작은썸/2048 프리뷰) 패스가 도는 중이면 _보류_(skip) → 클립 ffmpeg 가
       프리뷰 굽기와 _병렬로 안 돌게_. 이미지 패스를 끝낸 파이프라인이 그 뒤 clip 단계서 다시 호출함
       (boot/rescan 둘 다 thumb→preview→…→clip 순). 이유=클립 굽는 중 영상 재생하면 끊김(사용자)."""
    try:
        from backend import thumb_prewarm
        if thumb_prewarm.image_pass_active():
            logger.debug("[preview] pregen 보류 — 사진(썸/프리뷰) 패스 진행 중, 클립은 그 뒤")
            return 0
    except Exception:
        pass
    if not _PREGEN_RUN_LOCK.acquire(blocking=False):
        logger.debug("[preview] pregen already running — skip")
        return 0
    try:
        return _run_preview_pregen_inner(hub_index, data_dir, arrival_check=arrival_check, idle_check=idle_check)
    finally:
        try:
            from backend import bg_progress
            bg_progress.clear("preview")    # 모든 종료 경로에서 진행률 정리
        except Exception:
            pass
        _PREGEN_RUN_LOCK.release()


def _run_preview_pregen_inner(hub_index, data_dir, *, arrival_check=None, idle_check=None) -> int:
    try:
        from backend.api_main import (
            pregen_preview_clip, _hub_video_cache_path, pregen_stopped, _HUB_TC,
        )
        from backend.api_share_video import _ffmpeg_paths, _is_h264_compatible
    except Exception:
        return 0
    if pregen_stopped():
        return 0
    ffmpeg, _ = _ffmpeg_paths()
    if not ffmpeg:
        return 0
    cache_dir = Path(data_dir) / "hub_cache" / "videos"
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
    except Exception:
        return 0
    try:
        rows = hub_index.videos_for_transcode()
    except Exception:
        logger.debug("[preview] pregen query failed", exc_info=True)
        return 0
    todo = []
    for r in rows:
        # 🔴 2026-06-17: _모든 영상_ 5초 클립 굽기 (h264 스킵 _제거_). 옛 h264 스킵은 'h264=raw 재생'
        #   가정이었지만, 외장하드 _분리_ 시엔 h264 도 원본을 못 읽어 재생 불가 → 클립이 _유일한_ 오프라인
        #   재생 수단. 격자 hover 도 클립으로 통일. (코덱 무관, 영상마다 1개. h264 C: 는 소량 낭비뿐.)
        p = Path(r["path"])
        if not p.is_file():
            continue
        dst = _hub_video_cache_path(cache_dir, p, 5)
        if dst.is_file() and dst.stat().st_size > 0:
            continue   # 이미 캐시됨
        todo.append((p, r.get("duration")))
    if not todo:
        return 0
    # 🔵 2026-06-20 외장하드 영상 _우선_: 시스템드라이브(C:) 아닌 드라이브 영상을 먼저 구움.
    #   외장하드는 빼는 물건 → 분리 전에 클립을 확보해야 오프라인서 5초 재생 가능(사용자: "분리시 클립
    #   동작하게"). 클립이 영상의 _유일한_ 오프라인 재생 수단(원본 못 읽음). 썸네일 external-first 와 동일.
    try:
        import os as _os2
        _sysdrv = (_os2.environ.get("SystemDrive", "C:") or "C:").upper()
        todo.sort(key=lambda t: 1 if (_os2.path.splitdrive(str(t[0]))[0].upper()
                                      in ("", _sysdrv)) else 0)
    except Exception:
        pass
    from backend import bg_progress
    import concurrent.futures as _cf
    _total = len(todo)
    bg_progress.update("preview", 0, _total)
    # 🔴 2026-06-17: 클립 굽기 _병렬화_ (옛 직렬 + sleep 0.3 + idle 대기 = 사진 9천장보다 느림).
    #   ffmpeg 각 프로세스가 멀티스레드라 N(코어//4, 2~4)개 동시면 충분(과하면 경합). idle-gate 제거
    #   (풀스피드, 사용자 결정 — SSD·다코어라 감상 방해 X). 전송 중(arrival)엔 _제출 보류_ 만 유지.
    N = _clip_workers()
    logger.info("[preview] pregen start (%d 클립, %d 병렬)", _total, N)
    done = 0
    pool = _cf.ThreadPoolExecutor(max_workers=N)
    inflight = set()

    def _one(p, dur):
        try:
            return 1 if pregen_preview_clip(cache_dir, ffmpeg, p, 5, duration=dur) else 0
        except Exception:
            logger.debug("[preview] pregen skip %s", p.name, exc_info=True)
            return 0

    def _reap(fs):
        nonlocal done
        for f in fs:
            try:
                done += f.result()
            except Exception:
                pass
        bg_progress.update("preview", done, _total)

    try:
        for p, dur in todo:
            if pregen_stopped():
                break
            # 전송 중이면 대기 (업로드 우선 — 사용자가 폰 전송을 기다리는 중)
            while arrival_check and arrival_check():
                if pregen_stopped():
                    break
                time.sleep(1.0)
            # 🔴 2026-06-18 idle-gate _부활_ (사용자: 클립 ffmpeg 가 PC 먹통) — 활동 중이면 대기,
            #   유휴일 때만 클립 인코딩. 사용자가 만지면 멈춤 = 항상 빠른 체험.
            while idle_check and not idle_check():
                if pregen_stopped():
                    break
                time.sleep(0.8)
            if pregen_stopped():
                break
            # 백프레셔: in-flight ≤ N
            while len(inflight) >= N:
                d, inflight = _cf.wait(inflight, return_when=_cf.FIRST_COMPLETED)
                inflight = set(inflight)
                _reap(d)
            inflight.add(pool.submit(_one, p, dur))
        _reap(list(inflight))
        inflight.clear()
    finally:
        try:
            pool.shutdown(wait=True, cancel_futures=True)
        except TypeError:
            pool.shutdown(wait=True)   # py<3.9 폴백
        bg_progress.clear("preview")
    if done:
        logger.info("[preview] pregen done: %d clips (workers=%d)", done, N)
    return done
