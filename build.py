"""
CatchBox v1.0 — PyInstaller 자동 빌드 스크립트
사용법: python build.py

Phase 6-U42 (2026-05-26): 빌드 크래시 진단 강화 — 모든 출력을 _build.log_ 에도
  복제 저장. PyInstaller 가 segfault 등으로 cmd 닫혀도 build.log 로 _직전까지의
  단계_ 확인 가능. + 사전 검증 (add-data 파일 존재 여부) 으로 잘못된 인자 _빌드 시작 전_ 차단.
"""

import glob
import shutil
import sys
import sysconfig
import traceback
from pathlib import Path

# ---------------------------------------------------------------------------
# 경로 설정
# ---------------------------------------------------------------------------
ROOT_DIR = Path(__file__).resolve().parent
DIST_DIR = ROOT_DIR / "dist"
OUTPUT_DIR = DIST_DIR / "CatchBox"
ENTRY_POINT = ROOT_DIR / "main.py"
# 2026-05-12: v2 자산으로 교체. app.ico = Windows 실행 파일 아이콘 (.exe)
ICON_PATH = ROOT_DIR / "assets" / "v2" / "system" / "app.ico"


# ---------------------------------------------------------------------------
# HEIC/HEIF 네이티브 탐색 (2026-06-02)
#   main.py 가 `import pillow_heif` 로 아이폰 HEIC 썸네일 지원.
#   네이티브가 site-packages _루트_ 에 흩어져 있어(delvewheel 방식) PyInstaller
#   정적분석이 못 잡음 → 명시적으로 --add-binary. [[feedback_pyinstaller_pil_plugins]]
#     · _pillow_heif.cp310-win_amd64.pyd  (별도 top-level 확장 모듈)
#     · libheif-<hash>.dll                (해시명 네이티브 라이브러리)
# ---------------------------------------------------------------------------
def _find_heif_natives():
    """pillow-heif 네이티브(_pillow_heif*.pyd + libheif*.dll) 절대경로 목록."""
    bases = {sysconfig.get_paths().get("purelib"), sysconfig.get_paths().get("platlib")}
    found = []
    for base in bases:
        if not base:
            continue
        for pat in ("_pillow_heif*.pyd", "libheif*.dll"):
            found.extend(glob.glob(str(Path(base) / pat)))
    return sorted(set(found))

# ---------------------------------------------------------------------------
# PyInstaller 옵션
# ---------------------------------------------------------------------------
def build():
    # Phase 6-U42 (2026-05-26): tee stdout/stderr 로 _build.log_ 동시 저장.
    #   PyInstaller crash 시 cmd 창이 닫혀도 로그는 _남음_ → 사후 진단 가능.
    log_path = ROOT_DIR / "build.log"
    log_file = open(log_path, "w", encoding="utf-8")

    class _Tee:
        def __init__(self, *streams):
            self.streams = streams
        def write(self, s):
            for st in self.streams:
                try:
                    st.write(s)
                    st.flush()
                except Exception:
                    pass
        def flush(self):
            for st in self.streams:
                try: st.flush()
                except Exception: pass

    _orig_stdout, _orig_stderr = sys.stdout, sys.stderr
    sys.stdout = _Tee(_orig_stdout, log_file)
    sys.stderr = _Tee(_orig_stderr, log_file)

    print(f"📝 빌드 로그 저장 위치: {log_path}\n")

    try:
        import PyInstaller.__main__
    except ImportError:
        print("❌ PyInstaller가 설치되어 있지 않습니다.")
        print("   pip install pyinstaller 로 설치 후 다시 시도하세요.")
        sys.exit(1)

    print("=" * 60)
    print("  CatchBox v1.0 — PyInstaller 빌드 시작")
    print("=" * 60)

    # Phase 6-U42 (2026-05-26): add-data 파일 사전 검증 — 누락 시 빌드 시작 전 차단.
    #   PyInstaller 는 add-data 파일 없을 때 _경고만_ 내고 진행하다가 _런타임_ 에 깨짐.
    _add_data_files = [
        ROOT_DIR / "frontend",
        # Phase 6-U46 (2026-05-26): 통일 아이콘 셋 (트레이뷰 본체 SVG 에서 직접 렌더).
        ROOT_DIR / "assets" / "v2" / "system" / "tray.ico",
        ROOT_DIR / "assets" / "v2" / "system" / "app.ico",
        ROOT_DIR / "assets" / "v2" / "system" / "favicon.ico",
        ROOT_DIR / "assets" / "v2" / "logo" / "logo-symbol.png",
        ROOT_DIR / "assets" / "v2" / "logo" / "logo-primary-black.svg",
        ROOT_DIR / "assets" / "alert.wav",
        # 🔴 2026-06-11: '나에게 보내기' 우측 패널 3단계 안내 이미지 (chat-view.js).
        ROOT_DIR / "assets" / "chat-steps",
        # 🎨 2026-06-19: 파일유형 카테고리 아이콘 (.ico) — 탐색기 기본앱 구별 (shell_integration).
        ROOT_DIR / "assets" / "filetype_icons",
        # 📄 2026-06-19: 설정 '약관·개인정보' 팝업이 읽는 정식 문구 (설치파일과 동일 원본).
        ROOT_DIR / "installer" / "terms.txt",
        ROOT_DIR / "installer" / "privacy.txt",
        ICON_PATH,
        # 🔴 2026-06-02: 영상 썸네일/변환 — Phase D 라이브 기능 (ffmpeg.exe 필수).
        ROOT_DIR / "ffmpeg" / "bin" / "ffmpeg.exe",
        # 🔴 2026-06-11: 네이티브 영상 재생 (libmpv). 없으면 transcode 폴백으로 조용히 빠짐.
        ROOT_DIR / "mpv" / "libmpv-2.dll",
    ]
    _missing = [p for p in _add_data_files if not p.exists()]
    if _missing:
        print("❌ 필수 자산 누락 — 빌드 중단:")
        for p in _missing:
            print(f"   - {p}")
        sys.exit(1)
    print(f"✅ 자산 검증 완료 ({len(_add_data_files)}개 파일/폴더)")

    # 🔴 2026-06-02: HEIC(pillow-heif) 네이티브 사전 검증 — 없으면 _빌드는 되지만_
    #   아이폰 HEIC 썸네일이 런타임에 _조용히_ 404 (main.py try/except 가 삼킴).
    #   silent 실패가 더 위험 → 여기서 명시적으로 차단.
    _heif_natives = _find_heif_natives()
    if not _heif_natives:
        print("❌ pillow-heif 네이티브(_pillow_heif*.pyd / libheif*.dll) 미발견 — 빌드 중단.")
        print("   → pip install pillow-heif 확인. (아이폰 HEIC 썸네일에 필수)")
        sys.exit(1)
    print(f"✅ HEIC 네이티브 검증 완료 ({len(_heif_natives)}개):")
    for _n in _heif_natives:
        print(f"   + {Path(_n).name}")

    # Phase 6-U41 (2026-05-26): v1 가벼운 출시 빌드.
    #   사용자 요청:
    #     1. data/ 제외 — PyInstaller add-data 에 _애초에 없음_ 이라 자동 제외 ✓
    #     2. 이미지 = 트레이 아이콘 + 게스트 공유 페이지 필수 파일만 (옛 assets 200+ 폐기)
    #   추가: v4 sub-router 모듈 hidden-import 제거 (U33 에서 폐기), tkinter 제외
    #   🔴 2026-06-02 정정: ffmpeg = _번들함_ (아래 add-data). Phase D 영상 썸네일이
    #     검증된 라이브 기능 → _build_sprite(첫프레임 WebP) 가 ffmpeg.exe 필요.
    #     (옛 "ffmpeg 제외" 주석은 폐기. ffprobe.exe 도 번들 — 영상 메타 1순위 경로,
    #      없으면 `ffmpeg -i` stderr-parse 폴백.)
    #   🔴 2026-06-02 추가: HEIC(pillow-heif) hidden-import + 네이티브 add-binary.
    args = [
        str(ENTRY_POINT),
        "--noconfirm",
        "--onedir",
        "--windowed",
        "--name=CatchBox",
        f"--icon={ICON_PATH}",
        # 🔵 2026-06-19: exe FileDescription="CatchBox" → "연결 프로그램" 목록에 'CatchBox.exe' 대신 'CatchBox'.
        f"--version-file={ROOT_DIR / 'installer' / 'version_info.txt'}",
        f"--distpath={ROOT_DIR / 'dist'}",
        f"--workpath={ROOT_DIR / 'build'}",
        f"--specpath={ROOT_DIR}",
        f"--paths={ROOT_DIR}",
        # 프론트엔드 — 전체 번들 (HTML/JS/CSS 모두 필요)
        f"--add-data={ROOT_DIR / 'frontend'};frontend",
        # 자산 — _진짜 사용되는 파일만_ 화이트리스트 (옛 assets 폐기)
        # Phase 6-U46 (2026-05-26): 트레이뷰 본체 SVG (#38BDF8 단색) 에서 직접 렌더한
        #   통일 아이콘 셋. tray = pystray 트레이, app = pywebview/exe, favicon = OG/Pages.
        f"--add-data={ROOT_DIR / 'assets' / 'v2' / 'system' / 'tray.ico'};assets/v2/system",
        f"--add-data={ROOT_DIR / 'assets' / 'v2' / 'system' / 'app.ico'};assets/v2/system",
        f"--add-data={ROOT_DIR / 'assets' / 'v2' / 'system' / 'favicon.ico'};assets/v2/system",
        f"--add-data={ROOT_DIR / 'assets' / 'v2' / 'logo' / 'logo-symbol.png'};assets/v2/logo",
        # logo-symbol.svg 제거(2026-06-11): SVG는 코드에 인라인됨 → 파일 미사용.
        f"--add-data={ROOT_DIR / 'assets' / 'v2' / 'logo' / 'logo-primary-black.svg'};assets/v2/logo",
        f"--add-data={ROOT_DIR / 'assets' / 'alert.wav'};assets",
        # 🎨 2026-06-19: 파일유형 카테고리 아이콘 → 번들 루트 filetype_icons/ (shell_integration _icons_dir).
        f"--add-data={ROOT_DIR / 'assets' / 'filetype_icons'};filetype_icons",
        # 📄 2026-06-19: 약관/개인정보 원본 → 번들 루트 legal/ (api_main /main/legal 이 읽음).
        f"--add-data={ROOT_DIR / 'installer' / 'terms.txt'};legal",
        f"--add-data={ROOT_DIR / 'installer' / 'privacy.txt'};legal",
        # 🔴 2026-06-11: '나에게 보내기' 우측 패널 3단계 안내 이미지 (/assets/chat-steps/*).
        f"--add-data={ROOT_DIR / 'assets' / 'chat-steps'};assets/chat-steps",
        # Phase D v6 (2026-05-29): ffmpeg essentials — HEVC 자동 변환 + 영상 sprite/포스터.
        #   🔴 2026-06-11 다이어트: ffprobe.exe(97MB) _제외_ — 영상 메타는 (1)mpv probe_meta
        #   (exif_backfill, 회전보정까지) (2)`ffmpeg -i` stderr-parse 폴백으로 충분. ffprobe
        #   1순위 경로(_ffprobe_meta)는 None-safe라 미번들 시 자동 폴백. ffmpeg.exe만 번들.
        f"--add-data={ROOT_DIR / 'ffmpeg' / 'bin' / 'ffmpeg.exe'};ffmpeg/bin",
        # 🔴 2026-06-11: libmpv 번들 누락 버그 수정 — native_player 가 _internal/mpv/
        #   libmpv-2.dll 을 찾는데(frozen=_MEIPASS/mpv) 빌드에 안 담겨 _빌드 시 네이티브
        #   재생이 죽고 transcode 폴백_으로 빠지던 문제. (dev는 루트 mpv/ 찾아 정상이라 숨었음.)
        f"--add-data={ROOT_DIR / 'mpv'};mpv",
        # hidden imports — 런타임 동적 import
        "--hidden-import=pystray",
        "--hidden-import=pystray._win32",
        "--hidden-import=PIL",
        "--hidden-import=PIL.Image",
        "--hidden-import=PIL.ImageDraw",
        "--hidden-import=PIL.ImageOps",
        "--hidden-import=PIL.ImageFile",
        "--hidden-import=PIL.WebPImagePlugin",
        "--hidden-import=PIL.JpegImagePlugin",
        "--hidden-import=PIL.PngImagePlugin",
        "--hidden-import=PIL.GifImagePlugin",
        "--hidden-import=PIL.BmpImagePlugin",
        "--hidden-import=PIL.TiffImagePlugin",
        "--hidden-import=PIL._webp",
        # 🔴 2026-06-17 PIL 플러그인 .py 누락 방지(보험) — 진짜 GIF 버그는 아래 정리루프의 _imagingmath
        #   삭제였지만, 포맷별 플러그인이 _문자열_ 로 로드돼 정적분석에 안 잡히는 부류를 원천 차단.
        #   [[feedback_pyinstaller_pil_plugins]]
        "--collect-submodules=PIL",
        # HEIC/HEIF (아이폰 사진) — 네이티브 libheif 는 정적분석 안 잡힘.
        #   hidden-import + collect-all + 아래 _find_heif_natives() add-binary 3중 보강.
        "--hidden-import=pillow_heif",
        "--hidden-import=_pillow_heif",
        "--hidden-import=pillow_heif.HeifImagePlugin",
        "--collect-all=pillow_heif",
        "--hidden-import=winotify",
        "--hidden-import=win11toast",
        "--hidden-import=webview",
        "--hidden-import=clr_loader",
        "--hidden-import=pythonnet",
        "--hidden-import=uvicorn",
        "--hidden-import=uvicorn.logging",
        "--hidden-import=uvicorn.loops",
        "--hidden-import=uvicorn.loops.auto",
        "--hidden-import=uvicorn.protocols",
        "--hidden-import=uvicorn.protocols.http",
        "--hidden-import=uvicorn.protocols.http.auto",
        "--hidden-import=uvicorn.protocols.websockets",
        "--hidden-import=uvicorn.protocols.websockets.auto",
        "--hidden-import=uvicorn.lifespan",
        "--hidden-import=uvicorn.lifespan.on",
        "--hidden-import=websockets",
        "--hidden-import=qrcode",
        "--hidden-import=psutil",
        "--hidden-import=requests",
        # OG preview — curl_cffi (Cloudflare 우회) + metadata_parser
        "--hidden-import=_cffi_backend",
        "--collect-all=curl_cffi",
        "--hidden-import=metadata_parser",
        # backend 패키지
        "--hidden-import=backend",
        "--hidden-import=backend.api",
        "--hidden-import=backend.config",
        "--hidden-import=backend.tray",
        "--hidden-import=backend.notifier",
        "--hidden-import=backend.native_notify",
        "--hidden-import=backend.mobile_transfer",
        "--hidden-import=backend.utils",
        "--hidden-import=backend.updater",
        # ── 불필요 모듈 제외 (설치 용량 절감) ──
        "--exclude-module=numpy",
        "--exclude-module=scipy",
        "--exclude-module=pandas",
        "--exclude-module=matplotlib",
        "--exclude-module=cryptography",
        # cffi는 제외 금지 — pywebview → pythonnet → clr_loader → cffi 필수 의존
        "--exclude-module=h2",
        "--exclude-module=hpack",
        "--exclude-module=hyperframe",
        "--exclude-module=tornado",
        "--exclude-module=watchfiles",
        "--exclude-module=setuptools",
        "--exclude-module=wheel",
        "--exclude-module=pkg_resources",
        "--exclude-module=pip",
        "--exclude-module=distutils",
        "--exclude-module=ensurepip",
        "--exclude-module=venv",
        "--exclude-module=unittest",
        "--exclude-module=test",
        "--exclude-module=tests",
        "--exclude-module=pytest",
        "--exclude-module=lib2to3",
        "--exclude-module=idlelib",
        "--exclude-module=turtledemo",
        "--exclude-module=turtle",
        "--exclude-module=pydoc",
        "--exclude-module=doctest",
        # tzdata만 제외 — zoneinfo 모듈 자체는 pydantic/fastapi 필수 의존
        "--exclude-module=tzdata",
        # 구문 하이라이팅 — 수백 개 언어 파서 포함, 앱 미사용
        "--exclude-module=pygments",
        # Phase 6-U41 (2026-05-26): tkinter 제외 — backend/tray.py 의 floating icon
        #   fallback 에만 import (try/except 보호). 제거로 ~25MB + 인스톨러 시간 단축.
        "--exclude-module=tkinter",
        "--exclude-module=_tkinter",
        "--exclude-module=Tkinter",
        # 추가: mutagen (음악 메타데이터), feedparser (RSS) — MVP 정체성과 무관
        "--exclude-module=mutagen",
        "--exclude-module=feedparser",
    ]

    # 🔴 2026-06-02: HEIC 네이티브를 _번들 루트_ 에 명시 첨부 (collect-all 이 놓치는
    #   site-packages 루트의 _pillow_heif*.pyd / libheif*.dll). dst="." = _internal 루트.
    for _native in _heif_natives:
        args.append(f"--add-binary={_native};.")
    print(f"📎 HEIC 네이티브 {len(_heif_natives)}개 add-binary 첨부")

    print("\n📦 PyInstaller 실행 중...\n")
    try:
        PyInstaller.__main__.run(args)
    except SystemExit as e:
        # PyInstaller 가 정상 종료 SystemExit(0) 또는 에러 시 SystemExit(N).
        if e.code not in (None, 0):
            print(f"\n❌ PyInstaller SystemExit code={e.code}")
            print(f"   상세는 {log_path} 의 마지막 부분 + build/CatchBox/warn-CatchBox.txt 확인")
            sys.exit(e.code)
    except Exception as e:
        print(f"\n❌ PyInstaller 예외 발생: {type(e).__name__}: {e}")
        traceback.print_exc()
        print(f"\n   상세 traceback 은 {log_path} 확인")
        sys.exit(1)

    if not OUTPUT_DIR.exists():
        print("❌ 빌드 실패 — dist/CatchBox 폴더가 생성되지 않았습니다.")
        print(f"   상세는 {log_path} + build/CatchBox/warn-CatchBox.txt 확인")
        sys.exit(1)

    print("\n✅ PyInstaller 빌드 완료")

    # ------------------------------------------------------------------
    # 빌드 후처리: _internal 불필요 파일/폴더 정리
    # ------------------------------------------------------------------
    print("\n🧹 불필요 파일 정리 중...")
    internal_dir = OUTPUT_DIR / "_internal"
    cleaned_mb = 0
    cleaned_files = 0

    def _rm(p: Path):
        """파일/폴더 삭제 후 절감 크기 반환. 잠금 파일은 건너뜀."""
        nonlocal cleaned_mb, cleaned_files
        try:
            if not p.exists():
                return
            if p.is_dir():
                files = list(p.rglob("*"))
                size = sum(f.stat().st_size for f in files if f.is_file())
                count = sum(1 for f in files if f.is_file())
                shutil.rmtree(p, ignore_errors=True)
            else:
                size = p.stat().st_size
                count = 1
                p.unlink(missing_ok=True)
            cleaned_mb += size / (1024 * 1024)
            cleaned_files += count
            print(f"   🗑️  {p.name} ({size / (1024*1024):.1f} MB, {count}개 파일)")
        except PermissionError:
            print(f"   ⚠️  건너뜀 (잠금): {p.name}")
        except Exception as e:
            print(f"   ⚠️  건너뜀: {p.name} ({e})")

    if internal_dir.exists():
        # ── 1. 통째로 삭제할 폴더 ──
        _folder_targets = [
            # 미사용 패키지 (exclude로 빠졌어도 잔여물 정리)
            "numpy", "numpy.libs", "numpy._core", "numpy.core",
            "tornado", "watchfiles", "pygments",
            "setuptools", "wheel",
            "tzdata",
            "test", "tests", "lib2to3", "idlelib", "turtledemo",
            # Phase 6-U41 (2026-05-26): tkinter 완전 제거 — 인스톨러 시간 단축
            "_tcl_data", "_tk_data", "tcl", "tk", "tcl8", "tcl8.6",
            "Tkinter", "_tkinter",
            "mutagen", "feedparser",
        ]
        for name in _folder_targets:
            for match in internal_dir.glob(name):
                _rm(match)

        # Phase 6-U41: Tcl/Tk DLL 직접 제거 (tkinter 폐기로 불필요)
        for pat in ["tcl86t.dll", "tk86t.dll", "_tkinter.pyd", "tcl*.dll", "tk*.dll"]:
            for match in internal_dir.glob(pat):
                _rm(match)

        # ── 2. .dist-info 메타데이터 폴더 (런타임 불필요) ──
        # curl_cffi는 dist-info 내 METADATA를 런타임에 참조할 수 있으므로 보존
        _KEEP_DIST_INFO = {"curl_cffi"}
        for d in list(internal_dir.glob("*.dist-info")):
            if any(d.name.lower().startswith(k) for k in _KEEP_DIST_INFO):
                print(f"   ✅ 보존: {d.name}")
                continue
            _rm(d)

        # ── 3. 불필요 아키텍처/플랫폼 파일 ──
        # 주의: webview runtimes (win-arm64, win-x86)는 삭제 금지
        #   pywebview가 폴더 존재 여부를 체크하므로 삭제하면 FileNotFoundError 발생
        # clr_loader x86만 안전하게 제거
        _rm(internal_dir / "clr_loader" / "ffi" / "dlls" / "x86")

        # ── 4. PIL 불필요 플러그인 ──
        # ⚠ _webp 절대 삭제 금지: 썸네일 _generate_image_thumb 가 WebP 로 저장 (Phase 5.5b).
        # _avif 도 사용자 사진이 .avif 면 디코딩 필요 — 보수적으로 유지.
        # 🔴 2026-06-17 _imagingmath 삭제 _금지_(GIF 100% 실패 진범, 자가진단 로그로 확정):
        #   GifImagePlugin → ImageMath → _imagingmath(네이티브). 이걸 지우면 GifImagePlugin import 가
        #   ImportError → preinit() 이 GIF 를 _조용히_ 건너뜀 → 모든 GIF 디코드 불가(움짤 배지·썸네일·hover).
        #   _imagingtk(Tk 이미지브릿지=미사용)·_imagingcms(ImageCms 변환=미사용)는 계속 삭제 OK.
        for name in ["_imagingtk", "_imagingcms"]:
            for f in internal_dir.glob(f"PIL/{name}*"):
                _rm(f)

        # ── 5. Tcl/Tk 런타임 DLL (tkinter 폴더 선택만 사용, 렌더링 불필요) ──
        # tkinter는 filedialog만 사용 → tcl/tk DLL은 필요하지만 데이터는 불필요
        # (DLL은 유지, 데이터만 위에서 삭제됨)

        # ── 6. api-ms-win DLL 유지 — 삭제 시 PermissionError + 호환성 문제 ──
        # Windows CRT/Core DLL은 파일 잠금이 걸리고, 일부 환경에서 필요하므로 유지

        # ── 7. 기타 잔여 파일 ──
        for f in internal_dir.glob("*openblas*"):
            _rm(f)
        for f in internal_dir.rglob("*_multiarray_tests*"):
            _rm(f)
        # certifi py.typed 마커
        for f in internal_dir.rglob("py.typed"):
            _rm(f)

    print(f"\n   ✅ 정리 완료: {cleaned_files}개 파일 삭제, {cleaned_mb:.1f} MB 절감")

    # 🔴 2026-06-02 정정: ffmpeg 은 _번들함_ (위 add-data). Phase D 영상 썸네일/HEVC
    #   변환이 라이브 기능이라 ffmpeg.exe 필요. (옛 "ffmpeg 번들링 폐기" 주석 폐기 —
    #   당시엔 영상 썸네일 미구현이었음.) catchbox.py 의 _find_bundled_binary 가
    #   번들 ffmpeg/bin 우선 검색, 없으면 시스템 PATH 폴백.

    # ------------------------------------------------------------------
    # 완료
    # ------------------------------------------------------------------
    print("\n" + "=" * 60)
    print("  🎉 빌드 완료!  배포 폴더:")
    print(f"     {OUTPUT_DIR}")
    print("=" * 60)


if __name__ == "__main__":
    # Phase 6-U42 (2026-05-26): top-level try/except — _크래시도 build.log 에 남김_.
    try:
        build()
    except SystemExit:
        raise
    except BaseException as _e:
        try:
            log = ROOT_DIR / "build.log"
            with open(log, "a", encoding="utf-8") as _lf:
                _lf.write(f"\n\n❌ TOP-LEVEL CRASH: {type(_e).__name__}: {_e}\n")
                traceback.print_exc(file=_lf)
            print(f"\n❌ 빌드 크래시 — {type(_e).__name__}: {_e}")
            print(f"   상세는 {log} 확인")
        except Exception:
            pass
        sys.exit(1)
