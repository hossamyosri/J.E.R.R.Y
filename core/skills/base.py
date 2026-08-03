"""Base classes for the skill/plugin system.

A *skill* is a self-contained unit of behaviour that can handle a user
utterance directly, without going through the LLM.  Skills are discovered
automatically by :class:`~core.skills.registry.SkillRegistry` from the
``skills/`` package at startup — no manual registration list.

Skills that depend on configuration values (e.g. an API key) declare them
in ``required_config_keys`` and optionally required third-party packages in
``required_packages``.  If a declared dependency is missing the registry
disables the skill with a clear log message instead of crashing startup.
"""

from __future__ import annotations

import logging
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, Pattern

logger = logging.getLogger(__name__)


@dataclass
class SkillResult:
    """Outcome of a :meth:`Skill.execute` call.

    Attributes:
        success:   Whether the skill completed successfully.
        response:  Text to speak / show to the user.
        data:      Optional structured data produced by the skill.
        handled:   ``False`` if the skill matched but decided the input
                   should fall through to the LLM after all.
    """

    success: bool
    response: str = ""
    data: dict = field(default_factory=dict)
    handled: bool = True
    skill_name: str = ""

    def __bool__(self) -> bool:
        return self.success


@dataclass
class SkillContext:
    """Runtime context handed to :meth:`Skill.execute`.

    ``config`` and ``history`` are duck-typed so skills can receive either
    the real ``AppConfig`` / ``ConversationHistory`` instances or lightweight
    fakes in tests.
    """

    text: str
    config: Any = None
    history: Any = None
    metadata: dict = field(default_factory=dict)


class Skill(ABC):
    """Abstract base class every skill must subclass.

    Subclasses override ``name``, ``description`` and ``trigger_patterns``
    and implement :meth:`execute`.  ``can_handle`` may also be overridden for
    matching logic that is not pure regular-expression matching.

    Optional dependency declarations:

    * ``required_config_keys`` — config attribute names the skill needs
      (e.g. ``("gemini_api_key",)``).  If any is missing/falsy the registry
      disables the skill with a clear log message.
    * ``required_packages``    — import names of third-party packages.
      If any is not installed the skill is disabled the same way.
    """

    name: str = ""
    description: str = ""
    trigger_patterns: tuple[str, ...] = ()
    required_config_keys: tuple[str, ...] = ()
    required_packages: tuple[str, ...] = ()

    def __init__(self) -> None:
        self.enabled: bool = True
        self.disabled_reason: str | None = None
        self._compiled_patterns: list[Pattern[str]] | None = None

    # ── lifecycle ────────────────────────────────────────────────────────
    def disable(self, reason: str) -> None:
        """Mark the skill disabled.

        Called by the registry when a declared dependency is missing; the
        skill stays registered but is never tried for new input.
        """
        self.enabled = False
        self.disabled_reason = reason
        logger.warning(
            "Skill '%s' disabled: %s",
            self.name or type(self).__name__, reason,
        )

    def enable(self) -> None:
        """Re-enable a skill and clear its disable reason."""
        self.enabled = True
        self.disabled_reason = None

    # ── matching ─────────────────────────────────────────────────────────
    def can_handle(self, text: str) -> bool:
        """Return ``True`` when *text* matches any ``trigger_patterns``."""
        return any(pattern.search(text) for pattern in self._patterns())

    def _patterns(self) -> list[Pattern[str]]:
        if self._compiled_patterns is None:
            self._compiled_patterns = [
                re.compile(pattern, re.IGNORECASE)
                for pattern in self.trigger_patterns
            ]
        return self._compiled_patterns

    @staticmethod
    def keyword_patterns(*keywords: str) -> tuple[str, ...]:
        """Build whole-word regex patterns from plain keywords."""
        return tuple(rf"\b{re.escape(word)}\b" for word in keywords)

    # ── execution ────────────────────────────────────────────────────────
    @abstractmethod
    def execute(self, context: SkillContext) -> SkillResult:
        """Handle *context* and return a :class:`SkillResult`."""
        raise NotImplementedError
