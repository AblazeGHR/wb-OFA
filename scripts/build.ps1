<#
.SYNOPSIS
    OFA 一键构建：Python venv → 前端 → sidecar → 组装 dist/。

.DESCRIPTION
    用法（在任意目录均可，脚本自己定位仓库根）：

        powershell -ExecutionPolicy Bypass -File scripts\build.ps1
        powershell -ExecutionPolicy Bypass -File scripts\build.ps1 -Python E:\python312\python.exe

    可重复执行：
      - server\.venv 已存在则复用（不做 `pip install --upgrade`，只补依赖）；
      - pnpm 与 cargo 的缓存/target 复用；
      - dist\ 每次删除重建，避免残留旧文件。

    产物（dist\ 自包含，不引用仓库外的 Rust 工作树）：

        dist\
        ├── server\              ofa 包 + pyproject.toml（不含 .venv/tests/__pycache__）
        ├── web\dist\            前端静态文件（由主服务同源托管）
        ├── sidecar\ofa-sidecar.exe
        ├── scripts\{start,install-task,uninstall-task}.ps1
        └── README-RUN.md

    注意：本脚本是 PowerShell 5.1 兼容写法——不使用 `&&`、`||`、`??`、三元运算符。

.PARAMETER Python
    用于创建 server\.venv 的解释器。默认 E:\software\miniforge\python.exe（需要 3.12+）。

.PARAMETER CargoHome
    cargo 的 CARGO_HOME。默认 E:\rust\cargo；目录不存在时回退到 PATH 上的 cargo。

.EXAMPLE
    scripts\build.ps1

.EXAMPLE
    scripts\build.ps1 -Python "C:\Python312\python.exe" -CargoHome "D:\cargo"
#>
[CmdletBinding()]
param(
    [string]$Python = 'E:\software\miniforge\python.exe',
    [string]$CargoHome = 'E:\rust\cargo'
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0
# 统一按 UTF-8 输出：否则 `build.ps1 > build.log` 时中文会变乱码。
try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false) } catch { }

# ── 路径 ────────────────────────────────────────────────
$Root = Split-Path -Parent $PSScriptRoot
$ServerDir = Join-Path $Root 'server'
$WebDir = Join-Path $Root 'web'
$SidecarDir = Join-Path $Root 'sidecar'
$VenvDir = Join-Path $ServerDir '.venv'
$VenvPy = Join-Path $VenvDir 'Scripts\python.exe'
$DistDir = Join-Path $Root 'dist'
$SidecarExe = Join-Path $SidecarDir 'target\release\ofa-sidecar.exe'

$script:TotalWatch = [System.Diagnostics.Stopwatch]::StartNew()
$script:Timings = @()

function Write-Step {
    param([string]$Text)
    Write-Host ''
    Write-Host "==> $Text" -ForegroundColor Cyan
}

function Write-Ok {
    param([string]$Text)
    Write-Host "    $Text" -ForegroundColor DarkGray
}

function Assert-ExitCode {
    param([string]$What)
    if ($LASTEXITCODE -ne 0) {
        throw "$What 失败（exit code $LASTEXITCODE）"
    }
}

function Measure-Step {
    param([string]$Name, [System.Diagnostics.Stopwatch]$Watch)
    $Watch.Stop()
    $script:Timings += [pscustomobject]@{ 阶段 = $Name; 秒 = [math]::Round($Watch.Elapsed.TotalSeconds, 1) }
}

function Get-DirSizeMb {
    param([string]$Path)
    if (-not (Test-Path -LiteralPath $Path)) { return 0 }
    $sum = (Get-ChildItem -LiteralPath $Path -Recurse -File -Force | Measure-Object -Property Length -Sum).Sum
    if ($null -eq $sum) { return 0 }
    return [math]::Round($sum / 1MB, 1)
}

Write-Host "OFA 构建 · 仓库根 $Root"

# ── 0. 环境检查 ─────────────────────────────────────────
Write-Step '检查工具链'
$problems = @()
if (-not (Test-Path -LiteralPath $Python)) {
    $problems += "找不到 Python 解释器：$Python（用 -Python 指定，要求 3.12+）"
}
if (-not (Test-Path (Join-Path $CargoHome 'bin\cargo.exe'))) {
    Write-Host "    [warn] $CargoHome 下没有 cargo.exe，改用 PATH 上的 cargo" -ForegroundColor Yellow
} else {
    $env:CARGO_HOME = $CargoHome
    $env:PATH = (Join-Path $CargoHome 'bin') + ';' + $env:PATH
}
if (-not (Get-Command cargo -ErrorAction SilentlyContinue)) {
    $problems += 'PATH 上没有 cargo（安装 Rust 1.91+，或用 -CargoHome 指定目录）'
}
if (-not (Get-Command pnpm -ErrorAction SilentlyContinue)) {
    $problems += 'PATH 上没有 pnpm（npm install -g pnpm）'
}
if (-not (Get-Command node -ErrorAction SilentlyContinue)) {
    $problems += 'PATH 上没有 node（前端构建需要 Node 20+）'
}
foreach ($tool in @('cargo', 'pnpm', 'node')) {
    $cmd = Get-Command $tool -ErrorAction SilentlyContinue
    if ($null -ne $cmd) {
        Write-Ok ("{0,-6} {1}" -f $tool, $cmd.Source)
    }
}
if (Test-Path -LiteralPath $Python) {
    Write-Ok ("python {0}" -f $Python)
}
if ($problems.Count -gt 0) {
    Write-Host ''
    foreach ($problem in $problems) { Write-Host "  [x] $problem" -ForegroundColor Red }
    Write-Host ''
    Write-Host '工具链不满足，构建中止。' -ForegroundColor Red
    exit 1
}

# ── 1. Python venv + 依赖 ───────────────────────────────
Write-Step "准备 Python venv：$VenvDir"
$watch = [System.Diagnostics.Stopwatch]::StartNew()
if (Test-Path -LiteralPath $VenvPy) {
    Write-Ok '已存在，复用'
} else {
    Write-Ok '不存在，创建'
    & $Python -m venv $VenvDir
    Assert-ExitCode 'python -m venv'
}
Push-Location $ServerDir
try {
    & $VenvPy -m pip install --disable-pip-version-check -e '.[dev]'
    Assert-ExitCode 'pip install -e "server[dev]"'
} finally {
    Pop-Location
}
& $VenvPy -c 'import fastapi, uvicorn, httpx, pydantic, segno'
Assert-ExitCode '导入 server 依赖'
Measure-Step 'Python venv + 依赖' $watch
Write-Ok ("venv 依赖就绪（{0}s）" -f [math]::Round($watch.Elapsed.TotalSeconds, 1))

# ── 2. 前端 ─────────────────────────────────────────────
Write-Step "构建前端：$WebDir"
$watch = [System.Diagnostics.Stopwatch]::StartNew()
& pnpm --dir $WebDir install
Assert-ExitCode 'pnpm install'
& pnpm --dir $WebDir build
Assert-ExitCode 'pnpm build'
if (-not (Test-Path (Join-Path $WebDir 'dist\index.html'))) {
    throw "前端构建没有产出 web\dist\index.html"
}
Measure-Step '前端 install + build' $watch
Write-Ok ("web\dist 就绪（{0}s）" -f [math]::Round($watch.Elapsed.TotalSeconds, 1))

# ── 3. sidecar ──────────────────────────────────────────
Write-Step "构建 sidecar：$SidecarDir"
$watch = [System.Diagnostics.Stopwatch]::StartNew()
& cargo build --release --manifest-path (Join-Path $SidecarDir 'Cargo.toml')
Assert-ExitCode 'cargo build --release'
if (-not (Test-Path -LiteralPath $SidecarExe)) {
    throw "没有找到 sidecar 产物：$SidecarExe"
}
Measure-Step 'sidecar build' $watch
Write-Ok ("ofa-sidecar.exe {0} MB（{1}s）" -f [math]::Round((Get-Item -LiteralPath $SidecarExe).Length / 1MB, 1), [math]::Round($watch.Elapsed.TotalSeconds, 1))

# ── 4. 组装 dist ────────────────────────────────────────
Write-Step "组装 dist：$DistDir"
$watch = [System.Diagnostics.Stopwatch]::StartNew()
if (Test-Path -LiteralPath $DistDir) {
    Remove-Item -LiteralPath $DistDir -Recurse -Force
}
New-Item -ItemType Directory -Force -Path $DistDir | Out-Null

# 4.1 server：排除 .venv / tests / 缓存
$serverDst = Join-Path $DistDir 'server'
New-Item -ItemType Directory -Force -Path $serverDst | Out-Null
$excludedNames = @('.venv', '__pycache__', 'tests', '.pytest_cache', '.ruff_cache')
Get-ChildItem -LiteralPath $ServerDir -Force |
    Where-Object { $excludedNames -notcontains $_.Name -and $_.Name -notlike '*.egg-info' } |
    ForEach-Object {
        Copy-Item -LiteralPath $_.FullName -Destination $serverDst -Recurse -Force
    }
# ofa/ 内部还有 __pycache__ 与 .pyc，逐层清掉
$cacheDirs = @(Get-ChildItem -LiteralPath $serverDst -Recurse -Force -Directory -Filter '__pycache__' -ErrorAction SilentlyContinue)
foreach ($dir in $cacheDirs) {
    Remove-Item -LiteralPath $dir.FullName -Recurse -Force -ErrorAction SilentlyContinue
}
$pycFiles = @(Get-ChildItem -LiteralPath $serverDst -Recurse -Force -File -Filter '*.pyc' -ErrorAction SilentlyContinue)
foreach ($file in $pycFiles) {
    Remove-Item -LiteralPath $file.FullName -Force -ErrorAction SilentlyContinue
}
if (-not (Test-Path (Join-Path $serverDst 'ofa\main.py'))) {
    throw 'dist\server\ofa\main.py 缺失，server 复制失败'
}

# 4.2 web
$webParent = Join-Path $DistDir 'web'
New-Item -ItemType Directory -Force -Path $webParent | Out-Null
Copy-Item -LiteralPath (Join-Path $WebDir 'dist') -Destination (Join-Path $webParent 'dist') -Recurse -Force

# 4.3 sidecar
$sidecarDst = Join-Path $DistDir 'sidecar'
New-Item -ItemType Directory -Force -Path $sidecarDst | Out-Null
Copy-Item -LiteralPath $SidecarExe -Destination (Join-Path $sidecarDst 'ofa-sidecar.exe') -Force

# 4.4 运行期脚本与说明
$scriptsDst = Join-Path $DistDir 'scripts'
New-Item -ItemType Directory -Force -Path $scriptsDst | Out-Null
foreach ($name in @('start.ps1', 'install-task.ps1', 'uninstall-task.ps1')) {
    Copy-Item -LiteralPath (Join-Path $Root "scripts\$name") -Destination (Join-Path $scriptsDst $name) -Force
}
Copy-Item -LiteralPath (Join-Path $Root 'README-RUN.md') -Destination (Join-Path $DistDir 'README-RUN.md') -Force
Measure-Step 'dist 组装' $watch

# ── 5. 自包含校验 ───────────────────────────────────────
Write-Step '校验 dist 自包含'
# 只查「路径形态」的引用；注释/文档里提到 workbuddy-switch 这个项目名是正常的。
$leakPatterns = @('../workbuddy-switch', 'workbuddy-switch/crates', 'workbuddy-switch\crates')
$leaks = @()
$textFiles = @()
$textFiles += @(Get-ChildItem -LiteralPath (Join-Path $DistDir 'server') -Recurse -File -Filter '*.py' -ErrorAction SilentlyContinue)
$textFiles += @(Get-ChildItem -LiteralPath (Join-Path $DistDir 'scripts') -Recurse -File -Filter '*.ps1' -ErrorAction SilentlyContinue)
$textFiles += @(Get-ChildItem -LiteralPath $DistDir -File -Filter '*.md' -ErrorAction SilentlyContinue)
foreach ($file in $textFiles) {
    foreach ($pattern in $leakPatterns) {
        $hits = Select-String -LiteralPath $file.FullName -Pattern $pattern -SimpleMatch -ErrorAction SilentlyContinue
        if ($null -ne $hits) {
            $leaks += ("{0}（匹配 {1}）" -f $file.FullName, $pattern)
            break
        }
    }
}
if ($leaks.Count -gt 0) {
    foreach ($leak in $leaks) { Write-Host "  [x] dist 内仍引用外部工作树路径：$leak" -ForegroundColor Red }
    throw 'dist 未自包含（见上）'
}
Write-Ok '没有指向 workbuddy-switch 工作树的路径引用'

# ── 6. 汇总 ─────────────────────────────────────────────
$script:TotalWatch.Stop()
Write-Step '构建完成'
foreach ($row in $script:Timings) {
    Write-Host ("    {0,-18} {1,6}s" -f $row.阶段, $row.秒)
}
Write-Host ("    {0,-18} {1,6}s" -f '合计', [math]::Round($script:TotalWatch.Elapsed.TotalSeconds, 1)) -ForegroundColor Green
Write-Host ''
Write-Host ("    产物：{0}（{1} MB）" -f $DistDir, (Get-DirSizeMb $DistDir))
Write-Host '    启动：powershell -ExecutionPolicy Bypass -File dist\scripts\start.ps1 -Open'
Write-Host '    说明：dist\README-RUN.md'
