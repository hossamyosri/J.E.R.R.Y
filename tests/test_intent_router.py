"""Tests for core.intent_router — the pre-LLM fast path.

Confirms that known phrases route to a SkillResult instantly (LLM never
called), unknown phrases fall through to the LLM unchanged, and the whole
behaviour is driven by the YAML config (no code changes needed).
"""

import logging

import pytest

from core.intent_router import IntentRouter
from core.pipeline import Pipeline, State
from core.skills.base import Skill
from core.skills.registry import SkillRegistry

_BASE_YAML = """\
default_saved_ms: 600
intents:
  - name: time
    builtin: time
    patterns:
      - "what('| i)s the time"
      - "what time is it"
    response: "The time is {time}."
  - name: mute
    action: mute
    patterns:
      - '\\b(?:mute|silence)(?: yourself)?\\b'
    response: "Okay, muted."
  - name: open_app
    action: open_app
    patterns:
      - '\\b(?:open|launch) (?:the )?(?P<app>[\\w .&()-]+?)\\s*$'
    response: "Opening {app}."
"""


@pytest.fixture
def router(tmp_path):
    path = tmp_path / "intents.yaml"
    path.write_text(_BASE_YAML, encoding="utf-8")
    return IntentRouter(config_path=path)


class TestRouting:
    def test_known_phrase_returns_skill_result(self, router):
        result = router.route("what time is it")
        assert result is not None
        assert result.handled is True
        assert result.success is True
        assert result.response.startswith("The time is ")

    def test_known_phrase_exposes_action(self, router):
        result = router.route("please mute")
        assert result is not None
        assert result.data["intent"] == "mute"
        assert result.data["action"] == "mute"
        assert result.data["pattern"] is not None

    def test_capture_group_filled_into_template(self, router):
        result = router.route("open spotify")
        assert result is not None
        assert result.response == "Opening spotify."

    def test_unknown_phrase_falls_through_to_llm(self, router):
        assert router.route("what is the meaning of life?") is None

    def test_matching_is_case_insensitive(self, router):
        assert router.route("WHAT TIME IS IT") is not None
        assert router.route("Open NOTEPAD") is not None

    def test_empty_and_blank_input_fall_through(self, router):
        assert router.route("") is None
        assert router.route("   ") is None
        assert router.route(None) is None

    def test_builtin_time_produces_a_real_value(self, router):
        result = router.route("what time is it")
        assert result is not None
        assert ":" in result.response
        assert result.response != "The time is ."


class TestConfigDriven:
    def test_new_intent_added_via_yaml_only(self, tmp_path):
        path = tmp_path / "intents.yaml"
        path.write_text(
            "intents:\n"
            "  - name: weather\n"
            "    patterns:\n"
            "      - 'weather'\n"
            "    response: 'Weather checked.'\n",
            encoding="utf-8",
        )
        router = IntentRouter(config_path=path)

        result = router.route("what's the weather like?")
        assert result is not None
        assert result.response == "Weather checked."

    def test_disabled_intent_falls_through(self, tmp_path):
        path = tmp_path / "intents.yaml"
        path.write_text(
            "intents:\n"
            "  - name: mute\n"
            "    enabled: false\n"
            "    patterns:\n"
            "      - 'mute'\n"
            "    response: 'ok'\n",
            encoding="utf-8",
        )
        router = IntentRouter(config_path=path)

        assert router.route("please mute") is None

    def test_missing_config_router_routes_nothing(self, tmp_path):
        router = IntentRouter(config_path=tmp_path / "does_not_exist.yaml")
        assert len(router) == 0
        assert router.route("anything at all") is None

    def test_malformed_pattern_is_skipped_without_crash(self, tmp_path):
        path = tmp_path / "intents.yaml"
        path.write_text(
            "intents:\n"
            "  - name: broken\n"
            "    patterns:\n"
            "      - '[unclosed'\n"
            "  - name: fine\n"
            "    patterns:\n"
            "      - 'hello'\n"
            "    response: 'hi'\n",
            encoding="utf-8",
        )
        router = IntentRouter(config_path=path)
        assert [i.name for i in router.intents] == ["fine"]
        assert router.route("say hello") is not None


class TestLoggingAndStats:
    def test_routed_command_is_logged_with_pattern_and_saved_ms(self, router, caplog):
        with caplog.at_level(logging.INFO, logger="core.intent_router"):
            router.route("what time is it")

        routed = [
            r.getMessage() for r in caplog.records
            if r.getMessage().startswith("Intent routed:")
        ]
        assert routed, "no 'Intent routed' log line produced"
        assert "mute" in routed[0] or "time" in routed[0]
        assert "saved_estimate=" in routed[0]
        assert "600ms" in routed[0]

    def test_unmatched_input_is_not_logged_as_routed(self, router, caplog):
        with caplog.at_level(logging.INFO, logger="core.intent_router"):
            router.route("tell me a story")

        assert not any(
            r.getMessage().startswith("Intent routed:") for r in caplog.records
        )

    def test_stats_accumulate_for_tuning(self, router):
        router.route("what time is it")
        router.route("what time is it")
        router.route("please mute")
        router.route("nothing relevant here")

        stats = router.stats
        assert stats["routed"] == 3
        assert stats["fallthrough"] == 1
        assert stats["saved_ms"] == 2 * 600 + 1 * 600
        assert stats["by_intent"] == {"time": 2, "mute": 1}

    def test_reload_picks_up_config_changes(self, tmp_path):
        path = tmp_path / "intents.yaml"
        path.write_text(
            "intents:\n"
            "  - name: alpha\n"
            "    patterns:\n"
            "      - 'alpha'\n"
            "    response: 'a'\n",
            encoding="utf-8",
        )
        router = IntentRouter(config_path=path)
        assert router.route("alpha time") is not None
        assert router.route("beta time") is None

        path.write_text(
            "intents:\n"
            "  - name: beta\n"
            "    patterns:\n"
            "      - 'beta'\n"
            "    response: 'b'\n",
            encoding="utf-8",
        )
        router.reload()
        assert router.route("alpha time") is None
        assert router.route("beta time") is not None


class _LlmTracker:
    """Records calls so the fallback-to-LLM path can be asserted."""

    def __init__(self):
        self.calls = []

    def __call__(self, text):
        self.calls.append(text)
        return f"llm says: {text}"


class TestPipelineIntegration:
    def _pipeline(self, router, tracker):
        return Pipeline(
            skills=SkillRegistry(load=False),
            intent_router=router,
            fallback_llm=tracker,
        )

    def test_routed_command_bypasses_llm(self, router):
        tracker = _LlmTracker()
        p = self._pipeline(router, tracker)
        p.start()

        reply = p.process_input("what time is it")

        assert tracker.calls == []
        assert reply.startswith("The time is ")
        assert p.sm.state == State.LISTENING

    def test_unknown_phrase_falls_through_to_llm_unchanged(self, router):
        tracker = _LlmTracker()
        p = self._pipeline(router, tracker)
        p.start()

        reply = p.process_input("write me a poem about space")

        assert tracker.calls == ["write me a poem about space"]
        assert reply == "llm says: write me a poem about space"
        assert p.sm.state == State.LISTENING

    def test_router_wins_over_skills(self, router):
        class _NeverSkill(Skill):
            name = "never"
            description = "Must not run when the router handles the input."
            trigger_patterns = Skill.keyword_patterns("time")

            def execute(self, context):
                raise AssertionError("skill must not run when router handles input")

        registry = SkillRegistry(load=False)
        registry.register(_NeverSkill())
        tracker = _LlmTracker()

        p = Pipeline(skills=registry, intent_router=router, fallback_llm=tracker)
        p.start()
        reply = p.process_input("what time is it")

        assert "time" in reply
        assert tracker.calls == []

    def test_default_pipeline_uses_shipped_config(self):
        tracker = _LlmTracker()
        p = Pipeline(skills=SkillRegistry(load=False), fallback_llm=tracker)
        p.start()

        reply = p.process_input("what time is it")

        assert tracker.calls == []
        assert "time" in reply.lower()


class _ActionSpy:
    """Records ``(action_id, data)`` calls passed to the injected dispatcher."""

    def __init__(self):
        self.calls = []
        self.note = ""

    def __call__(self, action_id, data):
        self.calls.append((action_id, dict(data)))
        return self.note


class TestActionIntentsExecuteSideEffects:
    """Regression tests: action-bearing intents must *execute*, not just reply.

    The intent router previously claimed action-bearing commands (open_app,
    mute, volume_up, sleep, ...) and returned only a canned text reply — the
    real side effect never ran.  These tests pin the fix: the router's match
    is handed off to a real executor (a skill, or the injected action
    dispatcher) and the canned text is never used to fake a side effect.
    """

    def test_mute_intent_invokes_action_dispatcher(self, router):
        dispatcher = _ActionSpy()
        dispatcher.note = "Okay, I am muted."
        tracker = _LlmTracker()
        p = Pipeline(
            skills=SkillRegistry(load=False),
            intent_router=router,
            fallback_llm=tracker,
            action_dispatcher=dispatcher,
        )
        p.start()

        reply = p.process_input("please mute")

        assert len(dispatcher.calls) == 1
        action_id, data = dispatcher.calls[0]
        assert action_id == "mute"
        assert data["intent"] == "mute"
        assert data["has_action"] is True
        assert reply == "Okay, I am muted."  # dispatcher's note is the reply
        assert tracker.calls == []           # LLM never called

    def test_captured_groups_reach_the_dispatcher(self, router):
        dispatcher = _ActionSpy()
        p = Pipeline(
            skills=SkillRegistry(load=False),
            intent_router=router,
            fallback_llm=_LlmTracker(),
            action_dispatcher=dispatcher,
        )
        p.start()

        p.process_input("open notepad")

        assert len(dispatcher.calls) == 1
        assert dispatcher.calls[0][0] == "open_app"
        assert dispatcher.calls[0][1]["app"] == "notepad"

    def test_action_intent_without_executor_keeps_canned_reply(self, router):
        tracker = _LlmTracker()
        p = Pipeline(
            skills=SkillRegistry(load=False),
            intent_router=router,
            fallback_llm=tracker,
        )
        p.start()

        reply = p.process_input("please mute")

        # Degraded fallback: no skill matched and no dispatcher was wired, so
        # the canned text is still returned — but the LLM is NOT invoked.
        assert reply == "Okay, muted."
        assert tracker.calls == []

    def test_open_app_goes_through_real_skill_not_canned_text(self, router, monkeypatch):
        import skills.open_app_skill as oas

        opened = []

        def fake_open_app(parameters=None):
            opened.append((parameters or {}).get("app_name"))
            return f"Opened {(parameters or {}).get('app_name')}."

        monkeypatch.setattr(oas, "_open_app", fake_open_app)

        registry = SkillRegistry(load=False)
        registry.register(oas.OpenAppSkill())
        dispatcher = _ActionSpy()
        tracker = _LlmTracker()
        p = Pipeline(
            skills=registry,
            intent_router=router,
            fallback_llm=tracker,
            action_dispatcher=dispatcher,
        )
        p.start()

        reply = p.process_input("open notepad")

        assert opened == ["notepad"]      # the app-opening mechanism ran
        assert "notepad" in reply         # the skill's real response is used
        assert dispatcher.calls == []     # skill handled it, dispatcher skipped
        assert tracker.calls == []        # LLM never called
