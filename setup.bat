@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo [1/3] Creating Python virtual environment...
python -m venv .venv
if errorlevel 1 (
    echo Error: Python 3.10+ is required. Install from https://www.python.org/downloads/
    pause
    exit /b 1
)

echo [2/3] Installing Python dependencies...
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\pip.exe install -r requirements.txt

echo [3/3] Installing Playwright Chromium (for ChatGPT Web mode)...
.venv\Scripts\playwright.exe install chromium

echo.
echo Setup complete! Double-click run.bat to start Anim Studio.
pause
