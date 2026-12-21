@echo off
setlocal
cd /d "%~dp0"

set "SHORTCUT_PATH=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\DARA PC Agent.lnk"
if exist "%SHORTCUT_PATH%" (
  del /f /q "%SHORTCUT_PATH%"
  echo [OK] Removed Startup shortcut: "%SHORTCUT_PATH%"
) else (
  echo [INFO] Startup shortcut was not installed.
)

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -like '*pc_agent.py*' } | ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"

if exist "%~dp0.pc_agent.lock" (
  del /f /q "%~dp0.pc_agent.lock"
)

echo [OK] Stopped running PC Agent processes and uninstalled auto-start.
timeout /t 3 >nul
