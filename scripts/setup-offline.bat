@echo off
setlocal
cd /d "%~dp0.." || exit /b 1
if not exist "wheels\*.whl" (
    echo This is a source ZIP or an incomplete offline ZIP. Get ThermoLab_Offline_vX.Y.Z.zip from GitHub Releases
    echo or run scripts\prepare-offline.bat on an online Windows PC first.
    exit /b 1
)
py -3.12 -c "import sysconfig; raise SystemExit(sysconfig.get_platform() != 'win-amd64')" || (
    echo Windows x64 Python 3.12 and its Python Launcher are required.
    exit /b 1
)
py -3.12 scripts\offline_wheels.py "." || exit /b 1
if not exist ".venv\Scripts\python.exe" (
    py -3.12 -m venv .venv || exit /b 1
)
.venv\Scripts\python.exe -c "import sys, sysconfig; raise SystemExit(sys.version_info[:2] != (3, 12) or sysconfig.get_platform() != 'win-amd64')" || (
    echo Existing .venv is incompatible. Rename only .venv and rerun this script.
    exit /b 1
)
rem Apply the local-only policy to pip and its isolated build subprocesses.
set "PIP_CONFIG_FILE=NUL"
set "PIP_NO_INDEX=1"
rem Relative path has no spaces and resolves from the project root in pip.
set "PIP_FIND_LINKS=wheels"
set "PIP_DISABLE_PIP_VERSION_CHECK=1"
set "PIP_NO_CACHE_DIR=1"
set "PIP_ONLY_BINARY=:all:"
.venv\Scripts\python.exe -m pip --isolated install --upgrade --upgrade-strategy eager --no-index --find-links wheels --no-cache-dir --disable-pip-version-check --only-binary=:all: -c packaging/windows-py312.lock -e ".[test,installer]" || exit /b 1
.venv\Scripts\python.exe -m pip check || exit /b 1
echo.
echo Done. Start with scripts\run.bat or run .venv\Scripts\python.exe -m pytest
exit /b 0
