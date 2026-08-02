"""Provider implementations — each wraps a single LLM API via BaseProvider."""

from __future__ import annotations

import logging

from core.provider_base import BaseProvider
from core.provider_config import config as provider_config
from core.provider_router import AIRouter, get_router
from core.provider_registry import get_registered_providers

logger = logging.getLogger(__name__)


def create_provider(name: str) -> BaseProvider | None:
    """Factory: instantiate a provider by name with its saved config."""
    from core.providers.gemini_provider import GeminiProvider
    from core.providers.nvidia_provider import NvidiaProvider
    from core.providers.openrouter_provider import OpenRouterProvider
    from core.providers.openai_provider import OpenAIProvider
    from core.providers.anthropic_provider import AnthropicProvider

    registry: dict[str, type[BaseProvider]] = {
        "gemini": GeminiProvider,
        "nvidia": NvidiaProvider,
        "openrouter": OpenRouterProvider,
        "openai": OpenAIProvider,
        "anthropic": AnthropicProvider,
    }
    cls = registry.get(name)
    if not cls:
        return None
    cfg = provider_config.get_provider_config(name)
    return cls(cfg)


def get_all_providers() -> dict[str, BaseProvider]:
    """Return a dict of all registered providers, instantiated."""
    result: dict[str, BaseProvider] = {}
    for pname in get_registered_providers():
        p = create_provider(pname)
        if p:
            result[pname] = p
    return result


def init_router() -> AIRouter:
    """Load config, instantiate all providers, and register them on the router."""
    router = get_router()
    provider_config.load()
    for pname, provider in get_all_providers().items():
        router.register(pname, provider)
        logger.info("Provider registered: %s (enabled=%s, available=%s)",
                     pname, provider_config.provider_enabled(pname), provider.is_available)
    return router
