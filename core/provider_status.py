"""Shared per-provider quota/status store — in-memory + persisted.

Honest by design: numeric quota fields exist ONLY for providers whose
``quota_mode`` is ``"headers"`` (openai / anthropic / openrouter). Status-only
providers (gemini / nvidia) expose only a binary ok / quota_exceeded flag,
derived from real API responses. No fabricated numbers and no fake unified
"check quota" endpoint.

Persistence: ``config/provider_status.json`` is rewritten on every change so
the settings UI reflects real, current data (including across restarts).
"""

from __future__ import annotations

import json
import logging
import sys
import threading
import time
from pathlib import Path
from typing import Any

from core.provider_registry import extract_quota_from_headers

logger = logging.getLogger(__name__)

STATUS_UNKNOWN = "untested"
STATUS_OK = "ok"
STATUS_QUOTA_EXCEEDED = "quota_exceeded"
STATUS_ERROR = "error"


def _get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


STATUS_FILE = _get_base_dir() / "config" / "provider_status.json"


class ProviderStatusStore:
    """Thread-safe store keyed by provider name."""

    def __init__(self, file_path: Path | None = None):
        self._lock = threading.Lock()
        self._data: dict[str, dict[str, Any]] = {}
        self._loaded = False
        self._file = file_path if file_path is not None else STATUS_FILE

    # ── persistence ────────────────────────────────────────────────────────

    def _load(self):
        if self._loaded:
            return
        if self._file.exists():
            try:
                self._data = json.loads(self._file.read_text(encoding="utf-8"))
            except Exception as e:
                logger.warning("Failed to load %s: %s", self._file, e)
                self._data = {}
        self._loaded = True

    def _persist(self):
        try:
            self._file.parent.mkdir(parents=True, exist_ok=True)
            self._file.write_text(
                json.dumps(self._data, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )
        except Exception as e:
            logger.warning("Could not persist provider status: %s", e)

    # ── writers ────────────────────────────────────────────────────────────

    def record_response(
        self,
        provider: str,
        *,
        ok: bool,
        status_code: int | None = None,
        headers: Any = None,
        error: str | None = None,
        when: float | None = None,
    ) -> str:
        """Record a real API response and return the resulting status.

        ``status_code == 429`` → quota_exceeded (matches how gemini's
        RESOURCE_EXHAUSTED surfaces, and how header-based providers report
        rate limits). Otherwise ok / error. Rate-limit headers, if present and
        understood for this provider, are stored as the numeric quota.
        """
        if status_code == 429:
            status = STATUS_QUOTA_EXCEEDED
        elif ok:
            status = STATUS_OK
        else:
            status = STATUS_ERROR

        quota = extract_quota_from_headers(provider, headers)
        with self._lock:
            self._load()
            entry = self._data.setdefault(provider, {})
            entry["provider"] = provider
            entry["status"] = status
            entry["last_checked"] = when if when is not None else time.time()
            if error:
                entry["last_error"] = str(error)[:300]
            if quota:
                entry["requests_remaining"] = quota.get("requests_remaining")
                entry["requests_limit"] = quota.get("requests_limit")
                entry["tokens_remaining"] = quota.get("tokens_remaining")
                entry["tokens_limit"] = quota.get("tokens_limit")
            self._persist()
        return status

    def mark_status(
        self,
        provider: str,
        status: str,
        error: str | None = None,
        when: float | None = None,
    ):
        """Set a binary/derived status directly (used where no headers exist,
        e.g. the Gemini SDK and web_search's direct Gemini calls)."""
        with self._lock:
            self._load()
            entry = self._data.setdefault(provider, {})
            entry["provider"] = provider
            entry["status"] = status
            entry["last_checked"] = when if when is not None else time.time()
            if error is not None:
                entry["last_error"] = str(error)[:300]
            self._persist()

    # ── readers ────────────────────────────────────────────────────────────

    def is_quota_exceeded(self, provider: str) -> bool:
        with self._lock:
            self._load()
            return self._data.get(provider, {}).get("status") == STATUS_QUOTA_EXCEEDED

    def get_status(self, provider: str) -> dict[str, Any]:
        with self._lock:
            self._load()
            return dict(self._data.get(provider, {}))

    def get_all(self) -> dict[str, dict[str, Any]]:
        with self._lock:
            self._load()
            return {k: dict(v) for k, v in self._data.items()}


status_store = ProviderStatusStore()
