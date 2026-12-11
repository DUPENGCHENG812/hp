param(
    [Parameter(Mandatory)][string]$OfflineZip,
    [Parameter(Mandatory)][string]$Installer,
    [switch]$BlockNetwork,
    [string]$BaseInstaller,
    [string]$UpdateZip,
    [string]$ScreenshotDirectory,
    [string]$LegacyInstaller,
    [ValidateSet("Both", "Portable", "Installed", "Update")][string]$Scope = "Both"
)
$ErrorActionPreference = 'Stop'
if ($BlockNetwork -and $env:RUNNER_ENVIRONMENT -ne 'github-hosted') {
    throw 'The network block is for disposable GitHub-hosted Windows runners. For local validation, disconnect Windows and omit -BlockNetwork.'
}

function Invoke-Checked {
    param([string]$File, [string[]]$Arguments)
    & $File @Arguments
    if ($LASTEXITCODE -ne 0) { throw "$File exited with code $LASTEXITCODE" }
}

function Start-Checked {
    param([string]$File, [string[]]$Arguments)
    $process = Start-Process -FilePath $File -ArgumentList $Arguments -PassThru -Wait
    if ($process.ExitCode -ne 0) {
        $log = $Arguments | Where-Object { $_ -like '/LOG=*' } | Select-Object -First 1
        if ($log) {
            $logPath = $log.Substring(5).Trim('"')
            if (Test-Path -LiteralPath $logPath) { Get-Content -LiteralPath $logPath -Tail 45 | Write-Host }
        }
        $smokeError = Join-Path $env:TEMP 'thermolab-launcher-smoke-error.txt'
        if (Test-Path -LiteralPath $smokeError) { Get-Content -LiteralPath $smokeError | Write-Host }
        $appLog = Join-Path $env:LOCALAPPDATA 'ThermLab/runtime/logs/hp-atp.log'
        if (Test-Path -LiteralPath $appLog) { Get-Content -LiteralPath $appLog -Tail 30 | Write-Host }
        throw "$File exited with code $($process.ExitCode)"
    }
}

function Test-RemoteTcp {
    param([string]$Address)
    $client = [Net.Sockets.TcpClient]::new()
    try {
        $attempt = $client.BeginConnect($Address, 443, $null, $null)
        if (!$attempt.AsyncWaitHandle.WaitOne(4000)) { return $false }
        $client.EndConnect($attempt)
        return $true
    } catch [Net.Sockets.SocketException] {
        return $false
    } finally {
        $client.Dispose()
    }
}

function Add-UpgradeFixtures {
    param([string]$Root)
    $runtime = Join-Path $Root 'runtime'
    $data = Join-Path $runtime 'data'
    New-Item -ItemType Directory -Path $data -Force | Out-Null
    $config = Join-Path $runtime 'settings.json'
    $record = Join-Path $data 'release-test-record.csv'
    Copy-Item 'src/hp_atp/defaults/default.json' $config
    Set-Content -LiteralPath $record -Value 'time,synthetic_fixture' -Encoding ASCII
    return Get-FileHash -LiteralPath $config, $record
}

function Assert-UpgradeFixtures {
    param($Fixtures)
    foreach ($item in $Fixtures) {
        if ((Get-FileHash -LiteralPath $item.Path).Hash -ne $item.Hash) {
            throw "An upgrade changed $($item.Path)"
        }
    }
}

$Installer = (Resolve-Path -LiteralPath $Installer).Path
if ($BaseInstaller) { $BaseInstaller = (Resolve-Path -LiteralPath $BaseInstaller).Path }
if ($LegacyInstaller) { $LegacyInstaller = (Resolve-Path -LiteralPath $LegacyInstaller).Path }
if ($UpdateZip) { $UpdateZip = (Resolve-Path -LiteralPath $UpdateZip).Path }
$opensslCommand = Get-Command openssl.exe -ErrorAction SilentlyContinue
$openssl = if ($opensslCommand) { $opensslCommand.Source } else { Join-Path $env:ProgramFiles 'Git/usr/bin/openssl.exe' }
$checker = Join-Path $PSScriptRoot 'check-installed-update.py'
$checkerPython = Join-Path $PSScriptRoot '..\.build-windows\Scripts\python.exe'
$testRoot = if ($env:RUNNER_TEMP) { $env:RUNNER_TEMP } else { [IO.Path]::GetTempPath() }
$work = Join-Path $testRoot ('TL-' + [guid]::NewGuid().ToString('N').Substring(0, 8))
$rules = @()
$disabledProfiles = @()
$restoreLocalAppData = $env:LOCALAPPDATA
$restorePath = $env:Path
$restorePythonHome = $env:PYTHONHOME
$restorePythonPath = $env:PYTHONPATH
try {
    $portable = Join-Path $work 'Offline'
    $installed = Join-Path $work 'ThermoLab 实验 日本語'
    if ($Scope -in "Both", "Portable") {
        Expand-Archive -LiteralPath $OfflineZip -DestinationPath $portable
    }
    if ($Scope -ne "Portable" -and $ScreenshotDirectory) {
        New-Item -ItemType Directory -Path $ScreenshotDirectory -Force | Out-Null
        try {
            & (Join-Path $PSScriptRoot 'capture-installer.ps1') -Installer $Installer -Output (Join-Path $ScreenshotDirectory 'phase-d-windows-installer.png')
        } catch { Write-Warning $_ }
    }
    $address = '1.1.1.1'
    if ($BlockNetwork) {
        $address = Resolve-DnsName github.com -Type A | Where-Object IPAddress | Select-Object -First 1 -ExpandProperty IPAddress
        if (!(Test-RemoteTcp $address)) { throw 'The online control probe failed before isolation.' }
        $disabledProfiles = @(Get-NetFirewallProfile | Where-Object Enabled -eq False | Select-Object -ExpandProperty Name)
        foreach ($profile in $disabledProfiles) {
            Set-NetFirewallProfile -Name $profile -Enabled True
        }
        foreach ($direction in 'Inbound', 'Outbound') {
            $rule = 'ThermoLabRelease-' + [guid]::NewGuid()
            New-NetFirewallRule -Name $rule -DisplayName $rule -Direction $direction -Action Block -Profile Any | Out-Null
            $rules += $rule
        }
    }
    $isolationRequired = $Scope -ne "Update" -or $BlockNetwork
    if ($isolationRequired) {
        if (Test-RemoteTcp $address) { throw 'Windows can still reach the Internet.' }
        Write-Host 'External TCP probe blocked. Starting installation tests.'
    }

    if ($Scope -in "Both", "Portable") {
        Push-Location -LiteralPath $portable
        try {
            Invoke-Checked '.\scripts\setup-offline.bat'
            Invoke-Checked '.\scripts\run.bat' @('--smoke-test')
            Invoke-Checked '.\scripts\run.bat' @('--archive-smoke-test')
            $portableFixtures = Add-UpgradeFixtures $portable
            Invoke-Checked '.\scripts\setup-offline.bat'
            Invoke-Checked '.\scripts\run.bat' @('--smoke-test')
            Invoke-Checked '.\scripts\run.bat' @('--archive-smoke-test')
            Assert-UpgradeFixtures $portableFixtures

        } finally { Pop-Location }
    }
    if ($Scope -in "Both", "Installed", "Update") {
        $env:LOCALAPPDATA = Join-Path $work 'User AppData'
        New-Item -ItemType Directory -Path $env:LOCALAPPDATA | Out-Null
        $env:Path = "$env:SystemRoot\System32;$env:SystemRoot"
        Remove-Item Env:PYTHONHOME, Env:PYTHONPATH -ErrorAction SilentlyContinue
        $setupLog = Join-Path $work 'inno-setup.log'
        $installerArgs = @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', "/DIR=""$installed""", "/LOG=""$setupLog""")
        if ($LegacyInstaller) {
            Start-Checked $Installer $installerArgs
            Start-Checked (Join-Path $installed 'Launcher.exe') @('--smoke-test')
            Start-Checked (Join-Path $installed 'unins000.exe') @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART')
            $env:LOCALAPPDATA = Join-Path $work 'Upgrade AppData'
            New-Item -ItemType Directory -Path $env:LOCALAPPDATA | Out-Null
            Start-Checked $LegacyInstaller $installerArgs
            Start-Checked (Join-Path $installed 'ThermLab.exe') @('--smoke-test')
            $legacyFixtures = Add-UpgradeFixtures (Join-Path $env:LOCALAPPDATA 'ThermLab')
            Start-Checked $Installer $installerArgs
            Assert-UpgradeFixtures $legacyFixtures
        } elseif ($BaseInstaller) { Start-Checked $BaseInstaller $installerArgs }
        else { Start-Checked $Installer $installerArgs }
        $exe = Join-Path $installed 'Launcher.exe'
        Start-Checked $exe @('--smoke-test')
        Start-Checked $exe @('--archive-smoke-test')
        $userRoot = Join-Path $env:LOCALAPPDATA 'ThermLab'
        $installedFixtures = Add-UpgradeFixtures $userRoot
        if ($ScreenshotDirectory) {
            $env:THERMOLAB_SMOKE_SCREENSHOTS = $ScreenshotDirectory
            try { Start-Checked $exe @('--smoke-test') }
            finally { Remove-Item Env:THERMOLAB_SMOKE_SCREENSHOTS -ErrorAction SilentlyContinue }
        }
        if ($Scope -in "Both", "Update") {
            try {
                if ($ScreenshotDirectory) { $env:THERMOLAB_SMOKE_SCREENSHOTS = $ScreenshotDirectory }
                if ($UpdateZip) {
                    Invoke-Checked $checkerPython @($checker, $installed, $userRoot, $UpdateZip)
                } else {
                    Invoke-Checked $checkerPython @($checker, $installed, $userRoot, '--fixture', $openssl)
                }
            } finally { Remove-Item Env:THERMOLAB_SMOKE_SCREENSHOTS -ErrorAction SilentlyContinue }
        }
        Assert-UpgradeFixtures $installedFixtures
        Start-Checked $Installer $installerArgs
        Start-Checked $exe @('--smoke-test')
        Start-Checked $exe @('--archive-smoke-test')
        Assert-UpgradeFixtures $installedFixtures
        Start-Checked (Join-Path $installed 'unins000.exe') @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART')
        Assert-UpgradeFixtures $installedFixtures
        if (Test-Path -LiteralPath $exe) { throw 'Uninstall left the launcher in place.' }
    }
    if ($isolationRequired -and (Test-RemoteTcp $address)) { throw 'Network access returned during the offline tests.' }
    Write-Host "Verification scope $Scope completed. Startup, data preservation and selected deployment checks passed."
} finally {
    $env:LOCALAPPDATA = $restoreLocalAppData
    $env:Path = $restorePath
    $env:PYTHONHOME = $restorePythonHome
    $env:PYTHONPATH = $restorePythonPath
    foreach ($rule in $rules) {
        Remove-NetFirewallRule -Name $rule -ErrorAction Continue
    }
    foreach ($profile in $disabledProfiles) {
        Set-NetFirewallProfile -Name $profile -Enabled False -ErrorAction Continue
    }
    $uninstaller = Join-Path $installed 'unins000.exe'
    if (Test-Path -LiteralPath $uninstaller) {
        Start-Checked $uninstaller @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART')
    }
    if (Test-Path -LiteralPath $work) {
        Remove-Item -LiteralPath $work -Recurse -Force
    }
}
