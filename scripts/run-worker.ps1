$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Backend = Join-Path $Root "apps\backend"
if (!(Test-Path (Join-Path $Backend ".venv\Scripts\python.exe"))) {
  throw "Backend virtual environment missing. Run scripts\run-backend.ps1 once, or create apps\backend\.venv and install requirements."
}
Push-Location $Backend
try {
  if (!$env:80ERA_COMFYUI_URL) { $env:80ERA_COMFYUI_URL = "http://127.0.0.1:8188" }
  & ".\.venv\Scripts\python.exe" -m app.worker
} finally { Pop-Location }
