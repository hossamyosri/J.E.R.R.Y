# Unit tests for core/action_guard.py — consequential-action policy.
# Pure-logic tests: stub confirmer only, never touches real filesystem or
# system state (security mission §4).

import pytest

from core.action_guard import (
    ActionDenied,
    ActionGuard,
    authorize,
    classify,
    validate_machine_paths,
)


def _allow_all(request_id, title, detail):
    return True


def _deny_all(request_id, title, detail):
    return False


# ── classification: read-only passes through ────────────────────────────────

@pytest.mark.parametrize("tool,args", [
    ("open_app", {"app": "notepad"}),
    ("web_search", {"query": "test"}),
    ("system_status", {}),
    ("weather_report", {"city": "ankara"}),
    ("screen_process", {"action": "list"}),
    ("browser_control", {"action": "open", "url": "example.com"}),
])
def test_allow_class_tools_pass_without_confirmation(tool, args):
    assert classify(tool, args)[0] == "allow"
    assert authorize(tool, args, confirmer=None) == "allowed"


# ── classification: consequential tools demand confirmation ─────────────────

@pytest.mark.parametrize("tool,args", [
    ("file_controller", {"action": "delete", "path": "C:/demo/x.txt"}),
    ("file_controller", {"action": "write", "path": "C:/demo/x.txt"}),
    ("file_controller", {"action": "move", "path": "C:/demo/x.txt"}),
    ("file_controller", {"action": "copy", "path": "C:/demo/x.txt"}),
    ("file_controller", {"action": "rename", "path": "C:/demo/x.txt"}),
    ("file_controller", {"action": "organize_desktop", "path": "C:/demo/Desktop"}),
    ("desktop_control", {"action": "organize"}),
    ("desktop_control", {"action": "clean"}),
    ("desktop_control", {"action": "task", "task": "tidy my files"}),
    ("send_message", {"platform": "telegram", "text": "hi"}),
    ("computer_settings", {"command": "volume"}),
    ("computer_control", {"type": "click", "x": 10, "y": 20}),
    ("dev_agent", {"description": "build a todo app"}),
    ("game_updater", {"action": "update"}),
    ("code_helper", {"prompt": "write a script", "output_path": "C:/demo/x.py"}),
    ("file_processor", {"action": "convert"}),
    ("youtube_video", {"save": "True"}),
])
def test_confirm_class_tools(tool, args):
    level, reason = classify(tool, args)
    assert level == "confirm"
    assert reason


def test_file_controller_list_and_read_are_allowed():
    assert classify("file_controller", {"action": "list"})[0] == "allow"
    assert classify("file_controller", {"action": "read", "path": "x"})[0] == "allow"


def test_youtube_without_save_is_allowed():
    # Note: "save" yes-strings trigger confirm; absent/neutral save allows.
    assert classify("youtube_video", {"video_id": "abc"})[0] == "allow"


def test_desktop_control_view_actions_are_allowed():
    assert classify("desktop_control", {"action": "stats"})[0] == "allow"


# ── fail-closed policy ───────────────────────────────────────────────────────

def test_missing_confirmer_is_fail_closed():
    with pytest.raises(ActionDenied):
        authorize("send_message", {"platform": "telegram"}, confirmer=None)


def test_refused_confirmation_raises():
    with pytest.raises(ActionDenied):
        authorize("send_message", {"platform": "telegram"}, confirmer=_deny_all)


def test_confirmer_exception_is_fail_closed():
    def boom(request_id, title, detail):
        raise RuntimeError("ui went away")
    with pytest.raises(ActionDenied):
        authorize("send_message", {"platform": "telegram"}, confirmer=boom)


# ── confirmation flow ────────────────────────────────────────────────────────

def test_confirmation_happy_path():
    assert authorize("send_message", {"platform": "telegram"},
                     confirmer=_allow_all) == "confirmed"


def test_confirmation_receives_exact_action_information():
    seen = {}

    def spy(request_id, title, detail):
        seen["title"], seen["detail"] = title, detail
        return True

    authorize("send_message", {"platform": "telegram"}, confirmer=spy)
    assert "send_message" in seen["title"]
    assert "telegram" in seen["detail"]


# ── one-time, TTL-bound request registry ────────────────────────────────────

def test_request_is_single_use():
    g = ActionGuard()
    rid, _ = g.register_request("send_message", {"text": "hi"})
    assert g.consume_request(rid, "send_message", {"text": "hi"})
    assert not g.consume_request(rid, "send_message", {"text": "hi"})  # reuse


def test_parameter_change_invalidates_confirmation():
    g = ActionGuard()
    rid, _ = g.register_request("send_message", {"text": "hi"})
    assert not g.consume_request(rid, "send_message", {"text": "bye"})


def test_tool_change_invalidates_confirmation():
    g = ActionGuard()
    rid, _ = g.register_request("send_message", {"text": "hi"})
    assert not g.consume_request(rid, "open_app", {"text": "hi"})


def test_expired_confirmation_is_rejected():
    g = ActionGuard()
    rid, _ = g.register_request("send_message", {"text": "hi"})
    assert not g.consume_request(rid, "send_message", {"text": "hi"},
                                 now=1e12)  # far future → expired


# ── protected-path refusals (machine paths must never be targets) ────────────

@pytest.mark.parametrize("bad", [
    r"C:\Windows\System32\config.dat",
    r"C:\Program Files\App\sideload.dll",
    r"C:\Program Files (x86)\App\sideload.dll",
    r"C:\ProgramData\secret.txt",
    r"C:\Users\OtherUser\Desktop\file.txt",
])
def test_protected_path_is_refused_without_prompt(bad):
    with pytest.raises(ActionDenied):
        validate_machine_paths({"path": bad})


def test_own_profile_paths_are_not_mainline_protected():
    import os
    profile = os.environ.get("USERPROFILE") or ""
    if not profile:
        pytest.skip("USERPROFILE unknown")
    assert validate_machine_paths({"path": profile + r"\Desktop\a.txt"}) is None


def test_relative_paths_are_allowed():
    validate_machine_paths({"path": "notes/todo.txt"})


def test_protected_path_refused_even_with_confirmer():
    with pytest.raises(ActionDenied):
        authorize("file_controller",
                  {"action": "delete", "path": r"C:\Windows\notepad.exe"},
                  confirmer=_allow_all)


# ── classifier faults fail closed ────────────────────────────────────────────

def test_bad_classifier_value_fails_closed(monkeypatch):
    import core.action_guard as ag
    monkeypatch.setattr(ag, "_RULES", {"send_message": lambda a: ("bogus", None)})
    level, reason = classify("send_message", {})
    assert level == "confirm"
    assert reason


# ═══ REGRESSION: Windows path canonicalization (review HIGH-1 / HIGH-2 / MED-3)

# Every entry re-proves a confirmed or theoretically possible bypass of the
# old prefix-only check. Pure lexical — no real Windows system files are
# opened (os.path.realpath is monkeypatched out below where it could touch
# real filesystem entries).
_BYPASS_PATHS = [
    # device prefixes / extended-length forms (review probe: were "allowed")
    r"\\?\C:\Windows\System32\config",
    r"\\.\C:\Windows\System32\config",
    r"\??\C:\Windows\System32\config",
    "/??/C:/Windows/System32/config",
    r"\?\UNC\server\share\config",
    r"\\?\UNC\server\share\config",
    # device-independent canonical misses
    r"C:\PROGRA~1\App\x.dll",
    # Win32 per-element trailing dots/spaces normalization (review probe)
    r"C:\Windows \config",
    r"C:\Windows.\config",
    # NTFS stream / stray-colon abuse
    r"C:\Windows::",
    r"C:\Windows\System32\driver\etc\hosts:ads",
    r"file.txt::ADS",
    # drive-relative: canonical target depends on the drive's CWD (invisible)
    r"C:file.txt",
    r"C:",
    # traversal that escapes its base before comparing
    r"C:\Users\Hossam\..\Hossam2\secret",
    r"C:\Windows\..\..\Users\Other\secret",
    r"C:\Windows\..\Windows\System32\config",
    # straight system paths (control)
    r"C:\Windows\System32\config",
    r"C:\Windows",
    r"C:\ProgramData\x",
    r"C:\Program Files\App\evil.dll",
]


@pytest.fixture(autouse=True)
def _no_real_realpath(monkeypatch):
    """Keep the suite offline-safe: realpath on real system paths would touch
    real OS metadata; tests assert lexical behavior only. The fixture keeps
    traversal/device forms and maps the 8.3 Program Files alias the way the
    kernel would, so the realpath second-check path stays exercised."""
    import os

    def fake_realpath(p, **kw):
        s = str(p).replace("\\PROGRA~1\\", "\\Program Files\\")
        s = s.replace("\\Progra~1\\", "\\Program Files\\")
        return s
    monkeypatch.setattr("os.path.realpath", fake_realpath)


@pytest.mark.parametrize("bad", _BYPASS_PATHS)
def test_windows_canonicalization_bypasses_are_refused(bad):
    import core.action_guard as ag
    assert ag._path_is_protected(bad) is True, bad


def test_unc_targets_refused_including_admin_shares():
    import core.action_guard as ag
    assert ag._path_is_protected(r"\\server\c$\Windows\System32\config") is True
    assert ag._path_is_protected(r"\\NAS\public\doc.txt") is True          # MED-3
    assert ag._path_is_protected(r"\\?\UNC\host\c$\boot\bcd") is True


def test_equivalent_representations_resolve_to_same_verdict():
    import core.action_guard as ag
    variants = [
        r"C:\Windows\System32\config",
        r"c:\WiNdOwS\SyStEm32\CONFIG",
        "C:/Windows/System32/config",
        r"C:\Windows\.\.\System32\config",
        r"\\?\C:\Windows\System32\config",
        r"C:\Windows \System32  \config.",
    ]
    verdicts = {ag._path_is_protected(v) for v in variants}
    assert verdicts == {True}


def test_realpath_second_check_follows_junctions(monkeypatch, tmp_path):
    """A junction inside the user profile that points into a protected root
    must be refused once realpath resolves it. Uses disposable fixtures."""
    import os
    import core.action_guard as ag
    try:
        target = tmp_path / "junction"
        os.symlink(str(tmp_path / "windows-target"), str(target),
                   target_is_directory=True)
    except (OSError, NotImplementedError):
        pytest.skip("directory symlink creation unavailable (needs dev mode/admin)")

    def fake_realpath(p):
        if str(p).replace("/", "\\").lower().startswith(str(target).lower()):
            return r"C:\Windows\System32\config"
        return p
    monkeypatch.setattr("os.path.realpath", fake_realpath)
    assert ag._path_is_protected(str(target / "file.txt")) is True


def test_own_profile_still_allowed_after_hardening():
    import os
    import core.action_guard as ag
    profile = os.environ.get("USERPROFILE") or ""
    if not profile:
        pytest.skip("USERPROFILE unknown")
    assert ag._path_is_protected(os.path.join(profile, "Desktop", "a.txt")) is False
    assert ag._path_is_protected(os.path.join(profile, "folder ")) is False


# ═══ REGRESSION: creative_tool policy (review HIGH-3) ────────────────────────

@pytest.mark.parametrize("action", [
    "post_facebook", "post_instagram", "post_linkedin",
    "generate_presentation", "canva_create",
])
def test_creative_tool_actions_are_confirm_class(action):
    level, reason = classify("creative_tool", {"action": action})
    assert level == "confirm"
    assert reason


def test_creative_tool_unknown_action_fails_closed():
    level, reason = classify("creative_tool", {"action": "totally_new_thing"})
    assert level == "confirm"
    assert reason
    level, reason = classify("creative_tool", {})
    assert level == "confirm"


def test_creative_tool_confirmation_is_required():
    with pytest.raises(ActionDenied):
        authorize("creative_tool",
                  {"action": "post_facebook", "content": "hello"},
                  confirmer=None)
    with pytest.raises(ActionDenied):
        authorize("creative_tool",
                  {"action": "post_instagram", "content": "hello"},
                  confirmer=_deny_all)


def test_creative_tool_denial_produces_no_side_effect(monkeypatch):
    """The executor contract (main._execute_tool) only dispatches after
    authorize() returns; a denial must therefore reach zero side effects."""
    import actions.creative_tools as ct
    calls = []
    monkeypatch.setattr(ct, "post_to_facebook",
                        lambda **kw: calls.append(1) or "posted")
    try:
        authorize("creative_tool",
                  {"action": "post_facebook", "content": "hi"},
                  confirmer=_deny_all)
        dispatch_allowed = True
    except ActionDenied:
        dispatch_allowed = False
    assert dispatch_allowed is False
    if dispatch_allowed:          # contract: only runs after authorization
        ct.post_to_facebook()
    assert not calls


def test_creative_tool_confirmation_bound_to_exact_action_and_params():
    seen = {}

    def spy(request_id, title, detail):
        seen["title"] = title
        seen["detail"] = detail
        return True

    args = {"action": "post_facebook", "content": "just deployed v2"}
    assert authorize("creative_tool", args, confirmer=spy) == "confirmed"
    assert "creative_tool" in seen["title"]
    assert "post_facebook" in seen["detail"]
    assert "just deployed v2" in seen["detail"]


def test_creative_tool_expired_reused_mismatch_fail():
    g = ActionGuard()
    args = {"action": "post_instagram", "content": "hi"}
    rid, _ = g.register_request("creative_tool", args)
    # single use
    assert g.consume_request(rid, "creative_tool", args) is True
    assert g.consume_request(rid, "creative_tool", args) is False  # reuse
    rid2, _ = g.register_request("creative_tool", args)
    assert g.consume_request(rid2, "creative_tool",
                             {"action": "post_instagram",
                              "content": "CHANGED"}) is False      # param rob
    # registered-rid cancellation removes the pending request
    rid3, _ = g.register_request("creative_tool", args)
    assert g.cancel_request(rid3) is True
    assert g.consume_request(rid3, "creative_tool", args) is False


# ═══ REGRESSION: confirmation correlation (review MED-1) ─────────────────────

def test_confirmation_requests_are_independent_payload_bound():
    """Two concurrent requests with different digests and opposite answers."""
    from threading import Thread

    targets = {
        "action_one": True,
        "action_two": False,
    }
    results = {}

    def worker(name, action, expected):
        def confirmer(request_id, title, detail):
            # answer strictly based on which request's payload reached us
            key = "action_one" if "action_one" in detail else "action_two"
            return targets[key]

        args = {"action": action, "content": name}
        if expected:
            assert authorize("creative_tool", args, confirmer=confirmer) == "confirmed"
        else:
            with pytest.raises(ActionDenied):
                authorize("creative_tool", args, confirmer=confirmer)
        results[name] = expected

    for delay in range(3):
        t1 = Thread(target=worker, args=(f"one{delay}", "action_one", True))
        t2 = Thread(target=worker, args=(f"two{delay}", "action_two", False))
        t1.start()
        t2.start()
        t1.join(3)
        t2.join(3)
    assert results["one0"] is True and results["two0"] is False


def test_confirmation_request_payload_object_semantics():
    from core.action_guard import ConfirmationRequest
    r1, r2 = ConfirmationRequest(), ConfirmationRequest()
    r1.answer = True; r1.event.set()
    r2.answer = False; r2.event.set()
    assert r1.answer is True and r2.answer is False
    assert r1.request_id == "" and r2.request_id == ""
    # unanswered default → fail-closed interpretant must be False, not True
    r3 = ConfirmationRequest()
    assert r3.answer is None and not r3.event.is_set()


def test_authorize_cancels_pending_request_on_fail_paths():
    args = {"action": "generate_presentation", "topic": "x"}
    try:
        authorize("creative_tool", args, confirmer=None)
    except ActionDenied:
        pass
    # no interactive confirmations left pending that could be consumed later
    import core.action_guard as ag
    assert not ag._GUARD._pending
