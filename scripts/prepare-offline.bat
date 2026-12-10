@echo off
setlocal
cd /d "%~dp0.." || exit /b 1
py -3.12 "%~dp0prepare-offline.py" %*
exit /b %errorlevel%
