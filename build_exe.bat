@echo off
setlocal EnableExtensions
cd /d "%~dp0"

set "PYTHON=.venv\Scripts\python.exe"
if not exist "%PYTHON%" (
    echo [MiniWorkBuddy] Creating virtual environment...
    python -m venv .venv
    if errorlevel 1 goto :failed
)

echo [MiniWorkBuddy] Installing dependencies...
"%PYTHON%" -m pip install --upgrade pip
if errorlevel 1 goto :failed
"%PYTHON%" -m pip install -r backend\requirements.txt -r desktop_requirements.txt
if errorlevel 1 goto :failed

echo [MiniWorkBuddy] Building desktop executable...
"%PYTHON%" -m PyInstaller ^
    --noconfirm ^
    --clean ^
    --onefile ^
    --noconsole ^
    --name MiniWorkBuddy ^
    --add-data "frontend;frontend" ^
    --add-data "backend;backend" ^
    --add-data ".env.example;." ^
    --collect-all webview ^
    --collect-all uvicorn ^
    --collect-submodules backend ^
    desktop_app.py
if errorlevel 1 goto :failed

echo.
echo [MiniWorkBuddy] Build complete.
echo Executable: %CD%\dist\MiniWorkBuddy.exe
echo Runtime data: %LOCALAPPDATA%\MiniWorkBuddy
echo.
pause
exit /b 0

:failed
echo.
echo [MiniWorkBuddy] Build failed. Review the command output above.
pause
exit /b 1
