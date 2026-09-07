"""Optional local Whisper adapter for take transcription and subtitle timing."""

from __future__ import annotations

import gc
import os
import shutil
import subprocess
import tempfile
from pathlib import Path
from typing import Any


class WhisperRuntimeError(RuntimeError):
    """Raised when the local Whisper provider is unavailable or misconfigured."""


class WhisperRuntime:
    """Load one faster-whisper model for a transcription job."""

    def __init__(self, model_ref: str, *, allow_download: bool = False):
        self.model_ref = str(model_ref or '').strip()
        self.allow_download = bool(allow_download)
        self.model: Any = None
        self.backend = ''

    def _load(self):
        if not self.model_ref:
            raise WhisperRuntimeError('Choose a local Whisper model directory or enable an explicit model download.')
        local = Path(self.model_ref).expanduser()
        if not local.is_dir() and not self.allow_download:
            raise WhisperRuntimeError(
                f'Whisper model is not present at {local}. Download it into a local folder first, or explicitly enable model download.'
            )
        try:
            import torch
        except ImportError as exc:
            raise WhisperRuntimeError('Install torch in the configured local Python environment before using speech review.') from exc
        device = 'cuda' if torch.cuda.is_available() else 'cpu'
        # Prefer faster-whisper when it is installed and the selected folder is
        # a CTranslate2 model. The official openai/whisper-large-v3-turbo
        # folder is Transformers format, so use the local Transformers path as
        # a first-class fallback instead of silently downloading another copy.
        try:
            from faster_whisper import WhisperModel
            self.model = WhisperModel(self.model_ref, device=device, compute_type='float16' if device == 'cuda' else 'int8')
            self.backend = 'faster-whisper'
            return self.model
        except ImportError:
            pass
        except Exception:
            # A Transformers-format folder can be present even when the
            # faster-whisper import exists; continue to the compatible loader.
            self.model = None
        try:
            from transformers import AutoModelForSpeechSeq2Seq, AutoProcessor, pipeline
            dtype = torch.float16 if device == 'cuda' else torch.float32
            model = AutoModelForSpeechSeq2Seq.from_pretrained(
                self.model_ref,
                torch_dtype=dtype,
                low_cpu_mem_usage=True,
                use_safetensors=True,
            )
            model.to(device)
            processor = AutoProcessor.from_pretrained(self.model_ref)
            self.model = pipeline(
                'automatic-speech-recognition',
                model=model,
                tokenizer=processor.tokenizer,
                feature_extractor=processor.feature_extractor,
                torch_dtype=dtype,
                device=0 if device == 'cuda' else -1,
            )
            self.backend = 'transformers'
            return self.model
        except Exception as exc:
            raise WhisperRuntimeError(f'Whisper could not load {self.model_ref}: {exc}') from exc

    def transcribe(self, audio: str | Path, *, language: str = '', beam_size: int = 5) -> dict[str, Any]:
        source = Path(audio).expanduser().resolve()
        if not source.is_file() or source.stat().st_size <= 0:
            raise WhisperRuntimeError(f'Transcription source is missing: {source}')
        model = self._load()
        pipeline_source = source
        cleanup_source: Path | None = None
        if self.backend == 'transformers' and source.suffix.lower() not in {'.wav', '.flac', '.mp3', '.m4a', '.ogg'}:
            ffmpeg_candidates = [
                Path(os.environ.get('WAN2GP_ROOT', '')) / 'ffmpeg_bins' / 'ffmpeg.exe',
                Path.home() / 'Documents' / 'Codex' / 'LTX-Drama' / 'ffmpeg_bins' / 'ffmpeg.exe',
                Path(shutil.which('ffmpeg') or ''),
            ]
            ffmpeg = next((item for item in ffmpeg_candidates if str(item) and item.is_file()), None)
            if ffmpeg:
                cache = Path(__file__).resolve().parent / '.cache' / 'whisper'
                cache.mkdir(parents=True, exist_ok=True)
                fd, temp_name = tempfile.mkstemp(prefix='speech-', suffix='.wav', dir=cache)
                os.close(fd)
                cleanup_source = Path(temp_name)
                command = [str(ffmpeg), '-y', '-i', str(source), '-vn', '-ac', '1', '-ar', '16000', str(cleanup_source)]
                result = subprocess.run(command, capture_output=True, text=True, timeout=90, check=False)
                if result.returncode == 0 and cleanup_source.is_file() and cleanup_source.stat().st_size > 0:
                    pipeline_source = cleanup_source
                else:
                    cleanup_source.unlink(missing_ok=True)
                    cleanup_source = None
        language_value = str(language or '').strip()
        kwargs = {
            'beam_size': max(1, int(beam_size)),
            'word_timestamps': True,
            'vad_filter': True,
        }
        if language_value and language_value.lower() not in {'auto', 'automatic'}:
            kwargs['language'] = language_value[:2].lower()
        try:
            if self.backend == 'transformers':
                generate_kwargs = {}
                if language_value and language_value.lower() not in {'auto', 'automatic'}:
                    generate_kwargs['language'] = language_value[:2].lower()
                # Passing decoded samples bypasses Transformers' optional
                # torchcodec path, which is not reliable on Windows with the
                # CUDA 13 PyTorch build used by the LTX runtime.
                try:
                    import soundfile as sf
                    samples, sample_rate = sf.read(str(pipeline_source), dtype='float32')
                    audio_input: Any = {'array': samples, 'sampling_rate': int(sample_rate)}
                except Exception:
                    audio_input = str(pipeline_source)
                call_kwargs = {'return_timestamps': 'word'}
                if generate_kwargs:
                    call_kwargs['generate_kwargs'] = generate_kwargs
                output = model(audio_input, **call_kwargs)
                chunks = output.get('chunks', []) if isinstance(output, dict) else []
                normalized = []
                for chunk in chunks:
                    timestamp = chunk.get('timestamp') if isinstance(chunk, dict) else None
                    text = str(chunk.get('text', '') if isinstance(chunk, dict) else '').strip()
                    if not text:
                        continue
                    start = float(timestamp[0] or 0.0) if isinstance(timestamp, (list, tuple)) and len(timestamp) > 0 and timestamp[0] is not None else 0.0
                    end = float(timestamp[1] or start) if isinstance(timestamp, (list, tuple)) and len(timestamp) > 1 and timestamp[1] is not None else start
                    normalized.append({'start': round(start, 3), 'end': round(end, 3), 'text': text, 'words': [{'word': text, 'start': round(start, 3), 'end': round(end, 3)}]})
                if not normalized:
                    text = str(output.get('text', '') if isinstance(output, dict) else '').strip()
                    if text:
                        normalized = [{'start': 0.0, 'end': 0.0, 'text': text, 'words': []}]
                return {
                    'text': ' '.join(item['text'] for item in normalized).strip(),
                    'segments': normalized,
                    'language': language_value if language_value and language_value.lower() not in {'auto', 'automatic'} else '',
                    'language_probability': 0.0,
                    'source': str(source),
                }
            segments, info = model.transcribe(str(source), **kwargs)
            normalized = []
            for segment in segments:
                text = str(getattr(segment, 'text', '') or '').strip()
                if not text:
                    continue
                words = []
                for word in getattr(segment, 'words', None) or []:
                    word_text = str(getattr(word, 'word', '') or '').strip()
                    if not word_text:
                        continue
                    words.append({
                        'word': word_text,
                        'start': round(float(getattr(word, 'start', 0.0) or 0.0), 3),
                        'end': round(float(getattr(word, 'end', 0.0) or 0.0), 3),
                    })
                normalized.append({
                    'start': round(float(getattr(segment, 'start', 0.0) or 0.0), 3),
                    'end': round(float(getattr(segment, 'end', 0.0) or 0.0), 3),
                    'text': text,
                    'words': words,
                })
            return {
                'text': ' '.join(item['text'] for item in normalized).strip(),
                'segments': normalized,
                'language': str(getattr(info, 'language', '') or ''),
                'language_probability': float(getattr(info, 'language_probability', 0.0) or 0.0),
                'source': str(source),
            }
        except WhisperRuntimeError:
            raise
        except Exception as exc:
            raise WhisperRuntimeError(f'Whisper transcription failed: {exc}') from exc
        finally:
            if cleanup_source is not None:
                cleanup_source.unlink(missing_ok=True)

    def close(self) -> None:
        self.model = None
        self.backend = ''
        gc.collect()
        try:
            import torch
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        except ImportError:
            pass
