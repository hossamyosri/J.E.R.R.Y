"""S-3 regression tests (Phase 18) — open_app must never build a shell command.

The Windows launcher used to create processes from strings
(``Popen(app_name, shell=True)`` and ``Popen(f"start {app_name}",
shell=True)``).  An LLM/STT-supplied app name carrying shell
metacharacters plus a ':' (e.g. ``x: & calc.exe``) reached cmd.exe — a
command-injection surface (Phase 11/15 finding S-3).

These tests verify the hardened execution layer: every process creation is
argument-list based with ``shell=False``; protocol URIs go through a
scheme-whitelist + no-meta-charset validator and ``os.startfile`` (no
shell); hostile or malformed input falls through to the Start-menu search
fallback (deterministic: monkeypatched pyautogui) without ever reaching a
command interpreter.  All process creation is stubbed — nothing here
launches a real application or executes a hostile string.
"""

import sys

import pytest

import actions.open_app as open_app_mod


@pytest.fixture
def no_fake_desktop(monkeypatch):
    """Disable the Start-menu fallback: stub pyautogui as unimportable so
    the fallback's ``except`` branch becomes deterministic (returns False,
    no keystrokes, no real desktop interaction)."""
    monkeypatch.setitem(sys.modules, "pyautogui", None)


@pytest.fixture
def recorded_launch(monkeypatch):
    """Stub process creation and expose the recorded calls."""
    popen_calls = []
    startfile_calls = []

    class _FakePopen:
        def __call__(self, cmd, *args, **kwargs):
            popen_calls.append((cmd, kwargs))
            return type("P", (), {"pid": 0})()

    monkeypatch.setattr(open_app_mod.subprocess, "Popen", _FakePopen())
    monkeypatch.setattr(
        open_app_mod.os, "startfile", lambda uri: startfile_calls.append(uri)
    )
    return popen_calls, startfile_calls


def _assert_no_shell(popen_calls):
    for cmd, kwargs in popen_calls:
        assert kwargs.get("shell", True) is False, (
            f"process creation must use shell=False, got: {cmd!r}"
        )
    assert all(isinstance(cmd, list) for cmd, _ in popen_calls), (
        f"process creation must use an argument list, got: {cmd!r}"
    )


def test_ordinary_app_launch_uses_argument_list(
    recorded_launch, monkeypatch, no_fake_desktop
):
    popen_calls, startfile_calls = recorded_launch
    monkeypatch.setattr(
        open_app_mod.shutil, "which", lambda n, **_k: "C:\\Windows\\system32\\notepad.exe"
    )
    ok = open_app_mod._launch_windows("notepad")
    assert ok is True
    assert popen_calls == [
        (["C:\\Windows\\system32\\notepad.exe"], {
            "shell": False,
            "stdout": open_app_mod.subprocess.DEVNULL,
            "stderr": open_app_mod.subprocess.DEVNULL,
        })
    ]
    _assert_no_shell(popen_calls)
    assert startfile_calls == []


def test_executable_path_with_spaces_stays_one_argument(
    recorded_launch, monkeypatch, no_fake_desktop
):
    popen_calls, _ = recorded_launch
    resolved = "C:\\Program Files\\Some Vendor\\My App.exe"
    monkeypatch.setattr(open_app_mod.shutil, "which", lambda n, **_k: resolved)
    ok = open_app_mod._launch_windows("my app")
    assert ok is True
    assert popen_calls == [([resolved], popen_calls[0][1])]
    _assert_no_shell(popen_calls)


def test_exe_extension_name_still_launches(
    recorded_launch, monkeypatch, no_fake_desktop
):
    """``app.exe``-style names resolve via the ``split('.')[0]`` which retry."""
    popen_calls, _ = recorded_launch

    def fake_which(name, **_k):
        return "C:\\Windows\\system32\\notepad.exe" if name in ("vlc.exe", "vlc") else None

    monkeypatch.setattr(open_app_mod.shutil, "which", fake_which)
    ok = open_app_mod._launch_windows("vlc.exe")
    assert ok is True
    assert popen_calls, "vlc.exe must still launch via the argument-list path"
    _assert_no_shell(popen_calls)


@pytest.mark.parametrize("hostile", [
    "calc & calc",
    "calc|calc",
    'calc "foo',
    "calc 'foo",
    "calc <file",
    "calc >file",
    "calc ^foo",
    "calc %path%",
    "calc; whoami",
    "calc.exe\nnotepad",
])
def test_shell_metacharacters_never_reach_process_creation(
    recorded_launch, monkeypatch, no_fake_desktop, hostile
):
    popen_calls, startfile_calls = recorded_launch
    monkeypatch.setattr(open_app_mod.shutil, "which", lambda n, **_k: None)
    ok = open_app_mod._launch_windows(hostile)
    assert ok is False
    assert popen_calls == [], f"hostile name must not create any process: {hostile!r}"
    assert startfile_calls == [], (
        f"hostile name must not be opened as a URI: {hostile!r}"
    )


@pytest.mark.parametrize("injection", [
    "x: & calc.exe",
    "x: && calc.exe",
    "x: & calc.exe & whoami",
    "x: || calc.exe",
    "x: > out.txt",
    "ms-settings: & calc.exe",
    "https://example.com && calc.exe",
])
def test_command_chaining_attempts_never_execute(
    recorded_launch, monkeypatch, no_fake_desktop, injection
):
    popen_calls, startfile_calls = recorded_launch
    monkeypatch.setattr(open_app_mod.shutil, "which", lambda n, **_k: None)
    ok = open_app_mod._launch_windows(injection)
    assert ok is False, f"injection string must not report success: {injection!r}"
    assert popen_calls == [], f"injection reached process creation: {injection!r}"
    assert startfile_calls == [], f"injection reached startfile: {injection!r}"


@pytest.mark.parametrize("uri", [
    "ms-settings:",
    "ms-settings:display",
    "https://example.com",
    "https://example.com/path?q=1",
    "mailto:user@example.com",
    "tel:+900000000",
    "shell:MyComputerFolder",
    "spotify:track/abc",
])
def test_valid_uris_open_via_startfile_exactly(
    recorded_launch, monkeypatch, no_fake_desktop, uri
):
    popen_calls, startfile_calls = recorded_launch
    monkeypatch.setattr(open_app_mod.shutil, "which", lambda n, **_k: None)
    ok = open_app_mod._launch_windows(uri)
    assert ok is True, f"legitimate URI must still open: {uri!r}"
    assert startfile_calls == [uri], "URI must be passed as exactly one target"
    assert popen_calls == [], "URI launch creates no shell process (no 'start')"
    _assert_no_shell(popen_calls)


@pytest.mark.parametrize("bad_uri", [
    "file://C:/Windows/notepad.exe",
    "file:C:/Windows/notepad.exe",
    "FILE:C:/Windows/notepad.exe",
    ":noscheme",
    "1scheme:foo",
    "ms-settings: /quiet",
    "ms-settings:x/y drop",
])
def test_unsupported_or_malformed_uris_rejected(
    recorded_launch, monkeypatch, no_fake_desktop, bad_uri
):
    popen_calls, startfile_calls = recorded_launch
    monkeypatch.setattr(open_app_mod.shutil, "which", lambda n, **_k: None)
    ok = open_app_mod._launch_windows(bad_uri)
    assert ok is False, f"unsupported URI must not open: {bad_uri!r}"
    assert startfile_calls == []
    assert popen_calls == []


def test_open_app_returns_failure_reply_on_hostile_input(
    recorded_launch, monkeypatch, no_fake_desktop
):
    """End-to-end: an injected app name yields the unchanged failure reply."""
    monkeypatch.setattr(open_app_mod.shutil, "which", lambda n, **_k: None)
    result = open_app_mod.open_app(parameters={"app_name": "x: & calc.exe"})
    assert "Could not confirm" in result


# ── ActionGuard coverage of open_app (S-3 policy layer) ──────────────────────

from core.action_guard import authorize, classify  # noqa: E402


def _allow_all(request_id, title, detail):
    return True


def test_guard_known_alias_is_allowed_without_confirmation():
    assert classify("open_app", {"app_name": "notepad"})[0] == "allow"
    assert authorize("open_app", {"app_name": "notepad"}, confirmer=None) == "allowed"


def test_guard_unknown_target_requires_confirmation():
    level, reason = classify("open_app", {"app_name": "totally-unknown-binary"})
    assert level == "confirm"
    assert reason


def test_guard_missing_target_fails_closed():
    level, reason = classify("open_app", {})
    assert level == "confirm"
    assert reason


def test_guard_unknown_target_confirmed_then_rejected_without_confirmer():
    level, _ = classify("open_app", {"app_name": "totally-unknown-binary"})
    assert level == "confirm"
    with pytest.raises(Exception):
        authorize("open_app", {"app_name": "totally-unknown-binary"},
                  confirmer=None)