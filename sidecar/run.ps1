# OFA sidecar 启动脚本（PowerShell）
#
#   ./run.ps1                # 默认 127.0.0.1:7871
#   ./run.ps1 -Port 7872     # 换端口
#   ./run.ps1 -Release:$false
#
# 依赖：cargo 在 PATH 上；本机约定的 CARGO_HOME 为 E:/rust/cargo。

[CmdletBinding()]
param(
    [int]$Port = 0,
    [switch]$Release = $true,
    [string]$CargoHome = "E:/rust/cargo"
)

$ErrorActionPreference = "Stop"
$scriptDir = Split-Path -Parent $MyInvocation.MyCommand.Path
Set-Location $scriptDir

if ($CargoHome -and (Test-Path $CargoHome)) {
    $env:CARGO_HOME = $CargoHome
}

$profileArg = if ($Release) { "--release" } else { "" }
$binary = if ($Release) { "target/release/ofa-sidecar.exe" } else { "target/debug/ofa-sidecar.exe" }

if (-not (Test-Path $binary)) {
    Write-Host "[run] 构建 $binary ..."
    if ($profileArg) { cargo build --release } else { cargo build }
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
}

$args = @()
if ($Port -gt 0) { $args += @("--port", "$Port") }

Write-Host "[run] 启动 $binary $($args -join ' ')"
& ".\$binary" @args
exit $LASTEXITCODE
