"""Headless tests for the virtual mouse / keyboard (core.vision.virtual_mouse).

Everything is mocked: no camera, no real OS mouse.  A recording backend stands
in for pyautogui, and the mode logic uses a deterministic fake clock, matching
how gesture_actions.py and other vision code in this repo are tested.
"""

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import statistics
import types

import pytest

from core.vision.virtual_mouse import (
    KEYBOARD_ROWS,
    K_BACK,
    K_ENTER,
    K_SHIFT,
    K_SPACE,
    ActiveRegion,
    ExponentialSmoother,
    Mode,
    MouseBackend,
    NullBackend,
    PyAutoGUIBackend,
    VirtualMachine,
    VirtualMachineConfig,
    distance,
    keyboard_key_at,
    keyboard_text_for,
    map_point_to_screen,
)

SCREEN = (1920, 1080)


class RecordingBackend(MouseBackend):
    """Inert backend that records every OS call (mock of pyautogui)."""

    name = "rec"

    def __init__(self):
        self.moves = []      # list of (x, y)
        self.downs = 0
        self.ups = 0
        self.scrolls = []    # int deltas
        self.typed = []      # strings passed to type_text

    def move(self, x, y):
        self.moves.append((int(round(x)), int(round(y))))

    def mouse_down(self):
        self.downs += 1

    def mouse_up(self):
        self.ups += 1

    def scroll(self, delta):
        self.scrolls.append(int(delta))

    def type_text(self, text):
        self.typed.append(text)


class _FakeClock:
    def __init__(self, start=0.0):
        self.now = start

    def __call__(self):
        return self.now

    def tick(self, dt):
        self.now += dt


def _cfg(**overrides):
    base = dict(
        enabled=True,
        smoothing=0.2,
        dead_zone=6.0,
        pinch_ratio=0.25,
        toggle_hold=1.5,
        lost_timeout=2.0,
        dwell_ms=500,
        select_method="dwell",
        drag_pixels=14.0,
    )
    base.update(overrides)
    return VirtualMachineConfig(**base)


def _hand(px, py, pinch_ratio=0.6, extended_count=3, fist=False, two_extended=False):
    return {
        "present": True, "px": px, "py": py,
        "frame_w": 320.0, "frame_h": 240.0,
        "pinch_ratio": pinch_ratio,
        "extended_count": extended_count,
        "fist": fist, "two_extended": two_extended,
    }


def _vm(clock, config=None, backend=None):
    return VirtualMachine(
        config=config or _cfg(),
        backend=backend or RecordingBackend(),
        clock=clock,
        screen_size=SCREEN,
    )


def _palm(sx, sy):
    """Inverse of map_point_to_screen for the default region + 320x240 frame:
    return the palm pixel coords that land on screen point (sx, sy)."""
    fx = sx / (SCREEN[0] - 1)
    fy = sy / (SCREEN[1] - 1)
    return (fx * 0.76 + 0.12) * 320, (fy * 0.8 + 0.10) * 240


# ── Part B: coordinate mapping ─────────────────────────────────────────────

class TestCoordinateMapping:
    def test_frame_center_maps_to_screen_center(self):
        # default active region [0.12, 0.10, 0.88, 0.90] on a 320x240 frame
        sx, sy = map_point_to_screen(160, 120, 320, 240, 1920, 1080)
        assert sx == pytest.approx(959.5, abs=0.01)
        assert sy == pytest.approx(539.5, abs=0.01)

    def test_region_corner_maps_to_screen_origin(self):
        region = ActiveRegion(left=0.12, top=0.10, right=0.88, bottom=0.90)
        sx, sy = map_point_to_screen(
            0.12 * 320, 0.10 * 240, 320, 240, 1920, 1080, region)
        assert sx == pytest.approx(0.0)
        assert sy == pytest.approx(0.0)

    def test_region_other_corner_maps_to_screen_max(self):
        region = ActiveRegion(left=0.12, top=0.10, right=0.88, bottom=0.90)
        sx, sy = map_point_to_screen(
            0.88 * 320, 0.90 * 240, 320, 240, 1920, 1080, region)
        assert sx == pytest.approx(1919.0)
        assert sy == pytest.approx(1079.0)

    def test_full_frame_region_is_linear(self):
        region = ActiveRegion(left=0.0, top=0.0, right=1.0, bottom=1.0)
        sx, sy = map_point_to_screen(160, 120, 320, 240, 1920, 1080, region)
        assert sx == pytest.approx(959.5)
        assert sy == pytest.approx(539.5)

    def test_points_outside_region_clamp_to_screen_edges(self):
        sx, sy = map_point_to_screen(0, 0, 320, 240, 1920, 1080)
        assert (sx, sy) == (0.0, 0.0)
        sx, sy = map_point_to_screen(320, 240, 320, 240, 1920, 1080)
        assert sx == pytest.approx(1919.0)
        assert sy == pytest.approx(1079.0)

    def test_aspect_ratio_accounted_via_region_not_stretch(self):
        # same physical frame point in the region mid-line must be proportional
        region = ActiveRegion(left=0.2, top=0.2, right=0.8, bottom=0.8)
        sx, sy = map_point_to_screen(0.5 * 320, 0.5 * 240, 320, 240, 800, 600, region)
        assert sx == pytest.approx(0.5 * 799)
        assert sy == pytest.approx(0.5 * 599)

    def test_invalid_dimensions_are_graceful(self):
        assert map_point_to_screen(160, 120, 0, 0, 1920, 1080) == (0.0, 0.0)

    def test_active_region_from_config(self):
        r = ActiveRegion.from_config([0.2, 0.2, 0.8, 0.8])
        assert r.left == 0.2 and r.bottom == 0.8
        assert ActiveRegion.from_config(None) == ActiveRegion()
        assert ActiveRegion.from_config("garbage") == ActiveRegion()
        assert ActiveRegion.from_config([0.9, 0.1, 0.1, 0.9]) == ActiveRegion()


# ── Part B: smoothing ──────────────────────────────────────────────────────

class TestSmoothing:
    def test_first_push_returns_input(self):
        s = ExponentialSmoother(0.2)
        assert s.push(100, 50) == (100.0, 50.0)

    def test_alpha_one_tracks_raw(self):
        s = ExponentialSmoother(1.0)
        s.push(100, 100)
        assert s.push(200, 50) == (200.0, 50.0)

    def test_alpha_zero_is_inert(self):
        s = ExponentialSmoother(0.0)
        s.push(100, 100)
        assert s.push(999, 1) == (100.0, 100.0)

    def test_exponential_weights_newest(self):
        s = ExponentialSmoother(0.2)
        s.push(0.0, 0.0)
        assert s.push(100.0, 0.0)[0] == pytest.approx(20.0)
        assert s.push(100.0, 0.0)[0] == pytest.approx(36.0)  # 20 + 0.8*20

    def test_reduces_jitter_variance(self):
        s = ExponentialSmoother(0.2)
        raw_x = [100 + ((i * 37) % 60) for i in range(120)]
        raw_y = [100 + ((i * 53) % 60) for i in range(120)]
        sm_x, sm_y = [], []
        for rx, ry in zip(raw_x, raw_y):
            x, y = s.push(rx, ry)
            sm_x.append(x)
            sm_y.append(y)
        warm = raw_x[20:], sm_x[20:]
        assert statistics.pstdev(warm[1]) < statistics.pstdev(warm[0])

    def test_reset_clears_state(self):
        s = ExponentialSmoother(0.2)
        s.push(100, 100)
        s.reset()
        assert s.value is None
        assert s.push(50, 50) == (50.0, 50.0)

    def test_distance_helper(self):
        assert distance((0, 0), (3, 4)) == 5.0
        assert distance((1, 1), (1, 1)) == 0.0


# ── Part B: dead zone / cursor behaviour ───────────────────────────────────

class TestCursorMovement:
    def test_dead_zone_suppresses_tremor(self):
        clock = _FakeClock()
        backend = RecordingBackend()
        vm = _vm(clock, _cfg(dead_zone=50.0), backend)
        vm.set_mouse_mode(True)
        # tiny jitter around a fixed palm position
        for i in range(30):
            clock.tick(0.05)
            vm.handle_tracking(_hand(160 + (i % 5), 120 + (i % 4)))
        assert len(backend.moves) < 10  # first move only; tremor gated

    def test_large_movement_emits_move(self):
        clock = _FakeClock()
        backend = RecordingBackend()
        vm = _vm(clock, _cfg(dead_zone=10.0), backend)
        vm.set_mouse_mode(True)
        vm.handle_tracking(_hand(160, 120))
        for _ in range(5):
            clock.tick(0.05)
        vm.handle_tracking(_hand(240, 160))  # well beyond dead zone
        assert len(backend.moves) == 2
        assert backend.moves[0] == backend.moves[0]  # sanity
        assert backend.moves[-1] != backend.moves[0]

    def test_pinch_click(self):
        clock = _FakeClock()
        backend = RecordingBackend()
        vm = _vm(clock, _cfg(), backend)
        vm.set_mouse_mode(True)
        vm.handle_tracking(_hand(160, 120))            # open hand — no click
        clock.tick(0.05)
        vm.handle_tracking(_hand(160, 120, pinch_ratio=0.1))  # pinch → down
        clock.tick(0.05)
        vm.handle_tracking(_hand(160, 120))            # release → up
        assert backend.downs == 1
        assert backend.ups == 1

    def test_pinch_hold_drag(self):
        clock = _FakeClock()
        backend = RecordingBackend()
        vm = _vm(clock, _cfg(drag_pixels=20.0), backend)
        vm.set_mouse_mode(True)
        vm.handle_tracking(_hand(160, 120, pinch_ratio=0.1))
        clock.tick(0.05)
        # drag: move the palm while pinched (past the drag threshold)
        for px, py in ((200, 120), (240, 120), (300, 150)):
            vm.handle_tracking(_hand(px, py, pinch_ratio=0.1))
            clock.tick(0.05)
        vm.handle_tracking(_hand(300, 150))  # release
        assert backend.downs == 1
        assert backend.ups == 1
        assert len(backend.moves) >= 3
        assert backend.moves[-1] != backend.moves[0]

    def test_two_finger_vertical_scroll(self):
        clock = _FakeClock()
        backend = RecordingBackend()
        vm = _vm(clock, _cfg(dead_zone=6.0), backend)
        vm.set_mouse_mode(True)
        vm.handle_tracking(_hand(160, 120, two_extended=True))
        clock.tick(0.05)
        for py in (110, 95, 80):   # moving the hand upward
            vm.handle_tracking(_hand(160, py, two_extended=True))
            clock.tick(0.05)
        assert backend.scrolls, "expected at least one scroll event"
        assert all(d > 0 for d in backend.scrolls)  # hand up → scroll up

    def test_no_os_calls_in_normal_mode(self):
        clock = _FakeClock()
        backend = RecordingBackend()
        vm = _vm(clock, _cfg(), backend)
        vm.handle_tracking(_hand(160, 120, pinch_ratio=0.1))
        assert backend.moves == []
        assert backend.downs == 0 and backend.ups == 0


# ── Part D: mode toggle ────────────────────────────────────────────────────

class TestModeToggle:
    def test_sustained_fist_enters_mouse_mode(self):
        clock = _FakeClock()
        modes = []
        vm = _vm(clock)
        vm.on_mode_changed = modes.append
        assert vm.mode is Mode.NORMAL
        for _ in range(4):              # 4 × 0.5s = 2.0s ≥ 1.5s
            vm.handle_tracking(_hand(160, 120, fist=True, extended_count=0))
            clock.tick(0.5)
        assert vm.mode is Mode.MOUSE
        assert modes and modes[-1] is Mode.MOUSE
        assert vm.suspend_discrete() is True

    def test_quick_fist_does_not_toggle(self):
        clock = _FakeClock()
        vm = _vm(clock, _cfg(toggle_hold=1.5))
        vm.handle_tracking(_hand(160, 120, fist=True, extended_count=0))
        clock.tick(1.0)                  # below hold threshold
        vm.handle_tracking(_hand(160, 120, fist=True, extended_count=0))
        assert vm.mode is Mode.NORMAL

    def test_held_fist_again_exits_mouse_mode(self):
        clock = _FakeClock()
        vm = _vm(clock)
        vm.set_mouse_mode(True)
        assert vm.mode is Mode.MOUSE
        vm.handle_tracking(_hand(160, 120))   # release the first fist
        clock.tick(0.2)
        for _ in range(4):
            vm.handle_tracking(_hand(160, 120, fist=True, extended_count=0))
            clock.tick(0.5)
        assert vm.mode is Mode.NORMAL

    def test_emergency_exit_when_hand_lost(self):
        clock = _FakeClock()
        backend = RecordingBackend()
        vm = _vm(clock, _cfg(lost_timeout=2.0), backend)
        vm.set_mouse_mode(True)
        vm.handle_tracking(_hand(160, 120, pinch_ratio=0.1))  # button held
        clock.tick(2.5)
        vm.handle_tracking(None)           # hand lost > 2s
        assert vm.mode is Mode.NORMAL
        assert backend.ups >= 1            # held button released

    def test_tracking_loss_under_timeout_keeps_mouse_mode(self):
        clock = _FakeClock()
        vm = _vm(clock, _cfg(lost_timeout=2.0))
        vm.set_mouse_mode(True)
        clock.tick(1.0)
        vm.handle_tracking(None)
        assert vm.mode is Mode.MOUSE

    def test_disabled_config_rejects_mouse_mode(self):
        clock = _FakeClock()
        vm = _vm(clock, _cfg(enabled=False))
        modes = []
        vm.on_mode_changed = modes.append
        vm.handle_voice_toggle()
        assert vm.mode is Mode.NORMAL
        assert modes == []

    def test_voice_toggle_on_off(self):
        clock = _FakeClock()
        modes = []
        vm = _vm(clock)
        vm.on_mode_changed = modes.append
        assert vm.set_mouse_mode(True) is Mode.MOUSE
        assert vm.set_mouse_mode(True) is Mode.MOUSE   # no-op when already on
        assert vm.set_mouse_mode(False) is Mode.NORMAL
        assert modes == [Mode.MOUSE, Mode.NORMAL]

    def test_suspend_discrete_while_fist_pending(self):
        clock = _FakeClock()
        vm = _vm(clock)
        assert vm.suspend_discrete() is False
        vm.handle_tracking(_hand(160, 120, fist=True, extended_count=0))
        assert vm.suspend_discrete() is True
        vm.handle_tracking(_hand(160, 120))
        assert vm.suspend_discrete() is False


# ── Part C: keyboard model ─────────────────────────────────────────────────

_KEYB = (100, 100, 520, 300)   # overlay bounds (x0, y0, w, h)


def _cell(row, col):
    """Screen centre of a keyboard cell in the 3×10 grid within _KEYB."""
    x0, y0, w, h = _KEYB
    return (x0 + (col + 0.5) * w / 10, y0 + (row + 0.5) * h / 3)


def _hover(backend, vm, key, dwell_ms, dt=0.35):
    """Drive the cursor to *key* (by row/col → label), dwell past the
    threshold, and return the current class/vec.  Uses alpha=1.0 smoothing so
    the cursor snaps to the key immediately."""
    row, col = _label_pos(key)
    cx, cy = _cell(row, col)
    px, py = _palm(cx, cy)
    clock = vm._clock
    # snap cursor onto the key, then hold it while the dwell elapses
    for frames in range(max(2, int((dwell_ms / 1000.0) / dt) + 2)):
        vm.handle_tracking(_hand(px, py))
        clock.tick(dt)
    return backend, vm


def _label_pos(key):
    for r, row in enumerate(KEYBOARD_ROWS):
        for c, label in enumerate(row):
            if label == key:
                return r, c
    raise KeyError(key)


class TestKeyboardGeometry:
    def test_key_at_centers(self):
        assert keyboard_key_at(_KEYB, *_cell(0, 0)) == "q"
        assert keyboard_key_at(_KEYB, *_cell(1, 9)) == "SHIFT"
        assert keyboard_key_at(_KEYB, *_cell(2, 7)) == "SPACE"
        assert keyboard_key_at(_KEYB, *_cell(2, 8)) == "ENTER"
        assert keyboard_key_at(_KEYB, *_cell(2, 9)) == "BACK"

    def test_key_at_outside_returns_none(self):
        bounds = (100, 100, 520, 300)
        assert keyboard_key_at(bounds, 50, 150) is None
        assert keyboard_key_at(bounds, 900, 150) is None
        assert keyboard_key_at(bounds, 200, 460) is None

    def test_layout_is_extensible_grid(self):
        assert len(KEYBOARD_ROWS) == 3
        assert all(len(row) == 10 for row in KEYBOARD_ROWS)

    def test_keyboard_text_mapping(self):
        assert keyboard_text_for("q", False) == "q"
        assert keyboard_text_for("q", True) == "Q"
        assert keyboard_text_for(K_SHIFT, False) == K_SHIFT
        assert keyboard_text_for(K_SPACE, False) == K_SPACE
        assert keyboard_text_for(K_ENTER, False) == K_ENTER
        assert keyboard_text_for(K_BACK, False) == K_BACK
        assert keyboard_text_for(None, False) == ""


class TestDwellSelection:
    def _vm(self, clock, **over):
        backend = RecordingBackend()
        vm = _vm(clock, _cfg(smoothing=1.0, dwell_ms=500, **over), backend)
        vm.set_mouse_mode(True)
        vm.set_keyboard_overlay(True, _KEYB)
        return vm, backend

    def test_dwell_types_once(self):
        clock = _FakeClock()
        vm, backend = self._vm(clock)
        clock.tick(0.2)
        vm.handle_tracking(_hand(*_palm(*_cell(0, 0))))
        clock.tick(0.3)                    # 0.3s < 500ms — nothing yet
        vm.handle_tracking(_hand(*_palm(*_cell(0, 0))))
        assert backend.typed == []
        clock.tick(0.3)                    # 0.6s ≥ 500ms
        vm.handle_tracking(_hand(*_palm(*_cell(0, 0))))
        assert backend.typed == ["q"]
        # staying put does not repeat
        clock.tick(0.5)
        vm.handle_tracking(_hand(*_palm(*_cell(0, 0))))
        assert backend.typed == ["q"]

    def test_short_hover_does_not_type(self):
        clock = _FakeClock()
        vm, backend = self._vm(clock)
        vm.handle_tracking(_hand(*_palm(*_cell(0, 0))))
        clock.tick(0.4)                   # 0.4s < 500ms
        vm.handle_tracking(_hand(*_palm(*_cell(0, 0))))
        assert backend.typed == []

    def test_dwell_requires_stationary_cursor(self):
        clock = _FakeClock()
        vm, backend = self._vm(clock)
        q = _palm(*_cell(0, 0))          # 'q'
        w = _palm(*_cell(0, 1))          # 'w'
        for i in range(20):
            vm.handle_tracking(_hand(*(q if i % 2 == 0 else w)))
            clock.tick(0.2)
        assert backend.typed == []

    def test_shift_makes_next_letter_uppercase(self):
        clock = _FakeClock()
        vm, backend = self._vm(clock)
        # hover SHIFT (dwell)
        for _ in range(4):
            vm.handle_tracking(_hand(*_palm(*_cell(1, 9))))
            clock.tick(0.2)
        assert backend.typed == []
        # hover 'q'
        for _ in range(4):
            vm.handle_tracking(_hand(*_palm(*_cell(0, 0))))
            clock.tick(0.2)
        assert backend.typed == ["Q"]

    def test_pinch_select_method(self):
        clock = _FakeClock()
        backend = RecordingBackend()
        vm = _vm(
            clock, _cfg(smoothing=1.0, dwell_ms=500, select_method="pinch"),
            backend)
        vm.set_mouse_mode(True)
        vm.set_keyboard_overlay(True, _KEYB)
        vm.handle_tracking(_hand(*_palm(*_cell(0, 0))))          # hover 'q'
        clock.tick(0.1)
        vm.handle_tracking(_hand(*_palm(*_cell(0, 0)), pinch_ratio=0.1))
        vm.handle_tracking(_hand(*_palm(*_cell(0, 0))))          # release
        assert backend.typed == ["q"]

    def test_click_over_keyboard_does_not_mouse_click(self):
        clock = _FakeClock()
        vm, backend = self._vm(clock)
        vm.handle_tracking(_hand(*_palm(*_cell(0, 0)), pinch_ratio=0.1))
        vm.handle_tracking(_hand(*_palm(*_cell(0, 0))))          # release
        assert backend.downs == 0 and backend.ups == 0           # no OS click


# ── config + backends ──────────────────────────────────────────────────────

class TestConfigAndBackends:
    def test_from_app_config(self):
        from core.config import AppConfig
        cfg = AppConfig()
        cfg.virtual_mouse_enabled = True
        cfg.vm_dwell_ms = 700
        cfg.vm_select = "pinch"
        cfg.vm_region = [0.2, 0.2, 0.8, 0.8]
        cfg.vm_smoothing = 0.35
        c = VirtualMachineConfig.from_app_config(cfg)
        assert c.enabled is True
        assert c.dwell_ms == 700
        assert c.select_method == "pinch"
        assert c.region.left == 0.2 and c.region.right == 0.8
        assert c.smoothing == pytest.approx(0.35)

    def test_from_app_config_defaults(self):
        from core.config import AppConfig
        c = VirtualMachineConfig.from_app_config(AppConfig())
        assert c.enabled is False          # opt-in, off by default
        assert c.select_method == "dwell"
        assert c.dwell_ms == 500

    def test_null_backend_is_inert(self):
        b = NullBackend()
        b.move(1, 2); b.mouse_down(); b.mouse_up(); b.scroll(3); b.type_text("hi")
        assert b.available() is True

    def test_pyautogui_backend_degrades_gracefully(self):
        # bypass __init__ so no real pyautogui import is needed
        b = PyAutoGUIBackend.__new__(PyAutoGUIBackend)
        b._pg = types.SimpleNamespace(
            moveTo=lambda *a: (_ for _ in ()).throw(PermissionError("no perms")),
            mouseDown=lambda: None,
            mouseUp=lambda: None,
            scroll=lambda *a: None,
            typewrite=lambda *a: None,
            press=lambda *a: None,
        )
        b._available = True
        b._reason = ""
        b._pause = 0.0
        assert b.available() is True
        b.move(10, 10)                      # raises inside the guard
        assert b.available() is False       # degraded, not crashed
        b.move(10, 10)                      # further calls are no-ops


class TestGestureControllerCameraStart:
    """Regression: GestureController.start() now returns a bool so the UI can
    surface a camera-open failure instead of silently reporting success.

    The old code returned None and the UI set _gesture_active=True regardless,
    so a busy/missing camera showed "activated" with no preview and no log.
    """

    def test_start_returns_false_when_camera_fails_to_open(self, monkeypatch):
        import cv2
        from actions.gesture_controller import GestureController

        class _FakeCap:
            def isOpened(self):
                return False

        monkeypatch.setattr(cv2, "VideoCapture", lambda *a, **k: _FakeCap())
        gc = GestureController()
        gc._available = True
        assert gc.start() is False
        assert gc._running is False
        assert gc._cap is None
        gc.stop()  # no-op, must not raise

    def test_start_returns_false_without_deps(self):
        from actions.gesture_controller import GestureController

        gc = GestureController()
        gc._available = False
        assert gc.start() is False

    def test_start_returns_true_when_camera_opens(self, monkeypatch):
        import cv2
        import mediapipe as mp
        from actions.gesture_controller import GestureController

        class _FakeCap:
            def isOpened(self):
                return True

            def set(self, *a):
                return True

            def read(self):
                return (False, None)      # no frames -> loop idles

            def release(self):
                pass

        class _FakeHands:
            def process(self, rgb):
                return types.SimpleNamespace(multi_hand_landmarks=None)

        monkeypatch.setattr(cv2, "VideoCapture", lambda *a, **k: _FakeCap())
        monkeypatch.setattr(mp.solutions.hands, "Hands", lambda **k: _FakeHands())
        gc = GestureController()
        gc._available = True
        try:
            assert gc.start() is True
            assert gc._running is True
        finally:
            gc.stop()
        assert gc._running is False

    def test_start_is_idempotent(self, monkeypatch):
        import cv2
        import mediapipe as mp
        from actions.gesture_controller import GestureController

        class _FakeCap:
            def isOpened(self):
                return True

            def set(self, *a):
                return True

            def read(self):
                return (False, None)

            def release(self):
                pass

        class _FakeHands:
            def process(self, rgb):
                return types.SimpleNamespace(multi_hand_landmarks=None)

        monkeypatch.setattr(cv2, "VideoCapture", lambda *a, **k: _FakeCap())
        monkeypatch.setattr(mp.solutions.hands, "Hands", lambda **k: _FakeHands())
        gc = GestureController()
        gc._available = True
        try:
            assert gc.start() is True
            assert gc.start() is True      # already running -> True, no restart
            assert gc._running is True
        finally:
            gc.stop()

    def test_fallback_scans_to_working_index(self, monkeypatch):
        """index 0 fails but index 1 opens -> the controller must fall back."""
        import cv2
        import mediapipe as mp
        from actions.gesture_controller import GestureController

        opened = []

        class _Cap:
            def __init__(self, ok):
                self._ok = ok

            def isOpened(self):
                return self._ok

            def set(self, *a):
                return True

            def read(self):
                return (False, None)

            def release(self):
                pass

        def _factory(idx, backend=0):
            opened.append(idx)
            return _Cap(ok=(idx == 1))     # only index 1 is a working device

        class _FakeHands:
            def process(self, rgb):
                return types.SimpleNamespace(multi_hand_landmarks=None)

        monkeypatch.setattr(cv2, "VideoCapture", _factory)
        monkeypatch.setattr(mp.solutions.hands, "Hands", lambda **k: _FakeHands())
        gc = GestureController()
        gc._available = True
        try:
            assert gc.start() is True
            assert gc._camera_id == 1       # found and committed index 1
            assert opened[0] == 0           # tried 0 first, then 1
            assert opened[1] == 1
        finally:
            gc.stop()

    def test_concurrent_start_opens_camera_once(self, monkeypatch):
        """A second start() while one is in-flight must NOT open a second
        VideoCapture handle (single-owner guard)."""
        import cv2
        import mediapipe as mp
        import threading
        import time
        from actions.gesture_controller import GestureController

        calls = []

        class _SlowCap:
            def isOpened(self):
                return True

            def set(self, *a):
                return True

            def read(self):
                return (False, None)

            def release(self):
                pass

        class _FakeHands:
            def process(self, rgb):
                return types.SimpleNamespace(multi_hand_landmarks=None)

        def _factory(idx, backend=0):
            calls.append(idx)
            time.sleep(0.2)                 # slow open: second caller must wait
            return _SlowCap()

        monkeypatch.setattr(cv2, "VideoCapture", _factory)
        monkeypatch.setattr(mp.solutions.hands, "Hands", lambda **k: _FakeHands())
        gc = GestureController()
        gc._available = True
        results = []

        def _call():
            results.append(gc.start())

        ts = [threading.Thread(target=_call), threading.Thread(target=_call)]
        try:
            for t in ts:
                t.start()
            for t in ts:
                t.join()
            assert results == [True, True]    # both callers succeed (reused)
            assert len(calls) == 1            # exactly one VideoCapture open
        finally:
            gc.stop()
        assert gc._running is False

    def test_start_while_running_never_touches_hardware(self, monkeypatch):
        """A start() while a session is ALREADY fully running must be a pure
        no-op: zero additional VideoCapture opens, zero reopens."""
        import cv2
        import mediapipe as mp
        from actions.gesture_controller import GestureController

        calls = []

        class _Cap:
            def isOpened(self):
                return True

            def set(self, *a):
                return True

            def read(self):
                return (False, None)

            def release(self):
                pass

        class _FakeHands:
            def process(self, rgb):
                return types.SimpleNamespace(multi_hand_landmarks=None)

        monkeypatch.setattr(cv2, "VideoCapture", lambda idx, backend=0: (calls.append(idx) or _Cap()))
        monkeypatch.setattr(mp.solutions.hands, "Hands", lambda **k: _FakeHands())
        gc = GestureController()
        gc._available = True
        try:
            assert gc.start() is True
            assert calls == [0]
            assert gc.start() is True        # already running
            assert gc.start() is True
            assert gc.start() is True
            assert calls == [0]              # still exactly one open, ever
        finally:
            gc.stop()

    def test_stop_then_start_respects_grace_delay(self, monkeypatch):
        """A genuine stop() -> start() cycle waits the DSHOW grace window
        before reopening; a fresh first start must NOT sleep."""
        import cv2
        import mediapipe as mp
        import time as time_mod
        from actions.gesture_controller import GestureController

        sleeps = []
        monkeypatch.setattr(os, "name", "nt")   # force the Windows grace path
        monkeypatch.setattr(time_mod, "sleep", lambda s: sleeps.append(s))

        class _Cap:
            def isOpened(self):
                return True

            def set(self, *a):
                return True

            def read(self):
                return (False, None)          # loop idles quietly

            def release(self):
                pass

        class _FakeHands:
            def process(self, rgb):
                return types.SimpleNamespace(multi_hand_landmarks=None)

        monkeypatch.setattr(cv2, "VideoCapture", lambda idx, backend=0: _Cap())
        monkeypatch.setattr(mp.solutions.hands, "Hands", lambda **k: _FakeHands())
        gc = GestureController()
        gc._available = True
        try:
            gc.start()
            assert not any(s >= 0.3 for s in sleeps)  # fresh start: no grace
            gc.stop()
            sleeps.clear()
            gc.start()                               # genuine restart
            assert any(s >= 0.3 for s in sleeps), sleeps
        finally:
            gc.stop()


class TestVirtualMouseEnableIdempotency:
    """Regression: a single settings save funnels into BOTH a direct call
    (via the `applied` signal) and a queued call (via the config bus).  The
    `_apply_virtual_mouse_enabled` slot must collapse those to AT MOST one
    effective camera start (or one stop) for the same logical state change."""

    def _make(self, auto=False, active=False):
        mw = types.SimpleNamespace(
            _vm=None,
            _vm_active=False,
            _vm_badge=None,
            _kbd_overlay=None,
            _kbd_btn=types.SimpleNamespace(setChecked=lambda v: None),
            _vm_auto_camera=auto,
            _gesture_active=active,
            _log=types.SimpleNamespace(append_log=lambda s: None),
            _starts=0,
            _stops=0,
            _start_views=[],
            _stop_views=[],
        )

        def _start_cam(reason=None, switch_view=True):
            mw._starts += 1
            mw._start_views.append(switch_view)
            mw._gesture_active = True
            return True

        def _stop_cam(reason=None, switch_view=True):
            mw._stops += 1
            mw._stop_views.append(switch_view)
            mw._gesture_active = False

        mw._start_gesture_camera = _start_cam
        mw._stop_gesture_camera = _stop_cam
        mw._update_vm_from_config = lambda: None
        return mw

    def _apply(self, stub, enabled):
        pytest.importorskip("PyQt6")
        import ui as ui_module
        ui_module.MainWindow._apply_virtual_mouse_enabled(stub, bool(enabled))

    def test_repeated_enable_touches_camera_once(self):
        stub = self._make()
        self._apply(stub, True)      # first enable: starts the camera
        self._apply(stub, True)      # redundant (config-bus + applied twin)
        self._apply(stub, True)      # yet another redundant enable
        assert stub._starts == 1     # exactly ONE camera start
        assert stub._gesture_active is True
        assert stub._start_views == [False]   # passive arm never flips the HUD page

    def test_repeated_disable_touches_camera_once(self):
        stub = self._make(auto=True, active=True)
        self._apply(stub, False)
        self._apply(stub, False)
        assert stub._stops == 1              # exactly one stop
        assert stub._vm_auto_camera is False
        assert stub._stop_views == [False]   # passive disarm keeps the current page

    def test_enable_after_disable_restarts_once(self):
        """A genuine off->on transition restarts the camera exactly once
        (and the GestureController then honors its restart grace delay)."""
        stub = self._make(auto=True, active=True)
        self._apply(stub, False)     # off -> one stop
        self._apply(stub, True)      # on  -> one start
        assert stub._stops == 1
        assert stub._starts == 1
        assert stub._vm_auto_camera is True


# ── Bug 1: camera page switch is gated ─────────────────────────────────────

class _FakeGesture:
    available = True

    def start(self, camera_id=None):
        return True

    def stop(self):
        pass


class _FakeStack:
    def __init__(self):
        self.current = 0

    def setCurrentIndex(self, i):
        self.current = i


class _FakeBtn:
    def __init__(self):
        self.checked = False

    def setChecked(self, v):
        self.checked = bool(v)


class _FakeLbl:
    def __init__(self):
        self.cleared = 0

    def clear(self):
        self.cleared += 1


class TestCameraViewSwitching:
    """Regression: the manual HUD button flips to/from the camera page, but a
    passive virtual-mouse arm/disarm must start/stop the camera SILENTLY and
    leave the voice HUD untouched (`switch_view=False`)."""

    def _mw(self):
        mw = types.SimpleNamespace(
            _gesture=_FakeGesture(),
            _gesture_active=False,
            _gesture_btn=_FakeBtn(),
            _hud_cam_stack=_FakeStack(),
            _cam_live_lbl=_FakeLbl(),
            _app_config=None,
            _log=types.SimpleNamespace(append_log=lambda s: None),
        )
        mw._init_gesture = lambda: None
        return mw

    def _start(self, mw, switch_view=True):
        pytest.importorskip("PyQt6")
        import ui as ui_module
        ui_module.MainWindow._start_gesture_camera(
            mw, reason="test", switch_view=switch_view)

    def _stop(self, mw, switch_view=True):
        pytest.importorskip("PyQt6")
        import ui as ui_module
        ui_module.MainWindow._stop_gesture_camera(
            mw, reason="test", switch_view=switch_view)

    def test_start_switch_view_true_shows_camera_page(self):
        mw = self._mw()
        self._start(mw, switch_view=True)
        assert mw._hud_cam_stack.current == 1
        assert mw._gesture_active is True

    def test_start_switch_view_false_keeps_voice_page(self):
        mw = self._mw()
        self._start(mw, switch_view=False)
        assert mw._hud_cam_stack.current == 0
        assert mw._gesture_active is True

    def test_stop_switch_view_true_returns_to_voice_page(self):
        mw = self._mw()
        self._start(mw, switch_view=True)
        self._stop(mw, switch_view=True)
        assert mw._hud_cam_stack.current == 0
        assert mw._gesture_active is False
        assert mw._cam_live_lbl.cleared == 1

    def test_stop_switch_view_false_keeps_current_page(self):
        mw = self._mw()
        self._start(mw, switch_view=False)
        self._stop(mw, switch_view=False)
        assert mw._hud_cam_stack.current == 0   # never left the voice page
        assert mw._gesture_active is False


# ── Bug 2: all emitted preview frames share one mirror ─────────────────────

class TestGestureMirrorConsistency:
    """Regression for the alternating-mirror smearing: the loop used to flip
    only the odd frames, so the light even frames on the preview came through
    UNmirrored while the annotated odd frames were mirrored.  The feed
    alternate-flip-flop (a right hand periodically looked left-handed) and
    ghosted.  The flip must now be applied exactly once, up front, so every
    emitted frame - light even frames and annotated odd frames alike - has the
    same orientation."""

    def test_all_emitted_frames_share_one_mirror(self, monkeypatch):
        import cv2
        import mediapipe as mp
        import numpy as np
        import time as _time
        from actions.gesture_controller import GestureController

        # Left half red, right half blue (BGR): a horizontal flip swaps the
        # halves, so the orientation of what reaches imencode is observable.
        base = np.zeros((240, 320, 3), dtype=np.uint8)
        base[:, :160, :] = (0, 0, 255)     # red
        base[:, 160:, :] = (255, 0, 0)     # blue

        class _Cap:
            def isOpened(self):
                return True

            def set(self, *a):
                return True

            def read(self):
                return (True, base.copy())

            def release(self):
                pass

        class _FakeHands:
            def process(self, rgb):
                return types.SimpleNamespace(multi_hand_landmarks=None)

        monkeypatch.setattr(cv2, "VideoCapture", lambda idx, backend=0: _Cap())
        monkeypatch.setattr(mp.solutions.hands, "Hands", lambda **k: _FakeHands())
        monkeypatch.setattr(cv2, "resize", lambda f, d: f)
        monkeypatch.setattr(cv2, "cvtColor", lambda f, code: f)
        monkeypatch.setattr(cv2, "waitKey", lambda *a: None)

        flips = []
        real_flip = cv2.flip

        def _flip(frame, code):
            flips.append(code)
            return real_flip(frame, code)

        monkeypatch.setattr(cv2, "flip", _flip)

        recorded = []
        emitted = []

        def _imencode(ext, arr, *params):
            recorded.append(arr.copy())
            return (True, np.zeros(8, dtype=np.uint8))

        monkeypatch.setattr(cv2, "imencode", _imencode)

        gc = GestureController()
        gc._available = True
        gc.on_frame = emitted.append
        deadline = _time.monotonic() + 3.0
        try:
            assert gc.start() is True
            while len(recorded) < 6 and _time.monotonic() < deadline:
                _time.sleep(0.01)
            assert len(emitted) >= 4
            assert len(flips) >= 4
            assert len(recorded) == len(emitted)
            # one horizontal flip per captured frame, never more
            assert all(code == 1 for code in flips)
            # every emitted frame is mirrored the SAME way: the red half must
            # sit on the right (left half reads low red -> was the blue half)
            for arr in recorded:
                assert arr[:, :160, 2].mean() < 128, \
                    "an emitted preview frame was emitted UNmirrored"
        finally:
            gc.stop()
