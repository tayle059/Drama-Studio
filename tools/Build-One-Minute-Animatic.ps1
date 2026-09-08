param(
    [string]$OutputRoot = "outputs/the-voicemail-one-minute-animatic"
)

$ErrorActionPreference = "Stop"
$projectRoot = (Resolve-Path (Join-Path $PSScriptRoot ".." )).Path
$ffmpeg = Join-Path $env:USERPROFILE "Documents\Codex\LTX-Drama\ffmpeg_bins\ffmpeg.exe"
$ffprobe = Join-Path $env:USERPROFILE "Documents\Codex\LTX-Drama\ffmpeg_bins\ffprobe.exe"
if (-not (Test-Path -LiteralPath $ffmpeg)) { throw "FFmpeg was not found at $ffmpeg" }
if (-not (Test-Path -LiteralPath $ffprobe)) { throw "ffprobe was not found at $ffprobe" }

$outputPath = Join-Path $projectRoot $OutputRoot
$segmentPath = Join-Path $outputPath "segments"
New-Item -ItemType Directory -Force -Path $segmentPath | Out-Null

$pilotRoot = Join-Path $projectRoot "episodes\season-01-episode-01-pilot\rendered"
$pilotVideos = @(Get-ChildItem -LiteralPath $pilotRoot -Filter "*.mp4" -File | Sort-Object Name)
if ($pilotVideos.Count -lt 3) { throw "Expected the three verified pilot takes under $pilotRoot" }

# Prefer the fresh three-shot LTX validation when it is available. The rest of
# the one-minute cut stays deterministic by using the three verified pilot
# takes as filler, so this script remains runnable before a full episode render.
$episodeRoot = Join-Path $projectRoot "episodes\the-voicemail-4a4a64"
$episode = $null
$freshVideos = @()
$freshShotIds = @("b01_establishing", "b01_dialogue", "b01_reaction")
$episodeJson = Join-Path $episodeRoot "episode.json"
if (Test-Path -LiteralPath $episodeJson) {
    $episode = Get-Content -Raw -LiteralPath $episodeJson | ConvertFrom-Json
    foreach ($shotId in $freshShotIds) {
        $shot = @($episode.shots | Where-Object { $_.id -eq $shotId }) | Select-Object -First 1
        if (-not $shot -or [string]::IsNullOrWhiteSpace([string]$shot.output_path)) { $freshVideos = @(); break }
        $candidate = Join-Path $episodeRoot ([string]$shot.output_path)
        if (-not (Test-Path -LiteralPath $candidate)) { $freshVideos = @(); break }
        $freshVideos += (Get-Item -LiteralPath $candidate)
    }
}
$useFreshValidation = $freshVideos.Count -eq $freshShotIds.Count

$dialogueRoot = Join-Path $projectRoot "episodes\the-voicemail-4a4a64\audio\dialogue"
$dialogue = @{
    3 = Join-Path $dialogueRoot "b03-establishing-job-20260908-025313-b142bcb7.wav"
    8 = Join-Path $dialogueRoot "b08-establishing-job-20260908-025352-c4d2c7f4.wav"
    12 = Join-Path $dialogueRoot "b12-establishing-job-20260908-025414-7e60ba01.wav"
}
foreach ($audio in $dialogue.Values) {
    if (-not (Test-Path -LiteralPath $audio)) { throw "Dialogue audio was not found at $audio" }
}

$segments = @()
for ($index = 1; $index -le 12; $index++) {
    $useFreshVideo = $useFreshValidation -and $index -le $freshVideos.Count
    if ($useFreshVideo) {
        $video = $freshVideos[$index - 1].FullName
    }
    else {
        $pilotIndex = if ($useFreshValidation) { $index - $freshVideos.Count - 1 } else { $index - 1 }
        $video = $pilotVideos[$pilotIndex % $pilotVideos.Count].FullName
    }
    $segment = Join-Path $segmentPath ("{0:D2}.mp4" -f $index)
    $audio = $dialogue[$index]
    if ($useFreshVideo) {
        # LTX-2.5 native audio is part of each fresh validation shot. Preserve
        # it so the dialogue shot exercises the model's speech path end to end.
        & $ffmpeg -y -hide_banner -loglevel error -i $video -t 5.04 -vf "scale=768:448:force_original_aspect_ratio=decrease,pad=768:448:(ow-iw)/2:(oh-ih)/2,format=yuv420p" -map 0:v:0 -map 0:a:0? -c:v libx264 -preset medium -crf 18 -c:a aac -b:a 160k -ar 48000 -ac 2 -movflags +faststart $segment
    }
    elseif ($audio) {
        & $ffmpeg -y -hide_banner -loglevel error -i $video -i $audio -t 5.04 -vf "scale=768:448:force_original_aspect_ratio=decrease,pad=768:448:(ow-iw)/2:(oh-ih)/2,format=yuv420p" -map 0:v:0 -map 1:a:0 -af "apad=pad_dur=5.04,atrim=0:5.04" -c:v libx264 -preset medium -crf 18 -c:a aac -b:a 160k -ar 48000 -ac 2 -movflags +faststart $segment
    }
    else {
        & $ffmpeg -y -hide_banner -loglevel error -i $video -f lavfi -t 5.04 -i "anullsrc=r=48000:cl=stereo" -t 5.04 -vf "scale=768:448:force_original_aspect_ratio=decrease,pad=768:448:(ow-iw)/2:(oh-ih)/2,format=yuv420p" -map 0:v:0 -map 1:a:0 -c:v libx264 -preset medium -crf 18 -c:a aac -b:a 160k -ar 48000 -ac 2 -shortest -movflags +faststart $segment
    }
    if ($LASTEXITCODE -ne 0) { throw "FFmpeg failed while creating segment $index" }
    $segments += $segment
}

$concatList = Join-Path $outputPath "concat.txt"
$lines = $segments | ForEach-Object { "file '$($_.Replace("'", "'\''"))'" }
$utf8NoBom = New-Object System.Text.UTF8Encoding($false)
[System.IO.File]::WriteAllLines($concatList, [string[]]$lines, $utf8NoBom)
$final = Join-Path $outputPath "the-voicemail-one-minute-animatic.mp4"
& $ffmpeg -y -hide_banner -loglevel error -f concat -safe 0 -i $concatList -c copy -movflags +faststart $final
if ($LASTEXITCODE -ne 0) { throw "FFmpeg failed while assembling the final animatic" }

$probe = & $ffprobe -v error -show_entries format=duration:stream=codec_type,codec_name,width,height,sample_rate,channels -of json $final | ConvertFrom-Json
$duration = [math]::Round([double]$probe.format.duration, 3)
$hasAudio = @($probe.streams | Where-Object { $_.codec_type -eq "audio" }).Count -gt 0
$manifest = [ordered]@{
    kind = if ($useFreshValidation) { "ltx_three_shot_validation_cut" } else { "assembly_smoke_test" }
    title = "The Voicemail"
    generated_at = (Get-Date).ToUniversalTime().ToString("o")
    duration_seconds = $duration
    width = 768
    height = 448
    fps = 24
    has_audio = $hasAudio
    source_videos = if ($useFreshValidation) {
        @($freshVideos | ForEach-Object { $_.FullName.Substring($projectRoot.Length + 1).Replace('\', '/') }) + @($pilotVideos | Select-Object -First 3 | ForEach-Object { $_.FullName.Substring($projectRoot.Length + 1).Replace('\', '/') })
    } else {
        @($pilotVideos | Select-Object -First 3 | ForEach-Object { $_.FullName.Substring($projectRoot.Length + 1).Replace('\', '/') })
    }
    dialogue_segments = @($dialogue.GetEnumerator() | Sort-Object Key | ForEach-Object { [ordered]@{segment = $_.Key; source = $_.Value.Substring($projectRoot.Length + 1).Replace('\', '/')} })
    final_video = $final.Substring($projectRoot.Length + 1).Replace('\', '/')
    note = if ($useFreshValidation) {
        "First three segments are fresh LTX-2.5 Distilled NVFP4 shots at the saved 512x288 profile; the remaining nine segments use verified pilot takes to make a one-minute review cut. Native LTX audio is preserved for the fresh shots."
    } else {
        "Assembly-only smoke test from verified local pilot takes. It does not claim new LTX generation."
    }
}
$manifest | ConvertTo-Json -Depth 6 | Set-Content -LiteralPath (Join-Path $outputPath "manifest.json") -Encoding utf8

Write-Output "Created $final"
Write-Output ("Duration {0}s · audio {1} · {2} segments" -f $duration, $hasAudio, $segments.Count)
