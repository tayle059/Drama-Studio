"""Write the machine-local model manifest after the download step."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

from huggingface_hub import HfApi


RUNTIME = Path(r"C:\Users\tayle\Documents\Codex\LTX-Drama")
ROOT = Path(__file__).resolve().parent
COMFY_MODELS = RUNTIME / "models" / "comfyui"
repos = {
    "voice-qwen3-tts-0.6b-base": "Qwen/Qwen3-TTS-12Hz-0.6B-Base",
    "voice-qwen3-tts-1.7b-voicedesign": "Qwen/Qwen3-TTS-12Hz-1.7B-VoiceDesign",
    "speech-whisper-large-v3-turbo": "openai/whisper-large-v3-turbo",
    "image-sdxl-1.0": "stabilityai/stable-diffusion-xl-base-1.0",
    "image-flux2-klein-4b-fp8": "black-forest-labs/FLUX.2-klein-base-4b-fp8",
    "identity-photomaker-v2": "TencentARC/PhotoMaker-V2",
    "identity-ip-adapter": "h94/IP-Adapter",
}
api = HfApi()
revisions = {}
for model_id, repo in repos.items():
    try:
        revisions[model_id] = str(api.model_info(repo).sha or "main")
    except Exception:
        revisions[model_id] = "main"

manifest = {
    "schema_version": 1,
    "generated_at": datetime.now(timezone.utc).isoformat(),
    "runtime_root": str(RUNTIME),
    "comfyui_root": str(Path(r"C:\Users\tayle\Documents\Codex\ComfyUI")),
    "comfyui_custom_nodes": {
        "ComfyUI_IPAdapter_plus": str(Path(r"C:\Users\tayle\Documents\Codex\ComfyUI\custom_nodes\ComfyUI_IPAdapter_plus")),
        "ComfyUI_photomakerV2_native": str(Path(r"C:\Users\tayle\Documents\Codex\ComfyUI\custom_nodes\ComfyUI_photomakerV2_native")),
    },
    "models": {
        "writer-qwen3.8-9b-uncensored": {
            "provider": "lmstudio",
            "repository": "HauhauCS/Qwen3.5-9B-Uncensored-HauhauCS-Aggressive",
            "local_model_id": "qwen3.5-9b-uncensored-hauhaucs-aggressive",
            "revision": "LM Studio local library",
        },
        "video-ltx2.5-distilled-nvfp4": {
            "provider": "wan2gp",
            "repository": "Lightricks/LTX-2.5",
            "local_path": str(RUNTIME),
            "required_files": [
                str(RUNTIME / "ckpts" / "ltx-2.5-22b-distilled_diffusion_model_nvfp4.safetensors"),
                str(RUNTIME / "ckpts" / "ltx-2.5-22b_video_embeddings_connector_nvfp4_bf16.safetensors"),
                str(RUNTIME / "ckpts" / "ltx-2.5-22b_text_embedding_projection_bf16.safetensors"),
                str(RUNTIME / "ckpts" / "ltx-2.5-22b_video_vae_bf16.safetensors"),
                str(RUNTIME / "ckpts" / "ltx-2.5-22b_diffusion_video_vae_bf16.safetensors"),
                str(RUNTIME / "ckpts" / "ltx-2.5-22b_audio_embeddings_connector_nvfp4_bf16.safetensors"),
                str(RUNTIME / "ckpts" / "ltx-2.5-22b_audio_vae_bf16.safetensors"),
                str(RUNTIME / "ckpts" / "ltx-2.5-22b_vocoder_bf16.safetensors"),
            ],
            "revision": "installed Wan2GP preset",
        },
        "image-sdxl-1.0": {
            "provider": "comfyui",
            "repository": repos["image-sdxl-1.0"],
            "local_path": str(COMFY_MODELS / "checkpoints" / "sd_xl_base_1.0_0.9vae.safetensors"),
            "revision": revisions["image-sdxl-1.0"],
        },
        "image-flux2-klein-4b-fp8": {
            "provider": "comfyui",
            "repository": repos["image-flux2-klein-4b-fp8"],
            "local_path": str(COMFY_MODELS / "diffusion_models" / "flux-2-klein-base-4b-fp8.safetensors"),
            "text_encoder_path": str(COMFY_MODELS / "text_encoders" / "qwen_3_4b_fp4_flux2.safetensors"),
            "vae_path": str(COMFY_MODELS / "vae" / "flux2-vae.safetensors"),
            "revision": revisions["image-flux2-klein-4b-fp8"],
        },
        "identity-photomaker-v2": {
            "provider": "comfyui",
            "repository": repos["identity-photomaker-v2"],
            "local_path": str(COMFY_MODELS / "photomaker" / "photomaker-v2.bin"),
            "custom_node": "ComfyUI_photomakerV2_native",
            "revision": revisions["identity-photomaker-v2"],
        },
        "identity-ip-adapter": {
            "provider": "comfyui",
            "repository": repos["identity-ip-adapter"],
            "local_path": str(COMFY_MODELS / "ipadapter" / "sdxl_models" / "ip-adapter-plus-face_sdxl_vit-h.safetensors"),
            "image_encoder_path": str(COMFY_MODELS / "ipadapter" / "clip_vision" / "CLIP-ViT-H-14-laion2B-s32B-b79K.safetensors"),
            "custom_node": "ComfyUI_IPAdapter_plus",
            "revision": revisions["identity-ip-adapter"],
        },
        "voice-qwen3-tts-0.6b-base": {
            "provider": "python_service",
            "repository": repos["voice-qwen3-tts-0.6b-base"],
            "local_path": str(RUNTIME / "models" / "qwen3-tts-0.6b-base"),
            "python_package": "qwen_tts",
            "revision": revisions["voice-qwen3-tts-0.6b-base"],
        },
        "voice-qwen3-tts-1.7b-voicedesign": {
            "provider": "python_service",
            "repository": repos["voice-qwen3-tts-1.7b-voicedesign"],
            "local_path": str(RUNTIME / "models" / "qwen3-tts-1.7b-voicedesign"),
            "python_package": "qwen_tts",
            "revision": revisions["voice-qwen3-tts-1.7b-voicedesign"],
        },
        "speech-whisper-large-v3-turbo": {
            "provider": "python_service",
            "repository": repos["speech-whisper-large-v3-turbo"],
            "local_path": str(RUNTIME / "models" / "whisper-large-v3-turbo"),
            "python_package": "transformers",
            "revision": revisions["speech-whisper-large-v3-turbo"],
        },
        "review-qwen3.5-9b": {
            "provider": "lmstudio",
            "repository": "Qwen/Qwen3.8-27B via LM Studio",
            "local_model_id": "qwen/qwen3.8-27b",
            "revision": "LM Studio local library",
            "note": "Uses the installed vision-capable LM Studio model; no duplicate 19 GB Transformers download.",
        },
    },
    "deferred": {
        "sound-moss-soundeffect-v2": {
            "repository": "OpenMOSS-Team/MOSS-SoundEffect-v2.0",
            "reason": "Deferred until the core laptop pipeline is benchmarked; preserve at least 25 GB free disk space.",
        }
    },
}
(ROOT / "model_paths.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
print(ROOT / "model_paths.json")
