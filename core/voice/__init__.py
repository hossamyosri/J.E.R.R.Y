"""Local voice pipeline: wake word detection + one-shot speech-to-text.

These modules are fully optional — the rest of Mark-L runs without them.
Install the dependencies with::

    pip install -r requirements-voice.txt

Wake word detection uses `openWakeWord` (offline, no API key).  When it is
missing the :class:`WakeWordListener` reports itself as unavailable and the
app falls back to push-to-talk only.
"""

from core.voice.wake_word import WakeWordListener
from core.voice.stt_listener import STTListener

__all__ = ["WakeWordListener", "STTListener"]
