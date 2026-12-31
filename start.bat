@echo off
title Binance bot
chcp 65001 >nul
cd /d "%~dp0"
python --version >nul 2>&1
if errorlevel 1 (
  echo Python is not installed. Get it from https://www.python.org/downloads/
  echo Tick "Add python.exe to PATH" during setup, then run this file again.
  pause
  exit /b 1
)
python -c "import numpy, requests" >nul 2>&1
if errorlevel 1 python -m pip install -r requirements.txt
if not exist ".env" python bot.py setup
:loop
python bot.py watch
echo Bot stopped. Restarting in 30 seconds. Close this window to quit.
ping -n 31 127.0.0.1 >nul
goto loop
