"""Small ComfyUI API client used by Drama Studio's optional still-image step."""

from __future__ import annotations

import json
import os
import shutil
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path
from typing import Any

try:
    from model_setup import manifest as model_manifest
except ImportError:  # Keep the standalone client usable in older packages.
    def model_manifest() -> dict[str, Any]:
        return {}


class ComfyUIError(RuntimeError):
    """Raised when ComfyUI cannot queue or return an image."""


class ComfyUIClient:
    def __init__(self, endpoint: str = "http://127.0.0.1:8188"):
        self.endpoint = str(endpoint or "http://127.0.0.1:8188").strip().rstrip("/")
        if not self.endpoint:
            self.endpoint = "http://127.0.0.1:8188"
        self.client_id = uuid.uuid4().hex

    def _request(self, path: str, *, method: str = "GET", payload: dict[str, Any] | None = None, timeout: float = 20) -> Any:
        url = path if path.startswith("http") else self.endpoint + (path if path.startswith("/") else "/" + path)
        body = json.dumps(payload).encode("utf-8") if payload is not None else None
        headers = {"Accept": "application/json"}
        if body is not None:
            headers["Content-Type"] = "application/json"
        request = urllib.request.Request(url, data=body, headers=headers, method=method)
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                raw = response.read()
        except urllib.error.HTTPError as exc:
            detail = exc.read().decode("utf-8", errors="replace")
            raise ComfyUIError(f"ComfyUI returned HTTP {exc.code}: {detail[:500]}") from exc
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            reason = getattr(exc, "reason", exc)
            raise ComfyUIError(f"Could not reach ComfyUI at {self.endpoint}: {reason}") from exc
        if not raw:
            return {}
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ComfyUIError("ComfyUI returned invalid JSON.") from exc

    def _request_bytes(self, path: str, *, timeout: float = 60) -> bytes:
        url = path if path.startswith("http") else self.endpoint + (path if path.startswith("/") else "/" + path)
        request = urllib.request.Request(url, headers={"Accept": "image/*"}, method="GET")
        try:
            with urllib.request.urlopen(request, timeout=timeout) as response:
                return response.read()
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError) as exc:
            raise ComfyUIError(f"ComfyUI image download failed: {exc}") from exc

    def health(self) -> dict[str, Any]:
        payload = self._request("/system_stats", timeout=3)
        return payload if isinstance(payload, dict) else {}

    def checkpoints(self) -> list[str]:
        """Discover checkpoint names from ComfyUI's built-in node metadata."""
        payload = self._request("/object_info", timeout=10)
        node = payload.get("CheckpointLoaderSimple", {}) if isinstance(payload, dict) else {}
        inputs = node.get("input", {}).get("required", {}) if isinstance(node, dict) else {}
        values = inputs.get("ckpt_name", [[]]) if isinstance(inputs, dict) else [[]]
        choices = values[0] if isinstance(values, list) and values else []
        return [str(item) for item in choices if str(item).strip()]

    @staticmethod
    def stage_input_image(source: str | Path, *, prefix: str = "drama_studio") -> str:
        """Copy a local reference into ComfyUI's input tree and return its API name."""
        source_path = Path(source).expanduser().resolve()
        if not source_path.is_file() or source_path.stat().st_size <= 0:
            raise ComfyUIError(f"Reference image is missing or empty: {source_path}")
        configured = str(os.environ.get("COMFYUI_ROOT", "") or model_manifest().get("comfyui_root", "")).strip()
        root = Path(configured).expanduser() if configured else (Path.home() / "Documents" / "Codex" / "ComfyUI")
        input_root = root / "input"
        if not root.is_dir():
            raise ComfyUIError(f"ComfyUI root is not available at {root}")
        folder = input_root / "drama_studio"
        folder.mkdir(parents=True, exist_ok=True)
        suffix = source_path.suffix.lower() if source_path.suffix.lower() in {".png", ".jpg", ".jpeg", ".webp"} else ".png"
        destination = folder / f"{str(prefix or 'reference').strip().replace(' ', '_')}_{uuid.uuid4().hex[:10]}{suffix}"
        shutil.copy2(source_path, destination)
        return str(destination.relative_to(input_root)).replace("\\", "/")

    @staticmethod
    def sdxl_workflow(
        prompt: str,
        negative_prompt: str,
        *,
        checkpoint: str,
        seed: int,
        width: int = 768,
        height: int = 768,
        filename_prefix: str = "drama_studio",
        steps: int = 25,
        cfg: float = 6.0,
    ) -> dict[str, Any]:
        """Build a portable API-format SDXL workflow using standard nodes."""
        return {
            "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": checkpoint}},
            "2": {"class_type": "EmptyLatentImage", "inputs": {"width": int(width), "height": int(height), "batch_size": 1}},
            "3": {"class_type": "CLIPTextEncode", "inputs": {"text": str(prompt), "clip": ["1", 1]}},
            "4": {"class_type": "CLIPTextEncode", "inputs": {"text": str(negative_prompt), "clip": ["1", 1]}},
            "5": {"class_type": "KSampler", "inputs": {
                "seed": int(seed), "steps": int(steps), "cfg": float(cfg), "sampler_name": "euler",
                "scheduler": "normal", "denoise": 1.0, "model": ["1", 0],
                "positive": ["3", 0], "negative": ["4", 0], "latent_image": ["2", 0],
            }},
            "6": {"class_type": "VAEDecode", "inputs": {"samples": ["5", 0], "vae": ["1", 2]}},
            "7": {"class_type": "SaveImage", "inputs": {"filename_prefix": str(filename_prefix), "images": ["6", 0]}},
        }

    @staticmethod
    def sdxl_ipadapter_workflow(
        prompt: str,
        negative_prompt: str,
        *,
        checkpoint: str,
        reference_image: str,
        seed: int,
        width: int = 768,
        height: int = 768,
        filename_prefix: str = "drama_studio_identity",
        steps: int = 25,
        cfg: float = 6.0,
        weight: float = 0.85,
        ipadapter_file: str = "sdxl_models\\ip-adapter-plus-face_sdxl_vit-h.safetensors",
        clip_vision: str = "CLIP-ViT-H-14-laion2B-s32B-b79K.safetensors",
    ) -> dict[str, Any]:
        """Build a standard SDXL + IP-Adapter identity-reference workflow."""
        return {
            "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": checkpoint}},
            "2": {"class_type": "LoadImage", "inputs": {"image": str(reference_image), "upload": "image"}},
            "3": {"class_type": "IPAdapterModelLoader", "inputs": {"ipadapter_file": ipadapter_file}},
            "4": {"class_type": "CLIPVisionLoader", "inputs": {"clip_name": clip_vision}},
            "5": {"class_type": "IPAdapterAdvanced", "inputs": {
                "model": ["1", 0], "ipadapter": ["3", 0], "image": ["2", 0],
                "weight": float(weight), "weight_type": "linear", "combine_embeds": "concat",
                "start_at": 0.0, "end_at": 1.0, "embeds_scaling": "V only", "clip_vision": ["4", 0],
            }},
            "6": {"class_type": "EmptyLatentImage", "inputs": {"width": int(width), "height": int(height), "batch_size": 1}},
            "7": {"class_type": "CLIPTextEncode", "inputs": {"text": str(prompt), "clip": ["1", 1]}},
            "8": {"class_type": "CLIPTextEncode", "inputs": {"text": str(negative_prompt), "clip": ["1", 1]}},
            "9": {"class_type": "KSampler", "inputs": {
                "seed": int(seed), "steps": int(steps), "cfg": float(cfg), "sampler_name": "euler",
                "scheduler": "normal", "denoise": 1.0, "model": ["5", 0],
                "positive": ["7", 0], "negative": ["8", 0], "latent_image": ["6", 0],
            }},
            "10": {"class_type": "VAEDecode", "inputs": {"samples": ["9", 0], "vae": ["1", 2]}},
            "11": {"class_type": "SaveImage", "inputs": {"filename_prefix": str(filename_prefix), "images": ["10", 0]}},
        }

    @staticmethod
    def photomaker_workflow(
        prompt: str,
        negative_prompt: str,
        *,
        checkpoint: str,
        reference_image: str,
        seed: int,
        width: int = 768,
        height: int = 768,
        filename_prefix: str = "drama_photomaker",
        steps: int = 25,
        cfg: float = 6.0,
        photomaker_model: str = "photomaker-v2.bin",
    ) -> dict[str, Any]:
        """Build a standard SDXL + PhotoMaker identity-reference workflow."""
        text = str(prompt or "").strip()
        if "photomaker" not in text.lower().split():
            text = (text + " photomaker").strip()
        return {
            "1": {"class_type": "CheckpointLoaderSimple", "inputs": {"ckpt_name": checkpoint}},
            "2": {"class_type": "LoadImage", "inputs": {"image": str(reference_image), "upload": "image"}},
            "3": {"class_type": "PhotoMakerLoaderV2", "inputs": {"photomaker_model_name": photomaker_model}},
            "4": {"class_type": "PhotoMakerEncodeV2", "inputs": {
                "photomakerv2": ["3", 0], "image": ["2", 0], "clip": ["1", 1], "text": text,
            }},
            "5": {"class_type": "CLIPTextEncode", "inputs": {"text": str(negative_prompt), "clip": ["1", 1]}},
            "6": {"class_type": "EmptyLatentImage", "inputs": {"width": int(width), "height": int(height), "batch_size": 1}},
            "7": {"class_type": "KSampler", "inputs": {
                "seed": int(seed), "steps": int(steps), "cfg": float(cfg), "sampler_name": "euler",
                "scheduler": "normal", "denoise": 1.0, "model": ["1", 0],
                "positive": ["4", 0], "negative": ["5", 0], "latent_image": ["6", 0],
            }},
            "8": {"class_type": "VAEDecode", "inputs": {"samples": ["7", 0], "vae": ["1", 2]}},
            "9": {"class_type": "SaveImage", "inputs": {"filename_prefix": str(filename_prefix), "images": ["8", 0]}},
        }

    @staticmethod
    def flux2_klein_workflow(
        prompt: str,
        negative_prompt: str = "",
        *,
        seed: int,
        width: int = 768,
        height: int = 768,
        filename_prefix: str = "drama_flux2_klein",
        steps: int = 20,
        cfg: float = 5.0,
        unet_name: str = "flux-2-klein-base-4b-fp8.safetensors",
        clip_name: str = "qwen_3_4b_fp4_flux2.safetensors",
        vae_name: str = "flux2-vae.safetensors",
        sampler_name: str = "euler",
    ) -> dict[str, Any]:
        """Build the current ComfyUI native FLUX.2 Klein text-to-image graph."""
        return {
            "1": {"class_type": "UNETLoader", "inputs": {"unet_name": unet_name, "weight_dtype": "default"}},
            "2": {"class_type": "CLIPLoader", "inputs": {"clip_name": clip_name, "type": "flux2", "device": "default"}},
            "3": {"class_type": "CLIPTextEncode", "inputs": {"text": str(prompt), "clip": ["2", 0]}},
            "4": {"class_type": "CLIPTextEncode", "inputs": {"text": str(negative_prompt), "clip": ["2", 0]}},
            "5": {"class_type": "VAELoader", "inputs": {"vae_name": vae_name}},
            "6": {"class_type": "EmptyFlux2LatentImage", "inputs": {"width": int(width), "height": int(height), "batch_size": 1}},
            "7": {"class_type": "RandomNoise", "inputs": {"noise_seed": int(seed)}},
            "8": {"class_type": "KSamplerSelect", "inputs": {"sampler_name": sampler_name}},
            "9": {"class_type": "Flux2Scheduler", "inputs": {"steps": int(steps), "width": int(width), "height": int(height)}},
            "10": {"class_type": "CFGGuider", "inputs": {
                "model": ["1", 0], "positive": ["3", 0], "negative": ["4", 0], "cfg": float(cfg),
            }},
            "11": {"class_type": "SamplerCustomAdvanced", "inputs": {
                "noise": ["7", 0], "guider": ["10", 0], "sampler": ["8", 0],
                "sigmas": ["9", 0], "latent_image": ["6", 0],
            }},
            "12": {"class_type": "VAEDecode", "inputs": {"samples": ["11", 0], "vae": ["5", 0]}},
            "13": {"class_type": "SaveImage", "inputs": {"filename_prefix": str(filename_prefix), "images": ["12", 0]}},
        }

    def queue_prompt(self, workflow: dict[str, Any]) -> str:
        payload = self._request("/prompt", method="POST", payload={"prompt": workflow, "client_id": self.client_id}, timeout=20)
        prompt_id = str(payload.get("prompt_id", "")).strip() if isinstance(payload, dict) else ""
        if not prompt_id:
            error = payload.get("error") if isinstance(payload, dict) else ""
            raise ComfyUIError(f"ComfyUI did not return a prompt id{': ' + str(error) if error else '.'}")
        return prompt_id

    def history(self, prompt_id: str) -> dict[str, Any]:
        payload = self._request("/history/" + urllib.parse.quote(str(prompt_id), safe=""), timeout=10)
        if not isinstance(payload, dict):
            return {}
        return payload.get(str(prompt_id), payload)

    def wait_for_images(self, prompt_id: str, *, timeout: float = 900, poll_seconds: float = 1.0) -> list[dict[str, str]]:
        deadline = time.monotonic() + float(timeout)
        last_error = ""
        while time.monotonic() < deadline:
            record = self.history(prompt_id)
            status = record.get("status", {}) if isinstance(record, dict) else {}
            messages = status.get("messages", []) if isinstance(status, dict) else []
            if any(isinstance(item, list) and item and item[0] == "execution_error" for item in messages):
                raise ComfyUIError("ComfyUI reported an execution error while generating the image.")
            outputs = record.get("outputs", {}) if isinstance(record, dict) else {}
            images = []
            if isinstance(outputs, dict):
                for node_output in outputs.values():
                    for image in node_output.get("images", []) if isinstance(node_output, dict) else []:
                        if not isinstance(image, dict) or not str(image.get("filename", "")).strip():
                            continue
                        images.append({
                            "filename": str(image.get("filename")),
                            "subfolder": str(image.get("subfolder", "")),
                            "type": str(image.get("type", "output")),
                        })
            if images:
                return images
            last_error = str(status.get("status_str", "") or "") if isinstance(status, dict) else ""
            time.sleep(max(0.1, float(poll_seconds)))
        raise ComfyUIError(f"ComfyUI did not finish the image before the timeout{': ' + last_error if last_error else '.'}")

    def download_image(self, image: dict[str, str], target: str | Path) -> Path:
        query = urllib.parse.urlencode({
            "filename": image.get("filename", ""),
            "subfolder": image.get("subfolder", ""),
            "type": image.get("type", "output"),
        })
        data = self._request_bytes("/view?" + query)
        destination = Path(target).resolve()
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(data)
        if destination.stat().st_size <= 0:
            raise ComfyUIError("ComfyUI returned an empty image file.")
        return destination

    def generate_sdxl(self, workflow: dict[str, Any], target: str | Path, *, timeout: float = 900, poll_seconds: float = 1.0) -> tuple[Path, str, dict[str, str]]:
        prompt_id = self.queue_prompt(workflow)
        images = self.wait_for_images(prompt_id, timeout=timeout, poll_seconds=poll_seconds)
        image = images[0]
        return self.download_image(image, target), prompt_id, image
