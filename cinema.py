"""Personal cinema workspace. Uses the separately installed local LTX renderer."""
import os
from pathlib import Path
ROOT = Path(__file__).resolve().parent
DATA_ROOT = Path(os.environ.get('DRAMA_STUDIO_DATA_ROOT', str(ROOT))).expanduser()
os.environ.setdefault('GRADIO_ANALYTICS_ENABLED', 'False')
os.environ.setdefault('GRADIO_TEMP_DIR', str(DATA_ROOT / '.cache' / 'gradio'))
os.environ.setdefault('MPLCONFIGDIR', str(DATA_ROOT / '.cache' / 'matplotlib'))
import copy
import base64
import hashlib
import html
from io import BytesIO
import json
import math
import mimetypes
import re
import shutil
import subprocess
import threading
import time
import uuid
import urllib.error
import urllib.request
import zipfile
import gradio as gr
import drama_studio as core
from benchmark import provider_benchmark_rows, write_benchmark_report, write_provider_benchmark_report
from orchestrator import (
    DEFAULT_ORCHESTRATOR as ORCHESTRATOR,
    atomic_write_json,
    license_metadata_check,
    recovery_recommendation,
)
from comfyui_runtime import ComfyUIClient
from tts_runtime import QwenTTSRuntime
from whisper_runtime import WhisperRuntime
from model_setup import inspect_paths, model_reference
from PIL import Image, ImageDraw, ImageOps

LOCK = threading.Lock()
BATCH_CANCEL = threading.Event()
BATCH_PAUSE = threading.Event()
# Parent runs are persisted so they survive a restart. This in-memory marker
# lets the shared job bar distinguish a run that is executing in this process
# from one left active by a previous session without guessing from timestamps.
LIVE_PARENT_RUNS = set()
REPLAYABLE_ORCHESTRATION_KINDS = {
    'video_render',
    'shot_storyboard',
    'character_reference',
    'character_voice',
    'shot_dialogue_audio',
    'shot_transcription',
}
_REPLAY_THREADS = {}
_REPLAY_THREADS_LOCK = threading.Lock()
FRAMING = ['Medium close-up', 'Wide establishing shot', 'Close-up', 'Over the shoulder', 'Extreme close-up']
MOVEMENT = ['Locked camera', 'Slow push in', 'Slow pull back', 'Gentle pan', 'Tracking shot']
LIGHTING = ['Warm practical lighting', 'Soft daylight', 'Moody low key lighting', 'Cool moonlight']
LENSES = ['24mm wide', '35mm natural wide', '50mm natural', '85mm portrait', '100mm macro']
DEPTH = ['Deep focus', 'Natural depth of field', 'Shallow depth of field', 'Very shallow focus']
CAMERA_HEIGHTS = ['Eye level', 'Shoulder height', 'Low angle', 'High angle', 'Overhead']
FOCUS_MODES = ['Subject lock', 'Foreground rack focus', 'Background rack focus', 'Deep focus']
APERTURES = ['f/1.8', 'f/2.8', 'f/4', 'f/5.6', 'f/8']
SHOT_TEMPLATES = {
    'Establishing': dict(shot_type='establishing', framing='Wide establishing shot', movement='Slow pull back', lighting='Soft daylight', lens='24mm wide', depth='Deep focus'),
    'Dialogue': dict(shot_type='dialogue', framing='Medium close-up', movement='Locked camera', lighting='Warm practical lighting', lens='50mm natural', depth='Natural depth of field'),
    'Reaction': dict(shot_type='reaction', framing='Close-up', movement='Slow push in', lighting='Moody low key lighting', lens='85mm portrait', depth='Shallow depth of field'),
    'Insert': dict(shot_type='insert', framing='Extreme close-up', movement='Locked camera', lighting='Warm practical lighting', lens='100mm macro', depth='Very shallow focus'),
    'Transition': dict(shot_type='transition', framing='Wide establishing shot', movement='Gentle pan', lighting='Cool moonlight', lens='35mm natural wide', depth='Deep focus'),
}
QUEUE_COVERAGE = {
    'Scaffold · 3 shots per beat': 'scaffold',
    'Expanded · 6 shots per beat': 'expanded',
    'Target coverage · 5-second shots': 'target',
}
SHOT_FILTERS = ('All shots', 'Needs render', 'Rendered', 'Errors', 'Archived')
ALL_SCENES = 'All scenes'
TAKE_RATINGS = ('Unrated', 'Keep', 'Maybe', 'Reject')
REVIEW_ISSUE_ACTIONS = ('Accept AI issue', 'Prepare regeneration', 'Edit shot')
VARIANT_COUNTS = (2, 3, 4)
BATCH_SCOPES = ('All unfinished shots', 'Unrendered shots', 'Errors only', 'Included cut only')
DIALOGUE_AUDIO_SCOPES = ('All dialogue shots', 'Missing line audio only', 'Included cut dialogue only')
STORYBOARD_SCOPES = ('Missing storyboard stills', 'All active shots', 'Included cut only')
CONTINUITY_KINDS = ('Location', 'Prop')
VISUAL_REVIEW_FOCUSES = (
    'Continuity and performance',
    'Composition and identity',
    'Lip sync and audio cue',
)
AI_COVERAGE_SCOPES = ('Missing AI coverage',)
CAST_AI_HEADERS = ['Character', 'Result', 'Appearance', 'Voice direction']
VISUAL_REVIEW_SCOPES = ('Missing AI reviews', 'All rendered shots', 'Included rendered shots')
AI_CUT_HEADERS = ['Order', 'Shot', 'Recommendation', 'Reason', 'Current decision']
AI_DRAFT_SCOPES = ('Missing AI direction', 'All draft shots')
AI_DRAFT_HEADERS = ['Shot', 'Shot id', 'Result', 'Details']
CUT_TIMELINE_HEADERS = [
    'Order', 'Shot', 'Scene', 'Include', 'Duration (s)', 'Effective (s)',
    'Start (s)', 'End (s)', 'Dialogue', 'Audio', 'Review', 'State', 'Transition',
]


def _parent_run_key(project, run_id):
    """Return the process-local identity used for live guided runs."""
    try:
        project_key = str(Path(project).resolve())
    except (OSError, TypeError, ValueError):
        project_key = str(project or '')
    return project_key, str(run_id or '')


def _mark_parent_run_live(project, run_id):
    if run_id:
        LIVE_PARENT_RUNS.add(_parent_run_key(project, run_id))


def _parent_run_is_live(project, run_id):
    return _parent_run_key(project, run_id) in LIVE_PARENT_RUNS


def _unmark_parent_run_live(project, run_id):
    LIVE_PARENT_RUNS.discard(_parent_run_key(project, run_id))


def _local_model_reference(model_id, fallback=''):
    """Prefer the verified machine-local model path recorded by setup."""
    return model_reference(model_id, fallback)


def template_for_shot(shot):
    shot_type = str(shot.get('shot_type', 'dialogue')).strip().lower()
    return next((name for name, template in SHOT_TEMPLATES.items() if template['shot_type'] == shot_type), 'Dialogue')


def _character_ids(value):
    """Normalize the Cinema cast control while accepting legacy single ids."""
    values = value if isinstance(value, (list, tuple, set)) else ([value] if value else [])
    return [str(item).strip() for item in values if str(item).strip()]


def _continuity_plural(kind):
    return 'locations' if str(kind or '').strip().lower() in {'location', 'locations'} else 'props'


def continuity_asset_choices(value, kind='Location', current=None):
    """Return saved reusable world assets for a dropdown."""
    if not value:
        return gr.Dropdown(choices=[], value=None)
    _, episode = load(value)
    plural = _continuity_plural(kind)
    records = episode.get('continuity_assets', {}).get(plural, {})
    records = records if isinstance(records, dict) else {}
    options = [(str(record.get('name', key)), key) for key, record in sorted(records.items(), key=lambda item: str(item[1].get('name', item[0])).casefold()) if isinstance(record, dict)]
    selected = current if current in {key for _, key in options} else (options[0][1] if options else None)
    return gr.Dropdown(choices=options, value=selected)


def continuity_asset_rows(value):
    if not value:
        return [], 'Choose an episode to manage reusable locations and props.'
    _, episode = load(value)
    rows = []
    library = episode.get('continuity_assets', {}) if isinstance(episode.get('continuity_assets', {}), dict) else {}
    for plural, label in (('locations', 'Location'), ('props', 'Prop')):
        records = library.get(plural, {}) if isinstance(library.get(plural, {}), dict) else {}
        for key, record in sorted(records.items(), key=lambda item: str(item[1].get('name', item[0])).casefold()):
            if not isinstance(record, dict):
                continue
            rows.append([label, key, record.get('name', key), record.get('description', ''), len(record.get('reference_images', []) or []), record.get('updated_at', '')])
    return rows, f'{len(rows)} reusable continuity asset(s) saved.' if rows else 'No locations or props saved yet.'


def _copy_continuity_references(project, uploaded, kind):
    values = uploaded if isinstance(uploaded, (list, tuple)) else [uploaded]
    target_dir = project / 'references' / 'continuity' / _continuity_plural(kind)
    target_dir.mkdir(parents=True, exist_ok=True)
    copied = []
    for item in values:
        candidate = item.get('path') if isinstance(item, dict) else item
        if not candidate:
            continue
        source = Path(str(candidate))
        if source.suffix.lower() not in {'.png', '.jpg', '.jpeg', '.webp'}:
            raise ValueError('Use PNG, JPG, or WebP continuity references.')
        target = target_dir / (uuid.uuid4().hex + source.suffix.lower())
        shutil.copy2(source, target)
        copied.append(str(target.resolve()))
    return copied


def load_continuity_asset(value, kind='Location', selected=None):
    if not value or not selected:
        return '', '', '', None, 'Create or select a continuity asset.'
    _, episode = load(value)
    record = episode.get('continuity_assets', {}).get(_continuity_plural(kind), {}).get(str(selected), {})
    if not isinstance(record, dict):
        return '', '', '', None, 'That continuity asset no longer exists. Refresh the library.'
    refs = [str(item) for item in record.get('reference_images', []) or [] if Path(str(item)).is_file()]
    return record.get('name', ''), record.get('description', ''), record.get('continuity_notes', ''), refs, f'{kind} loaded · {record.get("name", selected)}.'


def save_continuity_asset(value, kind, selected, name, description, continuity_notes, uploaded=None):
    if not value:
        raise ValueError('Choose an episode before saving a continuity asset.')
    if not str(name or '').strip():
        raise ValueError('Enter a name for the continuity asset.')
    project, episode = load(value)
    key = core.slugify(selected or name).replace('-', '_')
    refs = _copy_continuity_references(project, uploaded, kind) if uploaded else []
    core.add_continuity_asset(project, kind, key, name, description, continuity_notes, refs)
    rows, table_status = continuity_asset_rows(project)
    choices = continuity_asset_choices(project, kind, key)
    _, _, _, gallery, _ = load_continuity_asset(project, kind, key)
    return f'Saved {kind.lower()} · {name.strip()}. {table_status}', choices, name, description, continuity_notes, gallery, rows


def apply_continuity_assets(value, selected, location_asset_id='', prop_asset_ids=None):
    if not value or not selected:
        raise ValueError('Select a saved shot before applying continuity assets.')
    project, episode = load(value)
    library = episode.get('continuity_assets', {}) if isinstance(episode.get('continuity_assets', {}), dict) else {}
    location_id = str(location_asset_id or '').strip()
    if location_id and location_id not in (library.get('locations', {}) or {}):
        raise ValueError('Choose a saved location asset.')
    props = prop_asset_ids if isinstance(prop_asset_ids, (list, tuple)) else ([prop_asset_ids] if prop_asset_ids else [])
    props = [str(item).strip() for item in props if str(item).strip()]
    missing = [item for item in props if item not in (library.get('props', {}) or {})]
    if missing:
        raise ValueError(f'Choose saved prop assets: {", ".join(missing)}')
    shot = next((item for item in episode.get('shots', []) if item.get('id') == selected), None)
    if not shot:
        raise ValueError('That shot no longer exists. Refresh the studio.')
    if shot.get('output_path'):
        snapshot = copy.deepcopy({k: v for k, v in shot.items() if k != 'takes'})
        shot.setdefault('takes', []).append(snapshot)
    shot['location_asset_id'] = location_id
    shot['prop_asset_ids'] = props
    shot['status'] = 'draft'
    shot['output_path'] = ''
    shot['preset_path'] = ''
    shot['storyboard_path'] = ''
    shot['storyboard'] = {}
    core.build_preset(project, episode, shot)
    core.save_episode(project, episode)
    names = []
    if location_id:
        names.append((library.get('locations', {}).get(location_id) or {}).get('name', location_id))
    names.extend((library.get('props', {}).get(item) or {}).get('name', item) for item in props)
    return f'Applied continuity assets to {selected}: {", ".join(names) if names else "none"}. Generate a new take to use the updated direction.'


def continuity_asset_state(value, selected):
    if not value or not selected:
        return gr.Dropdown(choices=[], value=None), gr.Dropdown(choices=[], value=[]), 'Select a shot to assign continuity assets.'
    _, episode = load(value)
    location_value = str(next((shot.get('location_asset_id', '') for shot in episode.get('shots', []) if shot.get('id') == selected), '') or '')
    prop_value = next((shot.get('prop_asset_ids', []) for shot in episode.get('shots', []) if shot.get('id') == selected), [])
    location = continuity_asset_choices(value, 'Location', location_value)
    props = continuity_asset_choices(value, 'Prop', None)
    valid_props = [item for item in (prop_value if isinstance(prop_value, list) else []) if item in [choice[1] for choice in props.choices]]
    props = gr.Dropdown(choices=props.choices, value=valid_props, multiselect=True)
    return location, props, 'Continuity assets loaded for the selected shot.'


def scene_continuity_choices(value, current=None):
    if not value:
        return gr.Dropdown(choices=[], value=None)
    _, episode = load(value)
    scenes = []
    for shot in sorted(episode.get('shots', []), key=lambda item: item.get('order', 0)):
        scene = str(shot.get('scene', '') or 'Untitled scene').strip() or 'Untitled scene'
        if scene not in scenes:
            scenes.append(scene)
    options = [(f'{index:02d} · {scene}', scene) for index, scene in enumerate(scenes, start=1)]
    selected = current if current in {item[1] for item in options} else (options[0][1] if options else None)
    return gr.Dropdown(choices=options, value=selected)


def scene_continuity_state(value, scene):
    if not value or not scene:
        return gr.Dropdown(choices=[], value=None), gr.Dropdown(choices=[], value=[], multiselect=True), 'Choose a scene to load its continuity package.'
    _, episode = load(value)
    shots = [shot for shot in episode.get('shots', []) if str(shot.get('scene', '') or 'Untitled scene').strip() == str(scene).strip()]
    location_ids = {str(shot.get('location_asset_id', '') or '').strip() for shot in shots}
    location_ids.discard('')
    prop_sets = [set(shot.get('prop_asset_ids', []) or []) for shot in shots]
    shared_props = set.intersection(*prop_sets) if prop_sets else set()
    location = continuity_asset_choices(value, 'Location', next(iter(location_ids)) if len(location_ids) == 1 else None)
    props = continuity_asset_choices(value, 'Prop', None)
    valid_props = [item for item in shared_props if item in [choice[1] for choice in props.choices]]
    props = gr.Dropdown(choices=props.choices, value=sorted(valid_props), multiselect=True)
    detail = f'{len(shots)} shot(s) in scene · ' + ('mixed or unassigned location' if len(location_ids) != 1 else 'location loaded')
    if len(prop_sets) > 1 and any(item != prop_sets[0] for item in prop_sets[1:]):
        detail += ' · prop assignments vary by shot'
    return location, props, detail


def scene_continuity_rows(value):
    if not value:
        return [], 'Choose an episode to review scene continuity.'
    _, episode = load(value)
    library = episode.get('continuity_assets', {}) if isinstance(episode.get('continuity_assets', {}), dict) else {}
    locations = library.get('locations', {}) if isinstance(library.get('locations', {}), dict) else {}
    props = library.get('props', {}) if isinstance(library.get('props', {}), dict) else {}
    groups = {}
    for shot in sorted(episode.get('shots', []), key=lambda item: item.get('order', 0)):
        scene = str(shot.get('scene', '') or 'Untitled scene').strip() or 'Untitled scene'
        groups.setdefault(scene, []).append(shot)
    rows = []
    for scene, shots in groups.items():
        location_ids = {str(shot.get('location_asset_id', '') or '').strip() for shot in shots}
        location_ids.discard('')
        prop_ids = set()
        for shot in shots:
            prop_ids.update(str(item).strip() for item in (shot.get('prop_asset_ids', []) or []) if str(item).strip())
        location_label = next(iter(location_ids), '') if len(location_ids) == 1 else ('Mixed' if len(location_ids) > 1 else 'Unassigned')
        if location_label in locations:
            location_label = locations[location_label].get('name', location_label)
        prop_labels = ', '.join(str(props.get(item, {}).get('name', item)) for item in sorted(prop_ids)) or 'Unassigned'
        state = 'Ready' if len(location_ids) == 1 else ('Mixed' if location_ids else 'Needs location')
        rows.append([scene, len(shots), sum(bool(item.get('include_in_cut', True)) for item in shots), location_label, prop_labels, state])
    ready = sum(row[-1] == 'Ready' for row in rows)
    return rows, f'{ready}/{len(rows)} scene(s) have one reusable location assignment.' if rows else 'No scenes are available yet.'


def apply_scene_continuity_assets(value, scene, location_asset_id='', prop_asset_ids=None):
    if not value or not scene:
        raise ValueError('Choose a scene before applying continuity assets.')
    project, episode = load(value)
    library = episode.get('continuity_assets', {}) if isinstance(episode.get('continuity_assets', {}), dict) else {}
    location_id = str(location_asset_id or '').strip()
    if location_id and location_id not in (library.get('locations', {}) or {}):
        raise ValueError('Choose a saved location asset.')
    props = prop_asset_ids if isinstance(prop_asset_ids, (list, tuple)) else ([prop_asset_ids] if prop_asset_ids else [])
    props = [str(item).strip() for item in props if str(item).strip()]
    missing = [item for item in props if item not in (library.get('props', {}) or {})]
    if missing:
        raise ValueError(f'Choose saved prop assets: {", ".join(missing)}')
    target_scene = str(scene).strip()
    shots = [shot for shot in episode.get('shots', []) if str(shot.get('scene', '') or 'Untitled scene').strip() == target_scene]
    if not shots:
        raise ValueError('No shots match that scene. Refresh the scene list.')
    for shot in shots:
        if shot.get('output_path'):
            snapshot = copy.deepcopy({k: v for k, v in shot.items() if k != 'takes'})
            shot.setdefault('takes', []).append(snapshot)
        shot['location_asset_id'] = location_id
        shot['prop_asset_ids'] = list(props)
        shot['status'] = 'draft'
        shot['output_path'] = ''
        shot['preset_path'] = ''
        shot['storyboard_path'] = ''
        shot['storyboard'] = {}
        core.build_preset(project, episode, shot)
    core.save_episode(project, episode)
    rows, summary = scene_continuity_rows(project)
    location_name = (library.get('locations', {}).get(location_id) or {}).get('name', location_id) if location_id else 'none'
    return rows, f'Applied {location_name} and {len(props)} prop asset(s) to {len(shots)} shot(s) in {target_scene}. Renders are queued again. {summary}'


def apply_template(template):
    selected = SHOT_TEMPLATES.get(template, SHOT_TEMPLATES['Dialogue'])
    return selected['framing'], selected['movement'], selected['lighting'], selected['lens'], selected['depth']


def camera_controls_for_template(template):
    """Return repeatable physical-camera defaults for a shot template."""
    defaults = {
        'Establishing': ('Eye level', 'Deep focus', 'f/5.6'),
        'Dialogue': ('Eye level', 'Subject lock', 'f/2.8'),
        'Reaction': ('Shoulder height', 'Subject lock', 'f/1.8'),
        'Insert': ('Low angle', 'Foreground rack focus', 'f/4'),
        'Transition': ('Eye level', 'Background rack focus', 'f/5.6'),
    }
    return defaults.get(str(template or ''), defaults['Dialogue'])


def camera_physics(lens='50mm natural', framing='Medium close-up', depth='Natural depth of field',
                   camera_height='Eye level', focus_mode='Subject lock', aperture='f/2.8'):
    """Return reproducible full-frame camera estimates for the shot recipe.

    These values are a cinematography aid for prompt direction and review. They
    use a 36×24 mm full-frame sensor model and do not pretend to replace a 3D
    renderer's exact optical simulation.
    """
    match = re.search(r'(\d+(?:\.\d+)?)\s*mm', str(lens or '50mm'))
    focal_length = float(match.group(1)) if match else 50.0
    horizontal_fov = math.degrees(2.0 * math.atan(36.0 / (2.0 * focal_length)))
    vertical_fov = math.degrees(2.0 * math.atan(24.0 / (2.0 * focal_length)))
    aperture_match = re.search(r'f\s*/\s*(\d+(?:\.\d+)?)', str(aperture or 'f/2.8'))
    aperture_value = float(aperture_match.group(1)) if aperture_match else 2.8
    distances = {
        'Wide establishing shot': 8.0,
        'Medium close-up': 3.0,
        'Close-up': 1.6,
        'Over the shoulder': 2.2,
        'Extreme close-up': 0.65,
    }
    focus_window = {
        'Deep focus': 'foreground to background',
        'Natural depth of field': 'natural subject separation',
        'Shallow depth of field': 'soft background',
        'Very shallow focus': 'focused facial plane',
    }.get(str(depth or ''), 'natural subject separation')
    return {
        'sensor': 'full-frame 36×24 mm estimate',
        'focal_length_mm': round(focal_length, 2),
        'horizontal_fov_deg': round(horizontal_fov, 2),
        'vertical_fov_deg': round(vertical_fov, 2),
        'aperture_f': round(aperture_value, 2),
        'subject_distance_m': distances.get(str(framing or ''), 3.0),
        'depth_of_field': str(depth or 'Natural depth of field'),
        'camera_height': str(camera_height or 'Eye level'),
        'focus_mode': str(focus_mode or 'Subject lock'),
    }


def camera_preview_html(framing='Medium close-up', lens='50mm natural', depth='Natural depth of field',
                       camera_height='Eye level', focus_mode='Subject lock', aperture='f/2.8',
                       movement='Locked camera', lighting='Warm practical lighting'):
    """Render a lightweight viewfinder preview from the saved camera recipe."""
    physics = camera_physics(lens, framing, depth, camera_height, focus_mode, aperture)
    scales = {
        'Wide establishing shot': (92, 62),
        'Medium close-up': (132, 106),
        'Close-up': (164, 142),
        'Over the shoulder': (146, 120),
        'Extreme close-up': (202, 182),
    }
    subject_width, subject_height = scales.get(str(framing), scales['Medium close-up'])
    lighting_colors = {
        'Warm practical lighting': ('#f59e0b', '#451a03'),
        'Soft daylight': ('#bae6fd', '#0c4a6e'),
        'Moody low key lighting': ('#a78bfa', '#1e1b4b'),
        'Cool moonlight': ('#93c5fd', '#172554'),
    }
    glow, shadow = lighting_colors.get(str(lighting), ('#fbbf24', '#1e293b'))
    safe_framing = html.escape(str(framing or 'Medium close-up'))
    safe_lens = html.escape(str(lens or '50mm natural'))
    safe_depth = html.escape(str(depth or 'Natural depth of field'))
    safe_height = html.escape(str(camera_height or 'Eye level'))
    safe_focus = html.escape(str(focus_mode or 'Subject lock'))
    safe_movement = html.escape(str(movement or 'Locked camera'))
    safe_lighting = html.escape(str(lighting or 'Warm practical lighting'))
    background_blur = '#475569' if str(depth) in {'Shallow depth of field', 'Very shallow focus'} else '#64748b'
    x = (360 - subject_width) / 2
    y = (218 - subject_height) / 2 + 10
    arrow = '→' if 'pan' in str(movement).casefold() or 'tracking' in str(movement).casefold() else ('↗' if 'push' in str(movement).casefold() else '↙' if 'pull' in str(movement).casefold() else '·')
    return (
        '<div style="background:#0f172a;border:1px solid #334155;border-radius:12px;padding:12px;color:#e2e8f0;font-family:system-ui,-apple-system,Segoe UI,sans-serif">'
        '<div style="display:flex;justify-content:space-between;gap:12px;align-items:baseline;margin-bottom:8px">'
        '<strong style="font-size:15px">Camera viewfinder</strong>'
        f'<span style="font-size:12px;color:#94a3b8">{safe_lens} · {html.escape(str(aperture))}</span></div>'
        f'<svg viewBox="0 0 360 218" role="img" aria-label="Camera preview for {safe_framing}" style="display:block;width:100%;height:auto;background:{shadow};border-radius:8px">'
        f'<rect x="0" y="0" width="360" height="218" fill="{shadow}" />'
        f'<circle cx="72" cy="54" r="42" fill="{glow}" opacity=".22" /><circle cx="302" cy="158" r="60" fill="{glow}" opacity=".10" />'
        '<g stroke="#94a3b8" stroke-opacity=".35" stroke-width="1"><line x1="120" y1="0" x2="120" y2="218"/><line x1="240" y1="0" x2="240" y2="218"/><line x1="0" y1="73" x2="360" y2="73"/><line x1="0" y1="145" x2="360" y2="145"/></g>'
        f'<rect x="{x:g}" y="{y:g}" width="{subject_width}" height="{subject_height}" rx="22" fill="#cbd5e1" opacity=".92" />'
        f'<circle cx="180" cy="{y + subject_height * .31:g}" r="{max(15, subject_width * .14):g}" fill="#0f172a" opacity=".85" />'
        f'<path d="M {x + subject_width * .23:g} {y + subject_height * .95:g} Q 180 {y + subject_height * .53:g} {x + subject_width * .77:g} {y + subject_height * .95:g}" fill="#1e293b" opacity=".9" />'
        f'<rect x="{x + 8:g}" y="{y + 8:g}" width="{max(10, subject_width - 16):g}" height="{max(10, subject_height - 16):g}" rx="18" fill="none" stroke="{glow}" stroke-width="2" opacity=".8" />'
        f'<text x="16" y="24" fill="#e2e8f0" font-size="11">{safe_height} · {safe_focus}</text>'
        f'<text x="344" y="24" text-anchor="end" fill="#f8fafc" font-size="18">{html.escape(arrow)}</text>'
        f'<text x="16" y="204" fill="#cbd5e1" font-size="11">{safe_lighting} · {safe_depth} · {safe_movement}</text>'
        '</svg>'
        f'<div style="display:flex;flex-wrap:wrap;gap:10px;margin-top:8px;font-size:11px;color:#cbd5e1"><span>FOV {physics["horizontal_fov_deg"]:.1f}° H × {physics["vertical_fov_deg"]:.1f}° V</span><span>Subject distance ≈ {physics["subject_distance_m"]:.2f} m</span><span>Full-frame estimate</span></div>'
        '</div>'
    )


def saved_preset_choices(value, current=None):
    """Return the saved camera recipes for the active episode."""
    if not value:
        return gr.Dropdown(choices=[], value=None)
    _, ep = load(value)
    presets = ep.get('shot_presets', {}) if isinstance(ep.get('shot_presets', {}), dict) else {}
    options = [
        (str(item.get('name', key)), key)
        for key, item in sorted(presets.items(), key=lambda pair: str(pair[1].get('name', pair[0])).casefold())
        if isinstance(item, dict)
    ]
    selected = current if current in {key for _, key in options} else (options[0][1] if options else None)
    return gr.Dropdown(choices=options, value=selected)


def save_camera_preset(value, name, template, framing, movement, lighting, lens, depth, seconds,
                       camera_height='Eye level', focus_mode='Subject lock', aperture='f/2.8'):
    """Persist a reusable camera recipe inside the episode record."""
    if not value:
        raise ValueError('Choose an episode before saving a camera preset.')
    name = str(name or '').strip()
    if not name:
        raise ValueError('Give the camera preset a name.')
    if template not in SHOT_TEMPLATES:
        raise ValueError('Choose a valid shot template.')
    allowed = {
        'framing': FRAMING,
        'movement': MOVEMENT,
        'lighting': LIGHTING,
        'lens': LENSES,
        'depth': DEPTH,
        'camera_height': CAMERA_HEIGHTS,
        'focus_mode': FOCUS_MODES,
        'aperture': APERTURES,
    }
    for field, options in allowed.items():
        candidate = str(locals()[field] or '').strip()
        if candidate not in options:
            raise ValueError(f'Choose a valid {field} value.')
    try:
        seconds = float(seconds)
    except (TypeError, ValueError) as exc:
        raise ValueError('Preset duration must be a number between 2 and 10 seconds.') from exc
    if not 2 <= seconds <= 10:
        raise ValueError('Preset duration must be between 2 and 10 seconds.')
    key = core.slugify(name).replace('-', '_') or f'preset_{uuid.uuid4().hex[:8]}'
    path, ep = load(value)
    ep.setdefault('shot_presets', {})[key] = {
        'id': key,
        'name': name,
        'template': template,
        'framing': framing,
        'movement': movement,
        'lighting': lighting,
        'lens': lens,
        'depth': depth,
        'camera_height': camera_height,
        'focus_mode': focus_mode,
        'aperture': aperture,
        'seconds': seconds,
        'updated_at': core.now_iso(),
    }
    core.save_episode(path, ep)
    return f'Saved camera preset “{name}”.', saved_preset_choices(value, key)


def apply_camera_preset(value, key):
    """Apply a saved camera recipe to the Cinema editor controls."""
    if not value or not key:
        raise ValueError('Choose a saved camera preset first.')
    _, ep = load(value)
    preset = ep.get('shot_presets', {}).get(str(key))
    if not isinstance(preset, dict):
        raise ValueError('That camera preset no longer exists. Refresh the episode.')
    return (
        preset.get('template', 'Dialogue'),
        preset.get('framing', FRAMING[0]),
        preset.get('movement', MOVEMENT[0]),
        preset.get('lighting', LIGHTING[0]),
        preset.get('lens', LENSES[2]),
        preset.get('depth', DEPTH[1]),
        float(preset.get('seconds', 5)),
        f'Applied camera preset “{preset.get("name", key)}”. Review the action and continuity notes before saving the shot.',
    )


def camera_preset_camera_fields(value, key):
    """Hydrate the physical-camera controls from a saved recipe."""
    if not value or not key:
        return CAMERA_HEIGHTS[0], FOCUS_MODES[0], APERTURES[1]
    _, ep = load(value)
    preset = ep.get('shot_presets', {}).get(str(key))
    if not isinstance(preset, dict):
        return CAMERA_HEIGHTS[0], FOCUS_MODES[0], APERTURES[1]
    return (
        preset.get('camera_height', CAMERA_HEIGHTS[0]),
        preset.get('focus_mode', FOCUS_MODES[0]),
        preset.get('aperture', APERTURES[1]),
    )


def episode_path(value):
    path = core.resolve_project(value)
    if not path.is_relative_to(core.EPISODES_ROOT.resolve()):
        raise ValueError('Choose an episode in this studio.')
    return path


def load(value):
    path = episode_path(value)
    return path, core.load_episode(path)[1]


def choices():
    return [(core.load_episode(p)[1]['metadata']['title'], p.name)
            for p in sorted(core.EPISODES_ROOT.glob('*')) if (p / 'episode.json').exists()]


def startup_episode_key():
    """Return the first saved episode for deterministic startup hydration."""
    episode_choices = choices()
    return episode_choices[0][1] if episode_choices else None


def startup_shot_key(value=None):
    """Return the first visible shot for deterministic startup review hydration."""
    value = value or startup_episode_key()
    if not value:
        return None
    return shot_browser(value)[2]


def episode_status(value):
    if not value:
        return 'Create an episode to begin.'
    path, ep = load(value)
    shots = sorted(ep['shots'], key=lambda s: s['order'])
    rendered = sum(s.get('status') == 'rendered' for s in shots)
    seconds = sum(s.get('frames', 0) for s in shots) / ep['workflow']['fps']
    return f'{ep["metadata"]["title"]} ready · {len(shots)} shots · {rendered}/{len(shots)} rendered · {seconds:.1f}s planned cut.'


def dashboard(value):
    """Build the episode-level production overview used by the studio home tab."""
    # Gradio can briefly send the dropdown's pre-hydration ``None`` value while
    # the page is opening. Resolve that transient value to the saved startup
    # episode so the dashboard does not flash back to an empty state.
    value = value or startup_episode_key()
    if not value:
        return (
            '## Production dashboard\nChoose or create an episode to see its production health.',
            [],
            'Next step: create an episode, then add a screenplay, cast reference, or first shot.',
        )
    project, ep = load(value)
    metadata = ep.get('metadata', {})
    title = str(metadata.get('title', 'Untitled episode'))
    shots = sorted(ep.get('shots', []), key=lambda item: (item.get('order', 0), item.get('id', '')))
    total = len(shots)
    rendered = sum(shot.get('status') == 'rendered' for shot in shots)
    included = [shot for shot in shots if shot.get('include_in_cut', True)]
    included_rendered = sum(shot.get('status') == 'rendered' for shot in included)
    dialogue_shots = [shot for shot in shots if str(shot.get('dialogue', '') or '').strip()]
    dialogue_audio_ready = sum(1 for shot in dialogue_shots if _saved_dialogue_audio_path(project, shot) is not None)
    fps = float(ep.get('workflow', {}).get('fps', 24) or 24)
    cut_seconds = sum(float(shot.get('frames', 0) or 0) for shot in included) / fps
    target_minutes = float(metadata.get('target_minutes', 60) or 60)
    characters = ep.get('characters', {}) if isinstance(ep.get('characters', {}), dict) else {}
    reference_count = sum(
        len(character.get('reference_images', [])) or (1 if character.get('reference_image') else 0)
        for character in characters.values() if isinstance(character, dict)
    )
    script = ep.get('script', {}) if isinstance(ep.get('script', {}), dict) else {}
    scene_count = len(script.get('scenes', [])) if isinstance(script.get('scenes', []), list) else 0
    if not scene_count and str(script.get('text', '')).strip():
        scene_count = 1
    ratings = {rating: 0 for rating in TAKE_RATINGS}
    for shot in shots:
        rating = str(shot.get('review_rating', 'Unrated'))
        ratings[rating if rating in ratings else 'Unrated'] += 1
    export_record = ep.get('exports', {}) if isinstance(ep.get('exports', {}), dict) else {}
    cut_issues = _cut_issue_records_for_episode(project, ep)
    _, cut_approved = _cut_approval(ep)
    blockers = []
    if not scene_count:
        blockers.append('add a screenplay or story plan')
    if not characters:
        blockers.append('add at least one cast member')
    if characters and reference_count == 0:
        blockers.append('save a cast reference image')
    if not shots:
        blockers.append('draft the first shot queue')
    if included and included_rendered < len(included):
        blockers.append(f'render {len(included) - included_rendered} included shot(s)')
    elif not cut_issues and not cut_approved:
        blockers.append('approve the cut in Review')
    progress = (rendered / total * 100) if total else 0
    cut_status = 'Ready' if included and included_rendered == len(included) else ('In progress' if included_rendered else 'Not started')
    export_status = 'Ready' if included and included_rendered == len(included) and cut_approved and not cut_issues else 'Waiting on cut'
    next_step = 'Next step: ' + (', '.join(blockers[:2]) if blockers else 'review takes, mark decisions, and export the episode.')
    last_export = str(export_record.get('created_at', '') or '')
    export_note = f'Last export {last_export[:19].replace("T", " ")} UTC' if last_export else 'No export recorded yet'
    markdown = (
        f'## Production dashboard · {title}\n'
        f'**Season {int(metadata.get("season", 1))} · Episode {int(metadata.get("episode", 1))}**  ·  '
        f'{progress:.0f}% of shots rendered  ·  {cut_seconds / 60:.1f} / {target_minutes:.1f} planned minutes in cut\n\n'
        f'### {rendered}/{total} rendered · {included_rendered}/{len(included)} in cut ready\n'
        f'**Review:** {ratings["Keep"]} Keep · {ratings["Maybe"]} Maybe · {ratings["Unrated"]} Unrated · {ratings["Reject"]} Reject\n\n'
        f'{export_note}'
    )
    rows = [
        ['Screenplay', 'Ready' if scene_count else 'Needs work', f'{scene_count} scene card(s)'],
        ['Characters', 'Ready' if characters else 'Needs work', f'{len(characters)} character(s) · {reference_count} reference image(s)'],
        ['Shot coverage', 'Ready' if total else 'Needs work', f'{total} shot(s) · {rendered} rendered · {len(included)} included · {dialogue_audio_ready}/{len(dialogue_shots)} dialogue audio'],
        ['Editorial review', 'Ready' if total and cut_approved and not cut_issues else 'In progress', f'{ratings["Keep"]} Keep · {ratings["Maybe"]} Maybe · {ratings["Unrated"]} Unrated · {len(cut_issues)} issue(s)'],
        ['Episode export', export_status, f'{included_rendered}/{len(included)} included shots · {cut_status}'],
    ]
    return markdown, rows, next_step


def workflow_map(value):
    """Render the active episode's dependency-aware production workflow.

    The map is deliberately derived from the same episode records used by the
    preflight and export gates. It gives the user a quick visual answer to
    "what can I do next?" without hiding blockers behind provider-specific
    tables. The PNG is saved inside the episode so it remains available after
    a restart or in a project backup.
    """
    value = value or startup_episode_key()
    if not value:
        return None, [], 'Choose or create an episode to view its production workflow.'
    project, ep = load(value)
    shots = sorted(ep.get('shots', []), key=lambda item: (item.get('order', 0), item.get('id', '')))
    active_shots = [shot for shot in shots if not shot.get('archived', False)]
    included = [shot for shot in active_shots if shot.get('include_in_cut', True)]
    rendered = [shot for shot in active_shots if shot.get('status') == 'rendered']
    included_rendered = [shot for shot in included if shot.get('status') == 'rendered']
    script = ep.get('script', {}) if isinstance(ep.get('script', {}), dict) else {}
    scene_count = len(script.get('scenes', [])) if isinstance(script.get('scenes', []), list) else 0
    if not scene_count and str(script.get('text', '')).strip():
        scene_count = 1
    characters = ep.get('characters', {}) if isinstance(ep.get('characters', {}), dict) else {}
    reference_count = sum(
        len(character.get('reference_images', [])) or (1 if character.get('reference_image') else 0)
        for character in characters.values() if isinstance(character, dict)
    )
    dialogue = [shot for shot in active_shots if str(shot.get('dialogue', '') or '').strip()]
    dialogue_audio = sum(1 for shot in dialogue if _saved_dialogue_audio_path(project, shot) is not None)
    def has_storyboard(shot):
        raw = str(shot.get('storyboard_path', '') or '').strip()
        if not raw:
            return False
        candidate = Path(raw)
        if not candidate.is_absolute():
            candidate = project / candidate
        return candidate.is_file()

    storyboard_count = sum(1 for shot in active_shots if has_storyboard(shot))
    ratings = {rating: 0 for rating in TAKE_RATINGS}
    for shot in active_shots:
        rating = str(shot.get('review_rating', 'Unrated'))
        ratings[rating if rating in ratings else 'Unrated'] += 1
    export_record = ep.get('exports', {}) if isinstance(ep.get('exports', {}), dict) else {}
    exported = bool(str(export_record.get('final_video', '') or '').strip()) and (project / str(export_record.get('final_video', ''))).is_file()
    cut_issues = _cut_issue_records_for_episode(project, ep)
    _, cut_approved = _cut_approval(ep)

    stages = [
        ('Plan', 'Ready' if scene_count else 'Needs work', f'{scene_count} scene card(s)', 'Save a screenplay or draft the story plan.'),
        ('Cast', 'Ready' if characters and reference_count else 'Needs work', f'{len(characters)} character(s) · {reference_count} reference image(s)', 'Save an adult character and at least one reference image.'),
        ('Storyboard', 'Ready' if active_shots and storyboard_count == len(active_shots) else ('In progress' if active_shots and storyboard_count else 'Needs work'), f'{storyboard_count}/{len(active_shots)} stills', 'Generate missing storyboard stills when composition needs review.'),
        ('Voices', 'Ready' if not dialogue or dialogue_audio == len(dialogue) else ('In progress' if dialogue_audio else 'Needs work'), f'{dialogue_audio}/{len(dialogue)} dialogue lines', 'Generate saved Qwen3-TTS lines for the remaining dialogue.'),
        ('Render', 'Ready' if included and len(included_rendered) == len(included) else ('In progress' if included_rendered else 'Needs work'), f'{len(included_rendered)}/{len(included)} included shots', 'Preflight and render the next unfinished included shot.'),
        ('Review', 'Ready' if active_shots and not cut_issues and cut_approved else ('In progress' if active_shots else 'Needs work'), 'Cut approved' if cut_approved and not cut_issues else f'{len(cut_issues)} issue(s) to resolve', 'Resolve the exception queue, then approve the cut.'),
        ('Edit', 'Ready' if included and len(included_rendered) == len(included) else 'Waiting', f'{len(included)} shots in cut', 'Adjust order, inclusion, duration, and transitions in the timeline.'),
        ('Export', 'Ready' if exported else ('Waiting' if cut_approved and included and len(included_rendered) == len(included) else 'Blocked'), 'Delivery file saved' if exported else 'No delivery file yet', 'Export the approved episode package.'),
    ]
    ready_count = sum(1 for _, state, _, _ in stages if state == 'Ready')
    rows = [[name, state, evidence, action] for name, state, evidence, action in stages]

    width, height = 1500, 530
    image = Image.new('RGB', (width, height), '#0f172a')
    draw = ImageDraw.Draw(image)
    draw.text((42, 22), f'{ep["metadata"].get("title", "Untitled episode")} · production workflow', fill='#f8fafc')
    draw.text((42, 52), f'{ready_count}/{len(stages)} stages ready · the map follows the saved queue and export gates', fill='#94a3b8')
    positions = [(45 + (i % 4) * 365, 105 + (i // 4) * 185) for i in range(len(stages))]
    colors = {'Ready': '#166534', 'In progress': '#92400e', 'Needs work': '#991b1b', 'Waiting': '#334155', 'Blocked': '#7f1d1d'}
    border = {'Ready': '#4ade80', 'In progress': '#fbbf24', 'Needs work': '#fb7185', 'Waiting': '#94a3b8', 'Blocked': '#fb7185'}
    for index in range(len(stages) - 1):
        x1, y1 = positions[index]
        x2, y2 = positions[index + 1]
        draw.line((x1 + 290, y1 + 54, x2, y2 + 54), fill='#64748b', width=3)
        draw.polygon([(x2, y2 + 54), (x2 + 10, y2 + 48), (x2 + 10, y2 + 60)], fill='#64748b')
    for index, (name, state, evidence, action) in enumerate(stages):
        x, y = positions[index]
        draw.rounded_rectangle((x, y, x + 290, y + 118), radius=12, fill=colors.get(state, '#334155'), outline=border.get(state, '#cbd5e1'), width=2)
        draw.text((x + 16, y + 12), name, fill='#ffffff')
        draw.text((x + 16, y + 38), state, fill=border.get(state, '#e2e8f0'))
        draw.text((x + 16, y + 64), evidence[:38], fill='#e2e8f0')
        draw.text((x + 16, y + 88), action[:42], fill='#cbd5e1')
    output = project / 'edit' / 'workflow-map.png'
    output.parent.mkdir(parents=True, exist_ok=True)
    image.save(output, format='PNG', optimize=True)
    return str(output), rows, f'Workflow map refreshed · {ready_count}/{len(stages)} stages ready.'


def _workflow_canvas_html(rows, status):
    """Build a self-contained, escaped SVG workflow graph for the Overview tab."""
    if not rows:
        return '<div class="workflow-canvas-empty">Choose or create an episode to view the production graph.</div>'
    palette = {
        'Ready': ('#14532d', '#4ade80'),
        'In progress': ('#78350f', '#fbbf24'),
        'Needs work': ('#7f1d1d', '#fb7185'),
        'Waiting': ('#1e293b', '#94a3b8'),
        'Blocked': ('#450a0a', '#fb7185'),
    }
    width, height = 1200, 430
    card_w, card_h = 260, 132
    positions = [(30 + (index % 4) * 300, 78 + (index // 4) * 176) for index in range(len(rows))]
    pieces = [
        '<div class="workflow-canvas" style="font-family:system-ui,-apple-system,Segoe UI,sans-serif;background:#0f172a;border:1px solid #334155;border-radius:14px;padding:16px;color:#e2e8f0">',
        '<div style="display:flex;justify-content:space-between;align-items:baseline;gap:12px;margin:0 4px 10px">',
        '<strong style="font-size:16px;letter-spacing:.02em">Production graph</strong>',
        f'<span style="font-size:12px;color:#94a3b8">{html.escape(str(status))}</span></div>',
        f'<svg viewBox="0 0 {width} {height}" role="img" aria-label="Production workflow graph" style="display:block;width:100%;height:auto">',
    ]
    # Connect the ordered pipeline with arrows, including the row transition.
    for index in range(len(rows) - 1):
        x1, y1 = positions[index]
        x2, y2 = positions[index + 1]
        start_x, start_y = x1 + card_w, y1 + card_h / 2
        end_x, end_y = x2, y2 + card_h / 2
        if y2 > y1:
            start_x, start_y = x1 + card_w / 2, y1 + card_h
            end_x, end_y = x2 + card_w / 2, y2
        pieces.append(
            f'<line x1="{start_x:g}" y1="{start_y:g}" x2="{end_x:g}" y2="{end_y:g}" stroke="#64748b" stroke-width="2" stroke-dasharray="5 4" />'
        )
    for index, row in enumerate(rows):
        name, state, evidence, action = (list(row) + ['', '', '', ''])[:4]
        name = html.escape(str(name))
        state = html.escape(str(state))
        evidence = html.escape(str(evidence))
        action = html.escape(str(action))
        x, y = positions[index]
        fill, stroke = palette.get(str(row[1]), ('#1e293b', '#cbd5e1'))
        pieces.extend([
            f'<g><rect x="{x}" y="{y}" width="{card_w}" height="{card_h}" rx="12" fill="{fill}" stroke="{stroke}" stroke-width="2" />',
            f'<text x="{x + 16}" y="{y + 27}" fill="#ffffff" font-size="16" font-weight="700">{name}</text>',
            f'<text x="{x + 16}" y="{y + 51}" fill="{stroke}" font-size="13" font-weight="700">{state}</text>',
            f'<text x="{x + 16}" y="{y + 77}" fill="#e2e8f0" font-size="12">{evidence[:48]}</text>',
            f'<text x="{x + 16}" y="{y + 101}" fill="#cbd5e1" font-size="11">{action[:48]}</text></g>',
        ])
    pieces.extend([
        '</svg>',
        '<div style="font-size:12px;color:#94a3b8;margin:10px 4px 0">Each node is driven by the saved episode records, provider health, queue state, review decisions, and export gate.</div>',
        '</div>',
    ])
    return ''.join(pieces)


def workflow_canvas_html(value):
    """Return the Overview workflow graph for an episode key."""
    value = value or startup_episode_key()
    if not value:
        return _workflow_canvas_html([], 'Choose an episode')
    _, rows, status = workflow_map(value)
    return _workflow_canvas_html(rows, status)


def _story_package_signature(episode):
    """Identify the creative material covered by the story approval gate."""
    story_plan = episode.get('story_plan', {}) if isinstance(episode.get('story_plan', {}), dict) else {}
    script = episode.get('script', {}) if isinstance(episode.get('script', {}), dict) else {}
    shots = [
        {
            'id': item.get('id', ''),
            'order': item.get('order', 0),
            'scene': item.get('scene', ''),
            'shot_type': item.get('shot_type', ''),
            'prompt': item.get('prompt', ''),
            'dialogue': item.get('dialogue', ''),
            'duration_seconds': item.get('duration_seconds', 0),
        }
        for item in episode.get('shots', []) if isinstance(item, dict) and not item.get('archived', False)
    ]
    payload = {
        'premise': story_plan.get('premise', episode.get('metadata', {}).get('logline', '')),
        'beats': story_plan.get('beats', []),
        'screenplay': script.get('text', ''),
        'shots': shots,
    }
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


def _story_approval(episode):
    workflow = episode.get('workflow', {}) if isinstance(episode.get('workflow', {}), dict) else {}
    approvals = workflow.get('approvals', {}) if isinstance(workflow.get('approvals', {}), dict) else {}
    approval = approvals.get('story', {}) if isinstance(approvals.get('story', {}), dict) else {}
    approved = bool(approval.get('approved_at')) and approval.get('signature') == _story_package_signature(episode)
    return approval, approved


def story_package_card_html(value):
    """Return the compact review gate shown at the top of Create."""
    value = value or startup_episode_key()
    if not value:
        return (
            '<section class="story-package-card is-empty"><div><span>STORY PACKAGE</span>'
            '<h3>Create an episode first</h3><p>Add a title and premise, then let the local writer prepare the episode.</p></div></section>'
        )
    _, episode = load(value)
    script = episode.get('script', {}) if isinstance(episode.get('script', {}), dict) else {}
    scenes = script.get('scenes', []) if isinstance(script.get('scenes', []), list) else []
    beats = episode.get('story_plan', {}).get('beats', []) if isinstance(episode.get('story_plan', {}), dict) else []
    shots = [item for item in episode.get('shots', []) if isinstance(item, dict) and not item.get('archived', False)]
    characters = episode.get('characters', {}) if isinstance(episode.get('characters', {}), dict) else {}
    bible = episode.get('visual_bible', {}) if isinstance(episode.get('visual_bible', {}), dict) else {}
    look_fields = sum(bool(str(bible.get(key, '') or '').strip()) for key in ('tone', 'palette', 'camera_language', 'continuity_rules'))
    built = bool(scenes and shots)
    approval, approved = _story_approval(episode)
    if approved:
        state_class, state, detail = 'is-approved', 'Approved', 'The saved story package matches your approval.'
    elif built and approval.get('approved_at'):
        state_class, state, detail = 'is-review', 'Review changes', 'The story changed after approval. Review and approve the current version.'
    elif built:
        state_class, state, detail = 'is-review', 'Ready for review', 'Read the screenplay and shot plan below, then approve this package.'
    else:
        state_class, state, detail = 'is-empty', 'Not built yet', 'Build the episode plan to create the screenplay, cast, look, and shot list.'
    return (
        f'<section class="story-package-card {state_class}">'
        f'<div><span>STORY PACKAGE · {html.escape(state.upper())}</span><h3>{html.escape(detail)}</h3>'
        f'<p>{len(beats)} beats · {len(scenes)} scenes · {len(characters)} characters · {len(shots)} shots · {look_fields}/4 look fields</p></div>'
        '</section>'
    )


def _preview_text(value, limit=180):
    text = ' '.join(str(value or '').split())
    if len(text) <= limit:
        return text
    return text[: max(0, limit - 1)].rstrip() + '…'


def story_package_preview_html(value):
    """Render a concise, non-technical story-package review surface."""
    value = value or startup_episode_key()
    if not value:
        return '<section class="story-package-preview is-empty"><h3>Story package preview</h3><p>Build an episode plan to see the screenplay, cast, look, and shot plan here.</p></section>'
    _, episode = load(value)
    plan = episode.get('story_plan', {}) if isinstance(episode.get('story_plan', {}), dict) else {}
    beats = plan.get('beats', []) if isinstance(plan.get('beats', []), list) else []
    script = episode.get('script', {}) if isinstance(episode.get('script', {}), dict) else {}
    scenes = script.get('scenes', []) if isinstance(script.get('scenes', []), list) else []
    characters = episode.get('characters', {}) if isinstance(episode.get('characters', {}), dict) else {}
    bible = episode.get('visual_bible', {}) if isinstance(episode.get('visual_bible', {}), dict) else {}
    shots = [item for item in episode.get('shots', []) if isinstance(item, dict) and not item.get('archived', False)]
    if not beats and not scenes and not shots:
        return '<section class="story-package-preview is-empty"><h3>Story package preview</h3><p>Build an episode plan to see the screenplay, cast, look, and shot plan here.</p></section>'

    scene_items = []
    for scene in scenes[:8]:
        heading = scene.get('heading', scene.get('location', 'Scene'))
        dialogue = scene.get('dialogue', '')
        detail = f'{heading} · {_preview_text(dialogue, 110)}' if dialogue else heading
        scene_items.append(f'<li>{html.escape(_preview_text(detail, 150))}</li>')
    if len(scenes) > 8:
        scene_items.append(f'<li>+ {len(scenes) - 8} more scenes</li>')
    cast_items = [
        f'<li><strong>{html.escape(str(item.get("name", key) or key))}</strong> · {html.escape(_preview_text(item.get("description", ""), 120))}</li>'
        for key, item in list(characters.items())[:8] if isinstance(item, dict)
    ]
    look_items = []
    for key, label in (('tone', 'Tone'), ('palette', 'Palette'), ('camera_language', 'Camera'), ('continuity_rules', 'Continuity')):
        text = _preview_text(bible.get(key, ''), 135)
        if text:
            look_items.append(f'<li><strong>{label}</strong> · {html.escape(text)}</li>')
    shot_items = []
    for shot in shots[:8]:
        shot_label = shot.get('shot_type', 'shot').title()
        action = _preview_text(shot.get('prompt', '') or shot.get('direction', {}).get('action', ''), 120)
        shot_items.append(f'<li><strong>{html.escape(shot_label)}</strong> · {html.escape(action or "Direction pending")}</li>')
    if len(shots) > 8:
        shot_items.append(f'<li>+ {len(shots) - 8} more shots</li>')

    def block(label, count, items, empty='Not drafted yet.'):
        body = ''.join(items) if items else f'<li>{html.escape(empty)}</li>'
        return f'<div class="story-preview-block"><span>{label}</span><strong>{count}</strong><ul>{body}</ul></div>'

    return (
        '<section class="story-package-preview">'
        '<div class="story-preview-heading"><div><span>REVIEW BEFORE APPROVAL</span><h3>Story package preview</h3></div>'
        f'<p>{len(beats)} beats · {len(scenes)} scenes · {len(characters)} characters · {len(shots)} shots</p></div>'
        '<div class="story-preview-grid">'
        + block('SCREENPLAY', f'{len(scenes)} scenes', scene_items, 'The screenplay is ready after the story plan is built.')
        + block('CAST SUGGESTIONS', f'{len(characters)} characters', cast_items, 'No cast suggestions yet.')
        + block('VISUAL DIRECTION', f'{sum(bool(str(bible.get(key, "") or "").strip()) for key in ("tone", "palette", "camera_language", "continuity_rules"))}/4 fields', look_items)
        + block('SHOT PLAN', f'{len(shots)} shots', shot_items, 'No shots yet.')
        + '</div></section>'
    )


def advanced_create_tools_style(show=False):
    """Hide legacy Create controls until the user explicitly opens Advanced."""
    if show:
        return ''
    return '<style>.advanced-create-panel{display:none!important}</style>'


ADVANCED_CREATE_FOCUSES = (
    'None',
    'Story & screenplay',
    'Coverage & direction',
    'World continuity',
    'Production & delivery',
)
_ADVANCED_CREATE_FOCUS_CLASSES = {
    'Story & screenplay': 'advanced-create-story',
    'Coverage & direction': 'advanced-create-coverage',
    'World continuity': 'advanced-create-world',
    'Production & delivery': 'advanced-create-production',
}


def advanced_create_focus_style(show_all=False, focus='None'):
    """Show only one stage-specific Create inspector unless all are requested."""
    if bool(show_all):
        return ''
    selected = _ADVANCED_CREATE_FOCUS_CLASSES.get(str(focus or '').strip())
    all_classes = tuple(_ADVANCED_CREATE_FOCUS_CLASSES.values())
    ungrouped = '.advanced-create-panel' + ''.join(f':not(.{name})' for name in all_classes)
    selectors = [ungrouped]
    selectors.extend(f'.{name}' for name in all_classes if name != selected)
    return '<style>' + ','.join(selectors) + '{display:none!important}</style>'


def advanced_character_tools_style(show=False):
    """Hide optional character-generation labs until they are requested."""
    if show:
        return ''
    return '<style>.advanced-character-panel{display:none!important}</style>'


def advanced_review_tools_style(show=False):
    """Hide the detailed shot inspector until a shot needs hands-on editing."""
    if show:
        return ''
    return '<style>.advanced-review-panel{display:none!important}</style>'


def advanced_export_tools_style(show=False):
    """Hide technical editorial and delivery controls behind one switch."""
    if show:
        return ''
    return '<style>.advanced-export-panel{display:none!important}</style>'


def advanced_review_tools_visibility(show=False):
    """Update both the review panel visibility and its fallback CSS guard."""
    return advanced_review_tools_style(show), gr.Column(visible=bool(show))


def approve_story_package(value):
    """Record the first explicit creative approval without starting generation."""
    if not value:
        raise ValueError('Choose an episode first.')
    path, episode = load(value)
    script = episode.get('script', {}) if isinstance(episode.get('script', {}), dict) else {}
    scenes = script.get('scenes', []) if isinstance(script.get('scenes', []), list) else []
    shots = [item for item in episode.get('shots', []) if isinstance(item, dict) and not item.get('archived', False)]
    if not scenes or not shots:
        raise ValueError('Build the episode plan before approving its story package.')
    workflow = episode.setdefault('workflow', {})
    approvals = workflow.setdefault('approvals', {})
    approvals['story'] = {
        'version': 1,
        'approved_at': core.now_iso(),
        'signature': _story_package_signature(episode),
        'scene_count': len(scenes),
        'shot_count': len(shots),
    }
    core.save_episode(path, episode)
    return story_package_card_html(value), 'Story package approved. Next: finish character references, voices, and the visual style.'


def _cast_style_signature(episode):
    """Fingerprint the cast, look, world assets, and saved voice choices."""
    raw_characters = episode.get('characters', {}) if isinstance(episode.get('characters', {}), dict) else {}
    characters = {}
    for key, item in raw_characters.items():
        if not isinstance(item, dict):
            continue
        references = item.get('reference_images', []) or []
        if isinstance(references, str):
            references = [references]
        characters[key] = {
            'name': item.get('name', key),
            'description': item.get('description', ''),
            'voice_description': item.get('voice_description', ''),
            'voice_id': item.get('voice_id', ''),
            'reference_image': item.get('reference_image', ''),
            'reference_images': sorted(str(ref) for ref in references),
            'voice_audio_path': item.get('voice_audio_path', ''),
        }
    bible = episode.get('visual_bible', {}) if isinstance(episode.get('visual_bible', {}), dict) else {}
    assets = episode.get('continuity_assets', {}) if isinstance(episode.get('continuity_assets', {}), dict) else {}
    world = {}
    for kind in ('locations', 'props'):
        records = assets.get(kind, {}) if isinstance(assets.get(kind, {}), dict) else {}
        world[kind] = {
            key: {
                'name': item.get('name', key),
                'description': item.get('description', ''),
                'continuity_notes': item.get('continuity_notes', ''),
                'reference_images': sorted(str(ref) for ref in (item.get('reference_images', []) or [])),
            }
            for key, item in records.items() if isinstance(item, dict)
        }
    voices = episode.get('voices', {}) if isinstance(episode.get('voices', {}), dict) else {}
    voice_records = {
        key: {
            'path': item.get('path', ''),
            'model_id': item.get('model_id', ''),
            'instruction': item.get('instruction', ''),
        }
        for key, item in voices.items() if isinstance(item, dict)
    }
    payload = {
        'characters': characters,
        'visual_bible': {key: bible.get(key, '') for key in ('tone', 'palette', 'camera_language', 'continuity_rules')},
        'world': world,
        'voices': voice_records,
    }
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


def _cast_style_state(episode):
    characters = episode.get('characters', {}) if isinstance(episode.get('characters', {}), dict) else {}
    bible = episode.get('visual_bible', {}) if isinstance(episode.get('visual_bible', {}), dict) else {}
    assets = episode.get('continuity_assets', {}) if isinstance(episode.get('continuity_assets', {}), dict) else {}
    reference_count = 0
    missing_references = []
    missing_voice_direction = []
    for key, character in characters.items():
        if not isinstance(character, dict):
            continue
        refs = character.get('reference_images', []) or []
        if isinstance(refs, str):
            refs = [refs]
        if character.get('reference_image') and character.get('reference_image') not in refs:
            refs = [character.get('reference_image'), *refs]
        refs = [str(ref).strip() for ref in refs if str(ref).strip()]
        reference_count += len(refs)
        name = str(character.get('name', key) or key)
        if not refs:
            missing_references.append(name)
        if not str(character.get('voice_description', '') or '').strip():
            missing_voice_direction.append(name)
    look_fields = sum(bool(str(bible.get(key, '') or '').strip()) for key in ('tone', 'palette', 'camera_language', 'continuity_rules'))
    location_count = len(assets.get('locations', {}) or {}) if isinstance(assets.get('locations', {}), dict) else 0
    prop_count = len(assets.get('props', {}) or {}) if isinstance(assets.get('props', {}), dict) else 0
    ready = bool(characters and not missing_references and not missing_voice_direction and look_fields >= 3)
    return {
        'ready': ready,
        'character_count': len(characters),
        'reference_count': reference_count,
        'missing_references': missing_references,
        'missing_voice_direction': missing_voice_direction,
        'look_fields': look_fields,
        'location_count': location_count,
        'prop_count': prop_count,
        'voice_sample_count': sum(bool(isinstance(item, dict) and item.get('path')) for item in (episode.get('voices', {}) or {}).values()),
    }


def _cast_style_approval(episode):
    workflow = episode.get('workflow', {}) if isinstance(episode.get('workflow', {}), dict) else {}
    approvals = workflow.get('approvals', {}) if isinstance(workflow.get('approvals', {}), dict) else {}
    approval = approvals.get('cast_style', {}) if isinstance(approvals.get('cast_style', {}), dict) else {}
    approved = bool(approval.get('approved_at')) and approval.get('signature') == _cast_style_signature(episode)
    return approval, approved


def cast_style_card_html(value):
    """Render the single cast-and-style approval checkpoint."""
    value = value or startup_episode_key()
    if not value:
        return '<section class="story-package-card is-empty"><div><span>CAST &amp; STYLE</span><h3>Create an episode first</h3><p>Character identities, voices, and visual continuity will appear here.</p></div></section>'
    _, episode = load(value)
    state = _cast_style_state(episode)
    approval, approved = _cast_style_approval(episode)
    if approved:
        state_class, label, detail = 'is-approved', 'APPROVED', 'The cast and style package matches your approval.'
    elif approval.get('approved_at'):
        state_class, label, detail = 'is-review', 'REVIEW CHANGES', 'The cast or style changed after approval. Review the current package.'
    elif state['ready']:
        state_class, label, detail = 'is-review', 'READY FOR APPROVAL', 'Review the identity cards and visual direction, then approve the production look.'
    else:
        missing = state['missing_references'] or state['missing_voice_direction']
        missing_text = f' · Missing: {", ".join(missing[:2])}' if missing else ''
        state_class, label, detail = 'is-empty', 'NEEDS SETUP', f'Add references, voice direction, and the visual look before approval{missing_text}.'
    return (
        f'<section class="story-package-card {state_class}">'
        f'<div><span>CAST &amp; STYLE · {html.escape(label)}</span><h3>{html.escape(detail)}</h3>'
        f'<p>{state["character_count"]} character(s) · {state["reference_count"]} reference(s) · '
        f'{state["voice_sample_count"]} voice sample(s) · {state["look_fields"]}/4 look fields · '
        f'{state["location_count"]} location(s) · {state["prop_count"]} prop(s)</p></div></section>'
    )


def cast_style_workspace_html(value):
    """Render the default Characters board as identity, voice, and continuity cards."""
    value = value or startup_episode_key()
    if not value:
        return (
            '<section class="cast-board cast-board-empty">'
            '<div class="cast-board-kicker">CHARACTER BUILDER</div>'
            '<h3>Create an episode to build the cast</h3>'
            '<p>Character references, voices, locations, and props will stay together here.</p>'
            '</section>'
        )
    project, episode = load(value)
    characters = episode.get('characters', {}) if isinstance(episode.get('characters', {}), dict) else {}
    active_shots = [
        item for item in (episode.get('shots', []) or [])
        if isinstance(item, dict) and not item.get('archived', False)
    ]
    assets = episode.get('continuity_assets', {}) if isinstance(episode.get('continuity_assets', {}), dict) else {}
    locations = assets.get('locations', {}) if isinstance(assets.get('locations', {}), dict) else {}
    props = assets.get('props', {}) if isinstance(assets.get('props', {}), dict) else {}
    voices = episode.get('voices', {}) if isinstance(episode.get('voices', {}), dict) else {}

    def references_for(character):
        raw = character.get('reference_images', []) or []
        if isinstance(raw, str):
            raw = [raw]
        primary = str(character.get('reference_image', '') or '').strip()
        values = [primary, *[str(item).strip() for item in raw]]
        result = []
        seen = set()
        for item in values:
            if not item or item in seen:
                continue
            candidate = Path(item).expanduser()
            if not candidate.is_absolute():
                candidate = project / candidate
            if candidate.is_file():
                result.append(candidate)
                seen.add(item)
        return result

    def asset_label(records, key):
        record = records.get(key, {}) if isinstance(records, dict) else {}
        return str(record.get('name', key) if isinstance(record, dict) else key)

    cards = []
    for key, character in sorted(characters.items(), key=lambda item: str(item[1].get('name', item[0])).casefold() if isinstance(item[1], dict) else item[0]):
        if not isinstance(character, dict):
            continue
        name = str(character.get('name', key) or key).strip() or key
        refs = references_for(character)
        thumb = _shot_strip_thumbnail(project, {'storyboard_path': str(refs[0])}) if refs else ''
        linked = [shot for shot in active_shots if str(key) in _character_ids(shot.get('character_ids'))]
        scene_names = list(dict.fromkeys(str(shot.get('scene', '') or 'Untitled scene') for shot in linked))
        location_names = list(dict.fromkeys(
            asset_label(locations, str(shot.get('location_asset_id', '') or '').strip())
            for shot in linked if str(shot.get('location_asset_id', '') or '').strip()
        ))
        prop_names = list(dict.fromkeys(
            asset_label(props, str(prop_id).strip())
            for shot in linked for prop_id in (shot.get('prop_asset_ids', []) or []) if str(prop_id).strip()
        ))
        voice_record = voices.get(key, {}) if isinstance(voices.get(key, {}), dict) else {}
        voice_path = str(character.get('voice_audio_path', '') or voice_record.get('path', '') or '').strip()
        voice_file = _episode_asset_path(project, voice_path) if voice_path else None
        voice_state = 'Sample saved' if voice_file is not None and voice_file.is_file() else ('Direction saved' if str(character.get('voice_description', '') or '').strip() else 'Needs direction')
        identity_state = 'Reference ready' if refs else 'Reference needed'
        media = (
            f'<img class="cast-card-portrait" src="{thumb}" alt="{html.escape(name)} reference" />'
            if thumb else '<div class="cast-card-portrait cast-card-placeholder">No reference yet</div>'
        )
        description = str(character.get('description', '') or '').strip() or 'Add appearance and wardrobe direction.'
        voice_direction = str(character.get('voice_description', '') or '').strip() or 'Add voice and performance direction.'
        location_text = ', '.join(location_names[:3]) if location_names else 'No linked locations yet'
        prop_text = ', '.join(prop_names[:3]) if prop_names else 'No linked props yet'
        cards.append(
            '<article class="cast-card">'
            f'<div class="cast-card-media">{media}</div>'
            '<div class="cast-card-body">'
            f'<div class="cast-card-title"><div><h4>{html.escape(name)}</h4><span>{html.escape(str(key))}</span></div>'
            f'<b class="cast-card-badge {"is-ready" if refs else "is-missing"}">{html.escape(identity_state)}</b></div>'
            f'<p class="cast-card-description">{html.escape(description[:300])}</p>'
            f'<div class="cast-card-field"><span>VOICE · {html.escape(voice_state.upper())}</span><p>{html.escape(voice_direction[:220])}</p></div>'
            f'<div class="cast-card-field"><span>CONTINUITY</span><p>{len(linked)} active shot(s) · {len(scene_names)} scene(s)</p>'
            f'<small>Locations: {html.escape(location_text)}<br>Props: {html.escape(prop_text)}</small></div>'
            '</div></article>'
        )
    if not cards:
        cards_html = '<div class="cast-board-empty-inline">No characters saved yet. Build the story package or add a character below.</div>'
    else:
        cards_html = ''.join(cards)

    def world_cards(records, label):
        result = []
        for key, record in sorted(records.items(), key=lambda item: str(item[1].get('name', item[0])).casefold() if isinstance(item[1], dict) else item[0]):
            if not isinstance(record, dict):
                continue
            use_count = sum(
                1 for shot in active_shots
                if (
                    (label == 'Location' and str(shot.get('location_asset_id', '') or '').strip() == str(key))
                    or (label == 'Prop' and str(key) in {str(item).strip() for item in (shot.get('prop_asset_ids', []) or [])})
                )
            )
            refs = record.get('reference_images', []) or []
            if isinstance(refs, str):
                refs = [refs]
            desc = str(record.get('description', '') or '').strip() or 'No description saved.'
            notes = str(record.get('continuity_notes', '') or '').strip() or 'No continuity note saved.'
            result.append(
                '<article class="world-card">'
                f'<div class="world-card-label">{html.escape(label.upper())}</div>'
                f'<h4>{html.escape(str(record.get("name", key)))}</h4>'
                f'<p>{html.escape(desc[:180])}</p>'
                f'<small>{len(refs)} reference(s) · used in {use_count} active shot(s)<br>{html.escape(notes[:180])}</small>'
                '</article>'
            )
        return ''.join(result)

    world_html = world_cards(locations, 'Location') + world_cards(props, 'Prop')
    if not world_html:
        world_html = '<div class="cast-board-empty-inline">No locations or props saved yet. Add them in Advanced tools when the story needs recurring continuity.</div>'
    bible = episode.get('visual_bible', {}) if isinstance(episode.get('visual_bible', {}), dict) else {}
    bible_fields = (
        ('Tone', bible.get('tone', '')),
        ('Palette', bible.get('palette', '')),
        ('Camera', bible.get('camera_language', '')),
        ('Rules', bible.get('continuity_rules', '')),
    )
    bible_html = ''.join(
        f'<div class="look-field"><span>{html.escape(label.upper())}</span><p>{html.escape(str(text or "Not set")[:180])}</p></div>'
        for label, text in bible_fields
    )
    return (
        '<section class="cast-board">'
        '<div class="cast-board-heading"><div><div class="cast-board-kicker">CHARACTER BUILDER</div>'
        '<h3>Identity, voice, and continuity</h3><p>Review the pieces that must stay consistent before you approve the cast and style.</p></div>'
        f'<span class="cast-board-count">{len(cards)} character(s) · {len(locations)} location(s) · {len(props)} prop(s)</span></div>'
        f'<div class="cast-card-grid">{cards_html}</div>'
        '<div class="cast-board-subheading"><div><span>WORLD CONTINUITY</span><h4>Places and story objects used by the cast</h4></div></div>'
        f'<div class="world-card-grid">{world_html}</div>'
        '<div class="cast-board-subheading"><div><span>VISUAL LANGUAGE</span><h4>Shared direction for every character and scene</h4></div></div>'
        f'<div class="look-field-grid">{bible_html}</div>'
        '</section>'
    )


def approve_cast_style(value):
    """Record the second approval gate after cast and look review."""
    if not value:
        raise ValueError('Choose an episode first.')
    path, episode = load(value)
    state = _cast_style_state(episode)
    if not state['ready']:
        missing = state['missing_references'] or state['missing_voice_direction']
        details = ', '.join(missing[:3]) if missing else 'complete the visual direction fields'
        raise ValueError(f'Finish the cast and style setup before approving it: {details}.')
    workflow = episode.setdefault('workflow', {})
    approvals = workflow.setdefault('approvals', {})
    approvals['cast_style'] = {
        'version': 1,
        'approved_at': core.now_iso(),
        'signature': _cast_style_signature(episode),
        'character_count': state['character_count'],
        'reference_count': state['reference_count'],
        'look_fields': state['look_fields'],
        'location_count': state['location_count'],
        'prop_count': state['prop_count'],
    }
    core.save_episode(path, episode)
    return cast_style_card_html(value), 'Cast and style approved. Next: generate the episode.'


def _cut_signature(episode):
    """Fingerprint the active cut so later edits reopen the approval gate."""
    shots = []
    for shot in sorted(
        (item for item in episode.get('shots', []) if isinstance(item, dict) and not item.get('archived', False)),
        key=lambda item: (item.get('order', 0), item.get('id', '')),
    ):
        visual = shot.get('visual_review', {}) if isinstance(shot.get('visual_review', {}), dict) else {}
        visual_review = visual.get('review', {}) if isinstance(visual.get('review', {}), dict) else {}
        media = shot.get('media', {}) if isinstance(shot.get('media', {}), dict) else {}
        shots.append({
            'id': shot.get('id', ''),
            'order': shot.get('order', 0),
            'scene': shot.get('scene', ''),
            'include_in_cut': bool(shot.get('include_in_cut', True)),
            'status': shot.get('status', ''),
            'output_path': shot.get('output_path', ''),
            'last_error': shot.get('last_error', ''),
            'frames': shot.get('frames', 0),
            'duration_seconds': shot.get('duration_seconds', 0),
            'dialogue': shot.get('dialogue', ''),
            'audio_path': shot.get('audio_path', ''),
            'transition': shot.get('transition', ''),
            'review_rating': shot.get('review_rating', 'Unrated'),
            'review_notes': shot.get('review_notes', ''),
            'review_acceptances': list(shot.get('review_acceptances', []) or []),
            'visual_review': {
                'output_path': visual.get('output_path', ''),
                'output_fingerprint': visual.get('output_fingerprint', ''),
                'score': visual_review.get('score', ''),
                'summary': visual_review.get('summary', ''),
                'issues': visual_review.get('issues', []),
            },
            'media': {
                'probe_status': media.get('probe_status', ''),
                'has_audio': media.get('has_audio'),
                'duration_seconds': media.get('duration_seconds'),
                'video': media.get('video', {}),
                'audio': media.get('audio', {}),
            },
        })
    encoded = json.dumps({'shots': shots}, sort_keys=True, ensure_ascii=False, separators=(',', ':'), default=str).encode('utf-8')
    return hashlib.sha256(encoded).hexdigest()


def _cut_approval(episode):
    workflow = episode.get('workflow', {}) if isinstance(episode.get('workflow', {}), dict) else {}
    approvals = workflow.get('approvals', {}) if isinstance(workflow.get('approvals', {}), dict) else {}
    approval = approvals.get('cut', {}) if isinstance(approvals.get('cut', {}), dict) else {}
    approved = bool(approval.get('approved_at')) and approval.get('signature') == _cut_signature(episode)
    return approval, approved


def _cut_issue_records_for_episode(project, episode):
    """Return only active included shots that need a creative or delivery decision."""
    shots = sorted(
        (item for item in episode.get('shots', []) if isinstance(item, dict) and not item.get('archived', False)),
        key=lambda item: (item.get('order', 0), item.get('id', '')),
    )
    included = [shot for shot in shots if shot.get('include_in_cut', True)]
    if not included:
        return [{
            'shot_id': '', 'scene': 'Episode', 'severity': 'high',
            'issue': 'The episode cut is empty.',
            'fix': 'Include at least one finished shot before approving the cut.',
            'action': 'Open the shot board',
        }]

    records = []
    for shot in included:
        shot_id = str(shot.get('id', 'shot'))
        scene = str(shot.get('scene', '') or 'Unassigned scene')
        status = str(shot.get('status', '') or '').casefold()
        last_error = str(shot.get('last_error', '') or '').strip()
        output = Path(str(shot.get('output_path', '') or ''))
        if not output.is_absolute():
            output = project / output
        if status == 'error' or last_error:
            records.append({
                'shot_id': shot_id, 'scene': scene, 'severity': 'high',
                'issue': 'Render failed for this shot.',
                'fix': last_error or 'Retry the shot render, then screen the new take.',
                'action': 'Regenerate shot',
            })
        elif status != 'rendered':
            records.append({
                'shot_id': shot_id, 'scene': scene, 'severity': 'high',
                'issue': 'This included shot has no finished take.',
                'fix': 'Generate the shot before locking the cut.',
                'action': 'Generate shot',
            })
        elif not output.is_file():
            records.append({
                'shot_id': shot_id, 'scene': scene, 'severity': 'high',
                'issue': 'The rendered video file is missing.',
                'fix': 'Restore the media or regenerate this shot.',
                'action': 'Regenerate shot',
            })

        rating = str(shot.get('review_rating', 'Unrated') or 'Unrated')
        if rating == 'Unrated':
            records.append({
                'shot_id': shot_id, 'scene': scene, 'severity': 'medium',
                'issue': 'This take has no review decision.',
                'fix': 'Screen it and choose Keep, Maybe, or Reject.',
                'action': 'Review take',
            })
        elif rating == 'Maybe':
            records.append({
                'shot_id': shot_id, 'scene': scene, 'severity': 'medium',
                'issue': 'This take is marked Maybe.',
                'fix': 'Choose Keep after screening, or regenerate/edit the shot.',
                'action': 'Resolve take',
            })
        elif rating == 'Reject':
            records.append({
                'shot_id': shot_id, 'scene': scene, 'severity': 'high',
                'issue': 'This take is marked Reject.',
                'fix': 'Choose a better take or regenerate the shot.',
                'action': 'Replace take',
            })

        visual = shot.get('visual_review', {}) if isinstance(shot.get('visual_review', {}), dict) else {}
        if visual.get('output_path') and str(visual.get('output_path')) != str(shot.get('output_path', '') or ''):
            visual = {}
        review = visual.get('review', {}) if isinstance(visual.get('review', {}), dict) else {}
        score = str(review.get('score', '') or '').casefold()
        if score == 'reject':
            records.append({
                'shot_id': shot_id, 'scene': scene, 'severity': 'high',
                'issue': 'The AI visual review rejected this take.',
                'fix': 'Inspect the frame and regenerate or edit the shot.',
                'action': 'Resolve visual issue',
            })
        for item in review.get('issues', []) if isinstance(review.get('issues', []), list) else []:
            if isinstance(item, dict):
                detail = str(item.get('issue', '') or '').strip()
                fix = str(item.get('fix', '') or '').strip()
                severity = str(item.get('severity', 'medium') or 'medium').casefold()
            else:
                detail, fix, severity = str(item or '').strip(), '', 'medium'
            if not detail or severity in {'low', 'info', 'none'}:
                continue
            if severity not in {'high', 'critical', 'medium'}:
                severity = 'medium'
            records.append({
                'shot_id': shot_id, 'scene': scene, 'severity': severity,
                'issue': detail,
                'fix': fix or 'Inspect the take and resolve the concern before approving the cut.',
                'action': 'Resolve visual issue',
            })
    by_id = {str(shot.get('id', '')): shot for shot in included}
    visible = []
    for item in records:
        shot = by_id.get(str(item.get('shot_id', '')))
        source = {
            'shot_id': item.get('shot_id', ''),
            'output_path': shot.get('output_path', '') if shot else '',
            'severity': item.get('severity', 'medium'),
            'issue': item.get('issue', ''),
            'fix': item.get('fix', ''),
        }
        item['issue_id'] = hashlib.sha256(json.dumps(source, sort_keys=True, ensure_ascii=False, separators=(',', ':')).encode('utf-8')).hexdigest()[:16]
        raw_acceptances = shot.get('review_acceptances', []) if shot else []
        if isinstance(raw_acceptances, str):
            raw_acceptances = [raw_acceptances]
        accepted = set(str(value) for value in (raw_acceptances or []))
        if item.get('action') == 'Resolve visual issue' and item['issue_id'] in accepted:
            continue
        visible.append(item)
    return visible


def _cut_issue_records(value):
    if not value:
        return []
    project, episode = load(value)
    return _cut_issue_records_for_episode(project, episode)


def review_issue_choices(value):
    """Build the small action picker from the current exception queue."""
    issues = _cut_issue_records(value) if value else []
    options = [
        (f'{item.get("shot_id") or "Episode"} · {str(item.get("issue", ""))[:72]}', item.get('issue_id'))
        for item in issues if item.get('issue_id')
    ]
    return gr.Dropdown(choices=options, value=options[0][1] if options else None)


def resolve_review_issue(value, issue_id, action):
    """Accept, prepare, or open one issue without exposing provider details."""
    if not value or not issue_id:
        raise ValueError('Choose an open review issue first.')
    action = str(action or '').strip()
    if action not in REVIEW_ISSUE_ACTIONS:
        raise ValueError('Choose a valid review issue action.')
    issues = _cut_issue_records(value)
    issue = next((item for item in issues if item.get('issue_id') == issue_id), None)
    if not issue:
        raise ValueError('That review issue is already resolved. Refresh the Review queue.')
    shot_id = str(issue.get('shot_id', '') or '')
    if not shot_id:
        raise ValueError('This episode-level issue must be fixed in the advanced shot board.')
    path, episode = load(value)
    shot = next((item for item in episode.get('shots', []) if item.get('id') == shot_id), None)
    if not shot:
        raise ValueError('That shot no longer exists. Refresh the studio.')
    if action == 'Accept AI issue':
        if issue.get('action') != 'Resolve visual issue':
            raise ValueError('Only saved AI visual issues can be accepted. Resolve the render or take decision first.')
        accepted = list(shot.get('review_acceptances', []) or [])
        if issue_id not in accepted:
            accepted.append(issue_id)
        shot['review_acceptances'] = accepted
        message = f'Accepted the AI flag for {shot_id}. The decision is saved with this cut.'
    elif action == 'Prepare regeneration':
        shot.update(status='ready', stale_reason='Review issue selected for regeneration.', last_error='', review_rating='Unrated', review_notes='')
        shot.pop('visual_review', None)
        message = f'{shot_id} is ready to regenerate. Its previous take remains in history.'
    else:
        message = f'{shot_id} selected. Advanced shot tools are open for editing.'
    core.save_episode(path, episode)
    if action == 'Edit shot':
        style, column = advanced_review_tools_visibility(True)
    else:
        style, column = gr.skip(), gr.skip()
    return message, shot_id, style, column


def review_issue_queue_html(value):
    """Render the exception-first Review surface and cut approval state."""
    value = value or startup_episode_key()
    if not value:
        return '<section class="story-package-card is-empty"><div><span>REVIEW QUEUE</span><h3>Create an episode first</h3><p>Finished shots and AI-found exceptions will appear here.</p></div></section>'
    _, episode = load(value)
    issues = _cut_issue_records(value)
    approval, approved = _cut_approval(episode)
    if not issues and approved:
        return '<section class="story-package-card is-approved"><div><span>CUT APPROVED</span><h3>No open review issues</h3><p>The current included shots match your approval. You can deliver the episode from Export.</p></div></section>'
    if not issues and approval.get('approved_at') and not approved:
        return '<section class="story-package-card is-review"><div><span>REVIEW QUEUE · CHANGED</span><h3>Approve the cut again</h3><p>The included shots changed after the last approval. Review the current screening room, then approve the cut again.</p></div></section>'
    if not issues:
        return '<section class="story-package-card is-review"><div><span>REVIEW QUEUE · READY</span><h3>Approve the cut when ready</h3><p>All included shots have finished takes and no saved exceptions. Review the screening room, then approve the cut.</p></div></section>'
    rows = []
    for item in issues[:24]:
        severity = html.escape(str(item.get('severity', 'medium')).upper())
        shot = html.escape(str(item.get('shot_id') or 'Episode'))
        scene = html.escape(str(item.get('scene') or ''))
        issue = html.escape(str(item.get('issue') or 'Needs attention'))
        fix = html.escape(str(item.get('fix') or 'Review this item before approving the cut.'))
        rows.append(
            f'<li><div><strong>{shot}</strong><span class="review-issue-scene">{scene}</span>'
            f'<span class="review-issue-severity">{severity}</span></div><p>{issue}</p><small>{fix}</small></li>'
        )
    approval_note = 'Resolve these items, then approve the cut.' if not approved else 'The cut changed after approval; resolve the current items and approve it again.'
    return (
        '<section class="review-issue-queue">'
        '<div class="review-issue-heading"><div><span>REVIEW BY EXCEPTION</span>'
        f'<h3>{len(issues)} open issue(s)</h3><p>{html.escape(approval_note)}</p></div>'
        '<span class="review-issue-count">NEXT ACTION</span></div>'
        '<ol>' + ''.join(rows) + '</ol></section>'
    )


def cut_approval_status_text(value):
    """Return the one plain-language action beside the Review gate."""
    value = value or startup_episode_key()
    if not value:
        return 'Choose or create an episode before reviewing the cut.'
    _, episode = load(value)
    issues = _cut_issue_records(value)
    approval, approved = _cut_approval(episode)
    if issues:
        return f'Resolve {len(issues)} review issue(s), then approve the cut.'
    if approved:
        return 'Cut approved. You can create the YouTube delivery package in Export.'
    if approval.get('approved_at'):
        return 'The cut changed after approval. Review the current screening room and approve it again.'
    return 'All included shots are ready. Review the screening room, then approve the cut.'


def approve_cut(value):
    """Persist the third approval gate once the exception queue is clear."""
    if not value:
        raise ValueError('Choose an episode first.')
    issues = _cut_issue_records(value)
    if issues:
        raise ValueError(f'Fix {len(issues)} review issue(s) before approving the cut.')
    path, episode = load(value)
    workflow = episode.setdefault('workflow', {})
    approvals = workflow.setdefault('approvals', {})
    approvals['cut'] = {
        'version': 1,
        'approved_at': core.now_iso(),
        'signature': _cut_signature(episode),
        'issue_count': 0,
    }
    core.save_episode(path, episode)
    return review_issue_queue_html(value), 'Cut approved. Next: open Export to create the YouTube delivery package.'


def _episode_stage_snapshot(value):
    """Return the small creative state model used by Home.

    The default experience deliberately speaks in creative stages. Provider,
    queue, and render details remain available in Settings & diagnostics.
    """
    value = value or startup_episode_key()
    if not value:
        return {
            'title': 'Start your first episode',
            'subtitle': 'Describe the story you want to make. Drama Studio will build the production plan.',
            'action': 'Start a new episode',
            'workspace': 'home',
            'progress': 0,
            'stages': [
                ('Story', False, 'Waiting'),
                ('Cast & style', False, 'Waiting'),
                ('Production', False, 'Waiting'),
                ('Review', False, 'Waiting'),
                ('Export', False, 'Waiting'),
            ],
        }

    project, episode = load(value)
    metadata = episode.get('metadata', {}) if isinstance(episode.get('metadata', {}), dict) else {}
    title = str(metadata.get('title', 'Untitled episode') or 'Untitled episode')
    script = episode.get('script', {}) if isinstance(episode.get('script', {}), dict) else {}
    scenes = script.get('scenes', []) if isinstance(script.get('scenes', []), list) else []
    scene_count = len(scenes) or (1 if str(script.get('text', '') or '').strip() else 0)
    shots = sorted(
        [item for item in episode.get('shots', []) if isinstance(item, dict) and not item.get('archived', False)],
        key=lambda item: (item.get('order', 0), item.get('id', '')),
    )
    included = [item for item in shots if item.get('include_in_cut', True)]
    rendered = [item for item in included if str(item.get('status', '') or '').casefold() == 'rendered']
    characters = episode.get('characters', {}) if isinstance(episode.get('characters', {}), dict) else {}
    reference_count = sum(
        len(item.get('reference_images', []) or []) or (1 if item.get('reference_image') else 0)
        for item in characters.values() if isinstance(item, dict)
    )
    unrated = sum(str(item.get('review_rating', 'Unrated') or 'Unrated') == 'Unrated' for item in shots)
    exports = episode.get('exports', {}) if isinstance(episode.get('exports', {}), dict) else {}
    final_video = str(exports.get('final_video', '') or '').strip()
    exported = bool(final_video and (project / final_video).is_file())

    story_built = bool(scene_count and shots)
    _, story_ready = _story_approval(episode)
    cast_style_state = _cast_style_state(episode)
    _, cast_style_approved = _cast_style_approval(episode)
    cast_material_ready = cast_style_state['ready']
    cast_ready = bool(cast_material_ready and cast_style_approved)
    production_ready = bool(included and len(rendered) == len(included))
    cut_approval, cut_approved = _cut_approval(episode)
    cut_issues = _cut_issue_records_for_episode(project, episode)
    review_ready = bool(shots and not cut_issues and cut_approved)
    stages = [
        ('Story', story_ready, ('Approved' if story_ready else f'{scene_count} scene(s) · {len(shots)} shot(s)')),
        ('Cast & style', cast_ready, ('Approved' if cast_ready else f'{len(characters)} character(s) · {reference_count} reference(s)')),
        ('Production', production_ready, f'{len(rendered)}/{len(included)} shots ready'),
        ('Review', review_ready, 'Cut approved' if review_ready else f'{len(cut_issues)} issue(s) to resolve'),
        ('Export', exported, 'Delivery ready' if exported else 'Waiting for approved cut'),
    ]

    if not story_built:
        action, workspace = 'Build episode plan', 'create'
        subtitle = 'Turn the premise into a screenplay, cast list, and shot plan.'
    elif not story_ready:
        action, workspace = 'Review story package', 'create'
        subtitle = 'Review the screenplay, cast suggestions, look, and shot plan before approving them.'
    elif not cast_material_ready:
        action, workspace = 'Finish cast and style', 'characters'
        subtitle = 'Approve character references and the visual identity before rendering.'
    elif not cast_style_approved:
        action, workspace = 'Approve cast and style', 'characters'
        subtitle = 'The cast and visual direction are ready for your second approval checkpoint.'
    elif not production_ready:
        remaining = max(0, len(included) - len(rendered))
        action, workspace = 'Generate episode', 'create'
        subtitle = f'{remaining} included shot(s) still need a finished take. Drama Studio will render and assemble them for you.'
    elif cut_issues:
        action, workspace = 'Review the episode', 'review'
        subtitle = f'Resolve {len(cut_issues)} review issue(s), then approve the cut.'
    elif not cut_approved:
        action, workspace = 'Approve cut', 'review'
        subtitle = 'All included shots are ready. Review the screening room, then approve the cut.'
    elif not exported:
        action, workspace = 'Export episode', 'export'
        subtitle = 'The cut is ready for the YouTube delivery package.'
    else:
        action, workspace = 'Open finished episode', 'export'
        subtitle = 'The latest delivery is ready. You can review it or create the next episode.'

    ready_count = sum(1 for _, ready, _ in stages if ready)
    return {
        'title': title,
        'subtitle': subtitle,
        'action': action,
        'workspace': workspace,
        'progress': int(round(ready_count / len(stages) * 100)),
        'stages': stages,
    }


def home_view(value):
    """Render the simplified Home summary, action label, and stage rail."""
    state = _episode_stage_snapshot(value)
    title = html.escape(str(state['title']))
    subtitle = html.escape(str(state['subtitle']))
    action = html.escape(str(state['action']))
    progress = int(state['progress'])
    summary = (
        '<section class="home-hero">'
        '<div class="home-kicker">YOUR CURRENT EPISODE</div>'
        f'<h2>{title}</h2>'
        f'<div class="home-next">Next: {action}</div>'
        f'<p>{subtitle}</p>'
        f'<div class="home-meter" aria-label="Episode progress {progress} percent">'
        f'<span style="width:{progress}%"></span></div>'
        f'<div class="home-percent">{progress}% through the creative workflow</div>'
        '</section>'
    )
    stage_cards = []
    for name, ready, detail in state['stages']:
        stage_cards.append(
            f'<div class="home-stage {"is-ready" if ready else "is-waiting"}">'
            f'<span class="home-stage-mark">{"✓" if ready else "·"}</span>'
            f'<div><strong>{html.escape(str(name))}</strong>'
            f'<small>{html.escape(str(detail))}</small></div></div>'
        )
    stage_rail = '<div class="home-stage-rail">' + ''.join(stage_cards) + '</div>'
    return summary, str(state['action']), stage_rail


def next_home_workspace(value):
    """Return the stable tab id for Home's single next-action button."""
    return str(_episode_stage_snapshot(value).get('workspace', 'home'))


def _guided_generation_readiness(value):
    """Return whether the one-click episode run can be offered safely."""
    value = value or startup_episode_key()
    if not value:
        return False, 'Create an episode first.', False
    try:
        _, episode = load(value)
    except (OSError, ValueError, KeyError, TypeError):
        return False, 'Choose an episode before generating it.', False
    _, story_approved = _story_approval(episode)
    if not story_approved:
        return False, 'Approve the story package in Create before generating the episode.', False
    _, cast_style_approved = _cast_style_approval(episode)
    if not cast_style_approved:
        return False, 'Approve cast & style in Characters before generating the episode.', False
    if _episode_stage_snapshot(value).get('action') != 'Generate episode':
        return False, 'This episode is already in review or delivery. Use Home for the next step.', False
    active_states = {'running', 'pausing', 'paused', 'stopping'}
    active = any(
        isinstance(item, dict)
        and str(item.get('kind', '') or '').casefold() == 'production_pipeline'
        and str(item.get('status', '') or '').casefold() in active_states
        for item in (episode.get('batch_runs', []) or [])
    )
    if active:
        return False, 'Episode generation is already running. Follow progress in the job bar.', True
    return True, 'Ready to generate the approved episode. Existing completed shots will be reused.', False


def guided_generation_state(value):
    """Hydrate the simple Create action without exposing pipeline settings."""
    ready, message, active = _guided_generation_readiness(value)
    return (
        gr.Button(value='Generate episode', visible=bool(ready), interactive=bool(ready and not active)),
        gr.Textbox(value=message, visible=bool(ready)),
    )


def guided_generation_options_state(value):
    """Reveal optional storyboard and visual-review stages only when unlocked."""
    ready, _, active = _guided_generation_readiness(value)
    visible = bool(ready and not active)
    return (
        gr.Checkbox(visible=visible),
        gr.Checkbox(visible=visible),
    )


def shared_job_bar_html(value):
    """Show one persistent, plain-language status bar for all long AI work."""
    value = value or startup_episode_key()
    if not value:
        return (
            '<div class="studio-job-bar is-idle"><span class="job-dot"></span>'
            '<div><strong>AI production is ready</strong><small>Create an episode to begin.</small></div></div>'
        )
    try:
        project, episode = load(value)
    except (OSError, ValueError, KeyError, TypeError):
        return (
            '<div class="studio-job-bar is-warning"><span class="job-dot"></span>'
            '<div><strong>Episode needs attention</strong><small>Choose another episode or open diagnostics.</small></div></div>'
        )

    runs = [item for item in (episode.get('batch_runs', []) or []) if isinstance(item, dict)]
    active_states = {'running', 'pausing', 'paused', 'stopping'}
    active_run = next(
        (
            item for item in reversed(runs)
            if str(item.get('kind', '') or '').casefold() in {'production_pipeline', 'story_package'}
            and str(item.get('status', '') or '').casefold() in active_states
        ),
        None,
    )
    if active_run is None:
        active_run = next(
            (item for item in reversed(runs) if str(item.get('status', '') or '').casefold() in active_states),
            None,
        )
    stale_parent_run = None
    if (
        active_run
        and str(active_run.get('kind', '') or '').casefold() in {'production_pipeline', 'story_package'}
        and str(active_run.get('started_at', '') or '').strip()
    ):
        if not _parent_run_is_live(project, active_run.get('id', '')):
            # A previous UI process left this parent active. Keep the record
            # untouched until the user chooses Resume, where saved outputs are
            # verified and provider jobs are reconciled explicitly.
            stale_parent_run = active_run
            active_run = None
    jobs = ORCHESTRATOR.list_jobs(project)[:25]
    active_job = next(
        (item for item in jobs if str(item.get('status', '') or '').casefold() in {'queued', 'running', 'retrying'}),
        None,
    )

    if stale_parent_run:
        raw_stage = str(stale_parent_run.get('stage', '') or stale_parent_run.get('kind', 'production')).replace('_', ' ').strip()
        stage = raw_stage.title() or 'Production'
        current = str(stale_parent_run.get('current_shot', '') or stale_parent_run.get('current_item', '') or '').strip()
        detail = f'Previous session ended during {stage.lower()}. Choose Resume after recovery checks.'
        if current:
            detail += f' Last item: {current}.'
        return (
            '<div class="studio-job-bar is-warning"><span class="job-dot"></span>'
            '<div class="job-copy"><strong>Restart recovery available</strong>'
            f'<small>{html.escape(detail[:220])}</small></div>'
            '<span class="job-state">Resume available</span></div>'
        )
    if active_run:
        raw_stage = str(active_run.get('stage', '') or active_run.get('kind', 'production')).replace('_', ' ').strip()
        stage = raw_stage.title() or 'Production'
        current = str(active_run.get('current_shot', '') or active_run.get('current_item', '') or '').strip()
        targets = active_run.get('shot_ids', []) or active_run.get('item_ids', []) or []
        completed = active_run.get('completed_shots', []) or active_run.get('completed_items', []) or []
        total = len(targets)
        done = len(completed)
        percent = int(round(done / total * 100)) if total else 10
        state = str(active_run.get('status', 'running') or 'running').replace('_', ' ').title()
        detail = f'{done}/{total} complete' if total else state
        if str(active_run.get('kind', '') or '').casefold() == 'production_pipeline':
            settings = active_run.get('settings', {}) if isinstance(active_run.get('settings', {}), dict) else {}
            expected_stages = ['dialogue_audio', 'video_render', 'export']
            if bool(settings.get('generate_visual_review')):
                expected_stages.insert(-1, 'visual_review')
            if bool(settings.get('generate_storyboards')):
                expected_stages.insert(0, 'storyboard_generation')
            stage_results = active_run.get('stage_results', {}) if isinstance(active_run.get('stage_results', {}), dict) else {}
            finished_stages = sum(
                isinstance(stage_results.get(name), dict)
                and str(stage_results.get(name, {}).get('status', '') or '').casefold() in {'completed', 'skipped'}
                for name in expected_stages
            )
            child_run = next(
                (
                    item for item in reversed(runs)
                    if item is not active_run
                    and str(item.get('status', '') or '').casefold() in active_states
                    and str(item.get('kind', '') or '').casefold() != 'production_pipeline'
                ),
                None,
            )
            child_targets = (child_run or {}).get('shot_ids', []) or (child_run or {}).get('item_ids', []) or []
            child_completed = (child_run or {}).get('completed_shots', []) or (child_run or {}).get('completed_items', []) or []
            child_total = len(child_targets)
            child_done = len(child_completed)
            if child_total:
                detail = f'{finished_stages}/{len(expected_stages)} stages · {child_done}/{child_total} items'
                percent = int(round((finished_stages + (child_done / child_total)) / len(expected_stages) * 100))
                child_current = str(child_run.get('current_shot', '') or child_run.get('current_item', '') or '').strip()
                if child_current:
                    current = child_current
            else:
                detail = f'{finished_stages}/{len(expected_stages)} stages'
                percent = int(round(finished_stages / len(expected_stages) * 100))
            stage_record = stage_results.get(str(active_run.get('stage', '') or ''), {})
            if isinstance(stage_record, dict) and stage_record.get('message') and not child_total:
                detail += f' · {str(stage_record.get("message", ""))[:120]}'
        if current:
            detail += f' · {current}'
        return (
            '<div class="studio-job-bar is-working"><span class="job-dot"></span>'
            f'<div class="job-copy"><strong>{html.escape(stage)}</strong><small>{html.escape(detail)}</small></div>'
            f'<div class="job-meter"><span style="width:{max(4, min(100, percent))}%"></span></div>'
            f'<span class="job-state">{html.escape(state)}</span></div>'
        )
    if active_job:
        kind = str(active_job.get('kind', 'AI task') or 'AI task').replace('_', ' ').title()
        detail = str(active_job.get('message', '') or 'The current AI task is running locally.')
        return (
            '<div class="studio-job-bar is-working"><span class="job-dot"></span>'
            f'<div class="job-copy"><strong>{html.escape(kind)}</strong><small>{html.escape(detail)}</small></div>'
            '<div class="job-meter"><span style="width:18%"></span></div><span class="job-state">Working</span></div>'
        )

    latest_run = runs[-1] if runs else None
    if latest_run and str(latest_run.get('status', '') or '').casefold() in {'failed', 'interrupted'}:
        message = str(latest_run.get('error', '') or latest_run.get('message', '') or 'Open diagnostics for the recovery action.')
        resumable = str(latest_run.get('kind', '') or '').casefold() == 'production_pipeline' and bool(latest_run.get('settings'))
        state = 'Resume available' if resumable else 'Fix available'
        return (
            '<div class="studio-job-bar is-warning"><span class="job-dot"></span>'
            '<div class="job-copy"><strong>Production needs attention</strong>'
            f'<small>{html.escape(message[:180])}</small></div><span class="job-state">{state}</span></div>'
        )
    return (
        '<div class="studio-job-bar is-idle"><span class="job-dot"></span>'
        '<div class="job-copy"><strong>AI production is idle</strong>'
        '<small>Your episode is saved. Use the highlighted next action when you are ready.</small></div>'
        '<span class="job-state">Ready</span></div>'
    )


def _shot_strip_thumbnail(project, shot):
    """Return a small embedded storyboard/review frame for a shot card."""
    candidates = []
    storyboard = str(shot.get('storyboard_path', '') or '').strip()
    if storyboard:
        candidates.append(storyboard)
    review = shot.get('visual_review', {}) if isinstance(shot.get('visual_review', {}), dict) else {}
    frame = str(review.get('frame_path', '') or '').strip()
    if frame:
        candidates.append(frame)
    for raw in candidates:
        path = Path(raw).expanduser()
        if not path.is_absolute():
            path = project / path
        if not path.is_file():
            continue
        try:
            with Image.open(path) as source:
                image = ImageOps.exif_transpose(source).convert('RGB')
                image.thumbnail((320, 168), Image.Resampling.LANCZOS)
                buffer = BytesIO()
                image.save(buffer, format='JPEG', quality=82, optimize=True)
                return 'data:image/jpeg;base64,' + base64.b64encode(buffer.getvalue()).decode('ascii')
        except (OSError, ValueError):
            continue
    return ''


def shot_strip_html(value, selected=None):
    """Render a visual, read-only shot strip for fast episode review."""
    value = value or startup_episode_key()
    if not value:
        return '<div style="padding:16px;border:1px dashed #475569;border-radius:12px;color:#94a3b8">Choose an episode to view its shot strip.</div>'
    project, episode = load(value)
    shots = sorted(
        [item for item in episode.get('shots', []) if isinstance(item, dict) and not item.get('archived', False)],
        key=lambda item: (item.get('order', 0), item.get('id', '')),
    )
    if not shots:
        return '<div style="padding:16px;border:1px dashed #475569;border-radius:12px;color:#94a3b8">No active shots yet. Build coverage in Story &amp; Queue.</div>'
    colors = {'rendered': ('#14532d', '#4ade80'), 'ready': ('#1e3a8a', '#93c5fd'), 'draft': ('#334155', '#cbd5e1'), 'error': ('#7f1d1d', '#fb7185')}
    cards = []
    for index, shot in enumerate(shots, start=1):
        shot_id = str(shot.get('id', f'shot_{index:03d}'))
        state = str(shot.get('status', 'draft') or 'draft').casefold()
        fill, border = colors.get(state, ('#334155', '#cbd5e1'))
        is_selected = str(selected or '') == shot_id
        thumb = _shot_strip_thumbnail(project, shot)
        if thumb:
            media = f'<img src="{thumb}" alt="Shot {html.escape(shot_id)} storyboard" style="width:100%;height:132px;object-fit:cover;border-radius:8px;background:#0f172a" />'
        else:
            media = f'<div style="height:132px;border-radius:8px;background:#0f172a;display:flex;align-items:center;justify-content:center;color:#64748b;font-size:12px">No planning frame</div>'
        dialogue = str(shot.get('dialogue', '') or '').strip()
        dialogue = (dialogue[:76] + '…') if len(dialogue) > 76 else dialogue
        review_rating = str(shot.get('review_rating', 'Unrated') or 'Unrated')
        cut = 'In cut' if shot.get('include_in_cut', True) else 'Coverage only'
        duration = float(shot.get('duration_seconds', 0) or 0)
        style = f'border:2px solid {border};' if is_selected else 'border:1px solid #334155;'
        cards.append(
            f'<article style="{style}background:#111827;border-radius:12px;padding:10px;min-width:220px;flex:1 1 220px;max-width:320px">'
            f'{media}'
            f'<div style="display:flex;justify-content:space-between;gap:8px;align-items:baseline;margin-top:8px">'
            f'<strong style="color:#f8fafc">{index:02d} · {html.escape(shot_id)}</strong>'
            f'<span style="color:{border};font-size:11px;font-weight:700">{html.escape(state.title())}</span></div>'
            f'<div style="color:#cbd5e1;font-size:12px;margin-top:4px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis">{html.escape(str(shot.get("scene", "Untitled scene")))}</div>'
            f'<div style="color:#94a3b8;font-size:11px;margin-top:5px">{duration:.1f}s · {html.escape(cut)} · Review: {html.escape(review_rating)}</div>'
            f'<div style="color:#e2e8f0;font-size:12px;margin-top:6px;min-height:30px">{html.escape(dialogue or "No spoken line")}</div>'
            '</article>'
        )
    rendered = sum(str(item.get('status', '')).casefold() == 'rendered' for item in shots)
    return (
        '<div style="background:#0f172a;border:1px solid #334155;border-radius:14px;padding:14px;font-family:system-ui,-apple-system,Segoe UI,sans-serif">'
        '<div style="display:flex;justify-content:space-between;align-items:baseline;gap:12px;margin-bottom:10px">'
        '<strong style="font-size:16px;color:#f8fafc">Visual shot strip</strong>'
        f'<span style="font-size:12px;color:#94a3b8">{rendered}/{len(shots)} rendered · {len(shots)} active shots</span></div>'
        f'<div style="display:flex;flex-wrap:wrap;gap:10px">{"".join(cards)}</div>'
        '<div style="font-size:11px;color:#64748b;margin-top:10px">Select a shot below to edit its direction, takes, voice, and camera recipe. Cards show saved storyboard or review evidence when available.</div>'
        '</div>'
    )


def episode_library(value=None):
    """Return a season-level slate for the Overview tab."""
    active = str(value or '')
    rows = []
    for title, key in choices():
        _, ep = load(key)
        metadata = ep.get('metadata', {})
        shots = sorted(ep.get('shots', []), key=lambda item: item.get('order', 0))
        included = [shot for shot in shots if shot.get('include_in_cut', True)]
        rendered = sum(shot.get('status') == 'rendered' for shot in shots)
        included_rendered = sum(shot.get('status') == 'rendered' for shot in included)
        fps = float(ep.get('workflow', {}).get('fps', 24) or 24)
        planned_seconds = sum(float(shot.get('frames', 0) or 0) for shot in included) / fps
        season = int(metadata.get('season', 1) or 1)
        episode_number = int(metadata.get('episode', 1) or 1)
        status = 'Ready' if included and included_rendered == len(included) else ('In progress' if shots else 'Draft')
        template = ep.get('metadata', {}).get('template_source', {}) or {}
        template_title = str(template.get('title', '') or '')
        updated = str(ep.get('updated_at', '') or '')[:19].replace('T', ' ')
        rows.append([
            f'S{season:02d}E{episode_number:02d}',
            title,
            'Active' if key == active else status,
            f'{rendered}/{len(shots)}',
            f'{included_rendered}/{len(included)}',
            f'{planned_seconds / 60:.1f} / {float(metadata.get("target_minutes", 60) or 60):.1f} min',
            template_title or 'Original',
            updated,
        ])
    rows.sort(key=lambda row: (int(row[0][1:3]), int(row[0][4:6]), str(row[1]).casefold()))
    ready = sum(row[2] in {'Ready', 'Active'} and row[4].split('/')[0] == row[4].split('/')[1] and row[4] != '0/0' for row in rows)
    return rows, f'{len(rows)} episode(s) in the series library · {ready} cut-ready.'


def episode_library_cards_html(value=None):
    """Render recent work as calm read-only cards instead of a dense table."""
    active = str(value or startup_episode_key() or '')
    rows, _ = episode_library(active)
    if not rows:
        return '<div class="episode-card-empty">No episodes yet. Open “Start a new episode” above.</div>'
    cards = []
    for row in rows[-6:]:
        code, title, status, rendered, included, runtime, _, updated = (list(row) + [''] * 8)[:8]
        selected = str(status) == 'Active'
        cards.append(
            f'<article class="episode-card {"is-active" if selected else ""}">'
            f'<div><span>{html.escape(str(code))}</span><strong>{html.escape(str(title))}</strong></div>'
            f'<b>{"Current" if selected else html.escape(str(status))}</b>'
            f'<small>{html.escape(str(rendered))} rendered · {html.escape(str(included))} in cut · {html.escape(str(runtime))}</small>'
            f'<time>{html.escape(str(updated))}</time>'
            '</article>'
        )
    return '<div class="episode-card-grid">' + ''.join(cards) + '</div>'


def runtime_diagnostics():
    """Check the local renderer prerequisites without loading the video model."""
    root = Path(getattr(core, 'RENDER_ROOT', ''))
    checks = []

    def add(label, ok, detail):
        checks.append([label, 'Ready' if ok else 'Needs setup', str(detail)])

    add('LTX runtime folder', root.is_dir(), root if root else 'No runtime path configured')
    python = root / '.venv' / 'Scripts' / 'python.exe'
    add('Python environment', python.is_file(), python)
    add('Wan2GP entrypoint', (root / 'wgp.py').is_file(), root / 'wgp.py')
    add('Drama config', (root / 'drama-config').exists(), root / 'drama-config')
    add('FFmpeg', (root / 'ffmpeg_bins' / 'ffmpeg.exe').is_file(), root / 'ffmpeg_bins' / 'ffmpeg.exe')
    add('FFprobe', (root / 'ffmpeg_bins' / 'ffprobe.exe').is_file(), root / 'ffmpeg_bins' / 'ffprobe.exe')

    enabled_models = [item for item in ORCHESTRATOR.registry.get('models', []) if isinstance(item, dict) and item.get('enabled', False)]
    license_results = [license_metadata_check(item) for item in enabled_models]
    missing_licenses = [str(item.get('label', item.get('id', 'model'))) for item, (ok, _) in zip(enabled_models, license_results) if not ok]
    if missing_licenses:
        add('License metadata', False, 'Review: ' + ', '.join(missing_licenses))
    else:
        add('License metadata', True, f'{len(enabled_models)} enabled model(s) have registry license metadata')

    nvidia = shutil.which('nvidia-smi')
    if not nvidia:
        add('GPU probe', False, 'nvidia-smi was not found on PATH')
    else:
        try:
            result = subprocess.run(
                [nvidia, '--query-gpu=name,memory.total,memory.used', '--format=csv,noheader,nounits'],
                capture_output=True,
                text=True,
                timeout=4,
                check=False,
            )
            detail = result.stdout.strip().splitlines()[0] if result.returncode == 0 and result.stdout.strip() else (result.stderr.strip() or 'nvidia-smi returned no GPU data')
            add('GPU probe', result.returncode == 0 and bool(result.stdout.strip()), detail)
        except (OSError, subprocess.SubprocessError) as exc:
            add('GPU probe', False, exc)

    ready = sum(row[1] == 'Ready' for row in checks)
    required = len(checks)
    healthy = all(row[1] == 'Ready' for row in checks)
    status = f'Runtime ready · {ready}/{required} checks passed.' if healthy else f'Runtime needs setup · {ready}/{required} checks passed.'
    return checks, status


def orchestration_diagnostics(value=None):
    """Show the model registry and GPU scheduler state without starting a job."""
    endpoint = ''
    if value:
        try:
            _, episode = load(value)
            ai = episode.get('ai', {}) if isinstance(episode.get('ai', {}), dict) else {}
            endpoint = str(ai.get('endpoint', ''))
        except (OSError, ValueError, KeyError, TypeError):
            endpoint = ''
    snapshot = ORCHESTRATOR.status(endpoint=endpoint)
    health = ORCHESTRATOR.provider_health(
        lmstudio_endpoint=endpoint,
        render_root=getattr(core, 'RENDER_ROOT', None),
    )
    active = snapshot.get('active_job') or {}
    policy = snapshot.get('resource_policy') or {}
    storage = snapshot.get('storage_policy') or {}
    gpu = snapshot.get('gpu') or {}
    providers = snapshot.get('registered_models') or []
    health_rows = health.get('providers') or []
    enabled_health = [item for item in health_rows if item.get('enabled')]
    ready_health = [item for item in enabled_health if item.get('ready')]
    installed_paths = [item for item in inspect_paths(include_size=False) if item.get('installed')]
    managed_models = [item for item in inspect_paths(include_size=False) if item.get('managed_externally') and item.get('model_id')]
    managed_ready = sum(1 for item in enabled_health if item.get('runtime') == 'lmstudio' and item.get('ready'))
    provider_summary = '; '.join(
        f"{item.get('role', 'provider')}: {item.get('label', item.get('id', ''))}"
        + ('' if item.get('enabled') else ' [staged]')
        for item in providers
    )
    rows = [
        ['Scheduler', 'Busy' if snapshot.get('busy') else 'Ready',
         f"{active.get('role', 'no active job')} · {active.get('id', 'one heavy job at a time')}"],
        ['GPU probe', 'Ready' if gpu.get('available') else 'Needs setup', gpu.get('detail', '')],
        ['LM Studio switching', 'Ready' if snapshot.get('lmstudio_cli') else 'Manual fallback',
         'Automatic unload/restore is available.' if snapshot.get('lmstudio_cli') else 'Install the LM Studio lms CLI for automatic unload/restore.'],
        ['Model registry', f"{snapshot.get('model_count', 0)} models", snapshot.get('registry_path', '')],
        ['Registered providers', 'Available' if providers else 'Needs setup', provider_summary],
        ['Resource policy', 'One heavy job',
         f"auto-switch={bool(policy.get('auto_switch_models', True))} · restore-writer={bool(policy.get('restore_previous_writer', True))}"],
        ['Storage plan', 'Staged downloads',
         f"first milestone ≈ {storage.get('recommended_first_milestone_gb', '?')} GB · preserve {storage.get('preserve_free_disk_gb', 25)} GB free"],
        ['Runtime readiness', f"{len(ready_health)}/{len(enabled_health)} ready",
         '; '.join(f"{item.get('label', item.get('model_id', 'provider'))}: {item.get('state', 'unknown')}" for item in enabled_health)],
        ['Local model paths', f"{len(installed_paths)} installed",
         'model_paths.json records the local folders and pinned Hub revisions.'],
        ['Provider-managed models', f"{managed_ready}/{len(managed_models)} available",
         'LM Studio owns the writer and review model files; the health probe verifies their exact IDs.'],
    ]
    if snapshot.get('lmstudio_models'):
        rows.append(['Loaded writer models', 'Detected', ', '.join(snapshot['lmstudio_models'])])
    state = 'Orchestrator ready' if not snapshot.get('busy') else f"Running {active.get('role', 'GPU')} job {active.get('id', '')}"
    return rows, state


_WORKFLOW_HANDOFFS = (
    ('Plan', ('writing',), 'LM Studio loads the saved writer before text jobs.'),
    ('Cast', ('identity_consistency',), 'ComfyUI identity tools run under the single GPU gate.'),
    ('Storyboard', ('image_generation_quality', 'image_generation'), 'The selected ComfyUI image pass is released before video work.'),
    ('Voices', ('voice_design', 'voice_clone'), 'Qwen3-TTS is loaded only for the selected voice pass.'),
    ('Render', ('video',), 'Wan2GP/LTX owns the GPU with the saved profile and seed.'),
    ('Review', ('visual_review',), 'LM Studio switches to the vision reviewer, then restores the prior writer.'),
    ('Edit', ('assembly',), 'FFmpeg handles deterministic timing, audio, subtitles, and transitions.'),
    ('Export', ('assembly',), 'FFmpeg writes the delivery master, manifest, and edit decision list.'),
)


def orchestration_handoff_rows(value=None):
    """Show the concrete local provider assigned to each production stage."""
    if not value:
        return [], 'Choose an episode to view the model handoff plan.'
    endpoint = ''
    comfy_endpoint = ''
    try:
        _, episode = load(value)
        ai = episode.get('ai', {}) if isinstance(episode.get('ai', {}), dict) else {}
        comfy = episode.get('comfyui', {}) if isinstance(episode.get('comfyui', {}), dict) else {}
        endpoint = str(ai.get('endpoint', '') or '').strip()
        comfy_endpoint = str(comfy.get('endpoint', '') or '').strip()
    except (OSError, ValueError, KeyError, TypeError):
        pass
    health = ORCHESTRATOR.provider_health(
        lmstudio_endpoint=endpoint,
        comfyui_endpoint=comfy_endpoint,
        render_root=getattr(core, 'RENDER_ROOT', None),
    )
    by_id = {str(item.get('model_id', '')): item for item in health.get('providers', []) if isinstance(item, dict)}
    rows = []
    ready_count = 0
    for stage, roles, switching in _WORKFLOW_HANDOFFS:
        if 'assembly' in roles:
            assembly = health.get('assembly', {}) if isinstance(health.get('assembly', {}), dict) else {}
            state = 'Ready' if assembly.get('ready') else str(assembly.get('state', 'Blocked'))
            model = 'FFmpeg'
            runtime = 'local assembly'
            detail = str(assembly.get('detail', '') or '')
        else:
            models = [item for role in roles for item in ORCHESTRATOR.models(role=role, enabled_only=True)]
            model_labels = [str(item.get('label', item.get('id', ''))) for item in models]
            states = [by_id.get(str(item.get('id', '')), {}) for item in models]
            all_ready = bool(states) and all(bool(item.get('ready')) for item in states)
            state = 'Ready' if all_ready else ('Needs setup' if not states else ', '.join(str(item.get('state', 'Blocked')) for item in states))
            model = ' + '.join(model_labels) or 'No enabled provider'
            runtimes = sorted({str(item.get('runtime', '')) for item in models if str(item.get('runtime', ''))})
            runtime = ' + '.join(runtimes) or 'unconfigured'
            detail = '; '.join(str(item.get('detail', '') or '') for item in states if item.get('detail'))
        if state == 'Ready':
            ready_count += 1
        rows.append([stage, model, runtime, state, switching, detail])
    return rows, f'Model handoff plan · {ready_count}/{len(_WORKFLOW_HANDOFFS)} stages ready.'


def _benchmark_rows(report):
    rows = []
    for shot in report.get('shots', []):
        media = shot.get('media', {}) or {}
        video = media.get('video', {}) or {}
        resolution = f"{video.get('width')}×{video.get('height')}" if video.get('width') and video.get('height') else '—'
        rows.append([
            shot.get('id', ''),
            shot.get('status', ''),
            shot.get('render_seconds', '—'),
            media.get('duration_seconds', '—'),
            resolution,
            'Yes' if media.get('has_audio') else 'No',
            shot.get('error', '') or 'Verified',
        ])
    return rows


def benchmark_snapshot(value):
    """Load the last saved benchmark without inspecting media or mutating data."""
    if not value:
        return [], 'No episode selected.'
    path, _ = load(value)
    report_path = path / 'benchmarks' / 'benchmark-report.json'
    if not report_path.is_file():
        return [], 'No benchmark report yet. Run the media benchmark after a real take.'
    try:
        report = json.loads(report_path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return [], 'The saved benchmark report could not be read. Run it again.'
    summary = report.get('summary', {}) if isinstance(report, dict) else {}
    return _benchmark_rows(report), f"Last benchmark · {summary.get('verified_count', 0)}/{summary.get('rendered_count', 0)} verified · average {summary.get('average_render_seconds', '—')}s · {report_path}"


def provider_benchmark_snapshot(value):
    """Load the saved local-provider readiness benchmark for an episode."""
    if not value:
        return [], 'No episode selected.'
    path, _ = load(value)
    report_path = path / 'benchmarks' / 'provider-benchmark-report.json'
    if not report_path.is_file():
        return [], 'No provider benchmark yet. Run the readiness benchmark before a long render.'
    try:
        report = json.loads(report_path.read_text(encoding='utf-8'))
    except (OSError, json.JSONDecodeError):
        return [], 'The saved provider benchmark could not be read. Run it again.'
    summary = report.get('summary', {}) if isinstance(report, dict) else {}
    status = (
        f"Provider benchmark · {summary.get('ready_provider_count', 0)}/{summary.get('enabled_provider_count', 0)} ready "
        f"· {summary.get('total_probe_milliseconds', '—')} ms · {report_path}"
    )
    return provider_benchmark_rows(report), status


def run_provider_benchmark(value):
    """Probe all enabled providers and save the results to the active episode."""
    if not value:
        return [], 'Choose an episode before running the provider benchmark.'
    path, ep = load(value)
    ai = ep.get('ai', {}) if isinstance(ep.get('ai', {}), dict) else {}
    comfy = ep.get('comfyui', {}) if isinstance(ep.get('comfyui', {}), dict) else {}
    _, _, report = write_provider_benchmark_report(
        path,
        lmstudio_endpoint=str(ai.get('endpoint', '') or '').strip(),
        comfyui_endpoint=str(comfy.get('endpoint', '') or '').strip(),
        render_root=getattr(core, 'RENDER_ROOT', None),
    )
    summary = report['summary']
    return provider_benchmark_rows(report), (
        f"Provider benchmark complete · {summary['ready_provider_count']}/{summary['enabled_provider_count']} ready "
        f"· {summary['total_probe_milliseconds']} ms."
    )


def run_benchmark(value):
    """Inspect existing episode media and save a reproducible benchmark report."""
    if not value:
        return [], 'Choose an episode before running a media benchmark.'
    json_path, _, report = write_benchmark_report(load(value)[0])
    rows = _benchmark_rows(report)
    summary = report.get('summary', {})
    status = (
        f"Benchmark saved · {summary.get('verified_count', 0)}/{summary.get('rendered_count', 0)} rendered take(s) verified · "
        f"average {summary.get('average_render_seconds', '—')}s · report {json_path}"
    )
    return rows, status


def orchestration_job_rows(value):
    """Return the latest persisted provider jobs for the active episode."""
    if not value:
        return [], 'No episode selected.'
    path, _ = load(value)
    jobs = ORCHESTRATOR.list_jobs(path)[:25]
    rows = []
    for job in jobs:
        rows.append([
            job.get('id', ''),
            job.get('kind', ''),
            job.get('role', ''),
            job.get('status', ''),
            job.get('model_label', job.get('model_id', '')),
            job.get('elapsed_seconds') if job.get('elapsed_seconds') is not None else '—',
            job.get('error', '') or '',
            job.get('recovery', '') or '',
        ])
    return rows, f'{len(jobs)} persisted orchestration job(s).'


def orchestration_job_choices(value, current=None):
    """Hydrate the job selector used by retry and cancel controls."""
    if not value:
        return gr.Dropdown(choices=[], value=None)
    path, _ = load(value)
    jobs = ORCHESTRATOR.list_jobs(path)[:50]
    choices = [
        (f"{job.get('status', '')} · {job.get('kind', '')} · {job.get('id', '')}", job.get('id', ''))
        for job in jobs if job.get('id')
    ]
    ids = [item[1] for item in choices]
    selected = current if current in ids else (ids[0] if ids else None)
    return gr.Dropdown(choices=choices, value=selected)


def recover_orchestration_jobs(value):
    """Repair provider jobs left running after the studio closed."""
    if not value:
        raise ValueError('Choose an episode first.')
    path, _ = load(value)
    recovered = ORCHESTRATOR.recover_jobs(path)
    rows, status = orchestration_job_rows(value)
    if recovered:
        status = f'Recovered {len(recovered)} interrupted provider job(s). ' + status
    else:
        status = 'No orphaned provider jobs were found. ' + status
    return rows, status, orchestration_job_choices(value)


def cancel_orchestration_job(value, job_id):
    if not value or not job_id:
        raise ValueError('Choose a persisted provider job first.')
    path, _ = load(value)
    job = ORCHESTRATOR.cancel_job(path, job_id)
    rows, status = orchestration_job_rows(value)
    return rows, f"Job {job_id} is {job.get('status', 'updated')}. {status}", orchestration_job_choices(value, job_id)


def retry_orchestration_job(value, job_id):
    if not value or not job_id:
        raise ValueError('Choose a persisted provider job first.')
    path, _ = load(value)
    previous = ORCHESTRATOR.get_job(path, job_id)
    retry = ORCHESTRATOR.retry_job(path, job_id)
    if _is_replayable_orchestration_job(previous):
        _start_orchestration_replay(value, retry['id'])
        message = f"Started retry {retry.get('id', '')} for {job_id}. The original provider action is running in the background; refresh history for its result."
    else:
        message = f"Queued retry {retry.get('id', '')} for {job_id}. Re-run the original workflow action to execute this queued record."
    rows, status = orchestration_job_rows(value)
    return rows, f"{message} {status}", orchestration_job_choices(value, retry.get('id'))


def _is_replayable_orchestration_job(job):
    kind = str(job.get('kind', '') or '')
    if kind in REPLAYABLE_ORCHESTRATION_KINDS:
        return True
    payload = job.get('payload') if isinstance(job.get('payload'), dict) else {}
    replay = payload.get('replay') if isinstance(payload.get('replay'), dict) else {}
    if kind == 'lmstudio_completion':
        return bool(replay.get('handler'))
    return kind == 'visual_take_review' and replay.get('handler') == 'visual_take_review'


def _replay_orchestration_operation(value, job):
    """Re-run a provider action from its persisted, deterministic payload."""
    payload = job.get('payload') if isinstance(job.get('payload'), dict) else {}
    kind = str(job.get('kind', '') or '')
    if kind == 'lmstudio_completion':
        replay = payload.get('replay') if isinstance(payload.get('replay'), dict) else {}
        handler = str(replay.get('handler', '') or '')
        endpoint = payload.get('endpoint', '')
        model = payload.get('model', '')
        if handler == 'continuity_review':
            return ai_continuity_report(value, endpoint, model)
        if handler == 'editorial_cut_plan':
            return draft_ai_cut_plan(value, endpoint, model)
        if handler == 'story_plan':
            return draft_story_plan_with_ai(value, replay.get('premise', ''), replay.get('target_minutes', 60), endpoint, model)
        if handler == 'screenplay_draft':
            return draft_screenplay_with_ai(value, replay.get('premise', ''), endpoint, model)
        if handler == 'screenplay_expand_from_plan':
            return expand_screenplay_from_plan_with_ai(value, endpoint, model)
        if handler == 'scene_coverage':
            return draft_scene_coverage_with_ai(value, replay.get('scene_id', ''), endpoint, model)
        if handler == 'shot_draft':
            return draft_shot_with_ai(value, replay.get('key', ''), replay.get('character', []), replay.get('location', ''), endpoint, model)
        if handler == 'queue_shot_draft':
            return _draft_single_queue_shot_with_ai(value, replay.get('shot_id', ''), endpoint, model)
        if handler == 'cast_extraction':
            return extract_cast_with_ai(value, endpoint, model)
        if handler == 'visual_bible_draft':
            return draft_visual_bible_with_ai(value, endpoint, model)
        raise ValueError(f'No deterministic replay handler is registered for writing operation {handler or "this job"}.')
    if kind == 'visual_take_review':
        replay = payload.get('replay') if isinstance(payload.get('replay'), dict) else {}
        if replay.get('handler') == 'visual_take_review':
            return ai_visual_review(
                value,
                replay.get('shot_id', ''),
                replay.get('take', 'current'),
                payload.get('endpoint', ''),
                payload.get('model', ''),
                replay.get('focus', 'Continuity and performance'),
            )
        raise ValueError('This visual review predates replay metadata; run visual review again from Review.')
    if kind == 'video_render':
        return generate(value, payload.get('shot_id', ''))
    if kind == 'shot_storyboard':
        return generate_shot_storyboard(
            value,
            payload.get('shot_id', ''),
            payload.get('endpoint', 'http://127.0.0.1:8188'),
            payload.get('checkpoint', 'sd_xl_base_1.0.safetensors'),
            payload.get('identity_mode', 'SDXL baseline'),
        )
    if kind == 'character_reference':
        return generate_character_reference(
            value,
            payload.get('character_id', ''),
            payload.get('prompt', ''),
            payload.get('negative_prompt', ''),
            payload.get('endpoint', 'http://127.0.0.1:8188'),
            payload.get('checkpoint', ''),
            payload.get('width', 768),
            payload.get('height', 768),
            payload.get('seed', -1),
            payload.get('make_primary', True),
            payload.get('identity_mode', 'SDXL baseline'),
        )
    if kind == 'character_voice':
        mode = 'Voice design' if str(payload.get('mode', '')).casefold().startswith('voice_design') else 'Voice clone'
        return generate_character_voice(
            value,
            payload.get('character_id', ''),
            mode,
            payload.get('text', ''),
            payload.get('language', 'English'),
            payload.get('instruction', ''),
            payload.get('model_ref', ''),
            payload.get('reference_audio', ''),
            payload.get('reference_text', ''),
            payload.get('x_vector_only', False),
            payload.get('allow_download', False),
        )
    if kind == 'shot_dialogue_audio':
        return generate_shot_dialogue_audio(value, payload.get('shot_id', ''), payload.get('allow_download', False))
    if kind == 'shot_transcription':
        return transcribe_shot(
            value,
            payload.get('shot_id', ''),
            payload.get('model_ref', ''),
            payload.get('language', 'Auto'),
            payload.get('allow_download', False),
        )
    raise ValueError(f'No deterministic replay handler is registered for {kind or "this job"}.')


def _run_orchestration_replay(value, job_id):
    """Run one persisted retry and record its terminal state."""
    path, _ = load(value)
    job = ORCHESTRATOR.get_job(path, job_id)
    started = time.monotonic()
    ORCHESTRATOR.update_job(path, job_id, status='running', started_at=core.now_iso(), error='', recovery='')
    try:
        result = _replay_orchestration_operation(value, job)
        result_text = str(result[1] if isinstance(result, tuple) and len(result) > 1 else result or '').strip()
        ORCHESTRATOR.update_job(
            path,
            job_id,
            status='completed',
            finished_at=core.now_iso(),
            elapsed_seconds=round(time.monotonic() - started, 2),
            result=result_text[:1000],
        )
    except Exception as exc:
        ORCHESTRATOR.update_job(
            path,
            job_id,
            status='failed',
            finished_at=core.now_iso(),
            elapsed_seconds=round(time.monotonic() - started, 2),
            error=str(exc),
            recovery=recovery_recommendation(exc),
        )
    finally:
        with _REPLAY_THREADS_LOCK:
            _REPLAY_THREADS.pop(job_id, None)


def _start_orchestration_replay(value, job_id):
    """Start a retry once, leaving the browser free to refresh its history."""
    with _REPLAY_THREADS_LOCK:
        existing = _REPLAY_THREADS.get(job_id)
        if existing and existing.is_alive():
            return
        thread = threading.Thread(target=_run_orchestration_replay, args=(value, job_id), daemon=True)
        _REPLAY_THREADS[job_id] = thread
        thread.start()


def shot_preflight(value, key, runtime_rows=None):
    """Validate the selected shot and renderer before consuming GPU time."""
    if not value or not key:
        return [], 'Choose a saved shot before running render preflight.'
    path, ep = load(value)
    shot = next((item for item in ep.get('shots', []) if item.get('id') == key), None)
    if not shot:
        return [], 'That shot no longer exists. Refresh the studio.'
    checks = []

    def add(label, ok, detail):
        checks.append([label, 'Pass' if ok else 'Block', str(detail)])

    # A queue preflight can pass one runtime snapshot through every shot so a
    # long episode does not probe the GPU and installation once per row.
    if runtime_rows is None:
        runtime_rows, _ = runtime_diagnostics()
    for label, status, detail in runtime_rows:
        add(label, status == 'Ready', detail)
    free_gb = shutil.disk_usage(path).free / (1024 ** 3)
    add('Disk space', free_gb >= 25, f'{free_gb:.1f} GB free; at least 25 GB is required before rendering')
    add('Shot direction', bool(str(shot.get('prompt', '')).strip()), 'Prompt and camera direction are saved' if shot.get('prompt') else 'Save the shot direction first')
    add('Archive state', not shot.get('archived', False), 'Shot is active in the production queue' if not shot.get('archived', False) else 'Restore this archived shot before rendering')
    stale_reason = str(shot.get('stale_reason', '') or '').strip()
    if stale_reason:
        add('Shot status', shot.get('status') != 'rendered', f'Re-render required · {stale_reason}')
    else:
        add('Shot status', shot.get('status') != 'rendered', 'Ready for a new render' if shot.get('status') != 'rendered' else 'Use Save shot to create a new take from the current edit')

    character_ids = _character_ids(shot.get('character_ids'))
    add('Cast links', all(item in ep.get('characters', {}) for item in character_ids), 'All selected cast members exist' if character_ids else 'No cast selected; identity consistency will rely on the prompt')
    if shot.get('dialogue', '').strip():
        speaker_id = str(shot.get('speaker_id', '') or '').strip()
        add('Dialogue speaker', bool(speaker_id and speaker_id in character_ids), 'A saved cast member is assigned to the spoken line' if speaker_id in character_ids else 'Assign a selected cast member as the dialogue speaker')

    for character_id in character_ids:
        character = ep.get('characters', {}).get(character_id, {})
        references = character.get('reference_images') or ([character.get('reference_image')] if character.get('reference_image') else [])
        existing = []
        for reference in references:
            reference_path = Path(str(reference))
            if not reference_path.is_absolute():
                reference_path = path / reference_path
            if reference_path.is_file():
                existing.append(reference_path)
        add(f'Reference · {character.get("name", character_id)}', bool(existing), 'Reference board is available' if existing else 'Add a cast reference image before rendering')

    for label, reference in [('Starting frame', shot.get('reference_image', '')), ('Ending frame', shot.get('end_reference', ''))]:
        if not reference:
            continue
        reference_path = Path(str(reference))
        if not reference_path.is_absolute():
            reference_path = path / reference_path
        add(label, reference_path.is_file(), 'Frame reference found' if reference_path.is_file() else 'The saved frame reference is missing')

    effect_record = shot.get('sound_effect', {})
    if isinstance(effect_record, str):
        effect_record = {'path': effect_record}
    if isinstance(effect_record, dict) and str(effect_record.get('path', '') or '').strip():
        effect_path = _episode_asset_path(path, str(effect_record.get('path', '') or ''))
        add('Sound effect', effect_path.is_file(), 'Saved cue will be mixed at export' if effect_path.is_file() else 'The saved sound-effect file is missing')

    blockers = [row[0] for row in checks if row[1] == 'Block']
    if blockers:
        return checks, f'Render preflight blocked · fix {", ".join(blockers[:3])}' + ('…' if len(blockers) > 3 else '')
    return checks, f'Render preflight passed · {len(checks)} checks clear.'


def story_plan_text(value):
    if not value:
        return 'Create an episode before building its story plan.'
    _, ep = load(value)
    plan = ep.get('story_plan', {})
    if not plan.get('beats'):
        return 'No story plan yet. Start with the premise above, then create the twelve-beat scaffold.'
    return core.story_plan_markdown(ep)


def script_scene_rows(value):
    """Return screenplay scene cards for the editable production overview."""
    if not value:
        return []
    _, _, scenes = core.load_screenplay(value)
    return screenplay_scene_rows(scenes)


def screenplay_scene_rows(scenes):
    """Convert parsed screenplay cards into the Story & Queue table shape."""
    return [[
        int(scene.get('order', 0)),
        scene.get('heading', ''),
        scene.get('location', ''),
        ', '.join(scene.get('characters', [])),
        scene.get('dialogue', ''),
    ] for scene in scenes]


def screenplay_scene_options(value, current=None):
    """Return a scene-id picker for AI coverage planning."""
    if not value:
        return gr.Dropdown(choices=[], value=None)
    _, _, scenes = core.load_screenplay(value)
    options = [
        (f'{int(scene.get("order", 0)):02d} · {scene.get("heading", "Scene")}', scene.get('id'))
        for scene in scenes if scene.get('id')
    ]
    ids = [item[1] for item in options]
    selected = current if current in ids else (ids[0] if ids else None)
    return gr.Dropdown(choices=options, value=selected)


def load_script(value):
    if not value:
        return '', []
    _, text, _ = core.load_screenplay(value)
    return text, script_scene_rows(value)


def save_script(value, text):
    if not value:
        raise ValueError('Choose an episode before saving a screenplay.')
    _, scenes = core.save_screenplay(value, text)
    return f'Screenplay saved and parsed into {len(scenes)} scene cards.', script_scene_rows(value)


def draft_script_queue(value, coverage_label='Scaffold · 3 shots per beat'):
    if not value:
        raise ValueError('Choose an episode first.')
    coverage = QUEUE_COVERAGE.get(coverage_label, 'scaffold')
    _, created = core.draft_shots_from_script(value, coverage)
    return f'Added {created} screenplay shot placeholders. Review each shot in Review before rendering.', queue_rows(value)


def queue_rows(value):
    if not value:
        return []
    _, ep = load(value)
    beats = {b.get('id'): b for b in ep.get('story_plan', {}).get('beats', [])}
    rows = []
    for shot in sorted(ep.get('shots', []), key=lambda item: item.get('order', 0)):
        if shot.get('archived', False):
            continue
        state = str(shot.get('status', 'draft') or 'draft')
        if state == 'ready' and str(shot.get('stale_reason', '') or '').strip():
            state = 'ready · stale'
        rows.append([
        shot.get('order', 0),
        beats.get(shot.get('beat_id'), {}).get('title', shot.get('scene', '')),
        shot.get('id', ''),
        shot.get('shot_type', ''),
        state,
        round(float(shot.get('frames', 0)) / ep['workflow']['fps'], 2),
        shot.get('dialogue', ''),
        ])
    return rows


def _batch_scene(scene_filter=ALL_SCENES):
    """Normalize the optional scene restriction used by supervised passes."""
    value = str(scene_filter or ALL_SCENES).strip() or ALL_SCENES
    return value if value != ALL_SCENES else ALL_SCENES


def batch_scope_label(scope='All unfinished shots', scene_filter=ALL_SCENES):
    """Return the persisted human-readable scope for a batch run."""
    normalized_scope = scope if scope in BATCH_SCOPES else BATCH_SCOPES[0]
    scene = _batch_scene(scene_filter)
    return normalized_scope if scene == ALL_SCENES else f'{normalized_scope} · {scene}'


def _batch_shots(ep, scope='All unfinished shots', scene_filter=ALL_SCENES):
    """Return unfinished shots matching the requested scope and scene."""
    scope = scope if scope in BATCH_SCOPES else BATCH_SCOPES[0]
    scene_filter = _batch_scene(scene_filter)
    shots = [
        shot for shot in sorted(ep.get('shots', []), key=lambda item: (item.get('order', 0), item.get('id', '')))
        if shot.get('status') in {'draft', 'ready', 'error'} and not shot.get('archived', False)
    ]
    if scope == 'Unrendered shots':
        shots = [shot for shot in shots if shot.get('status') in {'draft', 'ready'}]
    elif scope == 'Errors only':
        shots = [shot for shot in shots if shot.get('status') == 'error']
    elif scope == 'Included cut only':
        shots = [shot for shot in shots if shot.get('include_in_cut', True)]
    if scene_filter != ALL_SCENES:
        shots = [shot for shot in shots if str(shot.get('scene', '') or 'Untitled scene').strip() == scene_filter]
    return shots


def queue_preflight(value, scope='All unfinished shots', scene_filter=ALL_SCENES):
    """Check every selected shot before a supervised batch reaches the GPU."""
    if not value:
        return [], 'Choose an episode before running queue preflight.'
    path, ep = load(value)
    scope = scope if scope in BATCH_SCOPES else BATCH_SCOPES[0]
    scene_filter = _batch_scene(scene_filter)
    label = batch_scope_label(scope, scene_filter)
    queued = _batch_shots(ep, scope, scene_filter)
    if not queued:
        return [], f'Queue preflight skipped · no shots match {label.lower()}.'

    runtime_rows, runtime_status = runtime_diagnostics()
    rows = []
    blocked_shots = 0
    for shot in queued:
        checks, _ = shot_preflight(value, shot.get('id'), runtime_rows=runtime_rows)
        blockers = [str(row[0]) for row in checks if row[1] == 'Block']
        if blockers:
            blocked_shots += 1
            result = 'Blocked'
            details = 'Fix ' + ', '.join(blockers[:4]) + ('…' if len(blockers) > 4 else '')
        else:
            result = 'Ready'
            details = 'All shot and renderer checks passed.'
        order = int(shot.get('order', 0) or 0)
        state = str(shot.get('status', 'draft') or 'draft')
        if state == 'ready' and str(shot.get('stale_reason', '') or '').strip():
            state = 'ready · stale'
        rows.append([f'{order:02d} · {shot.get("id", "")}', state, result, details])

    if blocked_shots:
        return rows, f'Queue preflight blocked · {blocked_shots}/{len(queued)} shot(s) need attention in {label.lower()}.'
    return rows, f'Queue preflight passed · {len(queued)} shot(s) ready in {label.lower()}. {runtime_status}'


def batch_history(value):
    """Return recent persistent batch runs for the active episode."""
    if not value:
        return [], 'Choose an episode to view batch history.'
    _, ep = load(value)
    runs = [run for run in ep.get('batch_runs', []) if isinstance(run, dict)]
    if not runs:
        return [], 'No batch runs recorded for this episode.'
    rows = []
    for run in reversed(runs[-20:]):
        shot_ids = [str(item) for item in (run.get('shot_ids', []) or [])]
        completed = [str(item) for item in (run.get('completed_shots', []) or [])]
        skipped = [str(item) for item in (run.get('skipped_shots', []) or [])]
        failed = [str(item) for item in (run.get('failed_shots', []) or [])]
        raw_status = str(run.get('status', 'unknown') or 'unknown').strip().lower()
        display_status = raw_status.replace('_', ' ').title()
        if raw_status == 'running':
            current = str(run.get('current_shot', '') or '')
            stage = str(run.get('stage', '') or '').replace('_', ' ').strip()
            details = 'Still active, or use Recover interrupted renders after closing the renderer.'
            if stage:
                details = f'Stage: {stage}. {details}'
            if current:
                details = f'{details} Current: {current}.'
        elif run.get('error'):
            details = str(run.get('error'))
        elif failed:
            details = 'Failed: ' + ', '.join(failed[:3]) + ('…' if len(failed) > 3 else '')
        elif run.get('stop_requested'):
            details = 'Stopped safely after the active shot.'
        else:
            details = 'All queued shots completed.'
            if skipped:
                details += f' Skipped {len(skipped)} existing audio/video result(s).'
        kind = str(run.get('kind', 'video_render') or 'video_render').replace('_', ' ').title()
        display_status = display_status if kind == 'Video Render' else f'{kind} · {display_status}'
        rows.append([
            str(run.get('id', 'batch')),
            display_status,
            f'{len(completed)}/{len(shot_ids)}',
            str(run.get('started_at', '') or '')[:19].replace('T', ' '),
            str(run.get('finished_at', '') or '')[:19].replace('T', ' ') or '—',
            str(run.get('scope', 'All unfinished shots') or 'All unfinished shots'),
            details,
        ])
    active = sum(str(run.get('status', '')).lower() == 'running' for run in runs)
    return rows, f'{len(runs)} batch run(s) recorded' + (f' · {active} active or awaiting recovery.' if active else '.')


def production_pipeline_state(value):
    """Hydrate the parent pipeline status when an episode is reopened."""
    if not value:
        return 'Choose an episode before running the production pipeline.'
    _, episode = load(value)
    runs = [
        item for item in (episode.get('batch_runs', []) or [])
        if isinstance(item, dict) and str(item.get('kind', '') or '') == 'production_pipeline'
    ]
    if not runs:
        return 'Choose a scope, then run the pipeline preflight.'
    run = runs[-1]
    status = str(run.get('status', 'unknown') or 'unknown').replace('_', ' ').title()
    stage = str(run.get('stage', '') or '').replace('_', ' ').strip()
    detail = f' · stage: {stage}' if stage else ''
    error = str(run.get('error', '') or '').strip()
    if error:
        detail += f' · {error}'
    return f'Last production pipeline: {status}{detail}.'


def _latest_resumable_production_run(value):
    """Return the newest interrupted production run with saved settings."""
    if not value:
        return None
    project, episode = load(value)
    active_states = {'running', 'pausing', 'paused', 'stopping'}
    runs = [
        item for item in (episode.get('batch_runs', []) or [])
        if isinstance(item, dict)
        and str(item.get('kind', '') or '') == 'production_pipeline'
        and (
            str(item.get('status', '') or '').lower() in {'interrupted', 'stopped', 'failed'}
            or (
                str(item.get('status', '') or '').lower() in active_states
                and not _parent_run_is_live(project, item.get('id', ''))
            )
        )
        and isinstance(item.get('settings', {}), dict)
        and item.get('settings')
    ]
    return runs[-1] if runs else None


def production_pipeline_resume_state(value):
    """Describe whether a production pipeline can be resumed safely."""
    if not value:
        return 'Choose an episode before checking for a resumable pipeline.'
    run = _latest_resumable_production_run(value)
    if not run:
        return 'No interrupted production pipeline with saved settings is available.'
    stage = str(run.get('stage', '') or 'last stage').replace('_', ' ').strip()
    return f'Resume available · {run.get("id", "")} stopped at {stage}. Existing storyboard, audio, and rendered takes will be reused.'


def resume_production_pipeline(value):
    """Resume the newest interrupted pipeline using its persisted settings."""
    run = _latest_resumable_production_run(value)
    if not run:
        raise ValueError('No interrupted production pipeline with saved settings is available.')
    if str(run.get('status', '') or '').lower() in {'running', 'pausing', 'paused', 'stopping'}:
        # Recovery is explicit and verifies any persisted shot output before
        # changing a stale parent run to interrupted/resumable.
        core.recover_interrupted_renders(value)
        run = _latest_resumable_production_run(value)
        if not run:
            raise ValueError('The previous pipeline is still active. Wait for it to finish before resuming.')
    settings = dict(run.get('settings') or {})
    if bool(settings.get('generate_storyboards')):
        # Resuming is incremental, even if the original run requested every
        # active storyboard still.
        settings['storyboard_scope'] = 'Missing storyboard stills'
    try:
        core.update_batch_run(
            value,
            str(run.get('id', '')),
            status='resumed',
            error='A new production pipeline was started from this saved run.',
            finished=True,
        )
    except Exception:
        pass
    return production_pipeline_live(
        value,
        scope=settings.get('scope', 'Included cut only'),
        generate_dialogue=bool(settings.get('generate_dialogue', True)),
        export_profile=settings.get('export_profile', 'YouTube landscape · 1080p'),
        subtitle_mode=settings.get('subtitle_mode', core.EXPORT_SUBTITLE_MODES[0]),
        scene_filter=settings.get('scene_filter', ALL_SCENES),
        generate_storyboards=bool(settings.get('generate_storyboards', False)),
        storyboard_scope=settings.get('storyboard_scope', 'Missing storyboard stills'),
        storyboard_endpoint=settings.get('storyboard_endpoint', 'http://127.0.0.1:8188'),
        storyboard_checkpoint=settings.get('storyboard_checkpoint', 'sd_xl_base_1.0.safetensors'),
        storyboard_identity_mode=settings.get('storyboard_identity_mode', 'SDXL baseline'),
        generate_visual_review=bool(settings.get('generate_visual_review', False)),
        visual_review_scope=settings.get('visual_review_scope', 'Missing AI reviews'),
        visual_review_endpoint=settings.get('visual_review_endpoint', 'http://127.0.0.1:1234'),
        visual_review_model=settings.get('visual_review_model', ''),
        visual_review_focus=settings.get('visual_review_focus', 'Continuity and performance'),
    )


def scene_filter_options(value, current=ALL_SCENES):
    """Return the scene navigator choices for the active episode."""
    if not value:
        return gr.Dropdown(choices=[ALL_SCENES], value=ALL_SCENES)
    _, ep = load(value)
    scenes = []
    for shot in sorted(ep.get('shots', []), key=lambda item: (item.get('order', 0), item.get('id', ''))):
        scene = str(shot.get('scene', '') or 'Untitled scene').strip() or 'Untitled scene'
        if scene not in scenes:
            scenes.append(scene)
    choices = [ALL_SCENES, *scenes]
    selected = current if current in choices else ALL_SCENES
    return gr.Dropdown(choices=choices, value=selected)


def shot_browser(value, query='', status_filter='All shots', selected=None, scene_filter=ALL_SCENES):
    """Return a scalable shot picker for long episodes."""
    if not value:
        return gr.Dropdown(choices=[], value=None), 'No episode selected.', None
    _, ep = load(value)
    shots = sorted(ep.get('shots', []), key=lambda item: (item.get('order', 0), item.get('id', '')))
    normalized_query = str(query or '').strip().lower()
    if status_filter not in SHOT_FILTERS:
        status_filter = SHOT_FILTERS[0]
    scene_filter = str(scene_filter or ALL_SCENES).strip() or ALL_SCENES
    if scene_filter != ALL_SCENES:
        shots = [shot for shot in shots if str(shot.get('scene', '') or 'Untitled scene').strip() == scene_filter]
    if status_filter == 'Needs render':
        shots = [shot for shot in shots if shot.get('status') in {'draft', 'ready', 'rendering'}]
    elif status_filter == 'Rendered':
        shots = [shot for shot in shots if shot.get('status') == 'rendered']
    elif status_filter == 'Errors':
        shots = [shot for shot in shots if shot.get('status') == 'error']
    elif status_filter == 'Archived':
        shots = [shot for shot in shots if shot.get('archived', False)]
    elif status_filter == 'All shots':
        # Archived coverage remains visible in the browser so it can be restored.
        shots = shots
    if normalized_query:
        shots = [shot for shot in shots if normalized_query in ' '.join([
            str(shot.get('id', '')),
            str(shot.get('scene', '')),
            str(shot.get('shot_type', '')),
            str(shot.get('dialogue', '')),
        ]).lower()]
    options = [(f'{int(shot.get("order", 0)):02d} · {shot.get("scene", "")} · {shot.get("id", "shot")}', shot.get('id')) for shot in shots]
    visible_ids = {item[1] for item in options}
    selected_value = selected if selected in visible_ids else (options[0][1] if options else None)
    total = len(ep.get('shots', []))
    descriptor = f'{len(options)}/{total} shots shown'
    if normalized_query:
        descriptor += f' · search “{query.strip()}”'
    if status_filter != SHOT_FILTERS[0]:
        descriptor += f' · {status_filter.lower()}'
    if scene_filter != ALL_SCENES:
        descriptor += f' · scene “{scene_filter}”'
    # Return the scalar key separately. Gradio may serialize a component update
    # before the callback finishes, so reading `.value` from the component
    # object is not reliable inside a queued event.
    return gr.Dropdown(choices=options, value=selected_value), descriptor, selected_value


def refresh_shot_browser(value, query='', status_filter='All shots', selected=None, scene_filter=ALL_SCENES):
    """Refresh the shot picker and all Cinema review fields as one operation."""
    picker, browser_status, key = shot_browser(value, query, status_filter, selected, scene_filter)
    editor = select_shot(value, key)
    character = editor[0] if editor else None
    references = reference_options(value, character, key)
    takes = take_choices(value, key)
    take_board, take_status = build_take_board(value, key)
    review_take = default_take_key(value, key)
    review_rating, review_notes = take_review_state(value, key, review_take)
    return picker, browser_status, *editor, references, takes, take_board, take_status, review_rating, review_notes


def _shot_output_path(project, shot):
    output = Path(shot.get('output_path', ''))
    return output if output.is_absolute() else project / output


def _thumbnail_for_shot(project, shot, episode=None):
    output = _shot_output_path(project, shot)
    if output.is_file():
        thumbnail_dir = project / 'edit' / 'storyboard'
        thumbnail_dir.mkdir(parents=True, exist_ok=True)
        thumbnail = thumbnail_dir / f'{int(shot.get("order", 0)):04d}-{shot.get("id", "shot")}.jpg'
        if not thumbnail.is_file() or thumbnail.stat().st_mtime < output.stat().st_mtime:
            log_path = thumbnail.with_suffix('.log')
            try:
                result = core.ffmpeg_run([
                    '-y', '-ss', '0.5', '-i', str(output), '-frames:v', '1',
                    '-vf', 'scale=320:180:force_original_aspect_ratio=decrease,pad=320:180:(ow-iw)/2:(oh-ih)/2:color=111827',
                    str(thumbnail),
                ], log_path)
            except (OSError, RuntimeError):
                return None
            if result.returncode != 0 or not thumbnail.is_file():
                return None
        return thumbnail
    return _saved_storyboard_path(project, shot, episode)


def _thumbnail_for_video(project, video, filename):
    """Create a reusable 16:9 review thumbnail for an arbitrary take video."""
    source = Path(video)
    if not source.is_file():
        return None
    thumbnail_dir = project / 'edit' / 'takes'
    thumbnail_dir.mkdir(parents=True, exist_ok=True)
    thumbnail = thumbnail_dir / filename
    if not thumbnail.is_file() or thumbnail.stat().st_mtime < source.stat().st_mtime:
        log_path = thumbnail.with_suffix('.log')
        try:
            result = core.ffmpeg_run([
                '-y', '-ss', '0.5', '-i', str(source), '-frames:v', '1',
                '-vf', 'scale=320:180:force_original_aspect_ratio=decrease,pad=320:180:(ow-iw)/2:(oh-ih)/2:color=111827',
                str(thumbnail),
            ], log_path)
        except (OSError, RuntimeError):
            return None
        if result.returncode != 0 or not thumbnail.is_file():
            return None
    return thumbnail


def build_storyboard(value):
    if not value:
        return None, 'Choose an episode to build its storyboard.'
    project, ep = load(value)
    shots = sorted(ep.get('shots', []), key=lambda item: item.get('order', 0))
    if not shots:
        return None, 'Add shots before building a storyboard.'
    max_shots = 240
    visible = shots[:max_shots]
    cols = 4
    cell_width, cell_height = 320, 220
    rows = (len(visible) + cols - 1) // cols
    sheet = Image.new('RGB', (cols * cell_width, rows * cell_height), '#0f172a')
    draw = ImageDraw.Draw(sheet)
    rendered = 0
    storyboarded = 0
    for index, shot in enumerate(visible):
        x = (index % cols) * cell_width
        y = (index // cols) * cell_height
        thumbnail = _thumbnail_for_shot(project, shot, ep)
        if thumbnail:
            try:
                with Image.open(thumbnail) as image:
                    image = ImageOps.fit(image.convert('RGB'), (cell_width, 180))
                    sheet.paste(image, (x, y))
                if shot.get('status') == 'rendered':
                    rendered += 1
                elif shot.get('storyboard_path'):
                    storyboarded += 1
            except (OSError, ValueError):
                thumbnail = None
        if not thumbnail:
            draw.rectangle((x, y, x + cell_width, y + 180), fill='#1e293b')
            draw.text((x + 12, y + 82), 'PENDING TAKE', fill='#94a3b8')
        draw.rectangle((x, y + 180, x + cell_width, y + cell_height), fill='#111827')
        status = shot.get('status', 'draft').upper()
        label = f'{int(shot.get("order", 0)):02d} · {shot.get("id", "shot")} · {status}'
        scene = str(shot.get('scene', ''))[:42]
        draw.text((x + 10, y + 186), label, fill='#f8fafc')
        draw.text((x + 10, y + 202), scene, fill='#cbd5e1')
    storyboard_dir = project / 'edit' / 'storyboard'
    storyboard_dir.mkdir(parents=True, exist_ok=True)
    output = storyboard_dir / 'storyboard.jpg'
    sheet.save(output, quality=88, optimize=True)
    suffix = f' Showing the first {max_shots} of {len(shots)} shots.' if len(shots) > max_shots else ''
    return str(output), f'Storyboard refreshed · {rendered}/{len(visible)} visible shots have thumbnail frames · {storyboarded} AI storyboard still(s).{suffix}'


def build_cut_timeline(value):
    """Build a compact editorial timeline from the saved shot order."""
    if not value:
        return None, 'Choose an episode to build its cut timeline.'
    project, ep = load(value)
    shots = sorted(ep.get('shots', []), key=lambda item: (item.get('order', 0), item.get('id', '')))
    if not shots:
        return None, 'Add shots before building a cut timeline.'
    fps = float(ep.get('workflow', {}).get('fps', 24) or 24)
    durations = [max(0.1, float(shot.get('frames', 0) or 0) / fps) for shot in shots]
    total = sum(durations)
    included_total = sum(duration for duration, shot in zip(durations, shots) if shot.get('include_in_cut', True))
    width, height = 1800, 480
    margin = 34
    track_width = width - margin * 2
    sheet = Image.new('RGB', (width, height), '#0b1120')
    draw = ImageDraw.Draw(sheet)
    draw.text((margin, 18), f'{ep["metadata"]["title"]} · editorial cut timeline', fill='#f8fafc')
    draw.text((margin, 42), f'Cut {included_total / 60:.2f} min · planned material {total / 60:.2f} min · {len(shots)} shots', fill='#94a3b8')
    draw.text((margin, 80), 'SCENES', fill='#cbd5e1')
    draw.text((margin, 230), 'SHOTS', fill='#cbd5e1')
    scene_spans = []
    cursor = 0.0
    for duration, shot in zip(durations, shots):
        scene = str(shot.get('scene', 'Scene') or 'Scene')
        if scene_spans and scene_spans[-1][0] == scene:
            scene_spans[-1] = (scene, scene_spans[-1][1], cursor + duration)
        else:
            scene_spans.append((scene, cursor, cursor + duration))
        cursor += duration
    scene_palette = ['#365314', '#164e63', '#4c1d95', '#7c2d12', '#831843', '#134e4a']
    for index, (scene, start, end) in enumerate(scene_spans):
        x1 = margin + int(start / total * track_width)
        x2 = margin + max(int(end / total * track_width), x1 + 3)
        draw.rectangle((x1, 108, x2, 192), fill=scene_palette[index % len(scene_palette)], outline='#cbd5e1')
        label = scene if len(scene) <= 28 else scene[:25] + '…'
        if x2 - x1 > 80:
            draw.text((x1 + 8, 140), label, fill='#f8fafc')
    cursor = 0.0
    for duration, shot in zip(durations, shots):
        x1 = margin + int(cursor / total * track_width)
        x2 = margin + max(int((cursor + duration) / total * track_width), x1 + 2)
        if not shot.get('include_in_cut', True):
            color = '#475569'
        elif shot.get('status') != 'rendered':
            color = '#1d4ed8'
        else:
            rating = str(shot.get('review_rating', 'Unrated') or 'Unrated')
            color = {'Keep': '#16a34a', 'Maybe': '#d97706', 'Reject': '#dc2626'}.get(rating, '#64748b')
        draw.rectangle((x1, 258, x2, 350), fill=color, outline='#0f172a')
        if x2 - x1 > 34:
            draw.text((x1 + 5, 290), str(shot.get('id', 'shot'))[:16], fill='#f8fafc')
        cursor += duration
    legend = [('included / unrated', '#64748b'), ('Keep', '#16a34a'), ('Maybe', '#d97706'), ('Reject', '#dc2626'), ('draft', '#1d4ed8'), ('excluded', '#475569')]
    legend_x = margin
    for label, color in legend:
        draw.rectangle((legend_x, 402, legend_x + 16, 418), fill=color)
        draw.text((legend_x + 22, 401), label, fill='#cbd5e1')
        legend_x += 170 if label != 'included / unrated' else 190
    output_dir = project / 'edit' / 'storyboard'
    output_dir.mkdir(parents=True, exist_ok=True)
    output = output_dir / 'cut-timeline.jpg'
    sheet.save(output, quality=90, optimize=True)
    fades = sum(1 for shot in shots if str(shot.get('transition_in', 'cut') or 'cut').lower() == 'fade')
    suffix = f' · {fades} fade transition' + ('s' if fades != 1 else '') if fades else ''
    return str(output), f'Cut timeline refreshed · {included_total / 60:.2f} included minutes across {len(scene_spans)} scenes{suffix}.'


def _timeline_audio_label(shot):
    """Describe the audio lanes that will travel with a shot into the cut."""
    sound_effect = shot.get('sound_effect', {}) if isinstance(shot.get('sound_effect', {}), dict) else {}
    has_effect = bool(str(sound_effect.get('path', '') or '').strip())
    audio_path = bool(str(shot.get('audio_path', '') or '').strip())
    source = str(shot.get('audio_source', '') or '').strip().lower()
    if audio_path:
        label = 'Qwen3-TTS'
    elif source == 'ltx_native' or shot.get('output_path'):
        label = 'Native LTX'
    else:
        label = 'None'
    if has_effect:
        label += ' + SFX' if label != 'None' else 'SFX'
    return label


def cut_timeline_rows(value):
    """Return editable editorial rows with both planned and effective timings."""
    if not value:
        return []
    _, episode = load(value)
    fps = float(episode.get('workflow', {}).get('fps', 24) or 24)
    rows = []
    cursor = 0.0
    shots = sorted(episode.get('shots', []), key=lambda item: (item.get('order', 0), item.get('id', '')))
    for shot in shots:
        try:
            planned = float(shot.get('duration_seconds', 0) or 0)
        except (TypeError, ValueError):
            planned = 0.0
        if planned <= 0:
            planned = float(shot.get('frames', 0) or 0) / fps
        effective = max(0.1, float(core.shot_duration_seconds(shot, fps) or planned or 0.1))
        dialogue = ' '.join(str(shot.get('dialogue', '') or '').split())
        rows.append([
            int(shot.get('order', len(rows) + 1) or len(rows) + 1),
            str(shot.get('id', '')),
            str(shot.get('scene', '') or ''),
            bool(shot.get('include_in_cut', True)),
            round(max(0.1, planned), 3),
            round(effective, 3),
            round(cursor, 3),
            round(cursor + effective, 3),
            dialogue,
            _timeline_audio_label(shot),
            str(shot.get('review_rating', 'Unrated') or 'Unrated'),
            str(shot.get('status', 'draft') or 'draft').title(),
            str(shot.get('transition_in', 'cut') or 'cut').title(),
        ])
        cursor += effective
    return rows


def cut_timeline_table_state(value):
    rows = cut_timeline_rows(value)
    if not value:
        return rows, 'Choose an episode to load its editable cut timeline.'
    return rows, f'Editable timeline loaded · {len(rows)} shot rows. Change Order, Include, or Duration (s), then save.'


def _timeline_row_value(row, header, index):
    if isinstance(row, dict):
        return row.get(header, row.get(header.lower(), ''))
    if isinstance(row, (list, tuple)) and index < len(row):
        return row[index]
    return ''


def _timeline_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    normalized = str(value or '').strip().lower()
    if normalized in {'true', '1', 'yes', 'y', 'on', 'include', 'included'}:
        return True
    if normalized in {'false', '0', 'no', 'n', 'off', 'exclude', 'excluded', ''}:
        return False
    raise ValueError(f'Include must be true or false, not {value!r}.')


def save_cut_timeline(value, rows):
    """Persist safe editorial changes from the timeline table."""
    if not value:
        raise ValueError('Choose an episode before saving the cut timeline.')
    if not isinstance(rows, (list, tuple)) or not rows:
        raise ValueError('The cut timeline has no editable shot rows.')
    path, episode = load(value)
    shots = episode.get('shots', [])
    by_id = {str(shot.get('id', '')): shot for shot in shots}
    seen = set()
    updates = []
    for row in rows:
        shot_id = str(_timeline_row_value(row, 'Shot', 1) or '').strip()
        if not shot_id:
            raise ValueError('Every timeline row needs a Shot id.')
        if shot_id in seen:
            raise ValueError(f'Duplicate shot in timeline: {shot_id}.')
        if shot_id not in by_id:
            raise ValueError(f'Timeline references unknown shot: {shot_id}.')
        seen.add(shot_id)
        try:
            order = int(float(_timeline_row_value(row, 'Order', 0)))
        except (TypeError, ValueError) as exc:
            raise ValueError(f'Order for {shot_id} must be a whole number.') from exc
        if order < 1:
            raise ValueError(f'Order for {shot_id} must be at least 1.')
        try:
            duration = float(_timeline_row_value(row, 'Duration (s)', 4))
        except (TypeError, ValueError) as exc:
            raise ValueError(f'Duration for {shot_id} must be a number.') from exc
        if not 0.1 <= duration <= 600:
            raise ValueError(f'Duration for {shot_id} must be between 0.1 and 600 seconds.')
        include = _timeline_bool(_timeline_row_value(row, 'Include', 3))
        transition = str(_timeline_row_value(row, 'Transition', 12) or 'cut').strip().lower()
        if transition not in core.TRANSITION_TYPES:
            raise ValueError(f'Transition for {shot_id} must be Cut or Fade.')
        updates.append((order, shot_id, include, duration, transition))
    if seen != set(by_id):
        missing = ', '.join(sorted(set(by_id) - seen))
        raise ValueError(f'Timeline must include every saved shot; missing: {missing}.')
    fps = int(episode.get('workflow', {}).get('fps', 24) or 24)
    for order, shot_id, include, duration, transition in updates:
        shot = by_id[shot_id]
        try:
            old_duration = float(shot.get('duration_seconds', 0) or 0)
        except (TypeError, ValueError):
            old_duration = 0.0
        changed_duration = abs(old_duration - duration) > 0.001
        shot['order'] = order
        shot['include_in_cut'] = include
        shot['transition_in'] = transition
        shot.setdefault('transition_duration', core.DEFAULT_TRANSITION_DURATION)
        if changed_duration:
            if shot.get('output_path'):
                snapshot = copy.deepcopy({key: item for key, item in shot.items() if key != 'takes'})
                shot.setdefault('takes', []).append(snapshot)
            shot.update(
                duration_seconds=duration,
                frames=core.frames_for_seconds(duration, fps),
                status='draft',
                output_path='',
                preset_path='',
                last_error='',
                audio_path='',
                audio_source='ltx_native',
                audio_metadata={},
                media={},
                transcript={},
                review_rating='Unrated',
                review_notes='',
            )
        else:
            shot['duration_seconds'] = duration
            shot['frames'] = core.frames_for_seconds(duration, fps)
    episode['shots'] = sorted(shots, key=lambda item: (int(item.get('order', 0) or 0), str(item.get('id', ''))))
    for index, shot in enumerate(episode['shots'], start=1):
        shot['order'] = index
    core.save_episode(path, episode)
    return cut_timeline_rows(value), f'Saved editorial timeline · {len(updates)} shots reordered/updated. Duration changes were returned to draft for fresh renders.'


def build_take_board(value, key):
    """Build a contact sheet of the selected shot's current and prior takes."""
    if not value or not key:
        return None, 'Select a shot to compare its takes.'
    project, ep = load(value)
    shot = next((item for item in ep.get('shots', []) if item.get('id') == key), None)
    if not shot:
        raise ValueError('That shot no longer exists. Refresh the studio.')
    takes = [(f'Previous take {index + 1}', item, index) for index, item in enumerate(shot.get('takes', []))]
    if shot.get('output_path'):
        takes.append(('Current take', shot, len(takes)))
    if not takes:
        return None, 'No rendered takes are saved for this shot yet.'
    cols = 3
    cell_width, cell_height = 320, 224
    rows = (len(takes) + cols - 1) // cols
    sheet = Image.new('RGB', (cols * cell_width, rows * cell_height), '#0f172a')
    draw = ImageDraw.Draw(sheet)
    visible = 0
    for index, (label, take, take_index) in enumerate(takes):
        x = (index % cols) * cell_width
        y = (index // cols) * cell_height
        output = Path(take.get('output_path', ''))
        if not output.is_absolute():
            output = project / output
        thumbnail = _thumbnail_for_video(project, output, f'{int(shot.get("order", 0)):04d}-{shot.get("id", "shot")}-take{take_index}.jpg')
        if thumbnail:
            try:
                with Image.open(thumbnail) as image:
                    sheet.paste(ImageOps.fit(image.convert('RGB'), (cell_width, 180)), (x, y))
                visible += 1
            except (OSError, ValueError):
                thumbnail = None
        if not thumbnail:
            draw.rectangle((x, y, x + cell_width, y + 180), fill='#1e293b')
            draw.text((x + 12, y + 82), 'MISSING TAKE', fill='#fca5a5')
        draw.rectangle((x, y + 180, x + cell_width, y + cell_height), fill='#111827')
        seed = take.get('seed', '?')
        dialogue = str(take.get('dialogue', '')).strip().replace('\n', ' ')[:34]
        rating = str(take.get('review_rating', 'Unrated') or 'Unrated')
        draw.text((x + 10, y + 186), f'{label} · seed {seed} · {rating}', fill='#f8fafc')
        draw.text((x + 10, y + 203), dialogue or 'No dialogue', fill='#cbd5e1')
    output_dir = project / 'edit' / 'takes'
    output_dir.mkdir(parents=True, exist_ok=True)
    output = output_dir / f'{int(shot.get("order", 0)):04d}-{shot.get("id", "shot")}-takes.jpg'
    sheet.save(output, quality=88, optimize=True)
    return str(output), f'Take board refreshed · {visible}/{len(takes)} takes have review thumbnails.'


def export_project_bundle(value):
    if not value:
        raise ValueError('Choose an episode before exporting a backup.')
    project, ep = load(value)
    backup_dir = project / 'edit' / 'backups'
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime('%Y%m%d-%H%M%S')
    archive_path = backup_dir / f'{core.slugify(ep["metadata"]["title"])}-{stamp}.zip'
    with zipfile.ZipFile(archive_path, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        for file_path in project.rglob('*'):
            if not file_path.is_file() or backup_dir in file_path.parents:
                continue
            archive.write(file_path, file_path.relative_to(project).as_posix())
    size_mb = archive_path.stat().st_size / (1024 * 1024)
    return str(archive_path), f'Project backup exported · {size_mb:.1f} MB. Keep this ZIP with the episode title and date.'


def latest_backup_state(value):
    """Hydrate the most recent automatic or manual project backup."""
    if not value:
        return None, 'No project backup yet. Export the episode to create one.'
    project, _ = load(value)
    backups = sorted((project / 'edit' / 'backups').glob('*.zip'), key=lambda item: item.stat().st_mtime, reverse=True)
    if not backups:
        return None, 'No project backup yet. Export the episode to create one.'
    latest = backups[0]
    return str(latest), f'Project backup ready · {latest.stat().st_size / (1024 * 1024):.1f} MB.'


def revision_choices(value, current=None):
    """Hydrate the recoverable episode-revision picker."""
    if not value:
        return gr.Dropdown(choices=[], value=None)
    rows = core.list_episode_revisions(value)
    options = [(row['label'], row['name']) for row in rows]
    selected = current if current in {item[1] for item in options} else (options[0][1] if options else None)
    return gr.Dropdown(choices=options, value=selected)


def restore_revision(value, revision_name):
    """Restore a JSON revision and return a refreshed picker plus status."""
    if not value:
        raise ValueError('Choose an episode before restoring a revision.')
    if not revision_name:
        raise ValueError('Choose a saved episode revision first.')
    _, restored = core.restore_episode_revision(value, revision_name)
    title = restored.get('metadata', {}).get('title', 'episode')
    return revision_choices(value), f'Restored revision {revision_name} for “{title}”. Review the cut before rendering again.'


def export_delivery_package(value):
    """Create a compact handoff ZIP containing the final delivery and evidence manifest."""
    if not value:
        raise ValueError('Choose an episode before creating a delivery package.')
    project, ep = load(value)
    exports = ep.get('exports', {}) if isinstance(ep.get('exports', {}), dict) else {}
    final_value = str(exports.get('final_video', '') or '').strip()
    manifest_value = str(exports.get('manifest_path', '') or 'exports/delivery-manifest.json').strip()
    final = Path(final_value)
    if not final.is_absolute():
        final = project / final
    manifest = Path(manifest_value)
    if not manifest.is_absolute():
        manifest = project / manifest
    if not final.is_file():
        raise ValueError('Export the episode before creating a delivery package.')
    if not manifest.is_file():
        raise ValueError('The delivery manifest is missing. Export the episode again before packaging it.')
    edit_list_value = str(exports.get('edit_decision_list', '') or '').strip()
    edit_list = Path(edit_list_value) if edit_list_value else None
    if edit_list is not None and not edit_list.is_absolute():
        edit_list = project / edit_list
    subtitle_value = str(ep.get('subtitles', {}).get('path', 'subtitles/episode.srt') or '').strip()
    subtitle = Path(subtitle_value)
    if not subtitle.is_absolute():
        subtitle = project / subtitle
    package_dir = project / 'exports'
    package_dir.mkdir(parents=True, exist_ok=True)
    stamp = time.strftime('%Y%m%d-%H%M%S')
    package_path = package_dir / f'{core.slugify(ep["metadata"].get("title", "episode"))}-delivery-{stamp}.zip'
    package_path.unlink(missing_ok=True)
    included = []
    with zipfile.ZipFile(package_path, 'w', compression=zipfile.ZIP_DEFLATED) as archive:
        archive.write(final, f'video/{final.name}')
        included.append(f'video/{final.name}')
        archive.write(manifest, 'delivery-manifest.json')
        included.append('delivery-manifest.json')
        if edit_list is not None and edit_list.is_file():
            archive.write(edit_list, 'edit-decision-list.csv')
            included.append('edit-decision-list.csv')
        if subtitle.is_file():
            archive.write(subtitle, 'subtitles/episode.srt')
            included.append('subtitles/episode.srt')
        notes = (
            f'Drama Studio delivery package\n\n'
            f'Episode: {ep.get("metadata", {}).get("title", "Untitled")}\n'
            f'Season: {int(ep.get("metadata", {}).get("season", 1) or 1)}\n'
            f'Episode number: {int(ep.get("metadata", {}).get("episode", 1) or 1)}\n'
            f'Profile: {exports.get("profile", "")}\n'
            f'Created: {core.now_iso()}\n'
            f'Files: {", ".join(included)}\n'
        ).encode('utf-8')
        archive.writestr('DELIVERY-INFO.txt', notes)
        included.append('DELIVERY-INFO.txt')
    ep.setdefault('exports', {})['delivery_package'] = {
        'path': str(package_path.relative_to(project)).replace('\\', '/'),
        'files': included,
        'created_at': core.now_iso(),
    }
    core.save_episode(project, ep)
    size_mb = package_path.stat().st_size / (1024 * 1024)
    return str(package_path), f'Delivery package created · {size_mb:.1f} MB · {len(included)} handoff files.'


def delivery_package_state(value):
    """Hydrate the latest compact delivery package in the export panel."""
    if not value:
        return None, 'No delivery package yet. Export an episode, then create one.'
    path, ep = load(value)
    record = ep.get('exports', {}).get('delivery_package', {}) if isinstance(ep.get('exports', {}), dict) else {}
    package_value = str(record.get('path', '') or '').strip() if isinstance(record, dict) else ''
    package = Path(package_value) if package_value else None
    if package is not None and not package.is_absolute():
        package = path / package
    if package is None or not package.is_file():
        return None, 'No delivery package yet. Export an episode, then create one.'
    size_mb = package.stat().st_size / (1024 * 1024)
    return str(package), f'Delivery package ready · {size_mb:.1f} MB.'


def edit_list_state(value):
    """Expose the generated CSV edit list for the active episode."""
    if not value:
        return None, 'No edit decision list yet. Export an episode to create one.'
    path, ep = load(value)
    record = ep.get('exports', {}) if isinstance(ep.get('exports', {}), dict) else {}
    value = str(record.get('edit_decision_list', '') or '').strip()
    edit_list = Path(value) if value else path / 'exports' / 'edit-decision-list.csv'
    if not edit_list.is_absolute():
        edit_list = path / edit_list
    if not edit_list.is_file():
        return None, 'No edit decision list yet. Export an episode to create one.'
    return str(edit_list), f'Edit decision list ready · {edit_list.stat().st_size / 1024:.1f} KB · portable CSV handoff.'


def import_project_bundle(uploaded):
    if not uploaded:
        raise ValueError('Choose a Drama Studio project ZIP first.')
    source = Path(uploaded)
    if source.suffix.lower() != '.zip' or not source.is_file():
        raise ValueError('Choose a .zip project backup exported by Drama Studio.')
    try:
        archive = zipfile.ZipFile(source)
    except (OSError, zipfile.BadZipFile) as exc:
        raise ValueError('The selected file is not a readable project ZIP.') from exc
    with archive:
        members = [member for member in archive.infolist() if not member.is_dir()]
        if 'episode.json' not in {member.filename.replace('\\', '/') for member in members}:
            raise ValueError('The ZIP does not contain a top-level episode.json.')
        for member in members:
            member_path = Path(member.filename)
            if member_path.is_absolute() or '..' in member_path.parts:
                raise ValueError('The project ZIP contains an unsafe path.')
        try:
            episode_member = archive.getinfo('episode.json')
            episode = json.loads(archive.read(episode_member).decode('utf-8-sig'))
        except (KeyError, UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ValueError('The project ZIP has an invalid episode.json.') from exc
        metadata = episode.get('metadata', {})
        title = str(metadata.get('title', '')).strip()
        if not title or not isinstance(episode.get('shots'), list):
            raise ValueError('The project ZIP is missing episode metadata or a shot list.')
        target = (core.EPISODES_ROOT / f'{core.slugify(title)}-{uuid.uuid4().hex[:6]}').resolve()
        if not target.is_relative_to(core.EPISODES_ROOT.resolve()):
            raise ValueError('The import destination is outside the studio episode folder.')
        target.mkdir(parents=True, exist_ok=False)
        try:
            for member in members:
                destination = (target / member.filename).resolve()
                if not destination.is_relative_to(target):
                    raise ValueError('The project ZIP contains an unsafe destination.')
                destination.parent.mkdir(parents=True, exist_ok=True)
                with archive.open(member) as input_stream, destination.open('wb') as output_stream:
                    shutil.copyfileobj(input_stream, output_stream)
            # Backups created on another install often contain absolute reference paths.
            # Infer the old project root from a character reference and rewrite all JSON
            # records to the new episode folder while preserving relative media paths.
            old_project = None
            for character in episode.get('characters', {}).values():
                reference = character.get('reference_image', '') if isinstance(character, dict) else ''
                if reference and Path(reference).is_absolute() and 'references' in Path(reference).parts:
                    old_project = Path(reference).parents[1]
                    break
            if old_project:
                escaped_old = str(old_project).replace('\\', '\\\\')
                escaped_new = str(target).replace('\\', '\\\\')
                for json_path in target.rglob('*.json'):
                    text = json_path.read_text(encoding='utf-8-sig')
                    json_path.write_text(text.replace(escaped_old, escaped_new), encoding='utf-8')
            imported_path, imported_episode = core.load_episode(target)
            core.save_episode(imported_path, imported_episode)
        except Exception:
            shutil.rmtree(target, ignore_errors=True)
            raise
    return gr.Dropdown(choices=choices(), value=target.name), f'Imported “{title}” as a new episode. Review references and shot settings before rendering.'


def plan_rows(value):
    if not value:
        return []
    _, ep = load(value)
    return [[
        beat.get('order', 0),
        beat.get('title', ''),
        beat.get('summary', ''),
        beat.get('planned_minutes', 0),
        beat.get('status', 'draft'),
    ] for beat in sorted(ep.get('story_plan', {}).get('beats', []), key=lambda item: item.get('order', 0))]


def continuity_report(value):
    if not value:
        return 'Choose an episode to run a continuity check.'
    path, ep = load(value)
    shots = sorted(ep.get('shots', []), key=lambda item: item.get('order', 0))
    errors = []
    warnings = []
    pending = []
    rendered = 0
    seen_seeds = {}
    for shot in shots:
        label = f'{shot.get("order", 0):02d} · {shot.get("id", "shot")}'
        status = shot.get('status', 'draft')
        if status == 'rendered':
            rendered += 1
            output = Path(shot.get('output_path', ''))
            if not output.is_absolute():
                output = path / output
            if not output.is_file():
                errors.append(f'{label}: marked rendered, but its video file is missing.')
        else:
            pending.append(f'{label} ({status})')
        seed = shot.get('seed')
        if seed is not None:
            seen_seeds.setdefault(seed, []).append(label)
        character_ids = shot.get('character_ids', [])
        if shot.get('dialogue', '').strip() and not character_ids:
            warnings.append(f'{label}: spoken dialogue has no character assigned for voice direction.')
        for character_id in character_ids:
            character = ep.get('characters', {}).get(character_id)
            if not character:
                errors.append(f'{label}: character `{character_id}` is missing from the cast library.')
                continue
            character_references = character.get('reference_images') or []
            reference = character.get('reference_image', '') or (character_references[0] if character_references else '') or shot.get('reference_image', '')
            if not reference:
                warnings.append(f'{label}: {character.get("name", character_id)} has no reference image; identity may drift.')
            else:
                reference_path = Path(reference)
                if not reference_path.is_absolute():
                    reference_path = path / reference_path
                if not reference_path.is_file():
                    errors.append(f'{label}: reference image is missing for {character.get("name", character_id)}.')
        ending = shot.get('end_reference', '')
        if ending:
            ending_path = Path(ending)
            if not ending_path.is_absolute():
                ending_path = path / ending_path
            if not ending_path.is_file():
                errors.append(f'{label}: ending frame reference is missing.')
    for seed, labels in seen_seeds.items():
        if len(labels) > 1:
            warnings.append(f'Seed {seed} is reused by {", ".join(labels)}; change it if you want independent motion.')
    fps = float(ep['workflow'].get('fps', 24))
    queued_minutes = sum(float(shot.get('frames', 0)) / fps for shot in shots) / 60
    target_minutes = float(ep.get('metadata', {}).get('target_minutes', 0))
    if shots and target_minutes and queued_minutes < target_minutes * 0.25:
        warnings.append(f'Queue is {queued_minutes:.2f} minutes against a {target_minutes:g}-minute target; more scenes are needed before episode assembly.')
    lines = ['## Continuity check', f'**{rendered}/{len(shots)} shots rendered · {queued_minutes:.2f} minutes queued**']
    if errors:
        lines.extend(['', '### Needs attention'] + [f'- {item}' for item in errors])
    if warnings:
        lines.extend(['', '### Review before rendering'] + [f'- {item}' for item in warnings])
    if pending:
        lines.extend(['', '### Waiting in queue'] + [f'- {item}' for item in pending])
    if not errors and not warnings and not pending:
        lines.extend(['', 'All shots have media, references, and completed takes.'])
    return '\n'.join(lines)


def ai_continuity_report(value, endpoint='', model=''):
    """Ask the local text model for a read-only shot continuity review."""
    if not value:
        return 'Choose an episode to run an AI continuity review.'
    _, ep = load(value)
    shots = sorted(ep.get('shots', []), key=lambda item: (item.get('order', 0), item.get('id', '')))
    if not shots:
        return 'Add shots before running an AI continuity review.'
    characters = ep.get('characters', {}) if isinstance(ep.get('characters', {}), dict) else {}
    cast = [
        {'id': key, 'name': item.get('name', key), 'appearance': item.get('description', ''), 'voice': item.get('voice_description', '')}
        for key, item in characters.items() if isinstance(item, dict)
    ]
    shot_context = []
    for shot in shots:
        direction = shot.get('direction', {}) if isinstance(shot.get('direction', {}), dict) else {}
        shot_context.append({
            'order': shot.get('order', 0),
            'id': shot.get('id', ''),
            'scene': shot.get('scene', ''),
            'shot_type': shot.get('shot_type', ''),
            'action': direction.get('action', shot.get('prompt', '')),
            'dialogue': shot.get('dialogue', ''),
            'characters': shot.get('character_ids', []),
            'notes': shot.get('notes', ''),
            'status': shot.get('status', 'draft'),
            'included': bool(shot.get('include_in_cut', True)),
        })
    context = json.dumps({
        'visual_bible': ep.get('visual_bible', {}),
        'cast': cast,
        'shots': shot_context,
    }, ensure_ascii=False)
    # Keep a long episode review bounded while retaining the beginning and end
    # where continuity handoffs are most likely to be visible.
    if len(context) > 18000:
        context = context[:12500] + '\n...[middle shots omitted for prompt size]...\n' + context[-5000:]
    instruction = (
        'You are a meticulous television script supervisor. Return only valid JSON with exactly these keys: '
        '{"summary":"one concise paragraph", "issues":[{"severity":"high|medium|low",'
        '"shot_id":"saved shot id", "issue":"specific continuity risk", "fix":"specific editorial or reshoot fix"}]}. '
        'Review wardrobe, props, eyelines, emotional state, scene geography, speaker assignment, and the saved visual bible. '
        'Only cite shot ids present in the supplied data. Use an empty issues list when the sequence is coherent. Do not invent media facts.'
    )
    result, _ = _orchestrated_lmstudio_json(
        value, endpoint, instruction, context, max_tokens=2200, model=model,
        operation='continuity_review', replay={'handler': 'continuity_review'},
    )
    if not isinstance(result, dict):
        raise ValueError('LM Studio returned an invalid continuity review.')
    summary = str(result.get('summary', '') or '').strip()
    issues = result.get('issues', [])
    if not summary:
        raise ValueError('LM Studio continuity review needs a summary.')
    if not isinstance(issues, list):
        raise ValueError('LM Studio continuity review returned an invalid issue list.')
    valid_ids = {str(shot.get('id', '')) for shot in shots}
    normalized = []
    for issue in issues[:24]:
        if not isinstance(issue, dict):
            continue
        shot_id = str(issue.get('shot_id', '') or '').strip()
        severity = str(issue.get('severity', 'medium') or 'medium').strip().lower()
        detail = str(issue.get('issue', '') or '').strip()
        fix = str(issue.get('fix', '') or '').strip()
        if shot_id in valid_ids and detail and fix:
            normalized.append((severity if severity in {'high', 'medium', 'low'} else 'medium', shot_id, detail, fix))
    lines = ['## AI continuity review', f'**{len(normalized)} issue(s) found**', '', summary]
    if normalized:
        lines.extend(['', '### Suggested fixes'])
        for severity, shot_id, detail, fix in normalized:
            lines.append(f'- **{severity.upper()} · {shot_id}:** {detail} — *Fix:* {fix}')
    else:
        lines.extend(['', 'No shot-level continuity issues were returned. Keep the deterministic preflight check as the final render gate.'])
    return '\n'.join(lines)


def _ai_cut_source_fingerprints(project, episode):
    """Fingerprint the current rendered outputs used by an editorial plan."""
    fingerprints = {}
    for shot in episode.get('shots', []) if isinstance(episode.get('shots', []), list) else []:
        if str(shot.get('status', '')).lower() != 'rendered':
            continue
        shot_id = str(shot.get('id', '') or '').strip()
        if not shot_id:
            continue
        fingerprint = core.source_asset_fingerprint(project, shot.get('output_path', ''))
        if fingerprint and fingerprint.get('sha256'):
            fingerprints[shot_id] = fingerprint
    return fingerprints


def ai_cut_plan_state(value):
    """Hydrate the persisted local-AI editorial cut recommendation."""
    if not value:
        return [], 'No AI cut plan saved.', ''
    project, episode = load(value)
    edit = episode.get('edit', {}) if isinstance(episode.get('edit', {}), dict) else {}
    record = edit.get('ai_cut_plan', {}) if isinstance(edit.get('ai_cut_plan', {}), dict) else {}
    rows = record.get('rows', []) if isinstance(record.get('rows', []), list) else []
    if not record:
        return rows, 'No AI cut plan saved. Render shots, then ask the local writer for an editorial recommendation.', ''
    current = _ai_cut_source_fingerprints(project, episode)
    saved = record.get('source_fingerprints', {}) if isinstance(record.get('source_fingerprints', {}), dict) else {}
    stale = [key for key, fingerprint in saved.items() if current.get(key, {}).get('sha256') != (fingerprint or {}).get('sha256')]
    missing = [key for key in saved if key not in current]
    stamp = str(record.get('updated_at', '') or '').replace('T', ' ')[:19]
    status = f'AI cut plan saved · {len(rows)} recommendation(s)' + (f' · {stamp}' if stamp else '')
    if stale or missing:
        status += f' · stale for {len(stale) + len(missing)} shot(s); rerun after the latest render.'
    else:
        status += ' · current rendered outputs match the plan.'
    return rows, status, str(record.get('summary', '') or '')


def draft_ai_cut_plan(value, endpoint='', model=''):
    """Ask the local writer for a reviewable, non-destructive cut recommendation."""
    if not value:
        raise ValueError('Choose an episode before drafting an AI cut plan.')
    project, episode = load(value)
    shots = [
        shot for shot in sorted(episode.get('shots', []), key=lambda item: (item.get('order', 0), item.get('id', '')))
        if str(shot.get('status', '')).lower() == 'rendered' and Path(str(shot.get('output_path', '') or '') if Path(str(shot.get('output_path', '') or '')).is_absolute() else str(project / str(shot.get('output_path', '') or ''))).is_file()
    ]
    if not shots:
        raise ValueError('Render at least one shot before drafting an AI cut plan.')
    context_rows = []
    for shot in shots:
        direction = shot.get('direction', {}) if isinstance(shot.get('direction', {}), dict) else {}
        visual = shot.get('visual_review', {}) if isinstance(shot.get('visual_review', {}), dict) else {}
        review = visual.get('review', {}) if isinstance(visual.get('review', {}), dict) else {}
        media = shot.get('media', {}) if isinstance(shot.get('media', {}), dict) else {}
        context_rows.append({
            'order': shot.get('order', 0),
            'shot_id': shot.get('id', ''),
            'scene': shot.get('scene', ''),
            'shot_type': shot.get('shot_type', ''),
            'action': direction.get('action', shot.get('prompt', '')),
            'dialogue': shot.get('dialogue', ''),
            'include_in_cut': bool(shot.get('include_in_cut', True)),
            'current_decision': shot.get('review_rating', 'Unrated'),
            'visual_score': review.get('score', ''),
            'visual_summary': review.get('summary', ''),
            'visual_issues': review.get('issues', [])[:4] if isinstance(review.get('issues', []), list) else [],
            'duration_seconds': media.get('duration_seconds', shot.get('duration_seconds', 0)),
        })
    context = json.dumps({'title': episode.get('metadata', {}).get('title', ''), 'visual_bible': episode.get('visual_bible', {}), 'shots': context_rows}, ensure_ascii=False)
    if len(context) > 18000:
        context = context[:13000] + '\n...[middle shots omitted]...\n' + context[-4500:]
    instruction = (
        'You are a careful television editor preparing a reviewable cut plan. Return only valid JSON with exactly these keys: '
        '{"summary":"one concise editorial paragraph", "shots":[{"shot_id":"saved id", "recommendation":"Keep|Maybe|Reject", "reason":"specific reason based only on supplied direction, saved visual review, and media facts"}]}. '
        'Include every supplied shot exactly once. Use Reject only for a clear continuity, performance, or media problem; use Maybe when a human should compare coverage. Do not invent shot ids or media facts. This is a recommendation: do not claim that the plan has been applied.'
    )
    result, _ = _orchestrated_lmstudio_json(
        value, endpoint, instruction, context, max_tokens=2600, model=model,
        operation='editorial_cut_plan', replay={'handler': 'editorial_cut_plan'},
    )
    if not isinstance(result, dict) or not isinstance(result.get('shots'), list):
        raise ValueError('LM Studio returned no editorial shot recommendations.')
    valid_ids = {str(shot.get('id', '')) for shot in shots}
    received = {}
    for item in result.get('shots', []):
        if not isinstance(item, dict):
            continue
        shot_id = str(item.get('shot_id', '') or '').strip()
        if shot_id not in valid_ids or shot_id in received:
            continue
        recommendation = str(item.get('recommendation', 'Maybe') or 'Maybe').strip().title()
        if recommendation not in {'Keep', 'Maybe', 'Reject'}:
            recommendation = 'Maybe'
        reason = str(item.get('reason', '') or '').strip()
        if not reason:
            reason = 'Review the current take against adjacent coverage before locking the cut.'
        received[shot_id] = {'shot_id': shot_id, 'recommendation': recommendation, 'reason': reason[:1200]}
    missing_ids = [shot_id for shot_id in valid_ids if shot_id not in received]
    if missing_ids:
        raise ValueError(f'LM Studio omitted recommendations for: {", ".join(missing_ids[:5])}.')
    summary = str(result.get('summary', '') or '').strip()
    if not summary:
        raise ValueError('LM Studio editorial cut plan needs a summary.')
    rows = []
    for shot in shots:
        shot_id = str(shot.get('id', ''))
        recommendation = received[shot_id]
        rows.append([
            int(shot.get('order', 0) or 0),
            shot_id,
            recommendation['recommendation'],
            recommendation['reason'],
            str(shot.get('review_rating', 'Unrated') or 'Unrated'),
        ])
    record = {
        'version': 1,
        'provider': 'lmstudio',
        'model': str(model or '').strip(),
        'endpoint': str(endpoint or '').strip().rstrip('/'),
        'updated_at': core.now_iso(),
        'summary': summary,
        'recommendations': list(received.values()),
        'rows': rows,
        'source_fingerprints': _ai_cut_source_fingerprints(project, episode),
    }
    episode.setdefault('edit', {})['ai_cut_plan'] = record
    core.save_episode(project, episode)
    return f'AI cut plan saved · {len(rows)} recommendation(s). Review it before applying any inclusion changes.', rows, summary


def apply_ai_cut_plan(value):
    """Apply only current, explicitly saved AI inclusion recommendations."""
    if not value:
        raise ValueError('Choose an episode before applying an AI cut plan.')
    project, episode = load(value)
    record = episode.get('edit', {}).get('ai_cut_plan', {}) if isinstance(episode.get('edit', {}), dict) else {}
    if not isinstance(record, dict) or not record.get('recommendations'):
        raise ValueError('Draft an AI cut plan first.')
    current = _ai_cut_source_fingerprints(project, episode)
    saved = record.get('source_fingerprints', {}) if isinstance(record.get('source_fingerprints', {}), dict) else {}
    if any(current.get(key, {}).get('sha256') != (fingerprint or {}).get('sha256') for key, fingerprint in saved.items()):
        raise ValueError('The rendered output changed after this plan was drafted. Run the AI cut plan again before applying it.')
    shots = {str(shot.get('id', '')): shot for shot in episode.get('shots', [])}
    applied = 0
    rejected = 0
    for recommendation in record.get('recommendations', []):
        if not isinstance(recommendation, dict):
            continue
        shot = shots.get(str(recommendation.get('shot_id', '') or '').strip())
        if not shot:
            continue
        choice = str(recommendation.get('recommendation', 'Maybe') or 'Maybe').title()
        if choice not in {'Keep', 'Maybe', 'Reject'}:
            continue
        shot['ai_cut_recommendation'] = choice
        shot['ai_cut_reason'] = str(recommendation.get('reason', '') or '').strip()
        if choice == 'Reject':
            shot['include_in_cut'] = False
            rejected += 1
        elif choice == 'Keep':
            shot['include_in_cut'] = True
        applied += 1
    core.save_episode(project, episode)
    return f'Applied {applied} AI inclusion recommendation(s) · {rejected} shot(s) removed from the cut. Existing human take ratings were preserved; review the timeline before export.'


def load_workflow(value):
    if not value:
        return '768x448', 5, 8
    _, ep = load(value)
    workflow = ep.get('workflow', {})
    return workflow.get('resolution', '768x448'), int(workflow.get('profile', 5)), int(workflow.get('steps', 8))


def load_export_settings(value):
    if not value:
        return 'YouTube landscape · 1080p', core.EXPORT_SUBTITLE_MODES[0]
    _, ep = load(value)
    exports = ep.get('exports', {})
    profile = exports.get('profile', 'YouTube landscape · 1080p')
    subtitles = exports.get('subtitle_mode', core.EXPORT_SUBTITLE_MODES[0])
    # Early Windows packages could decode the UTF-8 middle dot as ``Â·``.
    # Normalize that legacy label when an episode is opened after an upgrade.
    if isinstance(profile, str):
        profile = profile.replace('Â·', '·')
    if profile not in core.EXPORT_PROFILES:
        profile = 'YouTube landscape · 1080p'
    if subtitles not in core.EXPORT_SUBTITLE_MODES:
        subtitles = core.EXPORT_SUBTITLE_MODES[0]
    return profile, subtitles


def save_workflow(value, resolution, profile, steps):
    if not value:
        raise ValueError('Choose an episode first.')
    if resolution not in {'768x448', '512x288'}:
        raise ValueError('Choose a supported landscape resolution.')
    try:
        profile = int(profile)
        steps = int(steps)
    except (TypeError, ValueError) as exc:
        raise ValueError('Profile and steps must be whole numbers.') from exc
    if profile not in {4, 5}:
        raise ValueError('Use profile 4 or 5 for this local GPU.')
    if not 4 <= steps <= 30:
        raise ValueError('Steps must be between 4 and 30.')
    path, ep = load(value)
    ep['workflow'].update(resolution=resolution, profile=profile, steps=steps)
    # Materialize the new workflow into every queue preset immediately. This
    # also marks previously rendered shots stale so a long episode cannot be
    # exported with settings from an older render pass.
    for shot in ep.get('shots', []):
        core.build_preset(path, ep, shot)
    core.save_episode(path, ep)
    stale = sum(bool(shot.get('stale_reason')) for shot in ep.get('shots', []))
    detail = f' {stale} rendered shot(s) queued for re-render.' if stale else ''
    return f'Render settings saved: {resolution}, profile {profile}, {steps} steps.{detail}'


def open_queue_shot(value, key):
    if not value or not key:
        raise ValueError('Choose a queued shot first.')
    _, ep = load(value)
    if not any(shot.get('id') == key for shot in ep.get('shots', [])):
        raise ValueError('That queued shot no longer exists. Refresh the studio.')
    shots = [(f'{shot["order"]:02d} · {shot["scene"]} · {shot["id"]}', shot['id'])
             for shot in sorted(ep.get('shots', []), key=lambda item: item.get('order', 0))]
    return f'{key} loaded into the shot inspector. Switch to Review to inspect or save it.', gr.Dropdown(choices=shots, value=key)


def save_story_plan(value, rows):
    if not value:
        raise ValueError('Choose an episode first.')
    path, ep = load(value)
    beats = sorted(ep.get('story_plan', {}).get('beats', []), key=lambda item: item.get('order', 0))
    if not beats:
        raise ValueError('Create a story plan before saving beat edits.')
    if not isinstance(rows, list) or len(rows) != len(beats):
        raise ValueError(f'Keep all {len(beats)} beat rows when saving edits.')
    for index, (beat, row) in enumerate(zip(beats, rows), start=1):
        if not isinstance(row, (list, tuple)) or len(row) < 4:
            raise ValueError(f'Beat {index:02d} is incomplete.')
        title = str(row[1] or '').strip()
        summary = str(row[2] or '').strip()
        try:
            minutes = float(row[3])
        except (TypeError, ValueError):
            raise ValueError(f'Beat {index:02d} needs a numeric planned length.')
        if not title or not summary:
            raise ValueError(f'Beat {index:02d} needs a title and summary.')
        if not 0.25 <= minutes <= 30:
            raise ValueError(f'Beat {index:02d} planned length must be between 0.25 and 30 minutes.')
        beat.update(title=title, summary=summary, planned_minutes=minutes)
    ep['story_plan']['beats'] = beats
    ep['story_plan']['status'] = 'edited'
    (path / 'story_plan.md').write_text(core.story_plan_markdown(ep), encoding='utf-8')
    core.save_episode(path, ep)
    return 'Beat edits saved. Review any drafted shot prompts that came from the changed summaries.', core.story_plan_markdown(ep), plan_rows(value), queue_rows(value)


def _json_from_model_text(text):
    cleaned = text.strip()
    if cleaned.startswith('```'):
        cleaned = cleaned.split('\n', 1)[1] if '\n' in cleaned else cleaned
        cleaned = cleaned.rsplit('```', 1)[0]
    start, end = cleaned.find('{'), cleaned.rfind('}')
    if start < 0 or end <= start:
        raise ValueError('LM Studio returned no JSON story plan.')
    try:
        return json.loads(cleaned[start:end + 1])
    except json.JSONDecodeError as exc:
        raise ValueError(f'LM Studio returned invalid story-plan JSON: {exc.msg}.') from exc


def _request_lmstudio_json(endpoint, instruction, user, max_tokens=1200, model=''):
    content, request = _request_lmstudio_text(endpoint, instruction, user, max_tokens=max_tokens, model=model)
    return _json_from_model_text(content), request


def _orchestrated_lmstudio_text(value, endpoint, instruction, user, *, max_tokens=1200, model='', operation='writing', replay=None):
    """Run one local LM Studio request as a persisted orchestrator job."""
    if not value:
        raise ValueError('Choose an episode before running the local AI provider.')
    path, _ = load(value)
    payload = {
        'operation': str(operation),
        'endpoint': str(endpoint or '').strip().rstrip('/'),
        'model': str(model or '').strip(),
        'max_tokens': int(max_tokens),
        'instruction': str(instruction),
        'user': str(user),
    }
    if isinstance(replay, dict) and replay:
        payload['replay'] = copy.deepcopy(replay)
    with ORCHESTRATOR.job(
        path,
        role='writing',
        model_id='writer-qwen3.8-9b-uncensored',
        kind='lmstudio_completion',
        payload=payload,
        endpoint=endpoint,
        current_model=model,
    ) as job:
        content, request = _request_lmstudio_text(endpoint, instruction, user, max_tokens=max_tokens, model=model)
        record_path = path / 'logs' / 'orchestrator' / f'{job["id"]}.json'
        atomic_write_json(record_path, {
            'job_id': job['id'],
            'operation': str(operation),
            'provider': 'lmstudio',
            'endpoint': str(endpoint or '').strip().rstrip('/'),
            'model': str(model or '').strip(),
            'max_tokens': int(max_tokens),
            'instruction': str(instruction),
            'user': str(user),
            'response': content,
        })
        ORCHESTRATOR.record_artifact(path, job['id'], record_path, kind='lmstudio_response')
        return content, request


def _orchestrated_lmstudio_json(value, endpoint, instruction, user, *, max_tokens=1200, model='', operation='writing', replay=None):
    content, request = _orchestrated_lmstudio_text(
        value, endpoint, instruction, user, max_tokens=max_tokens, model=model, operation=operation, replay=replay
    )
    return _json_from_model_text(content), request


def _request_lmstudio_text(endpoint, instruction, user, max_tokens=1200, model=''):
    base = endpoint.strip().rstrip('/')
    if not base:
        raise ValueError('Enter the local LM Studio endpoint first.')
    url = base + ('/chat/completions' if base.endswith('/v1') else '/v1/chat/completions')
    # Qwen3-family writers can spend the entire completion budget in hidden
    # reasoning and return no editorial text. Keep the local writing actions
    # deterministic and usable by disabling that mode explicitly.
    user_text = str(user).rstrip() + '\n/no_think'
    request_payload = {
        'messages': [
            {'role': 'system', 'content': instruction},
            {'role': 'user', 'content': user_text},
        ],
        'temperature': 0.7,
        'max_tokens': max_tokens,
        'chat_template_kwargs': {'enable_thinking': False},
    }
    model_text = str(model or '').strip()
    if model_text:
        request_payload['model'] = model_text
    body = json.dumps(request_payload).encode('utf-8')
    request = urllib.request.Request(url, data=body, headers={'Content-Type': 'application/json'}, method='POST')
    try:
        with urllib.request.urlopen(request, timeout=120) as response:
            payload = json.loads(response.read().decode('utf-8'))
    except urllib.error.URLError as exc:
        raise ValueError(f'Could not reach LM Studio at {base}. Start its local server and load a text model.') from exc
    except (TimeoutError, OSError) as exc:
        raise ValueError(f'LM Studio did not respond at {base}.') from exc
    try:
        content = payload['choices'][0]['message']['content']
    except (KeyError, IndexError, TypeError) as exc:
        raise ValueError('LM Studio returned no chat completion.') from exc
    if not isinstance(content, str) or not content.strip():
        raise ValueError('LM Studio returned an empty chat completion.')
    return content, request


def _request_lmstudio_vision(endpoint, instruction, user, image_path, max_tokens=1600, model=''):
    """Send one local frame to LM Studio's OpenAI-compatible vision endpoint."""
    base = str(endpoint or '').strip().rstrip('/')
    if not base:
        raise ValueError('Enter the local LM Studio endpoint first.')
    image = Path(image_path)
    if not image.is_file():
        raise ValueError(f'Review frame is missing: {image}')
    mime = mimetypes.guess_type(image.name)[0] or 'image/jpeg'
    encoded = base64.b64encode(image.read_bytes()).decode('ascii')
    url = base + ('/chat/completions' if base.endswith('/v1') else '/v1/chat/completions')
    # Qwen3 can still enter a long hidden reasoning pass for image prompts even
    # when LM Studio receives enable_thinking=false. The explicit control token
    # keeps an interactive editorial review focused on the saved JSON answer.
    vision_user = str(user).rstrip() + '\n/no_think'
    request_payload = {
        'messages': [
            {'role': 'system', 'content': instruction},
            {'role': 'user', 'content': [
                {'type': 'text', 'text': vision_user},
                {'type': 'image_url', 'image_url': {'url': f'data:{mime};base64,{encoded}'}},
            ]},
        ],
        'temperature': 0.35,
        'max_tokens': int(max_tokens),
        # Qwen3's hidden reasoning can consume the whole interactive budget
        # before it emits the JSON editorial answer. LM Studio accepts this
        # OpenAI-compatible template hint and still returns the answer text.
        'chat_template_kwargs': {'enable_thinking': False},
    }
    model_text = str(model or '').strip()
    if model_text:
        request_payload['model'] = model_text
    body = json.dumps(request_payload).encode('utf-8')
    request = urllib.request.Request(url, data=body, headers={'Content-Type': 'application/json'}, method='POST')
    try:
        with urllib.request.urlopen(request, timeout=180) as response:
            payload = json.loads(response.read().decode('utf-8'))
    except urllib.error.URLError as exc:
        raise ValueError(f'Could not reach LM Studio at {base}. Start its local server and load a vision-capable model.') from exc
    except (TimeoutError, OSError) as exc:
        raise ValueError(f'LM Studio did not respond at {base}.') from exc
    try:
        content = payload['choices'][0]['message']['content']
    except (KeyError, IndexError, TypeError) as exc:
        raise ValueError('LM Studio returned no vision completion.') from exc
    if isinstance(content, list):
        content = ''.join(
            str(item.get('text', '')) for item in content
            if isinstance(item, dict) and item.get('type') in {None, 'text'}
        )
    if not isinstance(content, str) or not content.strip():
        raise ValueError('LM Studio returned an empty vision completion.')
    return content, request


def _vision_model_id(model=''):
    """Use the registered multimodal model when the shared AI field still points at the writer."""
    requested = str(model or '').strip()
    review = str(ORCHESTRATOR.model('review-qwen3.5-9b').get('local_model_id', '') or '').strip()
    writer = str(ORCHESTRATOR.model('writer-qwen3.8-9b-uncensored').get('local_model_id', '') or '').strip()
    return review if not requested or requested == writer else requested


def _orchestrated_lmstudio_vision(value, endpoint, instruction, user, image_path, *, max_tokens=1600, model='', operation='visual_take_review', replay=None):
    """Run and persist a local multimodal review through the episode orchestrator."""
    if not value:
        raise ValueError('Choose an episode before running the local AI provider.')
    path, _ = load(value)
    selected_model = _vision_model_id(model)
    payload = {
        'operation': str(operation),
        'endpoint': str(endpoint or '').strip().rstrip('/'),
        'model': selected_model,
        'image_path': str(Path(image_path).resolve()),
        'max_tokens': int(max_tokens),
        'instruction': str(instruction),
        'user': str(user),
    }
    if isinstance(replay, dict) and replay:
        payload['replay'] = copy.deepcopy(replay)
    with ORCHESTRATOR.job(
        path,
        role='review',
        model_id='review-qwen3.5-9b',
        kind='visual_take_review',
        payload=payload,
        endpoint=endpoint,
        current_model=selected_model,
    ) as job:
        content, request = _request_lmstudio_vision(endpoint, instruction, user, image_path, max_tokens=max_tokens, model=selected_model)
        record_path = path / 'logs' / 'orchestrator' / f'{job["id"]}.json'
        atomic_write_json(record_path, {
            'job_id': job['id'],
            'operation': str(operation),
            'provider': 'lmstudio',
            'endpoint': str(endpoint or '').strip().rstrip('/'),
            'model': selected_model,
            'image_path': str(Path(image_path).resolve()),
            'max_tokens': int(max_tokens),
            'instruction': str(instruction),
            'user': str(user),
            'response': content,
        })
        ORCHESTRATOR.record_artifact(path, job['id'], record_path, kind='lmstudio_vision_response')
        return content, request, job


def _request_lmstudio_plan(endpoint, title, premise, target_minutes, model='', project_value=None):
    instruction = (
        'You are a television drama story editor. Return only valid JSON with exactly 12 beats in this shape: '
        '{"beats":[{"title":"short beat title","summary":"specific playable dramatic action in 2-3 sentences",'
        '"planned_minutes":4.0}]}. Use adult fictional characters, grounded cause and effect, and a clear escalation. '
        'Do not include markdown, commentary, or extra keys.'
    )
    user = f'Episode title: {title}\nPremise: {premise}\nTarget length: {target_minutes:g} minutes.'
    if project_value:
        plan, _ = _orchestrated_lmstudio_json(
            project_value, endpoint, instruction, user, max_tokens=2400, model=model,
            operation='story_plan', replay={'handler': 'story_plan', 'premise': premise, 'target_minutes': float(target_minutes)},
        )
    else:
        plan, _ = _request_lmstudio_json(endpoint, instruction, user, max_tokens=2400, model=model)
    beats = plan.get('beats') if isinstance(plan, dict) else None
    if not isinstance(beats, list) or len(beats) != 12:
        raise ValueError('LM Studio must return exactly 12 story beats.')
    normalized = []
    for index, beat in enumerate(beats, start=1):
        if not isinstance(beat, dict):
            raise ValueError(f'LM Studio beat {index:02d} is not an object.')
        title_text = str(beat.get('title', '')).strip()
        summary_text = str(beat.get('summary', '')).strip()
        try:
            minutes = float(beat.get('planned_minutes', 0))
        except (TypeError, ValueError):
            minutes = 0
        if not title_text or not summary_text or not 0.25 <= minutes <= 30:
            raise ValueError(f'LM Studio beat {index:02d} needs a title, summary, and length from 0.25 to 30 minutes.')
        normalized.append((title_text, summary_text, minutes))
    return normalized


def _lmstudio_model_ids(endpoint):
    """Return model ids from a local OpenAI-compatible LM Studio server."""
    base = str(endpoint or '').strip().rstrip('/')
    if not base:
        raise ValueError('Enter the local LM Studio endpoint first.')
    url = base + ('/models' if base.endswith('/v1') else '/v1/models')
    request = urllib.request.Request(url, headers={'Accept': 'application/json'}, method='GET')
    with urllib.request.urlopen(request, timeout=8) as response:
        payload = json.loads(response.read().decode('utf-8'))
    models = payload.get('data', []) if isinstance(payload, dict) else []
    if not isinstance(models, list):
        models = []
    model_ids = [str(item.get('id', '')).strip() for item in models
                 if isinstance(item, dict) and str(item.get('id', '')).strip()]
    return base, model_ids


def _lmstudio_error_status(endpoint, exc):
    base = str(endpoint or '').strip().rstrip('/') or 'the configured endpoint'
    if isinstance(exc, urllib.error.URLError):
        return f'LM Studio is offline at {base}. Start its local server, then test again.'
    if isinstance(exc, (TimeoutError, OSError)):
        return f'LM Studio did not respond at {base}. Check the local server and port.'
    if isinstance(exc, (UnicodeDecodeError, json.JSONDecodeError)):
        return 'LM Studio responded, but its model list was not valid JSON.'
    if isinstance(exc, ValueError):
        return str(exc)
    return f'LM Studio model discovery failed at {base}: {exc}'


def lmstudio_connection_status(endpoint):
    """Check the local OpenAI-compatible LM Studio server without generating text."""
    try:
        _, model_ids = _lmstudio_model_ids(endpoint)
    except Exception as exc:
        return _lmstudio_error_status(endpoint, exc)
    if model_ids:
        preview = ', '.join(model_ids[:3]) + ('…' if len(model_ids) > 3 else '')
        return f'LM Studio ready · {len(model_ids)} model(s) available: {preview}'
    return 'LM Studio server is reachable, but no loaded text models were reported.'


def lmstudio_model_choices(endpoint, current=''):
    """Discover local model ids and return a hydrated model dropdown plus status."""
    current_text = str(current or '').strip()
    try:
        _, model_ids = _lmstudio_model_ids(endpoint)
        choices = list(model_ids)
        if current_text and current_text not in choices:
            choices.insert(0, current_text)
        value = current_text if current_text in choices else (choices[0] if choices else None)
        if model_ids:
            preview = ', '.join(model_ids[:3]) + ('…' if len(model_ids) > 3 else '')
            status = f'LM Studio ready · {len(model_ids)} model(s) available: {preview}'
        else:
            status = 'LM Studio server is reachable, but no loaded text models were reported.'
        return gr.Dropdown(choices=choices, value=value), status
    except Exception as exc:
        choices = [current_text] if current_text else []
        return gr.Dropdown(choices=choices, value=current_text or None), _lmstudio_error_status(endpoint, exc)


def load_ai_settings(value):
    """Load episode-scoped local AI settings for the Story & Queue controls."""
    default = ('http://127.0.0.1:1234', '')
    if not value:
        return default
    _, ep = load(value)
    settings = ep.get('ai', {}) if isinstance(ep.get('ai', {}), dict) else {}
    endpoint = str(settings.get('endpoint', default[0]) or default[0]).strip()
    model = str(settings.get('model', '') or '').strip()
    return endpoint or default[0], model


def load_ai_settings_and_discover(value):
    """Hydrate the saved AI settings and discover loaded LM Studio models.

    Opening an episode should leave the writing controls usable immediately.
    Discovery is read-only and falls back to the saved model when LM Studio is
    offline, so startup never loses a reproducible episode setting.
    """
    endpoint, model = load_ai_settings(value)
    dropdown, status = lmstudio_model_choices(endpoint, model)
    choices = [str(item[1]).strip() for item in (dropdown.choices or []) if isinstance(item, (list, tuple)) and len(item) > 1 and str(item[1]).strip()]
    available = {item.casefold(): item for item in choices}
    try:
        writer_id = str(ORCHESTRATOR.model('writer-qwen3.8-9b-uncensored').get('local_model_id', '') or '').strip()
    except (KeyError, TypeError, AttributeError):
        writer_id = ''
    try:
        review_id = str(ORCHESTRATOR.model('review-qwen3.5-9b').get('local_model_id', '') or '').strip()
    except (KeyError, TypeError, AttributeError):
        review_id = ''
    saved = str(model or '').strip()
    selected = available.get(saved.casefold()) if saved else None
    # The shared AI field is used for writing. Do not silently keep the
    # visual-review model here after a previous review job; prefer the exact
    # registered writer model, then the first non-review loaded model.
    if saved and review_id and saved.casefold() == review_id.casefold():
        selected = None
    if not selected and writer_id:
        selected = available.get(writer_id.casefold())
    if not selected:
        selected = next((item for item in choices if not review_id or item.casefold() != review_id.casefold()), None)
    if not selected and choices:
        selected = choices[0]
    if selected:
        dropdown = gr.Dropdown(choices=dropdown.choices, value=selected)
        status = f'{status} · Writing model selected: {selected}'
    return endpoint, dropdown, status


def load_comfyui_settings(value):
    """Load episode-scoped still-provider settings for every storyboard/reference pass."""
    defaults = ('http://127.0.0.1:8188', 'sd_xl_base_1.0.safetensors', 'SDXL baseline')
    if not value:
        return defaults
    _, ep = load(value)
    settings = ep.get('comfyui', {}) if isinstance(ep.get('comfyui', {}), dict) else {}
    endpoint = str(settings.get('endpoint', defaults[0]) or defaults[0]).strip().rstrip('/')
    checkpoint = str(settings.get('checkpoint', defaults[1]) or defaults[1]).strip()
    identity_mode = str(settings.get('identity_mode', defaults[2]) or defaults[2]).strip()
    return endpoint or defaults[0], checkpoint or defaults[1], identity_mode or defaults[2]


def save_comfyui_settings(value, endpoint, checkpoint, identity_mode):
    """Persist the local ComfyUI route used by subsequent reference and storyboard work."""
    if not value:
        raise ValueError('Choose an episode first.')
    endpoint_text = str(endpoint or '').strip().rstrip('/')
    checkpoint_text = str(checkpoint or '').strip()
    identity_text = str(identity_mode or 'SDXL baseline').strip() or 'SDXL baseline'
    if not endpoint_text:
        raise ValueError('Enter the local ComfyUI endpoint first.')
    if not checkpoint_text and 'flux.2 klein' not in identity_text.lower():
        raise ValueError('Enter or discover an SDXL checkpoint first.')
    path, ep = load(value)
    ep['comfyui'] = {
        'endpoint': endpoint_text,
        'checkpoint': checkpoint_text,
        'identity_mode': identity_text,
        'updated_at': core.now_iso(),
    }
    core.save_episode(path, ep)
    return f'ComfyUI settings saved for this episode · {identity_text} · {checkpoint_text or "native FLUX components"}.'


def _remember_comfyui_settings(path, ep, endpoint, checkpoint, identity_mode):
    """Save the route used by a successful or attempted still-provider operation."""
    ep['comfyui'] = {
        'endpoint': str(endpoint or 'http://127.0.0.1:8188').strip().rstrip('/'),
        'checkpoint': str(checkpoint or '').strip(),
        'identity_mode': str(identity_mode or 'SDXL baseline').strip() or 'SDXL baseline',
        'updated_at': core.now_iso(),
    }
    core.save_episode(path, ep)


def save_ai_settings(value, endpoint, model=''):
    """Persist the local model endpoint and explicit model id on the active episode."""
    if not value:
        raise ValueError('Choose an episode first.')
    endpoint_text = str(endpoint or '').strip().rstrip('/')
    if not endpoint_text:
        raise ValueError('Enter the local LM Studio endpoint first.')
    path, ep = load(value)
    ep['ai'] = {
        'provider': 'lmstudio',
        'endpoint': endpoint_text,
        'model': str(model or '').strip(),
    }
    core.save_episode(path, ep)
    chosen = str(model or '').strip()
    return f'Local AI settings saved for this episode · {chosen or "model selected by server"}.'


def draft_screenplay_with_ai(value, premise='', endpoint='', model=''):
    """Draft an unsaved screenplay with the local text model for review."""
    if not value:
        raise ValueError('Choose an episode first.')
    _, ep = load(value)
    metadata = ep.get('metadata', {})
    premise_text = str(premise or '').strip() or str(metadata.get('logline', '') or '').strip()
    if not premise_text:
        raise ValueError('Add an episode premise before drafting a screenplay.')
    target_minutes = float(metadata.get('target_minutes', 60) or 60)
    instruction = (
        'You are a television drama screenwriter. Return only plain screenplay text, with no markdown fences or commentary. '
        'Write a compact, filmable opening sequence for an adult fictional drama: 3 to 6 scenes, specific action, natural '
        'dialogue, and a clear turn at the end. Every scene must start with a conventional INT. or EXT. scene heading. '
        'Use uppercase character cues on their own lines, followed by spoken lines. Keep the total draft suitable for review '
        'before expanding toward the episode target.'
    )
    user = f'Episode title: {metadata.get("title", "Untitled") }\nPremise: {premise_text}\nTarget episode length: {target_minutes:g} minutes.'
    screenplay, _ = _orchestrated_lmstudio_text(
        value, endpoint, instruction, user, max_tokens=3200, model=model,
        operation='screenplay_draft', replay={'handler': 'screenplay_draft', 'premise': premise_text},
    )
    cleaned = screenplay.strip()
    if cleaned.startswith('```'):
        cleaned = cleaned.split('\n', 1)[1] if '\n' in cleaned else cleaned
        cleaned = cleaned.rsplit('```', 1)[0].strip()
    scenes = core.parse_screenplay(cleaned)
    if not scenes:
        raise ValueError('LM Studio returned no recognizable INT./EXT. screenplay scenes.')
    return (
        f'Local AI drafted {len(scenes)} screenplay scene(s). Review the text, then press Save & parse screenplay.',
        cleaned,
        screenplay_scene_rows(scenes),
    )


def expand_screenplay_from_plan_with_ai(value, endpoint='', model=''):
    """Turn the saved twelve-beat plan into an unsaved, reviewable screenplay draft."""
    if not value:
        raise ValueError('Choose an episode first.')
    _, ep = load(value)
    beats = ep.get('story_plan', {}).get('beats', []) if isinstance(ep.get('story_plan', {}), dict) else []
    if not isinstance(beats, list) or not beats:
        raise ValueError('Create a story plan before expanding it into a screenplay.')
    metadata = ep.get('metadata', {}) if isinstance(ep.get('metadata', {}), dict) else {}
    characters = ep.get('characters', {}) if isinstance(ep.get('characters', {}), dict) else {}
    cast = [
        {'name': item.get('name', key), 'appearance': item.get('description', ''), 'voice': item.get('voice_description', '')}
        for key, item in characters.items() if isinstance(item, dict)
    ]
    plan = [
        {'order': beat.get('order', index + 1), 'title': beat.get('title', ''), 'summary': beat.get('summary', ''), 'minutes': beat.get('planned_minutes', 0)}
        for index, beat in enumerate(beats) if isinstance(beat, dict)
    ]
    instruction = (
        'You are a television drama screenwriter expanding a saved episode plan. Return only plain screenplay text with no markdown fences, commentary, or scene numbering. '
        'Write one filmable scene for each supplied beat, in the same order. Every scene must begin with a conventional INT. or EXT. heading, followed by concrete action. '
        'Use uppercase character cues on their own lines before spoken dialogue. Keep adult fictional characters, grounded cause and effect, escalating emotional stakes, and a visible turn at the end of each scene. '
        'Preserve the beat titles and summaries as dramatic intent; do not invent a different premise. This is a reviewable production draft, so prefer specific playable action and natural dialogue over exposition.'
    )
    user = json.dumps({
        'episode': metadata.get('title', 'Untitled'),
        'premise': metadata.get('logline', ''),
        'target_minutes': metadata.get('target_minutes', 60),
        'cast': cast,
        'beats': plan,
        'visual_bible': ep.get('visual_bible', {}),
    }, ensure_ascii=False)
    screenplay, _ = _orchestrated_lmstudio_text(
        value, endpoint, instruction, user, max_tokens=7000, model=model,
        operation='screenplay_expand_from_plan', replay={'handler': 'screenplay_expand_from_plan'},
    )
    cleaned = screenplay.strip()
    if cleaned.startswith('```'):
        cleaned = cleaned.split('\n', 1)[1] if '\n' in cleaned else cleaned
        cleaned = cleaned.rsplit('```', 1)[0].strip()
    scenes = core.parse_screenplay(cleaned)
    if len(scenes) < len(plan):
        raise ValueError(f'LM Studio returned {len(scenes)} screenplay scene(s); the expanded draft needs at least {len(plan)}.')
    return (
        f'Local AI expanded {len(scenes)} screenplay scene(s) from the saved plan. Review the draft, then press Save & parse screenplay.',
        cleaned,
        screenplay_scene_rows(scenes),
    )


def draft_scene_coverage_with_ai(value, scene_id, endpoint='', model=''):
    """Create a tailored, reviewable shot package for one saved screenplay scene."""
    if not value:
        raise ValueError('Choose an episode first.')
    if not scene_id:
        raise ValueError('Save a screenplay and choose a scene before generating coverage.')
    path, ep = load(value)
    _, _, scenes = core.load_screenplay(value)
    scene = next((item for item in scenes if item.get('id') == scene_id), None)
    if not scene:
        raise ValueError('That screenplay scene no longer exists. Save the screenplay and refresh the scene picker.')
    if any(item.get('script_scene_id') == scene_id and item.get('coverage_source') == 'ai' for item in ep.get('shots', [])):
        return f'AI coverage already exists for {scene.get("heading", scene_id)}. Review or duplicate those shots in Review before adding more.', queue_rows(value)
    character_map = {str(item.get('name', '')).strip().casefold(): key for key, item in ep.get('characters', {}).items()}
    scene_character_ids = [character_map[name.casefold()] for name in scene.get('characters', []) if name.casefold() in character_map]
    character_text = 'No saved cast is linked to this scene yet.'
    if scene_character_ids:
        character_text = ' '.join(
            f'{ep["characters"][key].get("name", key)}: {ep["characters"][key].get("description", "")}'
            for key in scene_character_ids
        )
    instruction = (
        'You are a television drama director planning coverage. Return only valid JSON with one key, "shots". '
        'The value must contain 3 to 8 objects, each with exactly these keys: '
        '{"shot_type":"establishing|dialogue|reaction|insert|transition",'
        '"action":"specific filmable action in 1-2 sentences",'
        '"dialogue":"one exact spoken line or an empty string",'
        '"camera":"brief framing or movement direction",'
        '"continuity_notes":"wardrobe, prop, eyeline, and emotional-state notes",'
        '"speaker":"character name or an empty string"}. '
        'Cover the scene with an establishing view, story action, dialogue or reaction, and a useful insert when appropriate. '
        'Use adult fictional characters, natural speech, and grounded cause and effect. Do not include markdown or extra keys.'
    )
    user = (
        f'Episode: {ep["metadata"].get("title", "Untitled")}\nScene heading: {scene.get("heading", "Scene")}\n'
        f'Scene action: {scene.get("action", "")}\nScripted dialogue: {scene.get("dialogue", "")}\n'
        f'Characters: {character_text}'
    )
    result, _ = _orchestrated_lmstudio_json(
        value, endpoint, instruction, user, max_tokens=2600, model=model,
        operation='scene_coverage', replay={'handler': 'scene_coverage', 'scene_id': scene_id},
    )
    proposals = result.get('shots') if isinstance(result, dict) else None
    if not isinstance(proposals, list) or not 3 <= len(proposals) <= 8:
        raise ValueError('LM Studio scene coverage must contain between 3 and 8 shots.')
    allowed_types = {template['shot_type']: template for template in SHOT_TEMPLATES.values()}
    default_speaker = scene_character_ids[0] if scene_character_ids else ''
    character_name_map = {str(ep['characters'][key].get('name', key)).strip().casefold(): key for key in scene_character_ids}
    created = 0
    for index, proposal in enumerate(proposals, start=1):
        if not isinstance(proposal, dict):
            raise ValueError(f'AI coverage shot {index:02d} is not an object.')
        shot_type = str(proposal.get('shot_type', '')).strip().lower()
        action = str(proposal.get('action', '')).strip()
        dialogue = str(proposal.get('dialogue', '') or '').strip()
        camera = str(proposal.get('camera', '') or '').strip()
        continuity = str(proposal.get('continuity_notes', '') or '').strip()
        speaker_name = str(proposal.get('speaker', '') or '').strip().casefold()
        speaker_id = character_name_map.get(speaker_name, default_speaker if dialogue else '')
        if shot_type not in allowed_types or not action or not continuity:
            raise ValueError(f'AI coverage shot {index:02d} needs a valid type, action, and continuity notes.')
        template = allowed_types[shot_type]
        prompt = f'Grounded live-action drama. {camera + ". " if camera else ""}{action}'
        shot_id = f'{core.slugify(scene_id)}_ai_{index:02d}_{shot_type}'
        reference = ''
        for character_id in scene_character_ids:
            references = ep.get('characters', {}).get(character_id, {}).get('reference_images') or []
            reference = ep.get('characters', {}).get(character_id, {}).get('reference_image', '') or (references[0] if references else '')
            if reference:
                break
        core.add_shot(path, shot_id, scene.get('heading', 'Scene'), shot_type, prompt, 5.0, dialogue, reference,
                      scene_character_ids, voice_id=ep.get('characters', {}).get(speaker_id, {}).get('voice_id', ''),
                      seed=72000 + int(scene.get('order', 0) or 0) * 100 + index,
                      notes=continuity, speaker_id=speaker_id)
        path, ep = load(value)
        shot = ep['shots'][-1]
        shot['script_scene_id'] = scene_id
        shot['script_slot'] = f'ai:{index}:{shot_type}'
        shot['coverage_source'] = 'ai'
        shot['direction'] = dict(action=action, framing=template['framing'], movement=template['movement'],
                                 lighting=template['lighting'], location=scene.get('heading', 'Scene'),
                                 lens=template['lens'], depth=template['depth'])
        core.build_preset(path, ep, shot)
        shot['status'] = 'draft'
        core.save_episode(path, ep)
        created += 1
    return f'Local AI created {created} tailored shots for {scene.get("heading", scene_id)}. Review them in Review before rendering.', queue_rows(value)


def _ai_coverage_candidates(value):
    """Return saved screenplay scenes that do not yet have AI coverage."""
    if not value:
        return [], None, None
    path, episode = load(value)
    _, _, scenes = core.load_screenplay(value)
    candidates = []
    for scene in sorted(scenes, key=lambda item: int(item.get('order', 0) or 0)):
        scene_id = str(scene.get('id', '') or '').strip()
        if not scene_id:
            continue
        covered = any(
            str(item.get('script_scene_id', '') or '') == scene_id
            and str(item.get('coverage_source', '') or '') == 'ai'
            for item in episode.get('shots', [])
        )
        if not covered:
            candidates.append(scene)
    return candidates, path, episode


def ai_scene_coverage_preflight(value, endpoint='', model=''):
    """Check the local writer and list screenplay scenes awaiting coverage."""
    if not value:
        return [], 'Choose an episode before running AI coverage preflight.'
    candidates, _, episode = _ai_coverage_candidates(value)
    _, _, scenes = core.load_screenplay(value)
    if not scenes:
        return [], 'AI coverage preflight blocked · save a screenplay with scene headings first.'
    try:
        _, model_ids = _lmstudio_model_ids(endpoint)
        provider_detail = f'LM Studio reachable · {len(model_ids)} model(s) available.'
    except Exception as exc:
        provider_detail = _lmstudio_error_status(endpoint, exc)
        model_ids = []
    rows = []
    candidate_ids = {str(item.get('id', '') or '') for item in candidates}
    for scene in sorted(scenes, key=lambda item: int(item.get('order', 0) or 0)):
        scene_id = str(scene.get('id', '') or '')
        covered = scene_id not in candidate_ids
        if covered:
            result, detail = 'Existing', 'AI coverage is already saved for this scene.'
        elif not model_ids and provider_detail.lower().startswith('lm studio'):
            result, detail = 'Blocked', provider_detail
        elif not model_ids and 'reachable' not in provider_detail.lower():
            result, detail = 'Blocked', provider_detail
        else:
            result, detail = 'Ready', f'{provider_detail} {model or "Registered writer model will be selected."}'
        rows.append([f'{int(scene.get("order", 0) or 0):02d} · {scene.get("heading", scene_id)}', scene_id, result, detail])
    if not candidates:
        return rows, f'AI coverage preflight skipped · all {len(scenes)} screenplay scene(s) already have saved coverage.'
    blocked = sum(row[2] == 'Blocked' for row in rows)
    if blocked:
        return rows, f'AI coverage preflight blocked · {blocked}/{len(candidates)} scene(s) need the local writer.'
    return rows, f'AI coverage preflight passed · {len(candidates)}/{len(scenes)} scene(s) ready for a local coverage pass.'


def generate_all_scene_coverage_live(value, endpoint='', model=''):
    """Generate tailored coverage for every uncovered screenplay scene in order."""
    if not value:
        raise ValueError('Choose an episode first.')
    if not LOCK.acquire(blocking=False):
        raise gr.Error('Another operation is running.')
    run_id = None
    completed_ids = []
    failed_ids = []

    def finish_run(run_status, *, error=None, stop_requested=None):
        if not run_id:
            return
        try:
            core.update_batch_run(
                value,
                run_id,
                status=run_status,
                completed_shots=completed_ids,
                failed_shots=failed_ids,
                stop_requested=stop_requested,
                error=error,
                finished=True,
            )
        except Exception:
            pass

    try:
        rows, preflight_status = ai_scene_coverage_preflight(value, endpoint, model)
        if preflight_status.startswith('AI coverage preflight blocked'):
            raise ValueError(preflight_status)
        candidates, _, _ = _ai_coverage_candidates(value)
        if not candidates:
            yield rows, preflight_status
            return
        scene_ids = [str(scene.get('id', '') or '') for scene in candidates]
        _, run_id = core.begin_batch_run(
            value,
            scene_ids,
            'AI scene coverage',
            kind='scene_coverage',
            settings={'endpoint': str(endpoint or '').strip(), 'model': str(model or '').strip()},
        )
        BATCH_CANCEL.clear()
        BATCH_PAUSE.clear()
        started = time.monotonic()
        total = len(candidates)
        yield rows, f'AI coverage pass queued · {total} screenplay scene(s) in order.'
        for index, scene in enumerate(candidates, start=1):
            scene_id = str(scene.get('id', '') or '')
            while BATCH_PAUSE.is_set() and not BATCH_CANCEL.is_set():
                yield rows, f'AI coverage pass paused · {len(completed_ids)}/{total} scenes complete · click Resume to continue.'
                time.sleep(2)
            if BATCH_CANCEL.is_set():
                finish_run('stopped', stop_requested=True)
                yield rows, f'AI coverage pass stopped · {len(completed_ids)}/{total} scenes complete. The remaining scenes are ready to resume.'
                return
            done = threading.Event()
            result = []
            errors = []

            def worker(selected_scene=scene_id):
                try:
                    result.append(draft_scene_coverage_with_ai(value, selected_scene, endpoint, model))
                except Exception as exc:
                    errors.append(exc)
                finally:
                    done.set()

            core.update_batch_run(value, run_id, current_shot=scene_id, stage='scene_coverage')
            thread = threading.Thread(target=worker, daemon=True)
            thread.start()
            while not done.wait(2):
                elapsed = int(time.monotonic() - started)
                if BATCH_CANCEL.is_set():
                    yield rows, f'Stop requested · finishing scene {index}/{total} · {scene_id} · {elapsed//60}m {elapsed%60:02d}s elapsed.'
                elif BATCH_PAUSE.is_set():
                    yield rows, f'Pause requested · finishing scene {index}/{total} · {scene_id} · {elapsed//60}m {elapsed%60:02d}s elapsed.'
                else:
                    yield rows, f'Generating AI coverage {index}/{total} · {scene_id} · {elapsed//60}m {elapsed%60:02d}s elapsed.'
            if errors:
                failed_ids.append(scene_id)
                failure = str(errors[0])
                finish_run('failed', error=failure)
                yield rows, f'AI coverage pass stopped at {scene_id}: {failure}'
                return
            completed_ids.append(scene_id)
            try:
                core.update_batch_run(value, run_id, completed_shots=completed_ids, failed_shots=failed_ids, current_shot='')
            except Exception:
                pass
            rows, _ = ai_scene_coverage_preflight(value, endpoint, model)
            if BATCH_CANCEL.is_set():
                finish_run('stopped', stop_requested=True)
                yield rows, f'AI coverage pass stopped after {index}/{total} · {scene_id}. The remaining scenes are ready to resume.'
                return
            yield rows, f'Completed AI coverage {index}/{total} · {scene_id}. {result[0][0] if result else "Coverage saved."}'
        elapsed = int(time.monotonic() - started)
        finish_run('completed')
        yield rows, f'AI coverage pass complete · {total} scene(s) covered in {elapsed//60}m {elapsed%60:02d}s.'
    finally:
        BATCH_CANCEL.clear()
        BATCH_PAUSE.clear()
        LOCK.release()


def draft_visual_bible_with_ai(value, endpoint='', model=''):
    """Create a repeatable visual direction from the approved narrative evidence."""
    if not value:
        raise ValueError('Choose an episode first.')
    _, episode = load(value)
    metadata = episode.get('metadata', {}) if isinstance(episode.get('metadata', {}), dict) else {}
    plan = episode.get('story_plan', {}) if isinstance(episode.get('story_plan', {}), dict) else {}
    script = episode.get('script', {}) if isinstance(episode.get('script', {}), dict) else {}
    scenes = script.get('scenes', []) if isinstance(script.get('scenes', []), list) else []
    instruction = (
        'You are the visual director for a grounded live-action adult television drama. '
        'Return only valid JSON with exactly these string fields: '
        '{"tone":"genre and performance tone","palette":"color and production design",'
        '"camera_language":"repeatable framing, lens, and movement rules",'
        '"continuity_rules":"short concrete wardrobe, geography, prop, and time-of-day rules"}. '
        'Make the direction practical for landscape 16:9 shots, stable character identity, restrained performances, '
        'and a small local production. Do not mention AI, models, software, or technical generation settings.'
    )
    user = json.dumps({
        'title': metadata.get('title', 'Untitled episode'),
        'premise': plan.get('premise', metadata.get('logline', '')),
        'beats': [
            {'title': item.get('title', ''), 'summary': item.get('summary', '')}
            for item in (plan.get('beats', []) or []) if isinstance(item, dict)
        ],
        'scenes': [
            {'heading': item.get('heading', ''), 'action': item.get('action', ''), 'dialogue': item.get('dialogue', '')}
            for item in scenes[:16] if isinstance(item, dict)
        ],
    }, ensure_ascii=False)
    result, _ = _orchestrated_lmstudio_json(
        value, endpoint, instruction, user, max_tokens=1200, model=model,
        operation='visual_bible_draft', replay={'handler': 'visual_bible_draft'},
    )
    if not isinstance(result, dict):
        raise ValueError('The local writer returned no usable visual direction.')
    keys = ('tone', 'palette', 'camera_language', 'continuity_rules')
    proposed = {key: str(result.get(key, '') or '').strip()[:1600] for key in keys}
    if sum(bool(proposed[key]) for key in keys) < 3:
        raise ValueError('The local writer returned an incomplete visual direction. Retry the story package.')

    path, episode = load(value)
    existing = episode.get('visual_bible', {}) if isinstance(episode.get('visual_bible', {}), dict) else {}
    replace_ai_draft = existing.get('source') == 'ai_story_package'
    saved = {
        'version': 1,
        'source': 'ai_story_package',
        'updated_at': core.now_iso(),
    }
    for key in keys:
        current = str(existing.get(key, '') or '').strip()
        saved[key] = proposed[key] if replace_ai_draft or not current else current
    episode['visual_bible'] = saved
    original_states = {shot.get('id'): shot.get('status', 'draft') for shot in episode.get('shots', [])}
    for shot in episode.get('shots', []):
        core.build_preset(path, episode, shot)
        if original_states.get(shot.get('id')) == 'draft':
            shot['status'] = 'draft'
    core.save_episode(path, episode)
    populated = sum(bool(saved[key]) for key in keys)
    return f'AI visual direction drafted · {populated}/4 fields ready for review.'


def load_visual_bible(value):
    """Load the episode's saved style and continuity direction."""
    defaults = ('', '', '', '')
    if not value:
        return defaults
    _, ep = load(value)
    bible = ep.get('visual_bible', {}) if isinstance(ep.get('visual_bible', {}), dict) else {}
    return tuple(str(bible.get(key, '') or '') for key in ('tone', 'palette', 'camera_language', 'continuity_rules'))


def save_visual_bible(value, tone='', palette='', camera_language='', continuity_rules=''):
    """Persist an episode visual bible and refresh saved shot presets."""
    if not value:
        raise ValueError('Choose an episode first.')
    path, ep = load(value)
    ep['visual_bible'] = {
        'version': 1,
        'tone': str(tone or '').strip(),
        'palette': str(palette or '').strip(),
        'camera_language': str(camera_language or '').strip(),
        'continuity_rules': str(continuity_rules or '').strip(),
    }
    # Existing queue files are materialized presets. Rebuild them now so a
    # later render uses the newly saved bible even when the shot itself is not
    # edited. Preserve draft state while refreshing the prompt JSON.
    original_states = {shot.get('id'): shot.get('status', 'draft') for shot in ep.get('shots', [])}
    for shot in ep.get('shots', []):
        core.build_preset(path, ep, shot)
        if original_states.get(shot.get('id')) == 'draft':
            shot['status'] = 'draft'
    core.save_episode(path, ep)
    populated = sum(bool(ep['visual_bible'][key]) for key in ('tone', 'palette', 'camera_language', 'continuity_rules'))
    return f'Visual bible saved for this episode · {populated}/4 style fields active; shot presets refreshed.'


def draft_shot_with_ai(value, key, character, location, endpoint, model=''):
    if not value:
        raise ValueError('Choose an episode first.')
    _, ep = load(value)
    shot = next((item for item in ep.get('shots', []) if item.get('id') == key), None) if key else None
    scene = shot.get('scene', location or 'the current scene') if shot else (location or 'the current scene')
    character_text = 'No named character is assigned yet.'
    cast_parts = []
    for character_id in _character_ids(character):
        cast = ep.get('characters', {}).get(character_id)
        if cast:
            cast_parts.append(f'{cast.get("name", character_id)}: {cast.get("description", "")}. Voice direction: {cast.get("voice_description", "")}')
    if cast_parts:
        character_text = ' '.join(cast_parts)
    instruction = (
        'You are a grounded television drama scene editor. Return only valid JSON with exactly these keys: '
        '{"action":"visual action and camera direction in 2-4 sentences",'
        '"dialogue":"one short playable spoken line, or an empty string for a silent shot",'
        '"continuity_notes":"specific wardrobe, prop, eyeline, and emotional-state notes"}. '
        'Write fictional adult characters, natural speech, and filmable actions. Do not include markdown or extra keys.'
    )
    user = f'Episode: {ep["metadata"]["title"]}\nScene: {scene}\nLocation: {location or scene}\nCharacter: {character_text}'
    result, _ = _orchestrated_lmstudio_json(
        value, endpoint, instruction, user, max_tokens=900, model=model,
        operation='shot_draft', replay={'handler': 'shot_draft', 'key': key, 'character': _character_ids(character), 'location': location},
    )
    if not isinstance(result, dict):
        raise ValueError('LM Studio returned an invalid shot draft.')
    action = str(result.get('action', '')).strip()
    dialogue = str(result.get('dialogue', '')).strip()
    notes = str(result.get('continuity_notes', '')).strip()
    if not action or not notes:
        raise ValueError('LM Studio shot draft needs action and continuity notes.')
    return action, dialogue, notes, 'Local AI drafted this shot. Review the fields, then save before rendering.'


def draft_queue_with_ai(value, endpoint, model=''):
    """Draft missing queue direction synchronously for the quick action."""
    if not value:
        raise ValueError('Choose an episode first.')
    pending, _, _ = _ai_draft_candidates(value, AI_DRAFT_SCOPES[0])
    if not pending:
        return ('No untouched draft shots are waiting. Existing saved or rendered shots were left unchanged.',
                story_plan_text(value), queue_rows(value), plan_rows(value))
    drafted = 0
    failures = []
    for shot in pending:
        try:
            _draft_single_queue_shot_with_ai(value, str(shot.get('id', '') or ''), endpoint, model)
            drafted += 1
        except Exception as exc:
            failures.append(f'{shot.get("id", "shot")}: {exc}')
    if failures:
        status = f'Local AI drafted {drafted}/{len(pending)} untouched shots. Review the completed drafts; failures: ' + '; '.join(failures[:3])
    else:
        status = f'Local AI drafted {drafted} queue shots locally. Review each shot, then save before rendering.'
    return status, story_plan_text(value), queue_rows(value), plan_rows(value)


def _ai_draft_candidates(value, scope='Missing AI direction'):
    """Return draft placeholders that can receive local writer direction."""
    if not value:
        return [], None, None
    path, episode = load(value)
    shots = sorted(
        [shot for shot in episode.get('shots', []) if isinstance(shot, dict) and not shot.get('archived', False)],
        key=lambda item: int(item.get('order', 0) or 0),
    )
    drafts = [shot for shot in shots if str(shot.get('status', 'draft') or 'draft').lower() == 'draft']
    if str(scope or '').strip() == AI_DRAFT_SCOPES[1]:
        return drafts, path, episode
    return [shot for shot in drafts if not shot.get('ai_draft')], path, episode


def _draft_single_queue_shot_with_ai(value, shot_id, endpoint, model=''):
    """Draft and persist one queue shot so long passes can resume safely."""
    if not value:
        raise ValueError('Choose an episode first.')
    path, episode = load(value)
    shot = next((item for item in episode.get('shots', []) if str(item.get('id', '')) == str(shot_id)), None)
    if not shot:
        raise ValueError(f'Queue shot not found: {shot_id}')
    beats = {str(beat.get('id', '')): beat for beat in episode.get('story_plan', {}).get('beats', []) if isinstance(beat, dict)}
    beat = beats.get(str(shot.get('beat_id', '')), {})
    character_id = (shot.get('character_ids') or [None])[0]
    character = episode.get('characters', {}).get(character_id, {}) if character_id else {}
    character_text = 'No named character is assigned yet.'
    if character:
        character_text = f'{character.get("name", character_id)}: {character.get("description", "")}. Voice direction: {character.get("voice_description", "")}'
    location = shot.get('scene', 'the current scene')
    instruction = (
        'You are a grounded television drama scene editor. Return only valid JSON with exactly these keys: '
        '{"action":"visual action and camera direction in 2-4 sentences",'
        '"dialogue":"one short playable spoken line, or an empty string for a silent shot",'
        '"continuity_notes":"specific wardrobe, prop, eyeline, and emotional-state notes"}. '
        'Write fictional adult characters, natural speech, and filmable actions. Do not include markdown or extra keys.'
    )
    user = (
        f'Episode: {episode["metadata"]["title"]}\n'
        f'Story beat: {beat.get("title", location)}\n'
        f'Beat summary: {beat.get("summary", "")}\n'
        f'Shot type: {shot.get("shot_type", "dramatic")}\n'
        f'Location: {location}\nCharacter: {character_text}'
    )
    result, job = _orchestrated_lmstudio_json(
        value, endpoint, instruction, user, max_tokens=900, model=model,
        operation='queue_shot_draft', replay={'handler': 'queue_shot_draft', 'shot_id': shot_id},
    )
    action = str(result.get('action', '')).strip() if isinstance(result, dict) else ''
    dialogue = str(result.get('dialogue', '')).strip() if isinstance(result, dict) else ''
    notes = str(result.get('continuity_notes', '')).strip() if isinstance(result, dict) else ''
    if not action or not notes:
        raise ValueError('LM Studio response lacked action or continuity notes.')
    direction = shot.get('direction', {}) if isinstance(shot.get('direction', {}), dict) else {}
    framing = direction.get('framing', FRAMING[0])
    movement = direction.get('movement', MOVEMENT[0])
    lighting = direction.get('lighting', LIGHTING[0])
    lens = direction.get('lens', LENSES[2])
    depth = direction.get('depth', DEPTH[1])
    camera_height = direction.get('camera_height', CAMERA_HEIGHTS[0])
    focus_mode = direction.get('focus_mode', FOCUS_MODES[0])
    aperture = direction.get('aperture', APERTURES[1])
    shot['direction'] = dict(action=action, framing=framing, movement=movement, lighting=lighting, location=location,
                             lens=lens, depth=depth, camera_height=camera_height, focus_mode=focus_mode, aperture=aperture)
    shot['prompt'] = compose(action, dialogue, framing, movement, lighting, location, lens, depth, camera_height, focus_mode, aperture)
    shot['dialogue'] = dialogue
    shot['notes'] = notes
    shot['ai_draft'] = True
    shot['status'] = 'draft'
    core.save_episode(path, episode)
    return f'AI direction saved for {shot_id}.', job


def ai_queue_draft_preflight(value, scope='Missing AI direction', endpoint='', model=''):
    """Check the writer connection and list queue shots awaiting direction."""
    if not value:
        return [], 'Choose an episode before running AI shot-direction preflight.'
    candidates, _, episode = _ai_draft_candidates(value, scope)
    try:
        _, model_ids = _lmstudio_model_ids(endpoint)
        provider_detail = f'LM Studio reachable · {len(model_ids)} model(s) available.'
    except Exception as exc:
        model_ids = []
        provider_detail = _lmstudio_error_status(endpoint, exc)
    shots = sorted([shot for shot in episode.get('shots', []) if isinstance(shot, dict) and not shot.get('archived', False)], key=lambda item: int(item.get('order', 0) or 0))
    drafts = [shot for shot in shots if str(shot.get('status', 'draft') or 'draft').lower() == 'draft']
    candidate_ids = {str(item.get('id', '')) for item in candidates}
    rows = []
    for shot in drafts:
        shot_id = str(shot.get('id', '') or '')
        label = f'{int(shot.get("order", 0) or 0):02d} · {shot.get("scene", shot_id)}'
        if shot_id not in candidate_ids:
            result, detail = 'Existing', 'Saved AI direction will be skipped for this scope.'
        elif not model_ids:
            result, detail = 'Blocked', provider_detail
        else:
            result, detail = 'Ready', f'{provider_detail} {model or "Registered writer model will be selected."}'
        rows.append([label, shot_id, result, detail])
    if not drafts:
        return rows, 'AI shot-direction preflight skipped · no draft placeholders are waiting.'
    if not candidates:
        return rows, f'AI shot-direction preflight skipped · all {len(drafts)} draft shot(s) already have saved AI direction.'
    blocked = sum(row[2] == 'Blocked' for row in rows)
    if blocked:
        return rows, f'AI shot-direction preflight blocked · {blocked}/{len(candidates)} shot(s) need the local writer.'
    return rows, f'AI shot-direction preflight passed · {len(candidates)}/{len(drafts)} draft shot(s) ready.'


def generate_all_queue_drafts_live(value, scope='Missing AI direction', endpoint='', model=''):
    """Run one local writer call per draft shot with pause/resume/stop support."""
    if not value:
        raise ValueError('Choose an episode first.')
    if not LOCK.acquire(blocking=False):
        raise gr.Error('Another operation is running.')
    run_id = None
    completed_ids = []
    failed_ids = []

    def finish_run(run_status, *, error=None, stop_requested=None):
        if not run_id:
            return
        try:
            core.update_batch_run(value, run_id, status=run_status, completed_shots=completed_ids, failed_shots=failed_ids,
                                  stop_requested=stop_requested, error=error, finished=True)
        except Exception:
            pass

    try:
        try:
            rows, preflight_status = ai_queue_draft_preflight(value, scope, endpoint, model)
        except Exception as exc:
            finish_run('failed', error=str(exc))
            yield [], f'AI shot-direction pass blocked · {exc}'
            return
        if preflight_status.startswith('AI shot-direction preflight blocked'):
            raise ValueError(preflight_status)
        candidates, _, _ = _ai_draft_candidates(value, scope)
        if not candidates:
            yield rows, preflight_status
            return
        shot_ids = [str(shot.get('id', '') or '') for shot in candidates]
        _, run_id = core.begin_batch_run(value, shot_ids, 'AI shot direction', kind='queue_draft',
                                         settings={'endpoint': str(endpoint or '').strip(), 'model': str(model or '').strip(), 'scope': str(scope or '').strip()})
        BATCH_CANCEL.clear()
        BATCH_PAUSE.clear()
        started = time.monotonic()
        total = len(candidates)
        yield rows, f'AI shot-direction pass queued · {total} draft shot(s) in order.'
        for index, shot in enumerate(candidates, start=1):
            shot_id = str(shot.get('id', '') or '')
            while BATCH_PAUSE.is_set() and not BATCH_CANCEL.is_set():
                yield rows, f'AI shot-direction pass paused · {len(completed_ids)}/{total} complete · click Resume to continue.'
                time.sleep(2)
            if BATCH_CANCEL.is_set():
                finish_run('stopped', stop_requested=True)
                yield rows, f'AI shot-direction pass stopped · {len(completed_ids)}/{total} complete. The remaining shots are ready to resume.'
                return
            done = threading.Event()
            result = []
            errors = []

            def worker(selected_shot=shot_id):
                try:
                    result.append(_draft_single_queue_shot_with_ai(value, selected_shot, endpoint, model))
                except Exception as exc:
                    errors.append(exc)
                finally:
                    done.set()

            core.update_batch_run(value, run_id, current_shot=shot_id, stage='queue_draft')
            thread = threading.Thread(target=worker, daemon=True)
            thread.start()
            while not done.wait(2):
                elapsed = int(time.monotonic() - started)
                if BATCH_CANCEL.is_set():
                    yield rows, f'Stop requested · finishing shot {index}/{total} · {shot_id} · {elapsed//60}m {elapsed%60:02d}s elapsed.'
                elif BATCH_PAUSE.is_set():
                    yield rows, f'Pause requested · finishing shot {index}/{total} · {shot_id} · {elapsed//60}m {elapsed%60:02d}s elapsed.'
                else:
                    yield rows, f'Drafting shot direction {index}/{total} · {shot_id} · {elapsed//60}m {elapsed%60:02d}s elapsed.'
            if errors:
                failed_ids.append(shot_id)
                failure = str(errors[0])
                finish_run('failed', error=failure)
                yield rows, f'AI shot-direction pass stopped at {shot_id}: {failure}'
                return
            completed_ids.append(shot_id)
            core.update_batch_run(value, run_id, completed_shots=completed_ids, failed_shots=failed_ids, current_shot='')
            rows, _ = ai_queue_draft_preflight(value, scope, endpoint, model)
            if BATCH_CANCEL.is_set():
                finish_run('stopped', stop_requested=True)
                yield rows, f'AI shot-direction pass stopped after {index}/{total} · {shot_id}. The remaining shots are ready to resume.'
                return
            detail = result[0][0] if result else 'Direction saved.'
            yield rows, f'Completed AI shot direction {index}/{total} · {shot_id}. {detail}'
        elapsed = int(time.monotonic() - started)
        finish_run('completed')
        yield rows, f'AI shot-direction pass complete · {total} shot(s) drafted in {elapsed//60}m {elapsed%60:02d}s.'
    finally:
        BATCH_CANCEL.clear()
        BATCH_PAUSE.clear()
        LOCK.release()


def draft_story_plan_with_ai(value, premise, target_minutes, endpoint, model=''):
    if not value:
        raise ValueError('Choose an episode first.')
    if not 1 <= float(target_minutes) <= 180:
        raise ValueError('Target length must be between 1 and 180 minutes.')
    path, ep = load(value)
    metadata = ep['metadata']
    premise_text = premise.strip() or metadata.get('logline', '')
    beats = _request_lmstudio_plan(endpoint, metadata['title'], premise_text, float(target_minutes), model=model, project_value=value)
    existing = sorted(ep.get('story_plan', {}).get('beats', []), key=lambda item: item.get('order', 0))
    if len(existing) != 12:
        core.create_story_plan(value, premise_text, float(target_minutes))
        _, ep = load(value)
        existing = sorted(ep['story_plan']['beats'], key=lambda item: item.get('order', 0))
    for beat, (title_text, summary_text, minutes) in zip(existing, beats):
        beat.update(title=title_text, summary=summary_text, planned_minutes=minutes, status='ai_draft')
    ep['story_plan'].update(premise=premise_text, target_minutes=float(target_minutes), status='ai_draft')
    ep['metadata']['target_minutes'] = float(target_minutes)
    (path / 'story_plan.md').write_text(core.story_plan_markdown(ep), encoding='utf-8')
    core.save_episode(path, ep)
    return (f'LM Studio drafted 12 beats locally. Review them before drafting shots.',
            core.story_plan_markdown(ep), queue_rows(value), plan_rows(value))


def build_episode_blueprint_with_ai(value, premise, target_minutes, endpoint, model='', coverage_label='Scaffold · 3 shots per beat', ai_coverage=False):
    """Build a reviewable episode blueprint from one premise using local AI.

    This intentionally stops before any image, audio, or video generation. It
    persists the story plan, expands it into a screenplay, parses the scene
    cards, extracts the cast, drafts a visual direction, and creates an
    editable shot plan so the producer can review the complete package before
    spending GPU time. The guided UI enables ``ai_coverage`` so the local
    writer/director also creates scene-aware coverage with camera and
    continuity direction; the legacy callable default remains scaffold-only.
    """
    if not value:
        raise ValueError('Choose an episode first.')
    premise_text = str(premise or '').strip()
    if not premise_text:
        _, episode = load(value)
        premise_text = str(episode.get('metadata', {}).get('logline', '') or '').strip()
    if not premise_text:
        raise ValueError('Add an episode premise before building a blueprint.')
    if not 1 <= float(target_minutes) <= 180:
        raise ValueError('Target length must be between 1 and 180 minutes.')
    if coverage_label not in QUEUE_COVERAGE:
        coverage_label = 'Scaffold · 3 shots per beat'

    # The parent run gives the shared job bar one coherent workflow while each
    # AI operation continues to persist its own replayable provider record.
    # A failed or interrupted run with the same inputs resumes from its first
    # missing artifact instead of repeating completed local-model calls.
    stages = ['story', 'screenplay', 'cast', 'look', 'coverage' if ai_coverage else 'shots']
    requested_settings = {
        'premise': premise_text,
        'target_minutes': float(target_minutes),
        'coverage': coverage_label,
    }
    if ai_coverage:
        requested_settings['ai_coverage'] = True
    _, starting_episode = load(value)
    resume_run = next((
        item for item in reversed(starting_episode.get('batch_runs', []) or [])
        if isinstance(item, dict)
        and item.get('kind') == 'story_package'
        and str(item.get('status', '') or '').casefold() in {'failed', 'interrupted', 'stopped', 'running'}
        and all((item.get('settings', {}) or {}).get(key) == requested_settings[key] for key in requested_settings)
    ), None)
    resumable = set(resume_run.get('completed_shots', []) or []) if resume_run else set()
    run_settings = dict(requested_settings)
    if resume_run:
        run_settings['resumed_from_run'] = resume_run.get('id', '')
    _, run_id = core.begin_batch_run(
        value,
        stages,
        'Build episode plan',
        kind='story_package',
        settings=run_settings,
    )
    _mark_parent_run_live(value, run_id)
    completed = []

    def mark(stage, message=''):
        core.update_batch_run(
            value,
            run_id,
            stage=stage,
            current_shot=stage,
            completed_shots=list(completed),
            stage_results={stage: {'status': 'running', 'detail': message}},
        )

    try:
        current = load(value)[1]
        beats_ready = len(current.get('story_plan', {}).get('beats', []) or []) >= 12
        if 'story' in resumable and beats_ready:
            completed.append('story')
        else:
            mark('story', 'Drafting the episode beats.')
            draft_story_plan_with_ai(value, premise_text, float(target_minutes), endpoint, model)
            completed.append('story')

        current = load(value)[1]
        saved_script = current.get('script', {}) if isinstance(current.get('script', {}), dict) else {}
        screenplay = str(saved_script.get('text', '') or '')
        scenes_ready = bool(screenplay.strip() and saved_script.get('scenes'))
        if 'screenplay' in resumable and scenes_ready:
            completed.append('screenplay')
        else:
            mark('screenplay', 'Expanding the beats into a screenplay.')
            _, screenplay, _ = expand_screenplay_from_plan_with_ai(value, endpoint, model)
            save_script(value, screenplay)
            completed.append('screenplay')

        current = load(value)[1]
        if 'cast' in resumable and bool(current.get('characters')):
            completed.append('cast')
            cast_status = 'Saved cast suggestions restored from the interrupted story package.'
        else:
            mark('cast', 'Extracting the cast and continuity direction.')
            cast_status, _ = extract_cast_with_ai(value, endpoint, model)
            completed.append('cast')

        current = load(value)[1]
        bible = current.get('visual_bible', {}) if isinstance(current.get('visual_bible', {}), dict) else {}
        look_ready = sum(bool(str(bible.get(key, '') or '').strip()) for key in ('tone', 'palette', 'camera_language', 'continuity_rules')) >= 3
        if 'look' in resumable and look_ready:
            completed.append('look')
            look_status = 'Saved visual direction restored from the interrupted story package.'
        else:
            mark('look', 'Drafting the episode visual direction.')
            look_status = draft_visual_bible_with_ai(value, endpoint, model)
            completed.append('look')

        current = load(value)[1]
        if ai_coverage:
            # Scene coverage creates the shot direction itself (action,
            # camera, dialogue, speaker, and continuity notes). Existing
            # unrendered scaffold placeholders are archived before adding the
            # tailored coverage so a resumed plan never doubles the cut.
            _, _, screenplay_scenes = core.load_screenplay(value)
            coverage_scenes = [
                scene for scene in screenplay_scenes
                if str(scene.get('id', '') or '').strip()
            ]
            if not coverage_scenes:
                raise ValueError('The saved screenplay has no scene headings for AI coverage.')
            if not any(str(item.get('coverage_source', '') or '') == 'ai' for item in current.get('shots', [])):
                path, current = load(value)
                archived = 0
                for shot in current.get('shots', []):
                    if (
                        not shot.get('output_path')
                        and not shot.get('ai_draft')
                        and str(shot.get('coverage_source', '') or '') != 'ai'
                        and (str(shot.get('script_scene_id', '') or '').strip() or str(shot.get('beat_id', '') or '').strip())
                        and str(shot.get('status', 'draft') or 'draft').casefold() in {'draft', 'ready', 'error'}
                    ):
                        shot['archived'] = True
                        shot['include_in_cut'] = False
                        shot['archive_reason'] = 'Replaced by AI scene coverage from the guided episode plan.'
                        archived += 1
                if archived:
                    core.save_episode(path, current)
            covered_ids = {
                str(item.get('script_scene_id', '') or '')
                for item in load(value)[1].get('shots', [])
                if str(item.get('coverage_source', '') or '') == 'ai'
            }
            if set(str(scene.get('id', '') or '') for scene in coverage_scenes).issubset(covered_ids):
                completed.append('coverage')
            else:
                mark('coverage', 'Creating scene coverage and shot direction.')
                total_scenes = len(coverage_scenes)
                for index, scene in enumerate(coverage_scenes, start=1):
                    scene_id = str(scene.get('id', '') or '')
                    if scene_id in covered_ids:
                        continue
                    mark('coverage', f'Generating coverage for scene {index}/{total_scenes}.')
                    draft_scene_coverage_with_ai(value, scene_id, endpoint, model)
                    covered_ids.add(scene_id)
                completed.append('coverage')
            queue = queue_rows(value)
        elif 'shots' in resumable and bool(current.get('shots')):
            completed.append('shots')
            queue = queue_rows(value)
        else:
            mark('shots', 'Creating the editable shot plan.')
            _, queue = draft_script_queue(value, coverage_label)
            completed.append('shots')
        core.update_batch_run(
            value,
            run_id,
            status='completed',
            stage='story_package',
            current_shot='',
            completed_shots=list(completed),
            stage_results={'story_package': {'status': 'completed', 'detail': 'Ready for review.'}},
            finished=True,
        )
    except Exception as exc:
        core.update_batch_run(
            value,
            run_id,
            status='failed',
            current_shot='',
            completed_shots=list(completed),
            failed_shots=[next((item for item in stages if item not in completed), 'story_package')],
            error=str(exc),
            finished=True,
        )
        _unmark_parent_run_live(value, run_id)
        raise
    _unmark_parent_run_live(value, run_id)
    _, episode = load(value)
    _, _, scenes = core.load_screenplay(value)
    plan_rows_value = plan_rows(value)
    beat_count = len(episode.get('story_plan', {}).get('beats', []) or [])
    active_shot_count = sum(1 for shot in episode.get('shots', []) or [] if not shot.get('archived', False))
    archived_shot_count = sum(1 for shot in episode.get('shots', []) or [] if shot.get('archived', False))
    cast_count = len(episode.get('characters', {}) or {})
    coverage_note = 'AI scene coverage and shot direction are saved. ' if ai_coverage else ''
    archived_note = f'{archived_shot_count} older scaffold shot(s) archived. ' if archived_shot_count else ''
    return (
        f'Story package ready · {beat_count} beats, {len(scenes)} screenplay scenes, {cast_count} cast member(s), '
        f'and {active_shot_count} active reviewable shots. {cast_status} {look_status} '
        f'{coverage_note}{archived_note}Review and approve the package before generating character references, voices, storyboards, or video.',
        core.story_plan_markdown(episode),
        screenplay,
        screenplay_scene_rows(scenes),
        queue,
        plan_rows_value,
    )


def create_story_plan(value, premise, target_minutes):
    if not value:
        raise ValueError('Choose an episode first.')
    if not 1 <= float(target_minutes) <= 180:
        raise ValueError('Target length must be between 1 and 180 minutes.')
    path, plan = core.create_story_plan(value, premise, float(target_minutes))
    return (f'Created a {len(plan["beats"])}-beat plan. Review the beat summaries before drafting the queue.',
            core.story_plan_markdown(core.load_episode(path)[1]), queue_rows(value), plan_rows(value))


def draft_story_queue(value, coverage_label='Scaffold · 3 shots per beat'):
    if not value:
        raise ValueError('Choose an episode first.')
    coverage = QUEUE_COVERAGE.get(coverage_label, 'scaffold')
    path, created = core.draft_shots_from_plan(value, coverage)
    label = coverage_label.split(' · ', 1)[0]
    return (f'Added {created} draft shot placeholders using {label.lower()} coverage. Edit direction and dialogue before generating takes.',
            core.story_plan_markdown(core.load_episode(path)[1]), queue_rows(value), plan_rows(value))


def guard(fn):
    def call(*args):
        if not LOCK.acquire(blocking=False):
            raise gr.Error('A studio operation is running. Wait for it to finish before saving changes.')
        try:
            return fn(*args)
        except Exception as exc:
            raise gr.Error(str(exc)) from exc
        finally:
            LOCK.release()
    return call


def board(value, selected=None):
    if not value:
        return ('Create an episode to begin.', [], gr.Dropdown(choices=[], value=[], multiselect=True),
                gr.Dropdown(choices=[], value=None), gr.Dropdown(choices=[], value=None),
                story_plan_text(None), [], gr.Dropdown(choices=[], value=None), [], continuity_report(None))
    path, ep = load(value)
    rows = []
    for s in sorted(ep['shots'], key=lambda s: s['order']):
        media = s.get('media', {}) or {}
        video = media.get('video', {}) or {}
        resolution = f'{video.get("width")}×{video.get("height")}' if video.get('width') and video.get('height') else '—'
        audio = 'Yes' if media.get('has_audio') else ('No' if media else '—')
        if str(s.get('audio_path', '') or '').strip():
            audio = 'Qwen3-TTS'
        effect = s.get('sound_effect', {})
        effect_path = effect.get('path', '') if isinstance(effect, dict) else effect
        if str(effect_path or '').strip():
            audio = f'{audio} + SFX' if audio not in {'—', 'No'} else 'SFX'
        rows.append([
            s['id'], s['scene'], s['status'], bool(s.get('include_in_cut', True)),
            round(s['frames'] / ep['workflow']['fps'], 2), s.get('dialogue', ''),
            audio, resolution, s.get('review_rating', 'Unrated') or 'Unrated',
        ])
    cast = [(c['name'], key) for key, c in ep['characters'].items()]
    shots = [(f'{s["order"]:02d} · ' + s['scene'] + ' · ' + s['id'], s['id']) for s in sorted(ep['shots'], key=lambda s:s['order'])]
    selected = selected if any(s['id'] == selected for s in ep['shots']) else (shots[0][1] if shots else None)
    current = next((s for s in ep['shots'] if s['id'] == selected), {})
    cast_value = current.get('character_ids') or []
    return (core.project_summary(path), rows, gr.Dropdown(choices=cast, value=cast_value, multiselect=True),
            gr.Dropdown(choices=shots, value=selected), gr.Dropdown(choices=cast, value=None),
            story_plan_text(value), queue_rows(value), gr.Dropdown(choices=shots, value=selected), plan_rows(value), continuity_report(value))


def _copy_template_library(template_value, source_path, source_episode, target_path, target_episode):
    """Copy reusable series assets into a fresh episode without copying shots."""
    target_episode['workflow'] = copy.deepcopy(source_episode.get('workflow', target_episode.get('workflow', {})))
    target_episode['shot_presets'] = copy.deepcopy(source_episode.get('shot_presets', {}))
    target_episode['visual_bible'] = copy.deepcopy(source_episode.get('visual_bible', target_episode.get('visual_bible', {})))
    target_episode['comfyui'] = copy.deepcopy(source_episode.get('comfyui', target_episode.get('comfyui', {})))
    target_episode['metadata']['template_source'] = {
        'episode_id': Path(template_value).name,
        'title': source_episode.get('metadata', {}).get('title', Path(template_value).name),
        'created_at': core.now_iso(),
    }
    copied_characters = 0
    copied_references = 0
    missing_references = 0
    copied_continuity_assets = 0
    audio_map = {}

    def copy_audio(reference, label):
        """Copy a voice asset and return its new absolute path."""
        if not reference:
            return ''
        source_file = Path(str(reference))
        if not source_file.is_absolute():
            source_file = source_path / source_file
        if not source_file.is_file():
            return ''
        key = str(source_file.resolve())
        if key in audio_map:
            return audio_map[key]
        target_file = target_path / 'audio' / 'template' / f'{core.slugify(label)}-{uuid.uuid4().hex[:8]}{source_file.suffix.lower()}'
        target_file.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source_file, target_file)
        target = str(target_file.resolve())
        audio_map[key] = target
        return target

    copied_voices = {}
    for character_id, source_voice in (source_episode.get('voices', {}) or {}).items():
        if not isinstance(source_voice, dict):
            continue
        voice_record = copy.deepcopy(source_voice)
        if voice_record.get('path'):
            voice_record['path'] = copy_audio(voice_record.get('path'), f'{character_id}-voice')
        if voice_record.get('reference_audio'):
            voice_record['reference_audio'] = copy_audio(voice_record.get('reference_audio'), f'{character_id}-reference')
        copied_voices[character_id] = voice_record
    target_episode['voices'] = copied_voices
    for character_id, source_character in (source_episode.get('characters', {}) or {}).items():
        if not isinstance(source_character, dict):
            continue
        character = copy.deepcopy(source_character)
        reference_map = {}
        source_references = source_character.get('reference_images') or []
        if not source_references and source_character.get('reference_image'):
            source_references = [source_character.get('reference_image')]
        target_references = []
        for index, reference in enumerate(source_references, start=1):
            if not reference:
                continue
            source_file = Path(str(reference))
            if not source_file.is_absolute():
                source_file = source_path / source_file
            if not source_file.is_file():
                missing_references += 1
                continue
            target_file = target_path / 'references' / f'template-{core.slugify(character_id)}-{index:02d}-{uuid.uuid4().hex[:6]}{source_file.suffix.lower()}'
            target_file.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source_file, target_file)
            target_reference = str(target_file)
            target_references.append(target_reference)
            reference_map[str(reference)] = target_reference
            copied_references += 1
        character['reference_images'] = target_references
        character['reference_image'] = target_references[0] if target_references else ''
        if character.get('voice_audio_path'):
            character['voice_audio_path'] = copy_audio(character.get('voice_audio_path'), f'{character_id}-voice')
        copied_voice_refs = []
        for voice_reference in character.get('voice_references', []) or []:
            if not isinstance(voice_reference, dict):
                continue
            record = copy.deepcopy(voice_reference)
            if record.get('path'):
                record['path'] = copy_audio(record.get('path'), f'{character_id}-voice')
            if record.get('reference_audio'):
                record['reference_audio'] = copy_audio(record.get('reference_audio'), f'{character_id}-reference')
            copied_voice_refs.append(record)
        if copied_voice_refs:
            character['voice_references'] = copied_voice_refs
        sources = []
        for provenance in source_character.get('reference_sources', []) or []:
            if not isinstance(provenance, dict):
                continue
            item = copy.deepcopy(provenance)
            old_path = str(item.get('path', '') or '')
            if old_path and old_path in reference_map:
                item['path'] = reference_map[old_path]
            elif old_path:
                continue
            sources.append(item)
        character['reference_sources'] = sources
        target_episode.setdefault('characters', {})[character_id] = character
        copied_characters += 1
    target_episode['continuity_assets'] = {'locations': {}, 'props': {}}
    source_library = source_episode.get('continuity_assets', {}) if isinstance(source_episode.get('continuity_assets', {}), dict) else {}
    for plural in ('locations', 'props'):
        records = source_library.get(plural, {}) if isinstance(source_library.get(plural, {}), dict) else {}
        for asset_id, source_asset in records.items():
            if not isinstance(source_asset, dict):
                continue
            asset = copy.deepcopy(source_asset)
            target_references = []
            source_references = source_asset.get('reference_images', []) or []
            if isinstance(source_references, str):
                source_references = [source_references]
            for index, reference in enumerate(source_references, start=1):
                source_file = Path(str(reference))
                if not source_file.is_absolute():
                    source_file = source_path / source_file
                if not source_file.is_file():
                    missing_references += 1
                    continue
                target_file = target_path / 'references' / 'continuity' / plural / f'template-{core.slugify(str(asset_id))}-{index:02d}-{uuid.uuid4().hex[:6]}{source_file.suffix.lower()}'
                target_file.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(source_file, target_file)
                target_references.append(str(target_file))
                copied_references += 1
            asset['id'] = str(asset_id)
            asset['kind'] = plural[:-1]
            asset['reference_images'] = target_references
            target_episode['continuity_assets'][plural][str(asset_id)] = asset
            copied_continuity_assets += 1
    return copied_characters, copied_references, len(target_episode.get('shot_presets', {})), missing_references, copied_continuity_assets


def create(title, premise, season=1, episode_number=1, target_minutes=60, template_value=None):
    if not title.strip():
        raise ValueError('Give the episode a title.')
    try:
        season = int(season)
        episode_number = int(episode_number)
        target_minutes = float(target_minutes)
    except (TypeError, ValueError) as exc:
        raise ValueError('Season, episode number, and target minutes must be numeric.') from exc
    if season < 1 or episode_number < 1:
        raise ValueError('Season and episode number must be at least 1.')
    if not 1 <= target_minutes <= 180:
        raise ValueError('Target runtime must be between 1 and 180 minutes.')
    template_value = str(template_value or '').strip()
    template_path = None
    template_episode = None
    if template_value:
        template_path, template_episode = load(template_value)
    path = core.new_project(
        title.strip(),
        premise,
        season=season,
        episode_number=episode_number,
        target_minutes=target_minutes,
        project_name=core.slugify(title) + '-' + uuid.uuid4().hex[:6],
    )
    status = f'Season {season}, episode {episode_number} created. Add your cast or compose the first shot.'
    if template_path is not None and template_episode is not None:
        target_path, target_episode = load(path.name)
        copied_characters, copied_references, copied_presets, missing_references, copied_continuity_assets = _copy_template_library(
            template_value, template_path, template_episode, target_path, target_episode
        )
        core.save_episode(target_path, target_episode)
        status = (
            f'Season {season}, episode {episode_number} created from “{template_episode.get("metadata", {}).get("title", template_value)}” · '
            f'copied {copied_characters} cast member(s), {copied_references} reference image(s), {copied_continuity_assets} continuity asset(s), and {copied_presets} camera preset(s).'
        )
        if missing_references:
            status += f' {missing_references} missing reference file(s) were left out; review the cast library.'
    return gr.Dropdown(choices=choices(), value=path.name), status


def create_next_episode(value):
    """Create the next numbered episode from the selected episode's series library."""
    if not value:
        raise ValueError('Choose an episode before creating the next one.')
    _, episode = load(value)
    metadata = episode.get('metadata', {}) if isinstance(episode.get('metadata', {}), dict) else {}
    season = int(metadata.get('season', 1) or 1)
    episode_number = int(metadata.get('episode', 1) or 1) + 1
    target_minutes = float(metadata.get('target_minutes', 60.0) or 60.0)
    title = str(metadata.get('title', 'Untitled episode') or 'Untitled episode').strip()
    return create(title, '', season, episode_number, target_minutes, value)


def asset(path, uploaded):
    if not uploaded:
        return ''
    source = Path(uploaded)
    if source.suffix.lower() not in {'.png', '.jpg', '.jpeg', '.webp'}:
        raise ValueError('Use a PNG, JPG, or WebP reference.')
    target = path / 'references' / (uuid.uuid4().hex + source.suffix.lower())
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    return str(target)


def assets(path, uploaded):
    if not uploaded:
        return []
    values = uploaded if isinstance(uploaded, (list, tuple)) else [uploaded]
    copied = []
    for item in values:
        candidate = item.get('path') if isinstance(item, dict) else item
        if not candidate:
            continue
        copied.append(asset(path, candidate))
    return [item for item in copied if item]


def episode_audio_asset(path, uploaded, folder='references'):
    """Copy a permitted audio asset into the episode for reproducibility."""
    if not uploaded:
        return ''
    source = Path(str(uploaded)).expanduser()
    if source.suffix.lower() not in {'.wav', '.mp3', '.flac', '.m4a', '.ogg'}:
        raise ValueError('Use a WAV, MP3, FLAC, M4A, or OGG audio file.')
    if not source.is_file():
        raise ValueError(f'Audio file is missing: {source}')
    try:
        if source.resolve().is_relative_to(path.resolve()):
            return str(source.resolve())
    except AttributeError:
        try:
            source.resolve().relative_to(path.resolve())
            return str(source.resolve())
        except ValueError:
            pass
    target = path / 'audio' / str(folder or 'references') / (uuid.uuid4().hex + source.suffix.lower())
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(source, target)
    return str(target.resolve())


def save_audio_bed(value, uploaded=None, gain_db=-18.0, loop=True):
    """Save or clear an episode-wide music/ambience bed."""
    if not value:
        raise ValueError('Choose an episode before saving an audio bed.')
    try:
        gain_db = float(gain_db)
    except (TypeError, ValueError) as exc:
        raise ValueError('Audio bed gain must be a number between -60 and 6 dB.') from exc
    if not -60.0 <= gain_db <= 6.0:
        raise ValueError('Audio bed gain must be between -60 and 6 dB.')
    path, episode = load(value)
    audio = episode.setdefault('audio', {})
    if not isinstance(audio, dict):
        audio = {}
        episode['audio'] = audio
    if uploaded:
        bed_path = episode_audio_asset(path, uploaded, folder='beds')
        audio['bed_path'] = bed_path
        status = f'Saved the episode audio bed · {Path(bed_path).name} · {gain_db:g} dB.'
    else:
        audio['bed_path'] = ''
        status = 'Cleared the episode audio bed. Export will use shot audio only.'
    audio['bed_gain_db'] = gain_db
    audio['bed_loop'] = bool(loop)
    audio['updated_at'] = core.now_iso()
    core.save_episode(path, episode)
    return status, str(audio.get('bed_path', '') or ''), gain_db


def load_audio_bed(value):
    """Hydrate the episode audio-bed controls."""
    if not value:
        return None, -18.0, 'No episode selected.'
    path, episode = load(value)
    audio = episode.get('audio', {}) if isinstance(episode.get('audio', {}), dict) else {}
    raw = str(audio.get('bed_path', '') or '').strip()
    bed = _episode_asset_path(path, raw) if raw else None
    gain = audio.get('bed_gain_db', -18.0)
    try:
        gain = max(-60.0, min(6.0, float(gain)))
    except (TypeError, ValueError):
        gain = -18.0
    if bed is not None and bed.is_file():
        return str(bed), gain, f'Audio bed ready · {bed.name} · {gain:g} dB.'
    if raw:
        return None, gain, 'Saved audio bed is missing; choose a replacement or clear it before export.'
    return None, gain, 'No episode audio bed saved. Export will use shot audio only.'


def save_shot_sound_effect(value, selected, uploaded=None, gain_db=-12.0, loop=False):
    """Save or clear one reproducible sound-effect cue on a shot."""
    if not value:
        raise ValueError('Choose an episode before saving a shot sound effect.')
    if not selected:
        raise ValueError('Select a shot before saving a sound effect.')
    try:
        gain_db = float(gain_db)
    except (TypeError, ValueError) as exc:
        raise ValueError('Sound-effect gain must be a number between -60 and 6 dB.') from exc
    if not -60.0 <= gain_db <= 6.0:
        raise ValueError('Sound-effect gain must be between -60 and 6 dB.')
    path, episode = load(value)
    shot = next((item for item in episode.get('shots', []) if item.get('id') == selected), None)
    if not shot:
        raise ValueError('That shot no longer exists. Refresh the studio.')
    if uploaded:
        saved = episode_audio_asset(path, uploaded, folder='sound-effects')
        saved_path = Path(saved).resolve()
        try:
            relative = str(saved_path.relative_to(path)).replace('\\', '/')
        except ValueError:
            relative = str(saved_path)
        shot['sound_effect'] = {
            'path': relative,
            'gain_db': gain_db,
            'loop': bool(loop),
            'source': 'local_upload',
            'updated_at': core.now_iso(),
        }
        status = f'Saved shot sound effect · {saved_path.name} · {gain_db:g} dB' + (' · looping' if loop else '') + '.'
        preview = str(saved_path)
    else:
        shot['sound_effect'] = {
            'path': '',
            'gain_db': gain_db,
            'loop': bool(loop),
            'source': '',
            'updated_at': core.now_iso(),
        }
        status = 'Cleared the shot sound effect. Export will use native or Qwen3-TTS shot audio only.'
        preview = None
    core.save_episode(path, episode)
    return status, preview, gain_db, bool(loop)


def load_shot_sound_effect(value, selected):
    """Hydrate the sound-effect controls for the selected shot."""
    if not value or not selected:
        return None, -12.0, False, 'Select a shot to add an optional sound effect.'
    path, episode = load(value)
    shot = next((item for item in episode.get('shots', []) if item.get('id') == selected), None)
    if not shot:
        return None, -12.0, False, 'That shot no longer exists. Refresh the studio.'
    record = shot.get('sound_effect', {})
    if isinstance(record, str):
        record = {'path': record}
    if not isinstance(record, dict):
        record = {}
    try:
        gain = max(-60.0, min(6.0, float(record.get('gain_db', -12.0))))
    except (TypeError, ValueError):
        gain = -12.0
    loop = bool(record.get('loop', False))
    raw = str(record.get('path', '') or '').strip()
    effect = _episode_asset_path(path, raw) if raw else None
    if effect is not None and effect.is_file():
        return str(effect), gain, loop, f'Shot sound effect ready · {effect.name} · {gain:g} dB' + (' · looping.' if loop else '.')
    if raw:
        return None, gain, loop, 'Saved shot sound effect is missing; upload a replacement or clear it before export.'
    return None, gain, loop, 'No shot sound effect saved. Native LTX or Qwen3-TTS audio will be preserved.'


def save_cast(value, name, appearance, voice, uploaded, selected=None, voice_id='', extra_uploaded=None):
    path, ep = load(value)
    if not name.strip():
        raise ValueError('Enter a character name.')
    key = selected or core.slugify(name).replace('-', '_')
    if selected and selected not in ep['characters']:
        raise ValueError('Choose an existing character before editing.')
    if not selected and key in ep['characters']:
        raise ValueError('That name already exists. Select it in the character library to edit it.')
    existing = ep['characters'].get(key, {})
    reference = asset(path, uploaded) or existing.get('reference_image', '')
    extra_references = assets(path, extra_uploaded)
    references = list(existing.get('reference_images') or [])
    if reference and reference not in references:
        references.insert(0, reference)
    for item in extra_references:
        if item not in references:
            references.append(item)
    if not reference and references:
        reference = references[0]
    continuity_voice_id = voice_id.strip() or ep['characters'].get(key, {}).get('voice_id', '') or key
    core.add_character(path, key, name, appearance, reference, continuity_voice_id, voice, references,
                       existing.get('reference_sources', []))
    return ('Character saved. Its reference board and voice direction will follow it into new shots.', references)


def _screenplay_cast_context(value):
    """Return the named screenplay cues used by the local casting pass."""
    _, episode = load(value)
    _, text, scenes = core.load_screenplay(value)
    if not str(text or '').strip() or not scenes:
        raise ValueError('Save a screenplay with at least one scene before extracting cast.')
    names = []
    seen = set()
    scene_lines = []
    for scene in sorted(scenes, key=lambda item: int(item.get('order', 0) or 0)):
        scene_names = []
        for raw_name in scene.get('characters', []) or []:
            name = str(raw_name or '').strip().title()
            if not name:
                continue
            key = name.casefold()
            if key not in seen:
                names.append(name)
                seen.add(key)
            if name not in scene_names:
                scene_names.append(name)
        heading = str(scene.get('heading', scene.get('location', 'Scene')) or 'Scene').strip()
        action = str(scene.get('action', '') or '').strip()
        dialogue = str(scene.get('dialogue', '') or '').strip()
        scene_lines.append(
            f"{scene.get('id', 'scene')}: {heading} | characters: {', '.join(scene_names) or 'none'} | "
            f"action: {action[:600]} | dialogue: {dialogue[:600]}"
        )
    if not names:
        raise ValueError('No named screenplay characters were found. Add CHARACTER cues before extracting cast.')
    title = str(episode.get('metadata', {}).get('title', 'Untitled episode') or 'Untitled episode')
    return title, names, '\n'.join(scene_lines)[:9000], str(episode.get('script', {}).get('updated_at', '') or '')


def cast_ai_state(value):
    """Hydrate the persisted local-AI cast pass and flag screenplay changes."""
    if not value:
        return [], 'Save a screenplay, then run the local AI cast pass.'
    _, episode = load(value)
    script = episode.get('script', {}) if isinstance(episode.get('script', {}), dict) else {}
    record = script.get('cast_ai_extraction', {}) if isinstance(script.get('cast_ai_extraction', {}), dict) else {}
    rows = record.get('rows', []) if isinstance(record.get('rows', []), list) else []
    if not record:
        return rows, 'No AI cast pass saved. Run it after reviewing the screenplay.'
    created = len(record.get('created_character_ids', []) or [])
    kept = len(record.get('existing_character_ids', []) or [])
    stamp = str(record.get('updated_at', '') or '').replace('T', ' ')[:19]
    status = f'Last AI cast pass · {created} created, {kept} existing cast member(s) preserved'
    if stamp:
        status += f' · {stamp}.'
    source_stamp = str(record.get('source_script_updated_at', '') or '')
    if source_stamp and source_stamp != str(script.get('updated_at', '') or ''):
        status += ' The screenplay changed; rerun the pass before generating new references.'
    else:
        status += ' Review appearance and voice direction, then generate primary reference images.'
    return rows, status


def extract_cast_with_ai(value, endpoint='', model=''):
    """Extract recurring screenplay characters with the local writing model.

    Existing manual cast entries are never overwritten. New entries are saved
    without reference images so the producer can review the generated identity
    direction before spending a ComfyUI generation job.
    """
    if not value:
        raise ValueError('Choose an episode before extracting cast.')
    title, names, scene_context, script_stamp = _screenplay_cast_context(value)
    instruction = (
        'You are a continuity-focused casting assistant for a grounded adult television drama. '
        'Use only the named screenplay characters supplied by the user; do not invent additional characters. '
        'Return only valid JSON with exactly this shape: '
        '{"characters":[{"name":"screenplay name","appearance":"one or two concise sentences describing adult age range, face, hair, build, wardrobe, and repeatable visual markers","voice_direction":"one concise sentence describing accent, pitch, rhythm, and acting energy","voice_id":"stable lowercase id such as voice-mara"}]}. '
        'Make details conservative when the screenplay is underspecified. Keep every named cue in the result, even if the description must say it needs review. No markdown or extra keys.'
    )
    user = f'Episode: {title}\nNamed screenplay characters: {", ".join(names)}\nScene evidence:\n{scene_context}'
    result, _ = _orchestrated_lmstudio_json(
        value, endpoint, instruction, user, max_tokens=2200, model=model,
        operation='cast_extraction', replay={'handler': 'cast_extraction'},
    )
    if not isinstance(result, dict) or not isinstance(result.get('characters'), list):
        raise ValueError('LM Studio returned no cast character list.')
    by_name = {name.casefold(): name for name in names}
    by_slug = {core.slugify(name).replace('-', '_'): name for name in names}
    suggestions = {}
    for item in result.get('characters', []):
        if not isinstance(item, dict):
            continue
        raw_name = str(item.get('name', '') or '').strip()
        canonical = by_name.get(raw_name.casefold()) or by_slug.get(core.slugify(raw_name).replace('-', '_'))
        if not canonical:
            continue
        appearance = str(item.get('appearance', item.get('description', '')) or '').strip()
        voice_direction = str(item.get('voice_direction', item.get('voice', '')) or '').strip()
        key = core.slugify(canonical).replace('-', '_') or f'character_{len(suggestions) + 1}'
        suggestions[key] = {
            'name': canonical,
            'appearance': appearance[:1200],
            'voice_direction': voice_direction[:800],
            'voice_id': str(item.get('voice_id', '') or '').strip()[:120] or f'voice-{key}',
        }
    if not suggestions:
        raise ValueError('LM Studio returned no screenplay characters that could be matched.')

    path, episode = load(value)
    existing_by_name = {
        str(character.get('name', key) or key).strip().casefold(): key
        for key, character in (episode.get('characters', {}) or {}).items()
        if isinstance(character, dict)
    }
    rows = []
    created_ids = []
    existing_ids = []
    missing_detail = 'Screenplay cue only; review appearance before generating a reference image.'
    missing_voice = 'Define accent, pitch, rhythm, and acting energy before generating dialogue.'
    for name in names:
        key = core.slugify(name).replace('-', '_') or f'character_{len(rows) + 1}'
        suggestion = suggestions.get(key, {
            'name': name,
            'appearance': missing_detail,
            'voice_direction': missing_voice,
            'voice_id': f'voice-{key}',
        })
        existing_key = key if key in episode.get('characters', {}) else existing_by_name.get(name.casefold(), '')
        if existing_key:
            existing_ids.append(existing_key)
            existing = episode.get('characters', {}).get(existing_key, {})
            rows.append([name, 'Existing · preserved', existing.get('description', ''), existing.get('voice_description', '')])
            continue
        core.add_character(
            path,
            key,
            name,
            suggestion['appearance'] or missing_detail,
            '',
            suggestion['voice_id'],
            suggestion['voice_direction'] or missing_voice,
            [],
            [],
        )
        path, episode = load(value)
        character = episode.get('characters', {}).get(key, {})
        character['source'] = 'ai_screenplay_extraction'
        character['reference_required'] = True
        character['ai_extraction'] = dict(suggestion)
        episode['characters'][key] = character
        core.save_episode(path, episode)
        created_ids.append(key)
        rows.append([name, 'Created · review', character.get('description', ''), character.get('voice_description', '')])

    path, episode = load(value)
    script = episode.setdefault('script', {})
    record = {
        'version': 1,
        'provider': 'lmstudio',
        'model': str(model or '').strip(),
        'endpoint': str(endpoint or '').strip().rstrip('/'),
        'source_script_updated_at': script_stamp,
        'updated_at': core.now_iso(),
        'created_character_ids': created_ids,
        'existing_character_ids': existing_ids,
        'rows': rows,
    }
    script['cast_ai_extraction'] = record
    episode['script'] = script
    core.save_episode(path, episode)
    return (
        f'AI cast pass complete · created {len(created_ids)} character(s), preserved {len(existing_ids)} existing cast member(s). '
        'Review the cast cards, then generate primary reference images before rendering.',
        rows,
    )


def comfyui_checkpoint_choices(endpoint, current=''):
    """Discover installed ComfyUI checkpoints without downloading anything."""
    current_text = str(current or '').strip()
    try:
        choices = ComfyUIClient(endpoint).checkpoints()
        if current_text and current_text not in choices:
            choices.insert(0, current_text)
        value = current_text if current_text in choices else (choices[0] if choices else None)
        status = f'ComfyUI ready · {len(choices)} checkpoint(s) discovered.' if choices else 'ComfyUI is reachable, but no checkpoints were reported.'
        return gr.Dropdown(choices=choices, value=value), status
    except Exception as exc:
        choices = [current_text] if current_text else []
        return gr.Dropdown(choices=choices, value=current_text or None), f'ComfyUI checkpoint discovery failed: {exc}'


def _shot_storyboard_prompt(episode, shot):
    """Build a still-image prompt from the same saved direction as the video take."""
    parts = [
        core.character_context(episode, shot),
        core.visual_bible_context(episode),
        core.continuity_asset_context(episode, shot),
        str(shot.get('prompt', '') or '').strip(),
    ]
    dialogue = str(shot.get('dialogue', '') or '').strip()
    if dialogue:
        parts.append(f'Spoken dialogue moment, visible natural lip movement for: "{dialogue}".')
        speaker = episode.get('characters', {}).get(str(shot.get('speaker_id', '')).strip())
        if speaker:
            parts.append(f'Dialogue speaker: {speaker.get("name", shot.get("speaker_id"))}.')
    notes = str(shot.get('notes', '') or '').strip()
    if notes:
        parts.append(f'Continuity notes: {notes}.')
    parts.append('Single cinematic live-action storyboard frame, landscape 16:9 composition, grounded adult drama, realistic photography, clear eyelines and readable staging.')
    prompt = ' '.join(item for item in parts if item).strip()
    if not prompt:
        raise ValueError('Save the shot direction before generating a storyboard still.')
    negative = str(shot.get('negative_prompt', '') or '').strip() or 'cartoon, animation, distorted face, changing identity, extra fingers, subtitles, text, watermark'
    return prompt, negative


def _character_reference_path(project, episode, shot):
    """Return the first saved cast reference for a shot, if one exists."""
    for character_id in _character_ids(shot.get('character_ids')):
        character = episode.get('characters', {}).get(character_id, {})
        if not isinstance(character, dict):
            continue
        candidates = [character.get('reference_image', '')]
        candidates.extend(character.get('reference_images') or [])
        for raw in candidates:
            reference = Path(str(raw or '').strip()).expanduser()
            if not reference.is_absolute():
                reference = project / reference
            if reference.is_file():
                return reference
    return None


def _storyboard_source_signature(project, episode, shot, endpoint='', checkpoint='', identity_mode='', seed=None):
    """Hash the saved still-generation inputs for stale storyboard detection."""
    comfyui = episode.get('comfyui', {}) if isinstance(episode.get('comfyui', {}), dict) else {}
    endpoint = str(endpoint or comfyui.get('endpoint', 'http://127.0.0.1:8188')).strip().rstrip('/')
    checkpoint = str(checkpoint or comfyui.get('checkpoint', '')).strip()
    requested_mode = str(identity_mode or comfyui.get('identity_mode', 'SDXL baseline')).strip()
    mode_key = requested_mode.lower()
    use_ipadapter = 'ip-adapter' in mode_key or 'ipadapter' in mode_key
    effective_mode = 'SDXL + IP-Adapter identity' if use_ipadapter else 'SDXL baseline'
    reference_path = _character_reference_path(project, episode, shot) if use_ipadapter else None
    prompt, negative_prompt = _shot_storyboard_prompt(episode, shot)
    reference_value = str(reference_path.resolve()) if reference_path else ''
    try:
        seed_value = int(shot.get('seed', -1) if seed is None else seed)
    except (TypeError, ValueError):
        seed_value = -1
    payload = {
        'shot_id': str(shot.get('id', '') or ''),
        'prompt': prompt,
        'negative_prompt': negative_prompt,
        'endpoint': endpoint,
        'checkpoint': checkpoint,
        'width': 768,
        'height': 448,
        'seed': seed_value,
        'identity_mode': effective_mode,
        'reference_image': reference_value,
        'reference_asset': core.source_asset_fingerprint(project, reference_value),
    }
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(',', ':')).encode('utf-8')).hexdigest()


def generate_shot_storyboard(value, selected, endpoint='http://127.0.0.1:8188', checkpoint='sd_xl_base_1.0.safetensors', identity_mode='SDXL baseline'):
    """Generate a local SDXL storyboard still for a saved shot before video rendering."""
    if not value:
        raise ValueError('Choose an episode first.')
    if not selected:
        raise ValueError('Select a saved shot before generating a storyboard still.')
    project, episode = load(value)
    shot = next((item for item in episode.get('shots', []) if item.get('id') == selected), None)
    if not shot:
        raise ValueError('That shot no longer exists. Refresh the studio.')
    endpoint = str(endpoint or 'http://127.0.0.1:8188').strip().rstrip('/')
    checkpoint = str(checkpoint or '').strip()
    if not checkpoint:
        raise ValueError('Open Characters and discover or enter an SDXL checkpoint first.')
    prompt, negative_prompt = _shot_storyboard_prompt(episode, shot)
    requested_mode = str(identity_mode or 'SDXL baseline').strip().lower()
    use_ipadapter = 'ip-adapter' in requested_mode or 'ipadapter' in requested_mode
    reference_path = _character_reference_path(project, episode, shot) if use_ipadapter else None
    if use_ipadapter and reference_path is None:
        raise ValueError('IP-Adapter storyboard mode needs a selected cast member with a saved reference image.')
    model_id = 'identity-ip-adapter' if use_ipadapter else 'image-sdxl-1.0'
    seed = int(shot.get('seed', -1) or -1)
    if seed < 0:
        seed = uuid.uuid4().int % 2_147_483_647
    payload = {
        'shot_id': selected,
        'prompt': prompt,
        'negative_prompt': negative_prompt,
        'endpoint': endpoint,
        'checkpoint': checkpoint,
        'width': 768,
        'height': 448,
        'seed': seed,
        'identity_mode': 'SDXL + IP-Adapter identity' if use_ipadapter else 'SDXL baseline',
        'reference_image': str(reference_path.resolve()) if reference_path else '',
    }
    source_signature = _storyboard_source_signature(project, episode, shot, endpoint, checkpoint, payload['identity_mode'], seed=seed)
    payload['source_signature'] = source_signature
    _remember_comfyui_settings(project, episode, endpoint, checkpoint, payload['identity_mode'])
    client = ComfyUIClient(endpoint)
    with ORCHESTRATOR.job(
        project,
        role='image_generation',
        model_id=model_id,
        kind='shot_storyboard',
        payload=payload,
        endpoint=endpoint,
    ) as job:
        client.health()
        if use_ipadapter:
            staged_reference = client.stage_input_image(reference_path, prefix=f'storyboard_{core.slugify(selected)}')
            workflow = client.sdxl_ipadapter_workflow(
                prompt,
                negative_prompt,
                checkpoint=checkpoint,
                reference_image=staged_reference,
                seed=seed,
                width=768,
                height=448,
                filename_prefix=f'drama_storyboard_{core.slugify(selected)}_{job["id"]}',
            )
        else:
            staged_reference = ''
            workflow = client.sdxl_workflow(
                prompt,
                negative_prompt,
                checkpoint=checkpoint,
                seed=seed,
                width=768,
                height=448,
                filename_prefix=f'drama_storyboard_{core.slugify(selected)}_{job["id"]}',
            )
        target = project / 'assets' / 'storyboards' / f'{int(shot.get("order", 0)):04d}-{selected}-{job["id"]}.png'
        output, prompt_id, image = client.generate_sdxl(workflow, target)
        ORCHESTRATOR.record_artifact(project, job['id'], output, kind='shot_storyboard')
        relative = str(output.relative_to(project)).replace('\\', '/')
        shot['storyboard_path'] = relative
        shot['storyboard'] = {
            'path': relative,
            'provider': 'comfyui',
            'model_id': model_id,
            'identity_mode': payload['identity_mode'],
            'checkpoint': checkpoint,
            'prompt': prompt,
            'negative_prompt': negative_prompt,
            'seed': seed,
            'width': 768,
            'height': 448,
            'endpoint': endpoint,
            'source_reference': str(reference_path.resolve()) if reference_path else '',
            'staged_reference': staged_reference,
            'source_signature': source_signature,
            'prompt_id': prompt_id,
            'created_at': core.now_iso(),
            'job_id': job['id'],
        }
        core.save_episode(project, episode)
    mode_text = ' with IP-Adapter identity' if use_ipadapter else ''
    return f'Generated storyboard still for {selected}{mode_text} · seed {seed} · 768×448.', str(output.resolve())


def storyboard_state(value, selected):
    """Hydrate the selected shot's saved storyboard still."""
    if not value or not selected:
        return None, 'Select a saved shot to review or generate a storyboard still.'
    project, episode = load(value)
    shot = next((item for item in episode.get('shots', []) if item.get('id') == selected), None)
    if not shot:
        return None, 'That shot no longer exists. Refresh the studio.'
    raw = str(shot.get('storyboard_path', '') or '').strip()
    image = Path(raw).expanduser() if raw else Path()
    if raw and not image.is_absolute():
        image = project / image
    if image.is_file():
        record = shot.get('storyboard', {}) if isinstance(shot.get('storyboard', {}), dict) else {}
        model = str(record.get('model_id', 'image-sdxl-1.0') or 'image-sdxl-1.0')
        saved_signature = str(record.get('source_signature', '') or '')
        if saved_signature:
            try:
                current_signature = _storyboard_source_signature(
                    project,
                    episode,
                    shot,
                    endpoint=record.get('endpoint', ''),
                    checkpoint=record.get('checkpoint', ''),
                    identity_mode=record.get('identity_mode', ''),
                    seed=record.get('seed', shot.get('seed', -1)),
                )
            except (OSError, ValueError, TypeError):
                current_signature = ''
            if current_signature and current_signature != saved_signature:
                return str(image), f'Storyboard still stale · {model} · regenerate it before using video time.'
        return str(image), f'Storyboard still ready · {model} · seed {record.get("seed", shot.get("seed", "—"))}.'
    return None, 'No storyboard still saved for this shot. Generate one before using video time.'


def _saved_storyboard_path(project, shot, episode=None):
    """Resolve a shot storyboard path without treating a stale JSON path as ready."""
    raw = str(shot.get('storyboard_path', '') or '').strip()
    if not raw:
        return None
    path = Path(raw).expanduser()
    if not path.is_absolute():
        path = project / path
    if not path.is_file():
        return None
    record = shot.get('storyboard', {}) if isinstance(shot.get('storyboard', {}), dict) else {}
    saved_signature = str(record.get('source_signature', '') or '')
    if saved_signature and episode is not None:
        try:
            current_signature = _storyboard_source_signature(
                project,
                episode,
                shot,
                endpoint=record.get('endpoint', ''),
                checkpoint=record.get('checkpoint', ''),
                identity_mode=record.get('identity_mode', ''),
                seed=record.get('seed', shot.get('seed', -1)),
            )
        except (OSError, ValueError, TypeError):
            current_signature = ''
        if current_signature and current_signature != saved_signature:
            return None
    return path


def _storyboard_shots(project, episode, scope='Missing storyboard stills', scene_filter=ALL_SCENES):
    """Return active shots selected for a storyboard preflight or supervised pass."""
    scope = scope if scope in STORYBOARD_SCOPES else STORYBOARD_SCOPES[0]
    shots = [
        shot for shot in sorted(episode.get('shots', []), key=lambda item: (item.get('order', 0), item.get('id', '')))
        if not shot.get('archived', False)
    ]
    if scope == 'Missing storyboard stills':
        shots = [shot for shot in shots if _saved_storyboard_path(project, shot, episode) is None]
    elif scope == 'Included cut only':
        shots = [shot for shot in shots if shot.get('include_in_cut', True)]
    scene_filter = str(scene_filter or ALL_SCENES).strip() or ALL_SCENES
    if scene_filter != ALL_SCENES:
        shots = [shot for shot in shots if str(shot.get('scene', '') or 'Untitled scene').strip() == scene_filter]
    return shots


def storyboard_preflight(value, scope='Missing storyboard stills', endpoint='http://127.0.0.1:8188', checkpoint='sd_xl_base_1.0.safetensors', identity_mode='SDXL baseline', scene_filter=ALL_SCENES):
    """Check the local still provider and selected shot references before a batch."""
    if not value:
        return [], 'Choose an episode before running storyboard preflight.'
    project, episode = load(value)
    scope = scope if scope in STORYBOARD_SCOPES else STORYBOARD_SCOPES[0]
    shots = _storyboard_shots(project, episode, scope, scene_filter)
    if not shots:
        return [], f'Storyboard preflight skipped · no shots match {scope.lower()}.'
    endpoint = str(endpoint or 'http://127.0.0.1:8188').strip().rstrip('/')
    checkpoint = str(checkpoint or '').strip()
    identity_mode = str(identity_mode or 'SDXL baseline').strip()
    mode_key = identity_mode.lower()
    identity_required = 'ip-adapter' in mode_key or 'ipadapter' in mode_key or 'photomaker' in mode_key
    provider_error = ''
    try:
        ComfyUIClient(endpoint).health()
    except Exception as exc:
        provider_error = str(exc)
    rows = []
    blocked = 0
    ready = 0
    for shot in shots:
        shot_id = str(shot.get('id', '') or '')
        order = int(shot.get('order', 0) or 0)
        existing = _saved_storyboard_path(project, shot, episode)
        detail = ''
        result = 'Ready'
        if provider_error:
            result = 'Blocked'
            detail = provider_error
        elif not checkpoint:
            result = 'Blocked'
            detail = 'Open Characters and discover or enter an SDXL checkpoint first.'
        elif identity_required and _character_reference_path(project, episode, shot) is None:
            result = 'Blocked'
            detail = f'{identity_mode} needs a saved cast reference for this shot.'
        elif existing:
            detail = f'Existing still ready: {existing.name}. The selected pass will reuse it only for the missing-stills scope.'
        else:
            detail = f'ComfyUI SDXL storyboard · {identity_mode} · 768×448.'
        if result == 'Blocked':
            blocked += 1
        else:
            ready += 1
        rows.append([f'{order:02d} · {shot_id}', shot.get('status', 'draft'), result, detail])
    if blocked:
        return rows, f'Storyboard preflight blocked · {blocked}/{len(shots)} shot(s) need attention.'
    return rows, f'Storyboard preflight passed · {ready}/{len(shots)} shot(s) ready in {scope.lower()}.'


def generate_storyboards_live(value, scope='Missing storyboard stills', endpoint='http://127.0.0.1:8188', checkpoint='sd_xl_base_1.0.safetensors', identity_mode='SDXL baseline', scene_filter=ALL_SCENES):
    """Generate a reproducible storyboard pass in cut order with recovery history."""
    if not value:
        raise ValueError('Choose an episode first.')
    if not LOCK.acquire(blocking=False):
        raise gr.Error('Another operation is running.')
    run_id = None
    completed_ids = []
    failed_ids = []

    def finish_run(run_status, *, error=None, stop_requested=None):
        if not run_id:
            return
        try:
            core.update_batch_run(
                value,
                run_id,
                status=run_status,
                completed_shots=completed_ids,
                failed_shots=failed_ids,
                stop_requested=stop_requested,
                error=error,
                finished=True,
            )
        except Exception:
            pass

    try:
        scope = scope if scope in STORYBOARD_SCOPES else STORYBOARD_SCOPES[0]
        rows, preflight_status = storyboard_preflight(value, scope, endpoint, checkpoint, identity_mode, scene_filter)
        if preflight_status.startswith('Storyboard preflight blocked'):
            raise ValueError(preflight_status)
        project, episode = load(value)
        queued = _storyboard_shots(project, episode, scope, scene_filter)
        if not queued:
            raise ValueError(f'No shots match the {scope.lower()} storyboard pass.')
        _, run_id = core.begin_batch_run(value, [shot['id'] for shot in queued], f'Storyboard · {scope}', kind='storyboard_generation')
        BATCH_CANCEL.clear()
        BATCH_PAUSE.clear()
        started = time.monotonic()
        total = len(queued)
        yield rows, f'Storyboard pass queued · {total} shot(s) in cut order.'
        for index, queued_shot in enumerate(queued, start=1):
            shot_id = str(queued_shot.get('id', '') or '')
            while BATCH_PAUSE.is_set() and not BATCH_CANCEL.is_set():
                yield rows, f'Storyboard pass paused · {len(completed_ids)}/{total} complete · click Resume to continue.'
                time.sleep(2)
            if BATCH_CANCEL.is_set():
                finish_run('stopped', stop_requested=True)
                yield rows, f'Storyboard pass stopped · {len(completed_ids)}/{total} complete. The remaining shots are ready to resume.'
                return
            done = threading.Event()
            result = []
            errors = []

            def worker(selected_id=shot_id):
                try:
                    result.append(generate_shot_storyboard(value, selected_id, endpoint, checkpoint, identity_mode))
                except Exception as exc:
                    errors.append(exc)
                finally:
                    done.set()

            core.update_batch_run(value, run_id, current_shot=shot_id, stage='storyboard_generation')
            thread = threading.Thread(target=worker, daemon=True)
            thread.start()
            while not done.wait(2):
                elapsed = int(time.monotonic() - started)
                if BATCH_CANCEL.is_set():
                    yield rows, f'Stop requested · finishing storyboard {index}/{total} · {shot_id} · {elapsed//60}m {elapsed%60:02d}s elapsed.'
                elif BATCH_PAUSE.is_set():
                    yield rows, f'Pause requested · finishing storyboard {index}/{total} · {shot_id} · {elapsed//60}m {elapsed%60:02d}s elapsed.'
                else:
                    yield rows, f'Generating storyboard {index}/{total} · {shot_id} · {elapsed//60}m {elapsed%60:02d}s elapsed.'
            if errors:
                failed_ids.append(shot_id)
                failure = str(errors[0])
                finish_run('failed', error=failure)
                yield rows, f'Storyboard pass stopped at {shot_id}: {failure}'
                return
            completed_ids.append(shot_id)
            try:
                core.update_batch_run(value, run_id, completed_shots=completed_ids, failed_shots=failed_ids, current_shot='')
            except Exception:
                pass
            rows, _ = storyboard_preflight(value, scope, endpoint, checkpoint, identity_mode, scene_filter)
            if BATCH_CANCEL.is_set():
                finish_run('stopped', stop_requested=True)
                yield rows, f'Storyboard pass stopped after {index}/{total} · {shot_id}. The remaining shots are ready to resume.'
                return
            yield rows, f'Completed storyboard {index}/{total} · {shot_id}. {result[0][0] if result else "Still saved."}'
        elapsed = int(time.monotonic() - started)
        finish_run('completed')
        yield rows, f'Storyboard pass complete · {total} still(s) generated in {elapsed//60}m {elapsed%60:02d}s.'
    finally:
        BATCH_CANCEL.clear()
        BATCH_PAUSE.clear()
        LOCK.release()


def generate_character_reference(
    value,
    selected,
    prompt='',
    negative_prompt='cartoon, illustration, distorted face, extra fingers, text, watermark',
    endpoint='http://127.0.0.1:8188',
    checkpoint='sd_xl_base_1.0.safetensors',
    width=768,
    height=768,
    seed=42025,
    make_primary=True,
    identity_mode='SDXL baseline',
):
    """Generate a cast reference through the selected local ComfyUI engine.

    SDXL is the fast baseline. IP-Adapter and PhotoMaker reuse a saved primary
    reference for identity continuity. FLUX.2 Klein is an optional quality
    pass using its local Qwen encoder and VAE.
    """
    if not value:
        raise ValueError('Choose an episode first.')
    if not selected:
        raise ValueError('Select a character before generating a reference.')
    path, ep = load(value)
    character = ep.get('characters', {}).get(selected)
    if not isinstance(character, dict):
        raise ValueError('That character no longer exists. Refresh the cast library.')
    try:
        width = int(width)
        height = int(height)
        seed = int(seed)
    except (TypeError, ValueError) as exc:
        raise ValueError('Reference width, height, and seed must be whole numbers.') from exc
    if width not in {512, 768, 1024} or height not in {512, 768, 1024}:
        raise ValueError('Use a supported reference size: 512, 768, or 1024 pixels.')
    checkpoint = str(checkpoint or '').strip()
    prompt = str(prompt or '').strip()
    if not prompt:
        prompt = (
            f"Cinematic live-action drama character portrait of {character.get('name', selected)}, an adult fictional character. "
            f"{character.get('description', '').strip()} Neutral expression, natural skin texture, grounded wardrobe, soft studio light, "
            "consistent facial identity, realistic photography, 50mm lens, shallow depth of field."
        )
    negative_prompt = str(negative_prompt or '').strip()
    endpoint = str(endpoint or 'http://127.0.0.1:8188').strip().rstrip('/')
    identity_mode = str(identity_mode or 'SDXL baseline').strip()
    mode_key = identity_mode.lower()
    use_ipadapter = mode_key in {
        'sdxl + ip-adapter identity',
        'ip-adapter identity',
        'ipadapter identity',
    }
    use_photomaker = mode_key in {
        'sdxl + photomaker identity',
        'photomaker identity',
        'photomaker',
    }
    use_flux = mode_key in {
        'flux.2 klein quality',
        'flux2 klein quality',
        'flux quality',
    }
    if not use_flux and not checkpoint:
        raise ValueError('Enter or discover an SDXL checkpoint filename in ComfyUI.')
    use_reference = use_ipadapter or use_photomaker
    reference_path = ''
    reference_image = ''
    if use_reference:
        reference_image = str(character.get('reference_image') or '').strip()
        if not reference_image:
            references = character.get('reference_images') or []
            reference_image = str(references[0] if references else '').strip()
        if not reference_image:
            method = 'PhotoMaker' if use_photomaker else 'IP-Adapter'
            raise ValueError(f'Save a primary character reference before using {method} identity mode.')
        reference_path = Path(reference_image).expanduser()
        if not reference_path.is_absolute():
            reference_path = path / reference_path
        if not reference_path.is_file():
            raise ValueError(f'The saved character reference is missing: {reference_path}')
        identity_mode = 'SDXL + PhotoMaker identity' if use_photomaker else 'SDXL + IP-Adapter identity'
    elif use_flux:
        identity_mode = 'FLUX.2 Klein quality'
    else:
        identity_mode = 'SDXL baseline'
    if use_ipadapter:
        model_id = 'identity-ip-adapter'
    elif use_photomaker:
        model_id = 'identity-photomaker-v2'
    elif use_flux:
        model_id = 'image-flux2-klein-4b-fp8'
    else:
        model_id = 'image-sdxl-1.0'
    payload = {
        'character_id': selected,
        'prompt': prompt,
        'negative_prompt': negative_prompt,
        'endpoint': endpoint,
        'checkpoint': checkpoint,
        'width': width,
        'height': height,
        'seed': seed,
        'make_primary': bool(make_primary),
        'identity_mode': identity_mode,
        'reference_image': str(reference_path.resolve()) if reference_path else '',
    }
    _remember_comfyui_settings(path, ep, endpoint, checkpoint, identity_mode)
    client = ComfyUIClient(endpoint)
    with ORCHESTRATOR.job(
        path,
        role='image_generation',
        model_id=model_id,
        kind='character_reference',
        payload=payload,
        endpoint=endpoint,
    ) as job:
        client.health()
        if use_ipadapter:
            staged_reference = client.stage_input_image(reference_path, prefix=core.slugify(selected))
            workflow = client.sdxl_ipadapter_workflow(
                prompt,
                negative_prompt,
                checkpoint=checkpoint,
                reference_image=staged_reference,
                seed=seed,
                width=width,
                height=height,
                filename_prefix=f"drama_identity_{core.slugify(selected)}_{job['id']}",
            )
        elif use_photomaker:
            staged_reference = client.stage_input_image(reference_path, prefix=core.slugify(selected))
            workflow = client.photomaker_workflow(
                prompt,
                negative_prompt,
                checkpoint=checkpoint,
                reference_image=staged_reference,
                seed=seed,
                width=width,
                height=height,
                filename_prefix=f"drama_photomaker_{core.slugify(selected)}_{job['id']}",
            )
        elif use_flux:
            staged_reference = ''
            workflow = client.flux2_klein_workflow(
                prompt,
                negative_prompt,
                seed=seed,
                width=width,
                height=height,
                filename_prefix=f"drama_flux2_{core.slugify(selected)}_{job['id']}",
                unet_name=Path(model_reference('image-flux2-klein-4b-fp8', 'flux-2-klein-base-4b-fp8.safetensors')).name,
                clip_name=Path(model_reference('image-flux2-klein-4b-fp8', 'qwen_3_4b_fp4_flux2.safetensors')).name,
                vae_name=Path(model_reference('image-flux2-klein-4b-fp8', 'flux2-vae.safetensors')).name,
            )
        else:
            staged_reference = ''
            workflow = client.sdxl_workflow(
                prompt,
                negative_prompt,
                checkpoint=checkpoint,
                seed=seed,
                width=width,
                height=height,
                filename_prefix=f"drama_{core.slugify(selected)}_{job['id']}",
            )
        target = path / 'references' / f"generated-{core.slugify(selected)}-{job['id']}.png"
        output, prompt_id, image = client.generate_sdxl(workflow, target)
        ORCHESTRATOR.record_artifact(path, job['id'], output, kind='character_reference')
        references = list(character.get('reference_images') or [])
        output_text = str(output.resolve())
        references = [item for item in references if str(item) != output_text]
        if bool(make_primary):
            references.insert(0, output_text)
        else:
            references.append(output_text)
        character['reference_images'] = list(dict.fromkeys(references))
        if bool(make_primary) or not character.get('reference_image'):
            character['reference_image'] = output_text
        character.setdefault('reference_sources', []).append({
            'path': output_text,
            'origin': (
                'comfyui_sdxl_ipadapter' if use_ipadapter else
                'comfyui_sdxl_photomaker' if use_photomaker else
                'comfyui_flux2_klein' if use_flux else
                'comfyui_sdxl'
            ),
            'provider': 'comfyui',
            'model_id': model_id,
            'identity_mode': identity_mode,
            'checkpoint': checkpoint,
            'unet': workflow.get('1', {}).get('inputs', {}).get('unet_name', '') if use_flux else '',
            'text_encoder': workflow.get('2', {}).get('inputs', {}).get('clip_name', '') if use_flux else '',
            'vae': workflow.get('5', {}).get('inputs', {}).get('vae_name', '') if use_flux else '',
            'photomaker_model': workflow.get('3', {}).get('inputs', {}).get('photomaker_model_name', '') if use_photomaker else '',
            'prompt': prompt,
            'negative_prompt': negative_prompt,
            'seed': seed,
            'width': width,
            'height': height,
            'endpoint': endpoint,
            'source_reference': str(reference_path.resolve()) if reference_path else '',
            'staged_reference': staged_reference,
            'prompt_id': prompt_id,
            'created_at': core.now_iso(),
        })
        core.save_episode(path, ep)
        suffix = {
            'SDXL + IP-Adapter identity': ' with IP-Adapter identity',
            'SDXL + PhotoMaker identity': ' with PhotoMaker identity',
            'FLUX.2 Klein quality': ' with FLUX.2 Klein quality mode',
        }.get(identity_mode, '')
        return f"Generated and saved a ComfyUI reference{suffix} for {character.get('name', selected)} · seed {seed} · {width}×{height}.", output_text, character['reference_images']


def generate_character_voice(
    value,
    selected,
    mode='Voice design',
    text='',
    language='English',
    instruction='',
    model_ref='',
    reference_audio=None,
    reference_text='',
    x_vector_only=False,
    allow_download=False,
):
    """Generate a reusable Qwen3-TTS character voice and save its provenance."""
    if not value:
        raise ValueError('Choose an episode first.')
    if not selected:
        raise ValueError('Select a character before generating a voice.')
    path, ep = load(value)
    character = ep.get('characters', {}).get(selected)
    if not isinstance(character, dict):
        raise ValueError('That character no longer exists. Refresh the cast library.')
    mode_text = str(mode or 'Voice design').strip().lower()
    is_design = mode_text.startswith('voice design')
    registry_id = 'voice-qwen3-tts-1.7b-voicedesign' if is_design else 'voice-qwen3-tts-0.6b-base'
    registry_model = ORCHESTRATOR.model(registry_id)
    model_ref = str(model_ref or '').strip() or _local_model_reference(registry_id, str(registry_model.get('repository', '')).strip())
    text = str(text or '').strip()
    if not text:
        raise ValueError('Enter the line or short reference sentence to synthesize.')
    language = str(language or 'Auto').strip() or 'Auto'
    instruction = str(instruction or '').strip() or str(character.get('voice_description', '')).strip()
    if is_design and not instruction:
        raise ValueError('VoiceDesign needs a voice description, such as age, timbre, accent, and emotional style.')
    reference_audio = str(reference_audio or '').strip()
    if not is_design and not reference_audio:
        raise ValueError('Voice cloning needs a permitted reference audio file.')
    if not is_design and not bool(x_vector_only) and not str(reference_text or '').strip():
        raise ValueError('Add the reference transcript or enable x-vector-only mode.')
    if not is_design:
        reference_audio = episode_audio_asset(path, reference_audio)
    payload = {
        'character_id': selected,
        'mode': 'voice_design' if is_design else 'voice_clone',
        'text': text,
        'language': language,
        'instruction': instruction,
        'model_ref': model_ref,
        'reference_audio': reference_audio,
        'reference_text': str(reference_text or '').strip(),
        'x_vector_only': bool(x_vector_only),
        'allow_download': bool(allow_download),
    }
    runtime = QwenTTSRuntime(model_ref, allow_download=bool(allow_download))
    try:
        with ORCHESTRATOR.job(
            path,
            role='voice_design' if is_design else 'voice_clone',
            model_id=registry_id,
            kind='character_voice',
            payload=payload,
            endpoint='',
        ) as job:
            target = path / 'audio' / 'voices' / f"{core.slugify(selected)}-{job['id']}.wav"
            if is_design:
                output, sample_rate = runtime.generate_voice_design(text, language, instruction, target)
            else:
                output, sample_rate = runtime.generate_voice_clone(
                    text,
                    language,
                    reference_audio,
                    str(reference_text or '').strip(),
                    target,
                    x_vector_only=bool(x_vector_only),
                )
            artifact = ORCHESTRATOR.record_artifact(path, job['id'], output, kind='character_voice')
            output_text = str(output.resolve())
            voice_record = {
                'path': output_text,
                'origin': 'qwen3_tts_voice_design' if is_design else 'qwen3_tts_voice_clone',
                'model_id': registry_id,
                'model_ref': model_ref,
                'language': language,
                'text': text,
                'instruction': instruction,
                'reference_audio': reference_audio,
                'reference_text': str(reference_text or '').strip(),
                'x_vector_only': bool(x_vector_only),
                'sample_rate': sample_rate,
                'job_id': job['id'],
                'created_at': core.now_iso(),
            }
            character.setdefault('voice_references', []).append(voice_record)
            character['voice_audio_path'] = output_text
            ep.setdefault('voices', {})[selected] = voice_record
            core.save_episode(path, ep)
            return f"Generated and saved a {('designed' if is_design else 'cloned')} voice for {character.get('name', selected)} · {sample_rate} Hz.", output_text
    finally:
        runtime.close()


def _episode_asset_path(project, value):
    """Resolve an episode-owned media reference without accepting a new root."""
    candidate = Path(str(value or '').strip()).expanduser()
    if not candidate.is_absolute():
        candidate = project / candidate
    return candidate


def _saved_dialogue_audio_path(project, shot):
    """Return a valid saved external dialogue track, if one exists."""
    raw = str(shot.get('audio_path', '') or '').strip()
    if not raw:
        return None
    candidate = _episode_asset_path(project, raw)
    return candidate if candidate.is_file() else None


def _dialogue_audio_context(project, episode, shot):
    """Resolve the cast voice and synthesis settings for one dialogue shot."""
    selected = str(shot.get('id', '') or '').strip()
    text = str(shot.get('dialogue', '') or '').strip()
    if not text:
        raise ValueError('Add spoken words to this shot before generating line audio.')
    speaker_id = str(shot.get('speaker_id', '') or '').strip()
    if not speaker_id:
        ids = _character_ids(shot.get('character_ids'))
        speaker_id = ids[0] if ids else ''
    character = episode.get('characters', {}).get(speaker_id)
    if not isinstance(character, dict):
        raise ValueError('Assign a saved cast member as the dialogue speaker first.')
    voice_record = episode.get('voices', {}).get(speaker_id)
    if not isinstance(voice_record, dict):
        references = character.get('voice_references') or []
        voice_record = references[-1] if references and isinstance(references[-1], dict) else None
    if not isinstance(voice_record, dict):
        raise ValueError('Open Characters and generate a Qwen3-TTS voice for this character first.')
    origin = str(voice_record.get('origin', '') or '').lower()
    is_clone = 'clone' in origin or bool(voice_record.get('reference_audio'))
    registry_id = str(voice_record.get('model_id', '') or '').strip()
    if registry_id not in {'voice-qwen3-tts-0.6b-base', 'voice-qwen3-tts-1.7b-voicedesign'}:
        registry_id = 'voice-qwen3-tts-0.6b-base' if is_clone else 'voice-qwen3-tts-1.7b-voicedesign'
    model_ref = str(voice_record.get('model_ref', '') or '').strip()
    if not model_ref:
        model_ref = _local_model_reference(registry_id, str(ORCHESTRATOR.model(registry_id).get('repository', '')).strip())
    language = str(voice_record.get('language', 'Auto') or 'Auto').strip() or 'Auto'
    instruction = str(voice_record.get('instruction', '') or '').strip() or str(character.get('voice_description', '') or '').strip()
    reference_audio = str(voice_record.get('reference_audio', '') or '').strip()
    reference_text = str(voice_record.get('reference_text', '') or '').strip()
    x_vector_only = bool(voice_record.get('x_vector_only', False))
    if is_clone and not reference_audio:
        raise ValueError('The saved clone reference is missing. Generate the character voice again.')
    if is_clone and not x_vector_only and not reference_text:
        raise ValueError('The saved clone transcript is missing. Generate the character voice again.')
    if is_clone:
        reference_audio = str(_episode_asset_path(project, reference_audio))
        if not Path(reference_audio).is_file():
            raise ValueError('The saved clone reference audio is missing. Generate the character voice again.')
    if not is_clone and not instruction:
        raise ValueError('The saved voice has no design direction. Generate the character voice again.')
    return {
        'shot_id': selected,
        'speaker_id': speaker_id,
        'character': character,
        'voice_record': voice_record,
        'text': text,
        'language': language,
        'mode': 'voice_clone' if is_clone else 'voice_design',
        'registry_id': registry_id,
        'model_ref': model_ref,
        'instruction': instruction,
        'reference_audio': reference_audio,
        'reference_text': reference_text,
        'x_vector_only': x_vector_only,
    }


def generate_shot_dialogue_audio(value, selected, allow_download=False):
    """Synthesize the selected shot's line with its saved cast voice.

    This is an optional replacement track. The LTX native audio stays intact
    until the user explicitly generates and assigns this line audio.
    """
    if not value:
        raise ValueError('Choose an episode first.')
    if not selected:
        raise ValueError('Select a saved shot before generating line audio.')
    path, ep = load(value)
    shot = next((item for item in ep.get('shots', []) if item.get('id') == selected), None)
    if not shot:
        raise ValueError('That shot no longer exists. Refresh the studio.')
    context = _dialogue_audio_context(path, ep, shot)
    text = context['text']
    speaker_id = context['speaker_id']
    character = context['character']
    is_clone = context['mode'] == 'voice_clone'
    registry_id = context['registry_id']
    model_ref = context['model_ref']
    language = context['language']
    instruction = context['instruction']
    reference_audio = context['reference_audio']
    reference_text = context['reference_text']
    x_vector_only = context['x_vector_only']
    payload = {
        'shot_id': selected,
        'speaker_id': speaker_id,
        'text': text,
        'language': language,
        'mode': 'voice_clone' if is_clone else 'voice_design',
        'model_ref': model_ref,
        'reference_audio': reference_audio,
        'reference_text': reference_text,
        'x_vector_only': x_vector_only,
        'allow_download': bool(allow_download),
    }
    runtime = QwenTTSRuntime(model_ref, allow_download=bool(allow_download))
    try:
        with ORCHESTRATOR.job(
            path,
            role='voice_clone' if is_clone else 'voice_design',
            model_id=registry_id,
            kind='shot_dialogue_audio',
            payload=payload,
        ) as job:
            target = path / 'audio' / 'dialogue' / f'{core.slugify(selected)}-{job["id"]}.wav'
            if is_clone:
                output, sample_rate = runtime.generate_voice_clone(
                    text,
                    language,
                    reference_audio,
                    reference_text,
                    target,
                    x_vector_only=x_vector_only,
                )
            else:
                output, sample_rate = runtime.generate_voice_design(text, language, instruction, target)
            ORCHESTRATOR.record_artifact(path, job['id'], output, kind='shot_dialogue_audio')
            output_text = str(output.resolve())
            shot['audio_path'] = output_text
            shot['audio_source'] = 'qwen3_tts'
            shot['audio_metadata'] = {
                'path': output_text,
                'model_id': registry_id,
                'model_ref': model_ref,
                'mode': 'voice_clone' if is_clone else 'voice_design',
                'speaker_id': speaker_id,
                'text': text,
                'language': language,
                'sample_rate': sample_rate,
                'job_id': job['id'],
                'created_at': core.now_iso(),
            }
            shot['voice_job_id'] = job['id']
            ep.setdefault('orchestration', {})['last_job_id'] = job['id']
            core.save_episode(path, ep)
            return f'Saved Qwen3-TTS line audio for {character.get("name", speaker_id)} · {sample_rate} Hz. Export will use it for this shot.', output_text
    finally:
        runtime.close()


def _dialogue_audio_shots(project, episode, scope='All dialogue shots', scene_filter=ALL_SCENES):
    """Return dialogue shots selected by the supervised voice-pass scope."""
    scope = scope if scope in DIALOGUE_AUDIO_SCOPES else DIALOGUE_AUDIO_SCOPES[0]
    scene_filter = _batch_scene(scene_filter)
    shots = [
        shot for shot in sorted(episode.get('shots', []), key=lambda item: (item.get('order', 0), item.get('id', '')))
        if str(shot.get('dialogue', '') or '').strip() and not shot.get('archived', False)
    ]
    if scope == 'Missing line audio only':
        shots = [shot for shot in shots if _saved_dialogue_audio_path(project, shot) is None]
    elif scope == 'Included cut dialogue only':
        shots = [shot for shot in shots if shot.get('include_in_cut', True)]
    if scene_filter != ALL_SCENES:
        shots = [shot for shot in shots if str(shot.get('scene', '') or 'Untitled scene').strip() == scene_filter]
    return shots


def dialogue_audio_preflight(value, scope='All dialogue shots', scene_filter=ALL_SCENES):
    """Validate cast voice assignments before a supervised dialogue pass."""
    if not value:
        return [], 'Choose an episode before running dialogue audio preflight.'
    project, episode = load(value)
    scope = scope if scope in DIALOGUE_AUDIO_SCOPES else DIALOGUE_AUDIO_SCOPES[0]
    scene_filter = _batch_scene(scene_filter)
    scope_label = f'{scope} · {scene_filter}' if scene_filter != ALL_SCENES else scope
    shots = _dialogue_audio_shots(project, episode, scope, scene_filter)
    if not shots:
        return [], f'Dialogue audio preflight skipped · no shots match {scope_label.lower()}.'
    rows = []
    blocked = 0
    ready = 0
    existing = 0
    for shot in shots:
        shot_id = str(shot.get('id', '') or '')
        order = int(shot.get('order', 0) or 0)
        saved_audio = _saved_dialogue_audio_path(project, shot)
        if saved_audio is not None:
            existing += 1
            rows.append([f'{order:02d} · {shot_id}', 'Saved track', 'Present', 'Ready', f'Existing line audio: {saved_audio.name}'])
            continue
        try:
            context = _dialogue_audio_context(project, episode, shot)
        except (KeyError, ValueError, TypeError, OSError) as exc:
            blocked += 1
            speaker = str(shot.get('speaker_id', '') or '') or 'Unassigned'
            rows.append([f'{order:02d} · {shot_id}', speaker, 'Missing', 'Blocked', str(exc)])
            continue
        ready += 1
        mode = 'clone' if context['mode'] == 'voice_clone' else 'design'
        rows.append([
            f'{order:02d} · {shot_id}',
            str(context['character'].get('name', context['speaker_id'])),
            'Missing',
            'Ready',
            f'Qwen3-TTS {mode} · {context["registry_id"]}',
        ])
    if blocked:
        return rows, f'Dialogue audio preflight blocked · {blocked}/{len(shots)} shot(s) need a speaker and saved Qwen3-TTS voice in {scope_label.lower()}.'
    return rows, f'Dialogue audio preflight passed · {ready} shot(s) need audio; {existing} existing track(s) will be skipped in {scope_label.lower()}.'


def generate_all_dialogue_audio_live(value, scope='All dialogue shots', scene_filter=ALL_SCENES):
    """Generate every selected dialogue line as a resumable supervised pass."""
    if not value:
        raise ValueError('Choose an episode first.')
    if not LOCK.acquire(blocking=False):
        raise gr.Error('Another operation is running.')
    run_id = None
    completed_ids = []
    skipped_ids = []
    failed_ids = []
    active_done = None

    def finish_run(run_status, *, error=None, stop_requested=None):
        if not run_id:
            return
        try:
            core.update_batch_run(
                value,
                run_id,
                status=run_status,
                completed_shots=completed_ids,
                skipped_shots=skipped_ids,
                failed_shots=failed_ids,
                current_shot='',
                stop_requested=stop_requested,
                error=error,
                finished=True,
            )
        except Exception:
            pass

    def release_after_done(event):
        event.wait()
        try:
            LOCK.release()
        except RuntimeError:
            pass

    try:
        scope = scope if scope in DIALOGUE_AUDIO_SCOPES else DIALOGUE_AUDIO_SCOPES[0]
        scene_filter = _batch_scene(scene_filter)
        scope_label = f'{scope} · {scene_filter}' if scene_filter != ALL_SCENES else scope
        _, preflight_status = dialogue_audio_preflight(value, scope, scene_filter)
        if preflight_status.startswith('Dialogue audio preflight blocked'):
            raise ValueError(preflight_status)
        project, episode = load(value)
        queued = _dialogue_audio_shots(project, episode, scope, scene_filter)
        if not queued:
            raise ValueError(f'No dialogue shots match the {scope_label.lower()} pass.')
        _, run_id = core.begin_batch_run(value, [shot['id'] for shot in queued], f'Dialogue audio · {scope_label}', kind='dialogue_audio')
        BATCH_CANCEL.clear()
        BATCH_PAUSE.clear()
        started = time.monotonic()
        total = len(queued)
        last_rows = queue_rows(value)
        yield last_rows, f'Dialogue audio pass queued · {total} shot(s) in cut order.'
        for index, queued_shot in enumerate(queued, start=1):
            shot_id = str(queued_shot.get('id', '') or '')
            while BATCH_PAUSE.is_set() and not BATCH_CANCEL.is_set():
                elapsed = int(time.monotonic() - started)
                yield queue_rows(value), f'Dialogue audio pass paused · {len(completed_ids)}/{total} complete · click Resume to continue.'
                time.sleep(2)
            if BATCH_CANCEL.is_set():
                finish_run('stopped', stop_requested=True)
                yield queue_rows(value), f'Dialogue audio pass stopped · {len(completed_ids)}/{total} complete. The missing lines remain ready to resume.'
                return
            _, current_episode = load(value)
            current_shot = next((item for item in current_episode.get('shots', []) if item.get('id') == shot_id), None)
            if current_shot is None:
                failed_ids.append(shot_id)
                finish_run('failed', error=f'Shot {shot_id} no longer exists.')
                yield queue_rows(value), f'Dialogue audio pass stopped at {shot_id}: the shot no longer exists.'
                return
            if _saved_dialogue_audio_path(project, current_shot) is not None:
                skipped_ids.append(shot_id)
                completed_ids.append(shot_id)
                core.update_batch_run(value, run_id, completed_shots=completed_ids, skipped_shots=skipped_ids, current_shot='')
                yield queue_rows(value), f'Skipped existing line audio {index}/{total} · {shot_id}.'
                continue

            active_done = threading.Event()
            result = []
            errors = []

            def worker(selected_id=shot_id):
                try:
                    result.append(generate_shot_dialogue_audio(value, selected_id, False))
                except Exception as exc:
                    errors.append(exc)
                finally:
                    active_done.set()

            core.update_batch_run(value, run_id, current_shot=shot_id)
            thread = threading.Thread(target=worker, daemon=True)
            thread.start()
            while not active_done.wait(2):
                elapsed = int(time.monotonic() - started)
                if BATCH_CANCEL.is_set():
                    yield gr.skip(), f'Stop requested · finishing dialogue {index}/{total} · {shot_id} · {elapsed//60}m {elapsed%60:02d}s elapsed.'
                elif BATCH_PAUSE.is_set():
                    yield gr.skip(), f'Pause requested · finishing dialogue {index}/{total} · {shot_id} · {elapsed//60}m {elapsed%60:02d}s elapsed.'
                else:
                    yield gr.skip(), f'Generating dialogue {index}/{total} · {shot_id} · {elapsed//60}m {elapsed%60:02d}s elapsed.'
            if errors:
                failed_ids.append(shot_id)
                finish_run('failed', error=str(errors[0]))
                yield queue_rows(value), f'Dialogue audio pass stopped at {index}/{total} · {shot_id}: {errors[0]}'
                return
            completed_ids.append(shot_id)
            core.update_batch_run(value, run_id, completed_shots=completed_ids, skipped_shots=skipped_ids, current_shot='')
            detail = result[0][0] if result else 'Saved line audio.'
            if BATCH_CANCEL.is_set():
                finish_run('stopped', stop_requested=True)
                yield queue_rows(value), f'Dialogue audio pass stopped after {index}/{total} · {shot_id}. The remaining lines are ready to resume.'
                return
            yield queue_rows(value), f'Completed dialogue {index}/{total} · {shot_id}. {detail}'
            active_done = None
        elapsed = int(time.monotonic() - started)
        finish_run('completed')
        yield queue_rows(value), f'Dialogue audio pass complete · {total} shot(s) processed in {elapsed//60}m {elapsed%60:02d}s.'
    finally:
        BATCH_CANCEL.clear()
        BATCH_PAUSE.clear()
        if active_done is None or active_done.is_set():
            LOCK.release()
        else:
            threading.Thread(target=release_after_done, args=(active_done,), daemon=True).start()


def load_cast(value, selected):
    if not selected:
        return '', '', '', None, '', []
    _, ep = load(value)
    c = ep['characters'][selected]
    references = c.get('reference_images') or ([c.get('reference_image')] if c.get('reference_image') else [])
    return c['name'], c.get('description', ''), c.get('voice_description', ''), c.get('reference_image') or None, c.get('voice_id', ''), references


def reference_options(value, character, selected=None):
    if not value:
        return gr.Dropdown(choices=[], value=None)
    _, ep = load(value)
    references = []
    for character_id in _character_ids(character):
        cast = ep.get('characters', {}).get(character_id)
        if not cast:
            continue
        cast_references = cast.get('reference_images') or ([cast.get('reference_image')] if cast.get('reference_image') else [])
        for index, item in enumerate(cast_references):
            if item:
                label = 'Primary' if index == 0 else f'Reference {index + 1}'
                references.append((f'{cast.get("name", character_id)} · {label} · {Path(item).name}', item))
    choices = references
    preferred = None
    if selected:
        shot = next((item for item in ep.get('shots', []) if item.get('id') == selected), None)
        preferred = shot.get('reference_image') if shot else None
        if preferred and preferred not in {item[1] for item in choices}:
            choices.insert(0, (f'Shot reference · {Path(preferred).name}', preferred))
    if preferred not in {item[1] for item in choices}:
        preferred = choices[0][1] if choices else None
    return gr.Dropdown(choices=choices, value=preferred)


def speaker_options(value, character, selected=None):
    """Build a speaker picker from the cast visible in the selected shot."""
    if not value:
        return gr.Dropdown(choices=[], value=None)
    _, ep = load(value)
    character_ids = _character_ids(character)
    shot = next((item for item in ep.get('shots', []) if item.get('id') == selected), None) if selected else None
    if not character_ids and shot:
        character_ids = _character_ids(shot.get('character_ids'))
    choices = [(ep['characters'][character_id].get('name', character_id), character_id)
               for character_id in character_ids if character_id in ep.get('characters', {})]
    preferred = (shot or {}).get('speaker_id', '') if shot else ''
    if preferred not in {item[1] for item in choices}:
        preferred = choices[0][1] if choices and (shot or {}).get('dialogue', '').strip() else None
    return gr.Dropdown(choices=choices, value=preferred)


def move_shot(value, key, offset):
    path, ep = load(value)
    shots = sorted(ep['shots'], key=lambda s:s['order'])
    if not key:
        raise ValueError('Select a shot to move.')
    index = next(i for i,s in enumerate(shots) if s['id'] == key)
    destination = max(0, min(len(shots)-1, index+int(offset)))
    shots.insert(destination, shots.pop(index))
    for order, shot in enumerate(shots, 1):
        shot['order'] = order
    ep['shots'] = shots
    core.save_episode(path, ep)
    return f'Shot moved to position {destination+1}. The episode cut will follow this order.'


def duplicate_shot(value, key):
    path, ep = load(value)
    if not key:
        raise ValueError('Select a shot to duplicate.')
    shots = sorted(ep['shots'], key=lambda s:s['order'])
    index = next(i for i,s in enumerate(shots) if s['id'] == key)
    shot = copy.deepcopy(shots[index])
    shot.update(id='shot_'+uuid.uuid4().hex[:8], status='draft', output_path='', preset_path='', takes=[],
                review_rating='Unrated', review_notes='', review_acceptances=[],
                seed=uuid.uuid4().int % 2147483647, created_at=core.now_iso())
    for field in ('rendered_at', 'render_seconds', 'stdout_log', 'stderr_log', 'last_error', 'render_preset'):
        shot.pop(field, None)
    shots.insert(index+1, shot)
    for order, s in enumerate(shots, 1):
        s['order'] = order
    ep['shots'] = shots
    core.save_episode(path, ep)
    return 'Shot duplicated with a new seed. Its original take remains unchanged.', shot['id']


def toggle_shot_archive(value, key):
    """Reversibly remove or restore a shot from the cut and render queue."""
    if not value or not key:
        raise ValueError('Select a shot before archiving it.')
    path, ep = load(value)
    shot = next((item for item in ep.get('shots', []) if item.get('id') == key), None)
    if not shot:
        raise ValueError('That shot no longer exists. Refresh the studio.')
    if shot.get('archived', False):
        shot['archived'] = False
        shot['include_in_cut'] = True
        message = f'Restored {key} to the active queue and episode cut. Its media and review history were preserved.'
    else:
        shot['archived'] = True
        shot['include_in_cut'] = False
        message = f'Archived {key}. It is hidden from batch rendering and the cut; its media, prompt, and review history remain available under Archived.'
    core.save_episode(path, ep)
    return message, key


def use_previous_ending_frame(value, key):
    """Seed a shot with the preceding shot's saved ending frame.

    This is deliberately a non-destructive edit: if the current shot already
    has a rendered take, it is preserved in the take history before the new
    continuity reference makes the shot ready to render again.
    """
    if not value or not key:
        raise ValueError('Select a shot before carrying continuity forward.')
    path, ep = load(value)
    shots = sorted(ep.get('shots', []), key=lambda item: item.get('order', 0))
    index = next((i for i, shot in enumerate(shots) if shot.get('id') == key), None)
    if index is None:
        raise ValueError('That shot no longer exists. Refresh the studio.')
    if index == 0:
        raise ValueError('The first shot has no previous ending frame.')
    previous = shots[index - 1]
    ending = str(previous.get('end_reference', '') or '').strip()
    if not ending:
        raise ValueError(f'{previous.get("id", "The previous shot")} has no ending frame to carry forward.')
    ending_path = Path(ending)
    if not ending_path.is_absolute():
        ending_path = path / ending_path
    if not ending_path.is_file():
        raise ValueError('The previous ending frame file is missing. Re-upload it on the previous shot.')
    shot = shots[index]
    if shot.get('output_path'):
        snapshot = copy.deepcopy({k: v for k, v in shot.items() if k != 'takes'})
        shot.setdefault('takes', []).append(snapshot)
    shot.update(reference_image=str(ending_path), status='draft', output_path='', preset_path='', last_error='')
    core.build_preset(path, ep, shot)
    core.save_episode(path, ep)
    return f'Carried {previous.get("id", "the previous shot")} ending frame into {shot["id"]}. Generate a new take to apply it.', shot['id']


def compose(action, dialogue, frame, movement, light, location, lens='50mm natural', depth='Natural depth of field',
            camera_height='Eye level', focus_mode='Subject lock', aperture='f/2.8'):
    physics = camera_physics(lens, frame, depth, camera_height, focus_mode, aperture)
    text = (
        f'Grounded live-action drama. {frame}. {movement}. {light}. Lens: {lens}. {depth}. '
        f'Camera height: {camera_height}. Focus behavior: {focus_mode}. Aperture: {aperture}. '
        f'Full-frame camera estimate: {physics["focal_length_mm"]:.0f}mm, '
        f'{physics["horizontal_fov_deg"]:.1f}° horizontal field of view, '
        f'{physics["vertical_fov_deg"]:.1f}° vertical field of view, '
        f'subject distance about {physics["subject_distance_m"]:.2f}m. '
        f'Location: {location.strip() or "a modest interior"}. {action.strip()}'
    )
    if dialogue.strip():
        text += ' Clean synchronized spoken dialogue with natural lip movement.'
    else:
        text += ' No speech; natural ambient scene audio only.'
    return text


def save_shot(value, selected, character, action, dialogue, frame, movement, light, location, seconds, seed, uploaded, notes='', selected_reference='', lens='50mm natural', depth='Natural depth of field', ending_uploaded=None, include_in_cut=True, speaker='', camera_height='Eye level', focus_mode='Subject lock', aperture='f/2.8'):
    path, ep = load(value)
    if not action.strip():
        raise ValueError('Describe what happens in this shot.')
    if not 2 <= seconds <= 10:
        raise ValueError('Use a shot duration between 2 and 10 seconds.')
    if int(seed) < 0:
        seed = uuid.uuid4().int % 2147483647
    for field, candidate, options in (
        ('camera height', camera_height, CAMERA_HEIGHTS),
        ('focus behavior', focus_mode, FOCUS_MODES),
        ('aperture', aperture, APERTURES),
    ):
        if str(candidate or '').strip() not in options:
            raise ValueError(f'Choose a valid {field}.')
    selected_characters = _character_ids(character)
    unknown_characters = [item for item in selected_characters if item not in ep.get('characters', {})]
    if unknown_characters:
        raise ValueError(f'Choose saved cast members before saving: {", ".join(unknown_characters)}')
    speaker_id = str(speaker or '').strip()
    if speaker_id and speaker_id not in selected_characters:
        raise ValueError('Choose the dialogue speaker from the cast visible in this shot.')
    if dialogue.strip() and not speaker_id and selected_characters:
        speaker_id = selected_characters[0]
    reference = asset(path, uploaded) or (selected_reference or '').strip()
    ending_reference = asset(path, ending_uploaded)
    if not reference:
        for character_id in selected_characters:
            reference = ep['characters'][character_id].get('reference_image', '')
            if reference:
                break
    voice_id = ep['characters'].get(speaker_id or (selected_characters[0] if selected_characters else ''), {}).get('voice_id', '')
    direction = dict(action=action, framing=frame, movement=movement, lighting=light, location=location, lens=lens, depth=depth,
                     camera_height=camera_height, focus_mode=focus_mode, aperture=aperture,
                     camera_physics=camera_physics(lens, frame, depth, camera_height, focus_mode, aperture))
    prompt = compose(action, dialogue, frame, movement, light, location, lens, depth, camera_height, focus_mode, aperture)
    if selected:
        shot = next(s for s in ep['shots'] if s['id'] == selected)
        previous_storyboard = copy.deepcopy(shot.get('storyboard', {})) if isinstance(shot.get('storyboard', {}), dict) else {}
        if shot.get('output_path'):
            snapshot = copy.deepcopy({k: v for k, v in shot.items() if k != 'takes'})
            shot.setdefault('takes', []).append(snapshot)
        shot.update(scene=location.strip() or 'New scene', prompt=prompt, dialogue=dialogue.strip(), frames=core.frames_for_seconds(seconds, ep['workflow']['fps']),
                    duration_seconds=seconds, seed=int(seed), reference_image=reference or shot.get('reference_image', ''),
                    end_reference=ending_reference or shot.get('end_reference', ''),
                    character_ids=selected_characters, voice_id=voice_id, speaker_id=speaker_id, notes=notes.strip(), include_in_cut=bool(include_in_cut), status='draft', output_path='', preset_path='')
        # A changed line or speaker must not silently keep audio generated for
        # the previous take. The next explicit line-audio action can replace it.
        shot['audio_path'] = ''
        shot['audio_source'] = 'ltx_native'
        shot['audio_metadata'] = {}
        shot.pop('voice_job_id', None)
        shot['review_rating'] = 'Unrated'
        shot['review_notes'] = ''
        shot['review_acceptances'] = []
        # Direction, cast, or dialogue edits change the planning image prompt.
        # Keep the old file for revision history, but require an explicit new
        # storyboard render so the contact sheet never presents stale coverage.
        if previous_storyboard:
            current_storyboard_prompt, _ = _shot_storyboard_prompt(ep, shot)
            if previous_storyboard.get('prompt') != current_storyboard_prompt:
                shot['storyboard_path'] = ''
                shot['storyboard'] = {}
    else:
        key = 'shot_' + uuid.uuid4().hex[:8]
        core.add_shot(path, key, location.strip() or 'New scene', 'dialogue' if dialogue.strip() else 'reaction',
                      prompt, seconds, dialogue, reference, selected_characters, voice_id=voice_id,
                      seed=int(seed), notes=notes, end_reference=ending_reference, speaker_id=speaker_id)
        _, ep = core.load_episode(path)
        shot = ep['shots'][-1]
    shot['direction'] = direction
    shot['include_in_cut'] = bool(include_in_cut)
    core.build_preset(path, ep, shot)
    core.save_episode(path, ep)
    return f'Saved {shot["id"]}. Ready to generate.', compose(action, dialogue, frame, movement, light, location, lens, depth, camera_height, focus_mode, aperture), shot['id']


def select_shot(value, key):
    defaults = ([], '', '', FRAMING[0], MOVEMENT[0], LIGHTING[0], LENSES[2], DEPTH[1], 'Dialogue', '', 5, 42025, None, None, '', None, '', gr.Dropdown(choices=[], value=None), True, CAMERA_HEIGHTS[0], FOCUS_MODES[0], APERTURES[1])
    if not key:
        return defaults
    path, ep = load(value)
    s = next(s for s in ep['shots'] if s['id'] == key)
    d = s.get('direction', {})
    output = path / s.get('output_path', '')
    template = SHOT_TEMPLATES[template_for_shot(s)]
    return (s.get('character_ids') or [], d.get('action', s['prompt']), s.get('dialogue', ''),
            d.get('framing', template['framing']), d.get('movement', template['movement']), d.get('lighting', template['lighting']),
            d.get('lens', template['lens']), d.get('depth', template['depth']), template_for_shot(s), d.get('location', s['scene']), s['duration_seconds'], s['seed'], s.get('reference_image') or None,
            s.get('end_reference') or None, s['prompt'], str(output) if output.is_file() else None, s.get('notes', ''), speaker_options(value, s.get('character_ids'), key), bool(s.get('include_in_cut', True)),
            d.get('camera_height', CAMERA_HEIGHTS[0]), d.get('focus_mode', FOCUS_MODES[0]), d.get('aperture', APERTURES[1]))


def new_shot_values():
    """Return a clean Cinema editor state for composing a new shot."""
    return ([], '', '', FRAMING[0], MOVEMENT[0], LIGHTING[0], LENSES[2], DEPTH[1],
        'Dialogue', 'Apartment kitchen at dusk', 5, 42025, None, None, '', None, '', gr.Dropdown(choices=[], value=None), True,
        CAMERA_HEIGHTS[0], FOCUS_MODES[0], APERTURES[1])


def dialogue_audio_state(value, key):
    """Return the explicit external voice track for the selected shot."""
    if not value or not key:
        return None, 'Native LTX audio is selected unless you generate a line track.'
    path, ep = load(value)
    shot = next((item for item in ep.get('shots', []) if item.get('id') == key), None)
    if not shot:
        return None, 'That shot no longer exists. Refresh the studio.'
    audio_value = str(shot.get('audio_path', '') or '').strip()
    if not audio_value:
        return None, 'Native LTX audio is selected. Generate line audio to use Qwen3-TTS for this shot.'
    audio = Path(audio_value)
    if not audio.is_absolute():
        audio = path / audio
    if not audio.is_file():
        return None, 'The selected external voice track is missing. Generate the line audio again.'
    source = str(shot.get('audio_source', 'external') or 'external').replace('_', ' ')
    return str(audio.resolve()), f'External {source} selected for this shot · export will mux it to the measured video duration.'


def transcribe_shot(value, selected, model_ref='', language='Auto', allow_download=False):
    """Transcribe a rendered take with the local Whisper provider."""
    if not value:
        raise ValueError('Choose an episode first.')
    if not selected:
        raise ValueError('Select a rendered shot before transcribing it.')
    path, ep = load(value)
    shot = next((item for item in ep.get('shots', []) if item.get('id') == selected), None)
    if not shot:
        raise ValueError('That shot no longer exists. Refresh the studio.')
    if shot.get('status') != 'rendered':
        raise ValueError('Render the shot before running speech review.')
    source_value = str(shot.get('audio_path', '') or '').strip() or str(shot.get('output_path', '') or '').strip()
    if not source_value:
        raise ValueError('This shot has no video or external audio to transcribe.')
    source = Path(source_value).expanduser()
    if not source.is_absolute():
        source = path / source
    if not source.is_file():
        raise ValueError(f'Transcription source is missing: {source}')
    model_id = 'speech-whisper-large-v3-turbo'
    registry_model = ORCHESTRATOR.model(model_id)
    model_ref = str(model_ref or '').strip() or _local_model_reference(model_id, str(registry_model.get('repository', '')).strip())
    language = str(language or 'Auto').strip() or 'Auto'
    payload = {
        'shot_id': selected,
        'source': str(source.resolve()),
        'model_ref': model_ref,
        'language': language,
        'allow_download': bool(allow_download),
    }
    runtime = WhisperRuntime(model_ref, allow_download=bool(allow_download))
    try:
        with ORCHESTRATOR.job(
            path,
            role='speech_recognition',
            model_id=model_id,
            kind='shot_transcription',
            payload=payload,
        ) as job:
            transcript = runtime.transcribe(source, language=language)
            transcript_path = path / 'audio' / 'transcripts' / f'{core.slugify(selected)}-{job["id"]}.json'
            atomic_write_json(transcript_path, transcript)
            transcript['path'] = str(transcript_path.resolve())
            transcript['job_id'] = job['id']
            transcript['model_id'] = model_id
            transcript['model_ref'] = model_ref
            transcript['created_at'] = core.now_iso()
            shot['transcript'] = transcript
            shot['transcript_text'] = transcript.get('text', '')
            shot['transcript_path'] = str(transcript_path.relative_to(path)).replace('\\', '/')
            shot['transcription_job_id'] = job['id']
            ep.setdefault('orchestration', {})['last_job_id'] = job['id']
            core.save_episode(path, ep)
            ORCHESTRATOR.record_artifact(path, job['id'], transcript_path, kind='transcript')
            text = str(transcript.get('text', '') or '').strip() or '(no speech detected)'
            preview = text[:500] + ('…' if len(text) > 500 else '')
            return f'Transcribed {selected} with Whisper · {len(transcript.get("segments", []))} segment(s).', preview
    finally:
        runtime.close()


def transcript_state(value, selected):
    """Show the saved speech review for the selected take."""
    if not value or not selected:
        return 'No Whisper transcript saved for this shot.', ''
    _, ep = load(value)
    shot = next((item for item in ep.get('shots', []) if item.get('id') == selected), None)
    if not shot:
        return 'That shot no longer exists. Refresh the studio.', ''
    transcript = shot.get('transcript', {}) if isinstance(shot.get('transcript', {}), dict) else {}
    text = str(transcript.get('text', '') or shot.get('transcript_text', '') or '').strip()
    if not text:
        return 'No Whisper transcript saved. Render the shot, then run speech review.', ''
    language = str(transcript.get('language', '') or 'unknown')
    segments = len(transcript.get('segments', []) or [])
    return f'Whisper transcript saved · {language} · {segments} segment(s).', text


def generate(value, key):
    if not key:
        raise ValueError('Select a saved shot first.')
    path, ep = load(value)
    s = next(s for s in ep['shots'] if s['id'] == key)
    if s['status'] == 'rendered':
        raise ValueError('This shot already has a take. Save an edit to create another take; the previous one is preserved.')
    _, preflight_status = shot_preflight(value, key)
    if preflight_status.startswith('Render preflight blocked'):
        raise ValueError(preflight_status)
    core.build_preset(path, ep, s)
    core.save_episode(path, ep)
    _, s = core.render_shot(path, key)
    media = s.get('media', {}) or {}
    video = media.get('video', {}) or {}
    dimensions = f'{video.get("width")}×{video.get("height")}' if video.get('width') and video.get('height') else 'video stream'
    duration = f'{media.get("duration_seconds"):.2f}s' if isinstance(media.get('duration_seconds'), (int, float)) else 'duration checked'
    audio = 'audio verified' if media.get('has_audio') else 'no audio stream'
    return str(path / s['output_path']), f'Take finished in {s["render_seconds"]:.0f} seconds · {dimensions} · {duration} · {audio}. Generated locally.'


def take_choices(value, key):
    if not key:
        return gr.Dropdown(choices=[], value=None)
    _, ep = load(value)
    s = next(s for s in ep['shots'] if s['id'] == key)
    options = [(f'Previous take {i+1} · seed {t["seed"]} · {t.get("review_rating", "Unrated")}', str(i)) for i,t in enumerate(s.get('takes', []))]
    if s.get('output_path'):
        options.append((f'Current take · {s.get("review_rating", "Unrated")}', 'current'))
    return gr.Dropdown(choices=options, value=options[-1][1] if options else None)


def default_take_key(value, key):
    """Select the newest rendered take for review when a shot is loaded."""
    if not value or not key:
        return None
    _, ep = load(value)
    shot = next((item for item in ep.get('shots', []) if item.get('id') == key), None)
    if not shot:
        return None
    if shot.get('output_path'):
        return 'current'
    history = shot.get('takes', [])
    return str(len(history) - 1) if history else None


def take_review_state(value, key, take):
    """Load the review fields for the currently previewed take."""
    if not value or not key or take is None:
        return gr.Dropdown(choices=list(TAKE_RATINGS), value='Unrated'), ''
    _, ep = load(value)
    shot = next((item for item in ep.get('shots', []) if item.get('id') == key), None)
    if not shot:
        return gr.Dropdown(choices=list(TAKE_RATINGS), value='Unrated'), ''
    record = shot if str(take) == 'current' else (shot.get('takes', [])[int(take)] if shot.get('takes') else {})
    rating = record.get('review_rating', 'Unrated') if isinstance(record, dict) else 'Unrated'
    if rating not in TAKE_RATINGS:
        rating = 'Unrated'
    notes = record.get('review_notes', '') if isinstance(record, dict) else ''
    return gr.Dropdown(choices=list(TAKE_RATINGS), value=rating), str(notes or '')


def _selected_take_record(episode, key, take):
    """Return the selected take record, raising a useful UI-facing error."""
    shot = next((item for item in episode.get('shots', []) if item.get('id') == key), None)
    if not shot:
        raise ValueError('That shot no longer exists. Refresh the studio.')
    if str(take) == 'current':
        record = shot
    else:
        try:
            record = shot.get('takes', [])[int(take)]
        except (IndexError, TypeError, ValueError) as exc:
            raise ValueError('That take no longer exists. Refresh the studio.') from exc
    if not isinstance(record, dict) or not record.get('output_path'):
        raise ValueError('Choose a rendered take to review.')
    return shot, record


def _extract_visual_review_frame(path, shot, record):
    """Extract a stable midpoint still for a local visual review."""
    source = Path(record.get('output_path', ''))
    if not source.is_absolute():
        source = path / source
    if not source.is_file():
        raise ValueError('The selected take video is missing. Restore it before running visual review.')
    media = record.get('media', {}) if isinstance(record.get('media', {}), dict) else {}
    duration = media.get('duration_seconds')
    try:
        seek = max(0.15, float(duration) / 2) if duration is not None else 0.5
    except (TypeError, ValueError):
        seek = 0.5
    frame_dir = path / 'edit' / 'review-frames'
    frame_dir.mkdir(parents=True, exist_ok=True)
    frame = frame_dir / f'{core.slugify(shot.get("id", "shot"))}-{uuid.uuid4().hex[:10]}.jpg'
    log_path = frame_dir / f'{frame.stem}.log'
    result = core.ffmpeg_run([
        '-y', '-ss', f'{seek:.3f}', '-i', str(source), '-frames:v', '1', '-q:v', '2', str(frame)
    ], log_path)
    if result.returncode != 0 or not frame.is_file():
        raise RuntimeError(f'Could not extract a review frame from the selected take. Inspect {log_path}.')
    return frame, seek


def _visual_review_markdown(review):
    if not isinstance(review, dict):
        return str(review or '').strip()
    summary = str(review.get('summary', '') or '').strip()
    score = str(review.get('score', '') or '').strip()
    issues = review.get('issues', []) if isinstance(review.get('issues', []), list) else []
    strengths = review.get('strengths', []) if isinstance(review.get('strengths', []), list) else []
    lines = ['## AI visual review']
    if score:
        lines.append(f'**Overall:** {score}')
    if summary:
        lines.extend(['', summary])
    if strengths:
        lines.extend(['', '### What works'])
        lines.extend(f'- {str(item).strip()}' for item in strengths[:8] if str(item).strip())
    if issues:
        lines.extend(['', '### Watch or fix'])
        for item in issues[:12]:
            if isinstance(item, dict):
                severity = str(item.get('severity', 'medium') or 'medium').upper()
                detail = str(item.get('issue', '') or '').strip()
                fix = str(item.get('fix', '') or '').strip()
                if detail:
                    lines.append(f'- **{severity}:** {detail}' + (f' — *Fix:* {fix}' if fix else ''))
            elif str(item).strip():
                lines.append(f'- {str(item).strip()}')
    if len(lines) == 1:
        lines.append('The local model returned no readable review details.')
    return '\n'.join(lines)


def _parse_visual_review_response(raw):
    """Normalize either the legacy JSON response or the compact LM Studio text protocol."""
    try:
        parsed = _json_from_model_text(raw)
        if isinstance(parsed, dict):
            return parsed
    except ValueError:
        pass
    fields = {}
    for line in str(raw or '').splitlines():
        if ':' not in line:
            continue
        name, detail = line.split(':', 1)
        fields[name.strip().casefold()] = detail.strip()
    score = fields.get('score', 'needs_review').casefold()
    strengths = [item.strip() for item in fields.get('strengths', '').split(';') if item.strip()]
    issues = []
    issue_text = fields.get('issues', '')
    if issue_text and issue_text.casefold() not in {'none', 'n/a', 'unknown'}:
        for item in issue_text.split(';'):
            parts = [part.strip() for part in item.split('|')]
            if len(parts) >= 2:
                issues.append({'severity': parts[0].casefold(), 'issue': parts[1], 'fix': parts[2] if len(parts) > 2 else ''})
            elif item.strip():
                issues.append({'severity': 'medium', 'issue': item.strip(), 'fix': ''})
    return {
        'score': score,
        'summary': fields.get('summary', '') or str(raw or '').strip(),
        'strengths': strengths,
        'issues': issues,
    }


def visual_review_state(value, key, take):
    """Hydrate the saved visual review for the selected take."""
    if not value or not key or take is None:
        return 'Choose a rendered take, then run the local visual review.', ''
    try:
        _, ep = load(value)
        _, record = _selected_take_record(ep, key, take)
    except Exception:
        return 'Choose a rendered take, then run the local visual review.', ''
    saved = record.get('visual_review') if isinstance(record.get('visual_review'), dict) else None
    if not saved:
        return 'No saved visual review for this take.', ''
    stamp = str(saved.get('created_at', '') or '').strip()
    model = str(saved.get('model', '') or '').strip()
    frame = Path(saved.get('frame_path', '')).name if saved.get('frame_path') else 'frame'
    status = f'Saved local visual review · {model or "LM Studio"} · {frame}' + (f' · {stamp}' if stamp else '')
    return status, _visual_review_markdown(saved.get('review', saved.get('response', '')))


def ai_visual_review(value, key, take, endpoint='', model='', focus='Continuity and performance'):
    """Review a rendered take with the local Qwen vision model and persist it."""
    if not value or not key or take is None:
        raise ValueError('Choose a rendered take before running AI visual review.')
    path, ep = load(value)
    shot, record = _selected_take_record(ep, key, take)
    frame, seek = _extract_visual_review_frame(path, shot, record)
    characters = ep.get('characters', {}) if isinstance(ep.get('characters', {}), dict) else {}
    cast = []
    for character_id in shot.get('character_ids', []) or []:
        character = characters.get(character_id, {})
        if isinstance(character, dict):
            cast.append({
                'name': character.get('name', character_id),
                'appearance': character.get('description', ''),
                'voice': character.get('voice_description', ''),
            })
    direction = shot.get('direction', {}) if isinstance(shot.get('direction', {}), dict) else {}
    context = {
        'shot_id': shot.get('id', key),
        'scene': shot.get('scene', ''),
        'shot_type': shot.get('shot_type', ''),
        'action': direction.get('action', shot.get('prompt', '')),
        'dialogue': shot.get('dialogue', ''),
        'speaker': shot.get('speaker', ''),
        'continuity_notes': shot.get('notes', '') or direction.get('continuity_notes', ''),
        'cast': [item.get('name', '') for item in cast],
        'visual_bible': {
            key: str(value or '')[:240]
            for key, value in (ep.get('visual_bible', {}) if isinstance(ep.get('visual_bible', {}), dict) else {}).items()
            if value
        },
        'frame_time_seconds': round(seek, 3),
    }
    user = (
        f'Focus: {focus or "Continuity and performance"}.\n'
        'Describe the attached frame in one editorial sentence. Describe only visible evidence. /no_think'
    )
    instruction = (
        'You are a film editor reviewing one generated drama take. Return one concise sentence describing only visible composition, character identity, lighting, and any obvious continuity concern. '
        'Do not discuss hidden facts, motion, or audio. Do not use a preamble. /no_think'
    )
    raw, _, job = _orchestrated_lmstudio_vision(
        value, endpoint, instruction, user, frame,
        max_tokens=512, model=model, operation='visual_take_review',
        replay={'handler': 'visual_take_review', 'shot_id': key, 'take': take, 'focus': focus},
    )
    parsed = _parse_visual_review_response(raw)
    if not isinstance(parsed, dict):
        parsed = {'score': 'needs_review', 'summary': raw.strip(), 'strengths': [], 'issues': []}
    if not str(raw).lstrip().startswith('{') and not any(line.strip().upper().startswith(('SCORE:', 'SUMMARY:', 'STRENGTHS:', 'ISSUES:')) for line in str(raw).splitlines()):
        parsed = {
            'score': 'needs_review',
            'summary': str(raw or '').strip(),
            'strengths': [str(raw or '').strip()] if str(raw or '').strip() else [],
            'issues': [{
                'severity': 'low',
                'issue': 'A single representative frame cannot verify motion, lip sync, or audio intelligibility.',
                'fix': 'Screen the take with Whisper and the saved dialogue track before locking it.',
            }],
            'mode': 'visual_caption',
        }
    score = str(parsed.get('score', 'needs_review') or 'needs_review').lower()
    if score not in {'strong', 'usable', 'needs_review', 'reject'}:
        score = 'needs_review'
    parsed['score'] = score
    parsed['summary'] = str(parsed.get('summary', '') or raw).strip()
    parsed['strengths'] = [str(item).strip() for item in (parsed.get('strengths', []) if isinstance(parsed.get('strengths', []), list) else []) if str(item).strip()][:8]
    parsed['issues'] = [item for item in (parsed.get('issues', []) if isinstance(parsed.get('issues', []), list) else []) if isinstance(item, (dict, str))][:12]
    record['visual_review'] = {
        'model': _vision_model_id(model),
        'model_id': 'review-qwen3.5-9b',
        'focus': str(focus or 'Continuity and performance'),
        'frame_path': str(frame.resolve()),
        'frame_time_seconds': round(seek, 3),
        'output_path': str(record.get('output_path', '') or ''),
        'output_fingerprint': core.source_asset_fingerprint(path, record.get('output_path', '')),
        'saved_context': context,
        'job_id': job['id'],
        'created_at': core.now_iso(),
        'review': parsed,
        'response': raw,
    }
    core.save_episode(path, ep)
    return (
        f'Visual review saved for {key} · {score.upper()} · frame at {seek:.2f}s.',
        _visual_review_markdown(parsed),
    )


def ai_visual_review_live(value, key, take, endpoint='', model='', focus='Continuity and performance'):
    """Run visual review without freezing the Gradio event loop during local inference."""
    if not LOCK.acquire(blocking=False):
        raise gr.Error('Another operation is running.')
    done = threading.Event()
    result = []
    errors = []

    def worker():
        try:
            result.append(ai_visual_review(value, key, take, endpoint, model, focus))
        except Exception as exc:
            errors.append(exc)
        finally:
            done.set()

    started = time.monotonic()
    threading.Thread(target=worker, daemon=True).start()
    try:
        yield 'Starting local visual review. Extracting a representative frame…', gr.skip()
        while not done.wait(2):
            elapsed = int(time.monotonic() - started)
            yield f'Running local Qwen visual review · {elapsed // 60}m {elapsed % 60:02d}s elapsed.', gr.skip()
        if errors:
            yield f'Visual review did not finish: {errors[0]}', ''
        else:
            yield result[0]
    finally:
        if done.is_set():
            LOCK.release()
        else:
            def release_when_done():
                done.wait()
                LOCK.release()
            threading.Thread(target=release_when_done, daemon=True).start()


def _visual_review_candidates(value, scope='Missing AI reviews'):
    """Return current rendered shots eligible for an episode visual review pass."""
    if not value:
        return []
    project, episode = load(value)
    selected_scope = scope if scope in VISUAL_REVIEW_SCOPES else VISUAL_REVIEW_SCOPES[0]
    candidates = []
    for shot in sorted(episode.get('shots', []), key=lambda item: (item.get('order', 0), item.get('id', ''))):
        if str(shot.get('status', '')).lower() != 'rendered':
            continue
        output_value = str(shot.get('output_path', '') or '').strip()
        if not output_value:
            continue
        output = Path(output_value)
        if not output.is_absolute():
            output = project / output
        if not output.is_file():
            continue
        if selected_scope == 'Included rendered shots' and not bool(shot.get('include_in_cut', True)):
            continue
        saved = shot.get('visual_review') if isinstance(shot.get('visual_review'), dict) else {}
        current_fingerprint = core.source_asset_fingerprint(project, output_value)
        saved_fingerprint = saved.get('output_fingerprint') if isinstance(saved.get('output_fingerprint'), dict) else {}
        reviewed_current = bool(saved.get('job_id')) and (
            bool(saved_fingerprint.get('sha256')) and saved_fingerprint.get('sha256') == current_fingerprint.get('sha256')
            or (
                not saved_fingerprint.get('sha256')
                and str(saved.get('output_path', '') or '') == output_value
                and Path(str(saved.get('frame_path', '') or '')).is_file()
            )
        )
        candidates.append({
            'shot_id': str(shot.get('id', '') or ''),
            'label': f"{int(shot.get('order', 0) or 0):02d} · {shot.get('scene', 'Shot')} · {shot.get('id', 'shot')}",
            'scene': str(shot.get('scene', '') or ''),
            'reviewed_current': reviewed_current,
            'output_path': output_value,
        })
    return candidates


def visual_review_preflight(value, scope='Missing AI reviews', endpoint='', model=''):
    """Check the local vision provider and current rendered-shot review queue."""
    candidates = _visual_review_candidates(value, scope)
    if not candidates:
        return [], 'No rendered shots match this visual-review scope.'
    rows = []
    selected_scope = scope if scope in VISUAL_REVIEW_SCOPES else VISUAL_REVIEW_SCOPES[0]
    try:
        base, model_ids = _lmstudio_model_ids(endpoint)
    except Exception as exc:
        for item in candidates:
            rows.append([item['label'], item['shot_id'], 'Block', str(exc)])
        return rows, f'Visual review preflight blocked · LM Studio is unavailable: {exc}'
    selected_model = _vision_model_id(model)
    available = {str(item).casefold() for item in model_ids}
    if selected_model and selected_model.casefold() not in available:
        detail = f"LM Studio at {base} does not expose the configured review model '{selected_model}'."
        for item in candidates:
            rows.append([item['label'], item['shot_id'], 'Block', detail])
        return rows, f'Visual review preflight blocked · {detail}'
    pending = 0
    for item in candidates:
        if selected_scope == 'Missing AI reviews' and item['reviewed_current']:
            rows.append([item['label'], item['shot_id'], 'Existing', 'Current rendered output already has a saved local visual review.'])
        else:
            pending += 1
            rows.append([item['label'], item['shot_id'], 'Ready', f'Qwen vision review ready through {base}.'])
    if not pending:
        return rows, 'Visual review preflight passed · every rendered shot in this scope already has a current review.'
    return rows, f'Visual review preflight passed · {pending}/{len(candidates)} rendered shot(s) ready for a local review pass.'


def generate_all_visual_reviews_live(value, scope='Missing AI reviews', endpoint='', model='', focus='Continuity and performance'):
    """Run one resumable local vision review per rendered shot."""
    if not value:
        raise ValueError('Choose an episode before running visual review.')
    if not LOCK.acquire(blocking=False):
        raise gr.Error('Another operation is running.')
    run_id = ''
    completed_ids = []
    active_done = None
    started = time.monotonic()

    def finish_run(status, *, error='', stop_requested=False):
        if not run_id:
            return
        core.update_batch_run(
            value,
            run_id,
            status=status,
            completed_shots=completed_ids,
            current_shot='',
            stop_requested=stop_requested,
            error=error,
            finished=True,
        )

    try:
        rows, preflight_status = visual_review_preflight(value, scope, endpoint, model)
        if any(len(row) > 2 and row[2] == 'Block' for row in rows):
            yield rows, preflight_status
            return
        pending = [item for item in _visual_review_candidates(value, scope) if scope != 'Missing AI reviews' or not item['reviewed_current']]
        if not pending:
            yield rows, preflight_status
            return
        _, run_id = core.begin_batch_run(
            value,
            [item['shot_id'] for item in pending],
            scope,
            kind='visual_review',
            settings={'endpoint': str(endpoint or '').strip().rstrip('/'), 'model': str(model or '').strip(), 'focus': str(focus or '').strip()},
        )
        core.update_batch_run(value, run_id, stage='visual_review', current_shot='')
        total = len(pending)
        yield rows, f'Visual review pass queued · {total} rendered shot(s) in order.'
        for index, item in enumerate(pending, start=1):
            while BATCH_PAUSE.is_set() and not BATCH_CANCEL.is_set():
                yield gr.skip(), f'Visual review pass paused · {len(completed_ids)}/{total} complete · click Resume to continue.'
                time.sleep(2)
            if BATCH_CANCEL.is_set():
                finish_run('stopped', stop_requested=True)
                yield gr.skip(), f'Visual review pass stopped · {len(completed_ids)}/{total} complete. The remaining shots are ready to resume.'
                return
            shot_id = item['shot_id']
            core.update_batch_run(value, run_id, current_shot=shot_id, stage='visual_review')
            done = threading.Event()
            result = []
            errors = []
            active_done = done

            def worker():
                try:
                    result.append(ai_visual_review(value, shot_id, 'current', endpoint, model, focus))
                except Exception as exc:
                    errors.append(exc)
                finally:
                    done.set()

            threading.Thread(target=worker, daemon=True).start()
            while not done.wait(2):
                elapsed = int(time.monotonic() - started)
                yield gr.skip(), f'Running Qwen visual review {index}/{total} · {shot_id} · {elapsed // 60}m {elapsed % 60:02d}s elapsed.'
            active_done = None
            if errors:
                failure = str(errors[0])
                core.update_batch_run(value, run_id, status='failed', failed_shots=[shot_id], error=failure, current_shot='', finished=True)
                yield rows, f'Visual review pass stopped at {shot_id}: {failure}'
                return
            completed_ids.append(shot_id)
            core.update_batch_run(value, run_id, completed_shots=completed_ids, current_shot='')
            rows, _ = visual_review_preflight(value, scope, endpoint, model)
            if BATCH_CANCEL.is_set():
                finish_run('stopped', stop_requested=True)
                yield rows, f'Visual review pass stopped after {index}/{total} · {shot_id}. The remaining shots are ready to resume.'
                return
            yield rows, f'Completed visual review {index}/{total} · {shot_id}. The result is saved to the take.'
        elapsed = int(time.monotonic() - started)
        finish_run('completed')
        yield rows, f'Visual review pass complete · {total} shot(s) reviewed in {elapsed // 60}m {elapsed % 60:02d}s.'
    finally:
        BATCH_CANCEL.clear()
        BATCH_PAUSE.clear()
        if active_done is None or active_done.is_set():
            LOCK.release()
        else:
            def release_after_done():
                active_done.wait()
                LOCK.release()
            threading.Thread(target=release_after_done, daemon=True).start()


def media_summary(value, key, take):
    """Format measured media facts for the Cinema screening panel."""
    if not value or not key or take is None:
        return 'Choose a rendered take to inspect its media facts.'
    _, ep = load(value)
    shot = next((item for item in ep.get('shots', []) if item.get('id') == key), None)
    if not shot:
        return 'That shot no longer exists. Refresh the studio.'
    if str(take) == 'current':
        record = shot
    else:
        try:
            record = shot.get('takes', [])[int(take)]
        except (IndexError, TypeError, ValueError):
            record = None
    if not record:
        return 'Choose a rendered take to inspect its media facts.'
    media = record.get('media', {}) or {}
    if not media:
        return 'This take predates media inspection. Render a new take to record duration, dimensions, codecs, and audio presence.'
    video = media.get('video', {}) or {}
    audio = media.get('audio', {}) or {}
    duration = media.get('duration_seconds')
    duration_text = f'{duration:.2f}s' if isinstance(duration, (int, float)) else 'unknown duration'
    dimensions = f'{video.get("width")}×{video.get("height")}' if video.get('width') and video.get('height') else 'unknown dimensions'
    size_mb = float(media.get('size_bytes', 0) or 0) / (1024 ** 2)
    audio_text = f'audio: {audio.get("codec", "audio")} · {audio.get("sample_rate", "?")} Hz · {audio.get("channels", "?")} ch' if media.get('has_audio') else 'audio: no stream'
    render_seconds = record.get('render_seconds')
    render_text = f'{render_seconds:.0f}s render' if isinstance(render_seconds, (int, float)) else 'render time unknown'
    return f'{duration_text} · {dimensions} · {video.get("codec", "video")} · {size_mb:.1f} MB · {audio_text} · seed {record.get("seed", "?")} · {render_text}'


def save_take_review(value, key, take, rating, notes):
    """Persist a human review decision against the selected take."""
    if not value or not key or take is None:
        raise ValueError('Choose a take before saving its review.')
    rating = str(rating or 'Unrated').strip()
    if rating not in TAKE_RATINGS:
        raise ValueError('Choose a valid take rating.')
    path, ep = load(value)
    shot = next((item for item in ep.get('shots', []) if item.get('id') == key), None)
    if not shot:
        raise ValueError('That shot no longer exists. Refresh the studio.')
    if str(take) == 'current':
        record = shot
    else:
        history = shot.get('takes', [])
        index = int(take)
        if index < 0 or index >= len(history):
            raise ValueError('That take no longer exists. Refresh the studio.')
        record = history[index]
    record['review_rating'] = rating
    record['review_notes'] = str(notes or '').strip()
    core.save_episode(path, ep)
    return f'Saved take review: {rating}.'


def show_take(value, key, take):
    if not key or take is None:
        return None
    path, ep = load(value)
    s = next(s for s in ep['shots'] if s['id'] == key)
    filename = s['output_path'] if take == 'current' else s['takes'][int(take)]['output_path']
    return str(path / filename)


def capture_take_frame(value, key, take, character, frame_choice='First frame'):
    """Save a still from a rendered take into the primary cast reference board."""
    if not value or not key or take is None:
        raise ValueError('Choose a rendered take before capturing a frame.')
    path, ep = load(value)
    shot = next((item for item in ep.get('shots', []) if item.get('id') == key), None)
    if not shot:
        raise ValueError('That shot no longer exists. Refresh the studio.')
    character_ids = _character_ids(character) or _character_ids(shot.get('character_ids'))
    if not character_ids:
        raise ValueError('Select a cast member on the shot before saving a frame to the cast library.')
    character_id = character_ids[0]
    cast = ep.get('characters', {}).get(character_id)
    if not cast:
        raise ValueError('The selected cast member is missing from the character library.')
    if str(take) == 'current':
        record = shot
        take_label = 'current'
    else:
        try:
            index = int(take)
        except (TypeError, ValueError) as exc:
            raise ValueError('That take selection is invalid. Refresh the studio.') from exc
        history = shot.get('takes', [])
        if index < 0 or index >= len(history):
            raise ValueError('That take no longer exists. Refresh the studio.')
        record = history[index]
        take_label = f'previous-{index + 1}'
    source = Path(record.get('output_path', ''))
    if not source.is_absolute():
        source = path / source
    if not source.is_file():
        raise ValueError('The selected take video is missing. Restore it before capturing a frame.')
    frame = 'last' if str(frame_choice).strip().lower().startswith('last') else 'first'
    references_dir = path / 'references'
    references_dir.mkdir(parents=True, exist_ok=True)
    character_slug = core.slugify(cast.get('name', character_id)) or character_id
    target = references_dir / f'{character_slug}-{key}-{take_label}-{frame}-{uuid.uuid4().hex[:8]}.jpg'
    log_dir = path / 'edit' / 'asset-capture'
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / f'{target.stem}.log'
    seek = ['-sseof', '-0.15'] if frame == 'last' else ['-ss', '0.15']
    result = core.ffmpeg_run([
        '-y', *seek, '-i', str(source), '-frames:v', '1', '-q:v', '2', str(target)
    ], log_path)
    if result.returncode != 0 or not target.is_file():
        raise RuntimeError(f'Could not capture a {frame} frame from the selected take. Inspect {log_path}.')
    saved_path = str(target.resolve())
    references = list(cast.get('reference_images') or [])
    if saved_path not in references:
        references.append(saved_path)
    if not cast.get('reference_image'):
        cast['reference_image'] = saved_path
        references.insert(0, saved_path)
    cast['reference_images'] = list(dict.fromkeys(references))
    sources = list(cast.get('reference_sources') or [])
    sources.append({
        'path': saved_path,
        'origin': 'take_frame',
        'shot_id': key,
        'take': str(take),
        'frame': frame,
        'created_at': core.now_iso(),
    })
    cast['reference_sources'] = sources
    core.save_episode(path, ep)
    return f"Saved the {frame} frame from {key} to {cast.get('name', character_id)}'s reference board.", cast['reference_images']


def use_take(value, key, take):
    path, ep = load(value)
    if not key or take is None:
        raise ValueError('Choose a take to use in the cut.')
    shot = next(s for s in ep['shots'] if s['id'] == key)
    if take == 'current':
        return 'The current take is already selected for the episode.'
    snapshot = copy.deepcopy(shot['takes'][int(take)])
    if not (path / snapshot['output_path']).is_file():
        raise ValueError('The take file is missing. Restore it before selecting this take.')
    if not all(k in snapshot for k in ('frames', 'duration_seconds', 'prompt', 'seed')):
        raise ValueError('This older take lacks complete settings and can only be previewed.')
    history = shot.setdefault('takes', [])
    history.append(copy.deepcopy({k:v for k,v in shot.items() if k != 'takes'})) if shot.get('output_path') else None
    identity = (shot['id'], shot['order'])
    # Restore audio text and timing together with the selected video so exports agree.
    snapshot.pop('takes', None)
    shot.clear()
    shot.update(snapshot, id=identity[0], order=identity[1], takes=history, status='rendered')
    core.save_episode(path, ep)
    return 'Take selected for the episode. Its dialogue, duration and saved direction were restored.'


def recover_interrupted(value):
    """Repair shots left rendering after a closed or crashed local session."""
    if not value:
        raise ValueError('Choose an episode first.')
    message = core.recover_interrupted_renders(value)
    return message, queue_rows(value)


def format_generation_error(error):
    """Turn renderer failures into a concrete repair step for the UI."""
    detail = str(error or 'Unknown generation error').strip()
    lowered = detail.casefold()
    if any(token in lowered for token in ('out of memory', 'cuda out of memory', 'cublas_status_alloc_failed', 'cuda error')):
        return (
            'Generation stopped because the GPU ran out of memory. '
            'Retry one shot at a time with 512×288, memory profile 4, and eight steps; '
            f'completed takes are safe. Details: {detail}'
        )
    if 'ffprobe' in lowered or 'no video stream' in lowered:
        return f'Generation produced media that could not be verified. Check the Wan2GP log and retry the shot. Details: {detail}'
    if 'lm studio' in lowered or '127.0.0.1:1234' in lowered:
        return f'The local writing or review model is unavailable. Start LM Studio and load the saved model, then retry. Details: {detail}'
    if 'comfyui' in lowered or '8188' in lowered:
        return f'The local image provider is unavailable. Start ComfyUI and run the provider check before retrying. Details: {detail}'
    if 'disk' in lowered or 'no space' in lowered:
        return f'Generation needs more free disk space. Clear or move completed exports, then retry. Details: {detail}'
    return f'Generation did not finish. Review the saved job log and retry this shot. Details: {detail}'


def generate_live(value, key):
    if not LOCK.acquire(blocking=False):
        raise gr.Error('Another operation is running.')
    done = threading.Event()
    result = []
    errors = []
    def worker():
        try:
            result.append(generate(value, key))
        except Exception as exc:
            errors.append(exc)
        finally:
            done.set()
    started = time.monotonic()
    thread = threading.Thread(target=worker, daemon=True)
    thread.start()
    try:
        yield gr.skip(), 'Starting local generation. Loading the model can take a while.'
        while not done.wait(2):
            seconds = int(time.monotonic()-started)
            yield gr.skip(), f'Generating video and voice · {seconds//60}m {seconds%60:02d}s elapsed. Model loading and rendering are still running.'
        if errors:
            yield gr.skip(), format_generation_error(errors[0])
        else:
            yield result[0]
    finally:
        # Keep the write lock until the renderer exits, including on client disconnect.
        if done.is_set():
            LOCK.release()
        else:
            def release_when_done():
                done.wait()
                LOCK.release()
            threading.Thread(target=release_when_done, daemon=True).start()


def _prepare_shot_variant(value, key, seed, run_id, index):
    """Move the current take into history and prepare one deterministic variant."""
    path, episode = load(value)
    shot = next((item for item in episode.get('shots', []) if item.get('id') == key), None)
    if not shot:
        raise ValueError('That shot no longer exists. Refresh the studio.')
    if shot.get('output_path'):
        snapshot = copy.deepcopy({item_key: item_value for item_key, item_value in shot.items() if item_key != 'takes'})
        shot.setdefault('takes', []).append(snapshot)
    shot.update(
        status='draft',
        output_path='',
        preset_path='',
        seed=int(seed),
        variant_batch_id=str(run_id or ''),
        variant_index=int(index),
        review_rating='Unrated',
        review_notes='',
        stale_reason='',
        stale_take_saved_at='',
    )
    shot.pop('media', None)
    shot.pop('render_seconds', None)
    shot.pop('rendered_at', None)
    shot.pop('rendered_signature', None)
    shot.pop('render_started_at', None)
    core.build_preset(path, episode, shot)
    core.save_episode(path, episode)
    return path, shot


def generate_variants_live(value, key, count=2):
    """Render several deterministic takes for one shot while preserving history."""
    if not value:
        raise ValueError('Choose an episode first.')
    if not key:
        raise ValueError('Select a saved shot first.')
    try:
        count = int(count)
    except (TypeError, ValueError) as exc:
        raise ValueError('Choose 2, 3, or 4 take variants.') from exc
    if count not in VARIANT_COUNTS:
        raise ValueError('Choose 2, 3, or 4 take variants.')
    if not LOCK.acquire(blocking=False):
        raise gr.Error('Another operation is running.')
    run_id = None
    completed_ids = []
    failed_ids = []

    def finish_run(run_status, *, error=None, stop_requested=None):
        if not run_id:
            return
        try:
            core.update_batch_run(
                value,
                run_id,
                status=run_status,
                completed_shots=completed_ids,
                failed_shots=failed_ids,
                stop_requested=stop_requested,
                error=error,
                finished=True,
            )
        except Exception:
            pass

    try:
        path, episode = load(value)
        shot = next((item for item in episode.get('shots', []) if item.get('id') == key), None)
        if not shot:
            raise ValueError('That shot no longer exists. Refresh the studio.')
        try:
            base_seed = int(shot.get('seed', 42025) or 42025)
        except (TypeError, ValueError):
            base_seed = 42025
        base_seed = max(0, base_seed)
        variant_ids = [f'{key}::variant-{index}' for index in range(1, count + 1)]
        _, run_id = core.begin_batch_run(
            value,
            variant_ids,
            f'{count} take variants · {key}',
            kind='shot_variants',
            settings={'shot_id': str(key), 'count': count, 'base_seed': base_seed},
        )
        BATCH_CANCEL.clear()
        BATCH_PAUSE.clear()
        started = time.monotonic()
        last_video = None
        yield gr.skip(), f'Take variant pass queued · {count} variants for {key}.'
        for index in range(1, count + 1):
            variant_id = variant_ids[index - 1]
            while BATCH_PAUSE.is_set() and not BATCH_CANCEL.is_set():
                yield gr.skip(), f'Take variant pass paused · {len(completed_ids)}/{count} complete · click Resume to continue.'
                time.sleep(2)
            if BATCH_CANCEL.is_set():
                finish_run('stopped', stop_requested=True)
                yield last_video or gr.skip(), f'Take variant pass stopped · {len(completed_ids)}/{count} complete. Existing takes remain available.'
                return
            seed = (base_seed + index) % 2_147_483_647
            try:
                _prepare_shot_variant(value, key, seed, run_id, index)
            except Exception as exc:
                failed_ids.append(variant_id)
                finish_run('failed', error=str(exc))
                yield last_video or gr.skip(), f'Take variant pass stopped before variant {index}: {exc}'
                return
            done = threading.Event()
            result = []
            errors = []

            def worker():
                try:
                    result.append(generate(value, key))
                except Exception as exc:
                    errors.append(exc)
                finally:
                    done.set()

            thread = threading.Thread(target=worker, daemon=True)
            thread.start()
            while not done.wait(2):
                elapsed = int(time.monotonic() - started)
                if BATCH_CANCEL.is_set():
                    yield gr.skip(), f'Stop requested · finishing variant {index}/{count} · {elapsed//60}m {elapsed%60:02d}s elapsed.'
                elif BATCH_PAUSE.is_set():
                    yield gr.skip(), f'Pause requested · finishing variant {index}/{count} · {elapsed//60}m {elapsed%60:02d}s elapsed.'
                else:
                    yield gr.skip(), f'Generating take variant {index}/{count} · seed {seed} · {elapsed//60}m {elapsed%60:02d}s elapsed.'
            if errors:
                failed_ids.append(variant_id)
                failure = format_generation_error(errors[0])
                finish_run('failed', error=str(errors[0]))
                yield last_video or gr.skip(), f'Take variant pass stopped at variant {index}: {failure}'
                return
            completed_ids.append(variant_id)
            if result:
                last_video = result[0][0]
            core.update_batch_run(value, run_id, completed_shots=completed_ids, failed_shots=failed_ids, current_shot='')
            if BATCH_CANCEL.is_set():
                finish_run('stopped', stop_requested=True)
                yield last_video or gr.skip(), f'Take variant pass stopped after {index}/{count}. Existing takes remain available.'
                return
            yield last_video or gr.skip(), f'Completed take variant {index}/{count} · seed {seed}.'
        elapsed = int(time.monotonic() - started)
        finish_run('completed')
        yield last_video or gr.skip(), f'Take variant pass complete · {count} takes rendered in {elapsed//60}m {elapsed%60:02d}s. Review the take board and choose the best one.'
    finally:
        BATCH_CANCEL.clear()
        BATCH_PAUSE.clear()
        LOCK.release()


def generate_next_live(value):
    if not value:
        raise ValueError('Choose an episode first.')
    _, ep = load(value)
    queued = next((shot for shot in sorted(ep.get('shots', []), key=lambda item: item.get('order', 0))
                   if shot.get('status') in {'draft', 'ready', 'error'}), None)
    if not queued:
        raise ValueError('Every shot in this episode already has a completed take.')
    yield from generate_live(value, queued['id'])


def generate_all_live(value, scope='All unfinished shots', scene_filter=ALL_SCENES):
    """Render every unfinished shot in cut order as one supervised batch.

    The lock is held for the entire batch so a second browser action cannot edit
    episode JSON between shots. Each shot still runs in its own worker, allowing
    the UI to report elapsed time while the local renderer is busy.
    """
    if not value:
        raise ValueError('Choose an episode first.')
    if not LOCK.acquire(blocking=False):
        raise gr.Error('Another operation is running.')
    run_id = None
    completed_ids = []
    failed_ids = []

    def finish_run(run_status, *, error=None, stop_requested=None):
        if not run_id:
            return
        try:
            core.update_batch_run(
                value,
                run_id,
                status=run_status,
                completed_shots=completed_ids,
                failed_shots=failed_ids,
                stop_requested=stop_requested,
                error=error,
                finished=True,
            )
        except Exception:
            # The render result is still useful if a disk write fails while
            # recording history; recovery can repair the shot state later.
            pass

    try:
        # Hold the write lock while checking and loading the queue so another
        # browser tab cannot edit a shot between preflight and its render.
        scope = scope if scope in BATCH_SCOPES else BATCH_SCOPES[0]
        scene_filter = _batch_scene(scene_filter)
        scope_label = batch_scope_label(scope, scene_filter)
        _, preflight_status = queue_preflight(value, scope, scene_filter)
        if preflight_status.startswith('Queue preflight blocked'):
            raise ValueError(preflight_status)
        _, ep = load(value)
        queued = _batch_shots(ep, scope, scene_filter)
        if not queued:
            raise ValueError(f'No shots match the {scope_label.lower()} batch scope.')
        _, run_id = core.begin_batch_run(value, [shot['id'] for shot in queued], scope_label)
        BATCH_CANCEL.clear()
        BATCH_PAUSE.clear()
        started = time.monotonic()
        last_video = gr.skip()
        total = len(queued)
        yield gr.skip(), f'Batch render queued · {total} shot(s) in {scope_label.lower()} in cut order.'
        for index, shot in enumerate(queued, start=1):
            while BATCH_PAUSE.is_set() and not BATCH_CANCEL.is_set():
                yield last_video, f'Batch paused · {len(completed_ids)}/{total} shots complete · click Resume to continue.'
                time.sleep(2)
            if BATCH_CANCEL.is_set():
                finish_run('stopped', stop_requested=True)
                yield last_video, f'Batch stopped by user · {index - 1}/{total} shots completed. The remaining queue is ready to resume.'
                return
            done = threading.Event()
            result = []
            errors = []

            def worker(shot_id=shot['id']):
                try:
                    result.append(generate(value, shot_id))
                except Exception as exc:
                    errors.append(exc)
                finally:
                    done.set()

            thread = threading.Thread(target=worker, daemon=True)
            thread.start()
            while not done.wait(2):
                elapsed = int(time.monotonic() - started)
                if BATCH_CANCEL.is_set():
                    yield gr.skip(), (f'Stop requested · finishing shot {index}/{total} · {shot["id"]} · '
                                      f'{elapsed//60}m {elapsed%60:02d}s elapsed.')
                elif BATCH_PAUSE.is_set():
                    yield gr.skip(), (f'Pause requested · finishing shot {index}/{total} · {shot["id"]} · '
                                      f'{elapsed//60}m {elapsed%60:02d}s elapsed.')
                else:
                    yield gr.skip(), (f'Generating shot {index}/{total} · {shot["id"]} · '
                                      f'{elapsed//60}m {elapsed%60:02d}s elapsed.')
            if errors:
                failed_ids.append(shot['id'])
                failure = format_generation_error(errors[0])
                finish_run('failed', error=failure)
                yield gr.skip(), f'Batch stopped at shot {index}/{total}: {failure}'
                return
            last_video, detail = result[0]
            completed_ids.append(shot['id'])
            try:
                core.update_batch_run(value, run_id, completed_shots=completed_ids, failed_shots=failed_ids)
            except Exception:
                pass
            if BATCH_CANCEL.is_set():
                finish_run('stopped', stop_requested=True)
                yield last_video, f'Batch stopped by user after shot {index}/{total} · {shot["id"]}. The remaining queue is ready to resume.'
                return
            yield last_video, f'Completed shot {index}/{total} · {shot["id"]}. {detail}'
        elapsed = int(time.monotonic() - started)
        finish_run('completed')
        yield last_video, f'Batch complete · {total} shots rendered in {elapsed//60}m {elapsed%60:02d}s.'
    finally:
        BATCH_CANCEL.clear()
        BATCH_PAUSE.clear()
        LOCK.release()


def request_batch_cancel():
    """Ask the supervised batch to stop after its active shot finishes."""
    BATCH_CANCEL.set()
    return 'Stop requested. The active shot will finish, then the remaining queue will stay ready to resume.'


def request_batch_pause():
    """Pause a supervised pass at the next shot boundary."""
    BATCH_PAUSE.set()
    return 'Pause requested. The active shot or dialogue line will finish, then the pass will wait at the next boundary.'


def request_batch_resume():
    """Resume a pass paused between shots or dialogue lines."""
    BATCH_PAUSE.clear()
    return 'Resume requested. The supervised pass will continue at the next boundary.'


def export_preflight(value):
    """Validate the included cut before invoking FFmpeg delivery export."""
    if not value:
        return [], 'Choose an episode before running export preflight.'
    path, ep = load(value)
    included = sorted(
        [shot for shot in ep.get('shots', []) if shot.get('include_in_cut', True)],
        key=lambda item: (item.get('order', 0), item.get('id', '')),
    )
    if not included:
        return [['Episode cut', '—', 'Blocked', 'Include at least one shot in the episode cut.']], 'Export preflight blocked · the cut is empty.'

    rows = []
    blocked = 0
    warnings = 0
    free_gb = shutil.disk_usage(path).free / (1024 ** 3)
    disk_result = 'Ready' if free_gb >= 5 else 'Blocked'
    if disk_result == 'Blocked':
        blocked += 1
    rows.append(['Export workspace', '—', disk_result, f'{free_gb:.1f} GB free; at least 5 GB is recommended for delivery files'])

    audio_config = ep.get('audio', {}) if isinstance(ep.get('audio', {}), dict) else {}
    bed_value = str(audio_config.get('bed_path', '') or '').strip()
    if bed_value:
        bed_path = _episode_asset_path(path, bed_value)
        if bed_path.is_file():
            try:
                gain = float(audio_config.get('bed_gain_db', -18.0))
            except (TypeError, ValueError):
                gain = -18.0
            rows.append(['Audio bed', '—', 'Ready', f'{bed_path.name} · {gain:g} dB · loops to episode duration'])
        else:
            blocked += 1
            rows.append(['Audio bed', '—', 'Blocked', f'Saved audio bed is missing: {bed_path}'])

    for shot in included:
        blockers = []
        notes = []
        if shot.get('status') != 'rendered':
            blockers.append('shot is not rendered')
        output = Path(str(shot.get('output_path', '') or ''))
        if not output.is_absolute():
            output = path / output
        if not output.is_file():
            blockers.append('video file is missing')

        media = shot.get('media', {}) if isinstance(shot.get('media', {}), dict) else {}
        probe_status = str(media.get('probe_status', '') or '').lower()
        if probe_status in {'error', 'failed', 'invalid'}:
            blockers.append('media inspection failed')
        if media and not media.get('video'):
            blockers.append('no video stream was inspected')
        external_audio_value = str(shot.get('audio_path', '') or '').strip()
        external_audio = Path(external_audio_value) if external_audio_value else None
        if external_audio is not None:
            if not external_audio.is_absolute():
                external_audio = path / external_audio
            if not external_audio.is_file():
                blockers.append('selected external voice track is missing')
        effect_record = shot.get('sound_effect', {})
        if isinstance(effect_record, str):
            effect_record = {'path': effect_record}
        effect_value = str(effect_record.get('path', '') or '').strip() if isinstance(effect_record, dict) else ''
        effect_path = _episode_asset_path(path, effect_value) if effect_value else None
        if effect_path is not None and not effect_path.is_file():
            blockers.append('selected sound effect is missing')
        elif effect_path is not None:
            try:
                effect_gain = max(-60.0, min(6.0, float(effect_record.get('gain_db', -12.0))))
            except (TypeError, ValueError):
                effect_gain = -12.0
            notes.append(f'sound effect {effect_path.name} at {effect_gain:g} dB')
        if shot.get('dialogue', '').strip():
            if media and media.get('has_audio') is False and not (external_audio and external_audio.is_file()):
                blockers.append('dialogue has no audio stream')
            elif not media:
                notes.append('audio was not inspected on this older take')
        if not media:
            warnings += 1
            notes.append('media facts were not recorded')
        if media and media.get('has_audio') is False and not shot.get('dialogue', '').strip():
            notes.append('ambient shot has no audio stream')

        if blockers:
            blocked += 1
            result = 'Blocked'
            details = 'Fix ' + ', '.join(blockers)
        else:
            result = 'Ready'
            details = '; '.join(notes) if notes else 'Rendered video is present and ready for delivery.'
        rows.append([str(shot.get('id', 'shot')), shot.get('status', 'draft'), result, details])

    if blocked:
        return rows, f'Export preflight blocked · {blocked} item(s) need attention.'
    if warnings:
        return rows, f'Export preflight passed with warnings · {warnings} included shot(s) lack inspected media facts.'
    return rows, f'Export preflight passed · {len(included)} included shot(s) are ready for delivery.'


def export(value, export_profile='YouTube landscape · 1080p', subtitle_mode=core.EXPORT_SUBTITLE_MODES[0]):
    _, preflight_status = export_preflight(value)
    if preflight_status.startswith('Export preflight blocked'):
        raise ValueError(f'{preflight_status} Render every shot included in the cut must have a valid video file.')
    path, ep = load(value)
    included = [shot for shot in ep.get('shots', []) if shot.get('include_in_cut', True)]
    if not included or any(s['status'] != 'rendered' for s in included):
        raise ValueError('Render every shot included in the episode cut before assembling this episode.')
    if subtitle_mode in (core.EXPORT_SUBTITLE_MODES[0], 'Burn in subtitles'):
        core.write_srt(path)
    video, exports = core.assemble_episode(path, export_profile, subtitle_mode)
    # A finished delivery is self-contained. Keep the existing helper
    # implementations as the owners of their archive formats, but run them as
    # part of the one visible export action so the user does not have to know
    # which handoff files need a second click.
    export_project_bundle(value)
    export_delivery_package(value)
    size = exports.get('output_size', 'source')
    return str(video), str(video), f'Episode exported as {export_profile} ({size}) with {subtitle_mode.lower()}. Backup and delivery package are ready.'


def export_delivery_card_html(value):
    """Render the single delivery decision shown on the default Export view."""
    value = value or startup_episode_key()
    if not value:
        return '<section class="story-package-card is-empty"><div><span>DELIVERY</span><h3>Create an episode first</h3><p>Your approved cut, subtitle choice, and YouTube preset will appear here.</p></div></section>'
    path, episode = load(value)
    rows, preflight_status = export_preflight(value)
    blockers = [row for row in rows if len(row) >= 4 and str(row[2]) == 'Blocked']
    _, cut_approved = _cut_approval(episode)
    exports = episode.get('exports', {}) if isinstance(episode.get('exports', {}), dict) else {}
    final_value = str(exports.get('final_video', '') or '').strip()
    final_path = path / final_value if final_value and not Path(final_value).is_absolute() else Path(final_value)
    profile = str(exports.get('profile', 'YouTube landscape · 1080p') or 'YouTube landscape · 1080p')
    subtitles = str(exports.get('subtitle_mode', core.EXPORT_SUBTITLE_MODES[0]) or core.EXPORT_SUBTITLE_MODES[0])
    if blockers:
        details = ''.join(f'<li>{html.escape(str(row[0]))}: {html.escape(str(row[3]))}</li>' for row in blockers[:3])
        return (
            '<section class="story-package-card is-empty"><div><span>DELIVERY · BLOCKED</span>'
            f'<h3>Fix {len(blockers)} item(s) before export</h3><p>{html.escape(preflight_status)}</p>'
            f'<ul>{details}</ul></div></section>'
        )
    if not cut_approved:
        return (
            '<section class="story-package-card is-review"><div><span>DELIVERY · REVIEW GATE</span>'
            '<h3>Approve the cut before delivery</h3>'
            f'<p>{html.escape(profile)} · {html.escape(subtitles)} · Preflight is ready. Open Review and approve the current cut.</p>'
            '</div></section>'
        )
    if final_value and final_path.is_file():
        return (
            '<section class="story-package-card is-approved"><div><span>DELIVERY READY</span>'
            '<h3>The latest YouTube package is saved</h3>'
            f'<p>{html.escape(profile)} · {html.escape(subtitles)} · {html.escape(final_path.name)}</p>'
            '</div></section>'
        )
    return (
        '<section class="story-package-card is-review"><div><span>DELIVERY · READY</span>'
        '<h3>Export the approved episode</h3>'
        f'<p>{html.escape(profile)} · {html.escape(subtitles)} · Preflight passed. Select Export episode to create the video, subtitles, backup, and handoff package.</p>'
        '</div></section>'
    )


def delivery_manifest_state(value):
    """Expose the latest handoff manifest for the active episode."""
    if not value:
        return None, 'No delivery manifest yet. Export an episode to create one.'
    path, _ = load(value)
    manifest = path / 'exports' / 'delivery-manifest.json'
    if not manifest.is_file():
        return None, 'No delivery manifest yet. Export an episode to create one.'
    size_kb = manifest.stat().st_size / 1024
    return str(manifest), f'Delivery manifest ready · {size_kb:.1f} KB · includes shot timing, prompts, seeds, media facts, and hashes.'


def production_pipeline_live(
    value,
    scope='Included cut only',
    generate_dialogue=True,
    export_profile='YouTube landscape · 1080p',
    subtitle_mode=core.EXPORT_SUBTITLE_MODES[0],
    scene_filter=ALL_SCENES,
    generate_storyboards=False,
    storyboard_scope='Missing storyboard stills',
    storyboard_endpoint='http://127.0.0.1:8188',
    storyboard_checkpoint='sd_xl_base_1.0.safetensors',
    storyboard_identity_mode='SDXL baseline',
    generate_visual_review=False,
    visual_review_scope='Missing AI reviews',
    visual_review_endpoint='http://127.0.0.1:1234',
    visual_review_model='',
    visual_review_focus='Continuity and performance',
):
    """Run the supervised episode stages in order and persist each stage.

    The optional storyboard pass uses the same scene filter as the video queue.
    The existing storyboard, dialogue, and render generators remain the owners
    of their provider locks and per-shot records. This coordinator only
    sequences them, records a parent production run, and stops between stages
    when requested.
    """
    if not value:
        raise ValueError('Choose an episode first.')
    scope = scope if scope in BATCH_SCOPES else 'Included cut only'
    scene_filter = _batch_scene(scene_filter)
    scope_label = batch_scope_label(scope, scene_filter)
    project, episode = load(value)
    queued = _batch_shots(episode, scope, scene_filter)
    if queued:
        _, queue_status = queue_preflight(value, scope, scene_filter)
        if queue_status.startswith('Queue preflight blocked'):
            raise ValueError(queue_status)
    storyboard_scope = storyboard_scope if storyboard_scope in STORYBOARD_SCOPES else STORYBOARD_SCOPES[0]
    visual_review_scope = visual_review_scope if visual_review_scope in VISUAL_REVIEW_SCOPES else VISUAL_REVIEW_SCOPES[0]
    visual_review_focus = visual_review_focus if visual_review_focus in VISUAL_REVIEW_FOCUSES else VISUAL_REVIEW_FOCUSES[0]
    storyboard_candidates = _storyboard_shots(project, episode, storyboard_scope, scene_filter) if bool(generate_storyboards) else []
    if generate_storyboards and storyboard_candidates:
        _, storyboard_status = storyboard_preflight(
            value,
            storyboard_scope,
            storyboard_endpoint,
            storyboard_checkpoint,
            storyboard_identity_mode,
            scene_filter,
        )
        if storyboard_status.startswith('Storyboard preflight blocked'):
            raise ValueError(storyboard_status)
    dialogue_scope = 'Included cut dialogue only' if scope == 'Included cut only' else 'All dialogue shots'
    dialogue_candidates = _dialogue_audio_shots(project, episode, dialogue_scope, scene_filter) if bool(generate_dialogue) else []
    if dialogue_candidates:
        _, dialogue_status = dialogue_audio_preflight(value, dialogue_scope, scene_filter)
        if dialogue_status.startswith('Dialogue audio preflight blocked'):
            raise ValueError(dialogue_status)
    shot_ids = [str(shot.get('id', '')) for shot in queued]
    pipeline_settings = {
        'scope': scope,
        'generate_dialogue': bool(generate_dialogue),
        'export_profile': str(export_profile or ''),
        'subtitle_mode': str(subtitle_mode or ''),
        'scene_filter': scene_filter,
        'generate_storyboards': bool(generate_storyboards),
        'storyboard_scope': storyboard_scope,
        'storyboard_endpoint': str(storyboard_endpoint or ''),
        'storyboard_checkpoint': str(storyboard_checkpoint or ''),
        'storyboard_identity_mode': str(storyboard_identity_mode or ''),
        'generate_visual_review': bool(generate_visual_review),
        'visual_review_scope': visual_review_scope,
        'visual_review_endpoint': str(visual_review_endpoint or '').strip().rstrip('/'),
        'visual_review_model': str(visual_review_model or '').strip(),
        'visual_review_focus': visual_review_focus,
    }
    _, run_id = core.begin_batch_run(
        value,
        shot_ids,
        f'Production pipeline · {scope_label}',
        kind='production_pipeline',
        settings=pipeline_settings,
    )
    _mark_parent_run_live(value, run_id)
    stage_results = {}

    def update(stage, *, status='running', message='', error=None, stop_requested=None):
        stage_results[stage] = {
            'status': status,
            'message': str(message or ''),
            'updated_at': core.now_iso(),
        }
        core.update_batch_run(
            value,
            run_id,
            stage=stage,
            stage_results=stage_results,
            error=error,
            stop_requested=stop_requested,
            current_shot='',
        )

    def finish(status, *, message='', error=None, stop_requested=None):
        update('complete' if status == 'completed' else str(stage_results.keys() and list(stage_results.keys())[-1] or 'pipeline'), status=status, message=message, error=error, stop_requested=stop_requested)
        core.update_batch_run(
            value,
            run_id,
            status=status,
            completed_shots=shot_ids if status == 'completed' else None,
            stage_results=stage_results,
            current_shot='',
            finished=True,
        )

    def stopped(message):
        lowered = str(message or '').lower()
        return 'stopped' in lowered or 'stop requested' in lowered

    try:
        started = time.monotonic()
        yield 'Production pipeline started · preflight passed.', gr.skip(), gr.skip()
        if generate_storyboards:
            if storyboard_candidates:
                update('storyboard_generation', message=f'Generating {len(storyboard_candidates)} storyboard still(s).')
                last_message = ''
                storyboard_stream = generate_storyboards_live(
                    value,
                    storyboard_scope,
                    storyboard_endpoint,
                    storyboard_checkpoint,
                    storyboard_identity_mode,
                    scene_filter,
                )
                for _, stage_message in storyboard_stream:
                    last_message = str(stage_message or '')
                    yield f'Pipeline · {last_message}', gr.skip(), gr.skip()
                if stopped(last_message):
                    finish('stopped', message=last_message, stop_requested=True)
                    return
                update('storyboard_generation', status='completed', message=last_message)
            else:
                update('storyboard_generation', status='skipped', message=f'No shots matched {storyboard_scope.lower()} in the selected scene.')
        if dialogue_candidates:
            update('dialogue_audio', message=f'Generating {len(dialogue_candidates)} dialogue track(s).')
            last_message = ''
            dialogue_stream = (generate_all_dialogue_audio_live(value, dialogue_scope, scene_filter)
                               if scene_filter != ALL_SCENES
                               else generate_all_dialogue_audio_live(value, dialogue_scope))
            for _, stage_message in dialogue_stream:
                last_message = str(stage_message or '')
                yield f'Pipeline · {last_message}', gr.skip(), gr.skip()
            if stopped(last_message):
                finish('stopped', message=last_message, stop_requested=True)
                return
            update('dialogue_audio', status='completed', message=last_message)
        else:
            update('dialogue_audio', status='skipped', message='No dialogue shots required a saved line track.')

        while BATCH_PAUSE.is_set() and not BATCH_CANCEL.is_set():
            yield 'Production pipeline paused before video rendering · click Resume to continue.', gr.skip(), gr.skip()
            time.sleep(2)
        if BATCH_CANCEL.is_set():
            finish('stopped', message='Pipeline stopped before video rendering.', stop_requested=True)
            yield 'Production pipeline stopped before video rendering. The queue is ready to resume.', gr.skip(), gr.skip()
            return

        if queued:
            update('video_render', message=f'Rendering {len(queued)} shot(s).')
            last_message = ''
            render_stream = (generate_all_live(value, scope, scene_filter)
                             if scene_filter != ALL_SCENES
                             else generate_all_live(value, scope))
            for _, stage_message in render_stream:
                last_message = str(stage_message or '')
                yield f'Pipeline · {last_message}', gr.skip(), gr.skip()
            if stopped(last_message):
                finish('stopped', message=last_message, stop_requested=True)
                return
            update('video_render', status='completed', message=last_message)
        else:
            update('video_render', status='skipped', message=f'No shots matched {scope.lower()}.')

        if generate_visual_review:
            review_candidates = _visual_review_candidates(value, visual_review_scope)
            if review_candidates:
                _, review_status = visual_review_preflight(
                    value, visual_review_scope, visual_review_endpoint, visual_review_model
                )
                if review_status.startswith('Visual review preflight blocked'):
                    finish('failed', message=review_status, error=review_status)
                    yield f'Production pipeline blocked at visual review: {review_status}', gr.skip(), gr.skip()
                    return
                update('visual_review', message=f'Reviewing {len(review_candidates)} rendered shot(s).')
                last_message = ''
                review_stream = generate_all_visual_reviews_live(
                    value,
                    visual_review_scope,
                    visual_review_endpoint,
                    visual_review_model,
                    visual_review_focus,
                )
                for _, stage_message in review_stream:
                    last_message = str(stage_message or '')
                    yield f'Pipeline · {last_message}', gr.skip(), gr.skip()
                if stopped(last_message):
                    finish('stopped', message=last_message, stop_requested=True)
                    return
                update('visual_review', status='completed', message=last_message)
            else:
                update('visual_review', status='skipped', message=f'No rendered shots match {visual_review_scope.lower()}.')

        while BATCH_PAUSE.is_set() and not BATCH_CANCEL.is_set():
            yield 'Production pipeline paused before export · click Resume to continue.', gr.skip(), gr.skip()
            time.sleep(2)
        if BATCH_CANCEL.is_set():
            finish('stopped', message='Pipeline stopped before export.', stop_requested=True)
            yield 'Production pipeline stopped before export. The queue is ready to resume.', gr.skip(), gr.skip()
            return

        _, export_status = export_preflight(value)
        if export_status.startswith('Export preflight blocked'):
            finish('failed', message=export_status, error=export_status)
            yield f'Production pipeline blocked at export: {export_status}', gr.skip(), gr.skip()
            return
        if not LOCK.acquire(blocking=False):
            finish('failed', message='Another studio operation started before export.', error='Another studio operation is running.')
            yield 'Production pipeline could not reserve the studio for export. Retry after the other operation finishes.', gr.skip(), gr.skip()
            return
        update('export', message='Assembling the episode with FFmpeg.')
        done = threading.Event()
        result = []
        errors = []

        def worker():
            try:
                result.append(export(value, export_profile, subtitle_mode))
            except Exception as exc:
                errors.append(exc)
            finally:
                done.set()

        try:
            threading.Thread(target=worker, daemon=True).start()
            while not done.wait(2):
                elapsed = int(time.monotonic() - started)
                yield f'Pipeline · assembling export · {elapsed//60}m {elapsed%60:02d}s elapsed.', gr.skip(), gr.skip()
            if errors:
                finish('failed', message=str(errors[0]), error=str(errors[0]))
                yield f'Production pipeline failed during export: {errors[0]}', gr.skip(), gr.skip()
                return
            video, download, export_message = result[0]
            update('export', status='completed', message=export_message)
            finish('completed', message=export_message)
            elapsed = int(time.monotonic() - started)
            yield f'Production pipeline complete · {elapsed//60}m {elapsed%60:02d}s. {export_message}', video, download
        finally:
            LOCK.release()
    except Exception as exc:
        try:
            finish('failed', message=str(exc), error=str(exc))
        except Exception:
            pass
        raise
    finally:
        _unmark_parent_run_live(value, run_id)


def guided_generate_episode(value, include_storyboards=False, include_visual_review=False):
    """Run the saved production defaults after the creative approvals."""
    ready, message, active = _guided_generation_readiness(value)
    if active:
        raise ValueError('Episode generation is already running. Follow progress in the job bar.')
    if not ready:
        raise ValueError(message)
    export_profile, subtitle_mode = load_export_settings(value)
    comfy_endpoint, comfy_checkpoint, comfy_identity_mode = load_comfyui_settings(value)
    visual_review_endpoint, visual_review_model = load_ai_settings(value)
    yield from production_pipeline_live(
        value,
        scope='Included cut only',
        generate_dialogue=True,
        export_profile=export_profile,
        subtitle_mode=subtitle_mode,
        scene_filter=ALL_SCENES,
        generate_storyboards=bool(include_storyboards),
        storyboard_scope='Missing storyboard stills',
        storyboard_endpoint=comfy_endpoint,
        storyboard_checkpoint=comfy_checkpoint,
        storyboard_identity_mode=comfy_identity_mode,
        generate_visual_review=bool(include_visual_review),
        visual_review_scope='Missing AI reviews',
        visual_review_endpoint=visual_review_endpoint,
        visual_review_model=visual_review_model,
        visual_review_focus='Continuity and performance',
    )


def build_ui():
    css = '''.gradio-container {max-width:1440px!important} #masthead {padding:20px 4px 8px}
    #masthead h1 {font-size:32px;letter-spacing:-1px;margin-bottom:2px} #masthead p {color:#9ca3af}
    .primary {font-weight:700!important} footer {display:none!important}
    .home-hero {padding:28px;border:1px solid #334155;border-radius:18px;background:linear-gradient(135deg,#111827,#172033);box-shadow:0 18px 50px rgba(2,6,23,.2)}
    .home-kicker {font-size:11px;font-weight:800;letter-spacing:.14em;color:#f59e0b;margin-bottom:8px}
    .home-hero h2 {font-size:30px;line-height:1.1;margin:0;color:#f8fafc}.home-next {font-size:18px;font-weight:750;color:#fbbf24;margin-top:14px}.home-hero p {color:#cbd5e1;margin:6px 0 18px}
    .home-meter,.job-meter {height:7px;border-radius:999px;background:#334155;overflow:hidden}.home-meter span,.job-meter span {height:100%;display:block;border-radius:999px;background:linear-gradient(90deg,#f59e0b,#fbbf24)}
    .home-percent {font-size:11px;color:#94a3b8;margin-top:7px}.home-stage-rail {display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:8px;margin:12px 0 20px}
    .home-stage {display:flex;gap:9px;align-items:center;border:1px solid #334155;border-radius:12px;background:#111827;padding:12px;color:#cbd5e1}.home-stage.is-ready {border-color:#166534;background:#10251a}.home-stage-mark {display:grid;place-items:center;width:23px;height:23px;border-radius:50%;background:#334155;font-weight:800}.home-stage.is-ready .home-stage-mark {background:#166534;color:#86efac}.home-stage strong,.home-stage small {display:block}.home-stage small {font-size:10px;color:#94a3b8;margin-top:2px}
    .studio-job-bar {display:flex;align-items:center;gap:12px;padding:12px 14px;border:1px solid #334155;border-radius:13px;background:#111827;margin:0 0 10px;color:#e2e8f0}.studio-job-bar .job-dot {width:9px;height:9px;border-radius:50%;background:#64748b;flex:0 0 auto}.studio-job-bar.is-working .job-dot {background:#f59e0b;box-shadow:0 0 0 5px rgba(245,158,11,.12)}.studio-job-bar.is-warning .job-dot {background:#fb7185}.job-copy {min-width:220px;flex:1}.job-copy strong,.job-copy small {display:block}.job-copy small {font-size:11px;color:#94a3b8;margin-top:2px}.studio-job-bar .job-meter {width:min(260px,28vw)}.job-state {font-size:11px;font-weight:800;color:#94a3b8;text-transform:uppercase;letter-spacing:.06em}
    .episode-card-grid {display:grid;grid-template-columns:repeat(auto-fit,minmax(235px,1fr));gap:10px}.episode-card {display:grid;gap:9px;padding:15px;border:1px solid #334155;border-radius:13px;background:#111827;color:#e2e8f0}.episode-card.is-active {border-color:#d97706;background:#1d1a14}.episode-card div {display:flex;align-items:center;gap:8px}.episode-card span,.episode-card b {font-size:10px;text-transform:uppercase;letter-spacing:.07em;color:#fbbf24}.episode-card strong {font-size:15px}.episode-card small,.episode-card time {font-size:11px;color:#94a3b8}.episode-card-empty {padding:20px;border:1px dashed #475569;border-radius:12px;color:#94a3b8}
    .story-package-card {padding:18px 20px;border:1px solid #334155;border-radius:14px;background:#111827;color:#e2e8f0;margin:8px 0}.story-package-card span {font-size:10px;font-weight:800;letter-spacing:.11em;color:#94a3b8}.story-package-card h3 {font-size:17px;margin:5px 0;color:#f8fafc}.story-package-card p {font-size:12px;color:#94a3b8;margin:0}.story-package-card.is-review {border-color:#a16207;background:#211b10}.story-package-card.is-review span {color:#fbbf24}.story-package-card.is-approved {border-color:#166534;background:#10251a}.story-package-card.is-approved span {color:#86efac}
    .story-package-preview {padding:18px 20px;border:1px solid #334155;border-radius:14px;background:#0f172a;color:#e2e8f0;margin:10px 0}.story-package-preview.is-empty {color:#94a3b8}.story-preview-heading {display:flex;align-items:flex-end;justify-content:space-between;gap:16px}.story-preview-heading span,.story-preview-block span {font-size:10px;font-weight:800;letter-spacing:.11em;color:#fbbf24}.story-preview-heading h3 {font-size:17px;margin:4px 0 0;color:#f8fafc}.story-preview-heading p {font-size:12px;color:#94a3b8;margin:0}.story-preview-grid {display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:10px;margin-top:14px}.story-preview-block {padding:12px;border:1px solid #29364b;border-radius:10px;background:#111827}.story-preview-block strong {display:block;font-size:14px;color:#e2e8f0;margin-top:3px}.story-preview-block ul {margin:8px 0 0;padding-left:17px;color:#cbd5e1;font-size:12px;line-height:1.45}.story-preview-block li+li {margin-top:4px}.story-preview-block li::marker {color:#64748b}
    @media(max-width:800px){.story-preview-grid{grid-template-columns:1fr}.story-preview-heading{display:block}.story-preview-heading p{margin-top:5px}}
    @media(max-width:800px){.home-stage-rail{grid-template-columns:1fr 1fr}.home-stage:last-child{grid-column:1/-1}.studio-job-bar .job-meter{display:none}}
     .cast-board {padding:18px 20px;border:1px solid #334155;border-radius:16px;background:#0f172a;color:#e2e8f0;margin:10px 0 16px}.cast-board-heading,.cast-board-subheading,.cast-card-title {display:flex;align-items:flex-start;justify-content:space-between;gap:14px}.cast-board-kicker,.cast-board-subheading span,.world-card-label,.cast-card-field>span {font-size:10px;font-weight:800;letter-spacing:.11em;color:#fbbf24}.cast-board h3 {font-size:20px;margin:4px 0;color:#f8fafc}.cast-board-heading p {font-size:12px;color:#94a3b8;margin:0}.cast-board-count {font-size:11px;color:#94a3b8;white-space:nowrap}.cast-card-grid,.world-card-grid,.look-field-grid {display:grid;grid-template-columns:repeat(auto-fit,minmax(250px,1fr));gap:10px;margin-top:14px}.cast-card {display:grid;grid-template-columns:92px 1fr;gap:12px;border:1px solid #29364b;border-radius:12px;background:#111827;padding:10px}.cast-card-media {min-height:92px}.cast-card-portrait {width:92px;height:112px;object-fit:cover;border-radius:9px;background:#0b1220}.cast-card-placeholder {display:grid;place-items:center;text-align:center;padding:8px;color:#64748b;font-size:11px;border:1px dashed #475569}.cast-card-body {min-width:0}.cast-card-title h4,.world-card h4,.cast-board-subheading h4 {font-size:14px;color:#f8fafc;margin:0}.cast-card-title span {font-size:10px;color:#64748b}.cast-card-badge {font-size:9px;text-transform:uppercase;letter-spacing:.06em;white-space:nowrap}.cast-card-badge.is-ready {color:#86efac}.cast-card-badge.is-missing {color:#fb7185}.cast-card-description {font-size:11px;line-height:1.4;color:#cbd5e1;margin:9px 0}.cast-card-field {border-top:1px solid #29364b;padding-top:7px;margin-top:7px}.cast-card-field p {font-size:11px;line-height:1.35;color:#cbd5e1;margin:4px 0 0}.cast-card-field small,.world-card small {font-size:10px;line-height:1.4;color:#94a3b8}.cast-board-subheading {border-top:1px solid #29364b;margin-top:18px;padding-top:14px}.cast-board-subheading h4 {margin-top:4px}.world-card,.look-field {border:1px solid #29364b;border-radius:10px;background:#111827;padding:12px}.world-card p,.look-field p {font-size:11px;line-height:1.4;color:#cbd5e1;margin:6px 0}.look-field-grid {grid-template-columns:repeat(4,minmax(0,1fr))}.cast-board-empty,.cast-board-empty-inline {color:#94a3b8}.cast-board-empty-inline {padding:14px;border:1px dashed #475569;border-radius:10px;font-size:12px}.cast-board-empty h3 {margin-top:5px}.cast-board-empty p {font-size:12px;margin:6px 0 0}@media(max-width:800px){.cast-board-heading,.cast-board-subheading,.cast-card-title{display:block}.cast-board-count{display:block;margin-top:8px}.cast-card{grid-template-columns:76px 1fr}.cast-card-portrait{width:76px;height:96px}.look-field-grid{grid-template-columns:1fr 1fr}}
     .review-issue-queue {padding:18px 20px;border:1px solid #a16207;border-radius:14px;background:#211b10;color:#e2e8f0;margin:8px 0}.review-issue-heading {display:flex;align-items:flex-start;justify-content:space-between;gap:12px}.review-issue-heading h3 {font-size:18px;margin:5px 0;color:#f8fafc}.review-issue-heading p {font-size:12px;color:#fbbf24;margin:0}.review-issue-count {font-size:10px;font-weight:800;letter-spacing:.11em;color:#fbbf24}.review-issue-queue ol {display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:8px;margin:14px 0 0;padding:0;list-style:none;counter-reset:issue}.review-issue-queue li {counter-increment:issue;border:1px solid #4b3a1f;border-radius:10px;background:#17130c;padding:11px}.review-issue-queue li>div {display:flex;align-items:center;gap:8px}.review-issue-queue li strong {color:#f8fafc}.review-issue-scene {font-size:10px;color:#94a3b8;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.review-issue-severity {margin-left:auto;font-size:9px;font-weight:800;letter-spacing:.08em;color:#fbbf24}.review-issue-queue li p {font-size:12px;color:#e2e8f0;margin:8px 0 4px}.review-issue-queue li small {font-size:11px;line-height:1.35;color:#94a3b8}@media(max-width:800px){.review-issue-heading{display:block}.review-issue-count{display:block;margin-top:8px}}
     '''
    theme = gr.themes.Soft(primary_hue='amber', neutral_hue='slate')
    with gr.Blocks(title='Drama Studio • Personal cinema', theme=theme, css=css) as app:
        active = gr.State(None)
        episode_choices = choices()
        startup_value = episode_choices[0][1] if episode_choices else None
        startup_episode = gr.State(startup_value)
        startup_dashboard, startup_rows, startup_next = dashboard(startup_value)
        startup_home_summary, startup_home_action, startup_home_stages = home_view(startup_value)
        startup_story_package = story_package_card_html(startup_value)
        startup_story_package_preview = story_package_preview_html(startup_value)
        startup_cast_style = cast_style_card_html(startup_value)
        startup_job_bar = shared_job_bar_html(startup_value)
        startup_workflow_image, startup_workflow_rows, startup_workflow_status = workflow_map(startup_value)
        startup_workflow_canvas = _workflow_canvas_html(startup_workflow_rows, startup_workflow_status)
        startup_library_rows, startup_library_status = episode_library(startup_value)
        startup_library_cards = episode_library_cards_html(startup_value)
        startup_runtime_rows, startup_runtime_status = runtime_diagnostics()
        startup_benchmark_rows, startup_benchmark_status = benchmark_snapshot(startup_value)
        startup_provider_benchmark_rows, startup_provider_benchmark_status = provider_benchmark_snapshot(startup_value)
        startup_orchestration_rows, startup_orchestration_status = orchestration_diagnostics(startup_value)
        startup_handoff_rows, startup_handoff_status = orchestration_handoff_rows(startup_value)
        startup_orchestration_jobs, startup_orchestration_job_status = orchestration_job_rows(startup_value)
        startup_orchestration_job_choices = orchestration_job_choices(startup_value)
        gr.Markdown('# DRAMA STUDIO\nYour local AI showrunner', elem_id='masthead')
        job_bar = gr.HTML(value=startup_job_bar, elem_id='studio-job-status')
        with gr.Row():
            project = gr.Dropdown(choices=episode_choices, value=episode_choices[0][1] if episode_choices else None, label='Current episode', scale=3)
            refresh = gr.Button('Refresh studio', scale=1, visible=False)
        status = gr.Textbox(label='Studio activity', interactive=False, value=episode_status(startup_value) if startup_value else 'Choose an episode or create one below.', visible=False)
        with gr.Accordion('Start a new episode', open=not bool(choices())):
            title = gr.Textbox(label='Title', placeholder='The letter')
            premise = gr.Textbox(label='Premise', placeholder='What changes everything for your characters?')
            with gr.Row():
                season_number = gr.Number(label='Season', value=1, minimum=1, maximum=50, precision=0)
                episode_number = gr.Number(label='Episode number', value=1, minimum=1, maximum=999, precision=0)
                target_runtime = gr.Number(label='Target runtime (minutes)', value=60, minimum=1, maximum=180, precision=1)
            template_episode = gr.Dropdown(
                choices=episode_choices,
                value=None,
                label='Start from template (optional)',
                info='Copies cast references, voice labels, render settings, and camera presets. Shots and screenplay stay new.',
            )
            create_button = gr.Button('Create episode')
            next_episode_button = gr.Button('Create next episode from selected', variant='secondary')
            with gr.Row():
                import_upload = gr.File(label='Import project backup (.zip)', file_types=['.zip'], type='filepath')
                import_button = gr.Button('Import backup')
        with gr.Tabs(selected='home') as main_tabs:
            with gr.Tab('Home', id='home'):
                gr.Markdown('## Make your next episode\nDrama Studio keeps the technical work in the background and brings you the next creative decision.')
                home_summary = gr.HTML(value=startup_home_summary)
                home_continue_button = gr.Button(startup_home_action, variant='primary')
                home_stage_rail = gr.HTML(value=startup_home_stages)
                gr.Markdown('### Your episodes')
                home_library_cards = gr.HTML(value=startup_library_cards)
                library_status = gr.Textbox(label='Series slate', value=startup_library_status, interactive=False, visible=False)
                refresh_library_button = gr.Button('Refresh series library', visible=False)
                library_table = gr.Dataframe(
                    value=startup_library_rows,
                    headers=['Episode', 'Title', 'Status', 'Rendered', 'In cut', 'Planned minutes', 'Template', 'Updated'],
                    interactive=False,
                    type='array',
                    label='Recent episodes',
                    visible=False,
                )
                # Existing callbacks continue to update these compatibility
                # components while Home transitions to its compact view model.
                dashboard_markdown = gr.Markdown(startup_dashboard, visible=False)
                dashboard_next = gr.Textbox(value=startup_next, interactive=False, visible=False)
                dashboard_table = gr.Dataframe(value=startup_rows, headers=['Area', 'Status', 'Details'], interactive=False, type='array', visible=False)
                refresh_dashboard_button = gr.Button('Refresh overview', visible=False)
            with gr.Tab('Create', id='create'):
                gr.Markdown('## Build the story package\nDescribe the episode once. The local writer will create the beats, screenplay, cast suggestions, visual direction, scenes, and shot plan. Nothing visual is generated until you approve the package.')
                with gr.Row():
                    plan_premise = gr.Textbox(label='What happens in this episode?', placeholder='Describe the central problem, characters, stakes, and ending you want. Leave empty to use the saved premise.', lines=4, scale=3)
                    plan_target = gr.Number(label='Target minutes', value=60, minimum=1, maximum=180, precision=1, scale=1)
                blueprint_button = gr.Button('Build episode plan', variant='primary')
                story_package_card = gr.HTML(value=startup_story_package)
                with gr.Row():
                    approve_story_button = gr.Button('Approve story package', variant='primary', scale=1)
                    story_approval_status = gr.Textbox(label='Next step', value='Build or review the story package, then approve it.', interactive=False, scale=3)
                story_package_preview = gr.HTML(value=startup_story_package_preview)
                generate_episode_button = gr.Button('Generate episode', variant='primary', visible=False)
                guided_generation_status = gr.Textbox(
                    label='Episode generation',
                    value='Approve cast & style to unlock episode generation.',
                    interactive=False,
                    visible=False,
                )
                with gr.Row():
                    guided_storyboard_toggle = gr.Checkbox(
                        label='Create storyboard stills',
                        value=False,
                        info='Optional local planning frames before rendering.',
                        visible=False,
                    )
                    guided_visual_review_toggle = gr.Checkbox(
                        label='Run AI quality review',
                        value=False,
                        info='Optional local visual checks after rendering.',
                        visible=False,
                    )
                advanced_tools_toggle = gr.Checkbox(label='Show all advanced tools', value=False, info='Open every technical Create inspector at once. For a smaller view, choose one Advanced focus below.')
                advanced_create_focus = gr.Dropdown(list(ADVANCED_CREATE_FOCUSES), value='None', label='Advanced focus', info='Open one stage-specific inspector without exposing the rest of Create.')
                advanced_tools_style = gr.HTML(value=advanced_create_focus_style(False, 'None'))
                gr.Markdown('### Story & screenplay\nPaste or write a screenplay below. Save it to parse scene headings and dialogue into reviewable scene cards, then create draft coverage from those cards. Video generation starts only when you run the supervised production action or generate a selected shot in Review.', elem_classes=['advanced-create-panel', 'advanced-create-story'])
                screenplay_text = gr.Textbox(label='Episode screenplay', placeholder='INT. APARTMENT KITCHEN - NIGHT\n\nMARA\nI never sent that letter.\n\nELI watches the envelope.', lines=14, elem_classes=['advanced-create-panel', 'advanced-create-story'])
                with gr.Row(elem_classes=['advanced-create-panel', 'advanced-create-story']):
                    save_screenplay_button = gr.Button('Save & parse screenplay', variant='primary')
                    ai_screenplay_button = gr.Button('Draft screenplay with local AI', visible=False)
                    ai_expand_screenplay_button = gr.Button('Expand plan into screenplay', visible=False)
                    draft_screenplay_queue_button = gr.Button('Create draft shots from screenplay', visible=False)
                    screenplay_status = gr.Textbox(label='Screenplay status', interactive=False, scale=2)
                screenplay_scene_table = gr.Dataframe(headers=['Order', 'Scene heading', 'Location', 'Characters', 'Dialogue'], interactive=False, type='array', label='Parsed scene cards', elem_classes=['advanced-create-panel', 'advanced-create-story'])
                with gr.Row(visible=False, elem_classes=['advanced-create-panel', 'advanced-create-coverage']):
                    coverage_scene = gr.Dropdown(choices=[], label='Scene for AI coverage', info='Choose a saved scene, then generate a tailored coverage package for it.', scale=3)
                    ai_coverage_button = gr.Button('Generate AI scene coverage', scale=1)
                with gr.Accordion('World continuity · visual bible', open=False, elem_classes=['advanced-create-panel', 'advanced-create-world']):
                    gr.Markdown('Keep the visual identity stable across short takes. These notes are saved with the episode and added to every shot preset; leave a field empty when it should remain flexible.')
                    with gr.Row():
                        bible_tone = gr.Textbox(label='Tone and genre', placeholder='Grounded family drama; intimate, restrained performances', lines=2, scale=1)
                        bible_palette = gr.Textbox(label='Palette and production design', placeholder='Warm amber practicals, faded teal shadows, lived-in interiors', lines=2, scale=1)
                    with gr.Row():
                        bible_camera = gr.Textbox(label='Camera language', placeholder='Patient locked frames, gentle push-ins at emotional turns, natural lenses', lines=2, scale=1)
                        bible_continuity = gr.Textbox(label='Continuity rules', placeholder='Mara keeps the green sweater; the envelope stays unopened until beat 8', lines=2, scale=1)
                    with gr.Row():
                        save_bible_button = gr.Button('Save visual bible', variant='primary')
                        bible_status = gr.Textbox(label='Visual bible status', interactive=False, scale=3)
                with gr.Accordion('World continuity · locations and props', open=False, elem_classes=['advanced-create-panel', 'advanced-create-world']):
                    gr.Markdown('Save reusable places and story objects once, then assign them to shots. Their descriptions and continuity notes are carried into LTX presets, storyboard stills, and the delivery manifest.')
                    with gr.Row():
                        continuity_kind = gr.Dropdown(list(CONTINUITY_KINDS), value='Location', label='Asset type', scale=1)
                        continuity_selected = gr.Dropdown(choices=[], label='Edit saved asset', info='Clear this to create a new location or prop.', scale=2)
                        continuity_refresh_button = gr.Button('Refresh library', scale=1, visible=False)
                    with gr.Row():
                        continuity_name = gr.Textbox(label='Name', placeholder='Mara’s apartment kitchen', scale=1)
                        continuity_description = gr.Textbox(label='Description', placeholder='Narrow galley kitchen, amber practicals, worn oak table.', lines=2, scale=2)
                    continuity_notes = gr.Textbox(label='Continuity notes', placeholder='The green mug stays on frame right; the envelope remains unopened.', lines=2)
                    continuity_upload = gr.File(label='Reference images', file_types=['.png', '.jpg', '.jpeg', '.webp'], type='filepath', file_count='multiple')
                    with gr.Row():
                        continuity_save_button = gr.Button('Save continuity asset', variant='primary')
                        continuity_status = gr.Textbox(label='Continuity library status', value='No continuity asset selected.', interactive=False, scale=3)
                    continuity_gallery = gr.Gallery(label='Asset reference board', columns=4, height=180, object_fit='cover', interactive=False)
                    continuity_table = gr.Dataframe(headers=['Type', 'ID', 'Name', 'Description', 'Refs', 'Updated'], value=[], interactive=False, type='array', label='Saved continuity assets')
                    with gr.Accordion('Apply a continuity package to an entire scene', open=False):
                        gr.Markdown('Use this for recurring locations or props. Every matching shot is re-queued, and previous rendered takes remain available in history.')
                        with gr.Row():
                            scene_continuity_scene = gr.Dropdown(choices=[], label='Scene', scale=2)
                            scene_continuity_location = gr.Dropdown(choices=[], label='Location asset', scale=1)
                            scene_continuity_props = gr.Dropdown(choices=[], label='Prop assets', multiselect=True, scale=1)
                            scene_continuity_apply_button = gr.Button('Apply to scene', variant='secondary', scale=1)
                        scene_continuity_status = gr.Textbox(label='Scene continuity pass', value='Choose a scene to review its continuity package.', interactive=False)
                        scene_continuity_table = gr.Dataframe(headers=['Scene', 'Shots', 'In cut', 'Location', 'Props', 'State'], value=[], interactive=False, type='array', label='Scene continuity board')
                with gr.Row(visible=False):
                    lmstudio_endpoint = gr.Textbox(label='Local LM Studio endpoint', value='http://127.0.0.1:1234', info='Optional local text-model server. Nothing is sent to the internet.', scale=3)
                    lmstudio_model = gr.Dropdown(choices=[], label='Local AI model', info='Test the endpoint to discover loaded models, then save the selected id.', allow_custom_value=True, scale=2)
                    lmstudio_test_button = gr.Button('Test local AI', scale=1)
                    save_ai_button = gr.Button('Save AI settings', scale=1)
                    ai_plan_button = gr.Button('Draft beats with local AI')
                    ai_queue_button = gr.Button('Draft queued shots with local AI')
                lmstudio_status = gr.Textbox(label='Local AI status', value='Test the endpoint before asking the text model to draft.', interactive=False, visible=False)
                with gr.Row(visible=False):
                    ai_coverage_preflight_button = gr.Button('Preflight AI coverage', scale=1)
                    ai_coverage_all_button = gr.Button('Generate AI coverage pass', variant='secondary', scale=2)
                    ai_coverage_pause_button = gr.Button('Pause coverage')
                    ai_coverage_resume_button = gr.Button('Resume coverage')
                    ai_coverage_cancel_button = gr.Button('Stop coverage', variant='stop')
                ai_coverage_batch_status = gr.Textbox(label='AI scene coverage pass', value='Preflight the screenplay before generating tailored coverage.', interactive=False, visible=False)
                ai_coverage_preflight_table = gr.Dataframe(headers=['Scene', 'Scene id', 'Result', 'Details'], interactive=False, type='array', label='AI scene coverage readiness', visible=False)
                with gr.Accordion('Coverage & direction · AI shot pass', open=False, elem_classes=['advanced-create-panel', 'advanced-create-coverage']):
                    gr.Markdown('Draft filmable action, dialogue, camera direction, and continuity notes for a long queue one shot at a time. Existing AI direction is skipped by default. Each result is saved before the next call so a paused or stopped pass can resume safely.')
                    with gr.Row():
                        ai_draft_scope = gr.Dropdown(list(AI_DRAFT_SCOPES), value=AI_DRAFT_SCOPES[0], label='Direction scope', info='Missing AI direction is the safe default; All draft shots refresh every draft placeholder.', scale=3)
                        ai_draft_preflight_button = gr.Button('Preflight shot direction', scale=1)
                        ai_draft_all_button = gr.Button('Run shot direction pass', variant='secondary', scale=1)
                        ai_draft_pause_button = gr.Button('Pause')
                        ai_draft_resume_button = gr.Button('Resume')
                        ai_draft_cancel_button = gr.Button('Stop', variant='stop')
                    ai_draft_batch_status = gr.Textbox(label='AI shot direction pass', value='Run preflight before drafting a long queue.', interactive=False)
                    ai_draft_preflight_table = gr.Dataframe(headers=AI_DRAFT_HEADERS, interactive=False, type='array', label='AI shot direction readiness')
                queue_coverage = gr.Dropdown(list(QUEUE_COVERAGE.keys()), value='Scaffold · 3 shots per beat', label='Queue coverage', info='Scaffold is a reviewable starter. Target coverage creates enough five-second placeholders to approximate each beat length.', visible=False, elem_classes=['advanced-create-panel', 'advanced-create-coverage'])
                blueprint_hint = gr.Markdown('Build episode plan uses the local writer for the narrative, cast, visual direction, and scene-aware shot coverage. It does not start image, voice, or video generation.', elem_classes=['advanced-create-panel', 'advanced-create-coverage'])
                with gr.Row(visible=False, elem_classes=['advanced-create-panel', 'advanced-create-production']):
                    batch_scope = gr.Dropdown(list(BATCH_SCOPES), value=BATCH_SCOPES[0], label='Batch scope', info='Choose all unfinished shots, only unrendered shots, only errors, or only shots included in the cut.', scale=2)
                    batch_scene = gr.Dropdown(choices=[ALL_SCENES], value=ALL_SCENES, label='Batch scene', info='Limit preflight and rendering to one scene without changing the episode cut.', scale=2)
                with gr.Row(visible=False):
                    plan_button = gr.Button('Create / refresh story plan', variant='primary')
                    draft_queue_button = gr.Button('Draft shot queue from beats')
                    queue_preflight_button = gr.Button('Preflight entire queue')
                    render_next_button = gr.Button('Generate next queued shot')
                    render_all_button = gr.Button('Generate all queued shots')
                    pause_queue_button = gr.Button('Pause after current shot')
                    resume_queue_button = gr.Button('Resume batch')
                    cancel_queue_button = gr.Button('Stop batch after current shot', variant='stop')
                    recover_button = gr.Button('Recover interrupted renders')
                with gr.Accordion('Production · dialogue audio', open=False, elem_classes=['advanced-create-panel', 'advanced-create-production']):
                    gr.Markdown('Generate saved Qwen3-TTS dialogue tracks for an episode in cut order. Existing line audio is skipped, every line is persisted as its own orchestrated job, and a stopped or interrupted pass can resume with **Missing line audio only**. Pause waits at the next line boundary; Stop finishes the active line.')
                    with gr.Row():
                        dialogue_audio_scope = gr.Dropdown(list(DIALOGUE_AUDIO_SCOPES), value=DIALOGUE_AUDIO_SCOPES[0], label='Dialogue scope', info='Choose all dialogue shots, only missing tracks, or only dialogue included in the cut.', scale=3)
                        dialogue_audio_preflight_button = gr.Button('Preflight dialogue audio', scale=1)
                        generate_dialogue_audio_button = gr.Button('Generate dialogue audio', variant='secondary', scale=1)
                        pause_dialogue_audio_button = gr.Button('Pause audio pass')
                        resume_dialogue_audio_button = gr.Button('Resume audio pass')
                        cancel_dialogue_audio_button = gr.Button('Stop audio pass', variant='stop', scale=1)
                    dialogue_audio_batch_status = gr.Textbox(label='Dialogue audio pass', value='Run preflight before generating a supervised voice pass.', interactive=False)
                    dialogue_audio_preflight_table = gr.Dataframe(headers=['Shot', 'Speaker', 'Audio', 'Result', 'Details'], interactive=False, type='array', label='Dialogue audio readiness')
                with gr.Accordion('Production · storyboard stills', open=False, elem_classes=['advanced-create-panel', 'advanced-create-production']):
                    gr.Markdown('Generate planning stills for a scene or an entire cut before spending video time. The pass runs locally through ComfyUI in shot order, records each seed and provider job, and can be paused or resumed between stills.')
                    with gr.Row():
                        storyboard_scope = gr.Dropdown(list(STORYBOARD_SCOPES), value=STORYBOARD_SCOPES[0], label='Storyboard scope', info='Missing stills is the safest first pass; All active shots regenerates the selected planning board.', scale=3)
                        storyboard_preflight_button = gr.Button('Preflight storyboard pass', scale=1)
                        generate_storyboards_button = gr.Button('Generate storyboard pass', variant='secondary', scale=1)
                        storyboard_pause_button = gr.Button('Pause')
                        storyboard_resume_button = gr.Button('Resume')
                        storyboard_cancel_button = gr.Button('Stop', variant='stop')
                    storyboard_batch_status = gr.Textbox(label='Storyboard pass', value='Run storyboard preflight before generating a planning pass.', interactive=False)
                    storyboard_preflight_table = gr.Dataframe(headers=['Shot', 'State', 'Result', 'Details'], interactive=False, type='array', label='Storyboard readiness')
                with gr.Row(visible=False, elem_classes=['advanced-create-panel', 'advanced-create-production']):
                    queue_shot = gr.Dropdown(choices=[], label='Queued shot to inspect', info='Pick a shot, open it, then switch to Review for detailed direction and takes.')
                    load_queue_button = gr.Button('Open in Review')
                story_plan_preview = gr.Markdown('Choose an episode to begin.', elem_classes=['advanced-create-panel', 'advanced-create-story'])
                beat_table = gr.Dataframe(headers=['Order', 'Beat', 'Summary', 'Minutes', 'State'], interactive=True, type='array', label='Editable story beats', elem_classes=['advanced-create-panel', 'advanced-create-story'])
                save_beats_button = gr.Button('Save beat edits', visible=False)
                queue_table = gr.Dataframe(headers=['Order', 'Beat', 'Shot', 'Type', 'State', 'Seconds', 'Dialogue'], interactive=False, label='Render queue', elem_classes=['advanced-create-panel', 'advanced-create-coverage'])
                queue_preflight_status = gr.Textbox(label='Queue preflight', value='Run a whole-queue check before starting a batch.', interactive=False, visible=False)
                queue_preflight_table = gr.Dataframe(headers=['Shot', 'State', 'Result', 'Details'], interactive=False, type='array', label='Batch readiness', visible=False)
                batch_history_status = gr.Textbox(label='Batch history', value='No batch runs recorded for this episode.', interactive=False, visible=False)
                batch_history_table = gr.Dataframe(headers=['Run', 'Status', 'Shots', 'Started', 'Finished', 'Scope', 'Details'], interactive=False, type='array', label='Recent batch runs', visible=False)
                continuity_output = gr.Markdown('Run a continuity check before rendering.', visible=False)
                with gr.Row(visible=False):
                    check_continuity_button = gr.Button('Run continuity check')
                    ai_continuity_button = gr.Button('AI continuity review')
            with gr.Tab('Review', id='review'):
                review_issue_queue = gr.HTML(value=review_issue_queue_html(startup_value))
                with gr.Row():
                    approve_cut_button = gr.Button('Approve cut', variant='primary', scale=1)
                    cut_approval_status = gr.Textbox(label='Next step', value='Resolve the review queue, then approve the cut.', interactive=False, scale=3)
                with gr.Row():
                    review_issue_selector = gr.Dropdown(choices=[], label='Open issue', info='Choose one exception, then accept it or prepare the shot for a new take.', scale=3)
                    review_issue_action = gr.Dropdown(list(REVIEW_ISSUE_ACTIONS), value=REVIEW_ISSUE_ACTIONS[0], label='Issue action', scale=1)
                    resolve_review_issue_button = gr.Button('Apply issue action', variant='secondary', scale=1)
                review_issue_action_status = gr.Textbox(label='Issue action status', value='Choose an open issue to accept, regenerate, or edit.', interactive=False)
                with gr.Row():
                    with gr.Column(scale=2):
                        player = gr.Video(label='Screening room', interactive=False, height=390)
                        media_status = gr.Textbox(label='Media facts', value='Choose a rendered take to inspect its media facts.', interactive=False)
                        takes = gr.Dropdown(label='Takes', choices=[])
                        with gr.Row():
                            take_rating = gr.Dropdown(list(TAKE_RATINGS), value='Unrated', label='Take decision', scale=1)
                            take_review_notes = gr.Textbox(label='Review notes', placeholder='Continuity, performance, lip sync, or edit note…', scale=2)
                            save_take_review_button = gr.Button('Save review', scale=1)
                        with gr.Accordion('AI visual review · Qwen3.8-27B', open=False, elem_classes=['advanced-review-panel']):
                            gr.Markdown('Send one representative frame to the configured local LM Studio vision model. The result is saved against this take with its frame, focus, model, and orchestrator job so the editorial decision can be reproduced.')
                            with gr.Row():
                                visual_review_focus = gr.Dropdown(list(VISUAL_REVIEW_FOCUSES), value=VISUAL_REVIEW_FOCUSES[0], label='Review focus', scale=2)
                                visual_review_button = gr.Button('Run AI visual review', variant='secondary', scale=1)
                            visual_review_status = gr.Textbox(label='Visual review status', value='Choose a rendered take, then run the local visual review.', interactive=False)
                            visual_review_output = gr.Markdown()
                        with gr.Accordion('Episode AI review pass · Qwen3.8-27B', open=False, elem_classes=['advanced-review-panel']):
                            gr.Markdown('Review the current rendered take for every shot in order. The pass extracts one representative frame per shot, saves each review with its output fingerprint, and uses the same pause, resume, and safe-stop behavior as the other supervised passes.')
                            with gr.Row():
                                visual_review_scope = gr.Dropdown(list(VISUAL_REVIEW_SCOPES), value=VISUAL_REVIEW_SCOPES[0], label='Review scope', scale=2)
                                visual_review_batch_preflight_button = gr.Button('Preflight review pass', scale=1)
                                visual_review_batch_button = gr.Button('Run episode review pass', variant='secondary', scale=1)
                                visual_review_batch_pause_button = gr.Button('Pause')
                                visual_review_batch_resume_button = gr.Button('Resume')
                                visual_review_batch_cancel_button = gr.Button('Stop', variant='stop')
                            visual_review_batch_status = gr.Textbox(label='Episode visual review pass', value='Run review preflight after rendering shots.', interactive=False)
                            visual_review_batch_table = gr.Dataframe(headers=['Shot', 'Shot id', 'Result', 'Details'], value=[], interactive=False, type='array', label='Episode review readiness')
                        with gr.Row(elem_classes=['advanced-review-panel']):
                            compare_takes = gr.Button('Compare takes')
                            take_board_status = gr.Textbox(label='Take review', interactive=False, scale=2)
                        take_board = gr.Image(label='Take comparison', type='filepath', interactive=False, height=240, elem_classes=['advanced-review-panel'])
                        with gr.Accordion('AI storyboard still · ComfyUI', open=False, elem_classes=['advanced-review-panel']):
                            gr.Markdown('Generate a landscape SDXL frame from the saved shot direction before using video time. The endpoint, checkpoint, and identity mode come from **Characters → Generate a local character reference**; the still is saved with its prompt, seed, reference, and provider job.')
                            with gr.Row():
                                shot_storyboard_generate_button = gr.Button('Generate storyboard still', variant='secondary', scale=1)
                                shot_storyboard_status = gr.Textbox(label='Storyboard still', value='Select a shot, then generate a planning frame.', interactive=False, scale=3)
                            shot_storyboard_frame = gr.Image(label='Selected shot storyboard', type='filepath', interactive=False, height=240)
                        with gr.Row(elem_classes=['advanced-review-panel']):
                            capture_frame = gr.Dropdown(['First frame', 'Last frame'], value='First frame', label='Capture frame', scale=1)
                            capture_frame_button = gr.Button('Save frame to cast', scale=1)
                        use = gr.Button('Use this take in the episode')
                        table = gr.Dataframe(headers=['Shot', 'Scene', 'State', 'Cut', 'Seconds', 'Dialogue', 'Audio', 'Resolution', 'Review'], interactive=False, label='Episode shot board')
                        gr.Markdown('### Visual shot strip')
                        shot_strip = gr.HTML(value=shot_strip_html(startup_value, startup_shot_key(startup_value)))
                        review_tools_toggle = gr.Checkbox(label='Show advanced shot tools', value=False, info='Open the detailed shot editor, continuity controls, camera recipe, and render actions for a selected shot.')
                        review_tools_style = gr.HTML(value=advanced_review_tools_style(False))
                        selected = gr.Dropdown(choices=[], label='Edit or generate a saved shot', info='Clear this selection to compose a new shot.')
                        with gr.Row():
                            new = gr.Button('New shot')
                            duplicate = gr.Button('Duplicate shot')
                            archive = gr.Button('Archive / restore')
                            carry = gr.Button('Use previous ending frame')
                            earlier = gr.Button('Move earlier')
                            later = gr.Button('Move later')
                        with gr.Row():
                            shot_search = gr.Textbox(label='Find shot', placeholder='Search shot id, scene, type, or dialogue…', scale=2)
                            scene_filter = gr.Dropdown(choices=[ALL_SCENES], value=ALL_SCENES, label='Scene', scale=1, info='Focus the browser on one scene.')
                            shot_filter = gr.Dropdown(list(SHOT_FILTERS), value=SHOT_FILTERS[0], label='Show', scale=1)
                            shot_browser_status = gr.Textbox(label='Shot browser', interactive=False, scale=2)
                    with gr.Column(scale=1, visible=False, elem_classes=['advanced-review-panel']) as review_tools_column:
                        character = gr.Dropdown(choices=[], label='Cast', multiselect=True, info='Select every adult visible in this shot. The first selected cast member supplies the primary voice label.')
                        reference_choice = gr.Dropdown(choices=[], label='Reference to use', info='Choose a saved angle or wardrobe reference for this shot.')
                        with gr.Row():
                            reference = gr.Image(type='filepath', sources=['upload'], label='Starting frame / reference', height=180)
                            ending_reference = gr.Image(type='filepath', sources=['upload'], label='Ending frame (optional)', height=180)
                        action = gr.Textbox(label='What happens?', lines=3, placeholder='She sets the unopened letter on the table and waits.')
                        dialogue = gr.Textbox(label='Spoken words', info='LTX generates native audio by default. Generate a Qwen3-TTS line below when you want the saved character voice.')
                        with gr.Row():
                            generate_line_audio_button = gr.Button('Generate Qwen3-TTS line voice', variant='secondary')
                            line_audio_status = gr.Textbox(label='Dialogue audio', value='Native LTX audio is selected.', interactive=False, scale=2)
                        line_audio_preview = gr.Audio(label='Selected external line audio', type='filepath', interactive=False)
                        with gr.Accordion('Shot sound design', open=False):
                            gr.Markdown('Add one permitted local sound-effect cue to this shot. It is mixed under native LTX or Qwen3-TTS audio at export and saved with the shot settings.')
                            with gr.Row():
                                shot_sound_effect_upload = gr.Audio(label='Shot sound effect', sources=['upload'], type='filepath', scale=3)
                                shot_sound_effect_gain = gr.Slider(-60, 6, value=-12, step=1, label='Cue gain (dB)', scale=1)
                                shot_sound_effect_loop = gr.Checkbox(value=False, label='Loop to shot length', scale=1)
                            with gr.Row():
                                save_shot_sound_effect_button = gr.Button('Save shot sound effect', variant='secondary')
                                clear_shot_sound_effect_button = gr.Button('Clear shot sound effect')
                                shot_sound_effect_status = gr.Textbox(label='Sound design', value='No shot sound effect saved. Native LTX or Qwen3-TTS audio will be preserved.', interactive=False, scale=3)
                        with gr.Accordion('Speech review · Whisper', open=False):
                            gr.Markdown('Transcribe the rendered take locally to compare the spoken result with the script. Saved Whisper segments drive subtitle timing; scripted dialogue remains the fallback.')
                            with gr.Row():
                                whisper_model_ref = gr.Textbox(label='Local Whisper model directory or Hugging Face id', value=_local_model_reference('speech-whisper-large-v3-turbo', 'openai/whisper-large-v3-turbo'), scale=2)
                                whisper_language = gr.Dropdown(['Auto', 'English', 'Chinese', 'Japanese', 'Korean', 'French', 'German', 'Spanish', 'Portuguese', 'Russian'], value='Auto', label='Language')
                                whisper_allow_download = gr.Checkbox(value=False, label='Allow model download')
                            with gr.Row():
                                transcribe_button = gr.Button('Transcribe selected take', variant='secondary')
                                transcript_status = gr.Textbox(label='Speech review', value='No Whisper transcript saved for this shot.', interactive=False, scale=2)
                            transcript_preview = gr.Textbox(label='Transcript', lines=3, interactive=False)
                        speaker = gr.Dropdown(choices=[], label='Dialogue speaker', info='Choose which selected cast member says the spoken words.')
                        location = gr.Textbox(label='Location', value='Apartment kitchen at dusk')
                        with gr.Row():
                            location_asset = gr.Dropdown(choices=[], label='Saved location asset', info='Optional reusable place description.', scale=1)
                            prop_assets = gr.Dropdown(choices=[], label='Saved prop assets', multiselect=True, info='Optional reusable objects visible in this shot.', scale=1)
                            continuity_apply_button = gr.Button('Apply to shot', scale=1)
                        continuity_apply_status = gr.Textbox(label='Shot continuity', value='No saved location or prop assets assigned.', interactive=False)
                        notes = gr.Textbox(label='Continuity notes', lines=2, placeholder='Keep the same jacket, prop, eyeline, and emotional state across adjacent shots.')
                        include_in_cut = gr.Checkbox(label='Include in episode cut', value=True, info='Turn this off to keep an alternate or coverage shot in the project without exporting it.')
                        with gr.Row():
                            framing = gr.Dropdown(FRAMING, value=FRAMING[0], label='Framing')
                            motion = gr.Dropdown(MOVEMENT, value=MOVEMENT[0], label='Camera movement')
                        with gr.Row():
                            lens = gr.Dropdown(LENSES, value=LENSES[2], label='Lens')
                            depth = gr.Dropdown(DEPTH, value=DEPTH[1], label='Depth of field')
                        with gr.Row():
                            camera_height = gr.Dropdown(CAMERA_HEIGHTS, value=CAMERA_HEIGHTS[0], label='Camera height')
                            focus_mode = gr.Dropdown(FOCUS_MODES, value=FOCUS_MODES[0], label='Focus behavior')
                            aperture = gr.Dropdown(APERTURES, value=APERTURES[1], label='Aperture')
                        gr.Markdown('#### Camera viewfinder\nA lightweight full-frame estimate makes lens, framing, focus, and movement choices visible before a render. It is a prompt-direction aid, not a replacement for a 3D optical renderer.')
                        camera_preview = gr.HTML(value=camera_preview_html())
                        with gr.Row():
                            shot_template = gr.Dropdown(list(SHOT_TEMPLATES.keys()), value='Dialogue', label='Shot template', info='Seeds the camera controls from the shot type. You can override each field.')
                            apply_template_button = gr.Button('Apply template')
                        with gr.Row():
                            saved_preset = gr.Dropdown(choices=[], label='Saved camera preset', scale=2, info='Episode-scoped recipes for a repeatable visual language.')
                            apply_saved_preset_button = gr.Button('Apply saved preset', scale=1)
                        with gr.Row():
                            preset_name = gr.Textbox(label='Preset name', placeholder='Late-night dialogue', scale=2)
                            save_preset_button = gr.Button('Save current camera', scale=1)
                            preset_status = gr.Textbox(label='Preset status', interactive=False, scale=2)
                        light = gr.Dropdown(LIGHTING, value=LIGHTING[0], label='Lighting')
                        with gr.Row():
                            seconds = gr.Slider(2, 10, value=5, step=1, label='Seconds')
                            seed = gr.Number(value=42025, precision=0, label='Seed')
                        ai_shot_button = gr.Button('Draft shot with local AI')
                        save = gr.Button('Save shot', variant='primary')
                        preflight_button = gr.Button('Preflight selected shot')
                        preflight_status = gr.Textbox(label='Render preflight', value='Select a shot, then run preflight before using GPU time.', interactive=False)
                        preflight_table = gr.Dataframe(headers=['Check', 'Status', 'Details'], interactive=False, type='array', label='Shot readiness')
                        render = gr.Button('Generate selected shot', variant='primary')
                        with gr.Accordion('Take variants · local LTX', open=False):
                            gr.Markdown('Render several deterministic takes for the selected shot in one supervised pass. Each completed take is preserved in the take board with its seed, media facts, review state, and orchestration job. The newest take stays current until you choose another one.')
                            with gr.Row():
                                variant_count = gr.Dropdown(list(VARIANT_COUNTS), value=2, label='Number of takes', scale=1)
                                generate_variants_button = gr.Button('Generate take variants', variant='secondary', scale=2)
                                variant_pause_button = gr.Button('Pause')
                                variant_resume_button = gr.Button('Resume')
                                variant_cancel_button = gr.Button('Stop', variant='stop')
                            variant_batch_status = gr.Textbox(label='Take variant pass', value='Select a saved shot, then choose how many takes to render.', interactive=False)
                        gr.Markdown('Camera choices are prompt direction. An ending frame can guide a controlled start-to-end move. Start with short takes; character and voice consistency need review.')
                        prompt_preview = gr.Textbox(label='Saved direction', interactive=False, lines=3)
            with gr.Tab('Characters', id='characters'):
                gr.Markdown('## Approve the cast and style\nReview the identity cards, voice direction, references, and visual language before spending render time.')
                cast_style_card = gr.HTML(value=startup_cast_style)
                cast_style_workspace = gr.HTML(value=cast_style_workspace_html(startup_value))
                with gr.Row():
                    approve_cast_style_button = gr.Button('Approve cast & style', variant='primary', scale=1)
                    cast_style_approval_status = gr.Textbox(label='Next step', value='Complete the cast and style setup, then approve it.', interactive=False, scale=3)
                cast_selected = gr.Dropdown(choices=[], label='Character to edit', info='Clear the selection to add someone new.')
                with gr.Row():
                    cast_image = gr.Image(type='filepath', sources=['upload'], label='Character reference', height=340)
                    with gr.Column():
                        cast_name = gr.Textbox(label='Name')
                        cast_voice_id = gr.Textbox(label='Voice continuity label', placeholder='voice-mara')
                        appearance = gr.Textbox(label='Appearance and wardrobe', lines=4)
                        voice = gr.Textbox(label='Voice and performance direction', lines=3)
                        cast_extra_images = gr.File(label='Additional reference angles / wardrobe', file_types=['.png', '.jpg', '.jpeg', '.webp'], type='filepath', file_count='multiple')
                cast_save = gr.Button('Save character', variant='primary')
                gr.Markdown('Reference boards and voice direction are enough to approve the cast. Open the optional labs only when you want the local models to generate more assets.')
                character_tools_toggle = gr.Checkbox(label='Show advanced character tools', value=False, info='Open AI cast extraction, reference generation, and the voice lab.')
                character_tools_style = gr.HTML(value=advanced_character_tools_style(False))
                with gr.Accordion('AI cast pass · screenplay to editable characters', open=False, elem_classes=['advanced-character-panel']):
                    gr.Markdown('Use the saved local LM Studio writer to extract named screenplay characters and conservative, repeatable appearance and voice direction. Existing manual cast entries are preserved. New entries are saved without images so you can review them before generating identity references.')
                    with gr.Row():
                        cast_ai_button = gr.Button('Extract cast from screenplay', variant='secondary', scale=2)
                        cast_ai_status = gr.Textbox(label='AI cast pass status', value='Save a screenplay, then run the local AI cast pass.', interactive=False, scale=3)
                    cast_ai_table = gr.Dataframe(headers=CAST_AI_HEADERS, value=[], interactive=False, type='array', label='AI cast review')
                cast_gallery = gr.Gallery(label='Reference board', columns=4, height=220, object_fit='cover', interactive=False)
                with gr.Accordion('Generate a local character reference with ComfyUI', open=False, elem_classes=['advanced-character-panel']):
                    gr.Markdown('Use SDXL for fast references, IP-Adapter or PhotoMaker after saving a primary reference, and FLUX.2 Klein for a slower quality pass. All enabled engines run locally and save their prompt, seed, model, references, and provider job into the episode board.')
                    with gr.Row():
                        comfy_endpoint = gr.Textbox(label='ComfyUI endpoint', value='http://127.0.0.1:8188', scale=2)
                        comfy_checkpoint = gr.Dropdown(label='SDXL checkpoint (SDXL modes)', value='sd_xl_base_1.0.safetensors', allow_custom_value=True, scale=2)
                        comfy_checkpoints_button = gr.Button('Discover checkpoints', scale=1)
                        comfy_save_button = gr.Button('Save still settings', scale=1)
                    comfy_identity_mode = gr.Dropdown(
                        ['SDXL baseline', 'SDXL + IP-Adapter identity', 'SDXL + PhotoMaker identity', 'FLUX.2 Klein quality'],
                        value='SDXL baseline',
                        label='Reference method',
                        info='IP-Adapter and PhotoMaker reuse a saved primary reference. FLUX.2 Klein uses its local Qwen encoder and VAE for a quality pass.',
                    )
                    comfy_prompt = gr.Textbox(label='Reference prompt', placeholder='Leave empty to build one from the character description.', lines=4)
                    comfy_negative = gr.Textbox(label='Negative prompt', value='cartoon, illustration, distorted face, extra fingers, text, watermark', lines=2)
                    with gr.Row():
                        comfy_width = gr.Dropdown([512, 768, 1024], value=768, label='Width')
                        comfy_height = gr.Dropdown([512, 768, 1024], value=768, label='Height')
                        comfy_seed = gr.Number(value=42025, precision=0, label='Seed')
                        comfy_primary = gr.Checkbox(value=True, label='Make primary reference')
                    with gr.Row():
                        comfy_generate_button = gr.Button('Generate local reference', variant='primary')
                        comfy_status = gr.Textbox(label='Reference generation status', interactive=False, scale=3)
                with gr.Accordion('Voice lab · Qwen3-TTS', open=False, elem_classes=['advanced-character-panel']):
                    gr.Markdown('Generate a reusable voice design or clone locally. Point this at an already downloaded Qwen3-TTS model directory; model downloads are disabled unless you explicitly enable them. Use only audio you have permission to clone.')
                    with gr.Row():
                        voice_mode = gr.Dropdown(['Voice design', 'Voice clone'], value='Voice design', label='Voice mode')
                        voice_language = gr.Dropdown(['Auto', 'English', 'Chinese', 'Japanese', 'Korean', 'French', 'German', 'Spanish', 'Portuguese', 'Russian'], value='English', label='Language')
                        voice_model_ref = gr.Textbox(label='Local model directory or Hugging Face id', value=_local_model_reference('voice-qwen3-tts-1.7b-voicedesign', 'Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign'), scale=2)
                        voice_allow_download = gr.Checkbox(value=False, label='Allow model download')
                    voice_text = gr.Textbox(label='Spoken text', placeholder='A short line for this character.', lines=3)
                    voice_instruction = gr.Textbox(label='Voice description / acting direction', placeholder='Low, calm American voice; restrained worry, then a breath of relief.', lines=2)
                    with gr.Row():
                        voice_reference_audio = gr.Audio(label='Reference audio for clone mode', sources=['upload'], type='filepath', scale=2)
                        voice_reference_text = gr.Textbox(label='Reference transcript', placeholder='Exact words spoken in the reference audio.', lines=3, scale=2)
                        voice_x_vector = gr.Checkbox(value=False, label='X-vector only')
                    with gr.Row():
                        voice_generate_button = gr.Button('Generate character voice', variant='primary')
                        voice_status = gr.Textbox(label='Voice generation status', interactive=False, scale=3)
                    voice_preview = gr.Audio(label='Generated voice preview', type='filepath', interactive=False)
                gr.Markdown('Select a character to load and edit their reference board, appearance, and voice direction. Renaming preserves their links to shots.')
            with gr.Tab('Export', id='export'):
                export_delivery_card = gr.HTML(value=export_delivery_card_html(startup_value))
                export_tools_toggle = gr.Checkbox(label='Show advanced export tools', value=False, info='Open the timeline editor, recovery controls, render settings, audio bed, and detailed preflight results.')
                export_tools_style = gr.HTML(value=advanced_export_tools_style(False))
                summary = gr.Textbox(label='Episode progress', lines=7, interactive=False)
                gr.Markdown('The shot board defines the cut order. All shots must have a completed take. Export preflight checks the included media before assembly; subtitles use measured durations when available.')
                with gr.Row(elem_classes=['advanced-export-panel']):
                    storyboard_button = gr.Button('Refresh storyboard', visible=False)
                    storyboard_status = gr.Textbox(label='Storyboard status', interactive=False)
                storyboard = gr.Image(label='Storyboard / cut review', type='filepath', interactive=False, elem_classes=['advanced-export-panel'])
                with gr.Row(elem_classes=['advanced-export-panel']):
                    timeline_button = gr.Button('Refresh cut timeline', visible=False)
                    timeline_status = gr.Textbox(label='Timeline status', interactive=False)
                timeline = gr.Image(label='Editorial cut timeline', type='filepath', interactive=False, height=300, elem_classes=['advanced-export-panel'])
                timeline_table = gr.Dataframe(
                    headers=CUT_TIMELINE_HEADERS,
                    datatype=['number', 'str', 'str', 'bool', 'number', 'number', 'number', 'number', 'str', 'str', 'str', 'str', 'str'],
                    value=cut_timeline_rows(startup_episode_key()),
                    interactive=True,
                    type='array',
                    label='Editable cut timeline · order, inclusion, and duration are saved to the episode',
                    elem_classes=['advanced-export-panel'],
                )
                with gr.Row(elem_classes=['advanced-export-panel']):
                    load_timeline_table_button = gr.Button('Reload timeline rows', visible=False)
                    save_timeline_button = gr.Button('Save editorial changes', variant='primary')
                    timeline_table_status = gr.Textbox(label='Timeline editor', value='Change Order, Include, Duration (s), or Transition, then save.', interactive=False, scale=3)
                with gr.Accordion('AI editorial cut plan · local writer', open=False, elem_classes=['advanced-export-panel']):
                    gr.Markdown('Ask the local writer to compare rendered shots, saved visual reviews, dialogue, and media facts. The plan is review-only until you explicitly apply it; existing human take ratings are preserved.')
                    with gr.Row():
                        ai_cut_plan_button = gr.Button('Draft AI cut plan', variant='secondary')
                        ai_cut_apply_button = gr.Button('Apply AI inclusion recommendations')
                        ai_cut_status = gr.Textbox(label='AI cut plan status', value='Render shots, then draft a local editorial plan.', interactive=False, scale=3)
                    ai_cut_summary = gr.Markdown()
                    ai_cut_table = gr.Dataframe(headers=AI_CUT_HEADERS, value=[], interactive=False, type='array', label='AI editorial recommendations')
                with gr.Row(elem_classes=['advanced-export-panel']):
                    backup_button = gr.Button('Export project backup')
                    backup_status = gr.Textbox(label='Backup status', interactive=False)
                backup_file = gr.File(label='Download project backup', interactive=False, elem_classes=['advanced-export-panel'])
                with gr.Accordion('Revision history · undo a saved episode edit', open=False, elem_classes=['advanced-export-panel']):
                    gr.Markdown('Every meaningful episode save keeps a compact JSON revision. Restore one to recover a previous script, shot list, cast assignment, or export setting without touching the media files.')
                    with gr.Row():
                        revision_selector = gr.Dropdown(choices=[], label='Saved episode revision', scale=3)
                        refresh_revisions_button = gr.Button('Refresh revisions', scale=1, visible=False)
                        restore_revision_button = gr.Button('Restore selected revision', variant='secondary', scale=1)
                    revision_status = gr.Textbox(label='Revision status', value='No revisions loaded.', interactive=False)
                with gr.Accordion('Render settings', open=False, elem_classes=['advanced-export-panel']):
                    gr.Markdown('Use 768×448 for the normal landscape preset. If the RTX 5060 runs out of memory, save 512×288 and profile 4, then generate a short test again.')
                    with gr.Row():
                        render_resolution = gr.Dropdown(['768x448', '512x288'], label='Resolution', value='768x448')
                        render_profile = gr.Dropdown([4, 5], label='Memory profile', value=5)
                        render_steps = gr.Number(label='Steps', value=8, precision=0, minimum=4, maximum=30)
                    workflow_status = gr.Textbox(label='Render settings status', interactive=False)
                    workflow_save = gr.Button('Save render settings')
                with gr.Row():
                    export_profile = gr.Dropdown(list(core.EXPORT_PROFILES.keys()), value='YouTube landscape · 1080p', label='Delivery profile', info='Saved with the episode so exports are repeatable.')
                    export_subtitles = gr.Dropdown(list(core.EXPORT_SUBTITLE_MODES), value=core.EXPORT_SUBTITLE_MODES[0], label='Subtitles')
                with gr.Accordion('Music and ambience bed', open=False, elem_classes=['advanced-export-panel']):
                    gr.Markdown('Add a permitted local music or ambience file for the episode. The bed loops to the final cut, is mixed under dialogue and shot audio, and is saved with the export metadata. Leave it empty for shot audio only.')
                    with gr.Row():
                        audio_bed_upload = gr.Audio(label='Episode music / ambience', sources=['upload'], type='filepath', scale=3)
                        audio_bed_gain = gr.Slider(-60, 6, value=-18, step=1, label='Bed gain (dB)', scale=1)
                        audio_bed_loop = gr.Checkbox(value=True, label='Loop to cut length', scale=1)
                    with gr.Row():
                        save_audio_bed_button = gr.Button('Save audio bed', variant='secondary')
                        clear_audio_bed_button = gr.Button('Clear audio bed')
                        audio_bed_status = gr.Textbox(label='Audio bed status', value='No episode audio bed saved. Export will use shot audio only.', interactive=False, scale=3)
                with gr.Accordion('Supervised production pipeline', open=False, elem_classes=['advanced-export-panel']):
                    gr.Markdown('Run the episode in order: validate the queue, optionally generate storyboard stills, generate missing saved dialogue audio, render the selected shots, then assemble the delivery file. Every stage is persisted and can be recovered from the orchestration history. Pause waits between shots or stages; Stop finishes the active stage.')
                    with gr.Row():
                        production_scope = gr.Dropdown(list(BATCH_SCOPES), value='Included cut only', label='Pipeline shot scope', info='Included cut only is the safest delivery run.', scale=2)
                        production_scene = gr.Dropdown(choices=[ALL_SCENES], value=ALL_SCENES, label='Pipeline scene', info='Render and voice only one scene when iterating on an episode.', scale=2)
                        production_generate_dialogue = gr.Checkbox(value=True, label='Generate saved dialogue audio', info='Uses each character’s saved Qwen3-TTS voice before video rendering.', scale=1)
                        production_generate_storyboards = gr.Checkbox(value=False, label='Generate storyboard stills', info='Run the local ComfyUI planning pass before voices and video.', scale=1)
                        production_run_button = gr.Button('Run supervised pipeline', variant='primary', scale=1)
                        production_pause_button = gr.Button('Pause pipeline')
                        production_resume_button = gr.Button('Resume pipeline')
                        production_stop_button = gr.Button('Stop after current stage', variant='stop', scale=1)
                    production_storyboard_scope = gr.Dropdown(
                        list(STORYBOARD_SCOPES),
                        value=STORYBOARD_SCOPES[0],
                        label='Storyboard scope',
                        info='Missing stills is the safest default. The selected pipeline scene is respected.',
                    )
                    with gr.Row():
                        production_resume_button = gr.Button('Resume last interrupted pipeline', variant='secondary')
                        production_resume_status = gr.Textbox(label='Recovery status', value='No interrupted production pipeline with saved settings is available.', interactive=False, scale=3)
                    production_status = gr.Textbox(label='Production pipeline status', value='Choose a scope, then run the pipeline preflight.', interactive=False)
                with gr.Row(elem_classes=['advanced-export-panel']):
                    export_preflight_button = gr.Button('Preflight export')
                    export_preflight_status = gr.Textbox(label='Export readiness', value='Run an export check before assembling the episode.', interactive=False, scale=3)
                export_preflight_table = gr.Dataframe(headers=['Item', 'State', 'Result', 'Details'], interactive=False, type='array', label='Export gate', elem_classes=['advanced-export-panel'])
                assemble = gr.Button('Export episode', variant='primary')
                final = gr.Video(label='Episode screening', interactive=False)
                download = gr.File(label='Download episode')
                manifest_file = gr.File(label='Delivery manifest', interactive=False)
                manifest_status = gr.Textbox(label='Handoff manifest', value='No delivery manifest yet. Export an episode to create one.', interactive=False)
                edit_list_file = gr.File(label='Edit decision list (CSV)', interactive=False)
                edit_list_status = gr.Textbox(label='Edit list', value='Export an episode to create a portable shot-timing CSV.', interactive=False)
                with gr.Row(elem_classes=['advanced-export-panel']):
                    delivery_package_button = gr.Button('Create delivery package')
                    delivery_package_file = gr.File(label='Download delivery package', interactive=False, scale=2)
                    delivery_package_status = gr.Textbox(label='Delivery package', value='Export an episode, then create a compact handoff ZIP.', interactive=False, scale=2)
            with gr.Tab('Settings & diagnostics', id='settings'):
                gr.Markdown('## Settings & diagnostics\nModel details, performance checks, and recovery tools live here so the creative workflow can stay focused.')
                with gr.Row():
                    system_check_button = gr.Button('Run system check', variant='primary', scale=1)
                    settings_status = gr.Textbox(label='System status', value='The last saved checks are shown below.', interactive=False, scale=3)
                with gr.Accordion('System readiness', open=True):
                    runtime_status = gr.Textbox(label='Renderer status', value=startup_runtime_status, interactive=False)
                    refresh_runtime_button = gr.Button('Check renderer', visible=False)
                    runtime_table = gr.Dataframe(
                        value=startup_runtime_rows,
                        headers=['Check', 'Status', 'Details'],
                        interactive=False,
                        type='array',
                        label='Local runtime checks',
                    )
                    provider_benchmark_status = gr.Textbox(label='Provider status', value=startup_provider_benchmark_status, interactive=False)
                    provider_benchmark_button = gr.Button('Run provider benchmark', visible=False)
                    provider_benchmark_table = gr.Dataframe(
                        value=startup_provider_benchmark_rows,
                        headers=['Provider', 'Role', 'State', 'Runtime', 'Probe ms', 'Detail'],
                        interactive=False,
                        type='array',
                        label='Local provider readiness',
                    )
                with gr.Accordion('Episode workflow details', open=False):
                    workflow_map_status = gr.Textbox(label='Workflow status', value=startup_workflow_status, interactive=False)
                    refresh_workflow_map_button = gr.Button('Refresh workflow map', visible=False)
                    workflow_map_image = gr.Image(label='Production workflow', value=startup_workflow_image, type='filepath', interactive=False, height=300)
                    workflow_canvas = gr.HTML(value=startup_workflow_canvas)
                    workflow_map_table = gr.Dataframe(
                        value=startup_workflow_rows,
                        headers=['Stage', 'Status', 'Evidence', 'Next action'],
                        interactive=False,
                        type='array',
                        label='Workflow stages',
                    )
                with gr.Accordion('Performance benchmark', open=False):
                    gr.Markdown('Inspect existing rendered takes and record media facts without starting a new render.')
                    with gr.Row():
                        benchmark_button = gr.Button('Run performance benchmark', scale=1)
                        benchmark_status = gr.Textbox(label='Benchmark status', value=startup_benchmark_status, interactive=False, scale=3)
                    benchmark_table = gr.Dataframe(
                        value=startup_benchmark_rows,
                        headers=['Shot', 'State', 'Render seconds', 'Duration', 'Resolution', 'Audio', 'Result'],
                        interactive=False,
                        type='array',
                        label='Measured takes',
                    )
                with gr.Accordion('Advanced model details', open=False):
                    orchestration_status = gr.Textbox(label='Orchestrator status', value=startup_orchestration_status, interactive=False)
                    refresh_orchestration_button = gr.Button('Check model scheduler', visible=False)
                    orchestration_table = gr.Dataframe(
                        value=startup_orchestration_rows,
                        headers=['Service', 'Status', 'Details'],
                        interactive=False,
                        type='array',
                        label='Model and GPU scheduler',
                    )
                    handoff_status = gr.Textbox(label='Handoff status', value=startup_handoff_status, interactive=False)
                    refresh_handoff_button = gr.Button('Refresh handoff plan', visible=False)
                    handoff_table = gr.Dataframe(
                        value=startup_handoff_rows,
                        headers=['Stage', 'Model', 'Runtime', 'State', 'Switch behavior', 'Provider detail'],
                        interactive=False,
                        type='array',
                        label='Production model handoff',
                    )
                with gr.Accordion('Job history and recovery', open=False):
                    with gr.Row():
                        orchestration_job_status = gr.Textbox(label='Provider job history', value=startup_orchestration_job_status, interactive=False, scale=3)
                        recover_orchestration_button = gr.Button('Recover interrupted jobs', scale=1)
                    with gr.Row():
                        orchestration_job_selector = gr.Dropdown(label='Selected provider job', choices=startup_orchestration_job_choices.choices, value=startup_orchestration_job_choices.value, scale=3)
                        cancel_orchestration_button = gr.Button('Cancel selected job', scale=1)
                        retry_orchestration_button = gr.Button('Retry selected job', scale=1)
                    orchestration_job_table = gr.Dataframe(
                        value=startup_orchestration_jobs,
                        headers=['Job', 'Kind', 'Role', 'Status', 'Model', 'Seconds', 'Error', 'Recovery'],
                        interactive=False,
                        type='array',
                        label='Recent orchestration jobs',
                    )
        board_outputs = [summary, table, character, selected, cast_selected, story_plan_preview, queue_table, queue_shot, beat_table, continuity_output]
        dashboard_outputs = [dashboard_markdown, dashboard_table, dashboard_next]
        workflow_outputs = [workflow_map_image, workflow_map_table, workflow_map_status]
        library_outputs = [library_table, library_status]
        runtime_outputs = [runtime_table, runtime_status]
        benchmark_outputs = [benchmark_table, benchmark_status]
        provider_benchmark_outputs = [provider_benchmark_table, provider_benchmark_status]
        orchestration_outputs = [orchestration_table, orchestration_status]
        handoff_outputs = [handoff_table, handoff_status]
        orchestration_job_outputs = [orchestration_job_table, orchestration_job_status, orchestration_job_selector]
        home_outputs = [home_summary, home_continue_button, home_stage_rail]
        guided_generation_outputs = [generate_episode_button, guided_generation_status]
        guided_generation_options_outputs = [guided_storyboard_toggle, guided_visual_review_toggle]
        ui_refresh_timer = gr.Timer(3.0, active=True)
        home_continue_button.click(
            lambda value: gr.Tabs(selected=next_home_workspace(value)),
            project,
            main_tabs,
            queue=False,
            show_progress='hidden',
        )
        ui_refresh_timer.tick(home_view, project, home_outputs, queue=False, show_progress='hidden')
        ui_refresh_timer.tick(shared_job_bar_html, project, job_bar, queue=False, show_progress='hidden')
        ui_refresh_timer.tick(episode_library_cards_html, project, home_library_cards, queue=False, show_progress='hidden')
        ui_refresh_timer.tick(story_package_card_html, project, story_package_card, queue=False, show_progress='hidden')
        ui_refresh_timer.tick(story_package_preview_html, project, story_package_preview, queue=False, show_progress='hidden')
        ui_refresh_timer.tick(cast_style_card_html, project, cast_style_card, queue=False, show_progress='hidden')
        ui_refresh_timer.tick(cast_style_workspace_html, project, cast_style_workspace, queue=False, show_progress='hidden')
        ui_refresh_timer.tick(review_issue_queue_html, project, review_issue_queue, queue=False, show_progress='hidden')
        ui_refresh_timer.tick(review_issue_choices, project, review_issue_selector, queue=False, show_progress='hidden')
        ui_refresh_timer.tick(cut_approval_status_text, project, cut_approval_status, queue=False, show_progress='hidden')
        ui_refresh_timer.tick(export_delivery_card_html, project, export_delivery_card, queue=False, show_progress='hidden')
        ui_refresh_timer.tick(guided_generation_state, project, guided_generation_outputs, queue=False, show_progress='hidden')
        system_check_button.click(runtime_diagnostics, outputs=runtime_outputs).then(
            run_provider_benchmark,
            project,
            provider_benchmark_outputs,
        ).then(
            orchestration_diagnostics,
            project,
            orchestration_outputs,
        ).then(
            orchestration_handoff_rows,
            project,
            handoff_outputs,
        ).then(
            lambda: 'System check complete. Open a section below only when you need the technical details.',
            outputs=settings_status,
        )
        create_button.click(guard(create), [title, premise, season_number, episode_number, target_runtime, template_episode], [project, status]).then(guard(board), [project, selected], board_outputs).then(load_script, project, [screenplay_text, screenplay_scene_table]).then(dashboard, project, dashboard_outputs).then(workflow_map, project, workflow_outputs).then(workflow_canvas_html, project, workflow_canvas).then(orchestration_handoff_rows, project, handoff_outputs).then(lambda: gr.Dropdown(choices=choices(), value=None), outputs=template_episode).then(episode_library, project, library_outputs).then(benchmark_snapshot, project, benchmark_outputs).then(provider_benchmark_snapshot, project, provider_benchmark_outputs)
        next_episode_button.click(guard(create_next_episode), project, [project, status]).then(guard(board), [project, selected], board_outputs).then(load_script, project, [screenplay_text, screenplay_scene_table]).then(dashboard, project, dashboard_outputs).then(workflow_map, project, workflow_outputs).then(workflow_canvas_html, project, workflow_canvas).then(orchestration_handoff_rows, project, handoff_outputs).then(lambda: gr.Dropdown(choices=choices(), value=None), outputs=template_episode).then(episode_library, project, library_outputs).then(benchmark_snapshot, project, benchmark_outputs).then(provider_benchmark_snapshot, project, provider_benchmark_outputs)
        import_button.click(guard(import_project_bundle), import_upload, [project, status]).then(guard(board), [project, selected], board_outputs).then(guard(episode_status), project, status).then(load_script, project, [screenplay_text, screenplay_scene_table]).then(dashboard, project, dashboard_outputs).then(workflow_map, project, workflow_outputs).then(workflow_canvas_html, project, workflow_canvas).then(orchestration_handoff_rows, project, handoff_outputs).then(lambda: gr.Dropdown(choices=choices(), value=None), outputs=template_episode).then(episode_library, project, library_outputs).then(benchmark_snapshot, project, benchmark_outputs).then(provider_benchmark_snapshot, project, provider_benchmark_outputs)
        editor_outputs = [character, action, dialogue, framing, motion, light, lens, depth, shot_template, location, seconds, seed, reference, ending_reference, prompt_preview, player, notes, speaker, include_in_cut, camera_height, focus_mode, aperture]
        camera_preview_inputs = [framing, lens, depth, camera_height, focus_mode, aperture, motion, light]
        dialogue_audio_outputs = [line_audio_preview, line_audio_status]
        sound_effect_outputs = [shot_sound_effect_upload, shot_sound_effect_gain, shot_sound_effect_loop, shot_sound_effect_status]
        timeline_table_outputs = [timeline_table, timeline_table_status]
        transcript_outputs = [transcript_status, transcript_preview]
        shot_browser_outputs = [selected, shot_browser_status, *editor_outputs, reference_choice, takes, take_board, take_board_status, take_rating, take_review_notes]
        continuity_asset_save_outputs = [continuity_status, continuity_selected, continuity_name, continuity_description, continuity_notes, continuity_gallery, continuity_table]
        scene_continuity_outputs = [scene_continuity_table, scene_continuity_status]
        # These startup and refresh handlers only read episode JSON. Keeping them
        # outside the write lock prevents stale browser tabs from producing a
        # transient "operation is running" error when the app opens.
        # Use no-input startup callbacks here. Gradio can briefly expose the
        # dropdown's pre-hydration None value during page load; resolving the
        # saved episode directly keeps the whole studio hydrated on first paint.
        app.load(lambda: visual_review_preflight(startup_episode_key(), VISUAL_REVIEW_SCOPES[0], 'http://127.0.0.1:1234', ''), outputs=[visual_review_batch_table, visual_review_batch_status])
        app.load(lambda: review_issue_queue_html(startup_episode_key()), outputs=review_issue_queue)
        app.load(lambda: review_issue_choices(startup_episode_key()), outputs=review_issue_selector)
        app.load(lambda: cut_approval_status_text(startup_episode_key()), outputs=cut_approval_status)
        app.load(lambda: export_delivery_card_html(startup_episode_key()), outputs=export_delivery_card)
        app.load(lambda: ai_cut_plan_state(startup_episode_key()), outputs=[ai_cut_table, ai_cut_status, ai_cut_summary])
        app.load(lambda: scene_filter_options(startup_episode_key(), ALL_SCENES), outputs=batch_scene)
        app.load(lambda: scene_filter_options(startup_episode_key(), ALL_SCENES), outputs=production_scene)
        app.load(lambda: load_ai_settings_and_discover(startup_episode_key()), outputs=[lmstudio_endpoint, lmstudio_model, lmstudio_status])
        app.load(lambda: cast_ai_state(startup_episode_key()), outputs=[cast_ai_table, cast_ai_status])
        app.load(lambda: load_comfyui_settings(startup_episode_key()), outputs=[comfy_endpoint, comfy_checkpoint, comfy_identity_mode])
        app.load(lambda: orchestration_diagnostics(startup_episode_key()), outputs=orchestration_outputs)
        app.load(lambda: orchestration_handoff_rows(startup_episode_key()), outputs=handoff_outputs)
        app.load(lambda: orchestration_job_rows(startup_episode_key()), outputs=orchestration_job_outputs[:2]).then(lambda: orchestration_job_choices(startup_episode_key()), outputs=orchestration_job_selector)
        app.load(lambda: dialogue_audio_preflight(startup_episode_key(), DIALOGUE_AUDIO_SCOPES[0]), outputs=[dialogue_audio_preflight_table, dialogue_audio_batch_status])
        app.load(lambda: production_pipeline_state(startup_episode_key()), outputs=production_status)
        app.load(lambda: production_pipeline_resume_state(startup_episode_key()), outputs=production_resume_status)
        app.load(lambda: guided_generation_options_state(startup_episode_key()), outputs=guided_generation_options_outputs)
        app.load(lambda: load_audio_bed(startup_episode_key()), outputs=[audio_bed_upload, audio_bed_gain, audio_bed_status])
        app.load(lambda: delivery_manifest_state(startup_episode_key()), outputs=[manifest_file, manifest_status])
        app.load(lambda: edit_list_state(startup_episode_key()), outputs=[edit_list_file, edit_list_status])
        app.load(lambda: delivery_package_state(startup_episode_key()), outputs=[delivery_package_file, delivery_package_status])
        app.load(lambda: latest_backup_state(startup_episode_key()), outputs=[backup_file, backup_status])
        app.load(lambda: revision_choices(startup_episode_key()), outputs=revision_selector)
        app.load(lambda: load_visual_bible(startup_episode_key()), outputs=[bible_tone, bible_palette, bible_camera, bible_continuity])
        app.load(lambda: continuity_asset_rows(startup_episode_key()), outputs=[continuity_table, continuity_status])
        app.load(lambda: cast_style_workspace_html(startup_episode_key()), outputs=cast_style_workspace)
        app.load(lambda: continuity_asset_choices(startup_episode_key(), 'Location'), outputs=location_asset)
        app.load(lambda: continuity_asset_choices(startup_episode_key(), 'Prop'), outputs=prop_assets)
        app.load(lambda: continuity_asset_state(startup_episode_key(), startup_shot_key()), outputs=[location_asset, prop_assets, continuity_apply_status])
        app.load(lambda: continuity_asset_choices(startup_episode_key(), 'Location'), outputs=continuity_selected)
        app.load(lambda: scene_continuity_rows(startup_episode_key()), outputs=scene_continuity_outputs)
        app.load(lambda: scene_continuity_choices(startup_episode_key()), outputs=scene_continuity_scene)
        app.load(lambda: scene_continuity_state(startup_episode_key(), None), outputs=[scene_continuity_location, scene_continuity_props, scene_continuity_status])
        app.load(lambda: screenplay_scene_options(startup_episode_key()), outputs=coverage_scene)
        app.load(lambda: ai_scene_coverage_preflight(startup_episode_key(), 'http://127.0.0.1:1234', ''), outputs=[ai_coverage_preflight_table, ai_coverage_batch_status])
        app.load(lambda: ai_queue_draft_preflight(startup_episode_key(), AI_DRAFT_SCOPES[0], 'http://127.0.0.1:1234', ''), outputs=[ai_draft_preflight_table, ai_draft_batch_status])
        project.change(home_view, project, home_outputs, queue=False, show_progress='hidden')
        project.change(shared_job_bar_html, project, job_bar, queue=False, show_progress='hidden')
        project.change(episode_library_cards_html, project, home_library_cards, queue=False, show_progress='hidden')
        project.change(story_package_card_html, project, story_package_card, queue=False, show_progress='hidden')
        project.change(story_package_preview_html, project, story_package_preview, queue=False, show_progress='hidden')
        project.change(cast_style_card_html, project, cast_style_card, queue=False, show_progress='hidden')
        project.change(cast_style_workspace_html, project, cast_style_workspace, queue=False, show_progress='hidden')
        project.change(guided_generation_state, project, guided_generation_outputs, queue=False, show_progress='hidden')
        project.change(guided_generation_options_state, project, guided_generation_options_outputs, queue=False, show_progress='hidden')
        project.change(review_issue_queue_html, project, review_issue_queue, queue=False, show_progress='hidden')
        project.change(review_issue_choices, project, review_issue_selector, queue=False, show_progress='hidden')
        project.change(cut_approval_status_text, project, cut_approval_status, queue=False, show_progress='hidden')
        project.change(export_delivery_card_html, project, export_delivery_card, queue=False, show_progress='hidden')
        advanced_tools_toggle.change(advanced_create_focus_style, [advanced_tools_toggle, advanced_create_focus], advanced_tools_style, queue=False, show_progress='hidden')
        advanced_create_focus.change(advanced_create_focus_style, [advanced_tools_toggle, advanced_create_focus], advanced_tools_style, queue=False, show_progress='hidden')
        character_tools_toggle.change(advanced_character_tools_style, character_tools_toggle, character_tools_style, queue=False, show_progress='hidden')
        export_tools_toggle.change(advanced_export_tools_style, export_tools_toggle, export_tools_style, queue=False, show_progress='hidden')
        review_tools_toggle.change(
            advanced_review_tools_visibility,
            review_tools_toggle,
            [review_tools_style, review_tools_column],
            queue=False,
            show_progress='hidden',
        )
        project.change(load_ai_settings_and_discover, project, [lmstudio_endpoint, lmstudio_model, lmstudio_status])
        project.change(cast_ai_state, project, [cast_ai_table, cast_ai_status])
        project.change(load_comfyui_settings, project, [comfy_endpoint, comfy_checkpoint, comfy_identity_mode])
        project.change(load_visual_bible, project, [bible_tone, bible_palette, bible_camera, bible_continuity])
        project.change(lambda value: continuity_asset_rows(value), project, [continuity_table, continuity_status])
        project.change(lambda value: continuity_asset_choices(value, 'Location'), project, location_asset)
        project.change(lambda value: continuity_asset_choices(value, 'Prop'), project, prop_assets)
        project.change(lambda value, kind: continuity_asset_choices(value, kind), [project, continuity_kind], continuity_selected)
        project.change(continuity_asset_state, [project, selected], [location_asset, prop_assets, continuity_apply_status])
        project.change(scene_continuity_rows, project, scene_continuity_outputs)
        project.change(scene_continuity_choices, project, scene_continuity_scene)
        project.change(scene_filter_options, [project, batch_scene], batch_scene)
        project.change(scene_filter_options, [project, production_scene], production_scene)
        project.change(lambda value, scene: scene_continuity_state(value, scene), [project, scene_continuity_scene], [scene_continuity_location, scene_continuity_props, scene_continuity_status])
        project.change(screenplay_scene_options, project, coverage_scene)
        project.change(ai_scene_coverage_preflight, [project, lmstudio_endpoint, lmstudio_model], [ai_coverage_preflight_table, ai_coverage_batch_status])
        project.change(ai_queue_draft_preflight, [project, ai_draft_scope, lmstudio_endpoint, lmstudio_model], [ai_draft_preflight_table, ai_draft_batch_status])
        ai_draft_scope.change(ai_queue_draft_preflight, [project, ai_draft_scope, lmstudio_endpoint, lmstudio_model], [ai_draft_preflight_table, ai_draft_batch_status])
        project.change(dialogue_audio_preflight, [project, dialogue_audio_scope], [dialogue_audio_preflight_table, dialogue_audio_batch_status])
        project.change(visual_review_preflight, [project, visual_review_scope, lmstudio_endpoint, lmstudio_model], [visual_review_batch_table, visual_review_batch_status])
        project.change(ai_cut_plan_state, project, [ai_cut_table, ai_cut_status, ai_cut_summary])
        project.change(production_pipeline_state, project, production_status)
        project.change(production_pipeline_resume_state, project, production_resume_status)
        project.change(load_audio_bed, project, [audio_bed_upload, audio_bed_gain, audio_bed_status])
        project.change(lambda value: load_shot_sound_effect(value, startup_shot_key()), project, sound_effect_outputs)
        project.change(lambda value: storyboard_state(value, startup_shot_key(value)), project, [shot_storyboard_frame, shot_storyboard_status])
        project.change(delivery_manifest_state, project, [manifest_file, manifest_status])
        project.change(edit_list_state, project, [edit_list_file, edit_list_status])
        project.change(delivery_package_state, project, [delivery_package_file, delivery_package_status])
        project.change(latest_backup_state, project, [backup_file, backup_status])
        project.change(revision_choices, project, revision_selector)
        project.select(board, project, board_outputs).then(episode_status, project, status).then(load_workflow, project, [render_resolution, render_profile, render_steps]).then(load_export_settings, project, [export_profile, export_subtitles]).then(saved_preset_choices, project, saved_preset).then(lambda: (None, None), outputs=[final, download]).then(load_script, project, [screenplay_text, screenplay_scene_table]).then(build_cut_timeline, project, [timeline, timeline_status]).then(cut_timeline_table_state, project, timeline_table_outputs).then(scene_filter_options, [project, scene_filter], scene_filter).then(scene_filter_options, [project, batch_scene], batch_scene).then(scene_filter_options, [project, production_scene], production_scene).then(refresh_shot_browser, [project, shot_search, shot_filter, selected, scene_filter], shot_browser_outputs).then(dialogue_audio_state, [project, selected], dialogue_audio_outputs).then(load_shot_sound_effect, [project, selected], sound_effect_outputs).then(transcript_state, [project, selected], transcript_outputs).then(queue_preflight, [project, batch_scope, batch_scene], [queue_preflight_table, queue_preflight_status]).then(export_preflight, project, [export_preflight_table, export_preflight_status]).then(review_issue_queue_html, project, review_issue_queue).then(review_issue_choices, project, review_issue_selector).then(cut_approval_status_text, project, cut_approval_status).then(export_delivery_card_html, project, export_delivery_card).then(batch_history, project, [batch_history_table, batch_history_status]).then(visual_review_state, [project, selected, takes], [visual_review_status, visual_review_output]).then(dashboard, project, dashboard_outputs).then(episode_library, project, library_outputs).then(benchmark_snapshot, project, benchmark_outputs).then(provider_benchmark_snapshot, project, provider_benchmark_outputs)
        project.select(edit_list_state, project, [edit_list_file, edit_list_status])
        project.select(latest_backup_state, project, [backup_file, backup_status])
        project.select(cast_ai_state, project, [cast_ai_table, cast_ai_status])
        project.select(visual_review_preflight, [project, visual_review_scope, lmstudio_endpoint, lmstudio_model], [visual_review_batch_table, visual_review_batch_status])
        project.select(ai_cut_plan_state, project, [ai_cut_table, ai_cut_status, ai_cut_summary])
        project.select(continuity_asset_state, [project, selected], [location_asset, prop_assets, continuity_apply_status])
        project.change(orchestration_diagnostics, project, orchestration_outputs)
        project.change(orchestration_handoff_rows, project, handoff_outputs)
        project.change(orchestration_job_rows, project, orchestration_job_outputs[:2]).then(orchestration_job_choices, project, orchestration_job_selector)
        project.change(workflow_map, project, workflow_outputs).then(workflow_canvas_html, project, workflow_canvas)
        project.change(shot_strip_html, [project, selected], shot_strip)
        project.change(provider_benchmark_snapshot, project, provider_benchmark_outputs)
        refresh.click(board, [project, selected], board_outputs).then(shot_strip_html, [project, selected], shot_strip).then(saved_preset_choices, project, saved_preset).then(load_script, project, [screenplay_text, screenplay_scene_table]).then(build_cut_timeline, project, [timeline, timeline_status]).then(cut_timeline_table_state, project, timeline_table_outputs).then(scene_filter_options, [project, batch_scene], batch_scene).then(scene_filter_options, [project, production_scene], production_scene).then(queue_preflight, [project, batch_scope, batch_scene], [queue_preflight_table, queue_preflight_status]).then(export_preflight, project, [export_preflight_table, export_preflight_status]).then(review_issue_queue_html, project, review_issue_queue).then(review_issue_choices, project, review_issue_selector).then(cut_approval_status_text, project, cut_approval_status).then(export_delivery_card_html, project, export_delivery_card).then(batch_history, project, [batch_history_table, batch_history_status]).then(dashboard, project, dashboard_outputs).then(lambda: gr.Dropdown(choices=choices(), value=None), outputs=template_episode).then(episode_library, project, library_outputs).then(benchmark_snapshot, project, benchmark_outputs).then(provider_benchmark_snapshot, project, provider_benchmark_outputs)
        refresh.click(cast_ai_state, project, [cast_ai_table, cast_ai_status])
        refresh.click(ai_cut_plan_state, project, [ai_cut_table, ai_cut_status, ai_cut_summary])
        refresh.click(dialogue_audio_preflight, [project, dialogue_audio_scope], [dialogue_audio_preflight_table, dialogue_audio_batch_status])
        refresh.click(lambda value: continuity_asset_rows(value), project, [continuity_table, continuity_status]).then(lambda value: continuity_asset_choices(value, 'Location'), project, location_asset).then(lambda value: continuity_asset_choices(value, 'Prop'), project, prop_assets)
        refresh_library_button.click(lambda value: continuity_asset_rows(value), project, [continuity_table, continuity_status]).then(lambda value, kind: continuity_asset_choices(value, kind), [project, continuity_kind], continuity_selected)
        refresh_library_button.click(scene_continuity_rows, project, scene_continuity_outputs).then(scene_continuity_choices, project, scene_continuity_scene)
        refresh_dashboard_button.click(dashboard, project, dashboard_outputs)
        refresh_workflow_map_button.click(workflow_map, project, workflow_outputs).then(workflow_canvas_html, project, workflow_canvas)
        refresh_library_button.click(episode_library, project, library_outputs)
        refresh_runtime_button.click(runtime_diagnostics, outputs=runtime_outputs)
        benchmark_button.click(guard(run_benchmark), project, benchmark_outputs)
        provider_benchmark_button.click(guard(run_provider_benchmark), project, provider_benchmark_outputs)
        refresh_orchestration_button.click(orchestration_diagnostics, project, orchestration_outputs).then(orchestration_handoff_rows, project, handoff_outputs).then(orchestration_job_rows, project, orchestration_job_outputs[:2]).then(orchestration_job_choices, project, orchestration_job_selector)
        refresh_handoff_button.click(orchestration_handoff_rows, project, handoff_outputs)
        recover_orchestration_button.click(guard(recover_orchestration_jobs), project, orchestration_job_outputs)
        cancel_orchestration_button.click(guard(cancel_orchestration_job), [project, orchestration_job_selector], orchestration_job_outputs)
        retry_orchestration_button.click(guard(retry_orchestration_job), [project, orchestration_job_selector], orchestration_job_outputs)
        save_screenplay_button.click(guard(save_script), [project, screenplay_text], [screenplay_status, screenplay_scene_table]).then(screenplay_scene_options, project, coverage_scene).then(ai_scene_coverage_preflight, [project, lmstudio_endpoint, lmstudio_model], [ai_coverage_preflight_table, ai_coverage_batch_status]).then(cast_ai_state, project, [cast_ai_table, cast_ai_status])
        lmstudio_test_button.click(lmstudio_model_choices, [lmstudio_endpoint, lmstudio_model], [lmstudio_model, lmstudio_status])
        save_ai_button.click(guard(save_ai_settings), [project, lmstudio_endpoint, lmstudio_model], lmstudio_status)
        ai_screenplay_button.click(guard(draft_screenplay_with_ai), [project, plan_premise, lmstudio_endpoint, lmstudio_model], [screenplay_status, screenplay_text, screenplay_scene_table]).then(cast_ai_state, project, [cast_ai_table, cast_ai_status])
        ai_expand_screenplay_button.click(guard(expand_screenplay_from_plan_with_ai), [project, lmstudio_endpoint, lmstudio_model], [screenplay_status, screenplay_text, screenplay_scene_table]).then(cast_ai_state, project, [cast_ai_table, cast_ai_status])
        ai_coverage_button.click(guard(draft_scene_coverage_with_ai), [project, coverage_scene, lmstudio_endpoint, lmstudio_model], [status, queue_table])
        ai_coverage_preflight_button.click(ai_scene_coverage_preflight, [project, lmstudio_endpoint, lmstudio_model], [ai_coverage_preflight_table, ai_coverage_batch_status])
        ai_coverage_all_button.click(
            generate_all_scene_coverage_live,
            [project, lmstudio_endpoint, lmstudio_model],
            [ai_coverage_preflight_table, ai_coverage_batch_status],
            concurrency_limit=1,
        ).then(guard(board), [project, selected], board_outputs).then(
            batch_history, project, [batch_history_table, batch_history_status]
        ).then(queue_preflight, [project, batch_scope, batch_scene], [queue_preflight_table, queue_preflight_status])
        ai_coverage_pause_button.click(request_batch_pause, outputs=ai_coverage_batch_status)
        ai_coverage_resume_button.click(request_batch_resume, outputs=ai_coverage_batch_status)
        ai_coverage_cancel_button.click(request_batch_cancel, outputs=ai_coverage_batch_status)
        ai_draft_preflight_button.click(ai_queue_draft_preflight, [project, ai_draft_scope, lmstudio_endpoint, lmstudio_model], [ai_draft_preflight_table, ai_draft_batch_status])
        ai_draft_all_button.click(
            generate_all_queue_drafts_live,
            [project, ai_draft_scope, lmstudio_endpoint, lmstudio_model],
            [ai_draft_preflight_table, ai_draft_batch_status],
            concurrency_limit=1,
        ).then(guard(board), [project, selected], board_outputs).then(
            batch_history, project, [batch_history_table, batch_history_status]
        ).then(queue_preflight, [project, batch_scope, batch_scene], [queue_preflight_table, queue_preflight_status])
        ai_draft_pause_button.click(request_batch_pause, outputs=ai_draft_batch_status)
        ai_draft_resume_button.click(request_batch_resume, outputs=ai_draft_batch_status)
        ai_draft_cancel_button.click(request_batch_cancel, outputs=ai_draft_batch_status)
        save_bible_button.click(guard(save_visual_bible), [project, bible_tone, bible_palette, bible_camera, bible_continuity], bible_status).then(cast_style_workspace_html, project, cast_style_workspace)
        continuity_kind.change(continuity_asset_choices, [project, continuity_kind, continuity_selected], continuity_selected)
        continuity_selected.change(load_continuity_asset, [project, continuity_kind, continuity_selected], [continuity_name, continuity_description, continuity_notes, continuity_gallery, continuity_status])
        continuity_save_button.click(
            guard(save_continuity_asset),
            [project, continuity_kind, continuity_selected, continuity_name, continuity_description, continuity_notes, continuity_upload],
            continuity_asset_save_outputs,
        ).then(lambda value: continuity_asset_choices(value, 'Location'), project, location_asset).then(lambda value: continuity_asset_choices(value, 'Prop'), project, prop_assets).then(cast_style_workspace_html, project, cast_style_workspace)
        continuity_save_button.click(scene_continuity_rows, project, scene_continuity_outputs).then(scene_continuity_choices, project, scene_continuity_scene)
        scene_continuity_scene.change(scene_continuity_state, [project, scene_continuity_scene], [scene_continuity_location, scene_continuity_props, scene_continuity_status])
        scene_continuity_apply_button.click(
            guard(apply_scene_continuity_assets),
            [project, scene_continuity_scene, scene_continuity_location, scene_continuity_props],
            scene_continuity_outputs,
        ).then(lambda value: scene_continuity_choices(value), project, scene_continuity_scene).then(lambda value, scene: scene_continuity_state(value, scene), [project, scene_continuity_scene], [scene_continuity_location, scene_continuity_props, scene_continuity_status]).then(cast_style_workspace_html, project, cast_style_workspace).then(guard(board), [project, selected], board_outputs)
        draft_screenplay_queue_button.click(guard(draft_script_queue), [project, queue_coverage], [status, queue_table]).then(guard(board), [project, selected], board_outputs).then(queue_preflight, [project, batch_scope, batch_scene], [queue_preflight_table, queue_preflight_status])
        plan_button.click(guard(create_story_plan), [project, plan_premise, plan_target], [status, story_plan_preview, queue_table, beat_table]).then(guard(board), [project, selected], board_outputs).then(queue_preflight, [project, batch_scope, batch_scene], [queue_preflight_table, queue_preflight_status])
        ai_plan_button.click(guard(draft_story_plan_with_ai), [project, plan_premise, plan_target, lmstudio_endpoint, lmstudio_model], [status, story_plan_preview, queue_table, beat_table]).then(guard(board), [project, selected], board_outputs).then(queue_preflight, [project, batch_scope, batch_scene], [queue_preflight_table, queue_preflight_status])
        blueprint_button.click(
             guard(lambda *args: build_episode_blueprint_with_ai(*args, ai_coverage=True)),
             [project, plan_premise, plan_target, lmstudio_endpoint, lmstudio_model, queue_coverage],
             [screenplay_status, story_plan_preview, screenplay_text, screenplay_scene_table, queue_table, beat_table],
        ).then(guard(board), [project, selected], board_outputs).then(screenplay_scene_options, project, coverage_scene).then(
            queue_preflight, [project, batch_scope, batch_scene], [queue_preflight_table, queue_preflight_status]
        ).then(cast_ai_state, project, [cast_ai_table, cast_ai_status]).then(
            load_visual_bible, project, [bible_tone, bible_palette, bible_camera, bible_continuity]
        ).then(story_package_card_html, project, story_package_card).then(story_package_preview_html, project, story_package_preview).then(home_view, project, home_outputs).then(
            dashboard, project, dashboard_outputs
        ).then(workflow_map, project, workflow_outputs).then(workflow_canvas_html, project, workflow_canvas).then(
            guided_generation_state, project, guided_generation_outputs
        ).then(guided_generation_options_state, project, guided_generation_options_outputs)
        generate_episode_button.click(
            guided_generate_episode,
            [project, guided_storyboard_toggle, guided_visual_review_toggle],
            [guided_generation_status, final, download],
            concurrency_limit=1,
        ).then(batch_history, project, [batch_history_table, batch_history_status]).then(
            export_preflight, project, [export_preflight_table, export_preflight_status]
        ).then(delivery_manifest_state, project, [manifest_file, manifest_status]
        ).then(edit_list_state, project, [edit_list_file, edit_list_status]
        ).then(delivery_package_state, project, [delivery_package_file, delivery_package_status]
        ).then(dashboard, project, dashboard_outputs).then(home_view, project, home_outputs).then(
            guided_generation_state, project, guided_generation_outputs
        ).then(guided_generation_options_state, project, guided_generation_options_outputs
        ).then(production_pipeline_resume_state, project, production_resume_status)
        approve_story_button.click(
            guard(approve_story_package),
            project,
            [story_package_card, story_approval_status],
        ).then(home_view, project, home_outputs).then(episode_library_cards_html, project, home_library_cards).then(
            guided_generation_state, project, guided_generation_outputs
        ).then(guided_generation_options_state, project, guided_generation_options_outputs)
        approve_cast_style_button.click(
            guard(approve_cast_style),
            project,
            [cast_style_card, cast_style_approval_status],
        ).then(cast_style_workspace_html, project, cast_style_workspace).then(home_view, project, home_outputs).then(episode_library_cards_html, project, home_library_cards).then(
            guided_generation_state, project, guided_generation_outputs
        ).then(guided_generation_options_state, project, guided_generation_options_outputs)
        approve_cut_button.click(
            guard(approve_cut),
            project,
            [review_issue_queue, cut_approval_status],
        ).then(review_issue_choices, project, review_issue_selector).then(home_view, project, home_outputs).then(workflow_map, project, workflow_outputs).then(
            workflow_canvas_html, project, workflow_canvas
        )
        resolve_review_issue_button.click(
            guard(resolve_review_issue),
            [project, review_issue_selector, review_issue_action],
            [review_issue_action_status, selected, review_tools_style, review_tools_column],
        ).then(review_issue_queue_html, project, review_issue_queue).then(
            review_issue_choices, project, review_issue_selector
        ).then(cut_approval_status_text, project, cut_approval_status).then(home_view, project, home_outputs)
        ai_queue_button.click(guard(draft_queue_with_ai), [project, lmstudio_endpoint, lmstudio_model], [status, story_plan_preview, queue_table, beat_table]).then(guard(board), [project, selected], board_outputs).then(queue_preflight, [project, batch_scope, batch_scene], [queue_preflight_table, queue_preflight_status])
        draft_queue_button.click(guard(draft_story_queue), [project, queue_coverage], [status, story_plan_preview, queue_table, beat_table]).then(guard(board), [project, selected], board_outputs).then(queue_preflight, [project, batch_scope, batch_scene], [queue_preflight_table, queue_preflight_status])
        save_beats_button.click(guard(save_story_plan), [project, beat_table], [status, story_plan_preview, beat_table, queue_table]).then(guard(board), [project, selected], board_outputs).then(queue_preflight, [project, batch_scope, batch_scene], [queue_preflight_table, queue_preflight_status])
        check_continuity_button.click(guard(continuity_report), project, continuity_output)
        ai_continuity_button.click(guard(ai_continuity_report), [project, lmstudio_endpoint, lmstudio_model], continuity_output)
        cancel_queue_button.click(request_batch_cancel, outputs=status)
        pause_queue_button.click(request_batch_pause, outputs=status)
        resume_queue_button.click(request_batch_resume, outputs=status)
        dialogue_audio_preflight_button.click(dialogue_audio_preflight, [project, dialogue_audio_scope], [dialogue_audio_preflight_table, dialogue_audio_batch_status])
        dialogue_audio_scope.change(dialogue_audio_preflight, [project, dialogue_audio_scope], [dialogue_audio_preflight_table, dialogue_audio_batch_status])
        cancel_dialogue_audio_button.click(request_batch_cancel, outputs=dialogue_audio_batch_status)
        pause_dialogue_audio_button.click(request_batch_pause, outputs=dialogue_audio_batch_status)
        resume_dialogue_audio_button.click(request_batch_resume, outputs=dialogue_audio_batch_status)
        generate_dialogue_audio_button.click(
            generate_all_dialogue_audio_live,
            [project, dialogue_audio_scope],
            [queue_table, dialogue_audio_batch_status],
            concurrency_limit=1,
        ).then(batch_history, project, [batch_history_table, batch_history_status]).then(export_preflight, project, [export_preflight_table, export_preflight_status]).then(
            dashboard, project, dashboard_outputs
        )
        storyboard_preflight_button.click(
            storyboard_preflight,
            [project, storyboard_scope, comfy_endpoint, comfy_checkpoint, comfy_identity_mode],
            [storyboard_preflight_table, storyboard_batch_status],
        )
        storyboard_scope.change(
            storyboard_preflight,
            [project, storyboard_scope, comfy_endpoint, comfy_checkpoint, comfy_identity_mode],
            [storyboard_preflight_table, storyboard_batch_status],
        )
        generate_storyboards_button.click(
            generate_storyboards_live,
            [project, storyboard_scope, comfy_endpoint, comfy_checkpoint, comfy_identity_mode],
            [storyboard_preflight_table, storyboard_batch_status],
            concurrency_limit=1,
        ).then(guard(build_storyboard), project, [storyboard, storyboard_status]).then(batch_history, project, [batch_history_table, batch_history_status])
        storyboard_pause_button.click(request_batch_pause, outputs=storyboard_batch_status)
        storyboard_resume_button.click(request_batch_resume, outputs=storyboard_batch_status)
        storyboard_cancel_button.click(request_batch_cancel, outputs=storyboard_batch_status)
        queue_preflight_button.click(queue_preflight, [project, batch_scope, batch_scene], [queue_preflight_table, queue_preflight_status]).then(batch_history, project, [batch_history_table, batch_history_status])
        batch_scope.change(queue_preflight, [project, batch_scope, batch_scene], [queue_preflight_table, queue_preflight_status]).then(batch_history, project, [batch_history_table, batch_history_status])
        batch_scene.change(queue_preflight, [project, batch_scope, batch_scene], [queue_preflight_table, queue_preflight_status]).then(batch_history, project, [batch_history_table, batch_history_status])
        export_preflight_button.click(export_preflight, project, [export_preflight_table, export_preflight_status])
        recover_button.click(guard(recover_interrupted), project, [status, queue_table]).then(guard(board), [project, selected], board_outputs).then(queue_preflight, [project, batch_scope, batch_scene], [queue_preflight_table, queue_preflight_status]).then(batch_history, project, [batch_history_table, batch_history_status])
        workflow_save.click(guard(save_workflow), [project, render_resolution, render_profile, render_steps], workflow_status).then(guard(load_workflow), project, [render_resolution, render_profile, render_steps])
        load_queue_button.click(guard(open_queue_shot), [project, queue_shot], [status, selected]).then(storyboard_state, [project, selected], [shot_storyboard_frame, shot_storyboard_status])
        render_next_button.click(generate_next_live, project, [player, status], concurrency_limit=1).then(guard(board), [project, selected], board_outputs).then(guard(take_choices), [project, selected], takes).then(take_review_state, [project, selected, takes], [take_rating, take_review_notes])
        render_all_button.click(generate_all_live, [project, batch_scope, batch_scene], [player, status], concurrency_limit=1).then(guard(board), [project, selected], board_outputs).then(queue_preflight, [project, batch_scope, batch_scene], [queue_preflight_table, queue_preflight_status]).then(export_preflight, project, [export_preflight_table, export_preflight_status]).then(batch_history, project, [batch_history_table, batch_history_status]).then(guard(take_choices), [project, selected], takes).then(take_review_state, [project, selected, takes], [take_rating, take_review_notes]).then(guard(build_storyboard), project, [storyboard, storyboard_status]).then(guard(build_cut_timeline), project, [timeline, timeline_status]).then(cut_timeline_table_state, project, timeline_table_outputs)
        cast_save.click(guard(save_cast), [project, cast_name, appearance, voice, cast_image, cast_selected, cast_voice_id, cast_extra_images], [status, cast_gallery]).then(guard(board), [project, selected], board_outputs).then(cast_style_workspace_html, project, cast_style_workspace)
        cast_selected.change(guard(load_cast), [project, cast_selected], [cast_name, appearance, voice, cast_image, cast_voice_id, cast_gallery])
        cast_ai_button.click(
            guard(extract_cast_with_ai),
            [project, lmstudio_endpoint, lmstudio_model],
            [cast_ai_status, cast_ai_table],
        ).then(guard(board), [project, selected], board_outputs)
        comfy_checkpoints_button.click(comfyui_checkpoint_choices, [comfy_endpoint, comfy_checkpoint], [comfy_checkpoint, comfy_status])
        comfy_save_button.click(guard(save_comfyui_settings), [project, comfy_endpoint, comfy_checkpoint, comfy_identity_mode], comfy_status)
        comfy_generate_button.click(
            guard(generate_character_reference),
            [project, cast_selected, comfy_prompt, comfy_negative, comfy_endpoint, comfy_checkpoint, comfy_width, comfy_height, comfy_seed, comfy_primary, comfy_identity_mode],
            [comfy_status, cast_image, cast_gallery],
        ).then(guard(board), [project, selected], board_outputs)
        shot_storyboard_generate_button.click(
            guard(generate_shot_storyboard),
            [project, selected, comfy_endpoint, comfy_checkpoint, comfy_identity_mode],
            [shot_storyboard_status, shot_storyboard_frame],
        ).then(guard(build_storyboard), project, [storyboard, storyboard_status])
        voice_generate_button.click(
            guard(generate_character_voice),
            [project, cast_selected, voice_mode, voice_text, voice_language, voice_instruction, voice_model_ref, voice_reference_audio, voice_reference_text, voice_x_vector, voice_allow_download],
            [voice_status, voice_preview],
        ).then(guard(board), [project, selected], board_outputs).then(dialogue_audio_preflight, [project, dialogue_audio_scope], [dialogue_audio_preflight_table, dialogue_audio_batch_status])
        generate_line_audio_button.click(
            guard(generate_shot_dialogue_audio),
            [project, selected],
            dialogue_audio_outputs,
        ).then(guard(board), [project, selected], board_outputs)
        save_shot_sound_effect_button.click(
            guard(save_shot_sound_effect),
            [project, selected, shot_sound_effect_upload, shot_sound_effect_gain, shot_sound_effect_loop],
            sound_effect_outputs,
        ).then(guard(board), [project, selected], board_outputs).then(shot_preflight, [project, selected], [preflight_table, preflight_status]).then(export_preflight, project, [export_preflight_table, export_preflight_status])
        clear_shot_sound_effect_button.click(
            guard(lambda value, key, gain, loop: save_shot_sound_effect(value, key, None, gain, loop)),
            [project, selected, shot_sound_effect_gain, shot_sound_effect_loop],
            sound_effect_outputs,
        ).then(guard(board), [project, selected], board_outputs).then(shot_preflight, [project, selected], [preflight_table, preflight_status]).then(export_preflight, project, [export_preflight_table, export_preflight_status])
        transcribe_button.click(
            guard(transcribe_shot),
            [project, selected, whisper_model_ref, whisper_language, whisper_allow_download],
            transcript_outputs,
        ).then(guard(board), [project, selected], board_outputs)
        save.click(guard(save_shot), [project, selected, character, action, dialogue, framing, motion, light, location, seconds, seed, reference, notes, reference_choice, lens, depth, ending_reference, include_in_cut, speaker, camera_height, focus_mode, aperture], [status, prompt_preview, active]).then(guard(board), [project, active], board_outputs).then(guard(select_shot), [project, selected], editor_outputs).then(camera_preview_html, camera_preview_inputs, camera_preview).then(dialogue_audio_state, [project, selected], dialogue_audio_outputs).then(load_shot_sound_effect, [project, selected], sound_effect_outputs).then(transcript_state, [project, selected], transcript_outputs).then(guard(reference_options), [project, character, selected], reference_choice).then(guard(take_choices), [project, selected], takes).then(build_take_board, [project, selected], [take_board, take_board_status]).then(take_review_state, [project, selected, takes], [take_rating, take_review_notes]).then(shot_preflight, [project, selected], [preflight_table, preflight_status]).then(media_summary, [project, selected, takes], media_status).then(dialogue_audio_preflight, [project, dialogue_audio_scope], [dialogue_audio_preflight_table, dialogue_audio_batch_status])
        preflight_button.click(shot_preflight, [project, selected], [preflight_table, preflight_status])
        apply_template_button.click(apply_template, shot_template, [framing, motion, light, lens, depth]).then(camera_controls_for_template, shot_template, [camera_height, focus_mode, aperture]).then(camera_preview_html, camera_preview_inputs, camera_preview)
        save_preset_button.click(guard(save_camera_preset), [project, preset_name, shot_template, framing, motion, light, lens, depth, seconds, camera_height, focus_mode, aperture], [preset_status, saved_preset])
        apply_saved_preset_button.click(guard(apply_camera_preset), [project, saved_preset], [shot_template, framing, motion, light, lens, depth, seconds, preset_status]).then(camera_preset_camera_fields, [project, saved_preset], [camera_height, focus_mode, aperture]).then(camera_preview_html, camera_preview_inputs, camera_preview)
        ai_shot_button.click(guard(draft_shot_with_ai), [project, selected, character, location, lmstudio_endpoint, lmstudio_model], [action, dialogue, notes, status])
        selected.change(lambda key:key, selected, active).then(select_shot, [project, selected], editor_outputs).then(camera_preview_html, camera_preview_inputs, camera_preview).then(shot_strip_html, [project, selected], shot_strip).then(dialogue_audio_state, [project, selected], dialogue_audio_outputs).then(load_shot_sound_effect, [project, selected], sound_effect_outputs).then(transcript_state, [project, selected], transcript_outputs).then(reference_options, [project, character, selected], reference_choice).then(take_choices, [project, selected], takes).then(build_take_board, [project, selected], [take_board, take_board_status]).then(take_review_state, [project, selected, takes], [take_rating, take_review_notes]).then(visual_review_state, [project, selected, takes], [visual_review_status, visual_review_output]).then(shot_preflight, [project, selected], [preflight_table, preflight_status]).then(media_summary, [project, selected, takes], media_status).then(storyboard_state, [project, selected], [shot_storyboard_frame, shot_storyboard_status]).then(continuity_asset_state, [project, selected], [location_asset, prop_assets, continuity_apply_status])
        for camera_control in camera_preview_inputs:
            camera_control.change(camera_preview_html, camera_preview_inputs, camera_preview)
        continuity_apply_button.click(
            guard(apply_continuity_assets),
            [project, selected, location_asset, prop_assets],
            continuity_apply_status,
        ).then(guard(board), [project, selected], board_outputs).then(guard(select_shot), [project, selected], editor_outputs).then(storyboard_state, [project, selected], [shot_storyboard_frame, shot_storyboard_status])
        shot_search.change(refresh_shot_browser, [project, shot_search, shot_filter, selected, scene_filter], shot_browser_outputs).then(dialogue_audio_state, [project, selected], dialogue_audio_outputs).then(load_shot_sound_effect, [project, selected], sound_effect_outputs).then(transcript_state, [project, selected], transcript_outputs)
        scene_filter.change(refresh_shot_browser, [project, shot_search, shot_filter, selected, scene_filter], shot_browser_outputs).then(dialogue_audio_state, [project, selected], dialogue_audio_outputs).then(load_shot_sound_effect, [project, selected], sound_effect_outputs).then(transcript_state, [project, selected], transcript_outputs)
        shot_filter.change(refresh_shot_browser, [project, shot_search, shot_filter, selected, scene_filter], shot_browser_outputs).then(dialogue_audio_state, [project, selected], dialogue_audio_outputs).then(load_shot_sound_effect, [project, selected], sound_effect_outputs).then(transcript_state, [project, selected], transcript_outputs)
        # This is a read-only lookup. Keep it outside the write lock so the
        # initial board can populate the cast dropdown without a startup race.
        character.change(reference_options, [project, character, selected], reference_choice).then(speaker_options, [project, character, selected], speaker)
        takes.change(guard(show_take), [project, selected, takes], player).then(take_review_state, [project, selected, takes], [take_rating, take_review_notes]).then(visual_review_state, [project, selected, takes], [visual_review_status, visual_review_output]).then(media_summary, [project, selected, takes], media_status)
        save_take_review_button.click(guard(save_take_review), [project, selected, takes, take_rating, take_review_notes], status).then(guard(take_choices), [project, selected], takes).then(guard(build_take_board), [project, selected], [take_board, take_board_status]).then(visual_review_state, [project, selected, takes], [visual_review_status, visual_review_output]).then(review_issue_queue_html, project, review_issue_queue).then(review_issue_choices, project, review_issue_selector).then(cut_approval_status_text, project, cut_approval_status).then(home_view, project, home_outputs)
        visual_review_button.click(ai_visual_review_live, [project, selected, takes, lmstudio_endpoint, lmstudio_model, visual_review_focus], [visual_review_status, visual_review_output], concurrency_limit=1).then(guard(build_take_board), [project, selected], [take_board, take_board_status]).then(review_issue_queue_html, project, review_issue_queue).then(review_issue_choices, project, review_issue_selector).then(cut_approval_status_text, project, cut_approval_status)
        visual_review_batch_preflight_button.click(visual_review_preflight, [project, visual_review_scope, lmstudio_endpoint, lmstudio_model], [visual_review_batch_table, visual_review_batch_status])
        visual_review_scope.change(visual_review_preflight, [project, visual_review_scope, lmstudio_endpoint, lmstudio_model], [visual_review_batch_table, visual_review_batch_status])
        visual_review_batch_button.click(
            generate_all_visual_reviews_live,
            [project, visual_review_scope, lmstudio_endpoint, lmstudio_model, visual_review_focus],
            [visual_review_batch_table, visual_review_batch_status],
            concurrency_limit=1,
        ).then(batch_history, project, [batch_history_table, batch_history_status]).then(guard(build_take_board), [project, selected], [take_board, take_board_status]).then(review_issue_queue_html, project, review_issue_queue).then(review_issue_choices, project, review_issue_selector).then(cut_approval_status_text, project, cut_approval_status)
        visual_review_batch_pause_button.click(request_batch_pause, outputs=visual_review_batch_status)
        visual_review_batch_resume_button.click(request_batch_resume, outputs=visual_review_batch_status)
        visual_review_batch_cancel_button.click(request_batch_cancel, outputs=visual_review_batch_status)
        compare_takes.click(guard(build_take_board), [project, selected], [take_board, take_board_status])
        capture_frame_button.click(guard(capture_take_frame), [project, selected, takes, character, capture_frame], [status, cast_gallery])
        new.click(lambda: (gr.Dropdown(value=None), gr.Dropdown(choices=[], value=None), *new_shot_values()), outputs=[selected, reference_choice, *editor_outputs]).then(lambda: (None, 'Native LTX audio is selected.', 'No Whisper transcript saved for this shot.', '', gr.Dropdown(choices=[], value=None), None, '', gr.Dropdown(choices=list(TAKE_RATINGS), value='Unrated'), '', [], 'Select a saved shot before running render preflight.', 'Choose a rendered take to inspect its media facts.'), outputs=[line_audio_preview, line_audio_status, transcript_status, transcript_preview, takes, take_board, take_board_status, take_rating, take_review_notes, preflight_table, preflight_status, media_status]).then(lambda: (None, 'Select a saved shot to review or generate a storyboard still.'), outputs=[shot_storyboard_frame, shot_storyboard_status]).then(lambda: (None, -12.0, False, 'No shot sound effect saved. Native LTX or Qwen3-TTS audio will be preserved.'), outputs=sound_effect_outputs).then(lambda: (gr.Dropdown(choices=[], value=None), gr.Dropdown(choices=[], value=[], multiselect=True), 'Save the shot before assigning continuity assets.'), outputs=[location_asset, prop_assets, continuity_apply_status])
        new.click(camera_preview_html, camera_preview_inputs, camera_preview)
        duplicate.click(guard(duplicate_shot), [project, selected], [status, active]).then(guard(board), [project, active], board_outputs)
        archive.click(guard(toggle_shot_archive), [project, selected], [status, active]).then(guard(board), [project, active], board_outputs).then(refresh_shot_browser, [project, shot_search, shot_filter, active, scene_filter], shot_browser_outputs).then(dialogue_audio_state, [project, active], dialogue_audio_outputs).then(queue_preflight, [project, batch_scope, batch_scene], [queue_preflight_table, queue_preflight_status])
        carry.click(guard(use_previous_ending_frame), [project, selected], [status, active]).then(guard(board), [project, active], board_outputs).then(select_shot, [project, active], editor_outputs).then(dialogue_audio_state, [project, active], dialogue_audio_outputs).then(load_shot_sound_effect, [project, active], sound_effect_outputs).then(reference_options, [project, character, active], reference_choice).then(take_choices, [project, active], takes).then(build_take_board, [project, active], [take_board, take_board_status]).then(take_review_state, [project, active, takes], [take_rating, take_review_notes])
        earlier.click(guard(lambda value,key:move_shot(value,key,-1)), [project, selected], status).then(guard(board), [project, selected], board_outputs)
        later.click(guard(lambda value,key:move_shot(value,key,1)), [project, selected], status).then(guard(board), [project, selected], board_outputs)
        use.click(guard(use_take), [project, selected, takes], status).then(guard(board), [project, selected], board_outputs).then(guard(select_shot), [project, selected], editor_outputs).then(dialogue_audio_state, [project, selected], dialogue_audio_outputs).then(load_shot_sound_effect, [project, selected], sound_effect_outputs).then(guard(reference_options), [project, character, selected], reference_choice).then(guard(take_choices), [project, selected], takes).then(guard(build_take_board), [project, selected], [take_board, take_board_status]).then(take_review_state, [project, selected, takes], [take_rating, take_review_notes]).then(media_summary, [project, selected, takes], media_status)
        render.click(generate_live, [project, selected], [player, status], concurrency_limit=1).then(guard(board), [project, selected], board_outputs).then(shot_strip_html, [project, selected], shot_strip).then(export_preflight, project, [export_preflight_table, export_preflight_status]).then(review_issue_queue_html, project, review_issue_queue).then(review_issue_choices, project, review_issue_selector).then(cut_approval_status_text, project, cut_approval_status).then(export_delivery_card_html, project, export_delivery_card).then(guard(take_choices), [project, selected], takes).then(guard(build_take_board), [project, selected], [take_board, take_board_status]).then(take_review_state, [project, selected, takes], [take_rating, take_review_notes]).then(shot_preflight, [project, selected], [preflight_table, preflight_status]).then(media_summary, [project, selected, takes], media_status).then(guard(build_storyboard), project, [storyboard, storyboard_status]).then(guard(build_cut_timeline), project, [timeline, timeline_status]).then(cut_timeline_table_state, project, timeline_table_outputs)
        generate_variants_button.click(
            generate_variants_live,
            [project, selected, variant_count],
            [player, variant_batch_status],
            concurrency_limit=1,
        ).then(guard(board), [project, selected], board_outputs).then(shot_strip_html, [project, selected], shot_strip).then(guard(take_choices), [project, selected], takes).then(guard(build_take_board), [project, selected], [take_board, take_board_status]).then(take_review_state, [project, selected, takes], [take_rating, take_review_notes]).then(batch_history, project, [batch_history_table, batch_history_status]).then(shot_preflight, [project, selected], [preflight_table, preflight_status])
        variant_pause_button.click(request_batch_pause, outputs=variant_batch_status)
        variant_resume_button.click(request_batch_resume, outputs=variant_batch_status)
        variant_cancel_button.click(request_batch_cancel, outputs=variant_batch_status)
        storyboard_button.click(guard(build_storyboard), project, [storyboard, storyboard_status])
        timeline_button.click(guard(build_cut_timeline), project, [timeline, timeline_status]).then(cut_timeline_table_state, project, timeline_table_outputs)
        load_timeline_table_button.click(cut_timeline_table_state, project, timeline_table_outputs)
        save_timeline_button.click(guard(save_cut_timeline), [project, timeline_table], [timeline_table, timeline_table_status]).then(guard(build_cut_timeline), project, [timeline, timeline_status]).then(cut_timeline_table_state, project, timeline_table_outputs).then(ai_cut_plan_state, project, [ai_cut_table, ai_cut_status, ai_cut_summary])
        ai_cut_plan_button.click(guard(draft_ai_cut_plan), [project, lmstudio_endpoint, lmstudio_model], [ai_cut_status, ai_cut_table, ai_cut_summary])
        ai_cut_apply_button.click(guard(apply_ai_cut_plan), project, ai_cut_status).then(guard(board), [project, selected], board_outputs).then(guard(build_cut_timeline), project, [timeline, timeline_status]).then(cut_timeline_table_state, project, timeline_table_outputs).then(ai_cut_plan_state, project, [ai_cut_table, ai_cut_status, ai_cut_summary])
        backup_button.click(guard(export_project_bundle), project, [backup_file, backup_status])
        refresh_revisions_button.click(revision_choices, [project, revision_selector], revision_selector)
        restore_revision_button.click(
            guard(restore_revision),
            [project, revision_selector],
            [revision_selector, revision_status],
        ).then(guard(board), [project, selected], board_outputs).then(
            guard(build_cut_timeline), project, [timeline, timeline_status]
        ).then(cut_timeline_table_state, project, timeline_table_outputs).then(
            queue_preflight, [project, batch_scope, batch_scene], [queue_preflight_table, queue_preflight_status]
        ).then(export_preflight, project, [export_preflight_table, export_preflight_status]
        ).then(dashboard, project, dashboard_outputs)
        assemble.click(guard(export), [project, export_profile, export_subtitles], [final, download, status]).then(delivery_manifest_state, project, [manifest_file, manifest_status]).then(edit_list_state, project, [edit_list_file, edit_list_status]).then(delivery_package_state, project, [delivery_package_file, delivery_package_status]).then(latest_backup_state, project, [backup_file, backup_status]).then(export_preflight, project, [export_preflight_table, export_preflight_status]).then(export_delivery_card_html, project, export_delivery_card).then(review_issue_queue_html, project, review_issue_queue).then(review_issue_choices, project, review_issue_selector).then(cut_approval_status_text, project, cut_approval_status).then(home_view, project, home_outputs)
        delivery_package_button.click(guard(export_delivery_package), project, [delivery_package_file, delivery_package_status])
        production_stop_button.click(request_batch_cancel, outputs=production_status)
        production_pause_button.click(request_batch_pause, outputs=production_status)
        production_resume_button.click(request_batch_resume, outputs=production_status)
        save_audio_bed_button.click(
            guard(save_audio_bed),
            [project, audio_bed_upload, audio_bed_gain, audio_bed_loop],
            [audio_bed_status, audio_bed_upload, audio_bed_gain],
        ).then(export_preflight, project, [export_preflight_table, export_preflight_status])
        clear_audio_bed_button.click(
            guard(lambda value, gain, loop: save_audio_bed(value, None, gain, loop)),
            [project, audio_bed_gain, audio_bed_loop],
            [audio_bed_status, audio_bed_upload, audio_bed_gain],
        ).then(export_preflight, project, [export_preflight_table, export_preflight_status])
        production_run_button.click(
            production_pipeline_live,
            [project, production_scope, production_generate_dialogue, export_profile, export_subtitles, production_scene, production_generate_storyboards, production_storyboard_scope, comfy_endpoint, comfy_checkpoint, comfy_identity_mode],
            [production_status, final, download],
            concurrency_limit=1,
        ).then(batch_history, project, [batch_history_table, batch_history_status]).then(
            export_preflight, project, [export_preflight_table, export_preflight_status]
        ).then(delivery_manifest_state, project, [manifest_file, manifest_status]
        ).then(edit_list_state, project, [edit_list_file, edit_list_status]
        ).then(delivery_package_state, project, [delivery_package_file, delivery_package_status]
        ).then(dashboard, project, dashboard_outputs).then(benchmark_snapshot, project, benchmark_outputs).then(provider_benchmark_snapshot, project, provider_benchmark_outputs).then(production_pipeline_resume_state, project, production_resume_status)
        production_resume_button.click(
            resume_production_pipeline,
            project,
            [production_status, final, download],
            concurrency_limit=1,
        ).then(batch_history, project, [batch_history_table, batch_history_status]).then(
            export_preflight, project, [export_preflight_table, export_preflight_status]
        ).then(delivery_manifest_state, project, [manifest_file, manifest_status]
        ).then(edit_list_state, project, [edit_list_file, edit_list_status]
        ).then(delivery_package_state, project, [delivery_package_file, delivery_package_status]
        ).then(dashboard, project, dashboard_outputs).then(benchmark_snapshot, project, benchmark_outputs).then(provider_benchmark_snapshot, project, provider_benchmark_outputs).then(production_pipeline_resume_state, project, production_resume_status)
    return app


if __name__ == '__main__':
    build_ui().queue(default_concurrency_limit=1).launch(server_name='127.0.0.1', server_port=int(os.environ.get('DRAMA_STUDIO_PORT', '7862')),
        inbrowser=False, allowed_paths=[str(core.EPISODES_ROOT)], show_error=True)
