# Changelog

> **Format:** [Semantic Versioning](https://semver.org/)  
> **Policy:** Newest entries first. Never delete or rewrite history.

---

## v52.2.0

**Date:** 2026-10-20  
**Author:** AI (Phases 17-18 — voice shutdown intent, file operations, open_app S-3 closure, TTS key plumbing)

### Summary

Phase 17 made voice shutdown deterministic (normalized Arabic/English phrase matcher reused by all four input paths) and added user-level file capabilities (open/create/rename/move/copy/delete with permission-aware errors and confirmation tiers). Phase 18 closed the open_app shell-string injection surface (S-3) with `shell=False` argument-list execution plus validated URI opening via `os.startfile`, brought `open_app` under ActionGuard (known aliases run free; unknown targets require confirmation), and fixed the ElevenLabs TTS key plumbing so a configured key actually reaches the local player.

### Added

- `core/shutdown_intent.py` — deterministic shutdown-phrase matcher: Unicode normalization (hamza, ta-marbuta, tatweel, bidi controls), whole-utterance exact matching (prevents "اقفل chrome" false positives)
- `actions/file_controller.py` — `open` action (default-application file/folder open, guarded); `PermissionError` responses state that JARViS never elevates
- `config/intents.yaml` — three fast-path file intents (`file_list`, `file_create_file`, `file_create_folder`, EN+AR); routed through the same ActionGuard chokepoint
- `main.py` — `_get_optional_key()` reads non-critical credential fields from `config/api_keys.json` without logging values; ElevenLabs API key plumbed into the local TTS player payload
- `core/action_guard.py` — `open_app` rule: curated aliases allow (deterministic fast path preserved), unknown LLM/STT-supplied targets require confirmation, missing target fails closed; file-controller confirmation tiers refined (overwrite confirm, in-profile create/rename/move/copy/open allow, delete/organize always confirm)
- `tests/test_phase17_shutdown_intent.py` (61), `tests/test_phase17_file_operations.py` (34), `tests/test_open_app_security.py` (43), `tests/test_tts_key_plumbing.py` (5) — all offline: stubbed subprocess/players, temp dirs, no mic, no network

### Fixed

- **Shutdown phrases in real voice use** — recognition now survives double spaces, hamza variants, ta-marbuta, punctuation, and bidi marks; bare "اقفل" only closes on a whole-utterance match ("اقفل chrome" never closes). Dashboard branch and Gemini-voice turn handler reuse the single `_request_shutdown()` teardown with exactly-once summary persistence.
- **S-3 (open_app injection)** — no `shell=True` process creation remains on the Windows launch path: resolved executables start via `Popen([path], shell=False)` (paths with spaces stay a single argument), and protocol URIs (`ms-settings:`, `https://`, app schemes) are validated by a strict no-meta charset and opened through `os.startfile` (ShellExecute — no cmd.exe). Hostile/malformed input falls through to the Start-menu search fallback and can never reach a command interpreter.
- **ElevenLabs TTS never received its API key** — `config/api_keys.json` carried `elevenlabs_api_key` but the key was never passed to `create_tts_player` (per-utterance synthesis failure). The key is now plumbed in-memory (never logged).
- Launch latency (v52.1.0) preserved: the open_app URI regression test was updated to assert the new safe startfile semantics with the same no-blocking-sleep contract.

### Validation

- Full test suite: **680 passed** (incl. 61 shutdown-intent, 34 file-operations, 43 open_app-S-3/security, 5 TTS-plumbing regression tests)
- Focused: 112 lifecycle/shutdown/files + 178 guard/router/open_app/tts/pipeline tests green before the full run
- No microphone, camera, network/LLM call, or real user file touched during validation; protected-file mtimes unchanged

### Known remaining items (open, not claimed fixed)

- TLS private-key rotation (R1a) still pending approval — `config/certs/jarvis.key` remains on disk, untracked and gitignored, considered compromised; history purge out of scope until rotation approved
- Live Gemini connectivity (voice channel) still unverified in this network environment (Phase 15 B-1) — the decisive step V-1 (one supervised `python main.py` run capturing the first real connect-failure traceback) remains pending; no connectivity or environment change made this release
- `test_pptx_generation.py` at repo root still executes on collection and rewrites `test_output.pptx` (N-3) — relocation pending
- Flaky `test_bails_when_exit_set_during_wait` under cold/heavy runs (N-2) — test-hardening pending
- LLM-provider naming inconsistency in `config/config.yaml` (N-6) — voice pipeline is hardcoded to Gemini; OpenAI/Ollama fields only steer the text fallback

---

## v52.1.0

**Date:** 2026-10-20  
**Author:** AI (Phases 9-16 — security hardening & command-latency release)

### Summary

Security hardening and command-responsibility release. Phases 9-15 hardened security and lifecycle behaviour (dashboard localhost scoping, LAN opt-in/fail-closed, ActionGuard path security, confirmation race fix, reconnect backoff/teardown, remote-CDN removal, dev-agent gate, stale-artifact cleanup, sensitive-file untracking). Phase 16 diagnosed and removed the dominant command-execution latency source (blocking sleeps after fire-and-forget app launches), added monotonic `COMMAND_LATENCY` instrumentation, and preserved all security gates.

### Added

- `core/perf.py` — thread-safe, monotonic command-latency instrumentation; emits sanitized `COMMAND_LATENCY action=... total=... classify=... guard=... execute=... tts=...` lines per command (Phase 16)
- `core/action_guard.py` — centralized consequential-action policy: confirmation-required vs allow classification grid, TTL-bound single-use confirmation registry, machine-path hard-rejection (UNC/device/drive-relative/traversal/ADS), realpath second opinion
- `tests/test_action_guard.py`, `tests/test_dashboard_network.py`, `tests/test_dev_agent_install_policy.py`, `tests/test_git_tracking_policy.py`, `tests/test_vendor_local_only_policy.py`, `tests/test_open_app_latency.py` — regression coverage for the above plus launch-latency guard (asserting no blocking sleep re-appears in the launch path)
- Session summary persistence is exactly-once across voice/dashboard/window-close shutdown paths (`_summary_lock`)

### Changed

- `actions/open_app.py` — **removed dead post-launch blocking sleeps** (1.5 s which-branch, 1.0 s URI branch, 2.5 s post-Enter in the Start-menu fallback). "Open <app>" command latency: ~1.53 s execute stage → ~0.02-0.03 s (≈98 % measured reduction, controlled benchmark). Launch semantics unchanged.
- `main.py` — local TTS player cached and reused across utterances (re-created only when TTS settings change), avoiding per-utterance engine re-initialization; `_execute_tool` now times guard/execute stages
- `core/pipeline.py`, `core/skills/registry.py` — classify/dispatch/execute/llm latency stages recorded (no-op without an open trace)
- `dashboard/server.py` — remote control bound to LAN interfaces only when explicitly configured; otherwise localhost-only, fail closed
- `ui.py` — graceful window close runs the full `JarvisLive` teardown (barge-in/wake stop, pipeline stop, LAN release, summary persistence) via a bounded GUI-thread join
- `actions/dev_agent.py` — package installation now gated behind explicit confirmation policy
- `requirements.txt` — manifest rewritten in parseable plain text (deduped OpenCV pins)
- `.gitignore` — TLS private key and personal memory stores excluded from VCS
- Removal of stale artifacts/archives: `Mark-L-main.zip`, `*.bak`, `pid.txt`, generated PNGs; banner/prompt vendor assets served locally only (no remote CDN dependencies)

### Security

- ActionGuard confirmation requirements strengthened/unchanged; LLM text can never authorize consequential actions
- Confirmation race fixed: exact-(tool, args) digest, TTL, single-use, cancel-on-fail
- Dashboard runs localhost-only by default; LAN mode requires explicit opt-in and releases access on teardown
- Sensitive files (`config/certs/jarvis.key`, `data/long_term_memory.db`, `memory/long_term.json`) untracked from the index while local copies remain intact

### Validation

- Full test suite: 540 passed (incl. 121 security/lifecycle-focused, 17 shutdown/reconnect teardown tests, 3 launch-latency regression tests)
- No security regression; TLS, LAN, ActionGuard behavior unchanged; reconnect backoff / WM_CLOSE teardown behavior preserved (Phase 13/14)

### Known remaining items (open, not claimed fixed)

- TLS private-key rotation (R1a) still pending — key remains on disk and is considered compromised; history purge out of scope
- Live Gemini connectivity (voice channel) still unreachable in the current network environment (root network/VPN issue pending; reconnect/backoff behavior proven via controlled runs)
- Local `_speak_local` TTS cannot currently reach an ElevenLabs API key (engine available in settings; local player wiring lacks the key) — separate fix planned
- `open_app.py` shell-string surface with LLM-supplied text (Phase 15 S-3) still under review
- Info about stale empty `~` directory at the repo root (cosmetic, untracked)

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
