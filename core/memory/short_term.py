"""Short-term (episodic) memory layer.

Thin wrapper around the existing :class:`~core.history.ConversationHistory`.
Behavior is unchanged -- all calls are delegated -- but now both memory layers
are reachable through ``core.memory`` so pipeline code has one import surface.
The wrapped history is already thread-safe and uses the same EventBus drain
pattern, so ``ShortTermMemory.bus`` is simply the history's bus.
"""

from __future__ import annotations

from core.history import ConversationHistory, Message


class ShortTermMemory:
    def __init__(self, history: ConversationHistory | None = None, max_turns: int = 50):
        self._history = history if history is not None else ConversationHistory(max_turns=max_turns)

    @property
    def history(self) -> ConversationHistory:
        return self._history

    @property
    def bus(self):
        return self._history.bus

    # ── pass-throughs (identical API to ConversationHistory) ───────────────────
    def observe(self, callback):
        return self._history.observe(callback)

    def add(self, role: str, content: str):
        return self._history.add(role, content)

    def add_user(self, content: str):
        return self._history.add_user(content)

    def add_assistant(self, content: str):
        return self._history.add_assistant(content)

    def get_recent(self, n: int = 10):
        return self._history.get_recent(n)

    def get_all(self):
        return self._history.get_all()

    def get_log_lines(self, n: int = 0):
        return self._history.get_log_lines(n)

    def clear(self):
        return self._history.clear()

    def to_dict_list(self):
        return self._history.to_dict_list()

    def __len__(self) -> int:
        return len(self._history)

    def __bool__(self) -> bool:
        return bool(self._history)
