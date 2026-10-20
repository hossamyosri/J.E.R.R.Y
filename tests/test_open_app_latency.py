"""Regression tests for the Phase 16 open_app latency fix.

Before the fix, ``_launch_windows`` blocked the command thread with fixed
``time.sleep`` calls after every fire-and-forget process launch (1.5 s after
the ``shutil.which`` branch, 1.0 s after the ``start <uri>`` branch, 2.5 s
after the Start-menu fallback's Enter keypress).  Those sleeps made
"open <app>" take ~1.5-2.5 s *extra* before the spoken confirmation, even
though the process had already been launched.

These tests assert the deterministic launch branches return promptly (the
spawned subprocess itself is stubbed out — no application is actually
started here) and that the response text contract is unchanged.
"""

import time

import pytest

import actions.open_app as open_app_mod


class _FakePopen:
    """Records launch calls instead of starting real processes."""

    calls: list = []

    def __call__(self, *args, **kwargs):
        type(self).calls.append(args)
        return type("P", (), {"pid": 0})()


@pytest.fixture
def fake_popen(monkeypatch):
    _FakePopen.calls = []
    monkeypatch.setattr(open_app_mod.subprocess, "Popen", _FakePopen())
    return _FakePopen


def _which_hit(monkeypatch, name="notepad.exe"):
    monkeypatch.setattr(open_app_mod.shutil, "which", lambda *_a, **_k: name)


def test_launch_windows_which_branch_is_fast(fake_popen, monkeypatch):
    """The primary (shutil.which) branch must not sleep after the launch."""
    _which_hit(monkeypatch)
    monkeypatch.setattr(open_app_mod.shutil, "which", lambda n, **k: f"C:\\windows\\system32\\{n}")

    start = time.monotonic()
    ok = open_app_mod._launch_windows("notepad")
    elapsed = time.monotonic() - start

    assert ok is True
    assert fake_popen.calls, "Popen must be invoked exactly once"
    assert elapsed < 0.3, (
        f"launch branch took {elapsed:.3f}s — a blocking sleep re-appeared "
        "after fire-and-forget launch (Phase 16 regression)"
    )


def test_launch_windows_uri_branch_is_fast(fake_popen, monkeypatch):
    """The ':' (protocol URI) branch must not sleep after the launch.

    Phase 18 (S-3) replaced ``Popen(f"start {uri}", shell=True)`` with
    validated ``os.startfile(uri)`` — the latency contract (no blocking
    sleep) is unchanged.
    """
    # which() finds nothing for a URI, so the code reaches the ':' branch.
    monkeypatch.setattr(open_app_mod.shutil, "which", lambda _n, **_k: None)
    startfile_calls = []
    monkeypatch.setattr(
        open_app_mod.os, "startfile", lambda uri: startfile_calls.append(uri)
    )

    start = time.monotonic()
    ok = open_app_mod._launch_windows("ms-settings:")
    elapsed = time.monotonic() - start

    assert ok is True
    assert startfile_calls == ["ms-settings:"]
    assert fake_popen.calls == [], "URI launch must not create a shell process"
    assert elapsed < 0.3, f"URI branch took {elapsed:.3f}s — blocking sleep regression"


def test_open_app_return_contract_unchanged(fake_popen, monkeypatch):
    """The user-facing reply must remain 'Opened <app>.' on success."""
    monkeypatch.setattr(open_app_mod.shutil, "which", lambda n, **k: "C:\\windows\\system32\\notepad.exe")
    result = open_app_mod.open_app(parameters={"app_name": "notepad"})
    assert result == "Opened notepad."
