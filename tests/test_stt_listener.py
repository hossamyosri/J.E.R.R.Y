"""Tests for core.voice.stt_listener — one-shot local STT capture glue."""

import numpy as np
import pytest

from core.voice.stt_listener import STTListener, rms_normalised


class TestRmsNormalised:
    def test_empty(self):
        assert rms_normalised(b"") == 0.0

    def test_silence(self):
        assert rms_normalised(b"\x00" * 1000) == pytest.approx(0.0)

    def test_full_scale(self):
        data = (b"\xff\x7f" + b"\x00\x80") * 500
        assert rms_normalised(data) == pytest.approx(1.0, abs=0.01)


class _WhisperLike:
    """Mirrors core.stt.WhisperSTT.transcribe(float32 16k mono)."""

    def __init__(self, transcript="hello there"):
        self.transcript = transcript
        self.calls = []

    def transcribe(self, samples: np.ndarray) -> str:
        self.calls.append(samples)
        assert samples.dtype == np.float32
        return self.transcript


class _VoskLike:
    """Mirrors core.stt.VoskSTT.process_chunk(bytes) -> (text, final)."""

    def __init__(self, transcript="hello there"):
        self.transcript = transcript
        self.calls = 0

    def process_chunk(self, audio_bytes: bytes):
        self.calls += 1
        if self.calls % 5 == 0:  # a real recognizer only finalises periodically
            return self.transcript, True
        return "", False


class TestSTTListenerTranscribe:
    def test_whisper_style_engine(self, monkeypatch):
        engine = _WhisperLike("wake me at seven")
        listener = STTListener(engine=engine)
        audio = (b"\xff\x7f" + b"\x00\x80") * 8000  # ~1 s of audio
        monkeypatch.setattr(listener, "_capture", lambda blocksize=1024: audio)

        results = []
        ok = listener.listen(on_result=results.append)

        assert ok is True
        assert results == ["wake me at seven"]
        assert engine.calls and engine.calls[0].dtype == np.float32

    def test_vosk_style_engine(self, monkeypatch):
        engine = _VoskLike("good morning")
        listener = STTListener(engine=engine)
        audio = (b"\xff\x7f" + b"\x00\x80") * 8000
        monkeypatch.setattr(listener, "_capture", lambda blocksize=1024: audio)

        results = []
        ok = listener.listen(on_result=results.append)

        assert ok is True
        assert results == ["good morning"]
        assert engine.calls > 1

    def test_empty_transcript_still_calls_back(self, monkeypatch):
        engine = _WhisperLike("")
        listener = STTListener(engine=engine)
        audio = (b"\xff\x7f" + b"\x00\x80") * 8000
        monkeypatch.setattr(listener, "_capture", lambda blocksize=1024: audio)

        results = []
        ok = listener.listen(on_result=results.append)

        assert ok is True
        assert results == [""]

    def test_no_speech_calls_error(self, monkeypatch):
        engine = _WhisperLike("hello")
        listener = STTListener(engine=engine)
        monkeypatch.setattr(listener, "_capture", lambda blocksize=1024: None)

        errors = []
        ok = listener.listen(on_result=lambda _: None, on_error=errors.append)

        assert ok is False
        assert errors == ["No speech captured."]

    def test_transcription_failure_calls_error(self, monkeypatch):
        class _Broken:
            def transcribe(self, samples):
                raise RuntimeError("boom")

        listener = STTListener(engine=_Broken())
        audio = (b"\xff\x7f" + b"\x00\x80") * 8000
        monkeypatch.setattr(listener, "_capture", lambda blocksize=1024: audio)

        errors = []
        ok = listener.listen(on_result=lambda _: None, on_error=errors.append)

        assert ok is False
        assert errors and "boom" in errors[0]

    def test_cancel_returns_none(self, monkeypatch):
        listener = STTListener(engine=_WhisperLike("hi"))
        monkeypatch.setattr(
            listener,
            "_capture",
            lambda blocksize=1024: None,
        )
        listener.cancel()
        errors = []
        ok = listener.listen(on_result=lambda _: None, on_error=errors.append)
        assert ok is False
