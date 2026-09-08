# Drama Studio UX cleanup plan

This is the working cleanup plan for turning the existing production toolbox
into a small, guided cinema workspace. It is written against the current
working tree so the next implementation step is clear before more controls are
added.

## Why the current app feels hard to start

Drama Studio has most of the production capabilities it needs, but it presents
those capabilities as individual controls instead of as one guided workflow.
The current Gradio interface contains 125 button declarations, 116 dropdowns,
88 text boxes, 26 accordions, and 27 tables in a 9,000-line module. The source
count includes controls that are hidden behind the guided path, which is why
the first cleanup target is information architecture rather than deleting
working capabilities. The Story & Queue and Cinema surfaces still expose the
largest clusters of controls. A new user must understand screenplay parsing, coverage,
storyboards, voice passes, model providers, queue scopes, preflight checks,
review states, render settings, and export gates before making the first useful
decision.

The problem is structural:

- Overview mixes creative progress with benchmarks, provider health, model
  switching, job recovery, and raw orchestration history.
- Several stages expose separate preflight, start, pause, resume, stop, refresh,
  and recovery controls even when only one action is relevant.
- Story work is split across beats, screenplay, coverage, shot direction, and
  queue controls without a single primary path.
- Cast images, identity tools, voice design, and voice cloning are separate
  technical panels instead of one character-building flow.
- Cinema combines screening, take review, storyboards, audio, continuity,
  camera physics, shot editing, rendering, variants, and batch review on one
  screen.
- Export controls are currently created outside the tab container, causing the
  main export button and delivery fields to appear under every workspace.
- The interface repeatedly asks the user to refresh state that the application
  can refresh automatically.
- Provider and model names are treated as user decisions even though the
  orchestrator already knows which provider belongs to each stage.

### Running-state audit

The live local app at `127.0.0.1:7862` confirms that the shell cleanup is only
partly visible to a first-time user. Home is understandable and Create starts
with **Build the story package**, but the same Create screen still places the
screenplay editor, parsed-scene table, editable beats table, render queue, and
several collapsed AI panels directly below it. A user who has not approved a
story package can therefore still choose from many unrelated tools. The next
cleanup must change what is visible in the default state, not only rename the
tabs or hide provider fields.

The default Create screen should show, in order:

1. the episode premise and **Build the story package**;
2. the story-package review card and **Approve story package**;
3. the current checkpoint's one repair or approval action;
4. a short read-only preview of the saved screenplay, cast suggestions, look,
   scenes, and shots;
5. one collapsed **Advanced tools** entry for manual screenplay editing,
   tables, individual AI passes, queue controls, and render settings.

Those legacy controls remain available, but they do not compete with the
guided path before the user chooses Advanced tools or reaches the relevant
checkpoint.

The first implementation of this change is now in the working tree: Create
shows a compact story-package preview, and the screenplay editor, data tables,
queue controls, and individual passes are hidden until **Show advanced tools**
is selected. This keeps the old production surface available while making the
first screen readable.

The shared shell stylesheet has now moved to `ui/app.py`, while the adapter
continues to provide the existing Gradio event wiring. This keeps the first
visual refactor behavior-preserving and gives the remaining workspace modules
a small, stable shell dependency as they are extracted.

Thirty seconds before opening Drama Studio, the intended user has an episode
idea, a rough script, or an existing series they want to continue. In their own
words, the job is: **“Help me turn this story into an episode, show me the few
creative decisions that matter, and handle the production work for me.”**

## Product direction

The default experience should work like a local AI showrunner. The user gives
the story direction, approves a small number of creative checkpoints, and
reviews the result. Drama Studio selects models, creates intermediate assets,
manages GPU memory, saves progress, checks quality, retries safe failures, and
assembles the episode behind the scenes.

The application should have five primary workspaces:

1. **Home** — start an episode or continue the current one.
2. **Create** — move through the current creative checkpoint with one obvious
   next action.
3. **Review** — watch the cut, inspect AI-found issues, approve or regenerate
   scenes and shots.
4. **Characters** — approve cast, voices, references, and the visual identity
   before expensive video work begins.
5. **Export** — choose a delivery preset and create the final YouTube package.

Model setup, provider health, benchmarks, raw job history, memory profiles, and
recovery tools belong in **Settings & diagnostics**. They remain available for
advanced troubleshooting without competing with the creative workflow.

## The default episode journey

### 1. Start with the story

Home should ask for only the information needed to begin:

- an episode idea or pasted script;
- target length;
- genre and tone;
- whether to reuse an existing series and cast;
- optional reference images or inspiration owned by the user.

The primary action is **Build episode plan**. Recent episodes appear underneath
with one **Continue** action and a plain-language status such as “Review the
story,” “Generating scene 3,” or “Ready to export.”

### 2. Review one story package

The writing model should produce one editable package containing the episode
outline, screenplay, cast list, visual direction, scene coverage, and shot plan.
The user reviews the story as a coherent whole instead of running six separate
AI passes.

The primary action is **Approve story and continue**. A small menu can expose
**Rewrite**, **Edit manually**, and advanced per-stage reruns.

### 3. Approve cast, look, and voices

Drama Studio should generate proposed character cards, primary references,
wardrobe direction, locations, props, and voice samples. Each character card
should present the face, role, appearance, and voice together.

The user can approve the package, regenerate one character, or edit a specific
field. PhotoMaker, IP-Adapter, SDXL, FLUX, and Qwen3-TTS choices remain behind
the orchestrator unless Advanced mode is enabled.

The primary action is **Approve cast and style**.

### 4. Generate the episode

The primary action is **Generate episode**. Drama Studio then:

1. creates missing storyboards and continuity references;
2. creates saved dialogue audio where required;
3. renders shots in VRAM-safe order;
4. transcribes and checks dialogue;
5. reviews frames and continuity;
6. retries safe, deterministic failures;
7. assembles a first cut with subtitles and audio.

A persistent job bar should show the current stage, current scene, completed
work, elapsed time, and estimated remaining work. Pause, resume, and stop should
appear only while a job is active. A single **Fix automatically** action should
handle recoverable failures; technical detail can expand underneath.

### 5. Review by exception

Review should lead with the episode player and an ordered scene strip. The AI
reviewer should surface only shots that need attention, with a reason such as
“dialogue does not match,” “face changed,” “continuity mismatch,” or “render
failed.”

For each issue the user chooses **Accept**, **Regenerate**, or **Edit**. Shots
that pass checks remain out of the way. An Advanced inspector can expose takes,
seeds, camera controls, exact prompts, transcripts, and model metadata.

The primary action is **Approve cut**.

### 6. Export for YouTube

Export should show the approved cut, target duration, subtitle choice, and a
YouTube landscape preset. **Export episode** should perform preflight
automatically, explain any blocker in plain language, and offer the action that
fixes it. Delivery manifest, edit list, project backup, and handoff package are
created as part of the export rather than as separate first-class decisions.

## Control cleanup map

| Current controls | Replacement |
|---|---|
| Refresh studio, overview, workflow, library, storyboard, timeline, revisions | Automatic refresh after every saved action and job event |
| Test local AI, check renderer, provider benchmark, scheduler check, model handoff | One **Run system check** action in Settings & diagnostics |
| Separate preflight/start/pause/resume/stop controls for every batch | One stage action plus a shared job bar that changes state while work runs |
| Draft beats, screenplay, queue, coverage, and shot direction | One **Build episode plan** workflow with advanced rerun options |
| Separate identity reference and voice labs | One character builder with image and voice together |
| Save visual bible, AI settings, camera settings, timeline edits | Autosave with visible “Saved” feedback and revision history |
| Raw provider job table on Overview | Compact activity panel; raw history moves to diagnostics |
| Multiple render and export gates | Automatic preflight when the user starts the stage |
| Export, delivery package, manifest, edit list, and backup controls | One export result with downloadable deliverables |

## Screen hierarchy and behavior

Each screen should have one primary action. It may have up to two visible
secondary actions. Rare options go in an overflow menu or Advanced inspector.
Provider names, endpoints, quantizations, seeds, memory profiles, and diagnostic
tables should never appear in the default creative flow.

Every stage needs six deliberate states:

- **Empty:** explain what the user can provide and show one way to begin.
- **Ready:** show the next decision and its consequence.
- **Working:** show progress and permit safe pause or stop.
- **Partial:** show completed work and the exact remaining work.
- **Blocked:** explain the blocker in plain language and offer a direct fix.
- **Complete:** show the artifact, what the AI decided, and the next checkpoint.

Reversible actions should happen immediately with Undo. Destructive or costly
actions should identify the affected episode, scene, or shot and the estimated
GPU work before they start.

## Orchestrator changes

The existing orchestrator becomes the product's control plane rather than a
diagnostic feature. It needs a durable episode state machine with these stages:

`idea → story → cast_style → production → review → approved → export`

For every stage it should own:

- model and runtime selection;
- dependency and disk checks;
- GPU serialization and model switching;
- job creation, progress, cancellation, retry, and restart recovery;
- input and output fingerprints;
- automatic refresh events for the UI;
- plain-language status and recovery messages;
- the suggested next action.

The UI should request a stage outcome rather than call individual model tools.
Advanced controls may override the generated plan, but those overrides should
still run through the same state machine and artifact records.

## Code cleanup

The 8,336-line `cinema.py` module currently mixes data access, orchestration,
media operations, UI construction, callbacks, and presentation. Split it before
the guided workflow grows further:

- `ui/app.py` — app shell, routing, and shared job bar;
- `ui/home.py` — episode start and recent work;
- `ui/create.py` — guided creative checkpoints;
- `ui/review.py` — screening, issue queue, and advanced shot inspector;
- `ui/export.py` — delivery setup and results;
- `ui/settings.py` — models, runtimes, diagnostics, and raw job history;
- `workflows/episode_pipeline.py` — stage state machine and next-action logic;
- `workflows/story.py`, `cast.py`, `production.py`, `review.py`, `export.py` —
  stage services with no UI dependencies;
- `repositories/episodes.py` — episode persistence and migrations;
- `presenters/` — view models and user-facing status text.

Existing episode JSON and media folders remain compatible. Add migrations only
for the new workflow state and approval records. Keep the current functions
behind adapters during the transition so the tested production pipeline stays
working while screens are replaced.

## Implementation phases

### Phase 1 — Make the next action obvious

- Fix export controls so they render only inside Export.
- Replace Overview with a Home dashboard: current episode, one next action,
  progress, recent episodes, and compact system status.
- Add the shared job bar.
- Move benchmarks, provider tables, model handoff, and raw job history into a
  new Settings & diagnostics workspace.
- Auto-refresh saved state and remove visible refresh buttons.

Success: a new user can identify where to start in under ten seconds, and no
technical model detail appears on Home.

### Phase 2 — Combine story creation

- Create the single story input and **Build episode plan** action.
- Chain premise, beats, screenplay, cast extraction, visual bible, coverage, and
  shot direction behind one recoverable workflow.
- Present one editable story package with a single approval gate.
- Keep individual pass controls in Advanced mode.

Success: one prompt creates a reviewable screenplay and shot plan without the
user visiting a model setting or queue panel.

### Phase 3 — Combine cast and style

- Merge cast editing, identity generation, continuity assets, and voice design
  into character and world cards.
- Generate safe defaults and samples automatically.
- Add approve/regenerate/edit actions at card level.

Success: the user can approve the episode's cast, visual style, locations, and
voices from one screen, with edits reopening only this checkpoint.

### Phase 4 — One production action

- Add **Generate episode** using the stage state machine.
- Fold storyboard, voice, render, transcription, review, and assembly passes
  into one supervised queue.
- Expose progress through the shared job bar and issues through plain-language
  recovery cards.

Success: the application can resume after restart and continue from the first
unfinished artifact without redoing completed work.

### Phase 5 — Review by exception

- Lead with the cut player and scene strip.
- Build an AI issue queue from visual review, Whisper comparison, media checks,
  continuity fingerprints, and failed jobs.
- Put take selection, camera controls, prompts, seeds, and transcripts in an
  Advanced shot inspector.

Success: a user can approve a clean cut or resolve every flagged shot without
searching across tabs.

### Phase 6 — Simple delivery and packaging

- Make export preflight automatic.
- Produce the video, subtitles, manifest, edit list, backup, and delivery ZIP
  together.
- Add first-run setup, update-safe data paths, and a guided sample project.
- Run usability sessions with at least five first-time users.

Success: a first-time user can move from an idea to a downloaded test episode
without instructions from the developer.

## Measurable acceptance criteria

- Home shows no more than five buttons and one primary action.
- Every creative stage shows one primary action and no more than two visible
  secondary actions.
- The default flow contains no provider endpoints, model IDs, seeds,
  quantizations, or memory profiles.
- A first episode begins with one prompt and requires at most three approval
  checkpoints before the first cut: story, cast/style, and final cut.
- No normal workflow requires a manual refresh, provider test, or preflight
  button.
- Every long-running action can pause, resume after app restart, and report its
  exact current scene or shot.
- Recoverable failures offer **Fix automatically** and preserve completed work.
- Advanced mode retains reproducible prompts, seeds, references, model IDs,
  takes, and render settings.
- Existing projects open without data loss and retain their current media.
- The complete test suite continues to pass throughout the migration.

## Current implementation status

Phase 1 is implemented in version 0.99.12. Version 0.99.59 continues Phase 2:

- Home presents one next action and a five-stage creative progress rail.
- Recent work uses episode cards instead of a dense data table.
- One persistent job bar reports saved, working, and attention states.
- Model health, benchmarks, provider handoff, and raw job history live in
  Settings & diagnostics.
- Export controls render only inside Export.
- Creative tabs use Home, Create, Review, Characters, and Export language.
- Manual refresh controls are hidden from the normal creative workflow and
  Home updates automatically.
- Renderer diagnostics and per-shot preflight now check live system-memory
  headroom and block only critically low availability before GPU work begins.
- Home exposes the bundled one-minute **The Voicemail** sample when it is
  installed, opening its ready-made video preview without entering the full
  unfinished episode queue.

The first Phase 2 slice is implemented:

- Create begins with one episode description and **Build episode plan**.
- That action chains beats, screenplay, cast extraction, visual direction, and
  an editable shot scaffold through the local writer.
- In the guided path, the same action now continues through every saved
  screenplay scene and asks the local writer for scene-aware coverage, action,
  camera, dialogue, and continuity direction. Older unrendered scaffold shots
  are archived in place and removed from the active cut so a resumed plan does
  not duplicate coverage.
- The package has one **Approve story package** gate backed by a content
  fingerprint, so creative edits invalidate stale approval automatically.
- Provider fields and individual writer/batch action rows are hidden from the
  default story path.
- Story and cast/style approval buttons appear only after their readiness checks
  pass, then hide again after approval until an edit reopens the gate.
- Review's **Approve cut** action appears only after the exception queue is
  clear, then reappears when a later edit invalidates cut approval.
- Export's primary action appears only after cut approval and a passing export
  preflight; direct adapter calls enforce the same gate.
- Home's delivery stage requires the saved export to follow a clean approved
  cut, so stale media cannot hide a reopened Review checkpoint.
- Export offers one contextual **Open Review** primary action while delivery
  is gated, then swaps it for **Export episode** after approval and preflight.

The second approval slice is now in the working tree:

- Characters begins with a compact **Cast & style** review card and one
  approval action.
- The card checks every saved character for a reference and voice direction,
  checks the visual-bible fields, and reports locations, props, and voice
  samples without exposing provider controls.
- Cast/style approval stores its own fingerprint. Editing a wardrobe, reference,
  voice, or look reopens the cast/style gate while leaving story approval intact.
- Story fingerprints now cover narrative material and shot planning only;
  identity and look edits belong to the cast/style gate.

The Create information-architecture slice is also implemented:

- A read-only story-package preview shows screenplay scenes, cast suggestions,
  visual direction, and the shot plan before approval.
- Legacy screenplay editing, tables, queue controls, and individual AI passes
  are hidden by default behind **Show advanced tools** and remain wired to the
  existing callbacks when opened.
- Characters keeps the approval card and core identity editor visible while
  hiding cast extraction, ComfyUI reference generation, and the Qwen3-TTS lab
  behind **Show advanced character tools**. The optional labs now share a real
  hidden container, so their child controls do not add default page height.
- Review keeps the screening room, take decision, shot board, and visual shot
  strip visible while hiding the detailed shot inspector, continuity controls,
  camera recipe, and render actions behind **Show advanced shot tools**.
- Review's default surface now keeps the exception queue and screening evidence
  readable by hiding take controls, shot editing/navigation, and browser filters
  behind the same advanced-tools switch; the selected-shot picker remains
  available for opening a saved take.
- Review's visual-review, storyboard, take-comparison, and frame-capture labs
  now share that same hidden container and open with the advanced shot tools.
- After story and cast/style approval, Create exposes one **Generate episode**
  action. It reuses the saved delivery and local-provider settings, runs the
  supervised dialogue/video/export pipeline for the included cut, and leaves
  the detailed pipeline controls in Export for advanced users.
- That action also offers two plain-language optional stages: local storyboard
  stills before rendering and a local visual-quality pass after rendering. Both
  default off so a first run stays within the laptop GPU budget, while the
  selected stages are persisted for safe resume.
- The shared job bar now prefers the parent production run and reports both
  completed stages and the active child pass (for example, `2/4 items` while
  video rendering is in progress). Interrupted production runs advertise a
  saved resume path directly in the bar.
- The shared bar now distinguishes a live parent run from a parent record left
  by a closed session. A stale run shows **Restart recovery available** and
  routes the user through saved-output verification before resuming; it does
  not relabel an active provider job during a read-only refresh.
- The shared job bar now reveals one compact action row only while work is
  active or recovery is needed. Pause, Resume, and Stop control the existing
  supervised pass; a single **Fix automatically** action repairs saved work,
  or resumes a saved production pipeline, without exposing stage-specific
  controls in the guided shell.
- Shared job-action decisions now live in `ui/job_controls.py` as a pure
  adapter contract, covering active parent runs, paused work, stale recovery,
  failed runs, and provider jobs that have no parent record.
- Review startup now hydrates the first shot key from episode data instead of
  calling the component-returning shot browser while the Blocks tree is being
  built, keeping the default Review surface free of an unlabeled dropdown.
- Characters now opens with an identity board that keeps each character's
  reference, appearance, voice direction, shot usage, and linked world assets
  together, followed by the episode's shared visual language. The existing
  editor and generation labs remain behind the same advanced-tools control.
- Create's technical controls now use stage-specific Advanced focus choices for
  Story & screenplay, Coverage & direction, World continuity, and Production &
  delivery. Only the selected inspector is shown unless the user explicitly
  chooses to show all advanced tools.
- The Create inspector is now an actual hidden Gradio container, so its child
  editors and tables do not add visual height or compete with the guided path
  before the user opens Advanced tools. The existing stage-focus CSS remains a
  second layer for filtering the inspector after it is opened.

The Review and Export simplification slice is now implemented:

- Review leads with a persisted **Review by exception** queue. Included shots
  with missing renders, failed media, unresolved take decisions, or saved
  medium/high AI review issues are listed with a plain-language repair action;
  passing shots stay out of the queue. Each issue can be accepted, prepared
  for regeneration, or opened in the advanced shot editor.
- **Approve cut** records a fingerprint of the current included cut. A later
  render, edit, review, or timeline change automatically reopens the gate.
- Export leads with a delivery card showing preflight blockers, the saved
  YouTube preset, subtitle choice, and the one **Export episode** action.
  Timeline editing, render settings, audio bed, supervised pipeline, backup,
  and detailed preflight controls remain available behind **Show advanced
  export tools**.
- Export's timeline, backup, editorial, render, audio-bed, production, and
  handoff controls now share a real hidden container; the delivery preset and
  final export outputs remain visible in the normal path.
- Regression coverage now protects the cut issue queue, cut approval
  invalidation, and advanced export visibility.

The first code-separation slice is now implemented:

- `workflows/episode_pipeline.py` owns the pure creative-stage state model and
  next-action decision used by Home, leaving persistence and provider calls in
  the existing adapter while the migration proceeds.
- `presenters/home.py` owns the Home hero and stage-rail markup without a
  Gradio or filesystem dependency, so the same view model can be reused by a
  future desktop shell or CLI.
- `presenters/create.py` owns the compact story-package card and preview
  markup without Gradio or persistence dependencies, keeping the guided Create
  review reusable as the desktop shell is extracted.
- `presenters/characters.py` owns the cast/style approval card and normalized
  identity/world board markup without Gradio or persistence dependencies; the
  adapter resolves local thumbnails and voice samples before rendering.
- `presenters/review.py` owns the exception-first Review queue markup and its
  cut-approval states without Gradio or persistence dependencies; the adapter
  supplies issue records and the current approval fingerprint result.
- `presenters/export.py` owns the delivery decision card and its preflight,
  review-gate, and saved-package states without Gradio or persistence
  dependencies; the adapter supplies resolved filesystem facts.
- `presenters/job.py` owns the shared working, warning, and idle job-bar markup
  without Gradio or persistence dependencies; the adapter supplies reconciled
  run state and progress facts.
- `presenters/shot_strip.py` owns the visual shot-strip card markup without
  Gradio or persistence dependencies; the adapter supplies normalized shots
  and resolved thumbnail data.
- `presenters/workflow.py` owns the production graph SVG without Gradio or
  persistence dependencies; the adapter supplies dependency-aware stage rows
  and the current status text.
- `presenters/camera.py` owns the camera viewfinder SVG and reproducible
  full-frame estimates without Gradio or persistence dependencies; the adapter
  keeps the legacy callback names for the advanced shot editor.
- `ui/app.py` owns the shared shell stylesheet, keeping the visual asset
  independent from the adapter as the packaged UI is split into modules.
- `ui/home.py` constructs the compact Home workspace and returns semantic
  component names for the existing callback wiring; its builder is covered by
  a focused regression test.
- `ui/create.py` constructs the guided Create header and approval actions;
  advanced controls stay in the adapter until their own boundary is tested.
- Create's technical focus selector now sits inside one collapsed **Advanced
  tools** panel, keeping the default story screen to its creative inputs and
  next action.
- The orchestrator now starts the local ComfyUI service on demand for image and
  identity jobs, waits for its health endpoint, and records the startup note in
  the persisted job. Remote endpoints are never auto-started.
- The Home episode slate is also rendered in `presenters/home.py` from
  repository rows, keeping card layout out of the monolithic UI module.
- The shared production stage order and completed-stage counting also live in
  the workflow layer, keeping the job bar and resumable pipeline aligned when
  optional storyboard or visual-review passes are enabled.
- The Windows packaging script copies both packages explicitly and the Home
  regression suite continues to exercise the adapter contract.
- Settings & diagnostics is now built by `ui/settings.py`, with a focused
  component contract test, while the existing callback wiring remains in the
  adapter.
- Review is now built by `ui/review.py`; its exception queue, screening room,
  advanced shot inspector, and AI review labs share a tested component
  contract while existing event wiring stays in the adapter.
- Export is now built by `ui/export.py`; the delivery card, final files, and
  advanced editorial and production controls share a tested component
  contract while existing event wiring stays in the adapter.
- Characters is now built by `ui/characters.py`; cast/style approval, identity
  editing, ComfyUI references, and Qwen3-TTS controls share a tested component
  contract while the existing approval and generation callbacks remain wired.
- `ui/visibility.py` now owns the progressive-disclosure rules for Create,
  Characters, Review, and Export. The Gradio shell imports those helpers while
  tests can exercise the same visibility decisions without constructing the
  full interface.
- Keyboard interruption during a direct render now persists a retryable shot
  failure, marks the provider job failed, and releases the exclusive GPU slot;
  the normal recovery action remains available after reopening the app.
- Wan2GP direct renders now set a writable Numba cache directory and use the
  documented Transformers/tokenizers compatibility pair. The first fresh
  establishing, dialogue, and reaction shots completed locally and are recorded
  in the three-shot validation report.
- Episode path, load, choice, and status access now run through the tested
  `repositories/episodes.py` adapter, preserving the current shell callbacks
  while making persistence reusable by the packaged desktop surface.
- Direct Wan2GP renders now sample GPU and system memory and persist the
  telemetry with each shot; episode benchmark reports summarize those peaks
  for profile and hardware decisions.

The next implementation order is:

1. continue splitting the monolithic UI module into the planned `ui/`,
   `repositories/`, and `presenters/` packages while keeping adapters for the
   existing tested callbacks.

Each step must preserve existing episode JSON/media, keep the orchestrator as
the only model-switching layer, and add a focused regression test before the
next surface is collapsed.
