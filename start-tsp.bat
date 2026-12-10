@echo off
setlocal
set "TSP_TOOLS=%~dp0.venv\tools"
if exist "%TSP_TOOLS%\" (
    set "PATH=%TSP_TOOLS%;%PATH%"
    set "UV_PYTHON_INSTALL_DIR=%TSP_TOOLS%\python"
    set "UV_CACHE_DIR=%~dp0.venv\cache\uv"
    set "npm_config_store_dir=%~dp0.venv\cache\pnpm"
)
set "UV_PYTHON=3.12"
powershell.exe -NoProfile -ExecutionPolicy Bypass -File "%~dp0dev.ps1" -Local -StartOpenD
set "TSP_EXIT=%ERRORLEVEL%"
if not "%TSP_EXIT%"=="0" pause
exit /b %TSP_EXIT%
