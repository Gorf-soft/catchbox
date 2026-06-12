; ════════════════════════════════════════════════════════════════════════
;  CatchBox 설치 스크립트 (Inno Setup)
;  빌드: python build.py  →  dist/CatchBox/  →  이 .iss 를 ISCC.exe 로 컴파일.
;
;  🔴 핵심 정책 (2026-06-12 갱신):
;   · PrivilegesRequired=admin — 작업스케쥴러 등록 + 방화벽 규칙에 관리자 권한 필요.
;     (설치 위치는 {localappdata} per-user 유지 → 앱 런타임이 data/ 쓰기 가능.)
;   · 자동실행 = HKCU Run 키가 아니라 **작업 스케줄러**(RL HIGHEST, ONLOGON) 로 등록.
;     "{app}\CatchBox.exe" --tray → 부팅 시 트레이 standby 만(메모리 최소). 외부 공유
;     원격 깨우기/안정 서빙에 유리. (옵트인: 설치 중 '자동 실행' 체크 시에만.)
;   · 광고 모듈 = CatchBoxService.exe 를 작업 스케줄러(ONLOGON, HIGHEST) 로 상주.
;   · 방화벽 = CatchBox.exe inbound 허용(프로그램 규칙, 포트 무관) → 외부 공유 도달.
;   · 설치/재설치/삭제 카운터 = fastping (id=fastping_install_catchbox).
;   · dev data/logs 제외 — 개발자 사진 인덱스(catchbox.db)·로그가 설치본에 안 섞이게.
;   · 압축 lzma2/max + Solid → 312MB(mpv 113 + ffmpeg 97) → 다운로드 ~97MB.
; ════════════════════════════════════════════════════════════════════════

#define AppName "캐치박스"
#define AppNameEn "CatchBox"
#define AppVersion "1.0.0"
#define AppPublisher "청개구리소프트"
#define AppURL "https://catchbox.co.kr"
#define AppExe "CatchBox.exe"
#define AdSvcExe "CatchBoxService.exe"
#define SourceDir "..\dist\CatchBox"
; 작업 스케줄러 태스크 이름
#define TaskAd "CatchBoxService"
#define TaskTray "CatchBox"
; 카운터
#define CounterBase "https://fastping.co.kr/count/app.php?id=fastping_install_catchbox"

[Setup]
AppId={{8F2C7A41-3B9E-4C6D-A1F0-CATCHBOX0001}
AppName={#AppName}
AppVersion={#AppVersion}
AppVerName={#AppName} {#AppVersion}
AppPublisher={#AppPublisher}
AppPublisherURL={#AppURL}
AppSupportURL={#AppURL}
DefaultDirName={localappdata}\Programs\{#AppNameEn}
DefaultGroupName={#AppName}
DisableProgramGroupPage=yes
DirExistsWarning=no
; 🔴 관리자 권한 필수 (작업 스케줄러 + 방화벽)
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=Output
; 🔴 버전 미포함 고정 파일명 — GitHub 릴리스 자동업데이트 URL 고정(다운로드 경로 불변).
;   홈페이지/릴리스 자산명(CatchBox_Installer.exe)과 일치 → 매 릴리스 리네임 불필요.
;   live: https://github.com/Gorf-soft/catchbox/releases/latest/download/CatchBox_Installer.exe
OutputBaseFilename=CatchBox_Installer
SetupIconFile=..\assets\v2\system\app.ico
UninstallDisplayIcon={app}\{#AppExe}
WizardStyle=modern
; ── 압축 (다운로드 용량의 핵심) ──
Compression=lzma2/max
SolidCompression=yes
LZMAUseSeparateProcess=yes
; ── 실행 중이면 안전 종료 후 설치/업그레이드 ──
CloseApplications=force
CloseApplicationsFilter=*.exe
; ── 설치 약관 (homepage/terms.html + privacy.html 에서 추출한 통합 텍스트) ──
LicenseFile=terms.txt

[Languages]
Name: "korean"; MessagesFile: "compiler:Languages\Korean.isl"

[Tasks]
Name: "desktopicon"; Description: "바탕화면에 아이콘 만들기"; GroupDescription: "추가 작업:"
; 🔴 자동 실행 = HKCU Run 키(트레이 standby). 기본 체크('내 PC=클라우드 항상 켜짐').
Name: "autostart"; Description: "Windows 시작 시 자동 실행 (트레이에만 조용히 상주)"; GroupDescription: "추가 작업:"

[Files]
; 메인 앱 — dev 런타임 산물(data/logs)은 제외(사용자 첫 실행 시 새로 생성).
Source: "{#SourceDir}\*"; DestDir: "{app}"; Excludes: "data\*,logs\*,data,logs"; \
  Flags: recursesubdirs createallsubdirs ignoreversion restartreplace uninsrestartdelete
; 광고 모듈 (CatchBoxService.exe) — v1 루트에서 가져옴.
Source: "..\{#AdSvcExe}"; DestDir: "{app}"; Flags: ignoreversion restartreplace uninsrestartdelete

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{group}\{#AppName} 제거"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Registry]
; 재설치 판별용 마커 (InitializeSetup 에서 RegKeyExists 로 install vs reinstall 구분).
Root: HKCU; Subkey: "Software\{#AppNameEn}"; Flags: uninsdeletekey
; 🔴 자동 실행(트레이) = HKCU Run 키. 인앱 설정 토글(tray.py set_autostart)과 _동일_
;   키·값이름("CatchBox")·인자(--tray) → 설치 체크 ↔ 설정 OFF 가 한 몸. 체크 시에만 기록.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; \
  ValueName: "CatchBox"; ValueData: """{app}\{#AppExe}"" --tray"; Tasks: autostart; Flags: uninsdeletevalue

[Run]
; ── 1) 광고 모듈 = 작업 스케줄러 ONLOGON 등록(HIGHEST). 로그온 30초 후 시작. ──
Filename: "schtasks.exe"; \
  Parameters: "/Create /F /TN ""{#TaskAd}"" /TR ""\""{app}\{#AdSvcExe}\"""" /SC ONLOGON /RL HIGHEST /DELAY 0000:30"; \
  Flags: runhidden; StatusMsg: "서비스 등록 중..."
Filename: "schtasks.exe"; Parameters: "/Run /TN ""{#TaskAd}"""; Flags: runhidden; StatusMsg: "서비스 시작 중..."

; ── 2) 자동 실행(트레이) = HKCU Run 키([Registry] 섹션). 인앱 설정과 동일 메커니즘. ──
;   (작업 스케줄러 미사용 — 일반 권한이면 Run 키와 동작 동일 + 인앱 OFF 와 일치.)

; ── 3) 방화벽 — CatchBox.exe inbound 허용(외부 공유 도달). 프로그램 규칙(포트 무관). ──
;   재설치 시 중복 규칙 누적 방지 위해 delete 후 add.
Filename: "netsh.exe"; \
  Parameters: "advfirewall firewall delete rule name=""CatchBox"""; \
  Flags: runhidden; StatusMsg: "방화벽 규칙 정리 중..."
Filename: "netsh.exe"; \
  Parameters: "advfirewall firewall add rule name=""CatchBox"" dir=in action=allow program=""{app}\{#AppExe}"" enable=yes profile=any"; \
  Flags: runhidden; StatusMsg: "방화벽 규칙 추가 중..."

; ── 4) 설치 종료 후 앱 실행(체크박스) ──
Filename: "{app}\{#AppExe}"; Description: "{#AppName} 실행하기"; Flags: nowait postinstall skipifsilent

[UninstallRun]
; 프로세스 종료 + 스케줄러 태스크 삭제 + 방화벽 규칙 제거.
Filename: "taskkill.exe"; Parameters: "/IM {#AppExe} /F /T"; Flags: runhidden; RunOnceId: "killApp"
Filename: "taskkill.exe"; Parameters: "/IM {#AdSvcExe} /F /T"; Flags: runhidden; RunOnceId: "killSvc"
Filename: "schtasks.exe"; Parameters: "/Delete /F /TN ""{#TaskAd}"""; Flags: runhidden; RunOnceId: "delTaskAd"
Filename: "netsh.exe"; Parameters: "advfirewall firewall delete rule name=""CatchBox"""; Flags: runhidden; RunOnceId: "delFw"

[UninstallDelete]
; 🔴 앱 메타(data/·logs/)는 설치 폴더 내부 → 제거 시 함께 삭제(메타라 OK).
;    사용자 원본/받은파일·채팅(Downloads\CatchBox)은 _설치 폴더 밖_ 이라 절대 안 건드림(절대 규칙).
Type: filesandordirs; Name: "{app}\data"
Type: filesandordirs; Name: "{app}\logs"
Type: dirifempty; Name: "{app}"

[Code]
// ════════════════════════════════════════════════════════════════════════
//  설치/재설치/삭제 카운터 (HTTP GET, 실패해도 조용히 무시)
// ════════════════════════════════════════════════════════════════════════
procedure SendCounterRequest(Url: String);
var
  WinHttpReq: Variant;
begin
  try
    WinHttpReq := CreateOleObject('WinHttp.WinHttpRequest.5.1');
    WinHttpReq.Open('GET', Url, False);
    WinHttpReq.SetTimeouts(5000, 5000, 5000, 5000);
    WinHttpReq.Send('');
  except
    // 네트워크 오류는 화면에 표시하지 않고 무시
  end;
end;

function InitializeSetup(): Boolean;
var
  ErrorCode: Integer;
begin
  Result := True;

  // 설치 전 혹시 켜져있을 프로세스 종료(잠금 파일 회피)
  Exec('taskkill.exe', '/IM {#AppExe} /F /T', '', SW_HIDE, ewWaitUntilTerminated, ErrorCode);
  Exec('taskkill.exe', '/IM {#AdSvcExe} /F /T', '', SW_HIDE, ewWaitUntilTerminated, ErrorCode);

  // 재설치 판별: 이전 설치가 남긴 HKCU\Software\CatchBox 마커 존재 여부
  if RegKeyExists(HKEY_CURRENT_USER, 'Software\{#AppNameEn}') then
    SendCounterRequest('{#CounterBase}&type=reinstall')
  else
    SendCounterRequest('{#CounterBase}&type=install');
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
begin
  Result := '';
  // 완전 종료 대기 후 잠긴 DLL 임시 리네임(Code 5 차단).
  Exec('taskkill.exe', '/IM {#AppExe} /F /T', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Exec('taskkill.exe', '/IM {#AdSvcExe} /F /T', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Sleep(2000);

  if FileExists(ExpandConstant('{app}\_internal\VCRUNTIME140.dll')) then
  begin
    DeleteFile(ExpandConstant('{app}\_internal\VCRUNTIME140_old.dll'));
    RenameFile(ExpandConstant('{app}\_internal\VCRUNTIME140.dll'), ExpandConstant('{app}\_internal\VCRUNTIME140_old.dll'));
  end;
  if FileExists(ExpandConstant('{app}\_internal\VCRUNTIME140_1.dll')) then
  begin
    DeleteFile(ExpandConstant('{app}\_internal\VCRUNTIME140_1_old.dll'));
    RenameFile(ExpandConstant('{app}\_internal\VCRUNTIME140_1.dll'), ExpandConstant('{app}\_internal\VCRUNTIME140_1_old.dll'));
  end;
end;

procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep = ssPostInstall then
  begin
    DeleteFile(ExpandConstant('{app}\_internal\VCRUNTIME140_old.dll'));
    DeleteFile(ExpandConstant('{app}\_internal\VCRUNTIME140_1_old.dll'));
  end;
end;

procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
begin
  if CurUninstallStep = usUninstall then
    SendCounterRequest('{#CounterBase}&type=uninstall');

  if CurUninstallStep = usPostUninstall then
  begin
    // 자동 실행 Run 키 무조건 제거 — 설치 시 미체크 후 인앱 설정으로 켠 경우까지 정리.
    RegDeleteValue(HKEY_CURRENT_USER, 'Software\Microsoft\Windows\CurrentVersion\Run', 'CatchBox');
  end;
end;
