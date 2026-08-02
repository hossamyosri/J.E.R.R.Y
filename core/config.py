"""Configuration system backed by config.yaml.

Migration from the legacy *api_keys.json* is one-way and creates a
``.backup`` copy before the first write so credentials are never lost.
"""

from __future__ import annotations

import json
import logging
import os
import shutil
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.events import EventBus

logger = logging.getLogger(__name__)


def get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


BASE_DIR = get_base_dir()
CONFIG_DIR = BASE_DIR / "config"
CONFIG_YAML = CONFIG_DIR / "config.yaml"
API_KEYS_PATH = CONFIG_DIR / "api_keys.json"


def _backup_legacy_config():
    """One-shot backup of api_keys.json before first migration."""
    if not API_KEYS_PATH.exists():
        return
    backup = API_KEYS_PATH.with_suffix(".json.backup")
    if backup.exists():
        return
    try:
        shutil.copy2(str(API_KEYS_PATH), str(backup))
        logger.info("Backed up api_keys.json → api_keys.json.backup")
    except Exception as e:
        logger.warning("Could not back up api_keys.json: %s", e)


def _load_json_safe(path: Path) -> dict:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        return {}


@dataclass
class AppConfig:
    stt_engine: str = "whisper"
    stt_model: str = "base"
    stt_language: str = "en"
    wake_sensitivity: float = 0.5

    llm_provider: str = "ollama"
    llm_url: str = "http://localhost:11434"
    llm_model: str = "llama3.2"

    tts_engine: str = "edgetts"
    tts_voice: str = "en-US-GuyNeural"
    tts_speed: float = 1.0
    tts_volume: float = 1.0

    mute: bool = False
    read_news_aloud: bool = True
    sleep_timeout: int = 120
    show_clock_sleep: bool = True
    language: str = "en"
    assistant_name: str = "JARVIS"
    user_name: str = ""
    ui_color: str = "#00d4ff"
    theme: str = ""
    gemini_api_key: str = ""
    os_system: str = ""
    morning_brief_enabled: bool = True
    camera_index: int = 0

    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _bus: EventBus = field(default_factory=EventBus, repr=False)

    @classmethod
    def load(cls) -> AppConfig:
        _backup_legacy_config()
        cfg = cls()
        cfg._load_yaml()
        cfg._load_api_keys()
        return cfg

    def _load_yaml(self):
        if not CONFIG_YAML.exists():
            return
        try:
            import yaml
            data = yaml.safe_load(CONFIG_YAML.read_text(encoding="utf-8")) or {}
            for k, v in data.items():
                if hasattr(self, k) and v is not None:
                    setattr(self, k, v)
        except Exception as e:
            logger.error("Failed to load config.yaml: %s", e)

    def _load_api_keys(self):
        if not API_KEYS_PATH.exists():
            return
        try:
            data = json.loads(API_KEYS_PATH.read_text(encoding="utf-8"))
            for k, v in data.items():
                snake = k.replace("-", "_").replace(" ", "_")
                if hasattr(self, snake) and v is not None:
                    setattr(self, snake, v)
        except Exception as e:
            logger.error("Failed to load api_keys.json: %s", e)

    def save(self):
        with self._lock:
            yaml_data = {
                "stt_engine": self.stt_engine,
                "stt_model": self.stt_model,
                "stt_language": self.stt_language,
                "wake_sensitivity": self.wake_sensitivity,
                "llm_provider": self.llm_provider,
                "llm_url": self.llm_url,
                "llm_model": self.llm_model,
                "tts_engine": self.tts_engine,
                "tts_voice": self.tts_voice,
                "tts_speed": self.tts_speed,
                "tts_volume": self.tts_volume,
                "mute": self.mute,
                "read_news_aloud": self.read_news_aloud,
                "sleep_timeout": self.sleep_timeout,
                "show_clock_sleep": self.show_clock_sleep,
                "language": self.language,
                "assistant_name": self.assistant_name,
                "user_name": self.user_name,
                "ui_color": self.ui_color,
                "theme": self.theme,
                "morning_brief_enabled": self.morning_brief_enabled,
                "camera_index": self.camera_index,
            }
            CONFIG_DIR.mkdir(parents=True, exist_ok=True)
            try:
                import yaml
                CONFIG_YAML.write_text(
                    yaml.dump(yaml_data, default_flow_style=False, allow_unicode=True),
                    encoding="utf-8",
                )
            except ImportError:
                import json as _json
                CONFIG_YAML.write_text(
                    _json.dumps(yaml_data, indent=2), encoding="utf-8",
                )

            api_data = _load_json_safe(API_KEYS_PATH)
            api_data["gemini_api_key"] = self.gemini_api_key
            api_data["assistant_name"] = self.assistant_name
            api_data["user_name"] = self.user_name
            api_data["os_system"] = self.os_system
            api_data["ui_color"] = self.ui_color
            api_data["theme"] = self.theme
            api_data["morning_brief_enabled"] = self.morning_brief_enabled
            api_data["camera_index"] = self.camera_index
            API_KEYS_PATH.write_text(
                json.dumps(api_data, indent=2), encoding="utf-8",
            )

        self._bus.emit("config:changed", self)

    def observe(self, callback: callable):
        self._bus.subscribe("config:changed", lambda _: callback(self))

    @property
    def bus(self) -> EventBus:
        return self._bus

    def update(self, **kwargs):
        with self._lock:
            for k, v in kwargs.items():
                if hasattr(self, k) and v is not None:
                    setattr(self, k, v)
        self.save()

    def get_gemini_api_key(self) -> str:
        return self.gemini_api_key

    def get_assistant_name(self) -> str:
        return self.assistant_name or "JARVIS"

    def get_user_name(self) -> str:
        return self.user_name

    def get_brief_enabled(self) -> bool:
        return self.morning_brief_enabled

    def is_muted(self) -> bool:
        return self.mute

    def get_llm_settings(self) -> tuple[str, str]:
        return self.llm_url, self.llm_model

    def get_llm_provider(self) -> str:
        return self.llm_provider
