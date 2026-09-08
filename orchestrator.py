"""Local model and job orchestration for Drama Studio.

The UI and individual renderers should not need to know how model resources are
switched.  This module owns the model registry, episode workspace layout,
GPU-exclusive job gate, persisted job records, and best-effort LM Studio model
restoration.  It deliberately uses only the Python standard library so the
orchestrator can start before any optional AI runtime is installed.
"""

from __future__ import annotations

import copy
import json
import os
import shutil
import subprocess
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator


PROJECT_ROOT = Path(__file__).resolve().parent
REGISTRY_PATH = PROJECT_ROOT / "model_registry.json"


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def recovery_recommendation(error: Any) -> str:
    """Return a concise, actionable next step for a failed local job."""
    text = str(error or "").strip()
    normalized = text.casefold()
    if any(token in normalized for token in ("out of memory", "cuda out of memory", "memoryerror", "allocation")):
        return "Retry at 512×288 or profile 5, close other GPU apps, and keep one heavy job active."
    if "permission denied" in normalized or "access is denied" in normalized:
        return "Close players or file sync handles using the output, then retry; verify the runtime folders are writable."
    if "no audio" in normalized or "audio stream" in normalized or "lip" in normalized:
        return "Retry with native LTX audio or regenerate the saved Qwen3-TTS line before rendering again."
    if any(token in normalized for token in ("not reachable", "offline", "connection refused", "timed out")):
        return "Start the local provider, run its health check, and retry after the endpoint is reachable."
    if any(token in normalized for token in ("no such file", "missing", "not installed", "model-missing")):
        return "Run Check models and verify the saved runtime and model paths before retrying."
    if "preflight" in normalized or "gpu is busy" in normalized:
        return "Wait for the active heavy job to finish, then use Recover or Retry from the job history."
    return "Inspect the saved job log for the reported condition, correct it, then use Retry selected job."


def license_metadata_check(model: dict[str, Any]) -> tuple[bool, str]:
    """Validate that a registry model carries usable license metadata."""
    license_name = str(model.get("license", "") or "").strip()
    if not license_name or license_name.casefold() in {"unknown", "tbd", "unspecified", "verify"}:
        return False, f"{model.get('label', model.get('id', 'model'))} has no usable license metadata."
    if bool(model.get("license_review_required", False)) and not bool(model.get("license_reviewed", False)):
        return False, f"{model.get('label', model.get('id', 'model'))} requires a license review before production use."
    return True, f"License recorded: {license_name}."


def atomic_write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    # A shared fixed ``.tmp`` name is fragile on synced folders: another
    # process or the sync client can hold it open while a job is finishing.
    # Give every writer its own temporary file and retry the final replace
    # briefly when Windows reports a transient sharing violation.
    temporary = path.with_name(f".{path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex}.tmp")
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


class OrchestratorBusy(RuntimeError):
    """Raised when a second heavy GPU job attempts to start."""


class Orchestrator:
    """Coordinate local model providers and one heavy GPU job at a time."""

    def __init__(self, root: str | Path = PROJECT_ROOT, registry_path: str | Path = REGISTRY_PATH):
        self.root = Path(root).resolve()
        self.registry_path = Path(registry_path).resolve()
        self.state_dir = self.root / ".cache" / "orchestrator"
        self.state_path = self.state_dir / "state.json"
        self._lock = threading.RLock()
        self._active: dict[str, Any] | None = None
        self._suspended_writer_models: dict[str, list[str]] = {}
        self._provider_processes: dict[str, subprocess.Popen[Any]] = {}
        self._registry = self._load_registry()
        self._recover_stale_state()

    def _load_registry(self) -> dict[str, Any]:
        if not self.registry_path.is_file():
            raise FileNotFoundError(f"Model registry not found: {self.registry_path}")
        payload = json.loads(self.registry_path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict) or not isinstance(payload.get("models"), list):
            raise ValueError("Model registry must contain a models list.")
        seen: set[str] = set()
        for item in payload["models"]:
            if not isinstance(item, dict) or not str(item.get("id", "")).strip():
                raise ValueError("Every registry model needs an id.")
            model_id = str(item["id"]).strip()
            if model_id in seen:
                raise ValueError(f"Duplicate model id in registry: {model_id}")
            seen.add(model_id)
        return payload

    @property
    def registry(self) -> dict[str, Any]:
        return copy.deepcopy(self._registry)

    def models(self, *, role: str | None = None, enabled_only: bool = False) -> list[dict[str, Any]]:
        values = self._registry.get("models", [])
        result = []
        for item in values:
            if role and item.get("role") != role:
                continue
            if enabled_only and not item.get("enabled", False):
                continue
            result.append(copy.deepcopy(item))
        return result

    def model(self, model_id: str) -> dict[str, Any]:
        wanted = str(model_id or "").strip()
        for item in self._registry.get("models", []):
            if item.get("id") == wanted:
                return copy.deepcopy(item)
        raise KeyError(f"Unknown model registry id: {wanted}")

    def default_model(self, role: str) -> dict[str, Any]:
        candidates = self.models(role=role, enabled_only=True)
        if not candidates:
            raise KeyError(f"No enabled model is registered for role: {role}")
        return candidates[0]

    def preflight(self, project: str | Path, *, role: str, model_id: str | None = None) -> dict[str, Any]:
        """Check registry and storage gates before reserving the GPU."""
        episode = Path(project).resolve()
        model = self.model(model_id) if model_id else self.default_model(role)
        free_gb = shutil.disk_usage(episode).free / (1024 ** 3)
        minimum = float((self._registry.get('hardware_profile') or {}).get('minimum_free_disk_gb', 25) or 25)
        license_ok, license_detail = license_metadata_check(model)
        checks = [
            {'name': 'registry_model', 'ok': bool(model.get('enabled', False)), 'detail': model.get('label', model.get('id', ''))},
            {'name': 'license_metadata', 'ok': license_ok, 'detail': license_detail},
            {'name': 'free_disk', 'ok': free_gb >= minimum, 'detail': f'{free_gb:.1f} GB free; at least {minimum:.0f} GB is required'},
            {'name': 'gpu_slot', 'ok': self._active is None, 'detail': 'No heavy GPU job is active' if self._active is None else f"Busy with {self._active.get('id', 'another job')}"},
        ]
        return {'ready': all(item['ok'] for item in checks), 'model': model, 'checks': checks}

    def ensure_episode_layout(self, project: str | Path) -> Path:
        """Create predictable orchestration folders and return its manifest path."""
        episode = Path(project).resolve()
        for folder in (
            "jobs",
            "logs/orchestrator",
            "assets/characters",
            "assets/locations",
            "assets/storyboards",
            "exports",
        ):
            (episode / folder).mkdir(parents=True, exist_ok=True)
        manifest = episode / "orchestration.json"
        if not manifest.exists():
            atomic_write_json(manifest, {
                "schema_version": 1,
                "registry": str(self.registry_path.name),
                "resource_policy": copy.deepcopy(self._registry.get("resource_policy", {})),
                "jobs": [],
                "artifacts": [],
                "updated_at": now_iso(),
            })
        return manifest

    def _read_manifest(self, project: Path) -> dict[str, Any]:
        manifest = self.ensure_episode_layout(project)
        try:
            payload = json.loads(manifest.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            payload = {}
        if not isinstance(payload, dict):
            payload = {}
        payload.setdefault("schema_version", 1)
        payload.setdefault("registry", self.registry_path.name)
        payload.setdefault("resource_policy", copy.deepcopy(self._registry.get("resource_policy", {})))
        payload.setdefault("jobs", [])
        payload.setdefault("artifacts", [])
        return payload

    def _write_manifest(self, project: Path, payload: dict[str, Any]) -> None:
        payload["updated_at"] = now_iso()
        atomic_write_json(project / "orchestration.json", payload)

    def _job_path(self, project: Path, job_id: str) -> Path:
        return project / "jobs" / f"{job_id}.json"

    def start_job(
        self,
        project: str | Path,
        *,
        role: str,
        model_id: str | None = None,
        kind: str = "inference",
        payload: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        episode = Path(project).resolve()
        self.ensure_episode_layout(episode)
        model = self.model(model_id) if model_id else self.default_model(role)
        job_id = f"job-{datetime.now(timezone.utc).strftime('%Y%m%d-%H%M%S')}-{uuid.uuid4().hex[:8]}"
        job = {
            "id": job_id,
            "kind": str(kind),
            "role": str(role),
            "model_id": model["id"],
            "model_label": model.get("label", model["id"]),
            "model_license": model.get("license", ""),
            "runtime": model.get("runtime", "unknown"),
            "status": "queued",
            "queued_at": now_iso(),
            "started_at": "",
            "finished_at": "",
            "elapsed_seconds": None,
            "error": "",
            "payload": copy.deepcopy(payload or {}),
            "artifacts": [],
        }
        atomic_write_json(self._job_path(episode, job_id), job)
        manifest = self._read_manifest(episode)
        jobs = [item for item in manifest.get("jobs", []) if isinstance(item, dict)]
        jobs.append({"id": job_id, "kind": kind, "role": role, "model_id": model["id"], "status": "queued", "queued_at": job["queued_at"]})
        manifest["jobs"] = jobs[-100:]
        self._write_manifest(episode, manifest)
        return job

    def _update_job(self, project: Path, job_id: str, **changes: Any) -> dict[str, Any]:
        path = self._job_path(project, job_id)
        if not path.is_file():
            raise FileNotFoundError(f"Orchestrator job not found: {job_id}")
        job = json.loads(path.read_text(encoding="utf-8"))
        job.update(changes)
        atomic_write_json(path, job)
        manifest = self._read_manifest(project)
        for item in manifest.get("jobs", []):
            if isinstance(item, dict) and item.get("id") == job_id:
                item.update({key: value for key, value in changes.items() if key in {"status", "started_at", "finished_at", "error", "elapsed_seconds", "recovery"}})
        self._write_manifest(project, manifest)
        return job

    def get_job(self, project: str | Path, job_id: str) -> dict[str, Any]:
        """Read one persisted job record."""
        path = self._job_path(Path(project).resolve(), str(job_id))
        if not path.is_file():
            raise FileNotFoundError(f"Orchestrator job not found: {job_id}")
        payload = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(payload, dict):
            raise ValueError(f"Orchestrator job is not an object: {job_id}")
        return payload

    def update_job(self, project: str | Path, job_id: str, **changes: Any) -> dict[str, Any]:
        """Persist an explicit state update for a job replay worker.

        Provider-specific retry workers live above the generic orchestrator,
        but they still need the same atomic job and manifest updates as the
        normal context manager. Keep that write path public instead of making
        the UI reach into ``_update_job``.
        """
        return self._update_job(Path(project).resolve(), str(job_id), **changes)

    def list_jobs(self, project: str | Path, *, statuses: set[str] | None = None) -> list[dict[str, Any]]:
        """Return persisted jobs in queue order, newest first."""
        episode = Path(project).resolve()
        self.ensure_episode_layout(episode)
        jobs = []
        for path in episode.joinpath("jobs").glob("job-*.json"):
            try:
                item = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError):
                continue
            if not isinstance(item, dict):
                continue
            if statuses and str(item.get("status", "")) not in statuses:
                continue
            jobs.append(item)
        return sorted(jobs, key=lambda item: str(item.get("queued_at", "")), reverse=True)

    def cancel_job(self, project: str | Path, job_id: str) -> dict[str, Any]:
        """Cancel a queued job, or request cancellation for a running job."""
        episode = Path(project).resolve()
        job = self.get_job(episode, job_id)
        status = str(job.get("status", ""))
        if status in {"queued", "blocked", "paused", "failed"}:
            return self._update_job(episode, job_id, status="cancelled", finished_at=now_iso(), error="Cancelled before execution.")
        if status == "running":
            return self._update_job(episode, job_id, cancel_requested=True)
        return job

    def retry_job(self, project: str | Path, job_id: str) -> dict[str, Any]:
        """Create a fresh queued attempt from a failed, cancelled, or paused job."""
        episode = Path(project).resolve()
        previous = self.get_job(episode, job_id)
        if str(previous.get("status", "")) not in {"failed", "cancelled", "blocked", "paused", "orphaned"}:
            raise ValueError("Only failed, cancelled, blocked, paused, or orphaned jobs can be retried.")
        payload = copy.deepcopy(previous.get("payload") or {})
        payload["retry_of"] = str(job_id)
        return self.start_job(
            episode,
            role=str(previous.get("role", "inference")),
            model_id=str(previous.get("model_id", "")) or None,
            kind=str(previous.get("kind", "inference")),
            payload=payload,
        )

    def recover_jobs(self, project: str | Path) -> list[str]:
        """Mark jobs left running by a closed process as interrupted."""
        episode = Path(project).resolve()
        recovered = []
        active_id = self._active.get("id") if self._active else None
        for job in self.list_jobs(episode, statuses={"running"}):
            if job.get("id") == active_id:
                continue
            self._update_job(
                episode,
                str(job.get("id")),
                status="orphaned",
                finished_at=now_iso(),
                error="The studio closed before this job released the GPU slot.",
                recovery="Reopen the studio, run Recover interrupted provider jobs, then retry the selected job.",
            )
            recovered.append(str(job.get("id")))
        return recovered

    def record_artifact(self, project: str | Path, job_id: str, path: str | Path, *, kind: str = "output") -> dict[str, Any]:
        episode = Path(project).resolve()
        artifact = {
            "path": str(Path(path).resolve()),
            "kind": str(kind),
            "job_id": str(job_id),
            "created_at": now_iso(),
        }
        job_path = self._job_path(episode, job_id)
        if not job_path.is_file():
            raise FileNotFoundError(f"Orchestrator job not found: {job_id}")
        job = json.loads(job_path.read_text(encoding="utf-8"))
        artifacts = list(job.get("artifacts") or [])
        artifacts.append(artifact)
        job = self._update_job(episode, job_id, artifacts=artifacts)
        manifest = self._read_manifest(episode)
        manifest.setdefault("artifacts", []).append(artifact)
        manifest["artifacts"] = [item for item in manifest["artifacts"] if isinstance(item, dict)][-250:]
        self._write_manifest(episode, manifest)
        return artifact

    def _state(self) -> dict[str, Any]:
        if self.state_path.is_file():
            try:
                payload = json.loads(self.state_path.read_text(encoding="utf-8"))
                if isinstance(payload, dict):
                    return payload
            except (OSError, json.JSONDecodeError):
                pass
        return {"schema_version": 1, "active_job": None, "history": []}

    def _write_state(self, payload: dict[str, Any]) -> None:
        payload["updated_at"] = now_iso()
        atomic_write_json(self.state_path, payload)

    def _recover_stale_state(self) -> None:
        state = self._state()
        active = state.get("active_job")
        if active:
            history = list(state.get("history") or [])
            history.append({**active, "status": "orphaned", "finished_at": now_iso(), "error": "Previous studio process ended before the job released the GPU slot."})
            state["history"] = history[-100:]
            state["active_job"] = None
            try:
                self._write_state(state)
            except OSError:
                # A synced folder may be temporarily unavailable during app
                # startup. The in-process gate is still clear, so a later job
                # can proceed and retry persistence on its next state update.
                pass

    def _acquire(self, job: dict[str, Any], project: Path) -> None:
        with self._lock:
            if self._active is not None:
                active = self._active
                raise OrchestratorBusy(
                    f"GPU is busy with {active.get('role', 'unknown')} job {active.get('id', 'unknown')}."
                )
            self._active = {"id": job["id"], "role": job["role"], "model_id": job["model_id"], "project": str(project), "pid": os.getpid()}
            state = self._state()
            state["active_job"] = self._active
            try:
                self._write_state(state)
            except Exception:
                self._active = None
                raise

    def _release(self, job: dict[str, Any]) -> None:
        with self._lock:
            self._active = None
            state = self._state()
            state["active_job"] = None
            history = list(state.get("history") or [])
            history.append({"id": job["id"], "role": job["role"], "model_id": job["model_id"], "status": job.get("status", "completed"), "finished_at": job.get("finished_at") or now_iso()})
            state["history"] = history[-100:]
            try:
                self._write_state(state)
            except OSError:
                # Releasing the in-process GPU gate is more important than a
                # transient sync-folder write failure. The next job will
                # retry the state update and the job record remains persisted.
                pass

    def _lmstudio_models(self, endpoint: str) -> list[str]:
        base = str(endpoint or "").strip().rstrip("/")
        if not base:
            return []
        url = base if base.endswith("/v1/models") else base + "/v1/models"
        request = urllib.request.Request(url, headers={"Accept": "application/json"})
        try:
            with urllib.request.urlopen(request, timeout=2) as response:
                payload = json.loads(response.read().decode("utf-8"))
        except (OSError, ValueError, urllib.error.URLError):
            return []
        values = payload.get("data", []) if isinstance(payload, dict) else []
        return [str(item.get("id", "")).strip() for item in values if isinstance(item, dict) and str(item.get("id", "")).strip()]

    def _lmstudio_active_models(self) -> list[str]:
        """Return models actually resident in LM Studio memory.

        LM Studio's OpenAI-compatible ``/v1/models`` route can expose the
        entire local library. The CLI's ``ps`` command is authoritative for
        VRAM-safe switching and restoration.
        """
        executable = self._lms_executable()
        if not executable:
            return []
        try:
            result = subprocess.run(
                [executable, "ps"], capture_output=True, text=True,
                encoding='utf-8', errors='replace', timeout=10, check=False,
            )
        except (OSError, subprocess.SubprocessError):
            return []
        if result.returncode != 0:
            return []
        active = []
        for raw_line in (result.stdout or '').splitlines():
            line = raw_line.strip()
            if not line or line.startswith(('No models are currently loaded', 'To load a model', 'IDENTIFIER')):
                continue
            identifier = line.split()[0].strip()
            if identifier and identifier not in {'MODEL', 'STATUS', 'SIZE', 'CONTEXT', 'PARALLEL', 'DEVICE', 'TTL'}:
                active.append(identifier)
        return active

    def _lmstudio_loaded_models(self, endpoint: str = '') -> list[str]:
        """Use active CLI state when available, with an API fallback."""
        if self._lms_executable():
            return self._lmstudio_active_models()
        return self._lmstudio_models(endpoint)

    def _lms_executable(self) -> str | None:
        return shutil.which("lms") or shutil.which("lms.exe")

    def _run_lms(self, args: list[str]) -> tuple[bool, str]:
        executable = self._lms_executable()
        if not executable:
            return False, "LM Studio CLI (lms) was not found on PATH."
        try:
            # LM Studio's Windows CLI emits UTF-8 even when the host console
            # is using the legacy cp1252 code page. Decode explicitly so a
            # model-load diagnostic cannot strand the orchestration job in a
            # subprocess reader thread.
            result = subprocess.run(
                [executable, *args], capture_output=True, text=True,
                encoding='utf-8', errors='replace', timeout=45, check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            return False, str(exc)
        detail = (result.stdout or result.stderr or "").strip()
        return result.returncode == 0, detail

    def _free_comfyui(self, endpoint: str = "") -> tuple[bool, str]:
        """Ask ComfyUI to release cached weights before another GPU job."""
        base = str(endpoint or os.environ.get('DRAMA_STUDIO_COMFYUI_ENDPOINT', 'http://127.0.0.1:8188') or '').strip().rstrip('/')
        if not base:
            return False, 'ComfyUI endpoint is not configured.'
        request = urllib.request.Request(
            base + '/free',
            data=json.dumps({'unload_models': True, 'free_memory': True}).encode('utf-8'),
            headers={'Accept': 'application/json', 'Content-Type': 'application/json'},
            method='POST',
        )
        try:
            with urllib.request.urlopen(request, timeout=5) as response:
                response.read()
            return True, 'ComfyUI released cached models.'
        except (OSError, urllib.error.URLError, TimeoutError) as exc:
            return False, str(exc)

    @staticmethod
    def _comfyui_endpoint(endpoint: str = "") -> tuple[str, str, int]:
        """Normalize a ComfyUI URL and return its loopback launch address."""
        base = str(endpoint or os.environ.get('DRAMA_STUDIO_COMFYUI_ENDPOINT', 'http://127.0.0.1:8188') or '').strip().rstrip('/')
        if not base:
            base = 'http://127.0.0.1:8188'
        parsed = urllib.parse.urlparse(base)
        host = str(parsed.hostname or '').strip().lower()
        if parsed.scheme not in {'http', 'https'} or not host:
            raise RuntimeError(f'ComfyUI endpoint is not a valid HTTP URL: {base}')
        port = int(parsed.port or (443 if parsed.scheme == 'https' else 80))
        return base, host, port

    @staticmethod
    def _comfyui_endpoint_ready(base: str, *, timeout: float = 2.0) -> bool:
        """Return whether the local ComfyUI health endpoint responds."""
        request = urllib.request.Request(
            base.rstrip('/') + '/system_stats',
            headers={'Accept': 'application/json'},
            method='GET',
        )
        try:
            with urllib.request.urlopen(request, timeout=float(timeout)) as response:
                return 200 <= int(getattr(response, 'status', 200) or 200) < 300
        except (OSError, urllib.error.URLError, TimeoutError):
            return False

    def _comfyui_roots(self) -> tuple[Path, Path]:
        """Resolve the runtime and ComfyUI roots from the machine manifest."""
        saved: dict[str, Any] = {}
        manifest_path = self.root / 'model_paths.json'
        try:
            payload = json.loads(manifest_path.read_text(encoding='utf-8'))
            if isinstance(payload, dict):
                saved = payload
        except (OSError, json.JSONDecodeError):
            saved = {}
        runtime_root = Path(
            str(saved.get('runtime_root', '') or os.environ.get('WAN2GP_ROOT', '') or (Path.home() / 'Documents' / 'Codex' / 'LTX-Drama'))
        ).expanduser()
        comfy_root = Path(
            str(saved.get('comfyui_root', '') or os.environ.get('COMFYUI_ROOT', '') or (Path.home() / 'Documents' / 'Codex' / 'ComfyUI'))
        ).expanduser()
        return runtime_root, comfy_root

    def ensure_comfyui(self, endpoint: str = "", *, timeout: float = 90.0) -> dict[str, Any]:
        """Start local ComfyUI when an image job needs it.

        Only loopback endpoints are eligible for automatic startup. The service
        stays alive for later image work, while each heavy job still releases
        cached weights through :meth:`_free_comfyui` before switching providers.
        """
        base, host, port = self._comfyui_endpoint(endpoint)
        if self._comfyui_endpoint_ready(base):
            return {'ready': True, 'started': False, 'endpoint': base, 'detail': f'ComfyUI is ready at {base}.'}
        if host not in {'127.0.0.1', 'localhost', '::1'}:
            raise RuntimeError(f'ComfyUI is offline at {base}; automatic startup is limited to the local computer.')

        process = self._provider_processes.get(base)
        if process is not None and process.poll() is not None:
            self._provider_processes.pop(base, None)
            process = None
        started = process is None
        runtime_root, comfy_root = self._comfyui_roots()
        python = runtime_root / '.venv' / 'Scripts' / 'python.exe'
        entrypoint = comfy_root / 'main.py'
        if process is None:
            missing = []
            if not python.is_file():
                missing.append(str(python))
            if not entrypoint.is_file():
                missing.append(str(entrypoint))
            if missing:
                raise RuntimeError('ComfyUI cannot start because required files are missing: ' + ', '.join(missing))
            log_dir = comfy_root / 'logs'
            log_dir.mkdir(parents=True, exist_ok=True)
            stdout_path = log_dir / 'drama-studio-comfyui.out.log'
            stderr_path = log_dir / 'drama-studio-comfyui.err.log'
            creationflags = int(getattr(subprocess, 'CREATE_NEW_PROCESS_GROUP', 0)) | int(getattr(subprocess, 'DETACHED_PROCESS', 0))
            with stdout_path.open('a', encoding='utf-8') as stdout, stderr_path.open('a', encoding='utf-8') as stderr:
                process = subprocess.Popen(
                    [str(python), 'main.py', '--listen', host, '--port', str(port), '--disable-auto-launch'],
                    cwd=str(comfy_root),
                    stdout=stdout,
                    stderr=stderr,
                    creationflags=creationflags,
                )
            self._provider_processes[base] = process

        deadline = time.monotonic() + max(1.0, float(timeout))
        while time.monotonic() < deadline:
            if self._comfyui_endpoint_ready(base, timeout=2.0):
                detail = f'ComfyUI started at {base}.' if started else f'ComfyUI is ready at {base}.'
                return {'ready': True, 'started': started, 'endpoint': base, 'detail': detail}
            if process.poll() is not None:
                break
            time.sleep(1.0)
        if started:
            self._provider_processes.pop(base, None)
        log_path = comfy_root / 'logs' / 'drama-studio-comfyui.err.log'
        raise RuntimeError(f'ComfyUI did not become ready at {base} within {float(timeout):.0f}s. Inspect {log_path}.')

    def prepare_provider(
        self,
        role: str,
        *,
        endpoint: str = "",
        current_model: str = "",
        comfyui_endpoint: str = "",
    ) -> list[str]:
        """Release writer GPU memory before a different heavy provider starts."""
        policy = self._registry.get("resource_policy", {})
        if role in {"writing", "review"}:
            # The selected writing/review model is part of the job contract.
            # The CLI's ``ps`` output is the authoritative resident-model list;
            # keep at most the selected model loaded so an image/video pass
            # cannot compete with a second LM Studio model for the 8 GB GPU.
            executable = self._lms_executable()
            loaded = self._lmstudio_loaded_models(endpoint) if current_model else []
            if not executable or not current_model:
                return []
            previous = [item for item in loaded if item != current_model]
            if role == "review" and previous:
                self._suspended_writer_models[str(endpoint)] = previous
            notes = []
            if previous:
                unloaded, detail = self._run_lms(["unload", "--all"])
                if unloaded:
                    notes.append("Unloaded competing LM Studio models before the selected job.")
                else:
                    notes.append(f"LM Studio unload was not automatic: {detail}")
                    return notes
            if loaded == [current_model] or (not loaded and current_model in loaded):
                return notes
            ok, detail = self._run_lms(["load", current_model, "--gpu", "max"])
            label = "writer" if role == "writing" else "review"
            notes.append(f"Loaded the selected LM Studio {label} model." if ok else f"{label.title()} model load needs attention: {detail}")
            return notes
        if not policy.get("auto_switch_models", True):
            return []
        comfy_note = []
        if role not in {"image_generation", "image_generation_quality", "identity_consistency"}:
            # ``endpoint`` belongs to LM Studio for writer/review jobs. Video
            # jobs need an explicit ComfyUI endpoint so cached image weights
            # are released before Wan2GP starts using the GPU.
            ok, detail = self._free_comfyui(comfyui_endpoint or endpoint)
            if ok:
                comfy_note.append(detail)
        loaded = self._lmstudio_loaded_models(endpoint)
        if loaded:
            self._suspended_writer_models[str(endpoint)] = loaded
        ok, detail = self._run_lms(["unload", "--all"])
        if ok:
            return comfy_note + ["Unloaded LM Studio models before the heavy job."]
        return comfy_note + [f"LM Studio unload was not automatic: {detail}"]

    def restore_provider(self, role: str, *, endpoint: str = "") -> list[str]:
        """Best-effort restore of the writer model after video/image work."""
        policy = self._registry.get("resource_policy", {})
        if not policy.get("restore_previous_writer", True) or role == "writing":
            return []
        models = self._suspended_writer_models.pop(str(endpoint), [])
        if not models:
            return []
        results = []
        for model_id in models[:1]:
            ok, detail = self._run_lms(["load", model_id, "--gpu", "max"])
            results.append("Restored the previous LM Studio model." if ok else f"Writer model restore needs attention: {detail}")
        return results

    @contextmanager
    def job(
        self,
        project: str | Path,
        *,
        role: str,
        model_id: str | None = None,
        kind: str = "inference",
        payload: dict[str, Any] | None = None,
        endpoint: str = "",
        current_model: str = "",
        comfyui_endpoint: str = "",
    ) -> Iterator[dict[str, Any]]:
        """Run a persisted, GPU-exclusive orchestration job."""
        episode = Path(project).resolve()
        job = self.start_job(episode, role=role, model_id=model_id, kind=kind, payload=payload)
        started = time.monotonic()
        gate = self.preflight(episode, role=role, model_id=job['model_id'])
        if not gate['ready']:
            detail = '; '.join(item['detail'] for item in gate['checks'] if not item['ok'])
            self._update_job(
                episode,
                job['id'],
                status='blocked',
                finished_at=now_iso(),
                elapsed_seconds=0,
                error=f'Orchestration preflight blocked: {detail}',
                recovery=recovery_recommendation(detail),
                preflight=gate,
            )
            if any(item['name'] == 'gpu_slot' and not item['ok'] for item in gate['checks']):
                raise OrchestratorBusy(detail)
            raise RuntimeError(f'Orchestration preflight blocked: {detail}')
        try:
            self._acquire(job, episode)
        except Exception as exc:
            self._update_job(episode, job["id"], status="blocked", finished_at=now_iso(), error=str(exc))
            raise
        try:
            preparation = self.prepare_provider(
                role,
                endpoint=endpoint,
                current_model=current_model,
                comfyui_endpoint=comfyui_endpoint,
            )
            if role in {'image_generation', 'image_generation_quality', 'identity_consistency'}:
                comfy_ready = self.ensure_comfyui(comfyui_endpoint or endpoint)
                preparation.insert(0, comfy_ready['detail'])
            job = self._update_job(episode, job["id"], status="running", started_at=now_iso(), preparation=preparation, preflight=gate)
            restoration: list[str] = []
            try:
                yield job
            except (Exception, KeyboardInterrupt) as exc:
                elapsed = round(time.monotonic() - started, 2)
                restoration = self.restore_provider(role, endpoint=endpoint)
                job = self._update_job(
                    episode,
                    job["id"],
                    status="failed",
                    finished_at=now_iso(),
                    elapsed_seconds=elapsed,
                    error=str(exc),
                    recovery=recovery_recommendation(exc),
                    restoration=restoration,
                )
                raise
            else:
                elapsed = round(time.monotonic() - started, 2)
                restoration = self.restore_provider(role, endpoint=endpoint)
                job = self._update_job(episode, job["id"], status="completed", finished_at=now_iso(), elapsed_seconds=elapsed, restoration=restoration)
        except Exception:
            # Preparation can fail before the caller enters the context body.
            # Keep the persisted job and in-process gate consistent in that case.
            if job.get("status") not in {"failed", "completed"}:
                job = self._update_job(
                    episode,
                    job["id"],
                    status="failed",
                    finished_at=now_iso(),
                    elapsed_seconds=round(time.monotonic() - started, 2),
                    error="Provider preparation failed.",
                    recovery=recovery_recommendation("Provider preparation failed."),
                )
            raise
        finally:
            self._release(job)

    def status(self, *, endpoint: str = "") -> dict[str, Any]:
        """Return a UI-safe snapshot of orchestration and local services."""
        nvidia = shutil.which("nvidia-smi")
        gpu = {"available": False, "detail": "nvidia-smi was not found on PATH"}
        if nvidia:
            try:
                result = subprocess.run(
                    [nvidia, "--query-gpu=name,memory.total,memory.used", "--format=csv,noheader,nounits"],
                    capture_output=True, text=True, timeout=4, check=False,
                )
                gpu = {"available": result.returncode == 0 and bool(result.stdout.strip()), "detail": (result.stdout or result.stderr).strip()}
            except (OSError, subprocess.SubprocessError) as exc:
                gpu = {"available": False, "detail": str(exc)}
        return {
            "active_job": copy.deepcopy(self._active),
            "busy": self._active is not None,
            "gpu": gpu,
            "lmstudio_models": self._lmstudio_loaded_models(endpoint),
            "lmstudio_cli": bool(self._lms_executable()),
            "registry_path": str(self.registry_path),
            "model_count": len(self._registry.get("models", [])),
            "registered_models": [
                {
                    "id": item.get("id", ""),
                    "role": item.get("role", ""),
                    "label": item.get("label", item.get("id", "")),
                    "runtime": item.get("runtime", ""),
                    "enabled": bool(item.get("enabled", False)),
                }
                for item in self._registry.get("models", [])
            ],
            "resource_policy": copy.deepcopy(self._registry.get("resource_policy", {})),
            "storage_policy": copy.deepcopy(self._registry.get("storage_policy", {})),
        }

    def provider_health(
        self,
        *,
        lmstudio_endpoint: str = "",
        comfyui_endpoint: str = "",
        render_root: str | Path | None = None,
    ) -> dict[str, Any]:
        """Probe each registered runtime without importing optional model packages."""
        from provider_runtime import ProviderRuntime

        runtime = ProviderRuntime(render_root=render_root)
        results = []
        cache: dict[tuple[str, str, str, bool, str], dict[str, Any]] = {}
        for model in self._registry.get("models", []):
            runtime_name = str(model.get("runtime", ""))
            # Python-service entries each have their own local model folder;
            # keep those probes distinct even though they share an adapter.
            # A shared endpoint is fine for ComfyUI, but LM Studio readiness is
            # model-specific: the writer and visual-review entries must each
            # verify their own local_model_id. Keep those probes distinct.
            identity = str(model.get("id", "")) if runtime_name in {"python_service", "lmstudio"} else "shared"
            key = (runtime_name, str(lmstudio_endpoint), str(comfyui_endpoint), bool(model.get("enabled", False)), identity)
            if key not in cache:
                cache[key] = runtime.health(
                    model,
                    lmstudio_endpoint=lmstudio_endpoint,
                    comfyui_endpoint=comfyui_endpoint,
                    render_root=render_root,
                )
            result = copy.deepcopy(cache[key])
            # Keep the individual registry identity even when the runtime probe
            # was reused for another model sharing the same service.
            result["model_id"] = model.get("id", "")
            result["label"] = model.get("label", model.get("id", ""))
            result["role"] = model.get("role", "")
            result["enabled"] = bool(model.get("enabled", False))
            results.append(result)
        return {
            "providers": results,
            "assembly": runtime.assembly_health(render_root=render_root),
        }


DEFAULT_ORCHESTRATOR = Orchestrator()
