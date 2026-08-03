"""Bounded conversation history for the assistant.

All ``add_*`` methods are thread-safe.  Observers are notified through
an internal ``EventBus`` so cross-thread dispatch can be drained on the
main thread via ``bus.drain()``.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable

from core.events import EventBus
from core.logging_setup import get_logger

logger = get_logger(__name__)


@dataclass
class Message:
    role: str
    content: str
    timestamp: datetime = field(default_factory=datetime.now)

    def to_dict(self) -> dict:
        return {
            "role": self.role,
            "content": self.content,
            "timestamp": self.timestamp.isoformat(),
        }

    @classmethod
    def from_dict(cls, d: dict) -> Message:
        return cls(
            role=d["role"],
            content=d["content"],
            timestamp=datetime.fromisoformat(d["timestamp"]),
        )


class ConversationHistory:
    def __init__(self, max_turns: int = 50):
        self._messages: list[Message] = []
        self._max_turns = max_turns
        self._lock = threading.Lock()
        self._bus = EventBus()

    @property
    def bus(self) -> EventBus:
        return self._bus

    def observe(self, callback: Callable[[str, str], None]):
        self._bus.subscribe("history:new_message", lambda data: callback(**data))  # type: ignore

    def add(self, role: str, content: str):
        with self._lock:
            msg = Message(role=role, content=content)
            self._messages.append(msg)
            trimmed = False
            if len(self._messages) > self._max_turns:
                self._messages = self._messages[-self._max_turns:]
                trimmed = True
        logger.debug(
            "Message added to history",
            context={"role": role, "length": len(content), "trimmed": trimmed},
        )
        self._bus.emit("history:new_message", {"role": role, "content": content})

    def add_user(self, content: str):
        self.add("user", content)

    def add_assistant(self, content: str):
        self.add("assistant", content)

    def get_recent(self, n: int = 10) -> list[Message]:
        with self._lock:
            return self._messages[-n:]

    def get_all(self) -> list[Message]:
        with self._lock:
            return list(self._messages)

    def get_log_lines(self, n: int = 0) -> list[str]:
        msgs = self.get_recent(n) if n > 0 else self.get_all()
        return [f"{m.role.title()}: {m.content}" for m in msgs]

    def clear(self):
        with self._lock:
            self._messages.clear()

    def to_dict_list(self) -> list[dict]:
        return [m.to_dict() for m in self.get_all()]

    @classmethod
    def from_dict_list(cls, data: list[dict], max_turns: int = 50) -> ConversationHistory:
        h = cls(max_turns=max_turns)
        for d in data:
            h._messages.append(Message.from_dict(d))
        return h

    def __len__(self) -> int:
        return len(self._messages)

    def __bool__(self) -> bool:
        return len(self._messages) > 0
