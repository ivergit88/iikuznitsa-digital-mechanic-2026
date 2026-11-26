"""Local, opt-in speech-to-text for supported voice notes.

Audio bytes are decoded and transcribed in-process. The model is loaded lazily
from a prepared local directory or the Hugging Face cache; this module never
downloads models or sends audio to a network service.
"""

from __future__ import annotations

import io
import os
import threading
from pathlib import Path


MAX_AUDIO_BYTES = 10 * 1024 * 1024
MAX_AUDIO_SECONDS = 30
ALLOWED_MIME_TYPES = frozenset({
    "audio/aac",
    "audio/flac",
    "audio/m4a",
    "audio/mp3",
    "audio/mp4",
    "audio/mpeg",
    "audio/ogg",
    "audio/wav",
    "audio/webm",
    "audio/x-flac",
    "audio/x-m4a",
    "audio/x-wav",
})
# Only expose languages with an end-to-end real-audio smoke check. The model
# can decode more languages, but the UI should leave unverified languages as
# keyboard-only until matching recordings have been checked.
SUPPORTED_LANGUAGES = frozenset({"ru"})

_MODEL_REVISION = "ebe41f70d5b6dfa9166e2c581c45c9c0cfc57b66"
_MODEL_ENV = "MECHANIC_SPEECH_MODEL"
_REQUIRED_MODEL_FILES = ("config.json", "model.bin", "tokenizer.json", "vocabulary.txt")

_MODEL = None
_MODEL_LOAD_LOCK = threading.Lock()
_TRANSCRIPTION_LOCK = threading.Lock()


class SpeechRecognitionError(ValueError):
    """Raised for unsupported audio, a missing local model, or decode errors."""


def _normalise_language(language: str) -> str:
    if not isinstance(language, str):
        raise SpeechRecognitionError("Unsupported language. Choose ru.")
    code = language.strip().casefold().replace("_", "-").split("-", 1)[0]
    if code not in SUPPORTED_LANGUAGES:
        raise SpeechRecognitionError("Unsupported language. Choose ru.")
    return code


def _normalise_mime(mime: str) -> str:
    if not isinstance(mime, str):
        raise SpeechRecognitionError("Unsupported audio type. Provide an audio MIME type.")
    media_type = mime.split(";", 1)[0].strip().casefold()
    if media_type not in ALLOWED_MIME_TYPES:
        choices = ", ".join(sorted(ALLOWED_MIME_TYPES))
        raise SpeechRecognitionError(f"Unsupported audio type. Supported types: {choices}.")
    return media_type


def _validate_audio(audio_bytes: bytes) -> None:
    try:
        import av

        with av.open(io.BytesIO(audio_bytes)) as container:
            audio_streams = container.streams.audio
            if not audio_streams:
                raise SpeechRecognitionError("Audio could not be decoded: the file has no audio track.")
            duration = None
            if container.duration is not None:
                duration = container.duration / av.time_base
            else:
                stream = audio_streams[0]
                if stream.duration is not None and stream.time_base is not None:
                    duration = float(stream.duration * stream.time_base)
            if duration is not None and duration > MAX_AUDIO_SECONDS:
                raise SpeechRecognitionError(
                    f"Audio is longer than the {MAX_AUDIO_SECONDS}-second limit."
                )

            # WebM recordings from MediaRecorder commonly omit container and
            # stream duration. Count decoded samples as a bounded fallback so
            # missing or falsely short metadata cannot bypass the audio limit.
            decoded_seconds = 0.0
            for frame in container.decode(audio=audio_streams[0].index):
                sample_rate = frame.sample_rate
                if sample_rate:
                    decoded_seconds += frame.samples / sample_rate
                    if decoded_seconds > MAX_AUDIO_SECONDS:
                        raise SpeechRecognitionError(
                            f"Audio is longer than the {MAX_AUDIO_SECONDS}-second limit."
                        )
    except SpeechRecognitionError:
        raise
    except ImportError as exc:
        raise SpeechRecognitionError(
            "The local audio decoder is unavailable. Install it with "
            "`python -m pip install -r requirements-speech.txt`."
        ) from exc
    except Exception as exc:
        raise SpeechRecognitionError(
            "Audio could not be decoded. Try a WAV, WebM, OGG, MP3, M4A, AAC, or FLAC recording."
        ) from exc


def _model_candidates() -> list[Path]:
    candidates: list[Path] = []
    configured = os.environ.get(_MODEL_ENV)
    if configured:
        configured_path = Path(configured).expanduser()
        if not _model_is_usable(configured_path):
            raise SpeechRecognitionError(
                f"{_MODEL_ENV} points to an incomplete speech model directory: {configured_path}"
            )
        return [configured_path]

    try:
        from huggingface_hub.constants import HF_HUB_CACHE

        cache_dir = Path(HF_HUB_CACHE)
    except (ImportError, OSError):
        cache_dir = Path(os.environ.get("HF_HOME", Path.home() / ".cache" / "huggingface")) / "hub"

    snapshot = (
        cache_dir
        / "models--Systran--faster-whisper-base"
        / "snapshots"
        / _MODEL_REVISION
    )
    candidates.append(snapshot)
    return candidates


def _model_is_usable(model_dir: Path) -> bool:
    return model_dir.is_dir() and all((model_dir / name).is_file() for name in _REQUIRED_MODEL_FILES)


def _resolve_model_path() -> Path:
    for candidate in _model_candidates():
        if _model_is_usable(candidate):
            return candidate
    raise SpeechRecognitionError(
        "The offline speech model is not installed. Run "
        "`python tools/setup_speech_model.py` once, then retry."
    )


def _load_model():
    global _MODEL
    if _MODEL is not None:
        return _MODEL
    with _MODEL_LOAD_LOCK:
        if _MODEL is not None:
            return _MODEL
        try:
            from faster_whisper import WhisperModel
        except ImportError as exc:
            raise SpeechRecognitionError(
                "The optional speech runtime is not installed. Run "
                "`python -m pip install -r requirements-speech.txt`."
            ) from exc

        model_path = _resolve_model_path()
        try:
            thread_count = max(1, min(4, os.cpu_count() or 1))
            _MODEL = WhisperModel(
                str(model_path),
                device="cpu",
                compute_type="int8",
                cpu_threads=thread_count,
                num_workers=1,
                local_files_only=True,
            )
        except Exception as exc:
            raise SpeechRecognitionError(
                f"The local speech model could not be loaded from {model_path}. "
                "Run `python tools/setup_speech_model.py` to repair it."
            ) from exc
        return _MODEL


def transcribe_audio(audio_bytes: bytes, language: str, mime: str) -> str:
    """Transcribe Russian audio locally.

    The input is held in memory and is never written to disk. Supported audio
    is limited to 10 MiB and 30 seconds to keep server work bounded.
    """
    if not isinstance(audio_bytes, (bytes, bytearray, memoryview)):
        raise SpeechRecognitionError("Audio must be provided as bytes.")
    if not audio_bytes:
        raise SpeechRecognitionError("Audio is empty.")
    if len(audio_bytes) > MAX_AUDIO_BYTES:
        raise SpeechRecognitionError(f"Audio exceeds the {MAX_AUDIO_BYTES}-byte size limit.")

    language_code = _normalise_language(language)
    _normalise_mime(mime)
    audio = bytes(audio_bytes)
    _validate_audio(audio)
    model = _load_model()

    try:
        with _TRANSCRIPTION_LOCK:
            segments, _info = model.transcribe(
                io.BytesIO(audio),
                language=language_code,
                task="transcribe",
                beam_size=5,
                condition_on_previous_text=False,
                vad_filter=False,
                without_timestamps=True,
            )
            text = " ".join(segment.text.strip() for segment in segments if segment.text.strip())
    except Exception as exc:
        raise SpeechRecognitionError(
            "Speech could not be transcribed. Try a clearer recording in the selected language."
        ) from exc
    return text.strip()
