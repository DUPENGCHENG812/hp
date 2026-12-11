param([Parameter(Mandatory)][string]$Installer)
$ErrorActionPreference = 'Stop'
if ($env:RUNNER_ENVIRONMENT -ne 'github-hosted') {
    throw 'This test creates an isolated local account on a disposable GitHub-hosted runner.'
}
$fixtureId = [guid]::NewGuid().ToString('N').Substring(0, 8)
$userName = "TL$fixtureId"
$password = ConvertTo-SecureString (([guid]::NewGuid().ToString('N')) + '!aZ9') -AsPlainText -Force
$root = Join-Path $env:PUBLIC "ThermoLab-$fixtureId"
$account = New-LocalUser -Name $userName -Password $password -AccountNeverExpires
try {
    $usersGroup = [Security.Principal.SecurityIdentifier]::new('S-1-5-32-545')
    if (!(Get-LocalGroupMember -SID $usersGroup | Where-Object { $_.SID -eq $account.SID })) {
        Add-LocalGroupMember -SID $usersGroup -Member $account
    }
    New-Item -Path $root -ItemType Directory | Out-Null
    & icacls.exe $root /grant ("*" + $account.SID.Value + ':(OI)(CI)M') | Out-Null
    if ($LASTEXITCODE -ne 0) { throw 'Could not grant the test account access to its fixture.' }
    Copy-Item -LiteralPath $Installer -Destination (Join-Path $root setup.exe)
    $worker = Join-Path $root install-test.ps1
    Set-Content -LiteralPath $worker -Encoding utf8BOM -Value @'
$ErrorActionPreference = "Stop"
Start-Transcript -Path (Join-Path $PSScriptRoot test.log)
try {
    $identity = [Security.Principal.WindowsIdentity]::GetCurrent()
    if ([Security.Principal.WindowsPrincipal]::new($identity).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {
        throw "The acceptance process has administrator rights."
    }
    $env:Path = "$env:SystemRoot\System32"
    $env:TEMP = Join-Path $PSScriptRoot Temp
    $env:TMP = $env:TEMP
    $env:QT_QPA_PLATFORM = "offscreen"
    New-Item -Path $env:TEMP -ItemType Directory | Out-Null
    Remove-Item Env:PYTHONHOME, Env:PYTHONPATH -ErrorAction SilentlyContinue
    if (Get-Command python.exe,py.exe -ErrorAction SilentlyContinue) { throw "Python is on the test user's PATH." }

    function Assert-Exit($file, $options) {
        $child = Start-Process -FilePath $file -ArgumentList $options -Wait -PassThru
        if ($child.ExitCode -ne 0) { throw "$file exited with code $($child.ExitCode)" }
    }

    $profileKey = "HKLM:\SOFTWARE\Microsoft\Windows NT\CurrentVersion\ProfileList\$($identity.User.Value)"
    $profile = (Get-ItemProperty -LiteralPath $profileKey).ProfileImagePath
    if (!$profile -or !(Test-Path -LiteralPath $profile)) { throw "The standard-user profile was not loaded." }
    $env:USERPROFILE = $profile
    $env:LOCALAPPDATA = Join-Path $profile "AppData\Local"
    $env:APPDATA = Join-Path $profile "AppData\Roaming"
    foreach ($directory in $env:LOCALAPPDATA, $env:APPDATA) {
        New-Item -Path $directory -ItemType Directory -Force | Out-Null
    }
    $program = Join-Path $PSScriptRoot "ThermoLab 実験 中文"
    $flags = @("/VERYSILENT", "/SUPPRESSMSGBOXES", "/NORESTART")
    $setup = Join-Path $PSScriptRoot setup.exe
    $setupLog = Join-Path $PSScriptRoot setup.log
    Assert-Exit $setup ($flags + "/DIR=""$program""" + "/LOG=""$setupLog""")
    Assert-Exit (Join-Path $program Launcher.exe) @("--smoke-test")
    $runtime = Join-Path $env:LOCALAPPDATA "ThermLab/runtime"
    if (!(Test-Path -LiteralPath $runtime)) { throw "The standard user's runtime was not created." }
    $marker = Join-Path $runtime data-preservation-test.txt
    Set-Content -LiteralPath $marker -Value "Synthetic fixture"
    Assert-Exit (Join-Path $program unins000.exe) $flags
    if (!(Test-Path -LiteralPath $marker)) { throw "Uninstall removed standard-user data." }
    Write-Host "Standard-user install, launch and uninstall with Python absent from PATH passed."
} catch {
    Write-Host $_
    exit 1
} finally {
    Stop-Transcript
}
'@
    $credential = [pscredential]::new("$env:COMPUTERNAME\$userName", $password)
    $shell = Join-Path $env:SystemRoot 'System32\WindowsPowerShell\v1.0\powershell.exe'
    $arguments = @('-NoProfile', '-ExecutionPolicy', 'Bypass', "-File ""$worker""")
    $process = Start-Process -FilePath $shell -Credential $credential -LoadUserProfile -WorkingDirectory $root -PassThru -ArgumentList $arguments
    if (!$process.WaitForExit(120000)) {
        & taskkill.exe /PID $process.Id /T /F | Out-Null
        throw 'The standard-user installer test timed out.'
    }
    $log = Join-Path $root test.log
    if (Test-Path -LiteralPath $log) { Get-Content -LiteralPath $log -Tail 35 | Write-Host }
    if ($process.ExitCode -ne 0 -or !(Test-Path -LiteralPath $log)) {
        $setupLog = Join-Path $root setup.log
        if (Test-Path -LiteralPath $setupLog) { Get-Content -LiteralPath $setupLog -Tail 45 | Write-Host }
        throw "The standard-user installer test failed with code $($process.ExitCode)."
    }
} finally {
    Remove-LocalUser -Name $userName
    if (Test-Path -LiteralPath $root) { Remove-Item -LiteralPath $root -Force -Recurse }
}
