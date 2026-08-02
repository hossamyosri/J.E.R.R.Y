import json
import platform
import sys
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path


_CNW: dict = (
    {"creationflags": 0x08000000}
    if platform.system() == "Windows" else {}
)


def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent


_REMINDERS_DIR = Path.home() / ".jerry" / "reminders"
_REMINDERS_FILE = _REMINDERS_DIR / "reminders.json"
_lock = threading.Lock()
_scheduler_thread: threading.Thread | None = None
_scheduler_stop = threading.Event()


def _ensure_dir():
    _REMINDERS_DIR.mkdir(parents=True, exist_ok=True)


def _load_reminders() -> list[dict]:
    _ensure_dir()
    if not _REMINDERS_FILE.exists():
        return []
    try:
        return json.loads(_REMINDERS_FILE.read_text(encoding="utf-8"))
    except Exception:
        return []


def _save_reminders(reminders: list[dict]) -> None:
    _ensure_dir()
    _REMINDERS_FILE.write_text(
        json.dumps(reminders, indent=2, ensure_ascii=False),
        encoding="utf-8",
    )


def _notify(message: str) -> None:
    title = "Jerry Reminder"

    if platform.system() == "Windows":
        try:
            from plyer import notification
            notification.notify(title=title, message=message, timeout=15)
            return
        except Exception:
            pass
        try:
            from win10toast import ToastNotifier
            ToastNotifier().show_toast(title, message, duration=15, threaded=False)
            return
        except Exception:
            pass
        try:
            import subprocess
            subprocess.run(["msg", "*", "/TIME:30", message], check=False, **_CNW)
        except Exception:
            pass

    elif platform.system() == "Darwin":
        try:
            from plyer import notification
            notification.notify(title=title, message=message, timeout=15)
            return
        except Exception:
            pass
        try:
            import subprocess
            script = 'display notification "{}" with title "{}"'.format(
                message.replace('"', ''), title
            )
            subprocess.run(["osascript", "-e", script], check=False)
        except Exception:
            pass

    else:
        try:
            from plyer import notification
            notification.notify(title=title, message=message, timeout=15)
            return
        except Exception:
            pass
        try:
            import subprocess
            subprocess.run(
                ["notify-send", "--urgency=normal", "--expire-time=15000",
                 title, message],
                check=False,
            )
        except Exception:
            pass


def _check_and_fire() -> None:
    now = datetime.now()
    with _lock:
        reminders = _load_reminders()
        if not reminders:
            return
        pending = []
        fired = []
        for r in reminders:
            target = datetime.fromisoformat(r["datetime"])
            if target <= now:
                _notify(r["message"])
                fired.append(r)
            else:
                pending.append(r)
        if fired:
            _save_reminders(pending)


def _scheduler_loop() -> None:
    while not _scheduler_stop.is_set():
        _check_and_fire()
        _scheduler_stop.wait(30)


def start_scheduler() -> None:
    global _scheduler_thread
    if _scheduler_thread is not None and _scheduler_thread.is_alive():
        return
    _scheduler_stop.clear()
    _scheduler_thread = threading.Thread(target=_scheduler_loop, daemon=True)
    _scheduler_thread.start()


def stop_scheduler() -> None:
    _scheduler_stop.set()


def reminder(
    parameters: dict,
    response=None,
    player=None,
    session_memory=None,
) -> str:
    date_str = parameters.get("date", "").strip()
    time_str = parameters.get("time", "").strip()
    message = parameters.get("message", "Reminder").strip()

    if not date_str or not time_str:
        return "I need both a date and a time to set a reminder."

    try:
        target_dt = datetime.strptime(f"{date_str} {time_str}", "%Y-%m-%d %H:%M")
    except ValueError:
        return "I couldn't parse that date or time. Please use YYYY-MM-DD and HH:MM."

    if target_dt <= datetime.now():
        return "That time has already passed — I can't set a reminder in the past."

    entry = {
        "datetime": target_dt.isoformat(),
        "message": (message or "Reminder")[:200],
        "created": datetime.now().isoformat(),
    }

    with _lock:
        reminders = _load_reminders()
        reminders.append(entry)
        _save_reminders(reminders)

    start_scheduler()

    if player:
        player.write_log(f"[Reminder] {date_str} {time_str} — {message[:40]}")

    friendly_time = target_dt.strftime("%B %d at %I:%M %p")
    return f"Reminder set for {friendly_time}."
