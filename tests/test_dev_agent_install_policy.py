"""Phase 9 tests — MED-6: dev-agent install policy is explicit-only.

A missing package detected in run output must never trigger pip by itself.
Installation happens only through the same explicit opt-in gate as
``_install_dependencies``: ``install_packages=yes`` (or the trusted
``MARKL_DEV_DEPENDENCIES=1`` environment override).

No real pip/network/LLM activity: subprocess calls are faked.
"""

import ast
import inspect
import sys
from pathlib import Path

import pytest

from actions import dev_agent as da


_MISSING_MODULE_OUTPUT = (
    "Traceback (most recent call last):\n"
    '  File "main.py", line 1, in <module>\n'
    "ModuleNotFoundError: No module named 'sklearn'\n"
)


class _NeverSubprocess:
    """subprocess stand-in that fails the test if ever invoked."""

    def run(self, *a, **k):
        raise AssertionError(
            "subprocess was invoked without explicit opt-in: %r %r" % (a, k)
        )


class _FakeSubprocess:
    """subprocess.run recorder for the controlled (opted-in) path."""

    def __init__(self):
        self.calls = []

    def run(self, args, **k):
        self.calls.append(args)
        return type("R", (), {"returncode": 0, "stdout": "", "stderr": ""})


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv("MARKL_DEV_DEPENDENCIES", raising=False)


# ── 1. missing package must NOT trigger pip automatically ────────────────

def test_missing_package_does_not_trigger_pip(monkeypatch, tmp_path):
    monkeypatch.setattr(da, "subprocess", _NeverSubprocess())
    assert da._try_auto_install(_MISSING_MODULE_OUTPUT, tmp_path) is False


def test_default_call_is_fail_closed(monkeypatch, tmp_path):
    monkeypatch.setattr(da, "subprocess", _NeverSubprocess())
    output = 'ImportError: No module named "requests"'
    assert da._try_auto_install(output, tmp_path, allow=False) is False


def test_non_dependency_output_is_noop(monkeypatch, tmp_path):
    monkeypatch.setattr(da, "subprocess", _NeverSubprocess())
    assert da._try_auto_install("some other failure", tmp_path, allow=True) is False
    assert da._try_auto_install("", tmp_path, allow=True) is False


# ── 2. explicit opt-in still follows the controlled path ─────────────────

def test_explicit_allow_installs_via_controlled_path(monkeypatch, tmp_path):
    fake = _FakeSubprocess()
    monkeypatch.setattr(da, "subprocess", fake)
    r = da._try_auto_install(_MISSING_MODULE_OUTPUT, tmp_path, allow=True)
    assert r is True
    assert fake.calls, "explicit opt-in must route through subprocess"
    assert fake.calls[0] == [sys.executable, "-m", "pip", "install", "sklearn"]


def test_env_override_routes_to_controlled_path(monkeypatch, tmp_path):
    fake = _FakeSubprocess()
    monkeypatch.setattr(da, "subprocess", fake)
    monkeypatch.setenv("MARKL_DEV_DEPENDENCIES", "1")
    assert da._try_auto_install(_MISSING_MODULE_OUTPUT, tmp_path,
                                allow=False) is True
    assert fake.calls, "trusted env override must route through subprocess"


def test_install_dependencies_still_gated(monkeypatch, tmp_path):
    # Pre-existing explicit-only gate must remain intact (regression).
    monkeypatch.setattr(da, "subprocess", _NeverSubprocess())
    out = da._install_dependencies(["not-installed-pkg"], tmp_path, allow=False)
    assert "skipped" in out.lower()


# ── 3. the build loop must forward the explicit flag ─────────────────────

def test_build_loop_passes_allow_install_through():
    # Cheap, dependency-free wiring check: the fix loop must pass
    # allow_install to _try_auto_install — a silent regression there
    # re-opens implicit installs on dependency errors.
    src = inspect.getsource(da._build_project)
    assert "_try_auto_install(" in src
    i = src.find("_try_auto_install(")
    call_block = src[i:i + 200]
    assert "allow=allow_install" in call_block, call_block


# ── 4. no hidden un-gated pip path in the dev-agent module ───────────────

def test_no_ungated_pip_install_path_in_module():
    tree = ast.parse(Path(da.__file__).read_text(encoding="utf-8"))
    gated = {"_try_auto_install", "_install_dependencies"}
    offenders = []
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name not in gated:
            for sub in ast.walk(node):
                if (isinstance(sub, ast.Constant) and isinstance(sub.value, str)
                        and "pip install" in sub.value.lower()):
                    offenders.append(node.name)
    assert not offenders, offenders
