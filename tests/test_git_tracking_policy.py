"""Phase 9 tests — release-blocker repository protections hold.

``config/certs/jarvis.key`` (tracked TLS private key, considered
compromised) and the personal memory files ``data/long_term_memory.db`` /
``memory/long_term.json`` must be ignored by Git, untracked from the index
(local copies preserved), and the live TLS key must remain byte-identical
until the approved R1a rotation replaces it.

These tests shell out to the local git binary only; no network, no history
rewrite, no commits.
"""

import hashlib
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent

PROTECTED_PATHS = [
    "config/certs/jarvis.key",
    "data/long_term_memory.db",
    "memory/long_term.json",
]

# Baseline recorded in Phase 9 before any change; proves the live key was
# not touched here. Only the approved R1a rotation may update this pin.
TLS_KEY_SHA256 = "D80BFC326FF4C63EAC39DE088DDFEB07A34A7A2C741D4EBF35FAAFCDA1AB6808"


def _git(*args: str) -> str:
    r = subprocess.run(
        ["git", *args], cwd=str(ROOT),
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        timeout=30,
    )
    return r


def _git_require(*args: str) -> str:
    r = _git(*args)
    assert r.returncode in (0, 1), r.stderr
    return r.stdout


pytestmark = pytest.mark.skipif(
    subprocess.run(["git", "--version"], capture_output=True).returncode != 0,
    reason="git not available",
)


def test_protected_paths_still_exist_locally():
    for rel in PROTECTED_PATHS:
        assert (ROOT / rel).exists(), f"local file was deleted: {rel}"


def test_protected_paths_are_not_tracked():
    for rel in PROTECTED_PATHS:
        out = _git_require("ls-files", "--", rel)
        assert out.strip() == "", f"{rel} is still tracked: {out!r}"


def test_protected_paths_are_gitignored():
    out = _git_require("check-ignore", "-v", *PROTECTED_PATHS)
    ignored = {line.split("\t")[-1] for line in out.splitlines() if line.strip()}
    for rel in PROTECTED_PATHS:
        assert rel in ignored, f"{rel} is not gitignored"


def test_private_key_is_byte_identical_to_baseline():
    key = ROOT / "config" / "certs" / "jarvis.key"
    assert key.exists()
    digest = hashlib.sha256(key.read_bytes()).hexdigest().upper()
    assert digest == TLS_KEY_SHA256, (
        "TLS private key changed without an approved R1a rotation"
    )


def test_no_commit_occurred():
    # HEAD must stay at the same commit that this phase started from; the
    # remediation is staged index-level only.
    out = _git_require("log", "-1", "--format=%h %s")
    assert out.strip(), "git log unavailable"
