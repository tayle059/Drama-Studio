# Drama Studio project goal

Build Drama Studio into a packaged, professional local cinema application for
creating hour-long episodic dramas. The application should coordinate the full
pipeline behind one episode workspace, similar in convenience to a personal
Higgsfield-style studio, while keeping generation local and reproducible.

The Overview tab should act as the production control surface: a live workflow
canvas exposes each handoff from planning through export, while the orchestrator
keeps the model provider for each stage ready and serialized on the laptop GPU.
The control surface also shows the exact provider and switching behavior behind
each stage, so a production run remains understandable and reproducible.
Cinema also gives each shot a reproducible full-frame viewfinder estimate so
lens, field of view, focus, aperture, framing, height, lighting, and movement
choices can be reviewed before spending GPU time.
The Cinema workspace keeps a visual shot strip beside the editable board so
active coverage, storyboard evidence, dialogue, duration, and review decisions
can be scanned before opening individual shot editors.

## Orchestration requirement

Drama Studio needs a heavy-lifting local orchestrator. It should manage model
selection, model startup and shutdown, VRAM-safe switching, job queues, retries,
storage, licensing records, and reproducible outputs without making the user
manually move files or restart services.

The orchestrator must:

- detect available local runtimes and model files;
- select the correct provider for writing, still images, voices, video, review,
  and assembly;
- unload competing GPU models before a render and restore the previous service
  afterward;
- unload competing LM Studio residents before writing/review jobs and restore a
  suspended writer after review success or failure;
- enforce one heavy GPU job at a time on the 8GB RTX 5060 Laptop GPU;
- queue episode work by scene and shot, with pause, retry, resume, and recovery;
- preserve prompts, seeds, references, model IDs, quantizations, settings, and
  measured outputs for every take;
- keep episode, season, cast, voice, reference, audio, video, subtitle, and
  export files in predictable folders;
- check disk space, model availability, license metadata, and renderer health
  before long jobs;
- expose progress, memory errors, retry recommendations, and the exact next
  action in the professional UI.

## Planned local model registry

The registry should include these models as swappable providers. Downloads are
staged only after a hardware and license check.

The enabled local stack currently uses about 76.5 GB in the runtime and the
orchestrator preserves at least 25 GB free. The optional sound-effect model
stays staged because FFmpeg and a licensed/CC0 library cover the first
production milestone on this 8 GB GPU.

| Role | Model | Planned use |
|---|---|---|
| Writing | Qwen3.8-9B uncensored GGUF in LM Studio | Premises, outlines, scenes, dialogue, shot prompts, continuity notes |
| Still-image baseline | Stability AI SDXL 1.0 | Character references, locations, props, storyboards |
| Still-image quality test | FLUX.2 Klein 4B FP8 | Higher-quality text-to-image, editing, and multi-reference images (installed) |
| Identity consistency | PhotoMaker V2 or Apache-licensed IP-Adapter | Reusing character identity across reference images |
| Video | Lightricks LTX-2.5 Distilled NVFP4 | Local image/text-to-video shots with audio |
| Voice cloning | Qwen3-TTS 0.6B Base | Repeatable character dialogue from permitted reference audio |
| Voice design | Qwen3-TTS 1.7B VoiceDesign | Described voices, emotion, timbre, and prosody |
| Speech recognition | OpenAI Whisper large-v3-turbo | Transcription, subtitles, dialogue checks, timing data |
| Visual review | Qwen3.8-27B via LM Studio | Optional frame, reference, and continuity analysis |
| Sound effects (deferred) | MOSS-SoundEffect v2 | Optional local effects generation after the core laptop pipeline is stable |

FFmpeg remains the deterministic assembly and export layer. Generative sound
effects remain a later optional provider because the strongest open candidates
are too large for this laptop's first milestone.

## Build order

1. Create the model registry and license/storage manifest.
2. Add a provider interface and local process manager for LM Studio, image
   generation, Qwen3-TTS, Whisper, LTX, and FFmpeg.
3. Add VRAM-aware scheduling and automatic unload/restore behavior.
4. Connect Qwen writing output to structured episode, character, scene, and shot
   records.
5. Add still-image generation, reference-image consistency tools, reusable
   location/prop continuity assets that flow into shot prompts and delivery manifests;
   support scene-level continuity passes for recurring sets and props, plus
   reproducible cinematic camera recipes (lens, height, focus behavior, and aperture).
6. Add voice assignments, voice generation, per-line audio replacement,
   per-shot sound-effect cues and episode ambience beds, Whisper transcription,
   measured subtitle timing, and subtitle export.
7. Add an editable editorial timeline for shot order, inclusion, planned and
   effective duration, dialogue, audio lanes, review state, and safe re-render
   invalidation before episode assembly, including deterministic cut and
   fade-to-black transitions.
8. Add supervised shot queues, pause/resume controls, retries, scene-scoped
  rendering, optional storyboard generation, resumable production runs, continuity review, episode assembly, and explicit LM Studio writer/reviewer model switching.
9. Benchmark each provider on the RTX 5060 Laptop GPU and select defaults based
   on measured quality, speed, memory, and disk usage; save a provider-readiness
   report with exact model IDs, endpoint state, probe latency, and GPU snapshot.
10. Package the complete orchestrator, UI, settings, one-click model checks, relocatable runtime and provider-Python selectors,
  versioned episode migrations, series continuity assets, next-episode creation, revision history, captioned exports, edit-list handoff, actionable failure recovery, logs, and recovery tools as the Windows Drama
  Studio application.

Episode persistence uses isolated atomic staging files and replace retries so
long-running batch workers and browser callbacks remain safe on Windows and
synced folders.

Each shot now records a deterministic source signature beside the last
successful render signature. Changes to the visual bible, continuity package,
camera direction, or render workflow automatically refresh the queue preset and
mark the previous output stale. The old video is retained as a take when a
replacement render begins, and preflight surfaces the reason before export.
Shot reference and ending-frame files are also fingerprinted by content, so a
replacement image at the same path cannot silently reuse an old render.
Storyboard stills persist their own source signature and are returned to the
missing-stills queue when the visual bible, cast reference, camera direction,
or identity settings change.
The contact sheet uses the same freshness check before displaying a planning
frame as current coverage.

Delivery manifests now preserve each included shot's source and rendered
signatures, reference fingerprints, render settings, storyboard provenance,
audio assignments, and orchestration job ID for reproducible handoff.

Cinema now supports a deterministic **take-variant pass** for a selected shot.
It renders two to four sequential seed variants under the same local LTX lock,
preserves each completed take with its seed and batch ID, and exposes pause,
resume, and stop controls. This gives the episode workflow a repeatable way to
explore performances while keeping every candidate available for review and cut
selection.

The Overview tab now includes a persistent production workflow map. It derives
stage status from the saved episode records and the same preflight gates used by
the renderer, and records the next action for Plan, Cast, Storyboard, Voices,
Render, Review, Edit, and Export.

The orchestrator's provider preflight now requires license metadata for every
enabled registry model, records that license on each job, and persists a targeted
recovery recommendation when a provider job is blocked or fails.
Retryable provider records now replay their saved storyboard, identity-reference,
voice, dialogue-audio, transcription, or video-render operation in the background,
with a fresh terminal job state and the same episode-saving workflow. Jobs whose
payload is only an editor request remain queued until that editor action is run
again, so the history never claims a retry happened when it did not. New local
AI story-plan, screenplay, scene-coverage, shot-direction, cast, continuity,
and editorial-cut jobs persist a replay handler as well, allowing those passes
to recover without re-entering their settings.
New visual-review jobs persist the shot, take, and focus context so a failed Qwen
frame review can be replayed from job history too.

The Story & Queue tab now includes a supervised **Build episode blueprint**
action. It uses the local writing model to persist the beat plan, expand one
filmable screenplay scene per beat, save the parsed scene cards, and create
editable shot placeholders in one recoverable pass; it deliberately stops
before storyboard, voice, and video generation so editorial review remains a
clear gate before GPU work.
It also includes a resumable **AI scene coverage pass** that applies the local
director model to every uncovered screenplay scene in order, records the scene
coverage batch, and skips packages that are already saved.
Story & Queue also includes a resumable **AI shot direction pass** that drafts
each queue placeholder through the local writer, persists the direction before
the next shot, and skips existing AI direction when the pass is resumed.
The Cast library also includes an **AI cast pass** that extracts named
screenplay characters through the local writer, preserves manual cast cards,
creates reviewable appearance and voice direction for missing characters, and
records the source screenplay timestamp so changed scripts trigger a fresh pass
before identity references are generated.
Cinema also includes a resumable **episode AI review pass** that sends one
representative frame from each rendered shot to the local Qwen3.8-27B vision
provider in cut order, persists the review against the current video
fingerprint, and supports pause, resume, safe stop, and recovery through the
orchestrator batch history.
The Episode & export tab also includes a review-gated **AI editorial cut plan**
that converts saved shot reviews and media facts into Keep/Maybe/Reject
recommendations, preserves human take ratings, records rendered-output
fingerprints, and refuses to apply a stale plan after a re-render.

The first success criterion is a repeatable local workflow that can take a
premise through a short scripted scene, reference character, voiced dialogue,
playable LTX shot, subtitles, and an assembled export while retaining enough
metadata to reproduce the individual shot.
