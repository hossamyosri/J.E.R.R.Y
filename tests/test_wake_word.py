"""Tests for core.voice.wake_word — model resolution + graceful fallback."""

import sys
import types

import pytest

from core.voice.wake_word import (
    WakeWordListener,
    resolve_wake_word_model,
    resolve_wake_word_models,
)


class TestResolveWakeWordModel:
    def test_builtin_aliases(self):
        assert resolve_wake_word_model("alexa") == ("alexa", None, None)
        assert resolve_wake_word_model("hey jarvis") == ("hey_jarvis", None, None)
        assert resolve_wake_word_model("Hey_Jarvis") == ("hey_jarvis", None, None)
        assert resolve_wake_word_model("jarvis") == ("hey_jarvis", None, None)
        assert resolve_wake_word_model("hey mycroft") == ("hey_mycroft", None, None)
        assert resolve_wake_word_model("timers") == ("timer", None, None)
        assert resolve_wake_word_model("current weather") == ("weather", None, None)

    def test_unknown_word_falls_back_with_warning(self):
        name, path, warning = resolve_wake_word_model("mark")
        assert name == "hey_jarvis"
        assert path is None
        assert warning is not None
        assert "mark" in warning

    def test_fallback_warning_lists_valid_builtin_names(self):
        _, _, warning = resolve_wake_word_model("hi")
        for valid in ("alexa", "hey_jarvis", "hey_mycroft", "hey_rhasspy", "timer", "weather"):
            assert valid in warning

    def test_unknown_word_falls_back_to_builtin_name(self):
        name, _, _ = resolve_wake_word_model("hi")
        assert name == "hey_jarvis"

    def test_all_pretrained_names_resolve(self):
        from core.voice.wake_word import PRETRAINED_MODELS
        for valid in PRETRAINED_MODELS:
            assert resolve_wake_word_model(valid)[0] == valid

    def test_empty_wake_word_falls_back(self):
        name, _, warning = resolve_wake_word_model("")
        assert name == "hey_jarvis"
        assert warning is not None

    def test_custom_model_dir_is_used(self, tmp_path):
        model_file = tmp_path / "mark.onnx"
        model_file.write_bytes(b"fake-onnx")
        name, path, warning = resolve_wake_word_model(
            "mark", custom_search_dirs=[tmp_path],
        )
        assert name == "mark"
        assert path == str(model_file)
        assert warning is None


class TestResolveWakeWordModels:
    def test_mixed_builtin_and_custom(self, tmp_path):
        (tmp_path / "mark.onnx").write_bytes(b"fake-onnx")
        builtin, custom, warnings = resolve_wake_word_models(
            ["hey jarvis", "mark"], custom_search_dirs=[tmp_path],
        )
        assert builtin == ["hey_jarvis"]
        assert custom == [str(tmp_path / "mark.onnx")]
        assert warnings == []

    def test_unknown_words_fall_back_with_warnings(self):
        builtin, custom, warnings = resolve_wake_word_models(["hi"])
        assert builtin == ["hey_jarvis"]
        assert custom == []
        assert len(warnings) == 1
        assert "hi" in warnings[0]

    def test_empty_input_falls_back_quietly(self):
        builtin, custom, warnings = resolve_wake_word_models([])
        assert builtin == ["hey_jarvis"]
        assert custom == []
        assert warnings == []

    def test_duplicate_builtin_names_deduplicated(self):
        builtin, _, _ = resolve_wake_word_models(["hey jarvis", "jarvis"])
        assert builtin == ["hey_jarvis"]


class TestWakeWordListenerWithoutEngine:
    """openwakeword is an optional dep — the listener must degrade cleanly."""

    @pytest.fixture(autouse=True)
    def _hide_openwakeword(self, monkeypatch):
        monkeypatch.setitem(sys.modules, "openwakeword", None)
        monkeypatch.setitem(sys.modules, "openwakeword.model", None)
        yield

    def test_unavailable_when_missing(self):
        listener = WakeWordListener(callback=lambda: None, wake_word="mark")
        assert listener.available is False
        assert "openwakeword" in listener.unavailable_reason

    def test_start_and_stop_are_safe_noops(self):
        listener = WakeWordListener(callback=lambda: None, wake_word="hey jarvis")
        assert listener.start() is False
        assert listener.is_running is False
        listener.stop()  # must not raise

    def test_falls_back_to_builtin_name(self):
        listener = WakeWordListener(callback=lambda: None, wake_word="mark")
        assert listener.wake_word == "hey_jarvis"

    def test_custom_model_resolution_survives_missing_engine(self, tmp_path):
        (tmp_path / "mark.onnx").write_bytes(b"fake-onnx")
        listener = WakeWordListener(
            callback=lambda: None, wake_word="mark", custom_model_dirs=[tmp_path],
        )
        # Resolution picked the custom model; engine still unavailable.
        assert listener.wake_word == "mark"
        assert listener.available is False


class TestWakeWordListenerOnnxFallback:
    """openWakeWord must use the ONNX backend when tflite-runtime is absent.

    tflite-runtime has no wheel for Python 3.12 on Windows, so the listener
    must explicitly request ``inference_framework="onnx"`` instead of leaving
    the load half-failed with only a "switching to onnxruntime" warning.
    """

    @pytest.fixture
    def fake_openwakeword(self, monkeypatch):
        instances = []

        class FakeModel:
            def __init__(self, *args, **kwargs):
                instances.append(kwargs)

            def predict(self, frame):
                return {}

        fake_pkg = types.ModuleType("openwakeword")
        fake_model_mod = types.ModuleType("openwakeword.model")
        fake_model_mod.Model = FakeModel
        fake_pkg.model = fake_model_mod
        monkeypatch.setitem(sys.modules, "openwakeword", fake_pkg)
        monkeypatch.setitem(sys.modules, "openwakeword.model", fake_model_mod)
        return instances

    @staticmethod
    def _hide_tflite(monkeypatch):
        monkeypatch.setitem(sys.modules, "tflite_runtime", None)
        monkeypatch.setitem(sys.modules, "tflite_runtime.interpreter", None)

    @staticmethod
    def _provide_tflite(monkeypatch):
        fake_tflite = types.ModuleType("tflite_runtime")
        fake_interp = types.ModuleType("tflite_runtime.interpreter")
        fake_tflite.interpreter = fake_interp
        monkeypatch.setitem(sys.modules, "tflite_runtime", fake_tflite)
        monkeypatch.setitem(sys.modules, "tflite_runtime.interpreter", fake_interp)

    def test_uses_onnx_when_tflite_absent(self, monkeypatch, fake_openwakeword):
        self._hide_tflite(monkeypatch)
        listener = WakeWordListener(callback=lambda: None, wake_word="hey jarvis")
        assert listener.available is True
        kwargs = fake_openwakeword[0]
        assert kwargs["inference_framework"] == "onnx"
        assert kwargs["wakeword_models"] == ["hey_jarvis"]

    def test_uses_tflite_when_available(self, monkeypatch, fake_openwakeword):
        self._provide_tflite(monkeypatch)
        listener = WakeWordListener(callback=lambda: None, wake_word="hey jarvis")
        assert listener.available is True
        assert fake_openwakeword[0]["inference_framework"] == "tflite"

    def test_custom_onnx_model_always_uses_onnx(self, monkeypatch, fake_openwakeword, tmp_path):
        (tmp_path / "mark.onnx").write_bytes(b"fake-onnx")
        listener = WakeWordListener(
            callback=lambda: None, wake_word="mark", custom_model_dirs=[tmp_path],
        )
        assert listener.available is True
        kwargs = fake_openwakeword[0]
        assert kwargs["inference_framework"] == "onnx"
        assert kwargs["custom_model_paths"] == [str(tmp_path / "mark.onnx")]

    def test_invalid_word_falls_back_with_clear_log_listing_valid_names(
        self, monkeypatch, fake_openwakeword, caplog
    ):
        self._hide_tflite(monkeypatch)
        with caplog.at_level("WARNING", logger="core.voice.wake_word"):
            listener = WakeWordListener(callback=lambda: None, wake_word="hi")
        assert listener.wake_word == "hey_jarvis"
        assert listener.available is True
        assert "not a built-in openWakeWord model" in caplog.text
        for valid in ("alexa", "hey_jarvis", "hey_mycroft", "hey_rhasspy", "timer", "weather"):
            assert valid in caplog.text

    def test_multiple_models_loaded_together(
        self, monkeypatch, fake_openwakeword, tmp_path
    ):
        (tmp_path / "mark.onnx").write_bytes(b"fake-onnx")
        self._hide_tflite(monkeypatch)
        listener = WakeWordListener(
            callback=lambda: None,
            wake_word=["hey jarvis", "mark"],
            custom_model_dirs=[tmp_path],
        )
        assert listener.available is True
        kwargs = fake_openwakeword[0]
        assert kwargs["wakeword_models"] == ["hey_jarvis"]
        assert kwargs["custom_model_paths"] == [str(tmp_path / "mark.onnx")]
        assert kwargs["inference_framework"] == "onnx"
        assert set(listener._model_keys) == {"hey_jarvis", "mark"}


class TestThreshold:
    def test_sensitivity_mapping(self):
        # sensitivity 0..1 → threshold 1 - sensitivity (clamped 0.05..0.95)
        listener = WakeWordListener(callback=lambda: None)
        listener.sensitivity = 0.5
        assert listener.threshold == pytest.approx(0.5)
        listener.sensitivity = 0.7
        assert listener.threshold == pytest.approx(0.3)
        listener.sensitivity = 0.0
        assert listener.threshold == pytest.approx(0.95)
        listener.sensitivity = 1.0
        assert listener.threshold == pytest.approx(0.05)


class TestRms:
    def test_silence(self):
        assert WakeWordListener._rms(b"\x00" * 2560) == pytest.approx(0.0)

    def test_full_scale(self):
        # A constant max-amplitude square wave has RMS ≈ 1.0 (normalised).
        frame = (b"\xff\x7f" + b"\x00\x80") * 1280
        assert WakeWordListener._rms(frame) == pytest.approx(1.0, abs=0.01)
