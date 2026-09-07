"""Dependency-light health probes for Drama Studio's local model providers.

The probes intentionally do not import model libraries or start servers. They
answer the question the scheduler needs before a job is queued: is the local
provider installed, reachable, and able to accept work? Optional runtimes can
therefore be added to the registry without making the base UI fail to start.
"""

from __future__ import annotations

import json
import importlib.util
import os
import shutil
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

try:
    from model_setup import manifest, model_record, resolve_manifest_path
except ImportError:  # packaged older copies remain usable
    def manifest() -> dict[str, Any]:
        return {}

    def model_record(model_id: str) -> dict[str, Any]:
        return {}

    def resolve_manifest_path(value: str | Path, *, model_id: str = "") -> Path:
        return Path(value)


def _endpoint(value: str, default: str) -> str:
    return str(value or os.environ.get(default, "") or "").strip().rstrip("/")


def _get_json(url: str, *, timeout: float = 1.5) -> tuple[bool, Any, str]:
    request = urllib.request.Request(url, headers={"Accept": "application/json"}, method="GET")
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            payload = json.loads(response.read().decode("utf-8"))
        return True, payload, "HTTP provider responded."
    except urllib.error.HTTPError as exc:
        return False, None, f"HTTP {exc.code} from provider."
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        return False, None, str(reason)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return False, None, f"Provider returned invalid JSON: {exc}."


def _health(model: dict[str, Any], *, ready: bool, state: str, detail: str, endpoint: str = "", loaded_models: list[str] | None = None) -> dict[str, Any]:
    return {
        "model_id": str(model.get("id", "")),
        "label": str(model.get("label", model.get("id", ""))),
        "role": str(model.get("role", "")),
        "runtime": str(model.get("runtime", "")),
        "license": str(model.get("license", "") or ""),
        "enabled": bool(model.get("enabled", False)),
        "ready": bool(ready),
        "state": str(state),
        "detail": str(detail),
        "endpoint": str(endpoint),
        "loaded_models": list(loaded_models or []),
    }


class ProviderRuntime:
    """Probe and describe the optional local services in the model registry."""

    def __init__(self, *, render_root: str | Path | None = None):
        self.render_root = Path(render_root).resolve() if render_root else None

    def health(
        self,
        model: dict[str, Any],
        *,
        lmstudio_endpoint: str = "",
        comfyui_endpoint: str = "",
        render_root: str | Path | None = None,
    ) -> dict[str, Any]:
        runtime = str(model.get("runtime", "")).strip().lower()
        if not bool(model.get("enabled", False)):
            return _health(model, ready=False, state="staged", detail=str(model.get("deferred_reason", "Provider is staged until enabled.")))
        if runtime == "lmstudio":
            return self._lmstudio(model, lmstudio_endpoint)
        if runtime == "wan2gp":
            return self._wan2gp(model, render_root)
        if runtime == "comfyui":
            return self._comfyui(model, comfyui_endpoint)
        if runtime == "python_service":
            return self._python_service(model)
        return _health(model, ready=False, state="unknown", detail=f"No health probe is registered for runtime '{runtime or 'unknown'}'.")

    def _lmstudio(self, model: dict[str, Any], endpoint: str) -> dict[str, Any]:
        base = _endpoint(endpoint, "DRAMA_STUDIO_LMSTUDIO_ENDPOINT") or "http://127.0.0.1:1234"
        url = base if base.endswith("/v1/models") else base + ("/models" if base.endswith("/v1") else "/v1/models")
        ok, payload, detail = _get_json(url)
        if not ok:
            return _health(model, ready=False, state="offline", detail=f"LM Studio is not reachable at {base}: {detail}", endpoint=base)
        values = payload.get("data", []) if isinstance(payload, dict) else []
        loaded = [str(item.get("id", "")).strip() for item in values if isinstance(item, dict) and str(item.get("id", "")).strip()]
        if not loaded:
            return _health(model, ready=False, state="online-empty", detail="LM Studio is reachable, but no model is loaded.", endpoint=base, loaded_models=loaded)
        expected = str(model.get("local_model_id", "") or "").strip().lower()
        if expected:
            available = {item.lower() for item in loaded}
            if expected not in available:
                return _health(
                    model,
                    ready=False,
                    state="model-missing",
                    detail=f"LM Studio is reachable, but the required model '{model.get('local_model_id')}' is not available.",
                    endpoint=base,
                    loaded_models=loaded,
                )
            return _health(
                model,
                ready=True,
                state="ready",
                detail=f"LM Studio has the required model '{model.get('local_model_id')}' available.",
                endpoint=base,
                loaded_models=loaded,
            )
        return _health(model, ready=True, state="ready", detail=f"LM Studio has {len(loaded)} model(s) available.", endpoint=base, loaded_models=loaded)

    def _wan2gp(self, model: dict[str, Any], render_root: str | Path | None) -> dict[str, Any]:
        root = Path(render_root or self.render_root or os.environ.get("WAN2GP_ROOT", "")).expanduser()
        entrypoint = root / "wgp.py"
        python = root / ".venv" / "Scripts" / "python.exe"
        missing = []
        if not entrypoint.is_file():
            missing.append("wgp.py")
        if not python.is_file():
            missing.append(".venv\\Scripts\\python.exe")
        record = model_record(str(model.get("id", "")))
        required_files = record.get("required_files", []) or model.get("required_files", []) or []
        for required in required_files:
            path = resolve_manifest_path(str(required), model_id=str(model.get('id', '')))
            if not path.is_file() or path.stat().st_size <= 0:
                missing.append(str(path))
        if not missing:
            return _health(
                model,
                ready=True,
                state="ready",
                detail=f"Wan2GP runtime and LTX checkpoint set found at {root}.",
                endpoint=str(root),
            )
        return _health(model, ready=False, state="not-installed", detail=f"Wan2GP runtime is missing {', '.join(missing)}.", endpoint=str(root))

    def _comfyui(self, model: dict[str, Any], endpoint: str) -> dict[str, Any]:
        base = _endpoint(endpoint, "DRAMA_STUDIO_COMFYUI_ENDPOINT") or "http://127.0.0.1:8188"
        record = model_record(str(model.get("id", "")))
        required_paths = [str(record.get("local_path", "") or "").strip()]
        for key in ("image_encoder_path", "vae_path", "text_encoder_path"):
            value = str(record.get(key, "") or "").strip()
            if value:
                required_paths.append(value)
        custom_node = str(record.get("custom_node", "") or "").strip()
        if custom_node:
            node_path = str(manifest().get("comfyui_custom_nodes", {}).get(custom_node, "") or "").strip()
            if node_path:
                required_paths.append(node_path)
        missing = [
            str(resolve_manifest_path(item, model_id=str(model.get('id', ''))))
            for item in required_paths
            if item and not resolve_manifest_path(item, model_id=str(model.get('id', ''))).exists()
        ]
        if missing:
            return _health(model, ready=False, state="not-installed", detail=f"ComfyUI model files are missing: {', '.join(missing)}.", endpoint=base)
        ok, _, detail = _get_json(base + "/system_stats")
        if ok:
            return _health(model, ready=True, state="ready", detail=f"ComfyUI is reachable at {base}.", endpoint=base)
        return _health(model, ready=False, state="offline", detail=f"ComfyUI is not reachable at {base}: {detail}", endpoint=base)

    def _python_service(self, model: dict[str, Any]) -> dict[str, Any]:
        """Check a local model folder and the optional adapter dependency."""
        record = model_record(str(model.get("id", "")))
        local_path = str(record.get("local_path", "") or "").strip()
        # Model manifests are machine-local and may contain the absolute path
        # from the computer where the bundle was first configured.  Resolve
        # through the shared manifest helper so a packaged install can project
        # that path onto the current WAN2GP/ComfyUI roots just like the other
        # provider probes do.
        path = resolve_manifest_path(local_path, model_id=str(model.get("id", ""))) if local_path else Path()
        if not local_path or not path.exists():
            return _health(model, ready=False, state="not-installed", detail=f"Local model files are missing at {local_path or '(no path recorded)'}.", endpoint=local_path)
        required = str(record.get("python_package", "") or "").strip()
        if required:
            if importlib.util.find_spec(required) is None:
                return _health(model, ready=False, state="dependency-missing", detail=f"Model files are present, but Python package '{required}' is not installed.", endpoint=str(path))
        return _health(model, ready=True, state="ready", detail=f"Local model files and adapter are ready at {path}.", endpoint=str(path))

    def assembly_health(self, *, render_root: str | Path | None = None) -> dict[str, Any]:
        """Check the deterministic FFmpeg layer used for subtitles and export."""
        root = Path(render_root or self.render_root or os.environ.get("WAN2GP_ROOT", "")).expanduser()
        candidates = [
            root / "ffmpeg_bins" / "ffmpeg.exe",
            Path(shutil.which("ffmpeg") or ""),
        ]
        ffmpeg = next((path for path in candidates if str(path) and path.is_file()), None)
        if ffmpeg:
            return {"ready": True, "state": "ready", "detail": f"FFmpeg found at {ffmpeg}", "path": str(ffmpeg)}
        return {"ready": False, "state": "not-installed", "detail": "FFmpeg was not found in the LTX runtime or PATH.", "path": ""}
