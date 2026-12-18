@echo off
title Install or Update Rainbarrel
cd /d "%~dp0"
where py >nul 2>nul && (set PY=py -3) || (set PY=python)
%PY% --version >nul 2>nul
if errorlevel 1 (
  echo Python is needed once, to build Rainbarrel.
  echo Install it from https://www.python.org/downloads/  ^(tick "Add python.exe to PATH"^), then run this again.
  pause
  exit /b 1
)
for %%E in (Rainbarrel.exe PhotoVault.exe) do (
  tasklist /fi "imagename eq %%E" | find /i "%%E" >nul && (
    echo %%~nE is open. Close it first, then run this again.
    pause
    exit /b 1
  )
)

echo Building Rainbarrel. This takes a few minutes...
echo (Updating? Your settings, history and photos are kept. Only the program is replaced.)
%PY% -m venv .build-venv || (pause & exit /b 1)
".build-venv\Scripts\python.exe" -m pip install --quiet --no-cache-dir --upgrade pip
".build-venv\Scripts\python.exe" -m pip install --quiet --no-cache-dir -r requirements.txt pyinstaller || (echo Install failed. & pause & exit /b 1)
".build-venv\Scripts\python.exe" -m PyInstaller --noconfirm --clean --windowed --onedir --name Rainbarrel --icon rainbarrel\static\icon.ico ^
  --add-data "rainbarrel\static;rainbarrel\static" --collect-all pillow_heif --collect-all webview ^
  --hidden-import tkinter --hidden-import tkinter.filedialog run_rainbarrel.py || (echo Build failed. & pause & exit /b 1)

echo Installing...
set "ROOT=%LOCALAPPDATA%\Rainbarrel"
set "INSTALL=%ROOT%\app"
set "NEW=%ROOT%\app.new"
set "PREV=%ROOT%\app.previous"
set "MODE=installed"
if exist "%INSTALL%\Rainbarrel.exe" set "MODE=updated"
rem Remove the old "PhotoVault" version (earlier name) and its shortcuts. Photos are not touched.
rmdir /s /q "%LOCALAPPDATA%\PhotoVault" 2>nul
powershell -NoProfile -Command "foreach ($dir in @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs'))) { Remove-Item -ErrorAction SilentlyContinue (Join-Path $dir 'PhotoVault.lnk') }"

rem 1) Put the new version next to the current one. The current one is not touched yet.
rmdir /s /q "%NEW%" 2>nul
robocopy "dist\Rainbarrel" "%NEW%" /MIR /NFL /NDL /NJH /NJS /NP >nul
if errorlevel 8 (echo Could not copy the new version. Nothing was changed. & pause & exit /b 1)
if not exist "%NEW%\Rainbarrel.exe" (echo The new version is incomplete. Nothing was changed. & pause & exit /b 1)

rem 2) Swap: current version becomes "app.previous" (kept for rolling back), new version becomes "app".
rmdir /s /q "%PREV%" 2>nul
if exist "%INSTALL%" (
  ren "%INSTALL%" app.previous || (echo Could not replace the program. Is Rainbarrel still open? Nothing was changed. & rmdir /s /q "%NEW%" & pause & exit /b 1)
)
ren "%NEW%" app || (
  echo Could not put the new version in place. Restoring the previous one...
  if exist "%PREV%" ren "%PREV%" app
  pause & exit /b 1
)

rem 3) Shortcuts (re-created; harmless if they already exist).
powershell -NoProfile -ExecutionPolicy Bypass -Command "$sh = New-Object -ComObject WScript.Shell; foreach ($dir in @([Environment]::GetFolderPath('Desktop'), [Environment]::GetFolderPath('Programs'))) { $lnk = $sh.CreateShortcut((Join-Path $dir 'Rainbarrel.lnk')); $lnk.TargetPath = '%INSTALL%\Rainbarrel.exe'; $lnk.WorkingDirectory = '%INSTALL%'; $lnk.IconLocation = '%INSTALL%\Rainbarrel.exe,0'; $lnk.Description = 'Back up photos to the external drive'; $lnk.Save() }" || echo Could not create shortcuts. You can run "%INSTALL%\Rainbarrel.exe" directly.

rmdir /s /q build dist .build-venv 2>nul
del /q Rainbarrel.spec 2>nul
echo.
echo Done! Rainbarrel is %MODE%.
echo  - Desktop shortcut: Rainbarrel
echo  - Start menu: search "Rainbarrel"  (right-click it - Pin to taskbar, if you like)
if "%MODE%"=="updated" echo  - Kept: your settings, history and photos. The previous version is saved; "Roll back Rainbarrel (Windows).bat" switches back to it.
echo You can now delete this download folder. Python is no longer needed.
pause
