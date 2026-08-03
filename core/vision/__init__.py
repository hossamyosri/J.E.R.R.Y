"""Computer-vision integration for Mark-L.

Currently exposes the gesture → action mapping that turns MediaPipe hand
gestures into assistant actions via a YAML-driven, debounced router.
"""

from core.vision.gesture_actions import (
    GestureAction,
    GestureActionMapper,
    dispatch_action,
    execute_result,
)

__all__ = [
    "GestureAction",
    "GestureActionMapper",
    "dispatch_action",
    "execute_result",
]
