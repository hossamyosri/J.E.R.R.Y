"""Tests for core.vision.gesture_actions — YAML mapping, cooldown, dispatch."""

import time
from pathlib import Path

from core.pipeline import State, StateMachine
from core.skills.base import SkillResult
from core.vision.gesture_actions import (
    DEFAULT_CONFIG_PATH,
    GestureAction,
    GestureActionMapper,
    dispatch_action,
    execute_result,
)


class _FakeClock:
    """Deterministic monotonic clock for cooldown tests."""

    def __init__(self, start: float = 0.0):
        self.now = start

    def __call__(self) -> float:
        return self.now


class _Gesture:
    """Minimal stand-in for actions.gesture_controller.Gesture enum."""

    def __init__(self, name: str, value: str):
        self.name = name
        self.value = value


def _write_yaml(path: Path, body: str) -> Path:
    path.write_text(body, encoding="utf-8")
    return path


class TestMappingLoad:
    def test_default_config_loaded(self):
        mapper = GestureActionMapper()
        assert len(mapper) >= 1
        spread = mapper.get("spread")
        assert spread is not None and spread.action == "mute_toggle"
        left = mapper.get("swipe_left")
        assert left is not None and left.action == "view_prev"
        right = mapper.get("swipe_right")
        assert right is not None and right.action == "view_next"
        thumbs = mapper.get("thumbs_up")
        assert thumbs is not None and thumbs.action == "confirm"

    def test_default_config_path_exists(self):
        assert DEFAULT_CONFIG_PATH.exists()

    def test_missing_config_is_graceful(self):
        mapper = GestureActionMapper(config_path="nope.yaml")
        assert len(mapper) == 0
        assert mapper.handle("spread") is None

    def test_malformed_config_is_graceful(self):
        path = _write_yaml(
            Path(__file__).parent / "_tmp_bad.yaml",
            "not: [valid, yaml\n  oops",
        )
        try:
            mapper = GestureActionMapper(config_path=path)
            assert len(mapper) == 0
            assert mapper.handle("spread") is None
        finally:
            path.unlink(missing_ok=True)

    def test_config_driven_mapping(self):
        path = _write_yaml(
            Path(__file__).parent / "_tmp_cfg.yaml",
            """
            default_cooldown: 0.7
            aliases:
              open_palm: spread
            gestures:
              spread:
                action: mute_toggle
                label: MUTE
                cooldown: 0.2
              wave:
                action: volume_up
                enabled: false
              point:
                action: confirm
                params:
                  source: camera
            """,
        )
        try:
            mapper = GestureActionMapper(config_path=path, default_cooldown=0.5)
            assert mapper.default_cooldown == 0.7  # YAML overrides ctor default
            spread = mapper.get("spread")
            assert spread is not None and spread.cooldown == 0.2
            wave = mapper.get("wave")
            assert wave is not None and wave.action == "volume_up"
            assert wave.enabled is False
            point = mapper.get("point")
            assert point is not None and point.params == {"source": "camera"}
        finally:
            path.unlink(missing_ok=True)


class TestNameNormalization:
    def test_lowercases_and_underscores(self):
        assert GestureActionMapper.normalize("Swipe_Left") == "swipe_left"
        assert GestureActionMapper.normalize("SPREAD") == "spread"
        assert GestureActionMapper.normalize("") == ""
        assert GestureActionMapper.normalize(None) == ""

    def test_enum_style_value(self):
        g = _Gesture("SPREAD", "spread")
        assert GestureActionMapper.normalize(g) == "spread"
        assert GestureActionMapper.normalize("Gesture.PINCH") == "gesture.pinch"

    def test_alias_resolution(self):
        mapper = GestureActionMapper()
        assert mapper.resolve("open_palm") == "spread"
        palm = mapper.get("open_palm")
        assert palm is not None and palm.action == "mute_toggle"

    def test_unknown_resolves_to_itself(self):
        mapper = GestureActionMapper()
        assert mapper.resolve("blah") == "blah"
        assert mapper.get("blah") is None


class TestHandle:
    def test_returns_skill_result(self):
        mapper = GestureActionMapper()
        result = mapper.handle("spread")
        assert result is not None
        assert isinstance(result, SkillResult)
        assert result.success is True
        assert result.data["action"] == "mute_toggle"
        assert result.data["gesture"] == "spread"
        assert result.data["hud_text"]

    def test_unknown_returns_none(self):
        mapper = GestureActionMapper()
        assert mapper.handle("karate_chop") is None

    def test_disabled_returns_none(self):
        path = _write_yaml(
            Path(__file__).parent / "_tmp_disabled.yaml",
            """
            gestures:
              grab:
                action: sleep
                enabled: false
            """,
        )
        try:
            mapper = GestureActionMapper(config_path=path)
            assert mapper.handle("grab") is None
        finally:
            path.unlink(missing_ok=True)

    def test_raw_data_passed_through(self):
        mapper = GestureActionMapper()
        result = mapper.handle("point", {"x": 10, "y": 20})
        assert result is not None
        assert result.data["raw"] == {"x": 10, "y": 20}


class TestCooldown:
    def test_repeat_suppressed_within_cooldown(self):
        clock = _FakeClock(0.0)
        mapper = GestureActionMapper(
            config_path=Path(__file__).parent.parent / "config" / "gestures.yaml",
            clock=clock,
        )
        assert mapper.handle("spread") is not None
        assert mapper.is_cooling_down("spread") is True
        clock.now += 0.5  # inside 1.5s cooldown
        assert mapper.handle("spread") is None

    def test_fires_again_after_cooldown(self):
        clock = _FakeClock(0.0)
        mapper = GestureActionMapper(clock=clock)
        assert mapper.handle("spread") is not None
        clock.now += 2.0
        assert mapper.handle("spread") is not None
        assert mapper.trigger_counts["spread"] == 2

    def test_cooldown_is_per_gesture(self):
        clock = _FakeClock(0.0)
        mapper = GestureActionMapper(clock=clock)
        assert mapper.handle("spread") is not None
        assert mapper.handle("pinch") is not None  # different gesture, not blocked

    def test_clear_cooldowns(self):
        clock = _FakeClock(0.0)
        mapper = GestureActionMapper(clock=clock)
        mapper.handle("spread")
        assert mapper.is_cooling_down("spread")
        mapper.clear_cooldowns()
        assert not mapper.is_cooling_down("spread")
        assert mapper.handle("spread") is not None

    def test_alias_shares_cooldown_with_canonical(self):
        clock = _FakeClock(0.0)
        mapper = GestureActionMapper(clock=clock)
        mapper.handle("spread")
        clock.now += 0.2
        assert mapper.handle("open_palm") is None  # alias → same entry

    def test_zero_cooldown_allows_repeats(self):
        clock = _FakeClock(0.0)
        path = _write_yaml(
            Path(__file__).parent / "_tmp_zc.yaml",
            """
            gestures:
              pinch:
                action: wake
                cooldown: 0
            """,
        )
        try:
            mapper = GestureActionMapper(config_path=path, clock=clock)
            assert mapper.handle("pinch") is not None
            assert mapper.handle("pinch") is not None
        finally:
            path.unlink(missing_ok=True)


class TestDispatch:
    def test_wake_transition(self):
        sm = StateMachine()
        note = dispatch_action("wake", {"sm": sm})
        assert note == "Wake"
        assert sm.state is State.LISTENING

    def test_sleep_transition(self):
        sm = StateMachine()
        sm.transition(State.LISTENING)
        assert dispatch_action("sleep", {"sm": sm}) == "Sleep"
        assert sm.state is State.SLEEP

    def test_wake_blocked_when_not_sleeping(self):
        sm = StateMachine()
        sm.transition(State.LISTENING)
        assert dispatch_action("wake", {"sm": sm}) == ""
        assert sm.state is State.LISTENING

    def test_wake_without_sm_returns_empty(self):
        assert dispatch_action("wake", {}) == ""

    def test_mute_toggle_calls_callback(self):
        calls = []
        note = dispatch_action(
            "mute_toggle",
            {"toggle_mute": lambda: calls.append("toggled"), "muted": lambda: True},
        )
        assert calls == ["toggled"]
        assert note == "Microphone muted"

    def test_view_next_cycle_direction(self):
        dirs = []
        note = dispatch_action("view_next", {"cycle_view": dirs.append})
        assert dirs == [1]
        assert note == "View next"
        note = dispatch_action("view_prev", {"cycle_view": dirs.append})
        assert dirs == [1, -1]
        assert note == "View previous"

    def test_confirm_and_dismiss(self):
        confirmed, dismissed = [], []
        assert dispatch_action("confirm", {"confirm": lambda: confirmed.append(1)}) == "Confirmed"
        assert dispatch_action("dismiss", {"dismiss": lambda: dismissed.append(1)}) == "Dismissed"
        assert confirmed and dismissed

    def test_volume(self):
        deltas = []
        assert dispatch_action("volume_up", {"volume": deltas.append}) == "Volume up"
        assert dispatch_action("volume_down", {"volume": deltas.append}) == "Volume down"
        assert deltas == [1, -1]

    def test_open_settings_calls_callback(self):
        calls = []
        note = dispatch_action("open_settings", {"open_settings": lambda: calls.append(1)})
        assert note == "Settings"
        assert calls == [1]

    def test_open_settings_alias(self):
        calls = []
        assert dispatch_action("settings", {"open_settings": lambda: calls.append(1)}) == "Settings"
        assert calls == [1]

    def test_open_settings_missing_dependency(self):
        assert dispatch_action("open_settings", {}) == ""

    def test_default_config_binds_drag_to_open_settings(self):
        mapper = GestureActionMapper()
        drag = mapper.get("drag")
        assert drag is not None
        assert drag.action == "open_settings"
        result = mapper.handle("drag")
        assert result is not None
        assert result.data["action"] == "open_settings"

    def test_unknown_action_returns_empty(self):
        assert dispatch_action("teleport", {"sm": StateMachine()}) == ""

    def test_missing_dependency_returns_empty(self):
        assert dispatch_action("mute_toggle", {}) == ""
        assert dispatch_action("view_next", {}) == ""
        assert dispatch_action("confirm", {}) == ""

    def test_execute_result_wrapper(self):
        mapper = GestureActionMapper()
        result = mapper.handle("pinch")
        sm = StateMachine()
        assert execute_result(result, {"sm": sm}) == "Wake"
        assert sm.state is State.LISTENING

    def test_execute_result_none(self):
        assert execute_result(None, {}) == ""
