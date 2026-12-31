@echo off
rem Checks Python and installs the libraries if they are missing.
cd /d "%~dp0"
python --version >nul 2>&1
if errorlevel 1 (
  echo Python is not installed. Get it from https://www.python.org/downloads/
  echo Tick "Add python.exe to PATH" during setup, then run this file again.
  pause
  exit /b 1
)
python -c "import numpy, requests" >nul 2>&1
if not errorlevel 1 exit /b 0
echo Installing libraries, please wait...
python -m pip install -r requirements.txt
python -c "import numpy, requests"
if not errorlevel 1 exit /b 0
echo.
echo Could not install the libraries. Please send a screenshot of this window.
python --version
pause
exit /b 1
