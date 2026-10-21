# ================================================================
# [WARN]  WARNING TO THE BRAVE SOUL WHO OPENED THIS FILE
#
# If you're here to "just change one tiny thing"...
# Think twice.
#
# This code evolved through countless debugging sessions,
# coffee cups, and questionable life decisions.
#
# It works.
# Nobody knows exactly why.
#
# Even modern AI coding assistants may confidently suggest
# changes that silently break everything.
#
# If you modify this section:
#   - Commit first.
#   - Create a backup.
#   - Pray.
#
# If it breaks...
# Welcome to the club.
#
# debugging_hours_lost += 71
# ================================================================


import platform as _platform
import subprocess as _subprocess

# ── Nuclear: force CREATE_NO_WINDOW on EVERY subprocess call on Windows ───────
# This patches Popen itself, so no per-file flag is needed anywhere.
if _platform.system() == "Windows":
    _OrigPopen = _subprocess.Popen

    class _Popen(_OrigPopen):
        def __init__(self, args, **kw):
            kw["creationflags"] = kw.get("creationflags", 0) | _subprocess.CREATE_NO_WINDOW
            kw.pop("startupinfo", None)   # drop any stale/shared STARTUPINFO
            super().__init__(args, **kw)

    _subprocess.Popen = _Popen
# ─────────────────────────────────────────────────────────────────────────────

import asyncio
import logging
import os
import queue
import re
import threading
import time
import json
import sys
import traceback
from datetime import datetime
from pathlib import Path

import sounddevice as sd
from google import genai
from google.genai import types
from ui import JarvisUI
from config.identity import get_assistant_name, get_user_name, get_display_name, get_subtitle
from memory.memory_manager import (
    load_memory, update_memory, format_memory_for_prompt,
    save_session_summary, pop_last_session,
)

from actions.file_processor import file_processor
from actions.flight_finder     import flight_finder
from actions.open_app          import open_app
from actions.weather_report    import weather_action
from actions.send_message      import send_message
from actions.reminder          import reminder
from actions.computer_settings import computer_settings
from actions.screen_processor  import _capture_camera, _capture_screen
from actions.youtube_video     import youtube_video
from actions.desktop           import desktop_control
from actions.browser_control   import browser_control
from actions.file_controller   import file_controller
from actions.code_helper       import code_helper
from actions.dev_agent         import dev_agent
from actions.web_search        import web_search as web_search_action
from actions.computer_control  import computer_control
from actions.game_updater      import game_updater
from actions.system_monitor    import SystemMonitor, get_system_status
from actions.proactive         import ProactiveEngine
from actions.background_monitor import (
    add_monitor, remove_monitor, list_monitors, check_all as monitor_check_all,
)
from core import shutdown_intent
from actions.creative_tools import creative_tool
from memory.config_manager     import get_brief_enabled
from core.config import AppConfig, BASE_DIR, API_KEYS_PATH
from core.history import ConversationHistory
from core.memory import MemoryManager
from core.pipeline import State, Pipeline, state_to_view
from core.log_setup import setup_logging
from core.health_check import (
    run_startup_diagnostics, print_startup_summary, critical_failures,
    allow_degraded_start,
)
from core.providers import init_router
from core.skills.registry import SkillRegistry

logger = logging.getLogger(__name__)


def get_base_dir():
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent


BASE_DIR        = get_base_dir()
API_CONFIG_PATH = BASE_DIR / "config" / "api_keys.json"
PROMPT_PATH     = BASE_DIR / "core" / "prompt.txt"
LIVE_MODEL          = "models/gemini-2.5-flash-native-audio-latest"
CHANNELS            = 1
SEND_SAMPLE_RATE    = 16000
RECEIVE_SAMPLE_RATE = 24000
CHUNK_SIZE          = 1024

# ── Phase 19 — mic send saturation ───────────────────────────────────────
# MAX pending mic chunks with a scheduled loop callback.  Extra chunks are
# dropped in the audio callback instead of being handed to call_soon_threadsafe,
# so an event-loop stall cannot pile up thousands of pending handlers (which
# showed up as a QueueFull traceback flood once the loop resumed).
MIC_SEND_MAX_PENDING = 50     # ~3.2 s of audio at 64 ms chunks
# Seconds between saturation warnings, so drops rate-limit the log instead of
# flooding it; the counter in the message is cumulative since the last one.
MIC_DROP_LOG_INTERVAL = 5.0

# Max time (s) to wait for the TaskGroup-cancel shutdown path before force-exiting.
SHUTDOWN_HARD_TIMEOUT = 5.0

# ── Reconnect policy (F12-2) ─────────────────────────────────────────────
# Connect failures retry with an exponential backoff capped at RECONNECT_MAX_BACKOFF.
# Retry tracking is cleared after any successful connection.  Repeated identical
# NON-transient (terminal-looking) failures stop the auto-retry loop entirely,
# while transient failures (net/timeout/server-overload classes) keep probing.
RECONNECT_BASE_BACKOFF = 3.0
RECONNECT_MAX_BACKOFF = 60.0
RECONNECT_MAX_IDENTICAL_FAILURES = 10
# Exit-check granularity while sleeping out a backoff wait, so a window close
# or dashboard shutdown interrupts the wait within this many seconds.
RECONNECT_POLL_INTERVAL = 0.25
# Bounded wait (s) for the runner teardown after the GUI mainloop exits (F12-1):
# JarvisLive cleanup completes before process exit, but the GUI thread is never
# blocked indefinitely.
TEARDOWN_JOIN_TIMEOUT = 10.0

# Transient connect-failure classification (F12-2).  Type-based match covers
# real network exceptions whose message may not name them; marker match covers
# remote errors wrapped in plain exceptions (APIError bodies etc.).  This also
# fixes the observed 3s-forever retry of TimeoutError instances whose message
# string did not happen to contain the marker text.
_TRANSIENT_CONNECT_TYPES = (TimeoutError, ConnectionError, OSError)
_TRANSIENT_CONNECT_MARKERS = (
    "TimeoutError", "timed out", "getaddrinfo", "CancelledError",
    "ConnectionRefusedError", "ConnectionResetError", "OSError",
    "Cannot connect", "UNAVAILABLE", "DEADLINE_EXCEEDED",
    "RESOURCE_EXHAUSTED", "Internal error", "temporarily unavailable",
    "overloaded", "reset by peer",
)


def _transient_connect_failure(exc: BaseException, err_str: str) -> bool:
    """Classify a connect/session failure as transient (retryable) or terminal.

    Auth failures (invalid API key) are handled before this check and never
    reach it.  Exceptions not matching either rule below are treated as
    terminal — after RECONNECT_MAX_IDENTICAL_FAILURES identical occurrences the
    reconnect loop stops retrying.  The type-based rule is what keeps real
    TimeoutError/OSError failures out of that class even when their message
    string does not name the type (the Phase-12 3s-forever observation).
    """
    return isinstance(exc, _TRANSIENT_CONNECT_TYPES) or any(
        marker in err_str for marker in _TRANSIENT_CONNECT_MARKERS
    )

# ── Logging setup (delegated to core.log_setup) ──────────────────────────


def _get_api_key() -> str:
    with open(API_CONFIG_PATH, "r", encoding="utf-8") as f:
        return json.load(f)["gemini_api_key"]


def _get_optional_key(name: str) -> str:
    """Read one non-critical credential field from config/api_keys.json.

    Returns "" when the field/file is absent — never raises, never logs the
    value (only used to plumb optional engine credentials, e.g. the
    ElevenLabs TTS key, into their consumer in-memory).
    """
    try:
        with open(API_CONFIG_PATH, "r", encoding="utf-8") as f:
            return str(json.load(f).get(name) or "")
    except Exception:
        return ""


def _load_system_prompt() -> str:
    try:
        return PROMPT_PATH.read_text(encoding="utf-8")
    except Exception:
        _name = get_assistant_name()
        return (
            f"You are {_name}, Tony Stark's AI assistant. "
            "Be concise, direct, and always use the provided tools to complete tasks. "
            "Never simulate or guess results -- always call the appropriate tool."
        )

_CTRL_RE = re.compile(r"<ctrl\d+>", re.IGNORECASE)

def _clean_transcript(text: str) -> str:
    text = _CTRL_RE.sub("", text)
    text = re.sub(r"[\x00-\x08\x0b-\x1f]", "", text)
    return text.strip()

TOOL_DECLARATIONS = [
    {
        "name": "open_app",
        "description": (
            "Opens any application on the computer. "
            "Use this whenever the user asks to open, launch, or start any app, "
            "website, or program. Always call this tool -- never just say you opened it."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "app_name": {
                    "type": "STRING",
                    "description": "Exact name of the application (e.g. 'WhatsApp', 'Chrome', 'Spotify')"
                }
            },
            "required": ["app_name"]
        }
    },
    {
        "name": "web_search",
        "description": (
            "Searches the web. Use for ANY question about current facts, events, prices, "
            "or topics -- always prefer this over guessing. "
            "Modes: 'search' (default), 'news' (latest headlines on a topic -- also opens browser), "
            "'research' (deep comprehensive answer -- also opens browser), 'price' (product cost lookup), "
            "'compare' (side-by-side comparison of items -- also opens browser)."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "query":  {"type": "STRING", "description": "Search query or topic"},
                "mode":   {"type": "STRING", "description": "search | news | research | price | compare"},
                "items":  {"type": "ARRAY",  "items": {"type": "STRING"}, "description": "Items to compare (compare mode)"},
                "aspect": {"type": "STRING", "description": "Comparison aspect: price | specs | reviews | features"},
            },
            "required": ["query"]
        }
    },
    {
        "name": "system_status",
        "description": (
            "Returns real-time system metrics: CPU usage, RAM, GPU load, CPU temperature, "
            "uptime, and process count. Use when the user asks about computer performance, "
            "temperature, memory, or resource usage."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {},
        }
    },
    {
        "name": "weather_report",
        "description": "Gives the weather report to user",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "city": {"type": "STRING", "description": "City name"}
            },
            "required": ["city"]
        }
    },
    {
        "name": "send_message",
        "description": "Sends a text message via WhatsApp, Telegram, or other messaging platform.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "receiver":     {"type": "STRING", "description": "Recipient contact name"},
                "message_text": {"type": "STRING", "description": "The message to send"},
                "platform":     {"type": "STRING", "description": "Platform: WhatsApp, Telegram, etc."}
            },
            "required": ["receiver", "message_text", "platform"]
        }
    },
    {
        "name": "reminder",
        "description": "Sets a timed reminder using Task Scheduler.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "date":    {"type": "STRING", "description": "Date in YYYY-MM-DD format"},
                "time":    {"type": "STRING", "description": "Time in HH:MM format (24h)"},
                "message": {"type": "STRING", "description": "Reminder message text"}
            },
            "required": ["date", "time", "message"]
        }
    },
    {
        "name": "youtube_video",
        "description": (
            "Controls YouTube. Use for: playing videos, summarizing a video's content, "
            "getting video info, or showing trending videos."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {"type": "STRING", "description": "play | summarize | get_info | trending (default: play)"},
                "query":  {"type": "STRING", "description": "Search query for play action"},
                "save":   {"type": "BOOLEAN", "description": "Save summary to Notepad (summarize only)"},
                "region": {"type": "STRING", "description": "Country code for trending e.g. TR, US"},
                "url":    {"type": "STRING", "description": "Video URL for get_info action"},
            },
            "required": []
        }
    },
    {
        "name": "screen_process",
        "description": (
            "Captures the screen or webcam image and lets you analyze it. "
            "MUST be called when user asks what is on screen, what you see, "
            "look at camera, analyze my screen, etc. "
            "You have NO visual ability without this tool. "
            "After the image is captured it is sent directly to you -- describe what you see and answer the user's question. "
            "When using camera: the live view stays open until user says close it or calls close_camera."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "angle": {"type": "STRING", "description": "'screen' to capture display, 'camera' for webcam. Default: 'screen'"},
                "text":  {"type": "STRING", "description": "The question or instruction about the captured image"}
            },
            "required": ["text"]
        }
    },
    {
        "name": "close_camera",
        "description": (
            "Closes the live camera view shown on screen. "
            "Call when user says: close camera, stop camera, turn off camera, "
            "kamerayı kapat, kapat, creepy, etc."
        ),
        "parameters": {"type": "OBJECT", "properties": {}, "required": []}
    },
    {
        "name": "computer_settings",
        "description": (
            "Controls the computer: volume, brightness, window management, keyboard shortcuts, "
            "typing text on screen, closing apps, fullscreen, dark mode, WiFi, restart, shutdown, "
            "scrolling, tab management, zoom, screenshots, lock screen, refresh/reload page. "
            "Use for ANY single computer control command."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":      {"type": "STRING", "description": "The action to perform"},
                "description": {"type": "STRING", "description": "Natural language description of what to do"},
                "value":       {"type": "STRING", "description": "Optional value: volume level, text to type, etc."}
            },
            "required": []
        }
    },
    {
        "name": "browser_control",
        "description": (
            "Controls any web browser. Use for: opening websites, searching the web, "
            "clicking elements, filling forms, scrolling, screenshots, navigation, any web-based task. "
            "Simple open/search requests launch the user's own browser normally (their real profile "
            "and logged-in accounts); interactive actions (click, type, fill_form...) attach an "
            "automation browser. "
            "Always pass the 'browser' parameter when the user specifies a browser (e.g. 'open in Edge', "
            "'use Firefox', 'open Chrome'). Multiple browsers can run simultaneously."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":      {"type": "STRING", "description": "go_to | search | click | type | scroll | fill_form | smart_click | smart_type | get_text | get_url | press | new_tab | close_tab | screenshot | back | forward | reload | switch | list_browsers | close | close_all"},
                "browser":     {"type": "STRING", "description": "Target browser: chrome | edge | firefox | opera | operagx | brave | vivaldi | safari. Omit to use the currently active browser."},
                "url":         {"type": "STRING", "description": "URL for go_to / new_tab action"},
                "query":       {"type": "STRING", "description": "Search query for search action"},
                "engine":      {"type": "STRING", "description": "Search engine: google | bing | duckduckgo | yandex (default: google)"},
                "selector":    {"type": "STRING", "description": "CSS selector for click/type"},
                "text":        {"type": "STRING", "description": "Text to click or type"},
                "description": {"type": "STRING", "description": "Element description for smart_click/smart_type"},
                "direction":   {"type": "STRING", "description": "up | down for scroll"},
                "amount":      {"type": "INTEGER", "description": "Scroll amount in pixels (default: 500)"},
                "key":         {"type": "STRING", "description": "Key name for press action (e.g. Enter, Escape, F5)"},
                "path":        {"type": "STRING", "description": "Save path for screenshot"},
                "incognito":   {"type": "BOOLEAN", "description": "Open in private/incognito mode"},
                "clear_first": {"type": "BOOLEAN", "description": "Clear field before typing (default: true)"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "file_controller",
        "description": "Manages files and folders: list, create, delete, move, copy, rename, read, write, find, open, disk usage.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":      {"type": "STRING", "description": "list | create_file | create_folder | delete | move | copy | rename | read | write | find | largest | disk_usage | organize_desktop | info | open"},
                "path":        {"type": "STRING", "description": "File/folder path or shortcut: desktop, downloads, documents, home"},
                "destination": {"type": "STRING", "description": "Destination path for move/copy"},
                "new_name":    {"type": "STRING", "description": "New name for rename"},
                "content":     {"type": "STRING", "description": "Content for create_file/write"},
                "name":        {"type": "STRING", "description": "File name to search for"},
                "extension":   {"type": "STRING", "description": "File extension to search (e.g. .pdf)"},
                "count":       {"type": "INTEGER", "description": "Number of results for largest"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "desktop_control",
        "description": "Controls the desktop: wallpaper, organize, clean, list, stats.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {"type": "STRING", "description": "wallpaper | wallpaper_url | organize | clean | list | stats | task"},
                "path":   {"type": "STRING", "description": "Image path for wallpaper"},
                "url":    {"type": "STRING", "description": "Image URL for wallpaper_url"},
                "mode":   {"type": "STRING", "description": "by_type or by_date for organize"},
                "task":   {"type": "STRING", "description": "Natural language desktop task"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "code_helper",
        "description": "Writes, edits, explains, runs, or builds code files.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":      {"type": "STRING", "description": "write | edit | explain | run | build | auto (default: auto)"},
                "description": {"type": "STRING", "description": "What the code should do or what change to make"},
                "language":    {"type": "STRING", "description": "Programming language (default: python)"},
                "output_path": {"type": "STRING", "description": "Where to save the file"},
                "file_path":   {"type": "STRING", "description": "Path to existing file for edit/explain/run/build"},
                "code":        {"type": "STRING", "description": "Raw code string for explain"},
                "args":        {"type": "STRING", "description": "CLI arguments for run/build"},
                "timeout":     {"type": "INTEGER", "description": "Execution timeout in seconds (default: 30)"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "dev_agent",
        "description": "Builds complete multi-file projects from scratch: plans, writes files, installs deps, opens VSCode, runs and fixes errors.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "description":  {"type": "STRING", "description": "What the project should do"},
                "language":     {"type": "STRING", "description": "Programming language (default: python)"},
                "project_name": {"type": "STRING", "description": "Optional project folder name"},
                "timeout":      {"type": "INTEGER", "description": "Run timeout in seconds (default: 30)"},
            },
            "required": ["description"]
        }
    },
    {
        "name": "computer_control",
        "description": "Direct computer control: type, click, hotkeys, scroll, move mouse, screenshots, find elements on screen.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":      {"type": "STRING", "description": "type | smart_type | click | double_click | right_click | hotkey | press | scroll | move | copy | paste | screenshot | wait | clear_field | focus_window | screen_find | screen_click | random_data | user_data"},
                "text":        {"type": "STRING", "description": "Text to type or paste"},
                "x":           {"type": "INTEGER", "description": "X coordinate"},
                "y":           {"type": "INTEGER", "description": "Y coordinate"},
                "keys":        {"type": "STRING", "description": "Key combination e.g. 'ctrl+c'"},
                "key":         {"type": "STRING", "description": "Single key e.g. 'enter'"},
                "direction":   {"type": "STRING", "description": "up | down | left | right"},
                "amount":      {"type": "INTEGER", "description": "Scroll amount (default: 3)"},
                "seconds":     {"type": "NUMBER",  "description": "Seconds to wait"},
                "title":       {"type": "STRING",  "description": "Window title for focus_window"},
                "description": {"type": "STRING",  "description": "Element description for screen_find/screen_click"},
                "type":        {"type": "STRING",  "description": "Data type for random_data"},
                "field":       {"type": "STRING",  "description": "Field for user_data: name|email|city"},
                "clear_first": {"type": "BOOLEAN", "description": "Clear field before typing (default: true)"},
                "path":        {"type": "STRING",  "description": "Save path for screenshot"},
            },
            "required": ["action"]
        }
    },
    {
        "name": "game_updater",
        "description": (
            "THE ONLY tool for ANY Steam or Epic Games request. "
            "Use for: installing, downloading, updating games, listing installed games, "
            "checking download status, scheduling updates. "
            "ALWAYS call directly for any Steam/Epic/game request. "
            "NEVER use browser_control or web_search for Steam/Epic."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action":    {"type": "STRING",  "description": "update | install | list | download_status | schedule | cancel_schedule | schedule_status (default: update)"},
                "platform":  {"type": "STRING",  "description": "steam | epic | both (default: both)"},
                "game_name": {"type": "STRING",  "description": "Game name (partial match supported)"},
                "app_id":    {"type": "STRING",  "description": "Steam AppID for install (optional)"},
                "hour":      {"type": "INTEGER", "description": "Hour for scheduled update 0-23 (default: 3)"},
                "minute":    {"type": "INTEGER", "description": "Minute for scheduled update 0-59 (default: 0)"},
                "shutdown_when_done": {"type": "BOOLEAN", "description": "Shut down PC when download finishes"},
            },
            "required": []
        }
    },
    {
        "name": "flight_finder",
        "description": "Searches Google Flights and speaks the best options.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "origin":      {"type": "STRING",  "description": "Departure city or airport code"},
                "destination": {"type": "STRING",  "description": "Arrival city or airport code"},
                "date":        {"type": "STRING",  "description": "Departure date (any format)"},
                "return_date": {"type": "STRING",  "description": "Return date for round trips"},
                "passengers":  {"type": "INTEGER", "description": "Number of passengers (default: 1)"},
                "cabin":       {"type": "STRING",  "description": "economy | premium | business | first"},
                "save":        {"type": "BOOLEAN", "description": "Save results to Notepad"},
            },
            "required": ["origin", "destination", "date"]
        }
    },
    {
        "name": "manage_monitor",
        "description": (
            "Add, remove, or list background monitoring topics. "
            "Assistive AI checks these topics once a day and alerts the user when there is a new development. "
            "Use 'add' when the user says 'monitor X', 'track X', 'follow X'. "
            "Use 'remove' when the user says 'stop monitoring X'. "
            "Use 'list' when the user asks what is being monitored. "
            "Do NOT add crypto, financial, or trading topics."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "action": {
                    "type":        "STRING",
                    "description": "add | remove | list",
                },
                "topic": {
                    "type":        "STRING",
                    "description": "Topic to monitor or stop monitoring (e.g. 'space exploration', 'AI news')",
                },
            },
            "required": ["action"],
        },
    },
    {
        "name": "open_jarvis_settings",
        "description": (
            "Opens JARVIS's OWN in-app settings panel (assistant name, your name, "
            "accent color, theme presets, AI providers). Use this when the user asks "
            "to open settings / customize / configure the assistant itself, in ANY "
            "language (e.g. 'افتح الإعدادات', 'open settings', 'ayarları aç'). "
            "Do NOT use computer_settings for this -- computer_settings controls the "
            "OPERATING SYSTEM, not this app's settings."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {},
        }
    },
    # NOTE: shutdown_jarvis removed from tool declarations — Gemini's Live
    # session processes continuous mic audio and autonomously calls this
    # tool based on ambient noise / misheard speech, causing unwanted
    # auto-shutdowns.  Shutdown is handled via text-based parsing in
    # _process_dashboard_commands() and the existing window-close / Ctrl+C
    # paths instead.

    {
    "name": "file_processor",
    "description": (
        "Processes any file that the user has uploaded or dropped onto the interface. "
        "Use this when the user refers to an uploaded file and wants an action on it. "
        "Supports: images (describe/ocr/resize/compress/convert), "
        "PDFs (summarize/extract_text/to_word), "
        "Word docs & text files (summarize/fix/reformat/translate), "
        "CSV/Excel (analyze/stats/filter/sort/convert), "
        "JSON/XML (validate/format/analyze), "
        "code files (explain/review/fix/optimize/run/document/test), "
        "audio (transcribe/trim/convert/info), "
        "video (trim/extract_audio/extract_frame/compress/transcribe/info), "
        "archives (list/extract), "
        "presentations (summarize/extract_text). "
        "ALWAYS call this tool when a file has been uploaded and the user gives a command about it. "
        "If the user's command is ambiguous, pick the most logical action for that file type."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "file_path": {
                "type": "STRING",
                "description": "Full path to the uploaded file. Leave empty to use the currently uploaded file."
            },
            "action": {
                "type": "STRING",
                "description": (
                    "What to do with the file. Examples by type:\n"
                    "image: describe | ocr | resize | compress | convert | info\n"
                    "pdf: summarize | extract_text | to_word | info\n"
                    "docx/txt: summarize | fix | reformat | translate_hint | word_count | to_bullet\n"
                    "csv/excel: analyze | stats | filter | sort | convert | info\n"
                    "json: validate | format | analyze | to_csv\n"
                    "code: explain | review | fix | optimize | run | document | test\n"
                    "audio: transcribe | trim | convert | info\n"
                    "video: trim | extract_audio | extract_frame | compress | transcribe | info | convert\n"
                    "archive: list | extract\n"
                    "pptx: summarize | extract_text | analyze"
                )
            },
            "instruction": {
                "type": "STRING",
                "description": "Free-form instruction if action doesn't cover it. E.g. 'translate this to Turkish', 'find all email addresses'"
            },
            "format": {
                "type": "STRING",
                "description": "Target format for conversion. E.g. 'mp3', 'pdf', 'csv', 'png'"
            },
            "width":     {"type": "INTEGER", "description": "Target width for image resize"},
            "height":    {"type": "INTEGER", "description": "Target height for image resize"},
            "scale":     {"type": "NUMBER",  "description": "Scale factor for image resize (e.g. 0.5)"},
            "quality":   {"type": "INTEGER", "description": "Quality 1-100 for image/video compress"},
            "start":     {"type": "STRING",  "description": "Start time for trim: seconds or HH:MM:SS"},
            "end":       {"type": "STRING",  "description": "End time for trim: seconds or HH:MM:SS"},
            "timestamp": {"type": "STRING",  "description": "Timestamp for video frame extraction HH:MM:SS"},
            "column":    {"type": "STRING",  "description": "Column name for CSV filter/sort"},
            "value":     {"type": "STRING",  "description": "Filter value for CSV filter"},
            "condition": {"type": "STRING",  "description": "Filter condition: equals|contains|gt|lt"},
            "ascending": {"type": "BOOLEAN", "description": "Sort order for CSV sort (default: true)"},
            "save":      {"type": "BOOLEAN", "description": "Save result to file (default: true)"},
            "destination": {"type": "STRING", "description": "Output folder for archive extract"},
        },
        "required": []
    }
},
    {
        "name": "save_memory",
        "description": (
            "Save an important personal fact about the user to long-term memory. "
            "Call this silently whenever the user reveals something worth remembering: "
            "name, age, city, job, preferences, hobbies, relationships, projects, or future plans. "
            "Do NOT call for: weather, reminders, searches, or one-time commands. "
            "Do NOT announce that you are saving -- just call it silently. "
            "Values must be in English regardless of the conversation language."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "category": {
                    "type": "STRING",
                    "description": (
                        "identity -- name, age, birthday, city, job, language, nationality | "
                        "preferences -- favorite food/color/music/film/game/sport, hobbies | "
                        "projects -- active projects, goals, things being built | "
                        "relationships -- friends, family, partner, colleagues | "
                        "wishes -- future plans, things to buy, travel dreams | "
                        "notes -- habits, schedule, anything else worth remembering"
                    )
                },
                "key":   {"type": "STRING", "description": "Short snake_case key (e.g. name, favorite_food, sister_name)"},
                "value": {"type": "STRING", "description": "Concise value in English (e.g. Fatih, pizza, older sister)"},
            },
            "required": ["category", "key", "value"]
        }
    },
    {
        "name": "generate_presentation",
        "description": (
            "Create a local PowerPoint (.pptx) presentation with a title slide "
            "and bulleted content slides. No external service required. "
            "Provide a title and a list of sections, each with a heading and bullet points."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "title": {
                    "type": "STRING",
                    "description": "Title for the presentation."
                },
                "sections": {
                    "type": "ARRAY",
                    "description": (
                        "List of slides to include. Each section becomes a slide with a heading and bullet points."
                    ),
                    "items": {
                        "type": "OBJECT",
                        "properties": {
                            "heading": {"type": "STRING", "description": "Slide heading"},
                            "bullets": {
                                "type": "ARRAY",
                                "description": "Bullet point text for this slide",
                                "items": {"type": "STRING"}
                            }
                        },
                        "required": ["heading"]
                    }
                },
                "output_path": {
                    "type": "STRING",
                    "description": "Optional full path for the .pptx file. Defaults to ~/Downloads/<title>.pptx."
                },
            },
            "required": ["title", "sections"]
        }
    },
    {
        "name": "canva_create",
        "description": (
            "Create a new design asset in Canva. Specify the design type "
            "(presentation, poster, social_media, etc.) and optional elements to include. "
            "Returns a URL to edit the design in Canva. Requires Canva API credentials."
        ),
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "design_type": {
                    "type": "STRING",
                    "description": (
                        "Type of design to create. Examples: "
                        "presentation, poster, social_media, logo, resume, "
                        "flyer, infographic, whiteboard."
                    )
                },
                "elements": {
                    "type": "ARRAY",
                    "description": (
                        "Optional list of element descriptors to add to the design. "
                        "Each element can have 'type' (text, image, shape) and 'content'."
                    ),
                    "items": {
                        "type": "OBJECT",
                        "properties": {
                            "type": {"type": "STRING", "description": "Element type: text, image, or shape"},
                            "content": {"type": "STRING", "description": "Text content or description of the element"},
                        }
                    }
                },
            },
            "required": []
        }
    },
]

# --- Plugin system ---


def _rms_int16(data: bytes) -> float:
    """Normalized 0..1 RMS of int16 little-endian PCM *data* (16-bit samples).
    Cheap enough to run in the audio callback / play loop at 15-20 Hz."""
    n = len(data) // 2
    if n == 0:
        return 0.0
    import array as _array
    acc = 0.0
    for v in _array.array("h", data):
        s = v / 32768.0
        acc += s * s
    return (acc / n) ** 0.5


def _playback_worker(
    q: queue.Queue,
    sample_rate: int,
    channels: int,
    blocksize: int,
    stop_event: threading.Event,
    stream_holder: dict,
) -> None:
    """Dedicated background thread: reads audio bytes from *q*, writes to stream.
    Push ``None`` to signal shutdown.

    *stop_event* lets a barge-in/interrupt drop queued audio without playing
    it.  *stream_holder* exposes the live stream object so an interrupt can
    ``abort()`` the currently-blocked ``write()`` for an immediate stop; the
    worker then restarts the stream so future audio plays normally.
    """
    stream = sd.RawOutputStream(
        samplerate=sample_rate,
        channels=channels,
        dtype="int16",
        blocksize=blocksize,
    )
    stream_holder["stream"] = stream
    stream.start()
    try:
        while True:
            data = q.get()
            if data is None:
                break
            if stop_event.is_set():
                continue  # barge-in: drop the chunk without playing it
            try:
                stream.write(data)
            except Exception:
                # Stream was aborted by a barge-in — restart it so future
                # audio can play again, then retry this chunk once.
                try:
                    stream.start()
                except Exception:
                    logger.exception("Failed to restart playback stream")
                    continue
                try:
                    stream.write(data)
                except Exception:
                    logger.exception("Playback write failed after restart")
                    continue
    except Exception:
        logger.exception("Playback worker error")
    finally:
        try:
            stream.stop()
        except Exception:
            pass
        stream.close()
        stream_holder["stream"] = None


class JarvisLive:

    def __init__(self, ui: JarvisUI, startup_health: list | None = None):
        self.ui             = ui
        self.startup_health = list(startup_health or [])
        self.startup_blocked = False
        self._asst_name     = get_assistant_name()
        self.session              = None
        self.audio_in_queue       = None
        self.out_queue            = None
        self._loop                = None
        self._is_speaking         = False
        self._speaking_lock       = threading.Lock()
        self._play_stop           = threading.Event()   # set on interrupt, cleared when a new response starts
        self._play_stream_holder: dict = {}             # raw playback stream, exposed for abort()
        self._local_player        = None                # active local TTSPlayer (barge-in target)
        self._local_tts_player    = None                # cached TTSPlayer (reused across utterances)
        self._tts_player_key      = None                # (engine, voice, speed) the cache was built from
        self._barge_in            = None                # core.voice.barge_in.BargeInDetector (config-gated)
        self._phone_active        = False   # True while phone mic is streaming; pauses PC mic
        self._pending_vision       = None    # (img_bytes, mime_type, question, angle) to inject after tool response
        self._vision_cam_active    = False   # True if camera was opened for vision -> auto-close after response
        self._vision_close_pending = False   # True after vision injected; next turn_complete closes camera
        self._vision_last_time     = 0.0     # monotonic time of last screen_process call (cooldown guard)
        self._vision_busy          = False   # True while a vision capture/inject cycle is in flight
        self._interrupted          = False   # True while draining audio after user interrupt
        self.ui.on_text_command   = self._on_text_command
        self.ui.on_gesture_action = self._on_gesture_action
        self.ui.on_remote_clicked = self._make_remote_key
        self.ui.on_interrupt      = self.interrupt
        self._turn_done_event: asyncio.Event | None = None
        self._dashboard     = None
        self._briefing_sent    = False          # morning briefing fires once per process
        self._sys_monitor      = SystemMonitor()  # persistent cooldown state
        self._proactive        = ProactiveEngine()
        self._last_user_speech = time.monotonic()  # updated on every user utterance
        self._session_log: list[str] = []          # conversation turns for end-of-session summary

        # ── Shutdown coordination ─────────────────────────────────────────
        self._exit_event = threading.Event()
        self._shutdown_watchdog_active = False   # True while the TaskGroup watchdog is running
        self._summary_lock = threading.Lock()    # makes summary persistence exactly-once

        # ── Reconnect retry tracking (F12-2) ─────────────────────────────
        self._conn_backoff = RECONNECT_BASE_BACKOFF
        self._conn_fail_signature: str | None = None   # signature of the previous failure
        self._conn_fail_repeat = 0                     # consecutive identical failures

        # ── Multi-provider AI Router ─────────────────────────────────────
        self._router = init_router()

        # ── New modular sub-systems (step 1) ───────────────────────────────
        self.config = AppConfig.load()
        # Share the SAME config object with the UI so the HUD settings panel
        # edits the live instance (in-memory TTS/LLM picks it up instantly).
        self.ui.attach_config(self.config)
        # If virtual_mouse_enabled is on AND gesture_control is enabled, arm
        # the feature now: it starts the gesture/camera pipeline so the
        # hand-tracking stream reaches the VirtualMachine.  When
        # gesture_control_enabled is False (default), the camera/GestureController
        # is never opened at boot — the user can still enable it manually
        # via the UI button or voice command.
        self._vm_feature_state = bool(
            getattr(self.config, "virtual_mouse_enabled", False)
            and getattr(self.config, "gesture_control_enabled", False)
        )
        _apply_vm_feature = getattr(self.ui, "set_virtual_mouse_enabled", None)
        if _apply_vm_feature is not None:
            _apply_vm_feature(self._vm_feature_state)
        self.history = ConversationHistory(max_turns=50)
        self.skills = SkillRegistry(config=self.config, history=self.history)
        self.pipeline = Pipeline(
            skills=self.skills,
            history=self.history,
            action_dispatcher=self._dispatch_intent_action,
        )

        # ── Local voice pipeline (wake word + push-to-talk) ─────────────────
        # Optional: only active when wake_word_enabled is set in config.yaml.
        # The wake-word listener runs continuously on its own thread at low
        # CPU; the full STT engine (Whisper/Vosk) is loaded and run only AFTER
        # a wake word (or the push-to-talk shortcut) triggers a listening turn.
        self._local_stt_engine = None
        self._local_stt_active = False
        self._local_listen_lock = threading.Lock()
        # ── Wake-word init/build state (Phase 19) ───────────────────────────
        # The listener is constructed on a daemon build thread (never on the
        # Qt UI thread or the asyncio loop) because the openwakeword/onnx
        # import + model load can block for tens of seconds when the ONNX
        # model is missing.  A generation counter discards builds superseded
        # by a newer restart; a settings signature prevents full rebuilds for
        # unrelated configuration changes.
        self._wake_lock = threading.Lock()
        self._wake_listener = None
        self._wake_generation = 0
        self._wake_build_thread: threading.Thread | None = None
        self._wake_signature: tuple | None = None
        # ── Mic send saturation tracking (Phase 19) ─────────────────────────
        # Bounded number of chunks with a pending loop callback; released by
        # the loop-side drain handler.  Only ever mutated from the audio
        # callback thread (acquire) and the loop (release) — both thread-safe
        # primitives; no asyncio queue is touched off the loop.
        self._mic_pending = threading.Semaphore(MIC_SEND_MAX_PENDING)
        self._mic_dropped = 0
        self._mic_drop_log_ts = 0.0
        self._barge_in_subscribed = False   # pipeline bus subscribed only once
        self._start_wake_word_listener()
        self.ui.set_push_to_talk_key(
            self.config.get_push_to_talk_key(), self._start_local_listen
        )

        # ── Barge-in (interrupt assistant mid-speech) ────────────────────────
        # Runs a low-latency VAD on the mic while SPEAKING.  The VAD thread
        # only emits on the pipeline EventBus; the handler runs on the asyncio
        # loop via _drain_buses, exactly like the state-change observers.
        self._setup_barge_in()

        # Hot-reload wake word / barge-in / TTS / LLM when the HUD settings
        # panel is applied.  The config bus is drained on the asyncio loop
        # (see _drain_buses), so this runs on a single safe thread.
        self.config.observe(self._on_runtime_config_changed)

        # ── Two-layer memory system ─────────────────────────────────────────
        # Reuses the existing conversation history as the short-term layer and
        # adds a SQLite-backed long-term store.  Writes are lock-guarded and
        # observer events are drained on the asyncio loop (see _drain_buses).
        self.memory = MemoryManager(
            db_path=BASE_DIR / "data" / "long_term_memory.db",
            history=self.history,
        )
        self._last_user_input: str = ""          # latest user turn, used as recall query
        self._memory_facts: list | None = None   # cached SQLite recall, refreshed on THINKING
        self.pipeline.sm.observe(self._refresh_memory_on_thinking)
        self._apply_startup_health()
        logger.info("JarvisLive initialised")

    def _apply_startup_health(self) -> None:
        """Surface startup diagnostic failures in the UI / state machine.

        Non-critical failures log a warning and the assistant keeps running in
        degraded mode.  Any critical failure transitions the StateMachine to
        ERROR; by default that also blocks the main loop (``startup_blocked``)
        so the user sees a clear error instead of a silent crash or hang.  If
        ``allow_degraded_start`` is enabled (env var or config.yaml), the loop
        still runs — the failed subsystems are visibly disabled and logged —
        and the UI tells the user how to restore the strict behaviour.
        """
        if not self.startup_health:
            return
        degraded = allow_degraded_start(self.config)
        for r in self.startup_health:
            if r.passed:
                continue
            severity = "CRITICAL" if r.is_critical else "WARNING"
            self.ui.write_log(f"{severity}: {r.name} — {r.message}")
            logger.warning(
                "Startup check failed: %s — %s", r.name, r.message,
                context={"check": r.name, "passed": False, "critical": r.is_critical},
            )
        if not critical_failures(self.startup_health):
            return
        self.ui.set_state("ERROR")
        self.pipeline.sm.transition(State.ERROR)
        if degraded:
            self.ui.write_log(
                "SYS: DEGRADED MODE — critical subsystems unavailable; "
                "the assistant will start anyway."
            )
            self.ui.write_log(
                "SYS: To block startup on these failures again, unset "
                "MARKL_ALLOW_DEGRADED_START or set allow_degraded_start: false "
                "in config.yaml."
            )
            logger.warning(
                "Starting in DEGRADED mode — critical subsystems unavailable.",
                context={
                    "failures": [r.name for r in critical_failures(self.startup_health)],
                    "override": "MARKL_ALLOW_DEGRADED_START",
                },
            )
            return
        self.startup_blocked = True
        self.ui.write_log("SYS: Critical startup failure — assistant paused.")
        self.ui.write_log(
            "SYS: To start anyway with these subsystems disabled, set "
            "MARKL_ALLOW_DEGRADED_START=1 (or allow_degraded_start: true in "
            "config.yaml)."
        )
        logger.critical(
            "Critical startup failure — entering ERROR state.",
            context={
                "critical": True,
                "override_hint": "MARKL_ALLOW_DEGRADED_START=1 or allow_degraded_start: true",
            },
        )

    def _make_remote_key(self):
        """Called from Qt main thread when user presses Remote Control.

        This button is the single explicit user action that may expose the
        dashboard to the LAN: failing the fail-closed enable checks (set
        password, HTTPS certs, bind test) keeps the listener on 127.0.0.1.
        """
        if self._dashboard is None:
            self.ui.write_log(
                "SYS: Dashboard unavailable. "
                "Run: pip install fastapi \"uvicorn[standard]\" cryptography"
            )
            return None
        try:
            ok = self._dashboard.set_lan_access(True)
        except Exception as e:
            logger.warning("LAN enable attempt failed: %s", e)
            ok = False
        if not ok:
            self.ui.write_log(
                "SYS: Remote control enable refused — dashboard password must "
                "be set and HTTPS certificates must exist (fail closed)."
            )
            return None
        # If the dashboard was already running on loopback, enabling LAN starts
        # a controlled listener rebind.  Never advertise a URL the listener
        # cannot actually serve (fail closed): wait for the real bind to land.
        if not self._dashboard.wait_bind(timeout=5.0):
            try:
                self._dashboard.set_lan_access(False)
            except Exception:
                pass
            self.ui.write_log(
                "SYS: Remote control could not be bound to the LAN interface — "
                "dashboard stays on localhost (fail closed)."
            )
            return None
        key    = self._dashboard.new_key()
        url    = self._dashboard.get_url()
        manual = self._dashboard.get_manual_url()
        return url, key, f"{url}/auto-login?key={key}", manual

    def _refresh_memory_on_thinking(self, old: State, new: State) -> None:
        """On each THINKING transition, precompute the long-term facts relevant
        to the last user utterance, for later prompt injection.  Runs on the
        asyncio loop via the sm bus drain."""
        if new is State.THINKING:
            self._memory_facts = self.memory.recall(
                query=self._last_user_input or "", limit=5,
            )

    def _on_text_command(self, text: str):
        # Exact-phrase shutdown (main chat input): handle locally BEFORE the
        # text reaches the model so the app actually exits instead of getting
        # a conversational "goodbye" reply.
        if self._is_shutdown_command(text):
            logger.info("Chat text shutdown: %r", text)
            self.ui.write_log("SYS: Shutdown requested.")
            self._request_shutdown()
            return
        if not self._loop or not self.session:
            return
        asyncio.run_coroutine_threadsafe(
            self.session.send_client_content(
                turns={"parts": [{"text": text}]},
                turn_complete=True
            ),
            self._loop
        )

    # ── Dashboard control callbacks (web → desktop parity) ─────────────────

    def _set_dashboard_mute(self, muted: bool | None = None) -> None:
        """Web-driven mute toggle. ``None`` toggles, otherwise sets explicitly."""
        if muted is None:
            self.ui.toggle_mute()
        elif muted and not self.ui.muted:
            self.ui.toggle_mute()
        elif not muted and self.ui.muted:
            self.ui.toggle_mute()

    def _set_dashboard_config(self, kwargs: dict) -> None:
        """Web-driven config update through the live AppConfig instance."""
        try:
            self.config.update(**kwargs)
        except Exception as e:
            logger.error("Dashboard config update failed: %s", e)

    def _send_dashboard_vision(self, payload: dict) -> None:
        """Inject a browser-captured image into the live Gemini session."""
        if not self._loop or not self.session:
            return
        img_b64 = (payload.get("image") or "").strip()
        mime    = (payload.get("mime") or "image/jpeg").strip()
        q       = (payload.get("question") or "What do you see?").strip()
        if not img_b64:
            return

        async def _inject():
            if not self.session:
                return
            try:
                await self.session.send_client_content(
                    turns={"parts": [
                        {"inline_data": {"mime_type": mime, "data": img_b64}},
                        {"text": q},
                    ]},
                    turn_complete=True,
                )
                self.ui.write_log("SYS: Web vision frame sent to Gemini.")
            except Exception as e:
                logger.warning("Dashboard vision send failed: %s", e)

        asyncio.run_coroutine_threadsafe(_inject(), self._loop)

    def _on_gesture_action(self, action_id: str, data: dict) -> str:
        """Dispatch a recognized gesture to an assistant action.

        Runs on the gesture worker thread (see ui.py `_on_gesture`).  The
        StateMachine transitions are lock-guarded and thread-safe; UI
        mutations (mute, HUD view cycle) go through thread-safe shims that
        queue onto the Qt main thread.  Returns a short note for the HUD
        flash / log, or "" when the action was not handled.
        """
        from core.vision.gesture_actions import dispatch_action
        return dispatch_action(
            action_id,
            {
                "sm":          self.pipeline.sm,
                "toggle_mute": self.ui.toggle_mute,
                "muted":       lambda: self.ui.muted,
                "cycle_view":  self.ui.cycle_hud_view,
                "open_settings": self.ui.open_hud_settings,
                "log":         self.ui.write_log,
            },
            data,
        )

    def _dispatch_intent_action(self, action_id: str, data: dict) -> str:
        """Execute an intent-router action id against the real handlers.

        Runs on the local voice / text worker thread, so it only touches
        thread-safe APIs: UI signal shims (``ui.toggle_mute``), lock-guarded
        StateMachine transitions, and OS-level actions.  Returns the spoken
        confirmation, or ``""`` when the action is not handled here (e.g.
        ``open_app`` is owned by ``OpenAppSkill`` and never reaches us).
        """
        try:
            if action_id in ("file_list", "file_create_file", "file_create_folder"):
                # Phase 17: deterministic filesystem fast-path.  The SAME
                # ActionGuard chokepoint as the LLM tool path authorizes the
                # (tool, exact args) pair first — these intents can only
                # express list / create_file / create_folder (lowest-risk
                # tier), and everything still fails closed.
                return self._run_local_file_intent(action_id, data)
            if action_id == "mute":
                if not self.ui.muted:
                    self.ui.toggle_mute()
                return "Okay, I am muted."
            if action_id == "unmute":
                if self.ui.muted:
                    self.ui.toggle_mute()
                return "Unmuted."
            if action_id == "volume_up":
                from actions.computer_settings import volume_up as _vol_up
                _vol_up()
                return "Volume up."
            if action_id == "volume_down":
                from actions.computer_settings import volume_down as _vol_down
                _vol_down()
                return "Volume down."
            if action_id == "sleep":
                if self.pipeline.sm.can_transition(State.SLEEP):
                    self.pipeline.sm.transition(State.SLEEP)
                    self.ui.set_state("SLEEPING")
                return "Going to sleep."
            if action_id == "stop_listening":
                self._request_shutdown()
                return "Stopped listening."
            if action_id == "close_app":
                from actions.computer_settings import close_app as _close_app
                _close_app()
                app_name = str((data or {}).get("app") or "").strip()
                return f"Closing {app_name}." if app_name else "Closing app."
            if action_id == "describe_capabilities":
                # Runtime capability summary — always reflects the live
                # skill/intent/gesture registries (never a canned list).
                from core.capabilities import describe_capabilities
                return describe_capabilities(
                    skills=self.skills,
                    intents=self.pipeline.intent_router,
                    gestures=getattr(self.ui, "_gesture_actions", None),
                )
            if action_id in ("virtual_mouse_on", "virtual_mouse_off"):
                # Voice path for the hand-tracking virtual mouse.  The primary
                # toggle is a held fist; this lets the user switch modes by voice.
                if self.ui.set_virtual_mouse(action_id == "virtual_mouse_on"):
                    return ("Virtual mouse on." if action_id == "virtual_mouse_on"
                            else "Virtual mouse off.")
                return ("Virtual mouse unavailable.")
        except Exception:
            logger.exception("Intent action %r failed", action_id)
            return ""
        return ""

    def _run_local_file_intent(self, action_id: str, data: dict) -> str:
        """Execute a deterministic file-list/create intent WITHOUT the LLM.

        Flow: intent router match -> ActionGuard authorize (same policy as
        model tool calls) -> actions.file_controller.  Runs on the local
        voice / text worker thread; a confirm-tier outcome opens the HUD
        confirmation dialog exactly like _execute_tool does.
        """
        from actions.file_controller import file_controller as _fc
        from core.action_guard import ActionDenied, authorize as _authorize

        data = dict(data or {})
        path = str(data.get("path") or "desktop")
        if action_id == "file_list":
            args = {"action": "list", "path": path}
        elif action_id == "file_create_file":
            name = str(data.get("file_name") or "").strip(" .!؟?،؛:")
            if not name:
                return ""
            args = {"action": "create_file", "path": path, "name": name,
                    "content": ""}
        elif action_id == "file_create_folder":
            name = str(data.get("folder_name") or "").strip(" .!؟?،؛:")
            if not name:
                return ""
            args = {"action": "create_folder", "path": path, "name": name}
        else:
            return ""
        try:
            _authorize(
                "file_controller", args,
                confirmer=lambda _rid, title, detail: (
                    getattr(self.ui.request_confirmation(title, detail),
                            "answer", None) is True
                ),
            )
        except ActionDenied as denied:
            logger.info("Local file intent denied: %s %s", action_id, denied)
            self.ui.write_log(f"SYS: blocked {args['action']} — {denied}")
            return "That file action was blocked by the safety policy."
        result = _fc(parameters=args, player=self.ui)
        return result or "Done."

    def _request_shutdown(self) -> None:
        """Request full shutdown from any thread.

        Mirrors the ``shutdown_jarvis`` tool (exit event + hard-exit watchdog)
        but is safe to call from the local voice / intent worker threads.  The
        session summary is persisted synchronously BEFORE the exit event is
        set — scheduling it onto the asyncio loop first would hit
        ``_save_session_summary``'s ``_exit_event`` guard (which exists to keep
        the reconnect path from double-saving) and silently drop the summary.
        """
        if self._exit_event.is_set():
            return
        self.ui.write_log("SYS: Shutdown requested.")
        self._persist_session_summary()
        self._exit_event.set()
        if not self._shutdown_watchdog_active:
            logger.error("Shutdown: watchdog not active -- forcing exit.")
            self._force_exit()
        else:
            _timer = threading.Timer(SHUTDOWN_HARD_TIMEOUT, self._force_exit)
            _timer.daemon = True
            _timer.start()

    def request_close_teardown(self) -> None:
        """Graceful shutdown request from the HUD window-close path (F12-1).

        Runs on the Qt GUI thread and never blocks it: no joins, no awaits, and
        no force-exits (the ``main()`` close hook owns the bounded wait for the
        runner thread).  Persists the session summary exactly once and sets
        ``_exit_event`` so ``run()`` unwinds through its own teardown
        ``finally`` (barge-in/wake stop, pipeline stop, LAN release), and
        pending reconnect attempts are cancelled by ``_await_reconnect_delay``
        and the session watchdog.  Safe to call repeatedly — the second and
        later calls are no-ops while the summary lock guarantees the summary
        (if one is due) is written exactly once.
        """
        if self._exit_event.is_set():
            return
        self._persist_session_summary()
        self._exit_event.set()

    def set_speaking(self, value: bool):
        with self._speaking_lock:
            self._is_speaking = value
        if value:
            self._play_stop.clear()  # allow a new response to play after any interrupt
            self.ui.set_state("SPEAKING")
            self.pipeline.sm.transition(State.SPEAKING)
            if self._barge_in is not None:
                self._barge_in.set_enabled(True)
        else:
            if self._barge_in is not None:
                self._barge_in.set_enabled(False)
            if not self.ui.muted:
                self.ui.set_state("LISTENING")
                self.pipeline.sm.transition(State.LISTENING)

    def interrupt(self, reason: str = "ui") -> None:
        """Stop JARVIS mid-speech: stop playback, drain queued audio, open mic.

        *reason* is one of ``"ui"`` (interrupt button) or ``"barge-in"``.
        """
        self._interrupted = True

        # 1. Drop audio still queued for the raw playback worker.
        self._play_stop.set()
        pq = getattr(self, "_play_queue", None)
        if pq is not None:
            drained = 0
            while True:
                try:
                    pq.get_nowait()
                    drained += 1
                except Exception:
                    break
            if drained:
                logger.info("Interrupt(%s): %d playback chunks discarded", reason, drained)

        # 2. Abort the currently-blocked stream.write() for an immediate stop.
        stream = self._play_stream_holder.get("stream")
        if stream is not None:
            try:
                stream.abort()
            except Exception:
                pass

        # 3. Drop audio still queued for the model output.  This touches
        #    asyncio primitives (audio_in_queue, _turn_done_event) which are
        #    NOT thread-safe.  The UI interrupt button calls us on the Qt GUI
        #    thread, so hop onto the asyncio loop when we are not already on
        #    it (barge-in is drained on the loop, so it runs inline).
        loop = self._loop
        if loop is not None and loop.is_running():
            try:
                on_loop = asyncio.get_running_loop() is loop
            except RuntimeError:
                on_loop = False
            if on_loop:
                self._drain_interrupt_async()
            else:
                loop.call_soon_threadsafe(self._drain_interrupt_async)

        # 4. Local TTS (wake-word / push-to-talk path) must stop too.
        player = self._local_player
        if player is not None:
            try:
                player.stop()
            except Exception:
                pass

        self.set_speaking(False)
        self.ui.write_log(f"SYS: Interrupted ({reason}) -- listening...")

    def _drain_interrupt_async(self) -> None:
        """Drop queued model audio and reset the turn-done flag.

        Runs on the asyncio loop — inline when ``interrupt()`` is called from
        the loop, via ``call_soon_threadsafe`` when called from the Qt GUI
        thread — because it touches non-thread-safe asyncio primitives.
        """
        q = self.audio_in_queue
        if q is not None:
            drained = 0
            while True:
                try:
                    q.get_nowait()
                    drained += 1
                except Exception:
                    break
            if drained:
                logger.info("Interrupt: %d model audio chunks discarded", drained)
        if self._turn_done_event:
            self._turn_done_event.clear()

    def _setup_barge_in(self):
        """Build + start the VAD barge-in detector (config-gated)."""
        if not self.config.is_barge_in_enabled():
            self.ui.write_log("SYS: Barge-in disabled (config).")
            return
        try:
            from core.voice.barge_in import BargeInDetector
        except Exception as e:
            self.ui.write_log(f"SYS: Barge-in unavailable: {e}")
            return
        self._barge_in = BargeInDetector(
            callback=self._on_barge_in_detected,
            debounce_ms=self.config.get_barge_in_debounce(),
        )
        # Handler runs on the asyncio loop via _drain_buses (main-thread-safe).
        # Subscribe only once — _setup_barge_in is called again on config reloads.
        if not self._barge_in_subscribed:
            self.pipeline.bus.subscribe("barge:in", lambda _: self._handle_barge_in())
            self._barge_in_subscribed = True
        self._barge_in.start()
        self.ui.write_log(
            f"SYS: Barge-in active (VAD, {self.config.get_barge_in_debounce()} ms debounce)."
        )

    def _on_barge_in_detected(self):
        """Called from the VAD thread — hop onto the asyncio loop through the
        pipeline EventBus instead of touching state from the wrong thread."""
        self.pipeline.bus.emit("barge:in", None)

    def _handle_barge_in(self):
        """Runs on the asyncio loop (pipeline bus drain)."""
        if self.pipeline.sm.state is not State.SPEAKING:
            logger.info(
                "Barge-in ignored (state=%s).", self.pipeline.sm.state.value
            )
            return
        logger.info("Barge-in detected -- interrupting.")
        self.interrupt(reason="barge-in")

    # ── Hot reload from the HUD settings panel ─────────────────────────────

    def _on_runtime_config_changed(self, _cfg=None):
        """Runs on the asyncio loop (config bus is drained in _drain_buses).

        Re-arms the always-on voice listeners so wake-word / barge-in edits
        apply live.  TTS and LLM settings are read on demand at call time and
        need no re-arming.  An assistant-name change refreshes the identity
        (prompt on next connect) and every name-bearing UI element."""
        try:
            new_name = get_assistant_name()
            if new_name != self._asst_name:
                self._asst_name = new_name
                _apply_name = getattr(self.ui, "set_assistant_name", None)
                if _apply_name is not None:
                    _apply_name(new_name)
        except Exception as e:
            logger.warning("Assistant-name reload failed: %s", e)
        try:
            # Only rebuild the wake listener when wake-word settings actually
            # changed (Phase 19).  HUD theme/accent saves used to re-run the
            # (previously blocking) listener init for every config event.
            if self._wake_settings_signature() != self._wake_signature:
                self._restart_wake_listener()
        except Exception as e:
            logger.warning("Wake listener reload failed: %s", e)
        try:
            self._restart_barge_in()
        except Exception as e:
            logger.warning("Barge-in reload failed: %s", e)
        try:
            # Same gate as the boot path (main.py __init__): the camera must
            # NEVER auto-start on a plain virtual_mouse_enabled toggle —
            # gesture_control_enabled has to be on too.  Without this AND,
            # ANY config save (name change, TTS tweak, ...) queued a
            # config:changed event that silently re-armed the camera.
            vm_enabled = bool(
                getattr(self.config, "virtual_mouse_enabled", False)
                and getattr(self.config, "gesture_control_enabled", False)
            )
            if vm_enabled != self._vm_feature_state:
                self._vm_feature_state = vm_enabled
                # Thread-safe: routes to the Qt main thread; starts/stops the
                # gesture/camera pipeline so toggling the feature in the HUD
                # settings actually opens/closes the camera feed.
                _apply_vm_feature = getattr(self.ui, "set_virtual_mouse_enabled", None)
                if _apply_vm_feature is not None:
                    _apply_vm_feature(vm_enabled)
        except Exception as e:
            logger.warning("Virtual mouse feature reload failed: %s", e)

    def _wake_settings_signature(self) -> tuple:
        """Snapshot of the settings that define the wake-word listener.

        Comparing this against ``_wake_signature`` lets the config-reload
        handler skip the rebuild for unrelated changes (theme, TTS, LLM, ...).
        """
        cfg = self.config
        return (
            bool(cfg.is_wake_word_enabled()),
            tuple(cfg.get_wake_words()),
            float(cfg.get_wake_sensitivity()),
        )

    def _restart_wake_listener(self):
        """Rebuild the wake listener from the live config — off-thread.

        ``_start_wake_word_listener`` stops any current listener, records the
        new settings signature and spawns the (non-blocking) build, so this is
        all it has to do.
        """
        self._start_wake_word_listener()

    def _restart_barge_in(self):
        if self._barge_in is not None:
            try:
                self._barge_in.stop()
            except Exception:
                pass
            self._barge_in = None
        self._setup_barge_in()

    def speak(self, text: str):
        if not self._loop or not self.session:
            return
        asyncio.run_coroutine_threadsafe(
            self.session.send_client_content(
                turns={"parts": [{"text": text}]},
                turn_complete=True
            ),
            self._loop
        )

    def speak_error(self, tool_name: str, error: str):
        short = str(error)[:120]
        self.ui.write_log(f"ERR: {tool_name} -- {short}")
        self.speak(f"Sir, {tool_name} encountered an error. {short}")

    # ── Local wake word + push-to-talk ──────────────────────────────────────

    def _start_wake_word_listener(self):
        """Start the always-on wake word thread (config-gated).

        The listener is built on a daemon ``wake-word-init`` thread instead of
        the calling thread (Phase 19): constructing ``WakeWordListener``
        imports openwakeword/onnxruntime and runs the ONNX model load, which
        blocks for tens of seconds when the model is unavailable.  That must
        never stall the Qt UI thread (boot path) or the asyncio event loop
        (config-reload path).  A generation counter discards builds that were
        superseded by a newer restart while they were still running.
        """
        settings = self._wake_settings_signature()
        enabled = self.config.is_wake_word_enabled()
        with self._wake_lock:
            self._wake_signature = settings
            old = self._wake_listener
            self._wake_listener = None
            # Bump on every (re)start, disable included: an in-flight build
            # must see a stale generation and discard itself even when the
            # new state is "disabled" (no replacement build is spawned).
            self._wake_generation += 1
            generation = self._wake_generation
        if old is not None:
            try:
                old.stop()
            except Exception:
                logger.exception("Wake-word listener stop failed")
        if not enabled:
            return
        wake_words = self.config.get_wake_words()
        sensitivity = self.config.get_wake_sensitivity()
        ptt_key = self.config.get_push_to_talk_key()
        with self._wake_lock:
            self._wake_build_thread = threading.Thread(
                target=self._wake_build_worker,
                args=(generation, wake_words, sensitivity, ptt_key),
                name="wake-word-init",
                daemon=True,
            )
            self._wake_build_thread.start()

    def _wake_build_worker(self, generation: int, wake_words, sensitivity: float,
                           ptt_key: str):
        """Build + start the wake-word listener off the caller's thread.

        Runs on the ``wake-word-init`` daemon thread.  This is where the heavy
        work lives (openwakeword import, ONNX model load, engine
        construction).  The generation guard drops the result when a newer
        build superseded this one; ``_exit_event`` drops it when the app is
        shutting down.
        """
        try:
            from core.voice.wake_word import WakeWordListener  # noqa: PLC0415
        except Exception as e:
            self.ui.write_log(f"SYS: Wake word unavailable: {e}")
            return
        try:
            listener = WakeWordListener(
                callback=self._on_wake_word_detected,
                wake_word=wake_words,
                sensitivity=sensitivity,
            )
        except Exception as e:
            logger.exception("Wake-word listener build failed")
            self.ui.write_log(f"SYS: Wake word unavailable: {e}")
            return
        if not listener.available:
            self.ui.write_log(
                f"SYS: Wake word disabled — {listener.unavailable_reason}"
            )
            return
        with self._wake_lock:
            if (
                generation != self._wake_generation
                or self._exit_event.is_set()
            ):
                return   # superseded by a newer build / shutdown — discard
            self._wake_listener = listener
        listener.start()
        try:
            self.ui.write_log(
                f"SYS: Wake word active — say '{listener.wake_word}'. "
                f"Push-to-talk: {ptt_key}."
            )
        except Exception:
            logger.exception("Wake-word start log failed")

    def _on_wake_word_detected(self):
        """Called from the wake-word thread.  Listener keeps running even when
        MUTED, but no state transition happens while muted."""
        if self.ui.muted:
            logger.info("Wake word heard while MUTED — ignoring.")
            return
        if self._local_stt_active:
            return
        st = self.pipeline.sm.state
        if st in (State.THINKING, State.SPEAKING, State.READING_NEWS, State.ERROR):
            logger.info("Wake word heard while busy (%s) — ignoring.", st.value)
            return
        self.ui.write_log("SYS: Wake word heard.")
        self._start_local_listen()

    def _start_local_listen(self):
        """Push-to-talk fallback and wake-word entry point: SLEEP → LISTENING,
        then run a one-shot local STT capture on a worker thread."""
        if self.ui.muted:
            self.ui.write_log("SYS: Microphone muted — cannot listen.")
            return
        with self._speaking_lock:
            speaking = self._is_speaking
        if speaking:
            self.ui.write_log("SYS: Busy speaking — cannot listen now.")
            return
        with self._local_listen_lock:
            if self._local_stt_active:
                return
            self._local_stt_active = True
        self.ui.set_state("LISTENING")
        self.pipeline.sm.transition(State.LISTENING)
        threading.Thread(target=self._local_listen_worker, daemon=True).start()

    def _local_listen_worker(self):
        from core.voice.stt_listener import STTListener
        try:
            engine = self._get_local_stt_engine()
        except Exception as e:
            self.ui.write_log(f"ERR: Local STT unavailable — {e}")
            self._finish_local_turn()
            return
        listener = STTListener(engine=engine)
        listener.listen(
            on_result=self._handle_local_transcript,
            on_error=lambda err: self.ui.write_log(f"ERR: {err}"),
        )
        self._finish_local_turn()

    def _finish_local_turn(self):
        # Wake-word mode: after a turn, go back to SLEEP so the mic is not
        # transcribing continuously.
        with self._local_listen_lock:
            self._local_stt_active = False
        st = self.pipeline.sm.state
        if st is State.LISTENING and self.pipeline.sm.can_transition(State.SLEEP):
            if self._interrupted:
                # A barge-in happened while the spoken reply was playing —
                # keep listening so the user's interruption is captured
                # instead of dropping straight back to SLEEP.
                self._interrupted = False
                logger.info("Local barge-in: staying in LISTENING to capture interruption.")
                with self._local_listen_lock:
                    self._local_stt_active = True
                threading.Thread(target=self._local_listen_worker, daemon=True).start()
            else:
                self.pipeline.sm.transition(State.SLEEP)
                self.ui.set_state("SLEEPING")

    def _handle_local_transcript(self, text: str):
        from core import perf as _perf          # Phase 16 latency instrumentation
        text = (text or "").strip()
        if not text:
            self.ui.write_log("SYS: Nothing heard.")
            return
        # Exact-phrase shutdown (wake word / push-to-talk voice): handled
        # locally so a clear phrase exits the app instead of hitting the
        # local LLM pipeline as a normal query.
        if self._is_shutdown_command(text):
            logger.info("Local voice shutdown: %r", text)
            self.ui.write_log("SYS: Shutdown requested.")
            self._request_shutdown()
            return
        self.ui.write_log(f"You: {text}")
        self.history.add_user(text)
        self._last_user_input = text
        _perf.begin("local_command")
        try:
            reply = self.pipeline.process_input(text)
        except Exception as e:
            _perf.cancel()
            logger.exception("Local voice pipeline error")
            self.ui.write_log(f"ERR: {e}")
            return
        if reply and not self.ui.muted:
            self._speak_local(reply)
        else:
            _perf.finish()

    def _speak_local(self, text: str):
        from core import perf as _perf
        from core.tts import create_tts_player
        player = self._local_tts_player
        if player is None or self._tts_player_key != (
            self.config.tts_engine, self.config.tts_voice,
            float(self.config.tts_speed),
        ):
            # Rebuild the engine only when the TTS settings changed; reusing a
            # warm player avoids re-initialising Ollama/Kokoro-class engines
            # (model load + JIT warmup) on every single utterance.
            player = create_tts_player({
                "tts_engine": self.config.tts_engine,
                "tts_voice": self.config.tts_voice,
                "tts_speed": self.config.tts_speed,
                "elevenlabs_api_key": _get_optional_key("elevenlabs_api_key"),
            })
            self._local_tts_player = player
            self._tts_player_key = (
                self.config.tts_engine, self.config.tts_voice,
                float(self.config.tts_speed),
            )
        self.ui.write_log(f"{self._asst_name}: {text}")
        if self.pipeline.sm.can_transition(State.SPEAKING):
            self.pipeline.sm.transition(State.SPEAKING)
        self.ui.set_state("SPEAKING")
        if self._barge_in is not None:
            self._barge_in.set_enabled(True)
        self._local_player = player
        _perf.begin_stage("tts")
        try:
            player.speak(text)
        except Exception as e:
            logger.error("Local TTS failed: %s", e)
            self.ui.write_log(f"ERR: TTS failed — {e}")
        finally:
            _perf.stage("tts")
            if self._local_player is player:
                self._local_player = None
            if self._barge_in is not None:
                self._barge_in.set_enabled(False)
            _perf.finish()

    def _get_local_stt_engine(self):
        """Lazily build the local STT engine (Whisper/Vosk) — loaded only
        after a wake word triggers, never at startup."""
        if self._local_stt_engine is not None:
            return self._local_stt_engine
        engine_name = (self.config.stt_engine or "whisper").lower()
        try:
            if engine_name == "vosk":
                from core.stt import VoskSTT
                self._local_stt_engine = VoskSTT(language=self.config.stt_language)
            else:
                from core.stt import WhisperSTT
                self._local_stt_engine = WhisperSTT(
                    model_name=self.config.stt_model,
                    language=self.config.stt_language,
                )
        except ImportError as e:
            raise RuntimeError(
                f"Local STT engine '{engine_name}' is not installed — "
                "run: pip install -r requirements-voice.txt"
            ) from e
        return self._local_stt_engine

    def _build_config(self) -> types.LiveConnectConfig:
        from datetime import datetime

        self._asst_name = get_assistant_name()
        _user_name = get_user_name()

        memory     = load_memory()
        mem_str    = format_memory_for_prompt(memory)
        sys_prompt = _load_system_prompt()

        now      = datetime.now()
        time_str = now.strftime("%A, %B %d, %Y -- %I:%M %p")
        time_ctx = (
            f"[CURRENT DATE & TIME]\n"
            f"Right now it is: {time_str}\n"
            f"Use this to calculate exact times for reminders.\n\n"
        )

        # Identity injection -- overrides any hardcoded name in prompt.txt
        _addr = (f"ADDRESS: Always call the user '{_user_name}'."
                 if _user_name
                 else "ADDRESS: When speaking Turkish -> always say \"efendim\". "
                      "When speaking English -> say \"sir\". Never mix languages.")
        identity_ctx = (
            f"[IDENTITY]\n"
            f"Your name is {self._asst_name}. "
            f"Always refer to yourself as {self._asst_name}.\n"
            f"{_addr}\n\n"
        )

        parts = [time_ctx, identity_ctx]
        if mem_str:
            parts.append(mem_str)
        # SQLite-only facts not already covered by the legacy block above.
        # Appended only when they add something the JSON shape cannot express
        # (e.g. routines), so the same fact never appears in both blocks.
        facts = self._memory_facts
        if facts is None:
            facts = self.memory.recall(
                query=self._last_user_input or "", limit=5,
            )
        mem_extra = self.memory.extras_for_prompt(facts, mem_str)
        if mem_extra:
            parts.append(mem_extra)
        parts.append(sys_prompt)

        return types.LiveConnectConfig(
            response_modalities=["AUDIO"],
            output_audio_transcription={},
            input_audio_transcription={},
            system_instruction="\n".join(parts),
            tools=[{"function_declarations": TOOL_DECLARATIONS}],
            session_resumption=None,
            speech_config=types.SpeechConfig(
                voice_config=types.VoiceConfig(
                    prebuilt_voice_config=types.PrebuiltVoiceConfig(
                        voice_name="Charon"
                    )
                )
            ),
        )

    async def _execute_tool(self, fc) -> types.FunctionResponse:
        name = fc.name
        args = dict(fc.args or {})

        logger.info("Tool call: %s  %s", name, args)
        self.ui.set_state("THINKING")
        self.pipeline.sm.transition(State.THINKING)

        if self._dashboard:
            asyncio.create_task(self._dashboard.broadcast({
                "type": "tool_call", "name": name, "state": "start",
                "args": {k: v for k, v in list(args.items())[:3]},
                "ts": datetime.now().isoformat(),
            }))

        # Consequential-action authorization (central policy, §4 grid):
        # delete/overwrite/external/system/driving actions need explicit user
        # confirmation at the HUD; LLM text or STT alone can never authorize.
        from core import perf as _perf          # Phase 16 latency instrumentation
        from core.action_guard import ActionDenied, authorize as _authorize
        _perf.begin(name)
        _perf.begin_stage("guard")
        try:
            _authorize(
                name, args,
                confirmer=lambda _rid, title, detail: (
                    getattr(self.ui.request_confirmation(title, detail),
                            "answer", None) is True
                ),
            )
        except ActionDenied as denied:
            _perf.stage("guard")
            _perf.finish("denied")
            logger.warning("Guard denied %s: %s", name, denied)
            self.ui.write_log(f"SYS: blocked {name} — {denied}")
            if not self.ui.muted:
                self.ui.set_state("LISTENING")
                self.pipeline.sm.transition(State.LISTENING)
            return types.FunctionResponse(
                id=fc.id, name=name,
                response={"result": "Action not performed — cancelled by safety policy."}
            )
        _perf.stage("guard")

        if name == "save_memory":
            category = args.get("category", "notes")
            key      = args.get("key", "")
            value    = args.get("value", "")
            if key and value:
                update_memory({category: {key: {"value": value}}})
                logger.info("Memory saved: %s/%s = %s", category, key, value)
                # Mirror into the SQLite store (deduped via CATEGORY_ALIASES)
                # so recall/heuristics share the fact without a second row.
                self.memory.remember(f"{key}: {value}", category)
            if not self.ui.muted:
                self.ui.set_state("LISTENING")
                self.pipeline.sm.transition(State.LISTENING)
            return types.FunctionResponse(
                id=fc.id, name=name,
                response={"result": "ok", "silent": True}
            )

        loop   = asyncio.get_event_loop()
        result = "Done."

        _perf.begin_stage("execute")
        try:
            if name == "open_app":
                r = await loop.run_in_executor(None, lambda: open_app(parameters=args, response=None, player=self.ui))
                result = r or f"Opened {args.get('app_name')}."

            elif name == "weather_report":
                r = await loop.run_in_executor(None, lambda: weather_action(parameters=args, player=self.ui))
                result = r or "Weather delivered."

            elif name == "browser_control":
                r = await loop.run_in_executor(None, lambda: browser_control(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "file_controller":
                r = await loop.run_in_executor(None, lambda: file_controller(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "send_message":
                r = await loop.run_in_executor(None, lambda: send_message(parameters=args, response=None, player=self.ui, session_memory=None))
                result = r or f"Message sent to {args.get('receiver')}."

            elif name == "reminder":
                r = await loop.run_in_executor(None, lambda: reminder(parameters=args, response=None, player=self.ui))
                result = r or "Reminder set."

            elif name == "youtube_video":
                r = await loop.run_in_executor(None, lambda: youtube_video(parameters=args, response=None, player=self.ui))
                result = r or "Done."

            elif name == "screen_process":
                import time as _t_mod
                _now = _t_mod.monotonic()
                _cooldown = 4.0  # seconds -- covers echo window after speaking ends
                if self._vision_busy or (_now - self._vision_last_time) < _cooldown:
                    _wait = max(0, _cooldown - (_now - self._vision_last_time))
                    logger.info("Vision cooldown active (%0.1fs remaining) -- ignoring duplicate call", _wait)
                    result = "Vision is still processing the previous request. I will not call this again."
                else:
                    self._vision_busy      = True
                    self._vision_last_time = _now
                    angle     = args.get("angle", "screen").lower()
                    user_text = args.get("text", "What do you see?")
                    if angle == "camera":
                        img_b, mime_t = await loop.run_in_executor(None, _capture_camera)
                        self.ui.start_camera_stream()
                        self._vision_cam_active = True
                        logger.info("Vision camera: %d bytes", len(img_b))
                        _stall = "camera"
                    else:
                        img_b, mime_t = await loop.run_in_executor(None, _capture_screen)
                        logger.info("Vision screen: %d bytes", len(img_b))
                        _stall = "screen"
                    self._pending_vision = (img_b, mime_t, user_text, angle)
                    result = (
                        f"[VISION_ACTIVE] {_stall.capitalize()} captured. "
                        f"Immediately say ONE short natural sentence in the user's own language, "
                        f"telling them you are looking at their {_stall} right now. "
                        f"Do NOT describe or guess content -- the actual image arrives in the NEXT message."
                    )

            elif name == "close_camera":
                self.ui.stop_camera_stream()
                result = "Camera closed."

            elif name == "computer_settings":
                r = await loop.run_in_executor(None, lambda: computer_settings(parameters=args, response=None, player=self.ui))
                if r == "__OPEN_JARVIS_SETTINGS__":
                    # Intent detector recognised a generic 'open settings' request
                    # targeting JARVIS itself — open the in-app panel.
                    ok = await loop.run_in_executor(None, self.ui.open_settings)
                    result = "Settings panel opened." if ok else "Failed to open settings panel."
                else:
                    result = r or "Done."

            elif name == "open_jarvis_settings":
                # Cross-thread dispatch: the overlay must open on the PyQt6 main
                # thread. open_settings() emits a queued signal on the UI and waits
                # for a confirmation that the overlay was actually shown.
                ok = await loop.run_in_executor(None, self.ui.open_settings)
                result = "Settings panel opened." if ok else "Failed to open settings panel."

            elif name == "desktop_control":
                r = await loop.run_in_executor(None, lambda: desktop_control(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "code_helper":
                r = await loop.run_in_executor(None, lambda: code_helper(parameters=args, player=self.ui, speak=self.speak))
                result = r or "Done."

            elif name == "dev_agent":
                r = await loop.run_in_executor(None, lambda: dev_agent(parameters=args, player=self.ui, speak=self.speak))
                result = r or "Done."

            elif name == "web_search":
                r = await loop.run_in_executor(None, lambda: web_search_action(parameters=args, player=self.ui))
                result = r or "Done."
                # Mirror results to the on-screen content panel
                _mode = args.get("mode", "search")
                if r and not r.startswith("No results") and not r.startswith("Search failed"):
                    _query = args.get("query") or ", ".join(args.get("items", []))
                    _label = f"{_mode.upper()} -- {_query[:38]}" if _query else _mode.upper()
                    self.ui.show_content(_label, r)
            elif name == "file_processor":
                if not args.get("file_path") and self.ui.current_file:
                    args["file_path"] = self.ui.current_file
                r = await loop.run_in_executor(
                    None,
                    lambda: file_processor(parameters=args, player=self.ui, speak=self.speak)
                )
                result = r or "Done."

            elif name == "computer_control":
                r = await loop.run_in_executor(None, lambda: computer_control(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "game_updater":
                r = await loop.run_in_executor(None, lambda: game_updater(parameters=args, player=self.ui, speak=self.speak))
                result = r or "Done."

            elif name == "flight_finder":
                r = await loop.run_in_executor(None, lambda: flight_finder(parameters=args, player=self.ui))
                result = r or "Done."

            elif name == "system_status":
                r = await loop.run_in_executor(None, get_system_status)
                result = str(r)

            elif name == "manage_monitor":
                action = args.get("action", "").lower().strip()
                topic  = args.get("topic", "").strip()
                if action == "add" and topic:
                    result = await asyncio.to_thread(add_monitor, topic)
                elif action == "remove" and topic:
                    result = await asyncio.to_thread(remove_monitor, topic)
                elif action == "list":
                    topics = await asyncio.to_thread(list_monitors)
                    result = ("Monitoring: " + ", ".join(topics)) if topics else "No topics are being monitored."
                else:
                    result = "Specify action (add/remove/list) and a topic."

            elif name == "generate_presentation":
                r = await loop.run_in_executor(
                    None,
                    lambda: creative_tool(
                        {"action": "generate_presentation", **args},
                        player=self.ui, speak=self.speak,
                    )
                )
                result = r or "Done."

            elif name == "canva_create":
                r = await loop.run_in_executor(
                    None,
                    lambda: creative_tool(
                        {"action": "canva_create", **args},
                        player=self.ui, speak=self.speak,
                    )
                )
                result = r or "Done."

            else:
                result = f"Unknown tool: {name}"

        except Exception as e:
            result = f"Tool '{name}' failed: {e}"
            traceback.print_exc()
            self.speak_error(name, e)
            self.pipeline.sm.transition(State.ERROR)
        _perf.stage("execute")

        if not self.ui.muted:
            self.ui.set_state("LISTENING")
            self.pipeline.sm.transition(State.LISTENING)

        result_str = str(result)
        if result_str.startswith("Unknown") or re.search(r"Unknown\b.*\baction\b", result_str):
            logger.warning(
                "Tool result: %s -> %s (action=%s, file=%s)",
                name, result_str[:80], args.get("action"), args.get("file_path"),
            )
        else:
            logger.info("Tool result: %s -> %s", name, result_str[:80])
        if self._dashboard:
            asyncio.create_task(self._dashboard.broadcast({
                "type": "tool_call", "name": name, "state": "done",
                "result": result_str[:200],
                "ts": datetime.now().isoformat(),
            }))
        _perf.finish()
        return types.FunctionResponse(
            id=fc.id, name=name,
            response={"result": result}
        )

    async def _send_realtime(self):
        while True:
            msg = await self.out_queue.get()
            await self.session.send_realtime_input(media=msg)

    # ── Mic send saturation handling (Phase 19) ─────────────────────────────

    def _schedule_mic_chunk(self, msg: dict) -> bool:
        """Schedule one mic chunk for the realtime send path — audio thread.

        Keeps a bounded number of chunks with a pending loop callback
        (``MIC_SEND_MAX_PENDING``) so an event-loop stall cannot pile up
        thousands of scheduled handlers.  When the budget is exhausted the
        fresh chunk is dropped (nothing scheduled) — once the loop resumes the
        queued chunks drain normally, so the newest audio from that point on
        is what the model sees.  No asyncio object is touched here; the loop
        is only asked to run ``_drain_mic_chunk`` on itself.

        Returns ``True`` when the chunk was scheduled, ``False`` when dropped.
        """
        loop = self._loop
        if loop is None or not loop.is_running():
            return False
        if not self._mic_pending.acquire(blocking=False):
            return False
        try:
            loop.call_soon_threadsafe(self._drain_mic_chunk, msg)
        except Exception:
            self._mic_pending.release()
            return False
        return True

    def _drain_mic_chunk(self, msg: dict) -> None:
        """Runs on the asyncio loop: hand one mic chunk to the send queue.

        Drops the chunk instead of raising when ``out_queue`` is saturated
        (the old ``call_soon_threadsafe(self.out_queue.put_nowait, ...)`` blew
        up inside every scheduled callback and flooded the log with asyncio
        QueueFull tracebacks — Phase 19 finding).  The pending-callback budget
        is released in every case so the audio thread never starves.
        """
        try:
            q = self.out_queue
            if q is not None:
                try:
                    q.put_nowait(msg)
                except asyncio.QueueFull:
                    self._log_mic_drop()
        finally:
            self._mic_pending.release()

    def _log_mic_drop(self) -> None:
        """Rate-limited saturation warning (runs on the asyncio loop)."""
        self._mic_dropped += 1
        now = time.monotonic()
        if now - self._mic_drop_log_ts >= MIC_DROP_LOG_INTERVAL:
            self._mic_drop_log_ts = now
            logger.warning(
                "Mic send queue saturated — dropped %d chunk(s).",
                self._mic_dropped,
            )
            self._mic_dropped = 0

    async def _listen_audio(self):
        logger.info("Mic started")

        def callback(indata, frames, time_info, status):
            with self._speaking_lock:
                jarvis_speaking = self._is_speaking
            # While a local wake-word/PTT capture is running, don't also feed
            # the same audio to the Gemini session (avoids double-processing).
            if (
                not jarvis_speaking
                and not self.ui.muted
                and not self._phone_active
                and not self._local_stt_active
            ):
                data = indata.tobytes()
                self.ui.push_amplitude(_rms_int16(data))
                self._schedule_mic_chunk({"data": data, "mime_type": "audio/pcm"})

        try:
            with sd.InputStream(
                samplerate=SEND_SAMPLE_RATE,
                channels=CHANNELS,
                dtype="int16",
                blocksize=CHUNK_SIZE,
                callback=callback,
            ):
                logger.info("Mic stream open")
                while True:
                    await asyncio.sleep(0.1)
        except Exception as e:
            logger.error("Mic: %s", e)
            raise

    async def _receive_audio(self):
        logger.info("Recv started")
        out_buf, in_buf = [], []

        try:
            while True:
                async for response in self.session.receive():

                    if response.data:
                        if self._interrupted:
                            pass  # discard: interrupted
                        else:
                            if self._turn_done_event and self._turn_done_event.is_set():
                                self._turn_done_event.clear()
                            # Split into ~50 ms chunks so interrupt() stops audio within 50 ms
                            _audio_data = response.data
                            _SLICE = 2400
                            for _i in range(0, len(_audio_data), _SLICE):
                                chunk = _audio_data[_i : _i + _SLICE]
                                self.audio_in_queue.put_nowait(chunk)
                                if self._dashboard:
                                    try:
                                        self._dashboard._phone_audio_out_queue.put_nowait(chunk)
                                    except asyncio.QueueFull:
                                        pass

                    if response.server_content:
                        sc = response.server_content

                        if sc.output_transcription and sc.output_transcription.text:
                            txt = _clean_transcript(sc.output_transcription.text)
                            if txt and txt != (out_buf[-1] if out_buf else ""):
                                out_buf.append(txt)

                        if sc.input_transcription and sc.input_transcription.text:
                            txt = _clean_transcript(sc.input_transcription.text)
                            if txt:
                                in_buf.append(txt)
                                self._last_user_speech = time.monotonic()

                        if sc.turn_complete:
                            if self._turn_done_event:
                                self._turn_done_event.set()

                            if self._interrupted:
                                self._interrupted = False
                                in_buf  = []
                                out_buf = []
                                continue

                            full_in = " ".join(in_buf).strip()
                            if full_in and self._is_shutdown_command(full_in):
                                # Exact-phrase shutdown (Gemini Live voice):
                                # exit locally instead of asking the model,
                                # which no longer has a shutdown tool.
                                logger.info("Voice shutdown: %r", full_in)
                                self.ui.write_log("SYS: Shutdown requested.")
                                self._request_shutdown()
                                in_buf = []
                                # Do NOT continue conversational handling
                                # (memory/session-log/dashboard echo) for a
                                # turn that is closing the application.
                                continue
                            if full_in:
                                self.ui.write_log(f"You: {full_in}")
                                self._session_log.append(f"User: {full_in}")
                                self.history.add_user(full_in)
                                # Lightweight heuristic (no LLM call): store
                                # anything that looks like a durable fact.
                                self._last_user_input = full_in
                                self.memory.process_turn(full_in)
                                if self._dashboard:
                                    asyncio.create_task(self._dashboard.broadcast({
                                        "type": "log", "speaker": "user",
                                        "text": full_in,
                                        "ts": datetime.now().isoformat(),
                                    }))
                            in_buf = []

                            full_out = " ".join(out_buf).strip()
                            if full_out:
                                self.ui.write_log(f"{self._asst_name}: {full_out}")
                                self._session_log.append(f"{self._asst_name}: {full_out}")
                                self.history.add_assistant(full_out)
                                if self._dashboard:
                                    asyncio.create_task(self._dashboard.broadcast({
                                        "type": "log", "speaker": "jarvis",
                                        "text": full_out,
                                        "ts": datetime.now().isoformat(),
                                    }))
                            out_buf = []

                            if self._pending_vision and self.session:
                                import base64 as _b64
                                img_b, mime_t, question, angle = self._pending_vision
                                self._pending_vision = None
                                b64 = _b64.b64encode(img_b).decode("ascii")
                                logger.info("Vision send: %d bytes (angle=%s)", len(img_b), angle)
                                await self.session.send_client_content(
                                    turns={"parts": [
                                        {"inline_data": {"mime_type": mime_t, "data": b64}},
                                        {"text": question},
                                    ]},
                                    turn_complete=True,
                                )
                                if self._vision_cam_active:
                                    self._vision_cam_active    = False
                                    self._vision_close_pending = True
                                else:
                                    self._vision_busy = False
                            elif self._vision_close_pending:
                                self._vision_close_pending = False
                                self._vision_busy = False
                                async def _cam_close():
                                    await asyncio.sleep(2.0)
                                    self.ui.stop_camera_stream()
                                asyncio.create_task(_cam_close())

                    if response.tool_call:
                        fn_responses = []
                        for fc in response.tool_call.function_calls:
                            logger.info("Phone tool call: %s", fc.name)
                            fr = await self._execute_tool(fc)
                            fn_responses.append(fr)
                        await self.session.send_tool_response(
                            function_responses=fn_responses
                        )
        except Exception as e:
            logger.error("Recv: %s", e)
            traceback.print_exc()
            raise

    async def _play_audio(self):
        logger.info("Play started")
        self._play_queue: queue.Queue = queue.Queue()
        self._play_thread = threading.Thread(
            target=_playback_worker,
            args=(self._play_queue, RECEIVE_SAMPLE_RATE, CHANNELS, CHUNK_SIZE,
                  self._play_stop, self._play_stream_holder),
            daemon=True,
        )
        self._play_thread.start()

        try:
            while True:
                try:
                    chunk = await asyncio.wait_for(
                        self.audio_in_queue.get(),
                        timeout=0.1
                    )
                except asyncio.TimeoutError:
                    if (
                        self._turn_done_event
                        and self._turn_done_event.is_set()
                        and self.audio_in_queue.empty()
                    ):
                        self.set_speaking(False)
                        self._turn_done_event.clear()
                    continue

                self.set_speaking(True)

                self.ui.push_amplitude(_rms_int16(chunk))

                batch = bytearray(chunk)
                while len(batch) < 9600:
                    try:
                        extra = self.audio_in_queue.get_nowait()
                        batch.extend(extra)
                        self.ui.push_amplitude(_rms_int16(extra))
                    except asyncio.QueueEmpty:
                        break

                self._play_queue.put(bytes(batch))
        except Exception as e:
            logger.error("Play: %s", e)
            raise
        finally:
            self._play_queue.put(None)  # signal thread to stop
            self.set_speaking(False)

    async def _send_startup_briefing(self) -> None:
        memory   = load_memory()
        identity = memory.get("identity", {})

        def _val(k: str) -> str:
            e = identity.get(k, {})
            return (e.get("value", "") if isinstance(e, dict) else str(e)).strip()

        lang = _val("language")
        name = _val("name")
        time_str = datetime.now().strftime("%H:%M")

        await asyncio.sleep(0.3)
        if not self.session:
            return

        lang_clause = f" Respond in {lang}." if lang else ""
        name_clause = f" Address the user as {name}." if name else ""

        last = await asyncio.to_thread(pop_last_session)
        session_clause = ""
        if last:
            try:
                _delta = (datetime.now() - datetime.strptime(last["date"], "%Y-%m-%d")).days
                _when  = "earlier today" if _delta == 0 else ("yesterday" if _delta == 1 else f"{_delta} days ago")
            except Exception:
                _when = "last time"
            session_clause = (
                f" Also briefly and naturally mention that {_when}: {last['summary']}"
            )

        p1 = (
            f"Greet the user warmly, mention it is {time_str}, and ask what news topic they are interested in today.{session_clause} "
            f"Suggest 3-4 example categories like: Technology, Sports, Business, Science, or they can name any topic. "
            f"Keep it to 2 short sentences max. Do NOT fetch any news yet. Do not call any tools.{lang_clause}{name_clause}"
        )

        if self._turn_done_event:
            self._turn_done_event.clear()

        await self.session.send_client_content(
            turns={"parts": [{"text": p1}]},
            turn_complete=True,
        )
        self.ui.write_log("SYS: Briefing (greeting + topic ask) sent.")

    def _persist_session_summary(self) -> None:
        """Synchronously write the accumulated session summary (thread-safe).

        Shared by the reconnect teardown (``_save_session_summary``), the
        shutdown path (``_request_shutdown``) and the window-close path
        (``request_close_teardown``).  The lock makes persistence
        exactly-once: concurrent callers can never both observe a non-empty
        ``_session_log``, so a close racing a voice shutdown (F12-1) cannot
        produce duplicate summary entries.
        """
        with self._summary_lock:
            log = self._session_log
            if len(log) < 3:
                return
            self._session_log = []
        convo = "\n".join(log[-40:])
        if convo:
            save_session_summary(convo[:500], "en")

    async def _save_session_summary(self) -> None:
        if self._exit_event.is_set():
            return
        self._persist_session_summary()

    def _reset_reconnect_state(self) -> None:
        """Clear reconnect retry tracking after a successful connection (F12-2)."""
        self._conn_backoff = RECONNECT_BASE_BACKOFF
        self._conn_fail_signature = None
        self._conn_fail_repeat = 0

    def _shutdown_live_subsystems(self) -> None:
        """Best-effort teardown for ``run()``'s exit path — never raises.

        A failure in one cleanup step (e.g. a barge-in stream already closed
        by the audio layer) must not skip the remaining steps nor crash the
        runner thread that the window-close join is waiting on (F12-1).
        """
        if self._barge_in is not None:
            try:
                self._barge_in.stop()
            except Exception:
                logger.exception("Teardown: barge-in stop failed")
        try:
            self.set_speaking(False)
        except Exception:
            logger.exception("Teardown: set_speaking(False) failed")
        if self._wake_listener is not None:
            try:
                self._wake_listener.stop()
            except Exception:
                logger.exception("Teardown: wake-word listener stop failed")
        try:
            self.pipeline.stop()
        except Exception:
            logger.exception("Teardown: pipeline stop failed")
        if self._dashboard is not None:
            try:
                self._dashboard.set_lan_access(False)
            except Exception:
                pass
        for t in self._orphan_tasks:
            t.cancel()

    def _force_exit(self) -> None:
        """Last-resort hard shutdown: os._exit(0) from this daemon timer thread.
        Deliberately does NOT call QApplication.quit() here — on Windows/PyQt6,
        quit() from a non-GUI thread deadlocks (it posts to the GUI thread and
        blocks), wedging the whole process. Called from a daemon timer only when
        the normal TaskGroup-cancel path fails to complete in time."""
        logger.error("Force-exiting JARVIS (normal shutdown path stalled).")
        try:
            os._exit(0)
        except Exception:
            pass

    @staticmethod
    async def _run_resilient(name: str, dashboard, coro_factory):
        """Wrap a background coroutine so it restarts on any exception."""
        while True:
            try:
                await coro_factory()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error("%s crashed: %s -- restarting in 5s", name, e)
                if dashboard:
                    dashboard.set_thread_alive(name, False)
                await asyncio.sleep(5)
                if dashboard:
                    dashboard.set_thread_alive(name, True)

    async def _run_system_monitor(self) -> None:
        while True:
            await asyncio.sleep(10)
            alert = await asyncio.to_thread(self._sys_monitor.check)
            if not alert or not self.session:
                continue
            with self._speaking_lock:
                speaking = self._is_speaking
            if speaking or (time.monotonic() - self._last_user_speech) < 10:
                continue
            try:
                await self.session.send_client_content(
                    turns={"parts": [{"text": alert}]},
                    turn_complete=True,
                )
            except Exception as e:
                logger.warning("System monitor alert failed: %s", e)

    async def _run_background_monitor(self) -> None:
        await asyncio.sleep(300)
        while True:
            if self.session:
                with self._speaking_lock:
                    speaking = self._is_speaking
                recent_speech = (time.monotonic() - self._last_user_speech) < 30
                if not speaking and not recent_speech:
                    try:
                        alerts = await asyncio.to_thread(monitor_check_all)
                        memory = load_memory()
                        lang_e = memory.get("identity", {}).get("language", {})
                        lang   = (lang_e.get("value", "") if isinstance(lang_e, dict) else str(lang_e)).strip() or "English"
                        for alert in alerts:
                            msg = (
                                f"{alert}\n\n"
                                f"Inform the user about this development naturally in {lang}. "
                                "One brief sentence only."
                            )
                            await self.session.send_client_content(
                                turns={"parts": [{"text": msg}]},
                                turn_complete=True,
                            )
                            self.ui.write_log(f"SYS: Monitor alert sent.")
                            await asyncio.sleep(6)
                    except Exception as e:
                        logger.warning("Background monitor error: %s", e)
            await asyncio.sleep(1800)

    async def _run_proactive_mode(self) -> None:
        while True:
            await asyncio.sleep(60)
            if not self.session:
                continue
            with self._speaking_lock:
                speaking = self._is_speaking
            if speaking:
                continue
            if not self._proactive.should_trigger(self._last_user_speech):
                continue
            self._proactive.mark_triggered()
            try:
                memory       = await asyncio.to_thread(load_memory)
                monitors     = await asyncio.to_thread(list_monitors)
                recent_turns = self._session_log[-8:] if self._session_log else []
                prompt = self._proactive.build_prompt(
                    memory       = memory,
                    monitors     = monitors or None,
                    recent_turns = recent_turns or None,
                )
                await self.session.send_client_content(
                    turns={"parts": [{"text": prompt}]},
                    turn_complete=True,
                )
                self.ui.write_log("SYS: Proactive check-in.")
            except Exception as e:
                logger.warning("Proactive error: %s", e)

    async def _relay_phone_audio(self) -> None:
        q = self._dashboard._phone_audio_queue
        while True:
            try:
                chunk = await asyncio.wait_for(q.get(), timeout=1.0)
            except asyncio.TimeoutError:
                self._phone_active = False
                continue
            self._phone_active = True
            with self._speaking_lock:
                speaking = self._is_speaking
            if not speaking and not self.ui.muted:
                try:
                    self.out_queue.put_nowait(chunk)
                except asyncio.QueueFull:
                    pass

    async def _send_phone_audio(self) -> None:
        q = self._dashboard._phone_audio_out_queue
        while not self._exit_event.is_set():
            try:
                chunk = await asyncio.wait_for(q.get(), timeout=1.0)
            except asyncio.TimeoutError:
                continue
            await self._dashboard.broadcast_phone_audio(chunk)

    def _on_phone_connected(self) -> None:
        self.ui.write_log("SYS: Phone connected via Remote Dashboard.")
        self.ui.notify_phone_connected()

    _SHUTDOWN_KEYWORDS = frozenset(
        shutdown_intent.SHUTDOWN_PHRASES
    )   # raw phrase table (matching itself runs through shutdown_intent)

    def _is_shutdown_command(self, text: str) -> bool:
        """Exact-phrase check for a shutdown request (no LLM interpretation).

        Shared by every user-input path — main chat, Gemini Live voice, local
        STT (wake word / push-to-talk), and the phone dashboard — so a clear
        phrase match triggers an actual app shutdown from anywhere.

        Matching is deterministic (zero network/LLM cost) and operates on a
        normalized utterance (Arabic hamza/ta-marbuta folding, punctuation
        stripped, spacing collapsed, casefolded), so STT variance no longer
        makes the phrase fall through to the model as a normal query.
        """
        return shutdown_intent.is_shutdown_phrase(text)

    async def _process_dashboard_commands(self) -> None:
        while True:
            try:
                text = await asyncio.wait_for(
                    self._dashboard._command_queue.get(), timeout=0.5
                )
                if not text:
                    continue

                # Text-based shutdown — since shutdown_jarvis was removed
                # from TOOL_DECLARATIONS to prevent auto-firing from ambient
                # mic audio, typed shutdown commands are handled directly here.
                # Reuses _request_shutdown (the shared teardown: persist the
                # summary once, set the exit event, arm the hard-exit
                # watchdog) instead of a second inline implementation.
                if self._is_shutdown_command(text):
                    logger.info("Dashboard text shutdown: %r", text)
                    self.ui.write_log("SYS: Shutdown requested (remote).")
                    self._request_shutdown()
                    continue

                for _ in range(80):
                    if self.session:
                        break
                    await asyncio.sleep(0.1)
                if self.session:
                    await self.session.send_client_content(
                        turns={"parts": [{"text": text}]},
                        turn_complete=True,
                    )
                    self.ui.write_log(f"[Web]: {text}")
                else:
                    logger.info("Dashboard command dropped (no session): %s", text)
            except asyncio.TimeoutError:
                pass
            except Exception as e:
                logger.error("Dashboard command error: %s", e)
                await asyncio.sleep(0.5)

    async def _await_reconnect_delay(
        self, delay: float, last_error: str | None = None
    ) -> bool:
        """Wait the reconnect backoff, aborting early once shutdown is requested.

        Returns ``True`` when another connection attempt is still wanted, or
        ``False`` when a shutdown was requested either before the wait or while
        sleeping — the caller must break out of the reconnect loop then.

        The wait sleeps in small slices (``RECONNECT_POLL_INTERVAL``) so a
        window close or dashboard shutdown request interrupts a pending
        reconnect within poll-interval time instead of after the full backoff
        (F12-2/F12-1), while preserving short sleeps entirely.

        A dropped Gemini Live session is not always our fault: transient
        server-side errors (e.g. ``google.genai.errors.APIError`` code 1011,
        "Internal error encountered.") arrive mid-conversation and are
        recovered by the caller's existing retry loop.  We only log enough
        context here (the previous error code/reason when available) to
        correlate such occurrences in the logs later.
        """
        if self._exit_event.is_set():
            logger.info("Shutdown requested -- skipping reconnect.")
            return False
        if last_error:
            logger.info(
                "Reconnecting in %gs... (previous session error: %s)",
                delay, last_error,
            )
        else:
            logger.info("Reconnecting in %gs...", delay)
        remaining = max(float(delay), 0.0)
        while not self._exit_event.is_set() and remaining > 0:
            step = min(RECONNECT_POLL_INTERVAL, remaining)
            await asyncio.sleep(step)
            remaining -= step
        # Shutdown may have been requested while we were waiting — do not
        # start a new connection attempt now.
        if self._exit_event.is_set():
            logger.info("Shutdown requested during reconnect wait -- exiting.")
            return False
        return True

    def _install_loop_exception_handler(self) -> None:
        """Silence the well-known asyncio-on-Windows-Proactor cosmetic error.

        When a browser tab connected to the local dashboard
        (https://localhost:5634) is closed or refreshed, the proactor loop
        logs ``ConnectionResetError: [WinError 10054]`` from
        ``_ProactorBasePipeTransport._call_connection_lost`` as an unhandled
        callback exception (an ERROR traceback) every single time.  The client
        is already gone — there is nothing to recover.

        We intercept ONLY that specific, benign pattern and downgrade it to a
        DEBUG line.  Every other exception still reaches the previous handler
        (or the loop default), so no real errors are masked.
        """
        loop    = self._loop
        default = loop.get_exception_handler()

        def _handler(_loop, context: dict):
            exc = context.get("exception")
            msg = str(context.get("message", ""))
            if isinstance(exc, ConnectionResetError) and "_call_connection_lost" in msg:
                logger.debug(
                    "Benign connection reset (dashboard client closed) — %s: %s",
                    type(exc).__name__, exc,
                )
                return
            if default is not None:
                default(_loop, context)
            else:
                _loop.default_exception_handler(context)

        loop.set_exception_handler(_handler)

    async def run(self):
        self._loop = asyncio.get_event_loop()
        self._install_loop_exception_handler()
        self.pipeline.start()
        self.pipeline.sm.transition(State.LISTENING)

        self._orphan_tasks: list[asyncio.Task] = []
        last_error: str | None = None   # context for the reconnect log (Issue 3)
        try:
            from dashboard.server import DashboardServer
            self._dashboard = DashboardServer()
            self._dashboard.set_connect_callback(self._on_phone_connected)
            self._dashboard.set_interrupt_callback(self.interrupt)
            self._dashboard.set_mute_callback(self._set_dashboard_mute)
            self._dashboard.set_config_callback(self._set_dashboard_config)
            self._dashboard.set_vision_callback(self._send_dashboard_vision)
            self._orphan_tasks.append(asyncio.create_task(self._dashboard.serve()))
            self._orphan_tasks.append(asyncio.create_task(self._process_dashboard_commands()))
            self._orphan_tasks.append(asyncio.create_task(self._send_phone_audio()))
        except Exception as e:
            logger.warning("Dashboard disabled: %s", e)
            self._dashboard = None

        try:
            while not self._exit_event.is_set():
                try:
                    logger.info("Connecting...")
                    self.ui.set_state("THINKING")
                    self.pipeline.sm.transition(State.THINKING)
                    config = self._build_config()

                    client = genai.Client(
                        api_key=_get_api_key(),
                        http_options={"api_version": "v1beta"}
                    )

                    async with client.aio.live.connect(model=LIVE_MODEL, config=config) as session:
                        self.session          = session
                        self.audio_in_queue   = asyncio.Queue()
                        self.out_queue        = asyncio.Queue(maxsize=200)
                        self._turn_done_event = asyncio.Event()

                        self._pending_vision       = None
                        self._vision_cam_active    = False
                        self._vision_close_pending = False
                        self._vision_busy          = False
                        self._vision_last_time     = 0.0
                        self._interrupted          = False

                        logger.info("Connected.")
                        # F12-2: a successful connection resets the retry
                        # state, so the next failure restarts from the base
                        # backoff instead of inheriting stale escalation.
                        self._reset_reconnect_state()
                        self.ui.set_state("LISTENING")
                        self.pipeline.sm.transition(State.LISTENING)
                        self.ui.write_log("SYS: AI assistant online.")

                        if self._dashboard:
                            await self._dashboard.broadcast({"type": "status", "state": "active"})

                        # ── Critical tasks (audio / recv / send — if one dies, session is dead) ──
                        async with asyncio.TaskGroup() as tg:
                            # Keep every task created in this group so the shutdown watchdog
                            # can cancel the sibling tasks directly.  Raising CancelledError
                            # from one child does NOT cancel the others (TaskGroup treats a
                            # cancelled child as non-fatal and never aborts the group), so we
                            # cancel each task explicitly instead.
                            _group_tasks: list[asyncio.Task] = []
                            _group_tasks.append(tg.create_task(self._send_realtime()))
                            _group_tasks.append(tg.create_task(self._listen_audio()))
                            _group_tasks.append(tg.create_task(self._receive_audio()))
                            _group_tasks.append(tg.create_task(self._play_audio()))
                            if self._dashboard:
                                _group_tasks.append(tg.create_task(self._relay_phone_audio()))

                            # ── EventBus drain ──
                            async def _drain_buses():
                                while True:
                                    self.pipeline.sm.bus.drain()
                                    self.pipeline.bus.drain()
                                    self.history.bus.drain()
                                    self.memory.bus.drain()
                                    self.config.bus.drain()
                                    await asyncio.sleep(0.05)
                            _group_tasks.append(tg.create_task(_drain_buses()))

                            # ── Shutdown watchdog — cancels the group's tasks when exit is requested ──
                            async def _exit_watchdog():
                                self._shutdown_watchdog_active = True
                                try:
                                    while not self._exit_event.is_set():
                                        await asyncio.sleep(0.3)
                                finally:
                                    self._shutdown_watchdog_active = False
                                # Cancel each sibling task directly, then return normally.
                                # The TaskGroup sees the cancelled siblings via their own
                                # CancelledError propagation and exits __aexit__ cleanly.
                                _current = asyncio.current_task()
                                for _t in _group_tasks:
                                    if _t is not _current and not _t.done():
                                        _t.cancel()
                            _group_tasks.append(tg.create_task(_exit_watchdog()))

                        # ── Resilient background tasks (auto-restart on crash) ──
                        _resilient_tasks = {
                            "system_monitor":  lambda: self._run_system_monitor(),
                            "proactive":       lambda: self._run_proactive_mode(),
                            "background_monitor": lambda: self._run_background_monitor(),
                        }
                        for _name, _coro_fn in _resilient_tasks.items():
                            if self._dashboard:
                                self._dashboard.register_thread(_name, True)
                            asyncio.create_task(
                                self._run_resilient(_name, self._dashboard, _coro_fn)
                            )

                        # ── Bridge state-machine transitions to dashboard ──
                        if self._dashboard:
                            def _on_sm_change(old, new):
                                asyncio.create_task(self._dashboard.broadcast({
                                    "type": "state",
                                    "view": state_to_view(new),
                                }))
                            self.pipeline.sm.observe(_on_sm_change)

                        if not self._briefing_sent and get_brief_enabled():
                            self._briefing_sent = True
                            asyncio.create_task(self._send_startup_briefing())

                except KeyboardInterrupt:
                    raise
                except SystemExit:
                    raise
                except BaseException as e:
                    if self._exit_event.is_set():
                        break
                    err_str = str(e)
                    last_error = f"{type(e).__name__}: {err_str}"

                    # ── F12-2: identical-failure tracking + transient/terminal split ──
                    if last_error == self._conn_fail_signature:
                        self._conn_fail_repeat += 1
                    else:
                        self._conn_fail_signature = last_error
                        self._conn_fail_repeat = 1
                    repeat = self._conn_fail_repeat
                    transient = _transient_connect_failure(e, err_str)

                    self.pipeline.sm.transition(State.ERROR)

                    if "API key not valid" in err_str or "1007" in err_str:
                        self._reset_reconnect_state()
                        self.ui.write_log("ERR: API key invalid -- please re-enter your key.")
                        self.ui.set_state("SLEEPING")
                        self.pipeline.sm.transition(State.SLEEP)
                        self.ui.prompt_reconfig()
                        while not self.ui._win._ready and not self._exit_event.is_set():
                            await asyncio.sleep(1)
                        logger.info("New API key saved -- reconnecting...")
                        continue

                    if repeat == 1:
                        # First (or first-in-a-series of *different*) failure:
                        # full diagnostics.  Repeats are demoted to concise
                        # lines — a persistent failure printed a full traceback
                        # every 3s forever before (F12-2).
                        logger.error("Error (%s): %s", type(e).__name__, e)
                        traceback.print_exc()
                        self._conn_backoff = RECONNECT_BASE_BACKOFF
                    else:
                        self._conn_backoff = min(
                            self._conn_backoff * 2, RECONNECT_MAX_BACKOFF
                        )
                        logger.error(
                            "Connect failed again (identical failure #%d, "
                            "transient=%s, retrying in %gs) -- traceback "
                            "suppressed for the repeated identical error: %s",
                            repeat, transient, self._conn_backoff, last_error,
                        )

                    if transient:
                        self.ui.write_log(
                            f"NET: Connection failed -- retrying in "
                            f"{self._conn_backoff:g}s. (VPN may be required)"
                        )
                    elif repeat >= RECONNECT_MAX_IDENTICAL_FAILURES:
                        # Terminal-looking error that kept failing identically:
                        # stop the auto-retry loop (original bug: 3s retry
                        # forever).  Persist any pending summary synchronously
                        # so the exit below cannot drop it, then let the loop
                        # unwind through the normal teardown.
                        logger.error(
                            "Reconnect abandoned after %d identical "
                            "non-transient failures: %s",
                            repeat, last_error,
                        )
                        self.ui.write_log(
                            "ERR: Persistent connection failure -- stopped "
                            "reconnecting. Please restart JARVIS."
                        )
                        self._persist_session_summary()
                        break
                finally:
                    self.session = None
                    if len(self._session_log) >= 3:
                        asyncio.create_task(self._save_session_summary())

                self.set_speaking(False)
                self.ui.set_state("SLEEPING")
                self.pipeline.sm.transition(State.SLEEP)

                if self._dashboard:
                    await self._dashboard.broadcast({"type": "status", "state": "sleeping"})

                delay = getattr(self, "_conn_backoff", 3)
                # Issue 1: never schedule another reconnect once a shutdown has
                # been requested.  The helper also bails out when shutdown
                # arrives while we are sleeping the backoff, so no new connect
                # attempt is ever started after a shutdown request.
                if not await self._await_reconnect_delay(delay, last_error):
                    break
        finally:
            # F12-1: the documented teardown (barge-in/wake stop, pipeline
            # stop, LAN release, orphan-task cancellation) runs exactly once,
            # for every exit path — shutdown tool, voice/dashboard request,
            # terminal reconnect parking and the window-close request.
            self._shutdown_live_subsystems()
            logger.info("JarvisLive shut down.")

def main():
    setup_logging()
    logger.info("Starting JARVIS...")

    # ── Startup self-diagnostic (before the main loop starts) ──────────────
    startup_health = run_startup_diagnostics()
    print_startup_summary(
        startup_health, allow_degraded=allow_degraded_start(),
    )

    ui = JarvisUI("face.png")

    _exit_signal = threading.Event()
    _live_runner: dict[str, object] = {"instance": None, "thread": None}

    def _on_window_close():
        # Documented graceful-close path (F12-1): keeps the legacy Qt mainloop
        # quit AND runs the JarvisLive teardown.  The live instance persists
        # its own session summary once and sets its exit event, letting the
        # runner thread unwind run() through the documented cleanup.  Safe
        # before the runner object exists (its fields are pre-initialized) and
        # on repeated close events (the teardown request is idempotent).
        _exit_signal.set()
        _live = _live_runner.get("instance")
        if _live is not None:
            _live.request_close_teardown()

    ui.on_close = _on_window_close

    from PyQt6.QtCore import QTimer
    _timer = QTimer()
    _timer.timeout.connect(lambda: ui.root.quit() if _exit_signal.is_set() else None)
    _timer.start(200)

    def runner():
        # Same contract as ui.wait_for_api_key(), plus an abort when the
        # window was closed while the API-key overlay was still up — the
        # bounded teardown join below must not stall on this wait.
        while not ui._win._ready and not _exit_signal.is_set():
            time.sleep(0.1)
        if _exit_signal.is_set():
            return
        jarvis = JarvisLive(ui, startup_health=startup_health)
        _live_runner["instance"] = jarvis
        if jarvis.startup_blocked:
            logger.error("Critical startup failure — main loop not started.")
            _exit_signal.wait()
            return
        try:
            asyncio.run(jarvis.run())
        except (KeyboardInterrupt, SystemExit):
            pass
        finally:
            _exit_signal.set()

    thread = threading.Thread(target=runner, daemon=True, name="jarvis-live")
    _live_runner["thread"] = thread
    thread.start()

    try:
        ui.root.mainloop()
    except KeyboardInterrupt:
        logger.info("Ctrl+C received — exiting.")
        _on_window_close()
        ui.root.quit()

    # F12-1: give the runner a bounded chance to finish the JarvisLive
    # teardown (summary persistence, pipeline/barge-in/LAN cleanup) after the
    # mainloop is gone; the wait is capped so the GUI thread is never blocked
    # indefinitely.  If it stalls, the process exits normally (daemon thread)
    # — never a forced termination here.
    runner_thread = _live_runner.get("thread")
    if runner_thread is not None and runner_thread.is_alive():
        runner_thread.join(timeout=TEARDOWN_JOIN_TIMEOUT)
        if runner_thread.is_alive():
            logger.warning(
                "Teardown did not finish within %.1fs after close -- exiting anyway.",
                TEARDOWN_JOIN_TIMEOUT,
            )

if __name__ == "__main__":
    main()
