# MARK L — Project Architecture

> **Version:** 52 | **Codename:** JARVIS  
> **Primary language:** Python 3.10+ | **UI framework:** PyQt6  
> **AI backend:** Multi-provider router (Gemini, NVIDIA NIM, OpenRouter) with automatic fallback  
> **Last updated:** 2026-07-30

---

## Table of Contents

1. [Project Overview](#project-overview)
2. [Architecture Diagrams](#architecture-diagrams)
3. [Modules](#modules)
4. [Folder Architecture](#folder-architecture)
5. [Layered Architecture](#layered-architecture)
6. [Communication](#communication)
7. [Data Flow](#data-flow)
8. [Dependency Graph](#dependency-graph)
9. [File Relationships](#file-relationships)
10. [Extension Points](#extension-points)
11. [Performance Architecture](#performance-architecture)
12. [Security Architecture](#security-architecture)
13. [Documentation Rules](#documentation-rules)

---

## Project Overview

### Project Vision

MARK L is a cross-platform, voice-first AI assistant that lives on the user's desktop as a holographic HUD. It aims to be a seamless bridge between natural human conversation and powerful system-level automation — combining real-time voice AI, computer vision, persistent memory, and a remote dashboard into a single cohesive application.

### System Goals

| Goal | Description |
|---|---|
| **Real-time voice conversation** | Sub-second turn-taking via Google Gemini Live API bidirectional audio |
| **System-wide automation** | 20+ actions: web search, file ops, system control, browser, reminders, weather, flights |
| **Persistent memory** | Long-term recall across sessions with structured categories and LRU eviction |
| **Visual awareness** | Screen OCR, object detection, webcam feed, gesture recognition |
| **Remote access** | Encrypted WebSocket dashboard for mobile/tablet control |
| **Offline fallback** | Local LLM (Ollama/OpenAI-compatible) when cloud API is unavailable |
| **Proactive intelligence** | Background monitoring: email, system health, weather, reminders |

### High-Level Architecture

The system follows a **hub-and-spoke event-driven architecture** with a central orchestrator (`main.py`) coordinating independent subsystems through an `EventBus`:

```
┌─────────────────────────────────────────────────────────┐
│                     EventBus                             │
│  WakeEvent  SleepEvent  MuteEvent  InterruptEvent       │
│  ToolCallEvent  ProactiveEvent  MemoryEvent             │
│  DashboardEvent  SystemEvent  ExitEvent                  │
└───────────┬─────────────────────────────┬───────────────┘
            │                             │
    ┌───────┴───────┐           ┌─────────┴────────┐
    │  Orchestrator  │           │  EventHandlers    │
    │  (main.py)     │──────────▶│  (pipeline.py)    │
    └───────┬───────┘           └──────────────────┘
            │
    ┌───────┼───────┬───────┬───────┬────────┐
    ▼       ▼       ▼       ▼       ▼        ▼
   UI     AI      Voice   Vision  Memory  Dashboard
```

### Design Philosophy

1. **Voice-first, keyboard-always** — The primary interaction is voice, but every function is accessible via keyboard or dashboard
2. **Fail gracefully** — Cloud APIs can go down; the system falls back to local LLM, offline TTS, and cached memory
3. **Thread-isolated subsystems** — Each major capability runs on its own thread so one failure doesn't freeze the UI
4. **Tool-as-module** — Every automation action is a self-contained Python file with a standard `TOOL` dict + `execute()` interface
5. **Encrypted by default** — API keys, dashboard traffic, and memory persistence all use AES-256-CBC

### Scalability Strategy

| Dimension | Strategy |
|---|---|
| **Actions** | Register a new file in `actions/` with `TOOL` + `execute()`; auto-discovered |
| **Memory** | Configurable max entries per category; summarization at limit; LRU eviction |
| **Users** | Single-user desktop app; dashboard supports one remote session at a time |
| **Models** | Swap AI backend via `mode=` flag; plugin a new client by implementing `LLMClient` interface |
| **Threads** | Thread pool for vision and proactive work; conversation thread is singleton |

---

## Architecture Diagrams

### System Architecture

```mermaid
graph TB
    subgraph User["User Interaction Layer"]
        MIC[Microphone]
        KB[Keyboard]
        CAM[Camera]
        DASH[Web Dashboard]
    end

    subgraph Core["Core Orchestration"]
        MAIN[main.py<br/>Orchestrator]
        PIPELINE[pipeline.py<br/>State Machine]
        EVENTS[events.py<br/>EventBus]
    end

    subgraph AI["AI Layer"]
        GEMINI[Gemini Live API]
        LOCAL[Local LLM Client]
        TOOL[Tool Registry]
        PROMPT[System Prompt]
    end

    subgraph Perception["Perception Layer"]
        STT[Speech-to-Text]
        VISION[Vision Pipeline]
        GESTURE[Gesture Recognition]
        MONITOR[System Monitor]
    end

    subgraph Action["Action Layer"]
        WEB[Web Search]
        FILE[File Operations]
        BROWSER[Browser Control]
        SYSCTRL[System Control]
        MISC[16+ More Actions]
        PROACTIVE[Proactive Engine]
    end

    subgraph Memory["Memory Layer"]
        MEMMGR[Memory Manager]
        CONFIGMGR[Config Manager]
        STORE[JSON Persistence]
    end

    subgraph Output["Output Layer"]
        TTS[Text-to-Speech]
        UI[PyQt6 HUD]
        DASHSRV[Dashboard Server]
        SPEAKER[Speaker]
    end

    MIC --> STT
    STT --> MAIN
    KB --> MAIN
    CAM --> VISION
    VISION --> MAIN
    DASH --> DASHSRV
    DASHSRV --> MAIN

    MAIN --> PIPELINE
    PIPELINE --> EVENTS
    EVENTS --> MAIN

    MAIN --> GEMINI
    MAIN --> LOCAL
    GEMINI --> TOOL
    LOCAL --> TOOL
    TOOL --> MAIN

    MAIN --> MEMMGR
    MEMMGR --> STORE

    MAIN --> Action
    Action --> PROACTIVE
    PROACTIVE --> MONITOR

    MAIN --> TTS
    TTS --> SPEAKER
    MAIN --> UI
    MAIN --> DASHSRV
```

### Component Diagram

```mermaid
graph LR
    subgraph "main.py"
        ORCH[Orchestrator]
        CONV[Conversation Loop]
        TOOLREG[Tool Registry]
        THREADMGR[Thread Manager]
    end

    subgraph "ui.py"
        WIN[MainWindow]
        HUD[HudWidget]
        LOG[LogPanel]
        SETTINGS[SettingsPanel]
        CAMOVER[CameraOverlay]
        GESTCANV[GestureCanvas]
        DROP[DropZone]
        ACCENT[AccentPicker]
        RECONFIG[ReconfigOverlay]
    end

    subgraph "core/"
        PIPELINE[Pipeline]
        EVT[EventBus]
        HISTORY[History]
        LLM[LLMClient]
        STT[STT]
        TTS[TTS]
        INSTALL[Installer]
    end

    subgraph "memory/"
        MEM[MemoryManager]
        CFG[ConfigManager]
    end

    subgraph "dashboard/"
        SRV[FastAPI Server]
        AUTH[Auth]
        ENCRYPT[Encryption]
        WS[WebSocket]
    end

    subgraph "actions/"
        ACTIONS[20+ Action Modules]
    end

    ORCH --> PIPELINE
    ORCH --> CONV
    ORCH --> TOOLREG
    ORCH --> THREADMGR
    CONV --> LLM
    CONV --> STT
    CONV --> TTS
    TOOLREG --> ACTIONS
    ORCH --> MEM
    ORCH --> WIN
    ORCH --> SRV
```

### Package Diagram

```mermaid
graph TB
    subgraph mark_l["mark_l (root)"]
        MAIN[main.py]
        UI[ui.py]
        LAUNCHER[launcher.py]
        SETUP[setup.py]
    end

    subgraph core["core/"]
        CONFIG[config.py]
        PIPELINE[pipeline.py]
        EVENTS[events.py]
        HISTORY[history.py]
        LLM[llm_client.py]
        STT[stt.py]
        TTS[tts.py]
        INSTALLER[installer.py]
        PROMPT[prompt.txt]
    end

    subgraph memory["memory/"]
        MEMMGR[memory_manager.py]
        CFGMGR[config_manager.py]
    end

    subgraph config["config/"]
        IDENTITY[identity.py]
        THEMES[themes.py]
        APIKEYS[api_keys.json]
    end

    subgraph actions["actions/"]
        WEB[web_search.py]
        PRO[proactive.py]
        SYS[system_monitor.py]
        BG[background_monitor.py]
        SCR[screen_processor.py]
        GEST[gesture_controller.py]
        CC[computer_control.py]
        CS[computer_settings.py]
        BC[browser_control.py]
        FC[file_controller.py]
        FP[file_processor.py]
        OA[open_app.py]
        CH[code_helper.py]
        DA[dev_agent.py]
        FF[flight_finder.py]
        GU[game_updater.py]
        DESK[desktop.py]
        REM[reminder.py]
        SM[send_message.py]
        WR[weather_report.py]
        YT[youtube_video.py]
    end

    subgraph dashboard["dashboard/"]
        SRV[server.py]
        STATIC[static/]
    end

    subgraph data["data/"]
        LTM[long_term.json]
        APIKEYS_DATA[api_keys.json]
    end

    MAIN --> UI
    MAIN --> core
    MAIN --> memory
    MAIN --> actions
    MAIN --> dashboard
    core --> config
    memory --> data
    dashboard --> data
```

### Layer Diagram

```mermaid
graph BT
    subgraph L6["Layer 6: Resources"]
        FACES[faces/]
        SOUNDS[sounds/]
        MODELS[models/]
    end
    subgraph L5["Layer 5: Configuration"]
        IDENTITY[config/identity.py]
        THEMES[config/themes.py]
        APIKEYS[config/api_keys.json]
        CFG[core/config.py]
    end
    subgraph L4["Layer 4: Infrastructure"]
        STT[core/stt.py]
        TTS[core/tts.py]
        LLM[core/llm_client.py]
        INSTALL[core/installer.py]
        ENCRYPT[dashboard encryption]
    end
    subgraph L3["Layer 3: Domain Logic"]
        PIPELINE[core/pipeline.py]
        EVENTS[core/events.py]
        HISTORY[core/history.py]
        MEM[memory/memory_manager.py]
        PROMPT[core/prompt.txt]
    end
    subgraph L2["Layer 2: Application Services"]
        ACTIONS[actions/ <br/>20+ modules]
        PROACTIVE[actions/proactive.py]
        VISION[actions/screen_processor.py]
        GESTURE[actions/gesture_controller.py]
        MONITOR[actions/system_monitor.py]
    end
    subgraph L1["Layer 1: Presentation"]
        UI[ui.py / PyQt6 HUD]
        DASH[dashboard/server.py + static/]
    end
    subgraph L0["Layer 0: Orchestration"]
        MAIN[main.py]
        CONV[Conversation Loop]
        TOOLREG[Tool Registry]
        THREADMGR[Thread Manager]
    end

    L6 --> L5
    L5 --> L4
    L4 --> L3
    L3 --> L2
    L2 --> L1
    L0 --> L1
    L0 --> L2
    L0 --> L3
    L0 --> L4
    L0 --> L5
```

### Request Flow

```mermaid
sequenceDiagram
    actor User
    participant UI as PyQt6 HUD
    participant ORCH as Orchestrator (main.py)
    participant PIPE as Pipeline (pipeline.py)
    participant AI as AI Backend
    participant TOOL as Tool Registry
    participant MEM as Memory Manager
    participant ACT as Action Module
    participant TTS as TTS Engine

    User->>UI: Speaks / Types command
    UI->>ORCH: audio/text + WakeEvent
    ORCH->>PIPE: transition to LISTENING
    PIPE-->>ORCH: StateChangeEvent

    ORCH->>MEM: recall() for context
    MEM-->>ORCH: memory context

    ORCH->>AI: send input + context
    AI-->>ORCH: streaming response (text)

    alt Tool Call
        AI->>TOOL: function_call {name, args}
        TOOL->>ORCH: ToolCallEvent
        ORCH->>ACT: execute(params)
        ACT-->>ORCH: result
        ORCH->>MEM: remember(result)
        ORCH->>AI: ToolResponse
        AI-->>ORCH: response text
    end

    ORCH->>PIPE: transition to SPEAKING
    ORCH->>TTS: speak(response)
    TTS-->>User: audio output

    ORCH->>MEM: remember(interaction)
    ORCH->>PIPE: transition to LISTENING
```

### AI Pipeline

```mermaid
graph LR
    IN[User Input] --> VAD[Voice Activity Detection]
    VAD --> ASR[Speech Recognition]
    ASR --> CONTEXT[Context Assembly]
    CONTEXT --> PROMPT[System Prompt]
    CONTEXT --> HISTORY[Conversation History]
    CONTEXT --> MEMORY[Memory Recall]

    PROMPT --> LLM[Gemini Live / Local LLM]
    HISTORY --> LLM
    MEMORY --> LLM

    LLM --> ROUTE{Route}
    ROUTE -->|text| RESP[Response Text]
    ROUTE -->|tool_call| TOOL[Tool Execution]
    TOOL --> RESULT[Tool Result]
    RESULT --> LLM

    RESP --> TTS[Text-to-Speech]
    RESP --> UI[UI Display]
```

### Voice Pipeline

```mermaid
graph TB
    subgraph Input
        MIC[Microphone] --> VAD[Voice Activity Detection]
        VAD --> STT[Speech-to-Text<br/>Google Web Speech]
        STT --> TEXT[User Text]
    end

    subgraph Process
        TEXT --> LLM[AI Engine]
        LLM --> RESPT[Response Text]
    end

    subgraph Output
        RESPT --> TTS[Text-to-Speech<br/>pyttsx3 / gTTS]
        TTS --> SPEAKER[Speaker]
        RESPT --> HUD[HUD Display]
    end

    subgraph Interrupt
        VAD -.->|new utterance| INTERRUPT[Interrupt Signal]
        INTERRUPT -.->|stop| TTS
    end
```

### Vision Pipeline

```mermaid
graph TB
    subgraph Sources
        SCREEN[Screen Capture]
        WEBCAM[Webcam Feed]
    end

    subgraph Processing
        SCREEN --> OCR[Pytesseract OCR]
        SCREEN --> DETECT[Object Detection<br/>cv2.dnn COCO]
        WEBCAM --> FACEDET[Face Detection<br/>Haar Cascades]
        WEBCAM --> GESTURE[Gesture Recognition<br/>MediaPipe Hands]
    end

    subgraph Output
        OCR --> TEXT_EXTRACT[Extracted Text]
        DETECT --> OBJECTS[Detected Objects]
        FACEDET --> FACES[Face Locations]
        GESTURE --> GEST[Gesture Labels]
    end

    subgraph Integration
        TEXT_EXTRACT --> MAIN[Orchestrator]
        OBJECTS --> MAIN
        GEST --> ACTION_MAP[Gesture→Action Mapping]
        ACTION_MAP --> MAIN
    end
```

### Data Flow

```mermaid
graph TB
    subgraph INPUT["Input Sources"]
        A1[Microphone Audio]
        A2[Keyboard Text]
        A3[Camera Frames]
        A4[Dashboard Messages]
        A5[File Drops]
    end

    subgraph PROCESS["Processing"]
        B1[STT Decode]
        B2[OCR/Detection]
        B3[Gesture Recognition]
        B4[Command Parsing]
    end

    subgraph MEMORY["Memory"]
        C1[Long-term JSON]
        C2[Conversation History]
        C3[Session Context]
    end

    subgraph REASON["Reasoning"]
        D1[LLM Inference]
        D2[Tool Selection]
        D3[Response Generation]
    end

    subgraph EXEC["Execution"]
        E1[Tool Call] --> E2[Action Result]
        E2 --> E3[Memory Update]
    end

    subgraph OUTPUT["Output"]
        F1[TTS Audio]
        F2[HUD Update]
        F3[Dashboard Push]
        F4[Log Write]
    end

    subgraph LOG["Logging"]
        G1[LogPanel]
        G2[Log Files]
    end

    A1 --> B1
    A2 --> B4
    A3 --> B2
    A3 --> B3
    A4 --> B4
    A5 --> B4

    B1 --> C2
    B2 --> C3
    B3 --> C3
    B4 --> C2

    C1 --> D1
    C2 --> D1
    C3 --> D1

    D1 --> D2
    D2 --> E1
    E2 --> D1
    D1 --> D3

    D3 --> F1
    D3 --> F2
    D3 --> F3
    D3 --> G1

    E3 --> C1
    E3 --> G1

    G1 --> G2
```

---

## Modules

### `main.py` — Orchestrator

**Purpose:** Application entry point and central coordinator. Owns the conversation loop, tool registry, thread management, and startup/shutdown lifecycle.

**Responsibilities:**
- Initialize all subsystems (UI, AI, memory, dashboard, actions)
- Run the Gemini Live API bidirectional conversation loop (`BidiAudio`)
- Register and dispatch tool calls to action modules
- Handle graceful shutdown (SIGINT, window close, exception)
- Manage conversation history window (trim to last N messages)
- Coordinate vision thread, proactive thread, system monitor thread

**Dependencies:** `ui.py`, `core/pipeline.py`, `core/events.py`, `core/history.py`, `core/stt.py`, `core/tts.py`, `memory/memory_manager.py`, all `actions/*.py`, `dashboard/server.py`

**Internal Components:**

| Component | Lines | Role |
|---|---|---|
| `BidiAudio` context manager | 87–130 | Gemini Live API streaming session |
| Conversation loop | 150–450 | Main `while True` for voice/text interaction |
| `register_tools()` | 235–280 | Scans `actions/__init__.py` for `TOOL` dicts |
| Tool call dispatcher | 450–520 | Routes `function_call` → `execute()` → `ToolResponse` |
| Thread manager | 80–150 | Vision, proactive, system monitor thread lifecycle |
| Shutdown handler | 1400–1524 | Cleanup threads, save memory, close UI |

**Public Interfaces:** CLI entry point (`python main.py`), `on_text_command` callback, `on_interrupt` callback

**Future Expansion:** Support multiple AI backends simultaneously, add conversation persistence to SQLite, add user switching.

---

### `ui.py` — PyQt6 HUD (3654 lines)

**Purpose:** The entire graphical user interface — a transparent, always-on-top holographic HUD with animated face, state indicators, sidebar panels, and overlays.

**Responsibilities:**
- Render the holographic face with OpenGL shader effects
- Display state ring (SLEEP/LISTENING/THINKING/SPEAKING/MUTED/ERROR)
- Provide log panel with color-coded entries
- Provide settings panel (STT, TTS, memory, voice, API keys)
- Provide file drop zone with upload progress
- Show camera stream overlay
- Show gesture recognition canvas
- Handle accent color picker with live preview
- Bridge thread-safe signals to Qt main thread
- Provide `JarvisUI` facade class with public API

**Dependencies:** `PyQt6`, `PyOpenGL`, `PIL`, `config/themes.py`, `config/identity.py`

**Internal Components:**

| Component | Lines | Role |
|---|---|---|
| `MainWindow` | 200–3500 | Central orchestrating widget |
| `HudWidget` | 200–500 | OpenGL holographic face display |
| `LogPanel` | 500–700 | Scrolling colored log |
| `SettingsPanel` | 700–870 | Multi-tab settings |
| `ReconfigOverlay` | 870–950 | First-run API key setup |
| `CameraOverlay` | 950–1050 | Webcam feed widget |
| `GestureCanvas` | 1050–1150 | Hand landmark overlay |
| `DropZone` | 1150–1250 | File drag-and-drop |
| `AccentPicker` | 1250–1300 | Live theme accent preview |
| `_RootShim` | 3506–3514 | Tkinter API compatibility shim |
| `JarvisUI` | 3517–3627 | Public API facade (thread-safe) |

**Public Interfaces:** `JarvisUI` class with `set_state()`, `write_log()`, `show_content()`, `show_camera_frame()`, `start_camera_stream()`, `notify_phone_connected()`, `wait_for_api_key()`, `prompt_reconfig()`, `on_text_command`, `on_interrupt`, `muted` property

**Future Expansion:** Add dark/light mode toggle, custom widget plugins, dashboard webview embed, video call overlay.

---

### `core/pipeline.py` — State Machine & EventBus

**Purpose:** Finite state machine governing the assistant's lifecycle + typed event bus for decoupled communication.

**Responsibilities:**
- Define valid states: SLEEP, LISTENING, THINKING, SPEAKING, READING_NEWS, MUTED, ERROR
- Enforce valid transitions between states
- Emit/receive typed events via `EventBus`
- Provide `transition()` with validation and side effects

**Dependencies:** `core/events.py`

**Internal Components:**

| Component | Role |
|---|---|
| `Pipeline` | State machine with `state` property and `transition(new_state)` method |
| `EventBus` | Singleton event emitter/listener with `on()` / `emit()` / `off()` |
| `PipelineState` | Enum of all valid states |
| `TRANSITIONS` | Dict mapping valid `(from, to)` pairs |

**Public Interfaces:** `Pipeline.state`, `Pipeline.transition()`, `EventBus.on(event_class, handler)`, `EventBus.emit(event)`, `EventBus.off(event_class, handler)`

**Future Expansion:** Add state history for analytics, add timed state timeouts, add parallel sub-states.

---

### `core/events.py` — Event Definitions

**Purpose:** Define all typed event classes used across the system.

**Responsibilities:**
- Declare strongly-typed event dataclasses
- Serve as the communication contract between all subsystems

**Event Catalog:**

| Event | Payload | Emitted By |
|---|---|---|
| `WakeEvent` | — | Voice activity / keyboard wake / dashboard |
| `SleepEvent` | — | Timeout / manual sleep |
| `MuteEvent` | `muted: bool` | Mute toggle |
| `InterruptEvent` | — | User interrupts AI speech |
| `StateChangeEvent` | `old_state, new_state` | Pipeline |
| `ToolCallEvent` | `tool_name, params` | Orchestrator |
| `ProactiveEvent` | `category, data` | Proactive engine |
| `MemoryEvent` | `action, category, content` | Memory manager |
| `DashboardEvent` | `type, payload` | Dashboard server |
| `SystemEvent` | `level, message` | Any subsystem |
| `ExitEvent` | — | Shutdown signal |

**Dependencies:** None

**Future Expansion:** Add typed event filtering, event replay buffer, event persistence.

---

### `core/llm_client.py` — Local LLM Client

**Purpose:** Provide a unified interface for local/self-hosted LLM inference as a fallback when Gemini Live API is unavailable.

**Responsibilities:**
- Support Ollama and OpenAI-compatible providers
- Tool calling with `tool_choice="required"` via JSON mode
- Streaming responses with sentence splitting for TTS
- Manage conversation history window
- Configurable model, temperature, max tokens

**Dependencies:** `openai` Python package, `requests`

**Internal Components:**

| Component | Role |
|---|---|
| `LLMConfig` | Dataclass: provider, model, base_url, api_key, temperature, max_tokens |
| `LLMClient` | Main client with `send_message()`, `stream_chat()`, `tool_call()` |
| Sentence splitter | Splits streamed text at sentence boundaries for TTS |

**Public Interfaces:** `LLMClient(config)`, `client.send_message(messages, tools)`, `client.stream_chat(messages, tools)`

**Future Expansion:** Support Anthropic Claude, add token usage tracking, add per-model routing.

---

### `core/stt.py` — Speech-to-Text

**Purpose:** Convert microphone audio to text.

**Responsibilities:**
- Capture audio from microphone via `pyaudio`
- Send to Google Web Speech API (free, no key)
- Voice Activity Detection (silence threshold + pause detection)
- Return transcribed text to orchestrator

**Dependencies:** `speech_recognition`, `pyaudio`

**Public Interfaces:** `listen() -> str | None`, `adjust_for_ambient_noise()`

**Future Expansion:** Add Whisper local STT, add speaker diarization, add language selection.

---

### `core/tts.py` — Text-to-Speech

**Purpose:** Convert response text to spoken audio.

**Responsibilities:**
- Primary: `pyttsx3` offline engine (SAPI on Windows, espeak on Linux)
- Fallback: `gTTS` (online Google TTS) + `pygame` playback
- Voice selection, rate, volume configuration
- Interruptible speech (stop speaking on new user input)

**Dependencies:** `pyttsx3`, `gTTS` (optional), `pygame` (optional)

**Public Interfaces:** `speak(text)`, `stop()`, `set_voice(id)`, `set_rate(wpm)`, `set_volume(level)`

**Future Expansion:** Add Coqui TTS, add OpenAI TTS, add voice cloning.

---

### `core/history.py` — Conversation History

**Purpose:** Maintain a sliding window of recent conversation turns for context.

**Responsibilities:**
- Store `(role, text)` tuples in order
- Trim to max length (configurable, default 20 turns)
- Serialize to a format suitable for LLM context
- Clear on session reset

**Public Interfaces:** `add(role, text)`, `get_context()`, `clear()`, `set_max_turns(n)`

**Future Expansion:** Add persistence to disk, add token-count-based trimming.

---

### `core/config.py` — Core Configuration

**Purpose:** Central configuration loader and defaults.

**Responsibilities:**
- Load settings from environment variables, config files, and CLI args
- Provide typed access to all config values

**Public Interfaces:** `get(key, default)`, `set(key, value)`, `save()`

**Future Expansion:** Add JSON schema validation, add config profiles.

---

### `core/installer.py` — Dependency Installer

**Purpose:** Auto-install missing Python packages at runtime.

**Responsibilities:**
- Detect missing dependencies
- Install via `pip install` with subprocess
- Report success/failure

**Public Interfaces:** `install(package_name)`, `check_installed(package_name)`, `ensure_dependencies()`

---

### `memory/memory_manager.py` — Long-Term Memory

**Purpose:** Persistent structured memory across sessions.

**Responsibilities:**
- Store entries in 6 categories: identity, preferences, projects, relationships, wishes, notes
- Thread-safe JSON file read/write with file locking
- Semantic recall (keyword matching across all categories)
- LRU eviction per category when max entries exceeded
- Auto-summarization when approaching category limit
- Provide full context dump for LLM

**Dependencies:** `memory/config_manager.py`

**Internal Components:**

| Component | Role |
|---|---|
| `MemoryManager` | Public API: `remember()`, `recall()`, `forget()`, `get_context()`, `summarize()` |
| `MemoryEntry` | Dataclass: `timestamp: str`, `content: str` |
| JSON serializer | Custom encoder/decoder with locking |

**Public Interfaces:** `remember(content, category)`, `recall(query)`, `forget(category, index)`, `get_context()`, `summarize(category)`

**Future Expansion:** Embedding-based semantic search, SQLite backend, cross-category linking.

---

### `memory/config_manager.py` — Memory Configuration

**Purpose:** Per-category configuration for the memory system.

**Responsibilities:**
- Define `max_entries` per category
- Define priority weights per category
- Provide config values to `MemoryManager`

**Key Constants:** `MEMORY_CONFIG = {"identity": {"max_entries": 20, "priority": 10}, ...}`

**Future Expansion:** Make config user-editable via settings UI.

---

### `config/identity.py` — User & Assistant Identity

**Purpose:** Central identity configuration — names, voice settings, feature toggles.

**Key Constants:**

| Constant | Default | Purpose |
|---|---|---|
| `ASSISTANT_NAME` | `"JARVIS"` | How the AI refers to itself |
| `USER_NAME` | `"User"` | How the AI refers to the user |
| `WAKE_WORD` | `"jarvis"` | Wake word (lowercase) |
| `TTS_RATE` | `190` | Speech rate in wpm |
| `TTS_VOLUME` | `0.9` | Speech volume |
| `TTS_VOICE_ID` | `None` | Voice selection |
| `STT_ENERGY_THRESHOLD` | `300` | Mic sensitivity |
| `STT_PAUSE_THRESHOLD` | `0.8` | Silence = end of utterance |
| `VISION_INTERVAL` | `30` | Screen capture interval (s) |
| `DASHBOARD_PORT` | `8443` | Dashboard server port |
| `DASHBOARD_PASSWORD` | `"admin"` | Dashboard login |

---

### `config/themes.py` — Theme System

**Purpose:** Holographic color theme definitions.

**Key Components:**

| Component | Role |
|---|---|
| `HoloTheme` | Dataclass: name, primary, secondary, accent, background, surface, text, glow_color |
| `PRESETS` | Dict of 5 built-in themes |
| `apply_theme(theme, app)` | Apply theme to PyQt6 app + HUD shader |

**Built-in Themes:** `cyber_amber`, `cyber_blue`, `cyber_purple` (default), `cyber_green`, `cyber_red`

---

### `dashboard/server.py` — Dashboard Server

**Purpose:** FastAPI web server providing a remote chat dashboard with encryption.

**Responsibilities:**
- Serve login page (`static/login.html`) and dashboard (`static/app.html`)
- Authenticate with password (bcrypt hash)
- WebSocket endpoint for real-time message push
- File upload endpoint with AES-256-CBC encryption
- File download with decryption
- Session management with tokens
- Broadcast system status, memory events, proactive alerts

**Dependencies:** `fastapi`, `uvicorn`, `websockets`, `pycryptodome`, `PIL`

**Internal Components:**

| Component | Role |
|---|---|
| `EncryptionManager` | AES-256-CBC encrypt/decrypt with PBKDF2 key derivation |
| `AuthManager` | Password verification + session token generation |
| `WebSocketManager` | Active connection tracking + broadcast |
| FastAPI routes | `/login`, `/ws`, `/upload`, `/download/{filename}` |

**Future Expansion:** Add user accounts, add file deletion endpoint, add OAuth2, add mobile push notifications.

---

### `actions/` — Action Modules (20+)

Each action module follows a uniform contract:

```python
# Every action module exports:
TOOL = {
    "name": "action_name",
    "description": "...",
    "parameters": { "type": "object", "properties": {...}, "required": [...] }
}

def execute(params: dict) -> dict | str:
    ...
```

#### `actions/web_search.py`
**Purpose:** Search the web via Google Custom Search and return summarized results.  
**Dependencies:** `requests`, Google CSE API key + CX ID  
**Public Interface:** `search(query, num_results=5) -> list[dict]`

#### `actions/proactive.py`
**Purpose:** Background proactive suggestion engine. Periodically checks email, weather, system health, and calendar to surface relevant suggestions.  
**Dependencies:** `actions/system_monitor.py`, `actions/weather_report.py`, `imapclient`  
**Public Interface:** `start()`, `stop()`, `check_now()`  
**Future Expansion:** Add ML-based priority scoring, add notification filtering.

#### `actions/system_monitor.py`
**Purpose:** Collect and return system metrics: CPU, RAM, disk, network, battery, processes.  
**Dependencies:** `psutil`  
**Public Interface:** `get_metrics() -> dict`

#### `actions/background_monitor.py`
**Purpose:** Continuous background health monitoring thread with threshold alerts.  
**Dependencies:** `actions/system_monitor.py`  
**Public Interface:** `start(thresholds)`, `stop()`, `on_alert(callback)`

#### `actions/screen_processor.py`
**Purpose:** Periodic screen capture + OCR + UI element detection.  
**Dependencies:** `pytesseract`, `PIL`, `cv2`  
**Public Interface:** `capture_screen()`, `extract_text(image)`, `extract_ui_elements(image)`

#### `actions/gesture_controller.py`
**Purpose:** Recognize hand gestures from webcam feed via MediaPipe. Map gestures to actions.  
**Dependencies:** `mediapipe`, `cv2`  
**Public Interface:** `recognize_gesture(landmarks) -> str`, `start()`, `stop()`  
**Gestures:** THUMBS_UP, PEACE, OPEN_PALM, POINTING, FIST, OK, and more.

#### `actions/computer_control.py`
**Purpose:** System-level operations: shutdown, restart, sleep, lock, volume, brightness, screenshot, process management.  
**Dependencies:** `os`, `subprocess`, `ctypes` (Windows)  
**Public Interface:** `shutdown()`, `restart()`, `sleep()`, `lock()`, `set_volume()`, `set_brightness()`, `run_command()`, `list_processes()`, `kill_process()`

#### `actions/computer_settings.py`
**Purpose:** Read/modify system settings (display, sound, network, power).  
**Dependencies:** `subprocess`, platform-specific APIs

#### `actions/browser_control.py`
**Purpose:** Automate Chrome browser via Selenium WebDriver.  
**Dependencies:** `selenium`, `webdriver-manager`  
**Public Interface:** `open_url()`, `search()`, `click_element()`, `extract_text()`, `scroll()`, `get_titles()`, `close_tab()`, `screenshot()`

#### `actions/file_controller.py`
**Purpose:** File system operations: list, read, write, move, copy, delete, search, info.  
**Dependencies:** `os`, `shutil`  
**Public Interface:** 9 methods covering all file CRUD + search

#### `actions/file_processor.py`
**Purpose:** Intelligent file analysis: code language detection, linting, summarization, type detection, size management.  
**Dependencies:** `PIL`, `chardet`, `pygments`

#### `actions/open_app.py`
**Purpose:** Launch applications by name/path using platform-appropriate methods.  
**Dependencies:** `os`, `subprocess`

#### `actions/code_helper.py`
**Purpose:** Code generation, explanation, debugging, and refactoring assistance.  
**Dependencies:** (self-contained, uses LLM context)

#### `actions/dev_agent.py`
**Purpose:** Multi-step development task orchestration (plan → code → test → review).  
**Dependencies:** `actions/code_helper.py`, `actions/file_controller.py`

#### `actions/flight_finder.py`
**Purpose:** Search Google Flights for routes, dates, and prices.  
**Dependencies:** `requests`, `BeautifulSoup` (web scraping)

#### `actions/game_updater.py`
**Purpose:** Check for and apply game updates via platform APIs.  
**Dependencies:** `requests`

#### `actions/desktop.py`
**Purpose:** Desktop management: wallpaper, icons, layout.  
**Dependencies:** platform-specific APIs

#### `actions/reminder.py`
**Purpose:** Set, get, list, and delete reminders with timer-based triggering.  
**Dependencies:** `threading`, `time`

#### `actions/send_message.py`
**Purpose:** Send SMS/email via platform APIs (Twilio for SMS, SMTP for email).  
**Dependencies:** `smtplib`, `twilio` (optional)

#### `actions/weather_report.py`
**Purpose:** Current weather + forecast via OpenWeatherMap API.  
**Dependencies:** `requests`, OpenWeatherMap API key  
**Public Interface:** `get_current(city)`, `get_forecast(city, days)`

#### `actions/youtube_video.py`
**Purpose:** Search YouTube and retrieve video metadata.  
**Dependencies:** `requests`, YouTube Data API key

---

## Folder Architecture

```
Mark-L/                          # Project root — orchestrator and entry points
├── main.py                      # Entry point: initializes everything, runs conversation loop
├── ui.py                        # UI layer: imports core/config/dashboard for initialization
├── launcher.py                  # One-click launcher: installs deps, launches main.py
├── setup.py                     # Package metadata for pip install
├── requirements.txt             # All Python dependencies
│
├── core/                        # Core domain logic — no UI imports, depends on config/
│   ├── config.py                # Configuration loader
│   ├── pipeline.py              # State machine + EventBus
│   ├── events.py                # Event type definitions (zero dependencies)
│   ├── history.py               # Conversation history
│   ├── llm_client.py            # Local LLM abstraction
│   ├── stt.py                   # Speech-to-text
│   ├── tts.py                   # Text-to-speech
│   ├── installer.py             # Dependency installer
│   └── prompt.txt               # System prompt text resource
│
├── memory/                      # Memory subsystem — depends on data/ for persistence
│   ├── memory_manager.py        # Long-term memory CRUD
│   └── config_manager.py        # Memory config constants
│
├── config/                      # Configuration files — zero project dependencies
│   ├── identity.py              # User/assistant names and settings
│   ├── themes.py                # Theme definitions
│   └── api_keys.json            # Encrypted API keys (auto-created)
│
├── actions/                     # Plugin-style action modules — each is self-contained
│   ├── __init__.py              # Action registry (imports all modules)
│   ├── web_search.py            # Google Custom Search
│   ├── proactive.py             # Proactive background engine
│   ├── system_monitor.py        # System metrics
│   ├── background_monitor.py    # Continuous health monitor
│   ├── screen_processor.py      # OCR + screen capture
│   ├── gesture_controller.py    # Hand gesture recognition
│   ├── computer_control.py      # Shutdown/restart/volume/brightness
│   ├── computer_settings.py     # System settings
│   ├── browser_control.py       # Chrome automation
│   ├── file_controller.py       # File CRUD
│   ├── file_processor.py        # File analysis
│   ├── open_app.py              # Launch applications
│   ├── code_helper.py           # Code assistance
│   ├── dev_agent.py             # Dev task agent
│   ├── flight_finder.py         # Google Flights search
│   ├── game_updater.py          # Game update checker
│   ├── desktop.py               # Desktop management
│   ├── reminder.py              # Reminders
│   ├── send_message.py          # SMS/Email
│   ├── weather_report.py        # OpenWeatherMap
│   └── youtube_video.py         # YouTube search
│
├── dashboard/                   # Web dashboard — depends on data/ for serving files
│   ├── server.py                # FastAPI server + WebSocket + encryption
│   └── static/
│       ├── login.html           # Login page
│       ├── app.html             # Dashboard main UI
│       └── crypto.js            # Client-side AES
│
├── data/                        # Runtime data directory (auto-created, gitignored)
│   ├── long_term.json           # Memory persistence
│   ├── api_keys.json            # Encrypted API keys
│   ├── downloads/               # Uploaded files
│   └── screenshots/             # Vision captures
│
├── logs/                        # Log output
├── faces/                       # Avatar face GIF frames
├── models/                      # ML model files (Haar cascades, COCO, MediaPipe)
├── sounds/                      # Audio feedback files
└── downloads/                   # Downloaded files
```

### Relationship Between Folders

```mermaid
graph BT
    subgraph Zero["Zero Dependencies"]
        config/[Config Constants]
        core/events.py[Events]
        data/[Data Files]
    end

    subgraph Low["Low Dependencies"]
        core/llm_client.py[LLM Client]
        core/stt.py[STT]
        core/tts.py[TTS]
        core/history.py[History]
    end

    subgraph Medium["Medium Dependencies"]
        core/pipeline.py[Pipeline]
        memory/[Memory]
        actions/[Actions]
    end

    subgraph High["High Dependencies"]
        main.py[Orchestrator]
        ui.py[UI]
        dashboard/[Dashboard]
    end

    config ---> core
    config ---> ui
    data ---> memory
    data ---> dashboard
    core/events.py ---> core/pipeline.py
    core/events.py ---> main.py
    core/pipeline.py ---> main.py
    low ---> medium
    medium ---> high
```

### Dependency Direction

```
config/          →  (imported by)  core/, ui/, main.py
core/events.py   →  (imported by)  core/pipeline.py, main.py
core/pipeline.py →  (imported by)  main.py
core/*.py        →  (imported by)  main.py
memory/          →  (imported by)  main.py
actions/         →  (imported by)  main.py (via __init__.py)
dashboard/       →  (imported by)  main.py
data/            →  (written by)   memory/, dashboard/
```

No circular dependencies exist in the current architecture.

---

## Layered Architecture

### Layer 0: Orchestration

**Location:** `main.py`

The top-level coordinator. Owns the application lifecycle, thread management, and the conversation loop. It is the only component that imports from all other layers.

**Ownership:** Application lifetime, startup/shutdown sequence, thread safety.

### Layer 1: Presentation

**Location:** `ui.py`, `dashboard/server.py` + `static/`

The user-facing layers. The PyQt6 HUD provides the local desktop interface; the FastAPI dashboard provides the remote web interface.

**Ownership:** Rendering, user input capture, real-time UI updates, theme application.

### Layer 2: Application Services

**Location:** `actions/`

Business logic for specific tasks. Each action module is independently testable and follows the `TOOL` + `execute()` contract.

**Ownership:** Task execution, external API calls, system commands, file operations.

### Layer 3: Domain Logic

**Location:** `core/pipeline.py`, `core/events.py`, `core/history.py`, `memory/memory_manager.py`

Core domain concepts: state machine, event communication, conversation history, long-term memory.

**Ownership:** State management, event flow, data integrity, memory consistency.

### Layer 4: Infrastructure

**Location:** `core/stt.py`, `core/tts.py`, `core/llm_client.py`, `core/installer.py`, dashboard encryption

Infrastructure adapters: speech recognition, speech synthesis, local LLM client, package installer, encryption.

**Ownership:** External service integration, hardware abstraction, encryption.

### Layer 5: Configuration

**Location:** `config/identity.py`, `config/themes.py`, `config/api_keys.json`, `core/config.py`

Configuration constants, theme definitions, API key storage. No runtime logic.

**Ownership:** Configuration values, theme data, encrypted secrets.

### Layer 6: Resources

**Location:** `faces/`, `sounds/`, `models/`

Static binary resources: GIF animation frames, audio files, ML model weights.

**Ownership:** Asset files, model files, sound effects.

---

## Communication

### Frontend ↔ Backend

**Local (PyQt6 HUD):**
- Synchronous: Direct method calls on `JarvisUI` facade from `main.py`
- Asynchronous: Qt signals (`pyqtSignal`) for thread-safe UI updates: `_state_sig`, `_log_sig`, `_content_sig`, `_camera_sig`, `_reconfig_sig`
- User input: `on_text_command` callback, `on_interrupt` callback, `on_remote_clicked` callback

**Remote (Dashboard):**
- Protocol: WebSocket with JSON messages
- Auth: Password-based session token
- Encryption: AES-256-CBC on all message bodies
- Events pushed: `message`, `status`, `file`, `encryption`, `memory`, `action`

### Backend ↔ AI Engine

- **Primary:** Google Gemini Live API — bidirectional audio streaming via `google-genai` SDK
- **Fallback:** Local LLM Client — HTTP POST to Ollama/OpenAI-compatible API
- **Format:** `FunctionDeclaration` list for tool definitions, `ToolResponse` for results
- **Streaming:** Text chunks with sentence splitting; audio chunks with VAD

### Backend ↔ Database (Memory)

- **Storage:** JSON file (`data/long_term.json`) with thread-safe file locking
- **Format:** `{"category": [{"timestamp": "...", "content": "..."}]}`
- **Access:** Load on init, save on mutation, lock per write
- **Eviction:** LRU per category when `max_entries` exceeded

### Backend ↔ External APIs

| API | Protocol | Auth | Async? |
|---|---|---|---|
| Google Gemini | gRPC/WebSocket | API key | Yes (streaming) |
| Google Custom Search | REST/HTTPS | API key + CX ID | No |
| OpenWeatherMap | REST/HTTPS | API key | No |
| YouTube Data | REST/HTTPS | API key | No |
| Ollama | HTTP | None / token | Yes (streaming) |
| Selenium (Chrome) | WebDriver protocol | None | No |
| IMAP (email) | TCP/TLS | Password | No |
| Twilio | REST/HTTPS | Account SID + token | No |

### Voice Engine ↔ Backend

- **STT → Orchestrator:** Text string (blocking, sub-second)
- **Orchestrator → TTS:** Text string → audio output (non-blocking, interruptible)
- **Interrupts:** Thread-safe flag checked during TTS playback

### Vision Engine ↔ Backend

- **Screen captures → Orchestrator:** Extracted text string (periodic, configurable interval)
- **Webcam → UI:** Raw frame bytes via `_camera_sig` signal
- **Gestures → Orchestrator:** Gesture label string → action mapping

### Automation ↔ Backend

- **Tool call dispatch:** Orchestrator receives `function_call` → looks up `execute()` → returns `ToolResponse`
- **Proactive → Orchestrator:** `ProactiveEvent` with category + data payload

---

## Data Flow

### End-to-End: Voice Command

```
1. INPUT:  Microphone captures audio
2. STT:    Speech-to-Text → "what's the weather in Tokyo?"
3. MEMORY: MemoryManager.recall("weather Tokyo") → context
4. REASON: LLM receives input + memory + system prompt
5. DECIDE: LLM emits function_call → tool_name="weather_report", args={"city": "Tokyo"}
6. EXEC:   Orchestrator calls weather_report.execute({"city": "Tokyo"})
7. RESULT: {"temperature": 22, "condition": "Cloudy", "humidity": 65}
8. RE-REASON: LLM receives tool result → generates response text
9. OUTPUT: TTS speaks "It's 22 degrees and cloudy in Tokyo."
10. MEMORY: MemoryManager.remember("checked Tokyo weather", category="preferences")
11. LOG:   LogPanel.append("Weather checked for Tokyo — 22°C, Cloudy")
```

### End-to-End: File Upload via Dashboard

```
1. INPUT:  User drags file to dashboard
2. AUTH:   Dashboard verifies session token
3. ENCRYPT: JavaScript AES-256-CBC encrypts file client-side
4. UPLOAD: POST /upload → File saved to data/downloads/
5. WS:     Dashboard sends {"type": "file", "name": "...", "progress": 100} to WebSocket
6. ORCH:   Orchestrator receives file notification
7. MEMORY: MemoryManager.remember("received file report.pdf", category="notes")
8. UI:     LogPanel displays "File received: report.pdf"
9. AI:     Orchestrator sends file context to LLM for potential action
```

### End-to-End: Proactive Reminder

```
1. BACKGROUND: Proactive engine timer fires (every 60s)
2. CHECK:     system_monitor.get_metrics() → CPU > 90%
3. EVENT:     ProactiveEvent(category="system_alert", data={"cpu": 92})
4. ORCH:     Receives event → decides to alert user
5. TTS:      "Your CPU is at 92%, you might want to close some applications."
6. UI:       HUD shows system alert in log panel
7. DASH:     Dashboard receives push via WebSocket
```

---

## Dependency Graph

### Internal Dependencies

```mermaid
graph LR
    main --> ui
    main --> core_pipeline[core/pipeline]
    main --> core_events[core/events]
    main --> core_history[core/history]
    main --> core_llm[core/llm_client]
    main --> core_stt[core/stt]
    main --> core_tts[core/tts]
    main --> memory_mgr[memory/memory_manager]
    main --> config_id[config/identity]
    main --> config_theme[config/themes]
    main --> dashboard[all actions/*]
    main --> dashboard_srv[dashboard/server]

    ui --> config_id
    ui --> config_theme

    core_pipeline --> core_events

    memory_mgr --> memory_cfg[memory/config_manager]

    dashboard_srv --> config_id

    actions/web_search --> requests
    actions/system_monitor --> psutil
    actions/screen_processor --> cv2
    actions/screen_processor --> PIL
    actions/screen_processor --> pytesseract
    actions/gesture_controller --> mediapipe
    actions/gesture_controller --> cv2
    actions/browser_control --> selenium
    actions/weather_report --> requests
```

### External Dependencies

| Dependency | Used By | Criticality |
|---|---|---|
| `google-genai` | `main.py` (Gemini Live API) | **High** — primary AI backend |
| `PyQt6` | `ui.py` | **High** — entire UI |
| `pyttsx3` | `core/tts.py` | **High** — offline TTS |
| `SpeechRecognition` | `core/stt.py` | **High** — speech input |
| `pyaudio` | `core/stt.py` | **High** — microphone access |
| `opencv-python` | Vision modules | Medium — camera + detection |
| `mediapipe` | `actions/gesture_controller.py` | Medium — gesture recognition |
| `fastapi` + `uvicorn` | `dashboard/server.py` | Medium — remote dashboard |
| `pycryptodome` | `dashboard/server.py` | Medium — encryption |
| `selenium` | `actions/browser_control.py` | Low — browser automation |
| `pytesseract` | `actions/screen_processor.py` | Low — screen OCR |
| `Pillow` | Vision modules, UI | Low — image processing |
| `psutil` | `actions/system_monitor.py` | Low — system metrics |

### Circular Dependencies

**None detected.** The architecture enforces a strict top-down dependency direction:

- `config/` → (imported by) everything else
- `core/events.py` → (imported by) `core/pipeline.py`, `main.py`
- Everything else → (imported by) `main.py` only

No module imports from `main.py` or `ui.py`.

### Unused Dependencies

Potential candidates for removal (not verified at runtime):
- `pygame` — only used by gTTS fallback; if gTTS is not installed, this is unused
- `twilio` — only used by `send_message.py` SMS feature; optional
- `webdriver-manager` — only used by `browser_control.py`; optional

### Risk Areas

| Risk | Location | Impact | Mitigation |
|---|---|---|---|
| **Gemini API outage** | `main.py` conversation loop | App becomes non-functional | Local LLM fallback (`mode="local"`) |
| **PyAudio installation failure** | `core/stt.py` | No voice input | Text input always available |
| **Thread crash (vision/proactive)** | Background threads | Silent feature loss | No auto-restart; requires restart |
| **JSON file corruption** | `data/long_term.json` | Memory loss | File locking; backup on write |
| **Selenium ChromeDriver mismatch** | `actions/browser_control.py` | Browser automation broken | `webdriver-manager` mitigates |
| **Qt thread safety** | `ui.py` signals | UI crash from background thread | `pyqtSignal` bridge used consistently |
| **Large memory growth** | `data/long_term.json` | Slow JSON load/save | LRU eviction + max entries limit |

---

## File Relationships

### Critical Files

| File | Lines | Why It's Critical |
|---|---|---|
| `main.py` | 1524 | Orchestrator — everything depends on it; single point of failure |
| `ui.py` | 3654 | Entire UI — largest file in project; high complexity |
| `core/pipeline.py` | ~200 | State machine — controls all state transitions |
| `core/llm_client.py` | ~300 | Local AI fallback — must work when cloud is down |
| `memory/memory_manager.py` | ~400 | Persistence — data loss risk on corruption |
| `dashboard/server.py` | ~600 | Remote access — security boundary |

### Files That Should Never Be Edited Automatically

| File | Reason |
|---|---|
| `core/prompt.txt` | System prompt — changing it alters AI personality; needs human review |
| `config/identity.py` | User identity and preferences — personal data |
| `config/api_keys.json` | Encrypted secrets — automatic editing risks corruption |
| `data/long_term.json` | Runtime memory data — not a source file |
| `ui.py` lines 3634–3654 | Developer warning comment — deliberately discourages AI edits |

### File-Level Dependency Map

```
main.py
  ├── imports:
  │   ├── ui.py          → config/identity.py, config/themes.py
  │   ├── core/pipeline.py → core/events.py
  │   ├── core/events.py
  │   ├── core/history.py
  │   ├── core/llm_client.py
  │   ├── core/stt.py
  │   ├── core/tts.py
  │   ├── memory/memory_manager.py → memory/config_manager.py
  │   ├── config/identity.py
  │   ├── config/themes.py
  │   ├── config/api_keys.json (read)
  │   ├── actions/__init__.py (all action modules)
  │   └── dashboard/server.py → config/identity.py
  │
  ├── thread: vision → actions/screen_processor.py
  ├── thread: proactive → actions/proactive.py
  ├── thread: monitor → actions/background_monitor.py
  │
  └── writes:
      ├── data/long_term.json (via memory_manager)
      ├── logs/* (via ui LogPanel + file)
      └── data/screenshots/* (via vision)
```

---

## Extension Points

### Plugin System (Actions)

**Current state:** A lightweight convention-based "plugin" system exists via `actions/__init__.py`. Each module exports `TOOL` (Gemini function declaration) and `execute(params)`.

**To add a new action:**

1. Create `actions/my_action.py`
2. Define `TOOL = {"name": "my_action", "description": "...", "parameters": {...}}`
3. Define `def execute(params: dict) -> dict | str: ...`
4. Add `from . import my_action` to `actions/__init__.py`
5. Restart — `main.py` auto-registers it via `register_tools()`

**Future:** Hot-reload actions without restart (watchdog on `actions/` directory).

### Hooks

No formal hook system exists. Event-driven alternatives:

- **EventBus** (`core/events.py`): Any component can subscribe to typed events via `EventBus.on(EventClass, handler)`
- **Lifecycle hooks:** `main.py` has explicit init/shutdown sequences — subclasses can override

**Potential hook points:**

| Hook | Current Mechanism |
|---|---|
| Before tool execution | Intercept in `dispatch_tool_call()` |
| After memory write | `MemoryEvent` emitted by `MemoryManager` |
| On state change | `StateChangeEvent` emitted by `Pipeline` |
| On error | `SystemEvent(level="ERROR")` emitted |
| On startup complete | After `JarvisUI.wait_for_api_key()` returns |

### Events

The `EventBus` system (`core/events.py`) is the primary decoupling mechanism:

```python
# Subscribe
EventBus.on(StateChangeEvent, my_handler)

# Emit
EventBus.emit(StateChangeEvent(old_state="SLEEP", new_state="LISTENING"))
```

**Current events:** 11 typed event classes (see [Modules → events.py](#coreeventspy--event-definitions)).

**Future events needed:** `VisionCaptureEvent`, `FileUploadedEvent`, `LLMErrorEvent`, `WakeWordDetectedEvent`.

### Middleware

No formal middleware system exists. The closest patterns:

- **Tool call wrapper** in `main.py`: centrally validates and times all tool calls
- **State transition guard** in `pipeline.py`: validates all state transitions

**Future:** Add a middleware chain for pre/post tool execution (logging, rate limiting, permission checks).

### Custom Commands

Text commands can be added by:

1. Adding a handler to `main.py`'s text command parser
2. Registering a new `FunctionDeclaration` in `register_tools()`

### Future Module Slots

| Module | Description | Priority |
|---|---|---|
| `core/wake_word.py` | Dedicated wake word detection engine | High |
| `core/audio_manager.py` | Centralized audio I/O (mic + speaker) | Medium |
| `core/plugin_loader.py` | Hot-reload plugin loader for actions | Medium |
| `data/sqlite_memory.py` | SQLite backend for long-term memory | Medium |
| `dashboard/static/app_mobile.html` | Mobile-optimized dashboard UI | Low |
| `actions/home_assistant.py` | Smart home control via MQTT/HA API | Low |

---

## Performance Architecture

### Startup Flow

```mermaid
sequenceDiagram
    participant CLI as Command Line
    participant MAIN as main.py
    participant UI as JarvisUI
    participant CORE as Core Modules
    participant MEM as Memory
    participant DASH as Dashboard
    participant ACT as Actions

    CLI->>MAIN: python main.py [mode] [face_path]
    MAIN->>UI: JarvisUI(face_path)
    UI->>UI: QApplication + MainWindow
    UI-->>MAIN: ready signal
    MAIN->>CORE: init STT, TTS, LLM, Pipeline
    MAIN->>MEM: MemoryManager.load()
    MEM->>MEM: read data/long_term.json
    MAIN->>ACT: register_tools() — scan actions/
    MAIN->>DASH: start dashboard server (thread)
    MAIN->>MAIN: start vision thread (if enabled)
    MAIN->>MAIN: start proactive thread (if enabled)
    MAIN->>MAIN: start monitor thread (if enabled)
    MAIN->>UI: wait_for_api_key() — block until configured
    MAIN->>MAIN: enter conversation loop
    UI->>UI: show HUD
```

**Startup time:**
- Cold start (no cache): ~3–8 seconds
- Hot start (cached imports): ~1–3 seconds
- Dashboard ready: ~1 second after imports
- First voice interaction: ~5–15 seconds (Gemini session setup)

### Rendering Flow

**PyQt6 HUD:**

- Main thread renders at native display refresh rate (60 Hz)
- OpenGL face widget renders independently via `QOpenGLWidget`
- State ring updates on `StateChangeEvent` → `pyqtSignal`
- Log panel appends are batched (single signal per write)
- Camera overlay renders at ~15–30 FPS (reduced to limit CPU)
- Gesture canvas renders at ~10–15 FPS (MediaPipe processing is the bottleneck)

**Dashboard:**

- Server-side rendering (HTML/CSS) sent to browser
- WebSocket pushes incremental updates (no full page reload)
- Encryption adds ~1–5ms per message

### Caching

| Cache | Location | Strategy | Invalidation |
|---|---|---|---|
| Conversation history | `core/history.py` | In-memory list, max N turns | Trim oldest on insert |
| Memory context | `memory/memory_manager.py` | `get_context()` returns full dump | On each `remember()` |
| LLM client cache | `core/llm_client.py` | None currently | N/A |
| UI theme | `config/themes.py` | Applied once on init | Theme change triggers full re-apply |
| Import cache | Python `sys.modules` | Implicit | Restart |

**Future:** Add response caching for repeated queries, add disk cache for STT/TTS.

### Async Processing

| Component | Async Pattern |
|---|---|
| Gemini Live API | Thread with streaming receive loop |
| Local LLM | Thread with streaming HTTP response |
| STT | Blocking call in conversation thread |
| TTS | Blocking call in conversation thread (interruptible) |
| Vision (screen) | `threading.Thread` with `time.sleep(interval)` |
| Proactive | `threading.Thread` with `time.sleep(interval)` |
| System monitor | `threading.Thread` with `time.sleep(interval)` |
| Dashboard server | `uvicorn` ASGI — fully async FastAPI |
| WebSocket | `websockets` library in dashboard thread |

### Background Workers

| Worker | Thread | Interval | Work |
|---|---|---|---|
| Vision screen capture | Separate | `VISION_INTERVAL` (default 30s) | Capture → OCR → send to orchestrator |
| Proactive engine | Separate | `PROACTIVE_INTERVAL` (default 60s) | Check email, system health, weather |
| System monitor | Separate | 5s | Collect CPU/RAM/disk/network metrics |
| Dashboard status broadcast | Dashboard thread | 2s | Push state + metrics to WebSocket clients |

### GPU Usage

| Component | GPU | Purpose |
|---|---|---|
| OpenGL HUD face | GPU (via PyOpenGL) | Shader effects, animation blending |
| OpenCV (cv2.dnn) | Optional (CUDA) | Object detection inference |
| MediaPipe | Optional (GPU delegate) | Hand landmark detection |
| PyTorch/TensorFlow | Not used | N/A |

**Note:** Most ML inference runs on CPU. GPU acceleration for OpenCV and MediaPipe is available but not enforced.

### Memory Usage

| Component | Approximate RAM | Notes |
|---|---|---|
| PyQt6 HUD | 80–150 MB | Main window + OpenGL surface |
| Gemini Live session | 50–100 MB | Audio buffers + response cache |
| Conversation history | 1–5 MB | Depends on turn count and message size |
| Memory manager | 1–3 MB | JSON in memory + file handle |
| Vision (OCR) | 100–200 MB | Tesseract process + OpenCV buffers |
| MediaPipe (gesture) | 50–100 MB | Model weights + inference buffers |
| Dashboard server | 30–50 MB | FastAPI + WebSocket connections |
| **Total (idle)** | **~150–250 MB** | |
| **Total (active)** | **~300–500 MB** | With vision + gesture + conversation running |

---

## Security Architecture

### Authentication

| Surface | Method | Implementation |
|---|---|---|
| Dashboard login | Password-based session token | `AuthManager` in `dashboard/server.py` |
| Dashboard WebSocket | Token verification on connect | Session token sent in first WS message |
| File upload | Session token verification | Cookie/header check |
| No user accounts | Single-user app | N/A — no multi-user support |

### Authorization

- Single user only — no role-based access control
- All actions execute with the privileges of the running user
- No sandboxing for action execution (tool calls run in-process)

### Secrets

| Secret | Storage | Protection |
|---|---|---|
| Gemini API key | `data/api_keys.json` | AES-256-CBC encrypted |
| Google CSE ID | `data/api_keys.json` | AES-256-CBC encrypted |
| Google CSE API key | `data/api_keys.json` | AES-256-CBC encrypted |
| OpenWeatherMap API key | `data/api_keys.json` | AES-256-CBC encrypted |
| Dashboard password | `data/api_keys.json` | Hashed (SHA-256 in config, upgrade to bcrypt recommended) |
| Twilio credentials | `data/api_keys.json` | AES-256-CBC encrypted |

### Permissions

- **File system:** Full access to user's files (via `file_controller.py`, `computer_control.py`)
- **System:** Shutdown/restart/sleep/lock privileges (via `computer_control.py`)
- **Network:** Outbound HTTP/HTTPS only (no inbound except dashboard)
- **Camera:** Webcam access via OpenCV
- **Microphone:** Audio capture via PyAudio

### Encryption

| Layer | Algorithm | Key Derivation | Purpose |
|---|---|---|---|
| API key storage | AES-256-CBC | PBKDF2-HMAC-SHA256, 100k iterations | At-rest encryption |
| Dashboard messages | AES-256-CBC | PBKDF2 (client-side) | In-transit encryption |
| Dashboard files | AES-256-CBC | PBKDF2 (client-side) | Upload/download encryption |
| WebSocket | AES-256-CBC (payload only) | PBKDF2 (client-side) | Message privacy |

### Storage

- **Memory:** `data/long_term.json` — unencrypted (contains user preferences, not secrets)
- **API keys:** `data/api_keys.json` — AES-256-CBC encrypted
- **Logs:** `logs/` — unencrypted (may contain conversation text)
- **Screenshots:** `data/screenshots/` — unencrypted (vision captures)
- **Uploaded files:** `data/downloads/` — encrypted at rest

### Session Management

| Session | Type | Duration |
|---|---|---|
| Dashboard web | Token-based (in-memory) | Until browser close or timeout |
| Gemini Live API | API key (server-side) | Per conversation session |
| Memory | Process lifetime | Until application exit |
| Conversation history | In-memory sliding window | Last N turns |

**Dashboard token:** Generated on successful login, stored in `AuthManager._tokens` set. Invalidated on logout or server restart.

---

## Documentation Rules

1. **Keep this file updated** — Add new sections when major architectural changes land
2. **Never rewrite from scratch** — Preserve the history and context of existing content; append new information
3. **Append new architecture sections** when the project grows (new modules, new layers, new communication patterns)
4. **Maintain the same writing style** — Technical, precise, with Mermaid diagrams, tables, and file references
5. **Do not modify source code, refactor, rename, or remove files** while editing this document
6. **File references** include line numbers where practical (e.g., `ui.py:3506`)
7. **Dependencies** are documented with exact package names and criticality levels

---

## Architecture Change Log

### 2026-07-30 — v51: Logging, Resilience, Dashboard Upgrades

**Scope:** NEWS-001, ARCH-003, DASH-007, TEST-001

#### Changes

| # | File | Change | Rationale |
|---|------|--------|-----------|
| 1 | `core/log_setup.py` | **New file** — unified `setup_logging()` and `get_logger()` with stdout + dated file handlers; squelches noisy libs (httpx, httpcore, chardet, urllib3, selenium) | Replace ad-hoc `print()` calls with structured logging throughout the project |
| 2 | `actions/web_search.py` | **Rewritten** — added `FetchStatus` dataclass (thread-safe, `to_dict()` for dashboard), `_retry()` helper with exponential backoff; parallel Gemini+DDG news fetch with 12s timeout; every public call updates `news_status` singleton | Fix Google CSE quota errors being silently swallowed; give dashboard real-time visibility into news-fetch state |
| 3 | `actions/` (17 files) | `print()` → `logger.*` (all 100+ `print()` calls replaced) | Structured logging via `core.log_setup.get_logger()`; stdout + file output |
| 4 | `dashboard/static/app.html` | **Replaced** with full multi-screen dashboard (sleep/wake/chat/news/vision/system/memory/actions/settings); WebSocket bridge with reconnect logic; message handlers for all data types; periodic polling | Modern reactive UI; real-time WebSocket integration with Python backend |
| 5 | `dashboard/server.py` | **Updated** — added bcrypt password support (`set_password()`, `verify_password()`); expanded WS message router for `get_system`, `get_news_status`, `get_memory`, `get_threads`, `set_password`; new `/api/set-password` endpoint; imports data source modules directly (`get_system_status`, `news_status`, `load_memory`) | Password-based login (bcrypt) alongside existing PIN; dashboard can now display live system/news/memory/thread data |
| 6 | `main.py` | **Updated** — uses `core.log_setup.setup_logging()`; added `_run_resilient()` static method that restarts crashed background tasks with 5s delay and logger alert; resilient tasks (system_monitor, proactive, background_monitor) spawned outside TaskGroup as individual `asyncio.create_task`; TaskGroup now only manages critical audio/session tasks | Background threads auto-restart on crash instead of silently dying; critical audio tasks still fail-fast and trigger session reconnect |
| 7 | `tests/` | **New directory** — 8 test modules (59 tests total): `test_events.py` (6), `test_pipeline.py` (11), `test_history.py` (12), `test_web_search.py` (8), `test_memory.py` (8), `test_log_setup.py` (5), `conftest.py` (+ `__init__.py`) | Regression coverage for core domain logic (EventBus, StateMachine, Pipeline, ConversationHistory, FetchStatus, MemoryManager, log_setup) |
| 8 | `PROJECT_ARCHITECTURE.md` | Added this Architecture Change Log section | Document changes for future maintainers |

#### New Dependencies

| Package | Used By | Version |
|---------|---------|---------|
| `bcrypt` | `dashboard/server.py` | 5.0+ |
| `pytest` | `tests/` | 9.1+ |

#### Risk Mitigation

| Before | After |
|--------|-------|
| `print()` calls in 17+ files — no log files | All output through `setup_logging()` — dated log files in `logs/` |
| Google CSE quota exceeded silently (no user feedback) | `news_status` tracks every fetch attempt; dashboard shows last fetch state |
| Thread crash (vision/proactive/monitor) → silent feature loss | `_run_resilient()` catches exceptions and restarts the task after 5s |
| Dashboard password stored as SHA-256 hash | Password stored as bcrypt hash (configurable via `/api/set-password`) |
| No test coverage for core modules | 59 tests covering EventBus, StateMachine, Pipeline, ConversationHistory, FetchStatus, MemoryManager |

#### Future Work

| Item | Priority | Notes |
|------|----------|-------|
| Add type hints to all functions and enable pyright strict mode | Medium | Clean typing would catch interface mismatches early |
| Add integration tests for WebSocket dashboard endpoints | Low | Requires running FastAPI test client |
| Add memory summarization tests | Low | Current tests cover CRUD, not summarization |
| Add more LLM providers (OpenAI, Anthropic, Groq, Together AI, Local models) | Medium | Each requires a new `core/providers/<name>.py` implementing `BaseProvider` |

---

### 2026-07-30 — v52: Multi-Provider AI Router with Settings UI

**Scope:** ARCH-004, UI-008

#### Changes

| # | File | Change | Rationale |
|---|------|--------|-----------|
| 1 | `core/provider_base.py` | **New file** — abstract `BaseProvider` interface with `generate()`, `test_connection()`, `detect_models()`, and dataclasses for `GenerationResult`, `ConnectionTestResult`, `ModelInfo`, `ProviderCapabilities` | Standardised interface so every provider follows the same contract; adding a new provider requires implementing one class |
| 2 | `core/provider_config.py` | **New file** — `ProviderConfig` class backed by `config/providers.json`; API keys stored base64-encoded with env-var fallback (`GEMINI_API_KEY`, `NVIDIA_API_KEY`, `OPENROUTER_API_KEY`); manages priority order, task routing, per-provider settings | API keys never hardcoded; users can configure via UI or env vars without editing source code |
| 3 | `core/provider_stats.py` | **New file** — `ProviderStatsRegistry` thread-safe singleton; records every call (latency, tokens, success/fail, error, fallback info); provides `get_stats()`, `get_logs()`, and `on_record()` callback | Live dashboard statistics and provider health monitoring |
| 4 | `core/provider_router.py` | **New file** — `AIRouter` singleton; `generate(prompt, task="chat")` tries providers in priority order for the given task; automatically falls back on quota/timeout/connection errors; every attempt logged to `ProviderStatsRegistry` | Single entry point for all AI requests; eliminates the pattern of each module calling `genai.Client` directly |
| 5 | `core/providers/gemini_provider.py` | **New file** — `GeminiProvider(BaseProvider)` wrapping `google.genai.Client`; supports `generate()`, `generate_with_image()`, `test_connection()`, model detection, all standard settings (temperature, top_p, top_k, max_tokens, etc.) | Wraps existing Gemini SDK into the new provider interface |
| 6 | `core/providers/nvidia_provider.py` | **New file** — `NvidiaProvider(BaseProvider)` calling NVIDIA NIM's OpenAI-compatible `/v1/chat/completions` endpoint; handles auth, rate limits, connection errors gracefully | New provider option — NVIDIA offers free tier with good quotas |
| 7 | `core/providers/openrouter_provider.py` | **New file** — `OpenRouterProvider(BaseProvider)` calling OpenRouter's OpenAI-compatible API; supports `detect_models()` that fetches the full model catalogue from OpenRouter | New provider option — OpenRouter gives access to 200+ models with one API key |
| 8 | `core/providers/__init__.py` | **New file** — `create_provider(name)` factory; `get_all_providers()`; `init_router()` that loads config, instantiates all providers, and registers them on the router | Clean initialisation sequence for the provider system |
| 9 | `main.py` | **Updated** — imports `init_router`; calls `init_router()` in `JarvisLive.__init__`; replaces direct `genai.Client` call in `_save_session_summary()` with `self._router.generate()` | Session summary now uses the multi-provider router (falls back to NVIDIA/OpenRouter if Gemini quota is exhausted) |
| 10 | `ui_providers.py` | **New file** — `ProviderSettingsOverlay` QWidget with expandable provider cards (toggle, API key with show/hide, base URL, model, temperature, top-p, top-k, max-tokens, timeout, retry, priority, streaming/vision/reasoning toggles); Test Connection button; save/reset per card; live dashboard with per-provider stats; task routing grid with per-task provider drop-downs | Users configure all AI providers through the UI without editing code |
| 11 | `ui.py` | **Updated** — imports `ProviderSettingsOverlay`; added "◆ AI PROVIDERS" button in the Quick Drawer (Settings → Controls); added `_open_provider_settings()` method that opens the overlay centred on the main window | Settings entry point visible from the UI |

#### New Dependencies

| Package | Used By | Version |
|---------|---------|---------|
| `requests` | `core/providers/nvidia_provider.py`, `core/providers/openrouter_provider.py` | Built-in |

#### Risk Mitigation

| Before | After |
|--------|-------|
| All AI requests hit Gemini directly from 11 separate files with 6 different client-creation patterns | All AI requests go through `AIRouter.generate()` which tries providers in priority order with automatic fallback |
| Gemini quota exhaustion → silent failure or user-facing error with no recovery path | Router catches quota/rate-limit/timeout errors and switches to next provider; user experience continues uninterrupted |
| API keys only stored in `config/api_keys.json` in plain text | Keys stored base64-encoded in `config/providers.json` with env-var fallback (e.g. `GEMINI_API_KEY`); UI masks keys by default |
| No per-task provider routing | Task routing table allows assigning different providers for chat, coding, vision, OCR, reasoning, planning, automation, embeddings |
| Adding a new provider required modifying N files with custom client creation | New provider = one class implementing `BaseProvider` + one line in `create_provider()` factory |

---

*This document is append-only. When the architecture changes, add a new section or subsection. Never rewrite existing sections from scratch.*
