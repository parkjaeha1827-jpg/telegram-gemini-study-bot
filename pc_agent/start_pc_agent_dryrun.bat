@echo off
cd /d "%~dp0"
if not exist ".env" (
  echo [ERROR] pc_agent\.env not found! Copy .env.example to .env and fill in your secrets.
  pause
  exit /b 1
)
echo Starting Voice-Controlled Windows Desktop AI Agent (DRY-RUN SAFE PREVIEW MODE)...
if exist "..\.venv\Scripts\python.exe" (
  "..\.venv\Scripts\python.exe" pc_agent.py --dry-run
) else (
  python pc_agent.py --dry-run
)
pause
