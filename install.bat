@echo off
setlocal
cd /d "%~dp0"
py -3 -m pip install --upgrade pip
py -3 -m pip install -r requirements.txt
if errorlevel 1 (
  echo.
  echo Installation failed. Make sure Python 3 is installed and available through the py launcher.
  pause
  exit /b 1
)
echo.
echo Clickbot dependencies installed.
pause
