# Drama Studio 0.99.57

A personal cinema workspace for local LTX-2.5 video and native dialogue generation.

The product direction and model-orchestration scope are recorded in
[PROJECT_GOAL.md](PROJECT_GOAL.md). The guided-workflow redesign and measurable
cleanup phases are recorded in [UX_CLEANUP_PLAN.md](UX_CLEANUP_PLAN.md).

Version 0.99.57 continues the guided-workflow redesign. Home now shows one
plain-language next action, a five-stage creative progress rail, recent episode
cards, and one persistent AI job bar. The bar reports parent-stage and child-item
progress and identifies a run left by a closed session so it can be recovered
without guessing. Model health, benchmarks, handoff details,
and raw job recovery moved to **Settings & diagnostics**. Startup hydration no
longer renders orphan provider-job or shot-browser selectors above the
workspace. During a
long-running job, the shared bar reveals Pause, Resume, Stop, or one recovery
action for the saved run. Export results now
remain inside **Export**, and normal creative screens no longer require manual
refresh buttons.

The local Qwen writer requests explicitly disable hidden reasoning for reliable
structured responses. Short-target cuts preserve one scene per beat while
favoring dialogue and reaction coverage, with alternate shots left available
for editing.

The shared job-action rules live in [ui/job_controls.py](ui/job_controls.py),
so the packaged desktop shell can reuse the same recovery behavior without
constructing the full Gradio interface.

The shared shell stylesheet now lives in [ui/app.py](ui/app.py). Keeping the
visual shell assets separate from the adapter is the first step toward moving
the guided workspaces into small, testable UI modules without changing the
existing production behavior.

The compact Home workspace is now constructed by [ui/home.py](ui/home.py).
It returns the named components still consumed by the legacy callbacks, so the
guided screen can keep its simple surface while the adapter is split safely.

The guided Create header is now constructed by [ui/create.py](ui/create.py).
Advanced screenplay, queue, provider, and render inspectors remain in the
adapter behind the same disclosure controls while the primary story action has
its own small, testable boundary.

Create now puts the advanced focus selector inside one collapsed **Advanced
tools** panel, so the default story screen presents the prompt, package review,
and next action without exposing technical choices.

Create now begins with one episode description and **Build episode plan**. The
guided action drafts beats, expands a screenplay, extracts cast suggestions,
creates a repeatable visual direction, and asks the local writer for scene-aware
coverage and shot direction. **Approve story package** records a fingerprint of
the reviewed creative material; later story edits automatically reopen that
approval gate. Individual writing and queue operations are removed from the
default path while their existing implementations remain available for the
advanced workflow migration.

Approval actions stay hidden until their package is ready to review, so the
guided path presents one actionable next step instead of a button that can
only return a validation error.

Review follows the same rule: **Approve cut** appears only after the exception
queue is clear, then reappears when a later edit or take decision reopens the
cut gate.

Export now enforces the third gate in both the interface and the adapter:
**Export episode** appears only after the approved cut passes export preflight,
and direct calls cannot bypass that checkpoint.

Home now marks delivery ready only when the saved export still follows a clean,
approved cut, so an older final file cannot mask a reopened Review checkpoint.

When delivery is gated, Export provides one **Open Review** action that routes
directly to the exception queue; after approval and passing preflight it swaps
to the single **Export episode** action.

Create also includes a compact story-package preview. The preview is rendered
by the standalone `presenters/create.py` module so the same review surface can
be reused by the packaged desktop shell. The manual screenplay
editor, data tables, queue controls, and individual passes stay inside a real
collapsed advanced inspector until you select **Show advanced tools**, so the
guided path remains readable without removing the existing production controls.

Characters follows the same pattern: the approval card, identity editor, and
reference board are always visible, while cast extraction, ComfyUI reference
generation, and the Qwen3-TTS voice lab stay inside a collapsed inspector until
you select **Show advanced character tools**.
The default Characters view also includes a compact board that groups each
character's reference, appearance, voice direction, shot usage, and linked
locations or props, followed by the shared visual language.
The board and cast/style approval card are rendered by the standalone
`presenters/characters.py` module; local file resolution remains in the app
adapter so the same view model can be reused by the packaged desktop shell.
Review's exception queue is rendered by `presenters/review.py`, which keeps
the plain-language cut approval state independent from the take editor and
media adapters.
Export's delivery decision card is rendered by `presenters/export.py`, so
preflight, review-gate, and saved-package states share the same pure view
contract across the Gradio app and packaged shell.
The shared AI job bar is rendered by `presenters/job.py`; run reconciliation,
resume detection, and provider inspection stay in the adapter while every
workspace receives the same working, warning, or idle presentation.
Review's visual shot strip is rendered by `presenters/shot_strip.py`; local
thumbnail resolution stays in the adapter while the reusable presenter formats
selection, render state, dialogue, and cut metadata.
The production workflow graph is rendered by `presenters/workflow.py`; the
adapter supplies dependency-aware stage rows and status while the reusable
presenter owns the escaped SVG markup.
The technical camera viewfinder and full-frame estimates are rendered by
`presenters/camera.py`; the adapter keeps the existing shot-editor callback
names while the reusable presenter owns the escaped preview markup.
Review keeps the exception queue, screening room, shot board, and shot strip in
the normal path; take decisions, take switching, shot editing, and browser
filters open with **Show advanced shot tools** when a shot needs intervention.

Create's optional technical controls are organized by **Advanced focus**:
Story & screenplay, Coverage & direction, World continuity, or Production &
delivery. Choose one inspector at a time, or explicitly show all advanced
tools when you need the complete toolbox.

Wan2GP render launches now use unbuffered Python output and persist the per-shot
stdout/stderr logs, so a long model load remains visible and recoverable after a
closed session.
If a direct render is interrupted from the console, the shot and orchestrator
job are saved as retryable failures and the GPU slot is released cleanly.
Wan2GP renders also route Numba's cache to the app data folder. This avoids a
Windows permission stall in the protected `pymatting` cache and keeps the
isolated runtime on the documented `transformers==4.54.0` and
`tokenizers==0.21.4` compatibility pair.

The first completed LTX validation is saved in
`outputs/the-voicemail-ltx-validation/report.md`. It contains fresh
establishing, dialogue, and reaction shots with one shared character reference,
native audio, seeds, presets, and measured render times.

Episode storage now sits behind a small repository adapter. The Gradio shell
keeps its existing callbacks, while the same path, load, choice, and status
contract is available to the packaged desktop shell and independent tests.

Direct renders now sample GPU and system memory while Wan2GP runs. The values
are attached to the shot and included in episode benchmark reports, so a
profile change can be based on measured laptop usage rather than guesswork.

Review now starts with a **Review by exception** queue. It lists only included
shots with missing or failed renders, unresolved take decisions, or saved
medium/high AI review issues. Passing shots stay out of the way, and **Approve
cut** saves a fingerprint so later cut changes reopen the review gate. Each
listed issue can be accepted, prepared for regeneration, or opened in the
advanced shot editor.

Export starts with a delivery card and one **Export episode** action. The
YouTube preset and subtitle choice remain visible; that action creates the
video, subtitles, manifest, edit list, project backup, and handoff ZIP. Timeline
editing, render settings, recovery, audio-bed controls, and detailed preflight
rows are available through **Show advanced export tools**.

Review follows the same pattern: the screening room, take decision, shot board,
and visual shot strip stay visible, while the detailed shot inspector,
continuity controls, camera recipe, and render actions appear after selecting
**Show advanced shot tools**.

After you approve the story package and **Cast & style**, Create reveals one
**Generate episode** action. It uses the saved local settings to generate saved
dialogue, render the included shots, and assemble the delivery package. The
full supervised pipeline remains available inside Export for advanced control.
Two plain-language options can extend that same run with local storyboard stills
and an AI visual-quality pass; both are off by default so the first render stays
light on the laptop GPU.
The persistent job bar follows the parent run and its active child pass, so a
long render reports stage and shot progress while it works. If production is
interrupted, the bar identifies when a saved resume is available.

The guided path also has a separate **Cast & style** checkpoint in
**Characters**. Review the generated identity cards, references, voice
direction, and visual bible there, then choose **Approve cast & style** before
rendering. Changes to wardrobe, references, voices, locations, props, or the
visual look reopen this checkpoint without invalidating the approved narrative
package.

The Windows launcher keeps editable episodes, generated media, caches, reports,
and logs in the per-user `Drama Studio\\Data` folder. The installed program
directory contains the app code and can be upgraded without overwriting your
creative work.

The local model registry lives in [model_registry.json](model_registry.json), and
[orchestrator.py](orchestrator.py) owns model switching, one-heavy-job GPU
serialization, persisted job records, artifact tracking, and best-effort LM
Studio unload/restore. [provider_runtime.py](provider_runtime.py) probes whether
each registered local runtime is installed and reachable before work is queued.
The progressive-disclosure rules are shared in [ui/visibility.py](ui/visibility.py)
so the guided shell and future desktop surfaces use the same advanced-inspector
behavior.
Image jobs pass the saved ComfyUI endpoint through that same orchestrator, so
cache release and provider bookkeeping follow a custom local ComfyUI address.
Writing and visual-review jobs also pass their selected LM Studio model through
the orchestrator; the local `lms` CLI loads the requested model when the API has
no model loaded or has a different model active.
Every new episode receives an `orchestration.json`
manifest plus `jobs`, `logs/orchestrator`, `assets`, and `exports` folders. The
orchestrator records the exact registry model, prompt/seed payload, timing,
artifacts, and failure state so a shot or writing request can be retried or
reproduced later. **Settings & diagnostics** exposes provider health, recent jobs, and
recovery for jobs left running by a closed session.
Retrying a failed storyboard, character reference, voice, dialogue-audio,
transcription, or video-render job now replays the saved operation in the
background from its persisted payload. The retry gets its own job record and
the original workflow updates the episode again; unsupported writing-only
records remain queued for the original editor action. New local AI story-plan,
screenplay, scene-coverage, shot-direction, cast, continuity, and editorial-cut
jobs also save a replay handler, so those writing passes can be retried without
re-entering their settings. New Qwen visual-review jobs also retain the shot,
take, and review-focus context needed to replay a failed frame review.

**Characters** includes an optional **Generate a local character reference**
panel. The orchestrator starts the local ComfyUI API on demand when an image
job needs it; place an SDXL checkpoint in its
`models/checkpoints` folder, use **Discover checkpoints**, then generate a
portrait. Drama Studio saves the image inside the episode, makes it available
to the shot reference picker, and records the prompt, seed, checkpoint,
ComfyUI prompt id, and orchestration job.
After saving a primary reference, choose **SDXL + IP-Adapter identity** or
**SDXL + PhotoMaker identity** to generate another angle or wardrobe direction
while reusing the character's facial reference. The matching ViT-H encoder and
PhotoMaker V2 ComfyUI node are installed under the local ComfyUI model library;
each result records both the source reference and the staged ComfyUI input path.
**FLUX.2 Klein quality** is also available for a slower text-to-image quality
pass and uses the local Qwen FP4 text encoder and FLUX VAE.

Characters also includes **AI cast pass · screenplay to editable
characters**. After saving a screenplay, the local LM Studio writer extracts
its named character cues and proposes conservative, repeatable appearance and
voice direction. Existing manual cast cards are preserved; new cards are saved
without images so you can review them before generating identity references.
The pass records its model, endpoint, source screenplay timestamp, created
character IDs, and review rows in the episode, and warns when the screenplay
changes so an old cast extraction cannot be mistaken for current continuity.

Before spending video time, open a saved shot in **Review → AI storyboard still · ComfyUI**
and generate a landscape planning frame. The pass uses the saved cast, visual bible,
camera direction, dialogue, seed, and selected SDXL checkpoint; **SDXL + IP-Adapter
identity** reuses the shot's cast reference when one is available. The resulting still,
prompt, seed, reference path, ComfyUI prompt id, and orchestration job are saved with
the shot and appear in the episode contact sheet. Editing the shot direction clears the
old planning frame so a stale still cannot be mistaken for current coverage.
Use **Save still settings** in Characters to keep the ComfyUI endpoint, checkpoint,
and identity method with the episode; those settings return automatically when the
episode or a template-derived next episode opens.

Create includes a **Location and prop continuity library**. Save reusable
places and story objects with reference images, descriptions, and continuity notes,
then assign them to a shot from Review. The saved world direction is added to both
the Wan2GP preset and the ComfyUI storyboard prompt, and is included in the delivery
manifest. Applying a changed asset marks the shot for a fresh take and clears its
stale storyboard still while preserving the previous take in history. The nested
**Apply a continuity package to an entire scene** pass assigns one location and a
shared prop set to every shot in a scene, keeps old takes for comparison, and shows
a scene continuity board before the render queue runs.

Characters also includes a **Voice lab** backed by Qwen3-TTS. Choose
**Voice design** to create a reusable character voice from a written description,
or **Voice clone** when you have permission to use a reference recording and its
transcript. Point the model field at a local Qwen3-TTS model directory; Drama
Studio blocks implicit downloads, and the **Allow model download** checkbox is an
explicit opt-in. Generated WAV files, model choice, language, voice direction,
reference metadata, sample rate, and orchestration job are saved with the episode
so dialogue can be reproduced later.

Review also includes an **Episode AI review pass** backed by the local
Qwen3.8-27B vision model. Preflight lists every rendered shot in cut order;
the pass reviews one representative frame at a time, saves the review and a
fingerprint of the reviewed video, and can be paused, resumed, or stopped
without losing completed reviews. A later render invalidates that fingerprint,
so a review from an older take cannot silently stand in for the current cut.

Export also includes an **AI editorial cut plan**. The local
writer compares rendered shot direction, dialogue, saved visual reviews, and
media facts, then proposes Keep, Maybe, or Reject decisions with reasons. The
plan is review-only until you explicitly apply it; applying it changes only
cut inclusion, preserves human take ratings, and refuses to apply when a shot
has been re-rendered since the plan was drafted.

For a saved shot with spoken words, **Generate Qwen3-TTS line voice** uses that
character's saved voice and assigns the resulting WAV only to that shot. LTX
native audio remains the default until this action is used. Export preflight checks
the selected track, and the episode assembler pads or trims it to the measured
shot duration before concatenating the cut. Changing the line or speaker clears
the old assignment so a previous take cannot be exported by accident.

For an episode-wide pass, open **Create → Dialogue audio pass**. Run its
preflight to find unassigned speakers or missing cast voices, then generate the
lines in cut order. Existing WAVs are skipped, each new line is recorded as its
own Qwen3-TTS orchestration job, and **Missing line audio only** resumes a stopped
or recovered pass without repeating completed work.

For delivery, **Export → Supervised production pipeline** sequences
queue preflight, the optional dialogue pass, supervised shot rendering, and
FFmpeg assembly. It records a parent production run with stage results in
**Recent batch runs**, so a stopped stage can be resumed from the corresponding
queue or audio pass instead of starting the episode over.
Long dialogue and render passes can be **paused** at the next shot or line
boundary, then resumed without clearing completed work. **Stop** still finishes
the active shot or line before leaving the remaining queue ready for recovery.

The **Music and ambience bed** panel accepts a permitted local WAV, MP3, FLAC,
M4A, or OGG file. Drama Studio stores it in the episode, loops it to the cut
length, mixes it under the shot audio at the saved gain, and records the bed in
the export metadata. Export preflight blocks a missing saved bed before FFmpeg
runs.

Review also has a **Shot sound design** lane for one local cue per shot. Save a
WAV, MP3, FLAC, M4A, or OGG effect with its gain and optional loop setting;
Drama Studio stores the cue under the episode, mixes it under native LTX or
Qwen3-TTS audio during export, shows it in the shot board, and writes it into
the delivery manifest. Missing cues block export rather than being silently
skipped.

The same Review panel includes **Speech review · Whisper**. After a take is
rendered, point the model field at a local Whisper large-v3-turbo directory and
transcribe the selected take. Downloads are blocked unless explicitly enabled.
Drama Studio saves the transcript, detected language, segment timing, model
reference, and orchestration job. When present, those measured segments drive
the episode SRT; shots without a transcript continue to use their scripted line
and measured media duration.

For a packaged Windows install, open `dist\Drama Studio\Install Drama Studio.cmd`.
It copies the app to `%LOCALAPPDATA%\Programs\Drama Studio` and creates Desktop and
Start-menu shortcuts. You can remove it later with `Uninstall Drama Studio.cmd` in
the installed folder. You can also launch `dist\Drama Studio\Drama Studio.exe`
directly as a portable copy.
The native launcher starts the local server, waits for it to be ready, and opens the
cinema workspace in your browser. It stops the local server when the launcher closes.
Its setup screen lets you browse for both the LTX runtime and the ComfyUI folder,
plus the Python executable used by ComfyUI, so relocating either installation or
using separate Python environments does not require editing environment variables.
The launcher auto-detects the common uv Python installation used by the local
ComfyUI checkout when no project-local venv is present.
Use **Check models** in that launcher to refresh and open the local readiness
report for the selected folders before starting a long render.
Use `Install Drama Studio.cmd` inside that folder to create desktop and Start-menu shortcuts.
The included settings point to the existing Python environment, model files, and FFmpeg at
`C:\Users\tayle\Documents\Codex\LTX-Drama`; the launcher lets you change that path.
Episode data lives in the app folder's `episodes` directory. The large local model files are not copied into the package.
If you move the LTX-Drama or ComfyUI folders, the launcher settings are enough:
the model manifest remaps recorded absolute paths onto the selected runtime roots
before checking checkpoints, encoders, VAEs, and custom nodes.

The local model installation is recorded in `model_paths.json`. The current setup includes
the Wan2GP LTX-2.5 NVFP4 video runtime, LM Studio Qwen writing and vision models, SDXL,
FLUX.2 Klein FP8, PhotoMaker V2, an SDXL IP-Adapter, both Qwen3-TTS voice models, and the
official Whisper large-v3-turbo checkpoint, plus the FLUX Qwen text encoder and VAE required for
its native workflow. The launcher starts ComfyUI on `127.0.0.1:8188`
when its local checkout is available, so the still-image provider is ready when the cinema
workspace opens. The MOSS sound-effects model remains staged until the core pipeline is
benchmarked.

To recheck the installation after moving or updating a runtime, run
`C:\Users\tayle\Documents\Codex\LTX-Drama\.venv\Scripts\python.exe model_setup_report.py`
from the app folder. It writes `outputs/model-setup-report.json` and
`outputs/model-setup-report.md` with disk reserve, GPU, provider, and smoke-test status.
The LTX provider check verifies the complete Distilled NVFP4 checkpoint set,
including its video transformer, connectors, projection, VAEs, and vocoder.

**Home** is the episode control room. It shows screenplay, cast/reference,
coverage, review, and export readiness in one place, then gives the next production
step that is blocking the cut. Home refreshes automatically after long batch and
review sessions.

**Settings & diagnostics** includes a **Provider readiness benchmark**. It probes every enabled
model adapter and the FFmpeg assembly layer without starting a generation, then saves
`benchmarks/provider-benchmark-report.json` and `.md` inside the episode. The report
records exact model IDs, endpoints, probe latency, GPU snapshot, and any blocked
provider so a long render starts from measured evidence.

Episode records use isolated atomic writes with retry-on-share so batch workers,
browser callbacks, and OneDrive sync cannot collide on a shared temporary file.

Rendered shots also carry a deterministic source signature. Editing the visual
bible, continuity inputs, camera direction, or render workflow refreshes the
queue preset and marks any affected completed shot as **ready · stale**. The
previous video is preserved as a take when the replacement render starts, and
the production preflight shows why a fresh render is required before delivery.
Reference and ending-frame files are fingerprinted by content, so replacing an
image at the same path is detected as a source change too.
Storyboard stills carry the same kind of source signature; changing the visual
bible, cast reference, camera direction, or identity settings moves the still
back into the missing-stills queue instead of silently reusing it.
The contact sheet follows that same check, so stale planning frames are not
presented as current shot coverage.

The delivery manifest now carries each shot's source and rendered signatures,
reference-asset fingerprints, exact render settings, storyboard provenance,
audio/voice assignments, and orchestration job ID. A final handoff therefore
retains the evidence needed to reproduce or audit every included shot.

Settings & diagnostics also includes a persistent **Production workflow map** and a live SVG
workflow canvas. They follow the episode's saved records and preflight gates
through Plan, Cast, Storyboard, Voices, Render, Review, Edit, and Export. Each
stage shows its evidence and the next action; the map is saved as
`edit/workflow-map.png` so it survives restarts and project backups, while the
canvas refreshes as the queue changes.
The adjacent **Stage-to-model handoff** table shows the exact local provider,
runtime, readiness state, and switching behavior for every stage, including the
LTX video renderer, ComfyUI image tools, Qwen3-TTS, LM Studio review, and FFmpeg.

When an episode opens, Drama Studio automatically discovers the models currently
loaded in LM Studio and hydrates the saved writing-model selection. If LM Studio is
temporarily offline, the saved endpoint and model remain intact and can be retried
from **Test local AI**. The writing control will not silently keep the registered
vision-review model; it prefers the configured writer model, then a loaded non-review
model, and reports that choice in the status line.

Before a provider job takes the GPU, the orchestrator checks the enabled registry
model, its license metadata, free disk space, and the single-job GPU gate. Failed
jobs retain the exact model license alongside the prompt/settings record and show
an actionable recovery recommendation in **Recent orchestration jobs**.
When LM Studio is used for writing or review, the scheduler unloads competing
resident models before loading the selected model and restores the suspended writer
after review success or failure, so an interrupted vision pass does not strand the
GPU in the wrong model.

The **New episode** panel records season, episode number, and target runtime when a
project is created. Those values travel with backups and the production dashboard, so
an hour-long series stays organized as a real episodic library instead of a list of
untitled renders.
Choose **Start from template** to carry a series forward: Drama Studio copies the
selected episode's cast reference board, voice labels, render workflow, camera
presets, visual bible, and location/prop continuity library into the new episode.
The screenplay, story plan, and shot queue stay empty so
the next episode starts clean while visual continuity remains available immediately.
Home also includes a **Series library** with season/episode codes, render
and cut readiness, planned minutes, template source, and the last update time so a
multi-episode production can be reviewed from one slate.
When the bundled **The Voicemail** project is present, **Open one-minute sample**
opens its ready-made video preview on Home. The full episode queue remains available
in Review for production work.
Use **Create next episode from selected** to increment the episode number and carry
the current series library forward without re-entering the template settings.
Settings & diagnostics also includes **Local renderer readiness**. Use **Run system check**
to verify the configured LTX runtime, Python environment, Wan2GP entrypoint, drama
configuration, FFmpeg, NVIDIA GPU probe, and available system memory before starting
a long render. It checks the paths without loading the video model and blocks only
when less than 1 GiB of system memory is available.

Review also has a **Render preflight** for the selected shot. It checks the runtime,
free disk space, saved direction, cast links, reference files, and dialogue speaker
and current system-memory headroom before GPU work begins. Blocked checks stop the
render with a specific repair message.
Completed takes are inspected with the local FFprobe binary and retain measured
duration, dimensions, codecs, file size, and audio presence in the episode record.
Dialogue renders without an audio stream are marked as errors instead of being
silently accepted into the cut.
The Review screening room surfaces those facts for the selected take, including its
seed and render time, so review decisions can be made against the actual output.
The episode shot board also summarizes audio presence, resolution, and take review
state for every shot, while older shots without inspection metadata remain readable.
Review also shows a compact **Visual shot strip** beside the board. It keeps active
shots in cut order, displays saved storyboard or review evidence when available,
and surfaces duration, cut inclusion, dialogue, and take rating without opening
each editor card.
For long sessions, **Recover interrupted renders** repairs shots left in `rendering`
after a closed or crashed session. It verifies any completed output with FFprobe and
marks missing output as retryable error state; use it after confirming Wan2GP is no
longer running.
The supervised production pipeline also saves its provider and delivery settings.
If a session closes during that pipeline, **Resume last interrupted pipeline** starts
an incremental run from the saved configuration. Existing storyboard stills, voice
tracks, and verified video takes are reused; the interrupted run remains in history
as an audit record.
Renderer failures are translated into a next action in the activity status. GPU
memory errors recommend 512×288 and profile 4; missing ComfyUI, LM Studio, FFmpeg,
and media verification errors point to the exact local service or repair step.

**Create** is the episode-level starting point. Create or refresh a
twelve-beat story plan from the premise, review the beat summaries, and draft an
ordered queue. Choose **Scaffold** for three reviewable shots per beat, **Expanded**
for six, or **Target coverage** to create enough five-second placeholders to roughly
cover each beat's planned minutes. These are editable shot placeholders,
so the queue shows what will consume GPU time before you generate anything.
For a faster first pass, **Build episode blueprint** runs the local writer through
the saved twelve-beat plan and one scene per beat, saves the parsed screenplay,
and creates the selected editable shot coverage in one supervised action. It
stops before storyboard, voice, or video generation so the producer can review
the complete blueprint before any GPU-heavy work begins; each stage remains
recoverable if the writer or a file save is interrupted.
Queue shot types also seed the Cinema camera controls with a practical starting
template (establishing, dialogue, reaction, insert, or transition). Apply a
different template or override framing, movement, lighting, lens, and depth of
field before saving the shot.
**Generate next queued shot** renders the first unfinished queue item in order and
refreshes the board after it completes.
**Generate all queued shots** runs the remaining cut in order as a supervised
batch, reports elapsed time between shots, stops on the first failure, and leaves
completed takes saved so you can resume safely.
Use **Batch scope** to render all unfinished shots, only unrendered shots, only
shots in error, or only shots included in the cut. The selected scope is shown in
preflight and saved with the batch run, so retrying a failed subset does not
silently expand into the full episode queue.
Use **Batch scene** to narrow that same preflight and render pass to one scene;
the selected scene is saved in the batch history and also applies to the
supervised production pipeline, including its optional dialogue pass.
**Stop batch after current shot** requests a safe stop without killing the active
LTX render; the current shot finishes, the remaining queue stays untouched, and
**Generate all queued shots** can resume from the next unfinished shot.
**Preflight entire queue** checks every unfinished shot in cut order before a
batch starts. It reuses one renderer readiness snapshot, checks each shot's
direction, cast, references, dialogue speaker, and available disk, and lists the
specific blockers to fix. The batch button runs this check automatically and
will not spend GPU time while any queued shot is blocked.
Every supervised batch is also saved in **Recent batch runs** with its run id,
status, completed count, timestamps, and failure or stop detail. A run left as
active after a closed session is marked interrupted when you use **Recover
interrupted renders**, so the history remains honest and the queue can resume.
The **Supervised production pipeline** can also include **Generate storyboard
stills**. When enabled, it runs the selected ComfyUI storyboard scope and scene
first, then continues through saved dialogue audio, LTX video, and deterministic
export. Each stage is persisted in the parent production run, so a failure or
safe stop identifies the exact stage that needs recovery.

The **Screenplay workspace** accepts a local screenplay draft, parses conventional
`INT.`/`EXT.` scene headings and uppercase character cues into scene cards, and
keeps that parse in the episode record. **Create draft shots from screenplay**
turns those cards into editable establishing, dialogue, and reaction coverage;
the shots remain drafts until you review and generate them in Review.
When LM Studio is available, **Draft screenplay with local AI** creates a compact
opening sequence from the episode premise and fills the editor with an unsaved,
parsed draft. Review and revise the text, then use **Save & parse screenplay** to
make it part of the episode; the AI draft never silently replaces saved writing.
When a twelve-beat plan is already saved, **Expand plan into screenplay** asks
the local writer for one filmable scene per beat. The expanded draft stays
unsaved until you review it and press **Save & parse screenplay**, so a full
episode can move from beats to scene cards without overwriting approved text.
After saving, choose a scene in **Scene for AI coverage** and use **Generate AI
scene coverage** to create a tailored package of 3–8 establishing, dialogue,
reaction, insert, or transition shots. The package is added as editable drafts
with deterministic seeds and saved direction; running it again for the same
scene does not create duplicates.
Use **Preflight AI coverage** and **Generate AI coverage pass** to run that same
director pass across every screenplay scene in order. The pass is serialized
through the local writer, records a resumable `scene_coverage` batch, and can be
paused or safely stopped between scenes. Existing scene packages are skipped,
so rerunning after a stop or a closed session continues with the uncovered
scenes while preserving every completed shot package.

For a longer queue, use **AI shot direction pass · local writer**. Preflight
shows every draft placeholder, then the supervised pass drafts one shot at a
time and saves action, dialogue, camera direction, and continuity notes before
moving on. **Missing AI direction** skips completed drafts; **All draft shots**
refreshes every draft. The pass records a resumable `queue_draft` batch and
supports pause, resume, and safe stop, so an hour-long episode can be staged in
small recoverable writer jobs before any GPU rendering begins.

Every successful episode export also writes `exports/delivery-manifest.json`.
It contains the included shot order and timeline, source and assembled media
paths, prompts, seeds, references, dialogue choices, review decisions, media
facts, workflow settings, and SHA-256 hashes for the handoff files. The
manifest is available beside the exported episode in Export
and travels with project backups.
Use **Create delivery package** after export to create a compact ZIP containing
the final video, the manifest, subtitles when present, and a `DELIVERY-INFO.txt`
handoff note. The package excludes the working queue, source takes, and model
files, so it is suitable for moving the finished episode to an editor or
publishing workstation.

**Refresh cut timeline** creates a local editorial timeline showing scene bands,
shot order, planned durations, excluded coverage, render state, and take decisions
before export. It is saved with the project under `edit/storyboard`.
The editable timeline table beside the image exposes the planned and effective
timings, dialogue, voice/effect lanes, review state, and shot status in one place.
Change **Order**, **Include**, **Duration (s)**, or **Transition** (`Cut` / `Fade`)
and choose **Save editorial changes**. A fade is rendered as a deterministic
fade-to-black at the boundary during assembly; hard cuts remain the default.
A duration edit archives the current rendered take and returns the shot to draft
so the next render matches the new cut; order, inclusion, and transition edits
are safe to make without re-rendering.
Use **Queued shot to edit in Review** to load a queue item into the shot inspector
before you revise its camera direction, dialogue, reference, seed, or duration.
The beat table is editable in place; save beat titles, summaries, and planned
lengths before drafting the queue. Cinema also stores continuity notes on each
shot and sends the character's explicit voice continuity label into the saved
local preset.
Run the continuity check before rendering to find missing references, stale
rendered files, unassigned dialogue, reused seeds, and queues that are much
shorter than the episode target.
**AI continuity review** adds a read-only script-supervisor pass through the
local LM Studio endpoint. It checks the saved visual bible, cast, screenplay,
and shot queue for wardrobe, prop, eyeline, geography, emotional-state, and
speaker-continuity risks, then returns shot-specific fixes without changing the
episode. Keep the deterministic continuity check as the final render gate.
In the Review screening room, **AI visual review · Qwen3.8-27B** sends a
midpoint frame from the selected take to the configured local LM Studio vision
model. Choose a focus for continuity/performance, composition/identity, or
lip-sync/audio cues. The structured score, strengths, issues, representative
frame, model id, and orchestrator job are saved on that take, so a reopened
episode shows the same editorial decision and its source evidence. A still
frame cannot prove audio or lip sync; the review labels those limits for the
separate Whisper and dialogue-audio checks. The review runs in the background
with progress updates, so a slow local vision model does not freeze the studio.
If LM Studio is running a local OpenAI-compatible server on
`http://127.0.0.1:1234`, **Draft beats with local AI** turns the premise into
editable twelve-beat summaries. The app sends that request only to the endpoint
shown in the field; the template planner remains available when no text model is running.
Use **Test local AI** first to query the local `/v1/models` endpoint without
generating text. The status shows whether the server responds and which local
models are available, so a drafting failure is easier to diagnose. Select the
model you want in **Local AI model**, then press **Save AI settings**. The
endpoint and model id are stored in the episode record and restored when you
reopen the episode, so drafts remain reproducible after a restart. You can
also type a model id manually when the server does not advertise one.
**Draft queued shots with local AI** applies the same local editor to untouched
draft placeholders, filling action, one spoken line, and continuity notes without
rendering. Saved or rendered shots are left unchanged.
The Review shot inspector uses the same endpoint for **Draft shot with local AI**. It
fills action, one spoken line, and continuity notes for review; it never saves or
renders until you press **Save shot**.
Use **Episode visual bible** in Create to save the production identity for
the episode: tone, palette and production design, camera language, and continuity
rules. Saving it refreshes every queued preset, so future renders carry the same
style context without changing existing takes or promoting draft shots.
Review shots can include multiple saved cast members. Select every adult visible
in the shot; their appearance and voice directions are carried into the local
preset, while the first selected member supplies the primary voice continuity
label and starting reference. Existing single-character episodes continue to
load unchanged.
When a shot has dialogue, choose its **Dialogue speaker** explicitly. The saved
speaker name and voice direction are added to the LTX prompt, which keeps a
two-person exchange from depending on cast selection order.
Use **Include in episode cut** to keep an alternate or coverage shot in the
project without assembling it into the episode. Export and subtitle timing use
only included shots, and the export record stores the exact included shot ids.

Export includes saved render settings. Use 768×448/profile 5 for the
normal RTX 5060 preset; save 512×288/profile 4 when the GPU needs the lower-memory
path. The selected resolution, profile, and step count are stored with the episode.
Delivery profiles produce a repeatable source-resolution master, YouTube landscape
1080p, YouTube landscape 720p, or a vertical 1080×1920 Shorts crop. Choose whether
to attach the subtitle track; rendered shots use their measured FFprobe durations
for subtitle timing and cut-duration metadata, while draft shots use their saved
duration as a planning fallback.
The selected delivery profile and subtitle mode are recorded in the episode export metadata.
Run **Preflight export** before assembly to check the included cut for an empty
or missing video, failed media inspection, dialogue without an audio stream, and
available workspace space. Missing inspection facts on older takes are reported
as warnings so existing projects remain exportable; hard blockers stop the
export button before FFmpeg runs.
Use **Create → AI storyboard pass** to preflight ComfyUI and generate
planning stills in cut order for missing shots, all active shots, or the included
cut. The pass is serialized through the same GPU-safe orchestrator, records a
recoverable batch run, and supports pause, resume, and safe stop between stills.
Use **Refresh storyboard** in the same tab to create a portable contact sheet of
the cut in order. Completed takes show their first frame; unfinished shots with
saved AI stills show those frames, while the remaining shots stay visible as
pending cards so you can review coverage before spending video time.
**Export project backup** creates a dated ZIP containing the episode record, prompts,
references, rendered takes, subtitles, and edit metadata while excluding older backup
ZIPs from inside the archive.
Use **Import backup** in the New episode panel to restore one of those ZIPs as a new
episode. The importer validates archive paths and repairs absolute reference paths for
the current installation.

For development, `Launch Drama Studio.cmd` still starts the Python UI directly.

Create an episode, save a character reference, compose and save a shot, select it,
then generate a take. Camera and lighting choices become LTX prompt direction.
Cinema also saves lens, depth-of-field, camera-height, focus-behavior, and aperture
direction per shot, so a 24mm deep-focus establishing shot and an 85mm f/1.8 portrait
close-up remain distinct when you regenerate a take. An optional ending frame can be saved with a shot; LTX-2.5 receives both the starting
and ending references as its native `SE` image prompt mode for controlled motion.
The Camera viewfinder beside those controls uses a 36×24 mm full-frame estimate
to show horizontal and vertical field of view, subject distance, focus behavior,
aperture, lighting, framing, and movement before generation. The estimate is
saved in the shot direction and included in the prompt metadata for reproducible
review; it is a cinematography aid rather than a physical 3D lens renderer.
Use **Save current camera** to keep an episode-scoped visual recipe, then apply it
from **Saved camera preset** to new shots. Presets retain the shot template,
framing, movement, lighting, lens, depth of field, camera height, focus behavior,
aperture, and duration so a series can
reuse a consistent visual language while the action and dialogue change.
When a shot has an ending frame, **Use previous ending frame** carries it into the
next shot as its starting reference. The current take is preserved before the
continuity edit, so you can compare or restore it later.
Review video and native speech in the screening room. Save edits to generate
another take; previous take files and their prompts are retained. **Compare takes**
builds a local contact sheet for the selected shot so current and prior renders can
be reviewed side by side before one is chosen for the cut. Assemble completed shots
into an MP4 with audio and draft subtitles.
Use **Generate take variants** when a shot needs a small batch of alternate
performances. The pass renders two, three, or four deterministic seeds in sequence,
keeps every completed take on the shot, and records the batch and seeds so a chosen
performance can be reproduced after a restart. Pause, resume, or stop the pass from
the same Cinema panel; a stopped pass leaves completed takes available for review.
Each take also has a persistent **Take decision** (Unrated, Keep, Maybe, or Reject)
and review note. The decision is shown in the take picker and contact sheet, and is
saved inside project backups so review survives a restart or handoff.
Use **Save frame to cast** beside the take comparison to capture the first or last
frame of a selected take into the first cast member's reference board. The saved
reference records its source shot, take, frame position, and timestamp, so a good
performance can become a reusable identity anchor for later shots without leaving
the local project.

The saved episode and its first shot load when the studio opens. Use **New shot**
for a fresh composition, **Duplicate shot** for a variation with a new seed, and
**Move earlier / Move later** to set the episode's cut order. A duplicate starts
as a draft and must be generated before export.

For longer episodes, use **Find shot** in Review to search by shot id, scene,
shot type, or dialogue. The **Scene** navigator narrows the browser to one scene
while preserving the search and status filters, and **Show** can narrow the picker
to shots that still need rendering, completed shots, errors, or archived coverage.
Use **Archive / restore** to retire a bad take or alternate without deleting its
media, prompt, or review history; archived shots are excluded from the render queue
and episode cut until restored. Changing the view
refreshes the editor, take list, screening room, and take comparison together, so
production review does not require scrolling through the full queue.

Episode files carry a schema version. Opening an older project upgrades it in
memory and records the migration when it is saved, while a project from a
newer app build is refused with a clear upgrade message so its data is not
silently rewritten.

The **Revision history** panel keeps the last 40 meaningful episode JSON saves.
Restore a revision to recover screenplay, cast, shot, or export settings while
leaving rendered media in place; each restore is recorded in the episode audit
trail.

Choose an entry in **Takes** to preview it, then click **Use this take in the
episode** to include it in the cut. This also restores that take's saved dialogue,
direction, and duration. In **Characters**, select a saved character to edit
their appearance, primary reference, additional angles/wardrobe references, or
voice direction; renaming keeps existing shot links. The reference board travels
with project backups.

**Studio activity** reports elapsed time during generation, including model
loading. Keep the studio running until generation finishes. Only one generation
can run at a time. Use **Export** to assemble all completed shots.
Choose **Attach subtitle track** for editable captions in a video player,
**Burn in subtitles** for a captioned master suitable for Shorts and social
uploads, or **No subtitles** for a clean picture master.
Every assembled episode also writes a portable **edit-decision-list.csv** with
cut timing, source media, transitions, dialogue, seeds, and review notes; it is
available in the export panel and included in delivery packages.

This package implements the production dashboard, cinema workspace, cast references, optional
ComfyUI + SDXL, PhotoMaker V2, IP-Adapter, and FLUX.2 Klein generated character references,
start/end frame direction,
shot-to-shot continuity, take comparison, local LM Studio screenplay, story,
scene coverage, and continuity drafting with episode-saved model selection, an
episode visual bible, reversible shot archiving, saved render presets,
continuity checks, episode assembly, a live SVG workflow canvas that makes
the Plan → Cast → Storyboard → Voices → Render → Review → Edit → Export handoffs
visible from Settings & diagnostics. Guaranteed voice identity remains future quality
work; Review now includes a reproducible full-frame camera viewfinder estimate
for lens, field of view, focus, aperture, framing, height, lighting, and movement.
The old twelve-beat scaffold is a template, not an AI-written hour-long script.

Close any other active generation session before rendering on the 8GB GPU.
Local generation uses profile 5 and eight steps at 768×448 / 24 FPS.
Saved runtime figures from the earlier setup are benchmarks, not guarantees.

To rebuild the distributable package, run
`powershell -ExecutionPolicy Bypass -File packaging\Build-DramaStudio.ps1`.
It creates `dist\Drama Studio` and `dist\Drama-Studio-Windows.zip`.
