@echo off
title Roll back Rainbarrel
set "ROOT=%LOCALAPPDATA%\Rainbarrel"
if not exist "%ROOT%\app.previous\Rainbarrel.exe" (
  echo There is no previous version to go back to.
  pause
  exit /b 1
)
tasklist /fi "imagename eq Rainbarrel.exe" | find /i "Rainbarrel.exe" >nul
if not errorlevel 1 (
  echo Rainbarrel is open. Close it first, then run this again.
  pause
  exit /b 1
)
echo This switches Rainbarrel back to the version you had before the last update.
echo Your settings, history and photos are not changed.
pause
rmdir /s /q "%ROOT%\app.swap" 2>nul
ren "%ROOT%\app" app.swap || (echo Could not switch versions. Nothing was changed. & pause & exit /b 1)
ren "%ROOT%\app.previous" app || (ren "%ROOT%\app.swap" app & echo Could not switch versions. Nothing was changed. & pause & exit /b 1)
ren "%ROOT%\app.swap" app.previous
echo Done. Run this again to switch back to the newer version.
pause
