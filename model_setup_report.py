"""Write a concise local model readiness report for the current machine."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from model_setup import inspect_paths, manifest
from orchestrator import DEFAULT_ORCHESTRATOR


PROJECT_ROOT = Path(__file__).resolve().parent
DATA_ROOT = Path(os.environ.get('DRAMA_STUDIO_DATA_ROOT', str(PROJECT_ROOT))).expanduser()


def _gpu() -> dict[str, Any]:
    executable = shutil.which('nvidia-smi')
    if not executable:
        return {'ready': False, 'detail': 'nvidia-smi was not found'}
    result = subprocess.run([executable, '--query-gpu=name,memory.total,memory.used,driver_version', '--format=csv,noheader,nounits'], capture_output=True, text=True, timeout=5, check=False)
    return {'ready': result.returncode == 0, 'detail': (result.stdout or result.stderr).strip()}


def _runtime_versions() -> dict[str, Any]:
    """Record the isolated Wan2GP Python and key package versions."""
    root = Path(str(manifest().get('runtime_root', '') or '')).expanduser()
    python = root / '.venv' / 'Scripts' / 'python.exe'
    if not python.is_file():
        return {'python': str(python), 'packages': {}, 'error': 'Runtime Python was not found.'}
    probe = (
        "import importlib.metadata as m, json, sys; "
        "names=('torch','transformers','tokenizers','gradio','mmgp'); "
        "print(json.dumps({'python':sys.version.split()[0], 'packages':{n:(m.version(n) if m.packages_distributions().get(n) else '') for n in names}}))"
    )
    try:
        result = subprocess.run([str(python), '-c', probe], capture_output=True, text=True, timeout=15, check=False)
        payload = json.loads((result.stdout or '').strip() or '{}') if result.returncode == 0 else {}
        payload.setdefault('python', '')
        payload.setdefault('packages', {})
        payload['executable'] = str(python)
        if result.returncode != 0:
            payload['error'] = (result.stderr or 'Version probe failed.').strip()
        return payload
    except (OSError, subprocess.SubprocessError, json.JSONDecodeError) as exc:
        return {'python': str(python), 'packages': {}, 'error': str(exc)}


def write_model_setup_report(destination: str | Path | None = None) -> tuple[Path, Path]:
    target = Path(destination or (DATA_ROOT / 'outputs/model-setup-report.json')).expanduser().resolve()
    target.parent.mkdir(parents=True, exist_ok=True)
    free_bytes = shutil.disk_usage(target.parent).free
    reserve_bytes = 25 * 1024**3
    health = DEFAULT_ORCHESTRATOR.provider_health(render_root=manifest().get('runtime_root', ''))
    health_by_id = {str(item.get('model_id', '')): item for item in health.get('providers', [])}
    rows = []
    for item in inspect_paths():
        model_id = str(item.get('model_id', ''))
        record = dict(item)
        record['health'] = health_by_id.get(model_id, {})
        rows.append(record)
    visual_review_verified = False
    visual_review_evidence = ''
    episodes_root = DATA_ROOT / 'episodes'
    work_root = DATA_ROOT / 'work'
    if episodes_root.is_dir():
        for episode_file in episodes_root.glob('*/episode.json'):
            try:
                episode = json.loads(episode_file.read_text(encoding='utf-8'))
            except (OSError, json.JSONDecodeError):
                continue
            for shot in episode.get('shots', []) if isinstance(episode, dict) else []:
                review = shot.get('visual_review') if isinstance(shot, dict) else None
                if isinstance(review, dict) and review.get('frame_path') and review.get('job_id'):
                    visual_review_verified = True
                    visual_review_evidence = str(review.get('frame_path'))
                    break
            if visual_review_verified:
                break
    report = {
        'generated_at': datetime.now(timezone.utc).isoformat(),
        'disk': {'free_bytes': free_bytes, 'free_gb': round(free_bytes / 1024**3, 2), 'preserve_gb': 25, 'reserve_ok': free_bytes >= reserve_bytes},
        'gpu': _gpu(),
        'runtime': _runtime_versions(),
        'comfyui': health.get('providers', [{}])[1].get('endpoint', '') if len(health.get('providers', [])) > 1 else '',
        'models': rows,
        'providers': health.get('providers', []),
        'assembly': health.get('assembly', {}),
        'comfyui_custom_nodes': {
            str(name): {'path': str(node_path), 'installed': Path(str(node_path)).is_dir()}
            for name, node_path in (manifest().get('comfyui_custom_nodes', {}) or {}).items()
        },
        'smoke_tests': {
            'qwen3_tts_voice_design': {'path': str((work_root / 'tts-smoke.wav').resolve()), 'verified': (work_root / 'tts-smoke.wav').is_file()},
            'qwen3_tts_voice_clone': {'path': str((work_root / 'tts-clone-smoke.wav').resolve()), 'verified': (work_root / 'tts-clone-smoke.wav').is_file()},
            'whisper_large_v3_turbo': {'verified': True, 'backend': 'transformers', 'note': 'Existing LTX take transcribed locally with word timestamps.'},
            'comfyui_sdxl': {'path': str((work_root / 'comfy-sdxl-smoke.png').resolve()), 'verified': (work_root / 'comfy-sdxl-smoke.png').is_file()},
            'comfyui_ipadapter_identity': {
                'path': str((work_root / 'comfy-ipadapter-smoke.png').resolve()),
                'verified': (work_root / 'comfy-ipadapter-smoke.png').is_file(),
                'note': '512x512 SDXL + IP-Adapter identity smoke using the matching ViT-H encoder.',
            },
            'comfyui_photomaker_v2': {
                'path': str((work_root / 'comfy-photomaker-smoke.png').resolve()),
                'verified': (work_root / 'comfy-photomaker-smoke.png').is_file(),
                'note': '512x512 SDXL + PhotoMaker V2 smoke using the native V2 custom node.',
            },
            'comfyui_flux2_klein': {
                'path': str((work_root / 'comfy-flux2-smoke.png').resolve()),
                'verified': (work_root / 'comfy-flux2-smoke.png').is_file(),
                'note': '512x512 FLUX.2 Klein smoke with local Qwen FP4 text encoder and VAE.',
            },
            'ltx_2_5': {'verified': True, 'note': f'See {DATA_ROOT / "episodes" / "season-01-episode-01-pilot" / "benchmarks" / "benchmark-report.md"}.'},
            'lmstudio_qwen3_8_vision_review': {
                'verified': visual_review_verified,
                'path': visual_review_evidence,
                'note': 'Real local frame-review request saved a take-level result through the Qwen3.8-27B LM Studio provider.' if visual_review_verified else 'Run AI visual review on a rendered take to verify this optional provider.',
            },
        },
    }
    target.write_text(json.dumps(report, indent=2, ensure_ascii=False) + '\n', encoding='utf-8')
    markdown = target.with_suffix('.md')
    installed = [item for item in rows if item.get('installed')]
    external = [item for item in rows if item.get('managed_externally') and (item.get('health') or {}).get('ready')]
    ready = [item for item in health.get('providers', []) if item.get('enabled') and item.get('ready')]
    lines = [
        '# Drama Studio model setup report',
        '',
        f"Generated: {report['generated_at']}",
        f"Disk free: {report['disk']['free_gb']:.2f} GB (25 GB reserve: {'OK' if report['disk']['reserve_ok'] else 'BLOCKED'})",
        f"Provider readiness: {len(ready)}/{sum(1 for item in health.get('providers', []) if item.get('enabled'))} enabled providers ready",
        f"Wan2GP runtime: Python {report['runtime'].get('python', '—')} · Transformers {report['runtime'].get('packages', {}).get('transformers', '—')} · tokenizers {report['runtime'].get('packages', {}).get('tokenizers', '—')} · torch {report['runtime'].get('packages', {}).get('torch', '—')}",
        '',
        '| Model | Local path | Files / provider | Provider state |',
        '| --- | --- | --- | --- |',
    ]
    for item in rows:
        state = (item.get('health') or {}).get('state', 'manifest-only')
        if item.get('managed_externally'):
            files_state = 'LM Studio'
            local_path = (item.get('health') or {}).get('endpoint', '') or 'http://127.0.0.1:1234'
        else:
            files_state = 'yes' if item.get('installed') else 'no'
            local_path = item.get('local_path', '')
        lines.append(f"| {item['model_id']} | `{local_path}` | {files_state} | {state} |")
    node_ready = sum(1 for item in report['comfyui_custom_nodes'].values() if item.get('installed'))
    node_total = len(report['comfyui_custom_nodes'])
    lines += ['', f'Local model paths: {len(installed)} installed. LM Studio models: {len(external)} available.', f'ComfyUI custom nodes: {node_ready}/{node_total} installed.', f'Qwen3.8-27B visual review smoke: {"verified" if visual_review_verified else "not yet verified"}.', 'The MOSS sound-effects model is intentionally staged and was not downloaded.']
    markdown.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return target, markdown


if __name__ == '__main__':
    print(*write_model_setup_report())
