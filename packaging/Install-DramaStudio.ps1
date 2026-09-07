$ErrorActionPreference = 'Stop'

$sourceRoot = (Resolve-Path $PSScriptRoot).Path
$installRoot = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'Programs\Drama Studio'
$dataRoot = Join-Path ([Environment]::GetFolderPath('LocalApplicationData')) 'Drama Studio\Data'
$sourceFull = [IO.Path]::GetFullPath($sourceRoot).TrimEnd('\')
$installFull = [IO.Path]::GetFullPath($installRoot).TrimEnd('\')
$dataFull = [IO.Path]::GetFullPath($dataRoot).TrimEnd('\')

if ($sourceFull -ne $installFull) {
    # Move editable state out of the legacy install directory before replacing
    # the app, so an upgrade preserves the user's episodes and media.
    if (-not (Test-Path (Join-Path $dataRoot 'episodes')) -and (Test-Path (Join-Path $installRoot 'episodes'))) {
        New-Item -ItemType Directory -Path $dataRoot -Force | Out-Null
        Copy-Item -LiteralPath (Join-Path $installRoot 'episodes') -Destination $dataRoot -Recurse -Force
    }
    New-Item -ItemType Directory -Path $installRoot -Force | Out-Null
    Get-ChildItem -LiteralPath $sourceRoot -Force | ForEach-Object {
        Copy-Item -LiteralPath $_.FullName -Destination (Join-Path $installRoot $_.Name) -Recurse -Force
    }

    # Imported episode files can contain absolute paths from the extracted package.
    # Rewrite them to the installed location and keep the JSON UTF-8 BOM-free.
    $escapedSource = $sourceFull.Replace('\', '\\')
    $escapedInstall = $installFull.Replace('\', '\\')
    $escapedData = $dataFull.Replace('\', '\\')
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    Get-ChildItem -LiteralPath (Join-Path $installRoot 'episodes') -Filter '*.json' -Recurse -File -ErrorAction SilentlyContinue | ForEach-Object {
        $jsonPath = $_.FullName
        $jsonText = [System.IO.File]::ReadAllText($jsonPath)
        [System.IO.File]::WriteAllText($jsonPath, $jsonText.Replace($escapedSource, $escapedInstall).Replace($escapedInstall, $escapedData), $utf8NoBom)
    }
}

$exe = Join-Path $installRoot 'Drama Studio.exe'
if (-not (Test-Path $exe)) { throw "Drama Studio.exe was not found after installation." }

$shell = New-Object -ComObject WScript.Shell
function New-Shortcut([string]$path) {
    $shortcut = $shell.CreateShortcut($path)
    $shortcut.TargetPath = $exe
    $shortcut.WorkingDirectory = $installRoot
    $shortcut.Description = 'Local LTX-2.5 cinema workspace'
    $shortcut.IconLocation = "$exe,0"
    $shortcut.Save()
}

$desktop = [Environment]::GetFolderPath('Desktop')
New-Shortcut (Join-Path $desktop 'Drama Studio.lnk')
$programs = Join-Path ([Environment]::GetFolderPath('Programs')) 'Drama Studio'
New-Item -ItemType Directory -Path $programs -Force | Out-Null
New-Shortcut (Join-Path $programs 'Drama Studio.lnk')

Write-Host "Drama Studio installed to $installRoot"
Write-Host 'Desktop and Start-menu shortcuts created.'
Write-Host 'Run Uninstall Drama Studio.cmd from the installed folder to remove it.'
