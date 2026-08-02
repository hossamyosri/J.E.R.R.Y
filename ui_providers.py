"""AI Provider settings widgets — rendered inside the existing settings surface.

Provides :class:`ProviderCard` (one card per registered provider) and
:class:`ProvidersSection` (the whole "AI Providers" section). These are plain
Qt widgets that get embedded into the app's existing CustomizeOverlay — this is
NOT a second, parallel settings surface.

Honesty rules baked into the UI:
  * There is no unified "check quota" button. Each provider exposes quota the
    way its API actually does (see core/provider_registry.py): header-based
    providers (openai/anthropic/openrouter) show real remaining requests/tokens
    parsed from the most recent real API response; status-only providers
    (gemini/nvidia) show a binary OK / Quota exceeded / Not yet tested.
  * The status line is populated by ANY real call that provider handles (the
    router, web_search, or the test connection itself) and is labelled
    "as of last call" so the copy is accurate.
"""

from __future__ import annotations

import concurrent.futures
from datetime import datetime
from typing import Any

from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QFont
from PyQt6.QtWidgets import (
    QFrame, QHBoxLayout, QLabel, QLineEdit, QPushButton,
    QVBoxLayout, QWidget,
)

from core.provider_base import ConnectionTestResult
from core.provider_config import config as provider_config
from core.provider_registry import get_provider_meta, get_registered_providers
from core.provider_status import (
    STATUS_ERROR, STATUS_OK, STATUS_QUOTA_EXCEEDED, STATUS_UNKNOWN, status_store,
)
from core.providers import create_provider
from memory.config_manager import load_api_keys, save_provider_api_key

# Palette mirrors ui.py's "Midnight Calm" theme so the section blends in.
C_PRI      = "#e8c88a"
C_PRI_DIM  = "#b8945c"
C_PRI_GHO  = "#3a2a14"
C_TEXT     = "#e8dcc4"
C_TEXT_DIM = "#6f6a5e"
C_TEXT_MED = "#a89a7e"
C_BORDER   = "#242836"
C_BORDER_B = "#3a4054"
C_GREEN    = "#8ecfc4"
C_RED      = "#c9576a"


def _lbl(txt: str, fs: int = 8, bold: bool = False, color: str = C_TEXT,
         align: Any = None) -> QLabel:
    w = QLabel(txt)
    if align is not None:
        w.setAlignment(align)
    w.setFont(QFont("Courier New", fs, QFont.Weight.Bold if bold else QFont.Weight.Normal))
    w.setStyleSheet(f"color: {color}; background: transparent;")
    return w


def _btn_style(color: str = C_PRI) -> str:
    return f"""
        QPushButton {{
            background: transparent; color: {color};
            border: 1px solid {C_PRI_DIM}; border-radius: 3px; padding: 4px 10px;
        }}
        QPushButton:hover {{ background: {C_PRI_GHO}; border: 1px solid {color}; }}
        QPushButton:disabled {{ color: {C_TEXT_DIM}; border-color: {C_BORDER}; }}
    """


def _input_style() -> str:
    return f"""
        QLineEdit {{
            background: #000d12; color: {C_TEXT};
            border: 1px solid {C_BORDER}; border-radius: 3px; padding: 4px 8px;
        }}
        QLineEdit:focus {{ border: 1px solid {C_PRI_DIM}; }}
    """


def _fmt_time(ts: float | None) -> str:
    if not ts:
        return ""
    return datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M")


class ProviderCard(QFrame):
    """A single provider's card: name, masked key, save, test, status line."""

    _pool = concurrent.futures.ThreadPoolExecutor(
        max_workers=3, thread_name_prefix="prov-test",
    )

    def __init__(self, provider_name: str, parent=None):
        super().__init__(parent)
        self._name = provider_name
        meta = get_provider_meta(provider_name)
        self._display = meta.get("display_name", provider_name)
        self._config_key = meta.get("config_key", provider_name + "_api_key")
        self._quota_mode = meta.get("quota_mode", "status_only")
        self._build()

    # ── construction ────────────────────────────────────────────────────────

    def _build(self):
        self.setStyleSheet(f"""
            QFrame {{
                background: #10131c; border: 1px solid {C_BORDER_B};
                border-radius: 6px; margin: 2px 0; padding: 6px;
            }}
        """)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(10, 8, 10, 8)
        lay.setSpacing(5)

        # Header: provider name + status chip
        hdr = QHBoxLayout()
        hdr.addWidget(_lbl(f"◆  {self._display.upper()}", 9, True, C_PRI))
        hdr.addStretch()
        self._status_chip = _lbl("", 7, bold=True, color=C_TEXT_DIM)
        hdr.addWidget(self._status_chip)
        lay.addLayout(hdr)

        # API key input + show/hide toggle
        key_row = QHBoxLayout()
        key_row.setSpacing(4)
        self._api_key = QLineEdit()
        self._api_key.setEchoMode(QLineEdit.EchoMode.Password)
        self._api_key.setPlaceholderText("Paste API key (or leave for env var)")
        self._api_key.setFont(QFont("Courier New", 9))
        self._api_key.setStyleSheet(_input_style())
        self._api_key.setFixedHeight(28)
        key_row.addWidget(self._api_key, 1)
        self._show_key_btn = QPushButton("SHOW")
        self._show_key_btn.setFixedSize(46, 26)
        self._show_key_btn.setFont(QFont("Courier New", 7))
        self._show_key_btn.setStyleSheet(_btn_style(C_TEXT_MED))
        self._show_key_btn.clicked.connect(self._toggle_key_visibility)
        key_row.addWidget(self._show_key_btn)
        lay.addLayout(key_row)

        # Buttons
        btn_row = QHBoxLayout()
        btn_row.setSpacing(6)
        self._test_btn = QPushButton("◈ TEST CONNECTION")
        self._test_btn.setFixedHeight(26)
        self._test_btn.setFont(QFont("Courier New", 7, QFont.Weight.Bold))
        self._test_btn.setStyleSheet(_btn_style(C_PRI))
        self._test_btn.clicked.connect(self._test_connection)
        btn_row.addWidget(self._test_btn)

        btn_row.addStretch()

        self._save_btn = QPushButton("▸ SAVE")
        self._save_btn.setFixedHeight(26)
        self._save_btn.setFont(QFont("Courier New", 7, QFont.Weight.Bold))
        self._save_btn.setStyleSheet(_btn_style(C_GREEN))
        self._save_btn.clicked.connect(self._save)
        btn_row.addWidget(self._save_btn)
        lay.addLayout(btn_row)

        # Status line
        self._status_line = _lbl("", 7, color=C_TEXT_DIM)
        self._status_line.setWordWrap(True)
        lay.addWidget(self._status_line)

        self.refresh()

    # ── data loading / saving ───────────────────────────────────────────────

    def refresh(self):
        """Reload the saved key and re-render the status line."""
        self._api_key.blockSignals(True)
        saved = load_api_keys().get(self._config_key, "")
        if saved:
            self._api_key.setText(saved)
        else:
            resolved = provider_config.get_provider_config(self._name).get("api_key", "")
            self._api_key.setText(resolved)
        self._api_key.blockSignals(False)
        self.refresh_status()

    def _collect_key(self) -> str:
        return self._api_key.text().strip()

    def _save(self):
        key = self._collect_key()
        try:
            save_provider_api_key(self._name, key)
            # Let the runtime pick it up immediately.
            provider_config.update_provider(self._name, {"api_key": key})
            self._status_chip.setText("SAVED ✓")
            self._status_chip.setStyleSheet(f"color: {C_GREEN}; background: transparent;")
            QTimer.singleShot(2500, self.refresh_status)
        except Exception as e:
            self._status_chip.setText("✗ SAVE FAILED")
            self._status_chip.setStyleSheet(f"color: {C_RED}; background: transparent;")
            self._status_line.setText(f"Save failed: {e}")

    # ── test connection ─────────────────────────────────────────────────────

    def _test_connection(self):
        key = self._collect_key()
        if key and key != load_api_keys().get(self._config_key, ""):
            # Ensure the test runs with the key currently typed in the box.
            save_provider_api_key(self._name, key)
            provider_config.update_provider(self._name, {"api_key": key})

        self._test_btn.setEnabled(False)
        self._test_btn.setText("⟳ TESTING…")
        self._status_chip.setText("⟳ TESTING")
        self._status_chip.setStyleSheet(f"color: {C_TEXT_MED}; background: transparent;")
        self._status_line.setText("Running the provider's lightweight test call…")

        def _run():
            prov = create_provider(self._name)
            if not prov:
                return ConnectionTestResult(success=False, error="Provider not available")
            return prov.test_connection()

        def _done(fut):
            try:
                r = fut.result()
            except Exception as e:  # pragma: no cover - defensive
                r = ConnectionTestResult(success=False, error=str(e))
            self._test_btn.setEnabled(True)
            self._test_btn.setText("◈ TEST CONNECTION")
            if r and r.success:
                self._status_chip.setText("✓ ONLINE")
                self._status_chip.setStyleSheet(f"color: {C_GREEN}; background: transparent;")
                self._status_line.setText(
                    f"✓ Connection OK — {r.latency * 1000:.0f}ms (model: {r.model or 'default'})"
                )
            else:
                err = (r.error if r else "FAILED")
                self._status_chip.setText("✗ OFFLINE")
                self._status_chip.setStyleSheet(f"color: {C_RED}; background: transparent;")
                self._status_line.setText(f"✗ {err}")
            self.refresh_status()

        fut = ProviderCard._pool.submit(_run)
        fut.add_done_callback(lambda f: QTimer.singleShot(0, lambda: _done(f)))

    # ── status line (honest per-provider formatting) ───────────────────────

    def refresh_status(self):
        st = status_store.get_status(self._name)
        status = st.get("status", "untested")

        # Status chip colour
        if status == STATUS_OK:
            self._status_chip.setText("● OK")
            chip_color = C_GREEN
        elif status == STATUS_QUOTA_EXCEEDED:
            self._status_chip.setText("● QUOTA EXCEEDED")
            chip_color = C_RED
        elif status == STATUS_ERROR:
            self._status_chip.setText("● ERROR")
            chip_color = C_RED
        else:
            self._status_chip.setText("○ NOT TESTED")
            chip_color = C_TEXT_DIM
        self._status_chip.setStyleSheet(f"color: {chip_color}; background: transparent;")

        when = _fmt_time(st.get("last_checked"))
        quota_mode = self._quota_mode

        if status == STATUS_QUOTA_EXCEEDED:
            text = f"Quota exceeded (as of {when})" if when else "Quota exceeded"
            self._status_line.setStyleSheet(f"color: {C_RED}; background: transparent;")
            self._status_line.setText(text)
            return

        if status == STATUS_ERROR:
            self._status_line.setStyleSheet(f"color: {C_RED}; background: transparent;")
            self._status_line.setText(f"Error: {st.get('last_error') or 'unknown'}")
            return

        if quota_mode == "headers":
            req = st.get("requests_remaining")
            tok = st.get("tokens_remaining")
            if status == STATUS_UNKNOWN or (req is None and tok is None):
                self._status_line.setStyleSheet(f"color: {C_TEXT_DIM}; background: transparent;")
                self._status_line.setText(
                    "Not yet known — will update after the first real call "
                    "(openai/anthropic report remaining requests/tokens via "
                    "rate-limit response headers)."
                )
                return
            parts = []
            if req is not None:
                parts.append(f"{req} requests remaining")
            if tok is not None:
                parts.append(f"{tok} tokens remaining")
            suffix = f" (as of last call, {when})" if when else ""
            self._status_line.setStyleSheet(f"color: {C_TEXT_MED}; background: transparent;")
            self._status_line.setText(" / ".join(parts) + suffix)
            return

        # status-only providers (gemini / nvidia)
        if status == STATUS_UNKNOWN:
            self._status_line.setStyleSheet(f"color: {C_TEXT_DIM}; background: transparent;")
            self._status_line.setText(
                "Not yet tested. (This provider exposes no numeric quota — "
                "status is OK / Quota exceeded only.)"
            )
        elif status == STATUS_OK:
            self._status_line.setStyleSheet(f"color: {C_TEXT_MED}; background: transparent;")
            self._status_line.setText(f"OK (as of {when})" if when else "OK")
        else:  # error
            self._status_line.setStyleSheet(f"color: {C_RED}; background: transparent;")
            self._status_line.setText(f"Error: {st.get('last_error') or 'unknown'}")

    # ── helpers ─────────────────────────────────────────────────────────────

    def _toggle_key_visibility(self):
        if self._api_key.echoMode() == QLineEdit.EchoMode.Password:
            self._api_key.setEchoMode(QLineEdit.EchoMode.Normal)
            self._show_key_btn.setText("HIDE")
        else:
            self._api_key.setEchoMode(QLineEdit.EchoMode.Password)
            self._show_key_btn.setText("SHOW")


class ProvidersSection(QWidget):
    """The whole "AI Providers" section: a card per registered provider."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._cards: dict[str, ProviderCard] = {}
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(4)

        lay.addWidget(_lbl("◈ AI PROVIDERS", 10, True, C_PRI))
        note = _lbl(
            "Quota is read the way each provider actually exposes it — no fake "
            "unified check. Keys are stored in config/api_keys.json.",
            6, color=C_TEXT_DIM,
        )
        note.setWordWrap(True)
        lay.addWidget(note)

        for pname in get_registered_providers():
            card = ProviderCard(pname)
            self._cards[pname] = card
            lay.addWidget(card)

        lay.addStretch()

    def refresh_all(self):
        for card in self._cards.values():
            card.refresh()
