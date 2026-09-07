"""Local model manifest and reference resolution for Drama Studio.

Downloads live beside the LTX runtime rather than inside the packaged app.
This module keeps the machine-specific paths in ``model_paths.json`` so the
orchestrator can verify them after a restart without hard-coding them into
episode files.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parent
DEFAULT_RUNTIME_ROOT = Path(os.environ.get("WAN2GP_ROOT", "") or (Path.home() / "Documents" / "Codex" / "LTX-Drama")).expanduser()
MANIFEST_PATH = PROJECT_ROOT / "model_paths.json"


def _read_manifest() -> dict[str, Any]:
    if not MANIFEST_PATH.is_file():
        return {"schema_version": 1, "runtime_root": str(DEFAULT_RUNTIME_ROOT), "models": {}}
    try:
        payload = json.loads(MANIFEST_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"schema_version": 1, "runtime_root": str(DEFAULT_RUNTIME_ROOT), "models": {}}
    if not isinstance(payload, dict):
        return {"schema_version": 1, "runtime_root": str(DEFAULT_RUNTIME_ROOT), "models": {}}
    payload.setdefault("schema_version", 1)
    payload.setdefault("runtime_root", str(DEFAULT_RUNTIME_ROOT))
    payload.setdefault("models", {})
    return payload


def manifest() -> dict[str, Any]:
    """Return the saved machine-local model manifest."""
    return _read_manifest()


def model_record(model_id: str) -> dict[str, Any]:
    record = manifest().get("models", {}).get(str(model_id), {})
    return dict(record) if isinstance(record, dict) else {}


def resolve_manifest_path(value: str | Path, *, model_id: str = "") -> Path:
    """Resolve a saved path against the current launcher-configured roots.

    Model manifests intentionally record absolute paths so the original
    machine can be audited. A packaged install may move the LTX or ComfyUI
    folders, though, so an existing path is tried first and then the same
    relative path is projected onto the current runtime root.
    """
    raw_value = str(value or '').strip()
    if not raw_value:
        return Path()
    raw = Path(raw_value).expanduser()
    if raw.exists():
        return raw
    saved = _read_manifest()
    candidates: list[Path] = []
    current_runtime = Path(os.environ.get('WAN2GP_ROOT', '') or (Path.home() / 'Documents' / 'Codex' / 'LTX-Drama')).expanduser()
    current_comfy = Path(os.environ.get('COMFYUI_ROOT', '') or (Path.home() / 'Documents' / 'Codex' / 'ComfyUI')).expanduser()
    roots = [
        (Path(str(saved.get('runtime_root', '') or '')).expanduser(), current_runtime),
        (Path(str(saved.get('comfyui_root', '') or '')).expanduser(), current_comfy),
    ]
    for old_root, new_root in roots:
        if not str(old_root):
            continue
        try:
            relative = raw.relative_to(old_root)
        except ValueError:
            continue
        candidates.append(new_root / relative)
    if not raw.is_absolute():
        candidates.extend([current_runtime / raw, current_comfy / raw])
    if candidates:
        for candidate in candidates:
            if candidate.exists():
                return candidate
        return candidates[0]
    return raw


def model_reference(model_id: str, fallback: str = "") -> str:
    """Resolve a provider reference to a local path when it is installed."""
    record = model_record(model_id)
    local_path = str(record.get("local_path", "") or "").strip()
    if local_path:
        path = resolve_manifest_path(local_path, model_id=model_id)
        if path.exists():
            return str(path)
    return str(fallback or record.get("repository", "") or "").strip()


def inspect_paths(*, include_size: bool = True) -> list[dict[str, Any]]:
    """Describe every manifest entry and whether its files are present."""
    rows: list[dict[str, Any]] = []
    saved_manifest = manifest()
    for model_id, record in saved_manifest.get("models", {}).items():
        if not isinstance(record, dict):
            continue
        local_path = str(record.get("local_path", "") or "").strip()
        path = resolve_manifest_path(local_path, model_id=model_id) if local_path else Path()
        required_paths = []
        for extra in record.get("required_files", []) or []:
            value = str(extra or "").strip()
            if value:
                required_paths.append(str(resolve_manifest_path(value, model_id=model_id)))
        for key in ("image_encoder_path", "vae_path", "text_encoder_path"):
            extra = str(record.get(key, "") or "").strip()
            if extra:
                required_paths.append(str(resolve_manifest_path(extra, model_id=model_id)))
        custom_node = str(record.get("custom_node", "") or "").strip()
        if custom_node:
            node_path = str(saved_manifest.get("comfyui_custom_nodes", {}).get(custom_node, "") or "").strip()
            if node_path:
                required_paths.append(str(resolve_manifest_path(node_path, model_id=model_id)))
        required_files = [path] if local_path else []
        required_files.extend(Path(item).expanduser() for item in required_paths)
        exists = bool(required_files) and all(item.exists() for item in required_files)
        if exists and include_size and path.is_file():
            try:
                size = path.stat().st_size
            except OSError:
                size = 0
        elif exists and include_size and path.is_dir():
            size = 0
            try:
                for item in path.rglob("*"):
                    try:
                        if item.is_file():
                            size += item.stat().st_size
                    except OSError:
                        continue
            except OSError:
                size = 0
        else:
            size = 0
        rows.append({
            "model_id": str(model_id),
            "repository": str(record.get("repository", "")),
            "local_path": str(path) if local_path else "",
            "required_paths": required_paths,
            "installed": exists,
            "managed_externally": str(record.get("provider", "")).strip().lower() == "lmstudio",
            "size_bytes": int(size),
            "revision": str(record.get("revision", "")),
            "provider": str(record.get("provider", "")),
        })
    return rows
