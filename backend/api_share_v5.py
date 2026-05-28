"""
CatchBox V5 — Share API (per-user 토큰 + access keys 모델)

V5 endpoints (/api/v5/share/*)
==============================
- GET  /api/v5/share/info                   사용자 토큰 + 설정 + 공유 URL base
- POST /api/v5/share/settings               전역 설정 (절전 차단 등)
- GET  /api/v5/share/links                  모든 링크
- GET  /api/v5/share/links/find             scope (source_id, rel) 로 검색
- POST /api/v5/share/links/create           링크 발급 (1폴더=1링크 강제)
- POST /api/v5/share/links/update           링크 옵션 토글
- POST /api/v5/share/links/remove           링크 영구 삭제

V4 엔드포인트는 별도 파일(api_share.py) 에 그대로 유지.
프런트가 V5 로 전환되면 V4 엔드포인트는 Phase 4 에서 제거.

NOTE (2026-05-28 v1 update):
  공유링크 발급/삭제 시 Worker KV OG_META 에 OG 메타 동기화 추가.
  카톡 봇 미리보기 fetch 시 Worker 가 정적 OG HTML 응답 → PC fetch 0.
  KV 키 = "{user_token}:{link.key}" 로 공유링크별 독립 OG meta.

  share URL 형식 (2026-05-28): https://catchbox.co.kr/s/{user_token}?k={link.key}
  옛 형식 ({user_token}.catchbox.co.kr/{link.key}) 폐기 — CT log 봇 트래픽 차단.
"""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any, Optional

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

logger = logging.getLogger("catchbox.api_share_v5")

router = APIRouter()


# ---------------------------------------------------------------------------
# OG meta 헬퍼 (2026-05-28 v1)
# 공유링크별 폴더 메타 (이름·개수·용량·종류·카피) 를 Worker KV 에 동기화.
# 카톡 미리보기 신뢰감 향상 (사진관 / 영상편집자 B2B 타겟).
# ---------------------------------------------------------------------------

_PHOTO_EXTS = {".jpg", ".jpeg", ".png", ".heic", ".webp", ".gif", ".bmp", ".tiff"}
_VIDEO_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v", ".wmv", ".flv"}


# ═══════════════════════════════════════════════════════════════════════════
# 🎨 OG 카드 카피 풀 — 자유 편집 영역
# ═══════════════════════════════════════════════════════════════════════════
#
# 카톡/텔레그램 등에 공유 링크 미리보기 카드가 뜰 때 사용되는 _후미 카피_.
# 카드 형식: "{type} {count}{장|개} · {size} · {COPY}"
#
# 분기 5개 (type/size 자동 감지 → 랜덤 1개 픽):
#   _COPY_HEAVY    — 폴더 ≥ 10 GB (일반 파일 + 대용량)
#   _COPY_PHOTO    — 사진 > 80%
#   _COPY_VIDEO    — 영상 > 80%
#   _COPY_MIXED    — 사진+영상 > 50% 혼합
#   _COPY_GENERAL  — 그 외 일반 파일
#
# 우선순위 (옵션 B):
#   type 우선 → 사진관 80GB RAW 도 PHOTO 톤, 영상 156GB 도 VIDEO 톤.
#   일반 파일 + 대용량만 HEAVY 톤.
#
# 편집 자유:
#   - 추가/삭제/순서 변경 모두 자유.
#   - 코드 재실행 없이 _PC backend 재시작_ 만으로 적용.
#   - 카피 길이 권장 30~50자 (카드 2줄에 맞음).
#   - 이모지·문장부호·영어 섞기 OK.
#
# 적용 시점:
#   share 새로 발급 시 → random.choice() 로 1개 픽 → KV OG_META 에 저장.
#   같은 share = 항상 같은 카피 (cache friendly).
#   같은 폴더 재공유 시 = 새 카피 (덮어쓰기).
# ═══════════════════════════════════════════════════════════════════════════

_COPY_HEAVY = [
    # 신뢰·팩트
    "업로드 없이, 대용량 폴더를 바로 엽니다",
    "100GB도 기다리지 않습니다. PC에서 바로 공유합니다",
    # 역설·도발
    "대용량 공유에서 가장 빠른 업로드는, 업로드하지 않는 것입니다",
    "WeTransfer가 멈추는 곳에서, 내 PC가 시작합니다",
    # 위트
    "100기가짜리 폴더 시키신 분~ 🚀 0초 만에 배달 왔습니다!",
    # 크리에이터
    "RAW, 원본, 마스터. 무겁다고 줄일 필요 없습니다",
    # 친근·파일키위 톤
    "큰 폴더도 올리지 않고 바로 열 수 있어요",
    # 시나리오 — 외장하드
    "외장하드에 있던 폴더도 링크로 바로",
    # 시나리오 — 이메일
    "이메일 대용량 첨부 대신 링크만 툭",
    # 시나리오 — 사진관/영상 스튜디오
    "촬영 원본 100GB도 업로드 대기 없이 바로 전달",
    # 컴맹 친화
    "컴퓨터 잘 몰라도 괜찮습니다. 폴더를 0초 만에 링크로",
]

_COPY_PHOTO = [
    # 신뢰·미니멀
    "압축 없이, 그날의 사진을 원본 그대로",
    "당신의 순간. 픽셀 하나까지 그대로.",
    # 감성·인사이트
    "사진은 줄이지 마세요. 그날도 줄어듭니다",
    "5000장의 시간, 단 1초도 압축하지 않았습니다",
    "아이의 오늘을, 줄어든 화질로 남기지 마세요",
    # 위트
    "카톡으로 보내기엔, 너무 아까운 사진들이니까",
    # 친근·파일키위 톤
    "사진은 줄이지 않고 원본 그대로 받아요",
    # 가족 시나리오
    "우리 가족 사진첩, 클라우드 용량 걱정 없이 원본 그대로",
    # 컴맹·세대 친화
    "부모님도 누르기만 하면 바로 열리는 사진 전송",
    # 사진관 시나리오
    "스튜디오 원본 사진도 편하게 전달",
    # 전문가
    "RAW 사진도 줄이지 않고 그대로",
]

_COPY_VIDEO = [
    # 신뢰·USP
    "영상은 줄이지 말고, 그대로 보내세요",
    "4K를 보냈다면, 4K로 보여야 합니다",
    # 도발·철학
    "카톡이 줄인 영상, 캐치박스는 그대로 보냅니다",
    "압축된 영상은, 이미 다른 영상입니다",
    # 영상 작업자
    "마스터 영상은 마스터 그대로 가야 하니까",
    # 짧은 대비
    "보내는 건 링크, 보는 건 원본",
    # 친근·파일키위 톤
    "영상 화질 줄이지 말고 그대로 보세요",
    # 시나리오 — 차량/IPTV
    "테슬라나 자동차 모니터 브라우저에서도 끊김 없이",
    # 즉시 재생
    "다운로드 대기 없이 누르면 바로 재생",
    # 육아맘 시나리오
    "아이의 성장 동영상, 화질 깨지는 메신저 대신",
    # 사무실/교육
    "회의 영상, 강의 영상도 링크 하나로",
]

_COPY_MIXED = [
    # 안정 감성·인사이트
    "추억은 압축하지 않고, 그대로 남겨야 하니까",
    "추억은 폴더째 와야 합니다",
    # 한국 정서
    "결혼식도, 돌잔치도, 여행도. 원본 그대로.",
    "결혼식은 하루지만, 원본은 오래 남습니다",
    # 위트
    "카톡으로 나누기엔 너무 큰 추억입니다",
    # 가치·독립
    "가족의 순간을, 클라우드 요금제에 가두지 마세요",
    "월 구독료 없이, 우리 가족 사진·영상 평생 보관",
    # 감각·스토리
    "그날의 공기, 소리, 색감. 단 하나의 링크에.",
    # 친근·파일키위 톤
    "사진도 영상도 한 번에, 원본 그대로",
    # 시나리오 — 웨딩
    "결혼식 사진과 영상을 폴더째 공유",
    # 컴맹+여행 시나리오
    "이번 여행 추억, 컴맹인 지인도 1초 만에 확인",
]

_COPY_GENERAL = [
    # 안정·명료
    "클라우드에 올리지 않고, PC에서 바로 공유",
    "파일을 올리지 않고, 폴더를 엽니다",
    "파일 공유, 이제 업로드부터 하지 않아도 됩니다",
    # 구조·인식 전환
    "내 PC 폴더가 바로 공유 링크가 됩니다",
    "공유 링크가 곧 내 PC의 문이 됩니다",
    # 위트
    "업로드 기다릴 시간에 빨리 퇴근합시다! 🚀",
    "올린 적 없는데 공유 완료",
    # 친근·파일키위 톤
    "가입 없이 링크로 바로 확인하세요",
    "광고 없이, 회원가입 없이 바로 열어요",
    # 시나리오 — 이메일
    "이메일 첨부 대신, 폴더째 공유해요",
    # 시나리오 — LAN
    "같은 와이파이라면 CDN보다 빠른 LAN 직결",
]

_COPY_FALLBACK = "캐치박스로 공유한 폴더입니다"


# ═══════════════════════════════════════════════════════════════════════════
# OG 썸네일 생성 — 사진 폴더만 (2026-05-28 v1)
# ═══════════════════════════════════════════════════════════════════════════
# 사진 폴더 공유 시 _첫 사진_ 을 작은 WebP 썸네일로 만들어 base64 인코딩 →
# Worker KV OG_META 의 thumb_b64 필드로 저장 → 카톡/텔레그램 미리보기 카드의
# og:image 로 노출 → 폴더 미리보기 = 자연스러운 캐치박스 홍보.
#
# 적용 조건:
#   - type == "사진" 만 (영상/파일/혼합 분기 제외 — 사용자 결정)
#   - 폴더 안에서 _첫 사진_ (rglob 순회 첫 매칭)
#
# 사이즈 / 포맷:
#   - 400×400 max thumbnail (aspect ratio 유지)
#   - WebP quality 70 (JPEG 대비 효율 좋음)
#   - 결과 ~15 KB → base64 ~20 KB (KV 1MB value 한도 안)
#
# TTL:
#   - Worker KV OG_META expirationTtl = 7일 (카톡 캐시 7일과 매칭)
# ═══════════════════════════════════════════════════════════════════════════

_THUMB_MAX_SIZE = 400  # WebP 400×400 max
_THUMB_QUALITY = 70    # WebP quality (~15 KB)


def _pick_thumb_for_photo_folder(scope_path: Path) -> Optional[str]:
    """폴더의 첫 사진 → 400×400 WebP base64. 실패/사진 없으면 None.

    사용처: _scan_scope_for_og 의 type=='사진' 분기에서만 호출.
    """
    try:
        # PIL lazy import — 사진 분기 만났을 때만 메모리에 올림
        from PIL import Image, ImageOps
        import io
        import base64
    except ImportError:
        logger.debug("[og_meta] PIL not available, thumb skipped")
        return None

    if not scope_path.exists():
        return None

    # 단일 파일 케이스
    if scope_path.is_file():
        target = scope_path
    else:
        # 폴더 — 첫 사진 찾기
        target = None
        try:
            for f in scope_path.rglob("*"):
                try:
                    if not f.is_file():
                        continue
                    if f.suffix.lower() not in _PHOTO_EXTS:
                        continue
                    target = f
                    break
                except OSError:
                    continue
        except OSError:
            return None
        if target is None:
            return None

    # PIL 처리
    try:
        with Image.open(target) as img:
            # EXIF rotation 적용 (폰 사진 세로/가로 정확화)
            img = ImageOps.exif_transpose(img)
            # RGBA / palette → RGB
            if img.mode not in ("RGB", "L"):
                img = img.convert("RGB")
            # 2026-05-28 v1: center square crop — 카톡식 정사각형 미리보기.
            #   원본의 짧은 변을 기준으로 _중앙 정사각형_ 잘라냄 → 400×400 resize.
            #   세로 사진/가로 사진/정사각 모두 _얼굴/중심 피사체 잘림 없이_ 표현.
            #   카톡은 자체 center crop 하지만 우리 모바일/PC 채팅 카드는 ratio 그대로
            #   보여줘서 가로 사진은 위/아래 잘림 → 서버측 crop 으로 모든 플랫폼 통일.
            w, h = img.size
            side = min(w, h)
            left = (w - side) // 2
            top = (h - side) // 2
            img = img.crop((left, top, left + side, top + side))
            img = img.resize((_THUMB_MAX_SIZE, _THUMB_MAX_SIZE), Image.LANCZOS)
            buf = io.BytesIO()
            img.save(buf, "WEBP", quality=_THUMB_QUALITY)
            raw = buf.getvalue()
            b64 = base64.b64encode(raw).decode("ascii")
            logger.debug(
                "[og_meta] thumb generated: %s → %d bytes WebP (%d bytes b64)",
                target.name, len(raw), len(b64),
            )
            return b64
    except (OSError, ValueError, Exception) as e:
        logger.debug("[og_meta] thumb generation failed for %s: %s", target, e)
        return None


def _pick_copy(type_: str, size_mb: float) -> str:
    """type/size 기반 분기 → 해당 풀에서 랜덤 1개 픽 (옵션 B 우선순위).

    우선순위:
      1. type == "사진"     → _COPY_PHOTO   (사진관 80GB 도 PHOTO 톤)
      2. type == "영상"     → _COPY_VIDEO   (156GB 영상도 VIDEO 톤)
      3. type == "사진·영상" → _COPY_MIXED  (가족 추억)
      4. size_mb >= 10240   → _COPY_HEAVY   (일반 파일 + 대용량)
      5. else               → _COPY_GENERAL

    빈 bucket 이면 _COPY_FALLBACK.
    """
    import random
    if type_ == "사진":
        bucket = _COPY_PHOTO
    elif type_ == "영상":
        bucket = _COPY_VIDEO
    elif type_ == "사진·영상":
        bucket = _COPY_MIXED
    elif size_mb >= 10240:  # 10 GB
        bucket = _COPY_HEAVY
    else:
        bucket = _COPY_GENERAL
    return random.choice(bucket) if bucket else _COPY_FALLBACK


def _scan_scope_for_og(scope_path: Path) -> dict:
    """폴더/파일 스캔해 OG meta 데이터 추출.

    반환: {folder, count, size_mb, type} — Worker 가 카톡 미리보기에 사용.
    실패 시 빈 dict → Worker 가 기본 OG 응답 (캐치박스 공유).
    """
    try:
        if not scope_path.exists():
            return {}

        # 단일 파일 케이스
        if scope_path.is_file():
            try:
                size = scope_path.stat().st_size
            except OSError:
                size = 0
            ext = scope_path.suffix.lower()
            type_ = "사진" if ext in _PHOTO_EXTS else "영상" if ext in _VIDEO_EXTS else "파일"
            size_mb = round(size / (1024 * 1024), 2)
            result = {
                "folder": scope_path.name,
                "count": 1,
                "size_mb": size_mb,
                "type": type_,
                "copy": _pick_copy(type_, size_mb),
            }
            # 단일 사진 파일이면 자기 자신을 썸네일로
            if type_ == "사진":
                thumb = _pick_thumb_for_photo_folder(scope_path)
                if thumb:
                    result["thumb_b64"] = thumb
            return result

        # 폴더 케이스 — recursive scan
        count = 0
        total_size = 0
        photo_count = 0
        video_count = 0
        for f in scope_path.rglob("*"):
            try:
                if not f.is_file():
                    continue
                count += 1
                total_size += f.stat().st_size
                ext = f.suffix.lower()
                if ext in _PHOTO_EXTS:
                    photo_count += 1
                elif ext in _VIDEO_EXTS:
                    video_count += 1
            except OSError:
                continue

        # 콘텐츠 종류 판별
        if count > 0:
            if photo_count / count > 0.8:
                type_ = "사진"
            elif video_count / count > 0.8:
                type_ = "영상"
            elif (photo_count + video_count) / count > 0.5:
                type_ = "사진·영상"
            else:
                type_ = "파일"
        else:
            type_ = "파일"

        size_mb = round(total_size / (1024 * 1024), 2)
        result = {
            "folder": scope_path.name or "공유 폴더",
            "count": count,
            "size_mb": size_mb,
            "type": type_,
            "copy": _pick_copy(type_, size_mb),
        }
        # 2026-05-28 v1: 사진 분기에서만 첫 사진을 OG 썸네일로 생성.
        #   카톡/텔레그램 카드에 폴더 미리보기 노출 + 캐치박스 자연 홍보.
        #   영상/파일/사진·영상 혼합은 제외 (사용자 결정).
        if type_ == "사진":
            thumb = _pick_thumb_for_photo_folder(scope_path)
            if thumb:
                result["thumb_b64"] = thumb
        return result
    except Exception:
        logger.debug("[og_meta] scope scan failed for %s", scope_path, exc_info=True)
        return {}


def _og_meta_fire_and_forget(state, token: str, key: str, meta: Optional[dict], *, action: str = "put"):
    """OG meta KV sync (fire-and-forget). action='put' or 'delete'.

    KV 호출 실패해도 공유링크 발급/삭제 로직은 영향 없음.
    """
    if not token or not key:
        return
    try:
        import asyncio as _aio
        from backend.cloudflare_kv import CloudflareKV
        kv = CloudflareKV(app_state=state)

        async def _run():
            try:
                if action == "put":
                    if not meta:
                        return  # 빈 meta 는 PUT 안 함 (기본 OG fallback)
                    await kv.put_og_meta(token, key, meta)
                elif action == "delete":
                    await kv.delete_og_meta(token, key)
            except Exception:
                logger.debug("[og_meta] %s failed: %s/%s", action, token, key, exc_info=True)

        _aio.create_task(_run())
    except Exception:
        logger.debug("[og_meta] %s setup failed", action, exc_info=True)


def _format_size_smart(size_mb: Any) -> str:
    """size_mb (MB float) → 자동 단위 (KB/MB/GB) 소수점 1자리 문자열.

    Worker workers/catchbox/index.js 의 formatSize() 와 _완전 동일_ 알고리즘
    (PC catchlink 카드와 카톡/텔레그램 미리보기 일관성 보장).

    예시:
        0.0008 → "0.8 KB"
        0.5    → "512.0 KB"
        12.3   → "12.3 MB"
        1500   → "1.5 GB"
        33035  → "32.3 GB"
    """
    try:
        mb = float(size_mb)
    except (TypeError, ValueError):
        return ""
    if mb <= 0:
        return ""
    if mb < 1:
        return f"{mb * 1024:.1f} KB"
    if mb < 1024:
        return f"{mb:.1f} MB"
    return f"{mb / 1024:.1f} GB"


def _og_meta_to_catchlink_dict(
    og_meta: Optional[dict],
    share_url: str,
    *,
    token: Optional[str] = None,
    key: Optional[str] = None,
) -> Optional[dict]:
    """og_meta (folder/count/size_mb/type) → catchlink 카드용 og dict.

    PC backend 가 _자체 산출한_ og_meta 를 catchlink push 의 extra={"og": ...} 에
    _직접 주입_ → 외부 catchbox.co.kr fetch 0 + KV propagation 대기 0 + race condition 0.
    카톡/텔레그램 카드의 OG_META KV PUT 과 _다른 경로_ (PC 자체 채팅 카드만 즉시 갱신).

    description 형식: Worker buildOgHtml 와 _완전 동일_ —
      "{type} {count}{장|개} · {auto-size} · 캐치박스로 공유한 폴더입니다"
      사진/영상 → "장", 나머지 → "개". count=0 또는 size=0 일 때 graceful 분기.

    image 결정 (2026-05-28 v1):
      - thumb_b64 있음 + token/key 있음 → /og-image/{token}/{key} URL (사용자 사진 썸네일)
      - 그 외 → og-share.png 정적 fallback (캐치박스 캐릭터)

    Returns None 이면 호출 측에서 fetch_og_for_text 외부 fetch 로 폴백.
    """
    if not og_meta or not isinstance(og_meta, dict):
        return None
    folder = (og_meta.get("folder") or "").strip() or "캐치박스 공유"
    count = og_meta.get("count", 0)
    try:
        count = int(count)
    except (TypeError, ValueError):
        count = 0
    size_mb = og_meta.get("size_mb", 0)
    type_ = (og_meta.get("type") or "").strip() or "파일"
    unit = "장" if type_ in ("사진", "영상") else "개"
    size_text = _format_size_smart(size_mb)

    # 2026-05-28 v1: 5분기 동적 카피 우선 사용 (og_meta.copy).
    #   _scan_scope_for_og 가 _pick_copy() 로 랜덤 1개 픽 → 그대로 사용.
    #   copy 필드 없으면 (옛 KV entry 등) _COPY_FALLBACK 으로 폴백.
    copy = (og_meta.get("copy") or "").strip() or _COPY_FALLBACK

    if count > 0 and size_text:
        desc = f"{type_} {count}{unit} · {size_text} · {copy}"
    elif size_text:
        desc = f"{size_text} · {copy}"
    elif count > 0:
        desc = f"{type_} {count}{unit} · {copy}"
    else:
        desc = copy

    # 2026-05-28 v1: catchlink 카드는 _data URI inline_ 으로 즉시 표시.
    #   배경: broadcast 직후 frontend 가 img.src=https://catchbox.co.kr/og-image/...
    #         로딩 시도하면 KV propagation 안 끝나 404 → onerror display:none →
    #         사용자가 새로고침 (loadChatHistory) 해야 정상 표시. (사용자 보고)
    #   해결: thumb_b64 를 data:image/webp;base64 URI 로 직접 embed → fetch 0, 즉시 표시.
    #   외부 봇 (카톡/텔레그램) 은 Worker buildOgHtml 의 og:image (/og-image URL) 사용 — 별개 경로.
    #   token/key 인자는 후방 호환 (현재 사용 안 함).
    _ = (token, key)  # backward-compat 보존, 현재 미사용
    thumb_b64 = og_meta.get("thumb_b64") or ""
    if thumb_b64:
        image_url = f"data:image/webp;base64,{thumb_b64}"
    else:
        image_url = "https://catchbox.co.kr/og-share.png?v=20260516"

    return {
        "title": folder,
        "description": desc,
        "url": share_url,
        "domain": "catchbox.co.kr",
        "site_name": "캐치박스",
        "image": image_url,
        "preview_level": "rich",
    }


# ---------------------------------------------------------------------------
# 유효성 검증 헬퍼
# ---------------------------------------------------------------------------

# V5 비밀번호 형식: 4~8자 영문/숫자 (MyBox 표준)
import re
_PASSWORD_RE = re.compile(r"^[A-Za-z0-9]{4,8}$")

# 유효기간 옵션 (사용자 결정 사항 — 1일/7일/30일/90일/미설정)
_EXPIRY_OPTIONS = {1, 7, 30, 90}  # days

# 접근 횟수 옵션
_ACCESS_COUNT_OPTIONS = {2, 10, 50, 100}


def _validate_password(value: Any) -> Optional[str]:
    """비밀번호 입력값 검증. 빈값/None → None (= 비번 끔). 유효시 문자열 반환."""
    if value is None:
        return None
    s = str(value).strip()
    if not s:
        return None
    if not _PASSWORD_RE.match(s):
        raise ValueError("password must be 4~8 alphanumeric characters")
    return s


def _validate_expires_at(value: Any) -> Optional[int]:
    """expires_at 입력값. None / 0 / 음수 → None (영구). 양의 정수 → 그대로."""
    if value is None:
        return None
    try:
        v = int(value)
    except (TypeError, ValueError):
        return None
    if v <= 0:
        return None
    return v


def _validate_max_access(value: Any) -> Optional[int]:
    """max_access_count 입력값. None / 0 → None (무제한). 양의 정수 → 그대로."""
    if value is None:
        return None
    try:
        v = int(value)
    except (TypeError, ValueError):
        return None
    if v <= 0:
        return None
    return v


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------

@router.get("/v5/share/info")
async def v5_share_info(request: Request):
    """현재 사용자의 공유 메타데이터.

    Response:
        {
          "ok": True,
          "user_token": "uI9gwh0h",
          "share_url_base": "https://catchbox.co.kr/s/uI9gwh0h",
          "settings": {"prevent_sleep_when_sharing": true},
          "external_ready": true,
          "external_url": "http://1.2.3.4:8000"
        }
    """
    from backend.api import _get_app_state, _get_share_store_v5
    state = _get_app_state(request)
    store = _get_share_store_v5(request)
    if store is None:
        return {"ok": False, "error": "v5_store_unavailable"}

    user_token = store.user_token
    # 2026-05-28 (v1): path 방식 — catchbox.co.kr/s/{token}?k={key}
    #   옛 subdomain 방식 폐기 (CT log 봇 트래픽 차단).
    #   Worker (catchbox, catchbox.co.kr/*) 가 KV 조회 → PC IP 로 redirect.
    token_lower = (user_token or "").lower()
    return {
        "ok": True,
        "user_token": user_token,
        "share_url_base": f"https://catchbox.co.kr/s/{token_lower}",
        "settings": store.get_settings(),
        "external_ready": bool(getattr(state, "direct_external_ready", False)),
        "external_url": getattr(state, "direct_external_base_url", "") or "",
    }


@router.post("/v5/share/settings")
async def v5_share_settings_update(request: Request):
    """전역 설정 갱신 (예: 절전 모드 차단).

    Body: {"prevent_sleep_when_sharing": true}
    """
    store = _get_share_store_v5_or_error(request)
    if isinstance(store, dict):
        return store
    body = await request.json()
    new_settings = store.update_settings(**body)
    return {"ok": True, "settings": new_settings}


@router.get("/v5/share/links")
async def v5_share_links_list(request: Request):
    """현재 사용자의 모든 링크 (UI 의 공유 관리 화면용)."""
    store = _get_share_store_v5_or_error(request)
    if isinstance(store, dict):
        return store
    return {
        "ok": True,
        "user_token": store.user_token,
        "links": [_link_to_response(l, store.user_token) for l in store.list_links()],
    }


@router.get("/v5/share/links/find")
async def v5_share_links_find(request: Request, source_id: str = "", rel: str = ""):
    """scope (source_id, rel) 로 기존 링크 조회. 없으면 link=null."""
    store = _get_share_store_v5_or_error(request)
    if isinstance(store, dict):
        return store
    link = store.find_link_by_scope(source_id, rel)
    return {
        "ok": True,
        "link": _link_to_response(link, store.user_token) if link else None,
    }


@router.post("/v5/share/links/create")
async def v5_share_links_create(request: Request):
    """새 링크 발급 또는 기존 scope 의 링크 반환 (1폴더=1링크 강제).

    Body:
        {
          "source_id": "src_xxx",
          "rel": "여행사진",
          "label": "기본",                  # optional
          "password": "1234",               # optional, 4~8자 영숫자
          "allow_upload": false,            # optional
          "allow_download": true,           # optional
          "expires_at": 1777248000,         # optional, Unix ts
          "max_access_count": 10,           # optional
          "require_otp": false              # optional
        }

    검증 실패시 error 반환. 외부 공유 경로 미확보면 external_not_ready.
    """
    from backend.api import _get_app_state
    state = _get_app_state(request)
    store = _get_share_store_v5_or_error(request)
    if isinstance(store, dict):
        return store

    # 외부 공유 가능 여부 검증 (V4 와 동일 패턴 — 사용자 PC 가 외부에서 닿을 수 있어야 함)
    from backend.api_share import _external_share_status
    ext_status = _external_share_status(state)
    if not ext_status["ready"]:
        return {
            "ok": False,
            "error": "external_not_ready",
            "reason": ext_status["reason"],
            "message": ext_status["message"],
            "local_ip":   getattr(state, "lan_ip", "") or "",
            "local_port": int(getattr(state, "port", 0) or 0),
        }

    body = await request.json()
    source_id = (body.get("source_id") or "").strip()
    rel = (body.get("rel") or "").strip()

    if not source_id:
        return {"ok": False, "error": "source_id required"}

    # 폴더 검증 (V5 는 폴더 단위만 — 파일 공유 폐지)
    from backend.api import _get_catchbox
    mgr = _get_catchbox(state)
    src = mgr.sources.get(source_id)
    if not src:
        return {"ok": False, "error": "source not found"}
    try:
        from backend.catchbox import safe_resolve as _safe
        from pathlib import Path as _Path
        target = _safe(_Path(src.path), rel)
    except (ValueError, OSError) as e:
        logger.debug(f"[v5/create] safe_resolve failed: {e}")
        return {"ok": False, "error": "invalid path"}
    if not target.is_dir():
        return {
            "ok": False,
            "error": "file_share_disabled",
            "message": (
                "폴더만 공유할 수 있습니다. 파일 한 개를 보내려면 폴더로 모은 뒤 "
                "폴더를 공유해주세요. (한 장은 📋 복사 또는 폰 LAN 전송 추천)"
            ),
        }

    # 옵션 파싱
    try:
        password = _validate_password(body.get("password"))
    except ValueError as e:
        return {"ok": False, "error": "invalid_password", "message": str(e)}

    # 신규 vs 기존 구분 — Phase 7 (2026-04-26): 신규일 때만 모바일 push.
    is_new = store.find_link_by_scope(source_id, rel) is None

    link = store.create_link(
        source_id=source_id,
        rel=rel,
        label=(body.get("label") or "기본"),
        password=password,
        allow_upload=bool(body.get("allow_upload", False)),
        allow_download=bool(body.get("allow_download", True)),
        expires_at=_validate_expires_at(body.get("expires_at")),
        max_access_count=_validate_max_access(body.get("max_access_count")),
        require_otp=bool(body.get("require_otp", False)),
    )

    # 2026-05-28 (v1): 신규/재발급 모두 OG meta 산출 — 두 갈래 사용.
    #   (1) Worker KV PUT (fire-and-forget) → 카톡/텔레그램 외부 미리보기
    #   (2) catchlink 카드 og_data (직접 주입, race 없음) → PC 자체 채팅
    og_meta_for_catchlink = None
    try:
        _user_token = (store.user_token or "").lower()
        if _user_token:
            og_meta = _scan_scope_for_og(target)
            _og_meta_fire_and_forget(state, _user_token, link.key, og_meta, action="put")
            # v5_share_links_create 의 share_url 은 if is_new 안에서 만들어지므로
            # 여기서는 미리 동일 포맷으로 산출 (catchlink push 전에 og_data 준비).
            _share_url_preview = f"https://catchbox.co.kr/s/{_user_token}?k={link.key}"
            og_meta_for_catchlink = _og_meta_to_catchlink_dict(
                og_meta, _share_url_preview, token=_user_token, key=link.key,
            )
    except Exception:
        logger.debug("[og_meta] create hook failed", exc_info=True)

    # 2026-05-23: sprite 시스템 폐기 → share create 시 sprite prewarm 제거.
    # /list?warm=1 의 thumb prewarm (api_share.py) 이 그대로 작동 — 400px WebP 캐시 + 1600px preview.

    # v5.2 (2026-04-26): 카드 폐기 → catchlink_new text 메시지로 통합.
    # v5.3 (2026-04-26): fetch_og_for_text 헬퍼로 OG 메타 자동 부착.
    if is_new:
        # 2026-05-28 (v1): 공유링크 URL 새 형식 — catchbox.co.kr/s/{token}?k={key}
        share_url = f"https://catchbox.co.kr/s/{(store.user_token or '').lower()}?k={link.key}"
        # 2026-05-15: 모바일 캐치박스 채팅에 push 되는 가이드 문구 통합.
        #   사용자가 모바일에서 링크 받고 _뭘 해야 하는지_ 한눈에 알 수 있게.
        message_text = (
            f"📲 공유 링크가 도착했어요\n\n"
            f"{share_url}\n\n"
            f"👇 가족·친구에게 보내는 법\n"
            f"① 위 링크를 길게 누르세요\n"
            f"② [공유] 누르고 → 카카오톡 선택\n"
            f"또는 [복사] 해서 직접 전달도 OK"
        )
        try:
            from backend.api_catchlink import _append_message, broadcast_new, fetch_og_for_text
            # 2026-05-28 v1: og_data 를 _직접 산출_ (외부 fetch 0 + race 0). 폴백 시만 fetch.
            og_data = og_meta_for_catchlink
            if og_data is None:
                og_data = await fetch_og_for_text(message_text, "text")
            extra = {"og": og_data} if og_data else None
            msg = await _append_message(
                origin="pc", msg_type="text", content=message_text, extra=extra,
            )
            await broadcast_new(msg)
            logger.info(
                f"[v5/create] catchlink stored + broadcast: key={link.key} og={bool(og_data)} "
                f"src={'self' if og_meta_for_catchlink else 'external'}"
            )
        except Exception as e:
            logger.debug(f"[v5/create] catchlink push failed: {e}")

        # v5.1: 캐치박스 기본 알림 (사용자 화면 안 볼 때 — 토스트 + 사운드)
        try:
            from backend.api import _notify_with_config
            _notify_with_config(
                state.config,
                title="🔗 캐치박스 — 외부 공유 링크 생성",
                body=f"{link.label} 폴더 — 카톡으로 보낼 준비 완료",
                channel="share_link",
            )
        except Exception as e:
            logger.debug(f"[v5/create] notify failed: {e}")

    return {
        "ok": True,
        "link": _link_to_response(link, store.user_token),
    }


@router.post("/v5/share/links/update")
async def v5_share_links_update(request: Request):
    """링크 옵션 갱신 (UI 토글 변경시).

    Body: {"key": "Xy7Q9aB2", "password": "5678", "allow_upload": true, ...}
    Key 는 필수. 변경 가능 필드 외엔 무시.
    """
    store = _get_share_store_v5_or_error(request)
    if isinstance(store, dict):
        return store
    body = await request.json()
    key = (body.get("key") or "").strip()
    if not key:
        return {"ok": False, "error": "key required"}

    changes: dict = {}
    if "label" in body:
        lb = (body.get("label") or "").strip() or "기본"
        changes["label"] = lb
    if "password" in body:
        try:
            changes["password"] = _validate_password(body.get("password"))
        except ValueError as e:
            return {"ok": False, "error": "invalid_password", "message": str(e)}
    if "allow_upload" in body:
        changes["allow_upload"] = bool(body["allow_upload"])
    if "allow_download" in body:
        changes["allow_download"] = bool(body["allow_download"])
    if "expires_at" in body:
        changes["expires_at"] = _validate_expires_at(body.get("expires_at"))
    if "max_access_count" in body:
        changes["max_access_count"] = _validate_max_access(body.get("max_access_count"))
    if "require_otp" in body:
        changes["require_otp"] = bool(body["require_otp"])

    link = store.update_link(key, **changes)
    if link is None:
        return {"ok": False, "error": "not_found"}
    return {"ok": True, "link": _link_to_response(link, store.user_token)}


# ---------------------------------------------------------------------------
# V5 게스트 업로드 — 공유한 폴더로 직접 업로드 (2026-05-15 단순화)
#   기존 격리 inbox 패턴 폐기. 사용자 요청: "공유 앨범처럼 서로 사진 올리고
#   같이 보려면 같은 폴더에 그대로 업로드되는 게 맞다". 보안은 도어락 비번 +
#   노크 (실시간 입장 승인) + 만료/접근횟수 등 기존 옵션으로 통제.
# ---------------------------------------------------------------------------


def _get_share_root(state, link):
    """링크가 공유하는 _실제 폴더 경로_ (share root) 반환.

    예: source.path = "D:/사진/가족여행", link.rel = "" → "D:/사진/가족여행"
        source.path = "D:/사진", link.rel = "2024 휴가" → "D:/사진/2024 휴가"
    """
    from pathlib import Path
    mgr = getattr(state, "_catchbox", None)
    if mgr is None:
        raise ValueError("catchbox manager unavailable")
    src = mgr.sources.get(link.source_id)
    if src is None:
        raise ValueError(f"source not found: {link.source_id}")
    base = Path(src.path)
    if link.rel:
        rel_clean = (link.rel or "").replace("\\", "/").strip("/")
        parts = [p for p in rel_clean.split("/") if p and p != ".."]
        target = base
        for p in parts:
            target = target / p
        try:
            target.resolve().relative_to(base.resolve())
        except ValueError:
            target = base
    else:
        target = base
    return target


# 2026-05-23: 업로드 격리 폴더 폐기 (PC 직결 25 MB/s 후 req 절약 의도 사라짐).
# 게스트가 진입한 위치 그대로 저장 — 사용자 mental model 과 일치.


def _get_share_upload_target(state, link, current_rel: str = ""):
    """게스트 업로드 저장 위치 = share root (격리 X).

    client(share_files.js) paths 가 폴더 prefix 를 _이미_ 포함:
      - root upload: paths=["IMG.jpg"]      → dest = share_root/IMG.jpg
      - sub upload:  paths=["엄마/IMG.jpg"] → dest = share_root/엄마/IMG.jpg
    target_dir 분기 불필요 — 항상 share_root 반환.
    """
    return _get_share_root(state, link)


@router.post("/v5/share/mkdir")
async def v5_share_mkdir(request: Request):
    """게스트가 공유 폴더 안에 빈 하위 폴더 생성.

    2026-05-16: "새 폴더 만들어 올리기" 흐름 분리 — 폴더만 먼저 만들고 사용자가
    그 폴더로 진입해서 업로드하도록. 파일 생성을 강제하지 않음.

    Query: ?k={access_key}
    Body (JSON): {"name": "여행지", "parent": ""(optional, 공유루트 내 상대경로)}
    검증:
      - link 유효 + allow_upload=True
      - 비밀번호 cookie
      - name 안전 (Windows 금지문자 / .. 제거)
    응답: {"ok": True, "rel": "여행지", "path": "..."}
    """
    from backend.api import _get_app_state
    state = _get_app_state(request)
    store = _get_share_store_v5_or_error(request)
    if isinstance(store, dict):
        return store

    access_key = (request.query_params.get("k") or "").strip()
    if not access_key:
        return {"ok": False, "error": "missing_access_key"}

    link = store.get_link(access_key)
    if link is None or not link.is_valid():
        return {"ok": False, "error": "invalid_link"}
    if not link.allow_upload:
        return {"ok": False, "error": "upload_not_allowed"}
    if link.password:
        cookie_val = (request.cookies.get(f"cm_v5_pwd_{access_key}") or "").strip()
        if cookie_val != link.password:
            return {"ok": False, "error": "needs_password"}

    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        return {"ok": False, "error": "invalid_body"}
    raw_name = str(body.get("name") or "").strip()
    raw_parent = str(body.get("parent") or "").strip()
    if not raw_name:
        return {"ok": False, "error": "name_required"}

    import re as _re
    from pathlib import Path as _Path
    # 1단계 이름만 허용 (계층 만들기 금지) — 사용자가 "a/b" 입력해도 안전하게 분리
    clean_name = _re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", raw_name)
    clean_name = clean_name.replace("..", "_").strip(". ")
    if not clean_name:
        return {"ok": False, "error": "invalid_name"}
    if len(clean_name) > 80:
        clean_name = clean_name[:80]

    # parent (선택) — 이미 공유 폴더 안의 어떤 하위 디렉토리에 만들지
    parent_parts = []
    if raw_parent:
        cleaned = _re.sub(r'[<>:"|?*\x00-\x1f]', "_", raw_parent.replace("\\", "/"))
        parent_parts = [p for p in cleaned.split("/") if p and p != ".."]

    # 2026-05-22: mkdir 은 항상 share_root 기준 (업로드 폴더 안에 또 업로드 폴더 만드는 거 X).
    # parent="" → share_root/{name}  (업로드/ 와 같은 레벨)
    # parent="엄마" → share_root/엄마/{name}
    try:
        target_dir = _get_share_root(state, link).resolve()
    except Exception as e:
        logger.warning(f"[v5/mkdir] target resolve failed: {e}")
        return {"ok": False, "error": "target_unavailable"}
    target_dir.mkdir(parents=True, exist_ok=True)

    new_path = target_dir
    for p in parent_parts:
        new_path = new_path / p
    new_path = new_path / clean_name
    # 경로 이탈 차단
    try:
        new_path.resolve().relative_to(target_dir)
    except ValueError:
        return {"ok": False, "error": "path_escape"}

    # 이미 존재하면 OK (멱등) — 같은 이름으로 두 번 만들어도 에러 X
    try:
        new_path.mkdir(parents=True, exist_ok=True)
    except Exception as e:
        logger.warning(f"[v5/mkdir] mkdir failed: {e}")
        return {"ok": False, "error": "mkdir_failed", "reason": str(e)}

    rel_str = "/".join(parent_parts + [clean_name])
    logger.info(f"[v5/mkdir] created: {new_path} (rel={rel_str})")

    # 2026-05-22 사용자 통찰: 폴더 추가는 image_items 변경 X → sprite tile 위치 영향 X.
    # 즉 sprite cache 무효화 _불필요_. CF edge 가 폴더 mtime 변경으로 URL 만 갱신해서
    # MISS 한 번 떨어지지만 PC 디스크 cache 가 그대로라 즉시 재응답 → 비용 미미.

    return {"ok": True, "rel": rel_str, "name": clean_name}


@router.post("/v5/share/precheck")
async def v5_share_precheck(request: Request):
    """게스트 업로드 _전_ 중복 검사.

    2026-05-23: phone-send.js 의 /api/mobile-chat/precheck 를 share 게스트에도 도입.
    같은 이름 + 같은 크기 = skip. 클라이언트가 이 목록으로 업로드 큐를 줄임.

    Query: ?k={access_key}
    Body (JSON): {
        "current_rel": "" | "엄마/제주여행",
        "items": [{"name": "IMG_1234.jpg", "size": 1048576}, ...]
    }
    응답: {"ok": True, "skip": ["IMG_1234.jpg", ...], "upload": [...]}
    """
    from backend.api import _get_app_state
    state = _get_app_state(request)
    store = _get_share_store_v5_or_error(request)
    if isinstance(store, dict):
        return store

    access_key = (request.query_params.get("k") or "").strip()
    if not access_key:
        return {"ok": False, "error": "missing_access_key"}

    link = store.get_link(access_key)
    if link is None or not link.is_valid():
        return {"ok": False, "error": "invalid_link"}
    if not link.allow_upload:
        return {"ok": False, "error": "upload_not_allowed"}

    # 비번 cookie 검증 (업로드와 동일 정책)
    if link.password:
        cookie_val = (request.cookies.get(f"cm_v5_pwd_{access_key}") or "").strip()
        if cookie_val != link.password:
            return {"ok": False, "error": "needs_password"}

    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        return {"ok": False, "error": "invalid_body"}

    current_rel = str(body.get("current_rel") or "").strip()
    items = body.get("items")
    if not isinstance(items, list):
        return {"ok": False, "error": "invalid_items"}

    import re as _re
    # 2026-05-24 fix (Phase 6-C4): precheck 의 target_dir 는 _진입한 폴더 (current_rel) 안_ 이어야 함.
    #   _get_share_upload_target 는 upload 흐름에서만 의미 있고 (paths 에 폴더 prefix 포함),
    #   precheck items 는 name 만 받으므로 _서버가 current_rel 직접 적용_ 해서 중복 검사.
    #   버그 증상: 새 폴더 생성 → 빈 폴더 진입 → 같은 이름의 _루트_ 파일과 wrongly 매칭되어 모두 스킵.
    try:
        share_root = _get_share_upload_target(state, link, "").resolve()
        target_dir = share_root
        if current_rel:
            cleaned = _re.sub(r'[<>:"|?*\x00-\x1f]', "_", current_rel.replace("\\", "/"))
            parts = [p for p in cleaned.split("/") if p and p != ".."]
            if parts:
                candidate = (share_root / "/".join(parts)).resolve()
                try:
                    candidate.relative_to(share_root)
                    target_dir = candidate
                except ValueError:
                    # share_root escape 시도 — root 로 안전 fallback
                    target_dir = share_root
    except Exception as e:
        logger.warning(f"[v5/precheck] target resolve failed: {e}")
        return {"ok": False, "error": "target_unavailable"}

    skip = []
    upload = []
    for item in items:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name:
            continue
        try:
            size = int(item.get("size") or 0)
        except (TypeError, ValueError):
            size = 0

        # safe filename — upload 의 _safe_rel 과 동일한 1차 정화
        safe_name = _re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", name)
        safe_name = safe_name.replace("..", "_").strip(". ") or name

        existing = target_dir / safe_name
        if existing.exists() and existing.is_file():
            try:
                if existing.stat().st_size == size:
                    skip.append(name)
                    continue
            except OSError:
                pass
        upload.append(name)

    return {"ok": True, "skip": skip, "upload": upload}


@router.post("/v5/share/upload")
async def v5_share_upload(request: Request):
    """게스트가 PC 로 파일 업로드.

    Query: ?k={access_key}
    Body: multipart/form-data
      files[]: 업로드 파일들
      paths[]: 각 파일의 상대 경로 (폴더 업로드 보존용)

    검증:
      - link 유효 + allow_upload=True
      - 비밀번호 cookie (link.password 있으면)
    저장 (2026-05-15 변경):
      - 공유한 폴더에 직접 저장. 격리 inbox 폐기.
      - 동명 파일 충돌시 자동 _1 _2 suffix
      - 경로 이탈 차단 (resolve + relative_to 가드)
    응답:
      {"ok": True, "count": N, "total_size": bytes, "target_path": "..."}
    """
    from backend.api import _get_app_state
    state = _get_app_state(request)
    store = _get_share_store_v5_or_error(request)
    if isinstance(store, dict):
        return store

    access_key = (request.query_params.get("k") or "").strip()
    if not access_key:
        return {"ok": False, "error": "missing_access_key"}

    link = store.get_link(access_key)
    if link is None or not link.is_valid():
        return {"ok": False, "error": "invalid_link"}
    if not link.allow_upload:
        return {"ok": False, "error": "upload_not_allowed"}

    # 비번 cookie 검증 (게이트와 동일 정책)
    if link.password:
        cookie_val = (request.cookies.get(f"cm_v5_pwd_{access_key}") or "").strip()
        if cookie_val != link.password:
            return {"ok": False, "error": "needs_password"}

    # multipart 파싱
    form = await request.form()
    files = form.getlist("files")
    paths = form.getlist("paths")
    if not files:
        return {"ok": False, "error": "no_files"}

    # 2026-05-22: 진입한 폴더 따라 업로드 위치 분기.
    #   루트 업로드 → share_root/업로드/  (격리, 사용자 본래 사진과 분리)
    #   폴더 안 업로드 → share_root/{folder}/  (직접, "업로드" 폴더 X)
    from pathlib import Path as _Path
    current_rel = (form.get("current_rel") or "").strip()
    try:
        target_dir = _get_share_upload_target(state, link, current_rel).resolve()
    except Exception as e:
        logger.warning(f"[v5/upload] target resolve failed: {e}")
        return {"ok": False, "error": "target_unavailable"}
    target_dir.mkdir(parents=True, exist_ok=True)

    # 안전한 상대경로 변환
    import re as _re
    import unicodedata as _ud
    def _safe_rel(raw, fallback, idx):
        if raw:
            # Phase 6-C10 Fix 4 (2026-05-24): NFC 정규화 (Gemini 2차).
            #   macOS 에서 올린 한글 파일명이 NFD (자음/모음 분리) 로 들어와도 Windows
            #   에서 NFC 로 통일 저장 → "엄마.jpg" 가 깨지지 않음.
            cleaned = _ud.normalize("NFC", str(raw))
            cleaned = _re.sub(r'[<>:"|?*\x00-\x1f]', "_", cleaned.replace("\\", "/"))
            cleaned = cleaned.lstrip("/")
            parts = [p for p in cleaned.split("/") if p and p != ".."]
            cleaned = "/".join(parts)
            if cleaned:
                return cleaned
        name = _re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", fallback or f"file_{idx}")
        name = name.replace("..", "_").strip(". ")
        return name or f"file_{idx}"

    saved = []
    total_size = 0
    for i, f in enumerate(files):
        raw_path = paths[i] if i < len(paths) else ""
        raw_str = raw_path if isinstance(raw_path, str) else getattr(raw_path, "filename", "")
        rel = _safe_rel(raw_str, getattr(f, "filename", None), i)

        dest = (target_dir / rel).resolve()
        try:
            dest.relative_to(target_dir)
        except ValueError:
            # 경로 이탈 차단 — 파일명만 보존
            dest = target_dir / _Path(rel).name

        dest.parent.mkdir(parents=True, exist_ok=True)

        # 동명 충돌 — _1 _2 ... suffix (기존 파일 덮어쓰지 않음)
        if dest.exists():
            stem, ext = dest.stem, dest.suffix
            counter = 1
            while dest.exists():
                dest = dest.parent / f"{stem}_{counter}{ext}"
                counter += 1

        # 2026-05-22 fix v2: aiofiles + 16MB chunk stream (mobile-chat 패턴 그대로).
        # 종전 await f.read() 전체 → write_bytes 패턴은 100MB 파일 = 100MB RAM + buffer
        # 후 write → 같은 LAN 같은 PC 인데도 mobile-chat 의 5.3배 느렸음 (실측).
        # stream 패턴은 read 와 write 가 pipeline → 메모리 0 카피 + IO 겹침.
        try:
            import aiofiles
            _CHUNK = 16 * 1024 * 1024  # 16MB
            fsize = 0
            async with aiofiles.open(dest, "wb") as out:
                while True:
                    chunk = await f.read(_CHUNK)
                    if not chunk:
                        break
                    await out.write(chunk)
                    fsize += len(chunk)
            total_size += fsize
            saved.append({
                "name": dest.name,
                "size": fsize,
                "rel": str(dest.relative_to(target_dir)).replace("\\", "/"),
            })
        except OSError as e:
            logger.warning(f"[v5/upload] write failed: {e}")
            try:
                if dest.exists():
                    dest.unlink()
            except OSError:
                pass

    if not saved:
        return {"ok": False, "error": "save_failed"}

    # 사용자 PC 의 캐치링크 채팅에 알림 (best-effort)
    try:
        from backend.api import mobile_chat_mgr
        await mobile_chat_mgr.broadcast({
            "type": "guest_upload",
            "label": link.label,
            "count": len(saved),
            "total_size": total_size,
            "target_dir": str(target_dir),
            "files": saved[:10],
        })
    except Exception as e:
        logger.debug(f"[v5/upload] broadcast failed: {e}")

    logger.info(
        "[v5/upload] guest=%s saved %d file(s), %d bytes, target=%s",
        link.label, len(saved), total_size, target_dir,
    )

    # 2026-05-23: sprite 시스템 폐기 → 업로드 후 sprite invalidation/prewarm 제거.
    # 게스트 새로고침 시 /list 가 새 image_items 반환 + thumb 은 lazy 생성 (이미 cache hit 빠름).

    return {
        "ok": True,
        "count": len(saved),
        "total_size": total_size,
        "target_path": target_dir.name,
    }


# ---------------------------------------------------------------------------
# V5 노크 (OTP) — 게스트 대기 + PC 승인
# ---------------------------------------------------------------------------

@router.post("/v5/share/knock/request")
async def v5_knock_request(request: Request):
    """게스트 노크 요청 등록. PC 사용자에게 WS broadcast.

    Body: {"key": "alice24"}
    Response: {"ok": True, "knock_id": "abc123"}

    이후 게스트는 GET /v5/share/knock/status?id=abc123 으로 long-poll.
    """
    from backend.api import _get_app_state, manager as ws_manager
    state = _get_app_state(request)
    store = _get_share_store_v5_or_error(request)
    if isinstance(store, dict):
        return store

    body = await request.json()
    key = (body.get("key") or "").strip()
    if not key:
        return {"ok": False, "error": "missing_key"}

    link = store.get_link(key)
    if link is None or not link.is_valid():
        return {"ok": False, "error": "invalid_link"}
    if not link.require_otp:
        return {"ok": False, "error": "otp_not_required"}

    # 비번 보호인 경우, knock 시도 전 비번 cookie 통과 필수
    if link.password:
        cookie_val = (request.cookies.get(f"cm_v5_pwd_{key}") or "").strip()
        if cookie_val != link.password:
            return {"ok": False, "error": "needs_password"}

    guest_ip = (request.client.host if request.client else "?") or "?"

    from backend.knock import get_knock_manager
    mgr = get_knock_manager(state)
    knock_id = await mgr.create(key, guest_ip)

    # PC 캐치박스 창 + 모바일 양쪽 broadcast — 어디서든 [허용]/[거부] 가능.
    # v5.2 (2026-04-26): mobile_chat_mgr 도 추가 — 사용자가 폰만 보고 있을 때도 응답 가능.
    knock_payload = {
        "type": "knock_request",
        "knock_id": knock_id,
        "label": link.label,
        "folder_name": link.label,
        "guest_ip": guest_ip,
        "created_at": time.time(),
        "timeout_sec": 300,
    }
    try:
        await ws_manager.broadcast(knock_payload)
    except Exception as e:
        logger.debug(f"[v5/knock] WS broadcast failed: {e}")
    try:
        from backend.api import mobile_chat_mgr
        await mobile_chat_mgr.broadcast(knock_payload)
    except Exception as e:
        logger.debug(f"[v5/knock] mobile broadcast failed: {e}")

    # v5.1 (2026-04-26): 사용자가 화면 보고 있지 않을 때를 위해 Windows 토스트 + 소리.
    #   _notify_with_config 가 DND 정책 (notifications_enabled) 자동 적용.
    try:
        from backend.api import _notify_with_config
        _notify_with_config(
            state.config,
            title="🔔 캐치박스 — 손님이 왔어요",
            body=f"{link.label} 폴더 입장 요청 (5분 안에 답변)",
            channel="knock",
        )
    except Exception as e:
        logger.debug(f"[v5/knock] native notify failed: {e}")

    return {"ok": True, "knock_id": knock_id, "timeout_sec": 300}


@router.get("/v5/share/knock/status")
async def v5_knock_status(request: Request, id: str = ""):
    """게스트 long-poll. 결정 또는 60초 timeout 까지 대기.

    Query: ?id={knock_id}
    Response: {"ok": True, "status": "approved" | "denied" | "timeout"}
              승인 시 cookie cm_v5_knock_{key}=link.password (또는 token) 자동 설정.
    """
    from backend.api import _get_app_state
    state = _get_app_state(request)
    store = _get_share_store_v5_or_error(request)
    if isinstance(store, dict):
        return store

    knock_id = (id or "").strip()
    if not knock_id:
        return {"ok": False, "error": "missing_id"}

    from backend.knock import get_knock_manager
    mgr = get_knock_manager(state)
    req = mgr.get(knock_id)
    if req is None:
        return {"ok": False, "error": "not_found"}

    # 60초 long-poll — 그 안에 결정 안 되면 자동 거부
    result = await mgr.wait(knock_id, timeout=300)

    response_data = {"ok": True, "status": result, "key": req.access_key}

    # approved → 통과 cookie 발급 (재진입시 노크 재요구 안 함, 24시간)
    if result == "approved":
        response = JSONResponse(response_data)
        response.set_cookie(
            key=f"cm_v5_knock_{req.access_key}",
            value="ok",                 # 단순 마커 (cookie 존재 = 통과)
            max_age=24 * 60 * 60,
            path="/",
            httponly=True,
            samesite="lax",
        )
        return response
    return response_data


@router.post("/v5/share/knock/decide")
async def v5_knock_decide(request: Request):
    """PC / 모바일 사용자가 다이얼로그에서 [허용]/[거부] 클릭 시 호출.

    Body: {"knock_id": "abc123", "decision": "approved" | "denied"}

    Phase 5-R16 (2026-05-23): 결정 후 _양방향 broadcast_ — 한 쪽에서 누르면 다른 쪽 카드 자동 닫힘.
    기존엔 broadcast 누락이라 PC/모바일 한 쪽 결정해도 다른 쪽 카드가 계속 살아있는 버그.
    """
    from backend.api import _get_app_state
    state = _get_app_state(request)

    body = await request.json()
    knock_id = (body.get("knock_id") or "").strip()
    decision = (body.get("decision") or "").strip()

    from backend.knock import get_knock_manager
    mgr = get_knock_manager(state)
    ok = mgr.decide(knock_id, decision)

    # Phase 5-R16: 결정 broadcast — PC WS + 모바일 채팅 WS 양쪽에 push.
    #   누른 쪽 client 는 이미 자체 _markCardDecided 호출했지만, 같은 메시지 받아도 idempotent
    #   (_activeKnocks 에서 이미 빠져있으면 noop). 안전.
    if ok:
        payload = {
            "type": "knock_decided",
            "knock_id": knock_id,
            "decision": decision,
        }
        try:
            from backend.api import manager as ws_manager
            await ws_manager.broadcast(payload)
        except Exception as e:
            logger.debug(f"[v5/knock] decide WS broadcast failed: {e}")
        try:
            from backend.api import mobile_chat_mgr
            await mobile_chat_mgr.broadcast(payload)
        except Exception as e:
            logger.debug(f"[v5/knock] decide mobile broadcast failed: {e}")

    return {"ok": ok}


@router.post("/v5/share/verify-password")
async def v5_share_verify_password(request: Request):
    """게스트가 비밀번호 입력 페이지에서 호출. 검증 성공시 cookie 설정.

    Body: {"key": "Xy7Q9aB2", "password": "1234"}

    Cookie:
      이름: cm_v5_pwd_{key}
      값: link.password 평문 (HTTP 평문 모델이므로 wire 보안은 cookie 만의 책임 아님)
      Path: /share/{user_token}/  (다른 user 의 share path 와 격리)
      HttpOnly: True (JS 접근 불가, XSS 방어)
      Max-Age: 24시간

    Response:
      성공: {"ok": True} + Set-Cookie
      실패: {"ok": False, "error": "wrong_password" | "invalid_link"}
    """
    store = _get_share_store_v5_or_error(request)
    if isinstance(store, dict):
        return store

    body = await request.json()
    key = (body.get("key") or "").strip()
    password = (body.get("password") or "").strip()

    if not key or not password:
        return {"ok": False, "error": "missing_fields"}

    link = store.get_link(key)
    if link is None:
        return {"ok": False, "error": "invalid_link"}
    if not link.is_valid():
        return {"ok": False, "error": "invalid_link"}
    if not link.password:
        # 비번 설정 안 된 링크 — verify 자체가 호출돼선 안 됨
        return {"ok": False, "error": "no_password_set"}
    if password != link.password:
        return {"ok": False, "error": "wrong_password"}

    # 일치 — cookie 발급. Path="/" 로 설정 — /api/share/* (공유 콘텐츠 API) 도
    # 같은 cookie 를 받아야 정상 진입 가능. 한 PC = 한 user 이므로 격리 무의미.
    response = JSONResponse({"ok": True})
    response.set_cookie(
        key=f"cm_v5_pwd_{key}",
        value=link.password,
        max_age=24 * 60 * 60,           # 24시간
        path="/",
        httponly=True,
        samesite="lax",
    )
    return response


@router.post("/v5/share/links/republish")
async def v5_share_links_republish(request: Request):
    """기존 link 카드를 _다시_ 모바일 + PC 캐치링크 채팅 양쪽에 push.

    사용 시점: popup 의 [✓ 저장 후 닫기] 클릭. 신규 발급뿐 아니라
    옵션 변경 후에도 사용자가 "지금 보내고 싶어요" 의도를 표현.

    Body: {"key": "Xy7Q9aB2"}
    Response: {"ok": True, "pushed": ["mobile", "pc_chat"]}
    """
    from backend.api import _get_app_state, mobile_chat_mgr, manager as ws_manager
    state = _get_app_state(request)
    store = _get_share_store_v5_or_error(request)
    if isinstance(store, dict):
        return store

    body = await request.json()
    key = (body.get("key") or "").strip()
    if not key:
        return {"ok": False, "error": "missing_key"}

    link = store.get_link(key)
    if link is None:
        return {"ok": False, "error": "invalid_link"}

    # 폴더명 추출 (catchbox source 의 root 또는 rel basename)
    from backend.api import _get_catchbox
    mgr = _get_catchbox(state)
    folder_name = link.label
    try:
        from pathlib import Path as _Path
        src = mgr.sources.get(link.source_id)
        if src:
            if link.rel:
                folder_name = _Path(link.rel).name or link.label
            else:
                folder_name = src.label or link.label
    except Exception:
        pass

    # v5.2 (2026-04-26): 카드 폐기 → catchlink_new text 메시지 (jsonl 영구 저장 포함)
    # v5.3 (2026-04-26): fetch_og_for_text 헬퍼로 OG 메타 자동 부착.
    # 2026-05-28 (v1): path 방식 share URL.
    share_url = f"https://catchbox.co.kr/s/{(store.user_token or '').lower()}?k={link.key}"
    # 2026-05-15: republish 도 동일한 가이드 문구로 통일.
    message_text = (
        f"📲 공유 링크가 도착했어요\n\n"
        f"{share_url}\n\n"
        f"👇 가족·친구에게 보내는 법\n"
        f"① 위 링크를 길게 누르세요\n"
        f"② [공유] 누르고 → 카카오톡 선택\n"
        f"또는 [복사] 해서 직접 전달도 OK"
    )
    pushed = []
    try:
        from backend.api_catchlink import _append_message, broadcast_new, fetch_og_for_text
        og_data = await fetch_og_for_text(message_text, "text")
        extra = {"og": og_data} if og_data else None
        msg = await _append_message(
            origin="pc", msg_type="text", content=message_text, extra=extra,
        )
        await broadcast_new(msg)
        pushed = ["mobile", "pc_chat"]
    except Exception as e:
        logger.debug(f"[v5/republish] catchlink push failed: {e}")

    # 캐치박스 기본 알림
    try:
        from backend.api import _notify_with_config
        _notify_with_config(
            state.config,
            title="🔗 캐치박스 — 공유 링크 갱신",
            body=f"{link.label} 폴더 링크가 PC와 모바일 채팅에 도착했어요",
            channel="share_link",
        )
    except Exception as e:
        logger.debug(f"[v5/republish] notify failed: {e}")

    logger.info(f"[v5/republish] key={link.key} pushed={pushed}")
    return {"ok": True, "pushed": pushed}


@router.post("/v5/share/links/remove")
async def v5_share_links_remove(request: Request):
    """링크 영구 삭제 (= 공유 끄기). 토큰 자체가 사라져 누구도 복구 불가.

    Body: {"key": "Xy7Q9aB2"}
    """
    from backend.api import _get_app_state
    state = _get_app_state(request)
    store = _get_share_store_v5_or_error(request)
    if isinstance(store, dict):
        return store
    body = await request.json()
    key = (body.get("key") or "").strip()
    if not key:
        return {"ok": False, "error": "key required"}

    removed = store.remove_link(key)

    # 2026-05-28 (v1): 공유링크 삭제 시 Worker KV OG meta 도 정리.
    #   다음 카톡 미리보기 fetch 시 KV 에 없으면 Worker 가 기본 OG 응답.
    if removed:
        try:
            _user_token = (store.user_token or "").lower()
            if _user_token:
                _og_meta_fire_and_forget(state, _user_token, key, None, action="delete")
        except Exception:
            logger.debug("[og_meta] remove hook failed", exc_info=True)

    return {"ok": removed}


# ===========================================================================
# Box Meta endpoints (2026-05-11 PR-2)
#   PC OFF 시에도 {token}.catchbox.co.kr 서브도메인으로 접근 가능한 박스의
#   메타데이터 — 도어락 비번 + 외부 클라우드 URL.
#   사용자 결정 (2026-05-11):
#     - 자동 생성 X, 미설정 허용 (공개 박스 OK)
#     - 도어락 비번 길이 4~16, 문자 제한 없음 (한국어 비번도 OK)
#     - 폴더별 보안은 PC ON 일 때 PC FastAPI 가 책임
# ===========================================================================

# 도어락 비번 길이 규칙 (사용성 우선 — 짧은 가족 공유 비번 허용)
_DOOR_MIN = 4
_DOOR_MAX = 16

# 클라우드 항목 개수 상한 (운영 보호용 — KV 값 크기 안정화)
_CLOUD_URL_MAX = 30


def _validate_door_password(value: Any) -> tuple[bool, str]:
    """도어락 평문 비번 검증.

    Returns: (ok, value_or_reason)
    """
    if value is None:
        return True, ""  # None → 삭제 요청 (set_door_password 가 처리)
    if not isinstance(value, str):
        return False, "type"
    s = value.strip()
    if not s:
        return True, ""  # 빈 문자열도 삭제로 간주
    if len(s) < _DOOR_MIN or len(s) > _DOOR_MAX:
        return False, f"length ({_DOOR_MIN}~{_DOOR_MAX} chars)"
    if "\n" in s or "\r" in s or "\t" in s:
        return False, "whitespace_not_allowed"
    return True, s


@router.get("/v5/box/meta")
async def v5_box_meta(request: Request):
    """박스 공개 메타데이터 — PC 앱 UI 가 호출.

    Response:
        {
          "ok": True,
          "user_token": "...",
          "has_door_password": bool,
          "cloud_urls": [{ id, name, url, icon, created_at }, ...]
        }

    2026-05-28 v1: box_url 필드 제거.
      옛 형식 `https://{token}.catchbox.co.kr` 박스 랜딩 페이지는 wildcard DNS
      삭제 + Worker route 없음으로 의미 없음. 소비처도 없음 (grep 확인).
      향후 박스 랜딩 부활 시 path-based 로 재정의 (`/b/{token}` 등).
    """
    store = _get_share_store_v5_or_error(request)
    if isinstance(store, dict):
        return store
    meta = store.get_box_meta_public()
    return {
        "ok": True,
        "user_token": store.user_token,
        "has_door_password": meta["has_door_password"],
        "cloud_urls": meta["cloud_urls"],
    }


@router.post("/v5/box/door")
async def v5_box_door_set(request: Request):
    """도어락 비번 설정/변경/제거.

    Body:
      - {"password": "1234"}  → 새 비번 설정 또는 기존 변경
      - {"password": null}    → 비번 제거 (공개 박스로 전환)
      - {"password": ""}      → 비번 제거

    Response:
        {"ok": True, "has_door_password": bool, "changed": bool}
    """
    store = _get_share_store_v5_or_error(request)
    if isinstance(store, dict):
        return store
    try:
        body = await request.json()
    except Exception:
        body = {}
    pw_raw = body.get("password") if isinstance(body, dict) else None

    ok, value_or_reason = _validate_door_password(pw_raw)
    if not ok:
        return {"ok": False, "error": "invalid_password", "reason": value_or_reason}

    # value_or_reason 가 빈 문자열이면 삭제 의도
    new_value: Optional[str] = value_or_reason or None
    changed = store.set_door_password(new_value)
    return {
        "ok": True,
        "has_door_password": store.has_door_password(),
        "changed": changed,
    }


@router.post("/v5/box/door/verify")
async def v5_box_door_verify(request: Request):
    """도어락 비번 검증 (PC FastAPI fallback — Worker 가 1차 검증).

    Body: {"password": "1234"}
    Response: {"ok": True, "verified": bool, "has_door_password": bool}
    """
    store = _get_share_store_v5_or_error(request)
    if isinstance(store, dict):
        return store
    try:
        body = await request.json()
    except Exception:
        body = {}
    pw = body.get("password") if isinstance(body, dict) else None
    if not isinstance(pw, str):
        return {"ok": False, "error": "password_required"}
    return {
        "ok": True,
        "verified": store.verify_door(pw),
        "has_door_password": store.has_door_password(),
    }


@router.get("/v5/box/cloud-urls")
async def v5_box_cloud_urls_list(request: Request):
    """외부 클라우드 URL 목록 조회."""
    store = _get_share_store_v5_or_error(request)
    if isinstance(store, dict):
        return store
    return {"ok": True, "cloud_urls": store.list_cloud_urls()}


@router.post("/v5/box/cloud-urls")
async def v5_box_cloud_urls_add(request: Request):
    """새 클라우드 URL 추가.

    Body: {"name": "테라박스", "url": "https://...", "icon": "☁️",
           "provider": "gdrive"|"mybox"|"terabox"|"other" (optional)}
    Response: {"ok": True, "entry": {...}}

    2026-05-16: provider 필드 추가. provider 별 unique 제약 없음 — 같은 provider
    링크를 무한 추가 가능 (예: MYBOX 가족여행 + MYBOX 아이졸업식 + ...).
    """
    store = _get_share_store_v5_or_error(request)
    if isinstance(store, dict):
        return store
    # 운영 상한 보호
    if len(store.list_cloud_urls()) >= _CLOUD_URL_MAX:
        return {"ok": False, "error": "limit_reached", "limit": _CLOUD_URL_MAX}
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        return {"ok": False, "error": "invalid_body"}
    name = body.get("name") or ""
    url = body.get("url") or ""
    icon = body.get("icon")
    provider = body.get("provider")
    try:
        entry = store.add_cloud_url(
            name=str(name),
            url=str(url),
            icon=(str(icon) if icon else None),
            provider=(str(provider) if provider else None),
        )
    except ValueError as e:
        return {"ok": False, "error": "validation", "reason": str(e)}
    return {"ok": True, "entry": entry}


@router.post("/v5/box/cloud-urls/update")
async def v5_box_cloud_urls_update(request: Request):
    """기존 클라우드 URL 수정.

    Body: {"id": "c_xxx", "name"?: str, "url"?: str, "icon"?: str, "provider"?: str}
    """
    store = _get_share_store_v5_or_error(request)
    if isinstance(store, dict):
        return store
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        return {"ok": False, "error": "invalid_body"}
    eid = (body.get("id") or "").strip()
    if not eid:
        return {"ok": False, "error": "id_required"}
    try:
        updated = store.update_cloud_url(
            entry_id=eid,
            name=(str(body["name"]) if body.get("name") is not None else None),
            url=(str(body["url"]) if body.get("url") is not None else None),
            icon=(str(body["icon"]) if body.get("icon") is not None else None),
            provider=(str(body["provider"]) if body.get("provider") is not None else None),
        )
    except ValueError as e:
        return {"ok": False, "error": "validation", "reason": str(e)}
    if updated is None:
        return {"ok": False, "error": "not_found"}
    return {"ok": True, "entry": updated}


@router.post("/v5/box/cloud-urls/remove")
async def v5_box_cloud_urls_remove(request: Request):
    """클라우드 URL 영구 삭제.

    Body: {"id": "c_xxx"}
    """
    store = _get_share_store_v5_or_error(request)
    if isinstance(store, dict):
        return store
    try:
        body = await request.json()
    except Exception:
        body = {}
    if not isinstance(body, dict):
        return {"ok": False, "error": "invalid_body"}
    eid = (body.get("id") or "").strip()
    if not eid:
        return {"ok": False, "error": "id_required"}
    removed = store.remove_cloud_url(eid)
    return {"ok": removed, "removed": removed}


# ---------------------------------------------------------------------------
# 내부 헬퍼
# ---------------------------------------------------------------------------

def _get_share_store_v5_or_error(request: Request):
    """V5 store 반환 또는 에러 dict.

    호출 패턴:
        store = _get_share_store_v5_or_error(request)
        if isinstance(store, dict):
            return store
        # use store
    """
    from backend.api import _get_share_store_v5
    store = _get_share_store_v5(request)
    if store is None:
        return {"ok": False, "error": "v5_store_unavailable"}
    return store


def _link_to_response(link, user_token: str) -> dict:
    """Link → 클라이언트 응답 dict. URL 도 함께 포함."""
    d = link.to_dict()
    # 2026-05-28 (v1): path 방식 — catchbox.co.kr/s/{token}?k={key}
    # 옛 subdomain 방식 ({token}.catchbox.co.kr/{key}) 폐기 (CT log 봇 차단).
    d["url"] = f"https://catchbox.co.kr/s/{(user_token or '').lower()}?k={link.key}"
    d["is_valid"] = link.is_valid()
    expiry = link.expiry_reason()
    if expiry:
        d["expiry_reason"] = expiry
    return d


@router.post("/v5/share/links/open-folder")
async def v5_share_links_open_folder(request: Request):
    """공유 link 의 실제 폴더를 Windows 탐색기로 열기 (PC 호스트 전용).

    Phase 5-R13c (2026-05-23): 카드의 📂 폴더 버튼.
    middleware_lan_only 가 /api/v5/share/links/* 외부 차단 → loopback/LAN 만 도달.
    """
    from backend.api import _get_app_state, _get_catchbox
    state = _get_app_state(request)
    store = _get_share_store_v5_or_error(request)
    if isinstance(store, dict):
        return store
    try:
        body = await request.json()
    except Exception:
        body = {}
    key = (str(body.get("key") or "")).strip()
    if not key:
        return {"ok": False, "error": "key_required"}
    link = store.get_link(key)
    if not link:
        return {"ok": False, "error": "not_found"}

    from pathlib import Path as _Path
    import os as _os
    import subprocess as _sp

    # Phase 5-R13d (2026-05-23): link.original_path 가 있으면 _원본 위치_ 를 우선.
    #   단일 파일 우클릭 공유 시 source.path = data/shell_singles/<token>/ 임시 폴더라
    #   거기를 열면 사용자가 "이게 뭐임?" 함. 발급 시 원본 경로 저장해두고 그걸로 점프.
    target_str = None
    if getattr(link, "original_path", None):
        op = str(link.original_path)
        if _os.path.exists(op):
            target_str = op

    if not target_str:
        # 폴백: 옛 로직 (source + rel)
        mgr = _get_catchbox(state)
        src = mgr.sources.get(link.source_id)
        if not src:
            return {"ok": False, "error": "source_not_found"}
        base = _Path(src.path)
        target = base
        if link.rel:
            rel_clean = (link.rel or "").replace("\\", "/").strip("/")
            for p in rel_clean.split("/"):
                if p and p != "..":
                    target = target / p
            try:
                target.resolve().relative_to(base.resolve())
            except ValueError:
                target = base
        target_str = str(target)
    try:
        if _os.path.isdir(target_str):
            _sp.Popen(
                ["explorer", _os.path.normpath(target_str)],
                creationflags=0x08000000,
            )
        elif _os.path.isfile(target_str):
            _sp.Popen(
                ["explorer", "/select,", _os.path.normpath(target_str)],
                creationflags=0x08000000,
            )
        else:
            return {"ok": False, "error": "path_missing", "path": target_str}
    except Exception as e:
        logger.exception(f"[v5/open-folder] explorer failed: {e}")
        return {"ok": False, "error": "explorer_failed", "message": str(e)}
    return {"ok": True, "path": target_str}
