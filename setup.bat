@echo off
chcp 65001 >nul
cd /d "%~dp0"

echo [1/3] Finding compatible Python (3.10 - 3.12)...
set "PY_CMD="
for %%V in (3.12 3.11 3.10) do (
    if not defined PY_CMD (
        py -%%V -c "import sys; assert (3,10) <= sys.version_info[:2] <= (3,12)" >nul 2>&1 && set "PY_CMD=py -%%V"
    )
)
if not defined PY_CMD (
    python -c "import sys; assert (3,10) <= sys.version_info[:2] <= (3,12)" >nul 2>&1 && set "PY_CMD=python"
)
if not defined PY_CMD (
    echo Error: Python 3.10 - 3.12 is required ^(Python 3.13+ is not compatible with onnxruntime/faster-whisper^).
    echo Please install Python 3.12 from https://www.python.org/downloads/release/python-31210/
    echo Or run: winget install --id Python.Python.3.12 -e
    pause
    exit /b 1
)
echo Using: %PY_CMD%

echo Creating Python virtual environment...
%PY_CMD% -m venv .venv
if errorlevel 1 (
    echo Error: Failed to create virtual environment.
    pause
    exit /b 1
)

echo [2/3] Installing Python dependencies...
.venv\Scripts\python.exe -m pip install --upgrade pip
.venv\Scripts\pip.exe install -r requirements.txt
if errorlevel 1 (
    echo Error: Failed to install dependencies from requirements.txt.
    pause
    exit /b 1
)

echo [3/3] Checking browser for ChatGPT Web mode...
if exist "C:\Program Files\Google\Chrome\Application\chrome.exe" (
    echo Google Chrome detected - skipping Playwright Chromium download.
) else if exist "C:\Program Files (x86)\Google\Chrome\Application\chrome.exe" (
    echo Google Chrome detected - skipping Playwright Chromium download.
) else if exist "%LOCALAPPDATA%\Google\Chrome\Application\chrome.exe" (
    echo Google Chrome detected - skipping Playwright Chromium download.
) else (
    echo Chrome not found - installing Playwright Chromium...
    .venv\Scripts\playwright.exe install chromium
)

echo.
echo Setup complete! Double-click run.bat to start Anim Studio.
pause
