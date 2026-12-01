param([string]$PublishDir = ".\artifacts\windows")
$ErrorActionPreference = "Stop"
$path = Resolve-Path $PublishDir -ErrorAction Stop
$required = @("80era.exe","wwwroot\index.html")
foreach ($item in $required) {
  if (!(Test-Path (Join-Path $path $item))) { throw "Required release file missing: $item" }
}
$files = Get-ChildItem $path -File -Recurse
$manifest = foreach ($file in $files) {
  $hash = Get-FileHash $file.FullName -Algorithm SHA256
  [PSCustomObject]@{
    path = $file.FullName.Substring($path.Path.Length).TrimStart('\')
    size_bytes = $file.Length
    sha256 = $hash.Hash
  }
}
$out = Join-Path (Split-Path $path.Path -Parent) "80era-0.54.0-release-manifest.csv"
$manifest | Export-Csv $out -NoTypeInformation -Encoding UTF8
Write-Host "Verified required files. SHA-256 manifest: $out" -ForegroundColor Green
Write-Warning "Manifest hashes are integrity data, not a digital signature. Sign the installer with an organization-controlled code-signing certificate before public distribution."
