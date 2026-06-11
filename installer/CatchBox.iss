; ════════════════════════════════════════════════════════════════════════
;  CatchBox 설치 스크립트 (Inno Setup)
;  빌드: python build.py  →  dist/CatchBox/  →  이 .iss 를 ISCC.exe 로 컴파일.
;
;  🔴 핵심: Compression=lzma2/max + SolidCompression=yes
;     312MB(비압축 PE 미디어 바이너리 mpv 113MB + ffmpeg 97MB) → 다운로드 ~97MB (3.5:1).
;  🔴 관리자 불필요 per-user 설치({localappdata}) → data/ 쓰기 가능(Program Files 권한문제 회피).
;  🔴 dev data/logs 제외 — 개발자 사진 인덱스(catchbox.db)·로그가 설치본에 섞이지 않게.
; ════════════════════════════════════════════════════════════════════════

#define AppName "캐치박스"
#define AppNameEn "CatchBox"
#define AppVersion "1.0.0"
#define AppPublisher "CatchBox"
#define AppURL "https://catchbox.co.kr"
#define AppExe "CatchBox.exe"
#define SourceDir "..\dist\CatchBox"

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
PrivilegesRequired=lowest
ArchitecturesAllowed=x64compatible
ArchitecturesInstallIn64BitMode=x64compatible
OutputDir=Output
OutputBaseFilename=CatchBox_Setup_v{#AppVersion}
SetupIconFile=..\assets\v2\system\app.ico
UninstallDisplayIcon={app}\{#AppExe}
WizardStyle=modern
; ── 압축 (다운로드 용량의 핵심) ──
Compression=lzma2/max
SolidCompression=yes
LZMAUseSeparateProcess=yes
; ── 실행 중이면 안전 종료 후 설치/업그레이드 ──
CloseApplications=yes
CloseApplicationsFilter=*.exe
LicenseFile=terms.txt

[Languages]
Name: "korean"; MessagesFile: "compiler:Languages\Korean.isl"

[Tasks]
Name: "desktopicon"; Description: "바탕화면에 아이콘 만들기"; GroupDescription: "추가 작업:"
Name: "autostart"; Description: "Windows 시작 시 자동 실행 (트레이에만 상주 — 메모리 최소)"; GroupDescription: "추가 작업:"; Flags: unchecked

[Files]
; dev 런타임 산물(data/logs)은 제외 — 사용자에겐 첫 실행 시 새로 생성됨.
Source: "{#SourceDir}\*"; DestDir: "{app}"; Excludes: "data\*,logs\*,data,logs"; Flags: recursesubdirs createallsubdirs ignoreversion

[Icons]
Name: "{group}\{#AppName}"; Filename: "{app}\{#AppExe}"
Name: "{autodesktop}\{#AppName}"; Filename: "{app}\{#AppExe}"; Tasks: desktopicon

[Registry]
; 자동 실행 = --tray (창 없이 트레이만 상주, 메모리 최소 standby). 제거 시 값 삭제.
Root: HKCU; Subkey: "Software\Microsoft\Windows\CurrentVersion\Run"; ValueType: string; \
  ValueName: "CatchBox"; ValueData: """{app}\{#AppExe}"" --tray"; Tasks: autostart; Flags: uninsdeletevalue

[Run]
Filename: "{app}\{#AppExe}"; Description: "캐치박스 시작"; Flags: nowait postinstall skipifsilent

[UninstallDelete]
; 🔴 앱 메타(data/·logs/)는 설치 폴더 내부 → 제거 시 함께 삭제(메타라 OK).
;    사용자 원본/받은파일·채팅(Downloads\CatchBox)은 _설치 폴더 밖_ 이라 절대 안 건드림(절대 규칙).
Type: filesandordirs; Name: "{app}\data"
Type: filesandordirs; Name: "{app}\logs"
