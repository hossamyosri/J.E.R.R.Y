"""Barge-in detection for Mark-L.

While the assistant is in the SPEAKING state a lightweight voice-activity
detector monitors the microphone on its own daemon thread.  When the user
starts talking, after a short debounce (continuous voice, default 300 ms),
the detector fires so playback can be stopped immediately and the state
machine can return to LISTENING.

Design notes
------------
* The VAD backend is WebRTC VAD (``webrtcvad``) when installed, with a
  cheap RMS-energy fallback so the feature degrades gracefully.
* The detector NEVER touches the state machine directly.  It only invokes
  the supplied callback; JarvisLive funnels that callback through the
  pipeline's main-thread-safe EventBus dispatch (drained on the asyncio
  loop), the same mechanism used for state-change observers.
* Debounce: barge-in only fires after ``debounce_ms`` of *continuous* voice
  activity, so short background noises and the tail of the TTS output
  bleeding into the mic do not cause false triggers.  After firing, the
  detector re-arms only after a silence gap, so one user utterance produces
  exactly one interrupt.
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
CHUNK_SIZE = 320            # 20 ms @ 16 kHz (WebRTC-compatible frame)
FRAME_SECONDS = CHUNK_SIZE / SAMPLE_RATE
DEFAULT_DEBOUNCE_MS = 300
DEFAULT_AGGRESSIVENESS = 3
DEFAULT_ENERGY_THRESHOLD = 0.02
REARM_SILENCE_MS = 1500     # silence needed before the detector can fire again


class _VAD:
    """VAD backend: WebRTC if available, otherwise RMS-energy fallback."""

    def __init__(self, aggressiveness: int, energy_threshold: float):
        self._energy_threshold = energy_threshold
        try:
            import webrtcvad
            self._webrtc = webrtcvad.Vad(aggressiveness)
        except Exception:
            self._webrtc = None
            logger.info("webrtcvad unavailable — barge-in uses RMS-energy VAD.")

    @property
    def is_webrtc(self) -> bool:
        return self._webrtc is not None

    def is_speech(self, int16_chunk: bytes) -> bool:
        if self._webrtc is not None:
            try:
                return self._webrtc.is_speech(int16_chunk, SAMPLE_RATE)
            except Exception:
                return False
        samples = np.frombuffer(int16_chunk, dtype=np.int16).astype(np.float32)
        rms = float(np.sqrt(np.mean(samples ** 2)) / 32768.0)
        return rms > self._energy_threshold


class BargeInDetector:
    """Monitors the microphone and fires ``callback()`` on barge-in.

    ``callback`` is invoked from the detector's own thread.  The caller is
    responsible for hopping onto the main-thread-safe EventBus dispatch.
    """

    def __init__(
        self,
        callback: Callable[[], None],
        sample_rate: int = SAMPLE_RATE,
        chunk_size: int = CHUNK_SIZE,
        debounce_ms: int = DEFAULT_DEBOUNCE_MS,
        aggressiveness: int = DEFAULT_AGGRESSIVENESS,
        energy_threshold: float = DEFAULT_ENERGY_THRESHOLD,
    ):
        self._callback = callback
        self._sample_rate = sample_rate
        self._chunk_size = chunk_size
        self._debounce_frames = max(1, round(debounce_ms / 1000.0 / FRAME_SECONDS))
        self._vad = _VAD(aggressiveness, energy_threshold)
        self._rearm_silent_frames = max(
            1, round(REARM_SILENCE_MS / 1000.0 / FRAME_SECONDS)
        )
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._stream: sd.InputStream | None = None
        self._lock = threading.Lock()
        self._enabled = False        # only enabled while SPEAKING
        self._reset()

    # ── lifecycle ─────────────────────────────────────────────────────────

    def start(self) -> None:
        if self._thread is not None:
            return
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="barge-in-vad", daemon=True,
        )
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        stream = self._stream
        if stream is not None:
            try:
                stream.abort()
            except Exception:
                pass
        thread = self._thread
        if thread is not None:
            thread.join(timeout=2.0)
            self._thread = None

    def set_enabled(self, enabled: bool) -> None:
        """Arm/disarm detection.  Enabled only while the assistant speaks."""
        with self._lock:
            self._enabled = bool(enabled)
            if enabled:
                self._reset()

    def _reset(self) -> None:
        self._voiced = 0
        self._silent = 0
        self._fired = False
        self._armed = True

    # ── debounce state machine (pure, testable) ────────────────────────────

    def _process_frame(self, speech: bool) -> bool:
        """Advance the debounce machine for one audio frame.

        Returns ``True`` on the frame where barge-in should fire.  The
        callback is *not* invoked here — the mic callback does that.
        """
        with self._lock:
            if speech:
                self._silent = 0
                if self._fired or not self._armed:
                    return False
                self._voiced += 1
                if self._voiced >= self._debounce_frames:
                    self._fired = True
                    self._armed = False
                    self._voiced = 0
                    return True
                return False
            self._voiced = 0
            if self._fired:
                self._silent += 1
                if self._silent >= self._rearm_silent_frames:
                    self._fired = False
                    self._silent = 0
                    self._armed = True
            return False

    # ── mic loop ───────────────────────────────────────────────────────────

    def _run(self) -> None:
        def _on_audio(indata, frames, time_info, status):
            if self._stop.is_set():
                return
            with self._lock:
                enabled = self._enabled
            if not enabled:
                return
            try:
                speech = self._vad.is_speech(indata.tobytes())
            except Exception:
                logger.exception("Barge-in VAD frame failed")
                return
            if self._process_frame(speech):
                logger.info("Barge-in detected — user started speaking.")
                try:
                    self._callback()
                except Exception:
                    logger.exception("Barge-in callback failed")

        try:
            with sd.InputStream(
                samplerate=self._sample_rate,
                channels=1,
                dtype="int16",
                blocksize=self._chunk_size,
                callback=_on_audio,
            ) as stream:
                self._stream = stream
                while not self._stop.wait(0.1):
                    pass
        except Exception as e:
            logger.error("Barge-in mic stream error: %s", e)
        finally:
            self._stream = None
