"""
backend/hub_index.py — v1 로컬 허브 SQLite 메타 인덱스.

⚠️ prewarm (backend/prewarm/store.py) 와 무관 — import / 실행 / 의존 0.
   prewarm = eager 사전처리(공유링크 생성 즉시 호스트가 전부 미리 처리 = 게스트 빠른 로딩용).
   그게 PC 리소스 드레인의 주범 → v1 로컬은 게스트 없으니 eager 안 씀.
   여기서 빌린 것은 sqlite3 *코딩 위생*(WAL / row_factory / contextmanager / 버전관리)뿐 =
   "파이썬에서 SQLite 잘 쓰는 법"이라는 범용 패턴이지 prewarm 의 정체성(eager) 이 아님.

저장:  data/catchbox.db
테이블:
  sources — 등록된 출처 폴더 (소수). 던진 폴더 = 출처 박스.
  items   — 모든 파일 = "바로가기"(참조) 한 행씩. id = item_id 앵커.

설계 원칙 (2026-05-31 기획회의 확정):
  · 가상 분류 / path-only : 원본 파일 절대 안 건드림 (절대규칙). `path` 칸 = "지금 어디 있나"
                            (외부에서 파일 이동 시 이 칸만 갱신, 나머지 메타·플래그는 보존).
  · item_id 앵커          : 댓글·사용자앨범(v1.1+)이 path 가 아니라 id 에 붙음 → 파일 이동에도 안 깨짐.
  · 분류 = 확장자 결정론   : `type` 값은 호출자(스캐너)가 확장자로 결정 ('photo'|'video'|'audio'|'doc'|'other').
                            이 모듈은 데이터 입출력만 — 파일 스캔/분류/썸네일 로직 없음 (LAZY).
  · 삭제함 = is_hidden 플래그 (파일 불변). 30일 뒤 purge_hidden() 으로 _인덱스 행만_ 제거.
  · 확장   = additive (shares/albums...) + ALTER. PRAGMA user_version 로 in-place 마이그레이션.

이 모듈은 순수 데이터 계층이다. 무거운 작업(EXIF 정밀화·썸네일·ffprobe)은 호출하지 않는다 —
그건 on-demand 로 다른 모듈이 하고, 결과만 update_item_meta() 로 여기에 캐시한다.
"""

from __future__ import annotations

import logging
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterable, Optional

logger = logging.getLogger("catchbox.hub_index")

# 분류 type 값 (호출자=스캐너가 확장자로 결정). 사이드바 매핑은 프론트/ API 레이어 책임:
#   📷 사진 = photo  /  🎬 영상 = video + audio  /  📄 문서 = doc + other
ITEM_TYPES = ("photo", "video", "audio", "doc", "other")

DB_FILENAME = "catchbox.db"


# ── 🆕 2026-06-17 외장하드 볼륨 식별 (드라이브 문자 변경에 강함) ─────────────────
def drive_root_of(path) -> Optional[str]:
    """경로가 속한 드라이브 루트('D:\\'). 드라이브 문자 없으면(UNC 등) None."""
    import os as _os
    try:
        drv = _os.path.splitdrive(str(path))[0]   # 'D:'
        return (drv + _os.sep) if drv else None
    except Exception:
        return None


# 🆕 2026-06-21 마운트된 드라이브 글자 — GetLogicalDrives 비트마스크(디스크를 _찔러보지 않고_ 즉시).
#   분리 판정을 os.path.isdir(경로) 로 하면 분리된 외장하드 경로를 _직접 접근 시도_ 해 느려질 수 있음
#   ("D:\\ 를 찾으러 감"). 마운트 글자 집합만 보면 디스크 접근 0 → 분리 드라이브는 글자 부재로 즉시 판별.
_MOUNTED_CACHE = {"t": 0.0, "letters": None}
def mounted_drive_letters():
    """현재 마운트된 드라이브 글자 set (예: {'C','D'}). 실패 시 None(감지 불가 → 호출측이 폴백).
    2초 캐시 — 격자/스캔에서 매번 불려도 부담 0."""
    import time as _t
    c = _MOUNTED_CACHE
    now = _t.monotonic()
    if c["letters"] is not None and (now - c["t"]) < 2.0:
        return c["letters"]
    s = None
    try:
        import ctypes, string as _string
        bitmask = ctypes.windll.kernel32.GetLogicalDrives()
        s = {l for i, l in enumerate(_string.ascii_uppercase) if bitmask & (1 << i)}
    except Exception:
        s = None
    c["t"] = now
    c["letters"] = s
    return s


def volume_serial_of(path) -> Optional[str]:
    """경로가 놓인 _마운트된_ 드라이브의 볼륨 일련번호(8자리 hex). 윈도우 전용, 실패 시 None.
    🔴 드라이브가 _연결돼 있어야_ 읽힘(분리 상태면 None) → 식별은 '꽂혀 있을 때' 기록해 둔다."""
    try:
        import ctypes
        root = drive_root_of(path)
        if not root:
            return None
        serial = ctypes.c_uint()
        ok = ctypes.windll.kernel32.GetVolumeInformationW(
            ctypes.c_wchar_p(root), None, 0, ctypes.byref(serial),
            None, None, None, 0)
        if not ok:
            return None
        return f"{serial.value:08X}"
    except Exception:
        return None


_UPSERT_SQL = """
INSERT INTO items
    (source_id, path, rel, filename, ext, type, size, mtime,
     taken_at, width, height, duration, added_at,
     is_favorite, is_hidden, hidden_at)
VALUES
    (:source_id, :path, :rel, :filename, :ext, :type, :size, :mtime,
     :taken_at, :width, :height, :duration, :added_at,
     0, 0, NULL)
ON CONFLICT(path) DO UPDATE SET
    source_id = excluded.source_id,
    rel       = excluded.rel,
    filename  = excluded.filename,
    ext       = excluded.ext,
    type      = excluded.type,
    size      = excluded.size,
    mtime     = excluded.mtime,
    -- 파일이 실제로 바뀐 경우(mtime 변동)에만 날짜/치수 갱신.
    -- 안 바뀌었으면 lazy 로 정밀화된 EXIF taken_at / 치수를 보존한다.
    taken_at  = CASE WHEN items.mtime != excluded.mtime THEN excluded.taken_at ELSE items.taken_at END,
    width     = CASE WHEN items.mtime != excluded.mtime THEN excluded.width    ELSE items.width    END,
    height    = CASE WHEN items.mtime != excluded.mtime THEN excluded.height   ELSE items.height   END,
    duration  = CASE WHEN items.mtime != excluded.mtime THEN excluded.duration ELSE items.duration END
    -- added_at / is_favorite / is_hidden / hidden_at = 절대 안 건드림 (사용자 의도 보존)
"""


def _place_key(lat, lon):
    """GPS → ~1km 격자 버킷 키("37.50,127.03"). 같은 장소 사진 묶기(오프라인 분류용).
    🔴 외부 전송 0(좌표가 PC 밖으로 안 나감), 화면 표시 0(내부 분류 메타). 소수 2자리≈1km.
    SQL printf('%.2f,...') 와 동일 반올림(half-to-even)이라 마이그레이션 populate 와 일치."""
    if lat is None or lon is None:
        return None
    try:
        return f"{float(lat):.2f},{float(lon):.2f}"
    except (TypeError, ValueError):
        return None


class HubIndex:
    """v1 로컬 허브 메타 인덱스. Thread-safe (단일 Lock + per-op connection)."""

    SCHEMA_VERSION = 21

    def __init__(self, data_dir):
        """data_dir = 앱의 data/ 디렉토리 (state.data_dir 와 동일 규칙).
        catchbox.db 는 data_dir/catchbox.db 에 생성된다.
        """
        self.db_path = Path(data_dir) / DB_FILENAME
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_schema()

    # ── 연결 ────────────────────────────────────────────────
    @contextmanager
    def _conn(self):
        with self._lock:
            conn = sqlite3.connect(str(self.db_path), timeout=10, isolation_level=None)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA journal_mode=WAL")
            conn.execute("PRAGMA synchronous=NORMAL")
            conn.execute("PRAGMA foreign_keys=ON")
            try:
                yield conn
            finally:
                conn.close()

    # ── 스키마 / 마이그레이션 ──────────────────────────────────
    def _init_schema(self):
        with self._conn() as c:
            c.execute("""
                CREATE TABLE IF NOT EXISTS sources (
                    id              INTEGER PRIMARY KEY AUTOINCREMENT,
                    path            TEXT UNIQUE NOT NULL,   -- 폴더 절대경로
                    label           TEXT,
                    added_at        INTEGER,
                    last_scanned_at INTEGER,
                    volume_serial   TEXT                    -- 🆕 외장하드 볼륨 일련번호(문자 D→E 바뀌어도 같은 하드 판별)
                )
            """)
            c.execute("""
                CREATE TABLE IF NOT EXISTS items (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,   -- item_id 앵커
                    source_id   INTEGER NOT NULL REFERENCES sources(id) ON DELETE CASCADE,
                    path        TEXT UNIQUE NOT NULL,    -- 절대경로 (참조). 이동 시 이 칸만 갱신.
                    rel         TEXT,                    -- 출처 기준 상대경로 (폴더구조 보존)
                    filename    TEXT,
                    ext         TEXT,
                    type        TEXT NOT NULL,           -- photo|video|audio|doc|other (확장자 결정론)
                    size        INTEGER,
                    mtime       INTEGER,
                    taken_at    INTEGER,                 -- 정렬 키. 초기=mtime, lazy 로 EXIF 정밀화
                    width       INTEGER,
                    height      INTEGER,
                    duration    REAL,                    -- 영상/오디오 길이(초)
                    added_at    INTEGER,                 -- 캐치박스에 들어온 시각 → 🆕 판정
                    is_favorite INTEGER NOT NULL DEFAULT 0,   -- ⭐
                    is_hidden   INTEGER NOT NULL DEFAULT 0,    -- 🗑 삭제함 (숨김, 파일 불변)
                    hidden_at   INTEGER,                  -- 숨긴 시각 → 30일 뒤 인덱스에서만 제거
                    exif_scanned INTEGER NOT NULL DEFAULT 0,  -- EXIF 1회 처리 마커 (재읽기 방지, DB 캐시)
                    scan_attempts INTEGER NOT NULL DEFAULT 0,  -- width=NULL 재시도 횟수(영구실패 무한재큐 방지, v21)
                    gps_lat     REAL,                     -- EXIF GPS 위도 (장소 기능 Phase2 용 미리 확보)
                    gps_lon     REAL,                     -- EXIF GPS 경도
                    cam_make    TEXT,                     -- 촬영장비 제조사 (예: Apple/samsung)
                    cam_model   TEXT,                     -- 촬영장비 모델 (예: iPhone 15 Pro)
                    vcodec      TEXT,                     -- 영상 코덱 (h264/hevc…) — 재생 시 변환 필요 판단 캐시
                    fps         REAL,                     -- 영상 프레임레이트(컨테이너 fps) — mpv 메타 추출
                    rotation    INTEGER NOT NULL DEFAULT 0, -- 사용자 회전 델타(0/90/180/270) — 재생 시 자동회전에 더함
                    mtitle      TEXT,                     -- 음악 메타 제목(태그) — 표시용
                    martist     TEXT,                     -- 음악 메타 아티스트(태그)
                    place_key   TEXT,                     -- GPS ~1km 격자 버킷("37.50,127.03") — _오프라인_ 장소 분류용(전송·표시 X)
                    src_url     TEXT,                     -- 이미지에 박힌 출처/딥링크 URL(삼성 인터넷 웹캡처 등) → 링크 버튼
                    -- v17 (2026-06-11): iPhone/Galaxy 포렌식 메타 확장 — 추억 하이라이트 입력.
                    utc_offset  TEXT,                     -- 촬영 타임존("+09:00") — 해외 촬영 날짜 교정
                    gps_alt     REAL,                     -- GPS 고도(m)
                    gps_heading REAL,                     -- 촬영 방향(나침반 도)
                    gps_accuracy REAL,                    -- 위치 정확도(m, HPositioningError) — 장소 그룹핑 품질 게이트
                    is_screenshot INTEGER NOT NULL DEFAULT 0,  -- 스크린샷(캡처) 플래그 → 캡처풀 제외
                    is_live_photo INTEGER NOT NULL DEFAULT 0,  -- 아이폰 라이브포토 still
                    content_id  TEXT,                     -- 라이브포토 ContentIdentifier(UUID) — .mov 페어링
                    has_hdr     INTEGER NOT NULL DEFAULT 0,  -- HDR 게인맵 보유
                    faces_count INTEGER,                  -- 임베드된 얼굴 영역 수(식별 아님) — '사람 있는' 렌즈
                    country     TEXT,                     -- 국가(삼성 MCC / GPS) — GPS 없어도 국가 단위 위치
                    lens_model  TEXT,                     -- 렌즈 모델(정보패널)
                    is_slowmo   INTEGER NOT NULL DEFAULT 0,  -- 슬로모 영상 플래그
                    is_live_video INTEGER NOT NULL DEFAULT 0,  -- 라이브포토 .mov(모션) = 격자/카운트서 제외(정지컷만)
                    is_animated INTEGER NOT NULL DEFAULT 0  -- 🆕 움짤(애니 GIF/WebP) 플래그 — 배지+hover 재생
                )
            """)
            c.execute("CREATE INDEX IF NOT EXISTS idx_items_type_taken ON items(type, taken_at DESC)")
            c.execute("CREATE INDEX IF NOT EXISTS idx_items_added      ON items(added_at DESC)")
            c.execute("CREATE INDEX IF NOT EXISTS idx_items_source     ON items(source_id)")
            c.execute("CREATE INDEX IF NOT EXISTS idx_items_hidden     ON items(is_hidden)")
            c.execute("CREATE INDEX IF NOT EXISTS idx_items_favorite   ON items(is_favorite)")
            # 🆕 2026-06-22 굽기 중 위젯 폴링(pending-EXIF / pending-장소)이 매번 items 전체 스캔하던 것 → 인덱스로 해결.
            c.execute("CREATE INDEX IF NOT EXISTS idx_items_exif       ON items(type, exif_scanned)")  # pending-EXIF 카운트/조회
            c.execute("CREATE INDEX IF NOT EXISTS idx_items_place      ON items(place_key) WHERE place_key IS NOT NULL")  # 장소 pending/조회/JOIN

            # ── 공유박스 (2026-06-02): 담기로 모은 _가상_ 묶음 = 공유 단위. ──
            #   share = 박스(이름+key), share_items = 담은 item_id (다대다, 파일복사 0).
            #   item 삭제(파일 사라짐) 시 FK CASCADE 로 박스에서도 자동 제거(가상 참조).
            c.execute("""
                CREATE TABLE IF NOT EXISTS shares (
                    id          INTEGER PRIMARY KEY AUTOINCREMENT,
                    key         TEXT UNIQUE NOT NULL,    -- 링크용 짧은 토큰
                    name        TEXT,
                    created_at  INTEGER,
                    -- 칸5-B (2026-06-04): 공개/비공개 + 보안옵션 (v5 링크 모델을 박스에 이식).
                    is_public        INTEGER NOT NULL DEFAULT 0,  -- 0=비공개(LAN만) 1=공개(외부 CF)
                    password         TEXT,                        -- 4~8 영숫자, null=없음
                    expires_at       INTEGER,                     -- Unix 만료시각, null=무제한
                    max_access_count INTEGER,                     -- 접근 횟수 제한, null=무제한
                    allow_upload     INTEGER NOT NULL DEFAULT 0,  -- 📤 게스트 올리기 허용
                    require_otp      INTEGER NOT NULL DEFAULT 0,  -- 🔔 접속 승인(노크)
                    is_auto          INTEGER NOT NULL DEFAULT 0   -- 자동생성(하이라이트) — 관리목록에서 '자동' 탭으로 분리
                )
            """)
            c.execute("""
                CREATE TABLE IF NOT EXISTS share_items (
                    share_id    INTEGER NOT NULL REFERENCES shares(id) ON DELETE CASCADE,
                    item_id     INTEGER NOT NULL REFERENCES items(id)  ON DELETE CASCADE,
                    added_at    INTEGER,
                    PRIMARY KEY (share_id, item_id)
                )
            """)
            c.execute("CREATE INDEX IF NOT EXISTS idx_share_items_share ON share_items(share_id)")

            # ── 장소 지명 캐시 (2026-06-16): place_key(~1km 격자) → 한글 지명. 역지오코딩 1회 캐시. ──
            #   🔴 좌표만 동의 하에 외부 조회(사진 원본 X). 한 번 받으면 오프라인 영속. additive=IF NOT EXISTS.
            c.execute("""
                CREATE TABLE IF NOT EXISTS places (
                    place_key   TEXT PRIMARY KEY,   -- "37.50,127.03"
                    name        TEXT,               -- 타일/그룹 라벨 (서울특별시)
                    detail      TEXT,               -- 헤더/정보 (서울특별시 강남구 역삼1동)
                    full        TEXT,               -- 원문 display_name
                    status      TEXT,               -- ok | empty | fail
                    geocoded_at INTEGER
                )
            """)

            # ── 버전 기반 마이그레이션 (Q5: 이관 아니라 in-place) ──
            cur_v = c.execute("PRAGMA user_version").fetchone()[0]
            if cur_v == 0:
                # 갓 만든 DB 또는 v1 이전. 현재 스키마가 곧 v1.
                c.execute(f"PRAGMA user_version = {self.SCHEMA_VERSION}")
            elif cur_v < self.SCHEMA_VERSION:
                self._run_migrations(c, cur_v)
                c.execute(f"PRAGMA user_version = {self.SCHEMA_VERSION}")
            # cur_v > SCHEMA_VERSION (다운그레이드) = 그냥 둠 (additive 라 호환).

    def _run_migrations(self, c, from_version: int):
        """미래 마이그레이션 자리. 예) v1→v2 에서 ALTER TABLE items ADD COLUMN ...
        지금은 v1 이라 비어있음.
        """
        logger.info("hub_index migrate from v%s → v%s", from_version, self.SCHEMA_VERSION)
        if from_version < 2:
            # 칸5-B: 기존 shares 테이블에 공개/비공개 + 보안옵션 컬럼 추가 (additive).
            for ddl in (
                "ALTER TABLE shares ADD COLUMN is_public INTEGER NOT NULL DEFAULT 0",
                "ALTER TABLE shares ADD COLUMN password TEXT",
                "ALTER TABLE shares ADD COLUMN expires_at INTEGER",
                "ALTER TABLE shares ADD COLUMN max_access_count INTEGER",
                "ALTER TABLE shares ADD COLUMN allow_upload INTEGER NOT NULL DEFAULT 0",
                "ALTER TABLE shares ADD COLUMN require_otp INTEGER NOT NULL DEFAULT 0",
            ):
                try:
                    c.execute(ddl)
                except Exception as e:
                    # 이미 컬럼 존재(부분 마이그레이션 재실행 등) = 무해.
                    logger.debug("hub_index migrate v2 skip: %s (%s)", ddl, e)
        if from_version < 3:
            # 칸5-S-7 (2026-06-05 사용자 결정): 즐겨찾기 = _사진·영상 앨범_ 전용으로 회귀.
            #   파일·폴더 즐겨찾기 폐지. 옛 '폴더 통째 즐겨찾기'로 빌드/dist 폴더가 통째
            #   별표돼 쏟아진 사고 정리 → _비미디어_ 즐겨찾기만 해제 (사진·영상 별표는 보존).
            #   ⚠️ is_favorite 플래그만 0 — 파일·원본·인덱스 불변. 언제든 다시 별표 가능.
            try:
                n = c.execute("UPDATE items SET is_favorite=0 "
                              "WHERE is_favorite=1 AND type NOT IN ('photo','video')").rowcount
                logger.info("hub_index v3: cleared %s non-media favorites (album-only model)", n)
            except Exception as e:
                logger.debug("hub_index migrate v3 skip: %s", e)
        if from_version < 4:
            # 2026-06-05: 사진(홈) = EXIF 촬영일 타임라인 enabler.
            #   taken_at 을 EXIF DateTimeOriginal 로 _후작업 백필_ (exif_backfill.py).
            #   exif_scanned=1 마커로 파일당 1회만 읽고 DB 캐시 → 매 실행 재작업 0.
            #   gps_lat/lon = 같은 패스에서 미리 확보 (장소 묶음 Phase2 시 재스캔 0).
            for ddl in (
                "ALTER TABLE items ADD COLUMN exif_scanned INTEGER NOT NULL DEFAULT 0",
                "ALTER TABLE items ADD COLUMN gps_lat REAL",
                "ALTER TABLE items ADD COLUMN gps_lon REAL",
            ):
                try:
                    c.execute(ddl)
                except Exception as e:
                    logger.debug("hub_index migrate v4 skip: %s (%s)", ddl, e)
        if from_version < 5:
            # 2026-06-05: EXIF 패스 확장 — 실제 해상도(width/height, 방향보정) + 촬영장비.
            #   해상도 = justified 그리드 가로/세로 구분(구글포토식)의 _근거 데이터_.
            #   기존 사진은 exif_scanned=1(촬영일만) 이라, 재처리하도록 0 으로 리셋 → 백필이
            #   width/height/cam 까지 다시 채움 (1회). cam_make/model 컬럼 추가.
            for ddl in (
                "ALTER TABLE items ADD COLUMN cam_make TEXT",
                "ALTER TABLE items ADD COLUMN cam_model TEXT",
            ):
                try:
                    c.execute(ddl)
                except Exception as e:
                    logger.debug("hub_index migrate v5 skip: %s (%s)", ddl, e)
            try:
                n = c.execute("UPDATE items SET exif_scanned=0 WHERE type='photo'").rowcount
                logger.info("hub_index v5: reset %s photos for enriched EXIF re-scan", n)
            except Exception as e:
                logger.debug("hub_index migrate v5 reset skip: %s", e)
        if from_version < 6:
            # 2026-06-05: 영상 메타(ffprobe/ffmpeg) 백필 enabler. 옛 백필이 영상을 처리하다
            #   ffprobe 미번들로 _빈값+exif_scanned=1_ 굳힘(taken_at=mtime, width/height=NULL).
            #   영상만 리셋 → ffmpeg stderr 폴백으로 creation_time·해상도 다시 채움.
            try:
                n = c.execute("UPDATE items SET exif_scanned=0 WHERE type='video'").rowcount
                logger.info("hub_index v6: reset %s videos for ffprobe/ffmpeg meta re-scan", n)
            except Exception as e:
                logger.debug("hub_index migrate v6 reset skip: %s", e)
        if from_version < 7:
            # 2026-06-05: 영상 코덱(vcodec) 캐시 — 재생 시 매번 ffprobe 없이 HEVC 변환 필요 판단.
            #   + 영상 재리셋 (v6 가 ffprobe 미번들로 빈값 마킹 → ffmpeg 폴백으로 다시 채우게).
            try:
                c.execute("ALTER TABLE items ADD COLUMN vcodec TEXT")
            except Exception as e:
                logger.debug("hub_index migrate v7 add vcodec skip: %s", e)
            try:
                n = c.execute("UPDATE items SET exif_scanned=0 WHERE type='video'").rowcount
                logger.info("hub_index v7: reset %s videos for ffmpeg-fallback meta + vcodec", n)
            except Exception as e:
                logger.debug("hub_index migrate v7 reset skip: %s", e)
        if from_version < 8:
            # 2026-06-05: 다운받은 영상(creation_time 없음)을 '오늘' 대신 '날짜 미상'으로.
            #   영상 재리셋 → 백필이 촬영일 없는 영상 taken_at=0 으로 다시 마킹.
            try:
                n = c.execute("UPDATE items SET exif_scanned=0 WHERE type='video'").rowcount
                logger.info("hub_index v8: reset %s videos for no-date handling", n)
            except Exception as e:
                logger.debug("hub_index migrate v8 reset skip: %s", e)
        if from_version < 9:
            # 2026-06-06: 영상 메타데이터 추출을 mpv(libmpv)로 전환 — fps 컬럼 추가 +
            #   영상 재리셋 → 백필이 mpv 로 다시 읽어 fps 포함 채움(ffmpeg 메타 추출 대체).
            try:
                c.execute("ALTER TABLE items ADD COLUMN fps REAL")
            except Exception as e:
                logger.debug("hub_index migrate v9 add fps skip: %s", e)
            try:
                n = c.execute("UPDATE items SET exif_scanned=0 WHERE type='video'").rowcount
                logger.info("hub_index v9: reset %s videos for mpv meta + fps", n)
            except Exception as e:
                logger.debug("hub_index migrate v9 reset skip: %s", e)
        if from_version < 10:
            # 2026-06-06: 영상 사용자 회전 델타 — 눕힌 영상 교정값을 영상마다 기억(재생 시 적용).
            try:
                c.execute("ALTER TABLE items ADD COLUMN rotation INTEGER NOT NULL DEFAULT 0")
            except Exception as e:
                logger.debug("hub_index migrate v10 add rotation skip: %s", e)
        if from_version < 11:
            # 2026-06-07: 음악 메타(제목·아티스트·길이) 백필 — 라이브러리 표시·총시간용.
            for col in ("mtitle", "martist"):
                try:
                    c.execute(f"ALTER TABLE items ADD COLUMN {col} TEXT")
                except Exception as e:
                    logger.debug("hub_index migrate v11 add %s skip: %s", col, e)
            try:
                n = c.execute("UPDATE items SET exif_scanned=0 WHERE type='audio'").rowcount
                logger.info("hub_index v11: reset %s audio for music meta", n)
            except Exception as e:
                logger.debug("hub_index migrate v11 reset audio skip: %s", e)
        if from_version < 12:
            # 2026-06-07: 영상 GPS/촬영장비/진짜 촬영일 복구. probe_meta 의 GPS·장비 추출이
            #   v9 영상 재스캔 _이후_ 추가돼, 기존 영상은 메타 없이 굳어 있었음(실측 확인).
            #   재스캔 → 아이폰 영상 GPS + 모든 영상 creation date(잘못된 mtime 위치 교정).
            #   (삼성 사진 GPS 는 안드로이드가 업로드 전 redaction → 복구 불가, 재스캔 대상 아님.)
            try:
                n = c.execute("UPDATE items SET exif_scanned=0 WHERE type='video'").rowcount
                logger.info("hub_index v12: reset %s videos for GPS/cam/creation re-scan", n)
            except Exception as e:
                logger.debug("hub_index migrate v12 reset video skip: %s", e)
        if from_version < 13:
            # 2026-06-07: GPS → ~1km 격자 place_key (오프라인 장소 분류용). 외부 전송·화면표시 0.
            #   기존 GPS 항목은 좌표에서 바로 계산(재스캔 불필요). 이후 scan 은 set_exif 가 채움.
            try:
                c.execute("ALTER TABLE items ADD COLUMN place_key TEXT")
            except Exception as e:
                logger.debug("hub_index migrate v13 add place_key skip: %s", e)
            try:
                rows = c.execute(
                    "SELECT id, gps_lat, gps_lon FROM items "
                    "WHERE gps_lat IS NOT NULL AND gps_lon IS NOT NULL"
                ).fetchall()
                n = 0
                for r in rows:   # _place_key(Python) 로 통일 → set_exif 와 동일 반올림
                    pk = _place_key(r[1], r[2])
                    if pk:
                        c.execute("UPDATE items SET place_key=? WHERE id=?", (pk, r[0]))
                        n += 1
                logger.info("hub_index v13: place_key set for %s GPS items", n)
            except Exception as e:
                logger.debug("hub_index migrate v13 populate place_key skip: %s", e)
        if from_version < 14:
            # 2026-06-07: 하이라이트 자동 공유 = is_auto 마커 → 관리목록서 '자동' 탭 분리(삭제 X).
            try:
                c.execute("ALTER TABLE shares ADD COLUMN is_auto INTEGER NOT NULL DEFAULT 0")
            except Exception as e:
                logger.debug("hub_index migrate v14 add is_auto skip: %s", e)
            try:
                # 기존에 무작위 키로 쌓인 하이라이트 공유들을 _이름 패턴_ 으로 마킹.
                n = c.execute(
                    "UPDATE shares SET is_auto=1 WHERE COALESCE(is_auto,0)=0 AND "
                    "(name LIKE '%월%일의 추억' OR name LIKE '%년%월 최고의 사진')"
                ).rowcount
                logger.info("hub_index v14: marked %s legacy highlight shares as auto", n)
            except Exception as e:
                logger.debug("hub_index migrate v14 mark highlight skip: %s", e)
        if from_version < 15:
            # 2026-06-11: 이미지 출처 URL(삼성 인터넷 '웹 캡처' 등) → 링크 버튼. 사진 재스캔 1회
            #   (extract_meta 가 같은 1회 open 패스에서 src_url 추출). 영상/오디오는 대상 아님.
            try:
                c.execute("ALTER TABLE items ADD COLUMN src_url TEXT")
            except Exception as e:
                logger.debug("hub_index migrate v15 add src_url skip: %s", e)
            try:
                n = c.execute("UPDATE items SET exif_scanned=0 WHERE type='photo'").rowcount
                logger.info("hub_index v15: reset %s photos for src_url scan", n)
            except Exception as e:
                logger.debug("hub_index migrate v15 reset photo skip: %s", e)
        if from_version < 16:
            # 2026-06-11: src_url 추출 보강 — 삼성 SEF 'Captured_App_Info' = _base64 JSON_ 의 capurl
            #   (갤럭시 갤러리 '출처로 이동'). v15 스캔은 평문만 봐서 못 잡음 → 사진 1회 재스캔.
            try:
                n = c.execute("UPDATE items SET exif_scanned=0 WHERE type='photo'").rowcount
                logger.info("hub_index v16: reset %s photos for SEF capurl re-scan", n)
            except Exception as e:
                logger.debug("hub_index migrate v16 reset photo skip: %s", e)
        if from_version < 17:
            # 2026-06-11: iPhone/Galaxy 포렌식 메타 확장(타임존·GPS확장·스샷/라이브/HDR/faces/국가/렌즈/슬로모).
            #   additive ALTER + 사진·영상 재스캔 1회(extract_meta/probe_meta 가 같은 패스에서 채움).
            for _col, _ddl in (
                ("utc_offset", "TEXT"), ("gps_alt", "REAL"), ("gps_heading", "REAL"),
                ("gps_accuracy", "REAL"),
                ("is_screenshot", "INTEGER NOT NULL DEFAULT 0"),
                ("is_live_photo", "INTEGER NOT NULL DEFAULT 0"),
                ("content_id", "TEXT"),
                ("has_hdr", "INTEGER NOT NULL DEFAULT 0"),
                ("faces_count", "INTEGER"), ("country", "TEXT"), ("lens_model", "TEXT"),
                ("is_slowmo", "INTEGER NOT NULL DEFAULT 0"),
            ):
                try:
                    c.execute(f"ALTER TABLE items ADD COLUMN {_col} {_ddl}")
                except Exception as e:
                    logger.debug("hub_index migrate v17 add %s skip: %s", _col, e)
            try:
                n = c.execute("UPDATE items SET exif_scanned=0 WHERE type IN ('photo','video')").rowcount
                logger.info("hub_index v17: reset %s photo/video for forensic meta re-scan", n)
            except Exception as e:
                logger.debug("hub_index migrate v17 reset skip: %s", e)
        if from_version < 18:
            # 2026-06-16: 라이브포토 .mov(모션) 페어 = 격자/카운트서 제외(정지컷만). 컬럼만 추가, 마킹은 mark_live_videos().
            try:
                c.execute("ALTER TABLE items ADD COLUMN is_live_video INTEGER NOT NULL DEFAULT 0")
            except Exception as e:
                logger.debug("hub_index migrate v18 add is_live_video skip: %s", e)
        if from_version < 19:
            # 2026-06-17: 외장하드 볼륨 일련번호 — 드라이브 문자(D:→E:)가 바뀌어도 _같은 하드_ 로
            #   판별해 source.path·items.path 만 문자 교체(id·캐시·미리보기 보존). 옛날엔 문자가 바뀌면
            #   소스 통째 orphan→재색인(새 id)→캐시 전량 폐기였음. 컬럼만 추가, 채움은 부팅 reconcile.
            try:
                c.execute("ALTER TABLE sources ADD COLUMN volume_serial TEXT")
            except Exception as e:
                logger.debug("hub_index migrate v19 add volume_serial skip: %s", e)
        if from_version < 20:
            # 2026-06-17: 움짤(애니메이션 GIF/WebP/APNG) 플래그 — 격자 배지 + hover 시 원본 재생.
            #   extract_meta 가 PIL is_animated 로 채움. 컬럼 추가 + 애니 가능 포맷 재스캔(채우기).
            try:
                c.execute("ALTER TABLE items ADD COLUMN is_animated INTEGER NOT NULL DEFAULT 0")
            except Exception as e:
                logger.debug("hub_index migrate v20 add is_animated skip: %s", e)
            try:
                n = c.execute("UPDATE items SET exif_scanned=0 "
                              "WHERE type='photo' AND lower(ext) IN ('gif','webp','png','apng')").rowcount
                logger.info("hub_index v20: reset %s gif/webp/png for is_animated re-scan", n)
            except Exception as e:
                logger.debug("hub_index migrate v20 reset skip: %s", e)
        if from_version < 21:
            # 2026-06-18: width=NULL 사진 재시도 _횟수_ 영속 카운터. 매 부팅 requeue 가 _영구 실패_
            #   사진(손상·비이미지)을 무한히 되돌려 exif backfill 이 매번 폭주하던 버그(progress 18,750)
            #   방지 — 몇 번 시도 후 포기(마킹 유지). 일시적 실패(복사중·OneDrive)는 그 횟수 내 회복.
            try:
                c.execute("ALTER TABLE items ADD COLUMN scan_attempts INTEGER NOT NULL DEFAULT 0")
            except Exception as e:
                logger.debug("hub_index migrate v21 add scan_attempts skip: %s", e)
        return

    # ── 출처(소스) ───────────────────────────────────────────
    def add_source(self, path: str, label: Optional[str] = None) -> int:
        """폴더 등록. 이미 같은 path 있으면 기존 id 반환 (중복 등록 무해).
        🆕 연결돼 있으면 볼륨 일련번호도 기록(외장하드 문자 변경 시 재식별용)."""
        now = int(time.time())
        norm = str(Path(path))
        lbl = label or Path(norm).name
        vserial = volume_serial_of(norm)   # 분리 상태면 None (무해)
        with self._conn() as c:
            c.execute(
                "INSERT OR IGNORE INTO sources (path, label, added_at, volume_serial) VALUES (?, ?, ?, ?)",
                (norm, lbl, now, vserial),
            )
            # 기존 행이라도 일련번호가 비어 있으면 지금(연결됨) 채운다.
            if vserial:
                c.execute("UPDATE sources SET volume_serial=? WHERE path=? AND (volume_serial IS NULL OR volume_serial='')",
                          (vserial, norm))
            row = c.execute("SELECT id FROM sources WHERE path=?", (norm,)).fetchone()
            return int(row["id"])

    def set_source_volume_serial(self, source_id: int, serial: str) -> None:
        """소스의 볼륨 일련번호 기록(연결돼 있을 때 채워 둠)."""
        with self._conn() as c:
            c.execute("UPDATE sources SET volume_serial=? WHERE id=?", (str(serial), source_id))

    def remap_source_drive(self, source_id: int, old_drive: str, new_drive: str) -> int:
        """드라이브 문자만 교체(예 D:→E:): source.path + 그 소스의 _모든_ items.path 선두 문자 치환.
        🔴 id·rel·캐시·미리보기 전부 보존(파일 이동 아님 — 같은 하드가 다른 문자로 다시 꽂힌 것).
        반환 = 경로 갱신된 item 수. 같은 문자거나 입력 이상이면 0."""
        od = (old_drive or "").rstrip("\\/")   # 'D:'
        nd = (new_drive or "").rstrip("\\/")   # 'E:'
        if not od or not nd or od.upper() == nd.upper():
            return 0
        n = len(od)
        with self._conn() as c:
            srow = c.execute("SELECT path FROM sources WHERE id=?", (source_id,)).fetchone()
            if not srow:
                return 0
            old_sp = srow["path"] or ""
            if old_sp[:n].upper() != od.upper():
                return 0   # 소스가 그 드라이브에 있지 않음 — 안전상 중단
            c.execute("UPDATE sources SET path=? WHERE id=?", (nd + old_sp[n:], source_id))
            rows = c.execute("SELECT id, path FROM items WHERE source_id=?", (source_id,)).fetchall()
            ups = [(nd + r["path"][n:], r["id"]) for r in rows
                   if (r["path"] or "")[:n].upper() == od.upper()]
            if ups:
                c.executemany("UPDATE items SET path=? WHERE id=?", ups)
            return len(ups)

    def get_sources(self) -> list[dict]:
        with self._conn() as c:
            rows = c.execute("SELECT * FROM sources ORDER BY added_at DESC, id DESC").fetchall()
            return [dict(r) for r in rows]

    def get_source(self, source_id: int) -> Optional[dict]:
        with self._conn() as c:
            row = c.execute("SELECT * FROM sources WHERE id=?", (source_id,)).fetchone()
            return dict(row) if row else None

    def list_items_for_source(self, source_id: int) -> list[dict]:
        """소스의 _모든_ 비숨김 item (rel 기반 탐색기 트리 구성용). 칸5-S-5."""
        with self._conn() as c:
            rows = c.execute(
                "SELECT id, rel, filename, type, size, mtime, taken_at, is_favorite "
                "FROM items WHERE source_id=? AND is_hidden=0",
                (source_id,)).fetchall()
            return [dict(r) for r in rows]

    def remove_source(self, source_id: int) -> int:
        """폴더 등록 해제. items 는 FK CASCADE 로 함께 제거 (인덱스만 — 원본 파일 불변)."""
        with self._conn() as c:
            cur = c.execute("DELETE FROM sources WHERE id=?", (source_id,))
            return cur.rowcount

    def rename_source(self, source_id: int, label: str) -> int:
        """소스 라벨만 변경(항목·캐시·공유박스 보존). 기본 폴더를 옮길 때 옛 폴더를
        _일반 소스로 강등_(삭제 X)하는 데 사용 — C:\\ 항목 보존."""
        with self._conn() as c:
            cur = c.execute("UPDATE sources SET label=? WHERE id=?",
                            (str(label or "폴더"), source_id))
            return cur.rowcount

    def touch_source_scanned(self, source_id: int) -> None:
        with self._conn() as c:
            c.execute("UPDATE sources SET last_scanned_at=? WHERE id=?",
                      (int(time.time()), source_id))

    def mark_live_videos(self) -> int:
        """🆕 아이폰 라이브포토의 .mov(모션)를 페어 감지해 is_live_video=1 마킹 → 격자/카운트서 제외.
        페어 = 같은 소스에 같은 파일명(확장자 제외)의 _사진_ 존재 (IMG_1234.HEIC + IMG_1234.MOV).
        🔴 정지컷(사진)만 보이고 .mov 중복은 숨김(사용자 결정: 사진 우선). 한 번 마킹하면 증분(=0인 것만)."""
        with self._conn() as c:
            cur = c.execute("""
                UPDATE items SET is_live_video = 1
                WHERE type = 'video' AND lower(ext) = '.mov' AND COALESCE(is_live_video, 0) = 0
                  AND EXISTS (
                    SELECT 1 FROM items p
                    WHERE p.source_id = items.source_id AND p.type = 'photo'
                      AND lower(substr(p.filename, 1, length(p.filename) - length(p.ext)))
                        = lower(substr(items.filename, 1, length(items.filename) - length(items.ext)))
                  )
            """)
            n = cur.rowcount
        if n:
            logger.info("[live] 라이브포토 .mov 페어 %s개 격자서 숨김(정지컷만 표시)", n)
        return n

    def remove_dotfiles(self) -> int:
        """숨김/임시(. 시작) 파일 항목 정리 — 스캔 제외 도입 전 들어온 `.temp-*`(미완성·moov없음)·
        `.trashed-*` 등 잔존 제거. 이게 있으면 prewarm 이 포스터 만들려다 ffmpeg 반복 실패."""
        with self._conn() as c:
            cur = c.execute("DELETE FROM items WHERE filename LIKE '.%'")
            return cur.rowcount

    def prune_junk_docs(self) -> int:
        """🔴 스캔 정책 도입 _전_ 들어온 시스템 정크 doc/other 행 1회 정리 (원본 파일 불변, 행만 제거).
        문서 메뉴를 무확장자·임시(.tmp/.bak/.log 등)·잠금파일로 도배하던 잔존 인덱스 제거.
        hub_scan._is_junk 와 _동일 기준_ 으로 판정(중복 정의 안 함). photo/video/audio 는 안 건드림."""
        from backend.hub_scan import _is_junk
        gone = []
        with self._conn() as c:
            rows = c.execute(
                "SELECT id, filename, ext FROM items WHERE type IN ('doc','other')").fetchall()
            for r in rows:
                if _is_junk(r["filename"] or "", r["ext"] or ""):
                    gone.append(r["id"])
            if gone:
                for i in range(0, len(gone), 500):
                    chunk = gone[i:i + 500]
                    marks = ",".join("?" * len(chunk))
                    c.execute(f"DELETE FROM items WHERE id IN ({marks})", chunk)
        return len(gone)

    # ── 장소 지명 캐시 (2026-06-16) ──────────────────────────
    def pending_place_keys(self, limit: int = 80) -> list:
        """아직 지명 캐시 안 된 place_key (사진에 GPS 있는 것). 역지오코딩 대상."""
        with self._conn() as c:
            rows = c.execute(
                "SELECT DISTINCT place_key FROM items "
                "WHERE place_key IS NOT NULL AND place_key != '' AND is_hidden=0 "
                "  AND place_key NOT IN (SELECT place_key FROM places) "
                "LIMIT ?", (int(limit),)).fetchall()
            return [r["place_key"] for r in rows]

    def count_pending_places(self) -> int:
        """아직 지명 캐시 안 된 place_key 수 (장소 화면 '정리 중 N곳' 표시용)."""
        with self._conn() as c:
            row = c.execute(
                "SELECT COUNT(*) FROM (SELECT DISTINCT place_key FROM items "
                "WHERE place_key IS NOT NULL AND place_key != '' AND is_hidden=0 "
                "  AND place_key NOT IN (SELECT place_key FROM places))").fetchone()
            return int(row[0]) if row else 0

    def upsert_place(self, place_key: str, name, detail, full, status: str = "ok") -> None:
        with self._conn() as c:
            c.execute(
                "INSERT INTO places (place_key, name, detail, full, status, geocoded_at) "
                "VALUES (?,?,?,?,?,?) ON CONFLICT(place_key) DO UPDATE SET "
                "name=excluded.name, detail=excluded.detail, full=excluded.full, "
                "status=excluded.status, geocoded_at=excluded.geocoded_at",
                (place_key, name, detail, full, status, int(time.time())))

    def get_place(self, place_key: str):
        with self._conn() as c:
            row = c.execute("SELECT * FROM places WHERE place_key=?", (place_key,)).fetchone()
            return dict(row) if row else None

    def places_summary(self) -> list:
        """장소 타일 — 지명별 사진수 + 표지(첫 item_id). 라이브포토 .mov·숨김 제외."""
        with self._conn() as c:
            rows = c.execute("""
                SELECT pl.name AS name,
                       COUNT(*) AS count,
                       (SELECT i2.id FROM items i2 JOIN places p2 ON i2.place_key=p2.place_key
                        WHERE p2.name = pl.name AND i2.is_hidden=0 AND COALESCE(i2.is_live_video,0)=0
                        ORDER BY COALESCE(i2.taken_at,i2.mtime) DESC LIMIT 1) AS cover_item_id
                FROM items i JOIN places pl ON i.place_key = pl.place_key
                WHERE i.is_hidden=0 AND COALESCE(i.is_live_video,0)=0 AND pl.name IS NOT NULL
                GROUP BY pl.name
                ORDER BY count DESC
            """).fetchall()
            return [dict(r) for r in rows]

    def places_map(self) -> dict:
        """place_key → 지명. 격자 날짜헤더 라벨용 — _상세(detail: 시 구 동)_ 우선, 없으면 name.
        (타일 그룹은 도시(name) 단위 유지, 헤더만 구·동까지. 2026-06-16 사용자 요청)."""
        with self._conn() as c:
            rows = c.execute(
                "SELECT place_key, COALESCE(detail, name) AS label FROM places WHERE name IS NOT NULL"
            ).fetchall()
            return {r["place_key"]: r["label"] for r in rows}

    # ── 공유박스 (2026-06-02) — 담기로 모은 가상 묶음 = 공유 단위 ──
    def create_share(self, key: str, name: str, item_ids: list, is_auto: bool = False) -> int:
        now = int(time.time())
        nm = (name or "").strip() or "공유박스"
        with self._conn() as c:
            cur = c.execute("INSERT INTO shares (key, name, created_at, is_auto) VALUES (?,?,?,?)",
                            (key, nm, now, 1 if is_auto else 0))
            sid = int(cur.lastrowid)
            if item_ids:
                c.executemany(
                    "INSERT OR IGNORE INTO share_items (share_id, item_id, added_at) VALUES (?,?,?)",
                    [(sid, int(i), now) for i in item_ids],
                )
            return sid

    def list_shares(self) -> list:
        """박스 목록 + 항목수 + 표지(첫 item_id)."""
        with self._conn() as c:
            rows = c.execute("""
                SELECT s.*,
                       (SELECT COUNT(*) FROM share_items si WHERE si.share_id = s.id) AS count,
                       (SELECT si.item_id FROM share_items si WHERE si.share_id = s.id
                        ORDER BY si.added_at, si.item_id LIMIT 1) AS cover_item_id
                FROM shares s
                ORDER BY s.created_at DESC, s.id DESC
            """).fetchall()
            return [dict(r) for r in rows]

    def get_share(self, share_id: int):
        with self._conn() as c:
            row = c.execute("SELECT * FROM shares WHERE id=?", (share_id,)).fetchone()
            return dict(row) if row else None

    def get_share_by_key(self, key: str):
        with self._conn() as c:
            row = c.execute("SELECT * FROM shares WHERE key=?", (key,)).fetchone()
            return dict(row) if row else None

    def get_share_item_ids(self, share_id: int) -> list:
        with self._conn() as c:
            rows = c.execute(
                "SELECT item_id FROM share_items WHERE share_id=? ORDER BY added_at, item_id",
                (share_id,)).fetchall()
            return [int(r["item_id"]) for r in rows]

    def add_share_items(self, share_id: int, item_ids: list) -> int:
        if not item_ids:
            return 0
        now = int(time.time())
        with self._conn() as c:
            c.executemany(
                "INSERT OR IGNORE INTO share_items (share_id, item_id, added_at) VALUES (?,?,?)",
                [(share_id, int(i), now) for i in item_ids])
            return c.execute("SELECT changes()").fetchone()[0]

    def remove_share_items(self, share_id: int, item_ids: list) -> int:
        if not item_ids:
            return 0
        with self._conn() as c:
            c.executemany("DELETE FROM share_items WHERE share_id=? AND item_id=?",
                          [(share_id, int(i)) for i in item_ids])
            return c.execute("SELECT changes()").fetchone()[0]

    def rename_share(self, share_id: int, name: str) -> None:
        with self._conn() as c:
            c.execute("UPDATE shares SET name=? WHERE id=?",
                      ((name or "").strip() or "공유박스", share_id))

    def remove_share(self, share_id: int) -> int:
        """박스 삭제 — share_items FK CASCADE. 🔴 원본 파일·인덱스 0 영향 (가상 묶음만)."""
        with self._conn() as c:
            cur = c.execute("DELETE FROM shares WHERE id=?", (share_id,))
            return cur.rowcount

    # ── 칸5-B: 공개/비공개 + 보안옵션 ──
    def set_share_public(self, share_id: int, is_public: bool) -> None:
        """박스 공개/비공개 전환. (마스터 자동유도·외부 탐지는 API 레이어에서.)"""
        with self._conn() as c:
            c.execute("UPDATE shares SET is_public=? WHERE id=?",
                      (1 if is_public else 0, share_id))

    def count_public_shares(self) -> int:
        """공개(is_public=1) 박스 개수. 마스터 자동유도(≥1 → ON / 0 → OFF) 판정용."""
        with self._conn() as c:
            row = c.execute("SELECT COUNT(*) AS n FROM shares WHERE is_public=1").fetchone()
            return int(row["n"]) if row else 0

    def set_share_options(self, share_id: int, *, password=None, allow_upload=None,
                          expires_at=None, max_access_count=None, require_otp=None) -> None:
        """박스 보안옵션 _부분_ 갱신 (칸5-D). None=그 칸 변경 안 함.
        password="" (빈문자) = 비번 제거(NULL). v5 링크 옵션 모델 미러."""
        sets, vals = [], []
        if password is not None:
            sets.append("password=?"); vals.append(password or None)        # "" → NULL
        if allow_upload is not None:
            sets.append("allow_upload=?"); vals.append(1 if allow_upload else 0)
        if expires_at is not None:
            sets.append("expires_at=?"); vals.append(int(expires_at) or None)
        if max_access_count is not None:
            sets.append("max_access_count=?"); vals.append(int(max_access_count) or None)
        if require_otp is not None:
            sets.append("require_otp=?"); vals.append(1 if require_otp else 0)
        if not sets:
            return
        vals.append(share_id)
        with self._conn() as c:
            c.execute(f"UPDATE shares SET {', '.join(sets)} WHERE id=?", vals)

    def query_items_by_ids(self, item_ids: list) -> list:
        """item_id 목록 → 메타 (입력 순서 보존). 삭제돼 없는 id 는 건너뜀.
        (공유박스 표지/게스트 서빙용. 비숨김만.)"""
        if not item_ids:
            return []
        with self._conn() as c:
            ph = ",".join("?" * len(item_ids))
            rows = c.execute(
                f"SELECT * FROM items WHERE id IN ({ph}) AND is_hidden=0",
                [int(i) for i in item_ids]).fetchall()
            by = {int(r["id"]): dict(r) for r in rows}
            return [by[i] for i in item_ids if i in by]

    # ── 아이템 입력 (스캐너가 호출) ────────────────────────────
    def _row_params(self, *, source_id, path, rel, filename, ext, type,
                    size, mtime, taken_at=None, width=None, height=None,
                    duration=None, added_at=None) -> dict:
        if type not in ITEM_TYPES:
            type = "other"
        return {
            "source_id": source_id,
            "path": str(Path(path)),
            "rel": rel or "",
            "filename": filename or Path(path).name,
            "ext": (ext or Path(path).suffix).lower(),
            "type": type,
            "size": int(size or 0),
            "mtime": int(mtime or 0),
            # taken_at 초기값 = mtime (LAZY: EXIF 정밀화는 나중에 update_item_meta).
            "taken_at": int(taken_at) if taken_at is not None else int(mtime or 0),
            "width": width,
            "height": height,
            "duration": duration,
            "added_at": int(added_at) if added_at is not None else int(time.time()),
        }

    def upsert_item(self, **kwargs) -> int:
        """단일 파일 추가/갱신. path UNIQUE 기준. 반환 = item_id.
        충돌(이미 존재) 시 메타만 갱신하고 added_at/플래그는 보존.
        """
        params = self._row_params(**kwargs)
        with self._conn() as c:
            c.execute(_UPSERT_SQL, params)
            row = c.execute("SELECT id FROM items WHERE path=?", (params["path"],)).fetchone()
            return int(row["id"])

    def upsert_items_batch(self, rows: Iterable[dict]) -> int:
        """대량 입력 (스캔). rows = upsert_item 과 같은 키의 dict 들.
        단일 트랜잭션으로 묶어 빠르게 (10만 개도 수 초). 반환 = 시도한 행 수.
        """
        params_list = [self._row_params(**r) for r in rows]
        if not params_list:
            return 0
        with self._conn() as c:
            c.execute("BEGIN")
            try:
                c.executemany(_UPSERT_SQL, params_list)
                c.execute("COMMIT")
            except Exception:
                c.execute("ROLLBACK")
                raise
        return len(params_list)

    def update_item_meta(self, item_id: int, *, taken_at=None, width=None,
                         height=None, duration=None) -> None:
        """on-demand 로 추출한 EXIF/치수/길이를 캐시 (LAZY 정밀화). 준 값만 갱신."""
        with self._conn() as c:
            c.execute("""
                UPDATE items SET
                    taken_at = COALESCE(?, taken_at),
                    width    = COALESCE(?, width),
                    height   = COALESCE(?, height),
                    duration = COALESCE(?, duration)
                WHERE id=?
            """, (taken_at, width, height, duration, item_id))

    # ── EXIF 후작업 백필 (촬영일 타임라인 + GPS, DB 캐시) ─────────
    def _disconnected_source_ids(self) -> set:
        """🔵 2026-06-19 지금 _도달불가_(드라이브 분리 등)인 source id.
        EXIF pending/재큐에서 제외 → 분리된 외장하드 사진을 매 부팅 재읽기/재시도 안 함.
        재연결되면 자동으로 pending 에 포함(이어서 처리).
        🆕 2026-06-21 판정 = 마운트 글자 집합(GetLogicalDrives) — 분리 드라이브 경로를 _직접 찔러보지 않음_
           (os.path.isdir(D:\\) 가 분리 시 느려지던 것 제거). 글자 못 뽑는 경로(UNC 등)만 isdir 폴백."""
        import os as _os
        mounted = mounted_drive_letters()
        out = set()
        try:
            for s in self.get_sources():
                p = s.get("path") or ""
                if not p:
                    continue
                drv = p[0].upper() if len(p) >= 2 and p[1] == ":" else None
                if drv and mounted is not None:
                    if drv not in mounted:
                        out.add(int(s["id"]))            # 글자 부재 = 분리 (디스크 접근 0)
                else:
                    try:
                        if not _os.path.isdir(p):
                            out.add(int(s["id"]))         # UNC 등 폴백
                    except Exception:
                        pass
        except Exception:
            pass
        return out

    def items_pending_exif(self, limit: int = 150, types=None) -> list[dict]:
        """메타 아직 안 읽은 사진·영상·오디오 (exif_scanned=0). 최근 추가순 = 볼 가능성 높은 것부터.
        🔴 영상도 포함 (2026-06-05): ffprobe 로 촬영일(creation_time)·해상도·길이 추출.
        🔴 types= 지정 시 그 타입만 (사진 우선 패스 → 영상/오디오 패스 분리용, 2026-06-13).
        🔵 2026-06-19: 도달불가(분리) 드라이브 항목은 제외 — 재연결 시 자동 재개."""
        types = tuple(types) if types else ("photo", "video", "audio")
        ph = ",".join("?" * len(types))
        disc = self._disconnected_source_ids()
        dcl = ""
        dparams = ()
        if disc:
            dcl = f" AND COALESCE(source_id, -1) NOT IN ({','.join('?' * len(disc))})"
            dparams = tuple(disc)
        with self._conn() as c:
            rows = c.execute(
                f"SELECT id, path, type FROM items "
                f"WHERE type IN ({ph}) AND COALESCE(exif_scanned, 0) = 0{dcl} "
                f"ORDER BY added_at DESC, id DESC LIMIT ?",
                (*types, *dparams, int(limit)),
            ).fetchall()
            return [dict(r) for r in rows]

    def videos_for_transcode(self) -> list[dict]:
        """vcodec 판별된 영상 목록 (백그라운드 사전 변환용). 최근 추가순.
        비-h264 + 캐시 없는 것만 호출측에서 걸러 변환."""
        with self._conn() as c:
            rows = c.execute(
                "SELECT id, path, vcodec, duration FROM items "
                "WHERE type='video' AND vcodec IS NOT NULL AND COALESCE(is_hidden,0)=0 "
                "ORDER BY added_at DESC, id DESC"
            ).fetchall()
            return [dict(r) for r in rows]

    def count_pending_exif(self, types=None) -> int:
        types = tuple(types) if types else ("photo", "video", "audio")
        ph = ",".join("?" * len(types))
        disc = self._disconnected_source_ids()   # 🔵 분리 드라이브 제외 → C:\ 완료면 pending=0 → 종료
        dcl = ""
        dparams = ()
        if disc:
            dcl = f" AND COALESCE(source_id, -1) NOT IN ({','.join('?' * len(disc))})"
            dparams = tuple(disc)
        with self._conn() as c:
            row = c.execute(
                f"SELECT COUNT(*) AS n FROM items "
                f"WHERE type IN ({ph}) AND COALESCE(exif_scanned, 0) = 0{dcl}",
                (*types, *dparams),
            ).fetchone()
            return int(row["n"]) if row else 0

    def recent_added_types(self, within_seconds: int = 300) -> list:
        """🔵 2026-06-19 최근 within_seconds 내 _추가된_(added_at) 항목의 distinct type.
        전송 완료 후 '방금 받은 분류'로 이동 판단용 (added_at=최초 색인시각, rescan 시 불변)."""
        cutoff = int(time.time()) - int(within_seconds)
        with self._conn() as c:
            rows = c.execute(
                "SELECT DISTINCT type FROM items "
                "WHERE COALESCE(is_hidden, 0) = 0 AND COALESCE(added_at, 0) >= ?",
                (cutoff,),
            ).fetchall()
            return [r["type"] for r in rows if r["type"]]

    _REQUEUE_MAX_ATTEMPTS = 3   # 🔴 2026-06-18: 영구 실패 사진은 3회까지만 재시도 후 포기.

    def requeue_failed_image_scans(self) -> int:
        """🔴 2026-06-17: EXIF 가 _못 읽어_(width NULL) exif_scanned=1 로 굳은 _사진_ 을 재큐(=0).
        일시적 실패(OneDrive 미동기화·대용량 GIF 복사 중 스캔 등)가 영구 고착돼 움짤 배지·치수·썸네일이
        영영 안 붙던 버그(giphy.gif 사건). 부팅 시 1회 호출 → 백필이 다시 시도(이제 읽히면 성공).
        🔴 2026-06-18 _bound_: scan_attempts < 3 인 것만 재큐 + 재큐 시 카운터++. 영구 실패(손상·비이미지)
        사진을 _매 부팅 무한 재큐_ → backfill progress 폭주(18,750)·매 실행 반복하던 버그 차단.
        반환 = 재큐된 행 수."""
        disc = self._disconnected_source_ids()   # 🔵 분리 드라이브 항목은 재큐 안 함(재연결 시 자동)
        dcl = ""
        dparams = ()
        if disc:
            dcl = f" AND COALESCE(source_id, -1) NOT IN ({','.join('?' * len(disc))})"
            dparams = tuple(disc)
        with self._conn() as c:
            cur = c.execute(
                "UPDATE items SET exif_scanned = 0, scan_attempts = COALESCE(scan_attempts,0) + 1 "
                "WHERE type = 'photo' AND COALESCE(exif_scanned, 0) = 1 AND width IS NULL "
                f"AND COALESCE(scan_attempts, 0) < ?{dcl}",
                (self._REQUEUE_MAX_ATTEMPTS, *dparams),
            )
            return cur.rowcount if cur.rowcount is not None else 0

    def reset_failed_scans_for_drives(self, drive_letters) -> int:
        """🔵 2026-06-23: 드라이브 _재연결_ 시 그 드라이브 width-NULL 사진의 scan_attempts 를 0 으로 리셋.
        분리/불안정 중 EXIF 가 못 읽혀 3회캡(_REQUEUE_MAX_ATTEMPTS)에 걸려 _영구 동결_ 된 멀쩡한 JPG 를,
        재연결되면 _깨끗한 재시도 예산_ 으로 되살린다(분리가 broken-file 예산 까먹던 버그 fix).
        → 백필이 치수·EXIF 다시 추출 → 하이라이트 점수·justified 정렬·굽기 복구. 반환 = 리셋 행 수."""
        letters = {str(d).upper().rstrip(":") for d in (drive_letters or set()) if d}
        if not letters:
            return 0
        try:
            srcs = self.get_sources()
        except Exception:
            return 0
        sids = []
        for s in srcs:
            p = s.get("path") or ""
            drv = p[0].upper() if len(p) >= 2 and p[1] == ":" else None
            if drv and drv in letters:
                sids.append(s["id"])
        if not sids:
            return 0
        marks = ",".join("?" * len(sids))
        with self._conn() as c:
            cur = c.execute(
                f"UPDATE items SET exif_scanned = 0, scan_attempts = 0 "
                f"WHERE type = 'photo' AND width IS NULL AND source_id IN ({marks})",
                tuple(sids),
            )
            return cur.rowcount if cur.rowcount is not None else 0

    def set_exif(self, item_id: int, *, taken_at=None, gps_lat=None, gps_lon=None,
                 width=None, height=None, cam_make=None, cam_model=None, duration=None,
                 vcodec=None, fps=None, mtitle=None, martist=None, src_url=None,
                 utc_offset=None, gps_alt=None, gps_heading=None, gps_accuracy=None,
                 is_screenshot=None, is_live_photo=None, content_id=None, has_hdr=None,
                 faces_count=None, country=None, lens_model=None, is_slowmo=None,
                 is_animated=None) -> None:
        """메타 1회 처리 결과 캐시 (촬영일·GPS·해상도·촬영장비·영상길이). _값 있을 때만_ 갱신,
        exif_scanned=1 로 표시 → 재읽기 방지. 다음 실행부턴 DB 에서 바로.
        width/height = justified 그리드 가로/세로 구분 근거."""
        pk = _place_key(gps_lat, gps_lon)   # GPS 있으면 ~1km 격자 키(오프라인 장소 분류용)
        with self._conn() as c:
            c.execute("""
                UPDATE items SET
                    taken_at = COALESCE(?, taken_at),
                    gps_lat  = COALESCE(?, gps_lat),
                    gps_lon  = COALESCE(?, gps_lon),
                    place_key = COALESCE(?, place_key),
                    width    = COALESCE(?, width),
                    height   = COALESCE(?, height),
                    cam_make = COALESCE(?, cam_make),
                    cam_model = COALESCE(?, cam_model),
                    duration = COALESCE(?, duration),
                    vcodec   = COALESCE(?, vcodec),
                    fps      = COALESCE(?, fps),
                    mtitle   = COALESCE(?, mtitle),
                    martist  = COALESCE(?, martist),
                    src_url  = COALESCE(?, src_url),
                    utc_offset = COALESCE(?, utc_offset),
                    gps_alt  = COALESCE(?, gps_alt),
                    gps_heading = COALESCE(?, gps_heading),
                    gps_accuracy = COALESCE(?, gps_accuracy),
                    is_screenshot = COALESCE(?, is_screenshot),
                    is_live_photo = COALESCE(?, is_live_photo),
                    content_id = COALESCE(?, content_id),
                    has_hdr  = COALESCE(?, has_hdr),
                    faces_count = COALESCE(?, faces_count),
                    country  = COALESCE(?, country),
                    lens_model = COALESCE(?, lens_model),
                    is_slowmo = COALESCE(?, is_slowmo),
                    is_animated = COALESCE(?, is_animated),
                    exif_scanned = 1
                WHERE id=?
            """, (taken_at, gps_lat, gps_lon, pk, width, height, cam_make, cam_model,
                  duration, vcodec, fps, mtitle, martist, src_url,
                  utc_offset, gps_alt, gps_heading, gps_accuracy,
                  is_screenshot, is_live_photo, content_id, has_hdr,
                  faces_count, country, lens_model, is_slowmo, is_animated, item_id))

    def set_rotation(self, item_id: int, deg: int) -> None:
        """영상 사용자 회전 델타(0/90/180/270) 저장 — 재생 시 자동회전에 더해 적용."""
        with self._conn() as c:
            c.execute("UPDATE items SET rotation=? WHERE id=?",
                      (int(deg) % 360, item_id))

    # ── 아이템 조회 ──────────────────────────────────────────
    def get_item(self, item_id: int) -> Optional[dict]:
        """썸네일/원본 서빙용: item_id → path 등."""
        with self._conn() as c:
            row = c.execute("SELECT * FROM items WHERE id=?", (item_id,)).fetchone()
            return dict(row) if row else None

    def get_item_by_path(self, path: str) -> Optional[dict]:
        with self._conn() as c:
            row = c.execute("SELECT * FROM items WHERE path=?", (str(Path(path)),)).fetchone()
            return dict(row) if row else None

    def query_items(self, *, types: Optional[list] = None, source_id: Optional[int] = None,
                    favorite: bool = False, only_hidden: bool = False,
                    include_hidden: bool = False, order: str = "taken",
                    limit: int = 50, offset: int = 0, place_name: Optional[str] = None) -> list[dict]:
        """메인 격자 조회.
        types        : ['photo'] 또는 ['video','audio'] 등. None=전체 타입.
        source_id    : 특정 출처 박스만.
        favorite     : True → ⭐ 만.
        only_hidden  : True → 🗑 삭제함 뷰 (숨김만).
        include_hidden: True → 숨김 포함 (기본은 숨김 제외).
        order        : 'taken'(촬영/수정일) | 'added'(추가순, 🆕 최근).
        """
        where, params = [], {}
        if only_hidden:
            # 🔴 2026-06-12: 삭제함 뷰 = _최근 30일_ 숨김만. 30일 지난 건 행·파일 보존하되
            #   모든 뷰·로드에서 제외(영구 격리). 'dismiss'(즉시 격리영구화)도 hidden_at backdate 로 여기 걸러짐.
            where.append("is_hidden = 1 AND (hidden_at IS NULL OR hidden_at >= :hcut)")
            params["hcut"] = int(time.time()) - 86400 * 30
        elif not include_hidden:
            where.append("is_hidden = 0")
        if not only_hidden:
            where.append("COALESCE(is_live_video, 0) = 0")   # 🆕 라이브포토 .mov 모션 제외(정지컷만)
        if types:
            marks = ",".join(f":t{i}" for i in range(len(types)))
            where.append(f"type IN ({marks})")
            for i, t in enumerate(types):
                params[f"t{i}"] = t
        if source_id is not None:
            where.append("source_id = :sid")
            params["sid"] = source_id
        if favorite:
            where.append("is_favorite = 1")
        if place_name:
            where.append("place_key IN (SELECT place_key FROM places WHERE name = :placename)")
            params["placename"] = place_name

        wsql = (" WHERE " + " AND ".join(where)) if where else ""
        order_col = "added_at" if order == "added" else "COALESCE(taken_at, mtime)"
        params["lim"] = int(limit)
        params["off"] = int(offset)
        sql = (f"SELECT * FROM items{wsql} "
               f"ORDER BY {order_col} DESC, id DESC LIMIT :lim OFFSET :off")
        with self._conn() as c:
            rows = c.execute(sql, params).fetchall()
            return [dict(r) for r in rows]

    def source_type_counts(self, source_id: int) -> dict:
        """소스(폴더)의 _보이는_ 항목을 타입별로 — 내박스 폴더 카드용(사진/영상/음악/문서).
        doc+other → '문서'로 합산(사이드바 TYPE_GROUPS 규칙과 동일)."""
        out = {"photo": 0, "video": 0, "audio": 0, "doc": 0}
        try:
            with self._conn() as c:
                rows = c.execute(
                    "SELECT type, COUNT(*) cnt FROM items "
                    "WHERE source_id=? AND is_hidden=0 AND COALESCE(is_live_video,0)=0 "
                    "GROUP BY type", (source_id,)).fetchall()
            for r in rows:
                t, n = r["type"], int(r["cnt"])
                if t in ("doc", "other"):
                    out["doc"] += n
                elif t in out:
                    out[t] += n
        except Exception:
            pass
        return out

    def set_favorite_for_source(self, source_id: int, value: bool) -> int:
        """소스(폴더)의 _보이는_ 항목 전체를 즐겨찾기 ON/OFF — 내박스 ★ 버튼용. 반환=변경 행수."""
        with self._conn() as c:
            cur = c.execute(
                "UPDATE items SET is_favorite=? "
                "WHERE source_id=? AND is_hidden=0 AND COALESCE(is_live_video,0)=0",
                (1 if value else 0, source_id))
            return cur.rowcount if cur.rowcount is not None else 0

    def count_items(self, *, types: Optional[list] = None, source_id: Optional[int] = None,
                    favorite: bool = False, only_hidden: bool = False,
                    include_hidden: bool = False, place_name: Optional[str] = None) -> int:
        where, params = [], {}
        if only_hidden:
            where.append("is_hidden = 1 AND (hidden_at IS NULL OR hidden_at >= :hcut)")
            params["hcut"] = int(time.time()) - 86400 * 30
        elif not include_hidden:
            where.append("is_hidden = 0")
        if not only_hidden:
            where.append("COALESCE(is_live_video, 0) = 0")   # 🆕 라이브포토 .mov 모션 제외(정지컷만)
        if types:
            marks = ",".join(f":t{i}" for i in range(len(types)))
            where.append(f"type IN ({marks})")
            for i, t in enumerate(types):
                params[f"t{i}"] = t
        if source_id is not None:
            where.append("source_id = :sid")
            params["sid"] = source_id
        if favorite:
            where.append("is_favorite = 1")
        if place_name:
            where.append("place_key IN (SELECT place_key FROM places WHERE name = :placename)")
            params["placename"] = place_name
        wsql = (" WHERE " + " AND ".join(where)) if where else ""
        with self._conn() as c:
            return int(c.execute(f"SELECT COUNT(*) FROM items{wsql}", params).fetchone()[0])

    def query_skeleton(self, *, types: Optional[list] = None, source_id: Optional[int] = None,
                       favorite: bool = False, only_hidden: bool = False,
                       order: str = "taken", place_name: Optional[str] = None) -> list[dict]:
        """가상 타임라인용 초경량 _전체_ 목록 — id/type/width/height/날짜/duration 만.
        썸네일이 id 기반이라 path 불필요 → 1만 장도 수백 KB. 정렬은 query_items 와 동일."""
        where, params = [], {}
        if only_hidden:
            where.append("is_hidden = 1 AND (hidden_at IS NULL OR hidden_at >= :hcut)")
            params["hcut"] = int(time.time()) - 86400 * 30
        else:
            where.append("is_hidden = 0")
        if not only_hidden:
            where.append("COALESCE(is_live_video, 0) = 0")   # 🆕 라이브포토 .mov 모션 제외(정지컷만)
        if types:
            marks = ",".join(f":t{i}" for i in range(len(types)))
            where.append(f"type IN ({marks})")
            for i, t in enumerate(types):
                params[f"t{i}"] = t
        if source_id is not None:
            where.append("source_id = :sid")
            params["sid"] = source_id
        if favorite:
            where.append("is_favorite = 1")
        if place_name:
            where.append("place_key IN (SELECT place_key FROM places WHERE name = :placename)")
            params["placename"] = place_name
        wsql = (" WHERE " + " AND ".join(where)) if where else ""
        # 라벨/그룹용 날짜(t)는 현재 그리드와 동일하게: taken 모드=raw taken_at
        #   (없으면 NULL→'날짜 미상'), added 모드=added_at. 정렬은 taken 모드에서
        #   mtime 보정(coalesce)으로 — 라벨은 미상이어도 위치는 mtime 순(기존 동작 보존).
        if order == "added":
            label_col, sort_col = "added_at", "added_at"
        else:
            label_col, sort_col = "taken_at", "COALESCE(taken_at, mtime)"
        sql = (f"SELECT id, type, width, height, duration, vcodec, "
               f"is_favorite, place_key, src_url, source_id, is_animated, exif_scanned, {label_col} AS ts "
               f"FROM items{wsql} ORDER BY {sort_col} DESC, id DESC")
        with self._conn() as c:
            return [dict(r) for r in c.execute(sql, params).fetchall()]

    def item_id_type_for_source(self, source_id: int) -> list:
        """🔴 2026-06-16: 외장하드 분리 시 카운트 정직화용 — source 의 _보이는_ 항목 (id, type).
        skeleton 가시성과 동일 조건(is_hidden=0, 라이브포토 모션 제외)."""
        with self._conn() as c:
            rows = c.execute(
                "SELECT id, type FROM items WHERE source_id=? AND is_hidden=0 "
                "AND COALESCE(is_live_video,0)=0", (source_id,)).fetchall()
            return [(r["id"], r["type"]) for r in rows]

    def list_paths_for_source(self, source_id: int) -> dict:
        """스캔 diff 용: {path: mtime}. 인덱스엔 있는데 디스크에 없는 파일 = 삭제 감지."""
        with self._conn() as c:
            rows = c.execute("SELECT path, mtime FROM items WHERE source_id=?",
                             (source_id,)).fetchall()
            return {r["path"]: r["mtime"] for r in rows}

    # ── 플래그 / 정리 ────────────────────────────────────────
    def set_favorite(self, item_id: int, value: bool) -> None:
        with self._conn() as c:
            c.execute("UPDATE items SET is_favorite=? WHERE id=?",
                      (1 if value else 0, item_id))

    def set_hidden(self, item_id: int, value: bool) -> None:
        """🗑 박스에서 빼기 = 숨김(파일 불변). 되돌리기 = value False."""
        now = int(time.time())
        with self._conn() as c:
            if value:
                c.execute("UPDATE items SET is_hidden=1, hidden_at=? WHERE id=?", (now, item_id))
            else:
                c.execute("UPDATE items SET is_hidden=0, hidden_at=NULL WHERE id=?", (item_id,))

    def remove_items_by_paths(self, paths: Iterable[str]) -> int:
        """디스크에서 사라진 파일의 인덱스 행 제거 (원본은 이미 없음 — 우리가 안 지움)."""
        plist = [str(Path(p)) for p in paths]
        if not plist:
            return 0
        total = 0
        with self._conn() as c:
            c.execute("BEGIN")
            try:
                for i in range(0, len(plist), 500):
                    chunk = plist[i:i + 500]
                    marks = ",".join("?" * len(chunk))
                    cur = c.execute(f"DELETE FROM items WHERE path IN ({marks})", chunk)
                    total += cur.rowcount
                c.execute("COMMIT")
            except Exception:
                c.execute("ROLLBACK")
                raise
        return total

    def purge_hidden(self, older_than_days: int = 30) -> int:
        """삭제함 30일 경과분 = 인덱스 행만 제거 (원본 파일은 절대 안 건드림).
        🔴 2026-06-12: 호출 안 함(행 삭제 시 파일 잔존→재스캔 재등장). 격리는 hidden_at 30일 필터로.
        쿼리가 30일 지난 행을 이미 제외하므로 행 삭제 불필요. (참조용 보존)"""
        cutoff = int(time.time()) - 86400 * older_than_days
        with self._conn() as c:
            cur = c.execute(
                "DELETE FROM items WHERE is_hidden=1 AND hidden_at IS NOT NULL AND hidden_at < ?",
                (cutoff,))
            return cur.rowcount

    def dismiss_hidden(self, item_ids: list) -> int:
        """삭제함 '캐치박스에서만 숨기기' = _즉시_ 격리 영구화 (행·원본 파일 보존, 모든 뷰에서 제외).
        hidden_at 을 과거(1=1970)로 backdate → 30일 필터 밖 → 삭제함 뷰에도 안 뜨고 로드 안 됨.
        is_hidden=1 유지 → 재스캔에도 안 보임. 원본 절대 안 건드림."""
        n = 0
        with self._conn() as c:
            for raw in (item_ids or []):
                try:
                    iid = int(raw)
                except (TypeError, ValueError):
                    continue
                cur = c.execute("UPDATE items SET is_hidden=1, hidden_at=1 WHERE id=?", (iid,))
                n += cur.rowcount
        return n

    def paths_for_ids(self, item_ids: list) -> list:
        """ids → [{id, path}] (숨김 무관). 휴지통 이동용. (query_items_by_ids 는 숨김 제외라 부적합)"""
        ids = []
        for raw in (item_ids or []):
            try:
                ids.append(int(raw))
            except (TypeError, ValueError):
                continue
        if not ids:
            return []
        out = []
        with self._conn() as c:
            ph = ",".join("?" * len(ids))
            for r in c.execute(f"SELECT id, path FROM items WHERE id IN ({ph})", ids).fetchall():
                out.append({"id": r["id"], "path": r["path"]})
        return out

    # ── 통계 (홈/디버그) ─────────────────────────────────────
    def stats(self) -> dict:
        with self._conn() as c:
            total = c.execute("SELECT COUNT(*) FROM items WHERE is_hidden=0").fetchone()[0]
            by_type = {r["type"]: r["cnt"] for r in c.execute(
                "SELECT type, COUNT(*) cnt FROM items WHERE is_hidden=0 GROUP BY type").fetchall()}
            fav = c.execute("SELECT COUNT(*) FROM items WHERE is_favorite=1 AND is_hidden=0").fetchone()[0]
            hidden = c.execute("SELECT COUNT(*) FROM items WHERE is_hidden=1").fetchone()[0]
            sources = c.execute("SELECT COUNT(*) FROM sources").fetchone()[0]
            return {
                "total": total, "by_type": by_type,
                "favorites": fav, "hidden": hidden, "sources": sources,
            }

    def storage_stats(self) -> dict:
        """타입별 {count, bytes} (비숨김). 저장 공간 패널용. (2026-06-03)"""
        with self._conn() as c:
            rows = c.execute(
                "SELECT type, COUNT(*) cnt, COALESCE(SUM(size),0) bytes "
                "FROM items WHERE is_hidden=0 GROUP BY type"
            ).fetchall()
            return {r["type"]: {"count": r["cnt"], "bytes": int(r["bytes"] or 0)} for r in rows}


# ── 모듈 싱글톤 (앱 wiring 용) ───────────────────────────────
_instance: Optional[HubIndex] = None
_instance_lock = threading.Lock()


def get_hub_index(data_dir) -> HubIndex:
    """data_dir 기준 싱글톤. main.py 부팅 시 1회 호출 → 이후 어디서든 재사용."""
    global _instance
    with _instance_lock:
        if _instance is None:
            _instance = HubIndex(data_dir)
            logger.info("HubIndex ready at %s", _instance.db_path)
        return _instance
