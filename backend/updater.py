"""
캐치박스 v1.0.0 — GitHub Release 기반 자동 업데이트 모듈
Gorf-soft/CatchBox 레포지토리의 최신 릴리즈를 감지하고,
Inno Setup 인스톨러를 백그라운드로 다운로드·실행하여 원클릭 업데이트를 수행한다.
"""

import logging
import os
import tempfile
import subprocess
from pathlib import Path

import requests

from fastapi import APIRouter

logger = logging.getLogger("catchbox.updater")

router = APIRouter()

CURRENT_VERSION = "v1.0.0"
GITHUB_API_URL = "https://api.github.com/repos/Gorf-soft/CatchBox/releases/latest"
REQUEST_TIMEOUT = 15


def _parse_version(tag: str) -> tuple:
    """'v1.2.3' → (1, 2, 3) 으로 변환. 비교 가능한 튜플 반환."""
    import re
    nums = re.findall(r"\d+", tag)
    return tuple(int(n) for n in nums) if nums else (0,)


# ---------------------------------------------------------------------------
# GET /api/check-update
# ---------------------------------------------------------------------------

@router.get("/check-update")
async def check_update():
    """
    GitHub 최신 릴리즈와 현재 버전을 비교한다.
    새 버전이 있으면 update_available=True + download_url(.exe) 반환.

    2026-05-15: 404 를 별도 처리.
      GitHub 의 /releases/latest 는 _draft 가 아닌 published release 가 하나도 없으면 404 를 돌려준다.
      이건 "릴리즈 정보 없음" 이지 진짜 에러가 아니므로, "최신 버전 사용 중" 으로 안내하고
      success=True 로 응답. 네트워크/타임아웃/repo 미존재 같은 진짜 실패만 error 로 표시.

    Phase 6-D8 (2026-05-24): 포괄 try/except 추가 — _어떤_ 예외도 200 + success:false
      반환. 이전엔 RequestException 외 예외 (예: SSL/connection pool 등) 가 _500_ 으로
      떨어져 DevTools console 노출. fastapi 가 500 raise 하면 사용자 입장 "버전 확인 실패"
      이지만 console 에 빨간 에러 → 안 좋은 인상.
    """
    return await _check_update_safe()


async def _check_update_safe():
    """check-update 의 모든 분기를 _포괄_ try/except 로 감쌈."""
    try:
        return _check_update_impl()
    except Exception as e:
        logger.exception("[check-update] uncaught exception → 200 + success:false")
        return {
            "success": False,
            "update_available": False,
            "current_version": CURRENT_VERSION,
            "error": f"버전 확인 실패: {type(e).__name__}",
        }


def _check_update_impl():
    try:
        resp = requests.get(
            GITHUB_API_URL,
            timeout=REQUEST_TIMEOUT,
            headers={"Accept": "application/vnd.github.v3+json"},
        )
    except requests.exceptions.RequestException as e:
        # 네트워크/타임아웃 — 진짜 실패
        logger.warning(f"GitHub release check network failed: {e}")
        return {
            "success": False,
            "update_available": False,
            "current_version": CURRENT_VERSION,
            "error": "인터넷 연결을 확인해 주세요.",
        }

    # 404: published release 없음 (출시 전 / draft 만 있는 상태) — 정상 케이스로 취급
    if resp.status_code == 404:
        logger.info("GitHub /releases/latest returned 404 — repo has no published release yet.")
        return {
            "success": True,
            "update_available": False,
            "current_version": CURRENT_VERSION,
            "latest_version": CURRENT_VERSION,
            "message": "현재 최신 버전을 사용 중이에요.",
        }

    # 403: rate limit (시간당 60회 unauthenticated) 또는 repo private — 친절한 메시지
    if resp.status_code == 403:
        logger.warning("GitHub API 403 — rate limit or auth required")
        return {
            "success": False,
            "update_available": False,
            "current_version": CURRENT_VERSION,
            "error": "GitHub API 호출 한도 초과 — 잠시 후 다시 시도해 주세요.",
        }

    # 그 외 비정상 응답
    if not resp.ok:
        logger.warning(f"GitHub release check HTTP {resp.status_code}")
        return {
            "success": False,
            "update_available": False,
            "current_version": CURRENT_VERSION,
            "error": f"업데이트 서버 응답 오류 (HTTP {resp.status_code})",
        }

    try:
        data = resp.json()
    except Exception as e:
        logger.warning(f"GitHub release JSON parse failed: {e}")
        return {
            "success": False,
            "update_available": False,
            "current_version": CURRENT_VERSION,
            "error": "응답 파싱 실패",
        }

    latest_tag = data.get("tag_name", "")
    if not latest_tag:
        return {"success": True, "update_available": False, "current_version": CURRENT_VERSION}

    # 버전 비교
    current_tuple = _parse_version(CURRENT_VERSION)
    latest_tuple = _parse_version(latest_tag)

    if latest_tuple <= current_tuple:
        return {
            "success": True,
            "update_available": False,
            "current_version": CURRENT_VERSION,
            "latest_version": latest_tag,
        }

    # .exe 인스톨러 asset 찾기
    download_url = ""
    for asset in data.get("assets", []):
        name = asset.get("name", "").lower()
        if name.endswith(".exe"):
            download_url = asset.get("browser_download_url", "")
            break

    if not download_url:
        return {
            "success": True,
            "update_available": True,
            "current_version": CURRENT_VERSION,
            "latest_version": latest_tag,
            "download_url": "",
            "error": "인스톨러 파일(.exe)을 찾을 수 없습니다.",
        }

    return {
        "success": True,
        "update_available": True,
        "current_version": CURRENT_VERSION,
        "latest_version": latest_tag,
        "download_url": download_url,
        "release_notes": data.get("body", ""),
    }


# ---------------------------------------------------------------------------
# POST /api/do-update
# ---------------------------------------------------------------------------

class _UpdateRequest:
    pass


from pydantic import BaseModel


class UpdateRequest(BaseModel):
    download_url: str


@router.post("/do-update")
async def do_update(req: UpdateRequest):
    """
    1. download_url에서 .exe 인스톨러를 임시 폴더로 다운로드
    2. 임시 .bat 파일로 인스톨러를 완전 독립 실행
       (bat이 2초 대기 후 인스톨러 실행 → 캐치박스 프로세스 트리와 무관)
    """
    download_url = req.download_url.strip()
    if not download_url:
        return {"success": False, "error": "download_url이 비어있습니다."}

    # 1. 임시 폴더에 인스톨러 다운로드
    try:
        logger.info(f"Downloading installer from: {download_url}")
        resp = requests.get(download_url, timeout=120, stream=True)
        resp.raise_for_status()

        filename = download_url.split("/")[-1]
        if not filename.lower().endswith(".exe"):
            filename = "CatchBox_Setup.exe"

        installer_path = Path(tempfile.gettempdir()) / filename

        with open(installer_path, "wb") as f:
            for chunk in resp.iter_content(chunk_size=8192):
                f.write(chunk)

        logger.info(f"Installer downloaded: {installer_path} ({installer_path.stat().st_size} bytes)")
    except Exception as e:
        logger.error(f"Installer download failed: {e}")
        return {"success": False, "error": f"다운로드 실패: {e}"}

    # 2. 임시 bat 파일 생성 → cmd /c start로 완전 독립 실행
    #    bat이 인스톨러를 실행하므로 캐치박스 프로세스 트리와 완전 분리됨.
    #    인스톨러가 알아서 기존 앱 종료 + 설치 + 재실행 처리.
    try:
        bat_path = Path(tempfile.gettempdir()) / "_catchbox_update.bat"
        bat_content = (
            '@echo off\r\n'
            f'start "" "{installer_path}"\r\n'
            f'del "%~f0"\r\n'
        )
        bat_path.write_text(bat_content, encoding="utf-8")

        logger.info(f"Launching update bat: {bat_path}")
        subprocess.Popen(
            ["cmd", "/c", str(bat_path)],
            creationflags=0x00000008 | 0x00000200,  # DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
            close_fds=True,
        )
    except Exception as e:
        logger.error(f"Installer launch failed: {e}")
        return {"success": False, "error": f"설치 실행 실패: {e}"}

    logger.info("Update bat launched — installer will handle everything.")
    return {"success": True, "message": "업데이트를 시작합니다."}
