param([string]$InnoCompiler = '', [string]$Wheelhouse = '')
$ErrorActionPreference = 'Stop'
if ([Environment]::OSVersion.Platform -ne [PlatformID]::Win32NT) {
    throw 'Build the Windows installer on Windows.'
}
if ($Wheelhouse) { $Wheelhouse = (Resolve-Path -LiteralPath $Wheelhouse).Path }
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
    $pipOptions = @()
    if ($Wheelhouse) {
        $pipOptions = @('--no-index', '--find-links', $Wheelhouse, '--no-cache-dir',
                        '--disable-pip-version-check', '--only-binary=:all:')
    }
    & $python -m pip install @pipOptions -c packaging/windows-py312.lock '.[test,installer]'
    if ($LASTEXITCODE -ne 0) { throw 'Dependency installation failed.' }
    & $python -m pytest -q
    if ($LASTEXITCODE -ne 0) { throw 'Tests failed.' }
    $version = & $python -c "import importlib.metadata as m; print(m.version('hp-atp'))"
    if ($LASTEXITCODE -ne 0 -or !$version) { throw 'Unable to read project version.' }
    $stamp = '.build-windows\build-revision.json'
    & $python scripts/stamp-build.py $stamp
    if ($LASTEXITCODE -ne 0) { throw 'Build metadata generation failed.' }
    $metadata = Get-Content -LiteralPath $stamp | ConvertFrom-Json
    $appId = "$version-$($metadata.git_commit.Substring(0, 12))"
    & $python -m PyInstaller --noconfirm --clean --onedir --windowed --exclude-module pytest --exclude-module PyInstaller --name ThermLab --paths src --collect-data hp_atp --collect-submodules ctREFPROP --add-data "${stamp}:hp_atp/defaults" main.py
    if ($LASTEXITCODE -ne 0) { throw 'PyInstaller failed.' }
    Copy-Item -LiteralPath $stamp -Destination dist/ThermLab/build.json
    & $python -m PyInstaller --noconfirm --onefile --windowed --name Launcher --paths src launcher.py
    if ($LASTEXITCODE -ne 0) { throw 'Launcher build failed.' }
    if (Test-Path -LiteralPath packaging/publisher.json) {
        Copy-Item -LiteralPath packaging/publisher.json -Destination dist/publisher.json
    } else {
        Set-Content -LiteralPath dist/publisher.json -Value 'null' -Encoding ascii
    }
    & $InnoCompiler "/DAppVersion=$version" "/DVersionId=$appId" packaging\ThermLab.iss
    if ($LASTEXITCODE -ne 0) { throw 'Inno Setup failed.' }
    Get-Item "dist\installer\ThermoLab_Setup_v${version}_x64.exe"
} finally {
    Pop-Location
}
