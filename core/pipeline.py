"""State machine and orchestration pipeline for the assistant.

All state transitions are validated and notified through an internal
``EventBus`` so cross-thread observers (e.g. UI bridges) can drain
events on the main thread.
"""

from __future__ import annotations

import enum
import threading
from typing import Any, Callable

from core.events import EventBus
from core.intent_router import IntentRouter
from core.logging_setup import get_logger
from core.skills.registry import SkillRegistry

logger = get_logger(__name__)


class State(enum.Enum):
    SLEEP = "sleep"
    LISTENING = "listening"
    THINKING = "thinking"
    SPEAKING = "speaking"
    READING_NEWS = "reading_news"
    MUTED = "muted"
    ERROR = "error"


# Allowed transitions: {from_state: {to_state, ...}}
_STATE_TRANSITIONS: dict[State, set[State]] = {
    State.SLEEP: {State.LISTENING, State.MUTED, State.ERROR},
    State.LISTENING: {State.THINKING, State.SLEEP, State.MUTED, State.ERROR},
    State.THINKING: {
        State.SPEAKING, State.READING_NEWS, State.LISTENING,
        State.SLEEP, State.ERROR,
    },
    State.SPEAKING: {
        State.LISTENING, State.SLEEP, State.READING_NEWS,
        State.MUTED, State.ERROR,
    },
    State.READING_NEWS: {State.SPEAKING, State.LISTENING, State.SLEEP, State.ERROR},
    State.MUTED: {State.LISTENING, State.SLEEP, State.ERROR},
    State.ERROR: {State.SLEEP, State.LISTENING},
}

# ── State → Dashboard view name ──────────────────────────────────────────
_STATE_TO_VIEW: dict[State, str] = {
    State.SLEEP: "sleep",
    State.LISTENING: "wake",
    State.THINKING: "wake",
    State.SPEAKING: "wake",
    State.READING_NEWS: "news",
    State.MUTED: "sleep",
    State.ERROR: "error",
}


def state_to_view(state: State | None) -> str:
    """Return the dashboard view name for a given state."""
    if state in _STATE_TO_VIEW:
        return _STATE_TO_VIEW[state]
    return "sleep"


class StateMachine:
    """Validated state machine with EventBus-based observer notification."""

    def __init__(self, initial: State = State.SLEEP):
        self._state: State = initial
        self._lock = threading.Lock()
        self._bus = EventBus()

    @property
    def bus(self) -> EventBus:
        return self._bus

    @property
    def state(self) -> State:
        with self._lock:
            return self._state

    def observe(
        self,
        callback: Callable[[State, State], None],
    ) -> None:
        self._bus.subscribe(
            "sm:transition",
            lambda data: callback(data["old"], data["new"]),
        )

    def transition(self, new_state: State) -> bool:
        old = self._state
        with self._lock:
            allowed = _STATE_TRANSITIONS.get(self._state, set())
            if new_state not in allowed:
                logger.debug(
                    "Blocked transition %s -> %s",
                    old.value, new_state.value,
                    context={"state": old.value, "to_state": new_state.value, "allowed": False},
                )
                return False
            self._state = new_state

        logger.info(
            "State: %s -> %s",
            old.value, new_state.value,
            context={"state": old.value, "to_state": new_state.value},
        )
        self._bus.emit("sm:transition", {"old": old, "new": new_state})
        self._bus.emit("sm:view", state_to_view(new_state))
        return True

    def can_transition(self, new_state: State) -> bool:
        with self._lock:
            return new_state in _STATE_TRANSITIONS.get(self._state, set())

    @property
    def view(self) -> str:
        return state_to_view(self.state)


class Pipeline:
    """High-level orchestration that ties state, history, and text output.

    Input handling order in :meth:`process_input`:

    1. The intent router (pre-LLM fast path) — instant deterministic replies
       for pure-text commands (greeting, time, date).  Action-bearing intents
       (mute, volume_up, open_app, ...) are *classified* by the router but
       never answered with canned text alone; they are handed off below.
    2. Enabled skills — a matching skill produces the reply and is the real
       owner of side effects (e.g. ``OpenAppSkill`` runs ``actions.open_app``).
    3. The injected ``action_dispatcher`` — executed with ``(action_id, data)``
       when the router matched an action-bearing intent but no skill handled
       it (mute/volume/sleep/stop_listening have no skills).
    4. The configured LLM callable — final fallback for non-routed input.
    """

    def __init__(
        self,
        state_machine: StateMachine | None = None,
        skills: SkillRegistry | None = None,
        history: Any = None,
        fallback_llm: Callable[[str], str] | None = None,
        intent_router: IntentRouter | None = None,
        action_dispatcher: Callable[[str, dict], str] | None = None,
    ):
        self.sm = state_machine or StateMachine()
        self._running = False
        self._shutdown_event = threading.Event()
        self._bus = EventBus()
        self.skills = skills if skills is not None else SkillRegistry()
        self.history = history
        self._fallback_llm = fallback_llm or self._default_fallback
        self.intent_router = (
            intent_router if intent_router is not None else IntentRouter()
        )
        # Executes action-bearing intents (mute, volume_up, sleep, ...) that no
        # skill handles.  Called with ``(action_id, routed.data)``; a non-empty
        # return value becomes the spoken reply.
        self._action_dispatcher = action_dispatcher

    @property
    def bus(self) -> EventBus:
        return self._bus

    @property
    def action_dispatcher(self) -> Callable[[str, dict], str] | None:
        """Injected executor for action-bearing intents the router matched."""
        return self._action_dispatcher

    @action_dispatcher.setter
    def action_dispatcher(self, fn: Callable[[str, dict], str] | None) -> None:
        self._action_dispatcher = fn

    def observe_text(self, callback: Callable[[str], None]):
        self._bus.subscribe("pipeline:text", lambda data: callback(data))

    def emit_text(self, text: str):
        self._bus.emit("pipeline:text", text)

    def start(self):
        self._running = True
        self._shutdown_event.clear()
        self.sm.transition(State.LISTENING)

    def stop(self):
        self._running = False
        self._shutdown_event.set()

    @property
    def is_running(self) -> bool:
        return self._running

    def handle_interrupt(self):
        self.sm.transition(State.LISTENING)

    def process_input(self, text: str, metadata: dict | None = None) -> str:
        """Handle a user utterance in the THINKING state.

        The intent router is consulted first (the pre-LLM fast path).  Pure
        text intents (greeting, time, date) are answered instantly with their
        canned reply.  Action-bearing intents never get a canned reply: the
        router hands them off to the real execution layer —

        1. Enabled skills are tried first (:meth:`SkillRegistry.handle`), so a
           real skill like ``OpenAppSkill`` performs the side effect
           (``actions.open_app``) and is the single owner of that behaviour.
        2. If no skill handled it, the injected ``action_dispatcher`` is called
           with ``(action_id, routed.data)`` — the same dispatch pattern the
           gesture system uses — covering mute/volume/sleep/stop_listening.
        3. If neither executor ran, the canned router response is returned so
           behaviour degrades gracefully (e.g. in headless tests) instead of
           silently dropping the command.

        Non-routed input falls back to skills, then the LLM callable
        (``fallback_llm``, or ``core.llm_client.call_llm_text`` by default).
        """
        if self.sm.can_transition(State.THINKING):
            self.sm.transition(State.THINKING)

        # Phase 16 instrumentation: classify (intent router) / execute stages.
        # Every helper is a no-op unless a trace is open on this thread.
        from core import perf as _perf
        _perf.begin_stage("classify")
        routed = self.intent_router.route(text)
        _perf.stage("classify")
        if routed is not None:
            _perf.label(str(routed.data.get("intent") or ""))
        if routed is not None and not routed.data.get("has_action", False):
            reply = routed.response
            logger.info(
                "Intent router handled input: %r -> %r",
                text[:80], reply[:120],
                context={"source": "intent_router", "input_len": len(text)},
            )
        else:
            context = self.skills.build_context(
                text, history=self.history, metadata=metadata or {},
            )
            result = self.skills.handle(text, context)

            if result is not None and result.handled:
                _perf.label(result.skill_name or "")
                reply = result.response
                logger.info(
                    "Skill handled input: %r -> %r",
                    text[:80], reply[:120],
                    context={"source": "skill", "skill_name": result.skill_name or None},
                )
            elif routed is not None:
                # Action-bearing intent the router matched.  A skill either
                # didn't match (mute/volume/sleep/... have no skills) or is
                # unavailable — execute the real side effect via the injected
                # action dispatcher.  Fall back to the canned reply only when
                # no executor is wired (degraded, e.g. headless tests).
                action_id = str(routed.data.get("action") or "")
                _perf.label(action_id or "unknown_intent")
                _perf.begin_stage("execute")
                note = self._dispatch_action(action_id, routed.data)
                _perf.stage("execute")
                if note:
                    reply = note
                    logger.info(
                        "Action dispatcher handled input: %r -> %r",
                        text[:80], reply[:120],
                        context={"source": "action_dispatcher", "action": action_id},
                    )
                else:
                    reply = routed.response
                    logger.info(
                        "Intent router handled input (fallback, no executor): %r -> %r",
                        text[:80], reply[:120],
                        context={"source": "intent_router_fallback", "input_len": len(text)},
                    )
            else:
                logger.info(
                    "No skill handled input — falling back to LLM: %r",
                    text[:80],
                    context={"source": "llm"},
                )
                _perf.label("llm_fallback")
                _perf.begin_stage("llm")
                reply = self._fallback_llm(text)
                _perf.stage("llm")

        if self.sm.can_transition(State.LISTENING):
            self.sm.transition(State.LISTENING)
        self.emit_text(reply)
        return reply

    def _dispatch_action(self, action_id: str, data: dict) -> str:
        """Invoke the injected action dispatcher with ``(action_id, data)``.

        Returns the dispatcher's confirmation text (may be empty), or ``""``
        when no dispatcher is wired or it raised.
        """
        if not action_id or self._action_dispatcher is None:
            return ""
        try:
            note = self._action_dispatcher(action_id, data)
            return note or ""
        except Exception:
            logger.exception(
                "Action dispatcher raised while handling action %r", action_id,
            )
            return ""

    @staticmethod
    def _default_fallback(text: str) -> str:
        """Fallback used when no LLM callable is injected."""
        from core.llm_client import call_llm_text
        return call_llm_text(text)
