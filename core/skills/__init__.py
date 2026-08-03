"""Skill/plugin framework — base classes and auto-discovering registry."""

from core.skills.base import Skill, SkillContext, SkillResult
from core.skills.registry import SkillRegistry, discover_skill_modules

__all__ = [
    "Skill",
    "SkillContext",
    "SkillResult",
    "SkillRegistry",
    "discover_skill_modules",
]
