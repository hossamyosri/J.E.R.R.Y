"""Tests for core.logging_setup — structured JSON logging."""

import io
import json
import logging
import sys

import core.logging_setup as ls
from core.logging_setup import JsonFormatter, StructuredLogger, get_logger


def _capture_handler() -> tuple[logging.Handler, io.StringIO]:
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(JsonFormatter())
    return handler, stream


def _record_for(logger, level, msg, *args, **kwargs) -> dict:
    handler, stream = _capture_handler()
    logger.addHandler(handler)
    logger.setLevel(logging.DEBUG)
    try:
        getattr(logger, level)(msg, *args, **kwargs)
        handler.flush()
        return json.loads(stream.getvalue().strip())
    finally:
        logger.removeHandler(handler)


def test_json_formatter_standard_fields():
    logger = get_logger("test.standard")
    rec = _record_for(logger, "info", "hello")
    assert rec["level"] == "INFO"
    assert rec["module"] == "test.standard"
    assert rec["message"] == "hello"
    assert "timestamp" in rec


def test_json_formatter_emits_context_dict():
    logger = get_logger("test.ctx")
    rec = _record_for(logger, "info", "work done", context={"state": "ok", "latency_ms": 12})
    assert rec["context"] == {"state": "ok", "latency_ms": 12}


def test_json_formatter_flattens_extra_keys():
    logger = get_logger("test.extra")
    rec = _record_for(logger, "warning", "slow", extra={"latency_ms": 900})
    assert rec["latency_ms"] == 900


def test_json_formatter_message_with_args():
    logger = get_logger("test.args")
    rec = _record_for(logger, "info", "state %s -> %s", "sleep", "error")
    assert rec["message"] == "state sleep -> error"


def test_json_formatter_exc_info():
    logger = get_logger("test.exc")
    rec = _record_for(logger, "error", "boom", exc_info=(ValueError, ValueError("x"), None))
    assert "exc_info" in rec
    assert "ValueError" in rec["exc_info"]


def test_get_logger_returns_structured_logger():
    logger = get_logger("test.upgrade")
    assert isinstance(logger, StructuredLogger)
    assert logger.name == "test.upgrade"


def test_log_setup_is_alias_of_logging_setup():
    import core.log_setup
    assert core.log_setup is ls
    assert core.log_setup.get_logger is ls.get_logger
    assert core.log_setup.setup_logging is ls.setup_logging


def test_setup_logging_writes_json_to_mark_l_log(tmp_path, monkeypatch):
    monkeypatch.setattr(ls, "_logs_dir", lambda: tmp_path)
    root = logging.getLogger()
    saved_handlers = list(root.handlers)
    saved_level = root.level
    for h in saved_handlers:
        root.removeHandler(h)
    try:
        ls.setup_logging()
        get_logger("test.json.file").info("hello", context={"a": 1})
        log_file = tmp_path / "mark-l.log"
        assert log_file.exists()
        lines = log_file.read_text(encoding="utf-8").strip().splitlines()
        assert lines
        rec = json.loads(lines[0])
        assert rec["level"] == "INFO"
        assert rec["module"] == "test.json.file"
        assert rec["message"] == "hello"
        assert rec["context"] == {"a": 1}
    finally:
        for h in list(root.handlers):
            root.removeHandler(h)
        for h in saved_handlers:
            root.addHandler(h)
        root.setLevel(saved_level)


def test_setup_logging_is_idempotent(tmp_path, monkeypatch):
    monkeypatch.setattr(ls, "_logs_dir", lambda: tmp_path)
    root = logging.getLogger()
    saved_handlers = list(root.handlers)
    saved_level = root.level
    for h in saved_handlers:
        root.removeHandler(h)
    try:
        ls.setup_logging()
        count = len(root.handlers)
        assert count >= 2  # console + JSON file handler
        ls.setup_logging()
        assert len(root.handlers) == count  # second call is a no-op
    finally:
        for h in list(root.handlers):
            root.removeHandler(h)
        for h in saved_handlers:
            root.addHandler(h)
        root.setLevel(saved_level)
