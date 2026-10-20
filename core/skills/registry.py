"""Auto-discovering skill registry.

Finds every module under the ``skills`` package via :mod:`pkgutil`, imports
it with :mod:`importlib`, and registers every exported
:class:`~core.skills.base.Skill` subclass.  No manual registration list is
needed — drop a module (or a sub-folder with ``__init__.py``) into
``skills/`` and it is picked up at the next startup.

Broken modules and missing dependencies are handled gracefully: the module
or skill is skipped with a clear log message and startup never crashes.
"""

from __future__ import annotations

import importlib
import importlib.util
import logging
import pkgutil
from typing import Any

from core.skills.base import Skill, SkillContext, SkillResult

logger = logging.getLogger(__name__)

DEFAULT_SKILLS_PACKAGE = "skills"


def discover_skill_modules(package: str = DEFAULT_SKILLS_PACKAGE) -> list[str]:
    """Return sorted ``'<package>.<module>'`` import strings for every module
    inside *package*, including sub-folders with ``__init__.py``."""
    try:
        spec = importlib.util.find_spec(package)
    except Exception as exc:  # discovery must never crash startup
        logger.warning("Skills package '%s' not found: %s", package, exc)
        return []
    if spec is None or spec.submodule_search_locations is None:
        logger.warning("'%s' is not a package — no skills will load.", package)
        return []

    modules: list[str] = []
    for info in pkgutil.iter_modules(spec.submodule_search_locations):
        modules.append(f"{package}.{info.name}")
    return sorted(modules)


class SkillRegistry:
    """Registry that auto-discovers skills from the ``skills`` package."""

    def __init__(
        self,
        skills_package: str = DEFAULT_SKILLS_PACKAGE,
        config: Any = None,
        history: Any = None,
        load: bool = True,
    ) -> None:
        self.skills_package = skills_package
        self._config = config
        self._history = history
        self._skills: dict[str, Skill] = {}
        self._failed_modules: list[str] = []
        if load:
            self.load_all()

    # ── discovery / loading ──────────────────────────────────────────────
    def load_all(self) -> list[str]:
        """Discover, import and register every skill module.

        Returns the names of all skills now registered (enabled or disabled).
        """
        for module_name in discover_skill_modules(self.skills_package):
            self._load_module(module_name)
        return sorted(self._skills)

    def _load_module(self, module_name: str) -> None:
        try:
            module = importlib.import_module(module_name)
        except Exception as exc:  # a broken skill module must not kill startup
            logger.error(
                "Skill module '%s' failed to import and was skipped: %s",
                module_name, exc, exc_info=True,
            )
            self._failed_modules.append(module_name)
            return

        found = False
        for attr_name in dir(module):
            candidate = getattr(module, attr_name)
            if (
                isinstance(candidate, type)
                and issubclass(candidate, Skill)
                and candidate is not Skill
            ):
                found = True
                try:
                    skill = candidate()
                except Exception as exc:
                    logger.error(
                        "Skill class '%s.%s' could not be instantiated: %s",
                        module_name, candidate.__name__, exc, exc_info=True,
                    )
                    continue
                self.register(skill)
        if not found:
            logger.warning("Skill module '%s' defines no Skill subclasses.", module_name)

    def register(self, skill: Skill) -> None:
        """Register a skill, checking its declared dependencies first."""
        missing = self._missing_dependencies(skill)
        if missing:
            skill.disable(f"missing dependencies: {', '.join(missing)}")
        if skill.name in self._skills:
            logger.warning(
                "Duplicate skill name '%s' — replacing previous implementation",
                skill.name,
            )
        self._skills[skill.name or type(skill).__name__] = skill
        state = "enabled" if skill.enabled else "disabled"
        logger.info("Loaded skill '%s' (%s)", skill.name, state)

    def reload(self) -> list[str]:
        """Drop all loaded skills and re-discover from scratch."""
        self._skills.clear()
        self._failed_modules.clear()
        return self.load_all()

    def _missing_dependencies(self, skill: Skill) -> list[str]:
        problems: list[str] = []
        for key in skill.required_config_keys:
            if not self._config_value(key):
                problems.append(f"config key '{key}'")
        for package in skill.required_packages:
            try:
                if importlib.util.find_spec(package) is None:
                    problems.append(f"package '{package}'")
            except Exception:
                problems.append(f"package '{package}'")
        return problems

    def _config_value(self, key: str) -> Any:
        cfg = self._config
        if cfg is None:
            return None
        if isinstance(cfg, dict):
            return cfg.get(key)
        return getattr(cfg, key, None)

    # ── dispatch ─────────────────────────────────────────────────────────
    def build_context(self, text: str, **overrides: Any) -> SkillContext:
        """Build a :class:`SkillContext` from registry state plus overrides."""
        kwargs: dict[str, Any] = {
            "text": text,
            "config": self._config,
            "history": self._history,
        }
        kwargs.update(overrides)
        return SkillContext(**kwargs)

    def handle(
        self,
        text: str,
        context: SkillContext | None = None,
    ) -> SkillResult | None:
        """Run the first enabled skill whose ``can_handle(text)`` is True.

        Returns the resulting :class:`SkillResult`, or ``None`` when no
        enabled skill matched (so the caller can fall back to the LLM).
        """
        ctx = context or self.build_context(text)
        from core import perf as _perf      # no-op without an open trace
        for skill in self.enabled_skills:
            try:
                if skill.can_handle(text):
                    logger.info("Skill '%s' matched input: %r", skill.name, text[:80])
                    _perf.stage("dispatch")
                    _perf.begin_stage("execute")
                    result = skill.execute(ctx)
                    _perf.stage("execute")
                    if result is not None:
                        result.skill_name = getattr(skill, "name", "") or type(skill).__name__
                    return result
            except Exception:
                _perf.stage("execute")
                logger.exception("Skill '%s' crashed while handling input", skill.name)
        return None

    # ── accessors ────────────────────────────────────────────────────────
    @property
    def skills(self) -> list[Skill]:
        """All registered skills, enabled and disabled."""
        return list(self._skills.values())

    @property
    def enabled_skills(self) -> list[Skill]:
        """Skills that passed dependency checks and may be invoked."""
        return [skill for skill in self._skills.values() if skill.enabled]

    @property
    def failed_modules(self) -> list[str]:
        """Names of skill modules that could not be imported."""
        return list(self._failed_modules)

    def get(self, name: str) -> Skill | None:
        """Return the registered skill with the given name, if any."""
        return self._skills.get(name)

    def __len__(self) -> int:
        return len(self._skills)

    def __iter__(self):
        return iter(self._skills.values())
