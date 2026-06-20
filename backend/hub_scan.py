"""
backend/hub_scan.py — 폴더 스캔 -> 확장자 분류 -> hub_index 채우기.

LAZY 원칙 (2026-05-31): 디렉토리 워크 + os.stat 만. 파일을 열지 않는다.
   EXIF 정밀화 / 썸네일 / ffprobe = 여기서 전혀 안 함 (on-demand 로 나중에).
   -> 10만 개 폴더도 메타만 후딱 (격자는 mtime 순으로 즉시 뜸).

path-only: 원본 파일 절대 안 건드림 (스캔=읽기 메타만). 분류는 확장자 결정론.

함수:
  classify_ext(ext) -> 'photo'|'video'|'audio'|'doc'|'other'
  scan_source(index, source_id, root, progress_cb=None) -> dict   # 증분 스캔
  add_and_scan(index, path, label=None, progress_cb=None) -> dict  # 등록+스캔 래퍼
"""

from __future__ import annotations

import logging
import os
import time
from pathlib import Path
from typing import Callable, Optional

logger = logging.getLogger("catchbox.hub_scan")

# 확장자 -> 타입 (결정론적. "멍청하고 항상 맞는")
IMAGE_EXTS = {".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp",
              ".tiff", ".tif", ".heic", ".heif", ".avif",
              ".jfif", ".jpe", ".ico", ".svg"}                      # +2026-06-18 트렌디/크로미엄 네이티브
VIDEO_EXTS = {".mp4", ".mov", ".avi", ".mkv", ".webm", ".m4v", ".3gp",
              ".wmv", ".flv", ".mpg", ".mpeg", ".ts", ".vob", ".f4v",
              ".m2ts", ".mts", ".ogv", ".divx", ".asf", ".rm", ".rmvb"}   # +2026-06-18 캠코더/리얼미디어(libmpv)
AUDIO_EXTS = {".mp3", ".m4a", ".wav", ".flac", ".aac", ".ogg",
              ".opus", ".wma", ".aiff", ".alac",
              ".mka", ".mpga", ".mp2", ".ape", ".amr", ".3ga"}      # +2026-06-18 amr/3ga=통화녹음·삼성음성
DOC_EXTS = {".txt", ".pdf", ".doc", ".docx", ".hwp", ".hwpx", ".ppt", ".pptx",
            ".xls", ".xlsx", ".csv", ".tsv", ".md", ".markdown",    # +2026-06-18 tsv·markdown
            ".rtf", ".odt", ".ods", ".odp",
            ".srt", ".vtt", ".ass", ".log",
            # 🎨 2026-06-19 개발/웹 문서 — 인앱 색상강조 뷰어(highlight.js + 줄번호)로 봄.
            ".html", ".htm", ".css", ".scss", ".less", ".vue",
            ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx",
            ".json", ".xml", ".yml", ".yaml", ".toml", ".ini", ".conf",
            ".py", ".rb", ".go", ".rs", ".java", ".kt", ".c", ".h", ".cpp", ".cc",
            ".cs", ".php", ".swift", ".sh", ".ps1", ".bat", ".sql", ".lua", ".r", ".pl"}
# 그 외(.zip .rar .7z 등) = 'other' -> 사이드바에서 문서 메뉴에 흡수 (zip 인앱 뷰어는 Phase 2)

# 스캔에서 건너뛸 시스템 파일/폴더 (사용자 콘텐츠 아님)
_SKIP_FILES = {"thumbs.db", "desktop.ini", ".ds_store"}
_SKIP_DIRS = {"system volume information", "$recycle.bin", ".git",
              "node_modules", "__pycache__"}

# 🔴 스캔 정책일 뿐, _절대 파일을 지우지 않는다_ (인덱스에 안 넣을 뿐, 원본은 디스크 그대로).
#   문서 메뉴가 임시·캐시·잠금·빌드 정크로 도배되는 걸 막는 _보수적_ 제외 목록.
#   확실한 정크만 — 애매한 .exe/.html/.dat/.json 등은 그대로 인덱싱(기타 칩으로 감).
_JUNK_EXTS = frozenset({
    ".tmp", ".bak", ".old", ".log", ".swp", ".swo",
    ".crdownload", ".part", ".partial",                 # 다운로드 미완성
    ".db-journal", ".db-wal", ".db-shm",                # SQLite 부산물
    ".pyc", ".pyo",                                     # 파이썬 빌드 캐시
    ".aae",                                             # 아이폰 편집 사이드카(원본 아님)
})
# 정확 이름 정크 (소문자 비교). thumbs.db/desktop.ini/.ds_store 는 _SKIP_FILES 에서 이미 걸림.
_JUNK_NAMES = frozenset({"thumbs.db", "desktop.ini", ".ds_store"})


def _is_junk(name: str, ext: str) -> bool:
    """확실한 시스템 정크 = 인덱싱 제외 (파일 삭제 아님, 스캔 정책).
    ① 확장자 없음 = 사용자가 열 수 있는 문서가 아님(깃/빌드 산출물 다수) → 제외.
    ② 정크 확장자(.tmp/.bak/.log 등) / 오피스·잠금 임시(~$, ~ 시작) → 제외.
    ③ 정크 정확 이름(thumbs.db 등) → 제외.
    🔴 .exe/.html/.dat/.json/.xml 등 _애매한_ 건 제외 안 함(기타 칩 행).
    """
    nl = (name or "").lower()
    if nl in _JUNK_NAMES:
        return True
    if name.startswith("~$"):                            # 오피스 잠금/임시 파일(~$Doc.docx). 바레 '~' 는
        return True                                      #   정상 파일(~notes.txt)일 수 있어 제외 안 함.
    e = (ext or "").lower()
    if not e:                                            # 확장자 없음 = 문서 아님
        return True
    if e in _JUNK_EXTS:
        return True
    return False


def classify_ext(ext: str) -> str:
    e = (ext or "").lower()
    if e in IMAGE_EXTS:
        return "photo"
    if e in VIDEO_EXTS:
        return "video"
    if e in AUDIO_EXTS:
        return "audio"
    if e in DOC_EXTS:
        return "doc"
    return "other"


def _ts_is_video(path) -> bool:
    """🔵 2026-06-20 `.ts` 모호성 판별 — MPEG-TS 영상이면 첫 바이트가 sync 0x47, TypeScript 소스면 텍스트.
    개발자 폴더의 .ts(TypeScript)를 영상으로 오분류 → ffmpeg가 텍스트를 열려다 실패(96건 로그노이즈)
    하던 것 방지. 못 읽으면 보수적으로 영상 취급(기존 동작 유지)."""
    try:
        with open(path, "rb") as f:
            head = f.read(1)
        return len(head) == 1 and head[0] == 0x47
    except Exception:
        return True


def classify(ext: str, path=None) -> str:
    """확장자 분류 + `.ts` 만 내용 스니핑(MPEG-TS vs TypeScript). path 없으면 classify_ext 동작."""
    e = (ext or "").lower()
    if e == ".ts" and path is not None and not _ts_is_video(path):
        return "doc"   # TypeScript 소스 → 코드/문서 (영상 아님)
    return classify_ext(e)


def _iter_files(root: Path, skip_subtree: Optional[str] = None):
    """os.scandir 재귀 워크. 파일 entry 만 yield. 접근 불가 폴더는 조용히 skip.
    파일을 열지 않는다 (entry.stat 은 디렉토리 메타라 디스크 추가 read 거의 0).
    skip_subtree: 이 경로(및 하위) 는 스캔에서 제외 (예: 사용자가 Downloads 를 소스로
       추가했을 때 CatchBox 앱 폴더는 _기본 소스_ 가 관리하므로 이중 인덱싱 방지). 2026-06-02
    """
    skip_norm = None
    if skip_subtree:
        skip_norm = os.path.normcase(os.path.normpath(str(skip_subtree)))
    stack = [str(root)]
    while stack:
        d = stack.pop()
        try:
            it = os.scandir(d)
        except (PermissionError, FileNotFoundError, NotADirectoryError, OSError):
            continue
        with it:
            for entry in it:
                try:
                    name_lower = entry.name.lower()
                    # 🔴 2026-06-16: 숨김/임시(. 시작) 파일·폴더 전부 제외 — `.temp-*`(안드 카메라 미완성,
                    #   moov atom 없음 → ffmpeg 실패), `.trashed-*`/`.pending-*`(안드 휴지통), `.thumbnails`(정크) 등.
                    if entry.name.startswith("."):
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        if name_lower in _SKIP_DIRS:
                            continue
                        if skip_norm:
                            dp = os.path.normcase(os.path.normpath(entry.path))
                            if dp == skip_norm or dp.startswith(skip_norm + os.sep):
                                continue   # CatchBox 앱 폴더 등 제외 하위트리
                        stack.append(entry.path)
                    elif entry.is_file(follow_symlinks=False):
                        if name_lower in _SKIP_FILES:
                            continue
                        yield entry
                except OSError:
                    continue


def app_base_skip_for(root) -> Optional[str]:
    """user 소스 스캔 시 제외할 CatchBox 앱 폴더 경로. (root 가 앱폴더 _안_ =기본소스 자체면 None.)
    이유: 사용자가 Downloads 를 소스로 추가하면 Downloads/CatchBox/받은파일함·나와의채팅 이
       _기본 소스_ 와 겹쳐 같은 파일을 서로 뺏어감 → 앱 폴더를 user 스캔에서 제외해 분리. 2026-06-02"""
    try:
        from backend.mobile_transfer import _default_base
        app_base = os.path.normcase(os.path.normpath(str(_default_base())))
        r = os.path.normcase(os.path.normpath(str(root)))
        if r == app_base or r.startswith(app_base + os.sep):
            return None   # 기본소스 자체 = 정상 스캔 (제외 안 함)
        return app_base
    except Exception:
        return None


def scan_source(index, source_id: int, root, *,
                progress_cb: Optional[Callable[[int], None]] = None,
                skip_subtree: Optional[str] = None,
                batch_size: int = 2000) -> dict:
    """한 출처 폴더를 증분 스캔.
    - 새/변경 파일 -> upsert (메타만). 안 변한 파일도 upsert 하지만 hub_index 의
      ON CONFLICT 가 mtime 동일 시 날짜/치수/플래그를 보존하므로 무해.
    - 인덱스엔 있는데 디스크에서 사라진 파일 -> 인덱스 행만 제거 (원본은 이미 없음).
    progress_cb(누적개수) 는 batch 단위 호출 (UI 진행률용).
    반환: {scanned, removed, source_id}
    """
    root = Path(root)
    existing = index.list_paths_for_source(source_id)  # {path: mtime}
    seen = set()
    batch = []
    count = 0
    now = int(time.time())
    root_str = str(root)

    for entry in _iter_files(root, skip_subtree=skip_subtree):
        try:
            st = entry.stat()
        except OSError:
            continue
        ext = os.path.splitext(entry.name)[1].lower()
        if _is_junk(entry.name, ext):
            continue   # 시스템 정크 = 인덱싱 제외 (파일은 그대로, 정책일 뿐)
        p = str(Path(entry.path))
        seen.add(p)
        mtime = int(st.st_mtime)
        try:
            rel = os.path.relpath(p, root_str).replace("\\", "/")
        except ValueError:
            rel = entry.name
        batch.append({
            "source_id": source_id,
            "path": p,
            "rel": rel,
            "filename": entry.name,
            "ext": ext,
            "type": classify(ext, entry.path),   # .ts 는 내용 스니핑(TypeScript ≠ MPEG-TS)
            "size": int(st.st_size),
            "mtime": mtime,
            "taken_at": mtime,   # LAZY: mtime 우선, EXIF 정밀화는 나중에 on-demand
            "added_at": now,
        })
        count += 1
        if len(batch) >= batch_size:
            index.upsert_items_batch(batch)
            batch.clear()
            if progress_cb:
                try:
                    progress_cb(count)
                except Exception:
                    pass

    if batch:
        index.upsert_items_batch(batch)
        if progress_cb:
            try:
                progress_cb(count)
            except Exception:
                pass

    # 삭제 감지: 인덱스에 있었지만 이번 스캔에서 못 본 경로.
    #   🔴 안전 제거 (2026-06-05): walk 가 못 본 파일이라도 _실제로 디스크에 있으면 안 지움_.
    #   이유: _iter_files 가 일시적 접근불가/경합(전송 중 디스크 I/O)으로 디렉토리를 조용히 skip 하면
    #   seen 이 불완전 → 멀쩡한 파일을 대량 삭제 = "몇 개 지웠는데 전체 먹통 / 보이다 안 보이다" 버그.
    #   os.path.exists 로 후보를 _직접_ 재확인 → 진짜 사라진 것만 제거.
    # 🔴🔴 2026-06-16 데이터손실 fix: _외장하드/드라이브 통째 분리_ 시엔 prune 0.
    #   드라이브 빠지면 그 source 의 모든 경로가 os.path.exists=False → 옛 코드가 _전량 삭제_
    #   (8867→2384 사건). 오프라인 뷰어 철학: 드라이브 빠져도 항목 보존(캐시 썸네일로 계속 감상),
    #   다시 꽂으면 그대로. root 가 지금 도달 가능할 때만 진짜 삭제 감지를 한다.
    if not root.is_dir():
        removed = 0
        logger.info("scan_source #%s: root 도달불가 → prune 건너뜀(항목 보존) (%s)",
                    source_id, root_str)
    else:
        gone = [p for p in existing.keys() if p not in seen and not os.path.exists(p)]
        removed = index.remove_items_by_paths(gone) if gone else 0

    index.touch_source_scanned(source_id)
    logger.info("scan_source #%s: scanned=%d removed=%d (%s)",
                source_id, count, removed, root_str)
    return {"scanned": count, "removed": removed, "source_id": source_id}


def add_and_scan(index, path, label: Optional[str] = None,
                 progress_cb: Optional[Callable[[int], None]] = None) -> dict:
    """폴더 등록 + 즉시 스캔 (= "폴더 던지기" 의 백엔드 한 방).
    반환: scan_source 결과 + {label, path}.
    """
    root = Path(path)
    if not root.is_dir():
        raise NotADirectoryError(f"폴더가 아니거나 없음: {path}")
    source_id = index.add_source(str(root), label or root.name)
    result = scan_source(index, source_id, root,
                         skip_subtree=app_base_skip_for(root), progress_cb=progress_cb)
    result["label"] = label or root.name
    result["path"] = str(root)
    return result
