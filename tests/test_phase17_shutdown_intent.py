"""Phase 17 — deterministic shutdown-intent tests.

Covers:
  * Arabic/English shutdown phrase recognition (incl. whitespace, case,
    punctuation, Arabic orthography variants)
  * false positives (object-carrying phrases like "اقفل chrome") never match
  * every user-input path routes a matched phrase into the EXISTING Phase
    13/14 teardown (``_request_shutdown`` / ``request_close_teardown``)
    exactly once, with no LLM/LLM-fallback involvement and no reconnect.

No microphone, no network, no live Gemini: the JarvisLive harness mocks
every external subsystem (see tests.test_shutdown_reconnect._build_jarvis).
"""

import threading

import pytest

import main as main_mod
from core.shutdown_intent import (
    SHUTDOWN_PHRASES,
    is_shutdown_phrase,
    normalize_utterance,
)

from tests.test_shutdown_reconnect import _build_jarvis

# ── pure phrase matching ──────────────────────────────────────────────────────

_MUST_MATCH_EN = [
    "shutdown yourself",
    "goodbye",
    "good bye",
    "GOODBYE",
    "Good Bye",
    "exit",
    "quit",
    "close yourself",
    "shut down",
    "shut  down",           # internal whitespace variance
    "shut down.",           # trailing punctuation
    "  bye  ",
    "EXIT",
    "stop jarvis",
    "close jarvis",
    "shutdown",
]

_MUST_MATCH_AR = [
    "اقفل نفسك",
    "أقفل نفسك",            # hamza-carrier variant
    "إقفل نفسك",
    "اغلق نفسك",
    "أغلق نفسك",
    "اقفل",                 # bare imperative (whole utterance)
    "اقفل.",                # trailing punctuation
    "اقفل   نفسك",           # multiple internal spaces
    "خلاص اقفل",
    "خلاص، اقفل",           # spoken-style comma break
    "مع السلامة",
    "مع السلامه",           # ta-marbuta variant
    "اخرج",
    "أخرج",                  # hamza variant
    "إنهاء",
    "انهاء",
]

_MUST_NOT_MATCH = [
    # application/window/file commands — NOT assistant shutdown
    "اقفل chrome",
    "اقفل Chrome",
    "اقفل الملف",
    "اقفل النافذة",
    "اقفل البرنامج",
    "اخرج من الملف",
    "close Chrome",
    "close chrome",
    "close this file",
    "close the window",
    "close",
    "exit code 0",
    "quit smoking",
    "shutting down",
    "shutting down the server",
    "خلاص",                  # preamble without the phrase
    "اقفلو",                 # different word
    "",
]

_MUST_MATCH = _MUST_MATCH_EN + _MUST_MATCH_AR


@pytest.mark.parametrize("phrase", _MUST_MATCH)
def test_phase17_required_phrases_shutdown(phrase):
    assert is_shutdown_phrase(phrase) is True, phrase


@pytest.mark.parametrize("phrase", _MUST_NOT_MATCH)
def test_phase17_false_positives_do_not_shutdown(phrase):
    assert is_shutdown_phrase(phrase) is False, phrase


def test_legacy_phase13_keywords_all_still_match():
    """Nothing that closed JARViS in Phase 13/14 may regress."""
    for phrase in (
        "close yourself", "shutdown", "shut down", "shut yourself down",
        "goodbye", "bye", "exit", "quit", "stop jarvis",
        "kapat kendini", "kapan", "güle güle",
        "اقفل نفسك", "أقفل نفسك", "إقفل نفسك",
        "اغلق نفسك", "أغلق نفسك", "إغلق نفسك",
    ):
        assert is_shutdown_phrase(phrase) is True, phrase


def test_bidi_marks_and_tatweel_do_not_break_matching():
    u = "\u202bاق\u200fفل \u0640نفسك\u202c"
    assert is_shutdown_phrase(u) is True


def test_pathological_input_is_not_shutdown():
    assert is_shutdown_phrase(None) is False
    assert is_shutdown_phrase(42) is False
    assert is_shutdown_phrase("x" * 2000) is False
    assert is_shutdown_phrase("") is False
    assert is_shutdown_phrase("   \u200f\u200e ") is False


def test_normalize_utterance_matches_both_sides():
    """The phrase table itself normalizes the same way as the utterance."""
    for phrase in SHUTDOWN_PHRASES:
        assert normalize_utterance(phrase), phrase


# ── every input path routes into the existing teardown ───────────────────────

def test_chat_text_shutdown_runs_existing_teardown(monkeypatch):
    jarvis, _ui = _build_jarvis(monkeypatch)
    force_calls: list = []
    monkeypatch.setattr(jarvis, "_force_exit", lambda: force_calls.append(1))

    jarvis._on_text_command("اقفل نفسك")

    assert jarvis._exit_event.is_set()
    # Existing Phase 13/14 contract: with no run()-watchdog active in this
    # harness, _request_shutdown force-exits immediately after the graceful
    # steps (summary persisted, exit event recorded).
    assert len(force_calls) == 1


def test_shut_down_variants_route_through_teardown(monkeypatch):
    jarvis, _ui = _build_jarvis(monkeypatch)
    monkeypatch.setattr(jarvis, "_force_exit", lambda: None)
    for text in ("exit", "مع السلامة", "خلاص اقفل", "exit"):
        jarvis._exit_event.clear()
        jarvis._on_text_command(text)
        assert jarvis._exit_event.is_set(), text


def test_shutdown_persists_summary_exactly_once(monkeypatch):
    """Repeated shutdown requests must not persist the summary twice."""
    jarvis, _ui = _build_jarvis(monkeypatch)
    monkeypatch.setattr(jarvis, "_force_exit", lambda: None)
    saved: list = []
    monkeypatch.setattr(main_mod, "save_session_summary",
                        lambda summary, lang: saved.append(summary))
    jarvis._session_log = ["User: hi", "JARViS: hello", "User: bye", "JARViS: later"]

    jarvis._request_shutdown()
    jarvis._request_shutdown()          # duplicate request is a no-op
    jarvis.request_close_teardown()     # window close racing the voice command

    assert jarvis._exit_event.is_set()
    assert len(saved) == 1
    assert jarvis._session_log == []    # consumed exactly once


def test_local_voice_shutdown_skips_llm_pipeline(monkeypatch):
    """Wake-word/PTT shutdown must never reach pipeline.process_input."""
    jarvis, _ui = _build_jarvis(monkeypatch)
    monkeypatch.setattr(jarvis, "_force_exit", lambda: None)

    def _boom(text):
        raise AssertionError("LLM pipeline must not run for a shutdown phrase")

    monkeypatch.setattr(jarvis.pipeline, "process_input", _boom)
    jarvis._handle_local_transcript("مع السلامة")

    assert jarvis._exit_event.is_set()


def test_non_shutdown_phrase_reaches_pipeline(monkeypatch):
    """Object-carrying phrases stay conversational (no shutdown)."""
    jarvis, _ui = _build_jarvis(monkeypatch)
    monkeypatch.setattr(jarvis, "_force_exit", lambda: None)
    reached: list = []

    def _pi(text):
        reached.append(text)
        return "Sure."

    monkeypatch.setattr(jarvis.pipeline, "process_input", _pi)
    monkeypatch.setattr(jarvis, "_speak_local", lambda text: None)
    jarvis._handle_local_transcript("اقفل chrome")

    assert not jarvis._exit_event.is_set()
    assert reached == ["اقفل chrome"]


def test_dashboard_text_shutdown_uses_shared_teardown(monkeypatch):
    """The dashboard branch must reuse _request_shutdown (single teardown)."""
    import asyncio
    jarvis, _ui = _build_jarvis(monkeypatch)
    monkeypatch.setattr(jarvis, "_force_exit", lambda: None)
    shutdowns: list = []
    monkeypatch.setattr(jarvis, "_request_shutdown",
                        lambda: shutdowns.append(1))

    queue: asyncio.Queue = asyncio.Queue()
    queue.put_nowait("exit")

    fake_dash = type("FakeDashboard", (), {"_command_queue": queue})()
    jarvis._dashboard = fake_dash

    async def _drive():
        task = asyncio.create_task(jarvis._process_dashboard_commands())
        await asyncio.sleep(0.15)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass

    asyncio.run(_drive())

    assert shutdowns == [1]
    jarvis._dashboard = None


def test_is_shutdown_command_delegates(monkeypatch):
    """The JarvisLive matcher is the module-level deterministic matcher."""
    jarvis, _ui = _build_jarvis(monkeypatch)
    assert jarvis._is_shutdown_command(" Bye ") is True
    assert jarvis._is_shutdown_command("اقفل ) نفسك") is True
    assert jarvis._is_shutdown_command("اقفل النافذة") is False
