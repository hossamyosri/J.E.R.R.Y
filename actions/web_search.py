"""
Web search module — multi-backend with retry logic, fallback, and status tracking.

Backends (tried in order for each mode):
  1. Gemini grounded search (uses the Gemini API key). A 429 RESOURCE_EXHAUSTED
     response aborts retrying immediately and marks the quota in
     ``core.provider_status`` so later searches skip Gemini entirely.
  2. DuckDuckGo via the ``ddgs`` package (no key required). ``duckduckgo_search``
     is deprecated and is NOT used.
  3. Brave Search API (free tier, key required) — an independent non-scraper
     fallback used when both Gemini and ddgs fail. The key lives in
     ``config/api_keys.json`` as ``brave_api_key`` or the ``BRAVE_API_KEY`` env var.
     It is deliberately NOT added to ``core.provider_registry`` because that
     registry feeds the LLM completion router; search providers here share only
     the same key storage (``config/api_keys.json``) and the ``status_store``.

All ``print()`` replaced with structured ``logging``. Every zero-result or error
path logs the real HTTP status code and a short raw-body excerpt so failures are
diagnosable from the log alone. Every public search call updates ``news_status``
so the dashboard can display the real fetch state.
"""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import webbrowser
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote_plus

import requests

from core.log_setup import get_logger
from core.provider_status import (
    STATUS_ERROR, STATUS_OK, STATUS_QUOTA_EXCEEDED, status_store,
)

logger = get_logger(__name__)


# ── News-fetch status (consumed by dashboard) ─────────────────────────────

@dataclass
class FetchStatus:
    """Last news-fetch state — thread-safe, the dashboard polls this."""
    success: bool = False
    timestamp: str = ""         # ISO-8601 of last attempt
    source: str = ""            # "gemini" | "duckduckgo" | "brave" | ""
    error: str = ""             # human-readable error if failed
    story_count: int = 0
    headlines: list[str] = field(default_factory=list)
    raw_text: str = ""          # full response text for display

    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    def update(self, **kw: Any) -> None:
        with self._lock:
            for k, v in kw.items():
                if hasattr(self, k):
                    setattr(self, k, v)
            self.timestamp = datetime.now().isoformat(timespec="minutes")

    def to_dict(self) -> dict:
        with self._lock:
            return {
                "success": self.success,
                "timestamp": self.timestamp,
                "source": self.source,
                "error": self.error,
                "story_count": self.story_count,
                "headlines": self.headlines[-5:],
                "raw_text": self.raw_text[:500] if self.raw_text else "",
            }


news_status = FetchStatus()


# ── Paths ─────────────────────────────────────────────────────────────────

def _get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


BASE_DIR = _get_base_dir()
API_CONFIG_PATH = BASE_DIR / "config" / "api_keys.json"


# ── Retry helper ──────────────────────────────────────────────────────────

def _is_quota_exhausted(exc: BaseException) -> bool:
    """True when the exception signals a Gemini quota limit (HTTP 429 /
    RESOURCE_EXHAUSTED) — a permanent-until-reset condition that must NOT
    be retried. Transient failures (timeouts, 5xx) return False.

    Checks every surface a quota error can arrive through, because the
    google-genai SDK's ``ClientError`` exposes ``code``/``status`` attributes
    while other transports (httpx, older clients) only expose them via the
    message string:
      * ``exc.code == 429``
      * ``exc.status == "RESOURCE_EXHAUSTED"`` (google-genai APIError)
      * the stringified exception containing "RESOURCE_EXHAUSTED"
    """
    code = getattr(exc, "code", None) or getattr(exc, "status_code", None)
    if code == 429:
        return True
    status = getattr(exc, "status", None)
    if status:
        try:
            if "RESOURCE_EXHAUSTED" in str(status).upper():
                return True
        except Exception:
            pass
    text = f"{type(exc).__name__}: {exc}"
    return "RESOURCE_EXHAUSTED" in text.upper()


def _mark_gemini_ok():
    """A real Gemini call succeeded — record it in the shared status store."""
    status_store.mark_status("gemini", STATUS_OK)


def _mark_gemini_quota(exc: BaseException):
    """A real Gemini call returned 429 / RESOURCE_EXHAUSTED — record it so the
    settings UI and fallback routing reflect the exhausted quota."""
    status_store.mark_status("gemini", STATUS_QUOTA_EXCEEDED, error=str(exc))


def _gemini_available() -> bool:
    """False when Gemini is known to be quota-exhausted (skip straight to DDG)."""
    return not status_store.is_quota_exceeded("gemini")


def _retry(
    fn: callable,
    max_attempts: int = 3,
    base_delay: float = 1.0,
    backoff: float = 2.0,
    label: str = "request",
) -> Any:
    """Exponential-backoff retry wrapper.

    Retries only transient failures (timeouts, 5xx, generic errors). A Gemini
    quota-exhausted error (429 / RESOURCE_EXHAUSTED) aborts immediately so the
    caller can fall through to the next search provider instead of sleeping
    and burning three attempts on a condition that won't clear for minutes.
    """
    last_exc = None
    for attempt in range(1, max_attempts + 1):
        try:
            return fn()
        except Exception as exc:
            last_exc = exc
            if _is_quota_exhausted(exc):
                logger.warning("Gemini quota exhausted, skipping to fallback")
                _mark_gemini_quota(exc)
                raise
            if attempt < max_attempts:
                delay = base_delay * (backoff ** (attempt - 1))
                logger.warning(
                    "%s attempt %d/%d failed (%s) — retrying in %.1fs",
                    label, attempt, max_attempts, exc, delay,
                )
                time.sleep(delay)
    logger.error("%s failed after %d attempts", label, max_attempts)
    raise last_exc  # type: ignore[misc]


# ── Helpers ────────────────────────────────────────────────────────────────

def _open_browser(query: str) -> None:
    try:
        url = f"https://www.google.com/search?q={quote_plus(query)}"
        webbrowser.open(url)
    except Exception as e:
        logger.warning("Could not open browser: %s", e)


def _get_config_value(key: str, env_key: str) -> str:
    """Resolve a key: environment variable first, then config/api_keys.json."""
    env_val = os.environ.get(env_key, "").strip()
    if env_val:
        return env_val
    try:
        with open(API_CONFIG_PATH, "r", encoding="utf-8") as f:
            return str(json.load(f).get(key, "")).strip()
    except Exception:
        return ""


def _get_api_key() -> str:
    return _get_config_value("gemini_api_key", "GEMINI_API_KEY")


def _get_brave_api_key() -> str:
    return _get_config_value("brave_api_key", "BRAVE_API_KEY")


# ── Diagnostics ─────────────────────────────────────────────────────────────

def _log_provider_zero(provider: str, query: str, *,
                       status: int | None = None, body: str | None = None,
                       detail: str = "") -> None:
    """Log a zero-result provider outcome WITH the HTTP status and a short
    excerpt of the raw response body so the log alone explains the failure.
    ``detail`` is optional extra context (e.g. an exception message)."""
    excerpt = (body or "").strip().replace("\n", " ")[:200]
    extra = f" ({detail})" if detail else ""
    logger.warning(
        "%s returned 0 results for %r — http_status=%s body_excerpt=%r%s",
        provider, query, status, excerpt, extra,
    )


def _ddg_diag(query: str) -> tuple[int | None, str]:
    """Diagnostic raw GET used ONLY when ``ddgs`` yields zero results, so the
    real HTTP status and a body excerpt land in the log instead of a bare
    'No results found'. Requires no API key (plain DuckDuckGo HTML endpoint)."""
    try:
        resp = requests.get(
            "https://html.duckduckgo.com/html/",
            params={"q": query},
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
                    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
                ),
            },
            timeout=8,
        )
        return resp.status_code, resp.text
    except Exception as e:
        logger.warning("DDG diagnostic request failed: %s", e)
        return None, ""


# ── Backends ──────────────────────────────────────────────────────────────

def _gemini_search(query: str) -> str:
    from google import genai

    client = genai.Client(api_key=_get_api_key())
    response = client.models.generate_content(
        model="gemini-2.0-flash",
        contents=query,
        config={"tools": [{"google_search": {}}]},
    )

    text = ""
    for part in response.candidates[0].content.parts:
        if hasattr(part, "text") and part.text:
            text += part.text

    text = text.strip()
    if not text:
        raise ValueError("Gemini returned an empty response.")
    _mark_gemini_ok()
    return text


def _gemini_search_retry(query: str, label: str = "Gemini search") -> str:
    return _retry(
        lambda: _gemini_search(query),
        label=label,
    )


def _ddg_search(query: str, max_results: int = 6) -> list[dict]:
    from ddgs import DDGS

    results: list[dict] = []
    exc_detail = ""
    try:
        with DDGS() as ddgs:
            for r in ddgs.text(query, max_results=max_results):
                results.append({
                    "title": r.get("title", ""),
                    "snippet": r.get("body", ""),
                    "url": r.get("href", ""),
                })
    except Exception as e:
        exc_detail = f"{type(e).__name__}: {e}"
        logger.warning("DDG text() failed (%s) — returning empty", exc_detail)
    if not results:
        status, body = _ddg_diag(query)
        _log_provider_zero(
            "ddg_text", query, status=status, body=body, detail=exc_detail,
        )
    return results


def _ddg_news(query: str, max_results: int = 8) -> list[dict]:
    from ddgs import DDGS

    results: list[dict] = []
    exc_detail = ""
    try:
        with DDGS() as ddgs:
            for r in ddgs.news(query, max_results=max_results):
                results.append({
                    "title": r.get("title", ""),
                    "snippet": r.get("body", ""),
                    "url": r.get("url", ""),
                    "source": r.get("source", ""),
                })
    except Exception as e:
        exc_detail = f"{type(e).__name__}: {e}"
        logger.warning("DDG news() failed (%s) — falling back to text search", exc_detail)
        results = _ddg_search(query, max_results=max_results)
    if not results:
        status, body = _ddg_diag(query)
        _log_provider_zero(
            "ddg_news", query, status=status, body=body, detail=exc_detail,
        )
    return results


# ── Brave Search API (independent, non-scraper fallback) ───────────────────

BRAVE_SEARCH_URL = "https://api.search.brave.com/res/v1/web/search"


def _brave_search(query: str, max_results: int = 6) -> list[dict]:
    """Free-tier Brave Search API — an independent fallback that does NOT
    scrape anything. Requires a key in ``config/api_keys.json`` (``brave_api_key``)
    or the ``BRAVE_API_KEY`` env var; skipped cleanly when none is configured.

    Returns the same dict shape as ``_ddg_search`` (title / snippet / url) so
    the existing formatters can be reused. Every non-200 or zero-result path
    logs the HTTP status + a raw-body excerpt.
    """
    api_key = _get_brave_api_key()
    if not api_key:
        logger.info(
            "Brave search skipped — no brave_api_key configured "
            "(add to config/api_keys.json or set BRAVE_API_KEY env var)"
        )
        return []

    status: int | None = None
    body = ""
    try:
        resp = requests.get(
            BRAVE_SEARCH_URL,
            params={"q": query, "count": str(max_results), "country": "all"},
            headers={"X-Subscription-Token": api_key, "Accept": "application/json"},
            timeout=10,
        )
        status = resp.status_code
        body = resp.text
    except Exception as e:
        logger.warning("Brave search request failed (%s: %s)", type(e).__name__, e)
        status_store.mark_status("brave_search", STATUS_ERROR, error=str(e))
        _log_provider_zero("brave", query, status=status, body=body, detail=f"{type(e).__name__}: {e}")
        return []

    if status == 429:
        logger.warning("Brave search quota/rate limit hit (http_status=%s)", status)
        status_store.mark_status("brave_search", STATUS_QUOTA_EXCEEDED, error=body[:200])
        _log_provider_zero("brave", query, status=status, body=body)
        return []
    if status != 200:
        logger.warning("Brave search failed (http_status=%s) — body=%r", status, body[:200])
        status_store.mark_status("brave_search", STATUS_ERROR, error=body[:200])
        _log_provider_zero("brave", query, status=status, body=body)
        return []

    results: list[dict] = []
    try:
        data = resp.json()
        for r in data.get("web", {}).get("results", []) or []:
            results.append({
                "title": r.get("title", ""),
                "snippet": r.get("description", ""),
                "url": r.get("url", ""),
            })
    except Exception as e:
        logger.warning("Brave search JSON parse failed (%s) — body=%r", e, body[:200])
        status_store.mark_status("brave_search", STATUS_ERROR, error=str(e))
        return []

    if not results:
        _log_provider_zero("brave", query, status=status, body=body)
        status_store.mark_status("brave_search", STATUS_ERROR, error="0 results from API")
        return []

    status_store.mark_status("brave_search", STATUS_OK)
    return results


def _format_ddg(query: str, results: list[dict]) -> str:
    if not results:
        return f"No results found for: {query}"

    lines = [f"Search results for: {query}\n"]
    for i, r in enumerate(results, 1):
        if r.get("title"):
            lines.append(f"{i}. {r['title']}")
        if r.get("snippet"):
            lines.append(f"   {r['snippet']}")
        if r.get("url"):
            lines.append(f"   Source: {r['url']}")
        lines.append("")
    return "\n".join(lines).strip()


def _format_news(query: str, results: list[dict]) -> str:
    if not results:
        return f"No news found for: {query}"

    lines = [f"Latest news: {query}\n"]
    for i, r in enumerate(results, 1):
        title = r.get("title", "")
        if not title:
            continue
        src = f"  [{r['source']}]" if r.get("source") else ""
        lines.append(f"{i}. {title}{src}")
        if r.get("snippet"):
            lines.append(f"   {r['snippet'][:140]}")
        if r.get("url"):
            lines.append(f"   {r['url']}")
        lines.append("")
    return "\n".join(lines).strip()


# ── Briefing helper ────────────────────────────────────────────────────────────

def _gemini_headlines(n: int = 5) -> tuple[list[str], str]:
    """
    Fetches current headlines via Gemini grounded search.
    Optimised for speed: minimal prompt + strict token cap.
    Returns (headline_list, raw_text_for_display).
    """
    from google import genai

    client = genai.Client(api_key=_get_api_key())
    response = _retry(
        lambda: client.models.generate_content(
            model="gemini-2.0-flash",
            contents=f"Current world news: {n} headlines. Numbered list, titles only.",
            config={"tools": [{"google_search": {}}]},
        ),
        label="Gemini headlines",
    )

    raw = ""
    for part in response.candidates[0].content.parts:
        if hasattr(part, "text") and part.text:
            raw += part.text

    headlines = []
    for line in raw.strip().split("\n"):
        line = line.strip()
        if not line:
            continue
        if not re.match(r'^[\d]+[.\)\-]', line):
            continue
        clean = re.sub(r'^[\d]+[.\)\-]\s*', '', line)
        clean = re.sub(r'^\*+\s*', '', clean).strip()
        if clean and len(clean) > 10:
            headlines.append(clean)

    return headlines[:n], raw.strip()


# ── Modes ──────────────────────────────────────────────────────────────────────

def _fallback_results(query: str, max_results: int = 6) -> tuple[str, list[dict]]:
    """Try DDG (``ddgs``) then Brave Search API; return (provider, results).

    Logs the exact chain that produced (or failed to produce) results so the
    successful provider is visible in the log. The Gemini step is handled by
    the caller — this only runs once Gemini did not deliver.
    """
    results = _ddg_search(query, max_results=max_results)
    if results:
        logger.info(
            "Fallback chain: Gemini not used → DDG → %d result(s)", len(results),
        )
        return "duckduckgo", results
    results = _brave_search(query, max_results=max_results)
    if results:
        logger.info(
            "Fallback chain: Gemini not used → DDG(0) → Brave → %d result(s)",
            len(results),
        )
        return "brave", results
    logger.warning(
        "Fallback chain: Gemini not used → DDG(0) → Brave(0) — no results for %r",
        query,
    )
    return "none", results


def _search(query: str) -> str:
    """Default search — Gemini grounded, then DDG, then Brave.

    If Gemini is already known to be quota-exhausted (from a previous real
    429 / RESOURCE_EXHAUSTED), skip straight to DDG instead of retrying it.
    """
    if _gemini_available():
        try:
            return _gemini_search_retry(query)
        except Exception as e:
            logger.warning("Gemini failed (%s) — trying DDG...", e)
    else:
        logger.info("Gemini known quota_exceeded — skipping straight to DDG")
    _provider, results = _fallback_results(query)
    return _format_ddg(query, results)


def _news(query: str) -> str:
    """
    Runs Gemini grounded search AND a fallback leg (DDG news → Brave) in
    parallel. Returns whichever delivers a valid result first; cancels the
    other. Updates ``news_status`` so the dashboard can display the real state.
    """
    gemini_query = f"latest news today: {query}" if query else "top world news today"
    ddg_query = query if query else "world news today"

    result_box: list[str | None] = [None]
    lock = threading.Lock()
    done_evt = threading.Event()
    # If Gemini is already known quota-exhausted we don't start its thread, so a
    # single DDG failure is enough to settle the race (failures >= 2).
    failures: list[int] = [0 if _gemini_available() else 1]
    used_backend: list[str] = [""]

    def _store(r: str | None, backend: str) -> None:
        if r and len(r) > 60:
            with lock:
                if result_box[0] is None:
                    result_box[0] = r
                    used_backend[0] = backend
            done_evt.set()
        else:
            with lock:
                failures[0] += 1
                if failures[0] >= 2:
                    done_evt.set()

    def _try_gemini():
        try:
            r = _gemini_search_retry(gemini_query, label="Gemini news")
            _store(r, "gemini")
        except Exception as e:
            logger.warning("Gemini news failed (%s)", e)
            _store(None, "gemini")

    def _try_ddg():
        try:
            results = _ddg_news(ddg_query, max_results=8)
            backend = "duckduckgo"
            if not results:
                results = _brave_search(ddg_query, max_results=8)
                backend = "brave"
            if not results:
                _store(None, "duckduckgo")
                return
            r = _format_news(ddg_query, results)
            _store(r, backend)
        except Exception as e:
            logger.warning("News fallback failed (%s)", e)
            _store(None, "duckduckgo")

    if _gemini_available():
        threading.Thread(target=_try_gemini, daemon=True).start()
    else:
        logger.info("Gemini known quota_exceeded — news will use DDG then Brave")
    threading.Thread(target=_try_ddg, daemon=True).start()

    done_evt.wait(timeout=12.0)
    result = result_box[0] or f"No news found for: {query}"

    # Update global news status for the dashboard
    if result_box[0]:
        headlines = []
        raw = result_box[0]
        for line in raw.split("\n"):
            m = re.match(r'^\d+[\.\)\-]\s*(.+)$', line.strip())
            if m:
                headlines.append(m.group(1))
        news_status.update(
            success=True,
            source=used_backend[0],
            story_count=len(headlines),
            headlines=headlines,
            raw_text=raw,
            error="",
        )
    else:
        news_status.update(
            success=False,
            source="",
            error=result,
            story_count=0,
            headlines=[],
            raw_text="",
        )

    return result


def _research(query: str) -> str:
    research_query = (
        f"Comprehensive, detailed explanation of: {query}. "
        "Include background context, key facts, current state, and important nuances."
    )
    if _gemini_available():
        try:
            return _gemini_search_retry(research_query, label="Gemini research")
        except Exception as e:
            logger.warning("Research Gemini failed (%s) — DDG fallback...", e)
    else:
        logger.info("Gemini known quota_exceeded — skipping straight to DDG")
    _provider, results = _fallback_results(query, max_results=10)
    return _format_ddg(query, results)


def _price(query: str) -> str:
    price_query = f"current price of {query} — how much does it cost today"
    if _gemini_available():
        try:
            return _gemini_search_retry(price_query, label="Gemini price")
        except Exception as e:
            logger.warning("Price Gemini failed (%s) — DDG fallback...", e)
    else:
        logger.info("Gemini known quota_exceeded — skipping straight to DDG")
    _provider, results = _fallback_results(f"{query} price buy", max_results=6)
    return _format_ddg(query, results)


def _compare(items: list[str], aspect: str) -> str:
    query = (
        f"Compare {', '.join(items)} in terms of {aspect}. "
        "Give specific facts and data."
    )
    if _gemini_available():
        try:
            return _gemini_search_retry(query, label="Gemini compare")
        except Exception as e:
            logger.warning("Gemini compare failed: %s — falling back to DDG", e)
    else:
        logger.info("Gemini known quota_exceeded — skipping straight to DDG")

    all_results: dict[str, list] = {}
    for item in items:
        try:
            _provider, item_results = _fallback_results(f"{item} {aspect}", max_results=3)
            all_results[item] = item_results
        except Exception:
            all_results[item] = []

    lines = [f"Comparison — {aspect.upper()}", "─" * 40]
    for item in items:
        lines.append(f"\n▸ {item}")
        for r in all_results.get(item, [])[:2]:
            if r.get("snippet"):
                lines.append(f"  • {r['snippet']}")
            if r.get("url"):
                lines.append(f"    {r['url']}")
    return "\n".join(lines)


# ── Public entry point ─────────────────────────────────────────────────────────

def web_search(
    parameters: dict | None = None,
    response: Any = None,
    player: Any = None,
    session_memory: Any = None,
) -> str:
    params = parameters or {}
    query = params.get("query", "").strip()
    mode = params.get("mode", "search").lower().strip()
    items = params.get("items", [])
    aspect = params.get("aspect", "general").strip() or "general"

    if not query and not items:
        return "Please provide a search query."

    if items and mode not in ("compare",):
        mode = "compare"

    if player:
        player.write_log(f"[Search:{mode}] {query or ', '.join(items)}")

    logger.info("mode=%r  query=%r", mode, query)

    try:
        if mode == "compare" and items:
            _open_browser(f"compare {' vs '.join(items)} {aspect}")
            return _compare(items, aspect)
        if mode == "news":
            _open_browser(f"{query} latest news")
            return _news(query)
        if mode == "research":
            _open_browser(query)
            return _research(query)
        if mode == "price":
            _open_browser(f"{query} price")
            return _price(query)
        return _search(query)

    except Exception as e:
        logger.error("All backends failed: %s", e)
        news_status.update(success=False, error=str(e))
        return f"Search failed: {e}"
