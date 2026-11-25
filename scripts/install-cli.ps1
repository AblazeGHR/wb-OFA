# install-cli.ps1 - register the `ofa` CLI into a PATH directory.
# Usage:
#   powershell -ExecutionPolicy Bypass -File scripts\install-cli.ps1
#   powershell -ExecutionPolicy Bypass -File scripts\install-cli.ps1 -Uninstall
# Default BinDir is the npm global bin, already on PATH on this machine.
[CmdletBinding()]
param(
    [switch]$Uninstall,
    [string]$BinDir = 'D:\node_npm\node_global'
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$CmdPath = Join-Path $BinDir 'ofa.cmd'
$ShPath = Join-Path $BinDir 'ofa'

if ($Uninstall) {
    foreach ($path in @($CmdPath, $ShPath)) {
        if (Test-Path -LiteralPath $path) {
            Remove-Item -LiteralPath $path -Force
            Write-Host "removed $path"
        }
    }
    exit 0
}

if (-not (Test-Path -LiteralPath $BinDir)) {
    New-Item -ItemType Directory -Force -Path $BinDir | Out-Null
}

$cmd = @"
@echo off
setlocal
set "OFA_ROOT=$Root"
set "OFA_PY=%OFA_ROOT%\server\.venv\Scripts\python.exe"
if not exist "%OFA_PY%" set "OFA_PY=E:\software\miniforge\python.exe"
set "PYTHONPATH=%OFA_ROOT%\server"
if exist "%OFA_ROOT%\dist\sidecar\ofa-sidecar.exe" (
  set "OFA_SIDECAR_BIN=%OFA_ROOT%\dist\sidecar\ofa-sidecar.exe"
) else (
  set "OFA_SIDECAR_BIN=%OFA_ROOT%\sidecar\target\release\ofa-sidecar.exe"
)
"%OFA_PY%" -m ofa.cli %*
exit /b %ERRORLEVEL%
"@

$unixRoot = $Root -replace '\\', '/'
$sh = @"
#!/usr/bin/env bash
set -euo pipefail
root="$unixRoot"
py="`$root/server/.venv/Scripts/python.exe"
if [ ! -x "`$py" ]; then py="E:/software/miniforge/python.exe"; fi
export PYTHONPATH="`$root/server"
if [ -f "`$root/dist/sidecar/ofa-sidecar.exe" ]; then
  export OFA_SIDECAR_BIN="`$root/dist/sidecar/ofa-sidecar.exe"
fi
exec "`$py" -m ofa.cli "`$@"
"@

Set-Content -LiteralPath $CmdPath -Value $cmd -Encoding ASCII
[System.IO.File]::WriteAllText($ShPath, ($sh -replace "`r`n", "`n"), (New-Object System.Text.UTF8Encoding($false)))

Write-Host "installed: $CmdPath"
Write-Host "installed: $ShPath"
$pathDirs = ($env:PATH -split ';') | ForEach-Object { $_.TrimEnd('\') }
if (-not ($pathDirs -contains $BinDir.TrimEnd('\'))) {
    Write-Warning "$BinDir is not on PATH; add it to the user PATH."
} else {
    Write-Host "PATH already contains $BinDir"
}
Write-Host "try: ofa --help"
