"""Tests for the new wake-word / push-to-talk config options."""

from core.config import AppConfig


class TestVoiceConfigDefaults:
    def test_defaults(self):
        cfg = AppConfig()
        assert cfg.wake_word_enabled is False       # opt-in, app unchanged
        assert cfg.get_wake_word() == "hey_jarvis"
        assert cfg.get_wake_sensitivity() == 0.5
        assert cfg.get_push_to_talk_key() == "F9"

    def test_update_persists_values(self):
        cfg = AppConfig()
        cfg.wake_word_enabled = True
        cfg.wake_word = "hey jarvis"
        cfg.wake_sensitivity = 0.7
        cfg.push_to_talk_key = "F8"
        assert cfg.is_wake_word_enabled() is True
        assert cfg.get_wake_word() == "hey jarvis"
        assert cfg.get_wake_sensitivity() == 0.7
        assert cfg.get_push_to_talk_key() == "F8"

    def test_empty_values_have_sane_fallbacks(self):
        cfg = AppConfig()
        cfg.wake_word = ""
        cfg.wake_sensitivity = None
        cfg.push_to_talk_key = ""
        assert cfg.get_wake_word() == "hey_jarvis"
        assert cfg.get_wake_sensitivity() == 0.5
        assert cfg.get_push_to_talk_key() == "F9"
