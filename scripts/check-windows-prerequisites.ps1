$ErrorActionPreference = "Continue"
Write-Host "80era Windows prerequisite check" -ForegroundColor Cyan
$checks = @(
  @{Name="Node.js"; Command="node"; Args=@("--version")},
  @{Name=".NET SDK"; Command="dotnet"; Args=@("--list-sdks")},
  @{Name="Python"; Command="py"; Args=@("--version")}
)
foreach ($check in $checks) {
  $cmd = Get-Command $check.Command -ErrorAction SilentlyContinue
  if ($cmd) {
    $output = & $check.Command @($check.Args) 2>&1 | Select-Object -First 2
    Write-Host "[FOUND] $($check.Name): $($output -join ' ')" -ForegroundColor Green
  } else {
    Write-Host "[MISSING] $($check.Name): command '$($check.Command)' not found" -ForegroundColor Yellow
  }
}
$webview = Get-ItemProperty "HKLM:\SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\*" -ErrorAction SilentlyContinue |
  Where-Object { $_.name -match "WebView2 Runtime" } | Select-Object -First 1
if ($webview) { Write-Host "[FOUND] WebView2 Runtime" -ForegroundColor Green }
else { Write-Host "[CHECK] WebView2 Runtime not found in common registry location; install Evergreen Runtime if required." -ForegroundColor Yellow }
$drive = Get-PSDrive -Name ([System.IO.Path]::GetPathRoot($PWD).TrimEnd(':\')) -ErrorAction SilentlyContinue
if ($drive) { Write-Host ("[INFO] Free space: {0:N1} GB" -f ($drive.Free/1GB)) }
