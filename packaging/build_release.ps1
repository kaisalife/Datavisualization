param(
    [string]$InstallDir = "",
    [string]$DataDir = "",
    [switch]$SkipFrontendBuild,
    [switch]$SkipBackend,
    [switch]$SkipInstaller
)

$ErrorActionPreference = "Stop"
$root = Split-Path -Parent $PSScriptRoot
$release = Join-Path $root "dist\release"
$frontendDir = Join-Path $release "frontend"
$launchDir = Join-Path $release "launch"
$backendDir = Join-Path $release "backend"
$siteDir = Join-Path $backendDir "site-packages"
$appDir = Join-Path $backendDir "app"
$pythonDir = Join-Path $backendDir "python"

function Assert-LastExit([string]$what) {
    if ($LASTEXITCODE -ge 8 -or $LASTEXITCODE -lt 0) {
        throw "$what 失败（exit $LASTEXITCODE）"
    }
}

function Copy-Tree([string]$source, [string]$dest, [string[]]$excludeDirs = @(), [string[]]$excludeFiles = @()) {
    New-Item -ItemType Directory -Force -Path $dest | Out-Null
    $args = @($source, $dest, "/E", "/NFL", "/NDL", "/NJH", "/NJS", "/NP")
    if ($excludeDirs.Count -gt 0) { $args += "/XD"; $args += $excludeDirs }
    if ($excludeFiles.Count -gt 0) { $args += "/XF"; $args += $excludeFiles }
    & robocopy @args | Out-Null
    Assert-LastExit "复制 $source"
}

Write-Host "== DataVisual release ==" -ForegroundColor Cyan
Write-Host "输出目录：$release"
if (Test-Path $release) {
    if ($SkipBackend) {
        # 快速只重建前端时保留已打包的 backend，避免每次重拷 2GB 依赖。
        Remove-Item -Recurse -Force $frontendDir, $launchDir -ErrorAction SilentlyContinue
    } else {
        Remove-Item -Recurse -Force $release
    }
}
New-Item -ItemType Directory -Force -Path $release, $frontendDir, $launchDir | Out-Null

# ---------- 前端 ----------
$frontTarget = Join-Path $root "front-winui\target\x86_64-pc-windows-gnu\release"
if (-not $SkipFrontendBuild) {
    Push-Location (Join-Path $root "front-winui")
    try {
        & cargo build --release --target x86_64-pc-windows-gnu
        if ($LASTEXITCODE -ne 0) { throw "cargo build --release 失败" }
    } finally {
        Pop-Location
    }
}
$frontExe = Join-Path $frontTarget "datavisual-winui.exe"
if (-not (Test-Path $frontExe)) { throw "未找到 release 前端：$frontExe（去掉 -SkipFrontendBuild 重跑）" }
Copy-Item $frontExe $frontendDir -Force

# Windows App Runtime 是 unpackaged WinUI 的必需文件；脚本会刻意不拷贝 XAML 主 DLL。
$runtimeScript = Join-Path $root "front-winui\scripts\setup-windows-app-runtime.ps1"
& powershell -ExecutionPolicy Bypass -File $runtimeScript -TargetDir $frontendDir -Clean
if ($LASTEXITCODE -ne 0) { throw "准备 Windows App Runtime 失败" }

Copy-Item (Join-Path $PSScriptRoot "launch\*") $launchDir -Force

# ---------- 后端便携运行时 ----------
if (-not $SkipBackend) {
    $venvPython = Join-Path $root ".venv\Scripts\python.exe"
    if (-not (Test-Path $venvPython)) { throw "未找到 .venv Python：$venvPython" }
    $basePython = (& $venvPython -c "import sys; print(sys.base_prefix)").Trim()
    if (-not (Test-Path $basePython)) { throw "无法定位 Python 基础目录：$basePython" }
    Write-Host "Python 基础目录：$basePython"
    Write-Host "复制便携 Python（约几分钟）..." -ForegroundColor Yellow
    Copy-Tree $basePython $pythonDir @("__pycache__") @("*.pyc", "*.pyo")

    $sitePackages = Join-Path $root ".venv\Lib\site-packages"
    if (-not (Test-Path $sitePackages)) { throw "未找到 site-packages：$sitePackages" }
    Write-Host "复制依赖（约 2GB，首次打包较慢）..." -ForegroundColor Yellow
    Copy-Tree $sitePackages $siteDir @("__pycache__") @("*.pyc", "*.pyo")

    New-Item -ItemType Directory -Force -Path $appDir | Out-Null
    $appItems = @("app.py", "api", "service", "agent", "agent_tools", "Entity", "prompts", "RAG", "skills", "configs", "assets", "plugins")
    foreach ($item in $appItems) {
        $src = Join-Path $root $item
        if (Test-Path $src) {
            Copy-Item $src (Join-Path $appDir $item) -Recurse -Force
        } else {
            Write-Warning "缺少项目目录：$item"
        }
    }

    # echarts 资产预置，避免首次出图还去 CDN 下载。
    $assetsSrc = Join-Path $root "runtime\assets"
    if (Test-Path $assetsSrc) {
        Copy-Item $assetsSrc (Join-Path $appDir "runtime\assets") -Recurse -Force
    }
    Copy-Item (Join-Path $PSScriptRoot "backend\launch.py") $backendDir -Force

    # 打包期预编译字节码：目标机首启不再现场编译 2GB 依赖（实测曾是安装版
    # "第一次打开特别慢"的主因）。checked-hash 失效模式（PEP 552）按源文件
    # 哈希判定 pyc 有效性，安装后时间戳变化不会导致 pyc 失效重编译。
    # 必须用打包里的同一解释器编译，保证字节码魔数一致。
    Write-Host "预编译字节码（compileall，约 1-3 分钟）..." -ForegroundColor Yellow
    $compileOutput = & (Join-Path $pythonDir "python.exe") -m compileall -q --invalidation-mode checked-hash $pythonDir $siteDir $appDir 2>&1
    if ($LASTEXITCODE -ne 0) {
        Write-Warning "compileall 退出码 $LASTEXITCODE（个别文件编译失败会跳过，不阻断打包）"
        $compileOutput | Select-Object -Last 5 | ForEach-Object { Write-Warning "$_" }
    }

    # 打包环境只放非敏感默认值；模型 Key 由前端设置经任务请求下发。
    $envText = @"
# Packaged DataVisual backend defaults.
# Model credentials are configured in the desktop app and supplied per task.
PYTHONUTF8=1
PYTHONIOENCODING=utf-8
FLASK_HOST=127.0.0.1
"@
    New-Item -ItemType Directory -Force -Path (Join-Path $appDir "runtime\logs") | Out-Null
    Set-Content -Path (Join-Path $appDir ".env") -Value $envText -Encoding UTF8
}

Write-Host "Release 目录已生成：$release" -ForegroundColor Green
$size = (Get-ChildItem $release -Recurse -File | Measure-Object Length -Sum).Sum
Write-Host ("大小：{0:N2} GB" -f ($size / 1GB))

# ---------- Inno Setup ----------
if (-not $SkipInstaller) {
    $isccCandidates = @(
        "C:\Program Files\Inno Setup 7\ISCC.exe",
        "C:\Program Files (x86)\Inno Setup 7\ISCC.exe",
        "$env:LOCALAPPDATA\Programs\Inno Setup 7\ISCC.exe",
        "C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
        "C:\Program Files\Inno Setup 6\ISCC.exe",
        "$env:LOCALAPPDATA\Programs\Inno Setup 6\ISCC.exe"
    )
    $iscc = $isccCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
    if (-not $iscc) {
        $cmd = Get-Command iscc.exe -ErrorAction SilentlyContinue
        if ($cmd) { $iscc = $cmd.Source }
    }
    if (-not $iscc) {
        Write-Warning "未找到 Inno Setup 6 的 ISCC.exe；dist/release 已生成，安装包未编译。"
        Write-Warning "安装 Inno Setup 6 后运行：ISCC.exe packaging\inno\DataVisual.iss"
        return
    }
    Write-Host "编译 Inno Setup 安装包..." -ForegroundColor Cyan
    $isccArgs = @((Join-Path $PSScriptRoot "inno\DataVisual.iss"))
    if ($InstallDir) { $isccArgs += "/DMyDefaultInstallDir=$InstallDir" }
    if ($DataDir) { $isccArgs += "/DMyDefaultDataDir=$DataDir" }
    & $iscc @isccArgs
    if ($LASTEXITCODE -ne 0) { throw "Inno Setup 编译失败" }
    Write-Host "安装包：dist\installer" -ForegroundColor Green
}
