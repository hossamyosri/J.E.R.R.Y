"""Gemini provider — wraps the google-genai SDK."""

from __future__ import annotations

import time
import logging
from typing import Any

from core.provider_base import (
    BaseProvider, GenerationResult, ConnectionTestResult,
    ProviderCapabilities, ModelInfo,
)
from core.provider_status import (
    STATUS_ERROR, STATUS_OK, STATUS_QUOTA_EXCEEDED, status_store,
)

logger = logging.getLogger(__name__)


def _is_quota_error(err: str) -> bool:
    low = err.lower()
    return "resource_exhausted" in low or "429" in low


class GeminiProvider(BaseProvider):
    name = "gemini"
    display_name = "Gemini"

    def __init__(self, config: dict | None = None):
        super().__init__(config)
        self._client = None
        self._live_client = None

    def _get_client(self):
        if self._client is None:
            from google import genai
            api_key = self._config.get("api_key", "")
            self._client = genai.Client(api_key=api_key)
        return self._client

    def _get_live_client(self):
        if self._live_client is None:
            from google import genai
            api_key = self._config.get("api_key", "")
            self._live_client = genai.Client(
                api_key=api_key,
                http_options={"api_version": "v1beta"},
            )
        return self._live_client

    @property
    def is_available(self) -> bool:
        return bool(self._config.get("api_key"))

    def get_capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            vision=True,
            streaming=True,
            function_calling=True,
            reasoning=False,
        )

    def get_default_config(self) -> dict:
        return {
            "model": "gemini-2.0-flash",
            "temperature": 0.7,
            "top_p": 0.95,
            "top_k": 40,
            "max_tokens": 8192,
            "timeout": 30,
            "retry_count": 2,
            "streaming": True,
            "vision": True,
            "reasoning": False,
        }

    def generate(self, prompt: str, **kwargs) -> GenerationResult:
        t0 = time.time()
        model = kwargs.get("model") or self._config.get("model", "gemini-2.0-flash")
        try:
            client = self._get_client()
            if isinstance(prompt, list):
                contents = prompt
            else:
                contents = prompt
            response = client.models.generate_content(
                model=model,
                contents=contents,
                config=self._build_config(**kwargs),
            )
            latency = time.time() - t0
            text = response.text or ""
            usage = getattr(response, "usage_metadata", None)
            pt = getattr(usage, "prompt_token_count", 0)
            ct = getattr(usage, "candidates_token_count", 0)
            status_store.mark_status("gemini", STATUS_OK)
            return GenerationResult(
                text=text, provider="gemini", model=model,
                latency=latency, prompt_tokens=pt or 0,
                completion_tokens=ct or 0,
                total_tokens=(pt or 0) + (ct or 0),
            )
        except Exception as e:
            latency = time.time() - t0
            err = str(e)
            logger.warning("Gemini generate failed: %s", err)
            status_store.mark_status(
                "gemini",
                STATUS_QUOTA_EXCEEDED if _is_quota_error(err) else STATUS_ERROR,
                error=err,
            )
            return GenerationResult(
                text="", provider="gemini", model=model,
                latency=latency, success=False, error=err,
            )

    def generate_with_image(self, prompt: str, image_data: bytes, image_mime: str = "image/png", **kwargs) -> GenerationResult:
        t0 = time.time()
        model = kwargs.get("model") or self._config.get("model", "gemini-2.0-flash")
        try:
            from google.genai import types
            client = self._get_client()
            img = types.Part.from_bytes(data=image_data, mime_type=image_mime)
            response = client.models.generate_content(
                model=model,
                contents=[prompt, img],
                config=self._build_config(**kwargs),
            )
            latency = time.time() - t0
            text = response.text or ""
            usage = getattr(response, "usage_metadata", None)
            pt = getattr(usage, "prompt_token_count", 0)
            ct = getattr(usage, "candidates_token_count", 0)
            status_store.mark_status("gemini", STATUS_OK)
            return GenerationResult(
                text=text, provider="gemini", model=model,
                latency=latency, prompt_tokens=pt or 0,
                completion_tokens=ct or 0,
                total_tokens=(pt or 0) + (ct or 0),
            )
        except Exception as e:
            latency = time.time() - t0
            logger.warning("Gemini vision failed: %s", e)
            err = str(e)
            status_store.mark_status(
                "gemini",
                STATUS_QUOTA_EXCEEDED if _is_quota_error(err) else STATUS_ERROR,
                error=err,
            )
            return GenerationResult(
                text="", provider="gemini", model=model,
                latency=latency, success=False, error=str(e),
            )

    def _build_config(self, **kwargs):
        temp = kwargs.get("temperature") or self._config.get("temperature", 0.7)
        top_p = kwargs.get("top_p") or self._config.get("top_p", 0.95)
        top_k = kwargs.get("top_k") or self._config.get("top_k", 40)
        max_tokens = kwargs.get("max_tokens") or self._config.get("max_tokens", 8192)
        from google.genai import types
        return types.GenerateContentConfig(
            temperature=temp,
            top_p=top_p,
            top_k=top_k,
            max_output_tokens=max_tokens,
        )

    def test_connection(self) -> ConnectionTestResult:
        t0 = time.time()
        try:
            client = self._get_client()
            resp = client.models.generate_content(
                model=self._config.get("model", "gemini-2.0-flash"),
                contents="Reply with just the word OK",
            )
            latency = time.time() - t0
            text = (resp.text or "").strip()
            status_store.mark_status("gemini", STATUS_OK)
            return ConnectionTestResult(
                success=True, latency=latency,
                model=self._config.get("model", ""),
                detected_models=self.detect_models(),
            )
        except Exception as e:
            latency = time.time() - t0
            err = str(e)
            status_store.mark_status(
                "gemini",
                STATUS_QUOTA_EXCEEDED if _is_quota_error(err) else STATUS_ERROR,
                error=err,
            )
            return ConnectionTestResult(
                success=False, latency=latency, error=err,
            )

    def detect_models(self) -> list[ModelInfo]:
        return [
            ModelInfo(id="gemini-2.0-flash", provider="gemini", context_window=1_048_576, supports_vision=True, supports_streaming=True, supports_function_calling=True),
            ModelInfo(id="gemini-2.0-flash-lite", provider="gemini", context_window=1_048_576, supports_vision=True, supports_streaming=True, supports_function_calling=True),
            ModelInfo(id="gemini-1.5-flash", provider="gemini", context_window=1_048_576, supports_vision=True, supports_streaming=True, supports_function_calling=True),
            ModelInfo(id="gemini-1.5-pro", provider="gemini", context_window=2_097_152, supports_vision=True, supports_streaming=True, supports_function_calling=True),
        ]
