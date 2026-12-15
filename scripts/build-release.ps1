# 构建 Windows 一键安装 Release：PyInstaller 冻结 ofa.exe + sidecar + 安装脚本 → zip
[CmdletBinding()]
param(
    [switch]$SkipBuild
)

$ErrorActionPreference = 'Stop'
Set-StrictMode -Version 2.0
try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false) } catch { }

$Root = Split-Path -Parent $PSScriptRoot
$Py = Join-Path $Root 'server\.venv\Scripts\python.exe'
$WebDist = Join-Path $Root 'web\dist'
$SidecarExe = Join-Path $Root 'dist\sidecar\ofa-sidecar.exe'
$Work = Join-Path $Root 'build\release'
$ReleaseRoot = Join-Path $Root 'release'

if (-not $SkipBuild) {
    & powershell -NoProfile -ExecutionPolicy Bypass -File (Join-Path $Root 'scripts\build.ps1')
    if ($LASTEXITCODE -ne 0) { throw 'scripts\build.ps1 失败' }
}

foreach ($required in @($Py, (Join-Path $WebDist 'index.html'), $SidecarExe)) {
    if (-not (Test-Path -LiteralPath $required)) {
        throw "缺少构建产物：$required（先运行 scripts\build.ps1，或去掉 -SkipBuild）"
    }
}

$versionLine = Select-String -LiteralPath (Join-Path $Root 'server\ofa\__init__.py') -Pattern "__version__\s*=\s*['""]([^'""]+)" | Select-Object -First 1
if ($null -eq $versionLine) { throw '读取不到 server\ofa\__init__.py 的 __version__' }
$Version = $versionLine.Matches[0].Groups[1].Value
Write-Host "OFA Release 构建 · 版本 $Version"

# ── 1. 确保 PyInstaller ─────────────────────────────────
& $Py -c 'import PyInstaller' 2> $null
if ($LASTEXITCODE -ne 0) {
    Write-Host '安装 PyInstaller…'
    & $Py -m pip install --disable-pip-version-check pyinstaller
    if ($LASTEXITCODE -ne 0) { throw 'pip install pyinstaller 失败' }
}

# ── 2. PyInstaller onedir ───────────────────────────────
if (Test-Path -LiteralPath $Work) { Remove-Item -LiteralPath $Work -Recurse -Force }
New-Item -ItemType Directory -Force -Path $Work | Out-Null
$pyiArgs = @(
    '-m', 'PyInstaller', '--noconfirm', '--clean', '--onedir', '--name', 'ofa',
    '--paths', (Join-Path $Root 'server'),
    '--distpath', (Join-Path $Work 'dist'),
    '--workpath', (Join-Path $Work 'work'),
    '--specpath', $Work,
    '--add-data', ((Join-Path $Root 'web\dist') + ';web/dist'),
    '--add-data', ((Join-Path $Root 'server\ofa\migrations') + ';ofa/migrations'),
    '--collect-submodules', 'uvicorn',
    '--hidden-import', 'uvicorn.logging',
    '--hidden-import', 'uvicorn.loops.auto',
    '--hidden-import', 'uvicorn.protocols.http.auto',
    '--hidden-import', 'uvicorn.protocols.websockets.auto',
    '--hidden-import', 'uvicorn.lifespan.on',
    (Join-Path $Root 'packaging\ofa_entry.py')
)
& $Py @pyiArgs
if ($LASTEXITCODE -ne 0) { throw 'PyInstaller 构建失败' }
$FrozenDir = Join-Path $Work 'dist\ofa'
if (-not (Test-Path -LiteralPath (Join-Path $FrozenDir 'ofa.exe'))) { throw 'PyInstaller 未产出 ofa.exe' }
New-Item -ItemType Directory -Force -Path (Join-Path $FrozenDir 'sidecar') | Out-Null
Copy-Item -LiteralPath $SidecarExe -Destination (Join-Path $FrozenDir 'sidecar\ofa-sidecar.exe') -Force

# ── 3. 组装 release 目录 ────────────────────────────────
if (Test-Path -LiteralPath $ReleaseRoot) { Remove-Item -LiteralPath $ReleaseRoot -Recurse -Force }
$ReleaseDir = Join-Path $ReleaseRoot ("OFA-" + $Version + "-win64")
$AppDir = Join-Path $ReleaseDir 'app'
New-Item -ItemType Directory -Force -Path $AppDir | Out-Null
$robocopy = Start-Process -FilePath 'robocopy.exe' -ArgumentList @('"' + $FrozenDir + '"', '"' + $AppDir + '"', '/E', '/NFL', '/NDL', '/NJH', '/NJS', '/NP') -Wait -PassThru -WindowStyle Hidden
if ($robocopy.ExitCode -ge 8) { throw ("复制冻结产物失败（robocopy exit={0}）" -f $robocopy.ExitCode) }

foreach ($name in @('install.cmd', 'install.ps1', 'uninstall.ps1', 'README-RELEASE.md')) {
    Copy-Item -LiteralPath (Join-Path $Root "packaging\$name") -Destination (Join-Path $ReleaseDir $name) -Force
}

# ── 4. 打 zip ───────────────────────────────────────────
$Zip = Join-Path $ReleaseRoot ("OFA-" + $Version + "-win64.zip")
Compress-Archive -Path $ReleaseDir -DestinationPath $Zip -Force
$sizeMb = [math]::Round((Get-Item -LiteralPath $Zip).Length / 1MB, 1)
Write-Host ''
Write-Host ("Release 完成：{0}（{1} MB）" -f $Zip, $sizeMb) -ForegroundColor Green
Write-Host '安装：解压 zip 后双击 install.cmd'
