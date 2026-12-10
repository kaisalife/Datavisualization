# DataVisual one-click launcher.
# Starts the bundled backend, shows a small native splash while it warms up,
# then opens the WinUI frontend. If the frontend was started by this script,
# the backend is stopped when the frontend exits. An already-running backend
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
$splash = $null

function Test-Backend {
    try {
        $reply = Invoke-RestMethod -Uri "$backendUrl/api/health" -TimeoutSec 2
        return ($reply.status -eq "ok")
    } catch {
        return $false
    }
}

try {
    if (Test-Backend) {
        # Already online: reuse it and do not stop it afterwards.
    } else {
        if (-not (Test-Path $python) -or -not (Test-Path $backendLauncher)) {
            Show-LauncherError "未找到内置后端。请重新安装 DataVisual，或先手动启动 app.py。"
            exit 1
        }
        New-Item -ItemType Directory -Force -Path $logsDir | Out-Null
        $outLog = Join-Path $logsDir "backend-launcher.out.log"
        $errLog = Join-Path $logsDir "backend-launcher.err.log"

        Add-Type -AssemblyName System.Windows.Forms | Out-Null
        $splash = New-Object System.Windows.Forms.Form
        $splash.Text = "DataVisual"
        $splash.Width = 430
        $splash.Height = 135
        $splash.StartPosition = "CenterScreen"
        $splash.FormBorderStyle = "FixedDialog"
        $splash.MaximizeBox = $false
        $splash.MinimizeBox = $false
        $splash.TopMost = $true
        $label = New-Object System.Windows.Forms.Label
        $label.Text = "正在启动数据服务，首次启动约需 30–60 秒…"
        $label.AutoSize = $false
        $label.TextAlign = "MiddleCenter"
        $label.Dock = "Fill"
        $splash.Controls.Add($label)
        $splash.Show()
        [System.Windows.Forms.Application]::DoEvents()

        $backendProc = Start-Process -FilePath $python `
            -ArgumentList "`"$backendLauncher`"" `
            -WorkingDirectory $backendDir `
            -WindowStyle Hidden `
            -RedirectStandardOutput $outLog `
            -RedirectStandardError $errLog `
            -PassThru
        $startedBackend = $true

        $ready = $false
        $deadline = (Get-Date).AddSeconds(120)
        while ((Get-Date) -lt $deadline) {
            if (Test-Backend) {
                $ready = $true
                break
            }
            if ($backendProc.HasExited) { break }
            [System.Windows.Forms.Application]::DoEvents()
            Start-Sleep -Milliseconds 800
        }

        if (-not $ready) {
            if ($splash) { $splash.Close(); $splash = $null }
            Show-LauncherError "数据服务启动失败。`n请查看日志：`n$errLog"
            if ($backendProc -and -not $backendProc.HasExited) {
                & taskkill.exe /PID $backendProc.Id /T /F | Out-Null
            }
            exit 1
        }
    }

    if ($splash) {
        $splash.Close()
        $splash = $null
    }
    if (-not (Test-Path $frontend)) {
        Show-LauncherError "未找到前端程序：$frontend"
        exit 1
    }

    $frontendProc = Start-Process -FilePath $frontend -WorkingDirectory $root -PassThru
    $frontendProc.WaitForExit()
}
finally {
    if ($splash) { $splash.Close() }
    if ($startedBackend -and $backendProc -and -not $backendProc.HasExited) {
        & taskkill.exe /PID $backendProc.Id /T /F | Out-Null
    }
}
