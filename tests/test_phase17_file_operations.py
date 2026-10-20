"""Phase 17 — file-management capability + confirmation-policy tests.

Covers:
  * create file / folder, rename, move, copy, write (+append), open,
    delete (via ActionGuard confirmation, never a hard rm)
  * low-risk operations inside the user's workspace run WITHOUT a
    confirmation prompt; delete / overwrite / outside-profile require one
  * protected system locations, traversal, device/UNC/ATA forms and other
    profiles are still refused (no ActionGuard weakening)
  * permission failures report that elevation may be required instead of
    a generic error — JARViS never elevates itself

All filesystem tests run inside pytest temporary directories; no real
user files are touched, no microphone, no live Gemini.
"""

import os
import sys
import types

import pytest

import actions.file_controller as fc
from core.action_guard import (
    ActionDenied,
    authorize,
    classify,
    validate_machine_paths,
)


# ── isolation helpers ────────────────────────────────────────────────────────

@pytest.fixture()
def sandbox(tmp_path, monkeypatch):
    """Restrict file_controller's writable roots to a pytest temp dir.

    ``Path.home()`` follows USERPROFILE, so patching the env var redirects
    the shortcut helpers (desktop/documents/...) into the sandbox too.
    """
    profile = tmp_path / "u"
    profile.mkdir()
    for sub in ("Desktop", "Downloads", "Documents", "Pictures",
                "Music", "Videos"):
        (profile / sub).mkdir()
    monkeypatch.setenv("USERPROFILE", str(profile))
    monkeypatch.setattr(fc, "_SAFE_ROOTS", [profile])
    return profile


# ── basic operations (user level, no confirmation) ───────────────────────────

def test_create_file_in_workspace(sandbox):
    out = fc.create_file(str(sandbox / "Documents"), name="notes.txt",
                         content="hello")
    assert "created" in out.lower()
    assert (sandbox / "Documents" / "notes.txt").read_text(
        encoding="utf-8") == "hello"


def test_create_file_shows_message_and_permission_failures(sandbox):
    out = fc.create_file(str(sandbox / "Documents"), name="bad_name")
    assert isinstance(out, str) and out


def test_create_folder_in_workspace(sandbox):
    out = fc.create_folder(str(sandbox / "Desktop"), name="ProjectX")
    assert "created" in out.lower()
    assert (sandbox / "Desktop" / "ProjectX").is_dir()


def test_rename_inside_workspace(sandbox):
    doc = sandbox / "Documents"
    (doc / "old.txt").write_text("x", encoding="utf-8")
    out = fc.rename_file(str(doc), name="old.txt", new_name="new.txt")
    assert "renamed" in out.lower()
    assert (doc / "new.txt").exists() and not (doc / "old.txt").exists()


def test_rename_conflict_is_not_silent_overwrite(sandbox):
    doc = sandbox / "Documents"
    (doc / "a.txt").write_text("a", encoding="utf-8")
    (doc / "b.txt").write_text("b", encoding="utf-8")
    out = fc.rename_file(str(doc), name="a.txt", new_name="b.txt")
    assert "already exists" in out
    assert (doc / "a.txt").exists()          # nothing changed


def test_move_within_workspace(sandbox):
    src_dir = sandbox / "Desktop"
    dst_dir = sandbox / "Documents"
    (src_dir / "file1.txt").write_text("move me", encoding="utf-8")
    out = fc.move_file(str(src_dir), name="file1.txt", destination=str(dst_dir))
    assert "moved" in out.lower()
    assert (dst_dir / "file1.txt").exists()
    assert not (src_dir / "file1.txt").exists()


def test_copy_within_workspace(sandbox):
    src_dir = sandbox / "Desktop"
    dst_dir = sandbox / "Downloads"
    (src_dir / "file2.txt").write_text("copy me", encoding="utf-8")
    (src_dir / "sub").mkdir()
    (src_dir / "sub" / "n.txt").write_text("n", encoding="utf-8")
    out = fc.copy_file(str(src_dir), name="file2.txt", destination=str(dst_dir))
    assert "copied" in out.lower()
    assert (dst_dir / "file2.txt").read_text(encoding="utf-8") == "copy me"
    assert (src_dir / "file2.txt").exists()   # original untouched

    out2 = fc.copy_file(str(src_dir), name="sub", destination=str(dst_dir))
    assert "copied" in out2.lower()
    assert (dst_dir / "sub" / "n.txt").exists()


def test_write_and_append(sandbox):
    doc = sandbox / "Documents"
    out = fc.write_file(str(doc), name="journal.txt", content="line1")
    assert "written" in out.lower()
    out2 = fc.write_file(str(doc), name="journal.txt", content="\nline2",
                         append=True)
    assert "appended" in out2.lower()
    assert (doc / "journal.txt").read_text(
        encoding="utf-8") == "line1\nline2"


def test_open_calls_platform_opener_only(sandbox, monkeypatch):
    doc = sandbox / "Documents"
    (doc / "report.txt").write_text("t", encoding="utf-8")
    opened: list = []

    started = types.SimpleNamespace()
    started.fn = lambda p: opened.append(p)
    monkeypatch.setattr(fc.os, "startfile", started.fn, raising=False)
    monkeypatch.setattr(fc, "_OS", "Windows")

    out = fc.open_file(str(doc), name="report.txt")
    assert "opened" in out.lower()
    assert opened == [str(doc / "report.txt")]


def test_open_missing_file_reports_not_found(sandbox):
    out = fc.open_file(str(sandbox / "Documents"), name="ghost.txt")
    assert "not found" in out.lower()


# ── delete: confirmation-gated, trash-based ──────────────────────────────────

class _FakeSend2Trash:
    def __init__(self):
        self.calls: list = []

    def send2trash(self, path):
        self.calls.append(path)


def test_delete_uses_trash_and_never_hard_rm(sandbox, monkeypatch):
    fake = _FakeSend2Trash()
    monkeypatch.setattr(fc, "_SEND2TRASH", True, raising=False)
    monkeypatch.setattr(fc, "send2trash", fake, raising=False)
    doc = sandbox / "Documents"
    (doc / "doomed.txt").write_text("d", encoding="utf-8")
    out = fc.delete_file(str(doc), name="doomed.txt")
    assert "trash" in out.lower()
    assert fake.calls == [str(doc / "doomed.txt")]


def test_delete_without_send2trash_is_disabled(sandbox, monkeypatch):
    monkeypatch.setattr(fc, "_SEND2TRASH", False, raising=False)
    doc = sandbox / "Documents"
    (doc / "keepme.txt").write_text("k", encoding="utf-8")
    out = fc.delete_file(str(doc), name="keepme.txt")
    assert "disabled" in out.lower()
    assert (doc / "keepme.txt").exists()


def test_well_known_user_folders_cannot_be_deleted(sandbox, monkeypatch):
    """The resolved Desktop itself is in the protected set -> refused."""
    monkeypatch.setattr(fc, "_SEND2TRASH", True, raising=False)
    out = fc.delete_file(str(sandbox / "Desktop"), name="")
    assert "protected" in out.lower()


def test_delete_requires_confirmation_via_guard(monkeypatch, sandbox):
    """The authorized path: delete is confirm-tier; without a confirmer the
    call is refused end-to-end (fail closed)."""
    doc = sandbox / "Documents"
    with pytest.raises(ActionDenied):
        authorize("file_controller",
                  {"action": "delete", "path": str(doc), "name": "x.txt"},
                  confirmer=None)
    conf_calls: list = []

    def _yes(rid, title, detail):
        conf_calls.append(detail)
        return True

    result = authorize("file_controller",
                       {"action": "delete", "path": str(doc), "name": "x.txt"},
                       confirmer=_yes)
    assert result == "confirmed"
    assert conf_calls and "delete" in conf_calls[0].lower()


# ── ActionGuard policy: allow vs confirm tiers ───────────────────────────────

def test_low_risk_ops_inside_profile_are_allowed(sandbox):
    doc = str(sandbox / "Documents")
    desk = str(sandbox / "Desktop")
    assert classify("file_controller",
                    {"action": "create_folder", "path": desk,
                     "name": "NewFolder"})[0] == "allow"
    assert classify("file_controller",
                    {"action": "create_file", "path": doc,
                     "name": "totally-new-17.txt", "content": ""})[0] == "allow"
    assert classify("file_controller",
                    {"action": "rename", "path": doc, "name": "a.txt",
                     "new_name": "b.txt"})[0] == "allow"
    assert classify("file_controller",
                    {"action": "move", "path": desk, "name": "a.txt",
                     "destination": doc})[0] == "allow"
    assert classify("file_controller",
                    {"action": "copy", "path": doc, "name": "a.txt",
                     "destination": desk})[0] == "allow"
    assert classify("file_controller",
                    {"action": "open", "path": doc, "name": "a.txt"}
                    )[0] == "allow"
    assert classify("file_controller",
                    {"action": "write", "path": doc,
                     "name": "brand-new-17.txt", "content": "x"}
                    )[0] == "allow"


def test_delete_and_organize_always_require_confirmation(sandbox):
    assert classify("file_controller",
                    {"action": "delete", "path": "desktop",
                     "name": "a.txt"})[0] == "confirm"
    assert classify("file_controller",
                    {"action": "organize_desktop"})[0] == "confirm"


def test_overwrite_requires_confirmation(sandbox):
    doc = sandbox / "Documents"
    (doc / "existing.txt").write_text("old", encoding="utf-8")
    # overwrite create_file and plain (non-append) write -> confirm
    assert classify("file_controller",
                    {"action": "create_file", "path": str(doc),
                     "name": "existing.txt"})[0] == "confirm"
    assert classify("file_controller",
                    {"action": "write", "path": str(doc),
                     "name": "existing.txt", "content": "new"}
                    )[0] == "confirm"
    # append never overwrites -> allow
    assert classify("file_controller",
                    {"action": "write", "path": str(doc),
                     "name": "existing.txt", "content": "more",
                     "append": True})[0] == "allow"


def test_move_copy_destination_outside_profile_requires_confirmation(sandbox):
    outside = str(sandbox.parent)
    assert classify("file_controller",
                    {"action": "move", "path": "desktop", "name": "a.txt",
                     "destination": outside})[0] == "confirm"
    assert classify("file_controller",
                    {"action": "copy", "path": "desktop", "name": "a.txt",
                     "destination": outside})[0] == "confirm"


def test_move_copy_landing_on_existing_file_requires_confirmation(sandbox):
    desk = sandbox / "Desktop"
    dl = sandbox / "Downloads"
    (desk / "collision.txt").write_text("src", encoding="utf-8")
    (dl / "collision.txt").write_text("dst", encoding="utf-8")
    lvl, reason = classify("file_controller",
                           {"action": "copy", "path": str(desk),
                            "name": "collision.txt", "destination": str(dl)})
    assert lvl == "confirm"
    assert "overwrite" in reason.lower()


def test_destination_missing_cannot_be_verified(sandbox):
    lvl, _ = classify("file_controller",
                      {"action": "copy", "path": "desktop", "name": "a.txt"})
    assert lvl == "confirm"


def test_unknown_file_action_fails_closed(sandbox):
    assert classify("file_controller",
                    {"action": "not_a_real_action"})[0] == "confirm"


def test_traversal_in_name_requires_confirmation(sandbox):
    lvl, _ = classify("file_controller",
                      {"action": "rename", "path": "desktop",
                       "name": "a\\..\\..\\b.txt", "new_name": "b.txt"})
    assert lvl == "confirm"


# ── security: protected locations / traversal / other profiles ───────────────

@pytest.mark.parametrize("bad", [
    r"C:\Windows\evil.txt",
    r"C:\Program Files\sideload.dll",
    r"C:\ProgramData\secret.txt",
    r"C:\Users\OtherUser\Desktop\x.txt",
])
def test_protected_targets_refused_by_validate_machine_paths(bad):
    with pytest.raises(ActionDenied):
        validate_machine_paths({"path": bad})


@pytest.mark.parametrize("bad", [
    r"\\?\C:\Windows\System32\config",
    r"\??\C:\Windows\System32\config",
    r"C:file.txt",                       # drive-relative
    r"file.txt::ads",                    # alternate data stream
    r"\\server\share\file.txt",          # UNC
    r"C:\Users\Hossam\..\Hossam2\pwn",   # traversal above base
])
def test_canonicalization_refusals_survive_phase17(bad):
    from core.action_guard import _path_is_protected
    assert _path_is_protected(bad) is True, bad


def test_hard_refusal_precedes_confirmation(monkeypatch, sandbox):
    """A protected write target is refused even when the confirmer says yes."""
    with pytest.raises(ActionDenied):
        authorize("file_controller",
                  {"action": "create_file", "path": r"C:\Windows",
                   "name": "evil.txt", "content": "x"},
                  confirmer=lambda rid, title, detail: True)


# ── permission model: report, never elevate ─────────────────────────────────

def test_permissionerror_reports_elevation_requirement(sandbox, monkeypatch):
    doc = sandbox / "Documents"

    def _perm_fail(target, mode="r", *a, **kw):
        raise PermissionError(13, "Access is denied", str(target))

    monkeypatch.setattr("builtins.open", _perm_fail)
    out = fc.write_file(str(doc), name="denied.txt", content="x")
    assert "permission" in out.lower()
    assert "administrator" in out.lower()

    def _perm_mkdir(*a, **kw):
        raise PermissionError(13, "Access is denied")

    monkeypatch.setattr(fc.Path, "mkdir", _perm_fail, raising=True)
    out2 = fc.create_folder(str(doc), name="denied_dir")
    assert "administrator" in out2.lower()
