"""LLM-free extraction of memory-worthy statements from a user turn.

The pipeline runs this after every completed turn.  No model call is made --
a small set of case-insensitive patterns covers explicit memory commands
("remember that...", "don't forget...") and high-signal preference / routine
statements ("I prefer...", "I always...").  Each match yields a plain-text
fact plus a suggested category for :class:`MemoryManager`.

Kept deliberately tiny: this is a v1 heuristic, not an NLU pipeline.  Phrases
that look like one-off requests ("I would like to know the weather") are
filtered out so they never get persisted.
"""

from __future__ import annotations

import re
from typing import Callable

_MAX_CAPTURE_LENGTH = 200

_WEEKDAYS = (
    "monday", "tuesday", "wednesday", "thursday", "friday",
    "saturday", "sunday",
)

_ROUTINE_MARKERS = (
    "every ", "always ", "usually ", "typically ", "normally ",
    "generally ", "daily ", "each day", "everyday", "routine",
)

_PREFERENCE_MARKERS = (
    "prefer", "preference", "favorite", "like", "love", "hate",
    "don't like", "do not like", "dislike",
)

# Leading phrases that indicate a *request* rather than a stated preference,
# so "I would like to know the weather" is not persisted as a preference.
_REQUEST_PREFIXES = (
    "to know ", "to see ", "to check ", "to learn ", "to find out ", "to get ",
    "to watch ", "to hear ", "to ask ", "to open ", "to play ", "to search ",
    "to show ", "to make ", "to write ", "if you ", "if i ", "if we ",
)

# Single-word / filler captures that carry no durable information.
_STOPWORDS = {
    "you", "it", "that", "this", "them", "these", "those",
    "everything", "anything",
}

_WEEKDAY_RE = re.compile(r"\b(" + "|".join(w + "s?" for w in _WEEKDAYS) + r")\b")


def _clean_capture(text: str) -> str:
    text = re.sub(r"\s+", " ", text or "").strip()
    text = re.sub(r"[.!?]+$", "", text).strip()
    text = text.strip(" ,;:")[:_MAX_CAPTURE_LENGTH]
    return text.strip()


def _is_request(content: str) -> bool:
    low = content.lower()
    return low in _STOPWORDS or low.startswith(_REQUEST_PREFIXES)


def _infer_category(content: str, default: str) -> str:
    """Refine the rule's default category from what the captured text says."""
    low = content.lower()
    if any(m in low for m in _ROUTINE_MARKERS) or _WEEKDAY_RE.search(low):
        return "routine"
    if any(m in low for m in _PREFERENCE_MARKERS):
        return "preference"
    return default


def _group1(m: re.Match) -> str:
    return m.group(1)


def _prefer_transform(m: re.Match) -> str:
    # "I prefer to be called Hossam" -> "be called Hossam"
    return re.sub(r"^to\s+", "", m.group(1).strip())


def _name_transform(m: re.Match) -> str:
    return f"name is {m.group(1).strip()}"


# (label, pattern, default_category, formatter) -- formatter maps the regex
# match to the fact content to persist.
_RULES: list[tuple[str, re.Pattern, str, Callable[[re.Match], str]]] = [
    # Explicit memory commands ------------------------------------------------
    ("remember", re.compile(
        r"\b(?:please\s+)?(?:remember|memorize|note|keep\s+in\s+mind)\s+"
        r"(?:that\s+)?(.+)$",
        re.IGNORECASE), "fact", _group1),
    ("dont_forget", re.compile(
        r"\b(?:don'?t|do\s+not|never)\s+forget\s+(?:that\s+)?(.+)$",
        re.IGNORECASE), "fact", _group1),
    # Preferences --------------------------------------------------------------
    ("prefer", re.compile(
        r"\bi\s+(?:would\s+)?(?:really\s+|definitely\s+|absolutely\s+)?prefer\s+"
        r"(?:to\s+)?(.+)$",
        re.IGNORECASE), "preference", _prefer_transform),
    ("i_like", re.compile(
        r"\bi\s+(?:really\s+|actually\s+|definitely\s+)?(?:love|like)\s+(.+)$",
        re.IGNORECASE), "preference", _group1),
    ("favorite", re.compile(
        r"\bmy\s+favorite\s+(.+?)\s+is\s+(.+)$",
        re.IGNORECASE), "preference", lambda m: f"{m.group(1)} is {m.group(2)}"),
    # Routines -----------------------------------------------------------------
    ("habit", re.compile(
        r"\bi\s+(?:always|usually|typically|normally|generally)\s+(.+)$",
        re.IGNORECASE), "routine", _group1),
    ("everyday_habit", re.compile(
        r"\bevery\s+(morning|day|evening|night|week|weekend|monday|tuesday|"
        r"wednesday|thursday|friday|saturday|sunday)\s+i\s+(.+)$",
        re.IGNORECASE), "routine", lambda m: f"every {m.group(1)}, I {m.group(2)}"),
    ("daily_routine", re.compile(
        r"\bmy\s+(morning|daily|evening|nightly)\s+routine\s+"
        r"(?:is|includes|starts\s+with)\s+(.+)$",
        re.IGNORECASE), "routine", lambda m: f"{m.group(1)} routine: {m.group(2)}"),
    # Identity / durable facts -------------------------------------------------
    ("name", re.compile(
        r"\b(?:my\s+name\s+is|i'?m\s+called|you\s+can\s+call\s+me)\s+(.+)$",
        re.IGNORECASE), "fact", _name_transform),
    ("from", re.compile(
        r"\bi'?m\s+from\s+(.+)$", re.IGNORECASE), "fact",
        lambda m: f"lives in {m.group(1)}"),
    ("work", re.compile(
        r"\bi\s+(?:work|study)\s+(?:as|at|in)\s+(.+)$", re.IGNORECASE), "fact",
        lambda m: f"works as {m.group(1)}"),
    # Corrections the user has made --------------------------------------------
    ("told_before", re.compile(
        r"\bi\s+told\s+you\s+(?:before|already|last\s+time)\s+(?:that\s+)?(.+)$",
        re.IGNORECASE), "fact", _group1),
    ("correction", re.compile(
        r"\bit'?s\s+not\s+(.+?)[,.]\s*(?:it'?s|it\s+is)\s+(.+)$",
        re.IGNORECASE), "fact", lambda m: f"it is {m.group(2)}, not {m.group(1)}"),
    # Minimal Turkish support (the assistant also serves TR users) --------------
    ("tr_remember", re.compile(
        r"\b(?:hatırla|hatırlat|unutma)\s+(?:ki\s+)?(.+)$",
        re.IGNORECASE), "fact", _group1),
    ("tr_prefer", re.compile(
        r"\b(.+?)\s+tercih\s+ederim$", re.IGNORECASE), "preference",
        lambda m: f"prefers {m.group(1)}"),
    ("tr_routine", re.compile(
        r"\bher\s+(sabah|gün|akşam|hafta)\s+(.+)$", re.IGNORECASE), "routine",
        lambda m: f"every {m.group(1)}, {m.group(2)}"),
    ("tr_name", re.compile(
        r"\bad(?:ım|ım)\s+(.+)$", re.IGNORECASE), "fact",
        lambda m: f"name is {m.group(1)}"),
]


def extract_facts(text: str | None) -> list[tuple[str, str]]:
    """Return ``[(content, category), ...]`` for memory-worthy statements.

    ``category`` is one of ``preference`` / ``fact`` / ``routine``.  Returns
    an empty list when nothing worth persisting was detected.
    """
    if not text or not text.strip():
        return []

    results: list[tuple[str, str]] = []
    seen: set[tuple[str, str]] = set()

    for label, pattern, default_category, formatter in _RULES:
        for match in pattern.finditer(text):
            content = _clean_capture(formatter(match))
            if not content or _is_request(content):
                continue
            # "remember to wake me at 7" is an instruction, not a durable fact.
            if label in ("remember", "dont_forget") and content.lower().startswith("to "):
                continue
            category = _infer_category(content, default_category)
            key = (content.lower(), category)
            if key in seen:
                continue
            seen.add(key)
            results.append((content, category))

    return results
