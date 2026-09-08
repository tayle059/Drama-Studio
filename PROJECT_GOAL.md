# Drama Studio revised project goal

## Product promise

Build Drama Studio into a packaged local AI showrunner for creating episodic
dramas. A user should be able to describe an episode, approve a few meaningful
creative decisions, and receive a reviewable, export-ready cut. The application
handles model selection, planning, asset creation, rendering, quality checks,
retries, organization, and assembly behind the scenes.

The experience should feel like professional creative software made for one
person, while remaining approachable to someone who does not know video-model
workflows. The default interface speaks in terms of story, characters, scenes,
shots, review, and delivery. Technical model controls remain available in an
Advanced inspector and Settings & diagnostics.

## Core user outcome

The main journey is:

1. Describe the episode or paste a script.
2. Review and approve the AI-created story package.
3. Review and approve cast, visual style, locations, props, and voices.
4. Generate the episode through one supervised production action.
5. Review the assembled cut and resolve only the shots that need attention.
6. Export a YouTube-ready episode with subtitles and a reproducible project
   package.

The user should never need to decide which model to load, manually move files,
manage GPU memory, run separate preflight checks, or discover the correct order
of production tools.

## Product principles

- **One obvious next action.** Every workspace identifies the current creative
  checkpoint and provides one primary action.
- **AI does the production work.** The user directs and approves; the
  orchestrator plans, generates, checks, retries, and organizes.
- **Progressive disclosure.** Creative controls are visible by default.
  Provider details, seeds, endpoints, memory profiles, and raw job records live
  in Advanced mode or diagnostics.
- **Review by exception.** AI checks every generated artifact and brings the
  user only the scenes or shots that need judgment.
- **Safe automation.** Expensive generation starts after a clear creative
  approval, completed work survives interruption, and retries reuse saved
  inputs rather than starting an episode over.
- **Visible feedback.** Every action shows what is happening, what completed,
  what remains, and what the user should do next.
- **Local and reproducible.** Generation remains on the user's computer.
  Prompts, seeds, references, model IDs, settings, timings, and output
  fingerprints remain attached to the episode.
- **Professional delivery.** A finished export includes the video, subtitles,
  manifest, edit list, backup, and handoff package.

## Primary application structure

Drama Studio has five creative workspaces:

- **Home:** start or continue an episode and see the single next step.
- **Create:** review the current story, cast, style, or production checkpoint.
- **Review:** screen the cut, inspect AI-found issues, and accept, regenerate,
  or edit affected scenes and shots.
- **Characters:** approve cast identities, references, voices, locations, props,
  and the visual identity before video rendering.
- **Export:** choose the delivery preset and create the final package.

**Settings & diagnostics** contains model readiness, provider health,
benchmarks, raw orchestration history, runtime paths, advanced render defaults,
and recovery tools. These capabilities support the workflow without defining
it.

## AI showrunner responsibilities

The orchestrator is the application's control plane. It must:

- detect the installed local runtimes and models;
- choose the correct writing, image, identity, voice, speech, video, review,
  and assembly provider for each task;
- serialize heavy work for the RTX 5060 Laptop GPU and switch models safely;
- turn an idea into structured story, cast, continuity, scene, and shot records;
- generate references, voice samples, storyboards, dialogue, video takes,
  transcripts, reviews, subtitles, and a first cut;
- keep one durable episode state machine from idea through export;
- expose one shared progress and cancellation model for all long jobs;
- resume from the first unfinished artifact after interruption or restart;
- run dependency, disk, license, memory, media, dialogue, visual, and continuity
  checks automatically at the moment they are needed;
- retry safe deterministic failures and explain remaining blockers in plain
  language;
- preserve every input and output needed to reproduce an individual shot;
- recommend the exact next creative action.

The current provider set is defined by `model_registry.json`. The interface
should depend on provider roles instead of hard-coded model names so stronger
local models can replace current ones without redesigning the product.

## Creative approval gates

The default workflow has three human approval gates:

1. **Story approval:** premise, outline, screenplay, scene coverage, and shot
   plan are coherent enough to produce. Cast suggestions remain editable until
   the second gate.
2. **Cast and style approval:** character identities, voices, locations, props,
   and the visual language are consistent enough to spend video-render time.
3. **Cut approval:** AI-flagged issues are resolved or accepted and the episode
   is ready for delivery.

Advanced users can edit any intermediate artifact, rerun one stage, choose a
specific take, adjust camera direction, or override provider defaults without
leaving the durable workflow.

## Definition of success

Drama Studio succeeds when a first-time user can:

- understand where to start in under ten seconds;
- create a reviewable screenplay and shot plan from one prompt;
- approve cast, style, and voices from one coherent screen;
- start or resume production with one action;
- understand progress and recoverable problems without reading model logs;
- review an assembled cut by resolving a short issue list;
- export a playable YouTube-ready video with audio and subtitles;
- close and reopen the application without losing completed work;
- reproduce any shot from its saved prompt, references, seed, provider, and
  settings.

The default flow should require at most three approval checkpoints before
delivery, no manual refresh buttons, and no technical model choices. Home should
show no more than five actions. Every creative stage should show one primary
action and no more than two visible secondary actions.

## Current priority

The 0.99.13 guided shell is in place. **Build episode plan** chains beats,
screenplay, cast extraction, visual direction, and the editable shot scaffold.
Story approval stores a narrative fingerprint, while the working cast/style
gate stores a separate fingerprint for identity and look changes. Once both
gates are approved, Create exposes one **Generate episode** action that runs
the saved production defaults through dialogue, video, and export while the
existing advanced pipeline remains available for specialists. The action can
also add storyboard stills and a visual-quality pass through two optional,
GPU-safe toggles; selected stages are saved for resume. The current priority is
to complete the guided path in this order:

1. add tailored scene coverage and shot direction to **Build episode plan**;
2. persist parent-stage progress and restart recovery in the shared job bar;
3. finish the Characters workspace as one approval-ready cast/style board;
4. move individual writing, queue, and render passes into an explicit Advanced
   inspector;
5. simplify Review and Export around issue resolution and one delivery action;
6. package the result for Windows and run first-user usability checks.

Every step must preserve the tested local generation pipeline, existing episode
data, and reproducible prompts, references, seeds, model IDs, and settings.

The detailed migration and acceptance criteria live in
`UX_CLEANUP_PLAN.md`.
