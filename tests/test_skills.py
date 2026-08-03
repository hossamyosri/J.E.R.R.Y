"""Tests for core.skills — auto-discovery, dependency handling and dispatch.

Discovery tests use hermetic on-disk packages (unique per test) so they never
depend on the shipped ``skills/`` directory or third-party libraries.
"""

import sys
import uuid
from pathlib import Path

import pytest

from core.skills.base import Skill, SkillContext, SkillResult
from core.skills.registry import SkillRegistry, discover_skill_modules

_SKILL_A = '''\
from core.skills.base import Skill, SkillContext, SkillResult

class AlphaSkill(Skill):
    name = "alpha"
    description = "Handles alpha requests."
    trigger_patterns = Skill.keyword_patterns("alpha")

    def execute(self, context):
        return SkillResult(success=True, response="alpha done")
'''

_SKILL_B = '''\
from core.skills.base import Skill, SkillContext, SkillResult

class BetaSkill(Skill):
    name = "beta"
    description = "Handles beta requests."
    trigger_patterns = Skill.keyword_patterns("beta")

    def execute(self, context):
        return SkillResult(success=True, response="beta done")
'''

_NO_SKILLS = '''\
VALUE = 42
'''

_BROKEN = '''\
import no_such_module_xyz
'''

_CONFIG_DEPENDENT = '''\
from core.skills.base import Skill, SkillContext, SkillResult

class SecretSkill(Skill):
    name = "secret"
    description = "Needs an API key."
    trigger_patterns = Skill.keyword_patterns("secret")
    required_config_keys = ("gemini_api_key",)

    def execute(self, context):
        return SkillResult(success=True, response="secret done")
'''

_PACKAGE_DEPENDENT = '''\
from core.skills.base import Skill, SkillContext, SkillResult

class PackageSkill(Skill):
    name = "package"
    description = "Needs a package that is never installed."
    trigger_patterns = Skill.keyword_patterns("package")
    required_packages = ("definitely_not_a_real_package_xyz",)

    def execute(self, context):
        return SkillResult(success=True, response="package done")
'''


@pytest.fixture
def skill_package(tmp_path, monkeypatch):
    """Create a unique on-disk package importable as ``skillpkg_<hex>``."""
    pkg_name = f"skillpkg_{uuid.uuid4().hex}"
    pkg_dir = tmp_path / pkg_name
    pkg_dir.mkdir()
    (pkg_dir / "__init__.py").write_text("", encoding="utf-8")
    monkeypatch.syspath_prepend(str(tmp_path))
    yield pkg_dir, pkg_name
    for mod_name in list(sys.modules):
        if mod_name == pkg_name or mod_name.startswith(pkg_name + "."):
            del sys.modules[mod_name]


class TestDiscovery:
    def test_returns_sorted_module_names(self, skill_package):
        pkg_dir, pkg_name = skill_package
        (pkg_dir / "zebra.py").write_text(_SKILL_A, encoding="utf-8")
        (pkg_dir / "alpha.py").write_text(_SKILL_B, encoding="utf-8")
        assert discover_skill_modules(pkg_name) == [
            f"{pkg_name}.alpha",
            f"{pkg_name}.zebra",
        ]

    def test_missing_package_returns_empty(self):
        assert discover_skill_modules("no_such_package_xyz") == []


class TestRegistry:
    def test_loads_all_skill_subclasses(self, skill_package):
        pkg_dir, pkg_name = skill_package
        (pkg_dir / "alpha.py").write_text(_SKILL_A, encoding="utf-8")
        (pkg_dir / "beta.py").write_text(_SKILL_B, encoding="utf-8")

        registry = SkillRegistry(skills_package=pkg_name, load=True)

        assert {s.name for s in registry.skills} == {"alpha", "beta"}
        assert registry.get("alpha") is not None
        assert registry.get("beta") is not None

    def test_disabled_when_config_key_missing(self, skill_package):
        pkg_dir, pkg_name = skill_package
        (pkg_dir / "secret.py").write_text(_CONFIG_DEPENDENT, encoding="utf-8")

        registry = SkillRegistry(skills_package=pkg_name, config={}, load=True)

        skill = registry.get("secret")
        assert skill is not None
        assert skill.enabled is False
        assert "gemini_api_key" in (skill.disabled_reason or "")

    def test_enabled_when_config_key_present(self, skill_package):
        pkg_dir, pkg_name = skill_package
        (pkg_dir / "secret.py").write_text(_CONFIG_DEPENDENT, encoding="utf-8")

        registry = SkillRegistry(
            skills_package=pkg_name,
            config={"gemini_api_key": "sk-123"},
            load=True,
        )

        skill = registry.get("secret")
        assert skill is not None
        assert skill.enabled is True

    def test_disabled_when_package_missing(self, skill_package):
        pkg_dir, pkg_name = skill_package
        (pkg_dir / "pkgdep.py").write_text(_PACKAGE_DEPENDENT, encoding="utf-8")

        registry = SkillRegistry(skills_package=pkg_name, load=True)

        skill = registry.get("package")
        assert skill is not None
        assert skill.enabled is False
        assert "psutil" not in (skill.disabled_reason or "")  # different package
        assert "definitely_not_a_real_package_xyz" in (skill.disabled_reason or "")

    def test_broken_module_skipped_without_crash(self, skill_package):
        pkg_dir, pkg_name = skill_package
        (pkg_dir / "broken.py").write_text(_BROKEN, encoding="utf-8")
        (pkg_dir / "alpha.py").write_text(_SKILL_A, encoding="utf-8")

        registry = SkillRegistry(skills_package=pkg_name, load=True)

        assert registry.get("alpha") is not None
        assert registry.failed_modules == [f"{pkg_name}.broken"]

    def test_module_without_skills_is_ignored(self, skill_package):
        pkg_dir, pkg_name = skill_package
        (pkg_dir / "helper.py").write_text(_NO_SKILLS, encoding="utf-8")

        registry = SkillRegistry(skills_package=pkg_name, load=True)

        assert len(registry) == 0
        assert registry.failed_modules == []

    def test_reload_rediscovers(self, skill_package):
        pkg_dir, pkg_name = skill_package
        (pkg_dir / "alpha.py").write_text(_SKILL_A, encoding="utf-8")

        registry = SkillRegistry(skills_package=pkg_name, load=True)
        assert registry.get("alpha") is not None
        registry._skills.clear()

        registry.reload()
        assert registry.get("alpha") is not None


class TestDispatch:
    def test_handle_returns_first_matching_result(self, skill_package):
        pkg_dir, pkg_name = skill_package
        (pkg_dir / "alpha.py").write_text(_SKILL_A, encoding="utf-8")
        (pkg_dir / "beta.py").write_text(_SKILL_B, encoding="utf-8")

        registry = SkillRegistry(skills_package=pkg_name, load=True)
        result = registry.handle("do the alpha thing")

        assert result is not None
        assert result.response == "alpha done"

    def test_handle_returns_none_when_no_match(self, skill_package):
        pkg_dir, pkg_name = skill_package
        (pkg_dir / "alpha.py").write_text(_SKILL_A, encoding="utf-8")

        registry = SkillRegistry(skills_package=pkg_name, load=True)
        assert registry.handle("something completely unrelated") is None

    def test_disabled_skills_never_run(self, skill_package):
        pkg_dir, pkg_name = skill_package
        (pkg_dir / "secret.py").write_text(_CONFIG_DEPENDENT, encoding="utf-8")

        registry = SkillRegistry(skills_package=pkg_name, config={}, load=True)
        assert registry.handle("tell me the secret") is None

    def test_can_handle_case_insensitive(self, skill_package):
        pkg_dir, pkg_name = skill_package
        (pkg_dir / "alpha.py").write_text(_SKILL_A, encoding="utf-8")

        registry = SkillRegistry(skills_package=pkg_name, load=True)
        assert registry.handle("ALPHA!") is not None

    def test_execute_receives_context(self):
        seen = {}

        class ContextProbeSkill(Skill):
            name = "probe"
            description = "Records the context it receives."
            trigger_patterns = Skill.keyword_patterns("probe")

            def execute(self, context):
                seen["text"] = context.text
                seen["config"] = context.config
                seen["history"] = context.history
                return SkillResult(success=True, response="ok")

        registry = SkillRegistry(load=False)
        registry.register(ContextProbeSkill())

        result = registry.handle(
            "probe me", context=SkillContext(text="probe me", config={"a": 1}, history=[1, 2])
        )

        assert result is not None
        assert seen == {"text": "probe me", "config": {"a": 1}, "history": [1, 2]}


class TestShippedSkills:
    def test_open_app_skill_is_discovered_and_loaded(self):
        """The real skills/ package must yield the shipped open_app skill."""
        registry = SkillRegistry()
        skill = registry.get("open_app")
        assert skill is not None
        assert skill.enabled is True
        assert registry.get("system_info") is not None
