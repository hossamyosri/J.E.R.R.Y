"""Tests for actions.web_search — FetchStatus and utilities."""

from actions.web_search import FetchStatus


class TestFetchStatus:
    def test_defaults(self):
        s = FetchStatus()
        assert s.success is False
        assert s.timestamp == ""
        assert s.source == ""
        assert s.error == ""
        assert s.story_count == 0
        assert s.headlines == []
        assert s.raw_text == ""

    def test_update_sets_timestamp_and_fields(self):
        s = FetchStatus()
        s.update(success=True, source="gemini", story_count=3)
        assert s.success is True
        assert s.source == "gemini"
        assert s.story_count == 3
        assert s.timestamp != ""

    def test_update_ignores_unknown_keys(self):
        s = FetchStatus()
        s.update(success=True, nonexistent=123)
        assert s.success is True

    def test_to_dict_returns_copy(self):
        s = FetchStatus()
        s.update(success=True, source="ddg", headlines=["h1", "h2"])
        d = s.to_dict()
        assert d["success"] is True
        assert d["source"] == "ddg"
        assert "h1" in d["headlines"]

    def test_headlines_capped_at_five(self):
        s = FetchStatus()
        s.update(headlines=[f"h{i}" for i in range(10)])
        assert len(s.to_dict()["headlines"]) == 5

    def test_raw_text_capped_at_500(self):
        s = FetchStatus()
        s.update(raw_text="x" * 1000)
        assert len(s.to_dict()["raw_text"]) == 500

    def test_to_dict_returns_immutable_snapshot(self):
        s = FetchStatus()
        s.update(headlines=["a", "b"])
        d = s.to_dict()
        # mutating the dict should not affect the status
        d["headlines"].append("c")
        assert len(s.to_dict()["headlines"]) == 2

    def test_thread_safety(self):
        import threading
        s = FetchStatus()
        errors = []

        def writer():
            for i in range(100):
                s.update(story_count=i)

        def reader():
            for _ in range(50):
                try:
                    _ = s.to_dict()
                except Exception as e:
                    errors.append(e)

        threads = [threading.Thread(target=writer) for _ in range(4)]
        threads += [threading.Thread(target=reader) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        assert not errors, f"thread safety errors: {errors}"
