@echo off
setlocal
cd /d "%~dp0.." || exit /b 1
if not exist "wheels" (
    echo Missing wheels folder. Unpack the whole package first.
    exit /b 1
)
py -3.12 -m venv .venv || exit /b 1
.venv\Scripts\python.exe -m pip install --no-index --find-links wheels -e ".[test]" || exit /b 1
.venv\Scripts\python.exe -m pip install --no-index --find-links wheels pyinstaller==6.16.0 || exit /b 1
echo.
echo Done. Start with scripts\run.bat, test with .venv\Scripts\python.exe -m pytest
exit /b 0