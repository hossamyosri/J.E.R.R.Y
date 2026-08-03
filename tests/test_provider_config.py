"""Tests for core.provider_config — setters, persistence, no deadlocks."""

import json

import pytest

from core.provider_config import ProviderConfig


@pytest.fixture
def pc(tmp_path, monkeypatch):
    import core.provider_config as module
    monkeypatch.setattr(module, "PROVIDERS_JSON", tmp_path / "providers.json")
    cfg = ProviderConfig()
    cfg.load()
    return cfg


def test_set_default_provider_persists(pc, tmp_path):
    pc.set_default_provider("nvidia")
    assert pc.get_default_provider() == "nvidia"
    saved = json.loads((tmp_path / "providers.json").read_text(encoding="utf-8"))
    assert saved["default_provider"] == "nvidia"


def test_set_default_provider_rejects_unknown(pc):
    with pytest.raises(ValueError):
        pc.set_default_provider("not-a-provider")


def test_set_fallback_provider_persists(pc):
    pc.set_fallback_provider("anthropic")
    assert pc.get_fallback_provider() == "anthropic"


def test_set_fallback_provider_none_resets_to_default(pc):
    pc.set_fallback_provider(None)
    assert pc.get_fallback_provider() == "gemini"


def test_update_provider_no_deadlock_and_persists(pc, tmp_path):
    # Regression: update_provider used to call save() while holding the
    # non-reentrant lock, deadlocking the first caller.
    pc.update_provider("openai", {"model": "gpt-4o-mini", "enabled": True})
    prov = pc.get_provider_config("openai")
    assert prov["model"] == "gpt-4o-mini"
    assert prov["enabled"] is True
    saved = json.loads((tmp_path / "providers.json").read_text(encoding="utf-8"))
    assert saved["providers"]["openai"]["model"] == "gpt-4o-mini"


def test_update_provider_obfuscates_api_key(pc):
    pc.update_provider("gemini", {"api_key": "sekrit"})
    raw = pc._data["providers"]["gemini"]["api_key"]
    assert raw != "sekrit" and "sekrit" not in raw
    assert pc.get_provider_config("gemini")["api_key"] == "sekrit"


def test_set_task_routing_and_priority_order(pc):
    pc.set_task_routing({k: "openai" for k in pc.get_task_routing()})
    assert set(pc.get_task_routing().values()) == {"openai"}
    pc.set_priority_order(["openai", "gemini"])
    assert pc.get_priority_order() == ["openai", "gemini"]
