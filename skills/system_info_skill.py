"""Skill: report live system resource metrics.

Reference implementation wrapping ``actions.system_monitor.get_system_status``.
Also demonstrates the ``required_packages`` dependency declaration — if
``psutil`` were not installed this skill would disable itself at startup
with a clear log message instead of crashing the assistant.
"""

from __future__ import annotations

from actions.system_monitor import get_system_status
from core.skills.base import Skill, SkillContext, SkillResult


class SystemInfoSkill(Skill):
    name = "system_info"
    description = "Reports CPU, RAM, GPU, temperature, uptime and process count."
    trigger_patterns = (
        r"\bsystem (?:status|info)\b",
        r"\bcpu usage\b",
        r"\bram (?:usage|status)?\b",
        r"\bmemory (?:usage|status)?\b",
        r"\bcomputer (?:status|performance)\b",
    )
    required_packages = ("psutil",)

    def execute(self, context: SkillContext) -> SkillResult:
        try:
            metrics = get_system_status()
        except Exception as exc:
            return SkillResult(
                success=False,
                response=f"Sorry, I could not read the system status: {exc}",
            )

        parts = [
            f"CPU {metrics['cpu_percent']}%",
            f"RAM {metrics['ram_percent']}% "
            f"({metrics['ram_used_gb']} GB of {metrics['ram_total_gb']} GB)",
        ]
        if metrics.get("cpu_temp_c") is not None:
            parts.append(f"CPU temperature {metrics['cpu_temp_c']}°C")
        if metrics.get("gpu_percent") is not None:
            parts.append(f"GPU {metrics['gpu_percent']}%")
        parts.append(f"Uptime {metrics['uptime']}")
        parts.append(f"{metrics['process_count']} processes")

        return SkillResult(success=True, response=" | ".join(parts))
