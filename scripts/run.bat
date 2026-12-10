@echo off
setlocal
cd /d "%~dp0.." || exit /b 1
if not exist ".venv\Scripts\python.exe" (
    echo Run scripts\setup.bat first.
    exit /b 1
)
.venv\Scripts\python.exe main.py %*
exit /b %errorlevel%
