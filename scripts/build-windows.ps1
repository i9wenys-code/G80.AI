param(
  [string]$Configuration = "Release",
  [string]$Runtime = "win-x64",
  [switch]$SelfContained
)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$BuildScript = Join-Path $PSScriptRoot "build-installer.ps1"
& $BuildScript -Configuration $Configuration -Runtime $Runtime -SelfContained:$SelfContained
if ($LASTEXITCODE -ne 0) { throw "Windows release build failed" }
Write-Host "80era Windows 0.54.0 build pipeline finished." -ForegroundColor Green
