# OFA 一键安装脚本（Windows 10/11 x64，当前用户，无需管理员）
[CmdletBinding()]
param(
    [string]$InstallDir = '',
    [string]$DataDir = '',
    [int]$Port = 7870,
    [switch]$NoDesktop,
    [switch]$NoShortcuts,
    [switch]$NoOpen,
    [switch]$NoStart
)

$ErrorActionPreference = 'Stop'
try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false) } catch { }

$Source = Join-Path $PSScriptRoot 'app'
if (-not (Test-Path -LiteralPath (Join-Path $Source 'ofa.exe'))) {
    Write-Host '安装包不完整：缺少 app\ofa.exe。请先完整解压 zip 再运行 install.cmd。' -ForegroundColor Red
    exit 1
}
if (-not $InstallDir) { $InstallDir = Join-Path $env:LOCALAPPDATA 'Programs\OFA' }
if (-not $DataDir) { $DataDir = Join-Path $env:USERPROFILE '.ofa' }
$InstallDir = [System.IO.Path]::GetFullPath($InstallDir)
$DataDir = [System.IO.Path]::GetFullPath($DataDir)
$SidecarPort = $Port + 1

function Get-ListenerPid {
    param([int]$LocalPort)
    $conn = Get-NetTCPConnection -State Listen -LocalPort $LocalPort -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($null -eq $conn) { return 0 }
    return [int]$conn.OwningProcess
}

function Stop-OurProcess {
    param([int]$ProcessId, [string]$Root)
    if ($ProcessId -le 0) { return }
    $proc = Get-Process -Id $ProcessId -ErrorAction SilentlyContinue
    if ($null -eq $proc) { return }
    $path = ''
    try { $path = $proc.Path } catch { $path = '' }
    if ($path -and $path.StartsWith($Root, [System.StringComparison]::OrdinalIgnoreCase)) {
        Write-Host ("停止正在运行的旧版本：{0} pid={1}" -f $proc.ProcessName, $ProcessId)
        Stop-Process -Id $ProcessId -Force -ErrorAction SilentlyContinue
        Start-Sleep -Milliseconds 700
    } else {
        throw ("端口 {0} 被其它程序占用（{1} pid={2}，路径 {3}）。请先退出该程序再安装。" -f $Port, $proc.ProcessName, $ProcessId, $path)
    }
}

# ── 1. 停掉旧版本（仅限安装目录内的进程）──────────────────
$pid7870 = Get-ListenerPid $Port
if ($pid7870 -gt 0) { Stop-OurProcess -ProcessId $pid7870 -Root $InstallDir }
$pidSidecar = Get-ListenerPid $SidecarPort
if ($pidSidecar -gt 0) { Stop-OurProcess -ProcessId $pidSidecar -Root $InstallDir }

# 也清理可能有监听但没连上的旧进程（只在安装目录下）
Get-CimInstance Win32_Process -Filter "Name='ofa.exe'" -ErrorAction SilentlyContinue | ForEach-Object {
    try {
        if ($_.ExecutablePath -and $_.ExecutablePath.StartsWith($InstallDir, [System.StringComparison]::OrdinalIgnoreCase)) {
            Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
        }
    } catch { }
}

# ── 2. 复制程序文件 ─────────────────────────────────────
Write-Host "安装到：$InstallDir"
New-Item -ItemType Directory -Force -Path $InstallDir | Out-Null
$robocopy = Start-Process -FilePath 'robocopy.exe' -ArgumentList @('"' + $Source + '"', '"' + $InstallDir + '"', '/E', '/NFL', '/NDL', '/NJH', '/NJS', '/NP') -Wait -PassThru -WindowStyle Hidden
if ($robocopy.ExitCode -ge 8) {
    throw ("复制程序文件失败（robocopy exit={0}）" -f $robocopy.ExitCode)
}
New-Item -ItemType Directory -Force -Path $DataDir | Out-Null

# ── 3. 生成启动脚本与卸载入口 ────────────────────────────
function Quote-Vbs([string]$Text) { return $Text.Replace('"', '""') }

$vbs = @"
Option Explicit
Dim sh
Set sh = CreateObject("WScript.Shell")
sh.Environment("PROCESS")("OFA_DATA_DIR") = "$(Quote-Vbs $DataDir)"
sh.CurrentDirectory = "$(Quote-Vbs $InstallDir)"
sh.Run """$((Quote-Vbs (Join-Path $InstallDir 'ofa.exe')))"" serve --host 127.0.0.1 --port $Port", 0, False
WScript.Sleep 1800
sh.Run "http://127.0.0.1:$Port/"
"@
Set-Content -LiteralPath (Join-Path $InstallDir 'start-ofa.vbs') -Value $vbs -Encoding Unicode

$uninstallPs1 = Join-Path $InstallDir 'uninstall.ps1'
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'uninstall.ps1') -Destination $uninstallPs1 -Force
$uninstallCmd = @"
@echo off
powershell -NoProfile -ExecutionPolicy Bypass -File "%~dp0uninstall.ps1" -InstallDir "$InstallDir" -DataDir "$DataDir" -Port $Port
"@
Set-Content -LiteralPath (Join-Path $InstallDir 'uninstall.cmd') -Value $uninstallCmd -Encoding Default

# ── 4. 快捷方式 ─────────────────────────────────────────
$shell = New-Object -ComObject WScript.Shell
$startMenu = Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\OFA'
if (-not $NoShortcuts) { New-Item -ItemType Directory -Force -Path $startMenu | Out-Null }

function New-Shortcut {
    param([string]$Path, [string]$Target, [string]$Arguments, [string]$Icon)
    $sc = $shell.CreateShortcut($Path)
    $sc.TargetPath = $Target
    $sc.Arguments = $Arguments
    $sc.WorkingDirectory = $InstallDir
    if ($Icon) { $sc.IconLocation = $Icon }
    $sc.Description = 'OFA · One-For-All'
    $sc.Save()
}

$vbsPath = Join-Path $InstallDir 'start-ofa.vbs'
$icon = (Join-Path $InstallDir 'ofa.exe') + ',0'
if (-not $NoShortcuts) {
    New-Shortcut -Path (Join-Path $startMenu 'OFA.lnk') -Target 'wscript.exe' -Arguments ('"' + $vbsPath + '"') -Icon $icon
    New-Shortcut -Path (Join-Path $startMenu '卸载 OFA.lnk') -Target 'wscript.exe' -Arguments ('"' + (Join-Path $InstallDir 'uninstall.vbs') + '"') -Icon $icon
}
if (-not $NoDesktop -and -not $NoShortcuts) {
    $desktop = Join-Path $env:USERPROFILE 'Desktop'
    if (Test-Path -LiteralPath $desktop) {
        New-Shortcut -Path (Join-Path $desktop 'OFA.lnk') -Target 'wscript.exe' -Arguments ('"' + $vbsPath + '"') -Icon $icon
    }
}

# 卸载用隐藏入口（不弹控制台）
$unPsQuoted = Quote-Vbs $uninstallPs1
$unDirQuoted = Quote-Vbs $InstallDir
$unDataQuoted = Quote-Vbs $DataDir
$uninstallVbs = @"
Option Explicit
Dim sh
Set sh = CreateObject("WScript.Shell")
sh.Run "powershell.exe -NoProfile -ExecutionPolicy Bypass -File ""$unPsQuoted"" -InstallDir ""$unDirQuoted"" -DataDir ""$unDataQuoted"" -Port $Port", 0, False
"@
Set-Content -LiteralPath (Join-Path $InstallDir 'uninstall.vbs') -Value $uninstallVbs -Encoding Unicode

# ── 5. 启动并等待就绪 ───────────────────────────────────
Write-Host "数据目录：$DataDir"
if (-not $NoStart) {
    $oldData = $env:OFA_DATA_DIR
    $env:OFA_DATA_DIR = $DataDir
    try {
        Start-Process -FilePath (Join-Path $InstallDir 'ofa.exe') -ArgumentList @('serve', '--host', '127.0.0.1', '--port', "$Port") -WorkingDirectory $InstallDir -WindowStyle Hidden | Out-Null
    } finally {
        if ($null -eq $oldData) { Remove-Item Env:OFA_DATA_DIR -ErrorAction SilentlyContinue } else { $env:OFA_DATA_DIR = $oldData }
    }
    $ready = $false
    for ($i = 0; $i -lt 30; $i++) {
        Start-Sleep -Milliseconds 500
        try {
            $resp = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/api/health" -UseBasicParsing -TimeoutSec 2
            if ($resp.StatusCode -eq 200) { $ready = $true; break }
        } catch { }
    }
    if (-not $ready) {
        Write-Host "服务尚未就绪，请查看日志：$DataDir\logs\ofa.log" -ForegroundColor Yellow
    } elseif (-not $NoOpen) {
        Start-Process "http://127.0.0.1:$Port/"
    }
}

Write-Host ''
Write-Host 'OFA 安装完成。' -ForegroundColor Green
Write-Host "  程序：$InstallDir"
Write-Host "  数据：$DataDir"
Write-Host "  地址：http://127.0.0.1:$Port/"
Write-Host '  开始菜单里可以打开 OFA 或卸载；开机自启在页面「设置 → 启动」里打开。'
