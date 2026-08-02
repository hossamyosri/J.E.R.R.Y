"""Tests for core.pipeline — StateMachine and Pipeline."""

from core.pipeline import State, StateMachine, Pipeline, state_to_view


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
