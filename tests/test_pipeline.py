"""Tests for core.pipeline — StateMachine and Pipeline."""

from core.pipeline import State, StateMachine, Pipeline, state_to_view
from core.skills.base import Skill, SkillContext, SkillResult
from core.skills.registry import SkillRegistry


class TestStateMachine:
    def test_initial_state(self):
        sm = StateMachine()
        assert sm.state == State.SLEEP

    def test_valid_transition(self):
        sm = StateMachine()
        assert sm.transition(State.LISTENING) is True
        assert sm.state == State.LISTENING

    def test_invalid_transition(self):
        sm = StateMachine()
        assert sm.transition(State.SPEAKING) is False  # SLEEP -> SPEAKING: invalid
        assert sm.state == State.SLEEP

    def test_can_transition(self):
        sm = StateMachine()
        assert sm.can_transition(State.LISTENING) is True
        assert sm.can_transition(State.SPEAKING) is False

    def test_observe_notified(self):
        sm = StateMachine()
        observed = []

        def cb(old, new):
            observed.append((old, new))

        sm.observe(cb)
        sm.transition(State.LISTENING)
        sm.bus.drain()

        assert len(observed) == 1
        assert observed[0] == (State.SLEEP, State.LISTENING)

    def test_allowed_transitions_table(self):
        """Spot-check the transition table."""
        sm = StateMachine()
        # Sleep -> anything allowed
        assert sm.can_transition(State.LISTENING)
        assert sm.can_transition(State.MUTED)
        assert sm.can_transition(State.ERROR)
        assert not sm.can_transition(State.SPEAKING)
        assert not sm.can_transition(State.THINKING)
        assert not sm.can_transition(State.READING_NEWS)

    def test_thread_safety(self):
        import threading
        sm = StateMachine()
        errs = []

        def worker():
            for _ in range(100):
                try:
                    sm.transition(State.LISTENING)
                    sm.transition(State.THINKING)
                except Exception as e:
                    errs.append(e)

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errs, f"thread safety errors: {errs}"


class TestStateToView:
    def test_mappings(self):
        assert state_to_view(State.SLEEP) == "sleep"
        assert state_to_view(State.LISTENING) == "wake"
        assert state_to_view(State.THINKING) == "wake"
        assert state_to_view(State.SPEAKING) == "wake"
        assert state_to_view(State.READING_NEWS) == "news"
        assert state_to_view(State.MUTED) == "sleep"
        assert state_to_view(State.ERROR) == "error"

    def test_unknown_state_defaults_to_sleep(self):
        assert state_to_view(None) == "sleep"


class TestPipeline:
    def test_initial_state(self):
        p = Pipeline()
        assert p.sm.state == State.SLEEP

    def test_start_transitions_to_listening(self):
        p = Pipeline()
        p.start()
        assert p.sm.state == State.LISTENING
        assert p.is_running is True

    def test_stop(self):
        p = Pipeline()
        p.start()
        p.stop()
        assert p.is_running is False

    def test_handle_interrupt(self):
        p = Pipeline()
        p.start()
        p.sm.transition(State.THINKING)
        p.handle_interrupt()
        assert p.sm.state == State.LISTENING

    def test_emit_text_via_bus(self):
        p = Pipeline()
        texts = []

        def cb(t):
            texts.append(t)

        p.observe_text(cb)
        p.emit_text("hello")
        p.bus.drain()

        assert texts == ["hello"]

    def test_bus_is_wired(self):
        p = Pipeline()
        assert p.bus is not None
        assert p.sm.bus is not None


class _EchoSkill(Skill):
    name = "echo"
    description = "Echoes the input back."
    trigger_patterns = Skill.keyword_patterns("echo")

    def execute(self, context):
        return SkillResult(success=True, response=f"echo: {context.text}")


class _LlmTracker:
    """Records calls so the fallback-to-LLM path can be asserted."""

    def __init__(self):
        self.calls = []

    def __call__(self, text):
        self.calls.append(text)
        return f"llm says: {text}"


class TestPipelineSkillFallback:
    def _pipeline(self, tracker):
        registry = SkillRegistry(load=False)
        registry.register(_EchoSkill())
        return Pipeline(skills=registry, fallback_llm=tracker)

    def test_skill_handles_before_llm(self):
        tracker = _LlmTracker()
        p = self._pipeline(tracker)
        p.start()

        reply = p.process_input("please echo this")

        assert reply == "echo: please echo this"
        assert tracker.calls == []  # LLM never called

    def test_falls_back_to_llm_when_no_skill_matches(self):
        tracker = _LlmTracker()
        p = self._pipeline(tracker)
        p.start()

        reply = p.process_input("what is the capital of France?")

        assert reply == "llm says: what is the capital of France?"
        assert tracker.calls == ["what is the capital of France?"]

    def test_skill_reply_emitted_via_bus(self):
        tracker = _LlmTracker()
        p = self._pipeline(tracker)
        texts = []
        p.observe_text(texts.append)
        p.start()

        p.process_input("please echo hello")
        p.bus.drain()

        assert texts == ["echo: please echo hello"]

    def test_llm_reply_emitted_via_bus(self):
        tracker = _LlmTracker()
        p = self._pipeline(tracker)
        texts = []
        p.observe_text(texts.append)
        p.start()

        p.process_input("anything at all")
        p.bus.drain()

        assert texts == ["llm says: anything at all"]

    def test_transitions_through_thinking_back_to_listening(self):
        tracker = _LlmTracker()
        p = self._pipeline(tracker)
        p.start()
        assert p.sm.state == State.LISTENING

        p.process_input("please echo hi")

        assert p.sm.state == State.LISTENING


class _ActionRouter:
    """Fake intent router that always emits a single fixed SkillResult."""

    def __init__(self, result):
        self.result = result

    def route(self, text):
        return self.result


class TestPipelineActionDispatch:
    """Action-bearing intents must execute, never just answer with canned text."""

    @staticmethod
    def _action_result(action="open_app", response="Opening notepad.", app="notepad"):
        return SkillResult(
            success=True,
            response=response,
            data={"intent": action, "action": action, "has_action": True, "app": app},
        )

    def test_action_intent_falls_through_to_skills(self):
        registry = SkillRegistry(load=False)
        registry.register(_EchoSkill())
        router = _ActionRouter(self._action_result())
        p = Pipeline(skills=registry, intent_router=router, fallback_llm=_LlmTracker())
        p.start()

        reply = p.process_input("please echo this")

        # The skill ran and produced the reply — the router's canned text
        # ("Opening notepad.") was NOT returned for an action-bearing intent.
        assert reply == "echo: please echo this"

    def test_action_intent_invokes_injected_dispatcher_when_no_skill(self):
        calls = []

        def dispatcher(action_id, data):
            calls.append((action_id, data["app"]))
            return "Opened notepad."

        router = _ActionRouter(self._action_result(app="notepad"))
        p = Pipeline(
            skills=SkillRegistry(load=False),
            intent_router=router,
            fallback_llm=_LlmTracker(),
            action_dispatcher=dispatcher,
        )
        p.start()

        reply = p.process_input("open notepad")

        assert calls == [("open_app", "notepad")]
        assert reply == "Opened notepad."

    def test_action_intent_keeps_canned_reply_without_executor(self):
        router = _ActionRouter(self._action_result())
        p = Pipeline(
            skills=SkillRegistry(load=False),
            intent_router=router,
            fallback_llm=_LlmTracker(),
        )
        p.start()

        reply = p.process_input("open notepad")

        assert reply == "Opening notepad."  # degraded fallback, LLM not called

    def test_text_only_intent_still_wins_over_skills(self):
        registry = SkillRegistry(load=False)
        registry.register(_EchoSkill())
        result = SkillResult(
            success=True,
            response="The time is 12:00 PM.",
            data={"intent": "time", "action": "time", "has_action": False},
        )
        router = _ActionRouter(result)
        p = Pipeline(skills=registry, intent_router=router, fallback_llm=_LlmTracker())
        p.start()

        reply = p.process_input("what time is it")

        # Pure-text intents keep the fast path: router reply, skill not consulted.
        assert reply == "The time is 12:00 PM."

    def test_action_dispatcher_can_be_set_after_construction(self):
        p = Pipeline(skills=SkillRegistry(load=False))
        calls = []

        def dispatcher(action_id, data):
            calls.append(action_id)
            return "done"

        p.action_dispatcher = dispatcher

        assert p.action_dispatcher("mute", {}) == "done"
        assert calls == ["mute"]
