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
    # config.yaml is the canonical store for non-secret settings; api_keys.json
    # is legacy and only fills gaps.  Load api_keys.json first so config.yaml
    # wins whenever both files define the same field.
    data: dict = {}
    try:
        _yaml = BASE_DIR / "config" / "config.yaml"
        if _yaml.exists():
            import yaml as _yaml_mod
            data.update(_yaml_mod.safe_load(_yaml.read_text(encoding="utf-8")) or {})
    except Exception:
        pass
    try:
        data.update(
            {k: v for k, v in json.loads(CONFIG_PATH.read_text(encoding="utf-8")).items()
             if k not in data}
        )
    except Exception:
        pass
    return data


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
