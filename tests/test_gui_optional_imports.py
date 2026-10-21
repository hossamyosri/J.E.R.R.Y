"""Regression tests for the headless-GUI optional-import fix.

The desktop-action modules treat ``pyautogui`` as an *optional* dependency
(module-level ``_PYAUTOGUI`` flag with runtime graceful degradation).  On
headless Linux (the CI runner) ``import pyautogui`` raises
``KeyError: 'DISPLAY'`` via ``mouseinfo`` — not an ``ImportError`` — which
previously killed ``import main`` and therefore the whole pytest collection.

These tests re-import each guarded module in a fresh state *without* a
display environment and assert the modules import cleanly with
``_PYAUTOGUI`` set to ``False``.  They are Linux-only because on Windows the
``DISPLAY`` variable is never consulted by pyautogui/mouseinfo.
"""

import importlib
import sys

import pytest

# Modules whose PyAutoGUI import guard must degrade without a display.
GUI_OPTIONAL_MODULES = [
    "actions.send_message",
    "actions.computer_settings",
    "actions.youtube_video",
    "actions.desktop",
    "actions.computer_control",
]

pytestmark = pytest.mark.skipif(
    sys.platform != "linux",
    reason="headless-DISPLAY import failure only occurs on Linux",
)


@pytest.fixture
def fresh_import_state(monkeypatch):
    """Remove DISPLAY and any cached copies of the five modules.

    Restores both ``sys.modules`` and the environment afterwards so other
    tests see exactly the state they are written against.
    """
    monkeypatch.delenv("DISPLAY", raising=False)

    names = GUI_OPTIONAL_MODULES + ["actions"]
    saved = {name: sys.modules.get(name) for name in names}
    for name in names:
        sys.modules.pop(name, None)

    yield

    for name, module in saved.items():
        if module is not None:
            sys.modules[name] = module
        else:
            sys.modules.pop(name, None)


@pytest.mark.parametrize("module_name", GUI_OPTIONAL_MODULES)
def test_import_succeeds_without_display(module_name, fresh_import_state):
    mod = importlib.import_module(module_name)
    assert getattr(mod, "_PYAUTOGUI") is False


def test_send_message_degrades_friendly(fresh_import_state):
    mod = importlib.import_module("actions.send_message")
    result = mod.send_message(
        {"receiver": "someone", "message_text": "hello", "platform": "telegram"}
    )
    assert result == "PyAutoGUI is not installed — cannot control the desktop."
