"""Phase 18 — ElevenLabs TTS key plumbing regression tests.

Root cause (proven by static inspection): ``config/api_keys.json`` carries an
``elevenlabs_api_key`` field, but ``_speak_local`` built the
``create_tts_player`` payload from engine/voice/speed only, so the ElevenLabs
engine was always constructed with an empty key and every utterance failed
(per-utterance 401, logged, no audio).

These tests verify the plumbing fully offline: no network call, no real
speech, no key value ever printed (a synthetic key string is used in a temp
file).
"""

import json
import types

import pytest

import main as main_mod
from main import JarvisLive


@pytest.fixture
def jarvis(monkeypatch, tmp_path):
    j = JarvisLive.__new__(JarvisLive)
    j._local_tts_player = None
    j._tts_player_key = None
    j._local_player = None
    j._barge_in = None
    j._asst_name = "JARViS"
    j._muted = False

    class _Cfg:
        tts_engine = "elevenlabs"
        tts_voice = "v1"
        tts_speed = 1.0

    j.config = _Cfg()

    class _SM:
        def can_transition(self, state):
            return True

        def transition(self, state):
            pass

    class _Pipeline:
        sm = _SM()

    class _UI:
        muted = False

        def write_log(self, *_a, **_k):
            pass

        def set_state(self, *_a, **_k):
            pass

    j.pipeline = _Pipeline()
    j.ui = _UI()

    captured = {}

    class _FakePlayer:
        def speak(self, text):
            captured["spoken"] = text

    def _fake_create_tts_player(config):
        captured["config"] = dict(config)
        return _FakePlayer()

    monkeypatch.setattr("core.tts.create_tts_player", _fake_create_tts_player)

    key_file = tmp_path / "api_keys.json"
    key_file.write_text(
        json.dumps({"elevenlabs_api_key": "SYNTHETIC-TEST-KEY-not-real"}),
        encoding="utf-8",
    )
    monkeypatch.setattr(main_mod, "API_CONFIG_PATH", key_file)
    return j, captured


def test_elevenlabs_engine_receives_key_from_api_keys_json(jarvis):
    j, captured = jarvis
    j._speak_local("hello")
    cfg = captured["config"]
    assert cfg["tts_engine"] == "elevenlabs"
    assert cfg["elevenlabs_api_key"] == "SYNTHETIC-TEST-KEY-not-real"


def test_playback_still_happens_with_plumbed_key(jarvis):
    j, captured = jarvis
    j._speak_local("hello")
    assert captured.get("spoken") == "hello"


def test_missing_key_file_yields_empty_key_without_raising(jarvis, monkeypatch, tmp_path):
    j, captured = jarvis
    monkeypatch.setattr(main_mod, "API_CONFIG_PATH", tmp_path / "absent.json")
    j._speak_local("hello")
    assert captured["config"]["elevenlabs_api_key"] == ""


def test_corrupt_key_file_yields_empty_key_without_raising(jarvis, monkeypatch, tmp_path):
    j, captured = jarvis
    corrupt = tmp_path / "api_keys.json"
    corrupt.write_text("{not json", encoding="utf-8")
    monkeypatch.setattr(main_mod, "API_CONFIG_PATH", corrupt)
    j._speak_local("hello")
    assert captured["config"]["elevenlabs_api_key"] == ""


def test_key_value_is_never_logged(jarvis, monkeypatch, tmp_path, caplog=None):
    j, captured = jarvis
    logged = []
    j.ui.write_log = lambda line: logged.append(line)
    j._speak_local("secret tts run")
    joined = "\n".join(logged)
    assert "SYNTHETIC-TEST-KEY-not-real" not in joined