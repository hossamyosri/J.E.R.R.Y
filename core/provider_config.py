"""Provider configuration — secure API key storage with env-var fallback.

Key hierarchy (checked in order):
  1. Environment variable  (e.g. ``GEMINI_API_KEY``)
  2. Config file           (``config/providers.json``, base64-encoded values)
"""

from __future__ import annotations

import json
import os
import base64
import logging
import threading
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

BASE_DIR = Path(__file__).resolve().parent.parent
PROVIDERS_JSON = BASE_DIR / "config" / "providers.json"

DEFAULT_PROVIDERS_CONFIG: dict[str, Any] = {
    "default_provider": "gemini",
    "fallback_provider": "gemini",
    "priority_order": ["gemini", "nvidia", "openrouter", "openai", "anthropic"],
    "task_routing": {
        "chat":       "gemini",
        "coding":     "gemini",
        "vision":     "gemini",
        "ocr":        "gemini",
        "reasoning":  "gemini",
        "planning":   "gemini",
        "automation": "gemini",
        "embeddings": "gemini",
    },
    "providers": {
        "gemini": {
            "enabled": True,
            "api_key": "",
            "base_url": "",
            "model": "gemini-2.0-flash",
            "temperature": 0.7,
            "top_p": 0.95,
            "top_k": 40,
            "max_tokens": 8192,
            "timeout": 30,
            "retry_count": 2,
            "priority": 1,
            "streaming": True,
            "vision": True,
            "reasoning": False,
        },
        "openai": {
            "enabled": False,
            "api_key": "",
            "base_url": "https://api.openai.com/v1",
            "model": "gpt-4o-mini",
            "temperature": 0.7,
            "top_p": 0.95,
            "top_k": 40,
            "max_tokens": 4096,
            "timeout": 30,
            "retry_count": 2,
            "priority": 2,
            "streaming": True,
            "vision": True,
            "reasoning": False,
        },
        "anthropic": {
            "enabled": False,
            "api_key": "",
            "base_url": "https://api.anthropic.com/v1",
            "model": "claude-3-5-haiku-latest",
            "temperature": 0.7,
            "top_p": 0.95,
            "top_k": 40,
            "max_tokens": 4096,
            "timeout": 30,
            "retry_count": 2,
            "priority": 3,
            "streaming": True,
            "vision": True,
            "reasoning": False,
        },
        "nvidia": {
            "enabled": False,
            "api_key": "",
            "base_url": "https://integrate.api.nvidia.com/v1",
            "model": "meta/llama-3.1-8b-instruct",
            "temperature": 0.7,
            "top_p": 0.95,
            "top_k": 40,
            "max_tokens": 4096,
            "timeout": 30,
            "retry_count": 2,
            "priority": 4,
            "streaming": True,
            "vision": False,
            "reasoning": False,
        },
        "openrouter": {
            "enabled": False,
            "api_key": "",
            "base_url": "https://openrouter.ai/api/v1",
            "model": "google/gemini-2.0-flash-exp:free",
            "temperature": 0.7,
            "top_p": 0.95,
            "top_k": 40,
            "max_tokens": 4096,
            "timeout": 30,
            "retry_count": 2,
            "priority": 5,
            "streaming": True,
            "vision": False,
            "reasoning": False,
        },
    },
}


def _obfuscate(value: str) -> str:
    if not value:
        return ""
    return base64.b64encode(value.encode()).decode()


def _deobfuscate(value: str) -> str:
    if not value:
        return ""
    try:
        return base64.b64decode(value.encode()).decode()
    except Exception:
        return ""


class ProviderConfig:
    _lock = threading.Lock()

    def __init__(self):
        self._data: dict = {}
        self._loaded = False

    def load(self) -> dict:
        with self._lock:
            self._data = self._load_raw()
            self._loaded = True
            return self._data

    def _load_raw(self) -> dict:
        data = json.loads(json.dumps(DEFAULT_PROVIDERS_CONFIG))
        if PROVIDERS_JSON.exists():
            try:
                saved = json.loads(PROVIDERS_JSON.read_text(encoding="utf-8"))
                self._merge(data, saved)
            except Exception as e:
                logger.warning("Failed to load %s: %s", PROVIDERS_JSON, e)
        return data

    def _merge(self, target: dict, source: dict):
        for k, v in source.items():
            if k in target and isinstance(target[k], dict) and isinstance(v, dict):
                self._merge(target[k], v)
            elif v is not None:
                target[k] = v

    def save(self):
        with self._lock:
            PROVIDERS_JSON.parent.mkdir(parents=True, exist_ok=True)
            PROVIDERS_JSON.write_text(
                json.dumps(self._data, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )

    def get_providers(self) -> dict[str, dict]:
        return dict(self._data.get("providers", {}))

    def get_provider_config(self, name: str) -> dict:
        cfg = self._data.get("providers", {}).get(name, {})
        api_key = self._resolve_api_key(name, cfg.get("api_key", ""))
        return {**cfg, "api_key": api_key}

    def _resolve_api_key(self, provider_name: str, stored_key: str) -> str:
        env_key = provider_name.upper() + "_API_KEY"
        env_val = os.environ.get(env_key) or os.environ.get(env_key.replace("-", "_"))
        if env_val:
            return env_val
        if stored_key:
            return _deobfuscate(stored_key)
        # Bridge to the legacy api_keys.json store — the "AI Providers" settings
        # UI writes keys there (same file/pattern already used for the Gemini
        # key today). Read it lazily to avoid import cycles.
        try:
            from memory.config_manager import load_api_keys
            legacy = load_api_keys()
            key = legacy.get(provider_name + "_api_key", "") or legacy.get(env_key, "")
            if key:
                return key
        except Exception:
            pass
        return ""

    def set_api_key(self, provider_name: str, api_key: str):
        with self._lock:
            prov = self._data.setdefault("providers", {}).setdefault(provider_name, {})
            prov["api_key"] = _obfuscate(api_key)
            PROVIDERS_JSON.parent.mkdir(parents=True, exist_ok=True)
            PROVIDERS_JSON.write_text(
                json.dumps(self._data, indent=2, ensure_ascii=False),
                encoding="utf-8",
            )

    def get_task_routing(self) -> dict[str, str]:
        return dict(self._data.get("task_routing", {}))

    def set_task_routing(self, routing: dict[str, str]):
        self._data["task_routing"] = routing
        self.save()

    def get_priority_order(self) -> list[str]:
        return list(self._data.get("priority_order", []))

    def set_priority_order(self, order: list[str]):
        self._data["priority_order"] = order
        self.save()

    def get_default_provider(self) -> str:
        return self._data.get("default_provider", "gemini")

    def set_default_provider(self, name: str):
        if name not in self._data.get("providers", {}):
            raise ValueError(f"Unknown provider: {name}")
        self._data["default_provider"] = name
        self.save()

    def get_fallback_provider(self) -> str:
        return self._data.get("fallback_provider", "gemini")

    def set_fallback_provider(self, name: str | None):
        if name is not None and name not in self._data.get("providers", {}):
            raise ValueError(f"Unknown provider: {name}")
        self._data["fallback_provider"] = name or "gemini"
        self.save()

    def update_provider(self, name: str, updates: dict):
        with self._lock:
            prov = self._data.setdefault("providers", {}).setdefault(name, {})
            for k, v in updates.items():
                if k == "api_key" and v:
                    v = _obfuscate(v)
                if v is not None:
                    prov[k] = v
        self.save()

    def reset_provider(self, name: str):
        with self._lock:
            defaults = DEFAULT_PROVIDERS_CONFIG.get("providers", {}).get(name, {})
            if name in self._data.get("providers", {}):
                self._data["providers"][name] = dict(defaults)
            self.save()

    def provider_enabled(self, name: str) -> bool:
        return bool(self._data.get("providers", {}).get(name, {}).get("enabled", False))

    def to_dict(self) -> dict:
        return json.loads(json.dumps(self._data))


config = ProviderConfig()
