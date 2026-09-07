$ErrorActionPreference = 'Stop'
$installRoot = (Resolve-Path $PSScriptRoot).Path
$exe = Join-Path $installRoot 'Drama Studio.exe'
$process = Get-Process -Name 'Drama Studio' -ErrorAction SilentlyContinue | Where-Object { $_.Path -eq $exe }
if ($process) {
    $null = $process.CloseMainWindow()
    Start-Sleep -Seconds 2
}

$desktopShortcut = Join-Path ([Environment]::GetFolderPath('Desktop')) 'Drama Studio.lnk'
$startShortcut = Join-Path ([Environment]::GetFolderPath('Programs')) 'Drama Studio\Drama Studio.lnk'
Remove-Item -LiteralPath $desktopShortcut, $startShortcut -Force -ErrorAction SilentlyContinue
$startFolder = Split-Path $startShortcut -Parent
if (Test-Path $startFolder) { Remove-Item -LiteralPath $startFolder -Recurse -Force -ErrorAction SilentlyContinue }

$cleanup = Join-Path $env:TEMP ("DramaStudio-remove-{0}.ps1" -f ([guid]::NewGuid().ToString('N')))
@"
Start-Sleep -Seconds 1
Remove-Item -LiteralPath '$installRoot' -Recurse -Force -ErrorAction SilentlyContinue
Remove-Item -LiteralPath '$cleanup' -Force -ErrorAction SilentlyContinue
"@ | Set-Content -LiteralPath $cleanup -Encoding UTF8
Start-Process powershell.exe -WindowStyle Hidden -ArgumentList @('-NoProfile', '-ExecutionPolicy', 'Bypass', '-File', $cleanup)
Write-Host 'Drama Studio has been removed.'
