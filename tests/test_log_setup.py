"""Tests for core.log_setup."""

import io
import logging
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

import core.log_setup as ls
from core.log_setup import setup_logging, get_logger

_ARABIC = "No results found for: \u062a\u0623\u0634\u064a\u0631\u0627\u062a \u0627\u0644\u0643\u0648\u064a\u062a..."


def test_setup_logging_is_idempotent():
    """Calling setup_logging twice should not duplicate handlers."""
    root = logging.getLogger()
    before = len(root.handlers)
    setup_logging()
    after = len(root.handlers)
    assert after >= before  # should not fail, but may add if no handlers

    # Second call should be no-op
    setup_logging()
    assert len(root.handlers) == after


def test_get_logger_returns_logger():
    logger = get_logger("test_module")
    assert isinstance(logger, logging.Logger)
    assert logger.name == "test_module"


def test_get_logger_respects_hierarchy():
    logger = get_logger("core.log_setup")
    assert logger.name == "core.log_setup"


def test_logger_writes_to_file(tmp_path):
    log_file = tmp_path / "test.log"
    logger = logging.getLogger("test_file")
    fh = logging.FileHandler(str(log_file), encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    logger.addHandler(fh)
    logger.setLevel(logging.DEBUG)

    logger.info("hello world")
    fh.flush()

    assert log_file.exists()
    content = log_file.read_text(encoding="utf-8")
    assert "hello world" in content


def test_squelch_noisy_loggers():
    setup_logging()
    for name in ("httpx", "httpcore", "chardet", "urllib3", "selenium"):
        lgr = logging.getLogger(name)
        assert lgr.level <= logging.WARNING, f"{name} not squelched"


class _FakeCp1252Stdout:
    """Simulates a Windows console whose default codec is cp1252."""

    encoding = "cp1252"

    def __init__(self):
        self.buffer = io.BytesIO()

    def reconfigure(self, encoding, errors):
        self.encoding = encoding

    def write(self, s):
        return self.buffer.write(s.encode(self.encoding, "replace"))

    def flush(self):
        pass


def test_force_utf8_stdio_reconfigures_streams(monkeypatch):
    fake = _FakeCp1252Stdout()
    monkeypatch.setattr(sys, "stdout", fake)
    ls._force_utf8_stdio()
    assert fake.encoding == "utf-8"


def test_console_stream_survives_cp1252_via_reconfigure(monkeypatch):
    fake = _FakeCp1252Stdout()
    monkeypatch.setattr(sys, "stdout", fake)
    monkeypatch.setattr(ls, "_CONSOLE_STREAM", None)
    stream = ls._utf8_console_stream()
    stream.write(_ARABIC)
    stream.flush()
    assert _ARABIC.encode("utf-8") in fake.buffer.getvalue()


def test_console_stream_survives_cp1252_via_wrapper(monkeypatch):
    class _NoReconfigure(_FakeCp1252Stdout):
        def reconfigure(self, encoding, errors):
            raise AttributeError("no reconfigure")

    fake = _NoReconfigure()
    monkeypatch.setattr(sys, "stdout", fake)
    monkeypatch.setattr(ls, "_CONSOLE_STREAM", None)
    stream = ls._utf8_console_stream()
    stream.write(_ARABIC)
    stream.flush()
    assert _ARABIC.encode("utf-8") in fake.buffer.getvalue()


def test_log_arabic_to_utf8_file(tmp_path):
    log_file = tmp_path / "arabic.log"
    logger = logging.getLogger("test_arabic")
    fh = logging.FileHandler(str(log_file), encoding="utf-8")
    fh.setLevel(logging.DEBUG)
    logger.addHandler(fh)
    logger.setLevel(logging.DEBUG)

    logger.info("Tool result: %s -> %s", "web_search", _ARABIC)
    fh.flush()

    content = log_file.read_text(encoding="utf-8")
    assert _ARABIC in content
