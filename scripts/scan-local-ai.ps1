$ErrorActionPreference = "Continue"
Write-Host "80era local AI environment scan (read-only)" -ForegroundColor Cyan
Write-Host "`n[GPU / NVIDIA-SMI]"
$nvsmi = Get-Command nvidia-smi -ErrorAction SilentlyContinue
if ($nvsmi) {
  & nvidia-smi --query-gpu=name,memory.total,memory.used,driver_version,utilization.gpu --format=csv
} else { Write-Host "nvidia-smi not found. Install/update NVIDIA driver." -ForegroundColor Yellow }

Write-Host "`n[CUDA / PyTorch]"
$py = Get-Command python -ErrorAction SilentlyContinue
if ($py) {
  & python -c "import sys; print('Python:',sys.version.split()[0]); import torch; print('PyTorch:',torch.__version__); print('CUDA available:',torch.cuda.is_available()); print('Torch CUDA:',torch.version.cuda); print('GPU:',torch.cuda.get_device_name(0) if torch.cuda.is_available() else 'none')" 2>&1
} else { Write-Host "Python not found on PATH." -ForegroundColor Yellow }

Write-Host "`n[ComfyUI]"
$candidates = @("$env:USERPROFILE\ComfyUI","D:\ComfyUI","D:\AI\ComfyUI","C:\AI\ComfyUI")
foreach ($path in $candidates) {
  if (Test-Path (Join-Path $path "main.py")) { Write-Host "[FOUND] $path" -ForegroundColor Green }
}
try {
  $health = Invoke-RestMethod -Uri "http://127.0.0.1:8188/system_stats" -TimeoutSec 3
  Write-Host "[ONLINE] ComfyUI API responds at 127.0.0.1:8188" -ForegroundColor Green
} catch { Write-Host "[OFFLINE] ComfyUI API did not respond at 127.0.0.1:8188" -ForegroundColor Yellow }

Write-Host "`n[Model directories]"
$roots = @("$env:USERPROFILE\ComfyUI\models","D:\AI\Models","D:\ComfyUI\models")
foreach ($path in $roots) {
  if (Test-Path $path) {
    Write-Host "[FOUND] $path"
    Get-ChildItem $path -Directory -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Name
  }
}
Write-Host "`nThis script only reads system and file metadata. It does not install packages or download model weights."
