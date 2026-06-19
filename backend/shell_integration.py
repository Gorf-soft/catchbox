"""
캐치박스 — Windows 탐색기 우클릭 통합 (Phase 5, 2026-05-23).

탐색기에서 파일/폴더 우클릭 → "캐치박스로 공유" 메뉴 등록.
선택 시 Windows 가 `CatchBox.exe --share "%1"` 실행 → main.py 가 path 받아서
공유 모달 띄움.

레지스트리 위치 (모두 HKCU — 관리자 권한 불필요):
    HKCU\\Software\\Classes\\*\\shell\\CatchBoxShare                — 모든 파일 (Default = 메뉴 텍스트)
    HKCU\\Software\\Classes\\*\\shell\\CatchBoxShare\\command       — exe 명령
    HKCU\\Software\\Classes\\Directory\\shell\\CatchBoxShare        — 모든 폴더
    HKCU\\Software\\Classes\\Directory\\shell\\CatchBoxShare\\command
    HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Run\\CatchBox  — 자동시작 (옵트인)

Send Anywhere / Quick Share 패턴 그대로 — HKCU 만 사용해서 일반 사용자
권한으로 install/uninstall 가능. 시스템 전체 (HKLM) 는 안 건드림.

빌드 (.exe) vs 개발 (python main.py) 분기:
    빌드  → exe_command = '"C:\\Program Files\\CatchBox\\CatchBox.exe"'
    개발  → exe_command = 'python "C:\\...\\main.py"' (디버깅용)
"""
from __future__ import annotations

import logging
import os
import sys
from pathlib import Path
from typing import Optional
from typing import Optional

logger = logging.getLogger("catchbox.shell")

# 메뉴 텍스트 + 키 이름 — 사용자 결정 (2026-05-22)
MENU_LABEL = "캐치박스로 공유"
KEY_NAME = "CatchBoxShare"  # 레지스트리 sub-key 이름 (영문)
AUTOSTART_VALUE = "CatchBox"  # HKCU Run 값 이름

# Windows 아니면 모든 함수 no-op (개발 머신이 macOS/Linux 인 경우 대비)
_IS_WIN = (os.name == "nt")


def _exe_command(extra_args: str = "") -> str:
    """현재 프로세스를 다시 실행하는 명령 라인 구성.

    빌드 (.exe) 시: sys.executable = CatchBox.exe (windowed) → `"...exe" --share "%1"`
    개발 (python) 시: sys.executable = python.exe → _pythonw.exe_ 로 교체 → 콘솔 안 뜸.

    Phase 5-R6 (2026-05-23): 우클릭 호출 시 콘솔 깜빡임 → 바이러스 오인 우려.
    `python.exe` 대신 같은 디렉토리의 `pythonw.exe` (GUI 모드) 사용. 디버그 로그는
    개발자가 _python main.py_ 로 _첫 인스턴스 직접_ 띄울 때만 보이고, 우클릭으로
    호출되는 _IPC stub 인스턴스_ 는 콘솔 없이 즉시 종료 (mutex 실패 → IPC → exit).
    """
    exe = sys.executable
    if not exe:
        return ""
    # PyInstaller 등으로 frozen 된 경우 → exe 단독 호출 (이미 windowed)
    if getattr(sys, "frozen", False):
        cmd = f'"{exe}"'
    else:
        # 개발 환경 — python.exe → pythonw.exe 교체 (콘솔 안 뜸)
        import os as _os
        exe_dir = _os.path.dirname(exe)
        pythonw = _os.path.join(exe_dir, "pythonw.exe")
        if _os.path.isfile(pythonw):
            exe = pythonw
        main_py = Path(__file__).resolve().parent.parent / "main.py"
        cmd = f'"{exe}" "{main_py}"'
    if extra_args:
        cmd = f"{cmd} {extra_args}"
    return cmd


def _open_create_key(root, path):
    """HKCU 경로 sub-key 생성/열기. winreg 미설치 (= 비 Windows) 면 None 반환."""
    if not _IS_WIN:
        return None
    import winreg
    return winreg.CreateKeyEx(root, path, 0, winreg.KEY_WRITE)


def _delete_tree(root, path):
    """sub-key 와 하위 키를 모두 삭제. 부재 시 조용히 무시."""
    if not _IS_WIN:
        return
    import winreg
    try:
        # 하위 키 먼저 재귀 삭제
        with winreg.OpenKey(root, path, 0, winreg.KEY_ALL_ACCESS) as k:
            while True:
                try:
                    sub = winreg.EnumKey(k, 0)
                except OSError:
                    break
                _delete_tree(root, f"{path}\\{sub}")
        winreg.DeleteKey(root, path)
    except FileNotFoundError:
        pass
    except OSError as e:
        logger.debug(f"_delete_tree {path}: {e}")


def install_shell_menu() -> bool:
    """탐색기 우클릭 메뉴 등록 (HKCU only).

    파일 우클릭 + 폴더 우클릭 양쪽에 동일한 "캐치박스로 공유" 노출.
    아이콘은 _현재 exe 의 0번 리소스_ 를 참조 (PyInstaller 가 만든 .ico).
    """
    if not _IS_WIN:
        return False
    import winreg
    try:
        cmd = _exe_command('--share "%1"')
        if not cmd:
            logger.warning("[shell] exe command 구성 실패 — 메뉴 등록 skip")
            return False
        exe = sys.executable
        icon_spec = f'"{exe}",0'  # 첫 번째 아이콘 리소스

        # *(모든 파일) + Directory(모든 폴더) 양쪽 등록
        for base in (r"Software\Classes\*\shell", r"Software\Classes\Directory\shell"):
            key_path = f"{base}\\{KEY_NAME}"
            cmd_path = f"{key_path}\\command"
            with _open_create_key(winreg.HKEY_CURRENT_USER, key_path) as k:
                # (Default) = 메뉴 텍스트
                winreg.SetValueEx(k, None, 0, winreg.REG_SZ, MENU_LABEL)
                # Icon = exe 0번 리소스
                winreg.SetValueEx(k, "Icon", 0, winreg.REG_SZ, icon_spec)
            with _open_create_key(winreg.HKEY_CURRENT_USER, cmd_path) as k:
                winreg.SetValueEx(k, None, 0, winreg.REG_SZ, cmd)

        logger.info(f"[shell] 우클릭 메뉴 등록 완료 ({cmd})")
        return True
    except Exception as e:
        logger.exception(f"[shell] install_shell_menu 실패: {e}")
        return False


def uninstall_shell_menu() -> bool:
    """탐색기 우클릭 메뉴 제거. 멱등 — 이미 없어도 OK."""
    if not _IS_WIN:
        return False
    import winreg
    try:
        for base in (r"Software\Classes\*\shell", r"Software\Classes\Directory\shell"):
            _delete_tree(winreg.HKEY_CURRENT_USER, f"{base}\\{KEY_NAME}")
        logger.info("[shell] 우클릭 메뉴 제거 완료")
        return True
    except Exception as e:
        logger.exception(f"[shell] uninstall_shell_menu 실패: {e}")
        return False


def is_shell_menu_installed() -> bool:
    """우클릭 메뉴가 현재 등록되어 있는지 확인."""
    if not _IS_WIN:
        return False
    import winreg
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            f"Software\\Classes\\*\\shell\\{KEY_NAME}\\command",
        ):
            return True
    except FileNotFoundError:
        return False
    except OSError:
        return False


def _current_registered_command() -> Optional[str]:
    """현재 레지스트리에 등록된 command 문자열 (없으면 None).
    부팅 시 최신 _exe_command() 와 비교해서 다르면 재등록 필요."""
    if not _IS_WIN:
        return None
    import winreg
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            f"Software\\Classes\\*\\shell\\{KEY_NAME}\\command",
        ) as k:
            val, _ = winreg.QueryValueEx(k, None)
            return val
    except FileNotFoundError:
        return None
    except OSError:
        return None


# ---------------------------------------------------------------------------
# 파일 연결 (Open with) — 2026-06-18
#   "연결 프로그램" 목록에 캐치박스 추가. _기본값은 안 건드림_ (Windows 가 UserChoice 를
#   해시로 보호 + 무단 기본앱 변경 = 안티바이러스 평판 위험). 사용자가 "연결 프로그램 →
#   캐치박스" 선택 / 반디집식 SHOpenWithDialog 버튼으로 _직접_ 기본앱 지정.
#
#   레지스트리 (모두 HKCU):
#     Software\Classes\CatchBox.View                     — ProgID (Default=표시명)
#     Software\Classes\CatchBox.View\DefaultIcon         — exe,0
#     Software\Classes\CatchBox.View\shell\open\command  — "exe" --open "%1"
#     Software\Classes\.<ext>\OpenWithProgids\CatchBox.View  — 확장자별 "연결 프로그램" 등록
# ---------------------------------------------------------------------------
PROGID = "CatchBox.View"
PROGID_LABEL = "캐치박스"
APP_DISPLAY_NAME = "CatchBox"        # "연결 프로그램" 목록 표시명 (exe 'CatchBox.exe' 대신)
OPEN_MENU_LABEL = "캐치박스로 열기"   # 우클릭 컨텍스트 메뉴
OPEN_KEY_NAME = "CatchBoxOpen"       # 우클릭 메뉴 레지스트리 sub-key


# 🔵 2026-06-19 CatchBox 인앱 뷰어가 _없는_ 문서 확장자 — 연결프로그램에 등록 안 함.
#   등록하면 클릭 → 'OS 기본앱 위임'(os.startfile) 인데 CatchBox 가 그 ext 의 사실상 기본앱이면
#   _자기 자신을 다시 띄워 무한 루프_(pptx 무한로딩·깜박임 사건). OS 가 직접 열게 둠.
#   (인앱 뷰어 보유: 이미지/영상/음악/pdf/txt·md·csv·tsv/hwp·hwpx/docx/xls·xlsx)
NON_VIEWABLE_EXTS = {".doc", ".ppt", ".pptx", ".pptm", ".rtf", ".odt", ".ods", ".odp"}

# 🎨 2026-06-19 카테고리별 ProgID — 탐색기 "유형"명 + 색 아이콘으로 파일 종류 구별.
#   key: (ProgID, 유형 표시명, 아이콘 파일). 아이콘 = assets/filetype_icons (build 시 번들).
FILE_CATEGORIES = {
    "image": ("CatchBox.Image", "캐치박스 사진", "cbx_image.ico"),
    "video": ("CatchBox.Video", "캐치박스 영상", "cbx_video.ico"),
    "audio": ("CatchBox.Audio", "캐치박스 음악", "cbx_audio.ico"),
    "pdf":   ("CatchBox.Pdf",   "캐치박스 PDF",  "cbx_pdf.ico"),
    "hwp":   ("CatchBox.Hwp",   "캐치박스 한글", "cbx_hwp.ico"),
    "doc":   ("CatchBox.Doc",   "캐치박스 문서", "cbx_doc.ico"),
    "code":  ("CatchBox.Code",  "캐치박스 코드", "cbx_code.ico"),
}
# 코드/웹/설정 = '코드' 카테고리 (나머지 DOC_EXTS 는 '문서').
CODE_EXTS = {".html", ".htm", ".css", ".scss", ".less", ".vue", ".js", ".mjs", ".cjs",
             ".jsx", ".ts", ".tsx", ".json", ".xml", ".yml", ".yaml", ".toml", ".ini",
             ".conf", ".py", ".rb", ".go", ".rs", ".java", ".kt", ".c", ".h", ".cpp",
             ".cc", ".cs", ".php", ".swift", ".sh", ".ps1", ".bat", ".sql", ".lua", ".r", ".pl"}


def _icons_dir():
    """파일유형 아이콘 폴더 — frozen(빌드)=번들 위치, dev=프로젝트/assets/filetype_icons."""
    import os as _os
    from pathlib import Path
    if getattr(sys, "frozen", False):
        base = getattr(sys, "_MEIPASS", None) or _os.path.dirname(sys.executable)
        return Path(base) / "filetype_icons"
    return Path(__file__).resolve().parent.parent / "assets" / "filetype_icons"


def _ext_category(ext: str) -> str:
    """확장자 → 카테고리 키 (FILE_CATEGORIES)."""
    try:
        from backend.hub_scan import IMAGE_EXTS, VIDEO_EXTS, AUDIO_EXTS, DOC_EXTS
    except ImportError:
        from hub_scan import IMAGE_EXTS, VIDEO_EXTS, AUDIO_EXTS, DOC_EXTS  # type: ignore
    e = ext.lower()
    if e in IMAGE_EXTS: return "image"
    if e in VIDEO_EXTS: return "video"
    if e in AUDIO_EXTS: return "audio"
    if e == ".pdf": return "pdf"
    if e in (".hwp", ".hwpx"): return "hwp"
    if e in CODE_EXTS: return "code"
    return "doc"


def _assoc_exts() -> list:
    """연결할 확장자 = hub_scan 합집합 _−_ 인앱 뷰어 없는 것(NON_VIEWABLE_EXTS)."""
    try:
        from backend.hub_scan import IMAGE_EXTS, VIDEO_EXTS, AUDIO_EXTS, DOC_EXTS
    except ImportError:
        from hub_scan import IMAGE_EXTS, VIDEO_EXTS, AUDIO_EXTS, DOC_EXTS  # type: ignore
    return sorted((IMAGE_EXTS | VIDEO_EXTS | AUDIO_EXTS | DOC_EXTS) - NON_VIEWABLE_EXTS)


def register_file_associations() -> bool:
    """ProgID 등록 + 전 확장자 OpenWithProgids 등록. 멱등."""
    if not _IS_WIN:
        return False
    import winreg
    try:
        cmd = _exe_command('--open "%1"')
        if not cmd:
            logger.warning("[shell] exe command 구성 실패 — 파일연결 등록 skip")
            return False
        exe = sys.executable
        icon_spec = f'"{exe}",0'
        classes = r"Software\Classes"
        icons = _icons_dir()

        # 1) 카테고리별 ProgID — 유형명("캐치박스 사진" 등) + 색 아이콘으로 탐색기에서 구별.
        for _key, (progid, type_name, icon_file) in FILE_CATEGORIES.items():
            ppath = f"{classes}\\{progid}"
            icon_path = icons / icon_file
            cat_icon = f'"{icon_path}",0' if icon_path.exists() else icon_spec
            with _open_create_key(winreg.HKEY_CURRENT_USER, ppath) as k:
                winreg.SetValueEx(k, None, 0, winreg.REG_SZ, type_name)
                winreg.SetValueEx(k, "FriendlyTypeName", 0, winreg.REG_SZ, type_name)
                winreg.SetValueEx(k, "FriendlyAppName", 0, winreg.REG_SZ, APP_DISPLAY_NAME)
            with _open_create_key(winreg.HKEY_CURRENT_USER, f"{ppath}\\DefaultIcon") as k:
                winreg.SetValueEx(k, None, 0, winreg.REG_SZ, cat_icon)
            with _open_create_key(winreg.HKEY_CURRENT_USER, f"{ppath}\\shell\\open\\command") as k:
                winreg.SetValueEx(k, None, 0, winreg.REG_SZ, cmd)

        # 1b) 백-호환: 옛 단일 ProgID(CatchBox.View) command 유지 — 예전에 이걸로 기본앱 지정한
        #     파일이 계속 열리도록(open-with 목록엔 더 안 올림, 아래 2)에서 제거).
        legacy = f"{classes}\\{PROGID}"
        with _open_create_key(winreg.HKEY_CURRENT_USER, legacy) as k:
            winreg.SetValueEx(k, None, 0, winreg.REG_SZ, PROGID_LABEL)
            winreg.SetValueEx(k, "FriendlyAppName", 0, winreg.REG_SZ, APP_DISPLAY_NAME)
        with _open_create_key(winreg.HKEY_CURRENT_USER, f"{legacy}\\shell\\open\\command") as k:
            winreg.SetValueEx(k, None, 0, winreg.REG_SZ, cmd)

        # 1c) 🔵 "연결 프로그램" 목록 표시명 = "CatchBox" (exe 파일명 대신). frozen 일 때만.
        if getattr(sys, "frozen", False):
            import os as _os
            exe_base = _os.path.basename(exe)   # CatchBox.exe
            app_path = f"{classes}\\Applications\\{exe_base}"
            with _open_create_key(winreg.HKEY_CURRENT_USER, app_path) as k:
                winreg.SetValueEx(k, "FriendlyAppName", 0, winreg.REG_SZ, APP_DISPLAY_NAME)
            with _open_create_key(winreg.HKEY_CURRENT_USER, f"{app_path}\\DefaultIcon") as k:
                winreg.SetValueEx(k, None, 0, winreg.REG_SZ, icon_spec)
            with _open_create_key(winreg.HKEY_CURRENT_USER, f"{app_path}\\shell\\open\\command") as k:
                winreg.SetValueEx(k, None, 0, winreg.REG_SZ, cmd)

        # 2) 확장자별 OpenWithProgids → _카테고리 ProgID_ (+ 옛 CatchBox.View 중복 제거).
        n = 0
        for ext in _assoc_exts():
            cat_progid = FILE_CATEGORIES[_ext_category(ext)][0]
            owp = f"{classes}\\{ext}\\OpenWithProgids"
            with _open_create_key(winreg.HKEY_CURRENT_USER, owp) as k:
                winreg.SetValueEx(k, cat_progid, 0, winreg.REG_NONE, b"")
                try: winreg.DeleteValue(k, PROGID)   # 옛 단일 ProgID 제거(중복 'CatchBox' 노출 방지)
                except OSError: pass
            n += 1
        # 2b) 🔵 2026-06-19 이전 빌드가 등록했을 수 있는 _못 보는 확장자_(pptx 등)의 OpenWithProgids
        #     정리 — 무한 루프 fix. 매 부팅 register 시 실행되어 stale 항목 자가치유.
        cleaned = 0
        for ext in NON_VIEWABLE_EXTS:
            try:
                owp = f"{classes}\\{ext}\\OpenWithProgids"
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, owp, 0, winreg.KEY_SET_VALUE) as k:
                    winreg.DeleteValue(k, PROGID)
                cleaned += 1
            except FileNotFoundError:
                pass
            except OSError:
                pass
        logger.info(f"[shell] 파일연결 등록 완료 — {n}개 확장자, stale 정리 {cleaned}개 ({cmd})")
        return True
    except Exception as e:
        logger.exception(f"[shell] register_file_associations 실패: {e}")
        return False


def unregister_file_associations() -> bool:
    """파일연결 제거. 멱등 — OpenWithProgids 값 + ProgID 트리 삭제.
    🔴 사용자가 기본앱으로 지정한 UserChoice 는 우리가 안 건드림(Windows 보호)."""
    if not _IS_WIN:
        return False
    import winreg
    try:
        classes = r"Software\Classes"
        # 제거할 ProgID = 옛 단일 + 카테고리별 전부.
        all_progids = [PROGID] + [v[0] for v in FILE_CATEGORIES.values()]
        # _assoc_exts + NON_VIEWABLE(이전 빌드가 등록했을 pptx 등) 모두 정리 — uninstall 완전성.
        for ext in sorted(set(_assoc_exts()) | NON_VIEWABLE_EXTS):
            owp = f"{classes}\\{ext}\\OpenWithProgids"
            try:
                with winreg.OpenKey(winreg.HKEY_CURRENT_USER, owp, 0, winreg.KEY_ALL_ACCESS) as k:
                    for pid in all_progids:
                        try:
                            winreg.DeleteValue(k, pid)
                        except FileNotFoundError:
                            pass
            except FileNotFoundError:
                pass
        for pid in all_progids:
            _delete_tree(winreg.HKEY_CURRENT_USER, f"{classes}\\{pid}")
        logger.info("[shell] 파일연결 제거 완료")
        return True
    except Exception as e:
        logger.exception(f"[shell] unregister_file_associations 실패: {e}")
        return False


def is_file_assoc_installed() -> bool:
    """ProgID open command 가 등록돼 있는지."""
    if not _IS_WIN:
        return False
    import winreg
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            f"Software\\Classes\\{PROGID}\\shell\\open\\command",
        ):
            return True
    except (FileNotFoundError, OSError):
        return False


def _assoc_registered_command() -> Optional[str]:
    """ProgID 에 등록된 현재 command (없으면 None). 부팅 시 갱신 비교용."""
    if not _IS_WIN:
        return None
    import winreg
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER,
            f"Software\\Classes\\{PROGID}\\shell\\open\\command",
        ) as k:
            val, _ = winreg.QueryValueEx(k, None)
            return val
    except (FileNotFoundError, OSError):
        return None


def install_open_menu() -> bool:
    """우클릭 '캐치박스로 열기' 등록 (모든 _파일_, HKCU). 클릭 → CatchBox.exe --open "%1"."""
    if not _IS_WIN:
        return False
    import winreg
    try:
        cmd = _exe_command('--open "%1"')
        if not cmd:
            return False
        icon_spec = f'"{sys.executable}",0'
        key_path = f"Software\\Classes\\*\\shell\\{OPEN_KEY_NAME}"   # * = 모든 파일(폴더 제외)
        with _open_create_key(winreg.HKEY_CURRENT_USER, key_path) as k:
            winreg.SetValueEx(k, None, 0, winreg.REG_SZ, OPEN_MENU_LABEL)
            winreg.SetValueEx(k, "Icon", 0, winreg.REG_SZ, icon_spec)
            winreg.SetValueEx(k, "Position", 0, winreg.REG_SZ, "Top")   # 🔵 우클릭 메뉴 맨 위
        with _open_create_key(winreg.HKEY_CURRENT_USER, f"{key_path}\\command") as k:
            winreg.SetValueEx(k, None, 0, winreg.REG_SZ, cmd)
        logger.info(f"[shell] 우클릭 '캐치박스로 열기' 등록 ({cmd})")
        return True
    except Exception as e:
        logger.exception(f"[shell] install_open_menu 실패: {e}")
        return False


def uninstall_open_menu() -> bool:
    if not _IS_WIN:
        return False
    import winreg
    try:
        _delete_tree(winreg.HKEY_CURRENT_USER, f"Software\\Classes\\*\\shell\\{OPEN_KEY_NAME}")
        return True
    except Exception:
        return False


def register_all_file_integration() -> bool:
    """파일연결(OpenWithProgids) + 우클릭 '캐치박스로 열기' 일괄 등록. 첫 실행/인스톨러/--register-assoc."""
    ok1 = register_file_associations()
    ok2 = install_open_menu()
    return bool(ok1 or ok2)


def unregister_all_file_integration() -> bool:
    """파일연결 + 우클릭 메뉴 + Applications 표시명 일괄 제거. 언인스톨/--unregister-assoc."""
    ok1 = unregister_file_associations()
    uninstall_open_menu()
    try:
        import winreg, os as _os
        if getattr(sys, "frozen", False) and sys.executable:
            _delete_tree(winreg.HKEY_CURRENT_USER,
                         f"Software\\Classes\\Applications\\{_os.path.basename(sys.executable)}")
    except Exception:
        pass
    return bool(ok1)


def ensure_file_assoc_registered() -> None:
    """🔗 2026-06-19 Slice 2b: 앱 시작 시 — 파일연결 등록 + command 비교 후 갱신(멱등).
    옛 dev/build 경로(python vs exe)가 레지스트리에 남아도 부팅마다 현재 _exe_command 로 정정."""
    if not _IS_WIN:
        return
    try:
        # 🔵 2026-06-19: command 일치해도 _OpenWithProgids 가 사라진 경우_(외부 정리 등)를 복구하려고
        #   부팅마다 _무조건 register_(멱등·HKCU 73키 수ms). skip 최적화는 '연결 사라짐' 버그 유발 → 폐기.
        expected = _exe_command('--open "%1"')
        current = _assoc_registered_command()
        if current and current.strip() != (expected or "").strip():
            logger.info("[shell] 파일연결 command 변경 감지 — 재등록")
        register_all_file_integration()   # OpenWithProgids + 우클릭 '캐치박스로 열기' + 표시명
    except Exception:
        logger.exception("[shell] ensure_file_assoc_registered 실패")


def is_self_default(ext: str) -> bool:
    """이 확장자의 _사용자 기본앱_(UserChoice)이 CatchBox(우리 ProgID)인지.
    🔵 2026-06-19 True 면 os.startfile 이 _자기 자신_ 을 재실행 → 무한 루프(pptx 사건) →
    호출부가 os.startfile 대신 '연결 프로그램' 선택창(open_with_dialog)으로 우회해야 함."""
    if not _IS_WIN:
        return False
    import winreg
    if not ext.startswith("."):
        ext = "." + ext
    try:
        key = (r"Software\Microsoft\Windows\CurrentVersion\Explorer\FileExts"
               f"\\{ext.lower()}\\UserChoice")
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key) as k:
            pid, _ = winreg.QueryValueEx(k, "ProgId")
        return str(pid) == PROGID
    except OSError:
        return False


def open_with_dialog(path: str) -> bool:
    """반디집식 '기본 앱 선택' 창을 띄움 (Win32 SHOpenWithDialog).
    사용자가 목록에서 캐치박스 선택 + '항상/기본값 설정' → 본인이 _직접_ 기본앱 지정.
    🔴 우리가 강제로 기본앱을 바꾸지 않음(반감·안티바이러스 회피). 이 창은 _모달·블로킹_ →
    백엔드에서 별도 스레드로 호출할 것.
    """
    if not _IS_WIN:
        return False
    import ctypes
    from ctypes import wintypes
    OAIF_ALLOW_REGISTRATION = 0x00000001   # "항상" 체크 허용 (기본앱 지정 가능)
    OAIF_REGISTER_EXT = 0x00000002         # 선택 시 확장자 연결 등록

    class OPENASINFO(ctypes.Structure):
        _fields_ = [
            ("pcszFile", wintypes.LPCWSTR),
            ("pcszClass", wintypes.LPCWSTR),
            ("oaifInFlags", ctypes.c_int),
        ]

    try:
        info = OPENASINFO(path, None, OAIF_ALLOW_REGISTRATION | OAIF_REGISTER_EXT)
        shell32 = ctypes.windll.shell32
        shell32.SHOpenWithDialog.restype = ctypes.c_long  # HRESULT
        shell32.SHOpenWithDialog.argtypes = [wintypes.HWND, ctypes.POINTER(OPENASINFO)]
        hr = shell32.SHOpenWithDialog(None, ctypes.byref(info))
        # S_OK(0) = 선택함. 사용자 취소 = 0x800704C7 (ERROR_CANCELLED) → False.
        ok = (hr == 0)
        logger.info(f"[shell] open_with_dialog hr=0x{hr & 0xFFFFFFFF:08X} ({'선택' if ok else '취소/실패'}) path={path}")
        return ok
    except Exception as e:
        logger.exception(f"[shell] open_with_dialog 실패: {e}")
        return False


# ---------------------------------------------------------------------------
# 자동시작 토글 — HKCU\\...\\Run (관리자 권한 불필요)
# ---------------------------------------------------------------------------
_AUTOSTART_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"


def autostart_enable() -> bool:
    """Windows 시작 시 캐치박스 자동 실행 등록.

    `--tray` 모드로 시작 — 트레이에 상주만 하고 메인 창은 안 띄움.
    사용자가 트레이 아이콘 클릭하거나 우클릭 메뉴 사용할 때 깨어남.
    """
    if not _IS_WIN:
        return False
    import winreg
    try:
        cmd = _exe_command("--tray")
        if not cmd:
            return False
        with _open_create_key(winreg.HKEY_CURRENT_USER, _AUTOSTART_PATH) as k:
            winreg.SetValueEx(k, AUTOSTART_VALUE, 0, winreg.REG_SZ, cmd)
        logger.info(f"[shell] 자동시작 등록 ({cmd})")
        return True
    except Exception as e:
        logger.exception(f"[shell] autostart_enable 실패: {e}")
        return False


def autostart_disable() -> bool:
    """자동시작 등록 제거. 멱등."""
    if not _IS_WIN:
        return False
    import winreg
    try:
        with winreg.OpenKey(
            winreg.HKEY_CURRENT_USER, _AUTOSTART_PATH, 0, winreg.KEY_ALL_ACCESS
        ) as k:
            try:
                winreg.DeleteValue(k, AUTOSTART_VALUE)
            except FileNotFoundError:
                pass
        logger.info("[shell] 자동시작 등록 제거")
        return True
    except Exception as e:
        logger.exception(f"[shell] autostart_disable 실패: {e}")
        return False


def is_autostart_enabled() -> bool:
    """자동시작이 등록되어 있는지 확인."""
    if not _IS_WIN:
        return False
    import winreg
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, _AUTOSTART_PATH) as k:
            winreg.QueryValueEx(k, AUTOSTART_VALUE)
            return True
    except FileNotFoundError:
        return False
    except OSError:
        return False


# ---------------------------------------------------------------------------
# 부팅 시 자동 install (멱등 + command 갱신)
# ---------------------------------------------------------------------------
def ensure_installed_on_first_run() -> None:
    """앱 시작 시 호출 — 우클릭 메뉴 등록 + _command 비교 후 갱신_.

    Phase 5-R10 (2026-05-23): 옛 버전이 등록한 `python.exe` command 가
    레지스트리에 남아있어 우클릭 시 콘솔 N개 떴음. 부팅마다 현재 코드의
    _exe_command() 와 비교 → 다르면 재등록.

    Phase 5-R12 fix (2026-05-23): 진단을 위해 _항상 current/expected 로그_.

    자동시작은 _사용자 옵트인_ 이라 여기서 강제 등록 안 함 (설정 페이지 토글에서만).
    """
    if not _IS_WIN:
        return
    expected = _exe_command('--share "%1"')
    current = _current_registered_command()
    # 항상 현재 상태 로그 — cmd창 진단 시 사용자가 식별 가능
    logger.info(f"[shell] current cmd: {current or '(none)'}")
    logger.info(f"[shell] expected cmd: {expected or '(none)'}")
    if not current:
        if install_shell_menu():
            logger.info("[shell] 첫 실행 — 우클릭 메뉴 자동 등록")
        return
    if current.strip() != (expected or "").strip():
        logger.info("[shell] command 변경 감지 — 재등록")
        # uninstall 후 install (key tree 새로 작성 — 옛 Icon/Default 값 정리)
        try:
            uninstall_shell_menu()
        except Exception:
            pass
        install_shell_menu()
    else:
        logger.info("[shell] command 일치 — 재등록 skip")


# CLI 진입점 — 개발 중 수동 install/uninstall 테스트용:
#   python -m backend.shell_integration install
#   python -m backend.shell_integration uninstall
#   python -m backend.shell_integration status
if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if len(sys.argv) < 2:
        print("usage: shell_integration.py {install|uninstall|status|autostart-on|autostart-off"
              "|assoc-on|assoc-off|assoc-status|openwith <path>}")
        sys.exit(1)
    cmd = sys.argv[1]
    if cmd == "install":
        sys.exit(0 if install_shell_menu() else 1)
    elif cmd == "uninstall":
        sys.exit(0 if uninstall_shell_menu() else 1)
    elif cmd == "status":
        print(f"shell menu : {'installed' if is_shell_menu_installed() else 'not installed'}")
        print(f"autostart  : {'enabled' if is_autostart_enabled() else 'disabled'}")
        print(f"file assoc : {'installed' if is_file_assoc_installed() else 'not installed'}")
    elif cmd == "autostart-on":
        sys.exit(0 if autostart_enable() else 1)
    elif cmd == "autostart-off":
        sys.exit(0 if autostart_disable() else 1)
    elif cmd == "assoc-on":
        print(f"확장자 {len(_assoc_exts())}개 등록 시도...")
        sys.exit(0 if register_file_associations() else 1)
    elif cmd == "assoc-off":
        sys.exit(0 if unregister_file_associations() else 1)
    elif cmd == "assoc-status":
        print(f"file assoc : {'installed' if is_file_assoc_installed() else 'not installed'}")
        print(f"command    : {_assoc_registered_command() or '(none)'}")
        print(f"확장자 {len(_assoc_exts())}개: {', '.join(_assoc_exts())}")
    elif cmd == "openwith" and len(sys.argv) >= 3:
        sys.exit(0 if open_with_dialog(sys.argv[2]) else 1)
    else:
        print(f"unknown command: {cmd}")
        sys.exit(1)
