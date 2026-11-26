import importlib.util
import io
import wave

import pytest

from mechanic import speech


def _wav_bytes() -> bytes:
    """Return a short, valid mono WAV container for decoder unit tests."""
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16_000)
        wav.writeframes(b"\0\0" * 1600)
    return output.getvalue()


class _FakeModel:
    def __init__(self, text: str = " Здравствуйте. "):
        self.text = text
        self.calls = []

    def transcribe(self, audio, **kwargs):
        self.calls.append((audio, kwargs))
        return iter([type("Segment", (), {"text": self.text})()]), object()


@pytest.mark.parametrize("language", ["ru"])
def test_transcribe_audio_uses_requested_language_and_returns_clean_text(monkeypatch, language):
    if importlib.util.find_spec("av") is None:
        pytest.skip("optional PyAV speech dependency is not installed")
    model = _FakeModel()
    monkeypatch.setattr(speech, "_load_model", lambda: model)

    result = speech.transcribe_audio(_wav_bytes(), language, "audio/wav")

    assert result == "Здравствуйте."
    assert model.calls[0][1]["language"] == language


@pytest.mark.parametrize("language", ["uz", "hi", "en", "", None])
def test_transcribe_audio_rejects_unsupported_language(language):
    with pytest.raises(speech.SpeechRecognitionError, match="language"):
        speech.transcribe_audio(_wav_bytes(), language, "audio/wav")


def test_transcribe_audio_accepts_media_recorder_mime_with_codecs(monkeypatch):
    if importlib.util.find_spec("av") is None:
        pytest.skip("optional PyAV speech dependency is not installed")
    model = _FakeModel(" привет ")
    monkeypatch.setattr(speech, "_load_model", lambda: model)

    assert speech.transcribe_audio(_wav_bytes(), "ru", "audio/wav; codecs=pcm") == "привет"


def test_transcribe_audio_rejects_unsupported_mime_before_loading_model(monkeypatch):
    monkeypatch.setattr(speech, "_load_model", lambda: pytest.fail("model should stay unloaded"))

    with pytest.raises(speech.SpeechRecognitionError, match="audio type"):
        speech.transcribe_audio(_wav_bytes(), "ru", "application/octet-stream")


def test_transcribe_audio_rejects_empty_and_oversized_audio_before_loading_model(monkeypatch):
    monkeypatch.setattr(speech, "_load_model", lambda: pytest.fail("model should stay unloaded"))

    with pytest.raises(speech.SpeechRecognitionError, match="empty"):
        speech.transcribe_audio(b"", "ru", "audio/wav")
    with pytest.raises(speech.SpeechRecognitionError, match="size limit"):
        speech.transcribe_audio(b"x" * (speech.MAX_AUDIO_BYTES + 1), "ru", "audio/wav")


def test_transcribe_audio_rejects_corrupt_container_before_loading_model(monkeypatch):
    if importlib.util.find_spec("av") is None:
        pytest.skip("optional PyAV speech dependency is not installed")
    monkeypatch.setattr(speech, "_load_model", lambda: pytest.fail("model should stay unloaded"))

    with pytest.raises(speech.SpeechRecognitionError, match="decode"):
        speech.transcribe_audio(b"not audio", "ru", "audio/wav")


def test_transcribe_audio_enforces_duration_when_webm_metadata_is_missing(monkeypatch):
    av = pytest.importorskip("av", reason="optional PyAV speech dependency is not installed")

    class Stream:
        index = 0
        duration = None
        time_base = None

    class Frame:
        samples = 16_000
        sample_rate = 16_000

    class Container:
        duration = None
        streams = type("Streams", (), {"audio": [Stream()]})()

        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def decode(self, audio):
            assert audio == 0
            yield from (Frame() for _ in range(speech.MAX_AUDIO_SECONDS + 1))

    monkeypatch.setattr(av, "open", lambda _audio: Container())
    monkeypatch.setattr(speech, "_load_model", lambda: pytest.fail("model should stay unloaded"))

    with pytest.raises(speech.SpeechRecognitionError, match="30-second limit"):
        speech.transcribe_audio(b"webm bytes", "ru", "audio/webm")


def test_transcribe_audio_returns_empty_string_when_model_finds_no_speech(monkeypatch):
    if importlib.util.find_spec("av") is None:
        pytest.skip("optional PyAV speech dependency is not installed")
    model = _FakeModel("")
    monkeypatch.setattr(speech, "_load_model", lambda: model)

    assert speech.transcribe_audio(_wav_bytes(), "ru", "audio/wav") == ""


def test_speech_limits_and_languages_are_explicit():
    assert speech.MAX_AUDIO_BYTES > 0
    assert speech.MAX_AUDIO_SECONDS == 30
    assert {"ru"} == speech.SUPPORTED_LANGUAGES
    assert "audio/webm" in speech.ALLOWED_MIME_TYPES


def test_missing_model_has_actionable_setup_error(monkeypatch):
    monkeypatch.setattr(speech, "_model_candidates", lambda: [])

    with pytest.raises(speech.SpeechRecognitionError, match="setup_speech_model.py"):
        speech._resolve_model_path()
