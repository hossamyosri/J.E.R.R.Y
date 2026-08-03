"""Tests for actions.web_search — FetchStatus and utilities."""

import sys
import types

import pytest
import requests

import actions.web_search as ws
from actions.web_search import FetchStatus


@pytest.fixture
def isolated_status(monkeypatch, tmp_path):
    """Point web_search's status_store at a temp file so tests never persist."""
    from core.provider_status import ProviderStatusStore
    store = ProviderStatusStore(file_path=tmp_path / "provider_status.json")
    monkeypatch.setattr(ws, "status_store", store)
    return store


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


class TestNewsClassification:
    def test_429_maps_to_quota(self):
        exc = ws._classify_http_failure(429, "API limit reached")
        assert isinstance(exc, ws.NewsQuotaExhausted)
        assert exc.status == 429

    def test_5xx_maps_to_network(self):
        exc = ws._classify_http_failure(503, "<html>oops</html>")
        assert isinstance(exc, ws.NewsNetworkError)

    def test_quota_shaped_body_detected(self):
        exc = ws._classify_http_failure(200, '{"error": "quota exceeded"}')
        assert isinstance(exc, ws.NewsQuotaExhausted)

    def test_transport_exception_maps_to_network(self):
        exc = ws._classify_http_failure(None, "", exc=requests.Timeout("t"))
        assert isinstance(exc, ws.NewsNetworkError)

    def test_generic_http_error(self):
        exc = ws._classify_http_failure(400, "bad request")
        assert isinstance(exc, ws.NewsSourceError)
        assert exc.category == "unknown"

    def test_is_unretryable_classes(self):
        assert ws._is_unretryable(ws.NewsQuotaExhausted("q"))
        assert ws._is_unretryable(ws.NewsRateLimited("r"))
        assert ws._is_unretryable(ws.NewsEmpty("e"))
        assert not ws._is_unretryable(ws.NewsNetworkError("n"))
        assert not ws._is_unretryable(ValueError("x"))


class TestRetry:
    def test_retries_transient_and_succeeds(self, monkeypatch):
        monkeypatch.setattr(ws.time, "sleep", lambda s: None)
        calls = []

        def flaky():
            calls.append(1)
            if len(calls) < 3:
                raise ConnectionError("boom")
            return "ok"

        assert ws._retry(flaky, label="t") == "ok"
        assert len(calls) == 3

    def test_quota_fails_fast_no_retry(self, monkeypatch):
        def no_sleep(_s):
            raise AssertionError("must not sleep on quota")

        monkeypatch.setattr(ws.time, "sleep", no_sleep)
        calls = []

        def boom():
            calls.append(1)
            raise ws.NewsQuotaExhausted("quota")

        with pytest.raises(ws.NewsQuotaExhausted):
            ws._retry(boom, label="q", on_abort=ws._noop_abort)
        assert len(calls) == 1

    def test_gives_up_after_max_attempts(self, monkeypatch):
        monkeypatch.setattr(ws.time, "sleep", lambda s: None)
        calls = []

        def always():
            calls.append(1)
            raise ConnectionError("x")

        with pytest.raises(ConnectionError):
            ws._retry(always, max_attempts=3, label="g")
        assert len(calls) == 3


class TestNewsChainConfig:
    def test_default_chain(self, monkeypatch):
        monkeypatch.setattr(ws, "_read_config_yaml", lambda: {})
        assert ws._get_news_sources() == ws.DEFAULT_NEWS_SOURCES

    def test_list_from_yaml(self, monkeypatch):
        monkeypatch.setattr(
            ws, "_read_config_yaml",
            lambda: {"news_sources": ["rss", "gemini"]},
        )
        assert ws._get_news_sources() == ["rss", "gemini"]

    def test_string_from_yaml(self, monkeypatch):
        monkeypatch.setattr(
            ws, "_read_config_yaml",
            lambda: {"news_sources": "rss, gemini, newsapi"},
        )
        assert ws._get_news_sources() == ["rss", "gemini", "newsapi"]


class TestNewsAPI:
    def test_skipped_without_key(self, monkeypatch, isolated_status):
        monkeypatch.setattr(ws, "_get_newsapi_key", lambda: "")
        assert ws._newsapi_news("x") == []

    def test_429_raises_quota(self, monkeypatch, isolated_status):
        class R:
            status_code = 429
            text = '{"message":"quota exhausted"}'

            def json(self):
                raise AssertionError("no json parse on 429")

        monkeypatch.setattr(ws, "_get_newsapi_key", lambda: "k")
        monkeypatch.setattr(ws.requests, "get", lambda *a, **k: R())
        with pytest.raises(ws.NewsQuotaExhausted):
            ws._newsapi_news("x")

    def test_api_error_code_rateLimited_raises_quota(self, monkeypatch, isolated_status):
        class R:
            status_code = 200
            text = "{}"

            def json(self):
                return {"status": "error", "code": "rateLimited", "message": "exceeded"}

        monkeypatch.setattr(ws, "_get_newsapi_key", lambda: "k")
        monkeypatch.setattr(ws.requests, "get", lambda *a, **k: R())
        with pytest.raises(ws.NewsQuotaExhausted):
            ws._newsapi_news("x")

    def test_empty_articles_raises_empty(self, monkeypatch, isolated_status):
        class R:
            status_code = 200
            text = "{}"

            def json(self):
                return {"articles": []}

        monkeypatch.setattr(ws, "_get_newsapi_key", lambda: "k")
        monkeypatch.setattr(ws.requests, "get", lambda *a, **k: R())
        with pytest.raises(ws.NewsEmpty):
            ws._newsapi_news("x")

    def test_returns_items(self, monkeypatch, isolated_status):
        class R:
            status_code = 200
            text = "{}"

            def json(self):
                return {"articles": [
                    {"title": "A story", "description": "desc",
                     "url": "u", "source": {"name": "Src"}},
                ]}

        monkeypatch.setattr(ws, "_get_newsapi_key", lambda: "k")
        monkeypatch.setattr(ws.requests, "get", lambda *a, **k: R())
        items = ws._newsapi_news("x")
        assert items[0]["title"] == "A story"
        assert items[0]["source"] == "Src"


class TestRSSNews:
    def _install_fake_feedparser(self, monkeypatch, entries):
        feed = types.SimpleNamespace(entries=entries)

        fake = types.ModuleType("feedparser")
        fake.parse = lambda *a, **k: feed
        monkeypatch.setitem(sys.modules, "feedparser", fake)

    def _fake_get(self, monkeypatch):
        class R:
            status_code = 200
            text = ""
            content = b"<rss/>"

        monkeypatch.setattr(ws.requests, "get", lambda *a, **k: R())

    def test_delivers_matching_items(self, monkeypatch, isolated_status):
        class Entry:
            title = "Artificial intelligence advances"
            summary = "<p>Short summary</p>"
            link = "https://x/1"
            source = {"title": "BBC"}

        self._install_fake_feedparser(monkeypatch, [Entry()])
        self._fake_get(monkeypatch)
        monkeypatch.setattr(ws, "_get_rss_feeds", lambda: ["https://feeds.example/rss?q={query}"])
        items = ws._rss_news("artificial intelligence")
        assert len(items) == 1
        assert items[0]["title"] == "Artificial intelligence advances"
        assert items[0]["snippet"] == "Short summary"
        assert items[0]["source"] == "BBC"

    def test_no_match_raises_empty(self, monkeypatch, isolated_status):
        class Entry:
            title = "Sports roundup"
            summary = ""
            link = ""
            source = None

        self._install_fake_feedparser(monkeypatch, [Entry()])
        self._fake_get(monkeypatch)
        monkeypatch.setattr(ws, "_get_rss_feeds", lambda: ["https://feeds.example/rss"])
        with pytest.raises(ws.NewsEmpty):
            ws._rss_news("artificial intelligence")


class TestGeminiNewsItems:
    def _install_fake_genai(self, monkeypatch, parts):
        content = types.SimpleNamespace(parts=parts)
        response = types.SimpleNamespace(candidates=[types.SimpleNamespace(content=content)])

        class Client:
            def __init__(self, **kw):
                self.models = types.SimpleNamespace(
                    generate_content=lambda **kw: response,
                )

        fake = types.ModuleType("google.genai")
        fake.Client = Client
        monkeypatch.setitem(sys.modules, "google.genai", fake)
        # If the real google.genai was already imported (e.g. by another test),
        # `from google import genai` inside web_search resolves via the parent
        # package attribute and bypasses the sys.modules entry above. Patch the
        # parent attribute too so the fake always wins regardless of import order.
        google = sys.modules.get("google")
        if google is not None:
            monkeypatch.setattr(google, "genai", fake)

    def test_parses_numbered_lines(self, monkeypatch, isolated_status):
        self._install_fake_genai(
            monkeypatch,
            [types.SimpleNamespace(text="1. Headline One - BBC\n2. Headline Two - CNN")],
        )
        monkeypatch.setattr(ws, "_get_api_key", lambda: "k")
        items = ws._gemini_news_items("AI news")
        assert items[0]["title"] == "Headline One"
        assert items[0]["source"] == "BBC"
        assert items[1]["title"] == "Headline Two"

    def test_empty_response_raises(self, monkeypatch, isolated_status):
        self._install_fake_genai(
            monkeypatch, [types.SimpleNamespace(text="")],
        )
        monkeypatch.setattr(ws, "_get_api_key", lambda: "k")
        with pytest.raises(ws.NewsEmpty):
            ws._gemini_news_items("AI news")


class TestNewsChainFallthrough:
    def test_all_sources_fail_returns_clear_message(self, monkeypatch, isolated_status):
        def fake_source(source, gq, dq):
            raise ws.NewsQuotaExhausted("quota")

        monkeypatch.setattr(ws, "_news_source", fake_source)
        monkeypatch.setattr(ws, "_get_news_sources", lambda: ["gemini", "newsapi"])
        msg = ws._news("AI")
        assert msg == ws.ALL_SOURCES_UNAVAILABLE_MSG
        assert ws.news_status.success is False
        assert ws.news_status.error == ws.ALL_SOURCES_UNAVAILABLE_MSG

    def test_falls_through_quota_to_next_source(self, monkeypatch, isolated_status):
        def fake_source(source, gq, dq):
            if source == "gemini":
                raise ws.NewsQuotaExhausted("quota")
            return [{"title": "Headline", "snippet": "", "url": "", "source": "rss"}]

        monkeypatch.setattr(ws, "_news_source", fake_source)
        monkeypatch.setattr(ws, "_get_news_sources", lambda: ["gemini", "rss"])
        out = ws._news("AI")
        assert "Headline" in out
        assert ws.news_status.success is True
        assert ws.news_status.source == "rss"

    def test_network_error_falls_through_after_retries(self, monkeypatch, isolated_status):
        def fake_source(source, gq, dq):
            if source == "gemini":
                raise ws.NewsNetworkError("timeout")
            return [{"title": "H2", "snippet": "", "url": "", "source": "newsapi"}]

        monkeypatch.setattr(ws, "_news_source", fake_source)
        monkeypatch.setattr(ws, "_get_news_sources", lambda: ["gemini", "newsapi"])
        out = ws._news("AI")
        assert "H2" in out
