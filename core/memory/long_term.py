"""Persistent long-term memory stored in SQLite.

This is the durable half of the two-layer memory system.  Facts the user
reveals ("remember that...", "I prefer...", "my name is...") live here,
survive restarts, and are recalled later to enrich the LLM system prompt.

Design / schema decisions (documented inline in ``_SCHEMA``):
- No external vector DB: v1 retrieval is plain keyword/substring matching
  over ``content``, so one table is enough and there is no extra dependency.
- SQLite has no native date type; timestamps are stored as ISO-8601 UTC
  TEXT (``YYYY-MM-DDTHH:MM:SSZ``), which sorts lexicographically, round-trips
  cleanly through JSON, and is directly readable in the prompt.
- ``confidence`` is a REAL 0..1 value bumped whenever the user re-confirms
  a fact (:meth:`confirm`); it doubles as a ranking tie-breaker in recall.
- ``last_confirmed_at`` is NULL until the first confirmation so we can
  distinguish "never re-checked" from "explicitly re-checked".
- A CHECK constraint enforces the three supported categories at the DB layer,
  so an invalid row can never be inserted even if a caller forgets to validate.

Concurrency: every method opens its own short-lived connection, guarded by a
single ``RLock``, so calls from the voice pipeline thread and the UI thread
can interleave safely.  Observable state changes are additionally emitted as
events on an :class:`~core.events.EventBus` at the manager layer, which the
main thread drains periodically (the same queue-based dispatch pattern used
by the observer callbacks elsewhere in this repo).
"""

from __future__ import annotations

import logging
import re
import sqlite3
import threading
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

# ── Category constants ─────────────────────────────────────────────────────────
# The three kinds of fact we track.  Kept a fixed, small set so recall ranking
# and prompt formatting stay cheap and predictable.
VALID_CATEGORIES = ("preference", "fact", "routine")

# Accept legacy JSON-memory category names too, so callers that used the old
# memory.memory_manager vocabulary (identity/preferences/projects/...) keep
# working without translating labels themselves.
CATEGORY_ALIASES = {
    "preference":  "preference",
    "preferences": "preference",
    "fact":        "fact",
    "identity":    "fact",
    "projects":    "fact",
    "relationships": "fact",
    "wishes":      "fact",
    "notes":       "fact",
    "routine":     "routine",
    "routines":    "routine",
    "habit":       "routine",
    "habits":      "routine",
}

DEFAULT_CONFIDENCE = 0.8          # sensible default for a fact stated once
CONFIRM_BOOST      = 0.05         # confidence delta applied on each re-confirmation
CONFIRM_MAX        = 1.0
DEFAULT_LIMIT      = 5            # default number of facts returned by recall
_MAX_CONTENT_LENGTH = 400

_SCHEMA = """
CREATE TABLE IF NOT EXISTS memory_facts (
    id                 INTEGER PRIMARY KEY AUTOINCREMENT,
        -- Stable, opaque id.  Used by forget()/confirm() so callers never
        -- have to match on text content.
    content            TEXT    NOT NULL,
        -- Free-text fact; the substring-search target for recall.
    category           TEXT    NOT NULL
                       CHECK (category IN ('preference','fact','routine')),
        -- Hard DB-level constraint on the three allowed kinds.
    created_at         TEXT    NOT NULL
                       DEFAULT (strftime('%Y-%m-%dT%H:%M:%SZ','now')),
        -- ISO-8601 UTC.  TEXT chosen over INTEGER because it is human
        -- readable and still sorts correctly.
    last_confirmed_at  TEXT,
        -- NULL until the user re-confirms; then set to the confirmation time.
    confidence         REAL    NOT NULL DEFAULT 0.8
        -- 0..1 belief score; boosted on confirm(), used to rank recall.
);
CREATE INDEX IF NOT EXISTS idx_memory_facts_category ON memory_facts(category);
"""


def normalize_category(category: str | None) -> str:
    """Return one of ``VALID_CATEGORIES``, defaulting to ``"fact"``.

    Unknown input degrades gracefully (rather than raising) so a bad label
    from a heuristic or an LLM tool call can never crash the pipeline.
    """
    key = str(category or "").strip().lower()
    return CATEGORY_ALIASES.get(key, "fact")


def _now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _clean_content(content: str) -> str:
    text = re.sub(r"\s+", " ", str(content or "")).strip()
    text = re.sub(r"[.!?]+$", "", text).strip()
    return text[:_MAX_CONTENT_LENGTH].strip()


def _tokenize(query: str) -> list[str]:
    """Split a query into >=2 char lowercase tokens for substring matching."""
    words = re.findall(r"[a-zA-Z0-9'’]+", (query or "").lower())
    return [w for w in words if len(w) >= 2]


@dataclass
class MemoryFact:
    """A single durable fact about the user.

    ``id`` is ``None`` only for in-memory constructions that have not been
    persisted yet; rows loaded from SQLite always carry an integer id.
    """

    id: int | None
    content: str
    category: str
    created_at: str
    last_confirmed_at: str | None
    confidence: float

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "content": self.content,
            "category": self.category,
            "created_at": self.created_at,
            "last_confirmed_at": self.last_confirmed_at,
            "confidence": self.confidence,
        }


def _row_to_fact(row: sqlite3.Row) -> MemoryFact:
    return MemoryFact(
        id=int(row["id"]),
        content=str(row["content"]),
        category=str(row["category"]),
        created_at=str(row["created_at"]),
        last_confirmed_at=row["last_confirmed_at"],
        confidence=float(row["confidence"]),
    )


class LongTermMemory:
    """SQLite-backed store of durable user facts."""

    def __init__(self, db_path: str | Path):
        self._path = Path(db_path)
        self._lock = threading.RLock()          # RLock: search() calls all_facts() under the same lock
        self._path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as conn:
            conn.executescript(_SCHEMA)

    @property
    def path(self) -> Path:
        return self._path

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")   # better concurrent read/write behaviour
        conn.execute("PRAGMA busy_timeout=5000")  # wait (ms) instead of failing on a locked DB
        return conn

    # ── writes ─────────────────────────────────────────────────────────────────

    def insert(self, content: str, category: str = "fact",
               confidence: float = DEFAULT_CONFIDENCE) -> int:
        content = _clean_content(content)
        if not content:
            return 0
        category = normalize_category(category)
        confidence = max(0.0, min(1.0, float(confidence)))
        with self._lock:
            with closing(self._connect()) as conn, conn:
                cur = conn.execute(
                    "INSERT INTO memory_facts (content, category, confidence) "
                    "VALUES (?, ?, ?)",
                    (content, category, confidence),
                )
                return int(cur.lastrowid or 0)

    def delete(self, fact_id: int) -> bool:
        with self._lock:
            with closing(self._connect()) as conn, conn:
                cur = conn.execute(
                    "DELETE FROM memory_facts WHERE id = ?", (int(fact_id),),
                )
                return cur.rowcount > 0

    def confirm(self, fact_id: int, boost: float = CONFIRM_BOOST) -> bool:
        """Bump confidence and stamp ``last_confirmed_at`` for a fact.

        Called when the user repeats or re-affirms something already stored,
        e.g. a preference stated again in a later session.
        """
        with self._lock:
            with closing(self._connect()) as conn, conn:
                row = conn.execute(
                    "SELECT confidence FROM memory_facts WHERE id = ?",
                    (int(fact_id),),
                ).fetchone()
                if row is None:
                    return False
                new_conf = min(CONFIRM_MAX, float(row["confidence"]) + boost)
                conn.execute(
                    "UPDATE memory_facts "
                    "SET confidence = ?, last_confirmed_at = ? WHERE id = ?",
                    (new_conf, _now_iso(), int(fact_id)),
                )
                return True

    # ── reads ──────────────────────────────────────────────────────────────────

    def all_facts(self, limit: int | None = None) -> list[MemoryFact]:
        with self._lock:
            with closing(self._connect()) as conn:
                if limit is None:
                    rows = conn.execute(
                        "SELECT * FROM memory_facts ORDER BY created_at DESC, id DESC"
                    ).fetchall()
                else:
                    rows = conn.execute(
                        "SELECT * FROM memory_facts ORDER BY created_at DESC, id DESC LIMIT ?",
                        (int(limit),),
                    ).fetchall()
        return [_row_to_fact(r) for r in rows]

    def search(self, query: str = "", limit: int = DEFAULT_LIMIT) -> list[MemoryFact]:
        """Keyword/substring recall.

        No embeddings -- for v1 we tokenize the query and score each fact by
        how many tokens appear in its content, then rank by (score,
        confidence, recency).  An empty query returns the most recent facts.
        """
        tokens = _tokenize(query)
        limit = max(1, int(limit))
        facts = self.all_facts()

        if not tokens:
            return facts[:limit]

        scored = [(self._relevance(f, tokens), f) for f in facts]
        scored = [(s, f) for s, f in scored if s > 0]
        scored.sort(
            key=lambda pair: (pair[0], pair[1].confidence, pair[1].created_at, pair[1].id or 0),
            reverse=True,
        )
        return [f for _, f in scored[:limit]]

    def count(self) -> int:
        with self._lock:
            with closing(self._connect()) as conn:
                return int(conn.execute("SELECT COUNT(*) FROM memory_facts").fetchone()[0])

    def clear(self) -> int:
        with self._lock:
            with closing(self._connect()) as conn, conn:
                cur = conn.execute("DELETE FROM memory_facts")
                return cur.rowcount

    @staticmethod
    def _relevance(fact: MemoryFact, tokens: list[str]) -> int:
        """Cheap relevance score: token hits + a category-signal bonus."""
        low = fact.content.lower()
        score = sum(2 for t in tokens if t in low)
        joined = " ".join(tokens)
        # Prefer category-appropriate facts when the query hints at one.
        if fact.category == "preference" and any(
            w in joined for w in ("prefer", "favorite", "like", "love")
        ):
            score += 1
        elif fact.category == "routine" and any(
            w in joined for w in ("routine", "always", "every", "usually",
                                  "daily", "schedule", "habit")
        ):
            score += 1
        elif fact.category == "fact" and any(
            w in joined for w in ("name", "who", "job", "work", "live", "from", "is")
        ):
            score += 1
        return score
