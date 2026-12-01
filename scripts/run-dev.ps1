$ErrorActionPreference = "Stop"
$Root = Split-Path -Parent $PSScriptRoot
Start-Process powershell -ArgumentList "-NoExit","-Command","Set-Location '$Root\apps\web'; if (!(Test-Path node_modules)) { npm install }; npm run dev"
Start-Sleep -Seconds 2
Set-Location "$Root\apps\desktop\80era.Desktop"
dotnet run
