"""OpenAI provider — OpenAI-compatible HTTP API, quota read from response headers."""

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


class OpenAIProvider(BaseProvider):
    name = "openai"
    display_name = "OpenAI"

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
            "model": "gpt-4o-mini",
            "base_url": "https://api.openai.com/v1",
            "temperature": 0.7,
            "top_p": 0.95,
            "max_tokens": 4096,
            "timeout": 30,
            "retry_count": 2,
            "streaming": True,
            "vision": True,
            "reasoning": False,
        }

    def generate(self, prompt: str, **kwargs) -> GenerationResult:
        t0 = time.time()
        model = kwargs.get("model") or self._config.get("model", "gpt-4o-mini")
        base_url = kwargs.get("base_url") or self._config.get("base_url", "https://api.openai.com/v1")
        api_key = self._config.get("api_key", "")
        timeout = kwargs.get("timeout") or self._config.get("timeout", 30)
        temperature = kwargs.get("temperature") or self._config.get("temperature", 0.7)
        top_p = kwargs.get("top_p") or self._config.get("top_p", 0.95)
        max_tokens = kwargs.get("max_tokens") or self._config.get("max_tokens", 4096)

        headers = {
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": model,
            "messages": [{"role": "user", "content": prompt}],
            "temperature": temperature,
            "top_p": top_p,
            "max_tokens": max_tokens,
            "stream": False,
        }

        try:
            resp = self._session.post(
                f"{base_url.rstrip('/')}/chat/completions",
                headers=headers,
                json=payload,
                timeout=timeout,
            )
            latency = time.time() - t0
            data = resp.json()
            status_store.record_response(
                "openai", ok=resp.ok, status_code=resp.status_code,
                headers=resp.headers,
                error=None if resp.ok else data.get("error", {}).get("message", f"HTTP {resp.status_code}"),
            )
            if resp.status_code == 401:
                raise AuthError(data.get("error", {}).get("message", "Unauthorized"))
            if resp.status_code == 429:
                raise QuotaError(data.get("error", {}).get("message", "Rate limited"))
            if not resp.ok:
                raise ConnectionError_(data.get("error", {}).get("message", f"HTTP {resp.status_code}"))

            choice = data.get("choices", [{}])[0]
            text = choice.get("message", {}).get("content", "")
            usage = data.get("usage", {})
            return GenerationResult(
                text=text, provider="openai", model=model,
                latency=latency,
                prompt_tokens=usage.get("prompt_tokens", 0),
                completion_tokens=usage.get("completion_tokens", 0),
                total_tokens=usage.get("total_tokens", 0),
            )
        except requests.Timeout:
            latency = time.time() - t0
            return GenerationResult(text="", provider="openai", model=model, latency=latency, success=False, error="Timeout")
        except requests.ConnectionError as e:
            latency = time.time() - t0
            status_store.record_response("openai", ok=False, error=str(e))
            return GenerationResult(text="", provider="openai", model=model, latency=latency, success=False, error=f"ConnectionError: {e}")
        except (AuthError, QuotaError) as e:
            latency = time.time() - t0
            return GenerationResult(text="", provider="openai", model=model, latency=latency, success=False, error=str(e))
        except Exception as e:
            latency = time.time() - t0
            logger.warning("OpenAI generate failed: %s", e)
            status_store.record_response("openai", ok=False, error=str(e))
            return GenerationResult(text="", provider="openai", model=model, latency=latency, success=False, error=str(e))

    def test_connection(self) -> ConnectionTestResult:
        t0 = time.time()
        base_url = self._config.get("base_url", "https://api.openai.com/v1")
        api_key = self._config.get("api_key", "")
        try:
            resp = self._session.get(
                f"{base_url.rstrip('/')}/models",
                headers={"Authorization": f"Bearer {api_key}"},
                timeout=15,
            )
            latency = time.time() - t0
            status_store.record_response(
                "openai", ok=resp.ok, status_code=resp.status_code,
                headers=resp.headers,
                error=None if resp.ok else f"HTTP {resp.status_code}",
            )
            if resp.status_code == 401:
                return ConnectionTestResult(success=False, latency=latency, error="Invalid API key")
            if not resp.ok:
                return ConnectionTestResult(success=False, latency=latency, error=f"HTTP {resp.status_code}")
            return ConnectionTestResult(
                success=True, latency=latency,
                model=self._config.get("model", ""),
            )
        except Exception as e:
            latency = time.time() - t0
            status_store.record_response("openai", ok=False, error=str(e))
            return ConnectionTestResult(success=False, latency=latency, error=str(e))

    def detect_models(self) -> list[ModelInfo]:
        try:
            base_url = self._config.get("base_url", "https://api.openai.com/v1")
            api_key = self._config.get("api_key", "")
            if not api_key:
                return []
            resp = self._session.get(
                f"{base_url.rstrip('/')}/models",
                headers={"Authorization": f"Bearer {api_key}"},
                timeout=10,
            )
            if not resp.ok:
                return []
            models = []
            for m in resp.json().get("data", []):
                mid = m.get("id", "")
                models.append(ModelInfo(
                    id=mid, provider="openai",
                    supports_vision="gpt-4" in mid or "vision" in mid.lower(),
                    supports_streaming=True,
                    supports_function_calling=True,
                ))
            return models
        except Exception as e:
            logger.warning("OpenAI model detection failed: %s", e)
            return []
