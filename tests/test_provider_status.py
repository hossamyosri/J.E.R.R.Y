"""Tests for core.provider_registry and core.provider_status.

These must not touch the network or the real config/provider_status.json —
status-store tests use a temp file via the injectable ``file_path``.
"""

import time
from pathlib import Path

from core.provider_registry import (
    PROVIDER_REGISTRY, extract_quota_from_headers, get_provider_meta,
    get_registered_providers,
)
from core.provider_status import (
    STATUS_ERROR, STATUS_OK, STATUS_QUOTA_EXCEEDED, ProviderStatusStore,
)


class TestRegistry:
    def test_required_providers_present(self):
        names = set(get_registered_providers())
        assert {"gemini", "openai", "anthropic", "nvidia"} <= names

    def test_every_entry_has_required_fields(self):
        for name, meta in PROVIDER_REGISTRY.items():
            assert meta["display_name"]
            assert meta["env_key"] == f"{name.upper()}_API_KEY".replace("-", "_")
            assert meta["config_key"] == f"{name}_api_key"
            assert meta["base_url"]
            assert meta["test_call"]
            assert meta["quota_mode"] in ("headers", "status_only")

    def test_gemini_is_status_only_and_explicitly_notes_no_quota_endpoint(self):
        meta = get_provider_meta("gemini")
        assert meta["quota_mode"] == "status_only"
        assert "no quota-remaining endpoint" in meta["quota_note"].lower()

    def test_nvidia_is_status_only_with_todo(self):
        meta = get_provider_meta("nvidia")
        assert meta["quota_mode"] == "status_only"
        assert "TODO" in meta["quota_note"]

    def test_openai_anthropic_use_header_mode(self):
        for name in ("openai", "anthropic"):
            meta = get_provider_meta(name)
            assert meta["quota_mode"] == "headers"
            assert meta["quota_headers"]["requests_remaining"]
            assert meta["quota_headers"]["tokens_remaining"]

    def test_unknown_provider_meta_is_empty(self):
        assert get_provider_meta("nonexistent") == {}


class TestHeaderExtraction:
    def test_openai_headers_parsed(self):
        headers = {
            "x-ratelimit-remaining-requests": "99",
            "x-ratelimit-limit-requests": "500",
            "x-ratelimit-remaining-tokens": "25000",
            "x-ratelimit-limit-tokens": "60000",
        }
        out = extract_quota_from_headers("openai", headers)
        assert out["requests_remaining"] == 99
        assert out["requests_limit"] == 500
        assert out["tokens_remaining"] == 25000
        assert out["tokens_limit"] == 60000

    def test_anthropic_headers_parsed_case_insensitively(self):
        headers = {
            "Anthropic-Ratelimit-Requests-Remaining": "8",
            "anthropic-ratelimit-tokens-remaining": "12345",
        }
        out = extract_quota_from_headers("anthropic", headers)
        assert out["requests_remaining"] == 8
        assert out["tokens_remaining"] == 12345

    def test_status_only_provider_yields_nothing(self):
        headers = {"x-ratelimit-remaining-requests": "99"}
        assert extract_quota_from_headers("gemini", headers) == {}
        assert extract_quota_from_headers("nvidia", headers) == {}

    def test_bad_header_values_do_not_crash(self):
        headers = {"x-ratelimit-remaining-requests": "abc"}
        out = extract_quota_from_headers("openai", headers)
        assert out["requests_remaining"] is None

    def test_missing_headers_is_empty(self):
        assert extract_quota_from_headers("openai", None) == {}


class TestProviderStatusStore:
    def _store(self, tmp_path):
        return ProviderStatusStore(file_path=Path(tmp_path) / "status.json")

    def test_initial_is_unknown(self, tmp_path):
        s = self._store(tmp_path)
        assert s.get_status("gemini").get("status", "untested") == "untested"
        assert s.is_quota_exceeded("gemini") is False

    def test_429_marks_quota_exceeded(self, tmp_path):
        s = self._store(tmp_path)
        s.record_response("gemini", ok=False, status_code=429, error="RESOURCE_EXHAUSTED")
        assert s.is_quota_exceeded("gemini") is True
        assert s.get_status("gemini")["status"] == STATUS_QUOTA_EXCEEDED

    def test_header_response_populates_numbers(self, tmp_path):
        s = self._store(tmp_path)
        headers = {
            "x-ratelimit-remaining-requests": "99",
            "x-ratelimit-remaining-tokens": "25000",
        }
        s.record_response("openai", ok=True, status_code=200, headers=headers)
        st = s.get_status("openai")
        assert st["status"] == STATUS_OK
        assert st["requests_remaining"] == 99
        assert st["tokens_remaining"] == 25000

    def test_status_only_provider_never_gets_numbers(self, tmp_path):
        s = self._store(tmp_path)
        s.record_response("nvidia", ok=True, status_code=200, headers={"x-ratelimit-remaining-requests": "5"})
        st = s.get_status("nvidia")
        assert st["status"] == STATUS_OK
        assert "requests_remaining" not in st

    def test_mark_status_and_error(self, tmp_path):
        s = self._store(tmp_path)
        s.mark_status("gemini", STATUS_OK)
        assert s.get_status("gemini")["status"] == STATUS_OK
        s.mark_status("gemini", STATUS_ERROR, error="boom")
        st = s.get_status("gemini")
        assert st["status"] == STATUS_ERROR
        assert st["last_error"] == "boom"

    def test_persistence_round_trip(self, tmp_path):
        path = Path(tmp_path) / "status.json"
        s1 = ProviderStatusStore(file_path=path)
        s1.record_response("anthropic", ok=True, status_code=200, headers={
            "anthropic-ratelimit-requests-remaining": "7",
        })
        s2 = ProviderStatusStore(file_path=path)
        st = s2.get_status("anthropic")
        assert st["status"] == STATUS_OK
        assert st["requests_remaining"] == 7

    def test_last_checked_recorded(self, tmp_path):
        s = self._store(tmp_path)
        t0 = time.time() - 5
        s.mark_status("gemini", STATUS_OK, when=t0)
        st = s.get_status("gemini")
        assert abs(st["last_checked"] - t0) < 0.001
