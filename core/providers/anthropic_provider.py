"""Anthropic provider — Messages API, quota read from response headers."""

from __future__ import annotations

import logging
import time
from typing import Any

import requests

from core.provider_base import (
    AuthError, BaseProvider, ConnectionError_, ConnectionTestResult,
    GenerationResult, ModelInfo, ProviderCapabilities, QuotaError,
)
from core.provider_status import status_store

logger = logging.getLogger(__name__)


class AnthropicProvider(BaseProvider):
    name = "anthropic"
    display_name = "Anthropic"

    _API_VERSION = "2023-06-01"

    def __init__(self, config: dict | None = None):
        super().__init__(config)
        self._session = requests.Session()

    @property
    def is_available(self) -> bool:
        return bool(self._config.get("api_key"))

    def get_capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            vision=True, streaming=True, function_calling=True, reasoning=False,
        )

    def get_default_config(self) -> dict:
        return {
            "model": "claude-3-5-haiku-latest",
            "base_url": "https://api.anthropic.com/v1",
            "temperature": 0.7,
            "top_p": 0.95,
            "max_tokens": 4096,
            "timeout": 30,
            "retry_count": 2,
            "streaming": True,
            "vision": True,
            "reasoning": False,
        }

    def _headers(self, api_key: str) -> dict:
        return {
            "x-api-key": api_key,
            "anthropic-version": self._API_VERSION,
            "Content-Type": "application/json",
        }

    def generate(self, prompt: str, **kwargs) -> GenerationResult:
        t0 = time.time()
        model = kwargs.get("model") or self._config.get("model", "claude-3-5-haiku-latest")
        base_url = kwargs.get("base_url") or self._config.get("base_url", "https://api.anthropic.com/v1")
        api_key = self._config.get("api_key", "")
        timeout = kwargs.get("timeout") or self._config.get("timeout", 30)
        temperature = kwargs.get("temperature") or self._config.get("temperature", 0.7)
        max_tokens = kwargs.get("max_tokens") or self._config.get("max_tokens", 4096)

        payload = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "max_tokens": max_tokens,
            "temperature": temperature,
        }

        try:
            resp = self._session.post(
                f"{base_url.rstrip('/')}/messages",
                headers=self._headers(api_key),
                json=payload,
                timeout=timeout,
            )
            latency = time.time() - t0
            data = resp.json()
            status_store.record_response(
                "anthropic", ok=resp.ok, status_code=resp.status_code,
                headers=resp.headers,
                error=None if resp.ok else data.get("error", {}).get("message", f"HTTP {resp.status_code}"),
            )
            if resp.status_code == 401:
                raise AuthError(data.get("error", {}).get("message", "Unauthorized"))
            if resp.status_code == 429:
                raise QuotaError(data.get("error", {}).get("message", "Rate limited"))
            if not resp.ok:
                raise ConnectionError_(data.get("error", {}).get("message", f"HTTP {resp.status_code}"))

            text = "".join(
                block.get("text", "")
                for block in data.get("content", [])
                if block.get("type") == "text"
            )
            usage = data.get("usage", {})
            return GenerationResult(
                text=text, provider="anthropic", model=model,
                latency=latency,
                prompt_tokens=usage.get("input_tokens", 0),
                completion_tokens=usage.get("output_tokens", 0),
                total_tokens=usage.get("input_tokens", 0) + usage.get("output_tokens", 0),
            )
        except requests.Timeout:
            latency = time.time() - t0
            return GenerationResult(text="", provider="anthropic", model=model, latency=latency, success=False, error="Timeout")
        except requests.ConnectionError as e:
            latency = time.time() - t0
            status_store.record_response("anthropic", ok=False, error=str(e))
            return GenerationResult(text="", provider="anthropic", model=model, latency=latency, success=False, error=f"ConnectionError: {e}")
        except (AuthError, QuotaError) as e:
            latency = time.time() - t0
            return GenerationResult(text="", provider="anthropic", model=model, latency=latency, success=False, error=str(e))
        except Exception as e:
            latency = time.time() - t0
            logger.warning("Anthropic generate failed: %s", e)
            status_store.record_response("anthropic", ok=False, error=str(e))
            return GenerationResult(text="", provider="anthropic", model=model, latency=latency, success=False, error=str(e))

    def test_connection(self) -> ConnectionTestResult:
        """Smallest real call that validates the key: a 1-token /messages request."""
        t0 = time.time()
        model = self._config.get("model", "claude-3-5-haiku-latest")
        base_url = self._config.get("base_url", "https://api.anthropic.com/v1")
        api_key = self._config.get("api_key", "")
        try:
            resp = self._session.post(
                f"{base_url.rstrip('/')}/messages",
                headers=self._headers(api_key),
                json={
                    "model": model,
                    "messages": [{"role": "user", "content": "Reply with OK"}],
                    "max_tokens": 1,
                },
                timeout=15,
            )
            latency = time.time() - t0
            data = resp.json()
            status_store.record_response(
                "anthropic", ok=resp.ok, status_code=resp.status_code,
                headers=resp.headers,
                error=None if resp.ok else data.get("error", {}).get("message", f"HTTP {resp.status_code}"),
            )
            if resp.status_code == 401:
                return ConnectionTestResult(success=False, latency=latency, error="Invalid API key")
            if not resp.ok:
                return ConnectionTestResult(success=False, latency=latency, error=f"HTTP {resp.status_code}")
            return ConnectionTestResult(
                success=True, latency=latency,
                model=model,
            )
        except Exception as e:
            latency = time.time() - t0
            status_store.record_response("anthropic", ok=False, error=str(e))
            return ConnectionTestResult(success=False, latency=latency, error=str(e))

    def detect_models(self) -> list[ModelInfo]:
        return [
            ModelInfo(id="claude-3-5-haiku-latest", provider="anthropic", supports_streaming=True, supports_function_calling=True, supports_vision=True),
            ModelInfo(id="claude-3-5-sonnet-latest", provider="anthropic", supports_streaming=True, supports_function_calling=True, supports_vision=True),
        ]
