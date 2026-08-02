"""Thread-safe statistics tracker for AI provider calls."""

from __future__ import annotations

import time
import threading
from collections import defaultdict
from typing import Any, Callable


class ProviderStatsRegistry:
    _lock = threading.Lock()

    def __init__(self):
        self._stats: dict[str, list[dict]] = defaultdict(list)  # type: ignore[arg-type]
        self._callbacks: list[Callable] = []

    def record(self, provider: str, entry: dict):
        with self._lock:
            self._stats[provider].append({
                "timestamp": time.time(),
                "success": entry.get("success", True),
                "latency": entry.get("latency", 0.0),
                "prompt_tokens": entry.get("prompt_tokens", 0),
                "completion_tokens": entry.get("completion_tokens", 0),
                "total_tokens": entry.get("total_tokens", 0),
                "model": entry.get("model", ""),
                "task": entry.get("task", ""),
                "error": entry.get("error"),
                "retry_count": entry.get("retry_count", 0),
                "fallback_triggered": entry.get("fallback_triggered", False),
                "status_code": entry.get("status_code"),
            })
        for cb in self._callbacks:
            try:
                cb(provider, entry)
            except Exception:
                pass

    def get_stats(self, provider: str | None = None) -> dict[str, Any]:
        with self._lock:
            if provider:
                entries = list(self._stats.get(provider, []))
            else:
                entries = []
                for v in self._stats.values():
                    entries.extend(v)
                entries.sort(key=lambda e: e.get("timestamp", 0))

        if not entries:
            return {}

        total = len(entries)
        successful = sum(1 for e in entries if e.get("success"))
        failed = total - successful
        latencies = [e["latency"] for e in entries if e.get("latency")]
        prompt_tokens = sum(e.get("prompt_tokens", 0) for e in entries)
        completion_tokens = sum(e.get("completion_tokens", 0) for e in entries)
        total_tokens = prompt_tokens + completion_tokens
        last = entries[-1]
        last_success = None
        last_error = None
        for e in reversed(entries):
            if e.get("success") and last_success is None:
                last_success = e["timestamp"]
            if not e.get("success") and last_error is None:
                last_error = e["timestamp"]

        return {
            "total_requests": total,
            "successful_requests": successful,
            "failed_requests": failed,
            "success_rate": (successful / total * 100) if total else 0.0,
            "avg_latency": (sum(latencies) / len(latencies)) if latencies else 0.0,
            "fastest_response": min(latencies) if latencies else 0.0,
            "slowest_response": max(latencies) if latencies else 0.0,
            "avg_tokens_per_request": (total_tokens / total) if total else 0,
            "total_prompt_tokens": prompt_tokens,
            "total_completion_tokens": completion_tokens,
            "total_tokens": total_tokens,
            "last_request_time": last.get("timestamp", 0),
            "last_successful_request": last_success or 0,
            "last_error_time": last_error or 0,
        }

    def get_all_stats(self) -> dict[str, dict[str, Any]]:
        result = {}
        with self._lock:
            providers = list(self._stats.keys())
        for p in providers:
            result[p] = self.get_stats(p)
        return result

    def get_latency_for_provider(self, provider: str) -> float:
        stats = self.get_stats(provider)
        return stats.get("avg_latency", 0.0)

    def get_logs(self, provider: str | None = None, limit: int = 100) -> list[dict]:
        with self._lock:
            if provider:
                entries = list(self._stats.get(provider, []))
            else:
                entries = []
                for v in self._stats.values():
                    entries.extend(v)
                entries.sort(key=lambda e: e.get("timestamp", 0), reverse=True)
            return entries[:limit]

    def on_record(self, callback: Callable):
        self._callbacks.append(callback)


stats = ProviderStatsRegistry()
