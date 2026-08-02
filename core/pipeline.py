"""State machine and orchestration pipeline for the assistant.

All state transitions are validated and notified through an internal
``EventBus`` so cross-thread observers (e.g. UI bridges) can drain
events on the main thread.
"""

from __future__ import annotations

import enum
import logging
import threading
from typing import Callable

from core.events import EventBus

logger = logging.getLogger(__name__)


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
                )
                return False
            self._state = new_state

        logger.info("State: %s -> %s", old.value, new_state.value)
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
    """High-level orchestration that ties state, history, and text output."""

    def __init__(self, state_machine: StateMachine | None = None):
        self.sm = state_machine or StateMachine()
        self._running = False
        self._shutdown_event = threading.Event()
        self._bus = EventBus()

    @property
    def bus(self) -> EventBus:
        return self._bus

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
