"""Backward-compatible alias for :mod:`core.logging_setup`.

Existing modules import ``core.log_setup``; this file simply makes that name
resolve to the same module object as ``core.logging_setup`` so loggers,
handlers and module-global state (e.g. ``_CONSOLE_STREAM``) are shared.
Prefer ``from core.logging_setup import get_logger`` in new code.
"""

import sys as _sys

from core import logging_setup as _logging_setup

_sys.modules[__name__] = _logging_setup
