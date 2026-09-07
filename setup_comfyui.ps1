$ErrorActionPreference = 'Stop'
$candidateRoots = @(
  (Join-Path $env:USERPROFILE 'Documents\Codex'),
  (Join-Path ([Environment]::GetFolderPath('MyDocuments')) 'Codex')
)
$codexRoot = $candidateRoots | Where-Object { Test-Path $_ } | Select-Object -First 1
if (-not $codexRoot) { throw 'Could not find the Documents\Codex runtime folder.' }
$runtimeRoot = Join-Path $codexRoot 'LTX-Drama'
$comfyRoot = Join-Path $codexRoot 'ComfyUI'
if (-not (Test-Path (Join-Path $comfyRoot 'main.py'))) { throw "ComfyUI was not found at $comfyRoot" }
$customNodes = Join-Path $comfyRoot 'custom_nodes'
New-Item -ItemType Directory -Path $customNodes -Force | Out-Null
foreach ($node in @(
  @{ Name = 'ComfyUI_IPAdapter_plus'; Url = 'https://github.com/cubiq/ComfyUI_IPAdapter_plus.git' },
  @{ Name = 'ComfyUI_photomakerV2_native'; Url = 'https://github.com/zhangp365/ComfyUI_photomakerV2_native.git' }
)) {
  $nodePath = Join-Path $customNodes $node.Name
  if (-not (Test-Path (Join-Path $nodePath '.git'))) {
    if (-not (Get-Command git -ErrorAction SilentlyContinue)) { throw "Git is required to install the ComfyUI custom node $($node.Name)." }
    & git clone $node.Url $nodePath
    if ($LASTEXITCODE -ne 0) { throw "Could not install ComfyUI custom node $($node.Name)." }
  }
}
$python = Join-Path $runtimeRoot '.venv\Scripts\python.exe'
$photoRequirements = Join-Path $customNodes 'ComfyUI_photomakerV2_native\requirements.txt'
if ((Test-Path $python) -and (Test-Path $photoRequirements)) {
  & $python -c "import insightface" 2>$null
  if ($LASTEXITCODE -ne 0 -and (Get-Command uv -ErrorAction SilentlyContinue)) {
    & uv pip install --python $python -r $photoRequirements
    if ($LASTEXITCODE -ne 0) { throw 'Could not install the PhotoMaker V2 ComfyUI dependency.' }
  }
}
$config = @"
drama_studio:
  base_path: $($runtimeRoot -replace '\\','/')/models/comfyui
  is_default: true
  checkpoints: checkpoints
  diffusion_models: diffusion_models
  photomaker: photomaker
  ipadapter: ipadapter
  clip_vision: ipadapter/clip_vision
  text_encoders: text_encoders
  vae: vae
"@
Set-Content -LiteralPath (Join-Path $comfyRoot 'extra_model_paths.yaml') -Value $config -Encoding UTF8
Write-Host "Wrote $comfyRoot\extra_model_paths.yaml"
