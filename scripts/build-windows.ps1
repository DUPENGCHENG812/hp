param([string]$InnoCompiler = '')
$ErrorActionPreference = 'Stop'
if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) {
    throw 'Build the Windows installer on Windows.'
}
Push-Location (Join-Path $PSScriptRoot '..')
try {
    if (!$InnoCompiler) {
        $command = Get-Command ISCC.exe -ErrorAction SilentlyContinue
        if ($command) { $InnoCompiler = $command.Source }
        else { $InnoCompiler = Join-Path ${env:ProgramFiles(x86)} 'Inno Setup 6\ISCC.exe' }
    }
    if (!(Test-Path $InnoCompiler -PathType Leaf)) { throw 'Install Inno Setup 6 or pass -InnoCompiler.' }
    $buildEnv = '.\.build-windows'
    py -3.12 -m venv $buildEnv
    if ($LASTEXITCODE -ne 0) { throw 'Python 3.12 environment creation failed.' }
    $python = Join-Path $buildEnv 'Scripts\python.exe'
    & $python -m pip install '.[test]' 'pyinstaller==6.16.0'
    if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed.' }
    & $python -m pytest -q
    if ($LASTEXITCODE -ne 0) { throw 'Tests failed.' }
    $version = & $python -c "import importlib.metadata as m; print(m.version('hp-atp'))"
    if ($LASTEXITCODE -ne 0 -or !$version) { throw 'Unable to read project version.' }
    & $python -m PyInstaller --noconfirm --clean --onedir --windowed --name ThermLab --paths src --collect-data hp_atp --collect-submodules ctREFPROP main.py
    if ($LASTEXITCODE -ne 0) { throw 'PyInstaller failed.' }
    & $InnoCompiler "/DAppVersion=$version" packaging\ThermLab.iss
    if ($LASTEXITCODE -ne 0) { throw 'Inno Setup failed.' }
    Get-Item dist\installer\ThermLab_Setup.exe
} finally {
    Pop-Location
}
