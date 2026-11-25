<#
.SYNOPSIS
    启动（或停止）OFA：跑 dist\server 里的 `ofa serve`，日志写数据目录。

.DESCRIPTION
    用法（dist 自带一份，仓库 scripts\ 下也有一份，会自动找到 dist）：

        powershell -ExecutionPolicy Bypass -File dist\scripts\start.ps1 -Open
        powershell -ExecutionPolicy Bypass -File scripts\start.ps1 -Port 7872
        powershell -ExecutionPolicy Bypass -File scripts\start.ps1 -Stop

    默认值：
      - 只绑 127.0.0.1:7870（本服务不做局域网暴露，见 README-RUN.md「端口与安全」）；
      - 数据目录 %USERPROFILE%\.ofa（数据库 ofa.db、配置、日志都在这）；
      - LOG 目录 %USERPROFILE%\.ofa\logs\ofa-<时间戳>.log；
      - sidecar 指向 dist\sidecar\ofa-sidecar.exe（由主服务按需拉起）。

    前置：先跑一次 scripts\build.ps1 生成 dist\。

    注意：本脚本是 PowerShell 5.1 兼容写法——不使用 `&&`、`||`、`??`、三元运算符。

.PARAMETER Port
    监听端口，默认 7870。

.PARAMETER ListenHost
    监听地址，默认 127.0.0.1。只接受回环地址（127.0.0.0/8、::1、localhost）。

.PARAMETER DataDir
    数据目录，默认 %USERPROFILE%\.ofa。换目录即可跑多份互不干扰的实例。

.PARAMETER Dist
    dist 目录，默认自动探测（脚本所在目录的上一级，或仓库根的 dist\）。

.PARAMETER Python
    指定解释器；默认依次尝试 dist\server\.venv、仓库 server\.venv、
    E:\software\miniforge\python.exe、PATH 上的 python，取第一个能导入依赖的。

.PARAMETER Open
    服务就绪后在默认浏览器打开 http://127.0.0.1:<Port>/。

.PARAMETER Stop
    停止监听该端口的进程（不启动服务）。顺带停掉 sidecar（它是主服务的子进程，
    主服务被强制结束时可能残留并占住 7871）。

.PARAMETER SidecarPort
    sidecar 端口，默认 `-Port + 1`（与主服务一致：7870 → 7871），只在 -Stop 时用到。

.EXAMPLE
    scripts\start.ps1 -Open

.EXAMPLE
    scripts\start.ps1 -Stop
#>
[CmdletBinding()]
param(
    [int]$Port = 7870,
    [string]$ListenHost = '127.0.0.1',
    [string]$DataDir = '',
    [string]$Dist = '',
    [string]$Python = '',
    [int]$SidecarPort = 0,
    [switch]$Open,
    [switch]$Stop
)

$ErrorActionPreference = 'Continue'
# 统一按 UTF-8 解码子进程输出：否则 start.ps1 重定向到日志文件时中文会变乱码。
try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false) } catch { }

# ── 路径探测 ────────────────────────────────────────────
function Test-IsLoopback {
    param([string]$Name)
    if ($Name -eq 'localhost') { return $true }
    $address = $null
    if ([System.Net.IPAddress]::TryParse($Name, [ref]$address)) {
        return [System.Net.IPAddress]::IsLoopback($address)
    }
    return $false
}

if (-not (Test-IsLoopback $ListenHost)) {
    Write-Host "拒绝启动：监听地址 $ListenHost 不是回环地址。" -ForegroundColor Red
    Write-Host 'OFA 会持有账号凭据并关重启客户端，按设计只允许 127.0.0.1（见 README-RUN.md「端口与安全」）。' -ForegroundColor Red
    exit 1
}

if (-not $DataDir) {
    if (-not $env:USERPROFILE) {
        Write-Host '取不到 %USERPROFILE%，请用 -DataDir 指定数据目录。' -ForegroundColor Red
        exit 1
    }
    $DataDir = Join-Path $env:USERPROFILE '.ofa'
}
$DataDir = [System.IO.Path]::GetFullPath($DataDir)

if (-not $Dist) {
    $parent = Split-Path -Parent $PSScriptRoot
    if (Test-Path (Join-Path $parent 'sidecar\ofa-sidecar.exe')) {
        $Dist = $parent
    } elseif (Test-Path (Join-Path $parent 'dist\sidecar\ofa-sidecar.exe')) {
        $Dist = Join-Path $parent 'dist'
    } else {
        Write-Host "找不到 dist：$parent 下既没有 sidecar\ofa-sidecar.exe 也没有 dist\sidecar\ofa-sidecar.exe。" -ForegroundColor Red
        Write-Host '先运行 scripts\build.ps1 生成 dist\，或用 -Dist 指定目录。' -ForegroundColor Red
        exit 1
    }
}
$Dist = [System.IO.Path]::GetFullPath($Dist)
$ServerDir = Join-Path $Dist 'server'
$SidecarExe = Join-Path $Dist 'sidecar\ofa-sidecar.exe'
$WebIndex = Join-Path $Dist 'web\dist\index.html'

foreach ($required in @((Join-Path $ServerDir 'ofa\main.py'), $SidecarExe, $WebIndex)) {
    if (-not (Test-Path -LiteralPath $required)) {
        Write-Host "dist 不完整，缺少：$required" -ForegroundColor Red
        Write-Host '重新运行 scripts\build.ps1。' -ForegroundColor Red
        exit 1
    }
}

$logDir = Join-Path $DataDir 'logs'

# ── -Stop：停止监听该端口的进程 ─────────────────────────
function Get-PortListener {
    param([int]$LocalPort)
    $result = @()
    if (Get-Command Get-NetTCPConnection -ErrorAction SilentlyContinue) {
        $result = @(Get-NetTCPConnection -State Listen -LocalPort $LocalPort -ErrorAction SilentlyContinue)
    }
    if ($result.Count -eq 0) {
        # 老系统没有 Get-NetTCPConnection：退回 netstat 解析
        $pattern = ':' + $LocalPort + '\s'
        $lines = @(netstat -ano | Select-String -Pattern $pattern | Select-String -Pattern 'LISTENING')
        foreach ($line in $lines) {
            $fields = @($line.ToString().Trim() -split '\s+')
            $processId = 0
            if ([int]::TryParse($fields[$fields.Count - 1], [ref]$processId)) {
                $result += [pscustomobject]@{ OwningProcess = $processId }
            }
        }
    }
    return $result
}

if ($Stop) {
    if ($SidecarPort -le 0) { $SidecarPort = $Port + 1 }
    $listeners = @(Get-PortListener -LocalPort $Port)
    if ($listeners.Count -eq 0) {
        Write-Host "端口 $Port 上没有监听进程，无需停止。" -ForegroundColor Yellow
    } else {
        foreach ($listener in $listeners) {
            $procId = $listener.OwningProcess
            $proc = Get-Process -Id $procId -ErrorAction SilentlyContinue
            if ($null -eq $proc) {
                Write-Host "端口 $Port 的进程 pid=$procId 已不存在。" -ForegroundColor Yellow
                continue
            }
            $path = ''
            try { $path = $proc.Path } catch { $path = '(取不到路径)' }
            Write-Host ("停止 {0} pid={1}  {2}" -f $proc.ProcessName, $proc.Id, $path)
            Stop-Process -Id $proc.Id -Force
        }
        Write-Host "端口 $Port 已释放。" -ForegroundColor Green
    }

    # sidecar 是主服务的子进程；主服务被强制结束时它会残留并占住 7871，这里一并回收。
    Start-Sleep -Milliseconds 500
    foreach ($listener in @(Get-PortListener -LocalPort $SidecarPort)) {
        $proc = Get-Process -Id $listener.OwningProcess -ErrorAction SilentlyContinue
        if ($null -eq $proc) { continue }
        if ($proc.ProcessName -ne 'ofa-sidecar') {
            Write-Host ("端口 {0} 上是 {1}（不是 ofa-sidecar），跳过。" -f $SidecarPort, $proc.ProcessName) -ForegroundColor Yellow
            continue
        }
        Write-Host ("停止 sidecar pid={0}" -f $proc.Id)
        Stop-Process -Id $proc.Id -Force
    }
    exit 0
}

# ── 端口占用检查 ────────────────────────────────────────
$busy = @(Get-PortListener -LocalPort $Port)
if ($busy.Count -gt 0) {
    $owners = @()
    foreach ($item in $busy) {
        $owners += ('pid=' + $item.OwningProcess)
    }
    Write-Host ("端口 {0} 已被占用（{1}）。" -f $Port, ($owners -join ', ')) -ForegroundColor Red
    Write-Host ("先停止：scripts\start.ps1 -Stop -Port {0}；或换端口：-Port {1}" -f $Port, ($Port + 1)) -ForegroundColor Red
    exit 1
}

# ── 解释器 ──────────────────────────────────────────────
$candidates = @()
if ($Python) { $candidates += $Python }
$candidates += (Join-Path $ServerDir '.venv\Scripts\python.exe')
$candidates += (Join-Path (Split-Path -Parent $Dist) 'server\.venv\Scripts\python.exe')
$candidates += 'E:\software\miniforge\python.exe'
$pathPython = Get-Command python -ErrorAction SilentlyContinue
if ($null -ne $pathPython) { $candidates += $pathPython.Source }

$pythonExe = ''
foreach ($candidate in $candidates) {
    if (-not (Test-Path -LiteralPath $candidate)) { continue }
    & $candidate -c 'import fastapi, uvicorn, httpx, pydantic, segno' 2>$null
    if ($LASTEXITCODE -eq 0) {
        $pythonExe = $candidate
        break
    }
    Write-Host "跳过 $candidate（缺少依赖）" -ForegroundColor DarkYellow
}
if (-not $pythonExe) {
    Write-Host '找不到可用的 Python 解释器（需要 fastapi/uvicorn/httpx/pydantic/segno）。' -ForegroundColor Red
    Write-Host '先运行 scripts\build.ps1（会建 server\.venv），或用 -Python 指定解释器。' -ForegroundColor Red
    exit 1
}

# ── 环境变量 ────────────────────────────────────────────
New-Item -ItemType Directory -Force -Path $DataDir | Out-Null
New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$logFile = Join-Path $logDir ('ofa-{0}.log' -f (Get-Date -Format 'yyyyMMdd-HHmmss'))

$env:OFA_DATA_DIR = $DataDir
$env:OFA_SIDECAR_BIN = $SidecarExe
$env:PYTHONUNBUFFERED = '1'
# 与服务端 stdout 的 UTF-8 解码保持一致（上面 [Console]::OutputEncoding 已设 UTF-8）
$env:PYTHONIOENCODING = 'utf-8'
# 让 dist\server 里的 ofa 包优先于 venv 里的可编辑安装（cwd + PYTHONPATH 双重保证）
$env:PYTHONPATH = $ServerDir
Push-Location $ServerDir

$url = 'http://{0}:{1}/' -f $ListenHost, $Port
Write-Host ''
Write-Host '  OFA 启动中' -ForegroundColor Cyan
Write-Host ("    地址     {0}" -f $url)
Write-Host ("    数据目录 {0}" -f $DataDir)
Write-Host ("    日志     {0}" -f $logFile)
Write-Host ("    sidecar  {0}" -f $SidecarExe)
Write-Host ("    解释器   {0}" -f $pythonExe)
Write-Host '    停止     Ctrl+C（或另开一个窗口跑 scripts\start.ps1 -Stop）'
Write-Host ''

# ── 可选：就绪后打开浏览器 ──────────────────────────────
$openJob = $null
if ($Open) {
    $openJob = Start-Job -ScriptBlock {
        param($Target)
        for ($i = 0; $i -lt 40; $i++) {
            Start-Sleep -Milliseconds 500
            try {
                $response = Invoke-WebRequest -Uri $Target -UseBasicParsing -TimeoutSec 2
                if ($response.StatusCode -eq 200) {
                    Start-Process $Target
                    return
                }
            } catch {
                # 还没起来，继续等
            }
        }
    } -ArgumentList $url
}

# ── 前台运行（输出同时写日志文件）───────────────────────
$startedAt = Get-Date
try {
    & $pythonExe -m ofa.cli serve --host $ListenHost --port $Port 2>&1 | ForEach-Object {
        $line = $_
        if ($line -is [System.Management.Automation.ErrorRecord]) {
            $line = $line.ToString()
        }
        $text = [string]$line
        Write-Host $text
        Add-Content -LiteralPath $logFile -Value $text -Encoding UTF8 -ErrorAction SilentlyContinue
    }
    $exitCode = $LASTEXITCODE
} finally {
    if ($null -ne $openJob) {
        Stop-Job $openJob -ErrorAction SilentlyContinue
        Remove-Job $openJob -Force -ErrorAction SilentlyContinue
    }
    Pop-Location
}

$elapsed = [math]::Round(((Get-Date) - $startedAt).TotalSeconds, 0)
Add-Content -LiteralPath $logFile -Value ("[start] 服务退出，exit={0}，运行 {1}s" -f $exitCode, $elapsed) -Encoding UTF8 -ErrorAction SilentlyContinue
Write-Host ''
Write-Host ("OFA 已退出（exit={0}，运行 {1}s），日志：{2}" -f $exitCode, $elapsed, $logFile) -ForegroundColor DarkGray
exit $exitCode
