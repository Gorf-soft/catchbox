"""
CatchBox - Error Report Module

사용자 오류 신고 → GitHub Issues 자동 생성 엔드포인트.

분리 경위: 2026-04-17 리팩토링 2단계 (backend/api.py 6,600줄 → 모듈 분리)의 시범 추출.
의존성: 오직 stdlib + FastAPI + backend/api.py의 app_state. 독립 라우터.
"""

import asyncio
import json
import logging
import os
import urllib.error
import urllib.request

from fastapi import APIRouter, Request

logger = logging.getLogger("catchbox.api.errors")

router = APIRouter()


def _get_app_state(request: Request):
    return request.app.state.app_state


def _create_github_issue(repo: str, token: str, title: str, body: str, labels: list[str]) -> dict:
    """
    Synchronous GitHub Issues creation via urllib (stdlib).
    Designed to run in a thread executor so it doesn't block the event loop.
    """
    api_url = f"https://api.github.com/repos/{repo}/issues"
    payload = json.dumps({
        "title": title,
        "body": body,
        "labels": labels,
    }).encode("utf-8")

    req = urllib.request.Request(
        api_url,
        data=payload,
        headers={
            "Authorization": f"Bearer {token}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "Content-Type": "application/json",
            "User-Agent": "CatchBox/2.0",
        },
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            data = json.loads(resp.read().decode("utf-8", errors="replace"))
            return {"success": True, "issue_url": data.get("html_url", "")}
    except urllib.error.HTTPError as e:
        return {"success": False, "error": f"GitHub API 오류 ({e.code})"}
    except Exception:
        return {"success": False, "error": "신고 전송에 실패했습니다."}


@router.post("/error-report")
async def submit_error_report(request: Request):
    """사용자 오류 신고 → GitHub Issues 자동 생성."""
    try:
        body = await request.json()
    except Exception:
        return {"success": False, "error": "잘못된 요청입니다."}

    url = (body.get("url") or "").strip()
    error_msg = (body.get("error") or "").strip()
    category = (body.get("category") or "기타").strip()

    if not error_msg:
        return {"success": False, "error": "오류 내용을 입력해주세요."}

    # Resolve token: env var → config
    token = os.environ.get("CATCHBOX_GITHUB_TOKEN", "")
    if not token:
        state = _get_app_state(request)
        token = state.config.get("github_report_token", "")
    if not token:
        return {"success": False, "error": "오류 신고 기능이 설정되지 않았습니다. (GitHub 토큰 없음)"}

    # Resolve repo: env var → config
    repo = os.environ.get("CATCHBOX_GITHUB_REPO", "")
    if not repo:
        state = _get_app_state(request)
        repo = state.config.get("github_report_repo", "")
    if not repo:
        return {"success": False, "error": "오류 신고 기능이 설정되지 않았습니다. (저장소 미설정)"}

    title = f"[자동 신고] {category}: {error_msg[:60]}"
    issue_body = f"## 오류 신고 (자동 생성)\n\n"
    issue_body += f"**카테고리**: {category}\n"
    if url:
        issue_body += f"**URL**: `{url}`\n"
    issue_body += f"**오류 메시지**: {error_msg}\n"
    issue_body += f"\n---\n_CatchBox 자동 오류 신고 시스템_"

    loop = asyncio.get_event_loop()
    try:
        result = await loop.run_in_executor(
            None, _create_github_issue, repo, token, title, issue_body, ["bug-report-auto"]
        )
        if not result.get("success"):
            logger.warning(f"GitHub issue creation failed: {result.get('error')}")
        return result
    except Exception as e:
        logger.warning(f"Error report failed: {e}")
        return {"success": False, "error": "신고 전송에 실패했습니다."}
