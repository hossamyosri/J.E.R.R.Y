"""Gesture → action mapping for the vision pipeline.

Extends the MediaPipe gesture recognition (``actions/gesture_controller.py``)
from pure detection into assistant actions.  The mapping itself lives in
``config/gestures.yaml`` so gestures can be re-bound without touching code.

The design mirrors the intent router (``core/intent_router.py``): a config
file is loaded and compiled once, and :meth:`GestureActionMapper.handle`
returns a ready-to-use :class:`~core.skills.base.SkillResult` (or ``None``)
and never raises.  A per-gesture cooldown debounces a held pose so one hand
signal triggers exactly one action.

Consumers pass the returned :class:`SkillResult` to :func:`dispatch_action`,
which translates the machine-readable ``action`` id into real side effects —
``StateMachine`` transitions (wake/sleep) or injected callables
(toggle_mute, cycle_view, confirm, dismiss, volume).  No PyQt imports here,
so the whole module is unit-testable headlessly.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from core.pipeline import State
from core.skills.base import SkillResult

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent.parent.parent
DEFAULT_CONFIG_PATH = BASE_DIR / "config" / "gestures.yaml"

DEFAULT_COOLDOWN = 1.5

# Fallback aliases when the YAML omits an `aliases` section.
_DEFAULT_ALIASES: dict[str, str] = {"open_palm": "spread"}


@dataclass(frozen=True)
class GestureAction:
    """One gesture → action rule, as loaded from ``config/gestures.yaml``."""

    name: str
    action: str
    label: str = ""
    response: str = ""
    cooldown: float = DEFAULT_COOLDOWN
    enabled: bool = True
    params: dict = field(default_factory=dict)


class GestureActionMapper:
    """Look up and debounce gesture signals.

    * ``reload()`` (re)reads the YAML mapping.
    * ``handle(gesture)`` returns a :class:`SkillResult` the first time a
      gesture fires, then ``None`` until its per-gesture cooldown elapses.
    """

    def __init__(
        self,
        config_path: str | Path = DEFAULT_CONFIG_PATH,
        default_cooldown: float = DEFAULT_COOLDOWN,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config_path = Path(config_path)
        self.default_cooldown = max(0.0, float(default_cooldown))
        self._clock = clock
        self._lock = threading.Lock()
        self._actions: dict[str, GestureAction] = {}
        self._aliases: dict[str, str] = dict(_DEFAULT_ALIASES)
        self._last_triggered: dict[str, float] = {}
        self._triggers: dict[str, int] = {}
        self.reload()

    # ── config ────────────────────────────────────────────────────────────
    def reload(self) -> None:
        """(Re)load the gesture mapping from ``config_path``."""
        actions, aliases, default_cooldown = self._load(
            self.config_path, self.default_cooldown,
        )
        with self._lock:
            self._actions = actions
            self._aliases = aliases
            self.default_cooldown = default_cooldown
            self._last_triggered.clear()
        logger.info(
            "Gesture mapper loaded %d mapping(s) from %s",
            len(self._actions), self.config_path,
        )

    def _load(
        self,
        path: Path,
        default_cooldown: float,
    ) -> tuple[dict[str, GestureAction], dict[str, str], float]:
        try:
            import yaml
        except ImportError:
            logger.warning(
                "PyYAML is not installed — gesture mapping disabled. "
                "Install with: pip install pyyaml",
            )
            return {}, dict(_DEFAULT_ALIASES), default_cooldown

        try:
            raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except Exception as exc:
            logger.error("Failed to load %s: %s", path, exc)
            return {}, dict(_DEFAULT_ALIASES), default_cooldown

        if not isinstance(raw, dict):
            logger.error("%s must be a YAML mapping", path)
            return {}, dict(_DEFAULT_ALIASES), default_cooldown

        raw_default = raw.get("default_cooldown")
        try:
            fallback = max(
                0.0,
                float(raw_default if raw_default is not None else default_cooldown),
            )
        except (TypeError, ValueError):
            fallback = default_cooldown

        aliases = dict(_DEFAULT_ALIASES)
        raw_aliases = raw.get("aliases")
        if isinstance(raw_aliases, dict):
            for key, val in raw_aliases.items():
                src, dst = self.normalize(key), self.normalize(val)
                if src and dst:
                    aliases[src] = dst

        actions: dict[str, GestureAction] = {}
        raw_gestures = raw.get("gestures")
        if not isinstance(raw_gestures, dict):
            logger.error("%s has no 'gestures' mapping", path)
            return {}, aliases, fallback
        for key, entry in raw_gestures.items():
            gesture = self._parse_entry(key, entry, fallback)
            if gesture is not None:
                actions[self.normalize(key)] = gesture
        return actions, aliases, fallback

    @classmethod
    def _parse_entry(
        cls,
        name: object,
        entry: object,
        default_cooldown: float,
    ) -> GestureAction | None:
        if not isinstance(entry, dict):
            return None
        action = str(entry.get("action") or "").strip()
        if not action:
            return None
        raw_cooldown = entry.get("cooldown")
        try:
            cooldown = max(
                0.0,
                float(raw_cooldown if raw_cooldown is not None else default_cooldown),
            )
        except (TypeError, ValueError):
            cooldown = default_cooldown
        enabled = entry.get("enabled", True)
        if isinstance(enabled, str):
            enabled = enabled.strip().lower() not in ("0", "false", "no", "off")
        params = entry.get("params")
        return GestureAction(
            name=str(name).strip(),
            action=action,
            label=str(entry.get("label") or "").strip(),
            response=str(entry.get("response") or "").strip(),
            cooldown=cooldown,
            enabled=bool(enabled),
            params=dict(params) if isinstance(params, dict) else {},
        )

    # ── name handling ─────────────────────────────────────────────────────
    @staticmethod
    def normalize(name: Any) -> str:
        """Normalize any gesture reference to its canonical lowercase key.

        Accepts ``actions.gesture_controller.Gesture`` enum instances
        (uses ``.value``), their ``.name`` strings ("PINCH"), and plain
        strings ("spread", "Swipe_Left").
        """
        if hasattr(name, "value"):  # Gesture enum member
            name = name.value
        return str(name or "").strip().lower().replace(" ", "_")

    def resolve(self, name: Any) -> str:
        """Normalized name after alias resolution (``open_palm`` → ``spread``)."""
        key = self.normalize(name)
        with self._lock:
            return self._aliases.get(key, key)

    # ── lookup ────────────────────────────────────────────────────────────
    def get(self, name: Any) -> GestureAction | None:
        """Return the :class:`GestureAction` for *name*, or ``None``."""
        key = self.resolve(name)
        with self._lock:
            return self._actions.get(key)

    def is_cooling_down(self, name: Any) -> bool:
        """True while the last trigger of *name* is still inside cooldown."""
        key = self.resolve(name)
        with self._lock:
            last = self._last_triggered.get(key)
            if last is None:
                return False
            gesture = self._actions.get(key)
            cooldown = gesture.cooldown if gesture else self.default_cooldown
            return self._clock() - last < cooldown

    def clear_cooldowns(self) -> None:
        with self._lock:
            self._last_triggered.clear()

    # ── routing ───────────────────────────────────────────────────────────
    def handle(self, name: Any, data: dict | None = None) -> SkillResult | None:
        """Classify *name*.

        Returns a :class:`SkillResult` whose ``data`` carries ``gesture``,
        ``action``, ``hud_text``, ``params`` and ``cooldown`` — the same
        router pattern the intent router uses — or ``None`` when the gesture
        is unmapped, disabled, or still inside its cooldown.  Never raises.
        """
        key = self.resolve(name)
        with self._lock:
            gesture = self._actions.get(key)
            if gesture is None or not gesture.enabled:
                return None
            now = self._clock()
            last = self._last_triggered.get(key)
            if last is not None and now - last < gesture.cooldown:
                logger.debug(
                    "Gesture '%s' suppressed by cooldown (%.2fs)",
                    key, gesture.cooldown,
                )
                return None
            self._last_triggered[key] = now
            self._triggers[key] = self._triggers.get(key, 0) + 1

        logger.info("Gesture triggered: %r -> action=%r", key, gesture.action)
        return SkillResult(
            success=True,
            response=gesture.response,
            data={
                "gesture": key,
                "action": gesture.action,
                "hud_text": gesture.label or gesture.action.replace("_", " ").upper(),
                "label": gesture.label,
                "params": dict(gesture.params),
                "cooldown": gesture.cooldown,
                "raw": dict(data or {}),
            },
        )

    # ── accessors ─────────────────────────────────────────────────────────
    @property
    def actions(self) -> dict[str, GestureAction]:
        """Currently loaded mappings keyed by canonical gesture name."""
        with self._lock:
            return dict(self._actions)

    @property
    def trigger_counts(self) -> dict[str, int]:
        """Per-gesture trigger counters (for tuning)."""
        with self._lock:
            return dict(self._triggers)

    def __len__(self) -> int:
        with self._lock:
            return len(self._actions)


# ── action execution ──────────────────────────────────────────────────────
# `dispatch_action` translates the YAML `action` id into concrete behaviour.
# Dependencies are injected so this stays headless-testable: only the keys the
# action needs are consulted, and a missing dependency just means "not
# handled" (returns "").  `sm` is the core.pipeline.StateMachine (its
# transitions are lock-guarded and thread-safe), while UI-facing callables are
# expected to marshal back to the Qt main thread themselves.
#
#   deps keys:
#     sm          StateMachine            wake / sleep
#     toggle_mute callable()              mute_toggle
#     muted       callable() -> bool      mute_toggle (flash text accuracy)
#     cycle_view  callable(direction)     view_next / view_prev  (±1)
#     confirm     callable()              confirm
#     dismiss     callable()              dismiss
#     volume      callable(delta)         volume_up / volume_down  (±1)
#     open_settings callable()            open_settings (opens the HUD panel)
#     log         callable(str)           warnings for missing dependencies


def dispatch_action(
    action_id: str,
    deps: dict,
    data: dict | None = None,
) -> str:
    """Execute *action_id* using the injected *deps*.

    Returns a short human-readable note describing what happened (for the HUD
    flash / log), or ``""`` when the action is unknown or its dependency is
    missing.  Never raises.
    """
    if not action_id:
        return ""
    data = data or {}

    def _run(fn: Callable | None, *args: Any) -> Any:
        if fn is None:
            return None
        try:
            return fn(*args)
        except Exception:
            logger.exception("Gesture action %r dependency raised", action_id)
            return None

    log = deps.get("log")
    sm = deps.get("sm")

    if action_id in ("wake", "wake_up"):
        if sm is None or not sm.can_transition(State.LISTENING):
            _warn(log, f"Gesture '{action_id}' ignored — wake not possible")
            return ""
        sm.transition(State.LISTENING)
        return "Wake"

    if action_id in ("sleep", "sleep_now"):
        if sm is None or not sm.can_transition(State.SLEEP):
            _warn(log, f"Gesture '{action_id}' ignored — sleep not possible")
            return ""
        sm.transition(State.SLEEP)
        return "Sleep"

    if action_id == "mute_toggle":
        if deps.get("toggle_mute") is None:
            return ""
        _run(deps["toggle_mute"])
        muted = deps.get("muted")
        if callable(muted):
            return "Microphone muted" if muted() else "Microphone active"
        return "Microphone toggled"

    if action_id in ("view_next", "view_prev"):
        cycle_view = deps.get("cycle_view")
        if cycle_view is None:
            return ""
        direction = 1 if action_id == "view_next" else -1
        _run(cycle_view, direction)
        return "View next" if direction > 0 else "View previous"

    if action_id in ("confirm", "confirm_notification"):
        if deps.get("confirm") is None:
            return ""
        _run(deps["confirm"])
        return "Confirmed"

    if action_id in ("dismiss", "dismiss_notifications"):
        if deps.get("dismiss") is None:
            return ""
        _run(deps["dismiss"])
        return "Dismissed"

    if action_id in ("volume_up", "volume_down"):
        volume = deps.get("volume")
        if volume is None:
            return ""
        _run(volume, 1 if action_id == "volume_up" else -1)
        return "Volume up" if action_id == "volume_up" else "Volume down"

    if action_id in ("open_settings", "settings"):
        if deps.get("open_settings") is None:
            return ""
        _run(deps["open_settings"])
        return "Settings"

    logger.debug("Unknown gesture action id %r", action_id)
    return ""


def execute_result(result: SkillResult | None, deps: dict) -> str:
    """Convenience wrapper: dispatch a mapper :class:`SkillResult`."""
    if result is None:
        return ""
    return dispatch_action(
        str(result.data.get("action") or ""), deps, result.data,
    )


def _warn(log: Callable | None, text: str) -> None:
    logger.info("%s", text)
    if log is not None:
        try:
            log(text)
        except Exception:
            pass
