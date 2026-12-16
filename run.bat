@echo off
chcp 65001 >nul
cd /d "%~dp0"

if exist ".git" (
    echo Checking for updates...
    git pull --ff-only 2>nul
)

if not exist ".venv\Scripts\python.exe" (
    echo Virtual environment not found. Running setup.bat first...
    call setup.bat
)

set PYTHONPATH=%~dp0
powershell -NoProfile -Command "Get-NetTCPConnection -LocalPort 8765 -State Listen -ErrorAction SilentlyContinue | ForEach-Object { $p = Get-Process -Id $_.OwningProcess -ErrorAction SilentlyContinue; if ($p -and $p.ProcessName -like 'python*') { Stop-Process -Id $p.Id -Force -ErrorAction SilentlyContinue } }" >nul 2>&1
echo Starting Anim Studio on http://127.0.0.1:8765 ...
.venv\Scripts\python.exe -m backend.app --port 8765
pause
