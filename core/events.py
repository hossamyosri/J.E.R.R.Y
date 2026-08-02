"""Thread-safe event bus for cross-thread communication.

Emitters call ``bus.emit(type, data)`` from any thread.
The main-thread consumer calls ``bus.drain(callback)`` periodically
(e.g. inside a pywebview timer or asyncio loop iteration) to dispatch
all queued events to the given callback on the correct thread.
"""

from __future__ import annotations

import queue
import threading
import logging
from typing import Any, Callable

logger = logging.getLogger(__name__)


class EventBus:
    def __init__(self):
        self._q: queue.Queue[tuple[str, Any]] = queue.Queue()
        self._lock = threading.Lock()
        self._subscribers: dict[str, list[Callable[[Any], None]]] = {}

    def emit(self, event_type: str, data: Any = None) -> None:
        self._q.put((event_type, data))

    def subscribe(self, event_type: str, callback: Callable[[Any], None]) -> None:
        with self._lock:
            self._subscribers.setdefault(event_type, []).append(callback)

    def drain(self, handler: Callable[[str, Any], None] | None = None) -> int:
        """Process all queued events.  Call from the main thread only.

        If *handler* is given it is called for every event.
        If *handler* is ``None`` events are dispatched to registered subscribers.
        Returns the number of events processed.
        """
        count = 0
        while True:
            try:
                event_type, data = self._q.get_nowait()
            except queue.Empty:
                break
            count += 1
            if handler is not None:
                try:
                    handler(event_type, data)
                except Exception:
                    logger.exception("EventBus handler error for %s", event_type)
            else:
                with self._lock:
                    cbs = list(self._subscribers.get(event_type, []))
                for cb in cbs:
                    try:
                        cb(data)
                    except Exception:
                        logger.exception("EventBus subscriber error for %s", event_type)
        return count

    @property
    def pending(self) -> int:
        return self._q.qsize()
