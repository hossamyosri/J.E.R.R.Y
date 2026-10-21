"""Regression tests for the shutdown / reconnect-loop race in ``main.JarvisLive``.

Issue 1: once a shutdown has been requested (``_exit_event`` set via the
``shutdown_jarvis`` tool or ``_request_shutdown``), the reconnect loop must not
schedule another connection attempt.  The loop used to log "Reconnecting in
Ns..." and sleep the backoff even when ``_exit_event`` was already set, and it
would start a fresh connect if shutdown arrived while the backoff was running.

These tests drive the real ``JarvisLive.run()`` loop with every hardware /
network subsystem mocked out, so they exercise the exact control flow without
touching the microphone, the Gemini Live websocket, or the dashboard.
"""

import asyncio
import logging
import threading

import pytest

import main as main_mod
from core.config import AppConfig
from main import JarvisLive


class _FakeUI:
    def __init__(self):
        self.muted = False
        self._state = None

    def attach_config(self, cfg):
        pass

    def set_push_to_talk_key(self, key, callback):
        pass

    def set_state(self, state):
        self._state = state

    def write_log(self, msg):
        pass

    def push_amplitude(self, value):
        pass


class _FakeSession:
    async def receive(self):
        await asyncio.Event().wait()   # block until the TaskGroup cancels us
        yield                           # pragma: no cover - unreachable

    async def send_client_content(self, **kwargs):
        pass

    async def send_realtime_input(self, **kwargs):
        pass


class _FakeSessionContextManager:
    def __init__(self, session):
        self._session = session

    async def __aenter__(self):
        return self._session

    async def __aexit__(self, *exc):
        return False


class _FakeLiveClient:
    """Stand-in for ``genai.Client`` that records connection attempts."""

    instances = []

    def __init__(self, *args, **kwargs):
        self.connect_count = 0
        self.aio = _FakeAio(self)
        _FakeLiveClient.instances.append(self)

    def _connect(self, **kwargs):
        self.connect_count += 1
        return _FakeSessionContextManager(_FakeSession())


class _FakeAio:
    def __init__(self, client):
        self.live = _FakeLive(client)


class _FakeLive:
    def __init__(self, client):
        self.connect = client._connect


class _NoopStream:
    """No-op stand-in for sounddevice streams (no real audio hardware)."""

    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def start(self):
        pass

    def stop(self):
        pass

    def abort(self):
        pass

    def close(self):
        pass

    def write(self, *args):
        pass


def _build_jarvis(monkeypatch):
    """Construct a real JarvisLive with all external subsystems mocked."""

    def fake_config():
        cfg = AppConfig()
        cfg.barge_in_enabled = False
        cfg.wake_word_enabled = False
        return cfg

    monkeypatch.setattr(
        main_mod.AppConfig, "load", classmethod(lambda cls: fake_config())
    )
    monkeypatch.setattr(main_mod, "init_router", lambda: object())
    monkeypatch.setattr(main_mod, "get_brief_enabled", lambda: False)
    monkeypatch.setattr(main_mod.genai, "Client", _FakeLiveClient)
    # The real run() evaluates api_key=_get_api_key() while building the
    # connect config, before the fake client ever connects. On a fresh CI
    # checkout config/api_keys.json does not exist (gitignored local secret),
    # so that raise would make identical handling loop restarts forever in
    # tests that rely on the fake client's abort-after-N instead of an
    # external close. Supply a deterministic dummy key (test-only value).
    monkeypatch.setattr(main_mod, "_get_api_key", lambda: "test-dummy-key")
    monkeypatch.setattr(main_mod.sd, "InputStream", _NoopStream)
    monkeypatch.setattr(main_mod.sd, "RawOutputStream", _NoopStream)

    import dashboard.server

    def _no_dashboard(*args, **kwargs):
        raise RuntimeError("dashboard disabled in tests")

    monkeypatch.setattr(dashboard.server, "DashboardServer", _no_dashboard)

    ui = _FakeUI()
    jarvis = JarvisLive(ui, startup_health=[])
    # Never hard-exit the test process from the shutdown watchdog.
    monkeypatch.setattr(jarvis, "_force_exit", lambda: None)
    return jarvis, ui


def test_shutdown_during_connected_session_skips_reconnect(monkeypatch, caplog):
    """Shutdown requested while connected: no reconnect may be scheduled.

    This is the exact observed bug: after ``shutdown_jarvis`` sets the exit
    event, the loop still logged "Reconnecting in 3s..." and slept before
    finally noticing the exit flag.  With the fix the reconnect log must never
    appear once shutdown has been requested.
    """
    jarvis, ui = _build_jarvis(monkeypatch)
    _FakeLiveClient.instances.clear()

    async def _drive():
        loop = asyncio.get_running_loop()
        # The user's "goodbye" fires while the session is live.
        loop.call_later(0.05, jarvis._request_shutdown)
        await jarvis.run()

    with caplog.at_level(logging.INFO, logger="main"):
        asyncio.run(_drive())

    assert jarvis._exit_event.is_set()
    assert len(_FakeLiveClient.instances) == 1
    assert _FakeLiveClient.instances[0].connect_count == 1
    assert "Reconnecting in" not in caplog.text


def test_shutdown_during_reconnect_backoff_prevents_reconnect(monkeypatch, caplog):
    """Shutdown requested while the backoff is running: no new connect starts.

    Simulates: session disconnects, the reconnect loop begins its backoff wait,
    and a shutdown request arrives during that window.  The loop must exit
    cleanly without starting a second connection attempt.
    """
    jarvis, ui = _build_jarvis(monkeypatch)

    class _FailingMic:
        def __enter__(self):
            raise ConnectionRefusedError("Cannot connect: simulated mic failure")

        def __exit__(self, *exc):
            return False

    # The first connection dies on the mic open -> triggers the reconnect path.
    monkeypatch.setattr(main_mod.sd, "InputStream", _FailingMic)

    # Seed a small backoff; the reconnect error handling doubles it to 1s.
    jarvis._conn_backoff = 0.5
    _FakeLiveClient.instances.clear()

    async def _drive():
        loop = asyncio.get_running_loop()
        # Arrives ~0.2s in, comfortably inside the ~1s backoff sleep.
        loop.call_later(0.2, jarvis._request_shutdown)
        await jarvis.run()

    with caplog.at_level(logging.INFO, logger="main"):
        asyncio.run(_drive())

    assert jarvis._exit_event.is_set()
    # The disconnect must not be followed by a second connection attempt.
    assert len(_FakeLiveClient.instances) == 1
    assert _FakeLiveClient.instances[0].connect_count == 1
    assert "Shutdown requested during reconnect wait -- exiting." in caplog.text


class TestAwaitReconnectDelay:
    """Unit coverage for the reconnect-wait helper itself."""

    def _make(self):
        jarvis = JarvisLive.__new__(JarvisLive)
        jarvis._exit_event = threading.Event()
        return jarvis

    def test_bails_immediately_when_exit_already_set(self, monkeypatch, caplog):
        jarvis = self._make()
        jarvis._exit_event.set()
        calls = []

        async def _sleep(*a, **k):
            calls.append(a)

        monkeypatch.setattr(main_mod.asyncio, "sleep", _sleep)
        with caplog.at_level(logging.INFO, logger="main"):
            result = asyncio.run(jarvis._await_reconnect_delay(3.0))

        assert result is False
        assert calls == []                       # never slept
        assert "Reconnecting in" not in caplog.text

    def test_bails_when_exit_set_during_wait(self, monkeypatch, caplog):
        jarvis = self._make()

        async def _sleep(*a, **k):
            jarvis._exit_event.set()             # shutdown arrives mid-wait

        monkeypatch.setattr(main_mod.asyncio, "sleep", _sleep)
        with caplog.at_level(logging.INFO, logger="main"):
            result = asyncio.run(jarvis._await_reconnect_delay(3.0))

        assert result is False
        assert "during reconnect wait" in caplog.text

    def test_proceeds_when_no_shutdown(self, monkeypatch, caplog):
        jarvis = self._make()

        async def _sleep(*a, **k):
            return None

        monkeypatch.setattr(main_mod.asyncio, "sleep", _sleep)
        with caplog.at_level(logging.INFO, logger="main"):
            result = asyncio.run(
                jarvis._await_reconnect_delay(3.0, "APIError: 1011 None.")
            )

        assert result is True
        assert "Reconnecting in 3s..." in caplog.text
        # Issue 3: the previous error (code/reason) is included for correlation.
        assert "previous session error: APIError: 1011 None." in caplog.text
