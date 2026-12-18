@echo off
title Rainbarrel
cd /d "%~dp0"
where py >nul 2>nul && (set PY=py -3) || (set PY=python)
%PY% --version >nul 2>nul
if errorlevel 1 (
  echo Python is not installed.
  echo Install it from https://www.python.org/downloads/  ^(tick "Add python.exe to PATH"^), then run this again.
  pause
  exit /b 1
)
if not exist ".venv\Scripts\python.exe" (
  echo First run: setting up Rainbarrel. This takes a minute...
  %PY% -m venv .venv || (pause & exit /b 1)
  ".venv\Scripts\python.exe" -m pip install --quiet --no-cache-dir --upgrade pip
  ".venv\Scripts\python.exe" -m pip install --quiet --no-cache-dir -r requirements.txt || (echo Setup failed. & pause & exit /b 1)
)
".venv\Scripts\python.exe" -m rainbarrel
pause
