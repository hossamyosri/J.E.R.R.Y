"""Tests for memory.memory_manager.

Uses a temporary file to avoid clobbering real long-term memory.
"""

import json
import pytest
from pathlib import Path
from unittest.mock import patch

from memory.memory_manager import (
    load_memory, update_memory, format_memory_for_prompt,
    save_session_summary, pop_last_session,
    _empty_memory,
)


@pytest.fixture
def mem_path(tmp_path):
    """Replace MEMORY_PATH with a temporary file for test isolation."""
    p = tmp_path / "long_term.json"
    with patch("memory.memory_manager.MEMORY_PATH", p):
        yield p


class TestEmptyMemory:
    def test_structure(self):
        mem = _empty_memory()
        assert set(mem.keys()) == {"identity", "preferences", "projects",
                                    "relationships", "wishes", "notes"}
        for v in mem.values():
            assert v == {}

    def test_load_memory_returns_empty_on_missing_file(self, mem_path):
        assert not mem_path.exists()
        mem = load_memory()
        assert mem == _empty_memory()


class TestUpdateMemory:
    def test_adds_entry(self, mem_path):
        mem_path.write_text(json.dumps({"identity": {}}), encoding="utf-8")
        update_memory({"identity": {"name": {"value": "Test"}}})
        data = json.loads(mem_path.read_text(encoding="utf-8"))
        assert data["identity"]["name"]["value"] == "Test"


class TestFormatMemoryForPrompt:
    def test_empty(self):
        result = format_memory_for_prompt({})
        assert result == ""

    def test_with_data(self):
        mem = {
            "identity": {"name": {"value": "Alice", "updated": "2025-01-01"}},
            "preferences": {"color": {"value": "blue", "updated": "2025-01-01"}},
        }
        result = format_memory_for_prompt(mem)
        assert "Alice" in result
        assert "blue" in result
        assert "WHAT YOU KNOW ABOUT THIS PERSON" in result

    def test_none_returns_empty(self):
        assert format_memory_for_prompt(None) == ""


class TestSaveSessionSummary:
    def test_saves_to_memory(self, mem_path):
        save_session_summary("Test summary", "en")
        data = json.loads(mem_path.read_text(encoding="utf-8"))
        sessions = data.get("sessions", [])
        assert len(sessions) == 1
        assert sessions[0]["summary"] == "Test summary"
        assert sessions[0]["language"] == "en"

    def test_does_not_save_empty(self, mem_path):
        save_session_summary("")
        assert not mem_path.exists() or len(json.loads(
            mem_path.read_text(encoding="utf-8")
        ).get("sessions", [])) == 0


class TestPopLastSession:
    def test_returns_none_when_empty(self, mem_path):
        assert pop_last_session() is None

    def test_pops_last_entry(self, mem_path):
        save_session_summary("First", "en")
        save_session_summary("Second", "en")
        result = pop_last_session()
        assert result is not None
        assert result["summary"] == "Second"

        # Remaining should have only "First"
        remaining = pop_last_session()
        assert remaining is not None
        assert remaining["summary"] == "First"

        # Now empty
        assert pop_last_session() is None

    def test_does_not_crash_on_missing_file(self, mem_path):
        assert pop_last_session() is None
