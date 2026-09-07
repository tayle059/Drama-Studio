$ErrorActionPreference = 'Stop'
$packageRoot = (Resolve-Path (Join-Path $PSScriptRoot '.')).Path
$exe = Join-Path $packageRoot 'Drama Studio.exe'
if (-not (Test-Path $exe)) { throw "Drama Studio.exe was not found beside this installer." }
$shell = New-Object -ComObject WScript.Shell
function New-Shortcut([string]$path) {
    $shortcut = $shell.CreateShortcut($path)
    $shortcut.TargetPath = $exe
    $shortcut.WorkingDirectory = $packageRoot
    $shortcut.Description = 'Local LTX-2.5 cinema workspace'
    $shortcut.IconLocation = "$exe,0"
    $shortcut.Save()
}
$desktop = [Environment]::GetFolderPath('Desktop')
New-Shortcut (Join-Path $desktop 'Drama Studio.lnk')
$programs = Join-Path ([Environment]::GetFolderPath('Programs')) 'Drama Studio'
New-Item -ItemType Directory -Path $programs -Force | Out-Null
New-Shortcut (Join-Path $programs 'Drama Studio.lnk')
Write-Host 'Drama Studio shortcuts created on the desktop and Start menu.'
