param([string]$DataRoot = "$env:LOCALAPPDATA\80era")
$ErrorActionPreference = "Stop"
$dirs = @("config","database","media","models","logs","backups","updates\staging","updates\rollback")
foreach ($dir in $dirs) {
  $path = Join-Path $DataRoot $dir
  New-Item -ItemType Directory -Path $path -Force | Out-Null
}
$configPath = Join-Path $DataRoot "config\desktop.json"
if (!(Test-Path $configPath)) {
  @{
    DeveloperMode = $false
    AllowDevelopmentServer = $false
    AutoStartBackend = $true
    DataRoot = $DataRoot
    ApiBaseUrl = "http://127.0.0.1:8000"
    RuntimeMode = "local"
  } | ConvertTo-Json -Depth 5 | Set-Content -Path $configPath -Encoding UTF8
}
Write-Host "80era local data directories initialized at: $DataRoot" -ForegroundColor Green
Write-Host "No model weights or Python packages were downloaded."
