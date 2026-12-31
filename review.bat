@echo off
chcp 65001 >nul
cd /d "%~dp0"
call install.bat
if errorlevel 1 exit /b 1
python bot.py review
pause
