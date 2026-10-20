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

    # Core style ("particle_sphere", "digital_globe", "neural_burst",
    #              "synaptic_bloom", "orbital_rings", "wireframe_lattice",
    #              "pulse_grid", "global_track", "aurora_veil",
    #              "starfield_vortex", "leaf_bloom", "silk_ribbon",
    #              "hex_swarm", "waveform_orb")
    core_style: str = "particle_sphere"


# ── Theme presets ─────────────────────────────────────────────────────────────

THEMES: dict[str, HoloTheme] = {
    "midnight_calm": HoloTheme(
        name="midnight_calm", label="Midnight Calm (Gold)",
        core_style="aurora_veil",
        primary="#d4af7a", primary_dim="#8a6f4d", primary_ghost="#241f16",
        accent="#e8c88a", accent2="#8ecfc4",
        green="#8ecfc4", green_dim="#5a9d92",
        red="#c9576a", muted="#8a7a6a",
        bg="#0a0c12", dark="#0d1018",
        panel="#10131c", panel2="#12151f",
        bar_bg="#161a24",
        glass_bg="#0a0c12",
        border="#242836", border_b="#3a4054", border_a="#2f3444",
        text="#e8dcc4", text_dim="#6f6a5e", text_med="#a89a7e",
        white="#f5efe0",
        glass_card="rgba(20,22,32,0.72)",
        glass_border="rgba(212,175,122,0.22)",
        glow_intensity=0.8,
        particle_density=0.55,
    ),
    "cyber_cyan": HoloTheme(
        name="cyber_cyan", label="Cyber Cyan",
        core_style="waveform_orb",
        primary="#00d4ff", primary_dim="#007a99", primary_ghost="#003044",
        accent="#ff6b00",
        bg="#00060a", dark="#000d14",
        glass_bg="#03080e",
    ),
    "cyber_amber": HoloTheme(
        name="cyber_amber", label="Cyber Amber",
        core_style="hex_swarm",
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
        core_style="silk_ribbon",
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
        core_style="leaf_bloom",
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
        core_style="starfield_vortex",
        primary="#aa66ff", primary_dim="#8844cc", primary_ghost="#221133",
        accent="#ff66cc",
        bg="#04000a", dark="#06000f",
        glass_bg="#08030e",
        border="#2a0d4d", border_b="#471a80", border_a="#3a1066",
        text="#cc88ff", text_dim="#773399", text_med="#9955cc",
        glass_card="rgba(20,5,40,0.75)",
        glass_border="rgba(170,102,255,0.25)",
    ),
    "matrix_globe": HoloTheme(
        name="matrix_globe", label="Matrix Globe",
        core_style="digital_globe",
        primary="#00ff88", primary_dim="#00aa55", primary_ghost="#003311",
        accent="#55ffaa", accent2="#88ffcc",
        green="#00ff88", green_dim="#00aa55",
        red="#ff3355", muted="#55ffaa",
        white="#d9ffe8",
        bg="#000502", dark="#000a04",
        panel="#010d08", panel2="#010f0a",
        bar_bg="#01150c",
        glass_bg="#020a06",
        border="#0d3d2a", border_b="#1a7047", border_a="#10553a",
        text="#7dffa8", text_dim="#2e8a55", text_med="#55cc7d",
        glass_card="rgba(5,30,18,0.75)",
        glass_border="rgba(0,255,136,0.25)",
        glow_intensity=1.0,
        particle_density=0.9,
    ),
    "neural_burst": HoloTheme(
        name="neural_burst", label="Neural Burst",
        core_style="neural_burst",
        primary="#e8f4ff", primary_dim="#9fb4c4", primary_ghost="#1a2230",
        accent="#7fdbff", accent2="#b8e6ff",
        green="#9fff9f", green_dim="#6bbf6b",
        red="#ff7a7a", muted="#8a97a5",
        white="#ffffff",
        bg="#000000", dark="#000000",
        panel="#05070b", panel2="#06080d",
        bar_bg="#0a0f16",
        glass_bg="#000000",
        border="#1c2736", border_b="#344a5e", border_a="#2a3a4c",
        text="#cfe4f5", text_dim="#5f7387", text_med="#8fa9c2",
        glass_card="rgba(12,18,28,0.75)",
        glass_border="rgba(232,244,255,0.18)",
        glow_intensity=1.1,
        particle_density=0.7,
    ),
    "synaptic_bloom": HoloTheme(
        name="synaptic_bloom", label="Synaptic Bloom",
        core_style="synaptic_bloom",
        primary="#3d8bff", primary_dim="#2a5fae", primary_ghost="#0d1c38",
        accent="#6fb3ff", accent2="#59d6ff",
        green="#4dffc4", green_dim="#33b08a",
        red="#ff5d8a", muted="#4f7aa8",
        white="#eaf3ff",
        bg="#02040f", dark="#03061a",
        panel="#040818", panel2="#050a1c",
        bar_bg="#0a1230",
        glass_bg="#030512",
        border="#16264f", border_b="#2a4688", border_a="#1f3a6b",
        text="#9fc0ff", text_dim="#4a6a9e", text_med="#74a0e8",
        glass_card="rgba(8,16,40,0.75)",
        glass_border="rgba(61,139,255,0.28)",
        glow_intensity=1.15,
        particle_density=0.85,
    ),
    "orbital_rings": HoloTheme(
        name="orbital_rings", label="Orbital Rings",
        core_style="orbital_rings",
        primary="#9fc6e8", primary_dim="#5a86a8", primary_ghost="#122436",
        accent="#e6f2ff", accent2="#7fd4ff",
        green="#7fd4ff", green_dim="#4d9dc9",
        red="#ff7a9a", muted="#7a96ad",
        white="#f0f8ff",
        bg="#04070d", dark="#050a13",
        panel="#07101d", panel2="#081322",
        bar_bg="#0d1c2e",
        glass_bg="#050910",
        border="#14324d", border_b="#24577f", border_a="#1c4466",
        text="#cfe4f5", text_dim="#46647f", text_med="#7fa3c4",
        glass_card="rgba(10,22,38,0.75)",
        glass_border="rgba(159,198,232,0.25)",
        glow_intensity=1.0,
        particle_density=0.7,
    ),
    "wireframe_lattice": HoloTheme(
        name="wireframe_lattice", label="Wireframe Lattice",
        core_style="wireframe_lattice",
        primary="#8b9bb0", primary_dim="#55606f", primary_ghost="#151a22",
        accent="#22d9ee", accent2="#58e6f7",
        green="#22d9ee", green_dim="#1a9db0",
        red="#ff6b7a", muted="#6b7d92",
        white="#eef4fa",
        bg="#04060a", dark="#05080d",
        panel="#070b12", panel2="#080d15",
        bar_bg="#0d141d",
        glass_bg="#05070c",
        border="#1b242f", border_b="#33424f", border_a="#29323d",
        text="#c6d4e2", text_dim="#4d5a68", text_med="#8494a6",
        glass_card="rgba(10,15,22,0.75)",
        glass_border="rgba(34,217,238,0.22)",
        glow_intensity=1.05,
        particle_density=0.6,
    ),
    "pulse_grid": HoloTheme(
        name="pulse_grid", label="Pulse Grid",
        core_style="pulse_grid",
        primary="#ff9a5a", primary_dim="#c96e2e", primary_ghost="#2e1a08",
        accent="#ffd54a", accent2="#ffb02e",
        green="#ffd54a", green_dim="#c9a02e",
        red="#ff5d6a", muted="#b0845a",
        white="#fff2e0",
        bg="#0a0603", dark="#0f0804",
        panel="#140c05", panel2="#171009",
        bar_bg="#20160a",
        glass_bg="#0b0704",
        border="#4d2f14", border_b="#804d1f", border_a="#663d1a",
        text="#ffe0bd", text_dim="#996a3a", text_med="#cc9455",
        glass_card="rgba(40,22,8,0.75)",
        glass_border="rgba(255,154,90,0.28)",
        glow_intensity=1.15,
        particle_density=0.9,
    ),
    "global_track": HoloTheme(
        name="global_track", label="Global Track",
        core_style="global_track",
        primary="#9db4c0", primary_dim="#5d727e", primary_ghost="#0e161c",
        accent="#35e07a", accent2="#8ff5b8",
        green="#35e07a", green_dim="#2aa05a",
        red="#ff6b7a", muted="#6b8898",
        white="#eaf6ef",
        bg="#03080a", dark="#041016",
        panel="#061014", panel2="#08161c",
        bar_bg="#0d1e24",
        glass_bg="#040b0e",
        border="#12303a", border_b="#1f5560", border_a="#1a4150",
        text="#cfe8dc", text_dim="#3f5f6a", text_med="#74a096",
        glass_card="rgba(8,20,26,0.75)",
        glass_border="rgba(53,224,122,0.25)",
        glow_intensity=1.05,
        particle_density=0.65,
    ),
    "mark_xxxix": HoloTheme(
        name="mark_xxxix", label="MARK XXXIX",
        core_style="mark_xxxix",
        primary="#00d4ff", primary_dim="#007a99", primary_ghost="#00222e",
        accent="#ff6b00", accent2="#ffcc00",
        green="#00ff88", green_dim="#00aa55",
        red="#ff3355", muted="#ff3366",
        white="#d8f8ff",
        bg="#00060a", dark="#000d14",
        panel="#010d14", panel2="#010f18",
        bar_bg="#011520",
        glass_bg="#03080e",
        border="#0d3347", border_b="#1a5c7a", border_a="#0f4060",
        text="#8ffcff", text_dim="#3a8a9a", text_med="#5ab8cc",
        glass_card="rgba(10,20,40,0.75)",
        glass_border="rgba(0,212,255,0.25)",
        glow_intensity=1.0,
        particle_density=0.75,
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
        setattr(C, "CORE_STYLE", theme.core_style)

    def get_names(self) -> list[str]:
        return [t.label for t in THEMES.values()]

    def get_keys(self) -> list[str]:
        return list(THEMES.keys())


theme_manager = ThemeManager()
