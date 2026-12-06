@echo off
rem romtool entry point: double-click for the menu, or pass arguments.
setlocal enabledelayedexpansion
chcp 65001 >nul 2>&1
set "ROOT=%~dp0"
set "PY=%ROOT%.venv\Scripts\python.exe"
if not exist "%PY%" (
  echo [romtool] Python venv not found: %PY%
  echo [romtool] create it with: D:\Python\Python312\python.exe -m venv "%ROOT%.venv"
  echo [romtool] then: "%PY%" -m pip install -r "%ROOT%requirements.txt"
  pause
  exit /b 1
)
set "PYTHONIOENCODING=utf-8"
set "PYTHONUTF8=1"
set "PYTHONPATH=%ROOT%"
if "%~1"=="" (
  "%PY%" -m romtool menu
  set "RC=!ERRORLEVEL!"
  pause
) else (
  "%PY%" -m romtool %*
  set "RC=!ERRORLEVEL!"
)
exit /b !RC!
