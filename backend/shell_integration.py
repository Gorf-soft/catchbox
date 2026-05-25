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
        print("usage: shell_integration.py {install|uninstall|status|autostart-on|autostart-off}")
        sys.exit(1)
    cmd = sys.argv[1]
    if cmd == "install":
        sys.exit(0 if install_shell_menu() else 1)
    elif cmd == "uninstall":
        sys.exit(0 if uninstall_shell_menu() else 1)
    elif cmd == "status":
        print(f"shell menu : {'installed' if is_shell_menu_installed() else 'not installed'}")
        print(f"autostart  : {'enabled' if is_autostart_enabled() else 'disabled'}")
    elif cmd == "autostart-on":
        sys.exit(0 if autostart_enable() else 1)
    elif cmd == "autostart-off":
        sys.exit(0 if autostart_disable() else 1)
    else:
        print(f"unknown command: {cmd}")
        sys.exit(1)
