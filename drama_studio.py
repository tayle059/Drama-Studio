"""Local episode planner and render queue for the LTX-Drama setup.

The app intentionally keeps the creative record in plain JSON. Every shot can
be regenerated from its saved prompt, seed, reference image, and Wan2GP preset.
"""

from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from orchestrator import DEFAULT_ORCHESTRATOR as ORCHESTRATOR, OrchestratorBusy
from render_telemetry import MemorySampler


PROJECT_ROOT = Path(__file__).resolve().parent
RENDER_ROOT = Path(os.environ.get('WAN2GP_ROOT', r'C:\Users\tayle\Documents\Codex\LTX-Drama'))
DATA_ROOT = Path(os.environ.get('DRAMA_STUDIO_DATA_ROOT', str(PROJECT_ROOT))).expanduser()
EPISODES_ROOT = DATA_ROOT / "episodes"
OUTPUT_ROOT = DATA_ROOT / "outputs"
CURRENT_SCHEMA_VERSION = 3
REVISION_RETENTION = 40
DEFAULT_WORKFLOW = {
    "model_type": "ltx2_25_22B_distilled_nvfp4",
    "profile": 5,
    "attention": "sdpa",
    "resolution": "768x448",
    "fps": 24,
    "steps": 8,
    "guidance_scale": 1.0,
    "audio_guidance_scale": 1.0,
    "audio_generation": "ltx2_5_native",
    "one_generation_at_a_time": True,
    "spatial_upscaling": "",
    "temporal_upscaling": "",
}
EXPORT_PROFILES = {
    "Master · source resolution": {
        "slug": "master",
        "width": None,
        "height": None,
        "label": "Source resolution",
    },
    "YouTube landscape · 1080p": {
        "slug": "youtube-1080p",
        "width": 1920,
        "height": 1080,
        "label": "1920×1080 landscape",
    },
    "YouTube landscape · 720p": {
        "slug": "youtube-720p",
        "width": 1280,
        "height": 720,
        "label": "1280×720 landscape",
    },
    "YouTube Shorts · 1080×1920": {
        "slug": "youtube-shorts-1080x1920",
        "width": 1080,
        "height": 1920,
        "label": "1080×1920 vertical crop",
    },
}
EXPORT_SUBTITLE_MODES = ("Attach subtitle track", "Burn in subtitles", "No subtitles")
TRANSITION_TYPES = ("cut", "fade")
DEFAULT_TRANSITION_DURATION = 0.25
DEFAULT_BEATS = [
    ("cold_open", "Cold open", "Open on a question, danger, or emotionally charged image.", 2.5),
    ("status_quo", "Status quo", "Show the protagonist's ordinary pressure and the relationship that matters.", 4.0),
    ("inciting_incident", "Inciting incident", "An event changes the problem and forces a response.", 5.0),
    ("first_turn", "First turn", "The protagonist chooses a direction and closes the door on the old normal.", 4.0),
    ("investigation", "Investigation", "Small discoveries reveal who wants what and what is being hidden.", 6.0),
    ("pressure", "Pressure", "Opposition tightens; the cost of delay becomes visible.", 6.0),
    ("midpoint_reveal", "Midpoint reveal", "A reversal changes the meaning of the central problem.", 5.0),
    ("consequences", "Consequences", "The characters act on the reveal and the relationships strain.", 6.0),
    ("second_turn", "Second turn", "A new fact or loss removes the safest available option.", 5.0),
    ("crisis", "Crisis", "The protagonist faces the hardest choice and appears to lose.", 7.0),
    ("climax", "Climax", "The decisive confrontation makes the episode's emotional promise concrete.", 6.0),
    ("aftermath", "Aftermath", "Show the changed relationship and leave a compelling next question.", 3.5),
]


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def slugify(value: str) -> str:
    value = re.sub(r"[^a-zA-Z0-9]+", "-", value.strip().lower()).strip("-")
    return value or "episode"


def atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # Episode state is written by batch workers as well as UI callbacks. A
    # shared ``.tmp`` name lets those writers overwrite or lock each other's
    # staging file on Windows and synced folders. Keep each write isolated and
    # retry the final replace through transient sharing violations.
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{uuid.uuid4().hex}.tmp")
    temporary.write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    try:
        for attempt in range(6):
            try:
                temporary.replace(path)
                break
            except PermissionError:
                if attempt == 5:
                    raise
                time.sleep(0.05 * (attempt + 1))
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def resolve_project(value: str | Path) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = EPISODES_ROOT / path
    path = path.resolve()
    if not (path / "episode.json").is_file():
        raise FileNotFoundError(f"Episode file not found: {path / 'episode.json'}")
    return path


def migrate_episode(episode: dict[str, Any]) -> dict[str, Any]:
    """Upgrade an episode record while keeping older projects reproducible."""
    if not isinstance(episode, dict):
        raise ValueError('Episode record must be a JSON object.')
    try:
        version = int(episode.get('schema_version', 1) or 1)
    except (TypeError, ValueError) as exc:
        raise ValueError('Episode schema_version must be a whole number.') from exc
    if version > CURRENT_SCHEMA_VERSION:
        raise ValueError(
            f'This episode uses schema version {version}, but this Drama Studio build supports up to {CURRENT_SCHEMA_VERSION}. '
            'Open it with a newer build before continuing.'
        )
    migrated_from = version
    metadata = episode.setdefault('metadata', {})
    if not isinstance(metadata, dict):
        metadata = {}
        episode['metadata'] = metadata
    metadata.setdefault('title', 'Untitled episode')
    metadata.setdefault('logline', '')
    metadata.setdefault('season', 1)
    metadata.setdefault('episode', 1)
    metadata.setdefault('target_minutes', 60.0)
    metadata.setdefault('landscape', True)
    metadata.setdefault('fictional_adult_characters', True)
    workflow = episode.get('workflow', {})
    workflow = dict(workflow) if isinstance(workflow, dict) else {}
    merged_workflow = dict(DEFAULT_WORKFLOW)
    merged_workflow.update(workflow)
    approvals = merged_workflow.get('approvals', {})
    merged_workflow['approvals'] = dict(approvals) if isinstance(approvals, dict) else {}
    episode['workflow'] = merged_workflow
    episode.setdefault('created_at', now_iso())
    episode.setdefault('updated_at', now_iso())
    episode.setdefault('ai', {'provider': 'lmstudio', 'endpoint': 'http://127.0.0.1:1234', 'model': ''})
    if not isinstance(episode['ai'], dict):
        episode['ai'] = {'provider': 'lmstudio', 'endpoint': 'http://127.0.0.1:1234', 'model': ''}
    episode['ai'].setdefault('provider', 'lmstudio')
    episode['ai'].setdefault('endpoint', 'http://127.0.0.1:1234')
    episode['ai'].setdefault('model', '')
    episode.setdefault('comfyui', {
        'endpoint': 'http://127.0.0.1:8188',
        'checkpoint': 'sd_xl_base_1.0.safetensors',
        'identity_mode': 'SDXL baseline',
    })
    if not isinstance(episode['comfyui'], dict):
        episode['comfyui'] = {
            'endpoint': 'http://127.0.0.1:8188',
            'checkpoint': 'sd_xl_base_1.0.safetensors',
            'identity_mode': 'SDXL baseline',
        }
    episode['comfyui'].setdefault('endpoint', 'http://127.0.0.1:8188')
    episode['comfyui'].setdefault('checkpoint', 'sd_xl_base_1.0.safetensors')
    episode['comfyui'].setdefault('identity_mode', 'SDXL baseline')
    for key, default in {
        'characters': {}, 'voices': {}, 'shot_presets': {}, 'shots': [], 'batch_runs': [],
        'exports': {}, 'orchestration': {}, 'audio': {'bed_path': '', 'bed_gain_db': -18.0, 'bed_loop': True, 'updated_at': ''},
        'subtitles': {'path': 'subtitles/episode.srt', 'language': 'en'},
        'visual_bible': {'version': 1, 'tone': '', 'palette': '', 'camera_language': '', 'continuity_rules': ''},
        'continuity_assets': {'locations': {}, 'props': {}},
        'script': {'version': 1, 'text': '', 'scenes': [], 'updated_at': now_iso()},
        'story_plan': {'version': 1, 'status': 'not_started', 'target_minutes': metadata.get('target_minutes', 60.0), 'premise': metadata.get('logline', ''), 'beats': []},
    }.items():
        if key not in episode or not isinstance(episode.get(key), type(default)):
            episode[key] = default.copy() if isinstance(default, dict) else list(default) if isinstance(default, list) else default
    continuity_assets = episode.get('continuity_assets', {})
    if not isinstance(continuity_assets, dict):
        continuity_assets = {}
    for kind in ('locations', 'props'):
        records = continuity_assets.get(kind, {})
        if not isinstance(records, dict):
            records = {}
        normalized = {}
        for asset_id, record in records.items():
            if not isinstance(record, dict):
                continue
            key = str(asset_id or record.get('id', '')).strip()
            if not key:
                continue
            refs = record.get('reference_images', [])
            if isinstance(refs, str):
                refs = [refs]
            if not isinstance(refs, list):
                refs = []
            normalized[key] = {
                'id': key,
                'kind': kind[:-1],
                'name': str(record.get('name', key)).strip() or key,
                'description': str(record.get('description', '')).strip(),
                'continuity_notes': str(record.get('continuity_notes', '')).strip(),
                'reference_images': [str(item).strip() for item in refs if str(item).strip()],
                'created_at': str(record.get('created_at', '') or ''),
                'updated_at': str(record.get('updated_at', '') or ''),
            }
        continuity_assets[kind] = normalized
    episode['continuity_assets'] = continuity_assets
    shots = episode.get('shots', [])
    if not isinstance(shots, list):
        raise ValueError('Episode shots must be a list.')
    for index, shot in enumerate(shots, start=1):
        if not isinstance(shot, dict):
            raise ValueError(f'Shot {index} is not a JSON object.')
        shot.setdefault('id', f'shot_{index:03d}')
        shot.setdefault('order', index)
        shot.setdefault('scene', 'Scene')
        shot.setdefault('shot_type', 'dramatic')
        shot.setdefault('duration_seconds', 5.0)
        try:
            duration = max(0.1, float(shot.get('duration_seconds', 5.0) or 5.0))
        except (TypeError, ValueError):
            duration = 5.0
            shot['duration_seconds'] = duration
        shot.setdefault('frames', frames_for_seconds(duration, int(merged_workflow.get('fps', 24) or 24)))
        shot.setdefault('dialogue', '')
        shot.setdefault('speaker_id', '')
        shot.setdefault('character_ids', [])
        shot.setdefault('audio_path', '')
        shot.setdefault('audio_source', 'ltx_native')
        shot.setdefault('audio_metadata', {})
        effect = shot.get('sound_effect', {})
        if isinstance(effect, str):
            effect = {'path': effect}
        if not isinstance(effect, dict):
            effect = {}
        effect.setdefault('path', '')
        effect.setdefault('gain_db', -12.0)
        effect.setdefault('loop', False)
        effect.setdefault('source', '')
        effect.setdefault('updated_at', '')
        shot['sound_effect'] = effect
        transition = str(shot.get('transition_in', 'cut') or 'cut').strip().lower()
        shot['transition_in'] = transition if transition in TRANSITION_TYPES else 'cut'
        try:
            transition_duration = float(shot.get('transition_duration', DEFAULT_TRANSITION_DURATION))
        except (TypeError, ValueError):
            transition_duration = DEFAULT_TRANSITION_DURATION
        shot['transition_duration'] = max(0.05, min(1.5, transition_duration))
        shot.setdefault('include_in_cut', True)
        shot.setdefault('status', 'draft')
        shot.setdefault('preset_path', '')
        # ``source_signature`` identifies the exact saved preset inputs that
        # are currently queued. ``rendered_signature`` records the inputs that
        # produced the last verified video, so a long episode can tell which
        # takes need to be regenerated after a bible, camera, continuity, or
        # workflow change.
        shot.setdefault('source_signature', '')
        shot.setdefault('rendered_signature', '')
        shot.setdefault('stale_reason', '')
        shot.setdefault('stale_take_saved_at', '')
        shot.setdefault('output_path', '')
        shot.setdefault('storyboard_path', '')
        shot.setdefault('location_asset_id', '')
        prop_ids = shot.get('prop_asset_ids', [])
        if isinstance(prop_ids, str):
            prop_ids = [prop_ids] if prop_ids.strip() else []
        shot['prop_asset_ids'] = [str(item).strip() for item in prop_ids if str(item).strip()]
        if not isinstance(shot.get('storyboard', {}), dict):
            shot['storyboard'] = {}
        shot.setdefault('storyboard', {})
        shot.setdefault('last_error', '')
        shot.setdefault('takes', [])
        shot.setdefault('review_rating', 'Unrated')
        shot.setdefault('review_notes', '')
        accepted_issues = shot.get('review_acceptances', [])
        if isinstance(accepted_issues, str):
            accepted_issues = [accepted_issues] if accepted_issues.strip() else []
        shot['review_acceptances'] = [str(item).strip() for item in (accepted_issues or []) if str(item).strip()]
    if version < CURRENT_SCHEMA_VERSION:
        history = episode.setdefault('migration_history', [])
        if not isinstance(history, list):
            history = []
            episode['migration_history'] = history
        history.append({'from_version': version, 'to_version': CURRENT_SCHEMA_VERSION, 'migrated_at': now_iso()})
        episode['schema_version'] = CURRENT_SCHEMA_VERSION
    else:
        episode['schema_version'] = CURRENT_SCHEMA_VERSION
    return episode


def load_episode(value: str | Path) -> tuple[Path, dict[str, Any]]:
    path = resolve_project(value)
    try:
        payload = json.loads((path / "episode.json").read_text(encoding='utf-8-sig'))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f'Could not read episode data at {path / "episode.json"}.') from exc
    return path, migrate_episode(payload)


def _revision_digest(value: dict[str, Any]) -> str:
    """Return a stable digest for deciding whether a revision is meaningful."""
    record = dict(value)
    record.pop('updated_at', None)
    encoded = json.dumps(record, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


def _trim_episode_revisions(project: Path) -> None:
    revision_dir = project / 'edit' / 'revisions'
    if not revision_dir.is_dir():
        return
    revisions = sorted(revision_dir.glob('*.json'), key=lambda item: item.stat().st_mtime, reverse=True)
    for stale in revisions[REVISION_RETENTION:]:
        try:
            stale.unlink()
        except OSError:
            continue


def list_episode_revisions(value: str | Path) -> list[dict[str, Any]]:
    """Return saved episode revisions newest first for the editor UI."""
    project = resolve_project(value)
    revision_dir = project / 'edit' / 'revisions'
    if not revision_dir.is_dir():
        return []
    rows: list[dict[str, Any]] = []
    for path in sorted(revision_dir.glob('*.json'), key=lambda item: item.stat().st_mtime, reverse=True):
        try:
            payload = json.loads(path.read_text(encoding='utf-8-sig'))
            stamp = path.stat().st_mtime
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            continue
        metadata = payload.get('metadata', {}) if isinstance(payload, dict) else {}
        rows.append({
            'name': path.name,
            'label': f"{datetime.fromtimestamp(stamp, timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')} · {metadata.get('title', 'Episode')}",
            'updated_at': str(payload.get('updated_at', '') if isinstance(payload, dict) else ''),
            'path': str(path),
        })
    return rows


def restore_episode_revision(value: str | Path, revision_name: str) -> tuple[Path, dict[str, Any]]:
    """Restore a saved JSON revision while preserving a restore audit entry."""
    project = resolve_project(value)
    name = Path(str(revision_name or '').strip()).name
    if not name or name != str(revision_name or '').strip() or not name.lower().endswith('.json'):
        raise ValueError('Choose a saved episode revision.')
    revision_path = (project / 'edit' / 'revisions' / name).resolve()
    if not revision_path.is_relative_to((project / 'edit' / 'revisions').resolve()) or not revision_path.is_file():
        raise ValueError('The selected episode revision is no longer available.')
    try:
        restored = json.loads(revision_path.read_text(encoding='utf-8-sig'))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError('The selected episode revision is not readable.') from exc
    restored = migrate_episode(restored)
    history = restored.setdefault('revision_history', [])
    if not isinstance(history, list):
        history = []
        restored['revision_history'] = history
    history.append({'action': 'restore', 'revision': name, 'restored_at': now_iso()})
    restored['revision_history'] = history[-50:]
    save_episode(project, restored)
    return project, restored


def save_episode(project: Path, episode: dict[str, Any]) -> None:
    episode = migrate_episode(episode)
    target = project / 'episode.json'
    if target.is_file():
        try:
            previous = json.loads(target.read_text(encoding='utf-8-sig'))
        except (OSError, UnicodeDecodeError, json.JSONDecodeError):
            previous = None
        if isinstance(previous, dict) and _revision_digest(previous) != _revision_digest(episode):
            revision_dir = project / 'edit' / 'revisions'
            revision_dir.mkdir(parents=True, exist_ok=True)
            stamp = datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S-%f')
            revision_path = revision_dir / f'revision-{stamp}-{_revision_digest(previous)[:10]}.json'
            if not revision_path.exists():
                atomic_write_json(revision_path, previous)
            _trim_episode_revisions(project)
    episode["updated_at"] = now_iso()
    atomic_write_json(target, episode)


def frames_for_seconds(seconds: float, fps: int) -> int:
    """Return an LTX-compatible frame count (8n + 1) near the requested time."""
    requested = max(9, round(float(seconds) * fps))
    return max(9, ((requested - 1 + 4) // 8) * 8 + 1)


def shot_duration_seconds(shot: dict[str, Any], fps: float) -> float:
    """Return measured take duration, falling back to the saved shot timing."""
    media = shot.get("media", {}) if isinstance(shot.get("media", {}), dict) else {}
    measured = media.get("duration_seconds")
    try:
        measured_value = float(measured or 0)
    except (TypeError, ValueError):
        measured_value = 0.0
    if measured_value > 0:
        return measured_value
    if shot.get("frames"):
        return float(shot.get("frames", 0)) / float(fps)
    return float(shot.get("duration_seconds", 0.0) or 0.0)


def new_project(
    title: str,
    logline: str = "",
    season: int = 1,
    episode_number: int = 1,
    target_minutes: float = 60.0,
    project_name: str | None = None,
) -> Path:
    name = project_name or f"season-{int(season):02d}-episode-{int(episode_number):02d}-{slugify(title)}"
    project = (EPISODES_ROOT / slugify(name)).resolve()
    if (project / "episode.json").exists():
        raise FileExistsError(f"Episode already exists: {project}")
    for folder in ("queue", "rendered", "rendered/logs", "references", "audio", "subtitles", "edit"):
        (project / folder).mkdir(parents=True, exist_ok=True)
    ORCHESTRATOR.ensure_episode_layout(project)
    episode = {
        "schema_version": CURRENT_SCHEMA_VERSION,
        "created_at": now_iso(),
        "updated_at": now_iso(),
        "metadata": {
            "title": title,
            "logline": logline,
            "season": int(season),
            "episode": int(episode_number),
            "target_minutes": float(target_minutes),
            "landscape": True,
            "fictional_adult_characters": True,
        },
        "workflow": {**DEFAULT_WORKFLOW, "approvals": {}},
        "ai": {
            "provider": "lmstudio",
            "endpoint": "http://127.0.0.1:1234",
            "model": "",
        },
        "comfyui": {
            "endpoint": "http://127.0.0.1:8188",
            "checkpoint": "sd_xl_base_1.0.safetensors",
            "identity_mode": "SDXL baseline",
        },
        "visual_bible": {
            "version": 1,
            "tone": "",
            "palette": "",
            "camera_language": "",
            "continuity_rules": "",
        },
        "continuity_assets": {
            "locations": {},
            "props": {},
        },
        "characters": {},
        "voices": {},
        "shot_presets": {},
        "script": {
            "version": 1,
            "text": "",
            "scenes": [],
            "updated_at": now_iso(),
        },
        "story_plan": {
            "version": 1,
            "status": "not_started",
            "target_minutes": float(target_minutes),
            "premise": logline,
            "beats": [],
        },
        "shots": [],
        "batch_runs": [],
        "audio": {
            "bed_path": "",
            "bed_gain_db": -18.0,
            "bed_loop": True,
            "updated_at": "",
        },
        "subtitles": {"path": "subtitles/episode.srt", "language": "en"},
        "exports": {},
        "orchestration": {
            "registry": "model_registry.json",
            "writer_model": "",
            "video_model": "video-ltx2.5-distilled-nvfp4",
            "last_job_id": "",
        },
    }
    atomic_write_json(project / "episode.json", episode)
    (project / "script.md").write_text(f"# {title}\n\n{logline}\n\n## Episode beats\n\n", encoding="utf-8")
    return project


def begin_batch_run(
    project_value: str | Path,
    shot_ids: list[str],
    scope: str = "All unfinished shots",
    *,
    kind: str = "video_render",
    settings: dict[str, Any] | None = None,
) -> tuple[Path, str]:
    """Persist a supervised production run before its first job starts.

    ``video_render`` is the original batch type. Other supervised passes,
    such as dialogue audio generation, share the same recovery/history surface
    while recording their own kind and progress fields.

    ``settings`` is optional so older episode records and non-pipeline batch
    callers remain compatible. Production runs use it to make a later resume
    deterministic without asking the user to reconstruct every provider choice.
    """
    project, episode = load_episode(project_value)
    run_id = f"batch-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:6]}"
    run = {
        "id": run_id,
        "kind": str(kind or "video_render"),
        "status": "running",
        "scope": str(scope or "All unfinished shots"),
        "started_at": now_iso(),
        "finished_at": "",
        "shot_ids": [str(item) for item in shot_ids],
        "completed_shots": [],
        "skipped_shots": [],
        "failed_shots": [],
        "current_shot": "",
        "stage": "queued",
        "stage_results": {},
        "settings": dict(settings or {}),
        "stop_requested": False,
        "error": "",
    }
    runs = episode.setdefault("batch_runs", [])
    if not isinstance(runs, list):
        runs = []
        episode["batch_runs"] = runs
    runs.append(run)
    episode["batch_runs"] = runs[-20:]
    save_episode(project, episode)
    return project, run_id


def update_batch_run(
    project_value: str | Path,
    run_id: str,
    *,
    status: str | None = None,
    completed_shots: list[str] | None = None,
    skipped_shots: list[str] | None = None,
    failed_shots: list[str] | None = None,
    current_shot: str | None = None,
    stage: str | None = None,
    stage_results: dict[str, Any] | None = None,
    stop_requested: bool | None = None,
    error: str | None = None,
    finished: bool = False,
) -> dict[str, Any]:
    """Update one persisted batch record without changing other run fields."""
    project, episode = load_episode(project_value)
    runs = episode.get("batch_runs", []) if isinstance(episode.get("batch_runs", []), list) else []
    run = next((item for item in runs if isinstance(item, dict) and item.get("id") == run_id), None)
    if run is None:
        raise ValueError(f"Batch run not found: {run_id}")
    if status is not None:
        run["status"] = status
    if completed_shots is not None:
        run["completed_shots"] = [str(item) for item in completed_shots]
    if skipped_shots is not None:
        run["skipped_shots"] = [str(item) for item in skipped_shots]
    if failed_shots is not None:
        run["failed_shots"] = [str(item) for item in failed_shots]
    if current_shot is not None:
        run["current_shot"] = str(current_shot)
    if stage is not None:
        run["stage"] = str(stage)
    if stage_results is not None:
        run["stage_results"] = dict(stage_results)
    if stop_requested is not None:
        run["stop_requested"] = bool(stop_requested)
    if error is not None:
        run["error"] = str(error)
    if finished:
        run["finished_at"] = now_iso()
    save_episode(project, episode)
    return run


def parse_screenplay(text: str) -> list[dict[str, Any]]:
    """Parse conventional screenplay headings and dialogue into scene cards.

    This intentionally stays deterministic and reviewable. It does not invent
    story content; it only groups the text the writer supplied so the shot
    queue can be drafted from explicit scene material.
    """
    scene_heading = re.compile(r"^\s*((?:INT\.?|EXT\.?|INT\./EXT\.?|I/E\.?)\s+.+)$", re.IGNORECASE)
    character_line = re.compile(r"^[A-Z][A-Z0-9 ._'()\-]{1,34}$")
    scenes: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    pending_character = ""

    def finish() -> None:
        nonlocal current
        if not current:
            return
        current["action"] = " ".join(current.pop("_action_lines", [])).strip()
        current["dialogue"] = " ".join(current.pop("_dialogue_lines", [])).strip()
        current["characters"] = list(dict.fromkeys(current.get("characters", [])))
        scenes.append(current)
        current = None

    for raw_line in str(text or "").splitlines():
        line = raw_line.strip()
        heading = scene_heading.match(line)
        if heading:
            finish()
            heading_text = heading.group(1).strip()
            location = re.sub(r"^(?:INT\.?|EXT\.?|INT\./EXT\.?|I/E\.?)\s*", "", heading_text, flags=re.IGNORECASE)
            current = {
                "id": f"scene_{len(scenes) + 1:03d}",
                "order": len(scenes) + 1,
                "heading": heading_text,
                "location": location.strip(),
                "characters": [],
                "_action_lines": [],
                "_dialogue_lines": [],
            }
            pending_character = ""
            continue
        if current is None:
            if not line:
                continue
            current = {
                "id": "scene_001",
                "order": 1,
                "heading": "SCRIPT",
                "location": "Script",
                "characters": [],
                "_action_lines": [],
                "_dialogue_lines": [],
            }
        if not line:
            pending_character = ""
            continue
        if character_line.match(line) and not line.endswith((".", ",", ":", "?", "!")):
            pending_character = line.title()
            current["characters"].append(pending_character)
            continue
        if pending_character:
            current["_dialogue_lines"].append(f"{pending_character}: {line}")
            pending_character = ""
        else:
            current["_action_lines"].append(line)
    finish()
    return scenes


def load_screenplay(project_value: str | Path) -> tuple[Path, str, list[dict[str, Any]]]:
    """Load the saved screenplay, repairing older projects that lack metadata."""
    project, episode = load_episode(project_value)
    script = episode.get("script", {}) if isinstance(episode.get("script", {}), dict) else {}
    text = str(script.get("text", ""))
    if not text:
        script_path = project / "script.md"
        text = script_path.read_text(encoding="utf-8") if script_path.is_file() else ""
    scenes = script.get("scenes") if isinstance(script.get("scenes"), list) else []
    if not scenes and text.strip():
        scenes = parse_screenplay(text)
    return project, text, scenes


def save_screenplay(project_value: str | Path, text: str) -> tuple[Path, list[dict[str, Any]]]:
    """Persist screenplay text and its deterministic scene-card parse."""
    project, episode = load_episode(project_value)
    text = str(text or "").replace("\r\n", "\n").strip()
    if not text:
        raise ValueError("Add screenplay text before saving.")
    scenes = parse_screenplay(text)
    episode["script"] = {"version": 1, "text": text, "scenes": scenes, "updated_at": now_iso()}
    atomic_write_json(project / "episode.json", episode)
    (project / "script.md").write_text(text + "\n", encoding="utf-8")
    return project, scenes


def draft_shots_from_script(project_value: str | Path, coverage: str = "scaffold") -> tuple[Path, int]:
    """Create reviewable shot placeholders from saved screenplay scene cards."""
    project, episode = load_episode(project_value)
    script = episode.get("script", {})
    scenes = script.get("scenes", []) if isinstance(script, dict) else []
    if not scenes:
        text = str(script.get("text", "")) if isinstance(script, dict) else ""
        scenes = parse_screenplay(text)
    if not scenes:
        raise ValueError("Save a screenplay with at least one scene heading before drafting shots.")
    slots = ["establishing", "dialogue", "reaction"]
    if coverage == "expanded":
        slots = ["establishing", "dialogue", "reaction", "insert", "transition", "reaction"]
    elif coverage == "target":
        slots = ["establishing", "dialogue", "reaction", "insert", "reaction", "transition"]
    existing = {str(shot.get("script_scene_id", "")) + ":" + str(shot.get("script_slot", "")) for shot in episode.get("shots", [])}
    character_map = {str(item.get("name", "")).strip().casefold(): key for key, item in episode.get("characters", {}).items()}
    created = 0
    for scene in sorted(scenes, key=lambda item: int(item.get("order", 0))):
        scene_id = str(scene.get("id", "")).strip() or f"scene_{int(scene.get('order', 0)):03d}"
        heading = str(scene.get("heading", scene.get("location", "Scene"))).strip() or "Scene"
        action = str(scene.get("action", "")).strip() or "Stage the scripted action with restrained television-drama realism."
        dialogue_text = str(scene.get("dialogue", "")).strip()
        speaker_id = ""
        line = dialogue_text
        if ":" in dialogue_text:
            speaker_name, line = dialogue_text.split(":", 1)
            speaker_id = character_map.get(speaker_name.strip().casefold(), "")
            line = line.strip()
        character_ids = [character_map[name.casefold()] for name in scene.get("characters", []) if name.casefold() in character_map]
        for slot_index, slot in enumerate(slots, start=1):
            marker = f"{scene_id}:{slot_index}:{slot}"
            if marker in existing:
                continue
            shot_id = f"{slugify(scene_id)}_{slot}_{slot_index}"
            if any(item.get("id") == shot_id for item in episode.get("shots", [])):
                continue
            prompt = f"Grounded live-action drama. Scripted scene {heading}. {action}"
            shot_dialogue = line if slot == "dialogue" else ""
            add_shot(project, shot_id, heading, slot, prompt, 5.0, shot_dialogue, "", character_ids,
                     voice_id=episode.get("characters", {}).get(speaker_id, {}).get("voice_id", ""),
                     seed=61000 + int(scene.get("order", 0)) * 100 + slot_index,
                     notes=f"Drafted from screenplay scene {scene_id}; review camera direction before rendering.",
                     speaker_id=speaker_id)
            project, episode = load_episode(project)
            episode["shots"][-1]["script_scene_id"] = scene_id
            episode["shots"][-1]["script_slot"] = marker
            episode["shots"][-1]["coverage_source"] = "scaffold"
            save_episode(project, episode)
            existing.add(marker)
            created += 1
    return project, created


def default_story_plan(title: str, premise: str, target_minutes: float) -> dict[str, Any]:
    beats = []
    for order, (beat_id, label, purpose, minutes) in enumerate(DEFAULT_BEATS, start=1):
        beats.append(
            {
                "id": beat_id,
                "order": order,
                "title": label,
                "purpose": purpose,
                "summary": f"{purpose} Central premise: {premise or title}.",
                "planned_minutes": minutes,
                "status": "draft",
            }
        )
    return {
        "version": 1,
        "status": "draft",
        "title": title,
        "target_minutes": float(target_minutes),
        "premise": premise,
        "beats": beats,
        "created_at": now_iso(),
    }


def story_plan_markdown(episode: dict[str, Any]) -> str:
    metadata = episode["metadata"]
    plan = episode.get("story_plan", {})
    lines = [
        f"# {metadata['title']} — story plan",
        "",
        f"Premise: {plan.get('premise') or metadata.get('logline', '')}",
        f"Target length: {plan.get('target_minutes', metadata.get('target_minutes', 60)):g} minutes",
        "",
        "Edit the summaries below before creating the draft shot queue. Keep one beat per section so the queue stays ordered.",
        "",
    ]
    for beat in plan.get("beats", []):
        lines.extend(
            [
                f"## Beat {int(beat.get('order', 0)):02d}: {beat.get('title', beat.get('id', 'Beat'))} ({float(beat.get('planned_minutes', 0)):g} min)",
                "",
                f"Purpose: {beat.get('purpose', '')}",
                "",
                beat.get("summary", ""),
                "",
            ]
        )
    return "\n".join(lines)


def create_story_plan(project_value: str | Path, premise: str = "", target_minutes: float | None = None) -> tuple[Path, dict[str, Any]]:
    project, episode = load_episode(project_value)
    metadata = episode["metadata"]
    premise = premise.strip() or metadata.get("logline", "")
    target = float(target_minutes if target_minutes is not None else metadata.get("target_minutes", 60.0))
    plan = default_story_plan(metadata["title"], premise, target)
    episode["story_plan"] = plan
    metadata["target_minutes"] = target
    (project / "story_plan.md").write_text(story_plan_markdown(episode), encoding="utf-8")
    save_episode(project, episode)
    return project, plan


def draft_shots_from_plan(project_value: str | Path, coverage: str = "scaffold") -> tuple[Path, int]:
    project, episode = load_episode(project_value)
    plan = episode.get("story_plan", {})
    beats = plan.get("beats", [])
    if not beats:
        raise ValueError("Create a story plan before drafting shots")
    coverage = str(coverage or "scaffold").strip().lower()
    coverage_counts = {"scaffold": 3, "expanded": 6, "target": None}
    if coverage not in coverage_counts:
        raise ValueError("Queue coverage must be scaffold, expanded, or target.")
    workflow = episode["workflow"]
    fps = int(workflow.get("fps", 24))
    character_ids = list(episode.get("characters", {}).keys())[:1]
    existing_ids = {shot.get("id") for shot in episode.get("shots", [])}
    templates = (
        ("establishing", "Wide establishing shot", "Begin with a grounded live-action television drama wide shot that establishes the location, time, and emotional temperature."),
        ("dialogue", "Dialogue shot", "Cut to a natural medium close-up. One adult character speaks to another with restrained dramatic emotion; leave room for exact dialogue to be added."),
        ("reaction", "Reaction shot", "Hold on a realistic reaction close-up. Let the character process what just happened with subtle eyes, breathing, and posture changes."),
        ("insert", "Story insert", "Cut to a meaningful prop, gesture, or environmental detail that makes the beat's pressure visible without exposition."),
        ("dialogue_alt", "Dialogue variation", "Use a second natural dialogue angle with a restrained shift in power, keeping wardrobe, eyeline, and emotional state continuous."),
        ("reaction_alt", "Reaction variation", "Hold on the other adult's response. Use a small physical change or silence to carry the emotional consequence forward."),
    )
    created = 0
    next_order = len(episode.get("shots", [])) + 1
    for beat in sorted(beats, key=lambda item: item.get("order", 0)):
        if coverage == "target":
            planned_minutes = max(0.25, float(beat.get("planned_minutes", 0.25)))
            slot_count = max(3, int((planned_minutes * 60 + 4.999) // 5))
        else:
            slot_count = coverage_counts[coverage]
        for slot_index in range(slot_count):
            slot, label, direction = templates[slot_index % len(templates)]
            suffix = "" if slot_index < len(templates) and slot_index < 3 else f"_{slot_index + 1:02d}"
            shot_id = f"b{int(beat.get('order', 0)):02d}_{slot}{suffix}"
            if shot_id in existing_ids:
                continue
            beat_order = int(beat.get("order", 0))
            summary = beat.get("summary", beat.get("purpose", ""))
            shot = {
                "id": shot_id,
                "order": next_order,
                "scene": beat.get("title", f"Beat {beat_order}"),
                "shot_type": slot,
                "slot_index": slot_index + 1,
                "beat_id": beat.get("id", ""),
                "prompt": f"{direction} Story beat: {summary}",
                "negative_prompt": "cartoon, animation, distorted face, changing identity, extra fingers, subtitles, text, watermark",
                "dialogue": "",
                "speaker_id": "",
                "duration_seconds": 5.0,
                "frames": frames_for_seconds(5.0, fps),
                "character_ids": character_ids,
                "voice_id": "",
                "audio_path": "",
                "audio_source": "ltx_native",
                "audio_metadata": {},
                "sound_effect": {
                    "path": "",
                    "gain_db": -12.0,
                    "loop": False,
                    "source": "",
                    "updated_at": "",
                },
                "transition_in": "cut",
                "transition_duration": DEFAULT_TRANSITION_DURATION,
                "reference_image": "",
                "end_reference": "",
                "seed": 50000 + beat_order * 10 + (1 if slot == "establishing" else 2 if slot == "dialogue" else 3),
                "notes": f"Drafted from story beat {beat_order:02d}; replace placeholder prompt and add exact dialogue before rendering.",
                "include_in_cut": True,
                "status": "draft",
                "preset_path": "",
                "output_path": "",
                "last_error": "",
                "review_acceptances": [],
                "planned_minutes": float(beat.get("planned_minutes", 0.0)),
                "coverage_source": "scaffold",
                "created_at": now_iso(),
            }
            episode.setdefault("shots", []).append(shot)
            existing_ids.add(shot_id)
            next_order += 1
            created += 1
        beat["status"] = "shots_drafted"
    plan["status"] = "shots_drafted"
    plan["queue_coverage"] = coverage
    plan["generated_shot_count"] = len(episode.get("shots", []))
    (project / "story_plan.md").write_text(story_plan_markdown(episode), encoding="utf-8")
    save_episode(project, episode)
    prepare_presets(project)
    return project, created


def add_character(
    project_value: str | Path,
    character_id: str,
    name: str,
    description: str,
    reference_image: str = "",
    voice_id: str = "",
    voice_description: str = "",
    reference_images: list[str] | None = None,
    reference_sources: list[dict[str, Any]] | None = None,
) -> Path:
    project, episode = load_episode(project_value)
    key = slugify(character_id).replace("-", "_")
    if not key:
        raise ValueError("Character id is required")
    reference = reference_image.strip()
    if reference and not Path(reference).is_absolute():
        reference = str((project / reference).resolve())
    references = []
    for item in reference_images or ([] if not reference else [reference]):
        normalized = str(item).strip()
        if not normalized:
            continue
        if not Path(normalized).is_absolute():
            normalized = str((project / normalized).resolve())
        if normalized not in references:
            references.append(normalized)
    if reference and reference not in references:
        references.insert(0, reference)
    episode.setdefault("characters", {})[key] = {
        "id": key,
        "name": name.strip() or key,
        "description": description.strip(),
        "reference_image": reference,
        "reference_images": references,
        "reference_sources": list(reference_sources or []),
        "voice_id": voice_id.strip(),
        "voice_description": voice_description.strip(),
    }
    save_episode(project, episode)
    return project


def add_shot(
    project_value: str | Path,
    shot_id: str,
    scene: str,
    shot_type: str,
    prompt: str,
    duration_seconds: float = 5.0,
    dialogue: str = "",
    reference_image: str = "",
    character_ids: list[str] | None = None,
    voice_id: str = "",
    seed: int = -1,
    notes: str = "",
    end_reference: str = "",
    speaker_id: str = "",
    location_asset_id: str = "",
    prop_asset_ids: list[str] | None = None,
) -> Path:
    project, episode = load_episode(project_value)
    normalized_id = slugify(shot_id).replace("-", "_")
    if not normalized_id:
        raise ValueError("Shot id is required")
    if any(shot.get("id") == normalized_id for shot in episode.get("shots", [])):
        raise ValueError(f"Shot id already exists: {normalized_id}")
    workflow = episode["workflow"]
    fps = int(workflow.get("fps", 24))
    reference = reference_image.strip()
    if reference and not Path(reference).is_absolute():
        reference = str((project / reference).resolve())
    ending = end_reference.strip()
    if ending and not Path(ending).is_absolute():
        ending = str((project / ending).resolve())
    shot = {
        "id": normalized_id,
        "order": len(episode.get("shots", [])) + 1,
        "scene": scene.strip() or "Scene",
        "shot_type": shot_type.strip() or "dramatic",
        "prompt": prompt.strip(),
        "negative_prompt": "cartoon, animation, distorted face, changing identity, extra fingers, subtitles, text, watermark",
        "dialogue": dialogue.strip(),
        "speaker_id": speaker_id.strip(),
        "duration_seconds": float(duration_seconds),
        "frames": frames_for_seconds(duration_seconds, fps),
        "character_ids": character_ids or [],
        "voice_id": voice_id.strip(),
        "audio_path": "",
        "audio_source": "ltx_native",
        "audio_metadata": {},
        "sound_effect": {
            "path": "",
            "gain_db": -12.0,
            "loop": False,
            "source": "",
            "updated_at": "",
        },
        "transition_in": "cut",
        "transition_duration": DEFAULT_TRANSITION_DURATION,
        "reference_image": reference,
        "end_reference": ending,
        "location_asset_id": str(location_asset_id or '').strip(),
        "prop_asset_ids": [str(item).strip() for item in (prop_asset_ids or []) if str(item).strip()],
        "seed": int(seed),
        "notes": notes.strip(),
        "include_in_cut": True,
        "status": "draft",
        "preset_path": "",
        "output_path": "",
        "last_error": "",
        "created_at": now_iso(),
    }
    episode.setdefault("shots", []).append(shot)
    save_episode(project, episode)
    return project


def add_continuity_asset(
    project_value: str | Path,
    kind: str,
    asset_id: str,
    name: str,
    description: str = "",
    continuity_notes: str = "",
    reference_images: list[str] | None = None,
) -> Path:
    """Create or update a reusable location or prop record."""
    project, episode = load_episode(project_value)
    plural = {'location': 'locations', 'locations': 'locations', 'prop': 'props', 'props': 'props'}.get(str(kind or '').strip().lower())
    if not plural:
        raise ValueError('Continuity assets must be a location or prop.')
    key = slugify(asset_id or name).replace('-', '_')
    if not key:
        raise ValueError('Enter a name for the continuity asset.')
    label = str(name or '').strip() or key.replace('_', ' ').title()
    library = episode.setdefault('continuity_assets', {'locations': {}, 'props': {}})
    if not isinstance(library, dict):
        library = {'locations': {}, 'props': {}}
        episode['continuity_assets'] = library
    records = library.setdefault(plural, {})
    existing = records.get(key, {}) if isinstance(records, dict) else {}
    refs = []
    for item in reference_images or []:
        text = str(item or '').strip()
        if text:
            path = Path(text)
            if not path.is_absolute():
                path = (project / path).resolve()
            if str(path) not in refs:
                refs.append(str(path))
    if isinstance(existing, dict):
        for item in existing.get('reference_images', []) or []:
            text = str(item or '').strip()
            if text and text not in refs:
                refs.append(text)
    records[key] = {
        'id': key,
        'kind': plural[:-1],
        'name': label,
        'description': str(description or '').strip(),
        'continuity_notes': str(continuity_notes or '').strip(),
        'reference_images': refs,
        'created_at': str(existing.get('created_at', '') or now_iso()) if isinstance(existing, dict) else now_iso(),
        'updated_at': now_iso(),
    }
    save_episode(project, episode)
    return project


def continuity_asset_context(episode: dict[str, Any], shot: dict[str, Any]) -> str:
    """Return saved location and prop direction for generation prompts."""
    library = episode.get('continuity_assets', {})
    if not isinstance(library, dict):
        return ''
    parts = []
    location_id = str(shot.get('location_asset_id', '') or '').strip()
    location = library.get('locations', {}).get(location_id) if location_id else None
    if isinstance(location, dict):
        text = f"Location continuity: {location.get('name', location_id)}. {location.get('description', '')}".strip()
        if location.get('continuity_notes'):
            text += f" Continuity notes: {location['continuity_notes']}."
        parts.append(text)
    prop_ids = shot.get('prop_asset_ids', [])
    if isinstance(prop_ids, str):
        prop_ids = [prop_ids]
    prop_parts = []
    for prop_id in prop_ids if isinstance(prop_ids, list) else []:
        record = library.get('props', {}).get(str(prop_id).strip())
        if not isinstance(record, dict):
            continue
        text = f"{record.get('name', prop_id)}: {record.get('description', '')}".strip()
        if record.get('continuity_notes'):
            text += f" Continuity notes: {record['continuity_notes']}."
        prop_parts.append(text)
    if prop_parts:
        parts.append('Prop continuity: ' + ' '.join(prop_parts))
    return ' '.join(part for part in parts if part).strip()


def character_context(episode: dict[str, Any], shot: dict[str, Any]) -> str:
    chunks = []
    for character_id in shot.get("character_ids", []):
        character = episode.get("characters", {}).get(character_id)
        if character:
            description = character.get("description", "").strip().rstrip(".")
            voice = character.get("voice_description", "").strip().rstrip(".")
            voice_id = character.get("voice_id", "").strip()
            voice_text = f" Voice direction: {voice}." if voice else ""
            continuity_text = f" Voice continuity label: {voice_id}." if voice_id else ""
            chunks.append(f"{character['name']}: {description}.{voice_text}{continuity_text}")
    return " ".join(chunks)


def visual_bible_context(episode: dict[str, Any]) -> str:
    """Return the saved episode style bible as prompt context when populated."""
    bible = episode.get("visual_bible", {})
    if not isinstance(bible, dict):
        return ""
    fields = (
        ("Tone", "tone"),
        ("Palette and production design", "palette"),
        ("Camera language", "camera_language"),
        ("Continuity rules", "continuity_rules"),
    )
    parts = [f"{label}: {str(bible.get(key, '')).strip()}" for label, key in fields if str(bible.get(key, '')).strip()]
    return "Episode visual bible. " + " ".join(parts) if parts else ""


def source_asset_fingerprint(project: Path, value: str | Path) -> dict[str, Any] | None:
    """Return a compact content fingerprint for a shot reference asset."""
    raw = str(value or '').strip()
    if not raw:
        return None
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = project / path
    path = path.resolve()
    record: dict[str, Any] = {
        'path': raw,
        'exists': path.is_file(),
    }
    if not path.is_file():
        return record
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(chunk)
    record.update(size_bytes=path.stat().st_size, sha256=digest.hexdigest())
    return record


def build_preset(project: Path, episode: dict[str, Any], shot: dict[str, Any]) -> Path:
    workflow = episode["workflow"]
    prompt_parts = [character_context(episode, shot), visual_bible_context(episode), continuity_asset_context(episode, shot), shot["prompt"]]
    if shot.get("dialogue", "").strip():
        prompt_parts.append(f"Spoken dialogue, use exactly these words: \"{shot['dialogue'].strip()}\".")
        speaker = episode.get("characters", {}).get(str(shot.get("speaker_id", "")).strip())
        if speaker:
            prompt_parts.append(f"Dialogue speaker: {speaker.get('name', shot.get('speaker_id'))}; use that character's voice direction and visible lip movement.")
    if shot.get("notes", "").strip():
        prompt_parts.append(f"Continuity notes: {shot['notes'].strip()}.")
    preset = {
        "settings_version": 1,
        "model_type": workflow["model_type"],
        "image_mode": 0,
        "prompt": " ".join(part for part in prompt_parts if part).strip(),
        "negative_prompt": shot.get("negative_prompt", ""),
        "prompt_enhancer": "",
        "multi_prompts_gen_type": "FG",
        "resolution": workflow["resolution"],
        "video_length": int(shot["frames"]),
        "force_fps": str(workflow["fps"]),
        "num_inference_steps": int(workflow["steps"]),
        "guidance_scale": float(workflow.get("guidance_scale", 1.0)),
        "audio_guidance_scale": float(workflow.get("audio_guidance_scale", 1.0)),
        "repeat_generation": 1,
        "seed": int(shot["seed"]),
        "override_profile": float(workflow["profile"]),
        "override_attention": workflow["attention"],
        "spatial_upsampling": workflow.get("spatial_upscaling", ""),
        "temporal_upsampling": workflow.get("temporal_upscaling", ""),
        "postprocess_audio": "",
        "image_prompt_type": "SE" if shot.get("reference_image") and shot.get("end_reference") else ("S" if shot.get("reference_image") else ("E" if shot.get("end_reference") else "")),
        "video_prompt_type": "",
        "audio_prompt_type": "",
    }
    if shot.get("reference_image"):
        preset["image_start"] = shot["reference_image"]
    if shot.get("end_reference"):
        preset["image_end"] = shot["end_reference"]
    source_assets = [
        fingerprint for fingerprint in (
            source_asset_fingerprint(project, shot.get('reference_image', '')),
            source_asset_fingerprint(project, shot.get('end_reference', '')),
        ) if fingerprint
    ]
    if source_assets:
        preset['source_assets'] = source_assets
    # Keep the exact queue inputs alongside the preset. This makes a rendered
    # take reproducible and lets the studio detect when a saved output no
    # longer matches the current source direction.
    source_signature = hashlib.sha256(
        json.dumps(preset, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()
    previous_source = str(shot.get("source_signature", "") or "")
    rendered_signature = str(shot.get("rendered_signature", "") or "")
    has_output = bool(str(shot.get("output_path", "") or "").strip())
    if has_output and rendered_signature and rendered_signature != source_signature:
        shot["status"] = "ready"
        shot["stale_reason"] = "Saved shot inputs changed; render a new take before delivery."
    elif not has_output:
        shot["stale_reason"] = ""
        shot["stale_take_saved_at"] = ""
    elif previous_source and previous_source != source_signature and not rendered_signature:
        # Legacy projects may have a rendered output but no recorded render
        # signature. Keep the output usable until the next explicit edit.
        shot["stale_reason"] = str(shot.get("stale_reason", "") or "")
    preset["source_signature"] = source_signature
    path = project / "queue" / f"{shot['order']:04d}-{shot['id']}.json"
    atomic_write_json(path, preset)
    shot["preset_path"] = str(path.relative_to(project)).replace("\\", "/")
    shot["source_signature"] = source_signature
    if shot.get("status") == "draft":
        shot["status"] = "ready"
    return path


def prepare_presets(project_value: str | Path) -> tuple[Path, list[Path]]:
    project, episode = load_episode(project_value)
    paths = [build_preset(project, episode, shot) for shot in episode.get("shots", [])]
    save_episode(project, episode)
    return project, paths


def executable(name: str) -> Path:
    if name == "python":
        return RENDER_ROOT / ".venv" / "Scripts" / "python.exe"
    return RENDER_ROOT / "ffmpeg_bins" / f"{name}.exe"


def inspect_media(path: str | Path) -> dict[str, Any]:
    """Read playable-media facts with the configured local ffprobe binary."""
    media_path = Path(path).resolve()
    if not media_path.is_file() or media_path.stat().st_size <= 0:
        raise FileNotFoundError(f"Generated media is missing or empty: {media_path}")
    probe = executable("ffprobe")
    if not probe.is_file():
        raise FileNotFoundError(f"ffprobe was not found at {probe}")
    command = [
        str(probe),
        "-v", "error",
        "-show_entries", "format=duration:stream=codec_type,codec_name,width,height,sample_rate,channels",
        "-of", "json",
        str(media_path),
    ]
    completed = subprocess.run(command, cwd=RENDER_ROOT, capture_output=True, text=True, check=False, timeout=30)
    if completed.returncode != 0:
        detail = completed.stderr.strip() or "ffprobe returned an error"
        raise RuntimeError(f"Generated media could not be inspected: {detail}")
    try:
        payload = json.loads(completed.stdout or "{}")
    except json.JSONDecodeError as exc:
        raise RuntimeError("ffprobe returned invalid media metadata") from exc
    streams = payload.get("streams", []) if isinstance(payload, dict) else []
    video = next((item for item in streams if item.get("codec_type") == "video"), None)
    audio = next((item for item in streams if item.get("codec_type") == "audio"), None)
    if not video:
        raise RuntimeError("Generated media has no video stream")
    duration = None
    try:
        duration = round(float((payload.get("format") or {}).get("duration")), 3)
    except (TypeError, ValueError):
        pass
    return {
        "path": str(media_path),
        "size_bytes": media_path.stat().st_size,
        "duration_seconds": duration,
        "video": {
            "codec": video.get("codec_name", ""),
            "width": video.get("width"),
            "height": video.get("height"),
        },
        "audio": {
            "codec": audio.get("codec_name", ""),
            "sample_rate": audio.get("sample_rate"),
            "channels": audio.get("channels"),
        } if audio else None,
        "has_audio": bool(audio),
        "probe_status": "verified",
    }


def render_shot(project_value: str | Path, shot_id: str | None = None) -> tuple[Path, dict[str, Any]]:
    project, episode = load_episode(project_value)
    shots = episode.get("shots", [])
    candidates = [s for s in shots if s.get("status") in {"draft", "ready", "error"} and not s.get("archived", False)]
    if shot_id:
        candidates = [s for s in candidates if s.get("id") == slugify(shot_id).replace("-", "_")]
    if not candidates:
        raise ValueError("No draft or ready shots are waiting in the queue")
    shot = sorted(candidates, key=lambda item: (item.get("order", 0), item.get("id", "")))[0]
    # Rebuild on every direct render call as well as through the UI. This
    # keeps CLI retries and reopened sessions subject to the same freshness
    # check as the Cinema editor.
    build_preset(project, episode, shot)
    save_episode(project, episode)
    output_dir = project / "rendered"
    output_dir.mkdir(parents=True, exist_ok=True)
    log_dir = output_dir / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    stdout_path = log_dir / f"{shot['order']:04d}-{shot['id']}.stdout.log"
    stderr_path = log_dir / f"{shot['order']:04d}-{shot['id']}.stderr.log"
    before = {p.resolve() for p in output_dir.glob("*.mp4")}
    env = os.environ.copy()
    # Wan2GP imports ``rembg``/``pymatting`` before it parses the queue. On
    # this Windows install the site-packages ``__pycache__`` folders are not
    # writable, so Numba's cache probe can sit in tempfile creation for
    # minutes. Keep that cache in the app's writable data area and make the
    # location explicit for packaged and source launches alike.
    numba_cache = DATA_ROOT / "cache" / "numba"
    try:
        numba_cache.mkdir(parents=True, exist_ok=True)
    except OSError:
        # A read-only data location should not prevent a render from starting;
        # the user temp directory is writable on supported Windows installs.
        numba_cache = Path(os.environ.get("TEMP", tempfile.gettempdir())) / "Drama Studio" / "numba"
        numba_cache.mkdir(parents=True, exist_ok=True)
    env.update(
        {
            "PYTHONUTF8": "1",
            # Wan2GP is launched headlessly with stdout/stderr redirected to
            # the per-shot logs. Force line buffering so a long model load is
            # observable and an interrupted probe leaves useful diagnostics.
            "PYTHONUNBUFFERED": "1",
            "PYTORCH_CUDA_ALLOC_CONF": "expandable_segments:True",
            "MPLCONFIGDIR": str(PROJECT_ROOT / ".mplconfig"),
            "NUMBA_CACHE_DIR": str(numba_cache),
        }
    )
    command = [
        str(executable("python")),
        "-u",
        "wgp.py",
        "--config",
        str(RENDER_ROOT / "drama-config"),
        "--profile",
        str(episode["workflow"]["profile"]),
        "--attention",
        episode["workflow"]["attention"],
        "--process",
        str((project / shot["preset_path"]).resolve()),
        "--output-dir",
        str(output_dir.resolve()),
        "--verbose",
        "1",
    ]
    shot["status"] = "rendering"
    shot["last_error"] = ""
    shot["render_started_at"] = now_iso()
    shot["render_phase"] = "starting Wan2GP"
    # A stale rerender replaces the current take. Preserve that take exactly
    # once so retries after a renderer failure do not duplicate history.
    if shot.get("output_path") and shot.get("stale_reason") and not shot.get("stale_take_saved_at"):
        snapshot = json.loads(json.dumps({k: v for k, v in shot.items() if k != "takes"}))
        shot.setdefault("takes", []).append(snapshot)
        shot["stale_take_saved_at"] = now_iso()
        # Do not let interrupted-render recovery mistake the previous video
        # for a newly completed render. The old file remains available in the
        # take history while this attempt owns the current output slot.
        shot["output_path"] = ""
        shot.pop("media", None)
    save_episode(project, episode)
    started = time.time()
    orchestration_payload = {
        "shot_id": shot.get("id"),
        "order": shot.get("order"),
        "resolution": episode.get("workflow", {}).get("resolution"),
        "fps": episode.get("workflow", {}).get("fps"),
        "steps": episode.get("workflow", {}).get("steps"),
        "seed": shot.get("seed"),
        "preset_path": shot.get("preset_path"),
    }
    ai = episode.get("ai", {}) if isinstance(episode.get("ai", {}), dict) else {}
    endpoint = str(ai.get("endpoint", ""))
    current_model = str(ai.get("model", ""))
    comfyui = episode.get("comfyui", {}) if isinstance(episode.get("comfyui", {}), dict) else {}
    comfyui_endpoint = str(
        comfyui.get("endpoint", os.environ.get("DRAMA_STUDIO_COMFYUI_ENDPOINT", "http://127.0.0.1:8188"))
        or "http://127.0.0.1:8188"
    ).strip().rstrip("/")
    try:
        with ORCHESTRATOR.job(
            project,
            role="video",
            model_id="video-ltx2.5-distilled-nvfp4",
            kind="video_render",
            payload=orchestration_payload,
            endpoint=endpoint,
            current_model=current_model,
            comfyui_endpoint=comfyui_endpoint,
        ) as orchestration_job:
            shot["orchestration_job_id"] = orchestration_job["id"]
            episode.setdefault("orchestration", {})["last_job_id"] = orchestration_job["id"]
            save_episode(project, episode)
            with stdout_path.open("w", encoding="utf-8") as stdout, stderr_path.open("w", encoding="utf-8") as stderr:
                stdout.write(
                    f"[Drama Studio] Launching Wan2GP · profile {episode['workflow']['profile']} · "
                    f"{episode['workflow']['resolution']} · {episode['workflow']['steps']} steps · "
                    f"seed {shot.get('seed', '')} · {now_iso()}\n"
                )
                stdout.flush()
                stderr.write("[Drama Studio] Waiting for Wan2GP startup/model load; this can take several minutes on first use.\n")
                stderr.flush()
                shot["render_phase"] = "Wan2GP startup/model load"
                save_episode(project, episode)
                sampler = MemorySampler().start()
                try:
                    completed = subprocess.run(command, cwd=RENDER_ROOT, env=env, stdout=stdout, stderr=stderr, check=False)
                finally:
                    shot["render_telemetry"] = sampler.stop()
                    save_episode(project, episode)
            new_files = [p for p in output_dir.glob("*.mp4") if p.resolve() not in before]
            if completed.returncode != 0 or not new_files:
                error = f"Wan2GP exited with {completed.returncode}; inspect {stderr_path}"
                shot["status"] = "error"
                shot["last_error"] = error
                shot.pop("render_phase", None)
                shot.pop("render_started_at", None)
                save_episode(project, episode)
                raise RuntimeError(error)
            output = max(new_files, key=lambda p: p.stat().st_mtime)
            media = inspect_media(output)
            if shot.get("dialogue", "").strip() and not media.get("has_audio"):
                raise RuntimeError("Generated dialogue shot has no audio stream; inspect the Wan2GP log and render again.")
            shot["status"] = "rendered"
            shot["output_path"] = str(output.relative_to(project)).replace("\\", "/")
            shot["rendered_at"] = now_iso()
            shot["render_seconds"] = round(time.time() - started, 2)
            shot["media"] = media
            shot["rendered_signature"] = str(shot.get("source_signature", "") or "")
            shot["stale_reason"] = ""
            shot["stale_take_saved_at"] = ""
            shot.pop("render_phase", None)
            shot.pop("render_started_at", None)
            shot["stdout_log"] = str(stdout_path.relative_to(project)).replace("\\", "/")
            shot["stderr_log"] = str(stderr_path.relative_to(project)).replace("\\", "/")
            save_episode(project, episode)
            ORCHESTRATOR.record_artifact(project, orchestration_job["id"], output, kind="video")
            return project, shot
    except OrchestratorBusy as exc:
        shot["status"] = "ready"
        shot["last_error"] = str(exc)
        shot.pop("render_phase", None)
        shot.pop("render_started_at", None)
        save_episode(project, episode)
        raise
    except KeyboardInterrupt:
        if shot.get("status") == "rendering":
            shot["status"] = "error"
            shot["last_error"] = "Render was interrupted before a completed video was recorded; retry this shot."
            shot.pop("render_phase", None)
            shot.pop("render_started_at", None)
            save_episode(project, episode)
        raise
    except Exception:
        if shot.get("status") == "rendering":
            shot["status"] = "error"
            shot["last_error"] = "Render stopped before a completed video was recorded; retry this shot."
            shot.pop("render_phase", None)
            shot.pop("render_started_at", None)
            save_episode(project, episode)
        raise


def recover_interrupted_renders(project_value: str | Path) -> str:
    """Recover shots left in ``rendering`` after a closed or crashed session.

    This is an explicit repair action so a still-running Wan2GP process is never
    silently relabeled. Existing output files are promoted only after ffprobe
    verifies them; missing outputs become retryable errors.
    """
    project, episode = load_episode(project_value)
    # A direct render can be interrupted outside a production batch. Reconcile
    # any persisted provider jobs left in ``running`` so the retry controls do
    # not treat a dead Wan2GP process as still active.
    orphaned_jobs = ORCHESTRATOR.recover_jobs(project)
    interrupted = [shot for shot in episode.get("shots", []) if shot.get("status") == "rendering"]
    active_states = {"running", "pausing", "paused", "stopping"}
    running_runs = [run for run in episode.get("batch_runs", [])
                    if isinstance(run, dict) and str(run.get("status", "") or "").casefold() in active_states]
    if not interrupted and not running_runs and not orphaned_jobs:
        return "No interrupted renders were found."
    recovered = 0
    retryable = 0
    recovered_ids: list[str] = []
    retryable_ids: list[str] = []
    for shot in interrupted:
        output = Path(shot.get("output_path", ""))
        if not output.is_absolute():
            output = project / output
        if output.is_file():
            try:
                media = inspect_media(output)
                if shot.get("dialogue", "").strip() and not media.get("has_audio"):
                    raise RuntimeError("dialogue output has no audio stream")
                shot.update(status="rendered", media=media, rendered_at=shot.get("rendered_at") or now_iso())
                shot.pop("render_phase", None)
                shot.pop("render_started_at", None)
                recovered += 1
                recovered_ids.append(str(shot.get("id", "")))
                continue
            except (FileNotFoundError, RuntimeError):
                pass
        shot.update(status="error", last_error="Render was interrupted before a verified video was saved.")
        shot.pop("render_phase", None)
        shot.pop("render_started_at", None)
        retryable += 1
        retryable_ids.append(str(shot.get("id", "")))
    for run in running_runs:
        run["status"] = "interrupted"
        run["finished_at"] = now_iso()
        run["error"] = "Studio recovery marked this run interrupted; review the shot states before resuming."
        run["current_shot"] = ""
        run_shots = {str(item) for item in run.get("shot_ids", [])}
        run["completed_shots"] = list(dict.fromkeys([*(run.get("completed_shots", []) or []), *[item for item in recovered_ids if item in run_shots]]))
        run["failed_shots"] = list(dict.fromkeys([*(run.get("failed_shots", []) or []), *[item for item in retryable_ids if item in run_shots]]))
    save_episode(project, episode)
    suffix_parts = []
    if running_runs:
        suffix_parts.append(f"Marked {len(running_runs)} production run(s) interrupted.")
    if orphaned_jobs:
        suffix_parts.append(f"Marked {len(orphaned_jobs)} provider job(s) orphaned.")
    suffix = (" " + " ".join(suffix_parts)) if suffix_parts else ""
    return f"Recovered {recovered} interrupted render(s); {retryable} shot(s) are ready to retry.{suffix}"


def format_srt_time(seconds: float) -> str:
    millis = int(round(max(0.0, seconds) * 1000))
    hours, remainder = divmod(millis, 3_600_000)
    minutes, remainder = divmod(remainder, 60_000)
    secs, millis = divmod(remainder, 1000)
    return f"{hours:02d}:{minutes:02d}:{secs:02d},{millis:03d}"


def write_srt(project_value: str | Path) -> Path:
    project, episode = load_episode(project_value)
    lines: list[str] = []
    clock = 0.0
    index = 1
    for shot in sorted(episode.get("shots", []), key=lambda item: item.get("order", 0)):
        if not shot.get("include_in_cut", True):
            continue
        text = shot.get("dialogue", "").strip()
        # Prefer the measured duration from FFprobe once a take exists. The
        # requested duration is still the fallback for draft or legacy shots,
        # keeping subtitle generation useful before the first render.
        duration = shot_duration_seconds(shot, episode['workflow']['fps'])
        transcript = shot.get("transcript", {}) if isinstance(shot.get("transcript", {}), dict) else {}
        segments = transcript.get("segments", []) if isinstance(transcript.get("segments", []), list) else []
        usable_segments = [segment for segment in segments if isinstance(segment, dict) and str(segment.get("text", "")).strip()]
        if usable_segments:
            for segment in usable_segments:
                segment_text = str(segment.get("text", "")).strip()
                try:
                    relative_start = max(0.0, min(duration, float(segment.get("start", 0.0))))
                    relative_end = max(relative_start + 0.05, min(duration, float(segment.get("end", duration))))
                except (TypeError, ValueError):
                    relative_start, relative_end = 0.0, duration
                start = clock + relative_start
                end = clock + relative_end
                lines.extend([str(index), f"{format_srt_time(start)} --> {format_srt_time(end)}", segment_text, ""])
                index += 1
        elif text:
            start = clock + 0.15
            end = min(clock + max(0.8, duration - 0.15), start + max(0.8, duration - 0.3))
            lines.extend([str(index), f"{format_srt_time(start)} --> {format_srt_time(end)}", text, ""])
            index += 1
        clock += duration
    path = project / "subtitles" / "episode.srt"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines), encoding="utf-8")
    episode.setdefault("subtitles", {})["path"] = str(path.relative_to(project)).replace("\\", "/")
    save_episode(project, episode)
    return path


def ffmpeg_run(args: list[str], log_path: Path) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    result = subprocess.run([str(executable("ffmpeg")), *args], cwd=PROJECT_ROOT, text=True, capture_output=True, env=env, check=False)
    log_path.write_text(result.stdout + "\n" + result.stderr, encoding="utf-8")
    return result


def mux_external_audio(
    project_value: str | Path,
    shot: dict[str, Any],
    video: str | Path,
    duration_seconds: float,
) -> tuple[Path, dict[str, Any] | None]:
    """Build a cut-safe audio intermediate for voice and optional sound design.

    LTX native audio remains the default. A saved Qwen3-TTS line replaces the
    native track, while a saved ``sound_effect`` cue is mixed underneath the
    native or replacement voice track at its recorded gain. Both assets are
    trimmed or padded to the measured shot duration before concatenation.
    """
    project = Path(project_value).resolve()
    audio_value = str(shot.get("audio_path", "") or "").strip()
    effect_record = shot.get("sound_effect", {})
    if isinstance(effect_record, str):
        effect_record = {"path": effect_record}
    if not isinstance(effect_record, dict):
        effect_record = {}
    effect_value = str(effect_record.get("path", "") or "").strip()
    if not audio_value and not effect_value:
        return Path(video).resolve(), None
    source_video = Path(video).resolve()
    if not source_video.is_file():
        raise FileNotFoundError(f"Shot {shot.get('id', 'shot')} video is missing: {source_video}")
    audio = None
    if audio_value:
        audio = Path(audio_value).expanduser()
        if not audio.is_absolute():
            audio = project / audio
        audio = audio.resolve()
        if not audio.is_file() or audio.stat().st_size <= 0:
            raise FileNotFoundError(f"Shot {shot.get('id', 'shot')} selected voice audio is missing: {audio}")
    effect = None
    if effect_value:
        effect = Path(effect_value).expanduser()
        if not effect.is_absolute():
            effect = project / effect
        effect = effect.resolve()
        if not effect.is_file() or effect.stat().st_size <= 0:
            raise FileNotFoundError(f"Shot {shot.get('id', 'shot')} selected sound effect is missing: {effect}")
    mix_dir = project / "edit" / "audio-mux"
    mix_dir.mkdir(parents=True, exist_ok=True)
    target = mix_dir / f"{int(shot.get('order', 0)):04d}-{slugify(shot.get('id', 'shot'))}.mp4"
    target.unlink(missing_ok=True)
    log_path = mix_dir / f"{int(shot.get('order', 0)):04d}-{slugify(shot.get('id', 'shot'))}.log"
    try:
        duration = max(0.1, float(duration_seconds))
    except (TypeError, ValueError):
        duration = 5.0
    # If there is no replacement voice, preserve the video's native track when
    # one is present. A failed probe is treated as no native audio; the effect
    # can still stand alone for silent or legacy source videos.
    native_audio = False
    if audio is None:
        try:
            native_audio = bool(inspect_media(source_video).get("has_audio"))
        except Exception:
            native_audio = False
    try:
        effect_gain = max(-60.0, min(6.0, float(effect_record.get("gain_db", -12.0))))
    except (TypeError, ValueError):
        effect_gain = -12.0
    effect_loop = bool(effect_record.get("loop", False))
    args = ["-y", "-i", str(source_video)]
    if audio is not None:
        args += ["-i", str(audio)]
    if effect is not None:
        if effect_loop:
            args += ["-stream_loop", "-1"]
        args += ["-i", str(effect)]
    filters = []
    base_label = ""
    if audio is not None:
        filters.append(f"[1:a:0]apad,atrim=duration={duration:.3f},asetpts=PTS-STARTPTS[base]")
        base_label = "[base]"
    elif native_audio:
        filters.append(f"[0:a:0]atrim=duration={duration:.3f},asetpts=PTS-STARTPTS[base]")
        base_label = "[base]"
    if effect is not None:
        effect_index = 2 if audio is not None else 1
        filters.append(
            f"[{effect_index}:a:0]volume={effect_gain:g}dB,apad,atrim=duration={duration:.3f},"
            "asetpts=PTS-STARTPTS[effect]"
        )
        if base_label:
            filters.append("[base][effect]amix=inputs=2:duration=first:dropout_transition=0:normalize=0[audio]")
        else:
            filters.append("[effect]anull[audio]")
    elif base_label:
        filters.append("[base]anull[audio]")
    if not filters:
        # This is only reachable when a malformed legacy effect record points
        # nowhere; the earlier asset checks normally return before this point.
        return source_video, None
    args += [
        "-filter_complex", ";".join(filters),
        "-map", "0:v:0",
        "-map", "[audio]",
        "-t", f"{duration:.3f}",
        "-c:v", "copy",
        "-c:a", "aac",
        "-b:a", "192k",
        "-movflags", "+faststart",
        str(target),
    ]
    result = ffmpeg_run(args, log_path)
    if result.returncode != 0 or not target.is_file():
        raise RuntimeError(f"Audio mix failed for shot {shot.get('id', 'shot')}; inspect {log_path}")
    metadata = {
        "path": str(target.relative_to(project)).replace("\\", "/"),
        "source_audio": str(audio) if audio is not None else "",
        "source_audio_type": "qwen3_tts" if audio is not None else ("ltx_native" if native_audio else "none"),
        "sound_effect": {
            "path": str(effect.relative_to(project)).replace("\\", "/") if effect is not None and effect.is_relative_to(project) else str(effect or ""),
            "gain_db": effect_gain if effect is not None else None,
            "loop": effect_loop if effect is not None else False,
        },
        "mode": "voice_and_sound_effect" if audio is not None and effect is not None else ("sound_effect" if effect is not None else "voice"),
        "duration_seconds": round(duration, 3),
        "created_at": now_iso(),
    }
    return target.resolve(), metadata


def _transition_settings(shot: dict[str, Any]) -> tuple[str, float]:
    """Normalize a saved shot transition without letting bad JSON break export."""
    transition = str(shot.get("transition_in", "cut") or "cut").strip().lower()
    if transition not in TRANSITION_TYPES:
        transition = "cut"
    try:
        duration = float(shot.get("transition_duration", DEFAULT_TRANSITION_DURATION))
    except (TypeError, ValueError):
        duration = DEFAULT_TRANSITION_DURATION
    return transition, max(0.05, min(1.5, duration))


def apply_cut_transitions(
    project_value: str | Path,
    shots: list[dict[str, Any]],
    videos: list[Path],
    durations: list[float],
) -> tuple[list[Path], list[dict[str, Any]]]:
    """Render deterministic fade-to-black intermediates for non-cut boundaries.

    Hard cuts remain the default and keep the original stream-copy assembly.
    When a shot asks for ``fade`` on entry, the preceding shot fades out and
    the current shot fades in over the saved duration. Durations do not change,
    so subtitle and manifest timing remain aligned with the editorial table.
    """
    settings = [_transition_settings(shot) for shot in shots]
    if not any(kind != "cut" for kind, _ in settings):
        return videos, []
    project = Path(project_value).resolve()
    transition_dir = project / "edit" / "transitions"
    transition_dir.mkdir(parents=True, exist_ok=True)
    rendered: list[Path] = []
    records: list[dict[str, Any]] = []
    for index, (shot, source, duration, current) in enumerate(zip(shots, videos, durations, settings)):
        duration = max(0.1, float(duration or 0.1))
        transition, transition_duration = current
        next_transition = settings[index + 1][0] if index + 1 < len(settings) else "cut"
        fade_in = transition != "cut"
        fade_out = next_transition != "cut" and index + 1 < len(settings)
        fade_duration = min(transition_duration, duration / 2.0)
        video_filters = []
        audio_filters = []
        if fade_in:
            video_filters.append(f"fade=t=in:st=0:d={fade_duration:.3f}")
            audio_filters.append(f"afade=t=in:st=0:d={fade_duration:.3f}")
        if fade_out:
            start = max(0.0, duration - fade_duration)
            video_filters.append(f"fade=t=out:st={start:.3f}:d={fade_duration:.3f}")
            audio_filters.append(f"afade=t=out:st={start:.3f}:d={fade_duration:.3f}")
        try:
            media = shot.get("media", {}) if isinstance(shot.get("media", {}), dict) else {}
            has_audio = bool(media.get("has_audio")) if "has_audio" in media else bool(inspect_media(source).get("has_audio"))
        except Exception:
            has_audio = False
        target = transition_dir / f"{int(shot.get('order', index + 1)):04d}-{slugify(shot.get('id', f'shot-{index + 1}'))}.mp4"
        target.unlink(missing_ok=True)
        log_path = transition_dir / f"{target.stem}.log"
        args = ["-y", "-i", str(source)]
        if not has_audio:
            args += ["-f", "lavfi", "-i", "anullsrc=channel_layout=stereo:sample_rate=48000"]
        if video_filters:
            args += ["-vf", ",".join(video_filters)]
        if has_audio and audio_filters:
            args += ["-af", ",".join(audio_filters)]
        args += ["-map", "0:v:0", "-map", "0:a:0" if has_audio else "1:a:0", "-t", f"{duration:.3f}",
                 "-c:v", "libx264", "-preset", "fast", "-crf", "18", "-pix_fmt", "yuv420p",
                 "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart", str(target)]
        result = ffmpeg_run(args, log_path)
        if result.returncode != 0 or not target.is_file():
            raise RuntimeError(f"Transition render failed for shot {shot.get('id', 'shot')}; inspect {log_path}")
        rendered.append(target.resolve())
        records.append({
            "shot_id": shot.get("id", ""),
            "transition_in": transition,
            "duration_seconds": round(fade_duration, 3) if transition != "cut" else 0.0,
            "path": str(target.relative_to(project)).replace("\\", "/"),
        })
    return rendered, records


def _sha256_file(path: Path) -> str:
    """Return a streaming SHA-256 for a handoff artifact."""
    digest = hashlib.sha256()
    with path.open('rb') as handle:
        for block in iter(lambda: handle.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def _manifest_path(project: Path, value: str | Path) -> str:
    path = Path(value).resolve()
    try:
        return str(path.relative_to(project)).replace('\\', '/')
    except ValueError:
        return str(path)


def write_edit_decision_list(
    project_value: str | Path,
    shots: list[dict[str, Any]],
    videos: list[Path],
    durations: list[float],
    transition_records: list[dict[str, Any]] | None = None,
) -> Path:
    """Write a portable CSV edit list for NLE handoff and episode review."""
    project = Path(project_value).resolve()
    target = project / 'exports' / 'edit-decision-list.csv'
    target.parent.mkdir(parents=True, exist_ok=True)
    transition_map = {
        str(item.get('shot_id', '')): item
        for item in (transition_records or []) if isinstance(item, dict)
    }
    fields = [
        'order', 'shot_id', 'scene', 'shot_type', 'source_video', 'assembled_video',
        'timeline_start_seconds', 'timeline_end_seconds', 'duration_seconds',
        'transition_in', 'transition_duration_seconds', 'dialogue', 'speaker',
        'seed', 'review_rating', 'review_notes',
    ]
    cursor = 0.0
    with target.open('w', newline='', encoding='utf-8-sig') as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        for shot, video, duration in zip(shots, videos, durations):
            duration = round(float(duration or 0.0), 3)
            shot_id = str(shot.get('id', '') or '')
            transition = transition_map.get(shot_id, {})
            source = Path(str(shot.get('output_path', '') or ''))
            if not source.is_absolute():
                source = project / source
            writer.writerow({
                'order': shot.get('order', 0),
                'shot_id': shot_id,
                'scene': shot.get('scene', ''),
                'shot_type': shot.get('shot_type', ''),
                'source_video': _manifest_path(project, source),
                'assembled_video': _manifest_path(project, video),
                'timeline_start_seconds': round(cursor, 3),
                'timeline_end_seconds': round(cursor + duration, 3),
                'duration_seconds': duration,
                'transition_in': shot.get('transition_in', 'cut'),
                'transition_duration_seconds': transition.get('duration_seconds', 0.0),
                'dialogue': shot.get('dialogue', ''),
                'speaker': shot.get('speaker', ''),
                'seed': shot.get('seed', ''),
                'review_rating': shot.get('review_rating', 'Unrated'),
                'review_notes': shot.get('review_notes', ''),
            })
            cursor += duration
    return target


def write_delivery_manifest(
    project_value: str | Path,
    episode: dict[str, Any],
    shots: list[dict[str, Any]],
    videos: list[Path],
    draft: Path,
    final: Path,
    export_record: dict[str, Any],
) -> Path:
    """Write a reproducible editorial handoff manifest beside the delivery file."""
    project = Path(project_value).resolve()
    cursor = 0.0
    shot_rows = []
    fps = float(episode.get('workflow', {}).get('fps', 24) or 24)
    for shot, video in zip(shots, videos):
        duration = round(shot_duration_seconds(shot, fps), 3)
        source = Path(str(shot.get('output_path', '') or ''))
        if not source.is_absolute():
            source = project / source
        preset_record: dict[str, Any] = {}
        preset_value = str(shot.get('preset_path', '') or '').strip()
        preset_path = Path(preset_value) if preset_value else None
        if preset_path is not None:
            if not preset_path.is_absolute():
                preset_path = project / preset_path
            try:
                candidate = json.loads(preset_path.read_text(encoding='utf-8'))
                if isinstance(candidate, dict):
                    preset_record = candidate
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                preset_record = {}
        storyboard_record = shot.get('storyboard', {}) if isinstance(shot.get('storyboard', {}), dict) else {}
        storyboard_manifest = dict(storyboard_record)
        for path_key in ('path', 'source_reference', 'staged_reference'):
            value = str(storyboard_manifest.get(path_key, '') or '').strip()
            if value:
                storyboard_manifest[path_key] = _manifest_path(project, value)
        source_assets = preset_record.get('source_assets', [])
        if not isinstance(source_assets, list):
            source_assets = []
        normalized_assets = []
        for asset in source_assets:
            if not isinstance(asset, dict):
                continue
            item = dict(asset)
            asset_path = str(item.get('path', '') or '').strip()
            if asset_path:
                item['path'] = _manifest_path(project, asset_path)
            normalized_assets.append(item)
        row = {
            'order': shot.get('order', 0),
            'id': shot.get('id', ''),
            'scene': shot.get('scene', ''),
            'shot_type': shot.get('shot_type', ''),
            'timeline_start_seconds': round(cursor, 3),
            'timeline_end_seconds': round(cursor + duration, 3),
            'duration_seconds': duration,
            'source_video': _manifest_path(project, source),
            'assembled_video': _manifest_path(project, video),
            'source_video_sha256': _sha256_file(source) if source.is_file() else '',
            'seed': shot.get('seed'),
            'prompt': shot.get('prompt', ''),
            'dialogue': shot.get('dialogue', ''),
            'speaker': shot.get('speaker', ''),
            'character_ids': list(shot.get('character_ids', []) or []),
            'location_asset_id': shot.get('location_asset_id', ''),
            'prop_asset_ids': list(shot.get('prop_asset_ids', []) or []),
            'reference_image': shot.get('reference_image', ''),
            'reference_images': list(shot.get('reference_images', []) or []),
            'preset_path': shot.get('preset_path', ''),
            'source_signature': shot.get('source_signature', ''),
            'rendered_signature': shot.get('rendered_signature', ''),
            'source_assets': normalized_assets,
            'render_settings': {
                'model_type': preset_record.get('model_type', episode.get('workflow', {}).get('model_type', '')),
                'resolution': preset_record.get('resolution', episode.get('workflow', {}).get('resolution', '')),
                'fps': preset_record.get('force_fps', episode.get('workflow', {}).get('fps', '')),
                'steps': preset_record.get('num_inference_steps', episode.get('workflow', {}).get('steps', '')),
                'profile': preset_record.get('override_profile', episode.get('workflow', {}).get('profile', '')),
            },
            'orchestration_job_id': shot.get('orchestration_job_id', ''),
            'storyboard': storyboard_manifest,
            'audio_path': shot.get('audio_path', ''),
            'audio_source': shot.get('audio_source', ''),
            'audio_metadata': shot.get('audio_metadata', {}),
            'voice_id': shot.get('voice_id', ''),
            'speaker_id': shot.get('speaker_id', ''),
            'sound_effect': shot.get('sound_effect', {}),
            'transition_in': shot.get('transition_in', 'cut'),
            'transition_duration': shot.get('transition_duration', DEFAULT_TRANSITION_DURATION),
            'audio_mix': shot.get('audio_mix', {}),
            'review_rating': shot.get('review_rating', 'Unrated'),
            'review_notes': shot.get('review_notes', ''),
            'visual_review': {
                'model': (shot.get('visual_review') or {}).get('model', ''),
                'score': ((shot.get('visual_review') or {}).get('review') or {}).get('score', ''),
                'frame_path': (shot.get('visual_review') or {}).get('frame_path', ''),
                'job_id': (shot.get('visual_review') or {}).get('job_id', ''),
            } if isinstance(shot.get('visual_review'), dict) else {},
            'media': shot.get('media', {}),
        }
        shot_rows.append(row)
        cursor += duration
    final_hash = _sha256_file(final) if final.is_file() else ''
    manifest = {
        'schema_version': 1,
        'kind': 'drama_studio_delivery_manifest',
        'created_at': now_iso(),
        'episode': episode.get('metadata', {}),
        'workflow': episode.get('workflow', {}),
        'visual_bible': episode.get('visual_bible', {}),
        'continuity_assets': episode.get('continuity_assets', {}),
        'delivery': dict(export_record),
        'draft_video': {'path': _manifest_path(project, draft), 'sha256': _sha256_file(draft) if draft.is_file() else ''},
        'final_video': {'path': _manifest_path(project, final), 'sha256': final_hash},
        'subtitles': episode.get('subtitles', {}),
        'audio': episode.get('audio', {}),
        'shots': shot_rows,
    }
    target = project / 'exports' / 'delivery-manifest.json'
    atomic_write_json(target, manifest)
    return target


def assemble_episode(
    project_value: str | Path,
    export_profile: str = "Master · source resolution",
    subtitle_mode: str = "Attach subtitle track",
) -> tuple[Path, dict[str, Any]]:
    project, episode = load_episode(project_value)
    if export_profile not in EXPORT_PROFILES:
        raise ValueError("Choose a supported export profile.")
    if subtitle_mode not in EXPORT_SUBTITLE_MODES:
        raise ValueError("Choose a supported subtitle mode.")
    profile = EXPORT_PROFILES[export_profile]
    shots = sorted((shot for shot in episode.get("shots", []) if shot.get("include_in_cut", True)), key=lambda item: item.get("order", 0))
    if not shots:
        raise ValueError("Include at least one shot in the episode cut before assembling")
    videos: list[Path] = []
    cut_durations: list[float] = []
    for shot in shots:
        output = Path(shot.get("output_path", ""))
        if not output.is_absolute():
            output = project / output
        if not output.is_file():
            raise FileNotFoundError(f"Shot {shot['id']} has no rendered video: {output}")
        duration = shot_duration_seconds(shot, episode["workflow"].get("fps", 24))
        mixed_video, mix_metadata = mux_external_audio(project, shot, output, duration)
        if mix_metadata:
            shot["audio_mix"] = mix_metadata
        videos.append(mixed_video)
        cut_durations.append(duration)
    videos, transition_records = apply_cut_transitions(project, shots, videos, cut_durations)
    episode.setdefault('exports', {})['transitions'] = transition_records
    save_episode(project, episode)
    concat_path = project / "edit" / "concat.txt"
    concat_path.parent.mkdir(parents=True, exist_ok=True)
    concat_path.write_text("\n".join(f"file '{str(video).replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'" for video in videos) + "\n", encoding="utf-8")
    draft = project / "edit" / f"{slugify(episode['metadata']['title'])}-draft.mp4"
    log_path = project / "edit" / "assemble.log"
    result = ffmpeg_run(["-y", "-f", "concat", "-safe", "0", "-i", str(concat_path), "-c", "copy", "-movflags", "+faststart", str(draft)], log_path)
    if result.returncode != 0:
        result = ffmpeg_run(["-y", "-f", "concat", "-safe", "0", "-i", str(concat_path), "-c:v", "libx264", "-preset", "fast", "-crf", "18", "-c:a", "aac", "-b:a", "192k", str(draft)], log_path)
    if result.returncode != 0 or not draft.is_file():
        raise RuntimeError(f"FFmpeg assembly failed; inspect {log_path}")
    final = project / "edit" / f"{slugify(episode['metadata']['title'])}-{profile['slug']}.mp4"
    subtitle_path = project / episode.get("subtitles", {}).get("path", "subtitles/episode.srt")
    attach_subtitles = subtitle_mode == "Attach subtitle track" and subtitle_path.is_file() and subtitle_path.stat().st_size
    burn_subtitles = subtitle_mode == "Burn in subtitles"
    if burn_subtitles and (not subtitle_path.is_file() or not subtitle_path.stat().st_size):
        raise FileNotFoundError(f"Episode subtitles are required for burn-in export: {subtitle_path}")
    video_filters: list[str] = []
    if profile["width"] and profile["height"]:
        if profile["width"] == 1080 and profile["height"] == 1920:
            video_filters.append(f"scale={profile['width']}:{profile['height']}:force_original_aspect_ratio=increase,crop={profile['width']}:{profile['height']}")
        else:
            video_filters.append(f"scale={profile['width']}:{profile['height']}:force_original_aspect_ratio=decrease,pad={profile['width']}:{profile['height']}:(ow-iw)/2:(oh-ih)/2:color=black")
    if burn_subtitles:
        # The subtitles filter treats ':' and '\\' as separators on Windows.
        subtitle_filter_path = str(subtitle_path.resolve()).replace('\\', '/').replace(':', '\\:').replace("'", "\\'")
        video_filters.append(f"subtitles=filename='{subtitle_filter_path}'")
    video_filter = ["-vf", ",".join(video_filters)] if video_filters else []
    audio_config = episode.get("audio", {}) if isinstance(episode.get("audio", {}), dict) else {}
    audio_bed_value = str(audio_config.get("bed_path", "") or "").strip()
    audio_bed = Path(audio_bed_value) if audio_bed_value else None
    if audio_bed is not None and not audio_bed.is_absolute():
        audio_bed = project / audio_bed
    bed_gain = -18.0
    if audio_bed is not None:
        if not audio_bed.is_file():
            raise FileNotFoundError(f"Episode audio bed is missing: {audio_bed}")
        try:
            bed_gain = max(-60.0, min(6.0, float(audio_config.get("bed_gain_db", -18.0))))
        except (TypeError, ValueError):
            bed_gain = -18.0
    final_args = ["-y", "-i", str(draft)]
    if audio_bed is not None:
        if bool(audio_config.get("bed_loop", True)):
            final_args += ["-stream_loop", "-1"]
        final_args += ["-i", str(audio_bed)]
    if attach_subtitles:
        final_args += ["-i", str(subtitle_path)]
    if audio_bed is not None:
        # Probe the draft so ambient-only episodes without a source audio
        # stream still receive the bed instead of failing an amix graph.
        try:
            draft_has_audio = bool(inspect_media(draft).get("has_audio"))
        except Exception:
            draft_has_audio = True
        if draft_has_audio:
            audio_filter = f"[1:a:0]volume={bed_gain:g}dB[bed];[0:a:0][bed]amix=inputs=2:duration=first:dropout_transition=2:normalize=0[aout]"
        else:
            audio_filter = f"[1:a:0]volume={bed_gain:g}dB[aout]"
        final_args += ["-filter_complex", audio_filter, "-map", "0:v:0", "-map", "[aout]"]
    else:
        final_args += ["-map", "0:v:0", "-map", "0:a?"]
    final_args += [*video_filter,
                   "-c:v", "libx264", "-preset", "medium", "-crf", "18", "-pix_fmt", "yuv420p",
                   "-c:a", "aac", "-b:a", "192k", "-movflags", "+faststart"]
    if attach_subtitles:
        subtitle_index = "2:0" if audio_bed is not None else "1:0"
        final_args += ["-map", subtitle_index, "-c:s", "mov_text", "-metadata:s:s:0", "language=eng"]
    final_args.append(str(final))
    final_result = ffmpeg_run(final_args, log_path)
    if final_result.returncode != 0 or not final.is_file():
        raise RuntimeError(f"FFmpeg delivery export failed; inspect {log_path}")
    episode.setdefault("exports", {})["draft_video"] = str(draft.relative_to(project)).replace("\\", "/")
    episode["exports"]["final_video"] = str(final.relative_to(project)).replace("\\", "/")
    episode["exports"]["profile"] = export_profile
    episode["exports"]["subtitle_mode"] = subtitle_mode
    episode["exports"]["output_size"] = f"{profile['width']}x{profile['height']}" if profile["width"] else "source"
    episode["exports"]["included_shots"] = [shot.get("id", "") for shot in shots]
    episode["exports"]["cut_duration_seconds"] = round(sum(cut_durations), 3)
    episode["exports"]["audio_bed"] = {
        "path": str(audio_bed.relative_to(project)).replace("\\", "/") if audio_bed is not None else "",
        "gain_db": bed_gain if audio_bed is not None else None,
        "loop": bool(audio_config.get("bed_loop", True)) if audio_bed is not None else False,
    }
    episode["exports"]["assembled_at"] = now_iso()
    edit_list_path = write_edit_decision_list(project, shots, videos, cut_durations, transition_records)
    episode["exports"]["edit_decision_list"] = str(edit_list_path.relative_to(project)).replace("\\", "/")
    episode["exports"]["edit_decision_list_sha256"] = _sha256_file(edit_list_path)
    manifest_path = write_delivery_manifest(project, episode, shots, videos, draft, final, episode["exports"])
    episode["exports"]["manifest_path"] = str(manifest_path.relative_to(project)).replace("\\", "/")
    episode["exports"]["manifest_sha256"] = _sha256_file(manifest_path)
    save_episode(project, episode)
    return final, episode["exports"]


def project_summary(project_value: str | Path) -> str:
    project, episode = load_episode(project_value)
    shots = sorted(episode.get("shots", []), key=lambda item: item.get("order", 0))
    plan = episode.get("story_plan", {})
    counts: dict[str, int] = {}
    for shot in shots:
        counts[shot.get("status", "draft")] = counts.get(shot.get("status", "draft"), 0) + 1
    duration = sum(float(shot.get("duration_seconds", 0.0)) for shot in shots)
    metadata = episode["metadata"]
    return (
        f"{metadata['title']} - S{int(metadata['season']):02d}E{int(metadata['episode']):02d}\n"
        f"{metadata.get('logline', '')}\n"
        f"Story plan: {plan.get('status', 'not_started')} ({len(plan.get('beats', []))} beats)\n"
        f"Shots: {len(shots)} | queued duration: {duration / 60:.2f} minutes | target: {metadata.get('target_minutes', 60):g} minutes\n"
        f"Statuses: {', '.join(f'{key}={value}' for key, value in sorted(counts.items())) or 'empty'}\n"
        f"Project: {project}"
    )


def ui_projects() -> list[str]:
    EPISODES_ROOT.mkdir(parents=True, exist_ok=True)
    return [str(path) for path in sorted(EPISODES_ROOT.iterdir()) if (path / "episode.json").is_file()]


def ui_create_project(title: str, logline: str, season: float, episode_number: float, target_minutes: float) -> tuple[str, str, Any]:
    import gradio as gr
    try:
        project = new_project(title, logline, int(season), int(episode_number), target_minutes)
        return str(project), project_summary(project), gr.Dropdown(choices=ui_projects(), value=str(project))
    except Exception as exc:
        return f"Error: {exc}", str(exc), gr.Dropdown(choices=ui_projects())


def ui_add_character(project: str, character_id: str, name: str, description: str, reference: str, voice: str, voice_description: str) -> tuple[str, str]:
    try:
        path = add_character(project, character_id, name, description, reference, voice, voice_description)
        return project_summary(path), "Character saved."
    except Exception as exc:
        return project, f"Error: {exc}"


def ui_create_plan(project: str, premise: str, target_minutes: float) -> tuple[str, str, str]:
    try:
        path, plan = create_story_plan(project, premise, target_minutes)
        return project_summary(path), story_plan_markdown(load_episode(path)[1]), f"Created {len(plan['beats'])}-beat story plan. Edit story_plan.md before drafting shots."
    except Exception as exc:
        return project, "", f"Error: {exc}"


def ui_draft_shots(project: str) -> tuple[str, str, str]:
    try:
        path, created = draft_shots_from_plan(project)
        return project_summary(path), story_plan_markdown(load_episode(path)[1]), f"Created {created} draft shots and prepared their Wan2GP presets."
    except Exception as exc:
        return project, "", f"Error: {exc}"


def ui_add_shot(project: str, shot_id: str, scene: str, shot_type: str, prompt: str, duration: float, dialogue: str, reference: str, characters: str, voice: str, seed: float, notes: str) -> tuple[str, str]:
    try:
        ids = [slugify(item).replace("-", "_") for item in characters.split(",") if item.strip()]
        path = add_shot(project, shot_id, scene, shot_type, prompt, duration, dialogue, reference, ids, voice, int(seed), notes)
        return project_summary(path), "Shot added."
    except Exception as exc:
        return project, f"Error: {exc}"


def ui_load(project: str) -> tuple[str, str]:
    try:
        return project_summary(project), json.dumps(load_episode(project)[1], indent=2, ensure_ascii=False)
    except Exception as exc:
        return f"Error: {exc}", ""


def ui_prepare(project: str) -> tuple[str, str]:
    try:
        path, presets = prepare_presets(project)
        return project_summary(path), "Prepared:\n" + "\n".join(str(p) for p in presets)
    except Exception as exc:
        return project, f"Error: {exc}"


def ui_render(project: str, shot_id: str) -> tuple[str, str]:
    try:
        path, shot = render_shot(project, shot_id.strip() or None)
        return project_summary(path), f"Rendered {shot['id']}: {shot['output_path']} ({shot.get('render_seconds', '?')}s)"
    except Exception as exc:
        return project, f"Error: {exc}"


def ui_srt(project: str) -> tuple[str, str]:
    try:
        path = write_srt(project)
        return project_summary(project), f"Subtitle file: {path}"
    except Exception as exc:
        return project, f"Error: {exc}"


def ui_assemble(project: str) -> tuple[str, str]:
    try:
        path, exports = assemble_episode(project)
        return project_summary(project), f"Assembled: {path}\n{json.dumps(exports, indent=2)}"
    except Exception as exc:
        return project, f"Error: {exc}"


def launch_ui() -> None:
    try:
        import gradio as gr
    except ImportError as exc:
        raise SystemExit(f"Gradio is required in the Wan2GP environment: {exc}") from exc

    with gr.Blocks(title="LTX Drama Studio") as app:
        gr.Markdown("# LTX Drama Studio\nPlan a long episode as short, reproducible LTX-2.5 shots. LTX-2.5 generates the scene audio and spoken voice from each shot prompt. The app keeps your creative record local in plain JSON.")
        project = gr.Textbox(label="Episode project folder", placeholder=r"C:\Users\tayle\Documents\Codex\LTX-Drama\episodes\season-01-episode-01-pilot")
        summary = gr.Textbox(label="Episode status", lines=4)
        with gr.Row():
            load_button = gr.Button("Load episode")
            refresh_button = gr.Button("Refresh project list")
            projects = gr.Dropdown(label="Existing episodes", choices=ui_projects(), allow_custom_value=True)
        project_json = gr.Code(label="Saved episode record", language="json", lines=12)

        with gr.Tab("Create episode"):
            title = gr.Textbox(label="Episode title", value="The Letter")
            logline = gr.Textbox(label="Logline", value="Two adults confront a letter that neither claims to have sent.")
            with gr.Row():
                season = gr.Number(label="Season", value=1, precision=0)
                episode_number = gr.Number(label="Episode", value=1, precision=0)
                target_minutes = gr.Number(label="Target minutes", value=60)
            create_button = gr.Button("Create episode project", variant="primary")

        with gr.Tab("Story plan"):
            gr.Markdown("Start with the episode premise, review the twelve-beat scaffold, then create placeholder establishing, dialogue, and reaction shots. The scaffold is planning material; revise the beat summaries before rendering.")
            plan_premise = gr.Textbox(label="Episode premise", value="Two adults confront a letter that neither claims to have sent.", lines=3)
            plan_target = gr.Number(label="Target episode minutes", value=60)
            with gr.Row():
                plan_button = gr.Button("Create 12-beat story plan", variant="primary")
                draft_shots_button = gr.Button("Create draft shots from beats")
            plan_preview = gr.Textbox(label="Story plan preview", lines=24)

        with gr.Tab("Characters"):
            with gr.Row():
                character_id = gr.Textbox(label="Character id", value="mara")
                character_name = gr.Textbox(label="Display name", value="Mara")
                character_voice = gr.Textbox(label="LTX voice continuity label", placeholder="voice-mara")
            character_description = gr.Textbox(label="Appearance and performance notes", value="Early-thirties woman, brown hair loosely tied back, dark green sweater, restrained worry.", lines=3)
            character_voice_description = gr.Textbox(label="LTX voice direction", placeholder="Low, calm American voice; slightly breathless when worried.", lines=2)
            character_reference = gr.Textbox(label="Reference image path", placeholder="references/mara.png")
            character_button = gr.Button("Save character")

        with gr.Tab("Shot queue"):
            with gr.Row():
                shot_id = gr.Textbox(label="Shot id", value="shot-001")
                scene = gr.Textbox(label="Scene", value="Kitchen confrontation")
                shot_type = gr.Dropdown(label="Shot type", choices=["establishing", "dialogue", "reaction", "insert", "transition"], value="dialogue")
            prompt = gr.Textbox(label="Visual and audio prompt", lines=6, value="Locked medium close-up in a modest kitchen at dusk. Mara looks across the table and speaks with restrained emotion.")
            with gr.Row():
                duration = gr.Number(label="Duration seconds", value=5)
                dialogue = gr.Textbox(label="Exact dialogue", value="I never sent that letter.")
                seed = gr.Number(label="Seed", value=42102, precision=0)
            with gr.Row():
                reference = gr.Textbox(label="Reference image path", placeholder="references/mara.png")
                characters = gr.Textbox(label="Character ids", value="mara")
                voice = gr.Textbox(label="LTX voice continuity label", placeholder="voice-mara")
            notes = gr.Textbox(label="Continuity notes", lines=2)
            shot_button = gr.Button("Add shot to queue", variant="primary")

        with gr.Tab("Render and export"):
            gr.Markdown("Stop the Wan2GP browser server before queue rendering so the two processes do not compete for GPU memory. The queue renders one shot at a time.")
            prepare_button = gr.Button("Prepare Wan2GP presets")
            render_shot_id = gr.Textbox(label="Shot id to render (blank = next ready shot)")
            render_button = gr.Button("Render next shot", variant="primary")
            srt_button = gr.Button("Write SRT subtitles")
            assemble_button = gr.Button("Assemble completed shots", variant="primary")
            result = gr.Textbox(label="Workflow result", lines=8)

        load_button.click(ui_load, inputs=project, outputs=[summary, project_json])
        refresh_button.click(lambda: gr.Dropdown(choices=ui_projects()), outputs=projects)
        projects.change(lambda value: value, inputs=projects, outputs=project)
        create_button.click(ui_create_project, inputs=[title, logline, season, episode_number, target_minutes], outputs=[project, summary, projects])
        plan_button.click(ui_create_plan, inputs=[project, plan_premise, plan_target], outputs=[summary, plan_preview, result])
        draft_shots_button.click(ui_draft_shots, inputs=project, outputs=[summary, plan_preview, result])
        character_button.click(ui_add_character, inputs=[project, character_id, character_name, character_description, character_reference, character_voice, character_voice_description], outputs=[summary, result])
        shot_button.click(ui_add_shot, inputs=[project, shot_id, scene, shot_type, prompt, duration, dialogue, reference, characters, voice, seed, notes], outputs=[summary, result])
        prepare_button.click(ui_prepare, inputs=project, outputs=[summary, result])
        render_button.click(ui_render, inputs=[project, render_shot_id], outputs=[summary, result])
        srt_button.click(ui_srt, inputs=project, outputs=[summary, result])
        assemble_button.click(ui_assemble, inputs=project, outputs=[summary, result])

    app.launch(server_name="127.0.0.1", server_port=7861, inbrowser=True, show_error=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Local LTX-2.5 episode planner and render queue")
    parser.add_argument("--ui", action="store_true", help="Launch the local browser interface")
    parser.add_argument("--project", default="", help="Episode folder, absolute or relative to episodes/")
    parser.add_argument("--new-project", action="store_true")
    parser.add_argument("--title", default="The Letter")
    parser.add_argument("--logline", default="")
    parser.add_argument("--season", type=int, default=1)
    parser.add_argument("--episode", type=int, default=1)
    parser.add_argument("--target-minutes", type=float, default=60.0)
    parser.add_argument("--create-plan", action="store_true", help="Create the editable twelve-beat story scaffold")
    parser.add_argument("--draft-shots", action="store_true", help="Create placeholder shots and presets from the story plan")
    parser.add_argument("--prepare", action="store_true")
    parser.add_argument("--render-next", action="store_true")
    parser.add_argument("--render-shot", default="")
    parser.add_argument("--write-srt", action="store_true")
    parser.add_argument("--assemble", action="store_true")
    args = parser.parse_args()

    if args.ui or not any((args.new_project, args.create_plan, args.draft_shots, args.prepare, args.render_next, args.render_shot, args.write_srt, args.assemble)):
        launch_ui()
        return
    if args.new_project:
        project = new_project(args.title, args.logline, args.season, args.episode, args.target_minutes, args.project or None)
        print(project_summary(project))
        return
    if not args.project:
        parser.error("--project is required for workflow actions")
    if args.create_plan:
        project, plan = create_story_plan(args.project, args.logline, args.target_minutes)
        print(project_summary(project))
        print(f"Created {len(plan['beats'])}-beat plan at {project / 'story_plan.md'}")
    if args.draft_shots:
        project, created = draft_shots_from_plan(args.project)
        print(project_summary(project))
        print(f"Created {created} draft shots")
    if args.prepare:
        project, paths = prepare_presets(args.project)
        print(project_summary(project))
        print("Prepared presets:")
        print("\n".join(str(path) for path in paths))
    if args.render_next or args.render_shot:
        project, shot = render_shot(args.project, args.render_shot or None)
        print(project_summary(project))
        print(json.dumps(shot, indent=2))
    if args.write_srt:
        print(write_srt(args.project))
    if args.assemble:
        path, exports = assemble_episode(args.project)
        print(path)
        print(json.dumps(exports, indent=2))


if __name__ == "__main__":
    main()
