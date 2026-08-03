"""Tests for core.voice.barge_in — VAD barge-in detection + debounce."""

from core.voice.barge_in import BargeInDetector


class _Collector:
    def __init__(self):
        self.fired = 0

    def __call__(self):
        self.fired += 1


def _detector(debounce_ms=300):
    return BargeInDetector(callback=_Collector(), debounce_ms=debounce_ms)


FRAMES_PER_300MS = 15   # 300 ms / 20 ms frames
FRAMES_PER_100MS = 5    # 100 ms / 20 ms frames


class TestBargeInDebounce:
    def test_requires_continuous_voice(self):
        d = _detector(debounce_ms=300)
        for _ in range(FRAMES_PER_300MS - 1):
            assert d._process_frame(True) is False
        d._process_frame(False)  # a gap of silence resets the counter
        for _ in range(FRAMES_PER_300MS - 1):
            assert d._process_frame(True) is False
        assert d._process_frame(True) is True

    def test_short_noise_does_not_fire(self):
        d = _detector(debounce_ms=300)
        for _ in range(5):  # 100 ms of voice — well under the debounce
            assert d._process_frame(True) is False
        for _ in range(100):  # then quiet
            assert d._process_frame(False) is False
        for _ in range(5):
            assert d._process_frame(True) is False

    def test_fires_at_debounce_boundary(self):
        d = _detector(debounce_ms=300)
        for _ in range(FRAMES_PER_300MS - 1):
            assert d._process_frame(True) is False
        assert d._process_frame(True) is True  # 15th continuous frame fires

    def test_does_not_refire_without_silence(self):
        d = _detector(debounce_ms=100)
        for _ in range(FRAMES_PER_100MS):
            d._process_frame(True)
        # continuing speech must not produce a second barge-in
        for _ in range(50):
            assert d._process_frame(True) is False

    def test_reams_after_silence(self):
        d = _detector(debounce_ms=100)
        for _ in range(FRAMES_PER_100MS):
            d._process_frame(True)  # fires
        for _ in range(200):        # enough quiet to re-arm (~4 s)
            d._process_frame(False)
        for _ in range(FRAMES_PER_100MS - 1):
            assert d._process_frame(True) is False
        assert d._process_frame(True) is True

    def test_set_enabled_rearms(self):
        d = _detector(debounce_ms=100)
        for _ in range(FRAMES_PER_100MS):
            d._process_frame(True)  # fired
        d.set_enabled(False)
        d.set_enabled(True)         # re-arms + resets counters
        for _ in range(FRAMES_PER_100MS - 1):
            assert d._process_frame(True) is False
        assert d._process_frame(True) is True
