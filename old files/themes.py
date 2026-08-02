# themes.py
"""
Holographic theme presets for the AI assistant HUD.
Each theme defines a full color palette and glass/glow parameters.

Usage:
    from config.themes import theme_manager
    theme_manager.apply("cyber_amber")
"""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass
class HoloTheme:
    name: str
    label: str

    # Core palette
    primary: str       = "#00d4ff"   # Cyan hologram
    primary_dim: str   = "#007a99"
    primary_ghost: str = "#003044"
    accent: str        = "#ff6b00"   # Orange
    accent2: str       = "#ffcc00"   # Yellow
    green: str         = "#00ff88"
    green_dim: str     = "#00aa55"
    red: str           = "#ff3355"
    muted: str         = "#ff3366"
    white: str         = "#d8f8ff"

    # Glass / background
    bg: str            = "#00060a"
    dark: str          = "#000d14"
    panel: str         = "#010d14"
    panel2: str        = "#010f18"
    bar_bg: str        = "#011520"

    # Borders
    border: str        = "#0d3347"
    border_b: str      = "#1a5c7a"
    border_a: str      = "#0f4060"

    # Text
    text: str          = "#8ffcff"
    text_dim: str      = "#3a8a9a"
    text_med: str      = "#5ab8cc"

    # Glassmorphism
    glass_bg: str      = "#03080e"
    glass_card: str    = "rgba(10,20,40,0.75)"
    glass_border: str  = "rgba(0,212,255,0.25)"
    glass_blur: int    = 12

    # Holographic glow
    glow_intensity: float = 1.0    # 0-1 multiplier for glow layers
    particle_density: float = 1.0  # 0-1 multiplier for ambient particles


# ── Theme presets ─────────────────────────────────────────────────────────────

THEMES: dict[str, HoloTheme] = {
    "cyber_cyan": HoloTheme(
        name="cyber_cyan", label="Cyber Cyan",
        primary="#00d4ff", primary_dim="#007a99", primary_ghost="#003044",
        accent="#ff6b00",
        bg="#00060a", dark="#000d14",
        glass_bg="#03080e",
    ),
    "cyber_amber": HoloTheme(
        name="cyber_amber", label="Cyber Amber",
        primary="#ff8800", primary_dim="#cc6600", primary_ghost="#331a00",
        accent="#ffcc00",
        bg="#0a0600", dark="#0f0800",
        glass_bg="#0e0803",
        border="#4d2a00", border_b="#804700", border_a="#663800",
        text="#ffcc88", text_dim="#996600", text_med="#cc8800",
        glass_card="rgba(40,25,5,0.75)",
        glass_border="rgba(255,136,0,0.25)",
    ),
    "rose_gold": HoloTheme(
        name="rose_gold", label="Rose Gold",
        primary="#ff6b9d", primary_dim="#cc5588", primary_ghost="#331122",
        accent="#ffcc00",
        bg="#0a0004", dark="#100008",
        glass_bg="#0e0308",
        border="#4d1a33", border_b="#803355", border_a="#662244",
        text="#ffb8cc", text_dim="#995566", text_med="#cc7799",
        glass_card="rgba(40,10,25,0.75)",
        glass_border="rgba(255,107,157,0.25)",
    ),
    "emerald": HoloTheme(
        name="emerald", label="Emerald",
        primary="#00ff88", primary_dim="#00aa55", primary_ghost="#003311",
        accent="#00d4ff",
        bg="#000a04", dark="#000f06",
        glass_bg="#030e08",
        border="#0d4d2a", border_b="#1a8047", border_a="#10663a",
        text="#88ffbb", text_dim="#3a9966", text_med="#5acc88",
        glass_card="rgba(5,40,20,0.75)",
        glass_border="rgba(0,255,136,0.25)",
    ),
    "deep_violet": HoloTheme(
        name="deep_violet", label="Deep Violet",
        primary="#aa66ff", primary_dim="#8844cc", primary_ghost="#221133",
        accent="#ff66cc",
        bg="#04000a", dark="#06000f",
        glass_bg="#08030e",
        border="#2a0d4d", border_b="#471a80", border_a="#3a1066",
        text="#cc88ff", text_dim="#773399", text_med="#9955cc",
        glass_card="rgba(20,5,40,0.75)",
        glass_border="rgba(170,102,255,0.25)",
    ),
}


class ThemeManager:
    def __init__(self):
        self._current: HoloTheme | None = None

    @property
    def current(self) -> HoloTheme | None:
        return self._current

    def apply(self, theme_name: str) -> bool:
        """Apply a theme by name. Returns True on success."""
        theme = THEMES.get(theme_name)
        if not theme:
            return False
        self._current = theme
        self._apply_to_color_class(theme)
        return True

    def apply_dict(self, palette: dict[str, str]) -> bool:
        """Apply raw palette dict (from config). Sets a custom theme."""
        from ui import C
        for key in dir(C):
            if key.startswith("_"):
                continue
            val = palette.get(key)
            if val:
                setattr(C, key, val)
        self._current = None
        return True

    def _apply_to_color_class(self, theme: HoloTheme):
        from ui import C
        mapping = {
            "BG":        theme.bg,
            "PANEL":     theme.panel,
            "PANEL2":    theme.panel2,
            "BORDER":    theme.border,
            "BORDER_B":  theme.border_b,
            "BORDER_A":  theme.border_a,
            "PRI":       theme.primary,
            "PRI_DIM":   theme.primary_dim,
            "PRI_GHO":   theme.primary_ghost,
            "ACC":       theme.accent,
            "ACC2":      theme.accent2,
            "GREEN":     theme.green,
            "GREEN_D":   theme.green_dim,
            "RED":       theme.red,
            "MUTED_C":   theme.muted,
            "TEXT":      theme.text,
            "TEXT_DIM":  theme.text_dim,
            "TEXT_MED":  theme.text_med,
            "WHITE":     theme.white,
            "DARK":      theme.dark,
            "BAR_BG":    theme.bar_bg,
        }
        for key, val in mapping.items():
            setattr(C, key, val)

    def get_names(self) -> list[str]:
        return [t.label for t in THEMES.values()]

    def get_keys(self) -> list[str]:
        return list(THEMES.keys())


theme_manager = ThemeManager()
