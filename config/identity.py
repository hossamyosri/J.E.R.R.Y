import json
import logging
import sys
from pathlib import Path

logger = logging.getLogger(__name__)


def get_base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


BASE_DIR    = get_base_dir()
CONFIG_PATH = BASE_DIR / "config" / "api_keys.json"
_jerry_dir  = BASE_DIR / ".jerry"
_jarvis_dir = BASE_DIR / ".jarvis"


def _migrate_old_data():
    if _jarvis_dir.exists() and not _jerry_dir.exists():
        try:
            import shutil
            shutil.move(str(_jarvis_dir), str(_jerry_dir))
            logger.info("Migrated .jarvis → .jerry")
        except Exception:
            pass


_migrate_old_data()


def _read_config() -> dict:
    try:
        return json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
    except Exception:
        return {}


def get_assistant_name() -> str:
    cfg = _read_config()
    return (cfg.get("assistant_name") or "Jerry").strip()


def get_user_name() -> str:
    cfg = _read_config()
    return (cfg.get("user_name") or "").strip()


def get_display_name() -> str:
    return get_assistant_name().upper()


def get_subtitle() -> str:
    name = get_assistant_name()
    if name.lower() in ("jerry", "jarvis", "j.a.r.v.i.s"):
        return "Personal AI Assistant"
    return "Personal AI Assistant"
