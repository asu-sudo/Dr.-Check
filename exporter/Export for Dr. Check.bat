@echo off
rem Drag an Aspen Plus .apw or .bkp file onto this file to export it for Dr. Check.
if "%~1"=="" (
  echo Drag your Aspen Plus .apw or .bkp file onto "Export for Dr. Check.bat".
  pause
  exit /b
)
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0drcheck_export.ps1" "%~1"
pause
