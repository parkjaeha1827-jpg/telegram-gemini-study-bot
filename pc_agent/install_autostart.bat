@echo off
setlocal
cd /d "%~dp0"

if not exist "%~dp0.env" (
  echo [ERROR] pc_agent\.env not found! Copy .env.example to .env and fill in your secrets first.
  pause
  exit /b 1
)

set "STARTUP_DIR=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup"
set "SHORTCUT_PATH=%STARTUP_DIR%\DARA PC Agent.lnk"
set "VBS_TARGET=%~dp0start_pc_agent_silent.vbs"

powershell -NoProfile -ExecutionPolicy Bypass -Command ^
  "$s = (New-Object -ComObject WScript.Shell).CreateShortcut('%SHORTCUT_PATH%'); " ^
  "$s.TargetPath = 'wscript.exe'; " ^
  "$s.Arguments = '\"%VBS_TARGET%\"'; " ^
  "$s.WorkingDirectory = '%~dp0'; " ^
  "$s.Description = 'DARA Silent Windows PC AI Agent (/pc)'; " ^
  "$s.WindowStyle = 7; " ^
  "$s.Save()"

if errorlevel 1 (
  echo [ERROR] Failed to create Startup shortcut.
  pause
  exit /b 1
)

echo [OK] Installed Windows Startup shortcut: "%SHORTCUT_PATH%"
echo [OK] Starting PC Agent silently in background (System Tray)...
start "" wscript.exe "%VBS_TARGET%"
echo Done! Check the bottom-right System Tray icon or pc_agent\pc_agent.log.
timeout /t 3 >nul
