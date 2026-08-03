# gesture_controller.py
"""
Holographic hand gesture controller using MediaPipe Hands + OpenCV.
Runs in a background thread, emits gesture events via callbacks.

Gestures:
  - PINCH:  thumb tip + index tip touch → select / open panel
  - GRAB:   all fingers curled → grab floating panel
  - DRAG:   grab + move hand → move panel
  - SWIPE_L / SWIPE_R:  horizontal hand swipe → switch panels
  - SPREAD: open palm → close panel / dismiss
  - TWO_HAND_RESIZE: two hands pinch → resize panel

Gracefully disables itself if MediaPipe or OpenCV are not installed.
"""

from __future__ import annotations

import enum
import threading
import time
from typing import Callable


class Gesture(enum.Enum):
    NONE    = "none"
    PINCH   = "pinch"
    GRAB    = "grab"
    DRAG    = "drag"
    SWIPE_L = "swipe_left"
    SWIPE_R = "swipe_right"
    SPREAD  = "spread"
    POINT   = "point"
    THUMBS_UP = "thumbs_up"


class GestureController:
    """Background hand tracking and gesture recognition."""

    def __init__(self):
        self._running   = False
        self._thread: threading.Thread | None = None
        self._cap       = None
        self._hands     = None
        self._mp_draw   = None

        self._frame_w     = 320
        self._frame_h     = 240
        self._last_gesture = Gesture.NONE
        self._gesture_stable_frames = 0
        self._prev_hand_pos: tuple[float, float] | None = None
        self._drag_start: tuple[float, float] | None = None
        self._frame_count = 0

        # Callbacks
        self.on_gesture: Callable[[Gesture, dict], None] | None = None
        self.on_frame: Callable[[object], None] | None = None  # called with processed frame bytes

        self._available = self._check_deps()
        self._cam = None

    def _check_deps(self) -> bool:
        try:
            import cv2
            import mediapipe as mp
            return True
        except ImportError:
            return False

    @property
    def available(self) -> bool:
        return self._available

    def start(self, camera_id: int = 0):
        if not self._available or self._running:
            return
        import cv2
        import mediapipe as mp
        self._cap = cv2.VideoCapture(camera_id)
        if not self._cap.isOpened():
            self._cap = None
            return
        self._cap.set(cv2.CAP_PROP_FRAME_WIDTH, self._frame_w)
        self._cap.set(cv2.CAP_PROP_FRAME_HEIGHT, self._frame_h)
        self._hands = mp.solutions.hands.Hands(
            static_image_mode=False,
            max_num_hands=2,
            min_detection_confidence=0.6,
            min_tracking_confidence=0.5,
        )
        self._mp_draw = mp.solutions.drawing_utils
        self._mp_styles = mp.solutions.drawing_styles
        self._running = True
        self._thread = threading.Thread(target=self._loop, daemon=True, name="gesture")
        self._thread.start()

    def stop(self):
        self._running = False
        if self._thread:
            self._thread.join(timeout=2)
            self._thread = None
        if self._cap:
            import cv2
            self._cap.release()
            self._cap = None

    def _loop(self):
        import cv2
        import mediapipe as mp
        import numpy as np

        while self._running and self._cap and self._cap.isOpened():
            ret, frame = self._cap.read()
            if not ret:
                time.sleep(0.01)
                continue

            self._frame_count += 1

            # Skip every other frame for light CPU load
            if self._frame_count % 2 == 0:
                if self.on_frame:
                    ret_buf, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 70])
                    if ret_buf:
                        self.on_frame(buf.tobytes())
                cv2.waitKey(5)
                continue

            frame = cv2.flip(frame, 1)
            small = cv2.resize(frame, (320, 240))
            rgb = cv2.cvtColor(small, cv2.COLOR_BGR2RGB)
            results = self._hands.process(rgb)

            annotated = frame.copy()
            gesture = Gesture.NONE
            gesture_data = {}

            if results.multi_hand_landmarks:
                for hand_landmarks in results.multi_hand_landmarks:
                    # Scale landmarks from (320,240) back to display resolution
                    self._mp_draw.draw_landmarks(
                        annotated, hand_landmarks, mp.solutions.hands.HAND_CONNECTIONS,
                        landmark_drawing_spec=self._mp_draw.DrawingSpec(
                            color=(0, 212, 255), thickness=1, circle_radius=2),
                        connection_drawing_spec=self._mp_draw.DrawingSpec(
                            color=(0, 150, 200), thickness=1),
                    )

                    if gesture == Gesture.NONE:
                        scale_w = frame.shape[1] / 320
                        scale_h = frame.shape[0] / 240
                        gesture, gesture_data = self._recognize(
                            hand_landmarks, frame.shape[1], frame.shape[0],
                            scale_w, scale_h)

            if gesture != Gesture.NONE and gesture != self._last_gesture:
                self._gesture_stable_frames = 0
            elif gesture == self._last_gesture:
                self._gesture_stable_frames += 1
            else:
                self._gesture_stable_frames = 0

            self._last_gesture = gesture

            if self._gesture_stable_frames >= 3 and self.on_gesture:
                self.on_gesture(gesture, gesture_data)

            self._draw_hud(annotated)

            if self.on_frame:
                ret_buf, buf = cv2.imencode(".jpg", annotated, [cv2.IMWRITE_JPEG_QUALITY, 70])
                if ret_buf:
                    self.on_frame(buf.tobytes())

            cv2.waitKey(5)

    def _recognize(self, landmarks, w: int, h: int, scale_w: float = 1.0, scale_h: float = 1.0) -> tuple[Gesture, dict]:
        """Detect gesture from MediaPipe hand landmarks."""
        import math
        lm = landmarks.landmark

        # Get key points
        thumb_tip  = lm[4]
        index_tip  = lm[8]
        mid_tip    = lm[12]
        ring_tip   = lm[16]
        pinky_tip  = lm[20]
        wrist      = lm[0]

        # Distances
        def dist(a, b):
            return math.sqrt((a.x - b.x)**2 + (a.y - b.y)**2 + (a.z - b.z)**2)

        pinch_dist = dist(thumb_tip, index_tip)
        palm_size  = dist(wrist, lm[9])  # wrist to middle MCP

        # Fingers extended
        def is_extended(tip, pip):
            return tip.y < pip.y

        fingers = [
            is_extended(lm[4], lm[3]),   # thumb
            is_extended(lm[8], lm[6]),   # index
            is_extended(lm[12], lm[10]), # middle
            is_extended(lm[16], lm[14]), # ring
            is_extended(lm[20], lm[18]), # pinky
        ]
        extended_count = sum(fingers)

        # Hand center (scaled to display resolution)
        cx = int((thumb_tip.x + index_tip.x + mid_tip.x + ring_tip.x + pinky_tip.x) / 5 * w)
        cy = int((thumb_tip.y + index_tip.y + mid_tip.y + ring_tip.y + pinky_tip.y) / 5 * h)

        data = {"x": cx, "y": cy, "w": w, "h": h}

        # Gesture classification
        if pinch_dist < palm_size * 0.15:
            # Check if second hand exists for resize
            # For now just return pinch
            return Gesture.PINCH, data

        # Thumbs up: thumb extended, all other fingers curled
        if fingers[0] and not any(fingers[1:]):
            return Gesture.THUMBS_UP, data

        if extended_count <= 1:
            return Gesture.GRAB, data

        if extended_count >= 4:
            # Check for swipe
            if self._prev_hand_pos:
                dx = cx - self._prev_hand_pos[0]
                if abs(dx) > w * 0.15:
                    return Gesture.SWIPE_R if dx > 0 else Gesture.SWIPE_L, data
            self._prev_hand_pos = (cx, cy)
            return Gesture.SPREAD, data

        if extended_count == 2 and fingers[1] and fingers[2]:
            self._prev_hand_pos = (cx, cy)
            return Gesture.POINT, {"x": cx, "y": cy, **data}

        self._prev_hand_pos = (cx, cy)
        return Gesture.NONE, data

    def _draw_hud(self, frame):
        """Draw holographic HUD frame decorations."""
        import cv2
        h, w, _ = frame.shape

        # Corner brackets (cyan)
        bracket_len = 30
        color = (0, 212, 255)
        thickness = 2
        margin = 20

        # Top-left
        cv2.line(frame, (margin, margin), (margin + bracket_len, margin), color, thickness)
        cv2.line(frame, (margin, margin), (margin, margin + bracket_len), color, thickness)
        # Top-right
        cv2.line(frame, (w - margin, margin), (w - margin - bracket_len, margin), color, thickness)
        cv2.line(frame, (w - margin, margin), (w - margin, margin + bracket_len), color, thickness)
        # Bottom-left
        cv2.line(frame, (margin, h - margin), (margin + bracket_len, h - margin), color, thickness)
        cv2.line(frame, (margin, h - margin), (margin, h - margin - bracket_len), color, thickness)
        # Bottom-right
        cv2.line(frame, (w - margin, h - margin), (w - margin - bracket_len, h - margin), color, thickness)
        cv2.line(frame, (w - margin, h - margin), (w - margin, h - margin - bracket_len), color, thickness)

        # Center crosshair (subtle)
        cx, cy = w // 2, h // 2
        cv2.line(frame, (cx - 20, cy), (cx + 20, cy), (0, 212, 255, 60), 1)
        cv2.line(frame, (cx, cy - 20), (cx, cy + 20), (0, 212, 255, 60), 1)

        # Gesture indicator area (top center)
        gesture_text = {
            Gesture.PINCH: "PINCH",
            Gesture.GRAB: "GRAB",
            Gesture.SPREAD: "OPEN",
            Gesture.SWIPE_L: "SWIPE L",
            Gesture.SWIPE_R: "SWIPE R",
            Gesture.POINT: "POINT",
            Gesture.THUMBS_UP: "THUMBS UP",
        }
        label = gesture_text.get(self._last_gesture, "")
        if label:
            cv2.putText(frame, f"HOLO › {label}", (w // 2 - 60, 40),
                        cv2.FONT_HERSHEY_SIMPLEX, 0.6, (0, 212, 255), 2)

    def is_running(self) -> bool:
        return self._running
