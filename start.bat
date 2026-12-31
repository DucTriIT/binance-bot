@echo off
title Binance bot
chcp 65001 >nul
cd /d "%~dp0"
call install.bat
if errorlevel 1 exit /b 1
findstr /b "TELEGRAM_TOKEN=" ".env" >nul 2>&1
if errorlevel 1 python bot.py setup
:loop
python bot.py watch
echo Bot stopped. Restarting in 30 seconds. Close this window to quit.
ping -n 31 127.0.0.1 >nul
goto loop
