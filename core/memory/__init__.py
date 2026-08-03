"""Two-layer memory system for Mark-L.

- ``short_term`` -- bounded in-memory conversation context (wraps
  :class:`core.history.ConversationHistory`).
- ``long_term``  -- persistent SQLite store for durable facts about the user
  (preferences, routines, names, corrections).
- ``manager``    -- ``MemoryManager``: the single facade used by the voice
  pipeline and the UI thread.

Public API::

    from core.memory import MemoryManager

    mem = MemoryManager()
    mem.remember("prefers dark mode", "preference")
    facts = mem.recall("dark mode", limit=5)
    mem.forget(fact.id)
"""

from core.memory.heuristics import extract_facts
from core.memory.long_term import (
    CONFIRM_BOOST,
    CONFIRM_MAX,
    DEFAULT_CONFIDENCE,
    DEFAULT_LIMIT,
    VALID_CATEGORIES,
    CATEGORY_ALIASES,
    LongTermMemory,
    MemoryFact,
    normalize_category,
)
from core.memory.manager import MemoryManager, format_facts_for_prompt
from core.memory.short_term import ShortTermMemory

__all__ = [
    "MemoryManager",
    "MemoryFact",
    "LongTermMemory",
    "ShortTermMemory",
    "normalize_category",
    "format_facts_for_prompt",
    "extract_facts",
    "VALID_CATEGORIES",
    "CATEGORY_ALIASES",
    "DEFAULT_CONFIDENCE",
    "CONFIRM_BOOST",
    "CONFIRM_MAX",
    "DEFAULT_LIMIT",
]
