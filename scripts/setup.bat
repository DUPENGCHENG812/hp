@echo off
setlocal
cd /d "%~dp0.." || exit /b 1
py -3.12 -m venv .venv || exit /b 1
.venv\Scripts\python.exe -m pip install -e ".[test]"
exit /b %errorlevel%
