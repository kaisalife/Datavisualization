# DataVisual one-click launcher.
# Opens the WinUI frontend immediately and starts the bundled backend in
# parallel; the frontend's offline auto-reconnect turns the status green as
# soon as the backend is ready (no blocking splash). If the backend fails to
# start, an error dialog points at the log. If this script started the
# backend, it is stopped when the frontend exits. An already-running backend
# is reused and left untouched.

$ErrorActionPreference = "Stop"
$root = $PSScriptRoot
$backendUrl = "http://127.0.0.1:5000"
$python = Join-Path $root "backend\python\python.exe"
$backendLauncher = Join-Path $root "backend\launch.py"
$backendDir = Join-Path $root "backend"
$frontend = Join-Path $root "datavisual-winui.exe"
$dataRootFile = Join-Path $root "data-root.txt"

function Show-LauncherError([string]$message) {
    Add-Type -AssemblyName System.Windows.Forms | Out-Null
    [System.Windows.Forms.MessageBox]::Show($message, "DataVisual", "OK", "Error") | Out-Null
}
$dataRoot = ""
if (Test-Path $dataRootFile) {
    $dataRoot = (Get-Content -Path $dataRootFile -Raw -ErrorAction SilentlyContinue)
    if ($dataRoot) { $dataRoot = $dataRoot.Trim() }
}
if (-not $dataRoot) {
    # 便携目录没有安装器写入的 data-root.txt 时，默认使用旁边的 data/。
    $dataRoot = Join-Path $root "data"
}
if (-not [IO.Path]::IsPathRooted($dataRoot)) {
    $dataRoot = Join-Path $root $dataRoot
}
try {
    New-Item -ItemType Directory -Force -Path $dataRoot | Out-Null
    $env:DATAVISUAL_DATA_ROOT = [IO.Path]::GetFullPath($dataRoot)
} catch {
    Show-LauncherError "无法创建数据目录：$dataRoot`n$($_.Exception.Message)"
    exit 1
}
$logsDir = Join-Path $env:DATAVISUAL_DATA_ROOT "logs"
$startedBackend = $false
$backendProc = $null
$frontendProc = $null
$errLog = ""

function Test-Backend {
    try {
        $reply = Invoke-RestMethod -Uri "$backendUrl/api/health" -TimeoutSec 2
        return ($reply.status -eq "ok")
    } catch {
        return $false
    }
}

try {
    if (-not (Test-Path $frontend)) {
        Show-LauncherError "未找到前端程序：$frontend"
        exit 1
    }

    # WebView2 运行时兜底检测：Win10/11 一般自带（Evergreen）；缺失时 winio 的
    # webview 初始化会黑盒失败，提前给用户明确的安装指引。
    $webView2Exists = $false
    foreach ($regPath in @(
        "HKLM:\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}",
        "HKLM:\SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}",
        "HKCU:\Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
    )) {
        if (Test-Path $regPath) { $webView2Exists = $true; break }
    }
    if (-not $webView2Exists) {
        $webView2Exe = Join-Path ${env:ProgramFiles(x86)} "Microsoft\EdgeWebView\Application\msedgewebview2.exe"
        if (Test-Path $webView2Exe) { $webView2Exists = $true }
    }
    if (-not $webView2Exists) {
        Show-LauncherError "缺少 Microsoft Edge WebView2 运行时，前端无法显示。`n请从 https://developer.microsoft.com/microsoft-edge/webview2/ 下载安装 Evergreen 运行时后重试。"
        exit 1
    }

    if (-not (Test-Backend)) {
        if (-not (Test-Path $python) -or -not (Test-Path $backendLauncher)) {
            Show-LauncherError "未找到内置后端。请重新安装 DataVisual，或先手动启动 app.py。"
            exit 1
        }
        New-Item -ItemType Directory -Force -Path $logsDir | Out-Null
        $outLog = Join-Path $logsDir "backend-launcher.out.log"
        $errLog = Join-Path $logsDir "backend-launcher.err.log"

        $backendProc = Start-Process -FilePath $python `
            -ArgumentList "`"$backendLauncher`"" `
            -WorkingDirectory $backendDir `
            -WindowStyle Hidden `
            -RedirectStandardOutput $outLog `
            -RedirectStandardError $errLog `
            -PassThru
        $startedBackend = $true
    }

    # 前端立即启动，不等后端就绪：离线自动重连（指数退避）会在后端就绪后转绿。
    $frontendProc = Start-Process -FilePath $frontend -WorkingDirectory $root -PassThru

    if ($startedBackend) {
        $ready = $false
        $deadline = (Get-Date).AddSeconds(120)
        while ((Get-Date) -lt $deadline) {
            if (Test-Backend) {
                $ready = $true
                break
            }
            if ($backendProc.HasExited) { break }
            Start-Sleep -Milliseconds 250
        }
        if (-not $ready) {
            # 前端保持打开：用户可以看离线提示与设置；本次启动的后端在 finally 清理。
            Show-LauncherError "数据服务启动失败。`n前端会显示未连接状态；请查看日志：`n$errLog"
            if ($backendProc -and -not $backendProc.HasExited) {
                & taskkill.exe /PID $backendProc.Id /T /F | Out-Null
            }
        }
    }

    if ($frontendProc) {
        $frontendProc.WaitForExit()
    }
}
finally {
    if ($startedBackend -and $backendProc -and -not $backendProc.HasExited) {
        & taskkill.exe /PID $backendProc.Id /T /F | Out-Null
    }
}
