"""core/shutdown_intent.py — deterministic shutdown-phrase detection.

The pre-LLM fast path for "close yourself": every user-input entry point
(main chat, Gemini Live voice turn, local STT turn, dashboard text command)
checks the raw utterance here BEFORE any model round-trip, so a clear
phrase closes the application essentially immediately and reconnect logic
is never entered.

Matching is exact on a *normalized* utterance:

  - Unicode direction/bidi control marks and zero-width characters removed
  - Arabic orthography folded (hamza carriers ``أ إ آ ٱ -> ا``,
    ``ة -> ه``, ``ى -> ي``, tatweel dropped)
  - casefolded
  - punctuation stripped anywhere (so trailing ".!؟،" and spoken
    variants like "خلاص، اقفل" normalize to the same key)
  - all whitespace runs (regular, NBSP, tabs) collapsed to one space

Normalization applies to BOTH sides (utterance and the phrase table), so
STT variance (spacing, hamza choice, ta-marbuta) no longer prevents a
match, while multi-word utterances such as "اقفل chrome" or
"close this file" still never match — they name an object and are real
application/file commands, not a request to close JARViS.

Pure functions, no I/O, no network — safe to call from any thread.
"""

from __future__ import annotations

import re

# Direction / bidi control marks and zero-width characters STT output
# sometimes carries.
_CONTROLS = "\u200b\u200c\u200d\u200e\u200f\u202a\u202b\u202c\u202d\u202e\u2066\u2067\u2068\u2069\ufeff"

# Punctuation stripped anywhere in the utterance (Arabic + Latin).
_PUNCT = ".!؟?،؛:…\"'\u2018\u2019\u201c\u201d«»`|( )[]{}\\/~*-\u2013\u2014"

_CONTROL_TABLE = {ord(ch): None for ch in _CONTROLS}
_PUNCT_SET = set(_PUNCT)

# Arabic orthography folding: speech engines emit hamza forms
# inconsistently; fold them so "أقفل"/"إقفل"/"اقفل" are one phrase.
_CHAR_FOLDS = str.maketrans({
    "\u0623": "\u0627",   # أ -> ا
    "\u0625": "\u0627",   # إ -> ا
    "\u0622": "\u0627",   # آ -> ا
    "\u0671": "\u0627",   # ٱ -> ا
    "\u0629": "\u0647",   # ة -> ه
    "\u0649": "\u064a",   # ى -> ي
})
_TATWEEL_TABLE = {ord("\u0640"): None}

_WHITESPACE_RE = re.compile(r"[\s\u00a0\u2007\u202f]+")

# Canonical shutdown phrases (written with any orthography; both sides are
# normalized before comparison).  Includes the Phase-13/14 keyword set plus
# the Phase-17 additions.  Kept deliberately narrow: a bare "اقفل" or
# "exit" only matches when the WHOLE utterance is that phrase, so
# object-carrying commands ("اقفل chrome", "close this file") cannot match.
SHUTDOWN_PHRASES: tuple[str, ...] = (
    # English
    "close yourself",
    "close jarvis",
    "shutdown",
    "shut down",
    "shutdown yourself",
    "shut yourself down",
    "goodbye",
    "good bye",
    "bye",
    "exit",
    "quit",
    "stop jarvis",
    "exit jarvis",
    # Arabic
    "اقفل نفسك",
    "اغلق نفسك",
    "اقفل",                 # alone: only matches a bare "اقفل" utterance
    "خلاص اقفل",
    "مع السلامة",
    "مع السلامه",
    "اخرج",
    "إنهاء",
    "انهاء",
    "انهي نفسك",
    "وقف نفسك",
    # Turkish (legacy Phase-13 set)
    "kapat kendini",
    "kapan",
    "güle güle",
)


def normalize_utterance(text: str) -> str:
    """Canonical form used for shutdown-phrase comparison.

    Returns the folded utterance (may be empty for pathological input);
    never raises.
    """
    if not isinstance(text, str):
        return ""
    s = text.translate(_CONTROL_TABLE)
    s = "".join(ch for ch in s if ch not in _PUNCT_SET)
    s = s.translate(_CHAR_FOLDS).translate(_TATWEEL_TABLE)
    s = s.casefold().strip()
    return _WHITESPACE_RE.sub(" ", s)


_NORMALIZED_PHRASES = frozenset(normalize_utterance(p) for p in SHUTDOWN_PHRASES)


def is_shutdown_phrase(text: str) -> bool:
    """True when the *whole utterance* is a shutdown request.

    Deliberately whole-utterance exact matching (after normalization): a
    phrase naming an object — "اقفل chrome", "close this file",
    "close the window" — must NOT close the assistant.
    """
    if not isinstance(text, str) or len(text) > 1024:
        return False            # pathological input -> not a shutdown
    key = normalize_utterance(text)
    return bool(key) and key in _NORMALIZED_PHRASES
