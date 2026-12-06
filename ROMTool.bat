@echo off
rem Root entry point: the tool lives in tool\, the ROMs and projects in roms\ (and here).
setlocal
set "TOOL=%~dp0tool\ROMTool.bat"
if not exist "%TOOL%" (
  echo [romtool] tool\ROMTool.bat is missing - is this the right folder?
  pause
  exit /b 1
)
call "%TOOL%" %*
exit /b %ERRORLEVEL%
