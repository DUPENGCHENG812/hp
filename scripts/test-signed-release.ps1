$ErrorActionPreference = 'Stop'
if (!$env:BASE_TAG -or !$env:SIGNING_KEY) {
    Write-Host 'No compatible signed update base has been configured.'
    exit 0
}
if ($env:BASE_TAG -notmatch '^v[0-9]+\.[0-9]+\.[0-9]+$') { throw 'Invalid update base tag.' }
if (!(Test-Path packaging/publisher.json)) { throw 'The installer must pin the signing public key.' }
$temporary = Join-Path $env:RUNNER_TEMP ('ThermoLab-signed-' + [guid]::NewGuid())
New-Item -ItemType Directory $temporary | Out-Null
try {
    $baseVersion = $env:BASE_TAG.Substring(1)
    $baseName = "ThermoLab_Setup_v${baseVersion}_x64.exe"
    gh release download $env:BASE_TAG --repo $env:GITHUB_REPOSITORY --dir $temporary --pattern manifest.json --pattern $baseName
    if ($LASTEXITCODE -ne 0) { throw 'Unable to download the base release assets.' }
    $baseManifest = Join-Path $temporary manifest.json
    $base = Get-Content $baseManifest | ConvertFrom-Json
    $target = Get-Content dist/release/manifest.json | ConvertFrom-Json
    foreach ($key in 'publisher_sha256','python','lock_sha256','platform','protocol','config_schema','data_schema') {
        if (!$base.$key -or $base.$key -ne $target.$key) {
            Write-Host "The declared base differs in $key. Use the full installer."
            exit 0
        }
    }
    $keyFile = Join-Path $temporary publisher.pem
    $openssl = Join-Path $env:ProgramFiles 'Git/usr/bin/openssl.exe'
    $package = Join-Path $temporary "ThermoLab_Update_v${env:VERSION}_x64.zip"
    try {
        Set-Content -LiteralPath $keyFile -Value $env:SIGNING_KEY -Encoding ascii
        Remove-Item Env:SIGNING_KEY
        & .\.build-windows\Scripts\python.exe scripts/build-update.py dist/ThermLab $baseManifest packaging/publisher.json $keyFile $package --openssl $openssl
        if ($LASTEXITCODE -ne 0) { throw 'Update generation or signature verification failed.' }
    } finally {
        Remove-Item -LiteralPath $keyFile -Force -ErrorAction SilentlyContinue
    }
    $arguments = @{
        OfflineZip = "dist/ThermoLab_Offline_v$env:VERSION.zip"
        Installer = "dist/installer/ThermoLab_Setup_v${env:VERSION}_x64.exe"
        BlockNetwork = $true
        Scope = "Installed"
        BaseInstaller = Join-Path $temporary $baseName
        UpdateZip = $package
    }
    .\scripts\test-offline-release.ps1 @arguments
    Copy-Item -LiteralPath $package -Destination dist/release
} finally {
    Remove-Item -LiteralPath $temporary -Recurse -Force
}
