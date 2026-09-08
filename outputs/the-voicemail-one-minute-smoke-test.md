# The Voicemail · one-minute smoke test

Requested: 1 minute · active cut: 12 × 5-second shots (60 seconds).

The local story package completed: 12 beats, 4 screenplay scenes, 2 characters, a four-field visual bible, and two saved Qwen3-TTS voices. Three dialogue tracks were synthesized at 24 kHz.

LTX-2.5 video rendering was attempted at 768×448/profile 5, then 512×288/profile 5 and 512×288/profile 4. A fourth clean 512×288/profile 4 probe verified the corrected handoff: ComfyUI released its cached SDXL weights and LM Studio was unloaded before Wan2GP started. Wan2GP still showed no GPU activity during the measured window and produced no MP4.

The episode remains saved and ready to resume after the remaining Wan2GP/CUDA performance issue is resolved. The JSON report records settings, timings, model IDs, the handoff verification, and resume state.
