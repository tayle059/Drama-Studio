# The Last Train Â· one-minute pilot benchmark

- **Episode:** The Last Train (`the-last-train-06174e`)
- **Premise:** A night-shift train conductor finds a lost child's paper star on the last train and must decide whether to break the rules to reunite it with its owner before dawn.
- **Result:** 60.50s, 12 rendered shots, 12/12 with audio streams
- **Settings:** ltx2_25_22B_distilled_nvfp4 Â· profile 5 Â· 768x448 Â· 24 FPS Â· 8 steps Â· native LTX audio
- **Render time:** 49.9 minutes total; 249s average per shot
- **Memory:** peak GPU 5088 MiB / 8151 MiB; peak system 32042 MiB / 32060 MiB
- **Delivery:** YouTube landscape 1080p, attached subtitles, 66.5 MiB

## Files

- [Final video](the-last-train-youtube-1080p.mp4)
- [Episode record](episode.json)
- [Delivery manifest](../../episodes/the-last-train-06174e/exports/delivery-manifest.json)
- [Contact sheet](pilot-contact-sheet.jpg)

## Limitations

- The selected first-cut shots are establishing/ambient coverage; no spoken dialogue or lip-sync was included in this pass.
- Optional Qwen TTS was intentionally skipped to isolate native LTX audio; the refreshed model report now marks both Qwen TTS providers ready.
- All five characters currently point to one shared pilot reference image; use distinct references for production.
- Per-shot process isolation reloads the 22B model, making this validation run approximately 53 minutes.
