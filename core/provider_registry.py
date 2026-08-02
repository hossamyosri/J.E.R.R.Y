"""AI provider registry — one metadata entry per provider.

This is the single source of truth the UI and the runtime use to learn about
a provider:

* ``display_name``      — name shown on the settings card.
* ``env_key``           — environment variable that overrides the stored key.
* ``config_key``        — key name inside ``config/api_keys.json``.
* ``base_url``          — default API base URL.
* ``quota_mode``        — HOW quota/rate-limit info is obtained for this
                          provider specifically (honest per-provider answer):

    - ``"headers"``      → parsed from rate-limit response headers on a real
                           API call (see ``quota_headers``).
    - ``"status_only"``  → no quota-remaining mechanism exists; status is a
                           binary ok / quota_exceeded flag derived from real
                           responses.

* ``quota_headers``     — (header-based providers only) map of our field name
                          → header name returned by that API.
* ``test_call``         — the smallest real request used by "Test Connection".
* ``quota_note``        — explains the honest limitation for that provider.

Adding a new provider later = adding one entry here (plus a provider class in
``core/providers/``). No new UI code is required.
"""

from __future__ import annotations

from typing import Any

PROVIDER_REGISTRY: dict[str, dict[str, Any]] = {
    "gemini": {
        "display_name": "Gemini",
        "env_key": "GEMINI_API_KEY",
        "config_key": "gemini_api_key",
        "base_url": "https://generativelanguage.googleapis.com",
        "quota_mode": "status_only",
        "quota_note": (
            "Gemini's free tier exposes NO quota-remaining endpoint, so no "
            "numeric quota is fabricated here. Status is binary (ok / "
            "quota_exceeded) and is derived only from catching HTTP 429 "
            "RESOURCE_EXHAUSTED on real calls."
        ),
        "test_call": "1-token generate_content('OK')",
    },
    "openai": {
        "display_name": "OpenAI",
        "env_key": "OPENAI_API_KEY",
        "config_key": "openai_api_key",
        "base_url": "https://api.openai.com/v1",
        "quota_mode": "headers",
        "quota_headers": {
            "requests_remaining": "x-ratelimit-remaining-requests",
            "requests_limit": "x-ratelimit-limit-requests",
            "tokens_remaining": "x-ratelimit-remaining-tokens",
            "tokens_limit": "x-ratelimit-limit-tokens",
        },
        "test_call": "GET /models",
    },
    "anthropic": {
        "display_name": "Anthropic",
        "env_key": "ANTHROPIC_API_KEY",
        "config_key": "anthropic_api_key",
        "base_url": "https://api.anthropic.com/v1",
        "quota_mode": "headers",
        "quota_headers": {
            "requests_remaining": "anthropic-ratelimit-requests-remaining",
            "requests_limit": "anthropic-ratelimit-requests-limit",
            "tokens_remaining": "anthropic-ratelimit-tokens-remaining",
            "tokens_limit": "anthropic-ratelimit-tokens-limit",
        },
        "test_call": "POST /messages (max_tokens=1)",
    },
    "nvidia": {
        "display_name": "NVIDIA NIM",
        "env_key": "NVIDIA_API_KEY",
        "config_key": "nvidia_api_key",
        "base_url": "https://integrate.api.nvidia.com/v1",
        "quota_mode": "status_only",
        "quota_note": (
            "NVIDIA's NIM API exposes no standard quota header. It is treated "
            "as status-only (ok / error), the same as Gemini. "
            "TODO: if a real quota mechanism is found during implementation, "
            "fill it in here."
        ),
        "test_call": "GET /models",
    },
    "openrouter": {
        "display_name": "OpenRouter",
        "env_key": "OPENROUTER_API_KEY",
        "config_key": "openrouter_api_key",
        "base_url": "https://openrouter.ai/api/v1",
        "quota_mode": "headers",
        "quota_headers": {
            "requests_remaining": "x-ratelimit-remaining-requests",
            "requests_limit": "x-ratelimit-limit-requests",
            "tokens_remaining": "x-ratelimit-remaining-tokens",
            "tokens_limit": "x-ratelimit-limit-tokens",
        },
        "test_call": "GET /models",
    },
}


def get_registered_providers() -> list[str]:
    """Return provider names in registry order."""
    return list(PROVIDER_REGISTRY.keys())


def get_provider_meta(name: str) -> dict[str, Any]:
    """Return a copy of the registry entry for *name* ({} if unknown)."""
    return dict(PROVIDER_REGISTRY.get(name, {}))


def extract_quota_from_headers(name: str, headers: Any) -> dict[str, int | None]:
    """Extract known rate-limit/remaining values from a real API response.

    Only header-based providers yield any values here; status-only providers
    return {} by design. Header lookups are case-insensitive (``requests``
    returns a ``CaseInsensitiveDict``, but we lower-case defensively).
    """
    meta = PROVIDER_REGISTRY.get(name, {})
    if meta.get("quota_mode") != "headers" or not headers:
        return {}

    lower: dict[str, str] = {}
    for k, v in headers.items():
        lower[str(k).lower()] = v

    out: dict[str, int | None] = {}
    for field, header_name in meta.get("quota_headers", {}).items():
        raw = lower.get(header_name.lower())
        if raw is None:
            continue
        try:
            out[field] = int(str(raw).strip())
        except (TypeError, ValueError):
            out[field] = None
    return out
