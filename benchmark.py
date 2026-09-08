"""Measured local-provider benchmark reports for Drama Studio episodes."""

from __future__ import annotations

import json
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import drama_studio as core
from orchestrator import atomic_write_json
from orchestrator import DEFAULT_ORCHESTRATOR
from provider_runtime import ProviderRuntime
from model_setup import manifest


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _gpu_snapshot() -> dict[str, Any]:
    executable = shutil.which("nvidia-smi")
    if not executable:
        return {"available": False, "detail": "nvidia-smi was not found on PATH."}
    try:
        result = subprocess.run(
            [executable, "--query-gpu=name,memory.total,memory.used,driver_version", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"available": False, "detail": str(exc)}
    detail = (result.stdout or result.stderr).strip()
    values = [item.strip() for item in detail.split(",", 3)] if result.returncode == 0 else []
    return {
        "available": bool(result.returncode == 0 and detail),
        "detail": detail,
        "name": values[0] if len(values) > 0 else "",
        "memory_total_mib": int(values[1]) if len(values) > 1 and values[1].isdigit() else None,
        "memory_used_mib": int(values[2]) if len(values) > 2 and values[2].isdigit() else None,
        "driver_version": values[3] if len(values) > 3 else "",
    }


def benchmark_providers(
    *,
    lmstudio_endpoint: str = '',
    comfyui_endpoint: str = '',
    render_root: str | Path | None = None,
) -> dict[str, Any]:
    """Measure every enabled local provider without starting a generation job.

    This is deliberately a readiness benchmark rather than a quality claim:
    it records the exact registry model, provider state, endpoint, probe time,
    and current hardware snapshot. Heavy renders remain in the episode media
    benchmark and are never started implicitly by this check.
    """
    resolved_root = Path(render_root or manifest().get('runtime_root', '') or core.RENDER_ROOT).expanduser()
    runtime = ProviderRuntime(render_root=resolved_root)
    rows: list[dict[str, Any]] = []
    for model in DEFAULT_ORCHESTRATOR.models(enabled_only=True):
        started = time.perf_counter()
        try:
            health = runtime.health(
                model,
                lmstudio_endpoint=lmstudio_endpoint,
                comfyui_endpoint=comfyui_endpoint,
                render_root=resolved_root,
            )
        except Exception as exc:  # a single optional provider must not hide the rest
            health = {
                'model_id': model.get('id', ''),
                'label': model.get('label', model.get('id', '')),
                'role': model.get('role', ''),
                'runtime': model.get('runtime', ''),
                'ready': False,
                'state': 'probe-error',
                'detail': str(exc),
                'endpoint': '',
                'loaded_models': [],
            }
        rows.append({
            'model_id': str(health.get('model_id', model.get('id', ''))),
            'label': str(health.get('label', model.get('label', model.get('id', '')))),
            'role': str(health.get('role', model.get('role', ''))),
            'runtime': str(health.get('runtime', model.get('runtime', ''))),
            'ready': bool(health.get('ready', False)),
            'state': str(health.get('state', 'unknown')),
            'detail': str(health.get('detail', '')),
            'endpoint': str(health.get('endpoint', '')),
            'loaded_models': list(health.get('loaded_models', []) or []),
            'probe_milliseconds': round((time.perf_counter() - started) * 1000, 2),
        })
    assembly_started = time.perf_counter()
    assembly = runtime.assembly_health(render_root=resolved_root)
    assembly['probe_milliseconds'] = round((time.perf_counter() - assembly_started) * 1000, 2)
    ready = sum(1 for row in rows if row['ready'])
    return {
        'schema_version': 1,
        'created_at': _now(),
        'hardware': _gpu_snapshot(),
        'runtime_root': str(resolved_root),
        'endpoints': {
            'lmstudio': str(lmstudio_endpoint or 'http://127.0.0.1:1234'),
            'comfyui': str(comfyui_endpoint or 'http://127.0.0.1:8188'),
        },
        'summary': {
            'enabled_provider_count': len(rows),
            'ready_provider_count': ready,
            'blocked_provider_count': len(rows) - ready,
            'all_ready': ready == len(rows),
            'total_probe_milliseconds': round(sum(float(row['probe_milliseconds']) for row in rows), 2),
        },
        'providers': rows,
        'assembly': assembly,
    }


def provider_benchmark_rows(report: dict[str, Any]) -> list[list[Any]]:
    """Convert a provider benchmark report into a compact Overview table."""
    rows = []
    for item in report.get('providers', []) if isinstance(report, dict) else []:
        rows.append([
            item.get('label', item.get('model_id', '')),
            item.get('role', ''),
            'Ready' if item.get('ready') else str(item.get('state', 'Blocked')),
            item.get('runtime', ''),
            item.get('probe_milliseconds', '—'),
            item.get('detail', ''),
        ])
    assembly = report.get('assembly', {}) if isinstance(report, dict) else {}
    if assembly:
        rows.append([
            'FFmpeg assembly', 'assembly', 'Ready' if assembly.get('ready') else str(assembly.get('state', 'Blocked')),
            'local', assembly.get('probe_milliseconds', '—'), assembly.get('detail', ''),
        ])
    return rows


def write_provider_benchmark_report(
    project_value: str | Path,
    *,
    lmstudio_endpoint: str = '',
    comfyui_endpoint: str = '',
    render_root: str | Path | None = None,
) -> tuple[Path, Path, dict[str, Any]]:
    """Save a provider-readiness report inside the selected episode."""
    project = Path(project_value).resolve()
    report = benchmark_providers(
        lmstudio_endpoint=lmstudio_endpoint,
        comfyui_endpoint=comfyui_endpoint,
        render_root=render_root,
    )
    folder = project / 'benchmarks'
    folder.mkdir(parents=True, exist_ok=True)
    json_path = folder / 'provider-benchmark-report.json'
    markdown_path = folder / 'provider-benchmark-report.md'
    atomic_write_json(json_path, report)
    summary = report['summary']
    lines = [
        f"# Drama Studio provider benchmark · {project.name}", '',
        f"Generated: {report['created_at']}",
        f"Readiness: {summary['ready_provider_count']}/{summary['enabled_provider_count']} enabled providers ready",
        f"Probe time: {summary['total_probe_milliseconds']} ms",
        f"GPU: {report['hardware'].get('detail', 'unavailable')}", '',
        '| Provider | Role | State | Runtime | Probe ms | Detail |',
        '| --- | --- | --- | --- | ---: | --- |',
    ]
    for row in provider_benchmark_rows(report):
        lines.append('| ' + ' | '.join(str(value).replace('|', '\\|') for value in row) + ' |')
    markdown_path.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    return json_path, markdown_path, report


def benchmark_episode(project_value: str | Path) -> dict[str, Any]:
    """Inspect every rendered take and return a JSON-safe benchmark payload."""
    project, episode = core.load_episode(project_value)
    shots = sorted(episode.get("shots", []), key=lambda item: (item.get("order", 0), item.get("id", "")))
    shot_rows = []
    errors = []
    total_render_seconds = 0.0
    total_media_seconds = 0.0
    total_bytes = 0
    audio_count = 0
    for shot in shots:
        output = Path(str(shot.get("output_path", "") or ""))
        if not output.is_absolute():
            output = project / output
        row: dict[str, Any] = {
            "id": str(shot.get("id", "")),
            "order": int(shot.get("order", 0) or 0),
            "status": str(shot.get("status", "draft")),
            "seed": shot.get("seed"),
            "render_seconds": shot.get("render_seconds"),
            "path": str(output),
        }
        telemetry = shot.get("render_telemetry")
        if isinstance(telemetry, dict):
            row["render_telemetry"] = telemetry
        if isinstance(shot.get("render_seconds"), (int, float)):
            total_render_seconds += float(shot["render_seconds"])
        if not output.is_file():
            row["error"] = "Rendered output is missing."
            errors.append(f"{row['id']}: output is missing")
            shot_rows.append(row)
            continue
        try:
            facts = core.inspect_media(output)
            shot["media"] = facts
            row["media"] = facts
            duration = facts.get("duration_seconds")
            if isinstance(duration, (int, float)):
                total_media_seconds += float(duration)
            total_bytes += int(facts.get("size_bytes", 0) or 0)
            audio_count += int(bool(facts.get("has_audio")))
        except (FileNotFoundError, RuntimeError, OSError) as exc:
            row["error"] = str(exc)
            errors.append(f"{row['id']}: {exc}")
        shot_rows.append(row)
    rendered = [row for row in shot_rows if row.get("status") == "rendered" and "media" in row]
    workflow = episode.get("workflow", {}) if isinstance(episode.get("workflow", {}), dict) else {}
    telemetry_rows = [row.get("render_telemetry", {}) for row in shot_rows if isinstance(row.get("render_telemetry"), dict)]
    gpu_peaks = [item.get("peak_gpu_memory_mib") for item in telemetry_rows if isinstance(item.get("peak_gpu_memory_mib"), (int, float))]
    system_peaks = [item.get("peak_system_memory_used_mib") for item in telemetry_rows if isinstance(item.get("peak_system_memory_used_mib"), (int, float))]
    available_values = [item.get("minimum_system_memory_available_mib") for item in telemetry_rows if isinstance(item.get("minimum_system_memory_available_mib"), (int, float))]
    report = {
        "schema_version": 1,
        "created_at": _now(),
        "episode": {
            "title": episode.get("metadata", {}).get("title", project.name),
            "season": episode.get("metadata", {}).get("season"),
            "episode": episode.get("metadata", {}).get("episode"),
            "target_minutes": episode.get("metadata", {}).get("target_minutes"),
            "project": str(project),
        },
        "provider": {
            "model_type": workflow.get("model_type", ""),
            "profile": workflow.get("profile"),
            "attention": workflow.get("attention", ""),
            "resolution": workflow.get("resolution", ""),
            "fps": workflow.get("fps"),
            "steps": workflow.get("steps"),
            "audio_generation": workflow.get("audio_generation", ""),
        },
        "hardware": _gpu_snapshot(),
        "summary": {
            "shot_count": len(shots),
            "rendered_count": len(rendered),
            "verified_count": len([row for row in rendered if row.get("media", {}).get("probe_status") == "verified"]),
            "audio_count": audio_count,
            "total_render_seconds": round(total_render_seconds, 3),
            "average_render_seconds": round(total_render_seconds / len(rendered), 3) if rendered else None,
            "total_media_seconds": round(total_media_seconds, 3),
            "total_bytes": total_bytes,
            "total_megabytes": round(total_bytes / (1024 * 1024), 3),
            "errors": len(errors),
            "peak_gpu_memory_mib": max(gpu_peaks) if gpu_peaks else None,
            "peak_system_memory_used_mib": max(system_peaks) if system_peaks else None,
            "minimum_system_memory_available_mib": min(available_values) if available_values else None,
        },
        "errors": errors,
        "shots": shot_rows,
    }
    episode.setdefault("benchmarks", []).append({
        "created_at": report["created_at"],
        "path": "benchmarks/benchmark-report.json",
        "summary": report["summary"],
    })
    core.save_episode(project, episode)
    return report


def write_benchmark_report(project_value: str | Path) -> tuple[Path, Path, dict[str, Any]]:
    project = Path(project_value).resolve()
    report = benchmark_episode(project)
    folder = project / "benchmarks"
    folder.mkdir(parents=True, exist_ok=True)
    json_path = folder / "benchmark-report.json"
    markdown_path = folder / "benchmark-report.md"
    atomic_write_json(json_path, report)
    summary = report["summary"]
    lines = [
        f"# Drama Studio benchmark · {report['episode']['title']}",
        "",
        f"Generated: {report['created_at']}",
        f"Provider: {report['provider']['model_type']} · profile {report['provider']['profile']} · {report['provider']['resolution']} · {report['provider']['fps']} FPS · {report['provider']['steps']} steps",
        f"GPU: {report['hardware'].get('detail', 'unavailable')}",
        "",
        "## Measured summary",
        "",
        f"- Rendered and inspected: {summary['verified_count']}/{summary['rendered_count']}",
        f"- Audio present: {summary['audio_count']}/{summary['rendered_count']}",
        f"- Average render time: {summary['average_render_seconds'] if summary['average_render_seconds'] is not None else '—'} seconds",
        f"- Verified media duration: {summary['total_media_seconds']} seconds",
        f"- Output size: {summary['total_megabytes']} MB",
        f"- Peak GPU memory: {summary.get('peak_gpu_memory_mib', '—')} MiB",
        f"- Peak system memory used: {summary.get('peak_system_memory_used_mib', '—')} MiB",
        "",
        "## Shots",
        "",
        "| Shot | Status | Render seconds | Duration | Resolution | Audio | Peak GPU MiB | Peak system MiB | File |",
        "| --- | --- | ---: | ---: | --- | --- | ---: | ---: | --- |",
    ]
    for shot in report["shots"]:
        media = shot.get("media", {}) or {}
        video = media.get("video", {}) or {}
        telemetry = shot.get("render_telemetry", {}) or {}
        resolution = f"{video.get('width')}×{video.get('height')}" if video.get("width") and video.get("height") else "—"
        lines.append(
            f"| {shot.get('id', '')} | {shot.get('status', '')} | {shot.get('render_seconds', '—')} | {media.get('duration_seconds', '—')} | {resolution} | {'yes' if media.get('has_audio') else 'no'} | {telemetry.get('peak_gpu_memory_mib', '—')} | {telemetry.get('peak_system_memory_used_mib', '—')} | {Path(shot.get('path', '')).name} |"
        )
    if report["errors"]:
        lines.extend(["", "## Errors", "", *[f"- {item}" for item in report["errors"]]])
    markdown_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return json_path, markdown_path, report
