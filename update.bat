@echo off
chcp 65001 >nul
cd /d "%~dp0"
echo Updating Anim Studio from GitHub...
git pull --ff-only
echo.
pause
