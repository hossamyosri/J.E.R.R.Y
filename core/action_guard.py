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

# file_controller path shortcuts (mirrors actions.file_controller._resolve_path).
# Protected-root / other-profile refusal still runs independently in
# validate_machine_paths; this mapping only decides confirm-vs-allow so the
# "user's own desktop" counts as the user's workspace.
_FC_SHORTCUT_DIRS = (
    "desktop", "downloads", "documents", "pictures", "music", "videos",
)
# file_controller actions that are always consequential regardless of location.
_FC_ALWAYS_CONFIRM = {"delete", "organize_desktop"}
# file_controller actions that may modify the filesystem.
_FC_MUTATING = {
    "create_file", "create_folder", "write", "rename", "move", "copy", "open",
}


def _fc_path_inside_profile(raw: str, profile: str) -> bool:
    """True when a file_controller *base path* arg targets the user's workspace.

    Shortcuts ("desktop", "home", ...) map under the current profile;
    absolute paths are checked against the canonical profile prefix.  A
    path that cannot be canonicalized (UNC, device, drive-relative, stray
    colon, any ``..``) is NOT considered inside -> confirm (fail safe).
    The hard protected-root refusal still runs in validate_machine_paths.
    """
    if not raw:
        return True      # empty -> file_controller defaults to desktop (inside)
    lower = raw.strip().lower()
    if lower in _FC_SHORTCUT_DIRS or lower == "home":
        return True
    kind, canon = _canon_windows(raw)
    if kind != "ok" or not canon:
        return False
    return bool(profile) and (
        canon == profile or canon.startswith(profile + "\\")
    )


def _fc_inside_profile(args: dict) -> bool:
    """All *path-like* args of a file_controller call target the user's
    own profile, and single-element args (name/new_name) contain no
    traversal elements."""
    profile = _profile_canon()
    if not profile:
        return False     # cannot prove it is inside -> confirm
    for key, default in (("path", "desktop"), ("destination", "")):
        v = str(args.get(key) or default)
        if not _fc_path_inside_profile(v, profile):
            return False
    for key in ("name", "new_name"):
        v = args.get(key)
        if isinstance(v, str) and v:
            parts = [p for p in v.replace("/", "\\").split("\\") if p]
            if ".." in parts or len(parts) > 1:
                return False
    return True


def _fc_target_abs(args: dict, key: str) -> str:
    """Approximate absolute path for a file_controller target (read-only
    policy use): shortcut-expanded, canonicalized; '' if it cannot be.

    For ``key == "path"`` the effective target is base (+ args["name"]);
    for ``key == "destination"`` it is the canonical destination itself.
    """
    profile = _profile_canon()

    def _canon_base(raw: str) -> str:
        lower = raw.strip().lower()
        if lower == "home" and profile:
            return profile
        if lower in _FC_SHORTCUT_DIRS and profile:
            return f"{profile}\\{lower}"
        kind, canon = _canon_windows(raw)
        return canon if kind == "ok" else ""

    if key == "destination":
        return _canon_base(str(args.get("destination") or ""))

    base = _canon_base(str(args.get("path") or "desktop"))
    if not base:
        return ""
    name = str(args.get("name") or "").strip()
    if not name:
        return base
    kind, canon = _canon_windows(f"{base}\\{name}")
    return canon if kind == "ok" else ""


def _fs_exists(path: str) -> bool:
    """Read-only existence probe for the overwrite/confirm decision.

    Any stat error is treated as "exists" so policy can never over-allow
    (fail closed towards confirmation).
    """
    if not path:
        return True
    try:
        return os.path.exists(path)
    except Exception:
        return True


def _f_file_controller(args):
    action = str(args.get("action", "")).lower()

    # Read-only tier — unchanged (§4 tier 1).
    if action in ("read", "list", "find", "largest", "disk_usage", "info"):
        return "allow", None

    # Always consequential, regardless of location.
    if action in _FC_ALWAYS_CONFIRM:
        return "confirm", (
            f"file {args.get('action') or 'operation'} on "
            f"{args.get('path') or args.get('name') or 'path'}"
        )

    # Unknown action -> fail closed to confirmation.
    if action not in _FC_MUTATING:
        return "confirm", f"unknown file operation '{args.get('action')}'"

    # Low-risk user-level operations (Phase 17 Part 4): create/rename/
    # move/copy/open inside approved user locations run WITHOUT a
    # confirmation prompt — Windows permissions alone govern them.
    if not _fc_inside_profile(args):
        return "confirm", (
            f"file {action} outside the user's own folders or with a "
            f"traversal/nested name (path={args.get('path')!r}, "
            f"destination={args.get('destination')!r})"
        )

    # Overwrite protection: writing/creating over an existing file needs
    # confirmation; appending never overwrites.
    if action in ("create_file", "write"):
        target = _fc_target_abs(args, "path")
        if _fs_exists(target):
            if action == "write" and args.get("append"):
                return "allow", None
            verbed = "Overwriting" if action == "write" else "Creating over"
            return "confirm", f"{verbed} the existing file {target}"
        return "allow", None

    # move/copy landing on an existing file would overwrite it.
    if action in ("move", "copy"):
        dst = _fc_target_abs(args, "destination")
        if not dst:
            return "confirm", (
                f"file {action} destination could not be verified"
            )
        landing = dst
        if _fs_exists(dst):
            try:
                if os.path.isdir(dst):
                    # file_controller lands the (base/name) source name in dst
                    src_base = str(args.get("path") or "desktop")
                    src_name = str(args.get("name") or "").strip() or (
                        src_base.replace("\\", "/").rstrip("/\\").split("/")[-1]
                        or ""
                    )
                    if src_name:
                        landing = f"{dst}\\{src_name}"
            except Exception:
                return "confirm", f"file {action} destination could not be verified"
        if landing and _fs_exists(landing):
            try:
                if not os.path.isdir(landing):
                    return "confirm", (
                        f"file {action} would overwrite existing {landing}"
                    )
            except Exception:
                return "confirm", f"file {action} could not be verified"
        return "allow", None

    # rename / create_folder / open inside the user's own profile.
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


def _f_open_app(args):
    """open_app (actions/open_app.py): launching programs is consequential.
    A curated application alias runs free so the deterministic voice path
    stays prompt-free; an LLM/STT-supplied target that is not a known alias
    converges to a confirmation tier instead of launching unchecked
    (Phase 18 S-3 closure)."""
    raw = str(args.get("app_name") or args.get("app") or "").strip()
    if not raw:
        return "confirm", "open_app with no application target (fail closed)"
    try:
        from actions.open_app import _is_known_alias
    except Exception:
        return "confirm", "open_app policy lookup unavailable (fail closed)"
    if _is_known_alias(raw):
        return "allow", None
    return "confirm", f"launching '{raw}' — unrecognized application target"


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
    "open_app":            _f_open_app,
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
