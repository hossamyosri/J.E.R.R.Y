"""Headless (offscreen) smoke tests for the HUD SettingsOverlay panel.

Builds the overlay with every config-path constant redirected to a temp dir so
the real config/ is never touched, then exercises validation and the full
SAVE & APPLY path (config.yaml + api_keys.json + providers.json).
"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import json

import pytest

pytest.importorskip("PyQt6")

import core.config as core_cfg_module
import core.provider_config as provider_config_module
import memory.config_manager as config_manager_module
import ui as ui_module


@pytest.fixture
def settings_env(tmp_path, monkeypatch):
    """Redirect every config path the panel writes to, then return helpers."""
    cfg_dir = tmp_path / "config"
    cfg_dir.mkdir()

    monkeypatch.setattr(core_cfg_module, "CONFIG_DIR", cfg_dir)
    monkeypatch.setattr(core_cfg_module, "CONFIG_YAML", cfg_dir / "config.yaml")
    monkeypatch.setattr(core_cfg_module, "API_KEYS_PATH", cfg_dir / "api_keys.json")
    monkeypatch.setattr(config_manager_module, "CONFIG_FILE", cfg_dir / "api_keys.json")
    monkeypatch.setattr(provider_config_module, "PROVIDERS_JSON", cfg_dir / "providers.json")
    monkeypatch.setattr(ui_module, "CONFIG_DIR", cfg_dir)
    monkeypatch.setattr(ui_module, "API_FILE", cfg_dir / "api_keys.json")

    from PyQt6.QtWidgets import QApplication
    app = QApplication.instance() or QApplication([])

    provider_config_module.config.load()  # reset singleton state to defaults

    from ui import SettingsOverlay
    cfg = core_cfg_module.AppConfig.load()
    overlay = SettingsOverlay(cfg)
    return {
        "app": app,
        "cfg": cfg,
        "overlay": overlay,
        "cfg_dir": cfg_dir,
    }


def _fill_valid(ov):
    ov._wake_cb.setChecked(True)
    ov._wake_input.setText("hey jarvis")
    ov._sens_slider.setValue(70)
    ov._barge_cb.setChecked(False)
    ov._debounce_spin.setValue(300)
    ov._tts_combo.setCurrentIndex(ov._tts_combo.findData("elevenlabs"))
    ov._voice_input.setText("rachel")
    ov._speed_spin.setValue(1.25)
    ov._el_key.setText("sk-el-123")
    ov._llm_default_combo.setCurrentIndex(ov._llm_default_combo.findData("openai"))
    ov._model_input.setText("gpt-4o-mini")
    ov._color_input.setText("#00d4ff")
    ov._select_theme("cyber_cyan")
    ov._degraded_cb.setChecked(True)


class TestBuildAndDefaults:
    def test_builds_with_defaults(self, settings_env):
        ov = settings_env["overlay"]
        assert ov._wake_cb.isChecked() is False
        assert ov._llm_default_combo.currentData() == "gemini"
        assert ov._llm_fallback_combo.currentData() == "gemini"
        assert ov._model_input.text() == "gemini-2.0-flash"
        assert ov._news_list.count() == 5
        assert ov._news_list.item(0).text() == "gemini"
        assert ov._degraded_cb.isChecked() is False
        assert ov._warn_lbl is not None

    def test_default_providers_come_from_registry(self, settings_env):
        from core.provider_registry import get_registered_providers
        ov = settings_env["overlay"]
        default_data = [ov._llm_default_combo.itemData(i)
                        for i in range(ov._llm_default_combo.count())]
        assert default_data == get_registered_providers()

    def test_fallback_combo_includes_none(self, settings_env):
        ov = settings_env["overlay"]
        assert ov._llm_fallback_combo.itemData(0) == ""
        assert ov._llm_fallback_combo.count() == 6  # NONE + 5 providers


class TestValidation:
    def test_empty_model_blocks(self, settings_env):
        ov = settings_env["overlay"]
        ov._model_input.setText("")
        err, warn = ov._validate()
        assert err is not None and "model" in err.lower()

    def test_invalid_hex_blocks(self, settings_env):
        ov = settings_env["overlay"]
        _fill_valid(ov)
        ov._color_input.setText("not-a-color")
        err, warn = ov._validate()
        assert err is not None and "hex" in err.lower()

    def test_empty_news_blocks(self, settings_env):
        ov = settings_env["overlay"]
        _fill_valid(ov)
        ov._news_list.clear()
        err, warn = ov._validate()
        assert err is not None and "news" in err.lower()

    def test_missing_default_key_warns(self, settings_env):
        ov = settings_env["overlay"]
        _fill_valid(ov)
        err, warn = ov._validate()
        assert err is None
        assert warn is not None and "no API key" in warn


class TestSaveAndApply:
    def test_save_persists_all_sources(self, settings_env):
        ov, cfg_dir = settings_env["overlay"], settings_env["cfg_dir"]
        _fill_valid(ov)
        applied = []
        ov.applied.connect(lambda: applied.append(True))
        ov._save()
        assert applied == [True]
        assert ov.isVisible() is False

        cfg = settings_env["cfg"]
        assert cfg.wake_word_enabled is True
        assert cfg.wake_word == "hey jarvis"
        assert cfg.wake_sensitivity == 0.7
        assert cfg.barge_in_enabled is False
        assert cfg.barge_in_debounce_ms == 300
        assert cfg.tts_engine == "elevenlabs"
        assert cfg.tts_voice == "rachel"
        assert cfg.tts_speed == 1.25
        assert cfg.ui_color == "#00d4ff"
        assert cfg.theme == "cyber_cyan"
        assert cfg.allow_degraded_start is True

        api = json.loads((cfg_dir / "api_keys.json").read_text(encoding="utf-8"))
        assert api["wake_word_enabled"] is True
        assert api["elevenlabs_api_key"] == "sk-el-123"
        assert api["theme"] == "cyber_cyan"

        providers = json.loads((cfg_dir / "providers.json").read_text(encoding="utf-8"))
        assert providers["default_provider"] == "openai"
        assert set(providers["task_routing"].values()) == {"openai"}
        assert providers["priority_order"][0] == "openai"
        assert providers["providers"]["openai"]["model"] == "gpt-4o-mini"
        assert providers["providers"]["openai"]["enabled"] is True

    def test_save_news_order_reordered(self, settings_env):
        ov, cfg = settings_env["overlay"], settings_env["cfg"]
        _fill_valid(ov)
        ov._news_list.setCurrentRow(0)
        ov._news_down()
        ov._save()
        assert cfg.news_sources[0] == "newsapi"
        assert cfg.news_sources[1] == "gemini"

    def test_cancel_hides_without_saving(self, settings_env):
        ov, cfg_dir = settings_env["overlay"], settings_env["cfg_dir"]
        ov._cancel()
        assert ov.isVisible() is False
        assert not (cfg_dir / "config.yaml").exists()

    def test_theme_untouched_when_not_selected(self, settings_env):
        # Saving without touching the theme dots must NOT blank the persisted
        # theme — the effective default is preserved instead.
        ov, cfg = settings_env["overlay"], settings_env["cfg"]
        _fill_valid(ov)
        ov._sel_theme = ""  # simulate: no theme dot clicked
        ov._save()
        assert cfg.theme == "midnight_calm"
