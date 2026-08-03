"""One-shot local speech-to-text capture.

``STTListener`` captures a *single* utterance from the microphone after a
wake word (or push-to-talk) event, then transcribes it with the configured
local engine (Whisper or Vosk — see ``core.stt``).  ``listen()`` blocks the
calling thread until the utterance ends (or ``max_duration`` is reached), so
the full STT model only runs *after* a wake word triggers — never
continuously on idle audio.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Callable

import numpy as np
import sounddevice as sd

logger = logging.getLogger(__name__)

SAMPLE_RATE = 16_000
DEFAULT_SILENCE_TIMEOUT = 1.4   # seconds of quiet that ends an utterance
DEFAULT_MAX_DURATION = 15.0     # hard cap on a single utterance
DEFAULT_VAD_THRESHOLD = 0.02    # RMS above this (normalised) counts as speech
PRE_ROLL_SECONDS = 0.35         # keep this much audio before speech onset


def rms_normalised(int16_bytes: bytes) -> float:
    """Root-mean-square of int16 PCM audio normalised to 0..1."""
    if not int16_bytes:
        return 0.0
    samples = np.frombuffer(int16_bytes, dtype=np.int16).astype(np.float32)
    return float(np.sqrt(np.mean(samples ** 2)) / 32768.0)


class STTListener:
    """Capture + transcribe one utterance with a local STT engine.

    ``engine`` is an instance from :mod:`core.stt`:

    * ``WhisperSTT`` — exposes ``transcribe(float32_mono_16k) -> str``.
    * ``VoskSTT``    — exposes ``process_chunk(int16_bytes) -> (text, final)``.

    Both interfaces are detected automatically.
    """

    def __init__(
        self,
        engine,
        sample_rate: int = SAMPLE_RATE,
        device: str | int | None = None,
        silence_timeout: float = DEFAULT_SILENCE_TIMEOUT,
        max_duration: float = DEFAULT_MAX_DURATION,
        vad_threshold: float = DEFAULT_VAD_THRESHOLD,
    ):
        self._engine = engine
        self._sample_rate = sample_rate
        self._device = device
        self._silence_timeout = silence_timeout
        self._max_duration = max_duration
        self._vad_threshold = vad_threshold
        self._cancel = threading.Event()

    def cancel(self) -> None:
        self._cancel.set()

    def listen(
        self,
        on_result: Callable[[str], None],
        on_error: Callable[[str], None] | None = None,
        blocksize: int = 1024,
    ) -> bool:
        """Block until one utterance is captured and transcribed.

        Calls ``on_result(text)`` with the transcript (possibly empty) or
        ``on_error(message)`` on failure.  Returns True if a transcript was
        produced.
        """
        self._cancel.clear()
        audio = self._capture(blocksize=blocksize)
        if audio is None:
            if on_error:
                on_error("No speech captured.")
            return False
        try:
            text = self._transcribe(audio)
        except Exception as e:
            logger.exception("Local transcription failed")
            if on_error:
                on_error(f"STT failed: {e}")
            return False
        try:
            on_result(text)
        except Exception:
            logger.exception("STT result callback failed")
        return True

    # ── capture ─────────────────────────────────────────────────────────────

    def _capture(self, blocksize: int = 1024) -> bytes | None:
        chunks: list[bytes] = []
        pre_roll: list[bytes] = []
        pre_roll_limit = max(1, int(PRE_ROLL_SECONDS * self._sample_rate / blocksize))
        speech_started = False
        last_speech = 0.0
        start = time.monotonic()

        def _on_audio(indata, frames, time_info, status):
            if self._cancel.is_set():
                return
            chunks.append(indata.tobytes())

        with sd.InputStream(
            samplerate=self._sample_rate,
            channels=1,
            dtype="int16",
            blocksize=blocksize,
            device=self._device,
            callback=_on_audio,
        ):
            while True:
                if self._cancel.is_set():
                    return None
                now = time.monotonic()
                if now - start > self._max_duration:
                    break
                if not chunks:
                    time.sleep(0.02)
                    continue

                block = chunks.pop(0)
                if not speech_started:
                    pre_roll.append(block)
                    if len(pre_roll) > pre_roll_limit:
                        pre_roll.pop(0)
                    if rms_normalised(block) > self._vad_threshold:
                        speech_started = True
                        last_speech = now
                    continue

                if rms_normalised(block) > self._vad_threshold:
                    last_speech = now
                elif now - last_speech > self._silence_timeout:
                    break

        if not speech_started:
            return None
        return b"".join(pre_roll + chunks)

    # ── transcribe ──────────────────────────────────────────────────────────

    def _transcribe(self, audio: bytes) -> str:
        engine = self._engine
        if hasattr(engine, "process_chunk"):
            # Vosk-style streaming recogniser.
            texts: list[str] = []
            chunk_size = 4000
            for i in range(0, len(audio), chunk_size):
                piece = audio[i : i + chunk_size]
                if not piece:
                    continue
                text, _final = engine.process_chunk(piece)
                if text:
                    texts.append(text)
            return " ".join(texts).strip()

        # Whisper-style batch transcriber (expects float32 mono 16 kHz).
        samples = np.frombuffer(audio, dtype=np.int16).astype(np.float32) / 32768.0
        return (engine.transcribe(samples) or "").strip()
