# Changelog

> **Format:** [Semantic Versioning](https://semver.org/)  
> **Policy:** Newest entries first. Never delete or rewrite history.

---

## v52.0.0

**Date:** 2026-07-30  
**Author:** AI (Claude)

### Summary

Multi-provider AI router with automatic fallback, provider settings UI, and per-task routing. Added NVIDIA NIM and OpenRouter as providers alongside Gemini.

### Added

- `core/provider_base.py` — Abstract `BaseProvider` interface with generation, connection testing, model detection, and capability reporting
- `core/provider_config.py` — Provider configuration backed by `config/providers.json`; base64-encoded API keys with env-var override (`GEMINI_API_KEY`, `NVIDIA_API_KEY`, `OPENROUTER_API_KEY`)
- `core/provider_stats.py` — Thread-safe statistics registry tracking latency, tokens, success rates, errors, and fallback events for every provider call
- `core/provider_router.py` — `AIRouter` singleton; routes requests by task type with priority-based fallback on quota/timeout/connection errors
- `core/providers/gemini_provider.py` — Gemini via `google.genai.Client` with all settings exposed
- `core/providers/nvidia_provider.py` — NVIDIA NIM via OpenAI-compatible HTTP endpoint
- `core/providers/openrouter_provider.py` — OpenRouter via OpenAI-compatible HTTP endpoint with model auto-detection
- `ui_providers.py` — `ProviderSettingsOverlay` with expandable provider cards (API key, model, temperature, top-p, top-k, max-tokens, timeout, retry, priority, streaming/vision/reasoning toggles), test connection, save/reset, live stats dashboard, and task routing grid

### Changed

- `main.py` — Router initialised at startup; `_save_session_summary()` now calls `self._router.generate()` instead of `genai.Client` directly
- `ui.py` — Added "◆ AI PROVIDERS" button in the Quick Drawer; added `_open_provider_settings()` method
- `PROJECT_ARCHITECTURE.md` — Updated to v52; added AI Router to backend description; added v52 Architecture Change Log entry

### Impact Analysis

- **Affected Modules:** `main.py`, `ui.py`, `PROJECT_ARCHITECTURE.md`, `CHANGELOG.md`
- **New Files:** `core/provider_base.py`, `core/provider_config.py`, `core/provider_stats.py`, `core/provider_router.py`, `core/providers/__init__.py`, `core/providers/gemini_provider.py`, `core/providers/nvidia_provider.py`, `core/providers/openrouter_provider.py`, `ui_providers.py`
- **Breaking Changes:** None — backward compatible
- **Risk Level:** Low
- **Migration Needed:** None
- **Config File:** New `config/providers.json` is created automatically with defaults; existing `config/api_keys.json` still works

---

## v50.0.3

**Date:** 2026-07-30  
**Author:** AI (Claude)

### Summary

Initial baseline documentation: created project overview, architecture reference, AI development rules, and changelog. Fixed `_RootShim` missing `quit()` attribute error.

---

### Added

- `App_Feature.md` — Comprehensive application feature documentation (23 sections)
- `PROJECT_ARCHITECTURE.md` — Technical architecture reference (13 sections with Mermaid diagrams)
- `AI_RULES.md` — Permanent development rules for AI agents
- `CHANGELOG.md` — This file

---

### Fixed

- **Bug:** `AttributeError: '_RootShim' object has no attribute 'quit'` when closing the application from Tkinter-based launcher
  - `ui.py:3513` — Added `def quit(self): self._app.quit()` to `_RootShim` class

---

### Impact Analysis

- **Affected Modules:** `ui.py` (class `_RootShim`)
- **Breaking Changes:** None
- **Risk Level:** Low
- **Migration Needed:** None
- **Rollback Instructions:** Remove the `quit()` method from `_RootShim` at `ui.py:3513`

### Files Changed

| File | Change |
|---|---|
| `ui.py` | Added `quit()` method to `_RootShim` class (line 3513) |
| `App_Feature.md` | Created |
| `PROJECT_ARCHITECTURE.md` | Created |
| `AI_RULES.md` | Created |
| `CHANGELOG.md` | Created |

### Related Documentation

- `App_Feature.md`
- `PROJECT_ARCHITECTURE.md`
- `AI_RULES.md`

---

## v50.0.2

**Date:** 2026-07-30  
**Author:** Human

### Summary

Bug fixes and system prompt update.

---

### Fixed

- System prompt clarification for external tool output handling

### Files Changed

- `core/prompt.txt`

---

## v50.0.1

**Date:** 2026-07-30  
**Author:** Human

### Summary

Initial project setup and feature development.

---

### Added

- Complete PyQt6 HUD interface (`ui.py`)
- Google Gemini Live API integration (`main.py`)
- Local LLM client with Ollama/OpenAI support (`core/llm_client.py`)
- State machine with EventBus (`core/pipeline.py`, `core/events.py`)
- Speech-to-text (`core/stt.py`) and text-to-speech (`core/tts.py`)
- Long-term memory system (`memory/memory_manager.py`)
- Dashboard server with encryption (`dashboard/server.py`)
- 20+ action modules (`actions/`)
- Theme system with holographic presets (`config/themes.py`)
- Configuration system (`config/identity.py`)
- Vision pipeline: screen OCR, object detection, gesture recognition
- Proactive engine with background monitoring
- Conversation history management
- Dependency installer

### Files Changed

- All project files (initial commit)

---

*This file is append-only. Never delete old entries. Never rewrite history.*
