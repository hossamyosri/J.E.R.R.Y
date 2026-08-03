"""Tests for the two-layer core.memory system."""

import threading

import pytest

from core.memory import MemoryManager
from core.memory.heuristics import extract_facts
from core.memory.long_term import (
    DEFAULT_CONFIDENCE,
    LongTermMemory,
    MemoryFact,
    normalize_category,
)
from core.memory.short_term import ShortTermMemory


@pytest.fixture
def manager(tmp_path):
    return MemoryManager(db_path=tmp_path / "mem.db")


class TestLongTermMemory:
    def test_insert_and_search(self, manager):
        fact_id = manager.remember("The user's favorite color is blue", "preference")
        assert fact_id > 0
        results = manager.recall("favorite color blue", limit=5)
        assert len(results) == 1
        assert results[0].content == "The user's favorite color is blue"
        assert results[0].category == "preference"

    def test_unknown_category_defaults_to_fact(self, manager):
        fid = manager.remember("x", "bogus_category")
        f = manager.recall("x")[0]
        assert f.category == "fact"

    def test_empty_content_not_stored(self, manager):
        assert manager.remember("   ") == 0

    def test_forget(self, manager):
        fid = manager.remember("test fact")
        assert manager.forget(fid) is True
        assert manager.forget(fid) is False
        assert manager.recall("test") == []

    def test_confirm_bumps_confidence(self, manager):
        fid = manager.remember("something true", "fact")
        before = manager.recall("something true")[0]
        assert manager.confirm(fid) is True
        after = manager.recall("something true")[0]
        assert after.confidence > before.confidence
        assert after.last_confirmed_at is not None

    def test_recall_limit(self, manager):
        for i in range(10):
            manager.remember(f"fact number {i}")
        assert len(manager.recall("fact", limit=5)) == 5

    def test_empty_query_returns_recent(self, manager):
        manager.remember("oldest", "fact")
        manager.remember("newest", "fact")
        facts = manager.recall(limit=5)
        assert facts[0].content == "newest"

    def test_normalize_category(self):
        assert normalize_category("preferences") == "preference"
        assert normalize_category("identity") == "fact"
        assert normalize_category("Routine") == "routine"
        assert normalize_category(None) == "fact"
        assert normalize_category("bogus") == "fact"


class TestMemoryFact:
    def test_to_dict(self):
        f = MemoryFact(
            id=1, content="c", category="fact",
            created_at="2026-01-01T00:00:00Z",
            last_confirmed_at=None, confidence=DEFAULT_CONFIDENCE,
        )
        d = f.to_dict()
        assert d["id"] == 1
        assert d["category"] == "fact"


class TestShortTermMemory:
    def test_wraps_conversation_history(self):
        short = ShortTermMemory()
        short.add_user("hello")
        assert len(short) == 1
        assert bool(short) is True
        assert short.get_all()[0].role == "user"
        assert short.get_recent(1)[0].content == "hello"

    def test_reuses_injected_history(self):
        from core.history import ConversationHistory
        hist = ConversationHistory()
        short = ShortTermMemory(history=hist)
        short.add_user("x")
        assert len(hist) == 1


class TestHeuristics:
    def test_remember_that(self):
        out = extract_facts("please remember that I have a meeting on Fridays")
        assert any(c == "I have a meeting on Fridays" and cat == "routine" for c, cat in out)

    def test_remember_to_is_not_a_fact(self):
        out = extract_facts("remember to wake me at 7")
        assert out == []

    def test_i_prefer(self):
        out = extract_facts("I prefer dark mode")
        assert any(c == "dark mode" and cat == "preference" for c, cat in out)

    def test_i_like(self):
        out = extract_facts("I like coffee")
        assert any("coffee" in c and cat == "preference" for c, cat in out)

    def test_my_favorite(self):
        out = extract_facts("my favorite color is blue")
        assert any(c == "color is blue" and cat == "preference" for c, cat in out)

    def test_habit(self):
        out = extract_facts("I always drink coffee in the morning")
        assert any("coffee" in c and cat == "routine" for c, cat in out)

    def test_name(self):
        out = extract_facts("my name is Hossam")
        assert any(c == "name is Hossam" and cat == "fact" for c, cat in out)

    def test_dont_forget(self):
        out = extract_facts("don't forget that my sister lives in Cairo")
        assert any("sister lives in Cairo" in c for c, cat in out)

    def test_correction(self):
        out = extract_facts("it's not Rome, it's Milan")
        assert any(c == "it is Milan, not Rome" for c, cat in out)

    def test_request_not_stored(self):
        assert extract_facts("I would like to know the weather") == []
        assert extract_facts("what is the weather today") == []

    def test_empty(self):
        assert extract_facts("") == []
        assert extract_facts(None) == []


class TestMemoryManager:
    def test_short_term_wraps_history(self, manager):
        manager.short_term.add_user("hello")
        assert len(manager.short_term) == 1
        assert manager.short_term.get_all()[0].role == "user"

    def test_process_turn_stores_facts(self, manager):
        ids = manager.process_turn("remember that I like coffee")
        assert ids
        facts = manager.recall("coffee")
        assert facts
        assert facts[0].category == "preference"

    def test_process_turn_ignores_plain_turns(self, manager):
        assert manager.process_turn("what time is it") == []
        assert manager.store.count() == 0

    def test_context_for_prompt(self, manager):
        manager.remember("the user prefers tea", "preference")
        ctx = manager.context_for_prompt("tea", limit=5)
        assert "tea" in ctx
        assert "preference" in ctx
        assert ctx.startswith("[LONG-TERM MEMORY")

    def test_context_empty(self, manager):
        assert manager.context_for_prompt() == ""

    def test_bus_dispatch_after_drain(self, manager):
        received = []
        manager.observe(lambda kind, data: received.append(kind))
        manager.remember("x")
        assert received == []  # nothing until the queue is drained
        manager.drain()
        assert "memory:remembered" in received

    def test_bus_dispatch_turn_processed(self, manager):
        received = []
        manager.observe(lambda kind, data: received.append(kind))
        manager.process_turn("I prefer chai")
        manager.drain()
        assert "memory:turn_processed" in received


class TestDeduplication:
    def test_exact_repeat_confirms_instead_of_inserting(self, manager):
        fid1 = manager.remember("full_name: Hossam", "identity")
        fid2 = manager.remember("full_name: Hossam", "identity")
        assert fid1 == fid2
        assert manager.store.count() == 1
        facts = manager.recall("hossam")
        assert len(facts) == 1
        assert facts[0].last_confirmed_at is not None

    def test_near_duplicate_confirms_instead_of_inserting(self, manager):
        manager.remember("name is Hossam", "fact")
        fid = manager.remember("full_name: Hossam", "identity")
        assert manager.store.count() == 1
        assert manager.recall("hossam")[0].id == fid

    def test_distinct_facts_are_kept_separate(self, manager):
        manager.remember("prefers tea", "preference")
        manager.remember("prefers coffee", "preference")
        assert manager.store.count() == 2

    def test_numbered_facts_are_not_collapsed_by_substring(self, manager):
        # "thread fact 1" is a bare substring of "thread fact 11" but is a
        # different fact; token-boundary matching must keep both.
        for i in range(11):
            manager.remember(f"thread fact {i}", "fact")
        assert manager.store.count() == 11
        assert len(manager.recall("thread fact", limit=50)) == 11

    def test_contained_phrase_still_confirms(self, manager):
        # Whole-token containment still dedups: the phrase "name is Hossam"
        # appears verbatim inside the longer fact.
        manager.remember("the user's name is Hossam", "identity")
        fid = manager.remember("name is Hossam", "fact")
        assert manager.store.count() == 1
        assert manager.recall("hossam")[0].id == fid

    def test_process_turn_repeat_does_not_duplicate(self, manager):
        ids1 = manager.process_turn("remember that I like coffee")
        ids2 = manager.process_turn("remember that I like coffee")
        assert ids1 == ids2
        assert manager.store.count() == 1

    def test_save_memory_flow_no_duplicate_row(self, manager):
        # Mirrors the main.py save_memory handler: JSON write + SQLite mirror.
        category, key, value = "identity", "full_name", "Hossam"
        fid1 = manager.remember(f"{key}: {value}", category)
        fid2 = manager.remember(f"{key}: {value}", category)
        assert fid1 == fid2
        assert manager.store.count() == 1

    def test_save_memory_mirror_dedups_against_heuristic_fact(self, manager):
        # Heuristic stores "name is Hossam"; the tool then mirrors
        # "full_name: Hossam" -- same fact, one SQLite row.
        manager.process_turn("my name is Hossam")
        fid = manager.remember("full_name: Hossam", "identity")
        assert manager.store.count() == 1
        assert manager.recall("hossam")[0].id == fid


class TestCombinedPrompt:
    @pytest.fixture
    def legacy_block(self):
        from memory.memory_manager import format_memory_for_prompt
        return format_memory_for_prompt({
            "identity": {"full_name": {"value": "Hossam", "updated": "2026-07-29"}},
            "preferences": {},
        })

    def test_covered_facts_are_dropped(self, manager, legacy_block):
        assert "Hossam" in legacy_block
        manager.remember("full_name: Hossam", "identity")
        manager.remember("every morning, I exercise", "routine")
        facts = manager.recall(limit=5)
        extra = manager.extras_for_prompt(facts, legacy_block)
        assert "Hossam" not in extra
        assert "exercise" in extra

    def test_routine_kept_even_when_shared_words_exist(self, manager, legacy_block):
        manager.remember("every day, I go for a walk", "routine")
        facts = manager.recall(limit=5)
        extra = manager.extras_for_prompt(facts, legacy_block)
        assert "walk" in extra

    def test_combined_block_has_no_duplicate_fact(self, manager, legacy_block):
        manager.remember("full_name: Hossam", "identity")
        manager.remember("name is Hossam", "fact")
        facts = manager.recall("hossam", limit=5)
        extra = manager.extras_for_prompt(facts, legacy_block)
        combined = legacy_block + "\n" + extra
        assert combined.lower().count("hossam") == 1

    def test_empty_when_all_covered(self, manager, legacy_block):
        manager.remember("full_name: Hossam", "identity")
        facts = manager.recall(limit=5)
        assert manager.extras_for_prompt(facts, legacy_block) == ""


class TestLegacyJsonReadersUnaffected:
    @pytest.fixture
    def mem_path(self, tmp_path):
        from unittest.mock import patch
        p = tmp_path / "long_term.json"
        with patch("memory.memory_manager.MEMORY_PATH", p):
            yield p

    def test_legacy_write_and_read_shape_unchanged(self, mem_path):
        from memory.memory_manager import update_memory, load_memory, format_memory_for_prompt
        update_memory({"identity": {"full_name": {"value": "Hossam"}}})
        data = load_memory()
        assert data["identity"]["full_name"]["value"] == "Hossam"
        assert "Hossam" in format_memory_for_prompt(data)


class TestThreadSafety:
    def test_concurrent_writes_and_reads(self, tmp_path):
        manager = MemoryManager(db_path=tmp_path / "mem.db")
        errors = []

        def writer(i):
            try:
                manager.remember(f"thread fact {i}", "fact")
            except Exception as e:  # pragma: no cover - only on failure
                errors.append(e)

        threads = [threading.Thread(target=writer, args=(i,)) for i in range(20)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors
        facts = manager.recall("thread fact", limit=50)
        assert len(facts) == 20

    def test_store_reopened_across_instances(self, tmp_path):
        path = tmp_path / "mem.db"
        m1 = MemoryManager(db_path=path)
        m1.remember("persisted fact", "fact")
        m2 = MemoryManager(db_path=path)
        assert m2.recall("persisted fact")[0].content == "persisted fact"
