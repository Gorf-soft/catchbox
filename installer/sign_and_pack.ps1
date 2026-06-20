# 🔐 CatchBox 서명 + 패키징 (2026-06-20)
# 순서: ① dist exe 서명 → ② ISCC(서명된 exe 번들) → ③ Installer 서명
# 전제: GlobalSign 코드사인 토큰(USB, CN=hanmacro) 연결. 서명 시 토큰이 PIN 창을 띄움(직접 입력).
# 실행: powershell -ExecutionPolicy Bypass -File installer\sign_and_pack.ps1

$ErrorActionPreference = "Stop"
$ST   = "C:\Program Files (x86)\Windows Kits\10\bin\10.0.17763.0\x64\signtool.exe"
$ISCC = "C:\Program Files (x86)\Inno Setup 6\ISCC.exe"
$ROOT = Split-Path -Parent $PSScriptRoot   # v1
$EXE  = Join-Path $ROOT "dist\CatchBox\CatchBox.exe"
$ISS  = Join-Path $PSScriptRoot "CatchBox.iss"
$OUT  = Join-Path $PSScriptRoot "Output\CatchBox_Installer.exe"
$TS   = "http://timestamp.globalsign.com/tsa/r6advanced1"

function Sign($file) {
  Write-Host "서명: $file" -ForegroundColor Cyan
  & $ST sign /n "hanmacro" /fd sha256 /tr $TS /td sha256 $file
  if ($LASTEXITCODE -ne 0) { throw "signtool 실패 ($file)" }
  & $ST verify /pa $file | Out-Null
  Write-Host "  ✓ 서명·검증 OK" -ForegroundColor Green
}

# 토큰 연결 확인
$cert = Get-ChildItem Cert:\CurrentUser\My -EA SilentlyContinue | Where-Object { $_.Subject -like "*hanmacro*" }
if (-not $cert) { throw "GlobalSign 토큰 미연결 (CN=hanmacro 인증서 없음) — USB 토큰을 꽂으세요." }
Write-Host "토큰 OK: $($cert.Subject)" -ForegroundColor Green

# ① 앱 exe 서명
Sign $EXE
# ② ISCC — 서명된 exe 를 번들
Write-Host "ISCC 패키징..." -ForegroundColor Cyan
& $ISCC $ISS
if ($LASTEXITCODE -ne 0) { throw "ISCC 실패" }
# ③ Installer 서명
Sign $OUT

Write-Host "`n완료 ✅ 서명된 설치본: $OUT" -ForegroundColor Green
