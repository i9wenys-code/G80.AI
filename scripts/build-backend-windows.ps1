param(
  [string]$Configuration = "Release",
  [string]$Runtime = "win-x64"
)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Backend = Join-Path $Root "apps\backend"
$Desktop = Join-Path $Root "apps\desktop\80era.Desktop"
$Venv = Join-Path $Backend ".venv"
$Python = Join-Path $Venv "Scripts\python.exe"
$Output = Join-Path $Desktop "runtime\backend"

if (!(Test-Path $Python)) {
  py -3.11 -m venv $Venv
}
& $Python -m pip install --upgrade pip
if ($LASTEXITCODE -ne 0) { throw "pip upgrade failed" }
& $Python -m pip install -r (Join-Path $Backend "requirements.txt")
if ($LASTEXITCODE -ne 0) { throw "Backend dependencies installation failed" }
& $Python -m PyInstaller --noconfirm --clean --onedir --name 80era-api `
  --distpath (Join-Path $Backend "dist") `
  --workpath (Join-Path $Backend "build") `
  --specpath (Join-Path $Backend "build") `
  --collect-all fastapi --collect-all starlette --collect-all uvicorn `
  --collect-all pydantic --collect-all multipart `
  --hidden-import app.main `
  (Join-Path $Backend "run_api.py")
if ($LASTEXITCODE -ne 0) { throw "PyInstaller API bundle failed" }
& $Python -m PyInstaller --noconfirm --clean --onedir --name 80era-worker `
  --distpath (Join-Path $Backend "dist") `
  --workpath (Join-Path $Backend "build-worker") `
  --specpath (Join-Path $Backend "build-worker") `
  --collect-all fastapi --collect-all starlette --collect-all uvicorn `
  --collect-all pydantic --collect-all multipart `
  --hidden-import app.main --hidden-import app.worker `
  (Join-Path $Backend "run_worker.py")
if ($LASTEXITCODE -ne 0) { throw "PyInstaller Worker bundle failed" }

if (Test-Path $Output) { Remove-Item $Output -Recurse -Force }
New-Item -ItemType Directory -Path $Output -Force | Out-Null
Copy-Item (Join-Path $Backend "dist\80era-api\*") $Output -Recurse -Force
$WorkerOutput = Join-Path $Output "worker"
if (Test-Path $WorkerOutput) { Remove-Item $WorkerOutput -Recurse -Force }
New-Item -ItemType Directory -Path $WorkerOutput -Force | Out-Null
Copy-Item (Join-Path $Backend "dist\80era-worker\*") $WorkerOutput -Recurse -Force
Write-Host "Bundled local API runtime: $Output\80era-api.exe" -ForegroundColor Green
Write-Host "Bundled local Worker runtime: $WorkerOutput\80era-worker.exe" -ForegroundColor Green
