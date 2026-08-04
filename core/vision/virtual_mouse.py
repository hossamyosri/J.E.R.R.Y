"""Virtual mouse + on-screen keyboard control.

Two mutually-exclusive hand-tracking modes:
  * ``Mode.NORMAL`` — the existing discrete gesture → action mapping runs
    unchanged (``config/gestures.yaml``).
  * ``Mode.MOUSE``  — continuous palm-center tracking drives the OS cursor
    (pinch = click/drag, two-finger vertical move = scroll) and an on-screen
    QWERTY overlay selects keys by dwell (or pinch) and types via the OS.

The mode toggle is a **sustained fist (GRAB) held ``toggle_hold`` seconds**
(detected from the finger-extension stream, independent of OS focus).  The
emergency exit is losing hand tracking for more than ``lost_timeout`` seconds
while in MOUSE mode, which always returns to NORMAL.  A voice-intent path can
also toggle modes (see ``handle_voice_toggle``).

Everything here is headless: no camera, no pyautogui at import time.  OS
calls go through a :class:`MouseBackend` (the default :class:`PyAutoGUIBackend`
imports pyautogui lazily and degrades gracefully on permission errors) so
tests can inject a recording backend.

The coordinate math is pure and unit-tested: an *active region* of the camera
frame (a configurable fraction, not the full frame — so the user never has to
reach the physical screen edges) is mapped to the full screen, cursor motion
is exponentially smoothed, and a dead zone kills tremor-induced jitter.
"""

from __future__ import annotations

import enum
import logging
import time
from dataclasses import dataclass, field
from typing import Callable

logger = logging.getLogger(__name__)


class Mode(enum.Enum):
    NORMAL = "normal"
    MOUSE = "mouse"


# ── coordinate mapping (pure) ──────────────────────────────────────────────

@dataclass(frozen=True)
class ActiveRegion:
    """Configurable fraction of the camera frame mapped onto the screen.

    Values are normalized 0..1 in the processed camera frame.  Defaults keep a
    ~10% inset on every side so the screen edges are reachable without the
    user's hand leaving a comfortable zone of the frame.
    """

    left: float = 0.12
    top: float = 0.10
    right: float = 0.88
    bottom: float = 0.90

    @classmethod
    def from_config(cls, value) -> "ActiveRegion":
        if not value:
            return cls()
        try:
            l, t, r, b = (float(v) for v in value[:4])
            if not (0.0 <= l < r <= 1.0 and 0.0 <= t < b <= 1.0):
                raise ValueError
            return cls(left=l, top=t, right=r, bottom=b)
        except (TypeError, ValueError):
            logger.warning("Invalid virtual-mouse active region %r — using default", value)
            return cls()

    def to_list(self) -> list[float]:
        return [self.left, self.top, self.right, self.bottom]


def map_point_to_screen(
    x: float,
    y: float,
    frame_w: float,
    frame_h: float,
    screen_w: int,
    screen_h: int,
    region: ActiveRegion | None = None,
) -> tuple[float, float]:
    """Map a camera-frame point onto screen coordinates.

    ``(x, y)`` is in pixels of a ``frame_w x frame_h`` camera frame.  Only the
    ``region`` slice of the frame is mapped to the full screen; points outside
    the region are clamped to the nearest screen edge.
    """
    region = region or ActiveRegion()
    if frame_w <= 0 or frame_h <= 0 or screen_w <= 0 or screen_h <= 0:
        return 0.0, 0.0
    fx = (x / frame_w - region.left) / (region.right - region.left)
    fy = (y / frame_h - region.top) / (region.bottom - region.top)
    fx = max(0.0, min(1.0, fx))
    fy = max(0.0, min(1.0, fy))
    return fx * (screen_w - 1), fy * (screen_h - 1)


# ── smoothing (pure) ───────────────────────────────────────────────────────

@dataclass
class ExponentialSmoother:
    """80/20-style exponential moving average for a 2D signal.

    ``alpha`` is the weight of the newest sample (0.2 by default → heavy
    smoothing).  ``push`` returns the smoothed value.
    """

    alpha: float = 0.2
    _value: tuple[float, float] | None = field(default=None, init=False)

    def push(self, x: float, y: float) -> tuple[float, float]:
        if self._value is None:
            self._value = (float(x), float(y))
        else:
            a = max(0.0, min(1.0, self.alpha))
            self._value = (
                a * x + (1 - a) * self._value[0],
                a * y + (1 - a) * self._value[1],
            )
        return self._value

    def reset(self) -> None:
        self._value = None

    @property
    def value(self) -> tuple[float, float] | None:
        return self._value


def distance(a: tuple[float, float], b: tuple[float, float]) -> float:
    return ((a[0] - b[0]) ** 2 + (a[1] - b[1]) ** 2) ** 0.5


# ── on-screen keyboard model (pure) ────────────────────────────────────────

# Special key markers.  The overlay renders these as labelled buttons.
K_SPACE = "SPACE"
K_BACK = "BACK"
K_ENTER = "ENTER"
K_SHIFT = "SHIFT"

# 3 rows × 10 uniform cells.  Extensible: add rows / widen the grid and the
# geometry code (cell_w = width / COLS) still works.
KEYBOARD_ROWS: tuple[tuple[str, ...], ...] = (
    ("q", "w", "e", "r", "t", "y", "u", "i", "o", "p"),
    ("a", "s", "d", "f", "g", "h", "j", "k", "l", K_SHIFT),
    ("z", "x", "c", "v", "b", "n", "m", K_SPACE, K_ENTER, K_BACK),
)
KEYBOARD_COLS = max(len(row) for row in KEYBOARD_ROWS)

_LETTERS = frozenset(
    "abcdefghijklmnopqrstuvwxyz" + "abcdefghijklmnopqrstuvwxyz".upper()
)


def keyboard_key_at(
    bounds: tuple[float, float, float, float],
    x: float,
    y: float,
) -> str | None:
    """Return the key label under ``(x, y)`` in a keyboard whose screen
    rectangle is ``bounds = (x0, y0, width, height)``, or ``None``."""
    x0, y0, w, h = bounds
    if w <= 0 or h <= 0:
        return None
    if x < x0 or y < y0 or x >= x0 + w or y >= y0 + h:
        return None
    col = int((x - x0) * KEYBOARD_COLS / w)
    row = int((y - y0) * len(KEYBOARD_ROWS) / h)
    try:
        return KEYBOARD_ROWS[row][col]
    except IndexError:
        return None


def keyboard_text_for(key: str, shift: bool) -> str:
    """Map a keyboard key label to the text it should emit.

    Returns a sentinel like ``K_BACK``/``K_ENTER``/``K_SPACE``/``K_SHIFT``
    for control keys; the backend translates those into OS keystrokes.
    """
    if key is None:
        return ""
    if key in (K_BACK, K_ENTER, K_SPACE, K_SHIFT):
        return key
    if key in _LETTERS:
        return key.upper() if shift else key.lower()
    return key


# ── OS backends ────────────────────────────────────────────────────────────

class MouseBackend:
    """Abstraction over OS cursor/keyboard calls.  Subclasses implement the
    actual side effects; tests inject a recording backend."""

    name = "null"

    def available(self) -> bool:
        return True

    def move(self, x: float, y: float) -> None:  # pragma: no cover - protocol
        raise NotImplementedError

    def mouse_down(self) -> None:  # pragma: no cover - protocol
        raise NotImplementedError

    def mouse_up(self) -> None:  # pragma: no cover - protocol
        raise NotImplementedError

    def scroll(self, delta: int) -> None:  # pragma: no cover - protocol
        raise NotImplementedError

    def type_text(self, text: str) -> None:  # pragma: no cover - protocol
        raise NotImplementedError


class NullBackend(MouseBackend):
    """Inert backend — used when VM is disabled or as the test baseline."""

    name = "null"

    def move(self, x, y): pass
    def mouse_down(self): pass
    def mouse_up(self): pass
    def scroll(self, delta): pass
    def type_text(self, text): pass


class PyAutoGUIBackend(MouseBackend):
    """Real OS control via pyautogui, imported lazily.

    Any failure (missing dependency, macOS accessibility permission, etc.)
    marks the backend unavailable and logs a clear message instead of
    crashing the gesture thread.
    """

    name = "pyautogui"

    def __init__(self, pause: float = 0.0):
        self._pg = None
        self._reason = ""
        self._available = True
        self._pause = pause
        try:
            import pyautogui
            pyautogui.FAILSAFE = False
            pyautogui.PAUSE = pause
            self._pg = pyautogui
            self._available = True
        except Exception as exc:  # ImportError / unsupported platform
            self._available = False
            self._reason = str(exc)
            logger.warning(
                "Virtual mouse disabled: pyautogui unavailable (%s)", exc,
            )

    def available(self) -> bool:
        return self._available

    def reason(self) -> str:
        return self._reason

    def _guard(self, fn: Callable, *args) -> None:
        if not self._available or self._pg is None:
            return
        try:
            fn(*args)
        except Exception as exc:
            if self._available:
                logger.warning(
                    "Virtual mouse OS call failed — disabling (%s). "
                    "On macOS grant Accessibility permission.", exc,
                )
            self._available = False
            self._reason = str(exc)

    def move(self, x: float, y: float) -> None:
        self._guard(self._pg.moveTo, int(round(x)), int(round(y)))

    def mouse_down(self) -> None:
        self._guard(self._pg.mouseDown)

    def mouse_up(self) -> None:
        self._guard(self._pg.mouseUp)

    def scroll(self, delta: int) -> None:
        if delta:
            self._guard(self._pg.scroll, int(delta))

    def type_text(self, text: str) -> None:
        for ch in text:
            self._type_char(ch)

    def _type_char(self, ch: str) -> None:
        if ch == K_BACK:
            self._guard(self._pg.press, "backspace")
        elif ch == K_ENTER:
            self._guard(self._pg.press, "enter")
        elif ch == K_SPACE:
            self._guard(self._pg.press, "space")
        elif ch in ("!", "@", "#", "$", "%", "^", "&", "*", "(", ")", "_", "+",
                    "{", "}", "|", ":", "\"", "<", ">", "?", "~"):
            self._guard(self._pg.typewrite, ch)
        else:
            self._guard(self._pg.typewrite, ch)


# ── the controller ─────────────────────────────────────────────────────────

@dataclass
class VirtualMachineConfig:
    """Config snapshot used by the controller.  ``from_app_config`` reads the
    AppConfig attributes so the HUD settings panel can tune it at runtime."""

    enabled: bool = False
    region: ActiveRegion = field(default_factory=ActiveRegion)
    smoothing: float = 0.2
    dead_zone: float = 6.0
    pinch_ratio: float = 0.25
    toggle_hold: float = 1.5
    lost_timeout: float = 2.0
    dwell_ms: int = 500
    select_method: str = "dwell"  # "dwell" | "pinch"
    drag_pixels: float = 14.0     # cursor travel that turns press into drag

    @classmethod
    def from_app_config(cls, cfg) -> "VirtualMachineConfig":
        if cfg is None:
            return cls()
        region = ActiveRegion.from_config(getattr(cfg, "vm_region", None))
        try:
            select = str(getattr(cfg, "vm_select", "dwell") or "dwell").strip().lower()
        except Exception:
            select = "dwell"
        if select not in ("dwell", "pinch"):
            select = "dwell"
        return cls(
            enabled=bool(getattr(cfg, "virtual_mouse_enabled", False)),
            region=region,
            smoothing=float(getattr(cfg, "vm_smoothing", 0.2) or 0.2),
            dead_zone=float(getattr(cfg, "vm_dead_zone", 6.0) or 6.0),
            pinch_ratio=float(getattr(cfg, "vm_pinch_ratio", 0.25) or 0.25),
            toggle_hold=float(getattr(cfg, "vm_toggle_hold", 1.5) or 1.5),
            lost_timeout=float(getattr(cfg, "vm_lost_timeout", 2.0) or 2.0),
            dwell_ms=int(getattr(cfg, "vm_dwell_ms", 500) or 500),
            select_method=select,
            drag_pixels=float(getattr(cfg, "vm_drag_pixels", 14.0) or 14.0),
        )


class VirtualMachine:
    """Drives the OS cursor/keyboard from the hand-tracking stream.

    Feed it the payload produced by ``actions/gesture_controller``'s new
    ``on_tracking`` callback via :meth:`handle_tracking`, and optionally the
    classified gesture via :meth:`handle_classified` (used to suspend the
    discrete gesture→action mapping while a toggle is pending or MOUSE mode
    is active).

    ``on_mode_changed`` is called whenever the mode flips; ``on_key_typed``
    for every virtual-keyboard output.  All state is thread-local-safe to call
    from the gesture worker thread; UI callbacks must marshal to the Qt main
    thread themselves.
    """

    def __init__(
        self,
        config: VirtualMachineConfig | None = None,
        backend: MouseBackend | None = None,
        clock: Callable[[], float] = time.monotonic,
        screen_size: tuple[int, int] | None = None,
    ):
        self.config = config or VirtualMachineConfig()
        self.backend = backend or NullBackend()
        self._clock = clock
        self._screen = screen_size  # lazily resolved (None = query pyautogui)

        self.mode = Mode.NORMAL
        self.on_mode_changed: Callable[[Mode], None] | None = None
        self.on_key_typed: Callable[[str], None] | None = None
        self.on_hover_key: Callable[[str | None], None] | None = None
        self.on_note: Callable[[str], None] | None = None   # HUD/log notes

        self._smoother = ExponentialSmoother(self.config.smoothing)
        self._smoothed: tuple[float, float] | None = None
        self._emitted: tuple[float, float] | None = None

        self._fist_since: float | None = None      # sustained-fist toggle hold
        self._fist_pending = False                 # a fist is currently held
        self._toggle_fired = False                 # debounce: hold released since last toggle
        self._last_seen: float = self._clock()

        self._pinch_down = False                # pinch currently closed
        self._mouse_down = False                # backend.mouse_down() outstanding
        self._dragging = False
        self._press_start: tuple[float, float] | None = None

        self._two_extended = False
        self._two_prev_y: float | None = None

        self._kb_active = False                    # overlay is shown
        self._kb_bounds: tuple[float, float, float, float] | None = None
        self._kb_hover_key: str | None = None
        self._kb_hover_since: float | None = None
        self._kb_fired_key: str | None = None
        self._shift = False

    # ── screen resolution ──────────────────────────────────────────────────
    def _screen_size(self) -> tuple[int, int]:
        if self._screen is not None:
            return self._screen
        try:
            import pyautogui
            w, h = pyautogui.size()
            self._screen = (int(w), int(h))
        except Exception:
            self._screen = (1920, 1080)
        return self._screen

    # ── public API used by the UI ──────────────────────────────────────────
    @property
    def is_active(self) -> bool:
        return self.mode is Mode.MOUSE

    def toggle_mode(self, reason: str = "") -> Mode:
        """Flip mode explicitly (used by voice intent / HUD shortcut)."""
        if not self.config.enabled and self.mode is Mode.NORMAL:
            self._note("Virtual mouse disabled in config (enable it in settings)")
            return self.mode
        self.mode = (
            Mode.NORMAL if self.mode is Mode.MOUSE else Mode.MOUSE
        )
        self._reset_for_mode_change()
        note = "Virtual mouse ON" if self.is_active else "Virtual mouse OFF"
        if reason:
            note += f" ({reason})"
        self._note(note)
        logger.info("Virtual mouse mode -> %s", self.mode.value)
        if self.on_mode_changed is not None:
            try:
                self.on_mode_changed(self.mode)
            except Exception:
                logger.exception("on_mode_changed callback failed")
        return self.mode

    def handle_voice_toggle(self) -> Mode:
        """Secondary toggle path: 'mouse mode' / 'exit mouse mode' intents."""
        return self.toggle_mode(reason="voice")

    def set_mouse_mode(self, active: bool, reason: str = "voice") -> Mode:
        """Flip to a specific mode, no-op if already there (voice on/off)."""
        if active and self.mode is Mode.NORMAL:
            return self.toggle_mode(reason=reason)
        if not active and self.mode is Mode.MOUSE:
            return self.toggle_mode(reason=reason)
        return self.mode

    @property
    def fist_pending(self) -> bool:
        """True while a fist is held (toggle candidate) — the UI uses this to
        suspend the discrete grab→sleep mapping so holding a fist does not
        also put the assistant to sleep."""
        return self._fist_pending

    def suspend_discrete(self) -> bool:
        """True when the discrete gesture→action mapping must NOT run:
        MOUSE mode active, or a fist toggle candidate is being held."""
        return self.is_active or self._fist_pending

    # ── keyboard overlay wiring (UI sets these) ────────────────────────────
    def set_keyboard_overlay(self, visible: bool, bounds=None) -> None:
        self._kb_active = visible
        self._kb_bounds = tuple(float(v) for v in bounds) if bounds else None
        self._reset_kb_state()

    @property
    def keyboard_active(self) -> bool:
        return self._kb_active

    def _reset_kb_state(self) -> None:
        self._kb_hover_key = None
        self._kb_hover_since = None
        self._kb_fired_key = None
        self._shift = False

    # ── tracking stream ────────────────────────────────────────────────────
    def handle_tracking(self, hand: dict | None) -> None:
        """Process one hand-tracking payload (see gesture_controller
        ``on_tracking``).  ``hand`` is None when no hand was detected this
        frame.  Pure-ish: only OS effects go through the backend."""
        now = self._clock()

        if not self.config.enabled:
            self._last_seen = now
            return

        if hand is None:
            if self.mode is Mode.MOUSE:
                # Emergency exit: no tracking for > lost_timeout.
                if now - self._last_seen > self.config.lost_timeout:
                    self._exit_emergency()
            self._fist_pending = False
            self._fist_since = None
            self._release_mouse()
            self._two_extended = False
            self._two_prev_y = None
            return

        self._last_seen = now

        fist = bool(hand.get("fist"))
        self._fist_pending = fist
        if fist:
            if self._fist_since is None:
                self._fist_since = now
                self._toggle_fired = False
            elif not self._toggle_fired and now - self._fist_since >= self.config.toggle_hold:
                self._toggle_fired = True
                self._note("Fist held → mode toggle")
                self.toggle_mode(reason="fist")
                return
        else:
            self._fist_since = None
            self._toggle_fired = False

        if not self.is_active:
            return  # normal mode: discrete gestures handle everything else

        # ── MOUSE mode ────────────────────────────────────────────────────
        frame_w = float(hand.get("frame_w", 320))
        frame_h = float(hand.get("frame_h", 240))
        px = float(hand.get("px", 0.0))
        py = float(hand.get("py", 0.0))
        screen_w, screen_h = self._screen_size()
        target = map_point_to_screen(
            px, py, frame_w, frame_h, screen_w, screen_h, self.config.region,
        )
        self._smoothed = self._smoother.push(*target)

        # Dead zone: ignore sub-threshold drift so tremor doesn't jitter.
        moved = False
        if self._smoothed is not None:
            if self._last_emitted is None or distance(self._smoothed, self._last_emitted) >= self.config.dead_zone:
                self.backend.move(*self._smoothed)
                self._last_emitted = self._smoothed
                moved = True

        over_key = self._over_key(self._smoothed)

        if self.on_hover_key is not None:
            try:
                self.on_hover_key(over_key)
            except Exception:
                logger.exception("on_hover_key callback failed")

        # pinch → click / drag (or key select when over the overlay)
        pinch = float(hand.get("pinch_ratio", 1.0)) < self.config.pinch_ratio
        if over_key:
            self._select_key_overlay(pinch, over_key)
        else:
            self._handle_click(pinch, moved)

        # two-finger vertical movement → scroll
        self._handle_scroll(hand)

    # ── internal helpers ───────────────────────────────────────────────────
    @property
    def _last_emitted(self) -> tuple[float, float] | None:
        return self._emitted

    @_last_emitted.setter
    def _last_emitted(self, v) -> None:
        self._emitted = v

    def _reset_for_mode_change(self) -> None:
        self._release_mouse()
        self._smoother.reset()
        self._emitted = None
        self._two_extended = False
        self._two_prev_y = None
        self._reset_kb_state()

    def _release_mouse(self) -> None:
        self._pinch_down = False
        self._dragging = False
        self._press_start = None
        if self._mouse_down:
            self.backend.mouse_up()
            self._mouse_down = False

    def _exit_emergency(self) -> None:
        self._note("Hand lost — emergency exit to normal mode")
        if self.mode is Mode.MOUSE:
            self.toggle_mode(reason="hand lost")
        self._release_mouse()

    def _note(self, text: str) -> None:
        if self.on_note is not None:
            try:
                self.on_note(text)
            except Exception:
                pass
        logger.info("%s", text)

    def _over_key(self, pos) -> str | None:
        if not self._kb_active or self._kb_bounds is None or pos is None:
            return None
        return keyboard_key_at(self._kb_bounds, pos[0], pos[1])

    def _handle_click(self, pinch: bool, moved: bool) -> None:
        if pinch and not self._pinch_down:
            self._pinch_down = True
            self._press_start = self._smoothed
            self._dragging = False
            self.backend.mouse_down()
            self._mouse_down = True
        elif not pinch and self._pinch_down:
            self._release_mouse()
        elif self._pinch_down and self._press_start is not None:
            if not self._dragging and distance(self._smoothed, self._press_start) >= self.config.drag_pixels:
                self._dragging = True
            # while dragging, cursor keeps following the palm (mouse_down held)

    def _handle_scroll(self, hand: dict) -> None:
        two = bool(hand.get("two_extended"))
        sy = self._smoothed[1] if self._smoothed else None
        if two and not self._two_extended:
            self._two_extended = True
            self._two_prev_y = sy
        elif two and self._two_extended:
            if sy is not None and self._two_prev_y is not None:
                dy = self._two_prev_y - sy  # hand up → positive scroll
                if abs(dy) >= self.config.dead_zone:
                    steps = int(dy / self.config.dead_zone)
                    if steps:
                        self.backend.scroll(steps)
                        self._two_prev_y = sy
            if sy is not None:
                self._two_prev_y = sy
        else:
            self._two_extended = False
            self._two_prev_y = None

    # ── keyboard dwell / pinch select ──────────────────────────────────────
    def _select_key_overlay(self, pinch: bool, over_key: str | None) -> None:
        key = over_key or self._kb_hover_key
        now = self._clock()

        if self.config.select_method == "pinch":
            if pinch and not self._pinch_down:
                self._pinch_down = True
                self._fire_key(key)
            elif not pinch:
                self._pinch_down = False
            return

        # dwell — accumulate only while the cursor stays over the same key
        if key is None:
            self._kb_hover_key = None
            self._kb_hover_since = None
            self._kb_fired_key = None
            return
        if key != self._kb_hover_key:
            self._kb_hover_key = key
            self._kb_hover_since = now
            self._kb_fired_key = None
            return
        if (
            self._kb_hover_since is not None
            and (now - self._kb_hover_since) * 1000 >= self.config.dwell_ms
            and self._kb_fired_key != key
        ):
            self._fire_key(key)

    def _fire_key(self, key: str | None) -> None:
        if not key:
            return
        self._kb_fired_key = key
        if key == K_SHIFT:
            self._shift = not self._shift
            return
        text = keyboard_text_for(key, self._shift)
        if key in _LETTERS:
            self._shift = False
        self.backend.type_text(text)
        self._kb_hover_since = self._clock()
        if self.on_key_typed is not None:
            try:
                self.on_key_typed(text)
            except Exception:
                logger.exception("on_key_typed callback failed")
