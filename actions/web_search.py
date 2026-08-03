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

News mode chain (ordered by ``news_sources`` in config.yaml, default
``gemini → newsapi → duckduckgo → brave → rss``):
  * ``gemini``     — Google-grounded search (the "Google Custom Search" leg).
  * ``newsapi``    — NewsAPI.org ``/v2/everything`` (free tier, key required).
  * ``duckduckgo`` — ``ddgs`` news endpoint (no key).
  * ``brave``      — Brave Search API (key required).
  * ``rss``        — feedparser over 2-3 general RSS feeds (no key, last resort).

Failures are classified before falling through: quota/rate-limit (HTTP 429 or a
quota error body) is logged as such and fails fast (no retry, straight to the
next source); genuinely empty results log as empty; network/5xx errors are
retried with exponential backoff (3 attempts, base 1 s, doubling) and only then
fall through. If every source fails, the user gets an explicit
"News sources are unavailable right now" message instead of silent empty text.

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
    source: str = ""            # "gemini" | "newsapi" | "duckduckgo" | "brave" | "rss" | ""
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

# News chain defaults — mirrored here so web_search works even when config.yaml
# is absent; config.yaml ``news_sources`` / ``news_rss_feeds`` override these.
DEFAULT_NEWS_SOURCES = ["gemini", "newsapi", "duckduckgo", "brave", "rss"]
DEFAULT_NEWS_RSS_FEEDS = [
    "https://news.google.com/rss/search?q={query}&hl=en-US&gl=US&ceid=US:en",
    "https://feeds.bbci.co.uk/news/world/rss.xml",
    "https://feeds.npr.org/1004/rss.xml",
]


# ── News failure classification ────────────────────────────────────────────
#
# The news chain must never collapse a real failure into a silent "no results".
# Every source failure is classified before it falls through to the next source:
#   * ``NewsQuotaExhausted`` / ``NewsRateLimited`` — HTTP 429 or a quota error
#     body. Fails FAST (no retry) and falls through immediately; the quota is
#     remembered so later calls skip that source.
#   * ``NewsEmpty`` — a genuine 200 with zero items. Not transient; no retry.
#   * ``NewsNetworkError`` — transport timeouts / connection errors / 5xx.
#     Transient; retried with exponential backoff before falling through.
# Each category is logged with a distinct, greppable message.

class NewsSourceError(Exception):
    """Base class for classified news-source failures."""
    category = "unknown"

    def __init__(self, message: str, status: int | None = None, body: str = ""):
        super().__init__(message)
        self.status = status
        self.body = body
        self.excerpt = (body or "").strip().replace("\n", " ")[:200]


class NewsQuotaExhausted(NewsSourceError):
    category = "quota"


class NewsRateLimited(NewsSourceError):
    category = "rate_limit"


class NewsNetworkError(NewsSourceError):
    category = "network"


class NewsEmpty(NewsSourceError):
    category = "empty"


_QUOTA_INDICATORS = (
    "quota", "resource_exhausted", "rate limit", "rate_limit",
    "daily limit", "requests exceeded", "limit exceeded", "too many requests",
)


def _looks_like_quota(body: str) -> bool:
    """Heuristic: does the response body mention quota / rate-limit exhaustion?"""
    lowered = (body or "").lower()
    return any(tok in lowered for tok in _QUOTA_INDICATORS)


def _classify_http_failure(
    status: int | None, body: str = "", exc: BaseException | None = None,
) -> NewsSourceError:
    """Turn an HTTP outcome into the right ``NewsSourceError`` category.

    Precedence: transport exception → 429 → 5xx → quota-shaped body → generic.
    """
    if exc is not None and isinstance(exc, requests.exceptions.RequestException):
        return NewsNetworkError(
            f"{type(exc).__name__}: {exc}", status=status, body=body,
        )
    if status == 429:
        return NewsQuotaExhausted(
            f"HTTP 429 (quota / rate limit)", status=status, body=body,
        )
    if status is not None and status >= 500:
        return NewsNetworkError(
            f"HTTP {status} (server-side, transient)", status=status, body=body,
        )
    if _looks_like_quota(body):
        return NewsQuotaExhausted(
            "quota-shaped error body", status=status, body=body,
        )
    return NewsSourceError(
        f"HTTP {status}", status=status, body=body,
    )


def _is_unretryable(exc: BaseException) -> bool:
    """True for failures that must NOT be retried (fail fast → fall through).

    Covers Gemini's RESOURCE_EXHAUSTED surface plus the classified news errors
    that are permanent until external state changes (quota, rate limit) or are
    not transient (a genuine empty result).
    """
    if isinstance(exc, (NewsQuotaExhausted, NewsRateLimited, NewsEmpty)):
        return True
    return _is_quota_exhausted(exc)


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
    on_abort: callable | None = None,
) -> Any:
    """Exponential-backoff retry wrapper.

    Retries only transient failures (timeouts, 5xx, generic errors). A quota /
    rate-limit / empty failure (see ``_is_unretryable``) aborts immediately so
    the caller can fall through to the next news source instead of sleeping and
    burning attempts on a condition that won't clear for minutes. ``on_abort``,
    when given, is invoked with the aborting exception (used to log the failure
    category distinctly and/or mark the source's quota); the default preserves
    the legacy Gemini quota-marking behaviour.
    """
    last_exc = None
    for attempt in range(1, max_attempts + 1):
        try:
            return fn()
        except Exception as exc:
            last_exc = exc
            if _is_unretryable(exc):
                if on_abort is not None:
                    on_abort(exc)
                else:
                    logger.warning(
                        "Non-transient failure (%s) — skipping to fallback", exc,
                    )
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


def _get_newsapi_key() -> str:
    """Resolve the NewsAPI key: env var, then config.yaml, then api_keys.json."""
    env_val = os.environ.get("NEWSAPI_KEY", "").strip()
    if env_val:
        return env_val
    yaml_val = str(_read_config_yaml().get("newsapi_api_key", "")).strip()
    if yaml_val:
        return yaml_val
    return _get_config_value("newsapi_api_key", "")


def _read_config_yaml() -> dict:
    """Best-effort read of config.yaml (never raises; {} on any failure)."""
    try:
        import yaml
        data = yaml.safe_load((BASE_DIR / "config" / "config.yaml").read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def _get_news_sources() -> list[str]:
    """Ordered news chain from config.yaml ``news_sources``, else the default.

    Accepts either a YAML list or a whitespace/comma-separated string.
    Unknown source names are left in place so a typo is visible in the log.
    """
    raw = _read_config_yaml().get("news_sources") or DEFAULT_NEWS_SOURCES
    if isinstance(raw, str):
        raw = [s for s in re.split(r"[,\s]+", raw) if s]
    sources = [str(s).strip().lower() for s in raw if str(s).strip()]
    return sources or list(DEFAULT_NEWS_SOURCES)


def _get_rss_feeds() -> list[str]:
    """RSS fallback feed URLs from config.yaml ``news_rss_feeds``, else defaults."""
    raw = _read_config_yaml().get("news_rss_feeds") or DEFAULT_NEWS_RSS_FEEDS
    if isinstance(raw, str):
        raw = [s for s in re.split(r"\s+", raw) if s]
    feeds = [str(f).strip() for f in raw if str(f).strip()]
    return feeds or list(DEFAULT_NEWS_RSS_FEEDS)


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


# ── News fallback sources (NewsAPI → RSS) ──────────────────────────────────

NEWSAPI_URL = "https://newsapi.org/v2/everything"

_RSS_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"
)


def _noop_abort(exc: BaseException) -> None:
    logger.warning("RSS feed failed fast (%s)", exc)


def _on_gemini_news_abort(exc: BaseException) -> None:
    if isinstance(exc, NewsEmpty):
        logger.info(
            "Gemini news: genuine empty result — falling through to next source",
        )
    elif isinstance(exc, (NewsQuotaExhausted, NewsRateLimited)) or _is_quota_exhausted(exc):
        logger.error(
            "Gemini news: quota / rate-limit hit (HTTP 429 or quota error body) — "
            "failing fast, no retry, falling through to next source",
        )
        _mark_gemini_quota(exc)
    else:
        logger.warning("Gemini news failed with non-transient error (%s)", exc)


def _on_newsapi_abort(exc: BaseException) -> None:
    if isinstance(exc, NewsQuotaExhausted):
        logger.error(
            "NewsAPI: quota exhausted (HTTP 429 or quota error body) — failing "
            "fast, falling through to next source",
        )
        status_store.mark_status("newsapi", STATUS_QUOTA_EXCEEDED, error=str(exc))
    elif isinstance(exc, NewsRateLimited):
        logger.error(
            "NewsAPI: rate-limited (%s) — failing fast, falling through", exc,
        )
        status_store.mark_status("newsapi", STATUS_QUOTA_EXCEEDED, error=str(exc))
    elif isinstance(exc, NewsEmpty):
        logger.info("NewsAPI: genuine empty result — falling through to next source")
    else:
        logger.warning("NewsAPI failed with non-transient error (%s)", exc)


def _gemini_news_items(query: str, n: int = 8) -> list[dict]:
    """Google-grounded news via Gemini (the "Google Custom Search" leg).

    Asks for a numbered ``Headline - Source`` list and parses it into item
    dicts shaped like the other backends. Raises ``NewsEmpty`` when Gemini
    delivers nothing parseable (genuine empty), and the genai SDK's own
    quota exception (HTTP 429 / RESOURCE_EXHAUSTED) otherwise.
    """
    from google import genai

    client = genai.Client(api_key=_get_api_key())
    response = client.models.generate_content(
        model="gemini-2.0-flash",
        contents=(
            f"{query}\n"
            f"Return the top {n} current news stories as a numbered list, one "
            "per line, formatted as: <Headline> - <Source Name>. "
            "No commentary, no markdown beyond the number."
        ),
        config={"tools": [{"google_search": {}}]},
    )

    text = ""
    for part in response.candidates[0].content.parts:
        if hasattr(part, "text") and part.text:
            text += part.text
    text = text.strip()
    if not text:
        raise NewsEmpty("Gemini returned an empty response.")

    items: list[dict] = []
    for line in text.splitlines():
        line = re.sub(r'^\s*[\d]+[\.\)\-]\s*', '', line.strip())
        if not line or len(line) < 10:
            continue
        parts = re.split(r'\s+[-–—]\s+', line, maxsplit=1)
        title = parts[0].strip()
        src = parts[1].strip() if len(parts) > 1 else "Google Search"
        items.append({"title": title, "snippet": "", "url": "", "source": src})
        if len(items) >= n:
            break

    if not items:
        raise NewsEmpty("Gemini returned text but no parseable headlines.")

    _mark_gemini_ok()
    return items


def _gemini_news(query: str) -> list[dict]:
    """Gemini news leg with backoff retry for transient failures only."""
    return _retry(
        lambda: _gemini_news_items(query),
        label="Gemini news",
        on_abort=_on_gemini_news_abort,
    )


def _newsapi_news(query: str, max_results: int = 8) -> list[dict]:
    """NewsAPI.org ``/v2/everything`` fallback (free tier, API key required).

    Returns [] (silently skipped) when no key is configured. Raises the
    classified error otherwise: quota/rate-limit (429 / quota body) fails fast;
    network / 5xx is retried by the caller; genuine empty raises ``NewsEmpty``.
    """
    api_key = _get_newsapi_key()
    if not api_key:
        logger.info(
            "NewsAPI skipped — no newsapi_api_key configured "
            "(set NEWSAPI_KEY env var, config/newsapi_api_key, or api_keys.json)",
        )
        return []

    status: int | None = None
    body = ""
    try:
        resp = requests.get(
            NEWSAPI_URL,
            params={
                "q": query, "language": "en", "pageSize": str(max_results),
                "sortBy": "publishedAt", "apiKey": api_key,
            },
            timeout=10,
        )
        status = resp.status_code
        body = resp.text
    except requests.exceptions.RequestException as e:
        status_store.mark_status("newsapi", STATUS_ERROR, error=str(e))
        raise _classify_http_failure(status, body, exc=e) from e

    if status == 429 or _looks_like_quota(body):
        status_store.mark_status("newsapi", STATUS_QUOTA_EXCEEDED, error=body[:200])
        raise NewsQuotaExhausted(
            f"NewsAPI {status} quota/rate limit", status=status, body=body,
        )
    if status != 200:
        raise _classify_http_failure(status, body)

    try:
        data = resp.json()
    except Exception as e:
        raise NewsSourceError(
            f"NewsAPI JSON parse failed ({e})", status=status, body=body,
        ) from e

    if data.get("status") == "error":
        code = data.get("code", "") or ""
        message = str(data.get("message", ""))
        if code in ("rateLimited", "maximumResultsReached") or "quota" in message.lower():
            status_store.mark_status("newsapi", STATUS_QUOTA_EXCEEDED, error=body[:200])
            raise NewsQuotaExhausted(
                f"NewsAPI error code={code}", status=status, body=body,
            )
        raise NewsSourceError(
            f"NewsAPI error code={code}", status=status, body=body,
        )

    articles = data.get("articles") or []
    if not articles:
        raise NewsEmpty("NewsAPI returned 0 articles", status=status, body=body)

    items: list[dict] = []
    for a in articles[:max_results]:
        title = (a.get("title") or "").strip()
        if not title or title.lower().startswith("[removed]"):
            continue
        items.append({
            "title": title,
            "snippet": (a.get("description") or "")[:200],
            "url": a.get("url") or "",
            "source": ((a.get("source") or {}).get("name") or "NewsAPI"),
        })
    if not items:
        raise NewsEmpty("NewsAPI returned 0 valid articles", status=status, body=body)

    status_store.mark_status("newsapi", STATUS_OK)
    return items


def _newsapi_news_retry(query: str) -> list[dict]:
    """NewsAPI leg with backoff retry for transient failures only."""
    return _retry(
        lambda: _newsapi_news(query),
        label="NewsAPI news",
        on_abort=_on_newsapi_abort,
    )


def _rss_feed_name(url: str) -> str:
    try:
        from urllib.parse import urlparse
        host = urlparse(url).netloc
        return host.split(".")[-2] if host else "RSS"
    except Exception:
        return "RSS"


def _rss_news(query: str, max_results: int = 8) -> list[dict]:
    """No-API-key last resort: pull 2-3 reliable general RSS feeds.

    Returns [] (skipped) when no feeds are configured or feedparser is missing.
    Per-feed network failures are retried with backoff, then that feed is
    skipped; a genuine "nothing matches" raises ``NewsEmpty``. Query filtering:
    the Google News search feed applies the query server-side, while general
    feeds are filtered client-side by token overlap in the headline.
    """
    feeds = _get_rss_feeds()
    if not feeds:
        logger.info("RSS news skipped — no feeds configured")
        return []
    try:
        import feedparser
    except ImportError:
        logger.warning(
            "RSS news unavailable — feedparser is not installed "
            "(pip install feedparser)",
        )
        return []

    query_tokens = {
        t.lower() for t in re.findall(r"[a-zA-Z0-9']+", query or "")
        if len(t) > 2
    }
    items: list[dict] = []
    failures: list[str] = []

    for feed_url in feeds:
        url = feed_url.replace("{query}", quote_plus(query or ""))
        try:
            resp = _retry(
                lambda: requests.get(
                    url, headers={"User-Agent": _RSS_USER_AGENT}, timeout=10,
                ),
                label=f"RSS {url}",
                on_abort=_noop_abort,
            )
        except Exception as e:
            failures.append(f"{url}: {type(e).__name__}")
            continue
        if resp.status_code != 200:
            failures.append(f"{url}: HTTP {resp.status_code}")
            _log_provider_zero("rss", url, status=resp.status_code, body=resp.text)
            continue

        try:
            parsed = feedparser.parse(resp.content)
        except Exception as e:
            failures.append(f"{url}: parse {type(e).__name__}")
            continue

        for entry in parsed.entries:
            title = (getattr(entry, "title", "") or "").strip()
            if not title:
                continue
            title_l = title.lower()
            if query_tokens and not (
                query_tokens & set(re.findall(r"[a-zA-Z0-9']+", title_l))
            ):
                continue
            summary = getattr(entry, "summary", "") or getattr(entry, "description", "") or ""
            summary = re.sub(r"<[^>]+>", "", summary).strip()[:200]
            src = getattr(entry, "source", None)
            items.append({
                "title": title,
                "snippet": summary,
                "url": getattr(entry, "link", "") or "",
                "source": (src or {}).get("title") or _rss_feed_name(url),
            })
            if len(items) >= max_results:
                break
        if len(items) >= max_results:
            break

    if not items:
        detail = "; ".join(failures) if failures else "no feed matched the query"
        raise NewsEmpty(f"RSS returned no matching stories ({detail})")

    logger.info("RSS fallback delivered %d item(s)", len(items))
    return items[:max_results]


def _news_source(source: str, gemini_query: str, ddg_query: str) -> list[dict]:
    """Run one named source from the news chain.

    Returns item dicts on success; returns [] only when the source is NOT
    configured (e.g. missing API key — skip silently); raises a
    ``NewsSourceError`` subclass when the source genuinely failed so the chain
    records the category and falls through.
    """
    source = (source or "").strip().lower()
    if source == "gemini":
        if not _gemini_available():
            logger.info(
                "Gemini known quota_exceeded — news falls through immediately",
            )
            raise NewsQuotaExhausted("Gemini already known quota-exhausted")
        return _gemini_news(gemini_query)
    if source == "newsapi":
        return _newsapi_news_retry(ddg_query)
    if source == "duckduckgo":
        items = _ddg_news(ddg_query, max_results=8)
        if not items:
            raise NewsEmpty("DuckDuckGo news returned 0 results")
        return items
    if source == "brave":
        if not _get_brave_api_key():
            logger.info("Brave news skipped in chain — no brave_api_key configured")
            return []
        items = _brave_search(ddg_query, max_results=8)
        if not items:
            st = status_store.get_status("brave_search").get("status")
            if st == STATUS_QUOTA_EXCEEDED:
                raise NewsQuotaExhausted("Brave search quota/rate limit hit")
            raise NewsEmpty("Brave news returned 0 results")
        return items
    if source == "rss":
        return _rss_news(ddg_query)
    logger.warning("Unknown news source in chain: %r — skipping", source)
    return []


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


ALL_SOURCES_UNAVAILABLE_MSG = (
    "News sources are unavailable right now. Please try again later."
)


def _news(query: str) -> str:
    """Fetch news via the configurable fallback chain.

    Chain order comes from ``news_sources`` in config.yaml (default
    ``gemini → newsapi → duckduckgo → brave → rss``). Each source is tried in
    order; transient failures are retried with exponential backoff (3 attempts,
    1 s base, doubling), quota / rate-limit failures fail fast and fall through
    immediately, and genuine empty results fall through too. Every failure
    category is logged distinctly. When all sources fail, the user gets an
    explicit "News sources are unavailable right now" message instead of a
    silent "no results". Updates ``news_status`` for the dashboard.
    """
    query = (query or "").strip()
    gemini_query = f"latest news today: {query}" if query else "top world news today"
    ddg_query = query if query else "world news today"

    chain = _get_news_sources()
    logger.info("News chain (config order): %s", chain)

    failures: list[str] = []
    for source in chain:
        try:
            items = _news_source(source, gemini_query, ddg_query)
        except NewsSourceError as exc:
            failures.append(f"{source}: {exc.category}")
            logger.info(
                "News chain: %s fell through (category=%s status=%s body=%r)",
                source, exc.category, exc.status, exc.excerpt,
            )
            continue
        except Exception as exc:
            if _is_quota_exhausted(exc):
                failures.append(f"{source}: quota")
            else:
                failures.append(f"{source}: transient ({type(exc).__name__})")
            logger.error("News chain: %s failed after retries (%s)", source, exc)
            continue

        if not items:
            # Source not configured (e.g. missing API key) — skipped silently.
            failures.append(f"{source}: not_configured")
            continue

        r = _format_news(ddg_query, items)
        headlines = [it.get("title", "") for it in items if it.get("title")]
        news_status.update(
            success=True,
            source=source,
            story_count=len(headlines),
            headlines=headlines,
            raw_text=r,
            error="",
        )
        logger.info("News delivered via %s (%d headline(s))", source, len(headlines))
        return r

    logger.error(
        "ALL news sources failed: %s",
        "; ".join(failures) or "no sources configured",
    )
    news_status.update(
        success=False,
        source="",
        error=ALL_SOURCES_UNAVAILABLE_MSG,
        story_count=0,
        headlines=[],
        raw_text="",
    )
    return ALL_SOURCES_UNAVAILABLE_MSG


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
