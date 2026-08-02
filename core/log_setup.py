"""Unified logging setup — replaces bare print() throughout the project.

Usage in any module::

    from core.log_setup import get_logger
    logger = get_logger(__name__)
    logger.info("…")
    logger.warning("…")
    logger.error("…")

All loggers write to both stdout (structured, colour-coded on Windows)
and a dated file in ``logs/``.
"""

from __future__ import annotations

import io
import logging
import sys
from pathlib import Path
from datetime import datetime

# Keep a module-level reference so the UTF-8 wrapper isn't garbage-collected
# (its destructor would otherwise close the underlying sys.stdout buffer).
_CONSOLE_STREAM = None


def _force_utf8_stdio() -> None:
    """Reconfigure the real ``sys.stdout``/``sys.stderr`` to UTF-8.

    On Windows the default console codec is cp1252, which cannot encode
    Arabic/Turkish characters and raised ``UnicodeEncodeError`` in the console
    logging handler. Reconfiguring the *actual* stream objects (with
    ``errors='replace'`` so logging never crashes on non-Latin text) fixes every
    writer that grabbed the raw stream — our ``StreamHandler``, third-party
    handlers (uvicorn), ``traceback.print_exc``, logging's ``lastResort`` and
    bare ``print()`` — instead of only the one handler we construct here.
    """
    for _name in ("stdout", "stderr"):
        _stream = getattr(sys, _name, None)
        _reconfigure = getattr(_stream, "reconfigure", None)
        if _reconfigure is None:
            continue
        try:
            _reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


# Run at import time so the streams are UTF-8 before any application logging.
_force_utf8_stdio()


def _utf8_console_stream():
    """Return a UTF-8 stream for the console logging handler.

    Prefers the reconfigured ``sys.stdout``; if reconfigure is unavailable
    (Python < 3.7 or a non-TextIOWrapper stream) falls back to wrapping the
    underlying buffer in a UTF-8 ``TextIOWrapper`` with ``errors='replace'``.
    """
    global _CONSOLE_STREAM
    if _CONSOLE_STREAM is not None:
        return _CONSOLE_STREAM
    _force_utf8_stdio()
    _stdout = getattr(sys, "stdout", None)
    _encoding = getattr(_stdout, "encoding", "") or ""
    if _stdout is not None and _encoding.lower().replace("-", "") == "utf8":
        _CONSOLE_STREAM = _stdout
        return _CONSOLE_STREAM
    buf = getattr(_stdout, "buffer", None)
    if buf is not None:
        try:
            _CONSOLE_STREAM = io.TextIOWrapper(buf, encoding="utf-8", errors="replace")
            return _CONSOLE_STREAM
        except Exception:
            pass
    _CONSOLE_STREAM = _stdout or getattr(sys, "stderr", None)
    return _CONSOLE_STREAM


def _logs_dir() -> Path:
    base = Path(__file__).resolve().parent.parent
    ld = base / "logs"
    ld.mkdir(parents=True, exist_ok=True)
    return ld


def setup_logging(level: int = logging.INFO) -> None:
    """Idempotent top-level call — call once at startup."""
    _force_utf8_stdio()
    logger = logging.getLogger()
    if logger.handlers:
        return  # already set up

    logger.setLevel(level)

    fmt = logging.Formatter(
        "[%(levelname)s] %(name)s: %(message)s",
    )

    # Console handler (UTF-8, never crashes on Arabic/Turkish text)
    ch = logging.StreamHandler(_utf8_console_stream())
    ch.setLevel(level)
    ch.setFormatter(fmt)
    logger.addHandler(ch)

    # Dated file handler
    date_str = datetime.now().strftime("%Y-%m-%d")
    fh = logging.FileHandler(
        _logs_dir() / f"jarvis_{date_str}.log",
        encoding="utf-8",
    )
    fh.setLevel(level)
    fh.setFormatter(
        logging.Formatter(
            "%(asctime)s [%(levelname)s] %(name)s: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        ),
    )
    logger.addHandler(fh)

    # Squelch noisy third-party loggers
    for noisy in ("httpx", "httpcore", "chardet", "urllib3", "selenium"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    """Get a module-level logger with consistent name format."""
    return logging.getLogger(name)
