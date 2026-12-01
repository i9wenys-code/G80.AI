param(
  [string]$Configuration = "Release",
  [string]$Runtime = "win-x64",
  [switch]$SelfContained,
  [switch]$SkipFrontendBuild,
  [switch]$SkipDesktopPublish
)
$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
$Web = Join-Path $Root "apps\web"
$Desktop = Join-Path $Root "apps\desktop\80era.Desktop"
$Dist = Join-Path $Web "dist"
$Publish = Join-Path $Root "artifacts\windows"
$Iss = Join-Path $Root "installer\80era.iss"
$Iscc = Get-Command "ISCC.exe" -ErrorAction SilentlyContinue

if (!$SkipDesktopPublish) {
  Write-Host "[0/5] Bundle local FastAPI backend..."
  & (Join-Path $PSScriptRoot "build-backend-windows.ps1") -Configuration $Configuration -Runtime $Runtime
  if ($LASTEXITCODE -ne 0) { throw "Backend bundling failed" }
}
if (!$SkipFrontendBuild) {
  Write-Host "[1/4] Build React frontend..."
  Push-Location $Web
  try {
    if (Test-Path "package-lock.json") {
      npm ci
    } else {
      Write-Warning "package-lock.json is missing; using npm install for this build. Commit the generated lockfile to make future releases reproducible."
      npm install
    }
    if ($LASTEXITCODE -ne 0) { throw "npm dependency installation failed with exit code $LASTEXITCODE" }
    npm run build
    if ($LASTEXITCODE -ne 0) { throw "React production build failed with exit code $LASTEXITCODE" }
  } finally { Pop-Location }
}
if (!(Test-Path (Join-Path $Dist "index.html"))) { throw "Frontend dist/index.html missing. Build frontend first." }

if (!$SkipDesktopPublish) {
  Write-Host "[2/4] Publish WebView2 desktop host..."
  $WebRoot = Join-Path $Desktop "wwwroot"
  if (Test-Path $WebRoot) { Remove-Item $WebRoot -Recurse -Force }
  New-Item -ItemType Directory -Path $WebRoot -Force | Out-Null
  Copy-Item (Join-Path $Dist "*") $WebRoot -Recurse -Force
  New-Item -ItemType Directory -Path $Publish -Force | Out-Null
  $LocalDotnet = Join-Path $Root ".tools\dotnet\dotnet.exe"
  $Dotnet = if (Test-Path $LocalDotnet) { $LocalDotnet } else { "dotnet" }
  $Args = @("publish", $Desktop, "-c", $Configuration, "-r", $Runtime, "-o", $Publish)
  if ($SelfContained) { $Args += @("--self-contained", "true") }
  else { $Args += @("--self-contained", "false") }
  & $Dotnet @Args
  if ($LASTEXITCODE -ne 0) { throw "dotnet publish failed with exit code $LASTEXITCODE" }
}
if (!(Test-Path (Join-Path $Publish "80era.exe"))) { throw "Published 80era.exe not found in $Publish" }

# 离线执行脚本：语义复核、口型、配音、动作扫描都由本机 Python 跑独立脚本，
# 后端起子进程时按相对路径找 <安装目录>\scripts\local_*.py。漏拷不会报编译错，
# 只会在用的时候静默变成「缺少离线执行脚本」，所以打包时必须一并带上。
Write-Host "[2.5/4] Copy offline helper scripts..."
$PublishScripts = Join-Path $Publish "scripts"
New-Item -ItemType Directory -Path $PublishScripts -Force | Out-Null
Copy-Item (Join-Path $PSScriptRoot "local_*.py") $PublishScripts -Force

Write-Host "[3/4] Create portable ZIP..."
$Artifacts = Join-Path $Root "artifacts"
New-Item -ItemType Directory -Path $Artifacts -Force | Out-Null
$Zip = Join-Path $Artifacts "80era-0.54.0-win-x64-portable.zip"
if (Test-Path $Zip) { Remove-Item $Zip -Force }
Compress-Archive -Path (Join-Path $Publish "*") -DestinationPath $Zip -CompressionLevel Optimal

Write-Host "[4/4] Compile Inno Setup installer..."
if (!$Iscc) {
  $Candidates = @("${env:ProgramFiles(x86)}\Inno Setup 6\ISCC.exe", "$env:ProgramFiles\Inno Setup 6\ISCC.exe")
  $IsccPath = $Candidates | Where-Object { Test-Path $_ } | Select-Object -First 1
} else { $IsccPath = $Iscc.Source }
if ($IsccPath) {
  & $IsccPath $Iss
  if ($LASTEXITCODE -ne 0) { throw "Inno Setup compilation failed with exit code $LASTEXITCODE" }
  Write-Host "Installer created under artifacts\installer"
} else {
  Write-Warning "Inno Setup 6 compiler not found. Portable ZIP is ready; install Inno Setup 6 and run this script again to create Setup.exe."
}
Write-Host "Portable package: $Zip"
