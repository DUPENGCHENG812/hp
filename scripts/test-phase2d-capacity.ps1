# Generate a separate synthetic archive on a local Windows disk.
param(
    [Parameter(Mandatory)][string]$DataDirectory,
    [string]$Report,
    [string]$Python,
    [ValidateRange(1, 90)][int]$Days = 90,
    [switch]$EstimateOnly
)
$ErrorActionPreference = 'Stop'
$root = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
if (!$Python) { $Python = Join-Path $root '.venv\Scripts\python.exe' }
$DataDirectory = [IO.Path]::GetFullPath($DataDirectory)
if (!$Report) { $Report = "$DataDirectory-report.json" }
$Report = [IO.Path]::GetFullPath($Report)
$original = $env:PYTHONPATH
try {
    $env:PYTHONPATH = Join-Path $root 'src'
    $arguments = @($DataDirectory, $Report, '--days', $Days, '--channels', 64, '--period', 500, '--uniform-rate')
    if ($EstimateOnly) { $arguments += '--estimate-only' }
    & $Python (Join-Path $PSScriptRoot 'benchmark-phase2d.py') @arguments
    if ($LASTEXITCODE -ne 0) { throw "Capacity test exited with code $LASTEXITCODE." }
} finally {
    $env:PYTHONPATH = $original
}
