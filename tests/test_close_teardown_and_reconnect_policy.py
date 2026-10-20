"""Phase 13 regression tests for the F12-1 / F12-2 runtime findings.

F12-1: window close must run the documented ``JarvisLive`` teardown exactly
once and persist the session summary exactly once (also on repeated close and
when teardown steps themselves fail).

F12-2: the reconnect loop must classify transient vs terminal failures, retry
with bounded backoff, reset retry state after a successful connection,
suppress repeated full tracebacks for identical failures, park after
persistently identical non-transient failures, and cancel pending reconnect
waits on stop/close.

Every test uses fakes only (no microphone, camera, dashboard, or live Gemini
session); all failure paths are deterministic.
"""

import asyncio
import logging
import threading
import time

import pytest

import main as main_mod
from main import JarvisLive, _transient_connect_failure

from tests.test_shutdown_reconnect import _build_jarvis


# ─────────────────────────────────────────────────────────────────────────────
# Shared fakes
# ─────────────────────────────────────────────────────────────────────────────

def _short_retry(monkeypatch):
    """Shrink the reconnect policy timing so failure loops run in milliseconds."""
    monkeypatch.setattr(main_mod, "RECONNECT_BASE_BACKOFF", 0.05)
    monkeypatch.setattr(main_mod, "RECONNECT_MAX_BACKOFF", 0.1)


class _BrokenStop:
    """Component whose stop() fails; every other call behaves."""

    def set_enabled(self, enabled):
        pass

    def stop(self):
        raise OSError("simulated teardown failure: device already closed")


class _FailingConnectClient:
    """``genai.Client`` stand-in whose ``aio.live.connect`` always fails.

    *error_factory()* is raised each attempt; after ``abort_after`` calls the
    exit event on ``jarvis`` is set (before the raise), so the reconnect loop
    stops without a wall-clock-timed shutdown request.
    """

    instances = []

    def __init__(self, attempts, error_factory, abort_after, jarvis):
        self.aio = _FailingAio(self)
        self._attempts = attempts
        self._error_factory = error_factory
        self._abort_after = abort_after
        self._jarvis = jarvis
        _FailingConnectClient.instances.append(self)

    def _connect(self, **kwargs):
        self._attempts.append(1)
        if len(self._attempts) >= self._abort_after:
            self._jarvis._exit_event.set()
        raise self._error_factory()


class _FailingAio:
    def __init__(self, client):
        self.live = _FailingLive(client)


class _FailingLive:
    def __init__(self, client):
        self.connect = client._connect


def _capture_ui_logs(ui, monkeypatch) -> list[str]:
    """Replace the discard-all write_log of the shared harness with a list."""
    logs: list[str] = []
    monkeypatch.setattr(ui, "write_log", logs.append)
    return logs


# ─────────────────────────────────────────────────────────────────────────────
# F12-1 — window close runs the teardown exactly once
# ─────────────────────────────────────────────────────────────────────────────

class TestWindowCloseTeardown:
    def test_normal_close_runs_teardown_and_saves_summary_once(
        self, monkeypatch, caplog
    ):
        """Close during a live session: teardown + exactly one summary save."""
        jarvis, ui = _build_jarvis(monkeypatch)
        jarvis._session_log = [
            "User: hi", "JARVIS: hello", "User: bye", "JARVIS: bye",
        ]

        saves: list[str] = []
        monkeypatch.setattr(
            main_mod, "save_session_summary", lambda text, lang="": saves.append(text)
        )
        stopped: list[str] = []
        monkeypatch.setattr(
            jarvis.pipeline, "stop", lambda: stopped.append("pipeline.stop")
        )

        async def _drive():
            loop = asyncio.get_running_loop()
            loop.call_later(0.05, jarvis.request_close_teardown)
            await jarvis.run()

        with caplog.at_level(logging.INFO, logger="main"):
            asyncio.run(_drive())

        assert jarvis._exit_event.is_set()
        # Exactly one summary persisted: the close path wrote it (not the
        # reconnect finally, which must no-op after the close-path save).
        assert saves == ["User: hi\nJARVIS: hello\nUser: bye\nJARVIS: bye"]
        assert jarvis._session_log == []
        # Teardown ran exactly once (pipeline stop) and the shutdown marker
        # was logged.
        assert stopped == ["pipeline.stop"]
        assert "JarvisLive shut down." in caplog.text

    def test_repeated_close_is_idempotent(self, monkeypatch):
        """Repeated/concurrent close requests produce exactly one summary save."""
        jarvis = JarvisLive.__new__(JarvisLive)
        jarvis._exit_event = threading.Event()
        jarvis._summary_lock = threading.Lock()
        jarvis._session_log = ["a", "b", "c", "d"]

        saves: list[str] = []
        monkeypatch.setattr(
            main_mod, "save_session_summary", lambda text, lang="": saves.append(text)
        )

        threads = [
            threading.Thread(target=jarvis.request_close_teardown) for _ in range(3)
        ]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=2)
        jarvis.request_close_teardown()   # after the first close, still a no-op

        assert jarvis._exit_event.is_set()
        assert len(saves) == 1

    def test_teardown_errors_do_not_skip_remaining_cleanup(self, monkeypatch, caplog):
        """A failing barge-in/wake stop must not abort the rest of teardown."""
        jarvis, ui = _build_jarvis(monkeypatch)
        jarvis._barge_in = _BrokenStop()
        jarvis._wake_listener = _BrokenStop()

        stopped: list[str] = []
        monkeypatch.setattr(
            jarvis.pipeline, "stop", lambda: stopped.append("pipeline.stop")
        )

        async def _drive():
            loop = asyncio.get_running_loop()
            loop.call_later(0.05, jarvis._request_shutdown)
            await jarvis.run()

        with caplog.at_level(logging.DEBUG, logger="main"):
            asyncio.run(_drive())

        # run() returned normally despite both failing stops...
        assert "JarvisLive shut down." in caplog.text
        # ...the remaining cleanup steps still executed...
        assert stopped == ["pipeline.stop"]
        assert jarvis._exit_event.is_set()
        # ...and each failure was reported instead of silently dropped.
        assert "barge-in stop failed" in caplog.text
        assert "wake-word listener stop failed" in caplog.text


# ─────────────────────────────────────────────────────────────────────────────
# F12-2 — bounded, quiet reconnect policy
# ─────────────────────────────────────────────────────────────────────────────

class TestReconnectPolicy:
    def test_repeated_transient_failure_prints_one_traceback(
        self, monkeypatch, caplog, capsys
    ):
        """Identical transient failures keep retrying quietly, traceback once."""
        _short_retry(monkeypatch)
        # Transient failures never park: disable the parking threshold.
        monkeypatch.setattr(main_mod, "RECONNECT_MAX_IDENTICAL_FAILURES", 10**9)
        jarvis, ui = _build_jarvis(monkeypatch)

        attempts: list = []
        monkeypatch.setattr(
            main_mod.genai, "Client",
            lambda *a, **k: _FailingConnectClient(
                attempts,
                lambda: TimeoutError("simulated net outage"),
                abort_after=4,
                jarvis=jarvis,
            ),
        )

        with caplog.at_level(logging.DEBUG, logger="main"):
            asyncio.run(jarvis.run())

        # 4 attempts were made (transient: the loop keeps probing).
        assert len(attempts) == 4
        assert jarvis._exit_event.is_set()
        # Exactly one full-traceback print, despite 4 identical failures...
        err = capsys.readouterr().err
        assert err.count("Traceback (most recent call last)") == 1
        # ...each repeat became a concise single line instead...
        assert "traceback suppressed for the repeated identical error" in caplog.text
        # ...and the old message-string miss (Phase 12 repro) is gone: the
        # real TimeoutError classification is now in effect.
        assert "Reconnecting in 3s" not in caplog.text

    def test_success_resets_retry_state(self, monkeypatch):
        """A successful connection clears the failure tracking and backoff."""
        jarvis, ui = _build_jarvis(monkeypatch)   # healthy fake session via harness
        jarvis._conn_backoff = 40.0
        jarvis._conn_fail_signature = "ValueError: stale"
        jarvis._conn_fail_repeat = 5

        async def _drive():
            loop = asyncio.get_running_loop()
            loop.call_later(0.05, jarvis._request_shutdown)
            await jarvis.run()

        asyncio.run(_drive())

        assert jarvis._conn_fail_repeat == 0
        assert jarvis._conn_fail_signature is None
        assert jarvis._conn_backoff == main_mod.RECONNECT_BASE_BACKOFF

    def test_terminal_identical_failures_park_the_loop(self, monkeypatch, caplog):
        """The same non-transient error parks the loop instead of forever-3s."""
        _short_retry(monkeypatch)
        monkeypatch.setattr(main_mod, "RECONNECT_MAX_IDENTICAL_FAILURES", 3)
        jarvis, ui = _build_jarvis(monkeypatch)
        logs = _capture_ui_logs(ui, monkeypatch)

        attempts: list = []
        monkeypatch.setattr(
            main_mod.genai, "Client",
            lambda *a, **k: _FailingConnectClient(
                attempts,
                lambda: ValueError("simulated terminal config failure"),
                abort_after=10**9,
                jarvis=jarvis,
            ),
        )

        # No shutdown request: the loop must stop on its own (park).
        with caplog.at_level(logging.ERROR, logger="main"):
            asyncio.run(jarvis.run())

        assert len(attempts) == 3
        # Parked, NOT shutdown-driven: the exit event was never requested and
        # the parking path does not set it either.
        assert not jarvis._exit_event.is_set()
        assert (
            "Reconnect abandoned after 3 identical non-transient failures"
            in caplog.text
        )
        assert any("stopped reconnecting" in line for line in logs)

    def test_close_interrupts_pending_reconnect_wait(self, monkeypatch):
        """A close request aborts a pending backoff wait within poll interval."""
        jarvis = JarvisLive.__new__(JarvisLive)
        jarvis._exit_event = threading.Event()

        async def _drive():
            loop = asyncio.get_running_loop()
            # Close arrives 0.4s into a 5s pending reconnect wait.
            loop.call_later(0.4, jarvis._exit_event.set)
            start = time.monotonic()
            proceed = await jarvis._await_reconnect_delay(5.0, "TimeoutError: x")
            elapsed = time.monotonic() - start
            return proceed, elapsed

        proceed, elapsed = asyncio.run(_drive())

        assert proceed is False
        assert elapsed < 3.0   # cancelled promptly, not after the full backoff


class TestTransientClassification:
    def test_timeout_error_message_without_marker_is_transient(self):
        # The Phase-12 repro: a real TimeoutError whose message text does not
        # contain the old marker strings was retrying 3s forever.
        assert _transient_connect_failure(
            TimeoutError("controlled-test: live session disabled"),
            "TimeoutError: controlled-test: live session disabled",
        ) is True

    def test_connection_subclasses_are_transient(self):
        assert _transient_connect_failure(
            ConnectionResetError("reset by peer"), "reset by peer"
        ) is True

    def test_server_error_markers_are_transient(self):
        assert _transient_connect_failure(
            Exception("Internal error encountered. (code 1011)"),
            "APIError: Internal error encountered. (code 1011)",
        ) is True

    def test_terminal_error_is_not_transient(self):
        assert _transient_connect_failure(
            ValueError("simulated terminal config failure"),
            "ValueError: simulated terminal config failure",
        ) is False

    def test_marker_in_message_alone_is_transient(self):
        assert _transient_connect_failure(
            Exception("Cannot connect to the model endpoint"),
            "Cannot connect to the model endpoint",
        ) is True
