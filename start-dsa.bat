@echo off
setlocal
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0scripts\start-dsa.ps1"
set "TSP_EXIT=%ERRORLEVEL%"
if not "%TSP_EXIT%"=="0" pause
exit /b %TSP_EXIT%
