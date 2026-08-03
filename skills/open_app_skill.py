"""Skill: open an application on the user's computer.

Reference implementation wrapping ``actions.open_app``.
"""

from __future__ import annotations

import re

from actions.open_app import open_app as _open_app
from core.skills.base import Skill, SkillContext, SkillResult

# Captures the app name after "open/launch", tolerating polite filler words.
_APP_NAME_RE = re.compile(
    r"\b(?:open|launch)\s+(?P<name>[\w .'&-]+?)(?:\s+(?:please|now|for me))?\s*$",
    re.IGNORECASE,
)


class OpenAppSkill(Skill):
    name = "open_app"
    description = "Opens, launches or starts an application on the computer."
    trigger_patterns = (
        r"\b(?:open|launch)\b",
        r"\bstart (?:up )?(?:the )?(?:app|program|application)\b",
    )

    def execute(self, context: SkillContext) -> SkillResult:
        match = _APP_NAME_RE.search(context.text)
        app_name = match.group("name").strip() if match else ""

        if not app_name:
            return SkillResult(
                success=False,
                response="Which application would you like me to open?",
            )

        response = _open_app(parameters={"app_name": app_name})
        return SkillResult(success="Opened" in response, response=response)
