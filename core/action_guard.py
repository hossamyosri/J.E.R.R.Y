"""
core/action_guard.py — centralized consequential-action policy.

Single authorization point at the LLM-tool boundary (main._execute_tool).
Policy evidence (WP2/audit) per module: see .scratch/audit/report.md F-series
and spec §4.  Design rules:

- Low-risk / read-only operations pass through with no prompt (§4 tier 1).
- Destructive / externally consequential operations require explicit,
  trustworthy confirmation (§4 tier 2) — bound to the exact tool name plus
  a digest of the exact parameters; a stale, expired, mismatched, or
  previously used confirmation is rejected.
- LLM output or speech recognition alone is never authorization.
- Cancellation, timeout, error, or unknown confirmer → no action (fail closed).
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import os
import threading
import time
import uuid
from pathlib import Path

logger_name = __name__

CONFIRM_TTL_S = 60.0          # how long a *registered* confirmation stays valid
_SALT = "JARVIS-ACTION-GUARD-v1"

# OS roots the file tools must never touch (write/delete/move targets).
_PROTECTED_ROOTS = (
    r"C:\Windows",
    r"C:\Program Files",
    r"C:\Program Files (x86)",
    r"C:\ProgramData",
)
# Under C:\Users only the *current* user's profile stays writable
# (so Desktop organize etc. keep working; other profiles are refused).
_USERS_ROOT = r"C:\Users"

_A_ACTIONS_DIR = Path(__file__).resolve().parent           # .../core → repo root
_REPO_ROOT = _A_ACTIONS_DIR.parent


class ActionDenied(Exception):
    """Raised when a consequential action must not proceed."""


@dataclasses.dataclass
class ConfirmationRequest:
    """Per-request confirmation state.  The confirming UI writes ``answer``
    into *this* object only — never into shared/module state — so concurrent
    confirmations cannot consume each other's responses."""
    event: threading.Event = dataclasses.field(default_factory=threading.Event)
    answer: bool | None = None      # None = unanswered (timed-out / cancelled)
    request_id: str = ""


def _exact_digest(tool_name: str, args: dict) -> str:
    """Canonical digest of (tool, params) — binds confirmation to exact params."""
    try:
        canonical = json.dumps(
            {"t": tool_name, "a": args},
            sort_keys=True, default=str, ensure_ascii=True,
        )
    except Exception:
        canonical = repr({"t": tool_name, "a": args})
    return hashlib.sha256((canonical + _SALT).encode("utf-8")).hexdigest()


def _short_digest(digest: str) -> str:
    return digest[:12].upper()


def _summarize_args(args: dict) -> str:
    """Human-readable, secret-safe-ish parameter summary (bounded size)."""
    parts = []
    for k, v in args.items():
        sv = json.dumps(v, ensure_ascii=False, default=str)
        parts.append(f"{k}={sv}")
    out = ", ".join(parts)
    if len(out) > 600:
        out = out[:600] + " …(truncated)"
    return out or "(no parameters)"


def _path_is_protected(raw: str) -> bool:
    """True when a path target lies under a protected OS/system location.

    Windows-aware canonicalization — a bare casefold prefix test is not
    sufficient because the OS path normalization differs from Python's:

      - device prefixes ``\\\\?\\`` / ``\\\\.\\`` / ``\\??\\`` / ``/?/`` extend
        and change the comparison (Python keeps them verbatim);
      - Win32 path normalization strips *per-element* trailing dots/spaces;
      - any UNC target (network shares, incl. admin shares
        ``\\\\host\\c$\\...``) is refused outright;
      - drive-relative forms (``C:file``) use the drive's CWD mapping → refused;
      - stray ``:`` (NTFS alternate data streams etc.) → refused;
      - ``..``/``.`` segments are resolved lexically BEFORE comparing;
      - a second check runs on ``os.path.realpath`` output, which follows
        junctions/symlinks and mapped/substituted drives.

    The check runs on *both* the lexical form and the realpath form; whichever
    reveals a protected target wins (refusal).
    """
    if not raw or not isinstance(raw, str) or len(raw) > 1024:
        return True   # pathological input → treat as protected (fail closed)

    kind, canon = _canon_windows(raw)
    if kind == "refuse":
        return True
    if kind == "overlap" or _canon_protected(canon):
        return True

    # Second opinion: realpath follows junctions/symlinks and expands
    # substituted/mapped drives toward their UNC target.
    try:
        real = os.path.realpath(_strip_device_prefix(raw))
    except Exception:
        return True
    if real and len(real) < 1024:
        rkind, rc = _canon_windows(real)
        if rkind == "refuse":
            return True
        if _canon_protected(rc):
            return True
    return False


_DEVICE_PREFIXES = ("\\\\?\\", "\\\\.\\", "\\??\\")


def _strip_device_prefix(raw: str) -> str:
    s = raw.replace("/", "\\").strip().strip('"')
    s = s.replace("/??/", "\\??\\").replace("//?//", "\\\\?\\")
    for pre in _DEVICE_PREFIXES:
        if s.startswith(pre):
            s = s[len(pre):]
            break
    if s.upper().startswith("UNC\\"):      # \\?\UNC\server\share → \\server\share
        s = "\\\\" + s[4:]
    return s


def _canon_windows(raw: str) -> tuple[str, str]:
    """Lexical Windows canonicalization.

    Returns (kind, canon):
      "ok"     — canon is a normalized path (drive-rooted or relative)
      "refuse" — UNC, device-relative, drive-relative, suspect colon, or
                 escaping ``..`` (cannot be canonicalized safely)
    """
    s = raw.replace("/", "\\").strip().strip('"').strip()
    for pre in _DEVICE_PREFIXES:
        if s.startswith(pre):
            s = s[len(pre):]
            break
    if s.upper().startswith("UNC\\"):       # device-UNC form
        s = "\\\\" + s[4:]

    if s.startswith("\\\\"):
        # UNC target — policy refuses network locations outright (MED-3)
        return "refuse", ""
    if len(s) >= 2 and s[1] == ":":
        drive = s[0].upper()
        rest = s[2:]
        if not rest.startswith("\\"):
            # drive-relative: canonical path depends on that drive's CWD,
            # which the check cannot see → refuse (fail closed)
            return "refuse", ""
        segs = rest[1:].split("\\")
    elif s.startswith("\\"):               # absolute without drive → CWD-dependent
        return "refuse", ""
    else:                                  # plain relative path
        drive = ""
        segs = s.split("\\")

    stack: list[str] = []
    for seg in segs:
        if seg == "..":                    # parent traversal (incl. after rstrip)
            if not stack:
                return "refuse", ""        # escapes above root → CWD-dependent
            stack.pop()
            continue
        seg = seg.rstrip(". ")             # Win32 per-element trailing dots/spaces
        if seg in ("", "."):
            continue
        if ":" in seg:                     # streams/dev-name colon abuse
            return "refuse", ""
        stack.append(seg)

    canon = (f"{drive}:\\" if drive else "") + "\\".join(stack)
    return "ok", canon.casefold()


def _canon_protected(canon: str) -> bool:
    if not canon:
        return True
    profile = _profile_canon()
    for root in _PROTECTED_ROOTS:
        rc = root.casefold()
        if canon == rc or canon.startswith(rc + "\\"):
            return True
    up = _USERS_ROOT.casefold()
    if canon == up or canon.startswith(up + "\\"):
        if profile and (canon == profile or canon.startswith(profile + "\\")):
            return False                  # current user's own profile: allowed
        return True                       # other/unknown profiles: refused
    return False


def _profile_canon() -> str:
    prof = os.environ.get("USERPROFILE") or ""
    if not prof:
        return ""
    kind, canon = _canon_windows(prof)
    return canon if kind == "ok" else ""


# ── Per-tool classification rules (evidence-based) ───────────────────────────

def _f_file_controller(args):
    action = str(args.get("action", "")).lower()
    if action in ("delete", "write", "move", "copy", "rename", "organize_desktop"):
        return "confirm", f"file {args.get('action') or 'operation'} on {args.get('path') or args.get('name') or 'path'}"
    return "allow", None


def _f_desktop_control(args):
    action = str(args.get("action", "")).lower()
    task = str(args.get("task", "")).strip()
    if action in ("organize", "clean"):
        return "confirm", f"desktop {action} (files will be moved/deleted)"
    if action == "task" or task:
        return "confirm", "executing LLM-generated desktop code"
    return "allow", None


def _f_send_message(args):
    return "confirm", "sending an external message"


def _f_computer_settings(args):
    return "confirm", "changing a computer system setting"


def _f_computer_control(args):
    return "confirm", "driving the user's mouse/keyboard"


def _f_dev_agent(args):
    return "confirm", "creating a project (writes files; may install packages)"


def _f_game_updater(args):
    return "confirm", "launching game platform/updater processes"


def _f_code_helper(args):
    return "confirm", "writing/overwriting code files"


def _f_file_processor(args):
    action = str(args.get("action", "")).lower()
    if action in ("convert", "compress", "resize", "run"):
        return "confirm", f"file {action} (writes output files)"
    return "allow", None


def _f_youtube_video(args):
    if str(args.get("save", "")).lower() in ("yes", "true", "1"):
        return "confirm", "downloading/saving a youtube file"
    return "allow", None


def _f_creative_tool(args):
    """creative_tool dispatch (actions/creative_tools.py): every registered
    action is consequential (external publication or content creation);
    unknown actions fail closed to confirm."""
    action = str(args.get("action", "")).lower().strip()
    if action in ("post_facebook", "post_instagram", "post_linkedin"):
        return "confirm", f"publishing content externally ({action})"
    if action in ("generate_presentation", "canva_create"):
        return "confirm", "generating external content (writes files/designs)"
    return "confirm", f"creative_tool action '{action or '(unspecified)'}' (fail closed)"


_RULES = {
    "file_controller":     _f_file_controller,
    "desktop_control":     _f_desktop_control,
    "send_message":        _f_send_message,
    "computer_settings":   _f_computer_settings,
    "computer_control":    _f_computer_control,
    "dev_agent":           _f_dev_agent,
    "game_updater":        _f_game_updater,
    "code_helper":         _f_code_helper,
    "file_processor":      _f_file_processor,
    "youtube_video":       _f_youtube_video,
    "creative_tool":       _f_creative_tool,
}


def classify(tool_name: str, args: dict) -> tuple[str, str | None]:
    """Return ("confirm", reason) or ("allow", None) for a tool invocation."""
    rule = _RULES.get(tool_name)
    if rule is None:
        return "allow", None
    try:
        level, reason = rule(dict(args or {}))
    except Exception as e:   # classifier fault → fail closed
        return "confirm", f"policy evaluation error ({e})"
    if level not in ("allow", "confirm"):
        return "confirm", "policy evaluation error"
    return level, reason


def validate_machine_paths(args: dict) -> None:
    """Refuse file targets under protected OS roots (pre-confirmation check)."""
    keys = ("path", "destination", "output_path", "file_path", "name", "new_name")
    for k in keys:
        v = args.get(k)
        if isinstance(v, str) and v and _path_is_protected(v):
            raise ActionDenied(f"Path under a protected system location: {k}={v!r}")
        if isinstance(v, list):
            for item in v:
                if isinstance(item, str) and item and _path_is_protected(item):
                    raise ActionDenied(
                        f"Path under a protected system location: {k}={item!r}"
                    )


class ActionGuard:
    """One-time, TTL-bound confirmation registry."""

    def __init__(self):
        self._pending: dict[str, tuple[str, float]] = {}   # id -> (digest, expiry)

    def register_request(self, tool_name: str, args: dict) -> tuple[str, str]:
        digest = _exact_digest(tool_name, args)
        rid = uuid.uuid4().hex
        self._pending[rid] = (digest, time.monotonic() + CONFIRM_TTL_S)
        return rid, _short_digest(digest)

    def cancel_request(self, rid: str) -> bool:
        """Cancellation removes the pending request (cannot be consumed later)."""
        return self._pending.pop(rid, None) is not None

    def consume_request(
        self, rid: str, tool_name: str, args: dict, now: float | None = None
    ) -> bool:
        now = time.monotonic() if now is None else now
        entry = self._pending.get(rid)
        if entry is None:
            return False
        digest, expiry = entry
        del self._pending[rid]                     # single use
        if now > expiry:
            return False                           # expired
        if digest != _exact_digest(tool_name, args):
            return False                           # parameters changed after prompt
        return True

    def expire_all(self) -> None:
        now = time.monotonic()
        for rid in [r for r, (_, exp) in self._pending.items() if now > exp]:
            self._pending.pop(rid, None)


_GUARD = ActionGuard()


def authorize(
    tool_name: str,
    args: dict,
    confirmer=None,
) -> str:
    """Authorize (tool_name, exact args) at the action-execution boundary.

    confirmer: callable ``(request_id, title, detail) -> bool`` supplied from
    a trusted wiring (the HUD). LLM text/STT output alone can never satisfy
    this. On "allow" classifications this returns quickly.
    Raises ActionDenied on refusal/timeout/invalid confirmation.
    """
    level, reason = classify(tool_name, args)

    if level == "allow":
        validate_machine_paths(dict(args or {}))
        return "allowed"

    # Pre-confirmation hard refusals
    args_scan = dict(args or {})
    if tool_name == "dev_agent":
        args_scan.setdefault("project_name", "")
    try:
        validate_machine_paths(args_scan)
    except ActionDenied:
        raise

    rid, short = _GUARD.register_request(tool_name, args_scan)
    title = f"Confirm: {tool_name}"
    detail = (
        f"JARViS wants to run: {tool_name}\n"
        f"Reason: {reason or 'consequential action'}\n"
        f"Request: {short}\n"
        f"Parameters: {_summarize_args(args_scan)}\n\n"
        "Approve this exact action? (No = skip it)"
    )

    ok = False
    try:
        if confirmer is None:
            # Fail closed: no trusted confirmation channel → no action.
            raise ActionDenied("no confirmation channel available (refusing)")
        try:
            answered = confirmer(rid, title, detail)
        except Exception as e:
            raise ActionDenied(f"confirmation error ({e})") from e
        if not answered:
            raise ActionDenied("confirmation refused, timed out, or cancelled")
        if not _GUARD.consume_request(rid, tool_name, args_scan):
            raise ActionDenied("confirmation could not be validated (expired, "
                               "reused, or parameters changed)")
        ok = True
        return "confirmed"
    finally:
        if not ok:
            # Cancellation: remove any not-yet-consumed pending request so it
            # can never be consumed afterwards.
            _GUARD.cancel_request(rid)


def reset_pending() -> None:
    """Drop unfulfilled confirmation registrations (e.g. on app shutdown)."""
    _GUARD.expire_all()
    _GUARD._pending.clear()
