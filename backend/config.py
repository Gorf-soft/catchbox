"""
CatchBox - Configuration Manager
JSON-based persistent settings with defaults.
"""

import json
import logging
from pathlib import Path
from typing import Any

logger = logging.getLogger("catchbox.config")

DEFAULT_CONFIG = {
    "mobile_transfer_enabled": True,
    "mobile_transfer_port": 8000,
    "notifications_enabled": True,    # v4.11.12 (2026-04-25): 마스터 방해금지(DND) 스위치.
                                      #   OFF 면 캐치박스의 모든 알림(엔진 업데이트, 트레이
                                      #   교육 토스트 등) 이 전부 억제된다. 트레이 메뉴와
                                      #   설정 페이지의 '알림' 토글이 이 값을 변경.
    "notify_sound": True,             # 알림 사운드 on/off (notifications_enabled=True 일 때만 의미)
    "notify_toast": True,             # 토스트 팝업 on/off (notifications_enabled=True 일 때만 의미)
    "autostart_enabled": False,       # 윈도우 시작 시 자동실행 (기본: OFF)
    # 2026-06-16: 설치 직후 허브를 비우지 않기 — 윈도우 기본 라이브러리(사진/동영상/음악/문서)를
    #   _첫 실행 1회_ 허브 소스로 자동 등록(참조만, 복사 X). 사용자가 지우면 재추가 안 함(1회성 플래그).
    "default_libraries_seeded": False,
    # 2026-06-16: 위치(장소) 기능 — GPS 좌표로 한글 지명 역지오코딩(장소 앨범·날짜헤더 지명·지도).
    #   🔴 사진 원본은 안 나감(서버리스). _좌표만_ 동의 하에 전송, place_key당 1회 캐시→오프라인 영속.
    #   OFF면 지오코딩·지도 일절 안 함. 약관 고지 + 사용자 옵트아웃.
    "location_enabled": True,
    "direct_share_enabled": True,     # V4: 직결형 공유(LAN 링크) 활성화
    # v4.11.4 (2026-04-23): 수동 외부 주소. 사용자가 직접 공유기 포트포워딩 설정했을 때
    #   "175.207.47.120:45343" 또는 "my.ddns.net:45343" 형태로 저장. 빈 문자열이면 UPnP 자동.
    #   이 값이 있으면 UPnP 실패해도 토큰 생성 허용 (실제 연결 여부는 사용자 책임).
    "direct_external_override": "",

    # 2026-05-17 (Proxy 모델 전환):
    #   catchbox-router Worker /api/register 사용 → PC 측에 Cloudflare 자격 일체 불필요.
    #   sync_enabled 만 유지 (PC 호스트가 KV 동기화를 명시적으로 OFF 할 케이스 대비).
    #   account_id / namespace_id / api_token 3 필드는 완전 제거 — 코드에서 더 이상 참조 X.
    "cloudflare_sync_enabled":   True,

    # Phase 6-U24 (2026-05-26): 받은 파일 저장 경로 _사용자 지정_ (외장하드 OK).
    #   빈 문자열 = 기본값 (~/Downloads/CatchBox) 사용. 경로 존재 검증 실패 (외장하드
    #   분리 등) 시 자동 fallback. save_path_chat 빈 문자열 = save_path_default 와 동일.
    "save_path_default":  "",   # 보내기 메뉴 (모바일 히어로 + 외부공유 게스트)
    "save_path_chat":     "",   # 채팅 첨부 (mobile.js handleUpload)
    # Phase 6-U27 (2026-05-26): 모바일이 선택한 _하위 1단계 폴더_ (절대경로).
    #   PC = base 결정 (save_path_default), 모바일 = album 결정. 실제 저장 = base/album.
    #   빈값 또는 base 직접 자식 아니면 album 무시 → base 직접 저장.
    "save_path_default_album":  "",

    # Phase 6-U93 (2026-05-27): LAN 보안 토큰 _전면 폐기_ (사용자 결정).
    #   사유: PC ON/OFF 환경 차이로 진단/디버깅 비용 폭증. 출시 후 안정화 시 재검토.
    #   - backend/lan_token.py 모듈은 _파일 보존_ (재활성 위해).
    #   - middleware_lan_only.py + lan_token.verify_websocket = 무조건 LAN 통과.
    #   - api_mobile.py QR URL = `?u=` 부착 안 함.
    #   - frontend/lan-token-bind.js = _script 로드 X_ (모바일 흔적 0).
    #   - tray-view 설정 옵션 = 제거.
}


class ConfigManager:
    """Thread-safe JSON config with auto-save."""

    def __init__(self, data_dir: Path):
        self._file = data_dir / "config.json"
        self._data: dict = {}
        self._load()

    def _load(self):
        if self._file.exists():
            try:
                self._data = json.loads(self._file.read_text(encoding="utf-8"))
            except (json.JSONDecodeError, OSError):
                self._data = {}
        # Merge defaults for any missing keys
        for k, v in DEFAULT_CONFIG.items():
            if k not in self._data:
                self._data[k] = v
        self._save()

    def _save(self):
        try:
            self._file.write_text(
                json.dumps(self._data, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
        except OSError as e:
            logger.warning(f"Config save failed: {e}")

    def get(self, key: str, default: Any = None) -> Any:
        return self._data.get(key, default)

    def set(self, key: str, value: Any):
        self._data[key] = value
        self._save()

    def get_all(self) -> dict:
        return dict(self._data)

    def update(self, data: dict):
        self._data.update(data)
        self._save()
