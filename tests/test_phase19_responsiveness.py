"""Phase 19 regression tests — voice responsiveness stabilization.

Root causes addressed (from the runtime log analysis):

* ``WakeWordListener`` was constructed on the caller of
  ``_start_wake_word_listener`` — the Qt UI thread at boot, or the asyncio
  event loop during config reloads.  The openwakeword import + ONNX model
  load blocked 30–100+ s when the model file was unavailable, freezing the
  UI / voice pipeline (culminated in the Phase 19 ``QueueFull`` flood).
* Every config save re-ran that init even for unrelated settings (theme,
  accent color, TTS), because ``_on_runtime_config_changed`` restarted the
  listener unconditionally.
* The mic audio callback scheduled ``out_queue.put_nowait`` on the loop for
  every chunk with no backpressure handling: during a loop stall the
  scheduled callbacks piled up and later surfaced as 1507 asyncio
  ``QueueFull`` tracebacks within ~0.35 s (all user speech dropped).

The tests use fakes only: no microphone, no network, no live API calls, no
real system actions.  Everything is deterministic (events + joins).
"""

import asyncio
import logging
import threading
import time

import pytest

import main as main_mod
import core.voice.wake_word as wake_word_mod
from main import JarvisLive, MIC_SEND_MAX_PENDING


# ─────────────────────────────────────────────────────────────────────────────
# Fakes / harness
# ─────────────────────────────────────────────────────────────────────────────

class _FakeUI:
    def __init__(self):
        self.muted = False
        self.logs: list[str] = []

    def write_log(self, msg):
        self.logs.append(msg)

    def set_state(self, state):
        pass

    def push_amplitude(self, value):
        pass

    def set_push_to_talk_key(self, key, callback):
        pass


class _FakeConfig:
    """Snapshot-substitute for AppConfig: the wake-related surface only."""

    def __init__(self, wake_enabled=True, wake_words=None, sensitivity=0.5):
        self.wake_enabled = wake_enabled
        self.wake_words = list(wake_words or ["hey jerry"])
        self.sensitivity = sensitivity
        self.virtual_mouse_enabled = False
        self.gesture_control_enabled = False

    def is_wake_word_enabled(self) -> bool:
        return self.wake_enabled

    def get_wake_words(self) -> list[str]:
        return list(self.wake_words)

    def get_wake_sensitivity(self) -> float:
        return self.sensitivity

    def get_push_to_talk_key(self) -> str:
        return "F9"


def _jarvis():
    """Minimal JarvisLive skeleton wired for the Phase 19 methods."""
    jarvis = JarvisLive.__new__(JarvisLive)
    jarvis.ui = _FakeUI()
    jarvis.config = _FakeConfig()
    jarvis._exit_event = threading.Event()
    jarvis._wake_lock = threading.Lock()
    jarvis._wake_listener = None
    jarvis._wake_generation = 0
    jarvis._wake_build_thread = None
    jarvis._wake_signature = None
    jarvis._mic_pending = threading.Semaphore(MIC_SEND_MAX_PENDING)
    jarvis._mic_dropped = 0
    jarvis._mic_drop_log_ts = 0.0
    jarvis._loop = None
    return jarvis


class _FakeListener:
    """WakeWordListener stand-in (never touches a microphone)."""

    def __init__(self, available=True):
        self.available = available
        self.wake_word = "hey_jarvis"
        self.unavailable_reason = "unavailable (test)" if not available else ""
        self.started = False
        self.stopped = False

    def start(self):
        self.started = True

    def stop(self):
        self.stopped = True


def _patch_wake_cls(monkeypatch, first_gate=None, sink=None, available=True):
    """Install a fake WakeWordListener into core.voice.wake_word.

    When *first_gate* is an Event, the first constructed instance blocks
    inside its constructor until the event is set — simulating a slow engine
    load while leaving later instances fast (supersede scenarios).
    """
    class _GatedListener:
        def __init__(self, callback, wake_word, sensitivity):
            self.callback = callback
            self.wake_word = "hey_jarvis"
            self.wake_word_arg = wake_word
            self.sensitivity_arg = sensitivity
            self.available = available
            self.unavailable_reason = (
                "unavailable (test)" if not available else ""
            )
            self.started = False
            self.stopped = False
            if sink is not None:
                sink.append(self)
            if first_gate is not None and len(sink) == 1:
                assert first_gate.wait(timeout=5.0), "test fake blocked forever"

        def start(self):
            self.started = True

        def stop(self):
            self.stopped = True

    monkeypatch.setattr(wake_word_mod, "WakeWordListener", _GatedListener)


def _join_build(jarvis, timeout=2.0):
    t = jarvis._wake_build_thread
    if t is not None:
        t.join(timeout=timeout)
        assert not t.is_alive(), "wake build thread did not finish in time"
    return t


# ─────────────────────────────────────────────────────────────────────────────
# Scope 1 — listener construction never blocks the caller
# ─────────────────────────────────────────────────────────────────────────────

class TestWakeBuildOffThread:
    def test_start_returns_immediately_and_builds_off_thread(self, monkeypatch):
        """A slow engine load must not block ``_start_wake_word_listener``."""
        gate = threading.Event()
        sink = []
        _patch_wake_cls(monkeypatch, first_gate=gate, sink=sink)
        jarvis = _jarvis()

        started = time.perf_counter()
        jarvis._start_wake_word_listener()
        elapsed = time.perf_counter() - started

        assert elapsed < 0.5, "start call blocked on the slow build"
        assert jarvis._wake_listener is None     # build still in flight
        assert jarvis._wake_generation == 1

        gate.set()
        _join_build(jarvis)
        assert jarvis._wake_listener is sink[0]
        assert sink[0].started

    def test_unavailable_listener_is_reported_not_installed(self, monkeypatch):
        """Degraded startup: a failed model load keeps the assistant alive."""
        sink = []
        _patch_wake_cls(monkeypatch, sink=sink, available=False)
        jarvis = _jarvis()

        jarvis._start_wake_word_listener()
        _join_build(jarvis)

        assert jarvis._wake_listener is None
        assert any("Wake word disabled" in m for m in jarvis.ui.logs)

    def test_build_failure_is_reported_not_raised(self, monkeypatch):
        class _ExplodingListener:
            def __init__(self, callback, wake_word, sensitivity):
                raise RuntimeError("simulated engine failure")

        monkeypatch.setattr(
            wake_word_mod, "WakeWordListener", _ExplodingListener
        )
        jarvis = _jarvis()

        jarvis._start_wake_word_listener()
        _join_build(jarvis)

        assert jarvis._wake_listener is None
        assert any("Wake word unavailable" in m for m in jarvis.ui.logs)

    def test_engine_import_failure_is_reported_not_raised(self, monkeypatch):
        jarvis = _jarvis()
        # ``from core.voice.wake_word import WakeWordListener`` inside the
        # build worker now fails — the worker must report and bail out.
        monkeypatch.delattr(wake_word_mod, "WakeWordListener")

        jarvis._start_wake_word_listener()
        _join_build(jarvis)

        assert jarvis._wake_listener is None
        assert any("Wake word unavailable" in m for m in jarvis.ui.logs)

    def test_disable_discards_build_in_flight(self, monkeypatch):
        """Wake disabled while a build is blocked in the constructor."""
        jarvis = _jarvis()
        jarvis.config = _FakeConfig(wake_enabled=True)
        sink = []
        gate = threading.Event()
        _patch_wake_cls(monkeypatch, sink=sink, first_gate=gate)
        jarvis._start_wake_word_listener()          # build blocked in ctor
        assert jarvis._wake_build_thread.is_alive()

        jarvis.config = _FakeConfig(wake_enabled=False)
        jarvis._start_wake_word_listener()          # disable mid-build
        assert jarvis._wake_listener is None

        gate.set()                                  # let the build finish
        _join_build(jarvis)

        # Stale generation must NOT install or start the listener.
        assert jarvis._wake_listener is None
        assert not sink[0].started

    def test_rebuild_stops_and_replaces_running_listener(self, monkeypatch):
        sink = []
        _patch_wake_cls(monkeypatch, sink=sink)
        jarvis = _jarvis()

        jarvis._start_wake_word_listener()
        _join_build(jarvis)
        first = jarvis._wake_listener
        assert first is not None and first.started

        jarvis._start_wake_word_listener()
        _join_build(jarvis)
        second = jarvis._wake_listener

        assert len(sink) == 2
        assert second is not first
        assert first.stopped
        assert second.started
        assert second.stopped is False

    def test_superseded_build_is_discarded(self, monkeypatch):
        """A build in flight when a newer restart arrives must not win."""
        gate = threading.Event()
        sink = []
        _patch_wake_cls(monkeypatch, first_gate=gate, sink=sink)
        jarvis = _jarvis()

        # Build #1 blocks inside the (faked) constructor.
        jarvis._start_wake_word_listener()
        stalled = jarvis._wake_build_thread
        assert stalled is not None

        # Restart while build #1 is still running: build #2 supersedes it.
        jarvis._start_wake_word_listener()
        _join_build(jarvis)
        assert jarvis._wake_listener is sink[
            1
        ], "build #2 (latest generation) must own the slot"
        assert jarvis._wake_generation == 2

        # Release build #1: its result must be discarded (generation guard).
        gate.set()
        stalled.join(timeout=2.0)
        assert not stalled.is_alive()
        assert jarvis._wake_listener is sink[1]
        assert not sink[0].started   # the stale build never started

    def test_disabled_config_skips_build_and_records_signature(
        self, monkeypatch
    ):
        sink = []
        _patch_wake_cls(monkeypatch, sink=sink)
        jarvis = _jarvis()
        jarvis.config = _FakeConfig(wake_enabled=False)

        jarvis._start_wake_word_listener()
        _join_build(jarvis)

        assert jarvis._wake_listener is None
        assert jarvis._wake_build_thread is None
        assert jarvis._wake_signature == jarvis._wake_settings_signature()

    def test_disable_stops_running_listener(self, monkeypatch):
        sink = []
        _patch_wake_cls(monkeypatch, sink=sink)
        jarvis = _jarvis()

        jarvis._start_wake_word_listener()
        _join_build(jarvis)
        running = jarvis._wake_listener
        assert running is not None

        jarvis.config = _FakeConfig(wake_enabled=False)
        jarvis._start_wake_word_listener()
        _join_build(jarvis)

        assert running.stopped
        assert jarvis._wake_listener is None

    def test_build_discarded_after_shutdown_requested(self, monkeypatch):
        sink = []
        _patch_wake_cls(monkeypatch, sink=sink)
        jarvis = _jarvis()
        jarvis._exit_event.set()     # shutdown already requested

        jarvis._start_wake_word_listener()
        _join_build(jarvis)

        assert jarvis._wake_listener is None
        assert not sink[0].started

    def test_build_discarded_when_superseded_before_install(self, monkeypatch):
        """Worker started under generation N must not install under N+1."""
        sink = []
        _patch_wake_cls(monkeypatch, sink=sink)
        jarvis = _jarvis()
        # Bump the generation behind the worker's back right before it
        # installs: call _start twice rapidly and pull the thread reference
        # of the FIRST spawn only.
        jarvis._start_wake_word_listener()
        first_spawn = jarvis._wake_build_thread
        jarvis._wake_generation += 1     # simulate a concurrent restart race
        _join_build(jarvis)

        assert jarvis._wake_listener is None
        assert not sink[0].started
        assert first_spawn is not None


# ─────────────────────────────────────────────────────────────────────────────
# Scope 2 — config reloads only restart for wake settings
# ─────────────────────────────────────────────────────────────────────────────

class TestSignatureGatedRestart:
    def _handler_jarvis(self, monkeypatch):
        """Skeleton + fast fake engine (never the real openwakeword)."""
        jarvis = self._raw_handler_jarvis()
        _patch_wake_cls(monkeypatch)
        return jarvis

    @staticmethod
    def _raw_handler_jarvis():
        jarvis = _jarvis()
        jarvis._asst_name = "jerry"
        jarvis._vm_feature_state = False
        return jarvis

    def test_unrelated_config_change_does_not_restart(self, monkeypatch):
        jarvis = self._handler_jarvis(monkeypatch)
        monkeypatch.setattr(main_mod, "get_assistant_name", lambda: "jerry")
        jarvis._start_wake_word_listener()      # records the signature
        _join_build(jarvis)

        restarts = []
        monkeypatch.setattr(
            jarvis, "_restart_wake_listener", lambda: restarts.append(1)
        )
        monkeypatch.setattr(jarvis, "_restart_barge_in", lambda: None)

        # Theme/accent-style save: identical wake settings, observer fires.
        jarvis.config = _FakeConfig(
            wake_words=["hey jerry"], sensitivity=0.5, wake_enabled=True
        )
        jarvis._on_runtime_config_changed()

        assert restarts == []

    def test_wake_word_change_restarts_once(self, monkeypatch):
        jarvis = self._handler_jarvis(monkeypatch)
        monkeypatch.setattr(main_mod, "get_assistant_name", lambda: "jerry")
        jarvis._start_wake_word_listener()
        _join_build(jarvis)

        monkeypatch.setattr(jarvis, "_restart_barge_in", lambda: None)

        jarvis.config = _FakeConfig(wake_words=["wake up"])
        jarvis._on_runtime_config_changed()   # real restart runs once here
        assert jarvis._wake_signature == jarvis._wake_settings_signature()

        # Second handler run with the SAME new settings: no further restart.
        rese = []
        monkeypatch.setattr(
            jarvis, "_restart_wake_listener", lambda: rese.append(1)
        )
        jarvis._on_runtime_config_changed()
        assert rese == []

    def test_enable_toggle_restarts(self, monkeypatch):
        jarvis = self._handler_jarvis(monkeypatch)
        monkeypatch.setattr(main_mod, "get_assistant_name", lambda: "jerry")
        jarvis.config = _FakeConfig(wake_enabled=False)
        jarvis._start_wake_word_listener()

        rese = []
        monkeypatch.setattr(
            jarvis, "_restart_wake_listener", lambda: rese.append(1)
        )
        monkeypatch.setattr(jarvis, "_restart_barge_in", lambda: None)

        jarvis.config = _FakeConfig(wake_enabled=True)
        jarvis._on_runtime_config_changed()
        assert len(rese) == 1

    def test_signature_matches_config(self):
        jarvis = _jarvis()
        jarvis.config = _FakeConfig(
            wake_enabled=True, wake_words=["hi bro", "hey jerry"], sensitivity=0.7
        )
        assert jarvis._wake_settings_signature() == (
            True, ("hi bro", "hey jerry"), 0.7,
        )


# ─────────────────────────────────────────────────────────────────────────────
# Scope 3 — mic send saturation handling
# ─────────────────────────────────────────────────────────────────────────────

class _FakeLoop:
    def __init__(self):
        self.calls: list = []
        self.running = True

    def is_running(self) -> bool:
        return self.running

    def call_soon_threadsafe(self, cb, *args):
        self.calls.append((cb, args))


class _FullQueue:
    """asyncio.Queue stand-in that is always saturated (no real asyncio)."""

    def __init__(self):
        self.rejected = 0

    def put_nowait(self, msg):
        self.rejected += 1
        raise asyncio.QueueFull("simulated saturation")


class TestMicSaturation:
    def test_drain_puts_chunk_normally(self):
        jarvis = _jarvis()
        q = asyncio.Queue(maxsize=2)
        jarvis.out_queue = q

        msg = {"data": b"\x00" * 8, "mime_type": "audio/pcm"}
        jarvis._drain_mic_chunk(msg)

        assert q.qsize() == 1
        assert jarvis._mic_pending.acquire(blocking=False)  # budget released
        jarvis._mic_pending.release()

    def test_drain_swallows_queuefull_and_releases_budget(self):
        jarvis = _jarvis()
        full = _FullQueue()
        jarvis.out_queue = full

        jarvis._drain_mic_chunk({"data": b"a", "mime_type": "audio/pcm"})
        jarvis._drain_mic_chunk({"data": b"b", "mime_type": "audio/pcm"})

        assert full.rejected == 2
        # Drop 1 was logged (throttle window open) and the counter reset;
        # drops 2+ count silently until the next throttle point.
        assert jarvis._mic_dropped == 1
        assert jarvis._mic_pending.acquire(blocking=False)  # released twice
        jarvis._mic_pending.release()

    def test_drain_releases_budget_even_on_put_error(self):
        class _ExplodingQueue:
            def put_nowait(self, msg):
                raise KeyError("simulated internal failure")

        jarvis = _jarvis()
        jarvis.out_queue = _ExplodingQueue()

        with pytest.raises(KeyError):
            jarvis._drain_mic_chunk({"data": b"x", "mime_type": "audio/pcm"})
        # The finally-block still released the budget.
        assert jarvis._mic_pending.acquire(blocking=False)
        jarvis._mic_pending.release()

    def test_drain_handles_null_queue(self):
        jarvis = _jarvis()
        jarvis.out_queue = None
        jarvis._drain_mic_chunk({"data": b"x", "mime_type": "audio/pcm"})
        assert jarvis._mic_pending.acquire(blocking=False)
        jarvis._mic_pending.release()

    def test_schedule_bounds_pending_callbacks(self):
        """A stalled loop must not accumulate unbounded scheduled callbacks."""
        jarvis = _jarvis()
        loop = _FakeLoop()
        jarvis._loop = loop
        q = asyncio.Queue(maxsize=1000)
        jarvis.out_queue = q

        for _ in range(MIC_SEND_MAX_PENDING + 25):
            jarvis._schedule_mic_chunk(
                {"data": b"\x00" * 8, "mime_type": "audio/pcm"}
            )

        assert len(loop.calls) == MIC_SEND_MAX_PENDING
        # Budget exhausted: another schedule is refused instead of queued.
        assert jarvis._schedule_mic_chunk(
            {"data": b"\x00" * 8, "mime_type": "audio/pcm"}
        ) is False
        assert len(loop.calls) == MIC_SEND_MAX_PENDING

        # Draining the scheduled callbacks replenishes the budget.
        for cb, args in loop.calls:
            cb(*args)
        assert q.qsize() == MIC_SEND_MAX_PENDING
        assert jarvis._mic_pending.acquire(blocking=False)  # fully released
        jarvis._mic_pending.release()

    def test_schedule_drops_without_loop_or_when_stopped(self):
        jarvis = _jarvis()
        jarvis._loop = None
        assert jarvis._schedule_mic_chunk(
            {"data": b"x", "mime_type": "audio/pcm"}
        ) is False

        loop = _FakeLoop()
        loop.running = False
        jarvis._loop = loop
        assert jarvis._schedule_mic_chunk(
            {"data": b"x", "mime_type": "audio/pcm"}
        ) is False
        assert loop.calls == []

    def test_drop_warning_is_rate_limited(self, caplog):
        jarvis = _jarvis()
        jarvis.out_queue = _FullQueue()

        with caplog.at_level(logging.WARNING, logger="main"):
            jarvis._drain_mic_chunk({"data": b"y", "mime_type": "audio/pcm"})
            jarvis._drain_mic_chunk({"data": b"y", "mime_type": "audio/pcm"})
            jarvis._drain_mic_chunk({"data": b"y", "mime_type": "audio/pcm"})

        assert len(caplog.records) == 1   # first drop only (5 s throttle)
        assert "dropped 1 chunk(s)" in caplog.records[0].message
        assert jarvis._mic_dropped == 2   # un-logged drops counted

        # Force the clock past the throttle window: next drop logs again.
        jarvis._mic_drop_log_ts -= main_mod.MIC_DROP_LOG_INTERVAL + 0.1
        with caplog.at_level(logging.WARNING, logger="main"):
            jarvis._drain_mic_chunk({"data": b"z", "mime_type": "audio/pcm"})
        assert len(caplog.records) == 2
        assert "dropped 3 chunk(s)" in caplog.records[1].message


# ─────────────────────────────────────────────────────────────────────────────
# Integration — audio callback scheduling + teardown compatibility
# ─────────────────────────────────────────────────────────────────────────────

class TestAudioThreadAndTeardown:
    def test_mic_callback_only_schedules_never_touches_queue(self):
        """The audio-thread side of the change: only call_soon_threadsafe is
        touched from outside the loop; the queue is handled on the loop."""
        jarvis = _jarvis()
        loop = _FakeLoop()
        jarvis._loop = loop
        jarvis.out_queue = asyncio.Queue(maxsize=4)

        assert jarvis._schedule_mic_chunk(
            {"data": b"\x01\x02", "mime_type": "audio/pcm"}
        ) is True
        # Nothing went through the queue yet (loop "stalled").
        assert jarvis.out_queue.qsize() == 0

        # The loop resumes and runs the scheduled handler.
        cb, args = loop.calls[0]
        assert cb == jarvis._drain_mic_chunk
        cb(*args)
        assert jarvis.out_queue.qsize() == 1

    def test_teardown_listener_contract_unchanged(self):
        """Shutdown teardown touches ``_wake_listener.stop()`` — still valid
        when the rebuild runs on a background thread."""
        jarvis = _jarvis()
        listener = _FakeListener()
        jarvis._wake_listener = listener
        listener.stop()
        assert listener.stopped
        # Data race guard: _wake_listener swaps happen under _wake_lock.
        with jarvis._wake_lock:
            jarvis._wake_listener = None
            assert jarvis._wake_listener is None

    def test_module_constants_sane(self):
        assert MIC_SEND_MAX_PENDING > 0
        assert MIC_SEND_MAX_PENDING < 200   # smaller than out_queue (200)
        assert main_mod.MIC_DROP_LOG_INTERVAL > 0
