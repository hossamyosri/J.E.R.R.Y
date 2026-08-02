"""Abstract base class for all AI providers."""

from __future__ import annotations

import time
import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, AsyncIterator, Iterator

logger = logging.getLogger(__name__)


class ProviderError(Exception):
    """Raised when a provider returns an error that might be retried."""

class QuotaError(ProviderError):
    """Rate limit or quota exceeded."""

class AuthError(ProviderError):
    """Invalid API key or authentication failure."""

class TimeoutError_(ProviderError):
    """Request timed out."""

class ConnectionError_(ProviderError):
    """Network / connection failure."""


@dataclass
class ProviderCapabilities:
    vision: bool = False
    streaming: bool = True
    function_calling: bool = False
    reasoning: bool = False
    embeddings: bool = False


@dataclass
class ModelInfo:
    id: str
    provider: str
    context_window: int = 0
    supports_vision: bool = False
    supports_streaming: bool = True
    supports_function_calling: bool = False
    supports_reasoning: bool = False
    supports_embeddings: bool = False


@dataclass
class GenerationResult:
    text: str
    provider: str
    model: str
    latency: float = 0.0
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    success: bool = True
    error: str | None = None


@dataclass
class ConnectionTestResult:
    success: bool
    latency: float = 0.0
    model: str = ""
    error: str | None = None
    detected_models: list[ModelInfo] = field(default_factory=list)


class BaseProvider(ABC):
    name: str = ""
    display_name: str = ""

    def __init__(self, config: dict | None = None):
        self._config: dict = config or {}
        self._stats: list[dict] = []

    @abstractmethod
    def generate(self, prompt: str, **kwargs) -> GenerationResult:
        ...

    def generate_stream(self, prompt: str, **kwargs) -> Iterator[str]:
        raise NotImplementedError

    def generate_with_image(self, prompt: str, image_data: bytes, image_mime: str = "image/png", **kwargs) -> GenerationResult:
        raise NotImplementedError

    def test_connection(self) -> ConnectionTestResult:
        raise NotImplementedError

    def detect_models(self) -> list[ModelInfo]:
        return []

    def get_default_config(self) -> dict:
        return {}

    def get_capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities()

    @property
    def is_available(self) -> bool:
        return False

    def record_call(self, result: GenerationResult):
        self._stats.append({
            "timestamp": time.time(),
            "success": result.success,
            "latency": result.latency,
            "prompt_tokens": result.prompt_tokens,
            "completion_tokens": result.completion_tokens,
            "total_tokens": result.total_tokens,
            "model": result.model,
            "error": result.error,
        })
