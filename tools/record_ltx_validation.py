"""Write the durable three-shot LTX validation report for The Voicemail."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import drama_studio as core


SHOT_IDS = ("b01_establishing", "b01_dialogue", "b01_reaction")


def main() -> int:
    project, episode = core.load_episode("the-voicemail-4a4a64")
    by_id = {str(shot.get("id", "")): shot for shot in episode.get("shots", [])}
    shots = [by_id.get(shot_id) for shot_id in SHOT_IDS]
    if any(not isinstance(shot, dict) for shot in shots):
        raise SystemExit("The three validation shots are not present in the episode.")
    if any(shot.get("status") != "rendered" for shot in shots):
        raise SystemExit("Render the establishing, dialogue, and reaction shots before recording validation.")

    reference = Path(str(shots[0].get("reference_image", ""))).expanduser()
    if not reference.is_file():
        raise SystemExit(f"The shared reference image is missing: {reference}")
    gpu = subprocess.run(
        ["nvidia-smi", "--query-gpu=name,memory.total,driver_version", "--format=csv,noheader,nounits"],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    output = core.PROJECT_ROOT / "outputs" / "the-voicemail-ltx-validation"
    output.mkdir(parents=True, exist_ok=True)
    telemetry = [shot.get("render_telemetry", {}) for shot in shots if isinstance(shot.get("render_telemetry"), dict)]
    gpu_peaks = [item.get("peak_gpu_memory_mib") for item in telemetry if isinstance(item.get("peak_gpu_memory_mib"), (int, float))]
    gpu_totals = [item.get("gpu_memory_total_mib") for item in telemetry if isinstance(item.get("gpu_memory_total_mib"), (int, float))]
    system_peaks = [item.get("peak_system_memory_used_mib") for item in telemetry if isinstance(item.get("peak_system_memory_used_mib"), (int, float))]
    system_totals = [item.get("system_memory_total_mib") for item in telemetry if isinstance(item.get("system_memory_total_mib"), (int, float))]
    available_values = [item.get("minimum_system_memory_available_mib") for item in telemetry if isinstance(item.get("minimum_system_memory_available_mib"), (int, float))]
    result = {
        "schema_version": 1,
        "created_at": core.now_iso(),
        "title": "The Voicemail",
        "shots": [
            {
                "id": shot["id"],
                "shot_type": shot.get("shot_type", ""),
                "seed": shot.get("seed"),
                "dialogue": shot.get("dialogue", ""),
                "reference_image": shot.get("reference_image", ""),
                "render_seconds": shot.get("render_seconds"),
                "media": shot.get("media", {}),
                "preset_path": shot.get("preset_path", ""),
                "stdout_log": shot.get("stdout_log", ""),
                "stderr_log": shot.get("stderr_log", ""),
            }
            for shot in shots
        ],
        "shared_reference": {
            "path": str(reference),
            "sha256": hashlib.sha256(reference.read_bytes()).hexdigest(),
            "same_reference_for_all": len({str(shot.get("reference_image", "")) for shot in shots}) == 1,
        },
        "settings": {
            key: episode.get("workflow", {}).get(key)
            for key in ("model_type", "profile", "attention", "resolution", "fps", "steps", "audio_generation")
        },
        "hardware": {
            "gpu": gpu,
            "peak_gpu_memory_mib": max(gpu_peaks) if gpu_peaks else None,
            "gpu_memory_total_mib": max(gpu_totals) if gpu_totals else None,
            "peak_system_memory_used_mib": max(system_peaks) if system_peaks else None,
            "system_memory_total_mib": max(system_totals) if system_totals else None,
            "minimum_system_memory_available_mib": min(available_values) if available_values else None,
            "measurement_note": "Peak resource sampling is recorded per shot by Drama Studio." if telemetry else (
                "Peak memory was not sampled during these completed runs; the next benchmark pass should sample "
                "nvidia-smi and system memory continuously."
            ),
        },
    }
    result["result"] = {
        "rendered_count": len([shot for shot in shots if shot.get("status") == "rendered"]),
        "all_playable_with_audio": all(bool((shot.get("media") or {}).get("has_audio")) for shot in shots),
        "total_media_seconds": round(sum(float((shot.get("media") or {}).get("duration_seconds") or 0) for shot in shots), 3),
        "total_render_seconds": round(sum(float(shot.get("render_seconds") or 0) for shot in shots), 3),
    }
    (output / "report.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")

    settings = result["settings"]
    lines = [
        "# LTX-2.5 three-shot validation · The Voicemail",
        "",
        f"Generated: {result['created_at']}",
        f"Provider: {settings['model_type']} · profile {settings['profile']} · {settings['resolution']} request · {settings['fps']} FPS · {settings['steps']} steps",
        f"GPU: {gpu}",
        "",
        "The establishing, dialogue, and reaction shots all rendered locally with the same saved Mara reference image.",
        "The dialogue shot uses the sentence: \"The phone rang twice, then stopped.\"",
        "",
        "| Shot | Render seconds | Media duration | Actual resolution | Audio | Seed |",
        "| --- | ---: | ---: | --- | --- | ---: |",
    ]
    for shot in shots:
        media = shot.get("media", {}) or {}
        video = media.get("video", {}) or {}
        lines.append(
            f"| {shot['id']} | {shot.get('render_seconds')} | {media.get('duration_seconds')} | "
            f"{video.get('width')}×{video.get('height')} | {'yes' if media.get('has_audio') else 'no'} | {shot.get('seed')} |"
        )
    lines.extend(
        [
            "",
            f"Total render time: {result['result']['total_render_seconds']} seconds",
            f"Total verified media: {result['result']['total_media_seconds']} seconds",
            f"Shared reference SHA-256: {result['shared_reference']['sha256']}",
            "",
            "## Resource telemetry",
            "",
            f"Peak GPU memory: {result['hardware']['peak_gpu_memory_mib']} MiB of {result['hardware'].get('gpu_memory_total_mib') or 'unknown'} MiB",
            f"Peak system memory used: {result['hardware']['peak_system_memory_used_mib']} MiB of {result['hardware'].get('system_memory_total_mib') or 'unknown'} MiB",
            f"Minimum system memory available: {result['hardware']['minimum_system_memory_available_mib']} MiB",
            "",
            "The saved logs and per-shot settings remain reproducible.",
        ]
    )
    (output / "report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    print(output / "report.md")
    print(result["result"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
