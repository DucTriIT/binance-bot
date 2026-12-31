@echo off
set "LINK=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\binance-bot.bat"
if exist "%LINK%" (
  del "%LINK%"
  echo Autostart is now OFF.
) else (
  >"%LINK%" echo start "" /min "%~dp0start.bat"
  echo Autostart is now ON. The bot will start when you sign in to Windows.
)
pause
