# MARK L — Comprehensive Application Feature Documentation

> **Version:** 50 | **Codename:** JARVIS | **Last updated:** 2026-07-30  
> **Purpose:** Single source of truth for architecture, features, configuration, and development.

---

## Table of Contents

1. [Project Summary](#1-project-summary)
2. [Application Architecture](#2-application-architecture)
3. [Location of Application Data](#3-location-of-application-data)
4. [Installation Methods](#4-installation-methods)
5. [First-Time Setup](#5-first-time-setup)
6. [Feature Overview](#6-feature-overview)
7. [Core Features](#7-core-features)
8. [AI & Intelligence](#8-ai--intelligence)
9. [Voice & Speech](#9-voice--speech)
10. [Computer Vision](#10-computer-vision)
11. [Automation & Actions](#11-automation--actions)
12. [Memory System](#12-memory-system)
13. [Dashboard & Remote Control](#13-dashboard--remote-control)
14. [User Interface](#14-user-interface)
15. [Security & Encryption](#15-security--encryption)
16. [API Integrations](#16-api-integrations)
17. [Troubleshooting](#17-troubleshooting)
18. [File Management](#18-file-management)
19. [Database Schema](#19-database-schema)
20. [Development & Building](#20-development--building)
21. [Dependencies](#21-dependencies)
22. [Configuration Reference](#22-configuration-reference)
23. [Recommendations](#23-recommendations)

---

## 1. Project Summary

MARK L is a **cross-platform AI voice assistant** built with Python. It features a PyQt6 holographic HUD, real-time voice conversation via Google Gemini Live API, computer vision (OCR + object detection), gesture recognition, persistent long-term memory, a WebSocket dashboard, proactive background monitoring, and 20+ automation actions (web search, system control, file ops, browser control, flight finder, etc.).

```mermaid
graph TD
    User-->|Microphone|STT[Speech-to-Text]
    User-->|Keyboard|CLI[Command Input]
    User-->|Camera|Vision[Vision Pipeline]
    User-->|Dashboard|WS[WebSocket]

    STT-->Pipeline[Core Pipeline]
    CLI-->Pipeline
    Vision-->Pipeline
    WS-->Pipeline

    Pipeline-->Orch[Orchestrator / main.py]
    Orch-->LLM[Gemini Live API / Local LLM]
    LLM-->ToolCalls[Tool Calling]
    ToolCalls-->Actions[Actions Module]
    Actions-->SystemCalls[System / File / Web / Browser]
    Actions-->Proactive[Proactive Engine]

    Orch-->TTS[Text-to-Speech]
    TTS-->|Speaker|User

    Orch-->Memory[Memory Manager]
    Memory-->LongTerm[JSON Persistence]

    Orch-->UI[PyQt6 HUD]
    Orch-->DashboardSrv[Dashboard Server]
    DashboardSrv-->Browser
```

---

## 2. Application Architecture

### High-Level Layer Diagram

```mermaid
graph LR
    subgraph "Presentation"
        UI[PyQt6 HUD]
        DASH[Dashboard Web]
        LOG[Log Panel]
    end
    subgraph "Orchestration"
        MAIN[main.py]
        PIPELINE[pipeline.py]
        EVENTS[events.py]
    end
    subgraph "AI"
        GEMINI[Gemini Live API]
        LOCAL[Local LLM Client]
        TOOL[Tool Calling]
        PROMPT[System Prompt]
    end
    subgraph "Memory"
        MEM[Memory Manager]
        CONFIG[Config Manager]
        STORE[JSON Store]
    end
    subgraph "Actions"
        WEB[Web Search]
        SYS[System Monitor]
        FILE[File Ops]
        BROWSER[Browser Control]
        VISION[Screen / Camera]
        GESTURE[Gesture Ctrl]
        PRO[Proactive Engine]
        MISC[20+ Modules]
    end
    subgraph "Infrastructure"
        TTS[pyttsx3 / TTS]
        STT[SpeechRecognition]
        CAM[OpenCV]
        CRYPTO[AES Encryption]
        WS[FastAPI + WS]
    end
    MAIN-->UI
    MAIN-->PIPELINE
    MAIN-->GEMINI
    MAIN-->LOCAL
    MAIN-->MEM
    MAIN-->ACTIONS
    PIPELINE-->EVENTS
    MEM-->STORE
    DASH-->WS
    WS-->MAIN
```

### State Machine (`core/pipeline.py`)

```
SLEEP ───> LISTENING ───> THINKING ───> SPEAKING ───> LISTENING
  ^                                                       |
  └───────────────────────────────────────────────────────┘
  |                                                       |
  └──> MUTED ──> LISTENING                                |
  └──> READING_NEWS ──────────────────────────────────────┘
  └──> ERROR ──> SLEEP (after 2s)
```

The pipeline runs on an `EventBus` with typed events (`core/events.py`): `WakeEvent`, `SleepEvent`, `MuteEvent`, `InterruptEvent`, `StateChangeEvent`, `ToolCallEvent`, `ProactiveEvent`, `MemoryEvent`, `DashboardEvent`, `SystemEvent`, and `ExitEvent`.

### Threading Model (`main.py`)

| Thread | Role |
|---|---|
| **Main thread** | PyQt6 event loop (`JarvisUI`) |
| **Conversation thread** | Gemini Live API bidirectional audio + tool calling loop |
| **Input thread** | Keyboard interrupt / text command listener |
| **Vision thread** | Periodic screen capture + OCR (interval configurable) |
| **Proactive thread** | Background check cycle every 60–300s |
| **System monitor thread** | CPU/RAM/Disk/Network metrics collection |

---

## 3. Location of Application Data

| Path | Purpose |
|---|---|
| `data/long_term.json` | Persistent long-term memory store |
| `data/api_keys.json` | Encrypted API key storage |
| `logs/` | Runtime log files |
| `models/` | Local ML models (facial recognition, etc.) |
| `faces/` | Avatar face animation frames |
| `sounds/` | Audio feedback / alert files |
| `downloads/` | Files received via dashboard upload |
| `screenshots/` | Periodic screen captures (vision pipeline) |
| `config/` | Identity, themes, API key configuration |

---

## 4. Installation Methods

### Prerequisites

- Python 3.10+
- Windows 10+ (primary), Linux/macOS (experimental support)
- PortAudio (`pip install pipwin; pipwin install pyaudio`)
- Tesseract OCR (for screen text — optional)
- Git LFS (for model files)

### Standard Install

```bash
git clone https://github.com/your-org/Mark-L.git
cd Mark-L
pip install -r requirements.txt
python main.py
```

### Virtual Environment

```bash
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
python main.py
```

### One-Click Launcher

```bash
python launcher.py
```

Includes dependency check, venv auto-setup, and first-run wizard.

---

## 5. First-Time Setup

On first launch, the application shows an **API key configuration overlay** (`ReconfigOverlay` in `ui.py:870`). You must provide:

1. **Google Gemini API key** (required for Live API mode)
2. **Google Custom Search Engine ID + API key** (for web search action)
3. **Assistant name / wake word** (default: "JARVIS")
4. **Local LLM endpoint** (optional, for offline mode)

Keys are stored AES-256-CBC encrypted in `data/api_keys.json`.

### Manual Configuration

Edit `config/identity.py`:

```python
ASSISTANT_NAME = "JARVIS"
USER_NAME = "User"
WAKE_WORD = "jarvis"
```

---

## 6. Feature Overview

```mermaid
mindmap
  MARK L
    AI
      Gemini Live API
      Local LLM (Ollama)
      Tool Calling
      Multimodal
    Voice
      Speech-to-Text
      Text-to-Speech
      Wake Word
      Mute Toggle
    Vision
      Screen OCR
      Object Detection
      Webcam Feed
      Gesture Recog
    Automation
      Web Search
      System Control
      File Ops
      Browser Control
      Proactive Monitoring
      Reminders
      Weather
      Flight Search
    Memory
      Long-Term
      Identity
      Preferences
      Projects
      Relationships
    Dashboard
      Chat Feed
      File Upload
      Encrypted
      Web Remote
    UI
      Holographic HUD
      Theme System
      Accent Picker
      Camera Overlay
      Log Panel
```

---

## 7. Core Features

### 7.1 Conversational AI

Real-time voice conversation using Google Gemini Live API with the `BidiAudio` class (`main.py:87`). Supports:

- **Bidirectional streaming audio** — speak and listen simultaneously
- **Voice Activity Detection** (VAD) — automatic turn-taking
- **Interruption handling** — the user can interrupt mid-response
- **Tool calling** — 20+ tools registered via function declarations

### 7.2 Multi-Model Support

| Backend | File | Mode |
|---|---|---|
| Gemini Live API | `main.py` | `mode="gemini"` (default) |
| Gemini Chat (text) | `main.py` | `mode="gemini-chat"` |
| Local LLM (Ollama/OpenAI) | `core/llm_client.py` | `mode="local"` |

### 7.3 Cross-Platform UI

**PyQt6-based HUD** with:

- Always-on-top overlay window
- Holographic animated face (GIF + OpenGL shader colors)
- State indicator ring (SLEEP/LISTENING/THINKING/SPEAKING/MUTED/ERROR)
- Right sidebar with log, settings, file drop zone
- Bottom input bar with send + mute buttons
- Camera stream overlay
- Gesture visualization canvas
- Accent color picker (live preview)

### 7.4 Theme System (`config/themes.py`)

```python
@dataclass
class HoloTheme:
    name: str
    primary: QColor
    secondary: QColor
    accent: QColor
    background: QColor
    surface: QColor
    text: QColor
    glow_color: QColor
```

**Built-in presets:** `cyber_amber`, `cyber_blue`, `cyber_purple` (default), `cyber_green`, `cyber_red`. Custom themes can be added programmatically.

### 7.5 Proactive Engine (`actions/proactive.py`)

Runs on a background thread, periodically checking for:

- New emails (IMAP)
- System alerts (CPU/RAM thresholds)
- Calendar reminders
- Weather notifications
- Custom triggers

Cycle interval: adjustable via `self.check_interval` (default: 60s on battery, 300s on AC).

---

## 8. AI & Intelligence

### 8.1 Gemini Live API (`main.py:87`)

The primary AI backend. Uses `google-genai` SDK with:

- **LiveConnectConfig**: system instruction + tool definitions
- **BidiAudio** context manager for streaming
- **Response handling**: text chunks, audio, tool calls, interrupted signals
- **Function declarations**: 20+ tools auto-registered

```python
with BidiAudio(client=client, model="gemini-2.0-flash-live-001", config=live_config) as session:
    session.send(input_audio, end_of_utterance=True)
    for response in session.receive():
        # handle text / audio / tool_call / interrupted
```

### 8.2 Local LLM Client (`core/llm_client.py`)

Fallback for offline use. Supports:

- **Ollama** (base URL: `http://localhost:11434`)
- **OpenAI-compatible** (any OpenAI API proxy)
- Tool calling via JSON mode with `tool_choice="required"`
- Streaming with sentence splitting for TTS
- Conversation history management (last N messages)

```python
config = LLMConfig(
    provider="ollama",
    model="llama3.2",
    base_url="http://localhost:11434/v1"
)
client = LLMClient(config)
```

### 8.3 System Prompt (`core/prompt.txt`)

A detailed persona definition with sections:
- Identity & Purpose
- Personality & Tone
- System prompt guidelines
- Capabilities
- Communication protocol
- Tool usage guidelines
- Rules & Constraints

### 8.4 Tool Calling Architecture

Tools are defined as Gemini `FunctionDeclaration` objects in `main.py:235`. Each action module exports a `TOOL` dict and an `execute(params) -> dict | str` function. The orchestrator:

1. Receives a `tool_call` from the AI
2. Looks up the tool name in the registry
3. Runs `execute(params)` in a thread pool
4. Returns the result to the AI as a `ToolResponse`

---

## 9. Voice & Speech

### 9.1 Speech-to-Text (`core/stt.py`)

- **Primary:** Google Web Speech API (via `speech_recognition`) — free, no key needed
- **Fallback:** Local `SpeechRecognition` + `pyaudio`
- **VAD:** Built-in silence detection for automatic turn-taking
- **Wake word:** Detected via `pocketsphinx` or configured keyword

### 9.2 Text-to-Speech (`core/tts.py`)

- **Primary:** `pyttsx3` (offline, cross-platform, voices: `HKEY_LOCAL_MACHINE\SOFTWARE\Microsoft\Speech\Voices`)
- **Fallback:** `gTTS` (online Google TTS, plays via `pygame`)
- **Voice selection:** Windows SAPI / `espeak` on Linux
- **Rate/Volume:** Configurable via settings UI or `config/identity.py`

### 9.3 Audio Pipeline

```mermaid
sequenceDiagram
    participant User
    participant Mic
    participant STT
    participant LLM
    participant TTS
    participant Speaker

    User->>Mic: speaks
    Mic->>STT: audio stream
    STT->>LLM: text
    LLM->>TTS: response text
    TTS->>Speaker: audio
    Speaker->>User: hears response
    Note over LLM,TTS: Can be interrupted by new user input
```

---

## 10. Computer Vision

### 10.1 Screen OCR (`actions/screen_processor.py`)

Periodic screen capture + text extraction using `pytesseract`. Configurable interval. Text is sent to the AI for context-aware responses.

```python
class ScreenProcessor:
    def capture_screen(self) -> Image
    def extract_text(self, image: Image) -> str
    def extract_ui_elements(self, image: Image) -> dict
```

### 10.2 Object Detection

Uses `cv2.dnn` with a pre-trained COCO model (`models/`). Detects common objects in camera feed or screen captures.

### 10.3 Webcam Integration

- **Live feed** displayed in the HUD camera overlay (`ui.py`)
- **Face detection** with OpenCV Haar cascades
- **Gesture recognition** via MediaPipe Hands (`actions/gesture_controller.py`)

### 10.4 Gesture Controller (`actions/gesture_controller.py`)

```python
class GestureController:
    def recognize_gesture(self, landmarks) -> str
    # Returns: "THUMBS_UP", "PEACE", "OPEN_PALM", "POINTING", "FIST", "OK", etc.
```

Gestures are mapped to actions (mute, wake, command, etc.). Visualization drawn on a transparent `QWidget` overlay in the HUD.

---

## 11. Automation & Actions

### 11.1 Complete Action Registry

| Action | File | Description |
|---|---|---|
| Web Search | `actions/web_search.py` | Google Custom Search + result summarization |
| System Monitor | `actions/system_monitor.py` | CPU, RAM, disk, network, battery, processes |
| Background Monitor | `actions/background_monitor.py` | Continuous system health monitoring |
| Screen Processor | `actions/screen_processor.py` | OCR + UI element extraction from screen |
| Gesture Controller | `actions/gesture_controller.py` | Hand gesture recognition via MediaPipe |
| Computer Control | `actions/computer_control.py` | Shutdown, restart, sleep, lock, volume, brightness |
| Browser Control | `actions/browser_control.py` | Open/manage Chrome tabs via Selenium |
| File Controller | `actions/file_controller.py` | List, read, write, move, delete, search files |
| File Processor | `actions/file_processor.py` | Code analysis, summarization, file-type detection |
| Open App | `actions/open_app.py` | Launch applications by name/path |
| Code Helper | `actions/code_helper.py` | Code generation, explanation, debugging assistance |
| Dev Agent | `actions/dev_agent.py` | Multi-step development task orchestration |
| Flight Finder | `actions/flight_finder.py` | Google Flights scraping + price tracking |
| Game Updater | `actions/game_updater.py` | Check and apply game updates |
| Desktop | `actions/desktop.py` | Desktop management: wallpaper, icons, layout |
| Reminder | `actions/reminder.py` | Set/get/list/delete reminders with timer |
| Send Message | `actions/send_message.py` | SMS/email sending via platform APIs |
| Weather Report | `actions/weather_report.py` | Current weather + forecast via OpenWeatherMap |
| YouTube Video | `actions/youtube_video.py` | YouTube search + metadata retrieval |
| Proactive | `actions/proactive.py` | Background proactive suggestion engine |

### 11.2 Each Action Module Exports

```python
TOOL = {
    "name": "action_name",
    "description": "...",
    "parameters": {
        "type": "object",
        "properties": { ... },
        "required": [...]
    }
}

def execute(params: dict) -> dict | str:
    ...
```

### 11.3 Computer Control Capabilities (`actions/computer_control.py`)

```python
class ComputerControl:
    def shutdown(self, delay: int = 30)
    def restart(self, delay: int = 30)
    def sleep(self)
    def lock(self)
    def set_volume(self, level: int)
    def set_brightness(self, level: int)
    def screenshot(self, path: str) -> str
    def run_command(self, command: str) -> str
    def open_file(self, path: str)
    def list_processes(self) -> list
    def kill_process(self, pid: int)
```

### 11.4 Browser Control (`actions/browser_control.py`)

Controls Chrome via Selenium WebDriver:

- `open_url(url)` — open in new tab
- `search(query)` — Google search
- `click_element(selector)` — click by CSS selector
- `extract_text(selector)` — get text content
- `scroll(direction, amount)` — scroll page
- `get_titles()` — list open tab titles
- `close_tab(index)` — close tab
- `screenshot()` — full-page screenshot

---

## 12. Memory System

### 12.1 Memory Manager (`memory/memory_manager.py`)

Persistent long-term memory with structured categories:

```python
class MemoryManager:
    categories = ["identity", "preferences", "projects",
                  "relationships", "wishes", "notes"]
```

### Key Features

| Feature | Implementation |
|---|---|
| **Storage** | JSON file (`data/long_term.json`) with thread-safe locking |
| **Categories** | 6 predefined categories, append-only per category |
| **LRU Eviction** | Configurable max entries per category (default: 50, raise to 200 on high memory) |
| **Summarization** | Auto-summarizes when approaching category limit |
| **Config-driven** | `MAX_ENTRIES` per category from `memory/config_manager.py` |

### Memory Operations

```python
mem = MemoryManager()
mem.remember("user prefers dark mode", category="preferences")
results = mem.recall("dark mode")         # semantic recall
mem.forget("preferences", index=0)        # delete by category+index
context = mem.get_context()               # full context for LLM
```

### Config Manager (`memory/config_manager.py`)

```python
MEMORY_CONFIG = {
    "identity":  {"max_entries": 20, "priority": 10},
    "preferences": {"max_entries": 50, "priority": 8},
    "projects": {"max_entries": 30, "priority": 6},
    "relationships": {"max_entries": 20, "priority": 7},
    "wishes": {"max_entries": 20, "priority": 5},
    "notes": {"max_entries": 50, "priority": 4},
}
```

---

## 13. Dashboard & Remote Control

### 13.1 Dashboard Server (`dashboard/server.py`)

FastAPI-based web server with:

- **Login page** (`static/login.html`) — password-protected
- **Dashboard** (`static/app.html`) — real-time chat interface
- **WebSocket** endpoint for live message push
- **File upload/download** with progress bar
- **Encryption**: AES-256-CBC with PBKDF2 key derivation
- **Auto-launch** on app start (configurable port)

### 13.2 Dashboard Features

```mermaid
graph TD
    Browser-->|HTTPS|FastAPI[FastAPI Server]
    FastAPI-->|Verify|Auth[Password Auth]
    Auth-->|Session|WS[WebSocket /ws]
    WS-->|Messages|Main[main.py orchestrator]
    WS-->|Status|Main
    Main-->|Push|WS
    Main-->|Events|WS
    WS-->|UI Updates|Browser

    Browser-->|File Upload|Upload[/upload]
    Upload-->|AES Encrypt|Store[data/downloads/]
    Store-->|Decrypt|Browser
```

### 13.3 Encryption Details

```python
class EncryptionManager:
    algorithm = "AES-256-CBC"
    key_derivation = "PBKDF2-HMAC-SHA256"
    iterations = 100000
    salt_length = 32
```

Messages and files are encrypted end-to-end between the dashboard and server. Encryption can be toggled on/off from the web UI.

### 13.4 Dashboard WebSocket Protocol

```
Client → Server:     {"type": "message", "text": "hello"}
Server → Client:     {"type": "message", "role": "jarvis", "text": "Hi there"}
Server → Client:     {"type": "status", "state": "LISTENING"}
Server → Client:     {"type": "file", "name": "doc.pdf", "size": 1234, "progress": 50}
Server → Client:     {"type": "encryption", "enabled": true}
```

---

## 14. User Interface

### 14.1 PyQt6 HUD (`ui.py` — 3654 lines)

| Component | Lines | Description |
|---|---|---|
| `MainWindow` | 200–3500 | Central window: HUD face, sidebar, panels |
| `HudWidget` | 200–500 | Holographic face display + glow shader |
| `LogPanel` | 500–700 | Colored log output with auto-scroll |
| `SettingsPanel` | 700–870 | Settings tabs: STT, TTS, memory, voice, API keys |
| `ReconfigOverlay` | 870–950 | First-run API key setup overlay |
| `CameraOverlay` | 950–1050 | Webcam feed overlay widget |
| `GestureCanvas` | 1050–1150 | Transparent hand-landmark visualization |
| `DropZone` | 1150–1250 | File drag-and-drop area with progress |
| `AccentPicker` | 1250–1300 | Live accent color preview + apply |
| `_RootShim` | 3506–3514 | Tkinter-compatibility shim (`quit()` fix at 3513) |
| `JarvisUI` | 3517–3627 | Public API: state, log, camera, content, panels |

### 14.2 Holographic Face

- Animated GIF frames rendered with OpenGL shader
- Color tinted by active theme's `glow_color`
- Pulsing/talking animation synchronized with audio state
- Transparent overlay — sits above all other windows

### 14.3 State Indicators

| State | Face Animation | Ring Color | Ring Text |
|---|---|---|---|
| SLEEP | Dim, idle pulse | Dim gray | "SLEEP" |
| LISTENING | Bright, listening ripple | Blue | "LISTENING" |
| THINKING | Spinning thought bubble | Purple | "THINKING" |
| SPEAKING | Talking mouth animation | Green (pulse) | "SPEAKING" |
| MUTED | Static, muted symbol | Red (dim) | "MUTED" |
| ERROR | Glitch effect | Red (blink) | "ERROR" |
| READING_NEWS | Scroll animation | Yellow (pulse) | "NEWS" |

### 14.4 Sidebar

Right-side panel with three tabs:

- **Log** — real-time activity log (color-coded by level: INFO/WARN/ERROR/SYS)
- **Settings** — tabs for Audio (STT/TTS), Memory, Voice, API Keys
- **Files** — drag-and-drop file upload zone with progress bars

---

## 15. Security & Encryption

### 15.1 API Key Encryption (`in use by prompt_reconfig`)

API keys are stored in `data/api_keys.json` encrypted with AES-256-CBC.

```python
# Encryption flow (dashboard/server.py)
key = PBKDF2(password, salt, dkLen=32, count=100000)
cipher = AES.new(key, AES.MODE_CBC, iv)
ciphertext = cipher.encrypt(pad(plaintext))
```

### 15.2 Dashboard Encryption

- AES-256-CBC for all WebSocket messages
- PBKDF2-HMAC-SHA256 key derivation (100k iterations)
- Salt and IV regenerated per session
- Visual badge showing encryption status in dashboard header

### 15.3 Input Validation

All user inputs sanitized before shell execution. File paths validated with allowlist/blocklist patterns. Command injection protection in `computer_control.py`.

---

## 16. API Integrations

| Service | Purpose | Key Required | File |
|---|---|---|---|
| Google Gemini | Live conversation AI | Yes | `main.py` |
| Google Custom Search | Web search action | Yes | `actions/web_search.py` |
| Google Flights | Flight search | No (scraping) | `actions/flight_finder.py` |
| OpenWeatherMap | Weather reports | Yes | `actions/weather_report.py` |
| Ollama | Local LLM backend | No | `core/llm_client.py` |
| OpenAI-compatible | Alternative LLM backend | Varies | `core/llm_client.py` |
| YouTube Data API | YouTube search | Yes | `actions/youtube_video.py` |
| Selenium | Browser automation | No | `actions/browser_control.py` |
| IMAP | Email checking | Yes | `actions/proactive.py` |
| Twilio (optional) | SMS sending | Yes | `actions/send_message.py` |

---

## 17. Troubleshooting

### Common Issues

| Symptom | Cause | Solution |
|---|---|---|
| `_RootShim` has no attribute `quit` | Using Tkinter-based runner | Use `JarvisUI` (PyQt6) or add `quit()` shim (`ui.py:3513`) |
| No audio input | PyAudio / PortAudio missing | `pip install pipwin; pipwin install pyaudio` |
| Gemini API errors | Invalid or expired key | Reconfigure via settings overlay or `data/api_keys.json` |
| TTS not working | Missing voice / broken `pyttsx3` | Install SAPI voices on Windows, or `espeak` on Linux |
| Dashboard won't connect | Port conflict or encryption mismatch | Change port in settings, verify password |
| Camera not detected | OpenCV build missing codecs | `pip install opencv-python-headless` |
| Selenium fails | ChromeDriver version mismatch | `pip install webdriver-manager` |
| Memory file corrupt | Concurrent write | Delete `data/long_term.json`, restart |

### Debug Mode

```bash
# Enable verbose logging
$env:LOG_LEVEL = "DEBUG"
python main.py
```

### Health Check

```bash
python -c "
from core.pipeline import Pipeline
p = Pipeline()
assert p.state == 'SLEEP'
print('Pipeline OK')
"
```

---

## 18. File Management

### 18.1 File Controller (`actions/file_controller.py`)

```python
class FileController:
    def list_directory(self, path: str) -> list
    def read_file(self, path: str) -> str
    def write_file(self, path: str, content: str)
    def move_file(self, src: str, dst: str)
    def copy_file(self, src: str, dst: str)
    def delete_file(self, path: str)
    def search_files(self, pattern: str, root: str) -> list
    def get_file_info(self, path: str) -> dict
```

### 18.2 File Processor (`actions/file_processor.py`)

Intelligent file analysis:

- **Code analysis** — detect language, lint, complexity
- **File summarization** — extract key points from documents
- **Type detection** — MIME type + extension validation
- **Size management** — chunk large files for processing

### 18.3 Dashboard File Upload

- Drag-and-drop or click-to-browse
- Real-time progress bar (updates via WebSocket)
- AES-encrypted transfer
- Downloadable from dashboard file list

---

## 19. Database / Storage Schema

### 19.1 Memory Schema (`data/long_term.json`)

```json
{
  "identity": [
    {"timestamp": "ISO8601", "content": "User's name is John"}
  ],
  "preferences": [
    {"timestamp": "ISO8601", "content": "User prefers dark mode"}
  ],
  "projects": [...],
  "relationships": [...],
  "wishes": [...],
  "notes": [...]
}
```

Each entry: `{ "timestamp": str, "content": str }`

### 19.2 API Keys Schema (`data/api_keys.json`)

```json
{
  "gemini_api_key": "AES-256-CBC-encrypted-string",
  "google_cse_id": "...",
  "google_cse_api_key": "...",
  "weather_api_key": "...",
  "dashboard_password_hash": "..."
}
```

### 19.3 Runtime State (in-memory, not persisted)

- Conversation history (`main.py`: `conversation_history: list[dict]`)
- Pipeline state (enum: SLEEP/LISTENING/THINKING/SPEAKING/etc.)
- Proactive event queue (`actions/proactive.py`: `event_queue: Queue`)
- WebSocket connections (`dashboard/server.py`: `active_connections: set`)

---

## 20. Development & Building

### 20.1 Project Structure

```
Mark-L/
├── main.py              # Orchestrator (1524 lines)
├── ui.py                # PyQt6 HUD (3654 lines)
├── launcher.py          # One-click launcher
├── setup.py             # Package setup
├── requirements.txt     # Dependencies
├── App_Feature.md       # This file
├── core/
│   ├── config.py        # Core configuration
│   ├── pipeline.py      # State machine + EventBus
│   ├── events.py        # Typed event classes
│   ├── history.py       # Conversation history
│   ├── llm_client.py    # Local LLM client
│   ├── stt.py           # Speech-to-text
│   ├── tts.py           # Text-to-speech
│   ├── installer.py     # Dependency installer
│   └── prompt.txt       # System prompt
├── memory/
│   ├── memory_manager.py # Long-term memory
│   └── config_manager.py # Memory configuration
├── config/
│   ├── identity.py      # User/assistant identity
│   ├── themes.py        # Holographic theme system
│   └── api_keys.json    # Encrypted keys
├── dashboard/
│   ├── server.py        # FastAPI dashboard server
│   └── static/
│       ├── login.html   # Dashboard login
│       ├── app.html     # Dashboard main UI
│       └── crypto.js    # Client-side encryption
├── actions/
│   ├── __init__.py      # Action registry
│   ├── web_search.py
│   ├── proactive.py
│   ├── system_monitor.py
│   ├── background_monitor.py
│   ├── screen_processor.py
│   ├── gesture_controller.py
│   ├── computer_control.py
│   ├── computer_settings.py
│   ├── browser_control.py
│   ├── file_controller.py
│   ├── file_processor.py
│   ├── open_app.py
│   ├── code_helper.py
│   ├── dev_agent.py
│   ├── flight_finder.py
│   ├── game_updater.py
│   ├── desktop.py
│   ├── reminder.py
│   ├── send_message.py
│   ├── weather_report.py
│   └── youtube_video.py
├── data/                # Runtime data (auto-created)
├── logs/                # Log output
└── models/              # ML models
```

### 20.2 Building Executables

```bash
# PyInstaller
pip install pyinstaller
pyinstaller --onefile --windowed --icon=icon.ico --add-data "faces;faces" --add-data "sounds;sounds" main.py
```

### 20.3 Testing

The project does not currently have a dedicated test suite. Manual testing approach:

1. Launch with `python main.py`
2. Verify HUD appears with holographic face
3. Test voice: say wake word → listen → speak command
4. Test keyboard: type in input bar → press Enter
5. Test actions: "search the web for Python", "what's my CPU usage?"
6. Test dashboard: open `http://localhost:port` → login → chat
7. Test camera: enable in settings → verify overlay
8. Test theme: cycle through presets in settings

---

## 21. Dependencies

### Core (`requirements.txt`)

| Package | Version | Purpose |
|---|---|---|
| PyQt6 | >=6.5 | UI framework |
| google-genai | latest | Gemini API |
| pyttsx3 | latest | Offline TTS |
| SpeechRecognition | latest | STT |
| pyaudio | latest | Audio I/O |
| opencv-python | >=4.8 | Camera + vision |
| pytesseract | latest | Screen OCR |
| mediapipe | latest | Gesture recognition |
| fastapi | latest | Dashboard server |
| uvicorn | latest | ASGI server |
| websockets | latest | Real-time dashboard |
| pycryptodome | latest | AES encryption |
| requests | latest | HTTP client |
| selenium | latest | Browser automation |
| Pillow | >=10 | Image processing |
| numpy | >=1.24 | Numerical ops |

### Optional

| Package | Purpose |
|---|---|
| gTTS + pygame | Online TTS fallback |
| pocketsphinx | Wake word detection |
| twilio | SMS sending |
| webdriver-manager | Auto ChromeDriver |
| openai | OpenAI-compatible LLM |

---

## 22. Configuration Reference

### `config/identity.py`

```python
ASSISTANT_NAME = "JARVIS"       # How the AI refers to itself
USER_NAME = "User"              # How the AI refers to you
WAKE_WORD = "jarvis"            # Wake word (lowercase)
TTS_RATE = 190                  # Speech rate (wpm)
TTS_VOLUME = 0.9                # Speech volume (0.0–1.0)
TTS_VOICE_ID = None             # None = default voice
STT_ENERGY_THRESHOLD = 300      # Mic sensitivity
STT_PAUSE_THRESHOLD = 0.8       # Seconds of silence = end of utterance
VISION_INTERVAL = 30            # Screen capture interval (seconds)
VISION_ENABLED = True           # Enable/disable vision pipeline
DASHBOARD_ENABLED = True        # Enable/disable dashboard server
DASHBOARD_PORT = 8443           # Dashboard server port
DASHBOARD_PASSWORD = "admin"    # Dashboard login password
PROACTIVE_ENABLED = True        # Enable/disable proactive engine
PROACTIVE_INTERVAL = 60         # Proactive check interval (seconds)
```

### `config/themes.py`

| Theme | Primary | Accent | Glow |
|---|---|---|---|
| `cyber_amber` | Amber | Orange | Orange glow |
| `cyber_blue` | Blue | Cyan | Blue glow |
| `cyber_purple` (default) | Purple | Magenta | Purple glow |
| `cyber_green` | Green | Lime | Green glow |
| `cyber_red` | Red | Crimson | Red glow |

### `memory/config_manager.py`

| Category | Max Entries | Priority |
|---|---|---|
| identity | 20 | 10 (highest) |
| preferences | 50 | 8 |
| relationships | 20 | 7 |
| projects | 30 | 6 |
| wishes | 20 | 5 |
| notes | 50 | 4 |

---

## 23. Recommendations

### Short-Term

1. **Add a test suite** — `pytest` with mocking for STT/TTS/LLM clients to enable CI
2. **Type hints** — Many modules lack complete type annotations; add `pyright` strict checking
3. **Logging framework** — Replace `print()` with `logging` module throughout (currently mixed)
4. **Error recovery** — Add auto-restart for crashed threads (vision, proactive)
5. **CSS/UI polish** — Dashboard HTML/CSS could benefit from responsive layout for mobile

### Medium-Term

6. **Plugin system** — Allow third-party actions via a simple `actions/plugins/` hot-load directory
7. **Wake word engine** — Replace `pocketsphinx` with a modern engine (Porcupine, OpenWakeWord)
8. **Multi-language TTS** — Add Coqui TTS or OpenAI TTS as optional backends
9. **Memory search** — Upgrade memory recall from substring to embeddings-based semantic search
10. **Profile system** — Multiple user profiles with separate memory/config namespaces

### Long-Term

11. **Local wake word + STT** — Fully offline voice pipeline (whisper.cpp + openwakeword)
12. **Vision upgrade** — Replace `pytesseract` with a modern OCR (PaddleOCR, Surya)
13. **Mobile companion app** — React Native client for the dashboard WebSocket
14. **Home automation** — Add MQTT/HomeAssistant bridge for smart home control
15. **Distributed architecture** — Split orchestrator from UI for remote agent deployment

---

*This document is append-only. When adding new features, add a new section or subsection. Never rewrite sections from scratch — preserve the history and context of existing content.*
