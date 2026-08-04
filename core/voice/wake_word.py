"""Local wake word detection via openWakeWord (fully offline, no API key).

``WakeWordListener`` runs a dedicated background thread that continuously
reads the microphone and only wakes the full STT pipeline when a wake
phrase is heard — Whisper/Vosk are never transcribing idle audio.

How the configured wake word(s) are resolved:

1. A custom ONNX model named ``{word}.onnx`` placed in ``models/wake_word/``
   or ``models/wakeword/`` is used verbatim.  This is how custom phrases such
   as *"mark"* are supported.
2. Otherwise the word must match a built-in openWakeWord model
   (``alexa``, ``hey_jarvis``, ``hey_mycroft``, ``hey_rhasspy``,
   ``timer``, ``weather``).
3. Otherwise it falls back to the built-in ``hey_jarvis`` model and logs a
   clear warning.

Multiple words are supported: ``wake_word: "hey jarvis, computer, mark"``
(or a YAML list) loads every resolvable model into one openWakeWord
instance and wakes when *any* of them scores above threshold.

Inference backend
-----------------
openWakeWord ships both ``.tflite`` and ``.onnx`` variants of every built-in
model and defaults to the tflite runtime.  ``tflite-runtime`` publishes no
wheel for Python 3.12 on Windows, so on that platform the ONNX variant is
requested explicitly (``inference_framework="onnx"``) — otherwise the model
load merely logs a "switching to onnxruntime" warning and then fails.  Custom
models are ONNX files and always use the onnx backend.

``openwakeword`` is an *optional* dependency.  If it is not installed (or the
microphone cannot be opened) the listener reports ``available is False`` and
``start()``/``stop()`` become harmless no-ops.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from pathlib import Path
from typing import Any, Callable

import numpy as np
import sounddevice as sd

logger = logging.getLogger(__name__)

SAMPLE_RATE = 16_000
FRAME_SIZE = 1280          # samples per predict (~80 ms @ 16 kHz)
FRAME_BYTES = FRAME_SIZE * 2

# openWakeWord built-in pretrained models.  These are the *model names* that
# openwakeword accepts (they map to files like hey_jarvis_v0.1.onnx) — the
# "timers"/"current_weather" spellings some docs use are NOT valid model names
# and would fall through to the fallback model.
PRETRAINED_MODELS = frozenset({
    "alexa",
    "hey_jarvis",
    "hey_mycroft",
    "hey_rhasspy",
    "timer",
    "weather",
})

# Aliases → canonical built-in model name.
_ALIASES = {
    "alexa": "alexa",
    "hey jarvis": "hey_jarvis",
    "jarvis": "hey_jarvis",
    "hey mycroft": "hey_mycroft",
    "hey rhasspy": "hey_rhasspy",
    "timer": "timer",
    "timers": "timer",
    "set a timer": "timer",
    "set a 10 minute timer": "timer",
    "weather": "weather",
    "current weather": "weather",
    "whats the weather": "weather",
    "what is the weather": "weather",
}

FALLBACK_MODEL = "hey_jarvis"


def _normalise(name: str) -> str:
    return " ".join((name or "").lower().replace("_", " ").replace("-", " ").split())


def resolve_wake_word_model(
    wake_word: str,
    custom_search_dirs: list[Path] | None = None,
) -> tuple[str, str | None, str | None]:
    """Resolve a single configured wake word to an openWakeWord model.

    Returns ``(model_name, custom_model_path_or_None, warning_or_None)``.

    Pure function — no engine or hardware required, so it is unit-testable
    without ``openwakeword`` installed.
    """
    key = _normalise(wake_word)
    if not key:
        return FALLBACK_MODEL, None, (
            f"Wake word is empty — using built-in {FALLBACK_MODEL!r}."
        )

    # 1) Custom ONNX model (e.g. a user-trained "mark" model).
    stem = key.replace(" ", "_")
    for d in custom_search_dirs or ():
        candidate = Path(d) / f"{stem}.onnx"
        if candidate.is_file():
            return stem, str(candidate), None

    # 2) Built-in pretrained model.
    if key in _ALIASES:
        return _ALIASES[key], None, None
    if stem in PRETRAINED_MODELS:
        return stem, None, None

    # 3) Fallback with a clear, actionable warning.
    valid = ", ".join(sorted(PRETRAINED_MODELS))
    warning = (
        f"Wake word {wake_word!r} is not a built-in openWakeWord model and no "
        f"custom model was found at models/wake_word/{stem}.onnx — falling "
        f"back to the built-in {FALLBACK_MODEL!r} (listen for 'hey jarvis'). "
        f"Valid built-in names: {valid}. "
        f"To use {wake_word!r}, train/place a custom model at "
        f"models/wake_word/{stem}.onnx, or set wake_word to one of the built-in "
        f"names in config.yaml."
    )
    return FALLBACK_MODEL, None, warning


def resolve_wake_word_models(
    wake_words: list[str],
    custom_search_dirs: list[Path] | None = None,
) -> tuple[list[str], list[str], list[str]]:
    """Resolve one or more wake words to openWakeWord model names + paths.

    Returns ``(builtin_names, custom_paths, warnings)``.  Each resolvable word
    contributes either a built-in model name or a custom ONNX path; unresolvable
    words produce a warning (and fall back to the built-in ``hey_jarvis``).
    """
    builtin: list[str] = []
    custom: list[str] = []
    warnings: list[str] = []
    for word in wake_words:
        name, path, warning = resolve_wake_word_model(word, custom_search_dirs)
        if path is not None:
            custom.append(path)
        elif name not in builtin:
            builtin.append(name)
        if warning:
            warnings.append(warning)
    if not builtin and not custom:
        builtin.append(FALLBACK_MODEL)
    return builtin, custom, warnings


def _tflite_available() -> bool:
    """True when the ``tflite_runtime`` package can be imported.

    openWakeWord defaults to ``inference_framework="tflite"``.  That package
    ships no wheel for Python 3.12 on Windows, so on that platform we must
    request the ONNX variant of the models instead (openwakeword ships both
    ``.tflite`` and ``.onnx`` files for every built-in model).
    """
    try:
        import tflite_runtime.interpreter  # noqa: PLC0415
        return True
    except Exception:
        return False


class WakeWordListener:
    """Continuous, low-CPU wake word listener running on its own thread.

    :param callback: called (on the listener thread) each time a wake word
        is detected.  Keep it fast — do heavy work in another thread.
    :param wake_word: configured phrase(s), e.g. ``"mark"``, ``"hey jarvis"``
        or ``["hey jarvis", "computer"]``.  Any match wakes the assistant.
    :param sensitivity: 0..1 — higher = more sensitive (lower threshold).
        0.5 maps to the openWakeWord default threshold of 0.5.
    """

    def __init__(
        self,
        callback: Callable[[], None],
        wake_word: str | list[str] = "hey_jarvis",
        sensitivity: float = 0.5,
        sample_rate: int = SAMPLE_RATE,
        device: str | int | None = None,
        cooldown: float = 2.0,
        energy_gate: bool = True,
        energy_gate_threshold: float = 0.01,
        custom_model_dirs: list[Path] | None = None,
    ):
        self.callback = callback
        self.requested_wake_word = wake_word
        self.sensitivity = sensitivity
        self.sample_rate = sample_rate
        self.device = device
        self.cooldown = cooldown
        self.energy_gate = energy_gate
        self.energy_gate_threshold = energy_gate_threshold

        self.available = False
        self.unavailable_reason = "not initialised"
        self._model: Any = None
        self._model_keys: list[str] = []
        self._thread: threading.Thread | None = None
        self._stop = threading.Event()
        self._chunks: queue.Queue[bytes] = queue.Queue(maxsize=16)
        self._buffer = bytearray()
        self._last_trigger = 0.0

        raw_words = wake_word if isinstance(wake_word, list) else [wake_word]
        words = [" ".join((w or "").lower().strip().split()) for w in raw_words]
        words = [w for w in words if w]
        if not words:
            words = [FALLBACK_MODEL]

        search_dirs = list(custom_model_dirs or []) + self._default_model_dirs()
        builtin_names, custom_paths, warnings = resolve_wake_word_models(
            words, search_dirs,
        )
        self.wake_words = list(words)
        for warning in warnings:
            logger.warning(warning)

        # Human-readable label for logs / UI, e.g. "hello, computer".
        self.wake_word = ", ".join(builtin_names + [
            Path(p).stem for p in custom_paths
        ]) or FALLBACK_MODEL

        self._init_engine(builtin_names, custom_paths)

    @staticmethod
    def _default_model_dirs() -> list[Path]:
        try:
            from core.config import BASE_DIR
        except Exception:
            BASE_DIR = Path(__file__).resolve().parent.parent.parent
        return [
            BASE_DIR / "models" / "wake_word",
            BASE_DIR / "models" / "wakeword",
        ]

    # ── Engine setup ────────────────────────────────────────────────────────

    def _init_engine(self, builtin_names: list[str], custom_paths: list[str]) -> None:
        try:
            from openwakeword.model import Model  # noqa: PLC0415
        except ImportError:
            self.available = False
            self.unavailable_reason = (
                "'openwakeword' not installed — run: pip install -r requirements-voice.txt"
            )
            logger.warning(self.unavailable_reason)
            return
        except Exception as e:  # pragma: no cover - defensive
            self.available = False
            self.unavailable_reason = f"openwakeword import failed: {e}"
            logger.warning(self.unavailable_reason)
            return

        # openWakeWord defaults to the tflite inference framework, but
        # tflite-runtime has no published wheel for Python 3.12 on Windows.
        # When it is missing we must explicitly request the ONNX variant —
        # otherwise Model() only logs a "switching to onnxruntime" warning and
        # then raises instead of completing the fallback.  Custom models are
        # ONNX files and always use the onnx backend.
        if custom_paths:
            framework = "onnx"
        else:
            framework = "onnx" if not _tflite_available() else "tflite"

        try:
            self._model = Model(
                wakeword_models=builtin_names,
                custom_model_paths=custom_paths,
                inference_framework=framework,
            )
            self._model_keys = (
                list(builtin_names) + [Path(p).stem for p in custom_paths]
            )
        except Exception as e:
            self.available = False
            self.unavailable_reason = f"openwakeword model load failed: {e}"
            logger.warning(self.unavailable_reason)
            return

        self.available = True
        self.unavailable_reason = ""
        logger.info("Wake word ready — listening for %r", self.wake_word)

    # ── Public API ──────────────────────────────────────────────────────────

    @property
    def threshold(self) -> float:
        """Sensitivity 0..1 → detection threshold 0.95..0.05 (inverted)."""
        s = max(0.0, min(1.0, float(self.sensitivity)))
        return max(0.05, min(0.95, 1.0 - s))

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def start(self) -> bool:
        """Start the listening thread.  No-op when the engine is unavailable."""
        if not self.available or self.is_running:
            return self.available
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._run, name="wake-word", daemon=True,
        )
        self._thread.start()
        return True

    def stop(self, join_timeout: float = 2.0) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=join_timeout)
            self._thread = None

    def set_sensitivity(self, value: float) -> None:
        self.sensitivity = float(value)

    def __enter__(self) -> "WakeWordListener":
        self.start()
        return self

    def __exit__(self, *exc) -> None:
        self.stop()

    # ── Listener thread ─────────────────────────────────────────────────────

    def _run(self) -> None:
        def _on_audio(indata, frames, time_info, status):
            if self._stop.is_set():
                return
            try:
                self._chunks.put_nowait(indata.tobytes())
            except queue.Full:
                pass  # drop audio instead of buffering up — worker sets the pace

        try:
            with sd.InputStream(
                samplerate=self.sample_rate,
                channels=1,
                dtype="int16",
                blocksize=FRAME_SIZE,
                device=self.device,
                callback=_on_audio,
            ):
                while not self._stop.is_set():
                    try:
                        chunk = self._chunks.get(timeout=0.1)
                    except queue.Empty:
                        continue
                    self._buffer.extend(chunk)
                    while len(self._buffer) >= FRAME_BYTES:
                        frame = bytes(self._buffer[:FRAME_BYTES])
                        del self._buffer[:FRAME_BYTES]
                        self._process_frame(frame)
        except Exception as e:
            logger.error("Wake word mic stream failed: %s", e)
            self.available = False
            self.unavailable_reason = f"mic stream error: {e}"
        finally:
            self._stop.set()

    def _process_frame(self, frame: bytes) -> None:
        if self.energy_gate and self._rms(frame) < self.energy_gate_threshold:
            return  # silence — skip the model entirely, saves CPU
        if time.monotonic() - self._last_trigger < self.cooldown:
            return
        try:
            prediction = self._model.predict(
                np.frombuffer(frame, dtype=np.int16)
            )
        except Exception as e:
            logger.debug("Wake word predict failed: %s", e)
            return

        prediction = dict(prediction or {})

        # Short-circuit to the strongest prediction when none of our configured
        # keys appear (defensive — should not happen once a model is loaded).
        keys = self._model_keys or list(prediction.keys())
        score = float(max((prediction.get(k) or 0.0) for k in keys))

        # Smooth with the model's rolling prediction buffer to suppress
        # one-frame false-positive spikes.
        buf = getattr(self._model, "prediction_buffer", None)
        if buf is not None:
            smoothed = [
                self._smoothed(key, prediction, buf) for key in keys
            ]
            score = max(smoothed)

        if score > self.threshold:
            self._last_trigger = time.monotonic()
            logger.info(
                "Wake word detected (%s score=%.2f)", self.wake_word, score,
            )
            try:
                self.callback()
            except Exception:
                logger.exception("Wake word callback failed")

    @staticmethod
    def _smoothed(key: str, prediction: dict, buf: Any) -> float:
        """Rolling-averaged score for one model key (0.0 if absent)."""
        recent = buf.get(key)
        if recent:
            return float(sum(recent) / len(recent))
        return float(prediction.get(key) or 0.0)

    @staticmethod
    def _rms(int16_bytes: bytes) -> float:
        samples = np.frombuffer(int16_bytes, dtype=np.int16)
        if samples.size == 0:
            return 0.0
        return float(
            np.sqrt(np.mean(samples.astype(np.float32) ** 2)) / 32768.0
        )
