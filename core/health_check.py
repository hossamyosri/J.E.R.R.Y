"""Startup self-diagnostic for MARK-L.

Runs a small battery of checks *before* the main loop starts so a broken
microphone, unreachable LLM endpoint or unreadable config produces a clear
ERROR state in the UI instead of a silent crash or hang.

Each check returns a :class:`HealthCheckResult`.  A *critical* failure
(config, microphone, LLM endpoint) stops the main loop by default; set
``MARKL_ALLOW_DEGRADED_START=1`` (or ``allow_degraded_start: true`` in
``config.yaml``) to downgrade those into warnings and boot anyway with the
failed subsystems visibly disabled.  A non-critical failure (e.g. one TTS
engine unavailable while another works) only logs a warning and the app
continues with degraded functionality.

Typical usage::

    from core.health_check import (
        run_startup_diagnostics, print_startup_summary, allow_degraded_start,
    )

    results = run_startup_diagnostics()
    print_startup_summary(results, allow_degraded=allow_degraded_start())
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

import requests

from core.config import AppConfig, API_KEYS_PATH, CONFIG_YAML, _backup_legacy_config
from core.logging_setup import get_logger
from core.provider_config import config as provider_config
from core.provider_registry import get_registered_providers
from core.providers import create_provider

logger = get_logger(__name__)

# How long each network probe waits before declaring the endpoint unreachable.
_PING_TIMEOUT = 3.0

#: Env var that turns critical startup failures into warnings instead of a
#: hard block, so the app boots in a visibly degraded state.
ALLOW_DEGRADED_ENV = "MARKL_ALLOW_DEGRADED_START"

_DEGRADED_TRUTHY = {"1", "true", "yes", "on", "y"}


def allow_degraded_start(config: AppConfig | None = None) -> bool:
    """True when startup should degrade to warnings instead of hard-blocking.

    Enabled by the ``MARKL_ALLOW_DEGRADED_START`` env var (1/true/yes/on/y) or
    by ``allow_degraded_start: true`` in ``config.yaml``.
    """
    if os.environ.get(ALLOW_DEGRADED_ENV, "").strip().lower() in _DEGRADED_TRUTHY:
        return True
    if config is not None:
        return bool(getattr(config, "allow_degraded_start", False))
    try:
        return bool(AppConfig.load().allow_degraded_start)
    except Exception:
        return False


def should_block_startup(
    results: list[HealthCheckResult], config: AppConfig | None = None,
) -> bool:
    """True when the main loop must be blocked after diagnostics.

    Hard-blocking is the safe default.  ``allow_degraded_start`` converts a
    critical failure into a warning so the app still boots (degraded).
    """
    if not critical_failures(results):
        return False
    return not allow_degraded_start(config)


@dataclass
class HealthCheckResult:
    """Outcome of a single startup diagnostic.

    Attributes:
        name:        Machine-friendly check id (e.g. ``"microphone"``).
        passed:      ``True`` when the check succeeded.
        message:     Human-readable detail shown in the startup summary / UI.
        is_critical: ``True`` when a failure must stop the main loop.
    """

    name: str
    passed: bool
    message: str
    is_critical: bool

    def __bool__(self) -> bool:
        return self.passed


# ---------------------------------------------------------------------------
# Individual checks
# ---------------------------------------------------------------------------

def check_config(config: AppConfig | None = None) -> HealthCheckResult:
    """Validate ``config.yaml`` parses and ``api_keys.json`` migration is safe.

    A missing ``config.yaml`` is tolerated (the app falls back to built-in
    defaults) — only unparseable files are fatal.  If ``api_keys.json`` exists
    it must be valid JSON and a ``.backup`` copy must exist before any write.
    """
    if CONFIG_YAML.exists():
        try:
            import yaml
            data = yaml.safe_load(CONFIG_YAML.read_text(encoding="utf-8"))
            if not isinstance(data, dict):
                return HealthCheckResult(
                    "config", False,
                    f"config.yaml does not map to a mapping (got {type(data).__name__})",
                    True,
                )
        except Exception as e:
            return HealthCheckResult(
                "config", False,
                f"config.yaml failed to parse: {e}",
                True,
            )
        config_note = f"config.yaml loaded ({len(data)} keys)"
    else:
        config_note = "config.yaml not found — using built-in defaults"

    migration_note = "api_keys.json not present — nothing to migrate"
    if API_KEYS_PATH.exists():
        try:
            api_data = json.loads(API_KEYS_PATH.read_text(encoding="utf-8"))
            if not isinstance(api_data, dict):
                return HealthCheckResult(
                    "config", False,
                    "api_keys.json is not a JSON object",
                    True,
                )
        except Exception as e:
            return HealthCheckResult(
                "config", False,
                f"api_keys.json failed to parse: {e}",
                True,
            )
        _backup_legacy_config()  # idempotent — creates the .backup if missing
        backup = API_KEYS_PATH.with_suffix(".json.backup")
        if backup.exists():
            migration_note = f"api_keys.json migration backed up ({len(api_data)} keys)"
        else:
            migration_note = "api_keys.json present but no backup could be created"

    return HealthCheckResult("config", True, f"{config_note}; {migration_note}", True)


def _device_field(device: object, name: str, default=0):
    """Read a field from a ``sounddevice`` device entry.

    ``sd.query_devices()`` returns plain ``dict`` entries on the installed
    versions (verified on sounddevice 0.5.5: ``type(sd.query_devices()[0])``
    is ``dict``), so dict access is the primary path; attribute access is kept
    as a fallback for other versions and mocks.
    """
    get = getattr(device, "get", None)
    if callable(get):
        return get(name, default)
    return getattr(device, name, default)


def check_microphone(config: AppConfig | None = None) -> HealthCheckResult:
    """Verify at least one usable audio input device exists."""
    try:
        import sounddevice as sd
        devices = sd.query_devices()
        inputs = [
            d for d in devices
            if _device_field(d, "max_input_channels", 0) > 0
        ]
        if not inputs:
            return HealthCheckResult(
                "microphone", False,
                "No input (microphone) device found — speech input will not work",
                True,
            )
        names = ", ".join(
            str(_device_field(d, "name", "?")) for d in inputs[:3]
        )
        suffix = "…" if len(inputs) > 3 else ""
        return HealthCheckResult(
            "microphone", True,
            f"{len(inputs)} input device(s): {names}{suffix}",
            True,
        )
    except Exception as e:
        return HealthCheckResult(
            "microphone", False,
            f"sounddevice unavailable or no devices enumerated: {e}",
            True,
        )


def _probe_provider(name: str, provider: object) -> tuple[bool, str]:
    """Lightweight per-provider validation performed at startup.

    ``provider.is_available`` already confirmed a key is present, which is all
    we verify here: doing a real network call on every startup is slow and
    could burn quota.  Full validation happens on the first real request.
    """
    return True, "API key present (full validation happens on first request)"


def _check_legacy_local_endpoint(
    config: AppConfig, enabled_names: list[str],
) -> tuple[bool, str] | None:
    """Probe a local HTTP endpoint for a provider that is not in the registry.

    The legacy ``llm_provider`` / ``llm_url`` fields (used by
    ``core.llm_client``) point at self-hosted endpoints (Ollama, LM Studio,
    …) rather than cloud SDKs.  Returns ``None`` when there is nothing local
    to probe.
    """
    provider = (config.llm_provider or "").strip().lower()
    if not provider or provider in enabled_names:
        return None
    url = (config.llm_url or "http://localhost:11434").rstrip("/")
    health_url = f"{url}/api/tags" if provider == "ollama" else f"{url}/v1/models"
    try:
        resp = requests.get(health_url, timeout=_PING_TIMEOUT)
        if resp.status_code < 500:
            return True, f"{provider} endpoint responded at {url} (HTTP {resp.status_code})"
        return False, f"{provider} endpoint at {url} returned HTTP {resp.status_code}"
    except Exception as e:
        return False, f"cannot reach {provider} endpoint at {url}: {e}"


def check_llm_endpoint(config: AppConfig) -> HealthCheckResult:
    """Validate the LLM provider(s) actually enabled and available.

    Uses ``core.providers``' registry as the source of truth — the same one
    the pipeline's router runs on — instead of a hardcoded ``llm_provider``
    field that may not reflect reality.

    * Cloud providers (gemini, openai, …) are key-gated, not endpoint-gated.
      For those this check is intentionally lightweight: it confirms the API
      key is present (``provider.is_available``) and skips a network probe,
      since a real call on every startup is slow and flaky.  Full validation
      happens on the first real request.
    * A local HTTP endpoint is probed only as a fallback when the registry has
      no usable provider (e.g. a legacy ``llm_provider: ollama`` setup).

    The check is critical only when NO enabled provider is usable, so a
    correctly configured Gemini key is never flagged just because a local
    endpoint isn't running.
    """
    provider_config.load()
    enabled = [
        name for name in get_registered_providers()
        if provider_config.provider_enabled(name)
    ]
    providers = {name: create_provider(name) for name in enabled}
    available = {
        name: p for name, p in providers.items()
        if p is not None and p.is_available
    }

    failures: list[str] = []
    if available:
        ok: list[str] = []
        for name, provider in available.items():
            passed, message = _probe_provider(name, provider)
            if passed:
                ok.append(f"{name}: {message}")
            else:
                failures.append(f"{name}: {message}")
        if ok:
            return HealthCheckResult("llm_endpoint", True, "; ".join(ok), True)

    # Registry produced nothing usable — fall back to a legacy local endpoint
    # so e.g. ``llm_provider: ollama`` setups keep working.
    legacy = _check_legacy_local_endpoint(config, enabled)
    if legacy is not None:
        if legacy[0]:
            return HealthCheckResult("llm_endpoint", True, legacy[1], True)
        failures.append(legacy[1])

    if not enabled:
        summary = "no LLM provider is enabled in config/providers.json"
    elif not available:
        summary = "enabled provider(s) missing API keys: " + ", ".join(enabled)
    else:
        summary = "no enabled provider passed its startup check"
    if failures:
        summary += " — " + "; ".join(failures)
    return HealthCheckResult("llm_endpoint", False, summary, True)


def check_tts(config: AppConfig) -> HealthCheckResult:
    """Verify the configured TTS engine can initialise.

    Non-critical: if one engine is unavailable the user can switch to another
    (e.g. EdgeTTS) and keep working, so a failure only logs a warning.  Kokoro
    downloads its model lazily, so here we only check that the package imports.
    """
    engine = (config.tts_engine or "edgetts").strip().lower()
    try:
        if engine == "kokoro":
            import kokoro  # noqa: F401  (model loads lazily on first speak)
            message = f"TTS engine '{engine}' importable (model loads lazily)"
        else:
            from core.tts import create_tts_player
            player = create_tts_player({
                "tts_engine": engine,
                "tts_voice": config.tts_voice,
                "tts_speed": config.tts_speed,
            })
            if player is None:
                raise RuntimeError("create_tts_player returned None")
            message = f"TTS engine '{engine}' initialised"
        return HealthCheckResult("tts", True, message, False)
    except Exception as e:
        return HealthCheckResult(
            "tts", False,
            f"TTS engine '{engine}' unavailable: {e}",
            False,
        )


def check_wake_word(config: AppConfig) -> HealthCheckResult:
    """Validate the configured wake word(s) resolve to a real model.

    Non-critical: if ``wake_word`` doesn't match a built-in name AND no custom
    ONNX model exists at the expected path, we still boot (falling back to
    ``hey_jarvis``) but the message tells the user exactly how to add a custom
    model instead of just explaining the fallback.
    """
    if not config.is_wake_word_enabled():
        return HealthCheckResult(
            "wake_word", True, "wake word disabled — skipping", False
        )

    words = config.get_wake_words()
    try:
        from core.voice.wake_word import resolve_wake_word_models
        builtin, custom, warnings = resolve_wake_word_models(words)
    except Exception as e:  # pragma: no cover - defensive
        return HealthCheckResult(
            "wake_word", True,
            f"wake word check skipped (openwakeword resolver unavailable): {e}",
            False,
        )

    if warnings:
        detail = "; ".join(warnings) + (
            " RESOLUTION: to use a custom word, train a model and save it as "
            "models/wake_word/<word>.onnx (spaces -> underscores), or use a "
            "built-in name — see docs/CUSTOM_WAKE_MODEL.md for the full guide; "
            "otherwise clear the file to rely on the hey_jarvis fallback."
        )
        return HealthCheckResult("wake_word", False, detail, False)

    used = ", ".join(builtin + [Path(p).stem for p in custom])
    return HealthCheckResult(
        "wake_word", True, f"wake word(s): {used}", False
    )


# Registered checks, run in this order.
_DIAGNOSTIC_CHECKS: tuple[Callable[..., HealthCheckResult], ...] = (
    check_config,
    check_microphone,
    check_llm_endpoint,
    check_tts,
    check_wake_word,
)


# ---------------------------------------------------------------------------
# Orchestration + summary
# ---------------------------------------------------------------------------

def run_startup_diagnostics() -> list[HealthCheckResult]:
    """Run every registered startup check, in order, and return the results.

    Results are also logged through the structured logger so they land in
    ``logs/mark-l.log``.  Call this once, before the main loop starts.
    """
    started = time.monotonic()
    logger.info("Starting startup diagnostics", context={"check_count": len(_DIAGNOSTIC_CHECKS)})
    config = AppConfig.load()
    results = [check(config) for check in _DIAGNOSTIC_CHECKS]
    elapsed_ms = int((time.monotonic() - started) * 1000)

    for r in results:
        level = logger.warning if not r.passed else logger.info
        level(
            "Startup check %s: %s",
            "failed" if not r.passed else "passed",
            r.message,
            context={"check": r.name, "passed": r.passed, "critical": r.is_critical},
        )

    failed_critical = [r for r in results if not r.passed and r.is_critical]
    logger.info(
        "Startup diagnostics complete",
        context={"elapsed_ms": elapsed_ms, "passed": sum(r.passed for r in results),
                 "failed_critical": len(failed_critical)},
    )
    return results


def critical_failures(results: list[HealthCheckResult]) -> list[HealthCheckResult]:
    """Return the checks that failed *and* are critical."""
    return [r for r in results if not r.passed and r.is_critical]


def print_startup_summary(results: list[HealthCheckResult], allow_degraded: bool = False) -> None:
    """Print a compact one-shot summary of the diagnostics to the console."""
    line = "=" * 62
    print(line)
    print("MARK-L STARTUP DIAGNOSTICS")
    print(line)
    for r in results:
        status = "OK  " if r.passed else "FAIL"
        severity = "CRIT" if r.is_critical else "WARN"
        print(f"  [{status}] [{severity}] {r.name:<14} {r.message}")
    critical = critical_failures(results)
    print(line)
    if critical:
        if allow_degraded:
            print(f"  {len(critical)} CRITICAL failure(s) — starting in DEGRADED mode.")
            for r in critical:
                print(f"    - {r.name}: {r.message}")
            print("  To block startup on these failures again, unset")
            print("  MARKL_ALLOW_DEGRADED_START or set allow_degraded_start: false in config.yaml.")
        else:
            print(f"  {len(critical)} CRITICAL failure(s) — the assistant will not start.")
            for r in critical:
                print(f"    - {r.name}: {r.message}")
            print("  To start anyway with these subsystems disabled, set:")
            print(f"    MARKL_ALLOW_DEGRADED_START=1")
            print("  (or  allow_degraded_start: true  in config.yaml)")
    else:
        print("  All systems nominal.")
    print(line)
