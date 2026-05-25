"""
CatchBox v1.0 — PyInstaller 자동 빌드 스크립트
사용법: python build.py
"""

import shutil
import sys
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
# PyInstaller 옵션
# ---------------------------------------------------------------------------
def build():
    try:
        import PyInstaller.__main__
    except ImportError:
        print("❌ PyInstaller가 설치되어 있지 않습니다.")
        print("   pip install pyinstaller 로 설치 후 다시 시도하세요.")
        sys.exit(1)

    print("=" * 60)
    print("  CatchBox v1.0 — PyInstaller 빌드 시작")
    print("=" * 60)

    args = [
        str(ENTRY_POINT),
        "--noconfirm",
        "--onedir",
        "--windowed",
        "--name=CatchBox",
        f"--icon={ICON_PATH}",
        # 2026-05-17: CWD 무관하게 항상 catchbox-mvp/ 안에 출력.
        #   이전엔 PyInstaller 가 호출자 CWD 의 dist/ 로 떨어져서 후처리가 폴더를 못 찾고 실패.
        f"--distpath={ROOT_DIR / 'dist'}",
        f"--workpath={ROOT_DIR / 'build'}",
        f"--specpath={ROOT_DIR}",
        # 2026-05-17: ROOT_DIR 를 PyInstaller 모듈 검색 경로에 추가.
        #   api_v4*.py 5개 모듈이 backend/ 가 아닌 root 의 top-level 모듈이라 필요.
        f"--paths={ROOT_DIR}",
        # 프론트엔드 + 에셋 번들링
        f"--add-data={ROOT_DIR / 'frontend'};frontend",
        f"--add-data={ROOT_DIR / 'assets'};assets",
        # hidden imports — 런타임에 동적으로 import되는 모듈
        "--hidden-import=pystray",
        "--hidden-import=pystray._win32",
        "--hidden-import=PIL",
        "--hidden-import=PIL.Image",
        "--hidden-import=PIL.ImageDraw",
        "--hidden-import=winotify",
        # v4.11.8 — win11toast (on_click 콜백 토스트). native_notify.py 에서
        #   try/except ImportError 로 로드하므로 PyInstaller 가 못 잡을 수 있음 → 명시.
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
        "--hidden-import=mutagen",
        "--hidden-import=qrcode",
        "--hidden-import=psutil",
        # 2026-05-13: feedparser 제거 — channel_monitor.py 가 RSS 폴링에 쓰던 유일한 의존성.
        #   channel_monitor 폐기됐으므로 feedparser 도 번들에서 제외 → ~2MB 절감.
        "--hidden-import=requests",
        "--hidden-import=tkinter",
        # OG preview — curl_cffi (Cloudflare 우회) + metadata_parser (메인 파서)
        "--hidden-import=_cffi_backend",
        "--collect-all=curl_cffi",
        "--hidden-import=metadata_parser",
        # backend 패키지 — PyInstaller가 동적 import를 놓칠 수 있음
        "--hidden-import=backend",
        "--hidden-import=backend.api",
        "--hidden-import=backend.config",
        # 2026-05-17: root 의 v4 sub-router 모듈들 — api_v4.py 의 _include_optional 이
        #   __import__(name) 동적 호출이라 PyInstaller 가 정적 분석으로 못 잡음. 명시 필수.
        #   누락 시 /api/v4/box/folders, /api/v4/phone/status 등이 404 → 폴더/QR/추가 모두 깨짐.
        "--hidden-import=api_v4",
        "--hidden-import=api_v4_phone",
        "--hidden-import=api_v4_tube",
        "--hidden-import=api_v4_box",
        "--hidden-import=api_v4_tv",
        "--hidden-import=backend.tray",
        "--hidden-import=backend.notifier",
        "--hidden-import=backend.native_notify",
        "--hidden-import=backend.mobile_transfer",
        "--hidden-import=backend.utils",
        "--hidden-import=backend.updater",
        # ── 불필요 모듈 제외 (설치 용량 ~50MB 절감) ──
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
    ]

    print("\n📦 PyInstaller 실행 중...\n")
    PyInstaller.__main__.run(args)

    if not OUTPUT_DIR.exists():
        print("❌ 빌드 실패 — dist/CatchBox 폴더가 생성되지 않았습니다.")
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
            "tzdata",  # zoneinfo 모듈은 pydantic 필수이므로 유지
            "test", "tests", "lib2to3", "idlelib", "turtledemo",
        ]
        for name in _folder_targets:
            for match in internal_dir.glob(name):
                _rm(match)

        # ── 1b. Tcl/Tk 데이터 — 루트 .tcl 파일은 유지, 대용량 하위 폴더만 삭제 ──
        # _tcl_data/init.tcl 등은 tkinter 초기화(tk.Tk())에 필수
        _tcl_data = internal_dir / "_tcl_data"
        if _tcl_data.exists():
            for sub in ["tzdata", "msgs", "encoding", "http1.0", "opt0.4"]:
                _rm(_tcl_data / sub)
        _tk_data = internal_dir / "_tk_data"
        if _tk_data.exists():
            for sub in ["msgs", "images"]:
                _rm(_tk_data / sub)
        _rm(internal_dir / "tcl8")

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
        for name in ["_imagingtk", "_imagingcms", "_imagingmath", "_avif", "_webp"]:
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

    # ------------------------------------------------------------------
    # 빌드 후처리: 외부 파일 복사
    # ------------------------------------------------------------------
    print("\n📂 빌드 후처리 — 외부 파일 복사")

    # 2026-05-14 (FAST-SEEK v1.0): ffmpeg.exe 단일 바이너리 번들링 복원.
    #   영상 썸네일을 fast-seek (-ss 00:00:01 -i ... -vframes 1) 으로 ~50ms 안에 생성.
    #   ffprobe / ffplay 는 미사용 → 번들 제외 (~200MB 절감).
    #   결과 ffmpeg/bin/ffmpeg.exe ≈ 97MB.
    ffmpeg_src = ROOT_DIR / "ffmpeg"
    if ffmpeg_src.exists() and ffmpeg_src.is_dir():
        ffmpeg_dst = OUTPUT_DIR / "ffmpeg"
        if ffmpeg_dst.exists():
            shutil.rmtree(ffmpeg_dst)
        shutil.copytree(ffmpeg_src, ffmpeg_dst)
        print(f"   ✅ ffmpeg 폴더 복사 완료")
    else:
        print(f"   ⚠️  경고: ffmpeg 폴더가 루트에 없습니다. ffmpeg/bin/ffmpeg.exe 를 수동 배치하세요.")

    # 2026-05-17: Cloudflare 자격 자동 주입 블록 제거.
    #   Proxy Worker 모델 (catchbox-router /api/register) 으로 전환되어
    #   PC 클라이언트가 더 이상 Cloudflare API token 필요 없음.
    #   빌드된 앱이 _아무 자격 없이도_ Worker 통해 KV 등록 가능.

    # ------------------------------------------------------------------
    # 완료
    # ------------------------------------------------------------------
    print("\n" + "=" * 60)
    print("  🎉 빌드 완료!  배포 폴더:")
    print(f"     {OUTPUT_DIR}")
    print("=" * 60)


if __name__ == "__main__":
    build()
