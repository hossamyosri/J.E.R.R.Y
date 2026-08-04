"""Tests for core.capabilities — runtime capability discovery.

Confirms the spoken/visual capability summary reflects the ACTUALLY
registered skills, intents and gestures at call time (never a hardcoded
list): add a fake skill/intent/gesture and it shows up; disable or drop one
and it disappears.  Also exercises the "what can you do" intent through the
pipeline so the wired action dispatcher produces the dynamic reply.
"""

import pytest

from core.capabilities import describe_capabilities, gather_capabilities
from core.intent_router import IntentRouter
from core.pipeline import Pipeline, State
from core.skills.base import Skill, SkillContext, SkillResult
from core.skills.registry import SkillRegistry
from core.vision.gesture_actions import GestureActionMapper


class FakeSkill(Skill):
    required_config_keys = ()
    required_packages = ()

    def __init__(self, name, description):
        super().__init__()
        self.name = name
        self.description = description

    def execute(self, context: SkillContext) -> SkillResult:
        return SkillResult(success=True, response="ok")


class FakeIntent:
    enabled = True

    def __init__(self, name, action):
        self.name = name
        self.action = action


class FakeGesture:
    enabled = True

    def __init__(self, name, label, action):
        self.name = name
        self.label = label
        self.action = action


def _fake_sources():
    src = {
        "skills": [
            FakeSkill("open_app", "Opens applications."),
            FakeSkill("system_info", "Reports CPU and RAM usage."),
            FakeSkill("secret_skill", "Hidden."),  # disabled below
        ],
        "intents": [
            FakeIntent("volume_up", "volume_up"),
            FakeIntent("mute", "mute"),
            FakeIntent("greeting", None),          # no action -> not a command
            FakeIntent("time", "time"),            # named nicety -> skipped
            FakeIntent("sleep", "sleep"),
        ],
        "gestures": [
            FakeGesture("pinch", "WAKE", "wake"),
            FakeGesture("spread", "MUTE", "mute_toggle"),
        ],
    }
    src["skills"][2].enabled = False
    return src


def _disable(*objs):
    for obj in objs:
        obj.enabled = False


class TestGatherCapabilities:
    def test_returns_grouped_categories(self):
        src = _fake_sources()
        data = gather_capabilities(**src)
        assert {k: [n for n, _ in v] for k, v in data.items()} == {
            "skills": ["open_app", "system_info"],
            "commands": ["volume_up", "mute", "sleep"],
            "gestures": ["pinch", "spread"],
        }

    def test_pure_text_and_nicety_intents_skipped(self):
        data = gather_capabilities(intents=_fake_sources()["intents"])
        names = [n for n, _ in data["commands"]]
        assert "greeting" not in names
        assert "time" not in names
        assert "date" not in names
        assert "volume_up" in names

    def test_disabled_items_excluded(self):
        src = _fake_sources()
        _disable(src["skills"][2], src["intents"][1], src["gestures"][1])
        data = gather_capabilities(**src)
        assert [n for n, _ in data["skills"]] == ["open_app", "system_info"]
        assert "mute" not in [n for n, _ in data["commands"]]
        assert "spread" not in [n for n, _ in data["gestures"]]

    def test_accepts_live_registry_objects(self):
        registry = SkillRegistry(load=False)
        registry.register(FakeSkill("open_app", "Opens applications."))
        data = gather_capabilities(
            skills=registry,
            intents=IntentRouter(),
            gestures=GestureActionMapper(),
        )
        assert [n for n, _ in data["skills"]] == ["open_app"]
        assert [n for n, _ in data["commands"]]  # real intents loaded from YAML
        assert [n for n, _ in data["gestures"]]  # real gestures loaded from YAML


class TestDescribeCapabilities:
    def test_fake_items_appear_in_output(self):
        src = _fake_sources()
        text = describe_capabilities(**src)
        assert "Things I can do" in text
        assert "Opens applications" in text
        assert "Reports CPU and RAM usage" in text
        assert "Commands you can say" in text
        assert "volume up" in text
        assert "Gestures" in text
        assert "pinch to wake" in text
        assert "spread to mute" in text

    def test_disabled_item_removed_from_output(self):
        src = _fake_sources()
        _disable(src["gestures"][0])
        text = describe_capabilities(**src)
        assert "pinch" not in text
        assert "spread to mute" in text

    def test_reflects_actual_config_registries(self):
        """With no args the summary comes from the shipped YAML config."""
        text = describe_capabilities()
        assert "Things I can do" in text
        assert "Commands you can say" in text
        assert "volume up" in text
        assert "Gestures" in text
        assert "pinch to wake" in text

    def test_empty_inputs(self):
        text = describe_capabilities(skills=[], intents=[], gestures=[])
        assert "no capabilities" in text


class TestPipelineWiring:
    def test_what_can_you_do_routes_to_dynamic_reply(self):
        """The describe_capabilities intent is action-bearing: the pipeline
        asks the injected dispatcher, whose reply IS the live summary."""
        dispatched = []
        pipeline = Pipeline(
            skills=SkillRegistry(load=False),
            intent_router=IntentRouter(),
            action_dispatcher=lambda action_id, data: (
                dispatched.append(action_id) or describe_capabilities()
            ),
        )
        reply = pipeline.process_input("what can you do")
        assert dispatched == ["describe_capabilities"]
        assert reply == describe_capabilities()
        assert pipeline.sm.state is State.LISTENING

    def test_list_commands_phrase_also_matches(self):
        pipeline = Pipeline(
            skills=SkillRegistry(load=False),
            intent_router=IntentRouter(),
            action_dispatcher=lambda action_id, data: action_id,
        )
        reply = pipeline.process_input("list commands")
        assert reply == "describe_capabilities"

    def test_intent_is_action_bearing(self):
        result = IntentRouter().route("help me")
        assert result is not None
        assert result.data["has_action"] is True
        assert result.data["action"] == "describe_capabilities"
