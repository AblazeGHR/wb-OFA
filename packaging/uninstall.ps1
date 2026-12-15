# OFA 卸载脚本：停止服务、删除快捷方式与程序目录；默认保留账号数据
[CmdletBinding()]
param(
    [string]$InstallDir = '',
    [string]$DataDir = '',
    [int]$Port = 7870,
    [switch]$RemoveData
)

$ErrorActionPreference = 'Continue'
try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false) } catch { }

if (-not $InstallDir) { $InstallDir = Join-Path $env:LOCALAPPDATA 'Programs\OFA' }
$InstallDir = [System.IO.Path]::GetFullPath($InstallDir)
if (-not $DataDir) { $DataDir = Join-Path $env:USERPROFILE '.ofa' }
$DataDir = [System.IO.Path]::GetFullPath($DataDir)

function Stop-UnderInstall([int]$LocalPort) {
    $conn = Get-NetTCPConnection -State Listen -LocalPort $LocalPort -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($null -eq $conn) { return }
    $proc = Get-Process -Id $conn.OwningProcess -ErrorAction SilentlyContinue
    if ($null -eq $proc) { return }
    $path = ''
    try { $path = $proc.Path } catch { $path = '' }
    if ($path -and $path.StartsWith($InstallDir, [System.StringComparison]::OrdinalIgnoreCase)) {
        Stop-Process -Id $proc.Id -Force -ErrorAction SilentlyContinue
        Write-Host ("已停止 {0} pid={1}" -f $proc.ProcessName, $proc.Id)
    }
}

Stop-UnderInstall $Port
Stop-UnderInstall ($Port + 1)
Get-CimInstance Win32_Process -Filter "Name='ofa.exe' OR Name='ofa-sidecar.exe'" -ErrorAction SilentlyContinue | ForEach-Object {
    try {
        if ($_.ExecutablePath -and $_.ExecutablePath.StartsWith($InstallDir, [System.StringComparison]::OrdinalIgnoreCase)) {
            Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue
        }
    } catch { }
}

# 只删除指向本安装目录的登录自启项
try {
    $value = (Get-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run' -Name 'OFA' -ErrorAction SilentlyContinue).OFA
    if ($value -and ($value -like "*$InstallDir*" -or $value -like '*\.ofa\autostart.vbs*')) {
        Remove-ItemProperty -Path 'HKCU:\Software\Microsoft\Windows\CurrentVersion\Run' -Name 'OFA' -ErrorAction SilentlyContinue
        Write-Host '已移除开机自启项'
    }
} catch { }

$shortcuts = @(
    (Join-Path $env:APPDATA 'Microsoft\Windows\Start Menu\Programs\OFA'),
    (Join-Path $env:USERPROFILE 'Desktop\OFA.lnk')
)
foreach ($item in $shortcuts) {
    if (Test-Path -LiteralPath $item) { Remove-Item -LiteralPath $item -Recurse -Force -ErrorAction SilentlyContinue }
}

Start-Sleep -Milliseconds 500
if (Test-Path -LiteralPath $InstallDir) {
    Remove-Item -LiteralPath $InstallDir -Recurse -Force -ErrorAction SilentlyContinue
}

if ($RemoveData) {
    if (Test-Path -LiteralPath $DataDir) { Remove-Item -LiteralPath $DataDir -Recurse -Force -ErrorAction SilentlyContinue }
    Write-Host "已删除账号数据：$DataDir"
} else {
    Write-Host "已保留账号数据：$DataDir（需要彻底删除可用 uninstall.ps1 -RemoveData）"
}
Write-Host 'OFA 已卸载。' -ForegroundColor Green
