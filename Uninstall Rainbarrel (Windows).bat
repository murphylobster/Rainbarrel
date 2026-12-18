@echo off
title Uninstall Rainbarrel
echo This removes the Rainbarrel program and its shortcuts.
echo Your photos and backup drive are NOT touched.
pause
tasklist /fi "imagename eq Rainbarrel.exe" | find /i "Rainbarrel.exe" >nul
if not errorlevel 1 (
  echo Rainbarrel is open. Close it first, then run this again.
  pause
  exit /b 1
)
powershell -NoProfile -Command "foreach ($dir in @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs'))) { Remove-Item -ErrorAction SilentlyContinue (Join-Path $dir 'Rainbarrel.lnk'), (Join-Path $dir 'PhotoVault.lnk') }"
rmdir /s /q "%LOCALAPPDATA%\Rainbarrel" 2>nul
rmdir /s /q "%LOCALAPPDATA%\PhotoVault" 2>nul
del /q "%USERPROFILE%\.rainbarrel.json" 2>nul
del /q "%USERPROFILE%\.photovault.json" 2>nul
echo Rainbarrel removed.
pause
