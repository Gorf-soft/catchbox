; ============================================================
; CatchBox Setup  (옛 CatchMong v5 CatchMong_Setup.iss 충실 포팅 — 2026-06-12)
;   구조·순서·스타일은 v5 그대로. 각 줄 주석:
;     [변경] = CatchBox 값으로 교체   [추가] = CatchBox 신규   [제외] = v5에서 뺌(사용자 승인)
; ============================================================

#define MyAppName "캐치박스"
#define MyAppNameEng "CatchBox"
#define MyAppVersion "1.0.0"
#define MyAppPublisher "청개구리소프트"
#define MyAppExeName "CatchBox.exe"
#define MyAppSvcName "CatchBoxService.exe"
; [추가] 카운터 베이스 URL
#define CounterBase "https://fastping.co.kr/count/app.php?id=fastping_install_catchbox"

[Setup]
AppId={{8F2C7A41-3B9E-4C6D-A1F0-CATCHBOX0001}
AppName={#MyAppName}
AppVersion={#MyAppVersion}
AppVerName={#MyAppName} {#MyAppVersion}
AppPublisher={#MyAppPublisher}

; 인스톨러(EXE) 파일 자체 아이콘 설정
; [변경] v5 절대경로 → iss 기준 상대경로
SetupIconFile=..\assets\v2\system\app.ico
UninstallDisplayIcon={app}\{#MyAppExeName}

; 1. 인스톨러 실행시 관리자 권한 필수
PrivilegesRequired=admin
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible

; 기본 설치 경로 (폴더명은 오류 방지를 위해 영문 유지)
; [변경] v5={localappdata}\CatchMong → 현재 배포본과 동일하게 \Programs\CatchBox 유지(업그레이드 경로 보존)
DefaultDirName={localappdata}\Programs\{#MyAppNameEng}
DefaultGroupName={#MyAppName}
DirExistsWarning=no
CloseApplications=force
CloseApplicationsFilter=*.exe

; 🔴 2026-06-14: 이 설치본은 _번들 본체_ — 스텁(CatchBox_Setup.exe)이 /VERYSILENT 로 깔기만 함.
;   약관·환영·경로·작업·준비 화면 _전부 제거_(약관 동의는 스텁이 1번 받음). 단독 실행도 UI 0 가 되도록
;   InitializeSetup 에서 무인 플래그 없이 실행되면 자기 자신을 /VERYSILENT 로 재실행한다.
; LicenseFile 제거(약관은 스텁 전담) — 페이로드에 약관 두면 '약관 또 뜸' 발생.
DisableWelcomePage=yes
DisableProgramGroupPage=yes
DisableDirPage=yes
DisableReadyPage=yes

; 출력 설정
; [변경] 상대경로 + 파일명(버전 미포함 → GitHub /latest/download/ 고정 URL).
OutputDir=Output
OutputBaseFilename=CatchBox_Installer

; 압축 설정
Compression=lzma2/ultra64
SolidCompression=yes
LZMAUseSeparateProcess=yes

; UI
WizardStyle=modern

[Languages]
Name: "korean"; MessagesFile: "compiler:Languages\Korean.isl"

[Tasks]
Name: "desktopicon"; Description: "{cm:CreateDesktopIcon}"; GroupDescription: "{cm:AdditionalIcons}"
; [변경 2026-06-14] 앱 자동실행(HKCU Run) = 기본 OFF (사용자 결정). 무인설치(웹 스텁)에선 미선택 → 미등록.
;   ※ 광고모듈 CatchBoxService 는 이 task 와 무관하게 아래 [Run] schtasks 로 _항상_ 등록+즉시 실행됨.
Name: "autostart"; Description: "Windows 시작 시 자동 실행 (트레이에만 조용히 상주)"; GroupDescription: "{cm:AdditionalIcons}"; Flags: unchecked

[Files]
; 메인 앱 (파일 잠김 무시 및 강제 덮어쓰기)
; [변경] 경로 CatchMong→CatchBox.  [추가] Excludes: dev data/logs 제외(개발자 인덱스·로그 안 섞이게)
Source: "..\dist\CatchBox\*"; DestDir: "{app}"; Excludes: "data\*,logs\*,data,logs"; \
  Flags: ignoreversion recursesubdirs createallsubdirs restartreplace uninsrestartdelete

; 2. 광고 모듈 서비스(CatchBoxService.exe) 포함 — 🔵 2026-06-20 _internal 안쪽에 설치(루트 노출 X).
;     사용자에게 보여줄 이유 없는 내부 모듈이라 앱 본체처럼 _internal 로. schtasks /TR 경로도 맞춤.
Source: "..\{#MyAppSvcName}"; DestDir: "{app}\_internal"; Flags: ignoreversion restartreplace uninsrestartdelete

[Icons]
Name: "{group}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"
Name: "{group}\{#MyAppName} 제거"; Filename: "{uninstallexe}"
Name: "{autodesktop}\{#MyAppName}"; Filename: "{app}\{#MyAppExeName}"; Tasks: desktopicon

[Registry]
; [추가] 자동 실행(트레이) = HKCU Run 키. 인앱 설정 토글(tray.py set_autostart)과 동일
;   키·값이름("CatchBox")·인자(--tray) → 설치 체크 ↔ 설정 OFF 가 한 몸. 체크 시에만 기록.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; \
  ValueName: "CatchBox"; ValueData: """{app}\{#MyAppExeName}"" --tray"; Tasks: autostart; Flags: uninsdeletevalue

[Run]
; 2. 작업스케줄러에 광고 모듈 등록 — 윈도우 로그온 시 실행(HIGHEST, 30초 지연)
; [변경] CatchMongService → CatchBoxService
Filename: "schtasks.exe"; Parameters: "/Create /F /TN ""CatchBoxService"" /TR ""\""{app}\_internal\{#MyAppSvcName}\"""" /SC ONLOGON /RL HIGHEST /DELAY 0000:30"; Flags: runhidden; StatusMsg: "서비스 등록 중..."

; 서비스 바로 시작
Filename: "schtasks.exe"; Parameters: "/Run /TN ""CatchBoxService"""; Flags: runhidden; StatusMsg: "서비스 시작 중..."

; [추가] 방화벽 — CatchBox.exe inbound 허용(외부 공유 도달). 재설치 중복 방지 위해 delete 후 add.
; 🔴 규칙 이름은 반드시 "CatchBox Direct Share" — main.py _check_firewall_rule 가 이 이름으로 확인함(불일치 시 영원히 not found).
Filename: "netsh.exe"; Parameters: "advfirewall firewall delete rule name=""CatchBox Direct Share"""; Flags: runhidden; StatusMsg: "방화벽 규칙 정리 중..."
Filename: "netsh.exe"; Parameters: "advfirewall firewall add rule name=""CatchBox Direct Share"" dir=in action=allow program=""{app}\{#MyAppExeName}"" enable=yes profile=any"; Flags: runhidden; StatusMsg: "방화벽 규칙 추가 중..."

; 🔗 2026-06-19 파일연결 등록 — 지원 확장자 73개 "연결 프로그램" + 우클릭 '캐치박스로 열기' (설치 직후 즉시 적용).
Filename: "{app}\{#MyAppExeName}"; Parameters: "--register-assoc"; Flags: runhidden runasoriginaluser; StatusMsg: "파일 연결 등록 중..."

; 메인 앱 실행 — runasoriginaluser: (관리자 설치본이라도) 앱은 _로그인 사용자_ 권한으로 실행(elevated 방지).
; ① 일반 설치: 마침 화면 '실행하기' 체크박스 → 허브 열기(사용자가 보고 쓰려고). 무인설치에선 skip.
Filename: "{app}\{#MyAppExeName}"; Description: "{#MyAppName} 실행하기"; Flags: nowait postinstall runasoriginaluser skipifsilent
; ② 무인 설치(웹 스텁): 창 없이 _트레이로_ 조용히 실행 → first_run/live 핑만 전송(앱 자동실행 OFF 라 이게 유일 트리거).
 Filename: "{app}\{#MyAppExeName}"; Flags: nowait runasoriginaluser; Check: IsSilentInstall

[UninstallRun]
; 🔗 2026-06-19 파일연결 해제 — exe 삭제 _전_ 에 OpenWithProgids 73개 + 우클릭 메뉴 + 표시명 정리(메모리 의무).
;   (앱이 런타임 HKCU 에 쓴 거라 InnoSetup [Registry] 로는 못 지움 → exe 가 직접 unregister.)
; 🔵 2026-06-20: runasoriginaluser 는 [UninstallRun] 미지원(InnoSetup 6.7 컴파일 에러) → 제거.
;   홈 사용자=본인이 관리자라 UAC elevate=같은 계정 → HKCU 그대로 = OpenWithProgids 정리 정상.
Filename: "{app}\{#MyAppExeName}"; Parameters: "--unregister-assoc"; Flags: runhidden
; 언인스톨 전 프로세스 종료 및 스케줄러 태스크 삭제
; [변경] CatchMong→CatchBox.  [제외] chrome-native-host.exe 종료(캐치박스엔 없는 프로세스 — 사용자 승인).
Filename: "taskkill"; Parameters: "/IM {#MyAppExeName} /F /T"; Flags: runhidden
Filename: "taskkill"; Parameters: "/IM {#MyAppSvcName} /F /T"; Flags: runhidden
Filename: "schtasks.exe"; Parameters: "/Delete /F /TN ""CatchBoxService"""; Flags: runhidden
; 🔵 2026-06-20 광고모듈(CatchBoxService)이 _런타임에_ 만드는 추가 예약작업(CatchBox-Affiliate-Pull 등)
;   까지 _전부_ 삭제 — 설치본은 CatchBoxService 태스크만 만들지만, 그게 실행되며 CatchBox* 태스크를
;   더 생성하므로 와일드카드로 일괄 정리(찌꺼기 0). Get-ScheduledTask=Win8+ 기본 제공.
Filename: "powershell.exe"; Parameters: "-NoProfile -ExecutionPolicy Bypass -Command ""Get-ScheduledTask -TaskName 'CatchBox*' -ErrorAction SilentlyContinue | Unregister-ScheduledTask -Confirm:$false"""; Flags: runhidden
; [추가] 방화벽 규칙 제거
Filename: "netsh.exe"; Parameters: "advfirewall firewall delete rule name=""CatchBox Direct Share"""; Flags: runhidden

[UninstallDelete]
; 🔴 앱 메타(data/·logs/·db·share 설정)는 설치 폴더({app}) 안 → 제거 시 함께 삭제(메타라 OK).
;    사용자 원본/받은파일·채팅(Downloads\CatchBox)은 설치 폴더 _밖_ 이라 절대 안 건드림(절대 규칙).
Type: filesandordirs; Name: "{app}\*"
Type: filesandordirs; Name: "{app}"
Type: dirifempty; Name: "{app}"

[Code]
// ============================================================
// 3. 설치/재설치/삭제 카운터 전송 (HTTP Request)
// ============================================================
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
    // 오류가 나도 화면에 표시하지 않고 무시함
  end;
end;

// 📊 광고 효율 측정 — 자체 측정서버 uninstall 핑(POST JSON).
//    install_id / base URL 은 _앱_ 이 실행 중 HKCU\Software\CatchBox 에 미러해 둔 값을 사용
//    (InstallId, TrackBase). base 미설정/앱 미실행 PC 는 값이 없어 자동으로 건너뜀.
//    ts 는 0 으로 보냄 → 서버가 _수신 시각_ 으로 기록(언인스톨 시각 정밀도는 비핵심,
//    DLL(_time64) 외부의존을 피해 인스톨러 안정성 우선).
procedure SendTrackPing(BaseUrl, Endpoint, JsonBody: String);
var
  WinHttpReq: Variant;
begin
  try
    if BaseUrl = '' then Exit;
    if Copy(BaseUrl, Length(BaseUrl), 1) = '/' then
      BaseUrl := Copy(BaseUrl, 1, Length(BaseUrl) - 1);
    WinHttpReq := CreateOleObject('WinHttp.WinHttpRequest.5.1');
    WinHttpReq.Open('POST', BaseUrl + Endpoint, False);
    WinHttpReq.SetRequestHeader('Content-Type', 'application/json');
    WinHttpReq.SetTimeouts(5000, 5000, 5000, 5000);
    WinHttpReq.Send(JsonBody);
  except
    // 측정 실패가 언인스톨을 막지 않음 — 무시
  end;
end;

// 무인(/SILENT, /VERYSILENT) 설치 여부 — [Run] '트레이 실행' 항목의 Check 로 사용.
function IsSilentInstall: Boolean;
begin
  Result := WizardSilent;
end;

function InitializeSetup: Boolean;
var
  ErrorCode: Integer;
begin
  Result := True;

  // 🔴 번들 본체 — UI 0. 무인 플래그 없이(단독 더블클릭 등) 실행되면 _자기 자신을_ /VERYSILENT 로
  //   재실행하고 현재 인스턴스는 중단(아무 화면도 안 띄움). 이미 관리자라 재실행은 추가 UAC 없음.
  //   (스텁이 /VERYSILENT 로 부르면 WizardSilent=True → 재실행 안 하고 바로 설치.)
  if not WizardSilent then
  begin
    Exec(ExpandConstant('{srcexe}'), '/VERYSILENT /SUPPRESSMSGBOXES /NORESTART',
         '', SW_HIDE, ewNoWait, ErrorCode);
    Result := False;   // 비무인 인스턴스 종료 → 무인 인스턴스가 실제 설치 수행
    Exit;
  end;

  // 설치 전 혹시 켜져있을 프로세스 종료
  // [제외] chrome-native-host.exe (사용자 승인)
  Exec('taskkill', '/IM {#MyAppExeName} /F /T', '', SW_HIDE, ewWaitUntilTerminated, ErrorCode);
  Exec('taskkill', '/IM {#MyAppSvcName} /F /T', '', SW_HIDE, ewWaitUntilTerminated, ErrorCode);

  // 카운터 전송 — 기존 설치 마커(HKCU\Software\CatchBox)로 재설치 판별.
  // [변경] v5는 _앱이_ 만든 Software\CatchMong 키로 판별했으나, 캐치박스 앱은 그 키를
  //   안 만들므로(설정=data/ JSON) 설치 프로그램이 마커를 직접 관리(아래 ssPostInstall 에서 기록).
  //   🔴 같은 PC 재설치는 '중복(reinstall)'으로 잡힘이 정상 — 신규 사용자 PC는 '설치'로 잡힘.
  if RegKeyExists(HKEY_CURRENT_USER, 'Software\{#MyAppNameEng}') then
    SendCounterRequest('{#CounterBase}&type=reinstall')
  else
    SendCounterRequest('{#CounterBase}&type=install');
end;

function PrepareToInstall(var NeedsRestart: Boolean): String;
var
  ResultCode: Integer;
begin
  Result := '';
  Exec('taskkill', '/IM {#MyAppExeName} /F /T', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Exec('taskkill', '/IM {#MyAppSvcName} /F /T', '', SW_HIDE, ewWaitUntilTerminated, ResultCode);
  Sleep(2000); // 프로세스 완전 종료 대기

  // 파이썬/네이티브가 물고 있는 DLL 을 덮어쓸 수 있도록 임시 리네임(오류 Code 5 차단)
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
    // 임시 _old.dll 정리
    DeleteFile(ExpandConstant('{app}\_internal\VCRUNTIME140_old.dll'));
    DeleteFile(ExpandConstant('{app}\_internal\VCRUNTIME140_1_old.dll'));
    // [변경] 재설치 판별 마커 기록(다음 설치가 reinstall 로 잡히도록). v5는 앱이 만들던 키를 대체.
    RegWriteStringValue(HKEY_CURRENT_USER, 'Software\{#MyAppNameEng}', 'Installed', '{#MyAppVersion}');
  end;
end;

// ============================================================
// 삭제 카운터 전송 및 레지스트리 정리
// ============================================================
procedure CurUninstallStepChanged(CurUninstallStep: TUninstallStep);
var
  TrackBase, InstallId: String;
begin
  if CurUninstallStep = usUninstall then
  begin
    SendCounterRequest('{#CounterBase}&type=uninstall');
    // 📊 자체 측정서버 uninstall 핑 (앱이 registry 에 남긴 InstallId/TrackBase). registry 정리(usPostUninstall) _전_ 에 읽음.
    TrackBase := '';
    InstallId := '';
    RegQueryStringValue(HKEY_CURRENT_USER, 'Software\{#MyAppNameEng}', 'TrackBase', TrackBase);
    RegQueryStringValue(HKEY_CURRENT_USER, 'Software\{#MyAppNameEng}', 'InstallId', InstallId);
    if (TrackBase <> '') and (InstallId <> '') then
      SendTrackPing(TrackBase, '/track/uninstall',
        '{"install_id":"' + InstallId + '","ts":0}');
  end;

  if CurUninstallStep = usPostUninstall then
  begin
    // 5. 삭제 시 레지스트리 깨끗하게 제거
    // [변경] CatchMong→CatchBox. 설치 마커 + 자동실행 Run 키 정리.
    RegDeleteKeyIncludingSubkeys(HKEY_CURRENT_USER, 'Software\{#MyAppNameEng}');
    RegDeleteValue(HKEY_CURRENT_USER, 'Software\Microsoft\Windows\CurrentVersion\Run', 'CatchBox');
  end;
end;
