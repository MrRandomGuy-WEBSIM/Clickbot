@echo off
cd /d "%~dp0"
if exist "%~dp0Clickbot.exe" (
  start "" "%~dp0Clickbot.exe"
  exit /b 0
)
echo Clickbot.exe has not been built yet.
echo Download the Clickbot Windows build from the repository Actions tab.
pause
