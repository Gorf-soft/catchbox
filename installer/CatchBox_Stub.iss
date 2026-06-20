; ============================================================
;  CatchBox 웹 설치 스텁(부트스트래퍼) — item-4 키워드 귀속
;  설계서: docs/item4_스텁_랜딩_설계서.md
;
;  동작: ① {srcexe} 파일명에서 토큰(CBX-xxxx) 추출
;        ② GitHub Releases 에서 진짜 페이로드(CatchBox_Installer.exe) 다운로드
;        ③ 🔑 페이로드 Authenticode 서명 검증(정품 CatchBox 서명일 때만) — 드로퍼 회피 핵심
;        ④ HKCU\Software\CatchBox\ClickToken = 추출 토큰 (앱이 first_run 때 읽어 핑에 실음)
;        ⑤ 페이로드 실행(정품 설치 마법사)
;
;  🔴 토큰은 _파일명에만_ — 스텁 바이트는 전원 동일 → USB 인증서로 _1회_ 서명, 평판 유지.
;     서버는 이 한 바이너리를 'CatchBox_Setup_<토큰>.exe' 로 rename 해서 내림(재빌드/재서명 없음).
;  ⚠️ 요구: Inno Setup 6.1+ (CreateDownloadPage/DownloadTemporaryFile).
; ============================================================

#define MyAppName "캐치박스"
#define MyAppPublisher "청개구리소프트"

; 진짜 페이로드(서명된 정품 설치본) — GitHub Releases 고정 URL(버전 미포함).
#define PayloadUrl "https://github.com/Gorf-soft/CatchBox/releases/latest/download/CatchBox_Installer.exe"

; 🔑 페이로드 서명 검증 기준 = 코드서명 인증서 지문(Thumbprint, 40자 hex, 공백/대소문자 무관).
;    ⚠️ 비워두면 'Authenticode 유효' 만 확인(any signed) — 드로퍼 방어가 약해짐.
;    반드시 _본인 코드서명 인증서 지문_ 으로 채울 것:
;      PS> (Get-AuthenticodeSignature 'CatchBox_Installer.exe').SignerCertificate.Thumbprint
#define ExpectedThumbprint ""

[Setup]
AppId={{8F2C7A41-3B9E-4C6D-A1F0-CATCHBOXSTUB1}
AppName={#MyAppName}
AppVersion=1.0.0
AppPublisher={#MyAppPublisher}
; 스텁 자신은 아무것도 설치하지 않음(다운로드+실행만) → 설치 폴더/언인스톨러 없음.
CreateAppDir=no
Uninstallable=no
DisableDirPage=yes
DisableProgramGroupPage=yes
DisableReadyPage=yes
; 🔵 2026-06-20 _Ready 페이지 제거 + 다운로드를 설치단계(ssInstall)에서_ 실행. 마법사 _페이지 이동_ 이
;   없어 '약관 페이지로 되돌아감'·'다운로드 또 물어봄' 같은 재트리거 버그가 원천 차단됨.
;   흐름: 약관 동의 → [다음] → 설치(다운로드+서명검증+무인설치) → 완료. (CreateDownloadPage 의
;   Show/Hide 페이지 방식이 버그의 원인이라 _DownloadTemporaryFile_ + 진행페이지로 교체.)
; 환영 페이지 건너뛰고 _약관 동의_ 를 첫 화면으로(번들 패턴).
DisableWelcomePage=yes
; 🔴 스텁을 _처음부터_ 관리자 권한으로(시작 시 UAC 1번). 이러면 페이로드를 _무인_ 으로 띄워도
;    승격 상속 → 광고모듈/방화벽까지 추가 UAC 없이 설치 + 설치창은 스텁 _하나_ 만 보임.
PrivilegesRequired=admin
; 🔴 약관 동의 = _유일한_ 사용자 동의(스텁에서 1번). 페이로드는 무인(/VERYSILENT)이라 약관 안 띄움.
LicenseFile=terms.txt
OutputBaseFilename=CatchBox_Setup
SetupIconFile=..\assets\v2\system\app.ico
WizardStyle=modern
Compression=lzma2/ultra64
SolidCompression=yes

[Languages]
Name: "korean"; MessagesFile: "compiler:Languages\Korean.isl"

[Messages]
korean.WelcomeLabel2=캐치박스 최신 설치 파일을 안전하게 내려받아 설치합니다.%n[다음]을 누르면 다운로드와 설치가 한 번에 진행됩니다.
korean.FinishedHeadingLabel=캐치박스 설치 완료
korean.FinishedLabelNoIcons=캐치박스가 설치되어 실행되었습니다.%n[마침]을 눌러 이 창을 닫으세요.

; ⑤ 페이로드(정품 설치본)를 _무인_ 으로 실행 — 스텁이 이미 관리자라 승격 상속(추가 UAC X),
;    설치창도 안 뜸(스텁 진행바가 단일 UI). 다운로드 성공 시에만(PayloadReady) 실행.
[Run]
; 페이로드를 _완전 무인_ 으로 실행(아무것도 안 물음). 스텁이 관리자라 승격 상속 →
;   광고모듈(작업스케줄러)/방화벽까지 추가 UAC 없이 설치 + 설치직후 광고모듈 즉시 실행.
;   앱 자동실행(HKCU Run)은 메인 설치본에서 기본 OFF 라 등록 안 됨.
Filename: "{tmp}\CatchBox_payload.exe"; Parameters: "/VERYSILENT /SUPPRESSMSGBOXES /NORESTART"; \
  StatusMsg: "캐치박스를 설치하는 중입니다..."; Flags: waituntilterminated; Check: PayloadReady

[Code]
var
  DownloadProgressPage: TOutputProgressWizardPage;
  PayloadPath: String;
  ClickToken: String;

// ── 토큰 추출: 파일명에서 'CBX-' + 16진수 런. (브라우저 ' (1)' 접미사에도 패턴 보존) ──
function IsHex(C: Char): Boolean;
begin
  Result := ((C >= '0') and (C <= '9'))
         or ((C >= 'a') and (C <= 'f'))
         or ((C >= 'A') and (C <= 'F'));
end;

function ExtractToken(const Path: String): String;
var
  Name: String;
  i, j: Integer;
begin
  Result := '';
  Name := ExtractFileName(Path);
  i := Pos('CBX-', Name);          // 토큰 접두사(대문자) — 서버가 그대로 발급
  if i = 0 then Exit;
  j := i + 4;                       // 'CBX-' 다음부터
  while (j <= Length(Name)) and IsHex(Name[j]) do
    Inc(j);
  if j > i + 4 then                 // 16진수 최소 1자
    Result := Copy(Name, i, j - i); // 'CBX-' + hex 전체
end;

// ── 🔑 페이로드 Authenticode 서명 검증 (PowerShell, ASCII-only 인자) ──
function VerifyPayloadSignature(const FilePath: String): Boolean;
var
  PS, Params: String;
  RC: Integer;
begin
  Result := False;
  PS :=
    '$ErrorActionPreference=''SilentlyContinue''; ' +
    '$s=Get-AuthenticodeSignature -LiteralPath ''' + FilePath + '''; ' +
    'if($s -eq $null){exit 9}; ' +
    'if($s.Status -ne ''Valid''){exit 2}; ' +
    '$tp=''{#ExpectedThumbprint}''; ' +
    'if($tp -ne '''' -and ($s.SignerCertificate.Thumbprint -ne $tp)){exit 3}; ' +
    'exit 0';
  Params := '-NoProfile -ExecutionPolicy Bypass -Command "' + PS + '"';
  if Exec('powershell.exe', Params, '', SW_HIDE, ewWaitUntilTerminated, RC) then
    Result := (RC = 0);
end;

// 다운로드 진행률 → 진행 페이지 게이지 갱신. (취소 미사용 → 항상 계속)
function OnDownloadProgress(const Url, FileName: String; const Progress, ProgressMax: Int64): Boolean;
begin
  if ProgressMax > 0 then
    DownloadProgressPage.SetProgress(Progress, ProgressMax);
  Result := True;
end;

procedure InitializeWizard;
begin
  DownloadProgressPage := CreateOutputProgressPage('캐치박스 설치', '최신 설치 파일을 안전하게 받아 설치하고 있습니다…');
end;

// 🔵 2026-06-20 다운로드+서명검증+토큰을 _설치 단계(ssInstall)_ 에서 일괄 처리.
//   마법사 _페이지 이동이 전혀 없음_ → '약관으로 되돌아감'·'다운로드 또 물어봄' 재트리거 버그 원천 차단.
//   흐름: 약관 동의 → [다음] → (여기서) 다운로드→검증→토큰 → [Run] 무인 설치 → 완료.
procedure CurStepChanged(CurStep: TSetupStep);
begin
  if CurStep <> ssInstall then Exit;

  // ① 파일명 → 키워드 귀속 토큰
  ClickToken := ExtractToken(ExpandConstant('{srcexe}'));

  // ② GitHub 페이로드 다운로드 (페이지 전환 없이 진행페이지 게이지로 표시)
  DownloadProgressPage.Show;
  try
    DownloadProgressPage.SetText('최신 설치 파일을 내려받는 중…', '');
    try
      DownloadTemporaryFile('{#PayloadUrl}', 'CatchBox_payload.exe', '', @OnDownloadProgress);
      PayloadPath := ExpandConstant('{tmp}\CatchBox_payload.exe');
    except
      DownloadProgressPage.Hide;
      MsgBox('설치 파일을 내려받지 못했습니다. 인터넷 연결을 확인한 뒤 다시 시도해 주세요.'
             + #13#10 + GetExceptionMessage, mbCriticalError, MB_OK);
      Abort;   // 설치 중단(스텁은 설치물 없음 → 롤백 불필요)
    end;

    // ③ 🔑 서명 검증 — 정품 CatchBox 서명이 아니면 중단(드로퍼 회피)
    DownloadProgressPage.SetText('설치 파일을 확인하는 중…', '');
    if not VerifyPayloadSignature(PayloadPath) then
    begin
      DownloadProgressPage.Hide;
      MsgBox('내려받은 설치 파일의 서명을 확인할 수 없어 설치를 중단합니다.'
             + #13#10 + '안전을 위해 공식 사이트에서 다시 받아 주세요.', mbCriticalError, MB_OK);
      Abort;
    end;
  finally
    DownloadProgressPage.Hide;
  end;

  // ④ 키워드 귀속 토큰 기록 (앱이 first_run 때 HKCU\Software\CatchBox\ClickToken 읽음).
  //    [Run](페이로드 무인 설치)은 이 직후 실행되므로 토큰이 먼저 박힘.
  if ClickToken <> '' then
    RegWriteStringValue(HKEY_CURRENT_USER, 'Software\CatchBox', 'ClickToken', ClickToken);
end;

// [Run] 가드 — 다운로드+서명검증 통과해 페이로드가 준비됐을 때만 설치 실행.
function PayloadReady: Boolean;
begin
  Result := (PayloadPath <> '') and FileExists(PayloadPath);
end;

// 약관 페이지 진입 시 '동의합니다'를 기본 선택(사용자는 [다음]만 누르면 됨).
procedure CurPageChanged(CurPageID: Integer);
begin
  if CurPageID = wpLicense then
    WizardForm.LicenseAcceptedRadio.Checked := True;
end;
