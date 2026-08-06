"""Configuration system backed by config.yaml.

Migration from the legacy *api_keys.json* is one-way and creates a
``.backup`` copy before the first write so credentials are never lost.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.events import EventBus
from core.logging_setup import get_logger

logger = get_logger(__name__)


def get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


BASE_DIR = get_base_dir()
CONFIG_DIR = BASE_DIR / "config"
CONFIG_YAML = CONFIG_DIR / "config.yaml"
API_KEYS_PATH = CONFIG_DIR / "api_keys.json"

# Order in which the news mode tries its sources. Tunable per-installation via
# ``news_sources`` in config.yaml (e.g. to drop "gemini" during quota pressure).
DEFAULT_NEWS_SOURCES = ["gemini", "newsapi", "duckduckgo", "brave", "rss"]

# Default no-API-key RSS fallback feeds. "{query}" is substituted with the
# URL-encoded search term; general feeds are filtered client-side by the query.
DEFAULT_NEWS_RSS_FEEDS = [
    "https://news.google.com/rss/search?q={query}&hl=en-US&gl=US&ceid=US:en",
    "https://feeds.bbci.co.uk/news/world/rss.xml",
    "https://feeds.npr.org/1004/rss.xml",
]


def _backup_legacy_config():
    """One-shot backup of api_keys.json before first migration."""
    if not API_KEYS_PATH.exists():
        return
    backup = API_KEYS_PATH.with_suffix(".json.backup")
    if backup.exists():
        return
    try:
        shutil.copy2(str(API_KEYS_PATH), str(backup))
        logger.info(
            "Backed up api_keys.json → api_keys.json.backup",
            context={"source": str(API_KEYS_PATH), "backup": str(backup)},
        )
    except Exception as e:
        logger.warning(
            "Could not back up api_keys.json: %s",
            e,
            context={"source": str(API_KEYS_PATH)},
        )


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
    wake_word_enabled: bool = False
    wake_word: str = "hey_jarvis"
    wake_sensitivity: float = 0.5
    push_to_talk_key: str = "F9"

    barge_in_enabled: bool = True
    barge_in_debounce_ms: int = 300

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
    newsapi_api_key: str = ""
    news_sources: list[str] = field(
        default_factory=lambda: list(DEFAULT_NEWS_SOURCES)
    )
    news_rss_feeds: list[str] = field(
        default_factory=lambda: list(DEFAULT_NEWS_RSS_FEEDS)
    )
    os_system: str = ""
    morning_brief_enabled: bool = True
    camera_index: int = 0
    gesture_control_enabled: bool = False
    allow_degraded_start: bool = False

    # ── Virtual mouse / keyboard (opt-in accessibility feature) ────────────
    virtual_mouse_enabled: bool = False
    vm_region: list = field(
        default_factory=lambda: [0.12, 0.10, 0.88, 0.90]
    )
    vm_smoothing: float = 0.2
    vm_dead_zone: float = 6.0
    vm_pinch_ratio: float = 0.25
    vm_toggle_hold: float = 1.5
    vm_lost_timeout: float = 2.0
    vm_dwell_ms: int = 500
    vm_select: str = "dwell"        # "dwell" | "pinch"
    vm_drag_pixels: float = 14.0

    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    _bus: EventBus = field(default_factory=EventBus, repr=False)

    @classmethod
    def load(cls) -> AppConfig:
        _backup_legacy_config()
        cfg = cls()
        # config.yaml is the canonical store for non-secret settings
        # (assistant_name, user_name, ui_color, theme, ...).  api_keys.json is
        # the legacy store and only fills gaps, so it loads FIRST and lets
        # config.yaml win whenever both define the same field.  Secrets
        # (gemini_api_key, ...) exist only in api_keys.json and are unaffected.
        cfg._load_api_keys()
        cfg._load_yaml()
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
            logger.error(
                "Failed to load config.yaml: %s",
                e,
                context={"file": str(CONFIG_YAML)},
            )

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
            logger.error(
                "Failed to load api_keys.json: %s",
                e,
                context={"file": str(API_KEYS_PATH)},
            )

    def save(self):
        with self._lock:
            yaml_data = {
                "stt_engine": self.stt_engine,
                "stt_model": self.stt_model,
                "stt_language": self.stt_language,
                "wake_word_enabled": self.wake_word_enabled,
                "wake_word": self.wake_word,
                "wake_sensitivity": self.wake_sensitivity,
                "push_to_talk_key": self.push_to_talk_key,
                "barge_in_enabled": self.barge_in_enabled,
                "barge_in_debounce_ms": self.barge_in_debounce_ms,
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
                "news_sources": self.news_sources,
                "news_rss_feeds": self.news_rss_feeds,
                "morning_brief_enabled": self.morning_brief_enabled,
                "camera_index": self.camera_index,
                "gesture_control_enabled": self.gesture_control_enabled,
                "allow_degraded_start": self.allow_degraded_start,
                "virtual_mouse_enabled": self.virtual_mouse_enabled,
                "vm_region": self.vm_region,
                "vm_smoothing": self.vm_smoothing,
                "vm_dead_zone": self.vm_dead_zone,
                "vm_pinch_ratio": self.vm_pinch_ratio,
                "vm_toggle_hold": self.vm_toggle_hold,
                "vm_lost_timeout": self.vm_lost_timeout,
                "vm_dwell_ms": self.vm_dwell_ms,
                "vm_select": self.vm_select,
                "vm_drag_pixels": self.vm_drag_pixels,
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
            api_data["newsapi_api_key"] = self.newsapi_api_key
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

    def is_wake_word_enabled(self) -> bool:
        return self.wake_word_enabled

    def get_wake_words(self) -> list[str]:
        """Return the configured wake word(s).

        ``wake_word`` may be a single phrase ("hey jarvis"), a comma-separated
        string ("hey jarvis, computer"), or a YAML list.  Any of the resolved
        words triggers the assistant.  Empty input falls back to the built-in
        ``hey_jarvis``.
        """
        raw = self.wake_word
        if raw is None:
            return ["hey_jarvis"]
        if isinstance(raw, (list, tuple)):
            parts = [str(w) for w in raw]
        else:
            parts = str(raw).split(",")
        words = [" ".join(p.strip().lower().split()) for p in parts]
        words = [w for w in words if w]
        return words or ["hey_jarvis"]

    def get_wake_word(self) -> str:
        """Comma-joined form of the configured wake word(s), for display."""
        return ", ".join(self.get_wake_words())

    def get_wake_sensitivity(self) -> float:
        try:
            return float(self.wake_sensitivity)
        except (TypeError, ValueError):
            return 0.5

    def get_push_to_talk_key(self) -> str:
        return self.push_to_talk_key or "F9"

    def is_barge_in_enabled(self) -> bool:
        return self.barge_in_enabled

    def get_barge_in_debounce(self) -> int:
        try:
            return max(50, int(self.barge_in_debounce_ms))
        except (TypeError, ValueError):
            return 300

    def get_llm_settings(self) -> tuple[str, str]:
        return self.llm_url, self.llm_model

    def get_llm_provider(self) -> str:
        return self.llm_provider
