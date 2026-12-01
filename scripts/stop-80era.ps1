<#
.SYNOPSIS
80ERA 安全停止脚本：按 PID 文件停止本启动器拉起的 API 与 Worker。

.DESCRIPTION
只停止本脚本/启动器记录的进程；若端口上的 API 不是 80era 服务，不会误杀。
不会删除数据、备份或日志。

.EXAMPLE
powershell -ExecutionPolicy Bypass -File scripts\stop-80era.ps1
powershell -ExecutionPolicy Bypass -File scripts\stop-80era.ps1 -Force
#>
param(
  [string]$DataRoot = "$env:LOCALAPPDATA\80era",
  [int]$Port = 8000,
  [switch]$Force
)

$ErrorActionPreference = 'Continue'
$LauncherDir = Join-Path $DataRoot 'launcher'
$env:80ERA_DATA_DIR = $DataRoot
$env:80ERA_API_PORT = "$Port"

function Stop-Recorded([string]$name, [string]$pidFile) {
  if (-not (Test-Path -LiteralPath $pidFile)) {
    Write-Host "[SKIP] $name：没有 PID 记录" -ForegroundColor DarkGray
    return
  }
  $raw = [System.IO.File]::ReadAllText($pidFile).Trim()
  $targetPid = 0
  if (-not [int]::TryParse($raw, [ref]$targetPid)) {
    Write-Host "[WARN] $name：PID 记录无效（$raw），跳过" -ForegroundColor Yellow
    return
  }
  $proc = Get-Process -Id $targetPid -ErrorAction SilentlyContinue
  if ($proc) {
    try {
      Stop-Process -Id $targetPid -Force:$Force -ErrorAction Stop
      Write-Host "[ OK ] 已停止 $name（PID $targetPid）" -ForegroundColor Green
    } catch {
      Write-Host "[WARN] 停止 $name 失败：$($_.Exception.Message)" -ForegroundColor Yellow
    }
  } else {
    Write-Host "[SKIP] $name：PID $targetPid 已不存在" -ForegroundColor DarkGray
  }
  Remove-Item -LiteralPath $pidFile -Force -ErrorAction SilentlyContinue
}

Stop-Recorded 'Worker' (Join-Path $LauncherDir 'worker.pid')
Stop-Recorded 'API'    (Join-Path $LauncherDir 'api.pid')

# 兼容由 API 进程管理接口启动的 Worker（processes.json）
$stateFile = Join-Path $LauncherDir 'processes.json'
if (Test-Path -LiteralPath $stateFile) {
  try {
    $state = Get-Content -LiteralPath $stateFile -Raw | ConvertFrom-Json
    if ($state.worker -and $state.worker.pid) {
      $workerPid = [int]$state.worker.pid
      $proc = Get-Process -Id $workerPid -ErrorAction SilentlyContinue
      if ($proc) {
        Stop-Process -Id $workerPid -Force:$Force -ErrorAction SilentlyContinue
        Write-Host "[ OK ] 已停止 API 管理的 Worker（PID $workerPid）" -ForegroundColor Green
      }
      $state.worker = $null
      $state | ConvertTo-Json -Depth 5 | Set-Content -LiteralPath $stateFile -Encoding UTF8
    }
  } catch {
    Write-Host "[WARN] 无法处理 processes.json：$($_.Exception.Message)" -ForegroundColor Yellow
  }
}

# 兜底：端口上仍有 80era API 但找不到 PID 记录时，只有确认健康检查属于 80era 才停止
$listeners = Get-NetTCPConnection -LocalPort $Port -State Listen -ErrorAction SilentlyContinue
if ($listeners) {
  $is80era = $false
  try {
    $health = Invoke-RestMethod -Uri "http://127.0.0.1:$Port/api/v1/health" -TimeoutSec 2
    $is80era = ($health.service -like '*80era*')
  } catch { }
  if ($is80era) {
    $owner = $listeners | Select-Object -First 1 -ExpandProperty OwningProcess
    $proc = Get-Process -Id $owner -ErrorAction SilentlyContinue
    if ($proc) {
      Stop-Process -Id $owner -Force:$Force -ErrorAction SilentlyContinue
      Write-Host "[ OK ] 已停止端口 $Port 上的 80era API（PID $owner）" -ForegroundColor Green
    }
  } else {
    Write-Host "[SKIP] 端口 $Port 上有服务，但健康检查不是 80era，未停止。" -ForegroundColor Yellow
  }
}

Write-Host '已停止 80era 本地服务。数据、备份与日志均已保留。' -ForegroundColor Cyan
