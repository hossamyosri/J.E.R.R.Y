"""Deterministic rule-based intent router — the pre-LLM fast path.

Intercepts simple, well-defined commands (mute, volume up/down, open X,
what time is it, stop listening, ...) before they reach the LLM, so they
are answered in microseconds instead of a model round-trip.

Matching is pure regex: patterns are compiled once at load time and
evaluated in declaration order against each utterance.  No ML model, no
network calls — fast and deterministic.

``route()`` returns a ready-to-use :class:`~core.skills.base.SkillResult`
when a command matches (and never raises), or ``None`` when the input
should fall through to the LLM as normal.

Action-bearing intents (those whose YAML entry declares an ``action:``)
only *classify* the input here: their :class:`SkillResult` carries
``data["has_action"] == True`` plus any captured groups, and the pipeline
hands them off to a real executor (an enabled skill, or the injected
action dispatcher) so the side effect actually happens.  Only pure-text
intents (greeting, time, date) are answered directly with ``response``.

Every match is logged with the matched pattern and the estimated latency
saved, and cumulative routing stats are exposed via
:attr:`IntentRouter.stats` for tuning.  Patterns, responses, actions and
per-intent latency estimates live in ``config/intents.yaml`` so new
fast-path commands can be added without touching code.
"""

from __future__ import annotations

import logging
import re
import threading
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Callable, Pattern

from core.skills.base import SkillResult

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent.parent
DEFAULT_CONFIG_PATH = BASE_DIR / "config" / "intents.yaml"

# Estimated LLM round-trip latency avoided per routed command (ms).
DEFAULT_SAVED_MS = 600


@dataclass(frozen=True)
class Intent:
    """One fast-path rule: compiled patterns plus how to respond."""

    name: str
    patterns: tuple[Pattern[str], ...]
    response: str = ""
    builtin: str | None = None
    action: str | None = None
    saved_ms: int = DEFAULT_SAVED_MS
    enabled: bool = True


def _now_time() -> str:
    return datetime.now().strftime("%I:%M %p").lstrip("0")


def _now_date() -> str:
    return datetime.now().strftime("%A, %B %d, %Y")


# Built-in dynamic responders, keyed by the ``builtin`` YAML field.
_BUILTINS: dict[str, Callable[[], str]] = {
    "time": _now_time,
    "date": _now_date,
}


class IntentRouter:
    """Rule-based classifier deciding whether input can skip the LLM.

    The router is intentionally simple: load the YAML config once, compile
    the patterns, and for each utterance try them in order.
    """

    def __init__(
        self,
        config_path: str | Path = DEFAULT_CONFIG_PATH,
        default_saved_ms: int = DEFAULT_SAVED_MS,
    ) -> None:
        self.config_path = Path(config_path)
        self.default_saved_ms = default_saved_ms
        self._lock = threading.Lock()
        self._intents: list[Intent] = []
        self._stats: dict = {
            "routed": 0,
            "fallthrough": 0,
            "saved_ms": 0,
            "by_intent": {},
        }
        self.reload()

    # ── config ────────────────────────────────────────────────────────────
    def reload(self) -> None:
        """(Re)load and compile patterns from ``config_path``."""
        self._intents = self._load(self.config_path, self.default_saved_ms)
        logger.info(
            "Intent router loaded %d intent(s) from %s",
            len(self._intents), self.config_path,
        )

    def _load(self, path: Path, default_saved_ms: int) -> list[Intent]:
        try:
            import yaml
        except ImportError:
            logger.warning(
                "PyYAML is not installed — intent router disabled. "
                "Install with: pip install pyyaml",
            )
            return []

        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except Exception as exc:
            logger.error("Failed to load %s: %s", path, exc)
            return []

        if not isinstance(raw, dict):
            logger.error("%s must be a YAML mapping", path)
            return []

        try:
            fallback = int(raw.get("default_saved_ms") or default_saved_ms)
        except (TypeError, ValueError):
            fallback = default_saved_ms

        intents: list[Intent] = []
        for index, entry in enumerate(raw.get("intents") or []):
            intent = self._parse_entry(entry, fallback)
            if intent is not None:
                intents.append(intent)
            else:
                logger.warning("Skipping malformed intent entry #%d", index)
        return intents

    @staticmethod
    def _parse_entry(entry: object, default_saved_ms: int) -> Intent | None:
        if not isinstance(entry, dict):
            return None
        name = str(entry.get("name") or "").strip()
        raw_patterns = entry.get("patterns")
        if not name or not isinstance(raw_patterns, list) or not raw_patterns:
            return None

        compiled: list[Pattern[str]] = []
        for raw in raw_patterns:
            try:
                compiled.append(re.compile(str(raw), re.IGNORECASE))
            except re.error as exc:
                logger.warning("Intent '%s': bad pattern %r skipped (%s)", name, raw, exc)
        if not compiled:
            return None

        try:
            saved = int(entry.get("saved_ms") or default_saved_ms)
        except (TypeError, ValueError):
            saved = default_saved_ms

        return Intent(
            name=name,
            patterns=tuple(compiled),
            response=str(entry.get("response") or ""),
            builtin=str(entry["builtin"]) if entry.get("builtin") else None,
            action=str(entry["action"]) if entry.get("action") else None,
            saved_ms=max(0, saved),
            enabled=bool(entry.get("enabled", True)),
        )

    # ── routing ───────────────────────────────────────────────────────────
    def route(self, text: str) -> SkillResult | None:
        """Classify *text*.

        Returns a :class:`SkillResult` for the first matching intent, or
        ``None`` when nothing matched so the caller falls through to the LLM.
        Never raises — a malformed config simply routes nothing.
        """
        normalized = (text or "").strip()
        if not normalized:
            self._record_fallthrough()
            return None

        for intent in self._intents:
            if not intent.enabled:
                continue
            for pattern in intent.patterns:
                match = pattern.search(normalized)
                if match is None:
                    continue
                response = self._build_response(intent, match)
                logger.info(
                    "Intent routed: %r -> intent=%r pattern=%r saved_estimate=%dms",
                    normalized[:80], intent.name, pattern.pattern, intent.saved_ms,
                )
                self._record_route(intent.name, intent.saved_ms)
                data: dict = {
                    "intent": intent.name,
                    "action": intent.action or intent.name,
                    # True only when the YAML entry declared an explicit
                    # ``action:`` — i.e. the intent must be *executed* by a
                    # real skill/action, never answered with canned text alone.
                    "has_action": bool(intent.action),
                    "pattern": pattern.pattern,
                }
                # Expose named capture groups (e.g. {app}) so executors like
                # main.py's action dispatcher know *what* the user asked for
                # without re-parsing the raw utterance.
                data.update(
                    {k: v for k, v in match.groupdict().items() if v is not None}
                )
                return SkillResult(success=True, response=response, data=data)

        self._record_fallthrough()
        return None

    def _build_response(self, intent: Intent, match: re.Match[str]) -> str:
        values: dict[str, str] = dict(match.groupdict())
        if intent.builtin:
            responder = _BUILTINS.get(intent.builtin)
            if responder is not None:
                try:
                    values[intent.builtin] = responder()
                except Exception:
                    logger.exception("Builtin responder '%s' failed", intent.builtin)
        if not intent.response:
            return ""
        try:
            return intent.response.format_map(defaultdict(str, values))
        except (KeyError, ValueError, IndexError):
            return intent.response

    # ── stats (for tuning) ────────────────────────────────────────────────
    @property
    def stats(self) -> dict:
        with self._lock:
            return {
                "routed": self._stats["routed"],
                "fallthrough": self._stats["fallthrough"],
                "saved_ms": self._stats["saved_ms"],
                "by_intent": dict(self._stats["by_intent"]),
            }

    def _record_route(self, name: str, saved_ms: int) -> None:
        with self._lock:
            self._stats["routed"] += 1
            self._stats["saved_ms"] += saved_ms
            self._stats["by_intent"][name] = self._stats["by_intent"].get(name, 0) + 1

    def _record_fallthrough(self) -> None:
        with self._lock:
            self._stats["fallthrough"] += 1

    # ── accessors ─────────────────────────────────────────────────────────
    @property
    def intents(self) -> list[Intent]:
        """Currently loaded intents, in declaration order."""
        return list(self._intents)

    def __len__(self) -> int:
        return len(self._intents)
