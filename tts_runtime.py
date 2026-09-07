"""Optional in-process Qwen3-TTS adapter for local character voices."""

from __future__ import annotations

import gc
import os
from pathlib import Path
from typing import Any


class TTSRuntimeError(RuntimeError):
    """Raised when Qwen3-TTS is not installed or configured locally."""


class QwenTTSRuntime:
    """Load one Qwen3-TTS model for a job, then release it from GPU memory."""

    def __init__(self, model_ref: str, *, allow_download: bool = False):
        self.model_ref = str(model_ref or '').strip()
        self.allow_download = bool(allow_download)
        self.model: Any = None
        self.torch: Any = None

    def _load(self):
        if not self.model_ref:
            raise TTSRuntimeError('Choose a local Qwen3-TTS model directory or enable an explicit model download.')
        local = Path(self.model_ref).expanduser()
        if not local.is_dir() and not self.allow_download:
            raise TTSRuntimeError(
                f'Qwen3-TTS model is not present at {local}. Download it into a local folder first, or explicitly enable model download.'
            )
        # librosa/numba used by qwen-tts needs a writable cache directory on
        # Windows. Keep it in the app cache so a synced Documents folder does
        # not make the optional adapter fail during import.
        cache_dir = Path(__file__).resolve().parent / '.cache' / 'numba'
        cache_dir.mkdir(parents=True, exist_ok=True)
        os.environ.setdefault('NUMBA_CACHE_DIR', str(cache_dir))
        try:
            import torch
            from qwen_tts import Qwen3TTSModel
        except ImportError as exc:
            raise TTSRuntimeError('Install qwen-tts, torch, and soundfile in the configured local Python environment before using this provider.') from exc
        self.torch = torch
        if torch.cuda.is_available():
            device_map = 'cuda:0'
            dtype = torch.bfloat16
        else:
            device_map = 'cpu'
            dtype = torch.float32
        kwargs = {'device_map': device_map, 'dtype': dtype, 'attn_implementation': 'sdpa'}
        try:
            self.model = Qwen3TTSModel.from_pretrained(self.model_ref, **kwargs)
        except TypeError:
            # Older qwen-tts releases may call the dtype parameter
            # ``torch_dtype``; keeping this fallback makes the provider easier
            # to use in an existing isolated environment.
            kwargs.pop('dtype', None)
            kwargs['torch_dtype'] = dtype
            self.model = Qwen3TTSModel.from_pretrained(self.model_ref, **kwargs)
        except Exception as exc:
            raise TTSRuntimeError(f'Qwen3-TTS could not load {self.model_ref}: {exc}') from exc
        return self.model

    def generate_voice_design(self, text: str, language: str, instruction: str, output: str | Path) -> tuple[Path, int]:
        model = self._load()
        if not str(text or '').strip() or not str(instruction or '').strip():
            raise TTSRuntimeError('VoiceDesign requires spoken text and a voice description.')
        try:
            import soundfile as sf
            wavs, sample_rate = model.generate_voice_design(
                text=str(text).strip(),
                language=str(language or 'Auto'),
                instruct=str(instruction).strip(),
                non_streaming_mode=True,
                max_new_tokens=2048,
            )
            destination = Path(output).resolve()
            destination.parent.mkdir(parents=True, exist_ok=True)
            sf.write(destination, wavs[0], sample_rate)
        except TTSRuntimeError:
            raise
        except Exception as exc:
            raise TTSRuntimeError(f'Qwen3-TTS voice design failed: {exc}') from exc
        return destination, int(sample_rate)

    def generate_voice_clone(
        self,
        text: str,
        language: str,
        reference_audio: str | Path,
        reference_text: str,
        output: str | Path,
        *,
        x_vector_only: bool = False,
    ) -> tuple[Path, int]:
        model = self._load()
        reference = Path(reference_audio).expanduser()
        if not reference.is_file():
            raise TTSRuntimeError(f'Voice reference audio is missing: {reference}')
        if not str(text or '').strip():
            raise TTSRuntimeError('Voice cloning requires spoken text.')
        if not x_vector_only and not str(reference_text or '').strip():
            raise TTSRuntimeError('Provide the transcript for the reference audio, or enable x-vector-only mode.')
        try:
            import soundfile as sf
            wavs, sample_rate = model.generate_voice_clone(
                text=str(text).strip(),
                language=str(language or 'Auto'),
                ref_audio=str(reference.resolve()),
                ref_text=str(reference_text or '').strip() or None,
                x_vector_only_mode=bool(x_vector_only),
                max_new_tokens=2048,
            )
            destination = Path(output).resolve()
            destination.parent.mkdir(parents=True, exist_ok=True)
            sf.write(destination, wavs[0], sample_rate)
        except TTSRuntimeError:
            raise
        except Exception as exc:
            raise TTSRuntimeError(f'Qwen3-TTS voice cloning failed: {exc}') from exc
        return destination, int(sample_rate)

    def close(self) -> None:
        model = self.model
        self.model = None
        if model is not None:
            del model
        gc.collect()
        if self.torch is not None and getattr(self.torch, 'cuda', None) is not None and self.torch.cuda.is_available():
            self.torch.cuda.empty_cache()
