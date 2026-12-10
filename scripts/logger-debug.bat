@echo off
call "%~dp0run.bat" --logger-debug %*
exit /b %errorlevel%
