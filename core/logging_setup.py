"""Unified structured logging for MARK-L.

This module replaces bare ``print()`` / ad-hoc ``logging.getLogger`` usage
throughout the project.  Usage in any module::

    from core.logging_setup import get_logger
    logger = get_logger(__name__)

    logger.info("message")
    logger.warning("message", context={"state": "error"})
    logger.error("message", exc_info=True)

Every record is written to ``logs/mark-l.log`` as one JSON object per line
(daily rotation, 7 backups kept) with the standardised fields:

    timestamp, level, module, message, [context], [extra...], [exc_info]

The console handler stays human-readable (``[LEVEL] module: message``) during
development; set ``MARKL_CONSOLE_JSON=1`` to emit JSON there too.

``context=`` is a convenience keyword — it is merged into the record's
``extra`` under the ``context`` key so any log call can attach structured
metadata (e.g. ``state``, ``skill_name``, ``latency_ms``) without abusing the
message string.
"""

from __future__ import annotations

import io
import json
import logging
import os
import sys
from datetime import datetime
from logging.handlers import TimedRotatingFileHandler
from pathlib import Path

# Keep a module-level reference so the UTF-8 wrapper isn't garbage-collected
# (its destructor would otherwise close the underlying sys.stdout buffer).
_CONSOLE_STREAM = None

# ``True`` when MARKL_DEV is set — used to pick the console formatter.
_IS_DEV = os.environ.get("MARKL_DEV", "").strip().lower() in ("1", "true", "yes")
# Force JSON on the console too (overrides the readable dev format).
_JSON_CONSOLE = os.environ.get("MARKL_CONSOLE_JSON", "").strip().lower() in ("1", "true", "yes")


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


# ---------------------------------------------------------------------------
# Structured records
# ---------------------------------------------------------------------------

class StructuredLogger(logging.Logger):
    """A :class:`logging.Logger` that accepts a ``context=`` keyword.

    ``context`` must be a mapping and is merged into ``extra['context']`` so
    the :class:`JsonFormatter` can emit it as structured metadata::

        logger.info("Tool executed", context={"skill_name": "web_search", "latency_ms": 42})
    """

    def _log_structured(self, level, msg, args, context, kwargs):
        if context:
            extra = dict(kwargs.get("extra") or {})
            merged = dict(extra.get("context") or {})
            merged.update(context)
            extra["context"] = merged
            kwargs["extra"] = extra
        super()._log(level, msg, args, **kwargs)

    def debug(self, msg, *args, context=None, **kwargs):
        self._log_structured(logging.DEBUG, msg, args, context, kwargs)

    def info(self, msg, *args, context=None, **kwargs):
        self._log_structured(logging.INFO, msg, args, context, kwargs)

    def warning(self, msg, *args, context=None, **kwargs):
        self._log_structured(logging.WARNING, msg, args, context, kwargs)

    def error(self, msg, *args, context=None, **kwargs):
        self._log_structured(logging.ERROR, msg, args, context, kwargs)

    def critical(self, msg, *args, context=None, **kwargs):
        self._log_structured(logging.CRITICAL, msg, args, context, kwargs)


# Future ``logging.getLogger`` calls create StructuredLogger instances.
logging.setLoggerClass(StructuredLogger)


class JsonFormatter(logging.Formatter):
    """Render a ``LogRecord`` as a single line of JSON.

    Standard fields: ``timestamp``, ``level``, ``module``, ``message``.
    A ``context`` dict attached via ``extra={'context': ...}`` (or the
    ``context=`` keyword) is emitted under ``context``; any other ``extra``
    keys are flattened into the top level of the object.
    """

    # LogRecord attributes managed by the stdlib that we never want to leak.
    _RESERVED = {
        "args", "asctime", "created", "exc_info", "exc_text", "filename",
        "funcName", "levelname", "levelno", "lineno", "module", "msecs",
        "message", "msg", "name", "pathname", "process", "processName",
        "relativeCreated", "stack_info", "taskName", "thread", "threadName",
    }

    def format(self, record: logging.LogRecord) -> str:
        data = {
            "timestamp": self.format_timestamp(record),
            "level": record.levelname,
            "module": record.name,
            "message": record.getMessage(),
        }

        context = getattr(record, "context", None)
        if context:
            data["context"] = context

        for key, value in record.__dict__.items():
            if key in self._RESERVED or key == "context":
                continue
            data[key] = value

        if record.exc_info:
            data["exc_info"] = self.formatException(record.exc_info)
        if record.stack_info:
            data["stack_info"] = self.formatStack(record.stack_info)

        return json.dumps(data, ensure_ascii=False, default=str)

    @staticmethod
    def format_timestamp(record: logging.LogRecord) -> str:
        dt = datetime.fromtimestamp(record.created)
        return dt.astimezone().isoformat(timespec="milliseconds")


# ---------------------------------------------------------------------------
# Top-level setup + accessor
# ---------------------------------------------------------------------------

def setup_logging(level: int = logging.INFO) -> None:
    """Idempotent top-level call — call once at startup.

    Writes JSON to ``logs/mark-l.log`` (rotated at midnight, 7 backups kept)
    and a readable ``[LEVEL] name: message`` line to the console for
    development.  Set ``MARKL_CONSOLE_JSON=1`` for JSON on the console too.
    """
    _force_utf8_stdio()
    root = logging.getLogger()
    if root.handlers:
        return  # already set up

    root.setLevel(level)

    if _JSON_CONSOLE:
        console_fmt: logging.Formatter = JsonFormatter()
    else:
        console_fmt = logging.Formatter("[%(levelname)s] %(name)s: %(message)s")

    # Console handler (UTF-8, never crashes on Arabic/Turkish text)
    ch = logging.StreamHandler(_utf8_console_stream())
    ch.setLevel(level)
    ch.setFormatter(console_fmt)
    root.addHandler(ch)

    # File handler — one JSON object per line, rotated daily
    fh = TimedRotatingFileHandler(
        _logs_dir() / "mark-l.log",
        when="midnight",
        backupCount=7,
        encoding="utf-8",
    )
    fh.setLevel(level)
    fh.setFormatter(JsonFormatter())
    root.addHandler(fh)

    # Squelch noisy third-party loggers
    for noisy in ("httpx", "httpcore", "chardet", "urllib3", "selenium"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def get_logger(name: str) -> logging.Logger:
    """Get a module-level structured logger with a consistent name format.

    The returned logger supports the ``context=`` keyword (see
    :class:`StructuredLogger`).  Loggers created before this module was
    imported are upgraded in place so the keyword works everywhere.
    """
    logger = logging.getLogger(name)
    if not isinstance(logger, StructuredLogger):
        try:
            logger.__class__ = StructuredLogger
        except TypeError:
            pass
    return logger
