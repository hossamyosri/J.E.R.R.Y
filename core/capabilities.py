"""Runtime capability discovery for Mark-L.

Answers "what can you do?" by introspecting the LIVE registries instead of a
hardcoded list: enabled skills (from ``SkillRegistry``), fast-path voice
commands (from ``IntentRouter``) and hand gestures (from
``GestureActionMapper``).  The moment a skill, intent or gesture is added,
removed, enabled or disabled, the next call reflects it automatically — no
config or code edit needed.

``gather_capabilities()`` returns a structured, category-grouped overview;
``describe_capabilities()`` renders that into a concise, spoken-friendly
summary.  Both accept the live registry instances (duck-typed) or a plain
iterable of the corresponding item objects, so the helper is easy to unit
test with fakes.  When ``None`` is passed a default instance is built from
the shipped config files, so the module also works standalone.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)

# Conversational niceties routed by the intent router but NOT commands —
# excluded from the voice-command listing.
_NON_COMMAND_INTENTS = frozenset({"greeting", "time", "date"})


def _resolve_items(obj: Any, attr: str) -> list:
    """Return the items to introspect from *obj*.

    Prefers the named accessor (``registry.enabled_skills``,
    ``router.intents``, ``mapper.actions``) when *obj* looks like the real
    registry, otherwise treats *obj* itself as the item list.
    """
    if obj is None:
        return []
    if hasattr(obj, attr):
        value = getattr(obj, attr)
        return list(value.values()) if isinstance(value, dict) else list(value)
    return list(obj)


def _default_skills() -> Any:
    from core.skills.registry import SkillRegistry
    return SkillRegistry()


def _default_intents() -> Any:
    from core.intent_router import IntentRouter
    return IntentRouter()


def _default_gestures() -> Any:
    from core.vision.gesture_actions import GestureActionMapper
    return GestureActionMapper()


def _humanize(name: str) -> str:
    """Turn a machine id like ``volume_up`` into ``volume up``."""
    return name.replace("_", " ").strip().lower()


def _enabled_skills(skills: Any) -> list[tuple[str, str]]:
    items = _resolve_items(
        skills if skills is not None else _default_skills(), "enabled_skills",
    )
    out: list[tuple[str, str]] = []
    for skill in items or []:
        if not getattr(skill, "enabled", True):
            continue
        name = str(getattr(skill, "name", "") or "").strip()
        if not name:
            continue
        description = str(getattr(skill, "description", "") or "").strip()
        out.append((name, description or name))
    return out


def _command_intents(intents: Any) -> list[tuple[str, str]]:
    items = _resolve_items(
        intents if intents is not None else _default_intents(), "intents",
    )
    out: list[tuple[str, str]] = []
    for intent in items or []:
        if not getattr(intent, "enabled", True):
            continue
        if not getattr(intent, "action", None):  # pure-text intents are not commands
            continue
        name = str(getattr(intent, "name", "") or "").strip()
        if not name or name in _NON_COMMAND_INTENTS:
            continue
        out.append((name, _humanize(name)))
    return out


def _enabled_gestures(gestures: Any) -> list[tuple[str, str]]:
    items = _resolve_items(
        gestures if gestures is not None else _default_gestures(), "actions",
    )
    out: list[tuple[str, str]] = []
    for gesture in items or []:
        if not getattr(gesture, "enabled", True):
            continue
        name = str(getattr(gesture, "name", "") or "").strip()
        if not name:
            continue
        label = str(getattr(gesture, "label", "") or "").strip()
        if not label:
            label = _humanize(str(getattr(gesture, "action", "") or ""))
        out.append((name, label))
    return out


def gather_capabilities(
    skills: Any = None,
    intents: Any = None,
    gestures: Any = None,
) -> dict:
    """Introspect the live registries into a categorized overview.

    Args:
        skills:   SkillRegistry (or iterable of Skill) — enabled skills used.
        intents:  IntentRouter (or iterable of Intent) — enabled intents that
                  declare an ``action`` (greeting/time/date are skipped).
        gestures: GestureActionMapper (or iterable of GestureAction) —
                  enabled gesture mappings.

    Returns a dict with three keys, each a list of ``(name, label)`` tuples::

        {
            "skills":   [("open_app", "Opens ..."), ...],
            "commands": [("volume_up", "volume up"), ...],
            "gestures": [("pinch", "WAKE"), ...],
        }
    """
    return {
        "skills": _enabled_skills(skills),
        "commands": _command_intents(intents),
        "gestures": _enabled_gestures(gestures),
    }


def describe_capabilities(
    skills: Any = None,
    intents: Any = None,
    gestures: Any = None,
) -> str:
    """Return a concise, spoken-friendly summary of current capabilities.

    Groups the introspected data by category ("Things I can do: ...",
    "Commands you can say: ...", "Gestures: ...") so it reads naturally over
    TTS instead of dumping raw config.  Never hardcoded: always reflects the
    currently-registered skills, intents and gestures.
    """
    data = gather_capabilities(skills, intents, gestures)

    sections: list[str] = []
    if data["skills"]:
        things = ", ".join(desc for _, desc in data["skills"])
        sections.append(f"Things I can do: {things}.")
    if data["commands"]:
        commands = ", ".join(label for _, label in data["commands"])
        sections.append(f"Commands you can say: {commands}.")
    if data["gestures"]:
        gestures_text = ", ".join(
            f"{name} to {label.lower()}" for name, label in data["gestures"]
        )
        sections.append(f"Gestures: {gestures_text}.")

    if not sections:
        return "I have no capabilities loaded right now."
    return " ".join(sections)
