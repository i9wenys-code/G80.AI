<#
.SYNOPSIS
80ERA 一键启动器：检查本机前置条件 → 启动本地 API → 等待健康检查 → 可选启动 Worker / 桌面壳。

.DESCRIPTION
只启动本项目预定义的进程；不安装依赖、不下载模型、不修改注册表。
API 自己无法启动自己，所以这一步必须由外部脚本（或桌面壳）执行。

.EXAMPLE
powershell -ExecutionPolicy Bypass -File scripts\start-80era.ps1
powershell -ExecutionPolicy Bypass -File scripts\start-80era.ps1 -WithWorker -WithDesktop
powershell -ExecutionPolicy Bypass -File scripts\start-80era.ps1 -Python D:\python_80era\python.exe -Port 8123
#>
param(
  [string]$Python = '',
  [string]$DataRoot = "$env:LOCALAPPDATA\80era",
  [int]$Port = 8000,
  [switch]$WithWorker,
  [switch]$WithDesktop,
  [int]$TimeoutSec = 30
)

$ErrorActionPreference = 'Stop'
$Root = Split-Path -Parent $PSScriptRoot
$BackendDir = Join-Path $Root 'apps\backend'
$LogDir = Join-Path $DataRoot 'logs'
$LauncherDir = Join-Path $DataRoot 'launcher'

$env:80ERA_DATA_DIR = $DataRoot
$env:80ERA_API_PORT = "$Port"
foreach ($dir in @($DataRoot, $LogDir, $LauncherDir, (Join-Path $DataRoot 'database'),
                   (Join-Path $DataRoot 'media_uploads'), (Join-Path $DataRoot 'workflows'))) {
  New-Item -ItemType Directory -Path $dir -Force | Out-Null
}

function Step([string]$text) { Write-Host "[80era] $text" -ForegroundColor Cyan }
function Ok([string]$text)   { Write-Host "[ OK ] $text" -ForegroundColor Green }
function Warn([string]$text) { Write-Host "[WARN] $text" -ForegroundColor Yellow }
function Fail([string]$text) {
  Write-Host "[FAIL] $text" -ForegroundColor Red
  Write-Host "  日志目录: $LogDir"
  exit 1
}

function Print-LogTail([string]$path) {
  if (Test-Path $path) {
    Write-Host "--- $(Split-Path -Leaf $path) 尾部 ---" -ForegroundColor DarkYellow
    Get-Content -Path $path -Tail 25
  }
}

# 1. Python 解释器
if ([string]::IsNullOrWhiteSpace($Python)) {
  $cmd = Get-Command python -ErrorAction SilentlyContinue
  if (-not $cmd) { Fail '未找到 python。请用 -Python 指定解释器绝对路径。' }
  $Python = $cmd.Source
}
if (-not (Test-Path -LiteralPath $Python)) { Fail "Python 不存在：$Python" }
$pyVersion = & $Python --version 2>&1
Ok "Python: $Python ($pyVersion)"

if (-not (Test-Path -LiteralPath (Join-Path $BackendDir 'app\main.py'))) {
  Fail "未找到后端源码：$BackendDir"
}

# 2. 端口占用检查
$endpoint = "http://127.0.0.1:$Port/api/v1/health"
$apiAlreadyRunning = $false
$listeners = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($listeners) {
  try {
    $health = Invoke-RestMethod -Uri $endpoint -TimeoutSec 2
    if ($health.service -like '*80era*') {
      Ok "端口 $Port 上已有 80era API（v$($health.version)），本次不重复启动"
      $apiAlreadyRunning = $true
    } else {
      Fail "端口 $Port 被其他程序占用（健康检查未返回 80era 服务）"
    }
  } catch {
    Fail "端口 $Port 被占用，但不是可用的 80era API。请先执行 stop-80era.ps1 或排查占用进程。"
  }
} else {
  Ok "端口 $Port 空闲"
}

# 3. 启动 API
if (-not $apiAlreadyRunning) {
  $apiLog = Join-Path $LogDir 'backend.log'
  $apiErrLog = Join-Path $LogDir 'backend.err.log'
  $apiArgs = @('-m', 'uvicorn', 'app.main:app', '--host', '127.0.0.1', '--port', "$Port")
  Step "启动本地 API（日志：$LogDir）"
  try {
    $apiProc = Start-Process -FilePath $Python -ArgumentList $apiArgs `
      -WorkingDirectory $BackendDir -WindowStyle Hidden `
      -RedirectStandardOutput $apiLog -RedirectStandardError $apiErrLog -PassThru
  } catch {
    Fail "启动 API 进程失败：$($_.Exception.Message)"
  }
  [System.IO.File]::WriteAllText((Join-Path $LauncherDir 'api.pid'), "$($apiProc.Id)")
  Ok "API 进程 PID $($apiProc.Id)"

  $health = $null
  $deadline = (Get-Date).AddSeconds($TimeoutSec)
  while ((Get-Date) -lt $deadline) {
    Start-Sleep -Milliseconds 600
    if ($apiProc.HasExited) {
      Print-LogTail $apiLog; Print-LogTail $apiErrLog
      Fail "API 进程在就绪前退出（退出码 $($apiProc.ExitCode)）"
    }
    try {
      $probe = Invoke-RestMethod -Uri $endpoint -TimeoutSec 2
      if ($probe.service -like '*80era*') { $health = $probe; break }
    } catch { }
  }
  if (-not $health) {
    Print-LogTail $apiLog; Print-LogTail $apiErrLog
    Fail "等待 API 就绪超时（$TimeoutSec 秒）"
  }
  Ok "API 就绪：v$($health.version) @ $endpoint"
}

# 4. 可选启动 Worker
if ($WithWorker) {
  $workerLog = Join-Path $LogDir 'worker.log'
  $workerErrLog = Join-Path $LogDir 'worker.err.log'
  try {
    $workerProc = Start-Process -FilePath $Python -ArgumentList @('-u', 'run_worker.py') `
      -WorkingDirectory $BackendDir -WindowStyle Hidden `
      -RedirectStandardOutput $workerLog -RedirectStandardError $workerErrLog -PassThru
    [System.IO.File]::WriteAllText((Join-Path $LauncherDir 'worker.pid'), "$($workerProc.Id)")
    Ok "Worker 已启动，PID $($workerProc.Id)"
  } catch {
    Warn "Worker 启动失败：$($_.Exception.Message)（不影响 API 使用）"
  }
} else {
  Step '未请求 Worker。需要执行生成任务时可在「启动控制台」中启动，或加 -WithWorker。'
}

# 5. 可选启动桌面壳
if ($WithDesktop) {
  $exeCandidates = @(
    (Join-Path $Root 'apps\desktop\80era.Desktop\bin\Release\net8.0-windows\80era.exe'),
    (Join-Path $Root 'apps\desktop\80era.Desktop\bin\Debug\net8.0-windows\80era.exe')
  )
  $desktopExe = $exeCandidates | Where-Object { Test-Path -LiteralPath $_ } | Select-Object -First 1
  if ($desktopExe) {
    Start-Process -FilePath $desktopExe
    Ok "桌面壳已启动：$desktopExe"
  } else {
    Warn '未找到已编译的桌面壳 exe；请先在 Visual Studio 中构建，或用浏览器打开前端。'
  }
}

Write-Host ''
Ok "启动完成。数据目录：$DataRoot"
Write-Host "  停止服务：powershell -ExecutionPolicy Bypass -File scripts\stop-80era.ps1" -ForegroundColor DarkGray
Write-Host "  环境检测：GET $endpoint  →  /api/v1/environment/checks" -ForegroundColor DarkGray
