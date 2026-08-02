"""Central AI Router — all LLM calls go through this.

Routing logic:
  1. Look up the provider assigned to the current *task* (chat, coding, vision…).
  2. Try providers in *priority order* for that task.
  3. On error (quota, timeout, connection) automatically fall back to the next provider.
  4. Log every call and fallback to ProviderStatsRegistry.
"""

from __future__ import annotations

import time
import logging
from typing import Any

from core.provider_base import (
    BaseProvider, GenerationResult, ProviderError,
    QuotaError, AuthError, TimeoutError_, ConnectionError_,
)
from core.provider_config import config as provider_config
from core.provider_stats import stats as provider_stats
from core.provider_status import status_store

logger = logging.getLogger(__name__)

RETRYABLE_ERRORS = (
    QuotaError, TimeoutError_, ConnectionError_, ProviderError,
    ConnectionError, TimeoutError,
)


class AIRouter:
    """Single entry point for all AI generation requests."""

    def __init__(self):
        self._providers: dict[str, BaseProvider] = {}
        self._config = provider_config

    def register(self, name: str, provider: BaseProvider):
        self._providers[name] = provider

    def get_provider(self, name: str) -> BaseProvider | None:
        return self._providers.get(name)

    def get_enabled_providers(self) -> list[tuple[str, BaseProvider]]:
        result = []
        for pname in self._config.get_priority_order():
            p = self._providers.get(pname)
            if p and self._config.provider_enabled(pname):
                result.append((pname, p))
        return result

    def _get_retry_count(self, provider_name: str) -> int:
        cfg = self._config.get_provider_config(provider_name)
        return int(cfg.get("retry_count", 2))

    def generate(self, prompt: str, task: str = "chat", **kwargs) -> GenerationResult:
        """Try providers in priority order for the given *task* until one succeeds."""
        task_provider = self._config.get_task_routing().get(task, "")
        ordered: list[str] = []

        if task_provider and self._config.provider_enabled(task_provider):
            ordered.append(task_provider)

        for pname in self._config.get_priority_order():
            if pname not in ordered and self._config.provider_enabled(pname):
                ordered.append(pname)

        errors: list[str] = []
        for attempt, pname in enumerate(ordered):
            # Smart fallback: if this provider is known to be quota-exhausted
            # (from a real 429 / RESOURCE_EXHAUSTED on a previous call), don't
            # even attempt it — go straight to the next available provider.
            if status_store.is_quota_exceeded(pname):
                logger.info("%s known quota_exceeded — skipping to next provider", pname)
                errors.append(f"{pname}: skipped (known quota_exceeded)")
                continue

            provider = self._providers.get(pname)
            if not provider:
                continue
            # Re-read the live config so API keys/settings saved at runtime
            # (e.g. from the AI Providers settings UI) take effect immediately.
            if hasattr(provider, "_config"):
                provider._config = self._config.get_provider_config(pname)

            retries = self._get_retry_count(pname)
            for retry in range(retries + 1):
                try:
                    result = provider.generate(prompt, **kwargs)
                    provider.record_call(result)
                    provider_stats.record(pname, {
                        "success": result.success,
                        "latency": result.latency,
                        "prompt_tokens": result.prompt_tokens,
                        "completion_tokens": result.completion_tokens,
                        "total_tokens": result.total_tokens,
                        "model": result.model,
                        "task": task,
                        "error": result.error,
                        "retry_count": retry,
                        "fallback_triggered": attempt > 0,
                    })
                    if result.success:
                        return result
                    if result.error and any(rt in (result.error or "").lower() for rt in ("quota", "rate limit", "resource_exhausted")):
                        logger.warning("%s quota exhausted: %s", pname, result.error)
                        errors.append(f"{pname}: {result.error}")
                        break
                except Exception as e:
                    logger.warning("%s attempt %d failed: %s", pname, retry + 1, e)
                    errors.append(f"{pname}: {e}")
                    provider_stats.record(pname, {
                        "success": False, "latency": 0.0, "error": str(e),
                        "task": task, "retry_count": retry, "fallback_triggered": attempt > 0,
                    })
                    continue

        return GenerationResult(
            text="", provider="", model="",
            success=False,
            error="All providers failed: " + "; ".join(errors),
        )

    def generate_with_image(self, prompt: str, image_data: bytes, image_mime: str = "image/png", task: str = "vision", **kwargs) -> GenerationResult:
        task_provider = self._config.get_task_routing().get(task, "")
        ordered: list[str] = []

        if task_provider and self._config.provider_enabled(task_provider):
            ordered.append(task_provider)
        for pname in self._config.get_priority_order():
            if pname not in ordered and self._config.provider_enabled(pname):
                ordered.append(pname)

        for pname in ordered:
            if status_store.is_quota_exceeded(pname):
                logger.info("%s known quota_exceeded — skipping (vision)", pname)
                continue
            provider = self._providers.get(pname)
            if not provider:
                continue
            if hasattr(provider, "_config"):
                provider._config = self._config.get_provider_config(pname)
            try:
                caps = provider.get_capabilities()
                if not caps.vision:
                    continue
                result = provider.generate_with_image(prompt, image_data, image_mime, **kwargs)
                provider.record_call(result)
                provider_stats.record(pname, {
                    "success": result.success, "latency": result.latency,
                    "prompt_tokens": result.prompt_tokens,
                    "completion_tokens": result.completion_tokens,
                    "total_tokens": result.total_tokens,
                    "model": result.model, "task": task,
                    "error": result.error,
                })
                if result.success:
                    return result
            except Exception as e:
                logger.warning("%s vision failed: %s", pname, e)
                continue

        return GenerationResult(text="", provider="", model="", success=False, error="No vision-capable provider available")

    def get_stats(self) -> dict[str, Any]:
        return provider_stats.get_all_stats()

    def get_logs(self, provider: str | None = None, limit: int = 100) -> list[dict]:
        return provider_stats.get_logs(provider, limit)


_router = AIRouter()


def get_router() -> AIRouter:
    return _router
