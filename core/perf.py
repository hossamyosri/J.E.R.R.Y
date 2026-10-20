"""Command-latency instrumentation (Phase 16 — temporary diagnostic).

Lightweight, thread-local stage timer that produces one sanitized
``COMMAND_LATENCY`` log line per executed command:

    COMMAND_LATENCY action=open_app total=1.52s classify=0.009s guard=0.002s execute=1.4s tts=0.11s

Design rules (Phase 16 spec):

* monotonic clock only (``time.monotonic``);
* sanitized labels only — action ids / tool names / skill names that the
  code itself produces; never transcript text, file paths, or secrets;
* every public helper is fully exception-guarded: a fault in the
  instrumentation can never break or slow down the command path;
* no-ops whenever no trace is open on the calling thread, so callers can
  instrument shared execution paths without wiring.
"""

from __future__ import annotations

import threading
import time

try:
    from core.logging_setup import get_logger
    logger = get_logger(__name__)
except Exception:                                        # pragma: no cover
    import logging
    logger = logging.getLogger(__name__)


class CommandTrace:
    """A single command's stage timeline (monotonic)."""

    __slots__ = ("action", "t_start", "t_mark", "stages")

    def __init__(self, action: str = "") -> None:
        now = time.monotonic()
        self.action = action
        self.t_start = now
        self.t_mark = now
        self.stages: dict[str, float] = {}

    def stage(self, name: str) -> None:
        now = time.monotonic()
        self.stages[name] = round(self.stages.get(name, 0.0) + (now - self.t_mark), 4)
        self.t_mark = now

    def finish(self) -> float:
        total = round(time.monotonic() - self.t_start, 4)
        lines = " ".join(f"{k}={v:.3f}s" for k, v in self.stages.items() if v > 0)
        logger.info(
            "COMMAND_LATENCY action=%s total=%.3fs%s",
            self.action or "unknown",
            total,
            (" " + lines) if lines else "",
        )
        return total


_local = threading.local()


def _current() -> CommandTrace | None:
    return getattr(_local, "trace", None)


def begin(action: str = "") -> None:
    """Open a new timing trace for a command on the calling thread."""
    try:
        _local.trace = CommandTrace(action or "")
    except Exception:                                    # pragma: no cover
        logger.exception("perf.begin failed")


def label(action: str) -> None:
    """Attach/replace the sanitized action label once classification ran."""
    trace = _current()
    if trace is not None and trace.action in ("", "unknown", "local_command"):
        try:
            trace.action = str(action)[:60]
        except Exception:                                # pragma: no cover
            pass


def begin_stage(name: str) -> None:
    """Reset the stage measurement mark ('classify', 'execute', ...).

    Combined with :func:`stage` as ``begin_stage(name); ...; stage(name)``
    this measures the duration of a specific block; without a surrounding
    begin_stage, :func:`stage` measures time since the previous mark.
    """
    trace = _current()
    try:
        if trace is None:
            return
        trace.t_mark = time.monotonic()
        trace.stages.setdefault(name, 0.0)
    except Exception:                                    # pragma: no cover
        pass


def stage(name: str) -> None:
    """Accumulate elapsed time since the previous mark into *name*."""
    trace = _current()
    if trace is None:
        return
    try:
        trace.stage(name)
    except Exception:                                    # pragma: no cover
        pass


def finish(extra: str = "") -> float:
    """Close the trace and emit the COMMAND_LATENCY line."""
    trace = _current()
    if trace is None:
        return -1.0
    _local.trace = None
    try:
        if extra:
            trace.action = f"{trace.action}/{str(extra)[:20]}" if trace.action else str(extra)[:20]
        return trace.finish()
    except Exception:                                    # pragma: no cover
        logger.exception("perf.finish failed")
        return -1.0


def cancel() -> None:
    """Drop the current trace without logging (e.g. cancelled command)."""
    _local.trace = None
