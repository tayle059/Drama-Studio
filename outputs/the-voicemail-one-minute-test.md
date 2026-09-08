# Drama Studio one-minute test

Generated 2026-09-08 from the local Drama Studio workspace.

## Result

The workspace now contains a playable 60.51-second review cut with H.264 video and AAC stereo audio:

`the-voicemail-one-minute-animatic/the-voicemail-one-minute-animatic.mp4`

The first three segments are fresh LTX-2.5 Distilled NVFP4 shots from the current episode: an establishing shot, Mara speaking one sentence, and her reaction. The same saved Mara reference image is used for all three. Nine verified pilot takes fill the remaining segments so the cut reaches one minute while the full episode render remains queued. Native LTX audio is preserved on the fresh shots and the saved Qwen3-TTS dialogue tracks remain available for the other story beats.

| Check | Result |
| --- | --- |
| Duration | 60.51 s |
| Video | H.264, 768×448 |
| Audio | AAC, 48 kHz, stereo |
| Segments | 12 × 5.04 s |
| File size | 5.62 MB |
| Output manifest | `the-voicemail-one-minute-animatic/manifest.json` |

The detailed three-shot measurements are saved in `outputs/the-voicemail-ltx-validation/report.md` and `report.json`.

## LTX render attempt

The saved `The Voicemail` episode remains intact at `episodes/the-voicemail-4a4a64` with its 36-shot plan and reproducible presets. The first fresh run exposed two environment problems: Numba was probing a protected `pymatting` cache directory, and the runtime had Transformers 4.57.3 instead of Wan2GP's 4.54.0 pin. Drama Studio now routes Numba's cache to writable app data, and the isolated runtime is aligned to Transformers 4.54.0/tokenizers 0.21.4. The next three runs completed locally under profile 5 with native audio.

Measured render times were 214.90 s, 198.79 s, and 198.63 s for the three five-second shots (612.32 s total). Wan2GP emitted 448×256 media from the 512×288 request; all three files have verified AAC stereo audio. Telemetry recorded a 3,577 MiB GPU peak, 32,039 MiB peak system memory used, and 21 MiB minimum available system memory. Profile 5 completes on this laptop but leaves almost no RAM headroom; a longer production run should use the recovery path and be monitored shot by shot.

## Reproduce the assembly test

From the Drama Studio folder, run:

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\tools\Build-One-Minute-Animatic.ps1
```

The script leaves each intermediate segment, the concat list, and a JSON manifest beside the final MP4.
