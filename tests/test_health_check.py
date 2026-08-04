"""Tests for core.health_check — startup self-diagnostic."""

import json
import sys
import types
from types import SimpleNamespace

import pytest
import requests

from core import health_check as hc
from core.config import AppConfig
from core.health_check import (
    HealthCheckResult,
    check_config,
    check_llm_endpoint,
    check_microphone,
    check_tts,
    check_wake_word,
    critical_failures,
    print_startup_summary,
    run_startup_diagnostics,
)


class TestHealthCheckResult:
    def test_bool_reflects_passed(self):
        assert bool(HealthCheckResult("c", True, "ok", False)) is True
        assert bool(HealthCheckResult("c", False, "bad", False)) is False


class TestCriticalFailures:
    def test_filters_failed_and_critical(self):
        results = [
            HealthCheckResult("a", True, "ok", True),
            HealthCheckResult("b", False, "bad", True),
            HealthCheckResult("c", False, "bad", False),
        ]
        failed = critical_failures(results)
        assert [r.name for r in failed] == ["b"]


class TestCheckConfig:
    def test_missing_files_use_defaults(self, monkeypatch, tmp_path):
        monkeypatch.setattr(hc, "CONFIG_YAML", tmp_path / "config.yaml")
        monkeypatch.setattr(hc, "API_KEYS_PATH", tmp_path / "api_keys.json")
        r = check_config()
        assert r.passed is True
        assert r.is_critical is True  # config is a critical check

    def test_bad_yaml_is_critical_failure(self, monkeypatch, tmp_path):
        yaml_path = tmp_path / "config.yaml"
        yaml_path.write_text("{invalid", encoding="utf-8")
        monkeypatch.setattr(hc, "CONFIG_YAML", yaml_path)
        monkeypatch.setattr(hc, "API_KEYS_PATH", tmp_path / "api_keys.json")
        r = check_config()
        assert r.passed is False
        assert r.is_critical is True

    def test_valid_yaml_and_api_keys(self, monkeypatch, tmp_path):
        yaml_path = tmp_path / "config.yaml"
        yaml_path.write_text("stt_engine: whisper\n", encoding="utf-8")
        keys_path = tmp_path / "api_keys.json"
        keys_path.write_text('{"gemini_api_key": "x"}', encoding="utf-8")
        monkeypatch.setattr(hc, "CONFIG_YAML", yaml_path)
        monkeypatch.setattr(hc, "API_KEYS_PATH", keys_path)
        monkeypatch.setattr(hc, "_backup_legacy_config", lambda: None)
        r = check_config()
        assert r.passed is True

    def test_bad_api_keys_is_critical_failure(self, monkeypatch, tmp_path):
        yaml_path = tmp_path / "config.yaml"
        yaml_path.write_text("stt_engine: whisper\n", encoding="utf-8")
        keys_path = tmp_path / "api_keys.json"
        keys_path.write_text("{not json", encoding="utf-8")
        monkeypatch.setattr(hc, "CONFIG_YAML", yaml_path)
        monkeypatch.setattr(hc, "API_KEYS_PATH", keys_path)
        r = check_config()
        assert r.passed is False
        assert r.is_critical is True


class TestCheckMicrophone:
    # sounddevice.query_devices() returns plain dict entries (verified on
    # sounddevice 0.5.5: `type(sd.query_devices()[0])` is `dict`), NOT
    # attribute-style objects — dict access is what the check must handle.

    def test_no_input_device_fails(self, monkeypatch):
        fake_sd = types.ModuleType("sounddevice")
        fake_sd.query_devices = lambda: [
            {"name": "Speaker", "max_input_channels": 0},
        ]
        monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)
        r = check_microphone()
        assert r.passed is False
        assert r.is_critical is True

    def test_input_device_present(self, monkeypatch):
        fake_sd = types.ModuleType("sounddevice")
        fake_sd.query_devices = lambda: [
            {"name": "Microphone (C-Media(R) Audio)", "max_input_channels": 2},
            {"name": "Speaker", "max_input_channels": 0},
        ]
        monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)
        r = check_microphone()
        assert r.passed is True
        assert r.is_critical is True
        assert "Microphone" in r.message
        assert "1 input device" in r.message

    def test_many_dict_devices_reported_with_count(self, monkeypatch):
        # Regression: the old getattr()-based code returned
        # "No input (microphone) device found" for this exact shape even
        # though 8 working input devices were listed.
        fake_sd = types.ModuleType("sounddevice")
        fake_sd.query_devices = lambda: [
            {
                "name": f"Microphone {i}",
                "index": i,
                "hostapi": 0,
                "max_input_channels": 2,
                "max_output_channels": 0,
                "default_samplerate": 44100.0,
            }
            for i in range(8)
        ]
        monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)
        r = check_microphone()
        assert r.passed is True
        assert r.is_critical is True
        assert "8 input device(s)" in r.message
        assert "Microphone 0" in r.message

    def test_attribute_style_devices_still_work(self, monkeypatch):
        # Fallback path: attribute-based entries (other versions/mocks).
        fake_sd = types.ModuleType("sounddevice")
        fake_sd.query_devices = lambda: [
            SimpleNamespace(name="Attribute Mic", max_input_channels=2),
        ]
        monkeypatch.setitem(sys.modules, "sounddevice", fake_sd)
        r = check_microphone()
        assert r.passed is True
        assert "Attribute Mic" in r.message


class FakeProvider:
    """Minimal stand-in for a registry provider (mirrors ``is_available``)."""

    def __init__(self, available: bool = True):
        self.is_available = available


def _fake_provider_config(enabled_names=("gemini",), default_enabled=False):
    """A ProviderConfig stand-in where only *enabled_names* are enabled."""
    return SimpleNamespace(
        load=lambda: None,
        provider_enabled=lambda name: (
            default_enabled if default_enabled else name in enabled_names
        ),
    )


class TestCheckLlmEndpoint:
    def test_gemini_key_present_passes_without_local_endpoint(self, monkeypatch):
        # A correctly configured Gemini setup must pass even when Ollama (or
        # any local HTTP endpoint) is not running — no probe may be attempted.
        cfg = AppConfig()
        cfg.llm_provider = "gemini"
        monkeypatch.setattr(hc, "get_registered_providers", lambda: ["gemini"])
        monkeypatch.setattr(hc, "provider_config", _fake_provider_config(["gemini"]))
        monkeypatch.setattr(hc, "create_provider", lambda name: FakeProvider(available=True))

        def fail_get(*a, **k):
            raise AssertionError("no local endpoint probe should happen for a cloud provider")

        monkeypatch.setattr(hc.requests, "get", fail_get)
        r = check_llm_endpoint(cfg)
        assert r.passed is True
        assert r.is_critical is True
        assert "gemini" in r.message

    def test_gemini_missing_key_is_critical_failure(self, monkeypatch):
        cfg = AppConfig()
        cfg.llm_provider = "gemini"
        monkeypatch.setattr(hc, "get_registered_providers", lambda: ["gemini"])
        monkeypatch.setattr(hc, "provider_config", _fake_provider_config(["gemini"]))
        monkeypatch.setattr(hc, "create_provider", lambda name: FakeProvider(available=False))

        def fail_get(*a, **k):
            raise AssertionError("no probe when the provider name is in the registry")

        monkeypatch.setattr(hc.requests, "get", fail_get)
        r = check_llm_endpoint(cfg)
        assert r.passed is False
        assert r.is_critical is True
        assert "gemini" in r.message

    def test_uses_registry_not_hardcoded_provider(self, monkeypatch):
        # config.yaml says ollama, but the registry (the runtime's source of
        # truth) has gemini enabled+available → the check passes on gemini and
        # never tries the unreachable localhost:9999 endpoint.
        cfg = AppConfig()
        cfg.llm_provider = "ollama"
        cfg.llm_url = "http://localhost:9999"
        monkeypatch.setattr(hc, "get_registered_providers", lambda: ["gemini", "openai"])
        monkeypatch.setattr(
            hc, "provider_config",
            _fake_provider_config(["gemini", "openai"]),
        )
        monkeypatch.setattr(
            hc, "create_provider",
            lambda name: FakeProvider(available=(name == "gemini")),
        )

        def fail_get(*a, **k):
            raise AssertionError("no local probe — registry provider already validated")

        monkeypatch.setattr(hc.requests, "get", fail_get)
        r = check_llm_endpoint(cfg)
        assert r.passed is True
        assert "gemini" in r.message
        assert "ollama" not in r.message

    def test_gemini_configured_via_env_key_passes(self, monkeypatch):
        # End-to-end with the REAL provider machinery: env key + registry.
        monkeypatch.setenv("GEMINI_API_KEY", "test-key-abc")
        real_pc = hc.provider_config
        fake_data = {
            "default_provider": "gemini",
            "providers": {"gemini": {"enabled": True, "api_key": ""}},
        }
        monkeypatch.setattr(real_pc, "load", lambda: fake_data)
        monkeypatch.setattr(real_pc, "_data", fake_data)
        cfg = AppConfig()
        cfg.llm_provider = "gemini"

        def fail_get(*a, **k):
            raise AssertionError("no local probe for gemini")

        monkeypatch.setattr(hc.requests, "get", fail_get)
        r = check_llm_endpoint(cfg)
        assert r.passed is True
        assert "gemini" in r.message

    def test_ollama_local_endpoint_fallback(self, monkeypatch):
        # No registry provider enabled → fall back to the legacy local probe.
        cfg = AppConfig()
        cfg.llm_provider = "ollama"
        cfg.llm_url = "http://localhost:11434"
        monkeypatch.setattr(hc, "get_registered_providers", lambda: ["gemini"])
        monkeypatch.setattr(hc, "provider_config", _fake_provider_config([]))
        monkeypatch.setattr(hc, "create_provider", lambda name: FakeProvider(available=False))
        monkeypatch.setattr(
            hc.requests, "get",
            lambda *a, **k: SimpleNamespace(status_code=200),
        )
        r = check_llm_endpoint(cfg)
        assert r.passed is True
        assert "ollama" in r.message

    def test_unreachable_local_endpoint_is_critical_failure(self, monkeypatch):
        cfg = AppConfig()
        cfg.llm_provider = "openai"
        cfg.llm_url = "http://localhost:1234"
        monkeypatch.setattr(hc, "get_registered_providers", lambda: ["gemini"])
        monkeypatch.setattr(hc, "provider_config", _fake_provider_config([]))
        monkeypatch.setattr(hc, "create_provider", lambda name: FakeProvider(available=False))

        def boom(*a, **k):
            raise requests.ConnectionError("refused")

        monkeypatch.setattr(hc.requests, "get", boom)
        r = check_llm_endpoint(cfg)
        assert r.passed is False
        assert r.is_critical is True
        assert "1234" in r.message

    def test_no_provider_enabled_is_critical_failure(self, monkeypatch):
        cfg = AppConfig()
        cfg.llm_provider = ""   # nothing configured anywhere
        monkeypatch.setattr(hc, "get_registered_providers", lambda: ["gemini"])
        monkeypatch.setattr(hc, "provider_config", _fake_provider_config([]))
        monkeypatch.setattr(hc, "create_provider", lambda name: FakeProvider(available=False))
        monkeypatch.setattr(
            hc.requests, "get",
            lambda *a, **k: SimpleNamespace(status_code=200),
        )
        r = check_llm_endpoint(cfg)
        assert r.passed is False
        assert r.is_critical is True
        assert "no LLM provider is enabled" in r.message


class TestDegradedStart:
    def test_env_var_enables_degraded(self, monkeypatch):
        cfg = AppConfig()
        assert hc.allow_degraded_start(cfg) is False
        for val in ("1", "true", "yes", "on", "y"):
            monkeypatch.setenv("MARKL_ALLOW_DEGRADED_START", val)
            assert hc.allow_degraded_start(cfg) is True
        monkeypatch.setenv("MARKL_ALLOW_DEGRADED_START", "0")
        assert hc.allow_degraded_start(cfg) is False

    def test_config_flag_enables_degraded(self, monkeypatch):
        monkeypatch.delenv("MARKL_ALLOW_DEGRADED_START", raising=False)
        cfg = AppConfig()
        cfg.allow_degraded_start = True
        assert hc.allow_degraded_start(cfg) is True
        cfg.allow_degraded_start = False
        assert hc.allow_degraded_start(cfg) is False

    def test_should_block_by_default_with_critical_failure(self, monkeypatch):
        monkeypatch.delenv("MARKL_ALLOW_DEGRADED_START", raising=False)
        monkeypatch.setattr(hc, "AppConfig", SimpleNamespace(load=lambda: AppConfig()))
        results = [HealthCheckResult("llm_endpoint", False, "down", True)]
        assert hc.should_block_startup(results) is True
        assert hc.should_block_startup(results, AppConfig()) is True

    def test_should_block_false_with_override(self, monkeypatch):
        results = [HealthCheckResult("llm_endpoint", False, "down", True)]
        monkeypatch.setenv("MARKL_ALLOW_DEGRADED_START", "1")
        assert hc.should_block_startup(results) is False

    def test_should_block_false_without_critical_failures(self):
        results = [HealthCheckResult("microphone", False, "no mic", False)]
        assert hc.should_block_startup(results) is False

    def test_degraded_summary_hints_override(self, capsys):
        results = [HealthCheckResult("microphone", False, "no mic", True)]
        print_startup_summary(results, allow_degraded=True)
        out = capsys.readouterr().out
        assert "DEGRADED" in out
        assert "MARKL_ALLOW_DEGRADED_START" in out

    def test_blocked_summary_hints_override(self, capsys):
        results = [HealthCheckResult("microphone", False, "no mic", True)]
        print_startup_summary(results, allow_degraded=False)
        out = capsys.readouterr().out
        assert "will not start" in out
        assert "MARKL_ALLOW_DEGRADED_START" in out


class TestCheckTts:
    def _fake_tts(self, monkeypatch, factory=None, kokoro_available=False):
        fake_tts = types.ModuleType("core.tts")
        fake_tts.create_tts_player = factory or (lambda cfg: object())
        monkeypatch.setitem(sys.modules, "core.tts", fake_tts)
        if kokoro_available:
            monkeypatch.setitem(sys.modules, "kokoro", types.ModuleType("kokoro"))

    def test_engine_ok_non_critical(self, monkeypatch):
        self._fake_tts(monkeypatch)
        cfg = AppConfig()
        cfg.tts_engine = "edgetts"
        r = check_tts(cfg)
        assert r.passed is True
        assert r.is_critical is False

    def test_engine_failure_is_non_critical(self, monkeypatch):
        def boom(cfg):
            raise RuntimeError("engine broken")

        self._fake_tts(monkeypatch, factory=boom)
        cfg = AppConfig()
        cfg.tts_engine = "edgetts"
        r = check_tts(cfg)
        assert r.passed is False
        assert r.is_critical is False

    def test_kokoro_uses_lazy_import(self, monkeypatch):
        self._fake_tts(monkeypatch, kokoro_available=True)
        cfg = AppConfig()
        cfg.tts_engine = "kokoro"
        r = check_tts(cfg)
        assert r.passed is True


class TestCheckWakeWord:
    def test_disabled_wake_word_passes(self):
        cfg = AppConfig()
        cfg.wake_word_enabled = False
        r = check_wake_word(cfg)
        assert r.passed is True
        assert r.is_critical is False

    def test_unknown_word_reports_resolution_instruction(self):
        cfg = AppConfig()
        cfg.wake_word_enabled = True
        cfg.wake_word = "hi"
        r = check_wake_word(cfg)
        assert r.passed is False
        assert r.is_critical is False
        assert "models/wake_word" in r.message
        assert "CUSTOM_WAKE_MODEL.md" in r.message

    def test_resolvable_word_passes(self, monkeypatch):
        # check_wake_word imports the resolver lazily, so patch it in its
        # source module rather than on core.health_check.
        import core.voice.wake_word as ww
        monkeypatch.setattr(
            ww, "resolve_wake_word_models",
            lambda words, custom_search_dirs=None: (["hey_jarvis"], [], []),
        )
        monkeypatch.setitem(sys.modules, "core.voice.wake_word", ww)
        cfg = AppConfig()
        cfg.wake_word_enabled = True
        cfg.wake_word = "hey jarvis"
        r = check_wake_word(cfg)
        assert r.passed is True
        assert "hey_jarvis" in r.message


class TestRunStartupDiagnostics:
    def test_runs_checks_in_order_and_logs(self, monkeypatch, capsys):
        calls = []

        def fake_check(config):
            calls.append(config)
            return HealthCheckResult("fake", True, "ok", False)

        monkeypatch.setattr(hc, "_DIAGNOSTIC_CHECKS", (fake_check,))
        monkeypatch.setattr(hc, "AppConfig", SimpleNamespace(load=lambda: "cfg"))
        results = run_startup_diagnostics()
        assert calls == ["cfg"]
        assert len(results) == 1
        assert results[0].name == "fake"

        # Results also land in the startup summary printer
        print_startup_summary(results)
        out = capsys.readouterr().out
        assert "STARTUP DIAGNOSTICS" in out

    def test_summary_reports_critical_failures(self, capsys):
        results = [
            HealthCheckResult("microphone", False, "no mic", True),
            HealthCheckResult("tts", True, "ok", False),
        ]
        print_startup_summary(results)
        out = capsys.readouterr().out
        assert "CRITICAL" in out
        assert "no mic" in out
