@echo off
setlocal
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" (
    set "PY_BIN=.venv\Scripts\python.exe"
) else (
    set "PY_BIN=python"
)

echo [Zero-Regression] Running tests\test_regression_all.py ...
"%PY_BIN%" tests\test_regression_all.py
if errorlevel 1 (
    echo.
    echo [BLOCKED] Zero-Regression tests FAILED! Fix errors before pushing.
    exit /b 1
)

echo.
echo [PASS] All Zero-Regression checks passed 100%%!
exit /b 0
