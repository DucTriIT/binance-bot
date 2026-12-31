@echo off
chcp 65001 >nul
cd /d "%~dp0"
call install.bat
if errorlevel 1 exit /b 1
set "PATH=%PATH%;%USERPROFILE%\.local\bin"
where claude >nul 2>&1
if errorlevel 1 (
  echo Claude Code is not installed. Open PowerShell and run:
  echo   irm https://claude.ai/install.ps1 ^| iex
  echo Then run this file again.
  pause
  exit /b 1
)
set "ANTHROPIC_API_KEY="
call claude auth status >nul 2>&1
if errorlevel 1 call claude auth login --claudeai
python bot.py ai
pause
