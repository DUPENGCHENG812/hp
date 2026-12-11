param(
    [Parameter(Mandatory)][string]$OfflineZip,
    [Parameter(Mandatory)][string]$Installer,
    [switch]$BlockNetwork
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
    if ($process.ExitCode -ne 0) { throw "$File exited with code $($process.ExitCode)" }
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
$work = Join-Path ([IO.Path]::GetTempPath()) ('ThermoLab release ' + [guid]::NewGuid())
$rules = @()
$disabledProfiles = @()
$restoreLocalAppData = $env:LOCALAPPDATA
$restorePath = $env:Path
$restorePythonHome = $env:PYTHONHOME
$restorePythonPath = $env:PYTHONPATH
try {
    $portable = Join-Path $work 'Offline'
    $installed = Join-Path $work 'Program Files'
    Expand-Archive -LiteralPath $OfflineZip -DestinationPath $portable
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
    if (Test-RemoteTcp $address) { throw 'Windows can still reach the Internet.' }
    Write-Host 'External TCP probe blocked. Starting installation tests.'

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

        $env:LOCALAPPDATA = Join-Path $work 'User AppData'
        New-Item -ItemType Directory -Path $env:LOCALAPPDATA | Out-Null
        $env:Path = "$env:SystemRoot\System32;$env:SystemRoot"
        Remove-Item Env:PYTHONHOME, Env:PYTHONPATH -ErrorAction SilentlyContinue
        $installerArgs = @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART', "/DIR=""$installed""")
        Start-Checked $Installer $installerArgs
        $exe = Join-Path $installed 'ThermLab.exe'
        Start-Checked $exe @('--smoke-test')
        Start-Checked $exe @('--archive-smoke-test')
        $installedFixtures = Add-UpgradeFixtures (Join-Path $env:LOCALAPPDATA 'ThermLab')
        Start-Checked $Installer $installerArgs
        Start-Checked $exe @('--smoke-test')
        Start-Checked $exe @('--archive-smoke-test')
        Assert-UpgradeFixtures $installedFixtures
    } finally {
        Pop-Location
    }
    if (Test-RemoteTcp $address) { throw 'Network access returned during the offline tests.' }
    Write-Host 'Offline ZIP and EXE opened the dashboard and verified SQLite/Parquet. Both preserved the upgrade fixtures.'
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
    $uninstaller = Join-Path $work 'Program Files\unins000.exe'
    if (Test-Path -LiteralPath $uninstaller) {
        Start-Checked $uninstaller @('/VERYSILENT', '/SUPPRESSMSGBOXES', '/NORESTART')
    }
    if (Test-Path -LiteralPath $work) {
        Remove-Item -LiteralPath $work -Recurse -Force
    }
}
