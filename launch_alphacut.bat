@echo off
setlocal enabledelayedexpansion
cd /d "%~dp0"

set "HOST=127.0.0.1"
set "LAN_MODE=0"
if /I "%~1"=="--lan" (
  set "HOST=0.0.0.0"
  set "LAN_MODE=1"
)
set "PORT=49152"
set "HEALTH_URL=http://127.0.0.1:%PORT%/api/health"
set "BACKEND_BIN=%~dp0backend_bin\alphacut-backend.exe"
set "APP_EXE=%~dp0alphacut_ai_studio.exe"

if "%LAN_MODE%"=="1" (
  for /f "usebackq delims=" %%I in (`powershell -NoProfile -Command "(Get-NetIPAddress -AddressFamily IPv4 | Where-Object { $_.InterfaceAlias -notmatch 'Loopback|vEthernet' -and $_.IPAddress -notlike '169.254.*' } | Select-Object -First 1 -ExpandProperty IPAddress)"`) do set "PC_LAN_IP=%%I"
  if defined PC_LAN_IP echo [AlphaCut AI] LAN Mode active. In Android App Backend Server enter: http://!PC_LAN_IP!:%PORT%
)

if exist "%BACKEND_BIN%" (
  powershell -NoProfile -Command "try { Invoke-WebRequest -UseBasicParsing '%HEALTH_URL%' -TimeoutSec 1 | Out-Null; exit 0 } catch { exit 1 }" >nul 2>&1
  if errorlevel 1 (
    start "" /B "%BACKEND_BIN%"
    for /L %%i in (1,1,20) do (
      powershell -NoProfile -Command "try { Invoke-WebRequest -UseBasicParsing '%HEALTH_URL%' -TimeoutSec 1 | Out-Null; exit 0 } catch { exit 1 }" >nul 2>&1
      if not errorlevel 1 goto :backend_ready
      ping -n 2 127.0.0.1 >nul
    )
  )
) else (
  set "PYW=%~dp0.venv\Scripts\pythonw.exe"
  if not exist "!PYW!" set "PYW=pythonw"
  powershell -NoProfile -Command "try { Invoke-WebRequest -UseBasicParsing '%HEALTH_URL%' -TimeoutSec 1 | Out-Null; exit 0 } catch { exit 1 }" >nul 2>&1
  if errorlevel 1 (
    start "" /B "!PYW!" -m uvicorn backend.main:app --host %HOST% --port %PORT%
    for /L %%i in (1,1,20) do (
      powershell -NoProfile -Command "try { Invoke-WebRequest -UseBasicParsing '%HEALTH_URL%' -TimeoutSec 1 | Out-Null; exit 0 } catch { exit 1 }" >nul 2>&1
      if not errorlevel 1 goto :backend_ready
      ping -n 2 127.0.0.1 >nul
    )
  )
)

:backend_ready
if /I "%~1"=="--backend-only" exit /b 0

if exist "%APP_EXE%" (
  start "" "%APP_EXE%"
  exit /b 0
)

set "REL_EXE=%~dp0flutter_app\build\windows\x64\runner\Release\alphacut_ai_studio.exe"
if exist "%REL_EXE%" (
  start "" "%REL_EXE%"
  exit /b 0
)

start "" "http://%HOST%:%PORT%"
exit /b 0
