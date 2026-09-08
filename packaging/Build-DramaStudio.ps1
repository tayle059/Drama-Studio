$ErrorActionPreference = 'Stop'
$version = '0.99.49'
$source = (Resolve-Path (Join-Path $PSScriptRoot '..')).Path
$launcher = Join-Path $PSScriptRoot 'DramaStudio.Launcher'
$stage = Join-Path $source 'dist\Drama Studio'
$publish = Join-Path $source 'dist\.launcher'

if (-not (Test-Path (Join-Path $source 'cinema.py'))) { throw "Drama Studio source was not found at $source" }
if (Test-Path $stage) { Remove-Item -LiteralPath $stage -Recurse -Force }
if (Test-Path $publish) { Remove-Item -LiteralPath $publish -Recurse -Force }
New-Item -ItemType Directory -Path $stage | Out-Null

dotnet publish $launcher -c Release -r win-x64 --self-contained true -p:PublishSingleFile=true -p:IncludeNativeLibrariesForSelfExtract=true -o $publish
Copy-Item -LiteralPath (Join-Path $publish 'Drama Studio.exe') -Destination (Join-Path $stage 'Drama Studio.exe')
Copy-Item -LiteralPath (Join-Path $source 'cinema.py') -Destination $stage
Copy-Item -LiteralPath (Join-Path $source 'drama_studio.py') -Destination $stage
Copy-Item -LiteralPath (Join-Path $source 'orchestrator.py') -Destination $stage
Copy-Item -LiteralPath (Join-Path $source 'provider_runtime.py') -Destination $stage
Copy-Item -LiteralPath (Join-Path $source 'comfyui_runtime.py') -Destination $stage
Copy-Item -LiteralPath (Join-Path $source 'tts_runtime.py') -Destination $stage
Copy-Item -LiteralPath (Join-Path $source 'whisper_runtime.py') -Destination $stage
Copy-Item -LiteralPath (Join-Path $source 'benchmark.py') -Destination $stage
Copy-Item -LiteralPath (Join-Path $source 'model_setup.py') -Destination $stage
Copy-Item -LiteralPath (Join-Path $source 'model_setup_report.py') -Destination $stage
Copy-Item -LiteralPath (Join-Path $source 'render_telemetry.py') -Destination $stage
Copy-Item -LiteralPath (Join-Path $source 'model_registry.json') -Destination $stage
Copy-Item -LiteralPath (Join-Path $source 'requirements.txt') -Destination $stage
foreach ($package in @('presenters', 'repositories', 'ui', 'workflows')) {
    $packageSource = Join-Path $source $package
    if (Test-Path $packageSource) {
        $packageStage = Join-Path $stage $package
        New-Item -ItemType Directory -Path $packageStage -Force | Out-Null
        Get-ChildItem -LiteralPath $packageSource -Filter '*.py' -File | Copy-Item -Destination $packageStage
    }
}
if (Test-Path (Join-Path $source 'setup_comfyui.ps1')) { Copy-Item -LiteralPath (Join-Path $source 'setup_comfyui.ps1') -Destination $stage }
if (Test-Path (Join-Path $source 'model_paths.json')) { Copy-Item -LiteralPath (Join-Path $source 'model_paths.json') -Destination $stage }
Copy-Item -LiteralPath (Join-Path $source 'PROJECT_GOAL.md') -Destination $stage
Copy-Item -LiteralPath (Join-Path $source 'UX_CLEANUP_PLAN.md') -Destination $stage
Copy-Item -LiteralPath (Join-Path $source 'README.md') -Destination $stage
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'Install-DesktopShortcut.ps1') -Destination $stage
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'Install-DramaStudio.ps1') -Destination $stage
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'Uninstall-DramaStudio.ps1') -Destination $stage
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'Uninstall Drama Studio.cmd') -Destination $stage
Copy-Item -LiteralPath (Join-Path $PSScriptRoot 'Install Drama Studio.cmd') -Destination $stage
if (Test-Path (Join-Path $source 'episodes')) { Copy-Item -LiteralPath (Join-Path $source 'episodes') -Destination $stage -Recurse }
if (Test-Path (Join-Path $source 'outputs')) { Copy-Item -LiteralPath (Join-Path $source 'outputs') -Destination $stage -Recurse }
if (Test-Path (Join-Path $source 'tools')) { Copy-Item -LiteralPath (Join-Path $source 'tools') -Destination $stage -Recurse }
# Imported episodes can contain absolute references from the development folder.
# Rewrite those references after copying so the ZIP works from any extracted location.
$escapedSource = $source.Replace('\', '\\')
$escapedStage = $stage.Replace('\', '\\')
Get-ChildItem -LiteralPath (Join-Path $stage 'episodes') -Filter '*.json' -Recurse -File -ErrorAction SilentlyContinue | ForEach-Object {
    $jsonPath = $_.FullName
    $jsonText = [System.IO.File]::ReadAllText($jsonPath)
    # Windows PowerShell's UTF8 mode writes a BOM; Python's json loader rejects it.
    $utf8NoBom = New-Object System.Text.UTF8Encoding($false)
    [System.IO.File]::WriteAllText($jsonPath, $jsonText.Replace($escapedSource, $escapedStage), $utf8NoBom)
}
New-Item -ItemType Directory -Path (Join-Path $stage 'work') -Force | Out-Null
$codexCandidates = @(
    (Join-Path $env:USERPROFILE 'Documents\Codex'),
    (Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'Codex')
)
$codexRoot = $codexCandidates | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $codexRoot) { $codexRoot = Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'Codex' }
$runtimeRoot = Join-Path $codexRoot 'LTX-Drama'
$comfyRoot = Join-Path $codexRoot 'ComfyUI'
if (-not (Test-Path (Join-Path $runtimeRoot '.venv\Scripts\python.exe'))) {
    $runtimeRoot = Join-Path $env:USERPROFILE 'Documents\Codex\LTX-Drama'
}
$comfyPython = Join-Path $comfyRoot '.venv\Scripts\python.exe'
if (-not (Test-Path $comfyPython)) { $comfyPython = Join-Path $comfyRoot 'venv\Scripts\python.exe' }
if (-not (Test-Path $comfyPython)) { $comfyPython = Join-Path $runtimeRoot '.venv\Scripts\python.exe' }
if (-not (Test-Path $comfyPython)) {
    $uvRoots = @(
        (Join-Path $env:APPDATA 'uv\python'),
        (Join-Path $env:LOCALAPPDATA 'uv\python')
    )
    $uvPython = Get-ChildItem -LiteralPath $uvRoots -Filter 'python.exe' -Recurse -File -ErrorAction SilentlyContinue |
        Sort-Object FullName -Descending |
        Select-Object -First 1
    if ($uvPython) { $comfyPython = $uvPython.FullName }
}
if (-not (Test-Path $comfyPython)) { $comfyPython = '' }
Set-Content -LiteralPath (Join-Path $stage 'DramaStudio.settings.json') -Value (@{
    Wan2GpRoot = $runtimeRoot
    ComfyUiRoot = $comfyRoot
    ComfyUiPython = $comfyPython
    DataRoot = Join-Path $env:LOCALAPPDATA 'Drama Studio\Data'
    Port = 7862
} | ConvertTo-Json) -Encoding UTF8
@'
Drama Studio package

For a normal install, double-click "Install Drama Studio.cmd". It copies the app to your per-user Programs folder and creates Desktop and Start-menu shortcuts.
You can also launch "Drama Studio.exe" directly from this folder. It starts the local cinema workspace, waits for the browser UI, and stops the local server when you close the launcher.
Editable episodes, generated media, reports, caches, and logs are stored in the per-user Drama Studio\Data folder so app upgrades do not overwrite your work.
The LTX-2.5 model and CUDA runtime stay in the configured LTX runtime folder.
'@ | Set-Content -LiteralPath (Join-Path $stage 'START HERE.txt') -Encoding UTF8
Set-Content -LiteralPath (Join-Path $stage 'VERSION.txt') -Value $version -Encoding UTF8
$zip = Join-Path $source 'dist\Drama-Studio-Windows.zip'
if (Test-Path $zip) { Remove-Item -LiteralPath $zip -Force }
Compress-Archive -Path (Join-Path $stage '*') -DestinationPath $zip
Write-Host "Built $stage"
Write-Host "Created $zip"
