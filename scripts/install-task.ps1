<#
.SYNOPSIS
    注册 OFA 登录自启（Windows 计划任务，schtasks）。

.DESCRIPTION
    默认只做「预演」：不带 -Confirm 时打印将要注册的任务，不做任何修改。

        powershell -ExecutionPolicy Bypass -File dist\scripts\install-task.ps1            # 预演
        powershell -ExecutionPolicy Bypass -File dist\scripts\install-task.ps1 -Confirm   # 真注册

    任务内容：当前用户登录时，以隐藏窗口运行
        powershell.exe -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File <dist>\scripts\start.ps1 -Port <Port>

    - 以当前用户身份、普通权限运行，不需要管理员；注册后不弹 UAC、不显示控制台窗口；
    - 任务无执行时长上限（默认 72h 会被砍，这里显式设为 PT0S）；
    - 同一时刻只允许一个实例（重复登录不会拉起第二个）；
    - 关闭节电限制，插电/电池都启动。

    注意：本脚本是 PowerShell 5.1 兼容写法——不使用 `&&`、`||`、`??`、三元运算符。

.PARAMETER Confirm
    真正注册任务。缺省为预演（只打印）。

.PARAMETER TaskName
    任务名，默认 OFA-Local-Service。

.PARAMETER Port
    传给 start.ps1 的端口，默认 7870。

.PARAMETER DataDir
    传给 start.ps1 的数据目录；缺省用 %USERPROFILE%\.ofa。

.PARAMETER Dist
    dist 目录；缺省按脚本位置自动探测（dist\scripts\install-task.ps1 → dist\）。

.EXAMPLE
    dist\scripts\install-task.ps1 -Confirm
#>
[CmdletBinding()]
param(
    [switch]$Confirm,
    [string]$TaskName = 'OFA-Local-Service',
    [int]$Port = 7870,
    [string]$DataDir = '',
    [string]$Dist = ''
)

$ErrorActionPreference = 'Stop'
# 统一按 UTF-8 输出：否则把预演结果重定向到文件时中文会变乱码。
try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false) } catch { }

function ConvertTo-XmlText {
    param([string]$Value)
    $escaped = $Value -replace '&', '&amp;'
    $escaped = $escaped -replace '<', '&lt;'
    $escaped = $escaped -replace '>', '&gt;'
    $escaped = $escaped -replace '"', '&quot;'
    return $escaped
}

if (-not $Dist) {
    $Dist = Split-Path -Parent $PSScriptRoot
}
$Dist = [System.IO.Path]::GetFullPath($Dist)
$startScript = Join-Path $Dist 'scripts\start.ps1'
$sidecarExe = Join-Path $Dist 'sidecar\ofa-sidecar.exe'

if (-not (Test-Path -LiteralPath $startScript)) {
    Write-Host "找不到 $startScript；先在 dist 目录（或仓库根跑 scripts\build.ps1）准备好。" -ForegroundColor Red
    exit 1
}
if (-not (Test-Path -LiteralPath $sidecarExe)) {
    Write-Host "dist 不完整：缺少 $sidecarExe。先运行 scripts\build.ps1。" -ForegroundColor Red
    exit 1
}

$arguments = '-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "{0}" -Port {1}' -f $startScript, $Port
if ($DataDir) {
    $arguments += ' -DataDir "' + [System.IO.Path]::GetFullPath($DataDir) + '"'
}

$taskXml = @'
<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>OFA 本机服务（WorkBuddy / CodeBuddy 账号池与网关）登录自启</Description>
    <URI>\__TASK_NAME__</URI>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
    </LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>LeastPrivilege</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>powershell.exe</Command>
      <Arguments>__ARGUMENTS__</Arguments>
    </Exec>
  </Actions>
</Task>
'@

$taskXml = $taskXml -replace '__TASK_NAME__', (ConvertTo-XmlText $TaskName)
$taskXml = $taskXml -replace '__ARGUMENTS__', (ConvertTo-XmlText $arguments)

Write-Host ''
Write-Host '  OFA 登录自启' -ForegroundColor Cyan
Write-Host ("    任务名   {0}" -f $TaskName)
Write-Host ("    触发    当前用户登录时（InteractiveToken，普通权限）")
Write-Host ("    命令     powershell.exe {0}" -f $arguments)
Write-Host ("    数据目录 {0}" -f $(if ($DataDir) { $DataDir } else { '%USERPROFILE%\.ofa' }))
Write-Host ''

if (-not $Confirm) {
    Write-Host '预演模式：没有做任何修改。确认无误后加 -Confirm 真正注册：' -ForegroundColor Yellow
    Write-Host ("    powershell -ExecutionPolicy Bypass -File `"{0}`" -Confirm" -f $PSCommandPath) -ForegroundColor Yellow
    exit 0
}

$tempFile = Join-Path $env:TEMP ('ofa-task-' + [Guid]::NewGuid().ToString('N') + '.xml')
$encoding = New-Object System.Text.UnicodeEncoding($false, $true)
[System.IO.File]::WriteAllText($tempFile, $taskXml, $encoding)
try {
    & schtasks /Create /TN $TaskName /XML $tempFile /F
    if ($LASTEXITCODE -ne 0) {
        Write-Host "schtasks 注册失败（exit $LASTEXITCODE）。" -ForegroundColor Red
        Write-Host '若提示权限不足：用管理员 PowerShell 重跑；若提示 XML 无效：确认系统是 Windows 10/11。' -ForegroundColor Red
        exit $LASTEXITCODE
    }
} finally {
    Remove-Item -LiteralPath $tempFile -Force -ErrorAction SilentlyContinue
}

Write-Host ''
Write-Host "已注册计划任务：$TaskName" -ForegroundColor Green
Write-Host '  立即启动：schtasks /Run    /TN ' $TaskName
Write-Host '  查看状态：schtasks /Query  /TN ' $TaskName
Write-Host '  取消自启：scripts\uninstall-task.ps1'
