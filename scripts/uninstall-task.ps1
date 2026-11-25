<#
.SYNOPSIS
    取消 OFA 登录自启（删除计划任务）。

.DESCRIPTION
        powershell -ExecutionPolicy Bypass -File dist\scripts\uninstall-task.ps1
        powershell -ExecutionPolicy Bypass -File dist\scripts\uninstall-task.ps1 -StopProcess

    只删除计划任务，不动 dist\ 与数据目录。加 -StopProcess 时顺带停掉当前正在跑的服务
    （等价于再跑一次 start.ps1 -Stop）。

    注意：本脚本是 PowerShell 5.1 兼容写法——不使用 `&&`、`||`、`??`、三元运算符。

.PARAMETER TaskName
    任务名，默认 OFA-Local-Service（与 install-task.ps1 一致）。

.PARAMETER StopProcess
    删除任务后，再停止监听该端口的进程。

.PARAMETER Port
    配合 -StopProcess 使用，默认 7870。

.PARAMETER Dist
    dist 目录；缺省按脚本位置自动探测（用于找同目录的 start.ps1）。
#>
[CmdletBinding()]
param(
    [string]$TaskName = 'OFA-Local-Service',
    [switch]$StopProcess,
    [int]$Port = 7870,
    [string]$Dist = ''
)

$ErrorActionPreference = 'Continue'
# 统一按 UTF-8 输出：否则重定向到文件时中文会变乱码。
try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false) } catch { }

$output = & schtasks /Query /TN $TaskName 2>$null
$exists = $LASTEXITCODE -eq 0
if (-not $exists) {
    Write-Host "计划任务 $TaskName 不存在，无需删除。" -ForegroundColor Yellow
} else {
    & schtasks /Delete /TN $TaskName /F
    if ($LASTEXITCODE -ne 0) {
        Write-Host "删除计划任务失败（exit $LASTEXITCODE）。" -ForegroundColor Red
        Write-Host '若提示权限不足，用管理员 PowerShell 重跑。' -ForegroundColor Red
        exit $LASTEXITCODE
    }
    Write-Host "已删除计划任务：$TaskName" -ForegroundColor Green
}

if ($StopProcess) {
    if (-not $Dist) {
        $Dist = Split-Path -Parent $PSScriptRoot
    }
    $startScript = Join-Path $Dist 'scripts\start.ps1'
    if (Test-Path -LiteralPath $startScript) {
        & powershell.exe -NoProfile -ExecutionPolicy Bypass -File $startScript -Stop -Port $Port
    } else {
        Write-Host "找不到 $startScript，跳过停止进程；可手动结束监听 $Port 的进程。" -ForegroundColor Yellow
    }
} else {
    Write-Host '（正在运行的服务不会被这个脚本停止；需要的话加 -StopProcess）' -ForegroundColor DarkGray
}
