# Drama Studio one-minute test

Generated 2026-09-08 from the local Drama Studio workspace.

## Result

The workspace now contains a playable 60.506-second assembly smoke test with H.264 video and AAC stereo audio:

`the-voicemail-one-minute-animatic/the-voicemail-one-minute-animatic.mp4`

This file is an assembly test built from the three previously verified local LTX pilot takes. The takes are repeated in cut order and the three saved Qwen3-TTS dialogue lines are placed under the corresponding story beats. It verifies the local export path, video/audio muxing, cut length, and handoff artifact shape. It is labeled an animatic because it does not claim new LTX frames.

| Check | Result |
| --- | --- |
| Duration | 60.506 s |
| Video | H.264, 768×448 |
| Audio | AAC, 48 kHz, stereo |
| Segments | 12 × 5.04 s |
| File size | 5.89 MB |
| Output manifest | `the-voicemail-one-minute-animatic/manifest.json` |

## LTX render attempt

The saved `The Voicemail` episode remains intact at `episodes/the-voicemail-4a4a64` with its 36-shot plan and reproducible presets. New LTX generation was attempted for the first establishing shot at 512×288, eight steps, and profiles 4 and 5. A known-good pilot preset was also retried directly with profile 5. In each fresh run, PyTorch reported CUDA available and the RTX 5060 was idle, but Wan2GP stayed in startup/model-load CPU work with no stdout/stderr progress or MP4 after several minutes. The interrupted jobs were recovered as retryable; no model switch was made and no source shot was marked rendered.

The last successful LTX evidence remains the existing three-shot pilot: each shot is approximately 5.042 seconds at 768×448 with verified AAC audio. The next runtime investigation should focus on why the current Wan2GP process stalls before its first log line despite the same installed model and CUDA-enabled PyTorch environment.

## Reproduce the assembly test

From the Drama Studio folder, run:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\tools\Build-One-Minute-Animatic.ps1
```

The script leaves each intermediate segment, the concat list, and a JSON manifest beside the final MP4.
