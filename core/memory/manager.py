"""Public facade over the two memory layers.

``MemoryManager`` is the single entry point used by the voice pipeline thread
and the UI thread.  It follows the same concurrency contract as the rest of
the codebase: writes/reads are lock-guarded at the store layer, and every
observable event (remembered / forgotten / confirmed) is pushed onto an
:class:`~core.events.EventBus` that the main thread drains periodically (see
``main.py:_drain_buses``).  That keeps notification dispatch single-threaded
while allowing any thread to call in safely -- exactly the queue-based
dispatch pattern used for the observer callbacks elsewhere in the repo.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Callable, Iterable

from core.events import EventBus
from core.history import ConversationHistory
from core.memory.heuristics import extract_facts
from core.memory.long_term import (
    DEFAULT_LIMIT,
    LongTermMemory,
    MemoryFact,
    normalize_category,
)
from core.memory.short_term import ShortTermMemory

logger = logging.getLogger(__name__)

# Event types emitted on the manager's bus.
_EV_Remembered = "memory:remembered"
_EV_Forgotten = "memory:forgotten"
_EV_Confirmed = "memory:confirmed"
_EV_TurnProcessed = "memory:turn_processed"

_PROMPT_HEADER = (
    "[LONG-TERM MEMORY -- things the user has told you. "
    "Use them naturally, never recite them like a list]"
)


def _default_db_path() -> Path:
    # Repo root is core/memory/<module> -> two parents up to core/, three to root.
    return Path(__file__).resolve().parent.parent.parent / "data" / "long_term_memory.db"


def format_facts_for_prompt(facts: Iterable[MemoryFact], max_chars: int = 2000) -> str:
    """Render recalled facts as a compact system-prompt block."""
    fact_list = list(facts)
    if not fact_list:
        return ""
    lines = [_PROMPT_HEADER]
    for fact in fact_list:
        lines.append(f"- ({fact.category}) {fact.content}")
    block = "\n".join(lines) + "\n"
    if len(block) > max_chars:
        block = block[: max_chars - 1] + "…\n"
    return block


# Low-signal words excluded when judging whether a fact is already known, so
# "name is Hossam" and "full_name: Hossam" are recognised as the same fact.
_STOPWORDS = {
    "i", "my", "me", "we", "you", "your", "he", "she", "they", "it",
    "the", "a", "an", "is", "am", "are", "was", "be", "been",
    "to", "of", "and", "or", "in", "on", "at", "for", "with", "from", "that",
}

_DUPLICATE_OVERLAP = 0.8     # near-duplicate ratio for insert-or-confirm
_COVERED_OVERLAP   = 0.7     # ratio above which a fact is already in the legacy block
_COVERED_ROUTINE   = 0.9     # routines have no legacy home, so require near-verbatim


def _token_words(text: str) -> set[str]:
    return set(re.findall(r"[a-z0-9'’]+", (text or "").lower()))


def _meaningful_tokens(text: str) -> set[str]:
    tokens = _token_words(text)
    return tokens - _STOPWORDS


def _is_phrase_contained(needle: str, haystack: str) -> bool:
    """True when *needle* appears in *haystack* as whole tokens.

    A bare substring match collapses distinct facts like ``"thread fact 1"``
    and ``"thread fact 11"``; requiring token boundaries keeps those separate
    while still recognising ``"name is Hossam"`` inside
    ``"the user's name is Hossam"``.
    """
    start = haystack.find(needle)
    while start != -1:
        before = haystack[start - 1] if start > 0 else " "
        end = start + len(needle)
        after = haystack[end] if end < len(haystack) else " "
        if not before.isalnum() and not after.isalnum():
            return True
        start = haystack.find(needle, start + 1)
    return False


def _fact_is_covered(fact: MemoryFact, legacy_block: str) -> bool:
    """True when a recalled fact is already reflected in the legacy JSON block."""
    low_fact = (fact.content or "").strip().lower()
    low_block = (legacy_block or "").strip().lower()
    if not low_fact or not low_block:
        return False
    if low_fact in low_block:
        return True
    fact_tokens = _meaningful_tokens(low_fact)
    block_tokens = _token_words(low_block)
    if not fact_tokens or not block_tokens:
        return False
    overlap = len(fact_tokens & block_tokens) / len(fact_tokens)
    threshold = _COVERED_ROUTINE if fact.category == "routine" else _COVERED_OVERLAP
    return overlap >= threshold


class MemoryManager:
    def __init__(
        self,
        db_path: str | Path | None = None,
        history: ConversationHistory | None = None,
    ):
        self._store = LongTermMemory(db_path or _default_db_path())
        self.short_term = ShortTermMemory(
            history if history is not None else ConversationHistory(max_turns=50),
        )
        self._bus = EventBus()

    # ── plumbing ───────────────────────────────────────────────────────────────

    @property
    def bus(self) -> EventBus:
        return self._bus

    @property
    def store(self) -> LongTermMemory:
        return self._store

    def drain(self) -> int:
        """Dispatch queued memory events to observers.  Call on the main loop."""
        return self._bus.drain()

    def observe(self, callback: Callable[[str, dict], None]) -> None:
        """Subscribe to all memory events: ``callback(event_type, data)``."""
        for event_type in (_EV_Remembered, _EV_Forgotten, _EV_Confirmed, _EV_TurnProcessed):
            self._bus.subscribe(event_type, lambda data, _t=event_type: callback(_t, data))

    # ── public API ─────────────────────────────────────────────────────────────

    def remember(self, fact: str, category: str = "fact") -> int:
        """Persist a fact; returns its id (0 if the fact was empty).

        Near-duplicates (same category, overlapping wording) are re-confirmed
        in place instead of inserting a second row, so repeating a fact never
        grows the store.
        """
        cat = normalize_category(category)
        content = (fact or "").strip()
        if not content:
            return 0
        dup = self._find_near_duplicate(content, cat)
        if dup is not None:
            self._store.confirm(dup.id)
            self._bus.emit(_EV_Confirmed, {"id": dup.id, "content": content})
            logger.info("Memory confirmed #%d [%s]: %s", dup.id, cat, content[:80])
            return dup.id
        fact_id = self._store.insert(content, cat)
        if fact_id:
            self._bus.emit(_EV_Remembered, {"id": fact_id, "content": content, "category": cat})
            logger.info("Memory remember #%d [%s]: %s", fact_id, cat, content[:80])
        return fact_id

    def _find_near_duplicate(self, content: str, category: str):
        """Return an existing same-category fact that *content* duplicates."""
        tokens = _meaningful_tokens(content)
        if not tokens:
            return None
        for fact in self._store.all_facts():
            if fact.category != category:
                continue
            low = fact.content.lower()
            if _is_phrase_contained(content.lower(), low) or _is_phrase_contained(low, content.lower()):
                return fact
            fact_tokens = _meaningful_tokens(fact.content)
            if not fact_tokens:
                continue
            overlap = len(tokens & fact_tokens) / min(len(tokens), len(fact_tokens))
            if overlap >= _DUPLICATE_OVERLAP:
                return fact
        return None

    def recall(self, query: str = "", limit: int = DEFAULT_LIMIT) -> list[MemoryFact]:
        """Keyword/substring search over long-term facts."""
        return self._store.search(query or "", limit)

    def forget(self, fact_id: int) -> bool:
        """Delete a fact by id; returns True if something was removed."""
        ok = self._store.delete(fact_id)
        if ok:
            self._bus.emit(_EV_Forgotten, {"id": int(fact_id)})
        return ok

    def confirm(self, fact_id: int) -> bool:
        """Re-affirm a fact (bumps confidence, stamps last_confirmed_at)."""
        ok = self._store.confirm(fact_id)
        if ok:
            self._bus.emit(_EV_Confirmed, {"id": int(fact_id)})
        return ok

    def process_turn(self, text: str) -> list[int]:
        """Run the heuristic over one user turn and store whatever it finds.

        Lightweight by design -- no LLM call.  Called after every completed
        conversation turn by the voice pipeline.
        """
        stored: list[int] = []
        for content, category in extract_facts(text):
            fact_id = self.remember(content, category)
            if fact_id:
                stored.append(fact_id)
        if stored:
            self._bus.emit(_EV_TurnProcessed, {"ids": stored})
        return stored

    def context_for_prompt(self, query: str = "", limit: int = DEFAULT_LIMIT) -> str:
        """Recall up to ``limit`` relevant facts and format them for the system prompt."""
        facts = self._store.search(query or "", limit)
        return format_facts_for_prompt(facts)

    def extras_for_prompt(
        self,
        facts: Iterable[MemoryFact],
        legacy_block: str = "",
        max_chars: int = 2000,
    ) -> str:
        """Format recalled facts NOT already reflected in the legacy JSON block.

        Keeps the structured legacy block authoritative for identity /
        preferences / relationships and only appends SQLite facts that block
        would miss (typically routines, which the JSON shape cannot express).
        Returns "" when everything recalled is already covered.
        """
        missing = [f for f in facts if not _fact_is_covered(f, legacy_block)]
        return format_facts_for_prompt(missing, max_chars)
