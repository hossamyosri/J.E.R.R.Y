from __future__ import annotations

import json
import math
import os
import platform
import random
import subprocess
import sys
import threading

from config.identity import get_assistant_name, get_user_name, get_display_name, get_subtitle
from core.log_setup import get_logger
import time
from pathlib import Path
# Provider UI removed — kept core provider system intact

logger = get_logger(__name__)

import psutil

if platform.system() == "Windows":
    _WIN_HIDE: dict = {"creationflags": subprocess.CREATE_NO_WINDOW}
else:
    _WIN_HIDE: dict = {}

from PyQt6.QtCore import (
    QEasingCurve, QEvent, QMimeData, QObject, QPointF, QPropertyAnimation,
    QRect, QRectF, QSize, Qt,
    QTimer, QUrl, pyqtSignal,
)
from PyQt6.QtGui import (
    QBrush, QColor, QConicalGradient, QDragEnterEvent, QDropEvent, QFont,
    QFontDatabase, QKeySequence, QLinearGradient, QPainter, QPainterPath,
    QPen, QPixmap, QPolygonF, QRadialGradient, QShortcut,
)
from PyQt6.QtWidgets import (
    QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFrame,
    QGraphicsOpacityEffect, QHBoxLayout, QLabel, QLineEdit, QListWidget,
    QMainWindow, QMessageBox, QProgressBar, QPushButton, QScrollArea,
    QSizePolicy, QSlider, QSpinBox, QSplitter, QStackedWidget, QTextEdit,
    QVBoxLayout, QWidget,
)

def _base_dir() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent

BASE_DIR   = _base_dir()
CONFIG_DIR = BASE_DIR / "config"
API_FILE   = CONFIG_DIR / "api_keys.json"


def _read_full_config() -> dict:
    """Merge config.yaml (canonical) + api_keys.json into one dict.

    config.yaml wins for shared non-secret settings (assistant_name,
    user_name, ui_color, theme, ...); api_keys.json only fills in fields that
    config.yaml does not define (e.g. secrets).  Returns {} on any error.
    """
    data: dict = {}
    try:
        _y = CONFIG_DIR / "config.yaml"
        if _y.exists():
            import yaml as _yaml
            data.update(_yaml.safe_load(_y.read_text(encoding="utf-8")) or {})
    except Exception:
        pass
    try:
        data.update(
            {k: v for k, v in json.loads(API_FILE.read_text(encoding="utf-8")).items()
             if k not in data}
        )
    except Exception:
        pass
    return data


def _mirror_runtime_config(cfg) -> None:
    """Mirror runtime voice/TTS fields into api_keys.json for the legacy
    readers (ui._read_full_config) that still read that file.

    AppConfig.save() persists the full set to config.yaml, but several UI
    read-outs pull from api_keys.json, so the fields the HUD settings panel
    edits are kept in sync when it is applied.  LLM provider selection and
    model live in config/providers.json (provider_config), so they are NOT
    mirrored here.
    """
    try:
        data = _read_full_config()
        data.update({
            "assistant_name":     cfg.assistant_name or get_assistant_name(),
            "user_name":          cfg.user_name or get_user_name(),
            "wake_word_enabled":  bool(cfg.wake_word_enabled),
            "wake_word":          cfg.wake_word or "hey_jarvis",
            "wake_sensitivity":   float(cfg.wake_sensitivity or 0.5),
            "barge_in_enabled":   bool(cfg.barge_in_enabled),
            "barge_in_debounce_ms": int(cfg.barge_in_debounce_ms or 300),
            "tts_engine":         cfg.tts_engine or "edgetts",
            "tts_voice":          cfg.tts_voice or "en-US-GuyNeural",
            "tts_speed":          float(cfg.tts_speed or 1.0),
        })
        API_FILE.write_text(json.dumps(data, indent=4), encoding="utf-8")
    except Exception as e:
        logger.warning("Could not mirror runtime config to api_keys.json: %s", e)


_DEFAULT_W, _DEFAULT_H = 980, 700
_MIN_W,     _MIN_H     = 820, 580
_LEFT_W  = 148
_RIGHT_W = 340

_OS = platform.system()  # "Windows" | "Darwin" | "Linux"


class C:
    # ── "Midnight Calm" — dark warm-neutral base, soft champagne-gold pulse ──
    BG        = "#0a0c12"
    PANEL     = "#10131c"
    PANEL2    = "#12151f"
    BORDER    = "#242836"
    BORDER_B  = "#3a4054"
    BORDER_A  = "#2f3444"
    PRI       = "#e8c88a"   # bright champagne gold — main glow / accent
    PRI_DIM   = "#b8945c"
    PRI_GHO   = "#3a2a14"
    ACC       = "#f0d6a8"   # warm highlight (near-white gold)
    ACC2      = "#8ecfc4"   # muted teal — secondary calm accent
    GREEN     = "#8ecfc4"
    GREEN_D   = "#5a9d92"
    RED       = "#c9576a"   # softened alert red (less alarming, still clear)
    MUTED_C   = "#8a7a6a"
    TEXT      = "#e8dcc4"
    TEXT_DIM  = "#6f6a5e"
    TEXT_MED  = "#a89a7e"
    WHITE     = "#f5efe0"
    DARK      = "#0d1018"
    BAR_BG    = "#161a24"

    CORE_STYLE = "particle_sphere"


# Ana renge (accent) bağlı anahtarlar — durum renkleri (ACC, GREEN, RED…) sabit kalır
_HUE_LINKED = (
    "BG", "PANEL", "PANEL2", "BORDER", "BORDER_B", "BORDER_A",
    "PRI", "PRI_DIM", "PRI_GHO", "TEXT", "TEXT_DIM", "TEXT_MED",
    "WHITE", "DARK", "BAR_BG",
)
_PALETTE_DEFAULTS: dict[str, str] = {k: getattr(C, k) for k in _HUE_LINKED}

DEFAULT_UI_COLOR = _PALETTE_DEFAULTS["PRI"]

# Cached pick of the first guaranteed-available monospace family, so the HUD's
# text/digit glyphs never rely on an unset or unsupported font.
_MONO_FAMILY: str | None = None
_MONO_CANDIDATES = ("Consolas", "Courier New", "DejaVu Sans Mono", "Menlo", "Courier")


def mono_font() -> str:
    global _MONO_FAMILY
    if _MONO_FAMILY is None:
        try:
            fams = set(QFontDatabase.families())
        except Exception:
            fams = set()
        _MONO_FAMILY = next((f for f in _MONO_CANDIDATES if f in fams), "Courier New")
    return _MONO_FAMILY


def apply_ui_accent(accent_hex: str) -> bool:
    """
    Seçilen accent rengine göre tüm turkuaz-ailesi paleti yeniden türetir
    (hue kaydırma — parlaklık/doygunluk oranları korunur, tasarım bozulmaz).
    Boyanan öğeler (HUD, dalga formu, metrikler) bir sonraki karede yeni
    rengi alır; stylesheet tabanlı paneller yeniden kurulduklarında alır.
    """
    import colorsys

    accent_hex = (accent_hex or "").strip().lower()
    if not (accent_hex.startswith("#") and len(accent_hex) == 7):
        return False
    try:
        int(accent_hex[1:], 16)
    except ValueError:
        return False

    def _hsv(h: str) -> tuple[float, float, float]:
        r = int(h[1:3], 16) / 255
        g = int(h[3:5], 16) / 255
        b = int(h[5:7], 16) / 255
        return colorsys.rgb_to_hsv(r, g, b)

    base_h            = _hsv(_PALETTE_DEFAULTS["PRI"])[0]
    acc_h, acc_s, _av = _hsv(accent_hex)
    dh   = acc_h - base_h
    grey = acc_s < 0.08   # griye yakın accent → tüm tema desaturize edilir

    for key, hex0 in _PALETTE_DEFAULTS.items():
        h, s, v = _hsv(hex0)
        if grey:
            s *= 0.15
        r, g, b = colorsys.hsv_to_rgb((h + dh) % 1.0, s, v)
        setattr(C, key, "#{:02x}{:02x}{:02x}".format(
            int(r * 255 + 0.5), int(g * 255 + 0.5), int(b * 255 + 0.5)))
    logger.info("Manual accent color applied: %s", accent_hex)
    return True


def current_palette() -> dict[str, str]:
    """C sınıfındaki accent'e bağlı renklerin anlık kopyası."""
    return {k: getattr(C, k) for k in _HUE_LINKED}


def retheme_all_widgets(old: dict[str, str], new: dict[str, str]) -> None:
    """
    CANLI tam tema değişimi. Uygulamadaki HER widget'ın stylesheet'inde eski
    palet renklerini yenileriyle değiştirir ve yeniden çizdirir. Böylece renk
    değişimi yalnızca boyanan öğelerde değil, panel/buton/kenarlık dahil tüm
    arayüzde ANINDA uygulanır — yeniden başlatma gerekmez.
    """
    mapping = {old[k].lower(): new[k].lower()
               for k in old if old[k].lower() != new.get(k, old[k]).lower()}
    if not mapping:
        return
    app = QApplication.instance()
    if app is None:
        return
    for w in app.allWidgets():
        try:
            ss = w.styleSheet()
            if ss:
                s2 = ss
                for o, n in mapping.items():
                    if o in s2:
                        s2 = s2.replace(o, n)
                if s2 != ss:
                    w.setStyleSheet(s2)
            w.update()
        except Exception:
            pass


def qcol(h: str, a: int = 255) -> QColor:
    c = QColor(h); c.setAlpha(a); return c


def smoothstep(t: float) -> float:
    """Smooth Hermite interpolation — t in [0,1], result in [0,1]."""
    if t <= 0.0: return 0.0
    if t >= 1.0: return 1.0
    return t * t * (3 - 2 * t)


def qmix(h1: str, h2: str, t: float, a: int = 255) -> QColor:
    """Linear-blend two hex colors (t=0 → h1, t=1 → h2). Used for the
    warm gold→highlight shimmer on the HUD core while speaking."""
    t = max(0.0, min(1.0, t))
    c1, c2 = QColor(h1), QColor(h2)
    r = int(c1.red()   + (c2.red()   - c1.red())   * t)
    g = int(c1.green() + (c2.green() - c1.green()) * t)
    b = int(c1.blue()  + (c2.blue()  - c1.blue())  * t)
    return QColor(r, g, b, a)


# ── Windows GPU via pynvml only (no ctypes, no console window) ──────────────


class _SysMetrics:
    def __init__(self):
        self.cpu  = 0.0
        self.mem  = 0.0
        self.net  = 0.0   
        self.gpu  = -1.0  
        self.tmp  = -1.0  
        self._lock = threading.Lock()
        self._last_net = psutil.net_io_counters()
        self._last_net_t = time.time()
        self._running = True
        t = threading.Thread(target=self._loop, daemon=True)
        t.start()

    def _loop(self):
        while self._running:
            try:
                self._update()
            except Exception:
                pass
            time.sleep(1.5)

    def _update(self):
        cpu = psutil.cpu_percent(interval=None)
        mem = psutil.virtual_memory().percent

        nc  = psutil.net_io_counters()
        now = time.time()
        dt  = now - self._last_net_t
        if dt > 0:
            sent = (nc.bytes_sent - self._last_net.bytes_sent) / dt
            recv = (nc.bytes_recv - self._last_net.bytes_recv) / dt
            net  = (sent + recv) / (1024 * 1024)
        else:
            net = 0.0
        self._last_net   = nc
        self._last_net_t = now

        gpu = self._get_gpu()

        tmp = self._get_temp()

        with self._lock:
            self.cpu = cpu
            self.mem = mem
            self.net = net
            self.gpu = gpu
            self.tmp = tmp

    def _get_gpu(self) -> float:
        try:
            import pynvml
            pynvml.nvmlInit()
            h = pynvml.nvmlDeviceGetHandleByIndex(0)
            return float(pynvml.nvmlDeviceGetUtilizationRates(h).gpu)
        except Exception:
            pass
        return -1.0

    def _get_temp(self) -> float:
        # psutil — works on Linux; occasionally Windows with driver support
        try:
            temps = psutil.sensors_temperatures()
            for name in ["coretemp", "k10temp", "cpu_thermal", "acpitz",
                         "cpu-thermal", "zenpower", "it8688"]:
                if name in temps and temps[name]:
                    return temps[name][0].current
            for entries in temps.values():
                if entries:
                    return entries[0].current
        except Exception:
            pass

        # Windows: wmi module (pure Python COM, zero subprocess)
        if _OS == "Windows":
            try:
                import wmi  # type: ignore
                w = wmi.WMI(namespace="root/wmi")
                tz = w.MSAcpi_ThermalZoneTemperature()
                if tz:
                    return (tz[0].CurrentTemperature / 10.0) - 273.15
            except Exception:
                pass

        return -1.0   # N/A — zero subprocess on all platforms

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "cpu": self.cpu,
                "mem": self.mem,
                "net": self.net,
                "gpu": self.gpu,
                "tmp": self.tmp,
            }


_metrics = _SysMetrics()

class HudCanvas(QWidget):
    def __init__(self, face_path: str, assistant_name: str = "", parent=None):
        if not assistant_name:
            assistant_name = get_assistant_name()
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_OpaquePaintEvent)
        self.setMinimumSize(300, 300)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

        self.muted    = False
        self.speaking = False
        self.state    = "INITIALISING"
        self._assistant_name = assistant_name

        # Gesture / action confirmation flash (transient text near the core)
        self._flash_text  = ""
        self._flash_color = None
        self._flash_dur   = 1.6
        self._flash_until = 0.0

        self._tick      = 0
        self._core_glow = 0.5
        self._tgt_glow  = 0.5
        self._breath    = 0.0
        self._warm_mix  = 0.5
        self._cloud_t   = 0.0
        self._last_t    = time.time()
        self._frame     = 0
        self._style_log_t = 0.0   # throttle for _draw_core style debug log

        # Live voice amplitude — pushed from a worker thread via
        # MainWindow._amp_sig (queued) → set_amplitude(); smoothed here and
        # decayed in _step() toward 0 so idle visuals keep baseline breathing.
        self._amp_raw    = 0.0   # latest raw RMS pushed from the audio thread
        self._amp_smooth = 0.0   # exponentially smoothed value (render side)
        self._amp_last_t = 0.0   # monotonic-ish wall time of last push

        self._ambient_part: list[list[float]] = []

        # Particle cloud (gaussian radial density) + framing rotation — web-dashboard style
        self._sphere_particles: list[dict] = []
        self._init_sphere_particles()
        self._dash_rot = 0.0
        self._ring_rot = 0.0
        self._sphere_blips: list[dict] = []
        self._init_sphere_blips()

        # Orbital rings — independent per-ring rotation (style: orbital_rings)
        self._orbit_ring_rot = [0.0, 0.0, 0.0, 0.0]
        self._orbit_speeds = (0.35, 0.80, 1.30, 1.90)

        # Wireframe lattice — slow spin around the vertical axis (style: wireframe_lattice)
        self._lattice_rot = 0.0
        self._lat_squash = (0.20, 0.55, 0.85, 1.0, 1.0, 0.85, 0.55, 0.20)
        self._lon_angles = [math.pi * i / 10.0 for i in range(10)]

        # Pulse grid — cached points + expanding waves (style: pulse_grid)
        self._grid_points: list[tuple[float, float]] = []
        self._init_grid_points()
        self._grid_waves: list[dict] = []
        self._grid_clock = 0.0
        self._grid_wave_timer = 0.0
        self._grid_prev_speaking = False

        # Global track — dot-matrix world map + simulated flight paths (style:
        # global_track). Simulated by default; set_live_flight_data() can feed
        # real positions later (no network calls from here).
        self._map_points: list[tuple[float, float]] = []
        self._init_map_points()
        self._flight_rng = random.Random(11)
        self._flights: list[dict] = []
        self._init_flights()
        self._flight_ping_timer = 0.0

        # 7 concentric rings (web-dashboard style)
        self._rings: list[dict] = []
        self._init_rings()

        # Radar scanner
        self._scan_angle = 0.0
        self._scan_markers: list[dict] = []
        self._init_scan_markers()

        # Digital globe — cached 0/1 char grid + framing blips (init once, static)
        self._globe_chars: list[list] = []
        self._init_globe_chars()
        self._outer_blips: list[dict] = []
        self._init_outer_blips()

        # Neural burst — radial constellation nodes + sparse edges (init once)
        self._burst_nodes: list[list] = []
        self._burst_edges: list[tuple[int, int]] = []
        self._init_burst_nodes()
        self._init_burst_edges()

        # Synaptic bloom — dendrite branches with per-branch accent hues (init once)
        self._bloom_branches: list[dict] = []
        self._init_bloom_branches()

        # Aurora veil — three sine-modulated ribbon curtains (style: aurora_veil)
        self._aurora_phase = 0.0

        # Starfield vortex — 120 spiral-in particles with fading trails (style:
        # starfield_vortex). Spiral speed scales as the particle nears the core.
        self._vortex_particles: list[dict] = []
        self._init_vortex_particles()

        # Leaf bloom — radial petal flower; slow group rotation (style: leaf_bloom)
        self._bloom_rot = 0.0

        # Silk ribbon — Lissajous figure-eight rolling point buffer (style:
        # silk_ribbon). The last ~56 points draw the fading ribbon tail.
        self._silk_t = 0.0
        self._silk_points: list[tuple[float, float]] = []

        # Hex swarm — per-hex drift / self-rotation / staggered pulse (style:
        # hex_swarm). Pulse state decays after firing.
        self._hex_swarm: list[dict] = []
        self._init_hex_swarm()

        # Waveform orb — travelling-wave latitude rings (style: waveform_orb)
        self._wave_phase = 0.0

        # Multi-pulse system (stacked expanding rings)
        self._pulses: list[dict] = []
        self._pulse_timer = 0.0

        # Face image loaded as circular pixmap
        self._face_px: QPixmap | None = None
        self._face_has = False
        self._load_face(face_path)

        self._tmr = QTimer(self)
        self._tmr.timeout.connect(self._step)
        self._tmr.start(16)

    def _init_sphere_particles(self):
        """190 particles with gaussian-biased radial density (dense core, sparse
        halo) — 2D polar cloud matching the web-dashboard particle sphere."""
        self._sphere_particles = []
        for _ in range(190):
            self._sphere_particles.append({
                "r": min(1.0, abs(self._gauss(0.0, 0.42))),
                "theta": random.uniform(0, 2 * math.pi),
                "phase": random.uniform(0, 2 * math.pi),
                "speed": random.uniform(0.15, 0.50),
            })

    @staticmethod
    def _gauss(mean: float, sd: float) -> float:
        """Box–Muller normal sample (no numpy dependency)."""
        u = 1.0 - random.random()
        v = random.random()
        return mean + sd * math.sqrt(-2.0 * math.log(u)) * math.cos(2.0 * math.pi * v)

    def _init_vortex_particles(self):
        """120 spiral-in particles — each drifts toward the core while its
        angular speed rises (spiral squeeze), then respawns at the rim."""
        self._vortex_particles = []
        for _ in range(120):
            self._vortex_particles.append({
                "r": random.uniform(0.08, 1.0),
                "theta": random.uniform(0, 2 * math.pi),
                "spin": random.uniform(0.6, 1.9),
                "in_r": random.uniform(0.05, 0.16),
                "trail": [],
            })

    def _init_hex_swarm(self):
        """22 hollow hexagons — each drifts radially in/out, self-rotates, and
        fires an occasional bright 'pulse' on its own staggered clock."""
        self._hex_swarm = []
        for _ in range(22):
            self._hex_swarm.append({
                "r": random.uniform(0.15, 0.34),
                "theta": random.uniform(0, 2 * math.pi),
                "spin": random.uniform(-0.7, 0.7),
                "phase": random.uniform(0, 2 * math.pi),
                "size": random.uniform(0.045, 0.085),
                "drift": random.uniform(-0.5, 0.5),
                "dir": 1 if random.random() < 0.5 else -1,
                "pulse_t": random.uniform(0, 6.0),
                "pulse": 0.0,
            })

    def _init_sphere_blips(self):
        """14 radial tick blips on the outer framing ring (web-dashboard style)."""
        self._sphere_blips = []
        for _ in range(14):
            self._sphere_blips.append({
                "angle": random.uniform(0, 360),
                "rf": 0.95 + random.random() * 0.32,
                "length": 6.0 + random.random() * 8.0,
            })

    def _init_grid_points(self):
        """Square grid of points inside a unit circle (coords are fractions of
        fw so the lattice scales without regenerating on resize)."""
        self._grid_points = []
        spacing = 0.035
        n = int(0.32 / spacing) + 1
        for ix in range(-n, n + 1):
            x = ix * spacing
            for iy in range(-n, n + 1):
                y = iy * spacing
                if x * x + y * y <= 0.32 * 0.32:
                    self._grid_points.append((x, y))

    def _init_map_points(self):
        """Dot-matrix continents — ~240 pre-defined normalized (x, y) offsets
        inside the unit circle, cached once (coords are fractions of fw*0.42).
        Layout is a rough equirectangular earth approximation (y-up = north)."""
        self._map_points = []
        rng = random.Random(7)  # deterministic layout
        continents = [
            # (cx, cy, rx, ry, n) — rough continental blobs
            (-0.42, -0.30, 0.16, 0.13, 40),   # North America
            (-0.30,  0.22, 0.10, 0.16, 34),   # South America
            ( 0.02, -0.36, 0.12, 0.08, 30),   # Europe
            ( 0.10,  0.12, 0.13, 0.16, 46),   # Africa
            ( 0.34, -0.22, 0.20, 0.15, 52),   # Asia
            ( 0.46,  0.30, 0.11, 0.09, 28),   # Australia
        ]
        for ccx, ccy, rrx, rry, n in continents:
            for _ in range(n):
                ang = rng.uniform(0, 2 * math.pi)
                rad = min(1.0, abs(rng.gauss(0.0, 0.45)))
                x = ccx + math.cos(ang) * rad * rrx
                y = ccy + math.sin(ang) * rad * rry
                if x * x + y * y < 0.82 * 0.82:
                    self._map_points.append((x, y))
        # scattered island specks
        for _ in range(14):
            ang = rng.uniform(0, 2 * math.pi)
            r = rng.uniform(0.35, 0.78)
            x, y = math.cos(ang) * r, math.sin(ang) * r
            if x * x + y * y < 0.82 * 0.82:
                self._map_points.append((x, y))

    def _init_flights(self):
        """10–16 simulated flights, each following a curved great-circle-ish
        path (quadratic bezier with a random perpendicular control point)
        between two random map points at a varied speed."""
        for _ in range(self._flight_rng.randint(10, 16)):
            self._spawn_flight()

    def _spawn_flight(self):
        """Create one simulated flight and append it to self._flights."""
        src = self._flight_rng.choice(self._map_points)
        dst = self._flight_rng.choice(self._map_points)
        while dst == src:
            dst = self._flight_rng.choice(self._map_points)
        mx, my = (src[0] + dst[0]) / 2, (src[1] + dst[1]) / 2
        dx, dy = dst[0] - src[0], dst[1] - src[1]
        ln = math.hypot(dx, dy) or 1.0
        curl = self._flight_rng.uniform(0.06, 0.20) * self._flight_rng.choice((-1, 1))
        ctrl = (mx - dy / ln * curl, my + dx / ln * curl)
        self._flights.append({
            "src": src, "dst": dst, "ctrl": ctrl,
            "t": self._flight_rng.uniform(0.0, 1.0),
            "speed": self._flight_rng.uniform(0.02, 0.06),
            "trail": [], "heading": 0.0,
            "x": src[0], "y": src[1], "live": False,
        })

    @staticmethod
    def _ll_to_xy(lat: float, lon: float) -> tuple[float, float]:
        """Approximate lat/lon → normalized map offset (equirectangular-ish).
        Y is flipped so north (positive lat) appears up."""
        x = (max(-180.0, min(180.0, lon)) / 180.0) * 0.78
        y = -(max(-90.0, min(90.0, lat)) / 90.0) * 0.78
        return x, y

    def set_live_flight_data(self, flights: list[dict]):
        """Optional live-data hook for the global_track style (e.g. an OpenSky
        REST API feed later). Each item may carry lat/lon (degrees), heading
        (deg), speed (optional) and callsign. No network calls are made here —
        the caller feeds the data. Passing an empty list restores simulation."""
        self._flights = []
        if flights:
            for f in flights:
                x, y = self._ll_to_xy(float(f.get("lat", 0.0)), float(f.get("lon", 0.0)))
                self._flights.append({
                    "src": None, "dst": None, "ctrl": None, "t": 1.0,
                    "speed": float(f.get("speed", 0.05)),
                    "heading": math.radians(float(f.get("heading", 0.0))),
                    "trail": [], "x": x, "y": y, "live": True,
                    "callsign": f.get("callsign", ""),
                })
        else:
            self._init_flights()

    @staticmethod
    def _flight_pos(fl: dict) -> tuple[float, float]:
        """Quadratic-bezier position for a simulated flight at progress fl['t']."""
        s, c, d, t = fl["src"], fl["ctrl"], fl["dst"], fl["t"]
        u = 1.0 - t
        return (u * u * s[0] + 2 * u * t * c[0] + t * t * d[0],
                u * u * s[1] + 2 * u * t * c[1] + t * t * d[1])

    @staticmethod
    def _flight_heading(fl: dict) -> float:
        """Bezier-derivative heading angle (radians) for a simulated flight."""
        s, c, d, t = fl["src"], fl["ctrl"], fl["dst"], fl["t"]
        u = 1.0 - t
        vx = 2 * u * (c[0] - s[0]) + 2 * t * (d[0] - c[0])
        vy = 2 * u * (c[1] - s[1]) + 2 * t * (d[1] - c[1])
        return math.atan2(vy, vx)

    def _advance_flights(self, dt: float):
        """Step every flight: simulated ones follow their bezier path and
        respawn on a new route on arrival; live ones drift by heading/speed."""
        s_mul = 1.6 if self.speaking else 1.0
        i = 0
        while i < len(self._flights):
            fl = self._flights[i]
            if fl.get("live"):
                h = fl["heading"]
                fl["x"] += math.cos(h) * fl["speed"] * dt * 4.0
                fl["y"] += math.sin(h) * fl["speed"] * dt * 4.0
                if fl["x"] ** 2 + fl["y"] ** 2 > 0.75 ** 2:
                    fl["x"] *= 0.99
                    fl["y"] *= 0.99
                i += 1
                continue
            fl["t"] += fl["speed"] * s_mul * dt
            if fl["t"] >= 1.0:
                self._flights.pop(i)
                self._spawn_flight()
                continue
            fl["x"], fl["y"] = self._flight_pos(fl)
            fl["heading"] = self._flight_heading(fl)
            fl["trail"].append((fl["x"], fl["y"]))
            if len(fl["trail"]) > 8:
                fl["trail"].pop(0)
            i += 1

    def _init_rings(self):
        """7 concentric rings matching web-dashboard layout."""
        radii = [0.45, 0.55, 0.63, 0.72, 0.78, 0.85, 0.92]
        widths = [1.0, 0.6, 0.6, 1.2, 0.5, 1.0, 0.4]
        dashes = [None, [3, 8], [1, 5], None, [2, 12], None, [1, 6]]
        speeds = [-0.002, 0.003, -0.004, 0.0015, -0.001, 0.0025, -0.003]
        for i in range(7):
            num_ticks = 36 + i * 8
            ticks = []
            for ti in range(num_ticks):
                ticks.append({
                    "angle": (ti / num_ticks) * 2 * math.pi,
                    "size": random.uniform(0.3, 0.8),
                    "alpha_base": random.uniform(0.08, 0.25),
                })
            self._rings.append({
                "radius": radii[i], "width": widths[i],
                "dash": dashes[i], "speed": speeds[i],
                "angle": random.uniform(0, 2 * math.pi),
                "has_dot": i == 0 or i == 3,
                "ticks": ticks,
            })

    def _init_scan_markers(self):
        for _ in range(160):
            self._scan_markers.append({
                "angle": random.uniform(0, 2 * math.pi),
                "alpha": random.uniform(0.05, 0.13),
                "size": random.uniform(0.3, 0.9),
            })

    def _init_globe_chars(self):
        """Cache a fixed 0/1 digit grid inside a unit circle (coords are fractions
        of the globe radius so the pattern scales with fw without regenerating)."""
        self._globe_chars = []
        target = 200
        while len(self._globe_chars) < target:
            x = random.uniform(-1.0, 1.0)
            y = random.uniform(-1.0, 1.0)
            if x * x + y * y > 1.0:
                continue
            if random.random() < 0.18:
                b = random.uniform(0.6, 1.0)    # scattered bright subset
            else:
                b = random.uniform(0.05, 0.22)  # most digits stay dim
            self._globe_chars.append([x, y, random.choice("01"), b])

    def _init_outer_blips(self):
        """Framing blips for the style-agnostic outer ring."""
        self._outer_blips = []
        for _ in range(42):
            self._outer_blips.append({
                "angle": random.uniform(0, 2 * math.pi),
                "size": random.uniform(0.6, 1.6),
                "alpha": random.uniform(0.15, 0.45),
            })

    def _init_burst_nodes(self):
        """~40 radial burst points: [angle, dist_factor(0.15-1.0), phase]."""
        self._burst_nodes = []
        for _ in range(40):
            self._burst_nodes.append([
                random.uniform(0, 2 * math.pi),
                random.uniform(0.15, 1.0),
                random.uniform(0, 2 * math.pi),
            ])

    def _init_burst_edges(self):
        """Sparse constellation edges — each node links its 1-2 nearest neighbors
        by angle, plus a few random long-range threads (not a full mesh)."""
        self._burst_edges = []
        n = len(self._burst_nodes)
        order = sorted(range(n), key=lambda i: self._burst_nodes[i][0])
        for k in range(n):
            i = order[k]
            links = 1 if random.random() < 0.6 else 2
            for step in range(1, links + 1):
                j = order[(k + step) % n]
                self._burst_edges.append((min(i, j), max(i, j)))
        for _ in range(16):
            a = random.randrange(n)
            b = random.randrange(n)
            if a != b:
                self._burst_edges.append((min(a, b), max(a, b)))
        self._burst_edges = sorted(set(self._burst_edges))

    def _init_bloom_branches(self):
        """~10 dendrite branches: jointed curved paths outward from center, each
        tinted from 2-3 accent hues (C.ACC, C.ACC2, C.GREEN, C.RED) mixed toward
        C.PRI, so trails stay multi-colored like the reference."""
        hue_pool = [C.ACC, C.ACC2, C.GREEN, C.RED]
        hues = random.sample(hue_pool, random.randint(2, 3))
        branch_colors = [qmix(C.PRI, h, 0.62).name() for h in hues]
        self._bloom_branches = []
        for _ in range(10):
            npts = random.randint(4, 7)
            tip_r = random.uniform(0.35, 0.55)
            ang = random.uniform(0, 2 * math.pi)
            pts = []
            for i in range(npts):
                ang += random.uniform(-0.4, 0.4)
                r = tip_r * ((i + 1) / npts)
                pts.append([r, ang])
            self._bloom_branches.append({"color": random.choice(branch_colors), "points": pts})

    def _load_face(self, path: str):
        try:
            from PIL import Image, ImageDraw
            import io
            img = Image.open(path).convert("RGBA")
            sz  = min(img.size)
            img = img.resize((int(sz*0.85), int(sz*0.85)), Image.LANCZOS)
            mk  = Image.new("L", img.size, 0)
            ImageDraw.Draw(mk).ellipse((0, 0, img.width, img.height), fill=255)
            img.putalpha(mk)
            buf = io.BytesIO()
            img.save(buf, format="PNG")
            px = QPixmap(); px.loadFromData(buf.getvalue())
            self._face_px = px
            self._face_has = True
        except Exception:
            self._face_px = None
            self._face_has = False

    def _step(self):
        self._tick += 1
        self._frame += 1
        dt = time.time() - self._last_t
        self._last_t = time.time()
        if dt > 0.05:
            dt = 0.016

        # ── Breathing animation ───────────────────────────────────────────────
        breath_rate = 1.6 if self.speaking else 0.7
        self._breath = (self._breath + dt * breath_rate) % (2 * math.pi)
        raw = math.sin(self._breath) * 0.5 + 0.5
        breath_val = smoothstep(raw)

        # ── Live voice amplitude — decays toward 0 when idle / between pushes ─
        # While SPEAKING or LISTENING the value is kept alive by incoming RMS
        # pushes; in any other state it settles back to 0 quickly (faster in
        # SLEEP) so the baseline breathing animation is untouched.
        amp_drive = self.speaking or self.state == "LISTENING"
        if amp_drive:
            if time.time() - self._amp_last_t > 0.15:
                self._amp_smooth = max(0.0, self._amp_smooth - dt * 1.5)
        else:
            self._amp_smooth = max(0.0, self._amp_smooth - dt * 3.0)

        # ── Core glow targeting (boosted for vibrant appearance) ──────────────
        if self.muted:
            self._tgt_glow = 0.20 + breath_val * 0.10
        elif self.speaking:
            self._tgt_glow = 0.85 + breath_val * 0.15 + self._amp_smooth * 0.15
        elif self.state == "LISTENING":
            self._tgt_glow = 0.55 + breath_val * 0.20 + self._amp_smooth * 0.12
        elif self.state in ("THINKING", "PROCESSING"):
            self._tgt_glow = 0.40 + breath_val * 0.15
        else:
            self._tgt_glow = 0.30 + breath_val * 0.15

        smooth = dt * 2.2
        self._core_glow += (self._tgt_glow - self._core_glow) * min(smooth, 0.6)

        # ── Warm mix + cloud drift clock (shared by all core styles) ─────────
        self._warm_mix = max(0.0, min(1.0, 0.35 + breath_val * 0.35 + (0.15 if self.speaking else 0.0)))
        self._cloud_t += dt * (1.4 if self.speaking else 0.6)

        # ── Dashed-ring / arc framing rotation (web-dashboard style) ─────────
        self._dash_rot = (self._dash_rot + dt * 6.0) % 360.0
        self._ring_rot = (self._ring_rot + dt * (55.0 if self.speaking else 14.0)) % 360.0

        # ── 7 ring rotations ──────────────────────────────────────────────────
        speed_mul = 1.5 if self.speaking else 1.0
        for r in self._rings:
            r["angle"] = (r["angle"] + dt * r["speed"] * speed_mul) % (2 * math.pi)

        # ── Radar scanner ─────────────────────────────────────────────────────
        scan_spd = 0.012 if self.speaking else 0.008
        self._scan_angle = (self._scan_angle + dt * scan_spd) % (2 * math.pi)

        # ── Per-style animation state (six newer core styles) ────────────────
        st = 1.5 if self.speaking else 1.0
        self._aurora_phase = (self._aurora_phase + dt * (1.05 * st)) % (2 * math.pi)
        self._bloom_rot = (self._bloom_rot + dt * (7.0 * st)) % 360.0
        self._wave_phase = (self._wave_phase + dt * (2.4 * st)) % (2 * math.pi)

        # Starfield vortex — spiral inward; angular speed rises near the core
        for vp in self._vortex_particles:
            vp["theta"] = (vp["theta"] + dt * vp["spin"] * (1.0 + 1.4 / max(0.08, vp["r"]))) % (2 * math.pi)
            vp["r"] = max(0.05, vp["r"] - dt * vp["in_r"])
            vp["trail"].append((vp["r"], vp["theta"]))
            if len(vp["trail"]) > 6:
                vp["trail"].pop(0)
            if vp["r"] <= 0.05:
                vp["r"] = 1.0
                vp["theta"] = random.uniform(0, 2 * math.pi)
                vp["trail"] = []

        # Hex swarm — radial drift, self-rotation, staggered pulses
        for hx in self._hex_swarm:
            hx["phase"] = (hx["phase"] + dt * hx["spin"]) % (2 * math.pi)
            hx["drift"] += dt * hx["dir"] * (0.10 if self.speaking else 0.05)
            if hx["drift"] > 1.0 or hx["drift"] < -1.0:
                hx["dir"] *= -1.0
            hx["pulse_t"] += dt
            if hx["pulse_t"] >= 5.0 + hx["spin"] * 2.0:
                hx["pulse_t"] = 0.0
                hx["pulse"] = 1.0
            hx["pulse"] = max(0.0, hx["pulse"] - dt * 1.4)

        # ── Multi-pulse system ────────────────────────────────────────────────
        fw = min(self.width(), self.height())
        R = fw * 0.35
        self._pulse_timer += dt
        pulse_interval = 3.2 if self.speaking else 4.8
        if self._pulse_timer >= pulse_interval:
            self._pulse_timer = 0.0
            self._pulses.append({"radius": 0.0, "alpha": 0.4})
        for pw in list(self._pulses):
            pw["radius"] += dt * 2.2 * 60
            pw["alpha"] *= 0.985
            if pw["alpha"] < 0.005 or pw["radius"] > R * 1.8:
                self._pulses.remove(pw)

        # ── Orbital rings — independent rotations (desynced over time) ────────
        o_mul = 1.5 if self.speaking else 1.0
        for i in range(len(self._orbit_ring_rot)):
            self._orbit_ring_rot[i] = (self._orbit_ring_rot[i] + dt * self._orbit_speeds[i] * o_mul) % (2 * math.pi)

        # ── Wireframe lattice spin ────────────────────────────────────────────
        self._lattice_rot = (self._lattice_rot + dt * (0.9 if self.speaking else 0.45)) % (2 * math.pi)

        # ── Pulse-grid waves ──────────────────────────────────────────────────
        self._grid_clock += dt
        if self.speaking and not self._grid_prev_speaking:
            # False→True edge — emit a wave immediately
            self._grid_waves.append({"start": self._grid_clock, "bright": True})
            self._grid_wave_timer = 0.0
        self._grid_prev_speaking = self.speaking
        self._grid_wave_timer += dt
        interval = 0.55 if self.speaking else 2.5
        if self._grid_wave_timer >= interval:
            self._grid_wave_timer = 0.0
            self._grid_waves.append({"start": self._grid_clock, "bright": self.speaking})
        for wv in list(self._grid_waves):
            if self._grid_clock - wv["start"] > 1.2:
                self._grid_waves.remove(wv)

        # ── Global-track flights + staggered ping rings ───────────────────────
        self._advance_flights(dt)
        self._flight_ping_timer += dt
        if self._flights and self._flight_ping_timer >= (1.6 if self.speaking else 3.0):
            self._flight_ping_timer = 0.0
            fl = random.choice(self._flights)
            self._pulses.append({
                "radius": 0.0, "alpha": 0.5,
                "px": self.width() / 2 + fl["x"] * fw * 0.42,
                "py": self.height() / 2 + fl["y"] * fw * 0.42,
            })

        # ── Ambient particles ─────────────────────────────────────────────────
        W, H = self.width(), self.height()
        if random.random() < (0.012 if self.speaking else 0.008):
            side = random.choice(["left", "right", "top", "bottom"])
            if side == "left":
                x, y = 0, random.uniform(0, H)
                vx, vy = random.uniform(0.05, 0.15), random.uniform(-0.08, 0.08)
            elif side == "right":
                x, y = W, random.uniform(0, H)
                vx, vy = random.uniform(-0.15, -0.05), random.uniform(-0.08, 0.08)
            elif side == "top":
                x, y = random.uniform(0, W), 0
                vx, vy = random.uniform(-0.08, 0.08), random.uniform(0.05, 0.15)
            else:
                x, y = random.uniform(0, W), H
                vx, vy = random.uniform(-0.08, 0.08), random.uniform(-0.15, -0.05)
            self._ambient_part.append(
                [x, y, vx, vy, random.uniform(0.10, 0.25), random.uniform(0.8, 2.0)]
            )

        self._ambient_part = [
            [p[0]+p[2], p[1]+p[3], p[2], p[3], p[4]-0.0005, p[5]]
            for p in self._ambient_part
            if p[4] > 0 and 0 <= p[0] <= W and 0 <= p[1] <= H
        ]

        self.update()

    def flash(self, text: str, color: str | None = None, duration: float = 1.6) -> None:
        """Show a brief confirmation flash on the HUD (gesture feedback).

        Must be called on the Qt main thread; the gesture thread reaches this
        via MainWindow._gesture_flash_sig (queued)."""
        self._flash_text  = str(text or "")
        self._flash_color = color
        self._flash_dur   = max(0.3, float(duration))
        self._flash_until = time.monotonic() + self._flash_dur
        self.update()

    def set_amplitude(self, amp: float) -> None:
        """Thread-safe: called on the Qt main thread (queued via
        MainWindow._amp_sig) with a normalized 0..1 voice amplitude computed by
        a worker thread. Exponential smoothing (80/20) tracks speech energy
        without jitter; _step() decays the value back toward 0 when idle."""
        amp = max(0.0, min(1.0, amp))
        self._amp_raw = amp
        now = time.time()
        dt = now - self._amp_last_t
        self._amp_last_t = now
        if dt <= 0.0 or dt > 0.5:
            self._amp_smooth = amp
        else:
            self._amp_smooth = self._amp_smooth * 0.8 + amp * 0.2

    # ─────────────────────────────────────────────────────────────────────────
    def _draw_core(self, p: QPainter, cx: float, cy: float, fw: float):
        """Dispatch to the active core visual style based on C.CORE_STYLE."""
        style = getattr(C, "CORE_STYLE", "particle_sphere")
        now = time.time()
        if now - self._style_log_t >= 1.0:
            self._style_log_t = now
            logger.debug("HUD core style: %s", style)
        if style == "digital_globe":
            self._draw_core_digital_globe(p, cx, cy, fw)
        elif style == "neural_burst":
            self._draw_core_neural_burst(p, cx, cy, fw)
        elif style == "synaptic_bloom":
            self._draw_core_synaptic_bloom(p, cx, cy, fw)
        elif style == "orbital_rings":
            self._draw_core_orbital_rings(p, cx, cy, fw)
        elif style == "wireframe_lattice":
            self._draw_core_wireframe_lattice(p, cx, cy, fw)
        elif style == "pulse_grid":
            self._draw_core_pulse_grid(p, cx, cy, fw)
        elif style == "global_track":
            self._draw_core_global_track(p, cx, cy, fw)
        elif style == "aurora_veil":
            self._draw_core_aurora_veil(p, cx, cy, fw)
        elif style == "starfield_vortex":
            self._draw_core_starfield_vortex(p, cx, cy, fw)
        elif style == "leaf_bloom":
            self._draw_core_leaf_bloom(p, cx, cy, fw)
        elif style == "silk_ribbon":
            self._draw_core_silk_ribbon(p, cx, cy, fw)
        elif style == "hex_swarm":
            self._draw_core_hex_swarm(p, cx, cy, fw)
        elif style == "waveform_orb":
            self._draw_core_waveform_orb(p, cx, cy, fw)
        elif style == "mark_xxxix":
            self._draw_core_mark_xxxix(p, cx, cy, fw)
        else:
            self._draw_core_particle_sphere(p, cx, cy, fw)

    # ─────────────────────────────────────────────────────────────────────────
    def _draw_core_framing(self, p: QPainter, cx: float, cy: float, fw: float,
                           warm_mix: float, is_muted: bool):
        """Style-agnostic framing — rotating dashed outer ring, orbiting partial
        arc with orbital dot, and radial blips. Shared by particle_sphere,
        wireframe_lattice and pulse_grid; colours follow the warm-mix shimmer."""
        glow = self._core_glow
        MUTE_PRI, MUTE_ACC = "#6688aa", "#aaccee"

        def _warm(h1: str, h2: str, a: int) -> QColor:
            return qmix(h1, h2, warm_mix, a)

        frame_r = fw * 0.44
        dcol = _warm(C.PRI, C.ACC, int(0.55 * 255)) if not is_muted else _warm(MUTE_PRI, MUTE_ACC, int(0.55 * 255))
        dpen = QPen(dcol, 1.4)
        dpen.setDashPattern([1, 4])
        dpen.setDashOffset((self._dash_rot / 360.0) * 2.0 * math.pi * frame_r)
        p.setPen(dpen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QRectF(cx - frame_r, cy - frame_r, frame_r * 2, frame_r * 2))

        a0 = math.radians(self._ring_rot)
        a1 = a0 + math.pi * 1.15
        arc_a = max(1, min(255, int(min(1.0, glow * 1.2) * 255)))
        acol = _warm(C.PRI, C.ACC, arc_a) if not is_muted else _warm(MUTE_PRI, MUTE_ACC, arc_a)
        p.setPen(QPen(acol, 2.6 if self.speaking else 1.6))
        # Qt arcs measure CCW from 3 o'clock; the web reference sweeps clockwise,
        # so start/span are negated to mirror that rotation direction on screen.
        p.drawArc(QRectF(cx - frame_r, cy - frame_r, frame_r * 2, frame_r * 2),
                  int(-math.degrees(a0) * 16), int(-math.degrees(a1 - a0) * 16))
        dot_a = max(1, min(255, int(min(1.0, glow * 1.4) * 255)))
        dcol2 = _warm(C.PRI, C.ACC, dot_a) if not is_muted else _warm(MUTE_PRI, MUTE_ACC, dot_a)
        p.setBrush(QBrush(dcol2))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QPointF(cx + math.cos(a1) * frame_r, cy + math.sin(a1) * frame_r), 3.0, 3.0)

        bl_a = max(1, min(255, int(0.35 * 255)))
        bcol = _warm(C.PRI, C.ACC, bl_a) if not is_muted else _warm(MUTE_PRI, MUTE_ACC, bl_a)
        p.setPen(QPen(bcol, 1.2))
        for b in self._sphere_blips:
            bang = math.radians(b["angle"] + self._dash_rot * 0.4)
            r0 = frame_r * b["rf"]
            r1 = r0 + b["length"]
            p.drawLine(QPointF(cx + math.cos(bang) * r0, cy + math.sin(bang) * r0),
                       QPointF(cx + math.cos(bang) * r1, cy + math.sin(bang) * r1))

    def _draw_center_core(self, p: QPainter, cx: float, cy: float, core_r: float):
        """Breathing center core (multi-layer radial glow) — the unified
        'heartbeat' shared by every core style."""
        glow = self._core_glow
        is_muted = self.muted
        GOLD_PRI, GOLD_DIM, GOLD_ACC, GOLD_WHITE = C.PRI, C.PRI_DIM, C.ACC, C.WHITE
        MUTE_PRI, MUTE_ACC, MUTE_DIM = "#6688aa", "#aaccee", "#446688"

        # Outer glow layer
        grad_outer = QRadialGradient(cx, cy, core_r * 3)
        ga = max(1, min(255, int((0.2 + glow * 0.8) * 120)))
        if is_muted:
            grad_outer.setColorAt(0, qcol(MUTE_DIM, ga))
            grad_outer.setColorAt(0.5, qcol(MUTE_DIM, max(1, ga // 2)))
            grad_outer.setColorAt(1, qcol(MUTE_DIM, 0))
        else:
            grad_outer.setColorAt(0, qcol(GOLD_PRI, ga))
            grad_outer.setColorAt(0.5, qcol(GOLD_DIM, max(1, ga // 2)))
            grad_outer.setColorAt(1, qcol(GOLD_DIM, 0))
        p.setBrush(QBrush(grad_outer))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QRectF(cx - core_r * 3, cy - core_r * 3, core_r * 6, core_r * 6))

        # Core body
        grad_core = QRadialGradient(cx, cy, core_r)
        gc_a = max(1, min(255, int(glow * 230)))
        if is_muted:
            grad_core.setColorAt(0, qcol(MUTE_ACC, gc_a))
            grad_core.setColorAt(0.3, qcol(MUTE_PRI, gc_a))
            grad_core.setColorAt(0.7, qcol(MUTE_DIM, max(1, gc_a // 2)))
            grad_core.setColorAt(1, qcol(MUTE_DIM, 0))
        else:
            grad_core.setColorAt(0, qcol(GOLD_WHITE, gc_a))
            grad_core.setColorAt(0.3, qcol(GOLD_ACC, gc_a))
            grad_core.setColorAt(0.7, qcol(GOLD_PRI, max(1, gc_a // 2)))
            grad_core.setColorAt(1, qcol(GOLD_DIM, 0))
        p.setBrush(QBrush(grad_core))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QRectF(cx - core_r, cy - core_r, core_r * 2, core_r * 2))

        # Core bloom (bright inner spot)
        bloom_r = core_r * 0.6
        bloom_glow = max(1, min(255, int(glow * 200)))
        bloom_col = qcol(GOLD_WHITE, bloom_glow) if not is_muted else qcol(MUTE_ACC, bloom_glow)
        p.setBrush(QBrush(bloom_col))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QRectF(cx - bloom_r, cy - bloom_r, bloom_r * 2, bloom_r * 2))

    # ─────────────────────────────────────────────────────────────────────────
    def _draw_core_particle_sphere(self, p: QPainter, cx: float, cy: float, fw: float):
        """Holographic AI core — 2D particle cloud (gaussian radial density with
        per-particle bob/twinkle and brightness-by-distance colour mix) plus the
        web-dashboard framing (breathing glow, rotating dashed ring, partial arc
        with orbital dot, radial blips), layered with rings + radar + pulses."""
        glow = self._core_glow
        raw = math.sin(self._breath) * 0.5 + 0.5
        breath_val = smoothstep(raw)
        is_muted = self.muted
        amp = self._amp_smooth   # live voice amplitude 0..1 (decays to 0 when idle)
        breathe_scale = 0.88 + breath_val * 0.12 + amp * 0.10
        R = fw * 0.35
        base_r = fw * 0.30   # particle-cloud base radius (web-dashboard HTML)

        # Proper warm gold palette from class C
        GOLD_PRI   = C.PRI
        GOLD_ACC   = C.ACC
        GOLD_DIM   = C.PRI_DIM
        GOLD_WHITE = C.WHITE
        MUTE_PRI   = "#6688aa"
        MUTE_ACC   = "#aaccee"
        MUTE_DIM   = "#446688"

        # HTML warmMix — shimmer follows the breath curve, boosted while speaking
        warm_mix = breath_val * (0.55 if self.speaking else 0.15)

        def _warm(h1: str, h2: str, a: int) -> QColor:
            return qmix(h1, h2, warm_mix, a)

        # ── 1) Outer volumetric glow (layered fading circles) ─────────────────
        layers = 10 if self.speaking else 7
        amp_grow = 1.0 + amp * 0.06   # subtle radial swell with voice energy
        for i in range(layers):
            fade = 1.0 - i / layers
            r = base_r * 0.9 * (1.0 + i * 0.12) * amp_grow
            a = max(0, min(255, int(glow * 0.5 * fade * fade * 255)))
            if a < 3:
                continue
            col = _warm(GOLD_PRI, GOLD_ACC, a) if not is_muted else _warm(MUTE_PRI, MUTE_ACC, a)
            p.setPen(QPen(col, 1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QRectF(cx - r, cy - r, r * 2, r * 2))

        # ── 2) Particle cloud — gaussian radial density, bob, twinkle ─────────
        cloud_a = max(0.0, min(1.0, glow * 0.9))
        spread = 1.0 + amp * 0.10    # cloud spreads outward with voice energy
        bright = 0.85 + amp * 0.30   # particle brightness follows the voice
        for pt in self._sphere_particles:
            bob = 1.0 + 0.12 * math.sin(self._cloud_t * pt["speed"] + pt["phase"])
            radius_px = pt["r"] * base_r * bob * spread
            x = cx + radius_px * math.cos(pt["theta"])
            y = cy + radius_px * math.sin(pt["theta"])
            brightness = 1.0 - pt["r"]
            twinkle = 0.7 + 0.3 * math.sin(self._cloud_t * 2.0 + pt["phase"] * 3.0)
            ca = max(0, min(255, int(cloud_a * twinkle * bright * 255)))
            if ca < 2:
                continue
            size = 0.8 + brightness * 1.5
            col = qmix(GOLD_PRI, GOLD_WHITE, brightness, ca) if not is_muted else qmix(MUTE_PRI, MUTE_ACC, brightness, ca)
            p.setBrush(QBrush(col))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QPointF(x, y), size, size)

        # ── 3) 7 Concentric Rings (warm shimmer) ──────────────────────────────
        ring_alpha_base = max(1, min(255, int((0.3 + glow * 0.7) * 255)))
        ring_col = _warm(GOLD_PRI, GOLD_ACC, ring_alpha_base) if not is_muted else _warm(MUTE_PRI, MUTE_ACC, ring_alpha_base)
        quiet_col = _warm(GOLD_DIM, GOLD_ACC, max(1, int(ring_alpha_base * 0.6))) if not is_muted else _warm(MUTE_DIM, MUTE_ACC, max(1, int(ring_alpha_base * 0.6)))

        for ri, ring in enumerate(self._rings):
            rr = ring["radius"] * R * breathe_scale
            ang = ring["angle"]
            lw = ring["width"] * (1.2 if self.speaking else 1.0)
            col = ring_col if ri % 2 == 0 else quiet_col

            pen = QPen(col, lw)
            if ring["dash"]:
                pen.setDashPattern(ring["dash"])
                pen.setDashOffset(self._frame * 0.5)
            p.setPen(pen)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QRectF(cx - rr, cy - rr, rr * 2, rr * 2))

            # Tick marks around ring (precomputed)
            for tk in ring["ticks"]:
                ta = tk["angle"] + ang * 0.1
                tx = cx + rr * math.cos(ta)
                ty = cy + rr * math.sin(ta)
                tk_sz = tk["size"] * (0.5 + glow * 0.5)
                tk_a = max(1, min(255, int(tk["alpha_base"] * (0.3 + glow * 0.7) * 300)))
                tk_col = _warm(GOLD_PRI, GOLD_ACC, tk_a) if not is_muted else _warm(MUTE_DIM, MUTE_ACC, tk_a)
                p.setBrush(QBrush(tk_col))
                p.setPen(Qt.PenStyle.NoPen)
                p.drawEllipse(QPointF(tx, ty), tk_sz, tk_sz)

            # Satellite dots on rings 1 and 4 (0-indexed: 0 and 3)
            if ring["has_dot"]:
                sa = ang * 2.3
                sx2 = cx + rr * math.cos(sa)
                sy2 = cy + rr * math.sin(sa)
                sat_a = max(1, min(255, int((0.3 + glow * 0.7) * 280)))
                sat_col = _warm(GOLD_WHITE, GOLD_ACC, sat_a) if not is_muted else _warm(MUTE_ACC, MUTE_ACC, sat_a)
                p.setBrush(QBrush(sat_col))
                p.setPen(Qt.PenStyle.NoPen)
                p.drawEllipse(QPointF(sx2, sy2), 2.5, 2.5)

        # ── 4) Radar Scanner ──────────────────────────────────────────────────
        scan_r = R * 0.95 * breathe_scale

        # Markers
        for mk in self._scan_markers:
            ma = mk["angle"] + self._scan_angle
            mx = cx + scan_r * math.cos(ma)
            my = cy + scan_r * math.sin(ma)
            mod_a = math.sin(self._frame * 0.01 + mk["angle"]) * 0.5 + 0.5
            mka = max(1, min(255, int(mk["alpha"] * (0.3 + glow * 0.7) * 400)))
            mk_col = qcol(GOLD_PRI, mka) if not is_muted else qcol(MUTE_PRI, mka)
            p.setBrush(QBrush(mk_col))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QPointF(mx, my), mk["size"] * (0.5 + glow * 0.5), mk["size"] * (0.5 + glow * 0.5))

        # Scan beam (wedge)
        beam_a1 = self._scan_angle - 0.04
        beam_a2 = self._scan_angle + 0.04
        beam_path = QPainterPath()
        beam_path.moveTo(cx, cy)
        beam_path.arcTo(QRectF(cx - scan_r, cy - scan_r, scan_r * 2, scan_r * 2),
                        math.degrees(beam_a1), math.degrees(beam_a2 - beam_a1))
        beam_path.closeSubpath()
        beam_col = qcol(GOLD_ACC, max(1, min(255, int((0.2 + glow * 0.8) * 100)))) if not is_muted else qcol(MUTE_PRI, max(1, min(255, int((0.2 + glow * 0.8) * 100))))
        p.setBrush(QBrush(beam_col))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawPath(beam_path)

        # Scan line
        sl_x = cx + scan_r * math.cos(self._scan_angle)
        sl_y = cy + scan_r * math.sin(self._scan_angle)
        sla = max(1, min(255, int((0.2 + glow * 0.8) * 60)))
        sl_col = qcol(GOLD_ACC, sla) if not is_muted else qcol(MUTE_PRI, sla)
        p.setPen(QPen(sl_col, 1.0))
        p.drawLine(QPointF(cx, cy), QPointF(sl_x, sl_y))

        # Bright endpoint
        ep_base = 0.4 + 0.4 * (math.sin(self._frame * 0.05) * 0.5 + 0.5)
        ep_a = max(1, min(255, int((0.3 + glow * 0.7) * 255 * ep_base)))
        ep_col = qcol(GOLD_WHITE, ep_a) if not is_muted else qcol(MUTE_ACC, ep_a)
        p.setBrush(QBrush(ep_col))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QPointF(sl_x, sl_y), 2.5, 2.5)

        # ── 5) Shared framing — dashed ring + orbiting arc + blips ────────────
        self._draw_core_framing(p, cx, cy, fw, warm_mix, is_muted)

        # ── 6) Expanding Pulse Rings ──────────────────────────────────────────
        for pw in list(self._pulses):
            pr = pw["radius"]
            ppx = pw.get("px", cx)
            ppy = pw.get("py", cy)
            pa = max(1, min(255, int(pw["alpha"] * (0.3 + glow * 0.7) * 300)))
            if pa > 3:
                pcol = qcol(GOLD_PRI, pa) if not is_muted else qcol(MUTE_PRI, pa)
                p.setPen(QPen(pcol, 1.5))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(QRectF(ppx - pr, ppy - pr, pr * 2, pr * 2))

        # ── 7) Center Core (shared breathing heartbeat) ───────────────────────
        self._draw_center_core(p, cx, cy, R * 0.10 * breathe_scale)

        # ── 8) Face overlay ───────────────────────────────────────────────────
        if self._face_has and self._face_px:
            fsz = int(fw * 0.18)
            fsz = max(16, min(fsz, int(fw * 0.24)))
            scaled = self._face_px.scaled(
                fsz, fsz,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            g_r = fsz * 0.7
            ga2 = max(1, min(255, int((0.2 + glow * 0.8) * 120)))
            gcol_hex = GOLD_PRI if not is_muted else MUTE_PRI
            gcol = qcol(gcol_hex, ga2)
            grad2 = QRadialGradient(cx, cy, g_r)
            grad2.setColorAt(0, qcol(GOLD_ACC, ga2) if not is_muted else qcol(MUTE_ACC, ga2))
            grad2.setColorAt(0.5, gcol)
            grad2.setColorAt(1, qcol(gcol.name(), 0))
            p.setBrush(QBrush(grad2))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QRectF(cx - g_r, cy - g_r, g_r * 2, g_r * 2))
            p.drawPixmap(int(cx - fsz / 2), int(cy - fsz / 2), scaled)

    # ─────────────────────────────────────────────────────────────────────────
    def _draw_core_mark_xxxix(self, p: QPainter, cx: float, cy: float, fw: float):
        """J.A.R.V.I.S MARK XXXIX — concentric pulse rings, triple rotating
        arc-loops, dual anti-rotating scanners, 36 radial degree ticks, and a
        crosshair core. Colour follows the warm shimmer and the muted palette."""
        glow = self._core_glow
        raw   = math.sin(self._breath) * 0.5 + 0.5
        breath_val = smoothstep(raw)
        is_muted = self.muted
        amp = self._amp_smooth
        breathe_scale = 0.90 + breath_val * 0.10 + amp * 0.10
        warm_mix = breath_val * (0.55 if self.speaking else 0.15)

        MUTE_PRI, MUTE_ACC, MUTE_DIM = "#6688aa", "#aaccee", "#446688"
        PRI = C.PRI if not is_muted else MUTE_PRI
        ACC = C.ACC if not is_muted else MUTE_ACC
        DIM = C.PRI_DIM if not is_muted else MUTE_DIM
        WHI = C.WHITE if not is_muted else MUTE_ACC
        GHO = C.PRI_GHO if not is_muted else "#112233"

        def _warm(h1, h2, a):
            return qmix(h1, h2, warm_mix, a)

        R = fw * 0.33 * breathe_scale

        # ── 1) Outer volumetric halo (concentric ghost circles) ──────────────
        layers = 10 if self.speaking else 7
        for i in range(layers):
            fade = 1.0 - i / layers
            rr = R * (1.0 + i * 0.10)
            a = max(0, min(255, int(glow * 90 * fade * fade)))
            if a < 3:
                continue
            col = _warm(PRI, GHO, a)
            p.setPen(QPen(col, 1.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QRectF(cx - rr, cy - rr, rr * 2, rr * 2))

        # ── 2) Three expanding pulse rings ───────────────────────────────────
        for pw in list(self._pulses):
            pr = pw["radius"] * breathe_scale
            pa = max(1, min(255, int(pw["alpha"] * (0.3 + glow * 0.7) * 300)))
            if pa > 3:
                pcol = qcol(PRI, pa)
                p.setPen(QPen(pcol, 1.6))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(QRectF(cx - pr, cy - pr, pr * 2, pr * 2))

        # ── 3) Rotating arcs (two) ───────────────────────────────────────────
        spd = self._ring_rot
        arc_sets = [
            (R * 0.88, 2.4 if self.speaking else 1.6, 118),   # outer orbit
            (R * 0.72, 1.8 if self.speaking else 1.2, 86),   # mid orbit
            (R * 0.58, 1.2 if self.speaking else 0.9, 60),   # inner orbit
        ]
        for k, (rr, lw, span) in enumerate(arc_sets):
            a0 = math.radians(spd / (1 + 0.35 * k) + k * 90)  # staggered phase
            arc_a = max(1, min(255, int((0.35 + glow * 0.5) * 255)))
            col = _warm(PRI, ACC, arc_a)
            p.setPen(QPen(col, lw))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawArc(QRectF(cx - rr, cy - rr, rr * 2, rr * 2),
                      int(-math.degrees(a0) * 16), int(-span * 16))

        # ── 4) Dual anti-rotating scanners ───────────────────────────────────
        scan_r = R * 0.90
        for sign in (1, -1):
            sa = self._scan_angle * sign
            a0 = sa
            a1 = sa + 0.09 * sign
            path = QPainterPath()
            path.moveTo(cx, cy)
            path.arcTo(QRectF(cx - scan_r, cy - scan_r, scan_r * 2, scan_r * 2),
                       math.degrees(-a0), math.degrees((a1 - a0)))
            path.closeSubpath()
            beam_col = qcol(ACC, max(1, min(255, int((0.2 + glow * 0.8) * 70))))
            p.setBrush(QBrush(beam_col))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawPath(path)
            # scan line + endpoint
            sl_x = cx + scan_r * math.cos(sa)
            sl_y = cy + scan_r * math.sin(sa)
            sla = max(1, min(255, int((0.2 + glow * 0.8) * 80)))
            p.setPen(QPen(qcol(WHI, sla), 1.4))
            p.drawLine(QPointF(cx, cy), QPointF(sl_x, sl_y))
            ep_a = max(1, min(255, int((0.3 + glow * 0.7) * 255)))
            p.setBrush(QBrush(qcol(WHI, ep_a)))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QPointF(sl_x, sl_y), 2.6, 2.6)

        # ── 5) 36 radial degree ticks ────────────────────────────────────────
        tick_r0 = R * 0.95
        tick_r1 = R * 1.02
        tick_a = max(1, min(255, int((0.3 + glow * 0.5) * 255)))
        p.setPen(QPen(qcol(DIM, tick_a), 1.0))
        for i in range(36):
            a = math.radians(i * 10 + self._dash_rot * 0.2)
            x0 = cx + tick_r0 * math.cos(a)
            y0 = cy + tick_r0 * math.sin(a)
            x1 = cx + tick_r1 * math.cos(a)
            y1 = cy + tick_r1 * math.sin(a)
            p.drawLine(QPointF(x0, y0), QPointF(x1, y1))

        # ── 6) Crosshair core ────────────────────────────────────────────────
        ch_r = R * 0.18
        ch_a = max(1, min(255, int((0.3 + glow * 0.5) * 255)))
        p.setPen(QPen(qcol(PRI, ch_a), 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        for th in (0, math.pi / 2):
            p.drawLine(QPointF(cx + ch_r * math.cos(th), cy + ch_r * math.sin(th)),
                       QPointF(cx + ch_r * math.cos(th + math.pi), cy + ch_r * math.sin(th + math.pi)))
            p.drawLine(QPointF(cx + ch_r * math.cos(th + math.pi / 2), cy + ch_r * math.sin(th + math.pi / 2)),
                       QPointF(cx + ch_r * math.cos(th + math.pi / 2 + math.pi), cy + ch_r * math.sin(th + math.pi / 2 + math.pi)))

        # ── 7) Shared zero-point center core (heartbeat) ───────────────────
        self._draw_center_core(p, cx, cy, R * 0.12)

        # ── 8) Face overlay ──────────────────────────────────────────────────
        if self._face_has and self._face_px:
            fsz = int(fw * 0.18)
            fsz = max(16, min(fsz, int(fw * 0.24)))
            scaled = self._face_px.scaled(
                fsz, fsz,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            g_r = fsz * 0.7
            ga2 = max(1, min(255, int((0.2 + glow * 0.8) * 120)))
            gcol = qcol(PRI, ga2)
            grad2 = QRadialGradient(cx, cy, g_r)
            grad2.setColorAt(0, qcol(ACC, ga2))
            grad2.setColorAt(0.5, gcol)
            grad2.setColorAt(1, qcol(gcol.name(), 0))
            p.setBrush(QBrush(grad2))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QRectF(cx - g_r, cy - g_r, g_r * 2, g_r * 2))
            p.drawPixmap(int(cx - fsz / 2), int(cy - fsz / 2), scaled)

    # ─────────────────────────────────────────────────────────────────────────
    def _draw_core_digital_globe(self, p: QPainter, cx: float, cy: float, fw: float):
        """Digital terrain globe — clipped 0/1 grid, bright rim, volumetric glow
        ring, and the shared dashed-ring / orbiting-arc / outer-blips framing."""
        glow = self._core_glow
        raw = math.sin(self._breath) * 0.5 + 0.5
        breath_val = smoothstep(raw)
        is_muted = self.muted
        R = fw * 0.32

        MUTE_PRI = "#6688aa"
        MUTE_ACC = "#aaccee"
        MUTE_DIM = "#446688"

        # ── 1) Volumetric glow ring behind the globe ─────────────────────────
        layers = 12 if self.speaking else 8
        for i in range(layers):
            fade = 1.0 - i / layers
            r = R * (1.0 + i * 0.10)
            a = max(0, min(255, int(glow * 200 * fade * fade)))
            if a < 2:
                continue
            col = qcol(C.PRI if not is_muted else MUTE_DIM, a)
            p.setPen(QPen(col, 1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QRectF(cx - r, cy - r, r * 2, r * 2))

        # ── 2) Globe disc fill ───────────────────────────────────────────────
        disc_a = max(1, min(255, int((0.10 + glow * 0.45) * 255)))
        disc = QRadialGradient(cx, cy, R)
        disc.setColorAt(0, qcol(C.PRI_GHO if not is_muted else MUTE_DIM, disc_a))
        disc.setColorAt(1, qcol(C.BG if not is_muted else MUTE_DIM, 0))
        p.setBrush(QBrush(disc))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QRectF(cx - R, cy - R, R * 2, R * 2))

        # ── 3) Clipped 0/1 character grid ────────────────────────────────────
        clip = QPainterPath()
        clip.addEllipse(QPointF(cx, cy), R, R)
        p.save()
        p.setClipPath(clip)

        fs = max(8, int(R * 0.09))
        p.setFont(QFont(mono_font(), fs, QFont.Weight.DemiBold))
        for xf, yf, ch, base_b in self._globe_chars:
            x = cx + xf * R
            y = cy + yf * R
            # Left-to-right sine sweep: crest drifts toward +x as _cloud_t grows
            sweep = 0.5 + 0.5 * math.sin(xf * 3.2 - self._cloud_t * 2.4)
            b = base_b * (0.5 + glow * 0.7) * (0.45 + sweep * 0.75)
            if b >= 0.32:
                # Lit tier — clearly readable, hot white at the sweep crest
                ca = max(1, min(255, int(b * 255)))
                col = qmix(C.PRI, C.WHITE, min(1.0, b), ca) if not is_muted else qmix(MUTE_ACC, MUTE_PRI, min(1.0, b), ca)
            else:
                # Dim tier — faint texture, still visible as a mass
                ca = max(1, min(255, int(b * 3.2 * 255)))
                col = qcol(C.PRI_DIM if not is_muted else MUTE_DIM, ca)
            p.setPen(QPen(col))
            p.drawText(QPointF(x, y), ch)
        p.restore()

        # ── 4) Bright rim ────────────────────────────────────────────────────
        rim_a = max(1, min(255, int((0.45 + glow * 0.55) * 255)))
        rim_col = qmix(C.PRI, C.ACC, self._warm_mix, rim_a) if not is_muted else qmix(MUTE_DIM, MUTE_ACC, self._warm_mix, rim_a)
        p.setPen(QPen(rim_col, 2.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QRectF(cx - R, cy - R, R * 2, R * 2))

        # ── 5) Framing: dashed outer ring ────────────────────────────────────
        frame_r = R * 1.22
        frame_a = max(1, min(255, int((0.25 + glow * 0.5) * 255)))
        fpen = QPen(qcol(C.PRI if not is_muted else MUTE_PRI, frame_a), 1.2)
        fpen.setDashPattern([4, 8])
        fpen.setDashOffset(self._cloud_t * 12.0)
        p.setPen(fpen)
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QRectF(cx - frame_r, cy - frame_r, frame_r * 2, frame_r * 2))

        # ── 6) Orbiting arc ──────────────────────────────────────────────────
        arc_r = R * 1.34
        arc_a = max(1, min(255, int((0.35 + glow * 0.5) * 255)))
        p.setPen(QPen(qcol(C.ACC if not is_muted else MUTE_ACC, arc_a), 2.0 if self.speaking else 1.4))
        arc_start = math.degrees(self._cloud_t * 1.5)
        arc_span = 72 if self.speaking else 55
        p.drawArc(QRectF(cx - arc_r, cy - arc_r, arc_r * 2, arc_r * 2), int(arc_start * 16), int(arc_span * 16))

        # ── 7) Outer blips ───────────────────────────────────────────────────
        for bl in self._outer_blips:
            ba = bl["angle"] + self._cloud_t * 0.4
            bx = cx + frame_r * math.cos(ba)
            by = cy + frame_r * math.sin(ba)
            mod = 0.5 + 0.5 * math.sin(self._cloud_t * 2.0 + bl["angle"] * 3.0)
            bla = max(1, min(255, int(bl["alpha"] * (0.4 + glow * 0.6) * 500 * mod)))
            bcol = qcol(C.PRI if not is_muted else MUTE_PRI, bla)
            p.setBrush(QBrush(bcol))
            p.setPen(Qt.PenStyle.NoPen)
            p.drawEllipse(QPointF(bx, by), bl["size"] * (0.5 + glow * 0.5), bl["size"] * (0.5 + glow * 0.5))

    # ─────────────────────────────────────────────────────────────────────────
    def _draw_core_neural_burst(self, p: QPainter, cx: float, cy: float, fw: float):
        """Neural burst — sparse radial constellation radiating from a bright
        central flash point. No framing ring (open starburst), keeps pulses."""
        glow = self._core_glow
        is_muted = self.muted
        base_r = fw * 0.42

        # Live node positions (radial shimmer, no re-tiling)
        pts = []
        for angle, dist, phase in self._burst_nodes:
            r = dist * base_r * (1.0 + 0.05 * math.sin(self._cloud_t * 0.3 + phase))
            pts.append((cx + r * math.cos(angle), cy + r * math.sin(angle)))

        # ── 1) Constellation edges (thin, dim threads) ────────────────────────
        edge_a = max(50, min(90, int(50 + glow * 40)))
        edge_col = qcol(C.TEXT if not is_muted else "#aaccee", edge_a)
        p.setPen(QPen(edge_col, 1.0))
        for a, b in self._burst_edges:
            x1, y1 = pts[a]
            x2, y2 = pts[b]
            p.drawLine(QPointF(x1, y1), QPointF(x2, y2))

        # ── 2) Node dots (brighter toward center) ─────────────────────────────
        for (angle, dist, phase), (nx, ny) in zip(self._burst_nodes, pts):
            b = 1.0 - dist
            na = max(1, min(255, int((0.4 + glow * 0.6) * 255 * (0.4 + b * 0.6))))
            col = qmix(C.PRI, C.WHITE, b, na) if not is_muted else qmix("#6688aa", "#ddeeff", b, na)
            p.setBrush(QBrush(col))
            p.setPen(Qt.PenStyle.NoPen)
            sz = 1.2 + b * 1.8
            p.drawEllipse(QPointF(nx, ny), sz, sz)

        # ── 3) Central flash point ────────────────────────────────────────────
        core_r = fw * (0.05 + glow * 0.04)
        ca = max(1, min(255, int(glow * 255)))
        grad = QRadialGradient(cx, cy, core_r)
        grad.setColorAt(0, qcol(C.WHITE if not is_muted else "#ddeeff", ca))
        grad.setColorAt(0.4, qcol(C.ACC if not is_muted else "#aaccee", max(1, ca // 2)))
        grad.setColorAt(1, qcol(C.WHITE if not is_muted else "#ddeeff", 0))
        p.setBrush(QBrush(grad))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QRectF(cx - core_r, cy - core_r, core_r * 2, core_r * 2))

        # ── 4) Expanding pulse rings (speaking bursts) ────────────────────────
        for pw in list(self._pulses):
            pr = pw["radius"]
            ppx = pw.get("px", cx)
            ppy = pw.get("py", cy)
            pa = max(1, min(255, int(pw["alpha"] * (0.3 + glow * 0.7) * 300)))
            if pa > 3:
                pcol = qcol(C.PRI if not is_muted else "#6688aa", pa)
                p.setPen(QPen(pcol, 1.5))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(QRectF(ppx - pr, ppy - pr, pr * 2, pr * 2))

    # ─────────────────────────────────────────────────────────────────────────
    def _draw_core_synaptic_bloom(self, p: QPainter, cx: float, cy: float, fw: float):
        """Synaptic bloom — multi-color dendrite branches radiating from a bright
        center bloom, tip sparks, and pulse rings while speaking. No framing ring."""
        glow = self._core_glow
        raw = math.sin(self._breath) * 0.5 + 0.5
        breath_val = smoothstep(raw)
        breathe_scale = 0.88 + breath_val * 0.12
        is_muted = self.muted

        # ── 1) Dendrite branches (layered glow paths) ─────────────────────────
        for bi, br in enumerate(self._bloom_branches):
            pts = []
            for r, a in br["points"]:
                rr = r * fw * breathe_scale
                pts.append((cx + rr * math.cos(a), cy + rr * math.sin(a)))

            # Smooth quadratic path through the jointed points
            path = QPainterPath()
            x0, y0 = pts[0]
            path.moveTo(x0, y0)
            for i in range(1, len(pts) - 1):
                x, y = pts[i]
                nx, ny = pts[i + 1]
                path.quadTo(x, y, (x + nx) / 2, (y + ny) / 2)
            path.lineTo(pts[-1][0], pts[-1][1])

            col = br["color"] if not is_muted else qmix("#446688", "#aaccee", 0.55).name()
            glow_alpha = max(1, min(255, int(glow * 220)))

            # Layered glow: wide + faint → thin + bright core line
            p.setPen(QPen(qcol(col, max(1, int(glow_alpha * 0.25))), 5.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)
            p.setPen(QPen(qcol(col, max(1, int(glow_alpha * 0.5))), 2.5))
            p.drawPath(path)
            p.setPen(QPen(qcol(C.WHITE if not is_muted else "#ddeeff", glow_alpha), 1.2))
            p.drawPath(path)

            # Tip spark burst (deterministic scatter, no per-frame RNG)
            tx, ty = pts[-1]
            for k in range(4):
                sx = tx + math.sin(bi * 7.3 + k * 2.7) * fw * 0.018
                sy = ty + math.cos(bi * 5.1 + k * 1.9) * fw * 0.018
                sa = max(1, min(255, int(glow * 220 * (1 - k * 0.15))))
                p.setBrush(QBrush(qcol(col if not is_muted else "#aaccee", sa)))
                p.setPen(Qt.PenStyle.NoPen)
                sz = 1.0 + k * 0.3
                p.drawEllipse(QPointF(sx, sy), sz, sz)

        # ── 2) Center bloom core ──────────────────────────────────────────────
        core_r = fw * 0.17 * breathe_scale
        ca = max(1, min(255, int(glow * 255)))
        grad = QRadialGradient(cx, cy, core_r)
        grad.setColorAt(0, qcol(C.WHITE if not is_muted else "#ddeeff", ca))
        grad.setColorAt(0.55, qcol(C.PRI if not is_muted else "#6688aa", max(1, int(ca * 0.8))))
        grad.setColorAt(1, qcol(C.PRI if not is_muted else "#6688aa", 0))
        p.setBrush(QBrush(grad))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawEllipse(QRectF(cx - core_r, cy - core_r, core_r * 2, core_r * 2))

        # ── 3) Expanding pulse rings (speaking bursts) ────────────────────────
        for pw in list(self._pulses):
            pr = pw["radius"]
            ppx = pw.get("px", cx)
            ppy = pw.get("py", cy)
            pa = max(1, min(255, int(pw["alpha"] * (0.3 + glow * 0.7) * 300)))
            if pa > 3:
                pcol = qcol(C.PRI if not is_muted else "#6688aa", pa)
                p.setPen(QPen(pcol, 1.5))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(QRectF(ppx - pr, ppy - pr, pr * 2, pr * 2))

    # ─────────────────────────────────────────────────────────────────────────
    def _draw_core_orbital_rings(self, p: QPainter, cx: float, cy: float, fw: float):
        """Tilted concentric rings in perspective — 4 ellipses with distinct
        vertical squash factors (different tilt angles), each rotating at its own
        speed with a bright planet dot riding the ring, over the shared breathing
        center core. No outer framing — the rings themselves are the framing."""
        glow = self._core_glow
        raw = math.sin(self._breath) * 0.5 + 0.5
        breath_val = smoothstep(raw)
        breathe_scale = 0.88 + breath_val * 0.12
        is_muted = self.muted
        warm_mix = breath_val * (0.55 if self.speaking else 0.15)

        MUTE_PRI, MUTE_ACC = "#6688aa", "#aaccee"

        # (radius fraction, vertical squash, relative opacity) — outer dimmer
        ring_specs = (
            (0.34, 1.00, 1.00),
            (0.31, 0.55, 0.80),
            (0.28, 0.32, 0.62),
            (0.25, 0.18, 0.46),
        )

        base_a = 0.35 + glow * 0.6
        for i, (rf, squash, op) in enumerate(ring_specs):
            rx = rf * fw
            ry = rx * squash
            ang = self._orbit_ring_rot[i]

            # Faint full ellipse (the tilted ring silhouette)
            a_full = max(1, min(255, int(base_a * op * 255)))
            col = qmix(C.PRI, C.ACC, warm_mix, a_full) if not is_muted else qmix(MUTE_PRI, MUTE_ACC, warm_mix, a_full)
            p.setPen(QPen(col, 1.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QRectF(cx - rx, cy - ry, rx * 2, ry * 2))

            # Bright partial arc rotating with the ring
            a_seg = max(1, min(255, int(base_a * op * 1.6 * 255)))
            seg_col = qmix(C.ACC, C.WHITE, 0.35, a_seg) if not is_muted else qmix(MUTE_ACC, MUTE_PRI, 0.35, a_seg)
            p.setPen(QPen(seg_col, 2.2 if self.speaking else 1.6))
            p.drawArc(QRectF(cx - rx, cy - ry, rx * 2, ry * 2),
                      int(math.degrees(ang) * 16), int(100 * 16))

            # Planet dot riding the ring (parameter angle == ring rotation)
            px = cx + rx * math.cos(ang)
            py = cy + ry * math.sin(ang)
            dot_a = max(1, min(255, int((0.7 + glow * 0.3) * 255)))
            dcol = qcol(C.WHITE if not is_muted else "#ddeeff", dot_a)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(dcol))
            p.drawEllipse(QPointF(px, py), 2.4 + i * 0.2, 2.4 + i * 0.2)

        # Shared breathing heartbeat
        self._draw_center_core(p, cx, cy, fw * 0.10 * breathe_scale)

    # ─────────────────────────────────────────────────────────────────────────
    def _draw_core_wireframe_lattice(self, p: QPainter, cx: float, cy: float, fw: float):
        """Latitude/longitude wireframe sphere — latitude ellipses (fixed squash
        per latitude) plus longitude ellipses whose horizontal squash follows
        |cos(lon + lattice_rot)|, faking a slow spin around the vertical axis.
        Lines glow brighter when more face-on (squash closer to 1)."""
        glow = self._core_glow
        raw = math.sin(self._breath) * 0.5 + 0.5
        breath_val = smoothstep(raw)
        is_muted = self.muted
        warm_mix = breath_val * (0.55 if self.speaking else 0.15)
        R = fw * 0.30

        MUTE_PRI, MUTE_ACC = "#6688aa", "#aaccee"

        # Framing behind the lattice (dashed ring + orbiting arc + blips)
        self._draw_core_framing(p, cx, cy, fw, warm_mix, is_muted)

        base_a = max(1, min(255, int(40 + glow * 30)))

        # Latitude circles — horizontal ellipses, squash fixed by latitude
        for sq in self._lat_squash:
            ry = R * sq
            a = max(1, min(255, int(base_a * (0.45 + sq * 0.55))))
            col = qmix(C.PRI, C.ACC, warm_mix, a) if not is_muted else qmix(MUTE_PRI, MUTE_ACC, warm_mix, a)
            p.setPen(QPen(col, 1.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QRectF(cx - R, cy - ry, R * 2, ry * 2))

        # Longitude lines — vertical ellipses, width pulses as the lattice spins
        for lon in self._lon_angles:
            sq = abs(math.cos(lon + self._lattice_rot))
            rx = R * max(0.03, sq)
            a = max(1, min(255, int(base_a * (0.4 + sq * 0.6))))
            col = qmix(C.PRI, C.ACC, warm_mix, a) if not is_muted else qmix(MUTE_PRI, MUTE_ACC, warm_mix, a)
            p.setPen(QPen(col, 1.1))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QRectF(cx - rx, cy - R, rx * 2, R * 2))

        # Shared breathing heartbeat
        self._draw_center_core(p, cx, cy, fw * 0.09 * (0.88 + breath_val * 0.12))

    # ─────────────────────────────────────────────────────────────────────────
    def _draw_core_pulse_grid(self, p: QPainter, cx: float, cy: float, fw: float):
        """Lattice of dots inside a circle — grid points near an expanding pulse
        wave front light up bright while the rest stay dim. Waves are emitted on
        speech start, periodically while speaking, and gently while idle."""
        glow = self._core_glow
        raw = math.sin(self._breath) * 0.5 + 0.5
        breath_val = smoothstep(raw)
        is_muted = self.muted
        warm_mix = breath_val * (0.55 if self.speaking else 0.15)

        MUTE_PRI, MUTE_ACC = "#6688aa", "#aaccee"

        # Framing behind the grid (dashed ring + orbiting arc + blips)
        self._draw_core_framing(p, cx, cy, fw, warm_mix, is_muted)

        # Wave fronts in pixels
        waves: list[tuple[float, bool]] = []
        for wv in self._grid_waves:
            frac = (self._grid_clock - wv["start"]) / 1.2
            if 0.0 <= frac <= 1.0:
                waves.append((frac * fw * 0.4, wv["bright"]))

        band = 8.0
        dim_a = max(6, min(45, int((0.05 + glow * 0.22) * 255)))
        for nx, ny in self._grid_points:
            x = cx + nx * fw
            y = cy + ny * fw
            dist = math.hypot(x - cx, y - cy)

            b = 0.0
            for wr, wb in waves:
                d = abs(dist - wr)
                if d <= band:
                    prox = max(0.0, 1.0 - d / band)
                    if wb:
                        prox *= 1.3
                    if prox > b:
                        b = prox

            if b > 0.01:
                b = min(1.0, b)
                a = max(30, min(255, int(b * (190 + glow * 65))))
                col = qmix(C.PRI, C.WHITE, b, a) if not is_muted else qmix(MUTE_PRI, "#ddeeff", b, a)
                size = 0.9 + b * 1.8
            else:
                a = dim_a
                col = qmix(C.PRI, C.WHITE, 0.0, a) if not is_muted else qmix(MUTE_PRI, MUTE_ACC, 0.0, a)
                size = 0.6
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(col))
            p.drawEllipse(QPointF(x, y), size, size)

        # Shared breathing heartbeat
        self._draw_center_core(p, cx, cy, fw * 0.09 * (0.88 + breath_val * 0.12))

    # ─────────────────────────────────────────────────────────────────────────
    def _draw_core_global_track(self, p: QPainter, cx: float, cy: float, fw: float):
        """World track — dot-matrix continents under a lat/long graticule,
        curved flight paths drawn as heading-oriented chevrons with fading
        trails, and staggered ping rings at flight positions. Framing is a
        map graticule instead of the generic dashed ring so the style reads as
        a global radar scope. Simulated flights by default; live data can be
        fed through set_live_flight_data()."""
        glow = self._core_glow
        raw = math.sin(self._breath) * 0.5 + 0.5
        breath_val = smoothstep(raw)
        is_muted = self.muted
        warm_mix = breath_val * (0.55 if self.speaking else 0.15)
        MUTE_PRI, MUTE_ACC = "#6688aa", "#aaccee"
        R_map = fw * 0.42
        base = C.PRI if not is_muted else MUTE_PRI
        acc = C.ACC if not is_muted else MUTE_ACC

        # ── 1) Lat/long graticule (world-map framing) ─────────────────────────
        grat_a = max(1, min(255, int((0.06 + glow * 0.07) * 255)))
        gcol = qmix(base, acc, warm_mix, grat_a)
        p.setPen(QPen(gcol, 1.0))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(QRectF(cx - R_map, cy - R_map, R_map * 2, R_map * 2))
        thin_a = max(1, grat_a // 2)
        tcol = qmix(base, acc, warm_mix, thin_a)
        for k in (-0.5, -0.25, 0.25, 0.5):           # latitudes (horizontal)
            ry = abs(k) * R_map
            p.setPen(QPen(tcol, 0.8))
            p.drawEllipse(QRectF(cx - R_map, cy - ry, R_map * 2, ry * 2))
        for k in (-0.6, -0.3, 0.3, 0.6):             # longitudes (vertical)
            rx = abs(k) * R_map
            p.setPen(QPen(tcol, 0.8))
            p.drawEllipse(QRectF(cx - rx, cy - R_map, rx * 2, R_map * 2))

        # ── 2) Continents — dim dot matrix ────────────────────────────────────
        c_a = max(4, min(60, int((0.05 + glow * 0.10) * 255)))
        ccol = qmix(base, acc, 0.0, c_a)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QBrush(ccol))
        for nx, ny in self._map_points:
            p.drawEllipse(QPointF(cx + nx * R_map, cy + ny * R_map), 0.9, 0.9)

        # ── 3) Flight trails + heading chevrons ───────────────────────────────
        chev = 2.6 * (1.3 if self.speaking else 1.0)
        for fl in self._flights:
            trail = fl["trail"]
            n_tr = max(1, len(trail))
            for i, (tx, ty) in enumerate(trail):
                ta = max(0, min(255, int((i + 1) / n_tr * 150)))
                p.setPen(Qt.PenStyle.NoPen)
                p.setBrush(QBrush(qmix(base, acc, warm_mix, ta)))
                p.drawEllipse(QPointF(cx + tx * R_map, cy + ty * R_map), 0.8, 0.8)
            fx = cx + fl["x"] * R_map
            fy = cy + fl["y"] * R_map
            h = fl["heading"]
            dx, dy = math.cos(h), math.sin(h)
            pxv, pyv = -dy, dx
            a = max(1, min(255, int((0.55 + glow * 0.45) * 255)))
            scol = qmix(base, acc, warm_mix, a)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(scol))
            p.drawPolygon(QPolygonF([
                QPointF(fx + dx * chev, fy + dy * chev),
                QPointF(fx - dx * chev * 0.6 + pxv * chev * 0.8,
                        fy - dy * chev * 0.6 + pyv * chev * 0.8),
                QPointF(fx - dx * chev * 0.6 - pxv * chev * 0.8,
                        fy - dy * chev * 0.6 - pyv * chev * 0.8),
            ]))

        # ── 4) Staggered ping rings at flight positions (reuses pulse easing) ─
        for pw in list(self._pulses):
            pr = pw["radius"]
            ppx = pw.get("px", cx)
            ppy = pw.get("py", cy)
            pa = max(1, min(255, int(pw["alpha"] * (0.3 + glow * 0.7) * 300)))
            if pa > 3:
                p.setPen(QPen(qcol(base, pa), 1.2))
                p.setBrush(Qt.BrushStyle.NoBrush)
                p.drawEllipse(QRectF(ppx - pr, ppy - pr, pr * 2, pr * 2))

        # ── 5) Shared breathing heartbeat (home base) ─────────────────────────
        self._draw_center_core(p, cx, cy, fw * 0.08 * (0.88 + breath_val * 0.12))

    # ─────────────────────────────────────────────────────────────────────────
    def _draw_core_aurora_veil(self, p: QPainter, cx: float, cy: float, fw: float):
        """Aurora veil — three translucent ribbon curtains made of sine-modulated
        quadratic bezier segments. Each ribbon drifts on its own phase/frequency
        (advance in _step); the leading edge gets a brighter, thicker stroke.
        Framing is kept; the shared heartbeat sits at the centre."""
        glow = self._core_glow
        raw = math.sin(self._breath) * 0.5 + 0.5
        breath_val = smoothstep(raw)
        is_muted = self.muted
        warm_mix = breath_val * (0.55 if self.speaking else 0.15)
        MUTE_PRI, MUTE_ACC = "#6688aa", "#aaccee"
        base = C.PRI if not is_muted else MUTE_PRI
        acc = C.ACC if not is_muted else MUTE_ACC
        R = fw * 0.42
        ribbons = ((0.0, 0.9, 0.42), (2.1, 1.3, 0.36), (4.3, 0.7, 0.30))

        for i, (ph, freq, amp) in enumerate(ribbons):
            # Curtain body: top edge down to bottom edge via quadratic bounces
            path = QPainterPath()
            top, bot = [], []
            n_seg = 12
            for s in range(n_seg + 1):
                fx = s / n_seg
                x = cx - R + fx * R * 2.0
                wav = math.sin(fx * math.pi * freq + self._aurora_phase * 0.8 + ph)
                y_mid = cy + wav * R * amp * 0.35
                top.append((x, y_mid - R * (0.16 + 0.03 * math.sin(self._aurora_phase + i + fx * 3.0))))
                bot.append((x, y_mid + R * (0.05 + 0.02 * math.sin(self._aurora_phase * 0.7 + i + fx * 2.0))))
            path.moveTo(top[0][0], top[0][1])
            for k in range(1, len(top)):
                mx = (top[k - 1][0] + top[k][0]) / 2
                path.quadTo(mx, (top[k - 1][1] + top[k][1]) / 2, top[k][0], top[k][1])
            for k in range(len(bot) - 1, -1, -1):
                path.lineTo(bot[k][0], bot[k][1])
            path.closeSubpath()

            ribbon_a = max(8, min(45, int((16 + glow * 24) * (1.0 - i * 0.22))))
            fill = qmix(base, acc, warm_mix, ribbon_a)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(fill))
            p.drawPath(path)

            # Leading-edge stroke — thicker and hotter than the fill
            edge_a = max(20, min(140, int((40 + glow * 70) * (1.0 - i * 0.2))))
            edge = qmix(base, C.WHITE, warm_mix, edge_a)
            p.setPen(QPen(edge, 2.2 if self.speaking else 1.4))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPolyline(QPolygonF([QPointF(x, y) for x, y in top]))

        # ── Framing + shared heartbeat ────────────────────────────────────────
        self._draw_core_framing(p, cx, cy, fw, warm_mix, is_muted)
        self._draw_center_core(p, cx, cy, fw * 0.10 * (0.88 + breath_val * 0.12))

    # ─────────────────────────────────────────────────────────────────────────
    def _draw_core_starfield_vortex(self, p: QPainter, cx: float, cy: float, fw: float):
        """Starfield vortex — particles spiral inward (angular speed grows near
        the core) then respawn at the rim. Each particle keeps a 6-position
        fading trail; colour brightens toward the hot centre. Framing kept."""
        glow = self._core_glow
        raw = math.sin(self._breath) * 0.5 + 0.5
        breath_val = smoothstep(raw)
        is_muted = self.muted
        warm_mix = breath_val * (0.55 if self.speaking else 0.15)
        MUTE_PRI, MUTE_ACC = "#6688aa", "#aaccee"
        base = C.PRI if not is_muted else MUTE_PRI
        acc = C.ACC if not is_muted else MUTE_ACC
        R = fw * 0.36

        p.setPen(Qt.PenStyle.NoPen)
        for vp in self._vortex_particles:
            # Fading trail — oldest first, newest brightest
            trail = vp["trail"]
            for ti, (tr, tt) in enumerate(trail):
                f = (ti + 1) / max(1, len(trail))
                tx = cx + tr * R * math.cos(tt)
                ty = cy + tr * R * math.sin(tt)
                ta = max(1, min(255, int(f * (0.25 + glow * 0.45) * 255)))
                p.setBrush(QBrush(qmix(base, acc, warm_mix, ta)))
                p.drawEllipse(QPointF(tx, ty), 0.8, 0.8)
            # Head — hotter toward centre
            x = cx + vp["r"] * R * math.cos(vp["theta"])
            y = cy + vp["r"] * R * math.sin(vp["theta"])
            near = 1.0 - vp["r"]
            ha = max(1, min(255, int((0.35 + glow * 0.6) * 255)))
            p.setBrush(QBrush(qmix(base, C.WHITE, min(1.0, near * 1.2), ha)))
            sz = 1.2 + near * 1.3
            p.drawEllipse(QPointF(x, y), sz, sz)

        # ── Framing + shared heartbeat ────────────────────────────────────────
        self._draw_core_framing(p, cx, cy, fw, warm_mix, is_muted)
        self._draw_center_core(p, cx, cy, fw * 0.10 * (0.88 + breath_val * 0.12))

    # ─────────────────────────────────────────────────────────────────────────
    def _draw_core_leaf_bloom(self, p: QPainter, cx: float, cy: float, fw: float):
        """Leaf bloom — radial flower of tear-drop petals drawn as quadratic
        bezier paths. Petal LENGTH breathes with the shared breath_val (not just
        alpha); a slow group rotation spins the whole bloom. Framing kept."""
        glow = self._core_glow
        raw = math.sin(self._breath) * 0.5 + 0.5
        breath_val = smoothstep(raw)
        is_muted = self.muted
        warm_mix = breath_val * (0.55 if self.speaking else 0.15)
        MUTE_PRI, MUTE_ACC = "#6688aa", "#aaccee"
        base = C.PRI if not is_muted else MUTE_PRI
        acc = C.ACC if not is_muted else MUTE_ACC
        R = fw * 0.34
        rot = math.radians(self._bloom_rot)

        n_petals = 8
        petal_len = R * (0.55 + breath_val * 0.35)
        petal_wid = petal_len * 0.34
        for i in range(n_petals):
            a = rot + i * 2.0 * math.pi / n_petals
            dx, dy = math.cos(a), math.sin(a)
            px, py = -dy, dx          # perpendicular
            # Tear-drop: base near centre → bulge out → tip
            path = QPainterPath()
            bx, by = cx + dx * petal_len * 0.18, cy + dy * petal_len * 0.18
            c1x, c1y = cx + dx * petal_len * 0.55 + px * petal_wid, cy + dy * petal_len * 0.55 + py * petal_wid
            c2x, c2y = cx + dx * petal_len * 0.85 - px * petal_wid * 0.4, cy + dy * petal_len * 0.85 - py * petal_wid * 0.4
            tx, ty = cx + dx * petal_len, cy + dy * petal_len
            path.moveTo(bx, by)
            path.quadTo(c1x, c1y, tx, ty)
            path.quadTo(c2x, c2y, bx, by)
            path.closeSubpath()

            fill_a = max(6, min(38, int((12 + glow * 20) * (0.6 + breath_val * 0.5))))
            fill = qmix(base, acc, warm_mix, fill_a)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(fill))
            p.drawPath(path)

            edge_a = max(20, min(130, int((36 + glow * 66))))
            edge = qmix(base, acc, warm_mix, edge_a)
            p.setPen(QPen(edge, 1.4 if self.speaking else 1.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(path)

        # ── Framing + shared heartbeat ────────────────────────────────────────
        self._draw_core_framing(p, cx, cy, fw, warm_mix, is_muted)
        self._draw_center_core(p, cx, cy, fw * 0.10 * (0.88 + breath_val * 0.12))

    # ─────────────────────────────────────────────────────────────────────────
    def _draw_core_silk_ribbon(self, p: QPainter, cx: float, cy: float, fw: float):
        """Silk ribbon — a single Lissajous figure-eight path (a=1, b=2). The
        phase advances in _step (faster while speaking); the newest points are
        buffered and drawn as a fading polyline so the ribbon has a rolling
        tail. Framing kept."""
        glow = self._core_glow
        raw = math.sin(self._breath) * 0.5 + 0.5
        breath_val = smoothstep(raw)
        is_muted = self.muted
        warm_mix = breath_val * (0.55 if self.speaking else 0.15)
        MUTE_PRI, MUTE_ACC = "#6688aa", "#aaccee"
        base = C.PRI if not is_muted else MUTE_PRI
        acc = C.ACC if not is_muted else MUTE_ACC
        R = fw * 0.32

        # Advance the Lissajous phase + append fresh points each frame
        self._silk_t += 0.055 if self.speaking else 0.028
        for _ in range(2):
            self._silk_t += 0.028
            x = cx + R * 1.0 * math.sin(1.0 * self._silk_t)
            y = cy + R * 1.0 * math.sin(2.0 * self._silk_t + 0.6)
            self._silk_points.append((x, y))
        if len(self._silk_points) > 56:
            del self._silk_points[: len(self._silk_points) - 56]

        # Fading ribbon tail — oldest faint, newest hot
        n = len(self._silk_points)
        for i in range(1, n):
            f = i / max(1, n - 1)
            ta = max(2, min(255, int((0.08 + glow * 0.30) * f * 255)))
            col = qmix(base, C.WHITE, min(1.0, f), ta)
            p.setPen(QPen(col, 1.6 if self.speaking else 1.2))
            x0, y0 = self._silk_points[i - 1]
            x1, y1 = self._silk_points[i]
            p.drawLine(QPointF(x0, y0), QPointF(x1, y1))

        # ── Framing + shared heartbeat ────────────────────────────────────────
        self._draw_core_framing(p, cx, cy, fw, warm_mix, is_muted)
        self._draw_center_core(p, cx, cy, fw * 0.10 * (0.88 + breath_val * 0.12))

    # ─────────────────────────────────────────────────────────────────────────
    def _draw_core_hex_swarm(self, p: QPainter, cx: float, cy: float, fw: float):
        """Hex swarm — hollow hexagons drifting radially in/out with per-hex
        self-rotation. Every hex fires an occasional staggered 'pulse' (larger,
        brighter, faintly filled) then settles. Framing kept."""
        glow = self._core_glow
        raw = math.sin(self._breath) * 0.5 + 0.5
        breath_val = smoothstep(raw)
        is_muted = self.muted
        warm_mix = breath_val * (0.55 if self.speaking else 0.15)
        MUTE_PRI, MUTE_ACC = "#6688aa", "#aaccee"
        base = C.PRI if not is_muted else MUTE_PRI
        acc = C.ACC if not is_muted else MUTE_ACC
        R = fw * 0.34

        for hx in self._hex_swarm:
            rad = (hx["r"] + hx["drift"] * 0.10) * R
            x = cx + rad * math.cos(hx["theta"])
            y = cy + rad * math.sin(hx["theta"])
            sz = hx["size"] * R
            pulse = hx["pulse"]
            if pulse > 0.0:
                sz *= 1.0 + pulse * 0.8
            pts = []
            for k in range(6):
                a = hx["phase"] + k * math.pi / 3.0
                pts.append(QPointF(x + sz * math.cos(a), y + sz * math.sin(a)))
            hex_path = QPainterPath()
            hex_path.addPolygon(QPolygonF(pts))
            hex_path.closeSubpath()

            ha = max(12, min(140, int((24 + glow * 56) * (0.6 + pulse * 0.9))))
            col = qmix(base, acc, warm_mix, ha)
            if pulse > 0.12:
                fill_a = max(8, min(70, int((10 + glow * 30) * pulse)))
                p.setPen(QPen(col, 1.6 if self.speaking else 1.2))
                p.setBrush(QBrush(qmix(base, acc, warm_mix, fill_a)))
            else:
                p.setPen(QPen(col, 1.1))
                p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawPath(hex_path)

        # ── Framing + shared heartbeat ────────────────────────────────────────
        self._draw_core_framing(p, cx, cy, fw, warm_mix, is_muted)
        self._draw_center_core(p, cx, cy, fw * 0.10 * (0.88 + breath_val * 0.12))

    # ─────────────────────────────────────────────────────────────────────────
    def _draw_core_waveform_orb(self, p: QPainter, cx: float, cy: float, fw: float):
        """Waveform orb — concentric latitude rings whose radius is modulated by
        a travelling sine wave r(a) = base + amp·sin(k·a + phase·t). This is the
        most voice-reactive style: amplitude AND speed jump while speaking, and
        the strokes get brighter and thicker. Framing kept."""
        glow = self._core_glow
        raw = math.sin(self._breath) * 0.5 + 0.5
        breath_val = smoothstep(raw)
        is_muted = self.muted
        warm_mix = breath_val * (0.55 if self.speaking else 0.15)
        MUTE_PRI, MUTE_ACC = "#6688aa", "#aaccee"
        base = C.PRI if not is_muted else MUTE_PRI
        acc = C.ACC if not is_muted else MUTE_ACC
        R = fw * 0.33
        spd = self._wave_phase

        n_rings = 6
        for i in range(n_rings):
            base_r = R * (0.20 + i * (0.62 / n_rings))
            amp = R * (0.035 + 0.018 * i) * (1.7 if self.speaking else 1.0)
            k = 3.0
            ring_a = max(10, min(150, int((22 + glow * 55) * (1.0 - i * 0.09))))
            col = qmix(base, acc, warm_mix, ring_a)
            pen_w = max(0.8, (1.0 if self.speaking else 0.8) * (1.0 + i * 0.12))
            p.setPen(QPen(col, pen_w))
            p.setBrush(Qt.BrushStyle.NoBrush)
            path = QPainterPath()
            steps = 48
            first = True
            for s in range(steps + 1):
                a = s / steps * 2.0 * math.pi
                rr = base_r + amp * math.sin(k * a + spd + i * 0.55)
                px = cx + rr * math.cos(a)
                py = cy + rr * math.sin(a)
                if first:
                    path.moveTo(px, py)
                    first = False
                else:
                    path.lineTo(px, py)
            path.closeSubpath()
            p.drawPath(path)

        # ── Framing + shared heartbeat ────────────────────────────────────────
        self._draw_core_framing(p, cx, cy, fw, warm_mix, is_muted)
        self._draw_center_core(p, cx, cy, fw * 0.10 * (0.88 + breath_val * 0.12))

    # ─────────────────────────────────────────────────────────────────────────
    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        W, H = self.width(), self.height()
        cx, cy = W / 2, H / 2
        fw = min(W, H)

        # ── 1) Deep space background (glassmorphism base) ────────────────────
        p.fillRect(self.rect(), qcol(C.BG))

        # Subtle vignette (radial gradient from center)
        vg = QRadialGradient(cx, cy, fw * 0.7)
        vg.setColorAt(0, qcol(C.BG, 0))
        vg.setColorAt(0.6, qcol(C.BG, 0))
        vg.setColorAt(1, qcol("#000000", 70))
        p.fillRect(self.rect(), QBrush(vg))

        # ── 2) Animated line grid (web-dashboard style, boosted visibility) ──
        grid_a = max(1, min(255, int(20 if self.speaking else 12)))
        grid_shift = (self._frame * 0.08) % 40
        p.setPen(QPen(qcol(C.PRI, grid_a), 0.5))
        for x in range(0, W, 40):
            rx = x + grid_shift
            p.drawLine(QPointF(rx, 0), QPointF(rx, H))
            if rx - 40 > 0:
                p.drawLine(QPointF(rx - 40, 0), QPointF(rx - 40, H))
        for y in range(0, H, 40):
            ry = y + grid_shift * 0.5
            p.drawLine(QPointF(0, ry), QPointF(W, ry))
            if ry - 40 > 0:
                p.drawLine(QPointF(0, ry - 40), QPointF(W, ry - 40))

        # ── 3) Ambient particles (warm gold, more visible) ─────────────────────
        for pt in self._ambient_part:
            a = max(0, min(255, int(pt[4] * 255)))
            if a > 3:
                p.setPen(Qt.PenStyle.NoPen)
                col = C.PRI if not self.muted else "#6688aa"
                p.setBrush(QBrush(qcol(col, a)))
                sz = pt[5] * 1.5
                p.drawEllipse(QPointF(pt[0], pt[1]), sz, sz)

        # ── 4) AI Core ───────────────────────────────────────────────────────
        self._draw_core(p, cx, cy, fw)

        # ── 5) Corner-bracket accents on the core viewport (web-dashboard) ────
        cb = 16.0          # bracket arm length
        cb_off = 10.0      # inset from each corner
        cb_a = max(1, min(255, int(0.6 * 255)))
        cb_col = qcol(C.BORDER_B if not self.muted else "#446688", cb_a)
        p.setPen(QPen(cb_col, 1.4))
        p.setBrush(Qt.BrushStyle.NoBrush)
        # top-left / top-right
        for x0 in (cb_off, W - cb_off - cb):
            p.drawLine(QPointF(x0, cb_off), QPointF(x0 + cb, cb_off))              # top arm
            p.drawLine(QPointF(x0, cb_off), QPointF(x0, cb_off + cb))              # left arm (tl)
            p.drawLine(QPointF(x0 + cb, cb_off), QPointF(x0 + cb, cb_off + cb))    # right arm (tr)
        # bottom-left / bottom-right
        for x0 in (cb_off, W - cb_off - cb):
            p.drawLine(QPointF(x0, H - cb_off), QPointF(x0 + cb, H - cb_off))      # bottom arm
            p.drawLine(QPointF(x0, H - cb_off), QPointF(x0, H - cb_off - cb))      # left arm (bl)
            p.drawLine(QPointF(x0 + cb, H - cb_off), QPointF(x0 + cb, H - cb_off - cb))  # right arm (br)

        # ── 6) Status text (only during active states) ───────────────────────
        show_status = self.speaking or self.state in (
            "LISTENING", "THINKING", "PROCESSING") or self.muted
        if show_status:
            sy = cy + fw * 0.42
            if self.muted:
                txt, col = "⊘  MUTED", qcol(C.MUTED_C)
            elif self.speaking:
                txt, col = "●  SPEAKING", qcol(C.ACC)
            elif self.state == "THINKING":
                sym = "◈" if (self._tick // 20) % 2 == 0 else "◇"
                txt, col = f"{sym}  THINKING", qcol(C.ACC2)
            elif self.state == "PROCESSING":
                sym = "▷" if (self._tick // 15) % 2 == 0 else "▶"
                txt, col = f"{sym}  PROCESSING", qcol(C.ACC2)
            elif self.state == "LISTENING":
                sym = "●" if (self._tick // 25) % 2 == 0 else "○"
                txt, col = f"{sym}  LISTENING", qcol(C.GREEN)
            else:
                txt, col = f"○  {self.state}", qcol(C.PRI)
            p.setPen(QPen(col, 1))
            p.setFont(QFont("Courier New", 10, QFont.Weight.Bold))
            p.drawText(QRectF(0, sy, W, 24), Qt.AlignmentFlag.AlignCenter, txt)

            # ── 7) Waveform (speaking only, web-dashboard style) ─────────────
            if self.speaking:
                wy = sy + 28
                N, bw = 48, 5
                wx0 = (W - N * bw) / 2
                wf_mid = wy + 12
                for i in range(N):
                    hgt = random.randint(2, 18)
                    alpha = max(1, min(255, int(200 * (1.0 - i / N))))
                    cl  = qcol(C.PRI, alpha) if hgt > 8 else qcol(C.PRI_DIM, alpha)
                    p.fillRect(QRectF(wx0 + i * bw, wf_mid - hgt, bw - 1, hgt), cl)
                    if i % 3 == 0:
                        p.setPen(QPen(qcol(C.ACC, alpha), 1))
                        p.drawLine(QPointF(wx0 + i * bw + bw / 2, wf_mid - hgt),
                                   QPointF(wx0 + i * bw + bw / 2, wf_mid))
        # else: idle — nothing shown, just the core and ambient particles

        # ── 8) Gesture / action confirmation flash (transient) ─────────────
        if self._flash_text and time.monotonic() < self._flash_until:
            remain  = self._flash_until - time.monotonic()
            frac    = min(1.0, remain / max(self._flash_dur, 0.001))
            alpha   = max(1, min(255, int(255 * min(1.0, frac * 2.5))))
            fy      = cy + fw * 0.42 + 42
            p.setFont(QFont("Courier New", 11, QFont.Weight.Bold))
            p.setPen(QPen(qcol(self._flash_color or C.ACC, alpha), 1))
            p.drawText(QRectF(0, fy, W, 26), Qt.AlignmentFlag.AlignCenter,
                       f"◈  {self._flash_text}")


class MetricBar(QWidget):

    def __init__(self, label: str, color: str = C.PRI, parent=None):
        super().__init__(parent)
        self._label = label
        self._color = color
        self._value = 0.0       # 0–100
        self._text  = "--"
        self.setFixedHeight(38)
        self.setMinimumWidth(80)

    def set_value(self, pct: float, text: str):
        self._value = max(0.0, min(100.0, pct))
        self._text  = text
        self.update()

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        W, H = self.width(), self.height()

        p.setBrush(QBrush(qcol(C.PANEL2)))
        p.setPen(QPen(qcol(C.BORDER_A), 1))
        p.drawRoundedRect(QRectF(1, 1, W - 2, H - 2), 4, 4)

        bar_h   = 4
        bar_y   = H - bar_h - 5
        bar_w   = W - 12
        bar_x   = 6
        fill_w  = int(bar_w * self._value / 100)

        p.setBrush(QBrush(qcol(C.BAR_BG)))
        p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(QRectF(bar_x, bar_y, bar_w, bar_h), 2, 2)

        if self._value > 85:
            bar_col = qcol(C.RED)
        elif self._value > 65:
            bar_col = qcol(C.ACC)
        else:
            bar_col = qcol(self._color)

        if fill_w > 0:
            p.setBrush(QBrush(bar_col))
            p.drawRoundedRect(QRectF(bar_x, bar_y, fill_w, bar_h), 2, 2)

        p.setFont(QFont("Courier New", 7, QFont.Weight.Bold))
        p.setPen(QPen(qcol(C.TEXT_DIM), 1))
        p.drawText(QRectF(8, 5, 50, 14), Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, self._label)

        p.setFont(QFont("Courier New", 9, QFont.Weight.Bold))
        p.setPen(QPen(bar_col if self._text != "--" else qcol(C.TEXT_DIM), 1))
        p.drawText(QRectF(0, 4, W - 6, 16), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, self._text)

class LogWidget(QTextEdit):
    _sig = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setReadOnly(True)
        self.setFont(QFont("Courier New", 9))
        self.setStyleSheet(f"""
            QTextEdit {{
                background: {C.PANEL};
                color: {C.TEXT};
                border: 1px solid {C.BORDER};
                border-radius: 4px;
                padding: 6px;
                selection-background-color: {C.PRI_GHO};
            }}
            QScrollBar:vertical {{
                background: {C.BG};
                width: 8px;
                border: none;
            }}
            QScrollBar::handle:vertical {{
                background: {C.BORDER_B};
                border-radius: 4px;
                min-height: 20px;
            }}
        """)
        self._queue: list[str] = []
        self._typing  = False
        self._text    = ""
        self._pos     = 0
        self._tag     = "sys"
        self._ai_name_lc = get_assistant_name().lower()
        self._tmr = QTimer(self)
        self._tmr.timeout.connect(self._step)
        self._sig.connect(self._enqueue)

    def append_log(self, text: str):
        self._sig.emit(text)

    def _enqueue(self, text: str):
        self._queue.append(text)
        if not self._typing:
            self._next()

    def _next(self):
        if not self._queue:
            self._typing = False
            return
        self._typing = True
        self._text   = self._queue.pop(0)
        self._pos    = 0
        tl = self._text.lower()
        _ai_pfx = f"{self._ai_name_lc}:"
        if   tl.startswith("you:"):                              self._tag = "you"
        elif tl.startswith(_ai_pfx) or tl.startswith("jarvis:"): self._tag = "ai"
        elif tl.startswith("file:"):                             self._tag = "file"
        elif "err" in tl:                                        self._tag = "err"
        else:                                                    self._tag = "sys"
        self._tmr.start(6)

    def _step(self):
        if self._pos < len(self._text):
            ch  = self._text[self._pos]
            cur = self.textCursor()
            fmt = cur.charFormat()
            col = {
                "you":  qcol(C.WHITE),
                "ai":   qcol(C.PRI),
                "err":  qcol(C.RED),
                "file": qcol(C.GREEN),
                "sys":  qcol(C.ACC2),
            }.get(self._tag, qcol(C.TEXT))
            fmt.setForeground(QBrush(col))
            cur.movePosition(cur.MoveOperation.End)
            cur.insertText(ch, fmt)
            self.setTextCursor(cur)
            self.ensureCursorVisible()
            self._pos += 1
        else:
            self._tmr.stop()
            cur = self.textCursor()
            cur.movePosition(cur.MoveOperation.End)
            cur.insertText("\n")
            self.setTextCursor(cur)
            self.ensureCursorVisible()
            QTimer.singleShot(20, self._next)

_FILE_ICONS = {
    "image":   ("🖼", "#00d4ff"), "video":   ("🎬", "#ff6b00"),
    "audio":   ("🎵", "#cc44ff"), "pdf":     ("📄", "#ff4444"),
    "word":    ("📝", "#4488ff"), "excel":   ("📊", "#44bb44"),
    "code":    ("💻", "#ffcc00"), "archive": ("📦", "#ff8844"),
    "pptx":    ("📊", "#ff6622"), "text":    ("📃", "#aaaaaa"),
    "data":    ("🔧", "#88ddff"), "unknown": ("📎", "#888888"),
}
_EXT_TO_CAT = {
    **dict.fromkeys(["jpg","jpeg","png","gif","webp","bmp","tiff","svg","ico"], "image"),
    **dict.fromkeys(["mp4","avi","mov","mkv","wmv","flv","webm","m4v"],         "video"),
    **dict.fromkeys(["mp3","wav","ogg","m4a","aac","flac","wma","opus"],        "audio"),
    **dict.fromkeys(["pdf"],                                                     "pdf"),
    **dict.fromkeys(["doc","docx"],                                              "word"),
    **dict.fromkeys(["xls","xlsx","ods"],                                        "excel"),
    **dict.fromkeys(["ppt","pptx"],                                              "pptx"),
    **dict.fromkeys(["py","js","ts","jsx","tsx","html","css","java","c","cpp",
                    "cs","go","rs","rb","php","swift","kt","sh","sql","lua"],   "code"),
    **dict.fromkeys(["zip","rar","tar","gz","7z","bz2","xz"],                   "archive"),
    **dict.fromkeys(["txt","md","rst","log"],                                    "text"),
    **dict.fromkeys(["csv","tsv","json","xml"],                                  "data"),
}

def _file_category(path: Path) -> str:
    return _EXT_TO_CAT.get(path.suffix.lower().lstrip("."), "unknown")

def _fmt_size(size: int) -> str:
    if   size < 1024:    return f"{size} B"
    elif size < 1024**2: return f"{size/1024:.1f} KB"
    elif size < 1024**3: return f"{size/1024**2:.1f} MB"
    else:                return f"{size/1024**3:.1f} GB"


class FileDropZone(QWidget):
    file_selected = pyqtSignal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAcceptDrops(True)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(100)
        self._current_file: str | None = None
        self._hovering  = False
        self._drag_over = False
        self._dash_offset = 0.0
        self._anim_tmr = QTimer(self)
        self._anim_tmr.timeout.connect(self._animate)
        self._anim_tmr.start(40)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self._canvas = _DropCanvas(self)
        layout.addWidget(self._canvas)

    def _animate(self):
        self._dash_offset = (self._dash_offset + 0.8) % 20
        self._canvas.update()

    def dragEnterEvent(self, e: QDragEnterEvent):
        if e.mimeData().hasUrls():
            e.acceptProposedAction()
            self._drag_over = True; self._canvas.update()

    def dragLeaveEvent(self, e):
        self._drag_over = False; self._canvas.update()

    def dropEvent(self, e: QDropEvent):
        self._drag_over = False
        urls = e.mimeData().urls()
        if urls:
            path = urls[0].toLocalFile()
            if Path(path).is_file():
                self._set_file(path)
        self._canvas.update()

    def mousePressEvent(self, e):
        if e.button() == Qt.MouseButton.LeftButton:
            self._browse()

    def enterEvent(self, e):
        self._hovering = True; self._canvas.update()

    def leaveEvent(self, e):
        self._hovering = False; self._canvas.update()

    def current_file(self) -> str | None:
        return self._current_file

    def clear_file(self):
        self._current_file = None; self._canvas.update()

    def _browse(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Select a file for JARVIS", str(Path.home()),
            "All Files (*.*);;"
            "Images (*.jpg *.jpeg *.png *.gif *.webp *.bmp *.svg);;"
            "Documents (*.pdf *.docx *.txt *.md *.pptx);;"
            "Data (*.csv *.xlsx *.json *.xml);;"
            "Code (*.py *.js *.ts *.html *.css *.java *.cpp *.go);;"
            "Audio (*.mp3 *.wav *.ogg *.m4a *.aac *.flac);;"
            "Video (*.mp4 *.avi *.mov *.mkv *.wmv *.webm);;"
            "Archives (*.zip *.rar *.tar *.gz *.7z)",
        )
        if path:
            self._set_file(path)

    def _set_file(self, path: str):
        self._current_file = path
        self._canvas.update()
        self.file_selected.emit(path)


class _DropCanvas(QWidget):
    def __init__(self, zone: FileDropZone):
        super().__init__(zone)
        self._z = zone

    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        z    = self._z
        W, H = self.width(), self.height()
        pad  = 6
        rect = QRectF(pad, pad, W - pad * 2, H - pad * 2)

        bg_col = qcol("#001a24" if z._drag_over else ("#001218" if z._hovering else C.PANEL))
        p.setBrush(QBrush(bg_col)); p.setPen(Qt.PenStyle.NoPen)
        p.drawRoundedRect(rect, 6, 6)

        if z._current_file:   border_col = qcol(C.GREEN, 200)
        elif z._drag_over:    border_col = qcol(C.PRI, 230)
        elif z._hovering:     border_col = qcol(C.BORDER_B, 200)
        else:                 border_col = qcol(C.BORDER, 160)

        pen = QPen(border_col, 1.5, Qt.PenStyle.DashLine)
        pen.setDashOffset(z._dash_offset)
        p.setPen(pen); p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawRoundedRect(rect, 6, 6)

        if z._current_file:   self._paint_file(p, W, H)
        elif z._drag_over:    self._paint_drag_over(p, W, H)
        else:                 self._paint_idle(p, W, H, z._hovering)

    def _paint_idle(self, p, W, H, hover):
        cx, cy = W / 2, H / 2
        col = qcol(C.PRI_DIM if not hover else C.PRI)
        p.setPen(QPen(col, 2)); p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawLine(QPointF(cx, cy - 14), QPointF(cx, cy + 4))
        p.drawLine(QPointF(cx - 8, cy - 6), QPointF(cx, cy - 14))
        p.drawLine(QPointF(cx + 8, cy - 6), QPointF(cx, cy - 14))
        p.drawLine(QPointF(cx - 14, cy + 4), QPointF(cx + 14, cy + 4))
        p.setFont(QFont("Courier New", 8))
        p.setPen(QPen(qcol(C.PRI_DIM if not hover else C.TEXT), 1))
        p.drawText(QRectF(0, cy + 8, W, 16), Qt.AlignmentFlag.AlignCenter,
                    "Drop file here  or  Click to Browse")
        p.setFont(QFont("Courier New", 7))
        p.setPen(QPen(qcol("#1a4a5a"), 1))
        p.drawText(QRectF(0, cy + 24, W, 14), Qt.AlignmentFlag.AlignCenter,
                    "Images · Video · Audio · PDF · Docs · Code · Data")

    def _paint_drag_over(self, p, W, H):
        cx, cy = W / 2, H / 2
        p.setFont(QFont("Courier New", 20))
        p.setPen(QPen(qcol(C.PRI), 1))
        p.drawText(QRectF(0, cy - 24, W, 32), Qt.AlignmentFlag.AlignCenter, "⬇")
        p.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        p.setPen(QPen(qcol(C.PRI), 1))
        p.drawText(QRectF(0, cy + 12, W, 16), Qt.AlignmentFlag.AlignCenter, "Release to load")

    def _paint_file(self, p, W, H):
        path = Path(self._z._current_file)
        cat  = _file_category(path)
        icon, icon_col = _FILE_ICONS.get(cat, _FILE_ICONS["unknown"])
        size_str = _fmt_size(path.stat().st_size)
        ext_str  = path.suffix.upper().lstrip(".") or "FILE"

        block_x, block_w = 10, 60
        p.setFont(QFont("Segoe UI Emoji", 22) if _OS == "Windows" else QFont("Arial", 22))
        p.setPen(QPen(qcol(icon_col), 1))
        p.drawText(QRectF(block_x, 0, block_w, H), Qt.AlignmentFlag.AlignCenter, icon)

        tx = block_x + block_w + 6
        tw = W - tx - 38

        p.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        p.setPen(QPen(qcol(C.WHITE), 1))
        name = path.name if len(path.name) <= 34 else path.name[:31] + "..."
        p.drawText(QRectF(tx, H * 0.18, tw, 16),
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, name)

        p.setFont(QFont("Courier New", 7))
        p.setPen(QPen(qcol(C.TEXT_DIM), 1))
        p.drawText(QRectF(tx, H * 0.18 + 18, tw, 14),
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter,
                    f"{ext_str}  ·  {size_str}")

        p.setFont(QFont("Courier New", 6))
        p.setPen(QPen(qcol("#1e5c6a"), 1))
        par = str(path.parent)
        if len(par) > 42: par = "…" + par[-41:]
        p.drawText(QRectF(tx, H * 0.18 + 34, tw, 12),
                    Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter, par)

        p.setFont(QFont("Courier New", 9, QFont.Weight.Bold))
        p.setPen(QPen(qcol(C.RED, 180), 1))
        p.drawText(QRectF(W - 34, 0, 28, H), Qt.AlignmentFlag.AlignCenter, "✕")

    def mousePressEvent(self, e):
        z = self._z
        if z._current_file and e.pos().x() > self.width() - 34:
            z.clear_file()
        else:
            z.mousePressEvent(e)


class _CameraPreview(QWidget):
    """Floating overlay that briefly shows what the camera captured."""

    _W, _H = 244, 188

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            _CameraPreview {{
                background: rgba(0, 6, 10, 242);
                border: 1px solid {C.PRI};
                border-radius: 6px;
            }}
        """)
        self.setFixedWidth(self._W)

        lay = QVBoxLayout(self)
        lay.setContentsMargins(6, 5, 6, 6)
        lay.setSpacing(4)

        hdr = QHBoxLayout()
        title = QLabel("◈  VISUAL INPUT")
        title.setFont(QFont("Courier New", 7, QFont.Weight.Bold))
        title.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        hdr.addWidget(title)
        hdr.addStretch()
        close_btn = QPushButton("✕")
        close_btn.setFixedSize(16, 16)
        close_btn.setFont(QFont("Courier New", 8))
        close_btn.setStyleSheet(
            f"color: {C.TEXT_DIM}; background: transparent; border: none;"
        )
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.clicked.connect(self.hide)
        hdr.addWidget(close_btn)
        lay.addLayout(hdr)

        self._img_lbl = QLabel()
        self._img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._img_lbl.setStyleSheet("background: transparent;")
        lay.addWidget(self._img_lbl)

        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)

        self.hide()

    def show_frame(self, img_bytes: bytes) -> None:
        px = QPixmap()
        px.loadFromData(img_bytes)
        if not px.isNull():
            max_w = self._W - 12
            scaled = px.scaled(
                max_w, 160,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            self._img_lbl.setPixmap(scaled)
            self._img_lbl.setFixedSize(scaled.width(), scaled.height())
            self.adjustSize()
        self.show()
        self.raise_()
        self._timer.start(6_000)   # auto-dismiss after 6 s


class SetupOverlay(QWidget):
    done = pyqtSignal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            SetupOverlay {{
                background: rgba(0, 6, 10, 245);
                border: 1px solid {C.BORDER_B};
                border-radius: 6px;
            }}
        """)

        detected = {"darwin": "mac", "windows": "windows"}.get(
            _OS.lower(), "linux"
        )
        self._sel_os = detected

        layout = QVBoxLayout(self)
        layout.setContentsMargins(30, 22, 30, 22)
        layout.setSpacing(8)

        def _lbl(txt, font_size=9, bold=False, color=C.PRI,
                    align=Qt.AlignmentFlag.AlignCenter):
            w = QLabel(txt)
            w.setAlignment(align)
            w.setFont(QFont("Courier New", font_size,
                            QFont.Weight.Bold if bold else QFont.Weight.Normal))
            w.setStyleSheet(f"color: {color}; background: transparent;")
            return w

        layout.addWidget(_lbl("◈  INITIALISATION REQUIRED", 13, True))
        layout.addWidget(_lbl("Configure J.A.R.V.I.S. before first boot.", 9, color=C.PRI_DIM))
        layout.addSpacing(6)

        sep = QFrame(); sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {C.BORDER};"); layout.addWidget(sep)
        layout.addSpacing(4)

        layout.addWidget(_lbl("GEMINI API KEY", 8, color=C.TEXT_DIM,
                                align=Qt.AlignmentFlag.AlignLeft))
        self._key_input = QLineEdit()
        self._key_input.setEchoMode(QLineEdit.EchoMode.Password)
        self._key_input.setPlaceholderText("AIza…")
        self._key_input.setFont(QFont("Courier New", 10))
        self._key_input.setFixedHeight(32)
        self._key_input.setStyleSheet(f"""
            QLineEdit {{
                background: #000d12; color: {C.TEXT};
                border: 1px solid {C.BORDER}; border-radius: 3px; padding: 4px 8px;
            }}
            QLineEdit:focus {{ border: 1px solid {C.PRI}; }}
        """)
        layout.addWidget(self._key_input)
        layout.addSpacing(12)

        sep2 = QFrame(); sep2.setFrameShape(QFrame.Shape.HLine)
        sep2.setStyleSheet(f"color: {C.BORDER};"); layout.addWidget(sep2)
        layout.addSpacing(4)

        layout.addWidget(_lbl("OPERATING SYSTEM", 8, color=C.TEXT_DIM,
                               align=Qt.AlignmentFlag.AlignLeft))
        det_name = {"windows": "Windows", "mac": "macOS", "linux": "Linux"}[detected]
        layout.addWidget(_lbl(f"Auto-detected: {det_name}", 8, color=C.ACC2,
                               align=Qt.AlignmentFlag.AlignLeft))

        os_row = QHBoxLayout(); os_row.setSpacing(6)
        self._os_btns: dict[str, QPushButton] = {}
        for key, label in [("windows","⊞  Windows"),("mac","  macOS"),("linux","🐧  Linux")]:
            btn = QPushButton(label)
            btn.setFont(QFont("Courier New", 9, QFont.Weight.Bold))
            btn.setFixedHeight(32)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(lambda _, k=key: self._sel(k))
            os_row.addWidget(btn)
            self._os_btns[key] = btn
        layout.addLayout(os_row)
        self._sel(detected)
        layout.addSpacing(12)

        init_btn = QPushButton("▸  INITIALISE SYSTEMS")
        init_btn.setFont(QFont("Courier New", 10, QFont.Weight.Bold))
        init_btn.setFixedHeight(36)
        init_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        init_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.PRI};
                border: 1px solid {C.PRI_DIM}; border-radius: 3px;
            }}
            QPushButton:hover {{
                background: {C.PRI_GHO}; border: 1px solid {C.PRI};
            }}
        """)
        init_btn.clicked.connect(self._submit)
        layout.addWidget(init_btn)

    def _sel(self, key: str):
        self._sel_os = key
        pal = {"windows":(C.PRI,"#001a22"),"mac":(C.ACC2,"#1a1400"),"linux":(C.GREEN,"#001a0d")}
        for k, btn in self._os_btns.items():
            if k == key:
                fg, bg = pal[k]
                btn.setStyleSheet(f"""
                    QPushButton {{
                        background: {fg}; color: {bg};
                        border: none; border-radius: 3px; font-weight: bold;
                    }}
                """)
            else:
                btn.setStyleSheet(f"""
                    QPushButton {{
                        background: #000d12; color: {C.TEXT_DIM};
                        border: 1px solid {C.BORDER}; border-radius: 3px;
                    }}
                    QPushButton:hover {{ color: {C.TEXT}; border: 1px solid {C.BORDER_B}; }}
                """)

    def _submit(self):
        key = self._key_input.text().strip()
        if not key:
            self._key_input.setStyleSheet(
                self._key_input.styleSheet() +
                f" QLineEdit {{ border: 1px solid {C.RED}; }}"
            )
            return
        self.done.emit(key, self._sel_os)


class HueWheel(QWidget):
    """
    Dairesel renk seçici. Kullanıcı tutamacı (küçük beyaz daire) çarkın
    çevresinde sürükleyerek TÜM renk tonları arasından seçim yapar.
    Merkezdeki dolu daire seçilen rengin canlı önizlemesidir.
    """

    hue_picked    = pyqtSignal(str)   # sürükleme sırasında (canlı)
    hue_committed = pyqtSignal(str)   # tutamaç bırakıldığında

    _RING = 16   # halka kalınlığı (px)

    def __init__(self, initial_hex: str = DEFAULT_UI_COLOR, parent=None):
        super().__init__(parent)
        self.setFixedSize(148, 148)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self._hue  = 0.53
        self._drag = False
        self.set_color(initial_hex)

    # ── API ──────────────────────────────────────────────────────────────────
    def color(self) -> str:
        return QColor.fromHsvF(self._hue, 1.0, 1.0).name()

    def set_color(self, hex_str: str):
        c = QColor((hex_str or "").strip())
        if c.isValid() and c.hsvHueF() >= 0:
            self._hue = c.hsvHueF()
            self.update()

    # ── geometri yardımcıları ────────────────────────────────────────────────
    def _ring_rect(self) -> QRectF:
        m = self._RING / 2 + 3
        return QRectF(self.rect()).adjusted(m, m, -m, -m)

    def _hue_from_pos(self, pos: QPointF) -> float:
        c  = QRectF(self.rect()).center()
        dx = pos.x() - c.x()
        dy = c.y() - pos.y()          # ekran y'si aşağı — matematiksel eksene çevir
        ang = math.atan2(dy, dx)      # [-π, π], saat yönünün tersi
        return (ang / (2 * math.pi)) % 1.0

    # ── çizim ────────────────────────────────────────────────────────────────
    def paintEvent(self, _):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect   = self._ring_rect()
        center = rect.center()

        grad = QConicalGradient(center, 0)
        for i in range(0, 361, 20):
            grad.setColorAt(i / 360.0, QColor.fromHsvF((i % 360) / 360.0, 1.0, 1.0))
        p.setPen(QPen(QBrush(grad), self._RING))
        p.setBrush(Qt.BrushStyle.NoBrush)
        p.drawEllipse(rect)

        # merkez önizleme dairesi
        preview = QColor.fromHsvF(self._hue, 1.0, 1.0)
        inner   = rect.adjusted(30, 30, -30, -30)
        p.setPen(QPen(qcol(C.BORDER_B), 1))
        p.setBrush(QBrush(preview))
        p.drawEllipse(inner)

        # sürüklenen tutamaç
        r   = rect.width() / 2
        ang = self._hue * 2 * math.pi
        hx  = center.x() + r * math.cos(ang)
        hy  = center.y() - r * math.sin(ang)
        p.setPen(QPen(QColor("#00060a"), 2))
        p.setBrush(QBrush(QColor("#ffffff")))
        p.drawEllipse(QPointF(hx, hy), 7.5, 7.5)

    # ── fare ─────────────────────────────────────────────────────────────────
    def mousePressEvent(self, e):
        self._drag = True
        self._hue  = self._hue_from_pos(e.position())
        self.update()
        self.hue_picked.emit(self.color())

    def mouseMoveEvent(self, e):
        if self._drag:
            self._hue = self._hue_from_pos(e.position())
            self.update()
            self.hue_picked.emit(self.color())

    def mouseReleaseEvent(self, e):
        if self._drag:
            self._drag = False
            self.hue_committed.emit(self.color())


class _ThemeDot(QPushButton):
    """28×28 theme-preset dot that paints a small single-colour icon on top of
    the coloured circle so each core style is distinguishable by shape before
    clicking. Icon is drawn with QPainter primitives (no external assets)."""

    def __init__(self, core_style: str, parent=None):
        super().__init__(parent)
        self._core_style = core_style
        self.setFixedSize(28, 28)
        self.setCursor(Qt.CursorShape.PointingHandCursor)

    def paintEvent(self, e):
        super().paintEvent(e)  # stylesheet paints the coloured circle dot
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        ic = QColor(255, 255, 255, 230)
        cx, cy = 14.0, 14.0
        style = self._core_style
        if style == "particle_sphere":
            # scattered micro-cluster of dots (all within ~4px of centre — no eye/mouth symmetry)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(ic))
            for dx, dy, r in ((-0.3, -0.2, 1.8), (3.1, -1.9, 0.9), (-2.6, 2.3, 1.0),
                              (2.4, 1.8, 1.1), (-2.2, -1.6, 0.9), (1.6, 3.0, 0.7)):
                p.drawEllipse(QPointF(cx + dx, cy + dy), r, r)
        elif style == "digital_globe":
            # globe: circle + single curved meridian arc (longitude curvature, no horizontal band)
            p.setPen(QPen(ic, 1.3))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QRectF(8.5, 8.5, 11, 11))
            p.drawArc(QRectF(11.0, 8.5, 6.0, 11.0), 90 * 16, -180 * 16)
        elif style == "neural_burst":
            # starburst: six radiating lines
            p.setPen(QPen(ic, 1.3))
            p.setBrush(Qt.BrushStyle.NoBrush)
            for i in range(6):
                a = math.pi * i / 3
                p.drawLine(QPointF(cx, cy),
                           QPointF(cx + 6.0 * math.cos(a), cy + 6.0 * math.sin(a)))
        elif style == "orbital_rings":
            # three nested tilted ellipses (perspective rings) + a planet dot
            p.setPen(QPen(ic, 1.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            for rx, ry in ((9.5, 9.5), (7.0, 4.4), (5.0, 1.8)):
                p.drawEllipse(QRectF(cx - rx, cy - ry, rx * 2, ry * 2))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(ic))
            p.drawEllipse(QPointF(cx + 6.6, cy + 6.6), 1.6, 1.6)
        elif style == "wireframe_lattice":
            # wireframe globe grid — nested longitude/latitude ellipses (crosshatch)
            p.setPen(QPen(ic, 1.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            for rx in (6.2, 3.2, 1.3):
                p.drawEllipse(QRectF(cx - rx, 8.0, rx * 2, 12.0))
            for ry in (6.2, 3.2, 1.3):
                p.drawEllipse(QRectF(8.0, cy - ry, 12.0, ry * 2))
        elif style == "pulse_grid":
            # bullseye: three concentric dots of increasing size
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(ic))
            for r in (1.3, 2.6, 4.3):
                p.drawEllipse(QPointF(cx, cy), r, r)
        elif style == "global_track":
            # dotted globe outline + 3 asymmetric flight dots (no face symmetry)
            dp = QPen(ic, 1.2)
            dp.setDashPattern([1, 3])
            p.setPen(dp)
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QRectF(8.0, 8.0, 12.0, 12.0))
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(ic))
            for dx, dy, r in ((-2.5, -1.2, 1.1), (2.8, 1.6, 1.4), (0.2, 2.4, 0.8)):
                p.drawEllipse(QPointF(cx + dx, cy + dy), r, r)
        elif style == "aurora_veil":
            # three horizontal sine ribbons
            p.setPen(QPen(ic, 1.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            for row, ph in enumerate((-1.2, 0.0, 1.4)):
                path = QPainterPath()
                for s in range(7):
                    x = 7.0 + s * 14.0 / 6.0
                    y = 14.0 + row * 1.4 + 2.0 * math.sin(s * 1.1 + ph)
                    if s == 0:
                        path.moveTo(x, y)
                    else:
                        path.lineTo(x, y)
                p.drawPath(path)
        elif style == "starfield_vortex":
            # small spiral of dots, denser toward centre
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QBrush(ic))
            for i in range(7):
                a = i * 2.4
                r = 0.8 + i * 1.05
                rr = max(0.6, 1.4 - i * 0.15)
                p.drawEllipse(QPointF(cx + r * math.cos(a), cy + r * math.sin(a)), rr, rr)
        elif style == "leaf_bloom":
            # 4-petal flower outline
            p.setPen(QPen(ic, 1.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            for i in range(4):
                a = math.pi * i / 2.0 + math.pi / 4.0
                p.drawEllipse(QPointF(cx + 4.6 * math.cos(a), cy + 4.6 * math.sin(a)), 2.3, 1.3)
            p.setPen(QPen(ic, 1.0))
            p.drawEllipse(QPointF(cx, cy), 0.9, 0.9)
        elif style == "silk_ribbon":
            # infinity / figure-eight
            p.setPen(QPen(ic, 1.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawEllipse(QPointF(cx - 2.9, cy), 3.2, 1.9)
            p.drawEllipse(QPointF(cx + 2.9, cy), 3.2, 1.9)
        elif style == "hex_swarm":
            # three hollow hexagons clustered off-centre
            p.setPen(QPen(ic, 1.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            for ox, oy, s in ((10.5, 9.5, 3.0), (16.5, 14.5, 4.2), (10.0, 18.0, 2.4)):
                pts = []
                for k in range(6):
                    a = k * math.pi / 3.0 + 0.3
                    pts.append(QPointF(ox + s * math.cos(a), oy + s * math.sin(a)))
                p.drawPolygon(QPolygonF(pts))
        elif style == "waveform_orb":
            # two concentric wavy rings
            p.setPen(QPen(ic, 1.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            for rr, ph in ((5.6, 0.0), (3.3, 2.2)):
                path = QPainterPath()
                for s in range(13):
                    a = s * math.pi / 6.0
                    r = rr + 1.0 * math.sin(3.0 * a + ph)
                    x = cx + r * math.cos(a)
                    y = cy + r * math.sin(a)
                    if s == 0:
                        path.moveTo(x, y)
                    else:
                        path.lineTo(x, y)
                path.closeSubpath()
                p.drawPath(path)
        elif style == "mark_xxxix":
            # concentric rings + three radial spokes + scan arc (MARK XXX) 
            p.setPen(QPen(ic, 1.0))
            p.setBrush(Qt.BrushStyle.NoBrush)
            for rr in (5.6, 3.6, 1.8):
                p.drawEllipse(QRectF(cx - rr, cy - rr, rr * 2, rr * 2))
            for i in range(3):
                a = math.pi * i / 3.0 + 0.9
                p.drawLine(QPointF(cx, cy),
                           QPointF(cx + 6.5 * math.cos(a), cy + 6.5 * math.sin(a)))
            p.drawArc(QRectF(cx - 6.5, cy - 6.5, 13, 13), 20 * 16, 120 * 16)
        else:
            # synaptic_bloom: branching lines
            p.setPen(QPen(ic, 1.3))
            p.setBrush(Qt.BrushStyle.NoBrush)
            p.drawLine(QPointF(8, 18), QPointF(13.5, 13.5))
            p.drawLine(QPointF(13.5, 13.5), QPointF(20, 8))
            p.drawLine(QPointF(13.5, 13.5), QPointF(18.5, 16))
            p.drawLine(QPointF(11, 15.5), QPointF(9.5, 12.5))
        p.end()


class CustomizeOverlay(QWidget):
    """Floating overlay — assistant name, user name, UI colour, themes and
    the "AI Providers" section (single settings surface for app-level config)."""

    saved = pyqtSignal(str, str, str)   # assistant_name, user_name, ui_color
    _OW, _OH = 520, 620

    def __init__(self, assistant_name="", user_name="",
                 ui_color=DEFAULT_UI_COLOR, parent=None):
        if not assistant_name:
            assistant_name = get_assistant_name()
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            CustomizeOverlay {{
                background: rgba(0, 6, 10, 245);
                border: 1px solid {C.BORDER_B};
                border-radius: 6px;
            }}
        """)
        _root = QVBoxLayout(self)
        _root.setContentsMargins(0, 0, 0, 0)
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet(f"""
            QScrollArea {{ background: transparent; border: none; }}
            QScrollBar:vertical {{ width: 5px; background: transparent; }}
            QScrollBar::handle:vertical {{ background: {C.BORDER_B};
                border-radius: 2px; min-height: 20px; }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
        """)
        _content = QWidget()
        _content.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(_content)
        lay.setContentsMargins(24, 18, 24, 18)
        lay.setSpacing(8)
        self._scroll.setWidget(_content)
        _root.addWidget(self._scroll)

        def _lbl(txt, fs=9, bold=False, color=C.PRI, align=Qt.AlignmentFlag.AlignCenter):
            w = QLabel(txt); w.setAlignment(align)
            w.setFont(QFont("Courier New", fs,
                            QFont.Weight.Bold if bold else QFont.Weight.Normal))
            w.setStyleSheet(f"color: {color}; background: transparent;")
            return w

        _fs = (f"QLineEdit {{ background: #000d12; color: {C.TEXT}; "
               f"border: 1px solid {C.BORDER}; border-radius: 3px; padding: 4px 8px; }}"
               f"QLineEdit:focus {{ border: 1px solid {C.PRI}; }}")

        lay.addWidget(_lbl("⚙  CUSTOMISE ASSISTANT", 12, True))
        sep = QFrame(); sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {C.BORDER}; margin: 2px 0;")
        lay.addWidget(sep)

        lay.addWidget(_lbl("ASSISTANT NAME", 8, color=C.TEXT_DIM,
                            align=Qt.AlignmentFlag.AlignLeft))
        self._name_input = QLineEdit(assistant_name)
        self._name_input.setFont(QFont("Courier New", 10))
        self._name_input.setFixedHeight(32)
        self._name_input.setStyleSheet(_fs)
        lay.addWidget(self._name_input)

        lay.addSpacing(4)
        lay.addWidget(_lbl("YOUR NAME  (leave blank for default sir / efendim)", 8,
                            color=C.TEXT_DIM, align=Qt.AlignmentFlag.AlignLeft))
        self._user_input = QLineEdit(user_name)
        self._user_input.setPlaceholderText("e.g.  Tony   (leave blank for auto)")
        self._user_input.setFont(QFont("Courier New", 10))
        self._user_input.setFixedHeight(32)
        self._user_input.setStyleSheet(_fs)
        lay.addWidget(self._user_input)

        # ── UI colour — renk çarkı ───────────────────────────────────────────
        lay.addSpacing(4)
        clr_hdr = QHBoxLayout()
        clr_hdr.addWidget(_lbl("ACCENT COLOR", 8,
                               color=C.TEXT_DIM, align=Qt.AlignmentFlag.AlignLeft))
        clr_hdr.addStretch()
        df_btn = QPushButton("DEFAULT")
        df_btn.setFixedSize(64, 20)
        df_btn.setFont(QFont("Courier New", 7, QFont.Weight.Bold))
        df_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        df_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER}; border-radius: 3px;
            }}
            QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}
        """)
        df_btn.clicked.connect(lambda: self._set_color(DEFAULT_UI_COLOR))
        clr_hdr.addWidget(df_btn)
        lay.addLayout(clr_hdr)
        lay.addWidget(_lbl("(color only — does not change shape)", 6,
                           color=C.TEXT_DIM, align=Qt.AlignmentFlag.AlignLeft))

        self._initial_color = (ui_color or DEFAULT_UI_COLOR).strip().lower()
        self._sel_color     = self._initial_color
        self.on_preview     = None   # callable(hex) — canlı önizleme; MainWindow bağlar

        self._wheel = HueWheel(self._sel_color)
        wheel_row = QHBoxLayout()
        wheel_row.addStretch(); wheel_row.addWidget(self._wheel); wheel_row.addStretch()
        lay.addLayout(wheel_row)
        self._wheel.hue_picked.connect(self._on_wheel_pick)
        self._wheel.hue_committed.connect(self._on_wheel_commit)

        self._hex_input = QLineEdit(self._sel_color)
        self._hex_input.setPlaceholderText("#00d4ff   (custom hex colour)")
        self._hex_input.setFont(QFont("Courier New", 10))
        self._hex_input.setFixedHeight(28)
        self._hex_input.setStyleSheet(_fs)
        self._hex_input.textEdited.connect(self._on_hex_edited)
        lay.addWidget(self._hex_input)

        # ── Theme presets ──────────────────────────────────────────────────────
        lay.addSpacing(4)
        lay.addWidget(_lbl("HOLO THEME  (changes shape + colors)", 8,
                           color=C.TEXT_DIM, align=Qt.AlignmentFlag.AlignLeft))
        theme_row = QHBoxLayout(); theme_row.setSpacing(4)
        theme_row.addStretch()
        self._theme_btns: dict[str, QPushButton] = {}
        from config.themes import THEMES as _THEMES, theme_manager as _tm
        _current_theme = _tm.current.name if _tm.current else ""
        for tkey, tval in _THEMES.items():
            cs = getattr(tval, "core_style", "particle_sphere")
            btn = _ThemeDot(cs)
            btn.setToolTip(tval.label)
            btn.setProperty("theme_key", tkey)
            btn.installEventFilter(self)
            # Colour dot + QPainter-drawn core-style icon (shape, not text glyph)
            c = tval.primary
            border_c = "#ffffff" if tkey == _current_theme else tval.border
            btn.setStyleSheet(f"""
                QPushButton {{
                    background: {c}; border: 2px solid {border_c};
                    border-radius: 14px;
                }}
                QPushButton:hover {{ border-color: {tval.text}; }}
            """)
            btn.clicked.connect(lambda checked, k=tkey: self._apply_theme(k))
            theme_row.addWidget(btn)
            self._theme_btns[tkey] = btn
        theme_row.addStretch()
        lay.addLayout(theme_row)

        # Live theme-name readout (hover shows candidate, empty shows active)
        self._theme_name_lbl = _lbl(
            _tm.current.label if _tm.current else "—",
            7, color=C.TEXT_MED, align=Qt.AlignmentFlag.AlignCenter,
        )
        lay.addWidget(self._theme_name_lbl)

        lay.addSpacing(6)
        btn_row = QHBoxLayout(); btn_row.setSpacing(8)

        save_btn = QPushButton("▸  APPLY CHANGES")
        save_btn.setFixedHeight(34)
        save_btn.setFont(QFont("Courier New", 9, QFont.Weight.Bold))
        save_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        save_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.PRI};
                border: 1px solid {C.PRI_DIM}; border-radius: 3px;
            }}
            QPushButton:hover {{ background: {C.PRI_GHO}; border: 1px solid {C.PRI}; }}
        """)
        save_btn.clicked.connect(self._save)
        btn_row.addWidget(save_btn)

        cancel_btn = QPushButton("CANCEL")
        cancel_btn.setFixedHeight(34)
        cancel_btn.setFont(QFont("Courier New", 9))
        cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER}; border-radius: 3px;
            }}
            QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}
        """)
        cancel_btn.clicked.connect(self._cancel)
        btn_row.addWidget(cancel_btn)
        lay.addLayout(btn_row)

        # ── AI Providers section (single settings surface) ──────────────────
        lay.addSpacing(8)
        from ui_providers import ProvidersSection
        self._providers_section = ProvidersSection()
        lay.addWidget(self._providers_section)

    # ── renk akışı ───────────────────────────────────────────────────────────
    def _set_color(self, hx: str, update_wheel: bool = True, preview: bool = True):
        """Seçili rengi günceller; hex kutusu + çark senkron kalır, tema canlı önizlenir."""
        self._sel_color = hx.strip().lower()
        self._hex_input.blockSignals(True)
        self._hex_input.setText(self._sel_color)
        self._hex_input.blockSignals(False)
        if update_wheel:
            self._wheel.set_color(self._sel_color)
        if preview and self.on_preview:
            self.on_preview(self._sel_color)

    def _on_wheel_pick(self, hx: str):
        # Sürükleme sırasında: hex kutusunu güncelle, temayı henüz uygulama
        self._sel_color = hx
        self._hex_input.blockSignals(True)
        self._hex_input.setText(hx)
        self._hex_input.blockSignals(False)

    def _on_wheel_commit(self, hx: str):
        # Tutamaç bırakıldı → tüm arayüzü canlı önizle
        self._set_color(hx, update_wheel=False)

    def _on_hex_edited(self, text: str):
        t = text.strip().lower()
        if t.startswith("#") and len(t) == 7:
            try:
                int(t[1:], 16)
            except ValueError:
                return
            self._set_color(t, update_wheel=True, preview=True)

    def _cancel(self):
        if self.on_preview and self._sel_color != self._initial_color:
            self.on_preview(self._initial_color)
        self.hide()

    def _apply_theme(self, theme_key: str):
        from config.themes import THEMES as _THEMES, theme_manager as _tm
        if not _tm.apply(theme_key):
            return
        logger.info("Theme preset applied: %s (core_style=%s)", theme_key, _tm.current.core_style)
        for k, btn in self._theme_btns.items():
            tv = _THEMES.get(k)
            if tv:
                bcol = "#ffffff" if k == theme_key else tv.border
                btn.setStyleSheet(f"""
                    QPushButton {{
                        background: {tv.primary}; border: 2px solid {bcol};
                        border-radius: 14px;
                    }}
                    QPushButton:hover {{ border-color: {tv.text}; }}
                """)
        self._persist_theme(theme_key)
        self._update_theme_name_label()
        hud = self.window().findChild(HudCanvas)
        if hud is not None:
            hud.update()

    def _persist_theme(self, theme_key: str):
        """Persist the chosen theme into api_keys.json (the config source
        _read_full_config() reads from) so it survives restarts."""
        try:
            data = _read_full_config()
            data["theme"] = theme_key
            API_FILE.write_text(json.dumps(data, indent=4), encoding="utf-8")
        except Exception:
            pass

    def _update_theme_name_label(self):
        from config.themes import theme_manager as _tm
        self._theme_name_lbl.setText(_tm.current.label if _tm.current else "—")

    def eventFilter(self, obj, ev):
        if isinstance(obj, QPushButton) and obj.property("theme_key") is not None:
            if ev.type() == QEvent.Type.Enter:
                from config.themes import THEMES as _THEMES
                key = obj.property("theme_key")
                if key in _THEMES:
                    self._theme_name_lbl.setText(_THEMES[key].label)
            elif ev.type() == QEvent.Type.Leave:
                self._update_theme_name_label()
        return super().eventFilter(obj, ev)

    def _save(self):
        name = self._name_input.text().strip() or get_assistant_name()
        user = self._user_input.text().strip()
        self.saved.emit(name, user, self._sel_color or DEFAULT_UI_COLOR)
        self.hide()


class SettingsOverlay(QWidget):
    """Floating HUD settings panel — voice, LLM provider, AI keys, appearance
    and system settings.

    AppConfig-backed fields (wake word, barge-in, TTS, appearance, news order,
    degraded start) are written through AppConfig.update()/save() (config.yaml).
    AI provider selection + per-provider keys are written through the shared
    core.provider_config singleton (config/providers.json) — the same object
    AIRouter reads on every call, so routing changes apply to already-running
    subsystems without a restart.  Nothing is applied live: edits take effect
    only on "SAVE & APPLY" (Cancel discards everything).
    """

    applied = pyqtSignal()
    _OW, _OH = 560, 780

    _TTS_ENGINES = (
        ("edgetts",    "EdgeTTS — Microsoft (free, needs internet)"),
        ("kokoro",     "Kokoro — offline neural (~330 MB)"),
        ("elevenlabs", "ElevenLabs — cloud (API key required)"),
    )

    def __init__(self, config=None, parent=None):
        from core.config import AppConfig, DEFAULT_NEWS_SOURCES
        from core.provider_config import config as provider_config
        from core.provider_registry import get_provider_meta, get_registered_providers
        self._config = config or AppConfig.load()
        self._provider_config = provider_config
        self._provider_config.load()   # merge providers.json defaults into memory
        self._providers = get_registered_providers()
        self._news_defaults = list(DEFAULT_NEWS_SOURCES)
        self._sel_theme = ""
        self._initial_theme = (self._config.theme or "").strip() or "midnight_calm"
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            SettingsOverlay {{
                background: rgba(0, 6, 10, 245);
                border: 1px solid {C.BORDER_B};
                border-radius: 6px;
            }}
        """)
        _root = QVBoxLayout(self)
        _root.setContentsMargins(0, 0, 0, 0)
        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._scroll.setStyleSheet(f"""
            QScrollArea {{ background: transparent; border: none; }}
            QScrollBar:vertical {{ width: 5px; background: transparent; }}
            QScrollBar::handle:vertical {{ background: {C.BORDER_B};
                border-radius: 2px; min-height: 20px; }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
        """)
        _content = QWidget()
        _content.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(_content)
        lay.setContentsMargins(24, 18, 24, 18)
        lay.setSpacing(8)
        self._scroll.setWidget(_content)
        _root.addWidget(self._scroll)

        def _lbl(txt, fs=9, bold=False, color=C.PRI, align=Qt.AlignmentFlag.AlignCenter):
            w = QLabel(txt); w.setAlignment(align)
            w.setFont(QFont("Courier New", fs,
                            QFont.Weight.Bold if bold else QFont.Weight.Normal))
            w.setStyleSheet(f"color: {color}; background: transparent;")
            return w

        _fs = (f"QLineEdit {{ background: #000d12; color: {C.TEXT}; "
               f"border: 1px solid {C.BORDER}; border-radius: 3px; padding: 4px 8px; }}"
               f"QLineEdit:focus {{ border: 1px solid {C.PRI}; }}")

        def _sep():
            s = QFrame(); s.setFrameShape(QFrame.Shape.HLine)
            s.setStyleSheet(f"color: {C.BORDER}; margin: 2px 0;")
            return s

        def _sec_header(txt):
            return _lbl(txt, 8, True, C.TEXT_MED, Qt.AlignmentFlag.AlignLeft)

        def _checkbox():
            cb = QCheckBox()
            cb.setFont(QFont("Courier New", 9))
            cb.setCursor(Qt.CursorShape.PointingHandCursor)
            cb.setStyleSheet(f"""
                QCheckBox {{ color: {C.TEXT}; spacing: 7px; }}
                QCheckBox::indicator {{
                    width: 14px; height: 14px;
                    border: 1px solid {C.BORDER_B}; border-radius: 3px;
                    background: #000d12;
                }}
                QCheckBox::indicator:checked {{
                    background: {C.PRI}; border-color: {C.PRI};
                }}
            """)
            return cb

        def _combo():
            cb = QComboBox()
            cb.setFont(QFont("Courier New", 9))
            cb.setCursor(Qt.CursorShape.PointingHandCursor)
            cb.setStyleSheet(f"""
                QComboBox {{
                    background: #000d12; color: {C.TEXT};
                    border: 1px solid {C.BORDER}; border-radius: 3px;
                    padding: 4px 8px;
                }}
                QComboBox:focus {{ border: 1px solid {C.PRI}; }}
                QComboBox::drop-down {{ border: none; width: 22px; }}
                QComboBox::down-arrow {{
                    image: none; border-left: 4px solid transparent;
                    border-right: 4px solid transparent;
                    border-top: 5px solid {C.PRI_DIM};
                    margin-right: 8px;
                }}
                QComboBox QAbstractItemView {{
                    background: #0a0c12; color: {C.TEXT};
                    border: 1px solid {C.BORDER_B};
                    selection-background-color: {C.PRI_GHO};
                    selection-color: {C.PRI};
                    outline: none;
                }}
            """)
            return cb

        _slider_css = f"""
            QSlider::groove:horizontal {{ height: 4px; background: {C.BORDER};
                border-radius: 2px; }}
            QSlider::sub-page:horizontal {{ background: {C.PRI_DIM};
                border-radius: 2px; }}
            QSlider::handle:horizontal {{
                width: 13px; height: 13px; margin: -5px 0;
                border-radius: 7px; background: {C.PRI};
            }}
        """

        def _small_btn(txt, slot, w=58, h=24, color=C.TEXT_MED):
            b = QPushButton(txt)
            b.setFixedSize(w, h)
            b.setFont(QFont("Courier New", 7))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setStyleSheet(f"""
                QPushButton {{
                    background: transparent; color: {color};
                    border: 1px solid {C.BORDER}; border-radius: 3px;
                }}
                QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}
            """)
            b.clicked.connect(slot)
            return b

        lay.addWidget(_lbl("☰  HUD SETTINGS", 12, True))
        lay.addWidget(_sep())

        # ── Wake word ───────────────────────────────────────────────────────
        lay.addWidget(_sec_header("WAKE WORD"))
        self._wake_cb = _checkbox()
        self._wake_cb.setText("ENABLE WAKE WORD")
        self._wake_cb.setChecked(self._config.is_wake_word_enabled())
        lay.addWidget(self._wake_cb)

        self._wake_fields = QWidget()
        _wf = QVBoxLayout(self._wake_fields)
        _wf.setContentsMargins(0, 0, 0, 0)
        _wf.setSpacing(6)

        self._wake_input = QLineEdit(self._config.get_wake_word())
        self._wake_input.setPlaceholderText("e.g.  mark, computer, hey jarvis")
        self._wake_input.setFont(QFont("Courier New", 10))
        self._wake_input.setFixedHeight(30)
        self._wake_input.setStyleSheet(_fs)
        _wf.addWidget(self._wake_input)

        sens_row = QHBoxLayout(); sens_row.setSpacing(6)
        sens_row.addWidget(_lbl("SENSITIVITY", 7, color=C.TEXT_DIM,
                                align=Qt.AlignmentFlag.AlignLeft))
        sens_row.addStretch()
        self._sens_val = _lbl("", 7, True, C.PRI, Qt.AlignmentFlag.AlignRight)
        sens_row.addWidget(self._sens_val)
        _wf.addLayout(sens_row)

        self._sens_slider = QSlider(Qt.Orientation.Horizontal)
        self._sens_slider.setRange(0, 100)
        sens = self._config.get_wake_sensitivity()
        self._sens_slider.setValue(max(0, min(100, int(round(sens * 100)))))
        self._sens_slider.setStyleSheet(_slider_css)
        self._sens_slider.valueChanged.connect(self._on_sens_changed)
        _wf.addWidget(self._sens_slider)
        _wf.addWidget(_lbl("(higher = more sensitive)", 6, color=C.TEXT_DIM,
                           align=Qt.AlignmentFlag.AlignLeft))

        lay.addWidget(self._wake_fields)
        self._wake_cb.toggled.connect(self._wake_fields.setEnabled)
        self._on_sens_changed(self._sens_slider.value())

        # ── Barge-in ────────────────────────────────────────────────────────
        lay.addSpacing(4)
        lay.addWidget(_sec_header("BARGE-IN"))
        self._barge_cb = _checkbox()
        self._barge_cb.setText("INTERRUPT WHILE SPEAKING")
        self._barge_cb.setChecked(self._config.is_barge_in_enabled())
        lay.addWidget(self._barge_cb)

        self._barge_fields = QWidget()
        _bf = QVBoxLayout(self._barge_fields)
        _bf.setContentsMargins(0, 0, 0, 0)
        _bf.setSpacing(6)
        db_row = QHBoxLayout(); db_row.setSpacing(6)
        db_row.addWidget(_lbl("VAD DEBOUNCE", 7, color=C.TEXT_DIM,
                              align=Qt.AlignmentFlag.AlignLeft))
        db_row.addStretch()
        self._debounce_spin = QSpinBox()
        self._debounce_spin.setRange(50, 2000)
        self._debounce_spin.setSingleStep(50)
        self._debounce_spin.setSuffix(" ms")
        self._debounce_spin.setValue(self._config.get_barge_in_debounce())
        self._debounce_spin.setFont(QFont("Courier New", 9))
        self._debounce_spin.setFixedWidth(110)
        self._debounce_spin.setStyleSheet(f"""
            QSpinBox {{
                background: #000d12; color: {C.TEXT};
                border: 1px solid {C.BORDER}; border-radius: 3px; padding: 3px 6px;
            }}
            QSpinBox:focus {{ border: 1px solid {C.PRI}; }}
        """)
        db_row.addWidget(self._debounce_spin)
        _bf.addLayout(db_row)
        lay.addWidget(self._barge_fields)
        self._barge_cb.toggled.connect(self._barge_fields.setEnabled)

        # ── Text-to-speech ──────────────────────────────────────────────────
        lay.addSpacing(4)
        lay.addWidget(_sec_header("TEXT-TO-SPEECH"))
        self._tts_combo = _combo()
        for _val, _txt in self._TTS_ENGINES:
            self._tts_combo.addItem(_txt, _val)
        _idx = self._tts_combo.findData((self._config.tts_engine or "edgetts").lower())
        self._tts_combo.setCurrentIndex(max(0, _idx))
        lay.addWidget(self._tts_combo)

        vrow = QHBoxLayout(); vrow.setSpacing(6)
        vrow.addWidget(_lbl("VOICE", 7, color=C.TEXT_DIM,
                            align=Qt.AlignmentFlag.AlignLeft))
        vrow.addStretch()
        self._voice_input = QLineEdit(self._config.tts_voice or "en-US-GuyNeural")
        self._voice_input.setPlaceholderText("e.g.  en-US-GuyNeural")
        self._voice_input.setFont(QFont("Courier New", 10))
        self._voice_input.setFixedHeight(28)
        self._voice_input.setFixedWidth(190)
        self._voice_input.setStyleSheet(_fs)
        vrow.addWidget(self._voice_input)
        lay.addLayout(vrow)

        spd_row = QHBoxLayout(); spd_row.setSpacing(6)
        spd_row.addWidget(_lbl("SPEED", 7, color=C.TEXT_DIM,
                               align=Qt.AlignmentFlag.AlignLeft))
        spd_row.addStretch()
        self._speed_spin = QDoubleSpinBox()
        self._speed_spin.setRange(0.5, 2.0)
        self._speed_spin.setSingleStep(0.05)
        self._speed_spin.setDecimals(2)
        self._speed_spin.setSuffix("×")
        self._speed_spin.setValue(float(getattr(self._config, "tts_speed", 1.0) or 1.0))
        self._speed_spin.setFont(QFont("Courier New", 9))
        self._speed_spin.setFixedWidth(110)
        self._speed_spin.setStyleSheet(f"""
            QDoubleSpinBox {{
                background: #000d12; color: {C.TEXT};
                border: 1px solid {C.BORDER}; border-radius: 3px; padding: 3px 6px;
            }}
            QDoubleSpinBox:focus {{ border: 1px solid {C.PRI}; }}
        """)
        spd_row.addWidget(self._speed_spin)
        lay.addLayout(spd_row)

        self._el_key_row = QWidget()
        _ek = QVBoxLayout(self._el_key_row)
        _ek.setContentsMargins(0, 0, 0, 0)
        _ek.setSpacing(4)
        _ek.addWidget(_lbl("ELEVENLABS API KEY", 7, color=C.TEXT_DIM,
                           align=Qt.AlignmentFlag.AlignLeft))
        ek_row = QHBoxLayout(); ek_row.setSpacing(4)
        self._el_key = QLineEdit()
        self._el_key.setEchoMode(QLineEdit.EchoMode.Password)
        self._el_key.setPlaceholderText("sk-…  (only used by ElevenLabs)")
        self._el_key.setFont(QFont("Courier New", 9))
        self._el_key.setFixedHeight(28)
        self._el_key.setStyleSheet(_fs)
        ek_row.addWidget(self._el_key, 1)
        _show = QPushButton("SHOW")
        _show.setFixedSize(46, 26)
        _show.setFont(QFont("Courier New", 7))
        _show.setCursor(Qt.CursorShape.PointingHandCursor)
        _show.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER}; border-radius: 3px;
            }}
            QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}
        """)
        _show.clicked.connect(self._el_key_show)
        ek_row.addWidget(_show)
        _ek.addLayout(ek_row)
        lay.addWidget(self._el_key_row)
        self._tts_combo.currentIndexChanged.connect(self._sync_tts_keys)
        self._sync_tts_keys()

        # ── LLM provider (registry-backed) ─────────────────────────────────
        lay.addSpacing(4)
        lay.addWidget(_sec_header("LLM PROVIDER"))

        self._llm_default_combo = _combo()
        for _pname in self._providers:
            _meta = get_provider_meta(_pname)
            self._llm_default_combo.addItem(_meta.get("display_name", _pname), _pname)
        _idx = self._llm_default_combo.findData(self._provider_config.get_default_provider())
        self._llm_default_combo.setCurrentIndex(max(0, _idx))
        lay.addWidget(self._llm_default_combo)

        _fb_row = QHBoxLayout(); _fb_row.setSpacing(6)
        _fb_row.addWidget(_lbl("FALLBACK", 7, color=C.TEXT_DIM,
                               align=Qt.AlignmentFlag.AlignLeft))
        _fb_row.addStretch()
        self._llm_fallback_combo = _combo()
        self._llm_fallback_combo.addItem("NONE", "")
        for _pname in self._providers:
            _meta = get_provider_meta(_pname)
            self._llm_fallback_combo.addItem(_meta.get("display_name", _pname), _pname)
        _idx = self._llm_fallback_combo.findData(self._provider_config.get_fallback_provider())
        self._llm_fallback_combo.setCurrentIndex(max(0, _idx))
        self._llm_fallback_combo.setFixedWidth(220)
        _fb_row.addWidget(self._llm_fallback_combo)
        lay.addLayout(_fb_row)

        _m_row = QHBoxLayout(); _m_row.setSpacing(6)
        _m_row.addWidget(_lbl("MODEL", 7, color=C.TEXT_DIM,
                              align=Qt.AlignmentFlag.AlignLeft))
        _m_row.addStretch()
        self._model_input = QLineEdit()
        self._model_input.setPlaceholderText("e.g.  gemini-2.0-flash")
        self._model_input.setFont(QFont("Courier New", 9))
        self._model_input.setFixedHeight(28)
        self._model_input.setFixedWidth(260)
        self._model_input.setStyleSheet(_fs)
        _m_row.addWidget(self._model_input)
        lay.addLayout(_m_row)
        self._llm_default_combo.currentIndexChanged.connect(self._sync_llm_model)
        self._sync_llm_model()

        _rout_note = _lbl("Routes every task to the default provider; the "
                          "fallback is tried second.", 6, color=C.TEXT_DIM)
        _rout_note.setWordWrap(True)
        lay.addWidget(_rout_note)

        # ── AI provider keys (single settings surface) ─────────────────────
        lay.addSpacing(4)
        from ui_providers import ProvidersSection
        self._providers_section = ProvidersSection()
        lay.addWidget(self._providers_section)

        # ── Appearance ──────────────────────────────────────────────────────
        lay.addSpacing(4)
        lay.addWidget(_sec_header("APPEARANCE"))
        _clr_row = QHBoxLayout(); _clr_row.setSpacing(6)
        _clr_row.addWidget(_lbl("ACCENT COLOR", 7, color=C.TEXT_DIM,
                                align=Qt.AlignmentFlag.AlignLeft))
        _clr_row.addStretch()
        self._color_input = QLineEdit(self._config.ui_color or DEFAULT_UI_COLOR)
        self._color_input.setPlaceholderText("#00d4ff")
        self._color_input.setFont(QFont("Courier New", 9))
        self._color_input.setFixedHeight(26)
        self._color_input.setFixedWidth(96)
        self._color_input.setStyleSheet(_fs)
        _clr_row.addWidget(self._color_input)
        _clr_row.addWidget(_small_btn("DEFAULT",
                                      lambda: self._color_input.setText(DEFAULT_UI_COLOR),
                                      66, 24))
        lay.addLayout(_clr_row)
        lay.addWidget(_lbl("(color only — does not change shape)", 6,
                           color=C.TEXT_DIM, align=Qt.AlignmentFlag.AlignLeft))

        lay.addWidget(_lbl("HOLO THEME  (changes shape + colors)", 7,
                           color=C.TEXT_DIM, align=Qt.AlignmentFlag.AlignLeft))
        theme_row = QHBoxLayout(); theme_row.setSpacing(4)
        theme_row.addStretch()
        self._theme_btns: dict[str, QPushButton] = {}
        from config.themes import THEMES as _THEMES
        for tkey, tval in _THEMES.items():
            cs = getattr(tval, "core_style", "particle_sphere")
            btn = _ThemeDot(cs)
            btn.setToolTip(tval.label)
            btn.setProperty("theme_key", tkey)
            c = tval.primary
            border_c = "#ffffff" if tkey == self._initial_theme else tval.border
            btn.setStyleSheet(f"""
                QPushButton {{
                    background: {c}; border: 2px solid {border_c};
                    border-radius: 14px;
                }}
                QPushButton:hover {{ border-color: {tval.text}; }}
            """)
            btn.clicked.connect(lambda checked, k=tkey: self._select_theme(k))
            theme_row.addWidget(btn)
            self._theme_btns[tkey] = btn
        theme_row.addStretch()
        lay.addLayout(theme_row)
        self._theme_name_lbl = _lbl(
            _THEMES[self._initial_theme].label if self._initial_theme in _THEMES else "—",
            7, color=C.TEXT_MED, align=Qt.AlignmentFlag.AlignCenter,
        )
        lay.addWidget(self._theme_name_lbl)

        # ── System ──────────────────────────────────────────────────────────
        lay.addSpacing(4)
        lay.addWidget(_sec_header("SYSTEM"))
        self._degraded_cb = _checkbox()
        self._degraded_cb.setText("ALLOW START WITHOUT API KEYS")
        self._degraded_cb.setChecked(bool(self._config.allow_degraded_start))
        lay.addWidget(self._degraded_cb)
        _deg_note = _lbl("Lets the app boot with no Gemini key (degraded mode). "
                         "Takes effect at the next launch.", 6, color=C.TEXT_DIM)
        _deg_note.setWordWrap(True)
        lay.addWidget(_deg_note)

        lay.addWidget(_lbl("NEWS SOURCE ORDER  (top tried first)", 7,
                           color=C.TEXT_DIM, align=Qt.AlignmentFlag.AlignLeft))
        _news_row = QHBoxLayout(); _news_row.setSpacing(6)
        self._news_list = QListWidget()
        self._news_list.setFixedHeight(92)
        self._news_list.setFont(QFont("Courier New", 8))
        self._news_list.setStyleSheet(f"""
            QListWidget {{
                background: #000d12; color: {C.TEXT};
                border: 1px solid {C.BORDER}; border-radius: 3px;
            }}
            QListWidget::item {{ padding: 1px 4px; }}
            QListWidget::item:selected {{ background: {C.PRI_GHO}; color: {C.PRI}; }}
        """)
        for _s in (self._config.news_sources or self._news_defaults):
            self._news_list.addItem(str(_s))
        _news_row.addWidget(self._news_list, 1)
        _btn_col = QVBoxLayout(); _btn_col.setSpacing(4)
        for _t, _fn in (("▲ UP", self._news_up), ("▼ DOWN", self._news_down),
                        ("RESET", self._news_reset)):
            _btn_col.addWidget(_small_btn(_t, _fn, 58, 24))
        _btn_col.addStretch()
        _news_row.addLayout(_btn_col)
        lay.addLayout(_news_row)

        # ── Virtual mouse & keyboard ────────────────────────────────────────
        lay.addSpacing(4)
        lay.addWidget(_sec_header("VIRTUAL MOUSE & KEYBOARD"))
        self._vm_cb = _checkbox()
        self._vm_cb.setText("ENABLE HAND-TRACKING VIRTUAL MOUSE")
        self._vm_cb.setChecked(bool(getattr(self._config, "virtual_mouse_enabled", False)))
        lay.addWidget(self._vm_cb)
        _vm_note = _lbl("Opt-in: hold a fist 1.5s to enter/exit mouse mode; "
                        "pinch = click, two fingers = scroll. Disabled by default.",
                        6, color=C.TEXT_DIM)
        _vm_note.setWordWrap(True)
        lay.addWidget(_vm_note)

        _vm_row1 = QHBoxLayout(); _vm_row1.setSpacing(6)
        _vm_row1.addWidget(_lbl("KEY SELECT", 7, color=C.TEXT_DIM,
                                align=Qt.AlignmentFlag.AlignLeft))
        _vm_row1.addStretch()
        self._vm_select_combo = _combo()
        self._vm_select_combo.addItem("Dwell (hover)", "dwell")
        self._vm_select_combo.addItem("Pinch click", "pinch")
        _vm_smethod = str(getattr(self._config, "vm_select", "dwell") or "dwell").lower()
        _vidx = self._vm_select_combo.findData("dwell" if _vm_smethod != "pinch" else "pinch")
        self._vm_select_combo.setCurrentIndex(max(0, _vidx))
        _vm_row1.addWidget(self._vm_select_combo)
        lay.addLayout(_vm_row1)

        _vm_row2 = QHBoxLayout(); _vm_row2.setSpacing(6)
        _vm_row2.addWidget(_lbl("DWELL TIME", 7, color=C.TEXT_DIM,
                                align=Qt.AlignmentFlag.AlignLeft))
        _vm_row2.addStretch()
        self._vm_dwell_spin = QSpinBox()
        self._vm_dwell_spin.setRange(100, 4000)
        self._vm_dwell_spin.setSingleStep(50)
        self._vm_dwell_spin.setSuffix(" ms")
        self._vm_dwell_spin.setValue(int(getattr(self._config, "vm_dwell_ms", 500) or 500))
        self._vm_dwell_spin.setFont(QFont("Courier New", 9))
        self._vm_dwell_spin.setFixedWidth(110)
        self._vm_dwell_spin.setStyleSheet(f"""
            QSpinBox {{
                background: #000d12; color: {C.TEXT};
                border: 1px solid {C.BORDER}; border-radius: 3px; padding: 3px 6px;
            }}
            QSpinBox:focus {{ border: 1px solid {C.PRI}; }}
        """)
        _vm_row2.addWidget(self._vm_dwell_spin)
        lay.addLayout(_vm_row2)

        _vm_row3 = QHBoxLayout(); _vm_row3.setSpacing(6)
        _vm_row3.addWidget(_lbl("SMOOTHING", 7, color=C.TEXT_DIM,
                                align=Qt.AlignmentFlag.AlignLeft))
        _vm_row3.addStretch()
        self._vm_smooth_spin = QDoubleSpinBox()
        self._vm_smooth_spin.setRange(0.05, 0.8)
        self._vm_smooth_spin.setSingleStep(0.05)
        self._vm_smooth_spin.setDecimals(2)
        self._vm_smooth_spin.setValue(float(getattr(self._config, "vm_smoothing", 0.2) or 0.2))
        self._vm_smooth_spin.setFont(QFont("Courier New", 9))
        self._vm_smooth_spin.setFixedWidth(110)
        self._vm_smooth_spin.setStyleSheet(f"""
            QDoubleSpinBox {{
                background: #000d12; color: {C.TEXT};
                border: 1px solid {C.BORDER}; border-radius: 3px; padding: 3px 6px;
            }}
            QDoubleSpinBox:focus {{ border: 1px solid {C.PRI}; }}
        """)
        _vm_row3.addWidget(self._vm_smooth_spin)
        lay.addLayout(_vm_row3)

        # Pre-fill the masked ElevenLabs key field from the legacy store.
        try:
            from memory.config_manager import load_api_keys
            self._el_key.setText(load_api_keys().get("elevenlabs_api_key", ""))
        except Exception:
            pass

        # ── Validation readout + actions ────────────────────────────────────
        lay.addSpacing(4)
        self._warn_lbl = _lbl("", 7, color=C.MUTED_C, align=Qt.AlignmentFlag.AlignCenter)
        self._warn_lbl.setWordWrap(True)
        lay.addWidget(self._warn_lbl)
        self._error_lbl = _lbl("", 7, color=C.RED, align=Qt.AlignmentFlag.AlignCenter)
        self._error_lbl.setWordWrap(True)
        lay.addWidget(self._error_lbl)

        lay.addSpacing(2)
        btn_row = QHBoxLayout(); btn_row.setSpacing(8)
        apply_btn = QPushButton("▸  SAVE & APPLY")
        apply_btn.setFixedHeight(34)
        apply_btn.setFont(QFont("Courier New", 9, QFont.Weight.Bold))
        apply_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        apply_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.PRI};
                border: 1px solid {C.PRI_DIM}; border-radius: 3px;
            }}
            QPushButton:hover {{ background: {C.PRI_GHO}; border: 1px solid {C.PRI}; }}
        """)
        apply_btn.clicked.connect(self._save)
        btn_row.addWidget(apply_btn)

        cancel_btn = QPushButton("CANCEL")
        cancel_btn.setFixedHeight(34)
        cancel_btn.setFont(QFont("Courier New", 9))
        cancel_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        cancel_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER}; border-radius: 3px;
            }}
            QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}
        """)
        cancel_btn.clicked.connect(self._cancel)
        btn_row.addWidget(cancel_btn)
        lay.addLayout(btn_row)
        lay.addStretch()

    # ── helpers ─────────────────────────────────────────────────────────────

    def _on_sens_changed(self, v: int):
        self._sens_val.setText(f"{v}%")

    def _el_key_show(self):
        self._el_key.setEchoMode(
            QLineEdit.EchoMode.Normal
            if self._el_key.echoMode() == QLineEdit.EchoMode.Password
            else QLineEdit.EchoMode.Password
        )

    def _sync_tts_keys(self):
        self._el_key_row.setEnabled(self._tts_combo.currentData() == "elevenlabs")

    def _sync_llm_model(self):
        """Load the selected default provider's saved model into the field."""
        pname = self._llm_default_combo.currentData()
        try:
            model = self._provider_config.get_provider_config(pname).get("model", "")
        except Exception:
            model = ""
        self._model_input.setText(model or "")

    def _select_theme(self, key: str):
        """Mark a theme dot as selected (applied only on SAVE & APPLY)."""
        from config.themes import THEMES as _THEMES
        if key not in _THEMES:
            return
        self._sel_theme = key
        for k, btn in self._theme_btns.items():
            tv = _THEMES.get(k)
            if tv is None:
                continue
            bcol = "#ffffff" if k == key else tv.border
            btn.setStyleSheet(f"""
                QPushButton {{
                    background: {tv.primary}; border: 2px solid {bcol};
                    border-radius: 14px;
                }}
                QPushButton:hover {{ border-color: {tv.text}; }}
            """)
        self._theme_name_lbl.setText(_THEMES[key].label)

    def _news_move(self, delta: int):
        row = self._news_list.currentRow()
        if row < 0:
            return
        nxt = row + delta
        if nxt < 0 or nxt >= self._news_list.count():
            return
        item = self._news_list.takeItem(row)
        self._news_list.insertItem(nxt, item)
        self._news_list.setCurrentRow(nxt)

    def _news_up(self):
        self._news_move(-1)

    def _news_down(self):
        self._news_move(1)

    def _news_reset(self):
        self._news_list.clear()
        for s in self._news_defaults:
            self._news_list.addItem(s)

    def _cancel(self):
        self.hide()

    def _resolved_key(self, pname: str) -> str:
        """Resolved API key for *pname* (env override → providers.json → api_keys.json)."""
        try:
            return (self._provider_config.get_provider_config(pname).get("api_key") or "").strip()
        except Exception:
            return ""

    def _validate(self) -> tuple[str | None, str | None]:
        err = None
        if not self._wake_input.text().strip():
            err = "Wake word cannot be empty."
        elif not self._voice_input.text().strip():
            err = "TTS voice cannot be empty."
        elif not self._model_input.text().strip():
            err = "The default LLM provider needs a model name."
        elif self._news_list.count() == 0:
            err = "At least one news source is required."
        else:
            c = self._color_input.text().strip().lower()
            ok = c.startswith("#") and len(c) == 7
            if ok:
                try:
                    int(c[1:], 16)
                except ValueError:
                    ok = False
            if not ok:
                err = "Accent color must be a #RRGGBB hex value."

        warn = None
        if err is None:
            default = self._llm_default_combo.currentData()
            if not self._resolved_key(default):
                warn = (f"⚠ '{default}' has no API key — LLM calls will fail "
                        "until one is stored below.")
        return err, warn

    def _save(self):
        err, warn = self._validate()
        if err:
            self._error_lbl.setText(f"✗ {err}")
            self._warn_lbl.setText("")
            return
        self._error_lbl.setText("")
        self._warn_lbl.setText(warn or "")

        cfg = self._config
        color = self._color_input.text().strip().lower()
        theme = self._sel_theme or self._initial_theme
        cfg.update(
            wake_word_enabled=self._wake_cb.isChecked(),
            wake_word=self._wake_input.text().strip().lower(),
            wake_sensitivity=self._sens_slider.value() / 100.0,
            barge_in_enabled=self._barge_cb.isChecked(),
            barge_in_debounce_ms=self._debounce_spin.value(),
            tts_engine=self._tts_combo.currentData(),
            tts_voice=self._voice_input.text().strip(),
            tts_speed=self._speed_spin.value(),
            ui_color=color,
            theme=theme,
            allow_degraded_start=self._degraded_cb.isChecked(),
            news_sources=[self._news_list.item(i).text()
                          for i in range(self._news_list.count())],
            virtual_mouse_enabled=self._vm_cb.isChecked(),
            vm_select=self._vm_select_combo.currentData(),
            vm_dwell_ms=self._vm_dwell_spin.value(),
            vm_smoothing=float(self._vm_smooth_spin.value()),
        )

        # Provider routing + model live in config/providers.json.  AIRouter
        # re-reads task_routing/priority_order/provider config on EVERY call,
        # so these changes apply to running subsystems without a restart.
        try:
            pc = self._provider_config
            default = self._llm_default_combo.currentData()
            fallback = self._llm_fallback_combo.currentData() or ""
            pc.set_default_provider(default)
            pc.set_fallback_provider(fallback or None)
            pc.set_task_routing({k: default for k in pc.get_task_routing()})
            rest = [p for p in pc.get_priority_order() if p not in (default, fallback)]
            pc.set_priority_order([default] + ([fallback] if fallback else []) + rest)
            pc.update_provider(default, {
                "model": self._model_input.text().strip(),
                "enabled": True,
            })
        except Exception as e:
            logger.warning("Could not apply LLM provider routing: %s", e)

        try:
            from memory.config_manager import save_provider_api_key
            save_provider_api_key("elevenlabs", self._el_key.text().strip())
        except Exception as e:
            logger.warning("Could not save ElevenLabs API key: %s", e)

        # Apply appearance (theme then accent) and repaint every widget live.
        try:
            old = current_palette()
            from config.themes import theme_manager as _tm
            if self._sel_theme:
                _tm.apply(self._sel_theme)
            if color and color.lower() != current_palette().get("PRI", "").lower():
                apply_ui_accent(color)
            if old != current_palette():
                retheme_all_widgets(old, current_palette())
            hud = self.window().findChild(HudCanvas)
            if hud is not None:
                hud.update()
        except Exception as e:
            logger.warning("Could not apply appearance: %s", e)

        _mirror_runtime_config(cfg)
        self.applied.emit()
        self.hide()


class VirtualKeyboardOverlay(QWidget):
    """Floating on-screen QWERTY overlay for the virtual mouse.

    Pure display widget: it renders the shared ``KEYBOARD_ROWS`` grid and
    highlights the key the virtual cursor is hovering over.  Key selection
    (dwell or pinch) and the actual OS keystrokes are owned by
    ``core.vision.virtual_mouse.VirtualMachine`` — the overlay never types
    itself, so it stays focus-free (``WindowDoesNotAcceptFocus``) and text
    goes to whatever app has OS focus.
    """

    _OW, _OH = 520, 300

    def __init__(self, parent=None):
        from core.vision.virtual_mouse import KEYBOARD_ROWS
        self._rows = KEYBOARD_ROWS
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating, True)
        self.setWindowFlags(
            Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.WindowStaysOnTopHint
            | Qt.WindowType.WindowDoesNotAcceptFocus
            | Qt.WindowType.Tool
        )
        self.setStyleSheet(f"""
            VirtualKeyboardOverlay {{
                background: rgba(0, 6, 10, 245);
                border: 1px solid {C.BORDER_B};
                border-radius: 6px;
            }}
        """)
        self._keys: dict[str, QLabel] = {}
        self._build()
        self.set_hovered_key(None)

    def _build(self):
        _root = QVBoxLayout(self)
        _root.setContentsMargins(12, 10, 12, 12)
        _root.setSpacing(6)

        _title = QLabel("⌨ VIRTUAL KEYBOARD — hover to type")
        _title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        _title.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        _title.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        _root.addWidget(_title)

        grid = QGridLayout()
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setSpacing(4)
        for r, row in enumerate(self._rows):
            for c, label in enumerate(row):
                grid.addWidget(self._key_label(label), r, c)
        _root.addLayout(grid)

        _hint = QLabel("pinch = click · two fingers = scroll · fist = exit")
        _hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        _hint.setFont(QFont("Courier New", 7))
        _hint.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        _root.addWidget(_hint)

    def _key_label(self, label: str) -> QLabel:
        _disp = {
            "SPACE": "␣", "ENTER": "↵", "BACK": "⌫", "SHIFT": "⇧",
        }.get(label, label.upper())
        lbl = QLabel(_disp)
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl.setFont(QFont("Courier New", 11, QFont.Weight.Bold))
        lbl.setMinimumSize(44, 42)
        lbl.setStyleSheet(self._key_style(False))
        self._keys[label] = lbl
        return lbl

    def _key_style(self, hovered: bool) -> str:
        if hovered:
            return f"""
                QLabel {{
                    color: #000d12; background: {C.PRI};
                    border: 1px solid {C.PRI}; border-radius: 4px;
                }}
            """
        return f"""
            QLabel {{
                color: {C.TEXT}; background: #000d12;
                border: 1px solid {C.BORDER}; border-radius: 4px;
            }}
        """

    def set_hovered_key(self, key: str | None):
        """Highlight *key* (label string from KEYBOARD_ROWS) or clear all."""
        for k, lbl in self._keys.items():
            lbl.setStyleSheet(self._key_style(key is not None and k == key))

    def screen_rect(self) -> tuple:
        """Global on-screen rectangle (x0, y0, w, h) for VM hit-testing."""
        p = self.mapToGlobal(QPoint(0, 0))
        return (p.x(), p.y(), self.width(), self.height())


class CapabilitiesOverlay(QWidget):
    """Floating HUD panel listing current skills, voice commands and gestures.

    Renders the SAME runtime data the spoken "what can you do" summary uses
    (``core.capabilities.gather_capabilities``), so the on-screen list can
    never drift from what the assistant would actually do — new skills,
    intents or gestures appear here automatically.
    """

    _OW, _OH = 640, 640

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            CapabilitiesOverlay {{
                background: rgba(0, 6, 10, 245);
                border: 1px solid {C.BORDER_B};
                border-radius: 6px;
            }}
        """)
        _root = QVBoxLayout(self)
        _root.setContentsMargins(0, 0, 0, 0)

        _hdr = QHBoxLayout()
        _hdr.setContentsMargins(24, 14, 24, 2)
        _title = QLabel("◈  CAPABILITIES")
        _title.setFont(QFont("Courier New", 12, QFont.Weight.Bold))
        _title.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        _hdr.addWidget(_title)
        _hdr.addStretch()
        _hint = QLabel("F1 / ESC to close")
        _hint.setFont(QFont("Courier New", 7))
        _hint.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        _hdr.addWidget(_hint)
        _x_btn = QPushButton("✕")
        _x_btn.setFixedSize(18, 18)
        _x_btn.setFont(QFont("Courier New", 8))
        _x_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        _x_btn.setStyleSheet(
            f"color: {C.TEXT_DIM}; background: transparent; border: none;"
        )
        _x_btn.clicked.connect(self.hide)
        _hdr.addWidget(_x_btn)
        _root.addLayout(_hdr)

        self._scroll = QScrollArea()
        self._scroll.setWidgetResizable(True)
        self._scroll.setHorizontalScrollBarPolicy(
            Qt.ScrollBarPolicy.ScrollBarAlwaysOff,
        )
        self._scroll.setStyleSheet(f"""
            QScrollArea {{ background: transparent; border: none; }}
            QScrollBar:vertical {{ width: 5px; background: transparent; }}
            QScrollBar::handle:vertical {{ background: {C.BORDER_B};
                border-radius: 2px; min-height: 20px; }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
        """)
        self._content = QWidget()
        self._content.setStyleSheet("background: transparent;")
        self._lay = QVBoxLayout(self._content)
        self._lay.setContentsMargins(24, 14, 24, 20)
        self._lay.setSpacing(6)
        self._scroll.setWidget(self._content)
        _root.addWidget(self._scroll, stretch=1)

        self.refresh()

    # ── rendering ──────────────────────────────────────────────────────────
    def _clear(self):
        while self._lay.count():
            item = self._lay.takeAt(0)
            widget = item.widget()
            if widget is not None:
                widget.deleteLater()

    def _section_header(self, txt):
        lbl = QLabel(txt)
        lbl.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        lbl.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;"
                          f"border-bottom: 1px solid {C.BORDER}; padding: 6px 0 3px 0;")
        self._lay.addWidget(lbl)

    def _item(self, name, label, color=C.PRI):
        row = QWidget()
        row.setStyleSheet(f"background: {C.PANEL2}; border: 1px solid {C.BORDER_A};"
                          f"border-radius: 3px;")
        lay = QHBoxLayout(row)
        lay.setContentsMargins(10, 6, 10, 6)
        lay.setSpacing(8)
        name_lbl = QLabel(name)
        name_lbl.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        name_lbl.setStyleSheet(f"color: {color}; background: transparent;")
        lay.addWidget(name_lbl)
        lay.addStretch()
        label_lbl = QLabel(label)
        label_lbl.setFont(QFont("Courier New", 7))
        label_lbl.setWordWrap(True)
        label_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        label_lbl.setMaximumWidth(400)
        lay.addWidget(label_lbl)
        self._lay.addWidget(row)

    def refresh(self):
        """Rebuild the list from the live registries (idempotent, re-callable)."""
        self._clear()
        try:
            from core.capabilities import gather_capabilities
            data = gather_capabilities()
        except Exception as exc:
            logger.error("CapabilitiesOverlay refresh failed: %s", exc)
            self._section_header("UNAVAILABLE")
            lbl = QLabel("Could not read capabilities.")
            lbl.setFont(QFont("Courier New", 8))
            lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
            self._lay.addWidget(lbl)
            self._lay.addStretch()
            return

        total = sum(len(v) for v in data.values())
        if total == 0:
            self._section_header("NOTHING LOADED")
            lbl = QLabel("No skills, commands or gestures are registered right now.")
            lbl.setFont(QFont("Courier New", 8))
            lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
            self._lay.addWidget(lbl)
            self._lay.addStretch()
            return

        if data["skills"]:
            self._section_header(f"SKILLS — {len(data['skills'])}")
            for name, description in data["skills"]:
                self._item(name.upper(), description)
        if data["commands"]:
            self._section_header(f"VOICE COMMANDS — {len(data['commands'])}")
            for name, label in data["commands"]:
                self._item(name.upper(), f'SAY "{label}"', C.ACC2)
        if data["gestures"]:
            self._section_header(f"GESTURES — {len(data['gestures'])}")
            for name, label in data["gestures"]:
                self._item(name.upper(), label.upper(), C.GREEN)
        self._lay.addStretch()


class ClipboardPanel(QWidget):
    """Floating panel shown when text is copied — offers quick Jarvis actions."""

    action_requested = pyqtSignal(str)
    _W, _H = 326, 112

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            ClipboardPanel {{
                background: rgba(0, 8, 14, 248);
                border: 1px solid {C.BORDER_B};
                border-radius: 6px;
            }}
        """)
        self.setFixedWidth(self._W)
        self._clip_text = ""

        lay = QVBoxLayout(self)
        lay.setContentsMargins(8, 6, 8, 7)
        lay.setSpacing(4)

        hdr = QHBoxLayout(); hdr.setSpacing(4)
        icon_lbl = QLabel("◈  CLIPBOARD DETECTED")
        icon_lbl.setFont(QFont("Courier New", 7, QFont.Weight.Bold))
        icon_lbl.setStyleSheet(f"color: {C.ACC2}; background: transparent;")
        hdr.addWidget(icon_lbl); hdr.addStretch()
        x_btn = QPushButton("✕")
        x_btn.setFixedSize(16, 16)
        x_btn.setFont(QFont("Courier New", 8))
        x_btn.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent; border: none;")
        x_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        x_btn.clicked.connect(self.hide)
        hdr.addWidget(x_btn)
        lay.addLayout(hdr)

        self._preview = QLabel()
        self._preview.setFont(QFont("Courier New", 8))
        self._preview.setStyleSheet(f"""
            color: {C.TEXT}; background: {C.PANEL2};
            border: 1px solid {C.BORDER}; border-radius: 3px; padding: 4px 6px;
        """)
        self._preview.setWordWrap(False)
        self._preview.setFixedHeight(28)
        lay.addWidget(self._preview)

        btn_row = QHBoxLayout(); btn_row.setSpacing(4)
        _bs = (f"QPushButton {{ background: {C.PANEL2}; color: {C.TEXT_MED}; "
               f"border: 1px solid {C.BORDER}; border-radius: 2px; }}"
               f"QPushButton:hover {{ color: {C.PRI}; border-color: {C.BORDER_B}; }}")
        for label, cmd_fmt in [
            ("TRANSLATE", "Translate this text to English: {text}"),
            ("SUMMARISE", "Summarise this: {text}"),
            ("EXPLAIN",   "Explain this: {text}"),
            ("FIX",       "Fix grammar and spelling: {text}"),
        ]:
            b = QPushButton(label)
            b.setFixedHeight(22)
            b.setFont(QFont("Courier New", 7, QFont.Weight.Bold))
            b.setCursor(Qt.CursorShape.PointingHandCursor)
            b.setStyleSheet(_bs)
            b.clicked.connect(lambda _, c=cmd_fmt: self._trigger(c))
            btn_row.addWidget(b)
        lay.addLayout(btn_row)

        self._dismiss_timer = QTimer(self)
        self._dismiss_timer.setSingleShot(True)
        self._dismiss_timer.timeout.connect(self.hide)
        self.hide()

    def _trigger(self, cmd_fmt: str):
        if self._clip_text:
            self.action_requested.emit(cmd_fmt.format(text=self._clip_text[:800]))
        self.hide()

    def show_clipboard(self, text: str):
        self._clip_text = text
        preview = text[:58].replace('\n', ' ')
        if len(text) > 58:
            preview += "…"
        self._preview.setText(f'"{preview}"')
        self.show(); self.raise_()
        self._dismiss_timer.start(8000)


class RemoteKeyOverlay(QWidget):
    """Floating overlay — QR code for instant phone pairing + manual key fallback."""

    closed = pyqtSignal()

    _OW, _OH = 400, 465

    def __init__(self, url: str, key: str, auto_login_url: str = "",
                 manual_url: str = "", expiry_secs: int = 600, parent=None):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        self.setStyleSheet(f"""
            RemoteKeyOverlay {{
                background: rgba(0, 4, 12, 0.95);
                border: 1px solid {C.BORDER_B};
                border-radius: 14px;
            }}
        """)
        self._expiry          = time.time() + expiry_secs
        self._on_new_key      = None
        self._auto_login_url  = auto_login_url
        self._manual_url      = manual_url or url

        lay = QVBoxLayout(self)
        lay.setContentsMargins(24, 16, 24, 16)
        lay.setSpacing(5)

        def _lbl(txt, fs=9, bold=False, color=C.PRI,
                 align=Qt.AlignmentFlag.AlignCenter):
            w = QLabel(txt)
            w.setAlignment(align)
            w.setFont(QFont("Courier New", fs,
                            QFont.Weight.Bold if bold else QFont.Weight.Normal))
            w.setStyleSheet(f"color: {color}; background: transparent;")
            w.setWordWrap(True)
            return w

        lay.addWidget(_lbl("◈  REMOTE ACCESS", 12, True))
        sep = QFrame(); sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {C.BORDER}; margin: 1px 0;")
        lay.addWidget(sep)

        # ── QR code ───────────────────────────────────────────────────────────
        self._qr_label = QLabel()
        self._qr_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._qr_label.setFixedSize(176, 176)
        self._qr_label.setStyleSheet(
            "background: white; border-radius: 10px; padding: 4px;"
        )
        qr_row = QHBoxLayout()
        qr_row.addStretch()
        qr_row.addWidget(self._qr_label)
        qr_row.addStretch()
        lay.addLayout(qr_row)

        self._update_qr(auto_login_url)

        lay.addWidget(_lbl("Scan with phone camera to connect instantly", 8, color=C.TEXT_DIM))

        sep2 = QFrame(); sep2.setFrameShape(QFrame.Shape.HLine)
        sep2.setStyleSheet(f"color: {C.BORDER}; margin: 1px 0;")
        lay.addWidget(sep2)

        lay.addWidget(_lbl("Or enter manually:", 7, color=C.TEXT_DIM,
                           align=Qt.AlignmentFlag.AlignLeft))

        self._url_lbl = QLabel(self._manual_url)
        self._url_lbl.setFont(QFont("Courier New", 8))
        self._url_lbl.setStyleSheet(f"color: {C.PRI_DIM}; background: transparent;")
        self._url_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._url_lbl.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse)
        lay.addWidget(self._url_lbl)

        self._key_lbl = QLabel(key)
        self._key_lbl.setFont(QFont("Courier New", 28, QFont.Weight.Bold))
        self._key_lbl.setStyleSheet(f"""
            color: {C.ACC};
            background: {C.PANEL2};
            border: 1px solid {C.BORDER_B};
            border-radius: 8px;
            padding: 6px 4px;
            letter-spacing: 10px;
        """)
        self._key_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self._key_lbl)

        self._timer_lbl = QLabel()
        self._timer_lbl.setFont(QFont("Courier New", 8))
        self._timer_lbl.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
        self._timer_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(self._timer_lbl)

        btn_row = QHBoxLayout(); btn_row.setSpacing(8)
        new_btn = QPushButton("NEW KEY")
        new_btn.setFixedHeight(32)
        new_btn.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        new_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        new_btn.setStyleSheet(f"""
            QPushButton {{
                background: {C.PANEL}; color: {C.PRI};
                border: 1px solid {C.PRI_DIM}; border-radius: 5px;
            }}
            QPushButton:hover {{ background: {C.PRI_GHO}; border: 1px solid {C.PRI}; }}
        """)
        new_btn.clicked.connect(self._refresh_key)
        btn_row.addWidget(new_btn)

        close_btn = QPushButton("DISMISS")
        close_btn.setFixedHeight(32)
        close_btn.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        close_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        close_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER}; border-radius: 5px;
            }}
            QPushButton:hover {{ color: {C.TEXT}; border: 1px solid {C.BORDER_B}; }}
        """)
        close_btn.clicked.connect(self._do_close)
        btn_row.addWidget(close_btn)
        lay.addLayout(btn_row)

        self._ctimer = QTimer(self)
        self._ctimer.timeout.connect(self._tick)
        self._ctimer.start(1000)
        self._tick()

    def set_new_key_callback(self, fn) -> None:
        self._on_new_key = fn

    def _update_qr(self, url: str) -> None:
        if not url:
            self._qr_label.setText("—")
            return
        try:
            import qrcode as _qrmod
            from io import BytesIO
            qr = _qrmod.QRCode(
                box_size=5, border=2,
                error_correction=_qrmod.constants.ERROR_CORRECT_M,
            )
            qr.add_data(url)
            qr.make(fit=True)
            img = qr.make_image(fill_color="black", back_color="white")
            buf = BytesIO()
            img.save(buf, format="PNG")
            px = QPixmap()
            px.loadFromData(buf.getvalue())
            self._qr_label.setPixmap(
                px.scaled(170, 170,
                          Qt.AspectRatioMode.KeepAspectRatio,
                          Qt.TransformationMode.SmoothTransformation)
            )
        except ImportError:
            self._qr_label.setText("pip install\nqrcode[pil]")
            self._qr_label.setFont(QFont("Courier New", 8))
            self._qr_label.setStyleSheet(
                "color: #888; background: white; border-radius: 10px; padding: 4px;"
            )
        except Exception:
            self._qr_label.setText(url[:28])
            self._qr_label.setFont(QFont("Courier New", 7))
            self._qr_label.setStyleSheet(
                f"color: {C.PRI}; background: white; border-radius: 10px; padding: 4px;"
            )

    def _tick(self):
        remaining = max(0, int(self._expiry - time.time()))
        m, s = divmod(remaining, 60)
        self._timer_lbl.setText(f"Key expires in  {m:02d}:{s:02d}")
        if remaining == 0:
            self._do_close()

    def mark_connected(self) -> None:
        """Call from any thread when a phone successfully connects."""
        self._ctimer.stop()
        self._key_lbl.setText("CONNECTED")
        self._key_lbl.setStyleSheet(f"""
            color: {C.GREEN};
            background: rgba(34,197,94,0.08);
            border: 2px solid rgba(34,197,94,0.4);
            border-radius: 8px;
            padding: 6px 4px;
            letter-spacing: 4px;
        """)
        self._qr_label.setText("✓")
        self._qr_label.setFont(QFont("Courier New", 54, QFont.Weight.Bold))
        self._qr_label.setStyleSheet(
            "color: #00ff88; background: #001a0d; border-radius: 10px;"
        )
        self._timer_lbl.setText("Phone connected — JARVIS ready")
        self._timer_lbl.setStyleSheet(f"color: {C.GREEN}; background: transparent;")

    def _refresh_key(self):
        if self._on_new_key:
            result = self._on_new_key()
            if result:
                url    = result[0]
                key    = result[1]
                auto   = result[2] if len(result) >= 3 else ""
                manual = result[3] if len(result) >= 4 else url
                self._manual_url     = manual or url
                self._url_lbl.setText(self._manual_url)
                self._key_lbl.setText(key)
                self._auto_login_url = auto
                self._update_qr(auto or url)
                self._expiry = time.time() + 600
                self._key_lbl.setStyleSheet(f"""
                    color: {C.ACC};
                    background: {C.PANEL2};
                    border: 1px solid {C.BORDER_B};
                    border-radius: 8px;
                    padding: 6px 4px;
                    letter-spacing: 10px;
                """)
                self._timer_lbl.setStyleSheet(
                    f"color: {C.TEXT_MED}; background: transparent;"
                )
                self._ctimer.start(1000)
                self._tick()

    def _do_close(self):
        self._ctimer.stop()
        self.hide()
        self.closed.emit()


class MainWindow(QMainWindow):
    _log_sig        = pyqtSignal(str)
    _name_sig       = pyqtSignal(str)          # thread-safe: assistant name changed → refresh name UI
    _state_sig      = pyqtSignal(str)
    _content_sig    = pyqtSignal(str, str)   # (title, text) — thread-safe content display
    _reconfig_sig   = pyqtSignal()           # trigger setup overlay from any thread
    _camera_sig     = pyqtSignal(bytes)      # show camera frame preview (small overlay)
    _cam_stream_sig = pyqtSignal(bool)       # True=start live stream, False=stop
    _cam_frame_sig  = pyqtSignal(bytes)      # live camera frame → HUD area
    _clipboard_sig  = pyqtSignal(str)        # clipboard text changed (thread-safe)
    _customize_sig  = pyqtSignal()           # thread-safe: open in-app settings overlay
    _settings_sig   = pyqtSignal()           # thread-safe: open HUD settings overlay
    _ptt_sig        = pyqtSignal(str, object)  # thread-safe: (re)bind push-to-talk key
    _amp_sig        = pyqtSignal(float)        # thread-safe: normalized 0..1 voice amplitude → HUD
    _gesture_flash_sig = pyqtSignal(str)       # thread-safe: HUD confirmation flash
    _toggle_mute_sig   = pyqtSignal()          # thread-safe: gesture-path mute toggle
    _view_cycle_sig    = pyqtSignal(int)       # thread-safe: cycle HUD core view (±1)
    _vm_mode_sig   = pyqtSignal(object)        # thread-safe: VirtualMachine.Mode changed
    _vm_note_sig   = pyqtSignal(str)           # thread-safe: virtual-mouse log note
    _vm_hover_sig  = pyqtSignal(object)        # thread-safe: hovered virtual key
    _vm_enable_sig = pyqtSignal(bool)          # thread-safe: enable/disable the virtual-mouse feature
    _confirm_sig   = pyqtSignal(str, str, object)  # thread-safe: consequential-action confirmation prompt (request payload-bound)

    def __init__(self, face_path: str):
        super().__init__()
        self._face_path = face_path

        self._assistant_name: str = get_assistant_name()
        _display = self._assistant_name.upper()

        _cfg = _read_full_config()
        _ui_color = (_cfg.get("ui_color") or "").strip()

        # Apply saved theme first (explicit default on first run), then UI color override
        _theme = ((_cfg.get("theme") or "").strip() or "midnight_calm")
        if _theme:
            from config.themes import theme_manager as _tm
            _tm.apply(_theme)
        if _ui_color and _ui_color.lower() != DEFAULT_UI_COLOR:
            apply_ui_accent(_ui_color)

        self.setWindowTitle(_display)
        self.setMinimumSize(_MIN_W, _MIN_H)
        self.resize(_DEFAULT_W, _DEFAULT_H)

        screen = QApplication.primaryScreen().availableGeometry()
        self.move(
            (screen.width()  - _DEFAULT_W) // 2,
            (screen.height() - _DEFAULT_H) // 2,
        )

        self.on_text_command   = None
        self.on_remote_clicked = None   # callable: () -> (url, key) | None
        self.on_interrupt      = None   # callable: () -> None — stop JARVIS mid-speech
        self.on_push_to_talk   = None   # callable: () -> None — start a local listening turn
        self.on_gesture_action = None   # callable: (action_id, data) -> note str (gesture dispatch)
        self._ptt_shortcut     = None
        self._muted            = False
        self._current_file: str | None = None
        self._remote_overlay: RemoteKeyOverlay | None = None
        self._customize_overlay: CustomizeOverlay | None = None
        self._customize_open_evt: threading.Event | None = None
        self._settings_overlay: SettingsOverlay | None = None
        self._settings_open_evt: threading.Event | None = None
        self._capabilities_overlay: CapabilitiesOverlay | None = None
        self._app_config = None   # shared AppConfig instance, attached by JarvisLive
        self.on_close: callable | None = None


        central = QWidget()
        central.setStyleSheet(f"background: {C.BG};")
        self.setCentralWidget(central)

        root = QVBoxLayout(central)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        root.addWidget(self._build_header())

        body = QHBoxLayout()
        body.setContentsMargins(0, 0, 0, 0)
        body.setSpacing(0)

        self._left_panel = self._build_left_panel()
        body.addWidget(self._left_panel, stretch=0)

        # Center column: HUD + resizable content panel via QSplitter
        self.hud = HudCanvas(face_path, _display)
        self.hud.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        self._content_panel = self._build_content_panel()

        # Live camera container — replaces HUD when camera stream is active
        _cam_cont = QWidget()
        _cam_cont.setStyleSheet("background: #000308;")
        _cam_v = QVBoxLayout(_cam_cont)
        _cam_v.setContentsMargins(0, 0, 0, 0)
        _cam_v.setSpacing(0)
        _cam_hdr = QHBoxLayout()
        _cam_hdr.setContentsMargins(8, 5, 8, 5)
        _cam_title = QLabel("◈  CAMERA FEED")
        _cam_title.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        _cam_title.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        _cam_hdr.addWidget(_cam_title)
        _cam_hdr.addStretch()
        _cam_x = QPushButton("✕  CLOSE")
        _cam_x.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        _cam_x.setCursor(Qt.CursorShape.PointingHandCursor)
        _cam_x.setStyleSheet(f"""
            QPushButton {{
                color: {C.TEXT_DIM}; background: transparent;
                border: none; padding: 2px 6px;
            }}
            QPushButton:hover {{ color: {C.PRI}; }}
        """)
        _cam_x.clicked.connect(self.stop_camera_stream)
        _cam_hdr.addWidget(_cam_x)
        _cam_v.addLayout(_cam_hdr)
        self._cam_live_lbl = QLabel()
        self._cam_live_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._cam_live_lbl.setStyleSheet("background: transparent;")
        self._cam_live_lbl.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        _cam_v.addWidget(self._cam_live_lbl, stretch=1)

        # Stack: 0 = animated HUD, 1 = live camera
        self._hud_cam_stack = QStackedWidget()
        self._hud_cam_stack.addWidget(self.hud)
        self._hud_cam_stack.addWidget(_cam_cont)

        self._center_split = QSplitter(Qt.Orientation.Vertical)
        self._center_split.setHandleWidth(12)
        self._center_split.setChildrenCollapsible(True)
        self._center_split.setStyleSheet(f"""
            QSplitter::handle {{
                background: {C.BORDER};
                height: 12px;
                image: url('data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAgAAAAICAYAAADED76LAAAABHNCSVQICAgIfAhkiAAAAFNJREFUCJllT0sOAEEI6/8/uhcTNwuJ3agYpRAo8ceYFhARKZ9EhCpH72qto7XW7pKK/IiISJRSwnvv9t4/zjn3PRGJiJRSsLXeW2u11hqttbb3XwDrHh/WXq/XAAAAAElFTkSuQmCC');
                image-position: center center;
                repeat: no-repeat;
            }}
            QSplitter::handle:hover {{
                background: {C.PRI_DIM};
            }}
            QSplitter::handle:pressed {{
                background: {C.PRI};
            }}
        """)
        self._center_split.addWidget(self._hud_cam_stack)
        self._center_split.addWidget(self._content_panel)
        self._center_split.setStretchFactor(0, 4)
        self._center_split.setStretchFactor(1, 1)
        self._center_split.setCollapsible(0, False)
        body.addWidget(self._center_split, stretch=5)
        self._right_panel = self._build_right_panel()
        body.addWidget(self._right_panel, stretch=0)

        root.addLayout(body, stretch=1)
        root.addWidget(self._build_footer())

        # Quick-access drawer (floating overlay, built after central widget layout is done)
        self._quick_drawer = self._build_quick_drawer()
        self._update_autostart_btn(self._check_autostart())
        from memory.config_manager import get_brief_enabled as _gbe
        self._update_brief_btn(_gbe())

        self._clock_tmr = QTimer(self)
        self._clock_tmr.timeout.connect(self._tick_clock)
        self._clock_tmr.start(1000)
        self._tick_clock()

        # Metrik güncelleme timer'ı
        self._metric_tmr = QTimer(self)
        self._metric_tmr.timeout.connect(self._update_metrics)
        self._metric_tmr.start(2000)
        self._update_metrics()

        self._log_sig.connect(self._log.append_log)
        self._name_sig.connect(self._apply_assistant_name_ui)
        self._state_sig.connect(self._apply_state)
        self._content_sig.connect(self._show_content)
        self._reconfig_sig.connect(self._show_setup)
        self._camera_sig.connect(self._show_camera_frame)
        self._cam_stream_sig.connect(self._on_cam_stream)
        self._cam_frame_sig.connect(self._on_cam_frame)
        self._customize_sig.connect(self._open_customize_from_tool)
        self._settings_sig.connect(self._open_settings_from_tool)
        self._clipboard_sig.connect(self._show_clipboard_panel)
        self._ptt_sig.connect(self._apply_push_to_talk_key)
        self._amp_sig.connect(self.hud.set_amplitude)
        self._gesture_flash_sig.connect(self._on_gesture_flash)
        self._toggle_mute_sig.connect(self._toggle_mute)
        self._view_cycle_sig.connect(self._cycle_hud_view)
        self._confirm_sig.connect(self._show_confirm_req)
        self._cam_stop = threading.Event()

        # Camera preview overlay (child of central widget, positioned in resizeEvent)
        self._cam_preview = _CameraPreview(self.centralWidget())

        # Clipboard panel (child of central widget, bottom-center)
        self._clipboard_panel = ClipboardPanel(self.centralWidget())
        self._clipboard_panel.action_requested.connect(self._on_clipboard_action)
        QApplication.clipboard().dataChanged.connect(self._on_clipboard_changed)

        self._overlay: SetupOverlay | None = None
        self._ready = self._check_config()
        if not self._ready:
            self._show_setup()

        sc_mute = QShortcut(QKeySequence("F4"), self)
        sc_mute.activated.connect(self._toggle_mute)
        sc_full = QShortcut(QKeySequence("F11"), self)
        sc_full.activated.connect(self._toggle_fullscreen)
        sc_intr = QShortcut(QKeySequence("Escape"), self)
        sc_intr.activated.connect(self._do_interrupt)
        sc_sett = QShortcut(QKeySequence("F12"), self)
        sc_sett.activated.connect(self._open_settings)
        sc_caps = QShortcut(QKeySequence("F1"), self)
        sc_caps.activated.connect(self._open_capabilities)

        # Push-to-talk — key is (re)wired from config by JarvisLive.
        self.set_push_to_talk_key("F9", None)

        # ── Gesture controller (lazy init, disabled if deps missing) ─────────
        self._gesture: "GestureController | None" = None
        self._gesture_active = False
        self._gesture_actions: "GestureActionMapper | None" = None

        # ── Virtual mouse / keyboard (opt-in; shares the camera pipeline) ────
        self._vm = None
        self._vm_active = False
        self._vm_auto_camera = False  # True when WE started the camera for the VM feature
        self._kbd_overlay: "VirtualKeyboardOverlay | None" = None
        self._vm_mode_sig.connect(self._on_vm_mode)
        self._vm_note_sig.connect(lambda t: self._log.append_log("SYS: " + str(t)))
        self._vm_hover_sig.connect(self._on_vm_hover)
        self._vm_enable_sig.connect(self._apply_virtual_mouse_enabled)

        # Persistent mode badge (child of central widget, top-right corner).
        self._vm_badge = QLabel("◈ VIRTUAL MOUSE")
        self._vm_badge.setFont(QFont("Courier New", 9, QFont.Weight.Bold))
        self._vm_badge.setStyleSheet(f"""
            QLabel {{
                color: {C.PRI}; background: rgba(0, 6, 10, 235);
                border: 1px solid {C.PRI_DIM}; border-radius: 4px;
                padding: 4px 10px;
            }}
        """)
        self._vm_badge.setAttribute(
            Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        self._vm_badge.setParent(self.centralWidget())
        self._vm_badge.adjustSize()
        self._vm_badge.hide()

        sc_vm_exit = QShortcut(QKeySequence("Escape"), self)
        sc_vm_exit.activated.connect(self._vm_exit_shortcut)

    def closeEvent(self, event):
        if self.on_close:
            self.on_close()
        super().closeEvent(event)

    # ── Gesture control --------------------------------------------------------

    def _init_gesture(self):
        if self._gesture is not None:
            return
        try:
            from actions.gesture_controller import GestureController as _GC
            gc = _GC()
            if not gc.available:
                self._log.append_log("ERR: Gesture controller requires 'pip install mediapipe opencv-python'")
                return
        except Exception as e:
            self._log.append_log(f"ERR: Gesture init — {e}")
            return

        try:
            from core.vision.gesture_actions import (
                GestureActionMapper, dispatch_action,
            )
            self._gesture_actions = GestureActionMapper()
        except Exception as e:
            self._log.append_log(f"ERR: Gesture action mapper init — {e}")
            self._gesture_actions = None

        def _on_frame(img_bytes: bytes):
            self._cam_frame_sig.emit(img_bytes)

        def _on_gesture(gesture, data):
            # Virtual mouse/keyboard mode owns the gesture stream: while MOUSE
            # mode is active (or a fist toggle is pending) the discrete
            # gesture→action mapping is suspended so pinch/spread/etc. drive the
            # cursor instead of waking/muting/sleeping the assistant.
            if self._vm is not None and self._vm.suspend_discrete():
                return
            mapper = self._gesture_actions
            if mapper is None:
                return
            try:
                result = mapper.handle(gesture, data or {})
            except Exception as e:
                self._log_sig.emit(f"ERR: Gesture handling failed — {e}")
                return
            if result is None:
                return

            gname = result.data.get("gesture", "")
            action = result.data.get("action", "")
            self._log_sig.emit(f"SYS: Gesture {gname.upper()} → {action}")

            # Execute via the same SkillResult router pattern used by the
            # intent pipeline; main.py supplies the real deps when wired.
            note = ""
            if self.on_gesture_action is not None:
                try:
                    note = self.on_gesture_action(action, result.data) or ""
                except Exception as e:
                    self._log_sig.emit(f"ERR: Gesture action '{action}' failed — {e}")
            else:
                note = dispatch_action(action, self._local_gesture_deps(), result.data)

            flash = note or result.data.get("hud_text") or action.upper()
            if flash:
                self._gesture_flash_sig.emit(flash)

        gc.on_frame = _on_frame
        gc.on_gesture = _on_gesture
        self._gesture = gc

        # Virtual mouse/keyboard mode — consumes the raw landmark stream via
        # on_tracking and owns the fist-hold mode toggle.  Its callbacks marshal
        # to the Qt main thread through queued signals.
        try:
            from core.vision.virtual_mouse import (
                PyAutoGUIBackend, VirtualMachine, VirtualMachineConfig,
            )
            from core.config import AppConfig as _AppConfig
            if self._app_config is not None:
                cfg = self._app_config
            else:
                cfg = _AppConfig.load()
            self._vm = VirtualMachine(
                config=VirtualMachineConfig.from_app_config(cfg),
                backend=PyAutoGUIBackend(),
            )
            self._vm.on_mode_changed = self._vm_mode_sig.emit
            self._vm.on_hover_key = self._vm_hover_sig.emit
            self._vm.on_note = lambda t: self._vm_note_sig.emit(str(t))
            self._vm.on_key_typed = lambda t: self._vm_note_sig.emit(f"⌨ {t}")
            gc.on_tracking = self._vm.handle_tracking
        except Exception as e:
            self._log_sig.emit(f"ERR: Virtual mouse init — {e}")
            self._vm = None

    def _local_gesture_deps(self) -> dict:
        """Fallback gesture deps (no StateMachine wired): UI-local actions only."""
        return {
            "toggle_mute": lambda: self._toggle_mute_sig.emit(),
            "cycle_view":  lambda d: self._view_cycle_sig.emit(int(d)),
            "open_settings": self._open_settings,
            "log":         lambda t: self._log_sig.emit(t),
        }

    def _on_gesture_flash(self, text: str):
        """Slot — brief HUD confirmation flash (gesture feedback, main thread)."""
        self.hud.flash(text)

    def _cycle_hud_view(self, direction: int):
        """Slot — cycle the HUD core visual style (a.k.a. dashboard view)."""
        styles = [
            "particle_sphere", "digital_globe", "neural_burst", "synaptic_bloom",
            "orbital_rings", "wireframe_lattice", "pulse_grid", "global_track",
            "aurora_veil", "starfield_vortex", "leaf_bloom", "silk_ribbon",
            "hex_swarm", "waveform_orb", "mark_xxxix",
        ]
        current = getattr(C, "CORE_STYLE", "particle_sphere")
        try:
            idx = styles.index(current)
        except ValueError:
            idx = 0
        nxt = styles[(idx + (1 if direction > 0 else -1)) % len(styles)]
        setattr(C, "CORE_STYLE", nxt)
        self.hud.update()
        self._log.append_log(f"SYS: HUD view → {nxt}")

    def _show_confirm_req(self, title: str, text: str, state):
        """Slot (main thread): consequential-action confirmation dialog.

        ``state`` is a request-specific ``ConfirmationRequest``; the answer is
        written into THAT object only — never into shared state — so
        concurrent confirmations cannot consume each other's responses.
        Defaults to No on dialog kill/ESC/error — fail closed."""
        try:
            choice = QMessageBox.question(
                self,
                title[:80] or "Confirm action",
                text[:600] or "Proceed?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
                QMessageBox.StandardButton.No,
            )
            state.answer = (choice == QMessageBox.StandardButton.Yes)
        except Exception:
            state.answer = False
        finally:
            try:
                state.event.set()
            except Exception:
                pass

    def _start_gesture_camera(self, reason: str = "button", switch_view: bool = True) -> bool:
        """Start the gesture/camera pipeline (idempotent). Returns True if the
        camera is live, False if deps are missing or the device failed to open.

        Shared by the manual HUD button and the virtual-mouse enable path.

        ``switch_view`` controls whether the HUD flips to the camera page:
        - the manual "Camera Gesture Mode" button passes the default ``True``
          (start the camera AND show the camera feed — the expected UX for an
          explicit click);
        - the passive virtual-mouse auto-arm (``virtual_mouse_enabled`` at
          startup / in settings) passes ``False`` so the camera starts silently
          in the background and the HUD STAYS on the normal voice page.
        """
        self._init_gesture()
        if not self._gesture or not self._gesture.available:
            self._gesture_btn.setChecked(False)
            self._log.append_log("ERR: Gesture not available — install mediapipe + opencv-python")
            return False
        if self._gesture_active:
            return True
        # Pass the user's pinned camera_index (AppConfig) if set; otherwise the
        # controller auto-detects by scanning indices 0..3 (see _open_camera).
        _cam_idx = None
        if self._app_config is not None:
            _cam_idx = getattr(self._app_config, "camera_index", None)
        if not self._gesture.start(camera_id=_cam_idx):
            self._gesture_btn.setChecked(False)
            self._log.append_log(
                "ERR: Camera failed to open — is it in use by another app, "
                "or blocked by permissions?")
            return False
        self._gesture_active = True
        if switch_view:
            self._hud_cam_stack.setCurrentIndex(1)
        self._gesture_btn.setChecked(True)
        self._log.append_log(
            f"SYS: Gesture control activated ({reason}) — camera feed active")
        return True

    def _stop_gesture_camera(self, reason: str = "button", switch_view: bool = True):
        """Stop the gesture/camera pipeline (idempotent).  ``switch_view`` is
        the mirror of ``_start_gesture_camera``: the manual button flips back
        to the voice HUD; a passive virtual-mouse disarm leaves the current
        page untouched."""
        if not self._gesture_active:
            self._gesture_btn.setChecked(False)
            return
        self._gesture.stop()
        self._gesture_active = False
        if switch_view:
            self._hud_cam_stack.setCurrentIndex(0)
        self._cam_live_lbl.clear()
        self._gesture_btn.setChecked(False)
        self._log.append_log(f"SYS: Gesture control deactivated ({reason})")

    def _toggle_gesture_mode(self):
        if self._gesture_active:
            self._stop_gesture_camera()
        else:
            self._start_gesture_camera()

    def _apply_virtual_mouse_enabled(self, enabled: bool):
        """Qt-main-thread slot: arm/disarm the virtual-mouse feature.

        Enabling ensures the gesture/camera pipeline is running so the raw
        landmark stream reaches the VirtualMachine (this was the gap: the
        config flag alone never started the camera).  Disabling exits MOUSE
        mode and stops a pipeline you auto-started.

        Idempotent: a single settings save funnels into BOTH this direct call
        (via ``applied``) and a queued call (via the config bus), so the same
        logical change would otherwise trigger two camera restarts.  The early
        returns below make repeated same-state calls true no-ops — the camera
        is touched at most once per real on/off transition.
        """
        if not enabled:
            if self._vm is not None and self._vm.is_active:
                self._vm.toggle_mode(reason="Config disabled")
            self._vm_active = False
            if self._vm_badge is not None:
                self._vm_badge.hide()
            if self._kbd_overlay is not None and self._kbd_overlay.isVisible():
                self._kbd_overlay.hide()
            self._kbd_btn.setChecked(False)
            if self._vm_auto_camera and self._gesture_active:
                self._stop_gesture_camera(reason="virtual mouse disabled", switch_view=False)
            self._vm_auto_camera = False
            return

        if self._vm_auto_camera and self._gesture_active:
            # Already armed and streaming: nothing to do (second enable that
            # slides in from the config bus / a repeat save must not reopen).
            return
        if self._start_gesture_camera(reason="virtual mouse enabled", switch_view=False):
            self._vm_auto_camera = True
            self._update_vm_from_config()
            self._log.append_log(
                "SYS: Virtual mouse armed — hold a fist 1.5s to enable cursor")

    # ── Virtual mouse / keyboard ───────────────────────────────────────────

    def _update_vm_from_config(self):
        """Re-read the virtual-mouse tunables from the shared AppConfig
        (called after the HUD settings panel applies)."""
        if self._vm is None or self._app_config is None:
            return
        from core.vision.virtual_mouse import VirtualMachineConfig
        self._vm.config = VirtualMachineConfig.from_app_config(self._app_config)

    def _vm_exit_shortcut(self):
        """Escape while focused: always drop back to normal gesture mode."""
        if self._vm is not None and self._vm.is_active:
            self._vm.toggle_mode(reason="Escape")
            self._vm_active = False
            if self._vm_badge is not None:
                self._vm_badge.hide()

    def _toggle_keyboard(self):
        """Show/hide the floating on-screen QWERTY overlay (VM mode only)."""
        if self._vm is None or not self._vm_active:
            self._log.append_log(
                "SYS: Enable virtual mouse mode first (hold a fist 1.5s)")
            self._kbd_btn.setChecked(False)
            return
        if self._kbd_overlay is None:
            self._kbd_overlay = VirtualKeyboardOverlay()
        if self._kbd_overlay.isVisible():
            self._kbd_overlay.hide()
            self._kbd_btn.setChecked(False)
        else:
            self._place_keyboard()
            self._kbd_overlay.show()
            self._kbd_btn.setChecked(True)
        self._sync_keyboard_overlay()

    def _place_keyboard(self):
        """Anchor the floating keyboard to the screen's bottom-right corner."""
        if self._kbd_overlay is None:
            return
        screen = QApplication.primaryScreen().availableGeometry()
        ow, oh = VirtualKeyboardOverlay._OW, VirtualKeyboardOverlay._OH
        self._kbd_overlay.setGeometry(
            screen.right() - ow - 24, screen.bottom() - oh - 24, ow, oh,
        )

    def _sync_keyboard_overlay(self):
        """Register the overlay's on-screen rectangle with the VM so dwell /
        pinch hit-testing matches what the user sees."""
        if self._vm is None:
            return
        visible = bool(
            self._vm_active and self._kbd_overlay is not None
            and self._kbd_overlay.isVisible()
        )
        bounds = None
        if visible and self._kbd_overlay is not None:
            bounds = self._kbd_overlay.screen_rect()
        self._vm.set_keyboard_overlay(visible, bounds)

    def _on_vm_mode(self, mode):
        """Slot (queued) — update HUD indicator when virtual-mouse mode flips."""
        active = bool(
            mode is not None and getattr(mode, "value", None) in ("mouse", "MOUSE")
        )
        self._vm_active = active
        if self._vm_badge is not None:
            self._vm_badge.setVisible(active)
            if active:
                self._vm_badge.adjustSize()
                cw = self.centralWidget()
                self._vm_badge.setGeometry(
                    cw.width() - self._vm_badge.width() - 16, 10,
                    self._vm_badge.width(), self._vm_badge.height())
                self._vm_badge.raise_()
        if self._vm is not None:
            if active:
                self._sync_keyboard_overlay()
            else:
                self._vm.set_keyboard_overlay(False)
        if self._kbd_overlay is not None and self._kbd_overlay.isVisible():
            self._kbd_overlay.set_hovered_key(None)
        self.hud.flash(
            "◈ VIRTUAL MOUSE ON — fist to exit" if active
            else "VIRTUAL MOUSE OFF")

    def _on_vm_hover(self, key):
        """Slot (queued) — highlight the keyboard key under the virtual cursor."""
        if self._kbd_overlay is not None:
            self._kbd_overlay.set_hovered_key(str(key) if key else None)

    def toggle_virtual_mouse(self) -> bool:
        """Thread-safe: flip virtual-mouse mode (voice-intent path)."""
        if self._vm is None:
            return False
        self._vm.toggle_mode(reason="voice")
        return True

    def set_virtual_mouse(self, active: bool) -> bool:
        """Thread-safe: set virtual-mouse mode on/off (voice-intent path)."""
        if self._vm is None:
            return False
        self._vm.set_mouse_mode(bool(active), reason="voice")
        return True

    def _show_camera_frame(self, img_bytes: bytes):
        """Slot — display camera preview overlay (main thread)."""
        self._cam_preview.show_frame(img_bytes)
        cw = self.centralWidget()
        pw = _CameraPreview._W
        ph = self._cam_preview.height()
        self._cam_preview.setGeometry(
            cw.width() - _RIGHT_W - pw - 12,
            cw.height() - ph - 28,
            pw, ph,
        )

    # --- Live camera stream in HUD area ------------------------------------
    def _on_cam_stream(self, start: bool) -> None:
        if start:
            self._hud_cam_stack.setCurrentIndex(1)
        else:
            self._hud_cam_stack.setCurrentIndex(0)
            self._cam_live_lbl.clear()

    def _on_cam_frame(self, data: bytes) -> None:
        px = QPixmap()
        px.loadFromData(data)
        if not px.isNull():
            w, h = self._cam_live_lbl.width(), self._cam_live_lbl.height()
            if w > 1 and h > 1:
                self._cam_live_lbl.setPixmap(
                    px.scaled(w, h,
                              Qt.AspectRatioMode.KeepAspectRatio,
                              Qt.TransformationMode.FastTransformation)
                )

    def start_camera_stream(self) -> None:
        self._cam_stop.clear()
        self._cam_stream_sig.emit(True)
        t = threading.Thread(target=self._cam_loop, daemon=True, name="cam-stream")
        t.start()

    def _cam_loop(self) -> None:
        try:
            import cv2
            cam_idx = 0
            try:
                import json as _j
                cfg = _j.loads((CONFIG_DIR / "api_keys.json").read_text())
                cam_idx = int(cfg.get("camera_index", 0))
            except Exception:
                pass
            try:
                backend = cv2.CAP_DSHOW if _OS == "Windows" else cv2.CAP_ANY
            except AttributeError:
                backend = 0
            cap = cv2.VideoCapture(cam_idx, backend)
            if not cap.isOpened():
                cap = cv2.VideoCapture(0)
            if not cap.isOpened():
                return
            cap.set(cv2.CAP_PROP_FRAME_WIDTH, 640)
            cap.set(cv2.CAP_PROP_FRAME_HEIGHT, 480)
            for _ in range(5):
                cap.read()
            _skip = 0
            while not self._cam_stop.wait(0.033) and cap.isOpened():
                ret, frame = cap.read()
                if not ret or frame is None:
                    continue
                _skip += 1
                if _skip % 2 != 0:
                    continue
                _, buf = cv2.imencode(".jpg", frame, [cv2.IMWRITE_JPEG_QUALITY, 55])
                self._cam_frame_sig.emit(buf.tobytes())
            cap.release()
        except Exception as e:
            logger.error("Camera Stream error: %s", e)
        finally:
            self._cam_stream_sig.emit(False)

    def stop_camera_stream(self) -> None:
        self._cam_stop.set()

    # ------------------------------------------------------------------
    # Icon generation — arc-reactor style, rendered with Pillow
    # ------------------------------------------------------------------
    @staticmethod
    def _build_jarvis_icon(out_path: Path) -> bool:
        """
        Render a JARVIS arc-reactor icon at 4× resolution and downsample
        for crisp results at all sizes. Saves a multi-res .ico to out_path.
        Returns True on success.
        """
        try:
            import math
            import PIL.Image
            import PIL.ImageDraw
            import PIL.ImageFilter
        except ImportError:
            return False

        CYAN   = (0, 212, 255)
        DIM    = (0, 100, 140)
        DARK   = (0, 6, 10)
        GLOW   = (0, 160, 200)
        WHITE  = (220, 240, 255)

        def _render(sz: int) -> PIL.Image.Image:
            S  = sz * 4                     # draw at 4× then downscale
            img = PIL.Image.new("RGBA", (S, S), (0, 0, 0, 0))
            d   = PIL.ImageDraw.Draw(img)
            cx = cy = S // 2

            # ── filled background circle ──────────────────────────────────
            R = S // 2 - 2
            d.ellipse([cx-R, cy-R, cx+R, cy+R], fill=(*DARK, 255))

            # ── outer border ring ─────────────────────────────────────────
            lw = max(2, S // 40)
            d.ellipse([cx-R, cy-R, cx+R, cy+R],
                      outline=(*CYAN, 220), width=lw)

            # ── mid decorative ring ───────────────────────────────────────
            R2 = int(R * 0.72)
            d.ellipse([cx-R2, cy-R2, cx+R2, cy+R2],
                      outline=(*DIM, 180), width=max(1, lw // 2))

            # ── 6 radial spokes (hex bolt) ────────────────────────────────
            R_inner = int(R * 0.30)
            R_outer = int(R * 0.62)
            spoke_w = max(1, S // 80)
            for i in range(6):
                angle = math.radians(i * 60 - 30)
                x1 = cx + int(R_inner * math.cos(angle))
                y1 = cy + int(R_inner * math.sin(angle))
                x2 = cx + int(R_outer * math.cos(angle))
                y2 = cy + int(R_outer * math.sin(angle))
                d.line([x1, y1, x2, y2], fill=(*GLOW, 200), width=spoke_w)

            # ── 6 tick marks on outer ring ────────────────────────────────
            for i in range(6):
                angle = math.radians(i * 60)
                for dr in range(lw * 2):
                    rx = (R - lw - dr)
                    d.point(
                        [cx + int(rx * math.cos(angle)),
                         cy + int(rx * math.sin(angle))],
                        fill=(*WHITE, 220),
                    )

            # ── inner glowing ring ────────────────────────────────────────
            Ri = int(R * 0.26)
            d.ellipse([cx-Ri, cy-Ri, cx+Ri, cy+Ri],
                      outline=(*CYAN, 255), width=max(2, lw))

            # ── bright glow soft blur applied before core ─────────────────
            # (draw a slightly larger cyan circle on a separate layer)
            glow_layer = PIL.Image.new("RGBA", (S, S), (0, 0, 0, 0))
            gd = PIL.ImageDraw.Draw(glow_layer)
            Rc = int(R * 0.13)
            gd.ellipse([cx-Rc*2, cy-Rc*2, cx+Rc*2, cy+Rc*2],
                       fill=(*CYAN, 110))
            glow_layer = glow_layer.filter(PIL.ImageFilter.GaussianBlur(S // 14))
            img = PIL.Image.alpha_composite(img, glow_layer)
            d   = PIL.ImageDraw.Draw(img)

            # ── core dot ──────────────────────────────────────────────────
            d.ellipse([cx-Rc, cy-Rc, cx+Rc, cy+Rc], fill=(*WHITE, 255))

            # ── downscale to target size ──────────────────────────────────
            return img.resize((sz, sz), PIL.Image.LANCZOS)

        try:
            sizes  = [256, 128, 64, 48, 32, 16]
            frames = [_render(s) for s in sizes]
            frames[0].save(
                out_path,
                format="ICO",
                append_images=frames[1:],
                sizes=[(s, s) for s in sizes],
            )
            return True
        except Exception as e:
            logger.warning("Shortcut Icon generation failed: %s", e)
            return False

    @staticmethod
    def _create_lnk_windows(lnk: str, target: str, args: str,
                             work_dir: str, icon_loc: str) -> None:
        """
        Create a Windows .lnk shortcut WITHOUT launching PowerShell or cmd.
        Tries win32com (pywin32) first; falls back to wscript.exe + VBScript.
        wscript.exe is a GUI-mode host — it never opens a console window.
        """
        _asst = get_assistant_name().strip() or "Assistant"
        # ── Option 1: pywin32 (pure Python COM, zero subprocess) ──────────
        try:
            from win32com.client import Dispatch   # type: ignore
            sh = Dispatch("WScript.Shell")
            sc = sh.CreateShortCut(lnk)
            sc.TargetPath       = target
            sc.Arguments        = f'"{args}"'
            sc.WorkingDirectory = work_dir
            sc.Description      = f"{_asst} AI Assistant"
            sc.IconLocation     = icon_loc
            sc.save()
            return
        except ImportError:
            pass

        # ── Option 2: wscript.exe + VBScript (always available on Windows,
        #    GUI-mode executable — never opens a console window) ────────────
        vbs = "\n".join([
            'Set ws = CreateObject("WScript.Shell")',
            f'Set sc = ws.CreateShortcut("{lnk}")',
            f'sc.TargetPath = "{target}"',
            f'sc.Arguments = Chr(34) & "{args}" & Chr(34)',
            f'sc.WorkingDirectory = "{work_dir}"',
            f'sc.Description = "{_asst} AI Assistant"',
            f'sc.IconLocation = "{icon_loc}"',
            'sc.Save',
        ])
        import tempfile
        fd, tmp = tempfile.mkstemp(suffix=".vbs")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                f.write(vbs)
            proc = subprocess.Popen(
                ["wscript.exe", "/nologo", tmp],
                creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NO_WINDOW,
            )
            proc.wait(timeout=10)
        finally:
            try:
                os.unlink(tmp)
            except Exception:
                pass

    @staticmethod
    def _get_desktop_dir() -> Path:
        """
        Resolve the user's REAL desktop directory instead of assuming
        ~/Desktop, which breaks when:
          • OneDrive "Known Folder Move" relocates the desktop
            (C:/Users/x/OneDrive/Desktop) — very common on Win 10/11;
          • the XDG desktop is localized on Linux (~/Masaüstü,
            ~/Schreibtisch, ~/Bureau, …).
        Falls back to ~/Desktop only as a last resort.
        """
        home = Path.home()
        _os = platform.system()

        if _os == "Windows":
            # ── 1) SHGetKnownFolderPath(FOLDERID_Desktop) — the canonical
            #       answer; follows OneDrive redirection. No dependencies. ──
            try:
                import ctypes
                from ctypes import wintypes

                class _GUID(ctypes.Structure):
                    _fields_ = [("Data1", wintypes.DWORD),
                                ("Data2", wintypes.WORD),
                                ("Data3", wintypes.WORD),
                                ("Data4", ctypes.c_ubyte * 8)]

                # FOLDERID_Desktop {B4BFCC3A-DB2C-424C-B029-7FE99A87C641}
                fid = _GUID(0xB4BFCC3A, 0xDB2C, 0x424C,
                            (ctypes.c_ubyte * 8)(0xB0, 0x29, 0x7F, 0xE9,
                                                 0x9A, 0x87, 0xC6, 0x41))
                buf = ctypes.c_wchar_p()
                if ctypes.windll.shell32.SHGetKnownFolderPath(
                        ctypes.byref(fid), 0, None, ctypes.byref(buf)) == 0:
                    p = Path(buf.value)
                    ctypes.windll.ole32.CoTaskMemFree(buf)
                    if p.is_dir():
                        return p
            except Exception:
                pass

            # ── 2) Registry: User Shell Folders (may contain %VARS%) ──────
            try:
                import winreg
                with winreg.OpenKey(
                        winreg.HKEY_CURRENT_USER,
                        r"Software\Microsoft\Windows\CurrentVersion"
                        r"\Explorer\User Shell Folders") as key:
                    val, _t = winreg.QueryValueEx(key, "Desktop")
                p = Path(os.path.expandvars(val))
                if p.is_dir():
                    return p
            except Exception:
                pass

        elif _os == "Linux":
            # ── xdg-user-dir honours localized names (~/Masaüstü, …) ──────
            try:
                out = subprocess.run(["xdg-user-dir", "DESKTOP"],
                                     capture_output=True, text=True, timeout=5)
                p = Path(out.stdout.strip())
                if out.stdout.strip() and p != home and p.is_dir():
                    return p
            except Exception:
                pass
            try:
                cfg = home / ".config" / "user-dirs.dirs"
                for line in cfg.read_text(encoding="utf-8").splitlines():
                    line = line.strip()
                    if line.startswith("XDG_DESKTOP_DIR"):
                        val = line.split("=", 1)[1].strip().strip('"')
                        p = Path(val.replace("$HOME", str(home)))
                        if p != home and p.is_dir():
                            return p
            except Exception:
                pass

        # macOS: ~/Desktop is always the real path (localization is
        # display-only). Everything else lands here as a last resort.
        return home / "Desktop"

    def _create_desktop_shortcut(self):
        """
        Create a desktop shortcut on Windows / macOS / Linux.
        Never opens a terminal, console, or PowerShell window on any platform.
        """
        import stat as _stat
        script  = Path(__file__).resolve().parent / "main.py"
        python  = Path(sys.executable)
        desktop = self._get_desktop_dir()

        _asst = get_assistant_name().strip() or "Assistant"
        _disp = _asst.upper()
        _invalid = '<>:"/\\|?*'
        _file = "".join("-" if c in _invalid or ord(c) < 32 else c for c in _asst).strip() or "Assistant"
        _plist = _asst.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")

        # Arc-reactor icon (.ico — also exported as .png for Linux/macOS)
        ico_path = Path(__file__).resolve().parent / "config" / "jarvis.ico"
        if not ico_path.exists():
            self._build_jarvis_icon(ico_path)

        try:
            _os = platform.system()

            # ── Windows ───────────────────────────────────────────────────────
            if _os == "Windows":
                pythonw  = python.parent / "pythonw.exe"
                target   = str(pythonw if pythonw.exists() else python)
                lnk      = str(desktop / f"{_file}.lnk")
                icon_loc = str(ico_path) if ico_path.exists() else f"{target},0"
                self._create_lnk_windows(lnk, target, str(script),
                                         str(script.parent), icon_loc)

            # ── macOS — proper .app bundle (no Terminal window) ───────────────
            elif _os == "Darwin":
                app     = desktop / f"{_file}.app"
                mac_dir = app / "Contents" / "MacOS"
                res_dir = app / "Contents" / "Resources"
                mac_dir.mkdir(parents=True, exist_ok=True)
                res_dir.mkdir(exist_ok=True)

                # Launcher executable (bash — runs as background process,
                # macOS does NOT open Terminal for executables inside .app bundles)
                launcher = mac_dir / _file
                launcher.write_text(
                    "#!/usr/bin/env bash\n"
                    f'cd "{script.parent}"\n'
                    f'exec "{python}" "{script}"\n'
                )
                launcher.chmod(launcher.stat().st_mode
                               | _stat.S_IEXEC | _stat.S_IXGRP | _stat.S_IXOTH)

                # Minimal Info.plist (required for .app recognition)
                (app / "Contents" / "Info.plist").write_text(
                    '<?xml version="1.0" encoding="UTF-8"?>\n'
                    '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
                    '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
                    '<plist version="1.0"><dict>\n'
                    '  <key>CFBundleExecutable</key><string>JARVIS</string>\n'
                    '  <key>CFBundleIdentifier</key>'
                    '<string>com.jarvis.assistant</string>\n'
                    f'  <key>CFBundleName</key><string>{_plist}</string>\n'
                    '  <key>CFBundlePackageType</key><string>APPL</string>\n'
                    '  <key>CFBundleVersion</key><string>1.0</string>\n'
                    '</dict></plist>\n'
                )

                # Optional: copy icon as .icns (skip silently if Pillow is missing)
                try:
                    import PIL.Image
                    icns = res_dir / "AppIcon.icns"
                    PIL.Image.open(ico_path).save(icns, format="ICNS")
                    # Inject icon reference into plist
                    plist = app / "Contents" / "Info.plist"
                    txt = plist.read_text()
                    plist.write_text(
                        txt.replace(
                            '</dict></plist>',
                            '  <key>CFBundleIconFile</key>'
                            '<string>AppIcon</string>\n</dict></plist>\n',
                        )
                    )
                except Exception:
                    pass  # icon is optional

            # ── Linux — .desktop file (Terminal=false, no console) ────────────
            else:
                # Export .ico → .png for better desktop integration
                png_path = ico_path.with_suffix(".png")
                if not png_path.exists() and ico_path.exists():
                    try:
                        import PIL.Image
                        PIL.Image.open(ico_path).resize(
                            (256, 256), PIL.Image.LANCZOS
                        ).save(png_path, format="PNG")
                    except Exception:
                        png_path = ico_path  # fallback to .ico

                icon_line = f"Icon={png_path}\n" if png_path.exists() else ""
                desk = desktop / f"{_file}.desktop"
                desk.write_text(
                    "[Desktop Entry]\n"
                    f"Name={_disp}\n"
                    f"Exec={python} {script}\n"
                    f"Path={script.parent}\n"
                    "Type=Application\n"
                    "Terminal=false\n"
                    "Categories=Utility;\n"
                    + icon_line
                )
                desk.chmod(desk.stat().st_mode | 0o755)

            self._log.append_log(f"SYS: Desktop shortcut created — {_disp}")
        except Exception as e:
            self._log.append_log(f"ERR: Shortcut failed — {e}")

    def _toggle_fullscreen(self):
        if self.isFullScreen():
            self.showNormal()
        else:
            self.showFullScreen()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        cw = self.centralWidget()
        if self._overlay and self._overlay.isVisible():
            ow, oh = 460, 390
            self._overlay.setGeometry(
                (cw.width()  - ow) // 2,
                (cw.height() - oh) // 2,
                ow, oh,
            )
        if self._remote_overlay and self._remote_overlay.isVisible():
            ow, oh = RemoteKeyOverlay._OW, RemoteKeyOverlay._OH
            self._remote_overlay.setGeometry(
                (cw.width()  - ow) // 2,
                (cw.height() - oh) // 2,
                ow, oh,
            )
        if self._customize_overlay and self._customize_overlay.isVisible():
            ow, oh = CustomizeOverlay._OW, CustomizeOverlay._OH
            oh = min(oh, cw.height() - 16)
            screen_w = QApplication.primaryScreen().availableGeometry().width()
            ow = min(ow, max(360, int(screen_w * 0.9)))
            self._customize_overlay.setGeometry(
                (cw.width()  - ow) // 2,
                (cw.height() - oh) // 2,
                ow, oh,
            )
        # Camera preview — bottom-right corner of the center/HUD area
        pw = _CameraPreview._W
        ph = self._cam_preview.height() or _CameraPreview._H
        self._cam_preview.setGeometry(
            cw.width() - _RIGHT_W - pw - 12,
            cw.height() - ph - 28,
            pw, ph,
        )
        # Clipboard panel — bottom-center
        if hasattr(self, '_clipboard_panel') and self._clipboard_panel.isVisible():
            self._position_clipboard_panel()
        # Quick drawer — reposition if open
        if hasattr(self, '_quick_drawer') and self._quick_drawer.isVisible():
            self._position_quick_drawer()
        # Virtual mouse badge — top-right corner
        if self._vm_badge is not None and self._vm_badge.isVisible():
            self._vm_badge.adjustSize()
            self._vm_badge.setGeometry(
                cw.width() - self._vm_badge.width() - 16, 10,
                self._vm_badge.width(), self._vm_badge.height())
        if self._kbd_overlay is not None and self._kbd_overlay.isVisible():
            self._place_keyboard()
            self._sync_keyboard_overlay()

    def _update_metrics(self):
        snap = _metrics.snapshot()
        mbars = getattr(self, '_mbars', None)
        if not mbars:
            return

        # CPU
        cpu = snap["cpu"]
        mbars["cpu"][0].setText(f"{cpu:.0f}%")
        mbars["cpu"][1].setValue(int(cpu))

        # MEM
        mem = snap["mem"]
        mbars["mem"][0].setText(f"{mem:.0f}%")
        mbars["mem"][1].setValue(int(mem))

        # NET
        net = snap["net"]
        if net < 1.0:
            net_str = f"{net*1024:.0f}KB/s"
        else:
            net_str = f"{net:.1f}MB/s"
        net_pct = min(100, net * 10)
        mbars["net"][0].setText(net_str)
        mbars["net"][1].setValue(int(net_pct))

        # GPU
        gpu = snap["gpu"]
        if gpu >= 0:
            mbars["gpu"][0].setText(f"{gpu:.0f}%")
            mbars["gpu"][1].setValue(int(gpu))
        else:
            mbars["gpu"][0].setText("N/A")
            mbars["gpu"][1].setValue(0)

        # TMP
        tmp = snap["tmp"]
        if tmp >= 0:
            tmp_pct = min(100, (tmp / 100) * 100)
            mbars["tmp"][0].setText(f"{tmp:.0f}°C")
            mbars["tmp"][1].setValue(int(tmp_pct))
        else:
            mbars["tmp"][0].setText("N/A")
            mbars["tmp"][1].setValue(0)

        try:
            boot_t  = psutil.boot_time()
            elapsed = time.time() - boot_t
            h = int(elapsed // 3600)
            m = int((elapsed % 3600) // 60)
            self._uptime_lbl.setText(f"UP  {h:02d}:{m:02d}")
        except Exception:
            self._uptime_lbl.setText("UP  --:--")

        try:
            proc_count = len(psutil.pids())
            self._proc_lbl.setText(f"PROC  {proc_count}")
        except Exception:
            self._proc_lbl.setText("PROC  --")


    def _build_header(self) -> QWidget:
        w = QWidget()
        w.setFixedHeight(54)
        w.setStyleSheet(f"background: {C.DARK}; border-bottom: 1px solid {C.BORDER_B};")
        lay = QHBoxLayout(w)
        lay.setContentsMargins(16, 0, 16, 0)

        def _badge(txt, color=C.TEXT_MED):
            l = QLabel(txt)
            l.setFont(QFont("Courier New", 8))
            l.setStyleSheet(f"color: {color}; background: transparent;")
            return l

        self._brand_lbl = _badge(self._assistant_name.upper(), C.PRI_DIM)
        lay.addWidget(self._brand_lbl)
        lay.addSpacing(8)
        self._drawer_btn = QPushButton("⚙")
        self._drawer_btn.setFixedSize(26, 26)
        self._drawer_btn.setFont(QFont("Courier New", 11))
        self._drawer_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._drawer_btn.setToolTip("Settings & Controls")
        self._drawer_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.TEXT_DIM};
                border: 1px solid {C.BORDER}; border-radius: 4px;
            }}
            QPushButton:hover {{ color: {C.PRI}; border-color: {C.PRI_DIM}; }}
            QPushButton:checked {{ color: {C.PRI}; border-color: {C.PRI}; background: {C.PRI_GHO}; }}
        """)
        self._drawer_btn.setCheckable(True)
        self._drawer_btn.clicked.connect(self._toggle_drawer)
        lay.addWidget(self._drawer_btn)

        # ── Capabilities ("what can you do?") ───────────────────────────────
        self._caps_btn = QPushButton("?")
        self._caps_btn.setFixedSize(26, 26)
        self._caps_btn.setFont(QFont("Courier New", 11, QFont.Weight.Bold))
        self._caps_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._caps_btn.setToolTip("What can I do? (F1)")
        self._caps_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.TEXT_DIM};
                border: 1px solid {C.BORDER}; border-radius: 4px;
            }}
            QPushButton:hover {{ color: {C.PRI}; border-color: {C.PRI_DIM}; }}
        """)
        self._caps_btn.clicked.connect(self._open_capabilities)
        lay.addSpacing(2)
        lay.addWidget(self._caps_btn)

        # ── Gesture / Camera toggle ──────────────────────────────────────────
        self._gesture_btn = QPushButton("◎")
        self._gesture_btn.setFixedSize(26, 26)
        self._gesture_btn.setFont(QFont("Courier New", 10))
        self._gesture_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._gesture_btn.setToolTip("Camera Gesture Mode")
        self._gesture_btn.setCheckable(True)
        self._gesture_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.TEXT_DIM};
                border: 1px solid {C.BORDER}; border-radius: 4px;
            }}
            QPushButton:hover {{ color: {C.PRI}; border-color: {C.PRI_DIM}; }}
            QPushButton:checked {{
                color: {C.GREEN}; border-color: {C.GREEN};
                background: rgba(0,255,136,0.08);
            }}
        """)
        self._gesture_btn.clicked.connect(self._toggle_gesture_mode)
        lay.addSpacing(4)
        lay.addWidget(self._gesture_btn)

        # ── On-screen keyboard toggle (virtual mouse mode) ──────────────────
        self._kbd_btn = QPushButton("⌨")
        self._kbd_btn.setFixedSize(26, 26)
        self._kbd_btn.setFont(QFont("Courier New", 10))
        self._kbd_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._kbd_btn.setToolTip("Virtual keyboard (virtual mouse mode)")
        self._kbd_btn.setCheckable(True)
        self._kbd_btn.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.TEXT_DIM};
                border: 1px solid {C.BORDER}; border-radius: 4px;
            }}
            QPushButton:hover {{ color: {C.PRI}; border-color: {C.PRI_DIM}; }}
            QPushButton:checked {{
                color: {C.GREEN}; border-color: {C.GREEN};
                background: rgba(0,255,136,0.08);
            }}
        """)
        self._kbd_btn.clicked.connect(self._toggle_keyboard)
        lay.addSpacing(4)
        lay.addWidget(self._kbd_btn)

        lay.addStretch()

        mid = QVBoxLayout(); mid.setSpacing(1)
        _disp = self._assistant_name.upper()
        self._title_lbl = QLabel(_disp)
        self._title_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._title_lbl.setFont(QFont("Courier New", 17, QFont.Weight.Bold))
        self._title_lbl.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        mid.addWidget(self._title_lbl)
        self._sub_lbl = QLabel(get_subtitle())
        self._sub_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._sub_lbl.setFont(QFont("Courier New", 7))
        self._sub_lbl.setStyleSheet(f"color: {C.PRI_DIM}; background: transparent;")
        mid.addWidget(self._sub_lbl)
        lay.addLayout(mid)
        lay.addStretch()

        right_col = QVBoxLayout(); right_col.setSpacing(2)
        self._clock_lbl = QLabel("00:00:00")
        self._clock_lbl.setFont(QFont("Courier New", 14, QFont.Weight.Bold))
        self._clock_lbl.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        self._clock_lbl.setAlignment(Qt.AlignmentFlag.AlignRight)
        right_col.addWidget(self._clock_lbl)
        self._date_lbl = QLabel("")
        self._date_lbl.setFont(QFont("Courier New", 7))
        self._date_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        self._date_lbl.setAlignment(Qt.AlignmentFlag.AlignRight)
        right_col.addWidget(self._date_lbl)
        lay.addLayout(right_col)
        return w

    def _tick_clock(self):
        self._clock_lbl.setText(time.strftime("%H:%M:%S"))
        self._date_lbl.setText(time.strftime("%a %d %b %Y"))

    def _build_left_panel(self) -> QWidget:
        w = QWidget()
        w.setFixedWidth(_LEFT_W)
        w.setStyleSheet(f"background: {C.DARK}; border-right: 1px solid {C.BORDER};")
        lay = QVBoxLayout(w)
        lay.setContentsMargins(8, 10, 8, 10)
        lay.setSpacing(6)

        hdr = QLabel("◈ STATUS")
        hdr.setFont(QFont("Courier New", 7, QFont.Weight.Bold))
        hdr.setStyleSheet(f"color: {C.PRI}; background: transparent; "
                          f"border-bottom: 1px solid {C.BORDER}; padding-bottom: 4px;")
        lay.addWidget(hdr)
        lay.addSpacing(2)

        lay.addStretch()

        for txt, col in [
            ("AI CORE\nACTIVE",  C.GREEN),
            ("SEC\nCLEARED",     C.PRI),
            ("PROTOCOL\nXLIX",   C.TEXT_DIM),
        ]:
            lbl = QLabel(txt)
            lbl.setFont(QFont("Courier New", 7, QFont.Weight.Bold))
            lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
            lbl.setStyleSheet(
                f"color: {col}; background: {C.PANEL2};"
                f"border: 1px solid {C.BORDER_A}; border-radius: 3px; padding: 4px;"
            )
            lay.addWidget(lbl)

        return w

    # ── Right Panel (unified: metrics, log, files, command, settings) ──────

    def _build_right_panel(self) -> QWidget:
        """Build the unified right panel with metrics, log, files, command, and settings."""
        w = QWidget()
        w.setFixedWidth(_RIGHT_W)
        w.setStyleSheet(f"background: {C.DARK}; border-left: 1px solid {C.BORDER};")

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        scroll.setStyleSheet(f"""
            QScrollArea {{ background: transparent; border: none; }}
            QScrollBar:vertical {{ width: 4px; background: {C.BG}; }}
            QScrollBar::handle:vertical {{ background: {C.BORDER_B}; border-radius: 2px; }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
        """)

        content = QWidget()
        content.setStyleSheet("background: transparent;")
        lay = QVBoxLayout(content)
        lay.setContentsMargins(8, 10, 8, 10)
        lay.setSpacing(6)

        # ── System Metrics ──────────────────────────────────────────────────
        hdr = QLabel("◈ SYSTEM METRICS")
        hdr.setFont(QFont("Courier New", 7, QFont.Weight.Bold))
        hdr.setStyleSheet(f"color: {C.PRI}; background: transparent; "
                          f"border-bottom: 1px solid {C.BORDER}; padding-bottom: 4px;")
        lay.addWidget(hdr)
        lay.addSpacing(2)

        self._mbars = {}
        for lbl, color, key in [
            ("CPU", C.PRI, "cpu"),
            ("MEM", C.ACC2, "mem"),
            ("GPU", C.ACC, "gpu"),
            ("NET", C.GREEN, "net"),
            ("TMP", "#ff6688", "tmp"),
        ]:
            row = QWidget()
            row.setFixedHeight(32)
            rl = QHBoxLayout(row)
            rl.setContentsMargins(4, 0, 4, 0)
            rl.setSpacing(4)
            lb = QLabel(lbl)
            lb.setFont(QFont("Courier New", 7, QFont.Weight.Bold))
            lb.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
            rl.addWidget(lb)
            va = QLabel("--")
            va.setFont(QFont("Courier New", 9, QFont.Weight.Bold))
            va.setStyleSheet(f"color: {color}; background: transparent;")
            va.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            va.setFixedWidth(60)
            rl.addWidget(va)
            bar = QProgressBar()
            bar.setFixedHeight(5)
            bar.setTextVisible(False)
            bar.setStyleSheet(f"""
                QProgressBar {{
                    background: {C.BAR_BG}; border: none; border-radius: 2px;
                }}
                QProgressBar::chunk {{
                    background: {color}; border-radius: 2px;
                }}
            """)
            rl.addWidget(bar, stretch=1)
            self._mbars[key] = (va, bar)
            lay.addWidget(row)

        # ── Uptime / Process info ───────────────────────────────────────────
        info_row = QWidget()
        info_row.setStyleSheet(f"background: {C.PANEL2}; border: 1px solid {C.BORDER}; border-radius: 4px;")
        info_lay = QHBoxLayout(info_row)
        info_lay.setContentsMargins(6, 4, 6, 4)
        self._uptime_lbl = QLabel("UP  --:--")
        self._uptime_lbl.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        self._uptime_lbl.setStyleSheet(f"color: {C.GREEN}; background: transparent;")
        info_lay.addWidget(self._uptime_lbl)
        self._proc_lbl = QLabel("PROC  --")
        self._proc_lbl.setFont(QFont("Courier New", 8))
        self._proc_lbl.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
        info_lay.addWidget(self._proc_lbl)
        info_lay.addStretch()
        lay.addWidget(info_row)

        # ── Separator ───────────────────────────────────────────────────────
        sep = QFrame()
        sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {C.BORDER}; background: {C.BORDER};")
        lay.addWidget(sep)

        # ── Activity Log ────────────────────────────────────────────────────
        log_hdr = QLabel("◈ ACTIVITY LOG")
        log_hdr.setFont(QFont("Courier New", 7, QFont.Weight.Bold))
        log_hdr.setStyleSheet(f"color: {C.PRI}; background: transparent; "
                              f"border-bottom: 1px solid {C.BORDER}; padding-bottom: 4px;")
        lay.addWidget(log_hdr)
        self._log = LogWidget()
        self._log.setFixedHeight(130)
        lay.addWidget(self._log)

        # ── Separator ───────────────────────────────────────────────────────
        sep2 = QFrame()
        sep2.setFrameShape(QFrame.Shape.HLine)
        sep2.setStyleSheet(f"color: {C.BORDER}; background: {C.BORDER};")
        lay.addWidget(sep2)

        # ── File Upload ─────────────────────────────────────────────────────
        file_hdr = QLabel("◈ FILE UPLOAD")
        file_hdr.setFont(QFont("Courier New", 7, QFont.Weight.Bold))
        file_hdr.setStyleSheet(f"color: {C.PRI}; background: transparent; "
                               f"border-bottom: 1px solid {C.BORDER}; padding-bottom: 4px;")
        lay.addWidget(file_hdr)
        self._drop_zone = FileDropZone()
        self._drop_zone.file_selected.connect(self._on_file_selected)
        lay.addWidget(self._drop_zone)
        self._file_hint = QLabel("No file loaded — drop or click above to upload")
        self._file_hint.setFont(QFont("Courier New", 7))
        self._file_hint.setStyleSheet(f"color: {C.TEXT_MED}; background: transparent;")
        self._file_hint.setWordWrap(True)
        lay.addWidget(self._file_hint)

        # ── Separator ───────────────────────────────────────────────────────
        sep3 = QFrame()
        sep3.setFrameShape(QFrame.Shape.HLine)
        sep3.setStyleSheet(f"color: {C.BORDER}; background: {C.BORDER};")
        lay.addWidget(sep3)

        # ── Command Input ───────────────────────────────────────────────────
        cmd_hdr = QLabel("◈ COMMAND INPUT")
        cmd_hdr.setFont(QFont("Courier New", 7, QFont.Weight.Bold))
        cmd_hdr.setStyleSheet(f"color: {C.PRI}; background: transparent; "
                              f"border-bottom: 1px solid {C.BORDER}; padding-bottom: 4px;")
        lay.addWidget(cmd_hdr)

        self._input_row = QWidget()
        inp_lay = QHBoxLayout(self._input_row)
        inp_lay.setContentsMargins(0, 0, 0, 0)
        inp_lay.setSpacing(4)

        self._input_field = QLineEdit()
        self._input_field.setPlaceholderText("Type a command...")
        self._input_field.setFont(QFont("Courier New", 9))
        self._input_field.setStyleSheet(f"""
            QLineEdit {{
                background: {C.DARK}; color: {C.TEXT};
                border: 1px solid {C.BORDER}; border-radius: 4px;
                padding: 6px 8px; selection-background-color: {C.PRI_GHO};
            }}
            QLineEdit:focus {{ border-color: {C.PRI_DIM}; }}
        """)
        self._input_field.returnPressed.connect(self._send)
        inp_lay.addWidget(self._input_field)

        send_btn = QPushButton("⏎")
        send_btn.setFixedSize(30, 30)
        send_btn.setFont(QFont("Courier New", 10, QFont.Weight.Bold))
        send_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        send_btn.setStyleSheet(f"""
            QPushButton {{
                background: {C.PRI_GHO}; color: {C.PRI};
                border: 1px solid {C.PRI_DIM}; border-radius: 4px;
            }}
            QPushButton:hover {{ background: {C.PRI_DIM}; color: {C.TEXT}; }}
        """)
        send_btn.clicked.connect(self._send)
        inp_lay.addWidget(send_btn)
        lay.addWidget(self._input_row)

        # ── Buttons: Interrupt, Mute ────────────────────────────────────────
        self._interrupt_btn = QPushButton("✋  INTERRUPT  [ESC]")
        self._interrupt_btn.setFixedHeight(26)
        self._interrupt_btn.setFont(QFont("Courier New", 7, QFont.Weight.Bold))
        self._interrupt_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._interrupt_btn.setStyleSheet(f"""
            QPushButton {{
                background: #140008; color: {C.MUTED_C};
                border: 1px solid {C.MUTED_C}; border-radius: 3px;
            }}
            QPushButton:hover {{
                background: #200010; border: 1px solid #ff6688;
            }}
        """)
        self._interrupt_btn.clicked.connect(self._do_interrupt)
        lay.addWidget(self._interrupt_btn)

        self._mute_btn = QPushButton("🎙  MICROPHONE ACTIVE")
        self._mute_btn.setFixedHeight(24)
        self._mute_btn.setFont(QFont("Courier New", 7, QFont.Weight.Bold))
        self._mute_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._mute_btn.clicked.connect(self._toggle_mute)
        self._style_mute_btn()
        lay.addWidget(self._mute_btn)

        # Build remote key overlay button
        self._build_remote_controls(lay)

        lay.addStretch()
        scroll.setWidget(content)

        outer = QVBoxLayout(w)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.addWidget(scroll)
        return w

    def _build_remote_controls(self, lay: QVBoxLayout):
        """Add remote key overlay button to the right panel."""
        self._remote_btn = QPushButton("📱  REMOTE KEY")
        self._remote_btn.setFixedHeight(26)
        self._remote_btn.setFont(QFont("Courier New", 7, QFont.Weight.Bold))
        self._remote_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._remote_btn.setStyleSheet(f"""
            QPushButton {{
                background: #00091a; color: {C.PRI};
                border: 1px solid {C.PRI_DIM}; border-radius: 3px;
            }}
            QPushButton:hover {{ background: {C.PRI_GHO}; border-color: {C.PRI}; }}
        """)
        self._remote_btn.clicked.connect(self._open_remote)
        lay.addWidget(self._remote_btn)

    def _build_quick_drawer(self) -> QWidget:
        """Floating overlay panel shown when the ⚙ header button is toggled."""
        _BTN_STYLE_PRI = f"""
            QPushButton {{
                background: #00091a; color: {C.PRI};
                border: 1px solid {C.PRI_DIM}; border-radius: 3px;
                text-align: left; padding: 0 8px;
            }}
            QPushButton:hover {{ background: {C.PRI_GHO}; border-color: {C.PRI}; }}
        """
        _BTN_STYLE_DIM = f"""
            QPushButton {{
                background: transparent; color: {C.TEXT_MED};
                border: 1px solid {C.BORDER}; border-radius: 3px;
                text-align: left; padding: 0 8px;
            }}
            QPushButton:hover {{ color: {C.PRI}; border-color: {C.BORDER_B}; }}
        """

        w = QWidget(self.centralWidget())
        w.setObjectName("QuickDrawer")
        w.setStyleSheet(f"""
            QWidget#QuickDrawer {{
                background: {C.DARK};
                border: 1px solid {C.BORDER_B};
                border-top: none;
                border-radius: 0 0 6px 6px;
            }}
        """)
        w.hide()

        lay = QVBoxLayout(w)
        lay.setContentsMargins(10, 8, 10, 10)
        lay.setSpacing(5)

        hdr = QLabel("◈ CONTROLS")
        hdr.setFont(QFont("Courier New", 7, QFont.Weight.Bold))
        hdr.setStyleSheet(f"color: {C.PRI_DIM}; background: transparent; "
                          f"border-bottom: 1px solid {C.BORDER}; padding-bottom: 4px;")
        lay.addWidget(hdr)

        remote_btn = QPushButton("◉  REMOTE CONTROL")
        remote_btn.setFixedHeight(30)
        remote_btn.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        remote_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        remote_btn.setStyleSheet(_BTN_STYLE_PRI)
        remote_btn.clicked.connect(self._open_remote)
        lay.addWidget(remote_btn)

        fs_btn = QPushButton("⛶  FULLSCREEN  [F11]")
        fs_btn.setFixedHeight(26)
        fs_btn.setFont(QFont("Courier New", 7))
        fs_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        fs_btn.setStyleSheet(_BTN_STYLE_DIM)
        fs_btn.clicked.connect(self._toggle_fullscreen)
        lay.addWidget(fs_btn)

        sc_btn = QPushButton("⊞  CREATE DESKTOP SHORTCUT")
        sc_btn.setFixedHeight(26)
        sc_btn.setFont(QFont("Courier New", 7))
        sc_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        sc_btn.setStyleSheet(_BTN_STYLE_DIM)
        sc_btn.clicked.connect(self._create_desktop_shortcut)
        lay.addWidget(sc_btn)

        self._autostart_btn = QPushButton("◉  AUTO-START: OFF")
        self._autostart_btn.setFixedHeight(26)
        self._autostart_btn.setFont(QFont("Courier New", 7))
        self._autostart_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._autostart_btn.clicked.connect(self._toggle_autostart)
        lay.addWidget(self._autostart_btn)

        cust_btn = QPushButton("⚙  CUSTOMISE ASSISTANT")
        cust_btn.setFixedHeight(26)
        cust_btn.setFont(QFont("Courier New", 7))
        cust_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        cust_btn.setStyleSheet(_BTN_STYLE_DIM)
        cust_btn.clicked.connect(self._open_customize)
        lay.addWidget(cust_btn)

        set_btn = QPushButton("☰  HUD SETTINGS")
        set_btn.setFixedHeight(26)
        set_btn.setFont(QFont("Courier New", 7))
        set_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        set_btn.setStyleSheet(_BTN_STYLE_DIM)
        set_btn.clicked.connect(self._open_settings)
        lay.addWidget(set_btn)


        self._brief_btn = QPushButton()
        self._brief_btn.setFixedHeight(26)
        self._brief_btn.setFont(QFont("Courier New", 7))
        self._brief_btn.setCursor(Qt.CursorShape.PointingHandCursor)
        self._brief_btn.clicked.connect(self._toggle_brief)
        lay.addWidget(self._brief_btn)

        w.adjustSize()
        return w

    def _toggle_drawer(self, checked: bool):
        dr = self._quick_drawer
        fx = dr.graphicsEffect()
        if not isinstance(fx, QGraphicsOpacityEffect):
            fx = QGraphicsOpacityEffect(dr)
            dr.setGraphicsEffect(fx)

        anim = QPropertyAnimation(fx, b"opacity", dr)
        anim.setDuration(160)
        anim.setEasingCurve(QEasingCurve.Type.OutCubic)

        if checked:
            self._position_quick_drawer()
            fx.setOpacity(0.0)
            dr.show()
            dr.raise_()
            anim.setStartValue(0.0)
            anim.setEndValue(1.0)
        else:
            anim.setStartValue(fx.opacity())
            anim.setEndValue(0.0)
            anim.finished.connect(dr.hide)

        anim.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)
        dr._fade_anim = anim  # keep a reference alive

    def _position_quick_drawer(self):
        if not hasattr(self, '_quick_drawer'):
            return
        _W = 220
        self._quick_drawer.setFixedWidth(_W)
        self._quick_drawer.adjustSize()
        self._quick_drawer.setGeometry(12, 54, _W, self._quick_drawer.sizeHint().height())

    def _build_content_panel(self) -> QWidget:
        """
        Collapsible panel below the HUD — shows search results, news, briefings.
        Hidden by default; appears when show_content() is called.
        """
        w = QWidget()
        w.setObjectName("ContentPanel")
        w.setStyleSheet(f"""
            QWidget#ContentPanel {{
                background: {C.PANEL};
                border-top: 1px solid {C.BORDER_B};
            }}
        """)
        w.hide()

        lay = QVBoxLayout(w)
        lay.setContentsMargins(12, 7, 12, 8)
        lay.setSpacing(5)

        # ── header row ───────────────────────────────────────────────────────
        hdr = QHBoxLayout(); hdr.setSpacing(6)

        dot = QLabel("◈")
        dot.setFont(QFont("Courier New", 9, QFont.Weight.Bold))
        dot.setStyleSheet(f"color: {C.PRI}; background: transparent;")
        hdr.addWidget(dot)

        self._content_title_lbl = QLabel("BRIEFING")
        self._content_title_lbl.setFont(QFont("Courier New", 8, QFont.Weight.Bold))
        self._content_title_lbl.setStyleSheet(
            f"color: {C.PRI}; background: transparent; letter-spacing: 1px;"
        )
        hdr.addWidget(self._content_title_lbl)
        hdr.addStretch()

        self._content_ts_lbl = QLabel("")
        self._content_ts_lbl.setFont(QFont("Courier New", 7))
        self._content_ts_lbl.setStyleSheet(f"color: {C.TEXT_DIM}; background: transparent;")
        hdr.addWidget(self._content_ts_lbl)

        dismiss = QPushButton("DISMISS  ✕")
        dismiss.setFont(QFont("Courier New", 7))
        dismiss.setFixedHeight(18)
        dismiss.setCursor(Qt.CursorShape.PointingHandCursor)
        dismiss.setStyleSheet(f"""
            QPushButton {{
                background: transparent; color: {C.TEXT_DIM};
                border: 1px solid {C.BORDER}; border-radius: 2px; padding: 0 5px;
            }}
            QPushButton:hover {{ color: {C.TEXT}; border-color: {C.BORDER_B}; }}
        """)
        dismiss.clicked.connect(w.hide)
        hdr.addWidget(dismiss)
        lay.addLayout(hdr)

        # ── separator ─────────────────────────────────────────────────────────
        sep = QFrame(); sep.setFrameShape(QFrame.Shape.HLine)
        sep.setStyleSheet(f"color: {C.BORDER};"); lay.addWidget(sep)

        # ── text display ──────────────────────────────────────────────────────
        self._content_display = QTextEdit()
        self._content_display.setReadOnly(True)
        self._content_display.setFont(QFont("Courier New", 8))
        self._content_display.setMinimumHeight(60)
        self._content_display.setSizePolicy(
            QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding
        )
        self._content_display.setStyleSheet(f"""
            QTextEdit {{
                background: {C.DARK};
                color: {C.TEXT};
                border: 1px solid {C.BORDER};
                border-radius: 3px;
                padding: 6px 8px;
                selection-background-color: {C.PRI_GHO};
            }}
            QScrollBar:vertical {{
                background: {C.BG}; width: 6px; border: none;
            }}
            QScrollBar::handle:vertical {{
                background: {C.BORDER_B}; border-radius: 3px; min-height: 16px;
            }}
            QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{
                height: 0; border: none;
            }}
        """)
        lay.addWidget(self._content_display)

        return w

    def _show_content(self, title: str, text: str):
        """Slot — runs on Qt main thread. Updates and shows the content panel."""
        import time as _time
        self._content_title_lbl.setText(title.upper()[:48])
        self._content_ts_lbl.setText(_time.strftime("%H:%M:%S"))
        self._content_display.setPlainText(text)
        self._content_display.moveCursor(
            self._content_display.textCursor().MoveOperation.Start
        )
        first_show = not self._content_panel.isVisible()
        self._content_panel.show()
        if first_show:
            total = self._center_split.height()
            self._center_split.setSizes([max(total - 220, 120), 220])

    def _build_footer(self) -> QWidget:
        w = QWidget()
        w.setFixedHeight(18)
        w.setStyleSheet(f"background: {C.DARK}; border-top: 1px solid {C.BORDER};")
        lay = QHBoxLayout(w); lay.setContentsMargins(14, 0, 14, 0)

        def _fl(txt, color=C.TEXT_MED):
            l = QLabel(txt); l.setFont(QFont("Courier New", 6))
            l.setStyleSheet(f"color: {color}; background: transparent;")
            return l

        lay.addWidget(_fl("[F4] Mute  ·  [F11] Fullscreen  ·  [Esc] Interrupt", C.TEXT_DIM))
        lay.addStretch()
        lay.addWidget(_fl("HOLO XLIX", C.PRI_DIM))
        return w

    def _on_file_selected(self, path: str):
        self._current_file = path
        p    = Path(path)
        cat  = _file_category(p)
        icon, _ = _FILE_ICONS.get(cat, _FILE_ICONS["unknown"])
        size = _fmt_size(p.stat().st_size)
        self._file_hint.setText(f"{icon}  {p.name}  ·  {size}  ·  Tell {self._assistant_name} what to do with it")
        self._log.append_log(f"FILE: {p.name} ({size}) loaded")
        if self.on_text_command:
            msg = (
                f"[FILE_UPLOADED] path={path} | name={p.name} | "
                f"type={p.suffix.lstrip('.')} | size={size} | "
                f"Briefly tell the user you can see the file '{p.name}' "
                f"({size}) has been uploaded and ask what they'd like to do with it."
            )
            threading.Thread(target=self.on_text_command, args=(msg,), daemon=True).start()

    def notify_phone_connected(self) -> None:
        if self._remote_overlay and self._remote_overlay.isVisible():
            self._remote_overlay.mark_connected()

    def _open_remote(self):
        if not self.on_remote_clicked:
            self._log.append_log("SYS: Dashboard not running — remote unavailable.")
            return
        result = self.on_remote_clicked()
        if not result:
            self._log.append_log("SYS: Could not generate remote key.")
            return
        url    = result[0]
        key    = result[1]
        auto   = result[2] if len(result) >= 3 else ""
        manual = result[3] if len(result) >= 4 else url
        if self._remote_overlay:
            self._remote_overlay._do_close()
        cw  = self.centralWidget()
        ow, oh = RemoteKeyOverlay._OW, RemoteKeyOverlay._OH
        ov  = RemoteKeyOverlay(url, key, auto_login_url=auto, manual_url=manual,
                               expiry_secs=600, parent=cw)
        ov.set_new_key_callback(self.on_remote_clicked)
        ov.setGeometry(
            (cw.width()  - ow) // 2,
            (cw.height() - oh) // 2,
            ow, oh,
        )
        ov.closed.connect(lambda: setattr(self, '_remote_overlay', None))
        ov.show()
        self._remote_overlay = ov
        self._log.append_log(f"SYS: Remote key generated — manual: {manual or url}")

    # ── Auto-start ──────────────────────────────────────────────────────────────

    def _check_autostart(self) -> bool:
        """Returns True if auto-start is currently registered on this OS."""
        try:
            if _OS == "Windows":
                import winreg
                key = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                    r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_READ)
                try:
                    winreg.QueryValueEx(key, "JARVIS_AI")
                    return True
                except FileNotFoundError:
                    return False
                finally:
                    winreg.CloseKey(key)
            elif _OS == "Darwin":
                return (Path.home() / "Library" / "LaunchAgents"
                        / "com.jarvis.assistant.plist").exists()
            else:
                return (Path.home() / ".config" / "autostart" / "jarvis.desktop").exists()
        except Exception:
            return False

    def _toggle_autostart(self):
        currently_on = self._check_autostart()
        try:
            script = str(Path(__file__).resolve().parent / "main.py")
            if _OS == "Windows":
                import winreg
                reg = winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                    r"Software\Microsoft\Windows\CurrentVersion\Run", 0, winreg.KEY_SET_VALUE)
                if currently_on:
                    winreg.DeleteValue(reg, "JARVIS_AI")
                else:
                    pythonw = Path(sys.executable).parent / "pythonw.exe"
                    exe = str(pythonw if pythonw.exists() else sys.executable)
                    winreg.SetValueEx(reg, "JARVIS_AI", 0, winreg.REG_SZ,
                                      f'"{exe}" "{script}"')
                winreg.CloseKey(reg)
            elif _OS == "Darwin":
                plist_dir = Path.home() / "Library" / "LaunchAgents"
                plist_dir.mkdir(parents=True, exist_ok=True)
                plist = plist_dir / "com.jarvis.assistant.plist"
                if currently_on:
                    plist.unlink(missing_ok=True)
                else:
                    plist.write_text(
                        '<?xml version="1.0" encoding="UTF-8"?>\n'
                        '<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" '
                        '"http://www.apple.com/DTDs/PropertyList-1.0.dtd">\n'
                        '<plist version="1.0"><dict>\n'
                        '  <key>Label</key><string>com.jarvis.assistant</string>\n'
                        '  <key>ProgramArguments</key><array>\n'
                        f'    <string>{sys.executable}</string>\n'
                        f'    <string>{script}</string>\n'
                        '  </array>\n'
                        '  <key>RunAtLoad</key><true/>\n'
                        '</dict></plist>\n'
                    )
            else:
                desk_dir = Path.home() / ".config" / "autostart"
                desk_dir.mkdir(parents=True, exist_ok=True)
                desk = desk_dir / "jarvis.desktop"
                if currently_on:
                    desk.unlink(missing_ok=True)
                else:
                    desk.write_text(
                        "[Desktop Entry]\n"
                        f"Name={self._assistant_name}\n"
                        f"Exec={sys.executable} {script}\n"
                        "Type=Application\nTerminal=false\n"
                        "X-GNOME-Autostart-enabled=true\n"
                    )
            enabled = not currently_on
            self._update_autostart_btn(enabled)
            self._log.append_log(
                f"SYS: Auto-start {'enabled' if enabled else 'disabled'}.")
        except Exception as e:
            self._log.append_log(f"ERR: Auto-start failed — {e}")

    def _update_autostart_btn(self, enabled: bool):
        if not hasattr(self, '_autostart_btn'):
            return
        if enabled:
            self._autostart_btn.setText("◉  AUTO-START: ON")
            self._autostart_btn.setStyleSheet(f"""
                QPushButton {{
                    background: #001a08; color: {C.GREEN};
                    border: 1px solid {C.GREEN_D}; border-radius: 3px;
                }}
                QPushButton:hover {{ background: #002010; }}
            """)
        else:
            self._autostart_btn.setText("◉  AUTO-START: OFF")
            self._autostart_btn.setStyleSheet(f"""
                QPushButton {{
                    background: transparent; color: {C.TEXT_DIM};
                    border: 1px solid {C.BORDER}; border-radius: 3px;
                }}
                QPushButton:hover {{ color: {C.TEXT}; border: 1px solid {C.BORDER_B}; }}
            """)

    def _toggle_brief(self):
        from memory.config_manager import get_brief_enabled, save_brief_enabled
        new_val = not get_brief_enabled()
        save_brief_enabled(new_val)
        self._update_brief_btn(new_val)

    def _update_brief_btn(self, enabled: bool):
        if not hasattr(self, '_brief_btn'):
            return
        if enabled:
            self._brief_btn.setText("☀  MORNING BRIEF: ON")
            self._brief_btn.setStyleSheet(f"""
                QPushButton {{
                    background: #001a08; color: {C.GREEN};
                    border: 1px solid {C.GREEN_D}; border-radius: 3px;
                    text-align: left; padding: 0 8px;
                }}
                QPushButton:hover {{ background: #002010; }}
            """)
        else:
            self._brief_btn.setText("☀  MORNING BRIEF: OFF")
            self._brief_btn.setStyleSheet(f"""
                QPushButton {{
                    background: transparent; color: {C.TEXT_DIM};
                    border: 1px solid {C.BORDER}; border-radius: 3px;
                    text-align: left; padding: 0 8px;
                }}
                QPushButton:hover {{ color: {C.TEXT}; border: 1px solid {C.BORDER_B}; }}
            """)

    # ── Customization ────────────────────────────────────────────────────────────

    def _open_customize(self):
        cfg = _read_full_config()
        if self._customize_overlay:
            self._customize_overlay.hide()
        cw = self.centralWidget()
        ov = CustomizeOverlay(
            cfg.get("assistant_name", "") or get_assistant_name(),
            cfg.get("user_name", ""),
            cfg.get("ui_color", "") or DEFAULT_UI_COLOR,
            parent=cw,
        )
        ow, oh = CustomizeOverlay._OW, CustomizeOverlay._OH
        oh = min(oh, cw.height() - 16)
        screen_w = QApplication.primaryScreen().availableGeometry().width()
        ow = min(ow, max(360, int(screen_w * 0.9)))
        ov.setGeometry(
            (cw.width()  - ow) // 2,
            (cw.height() - oh) // 2,
            ow, oh,
        )
        ov.on_preview = self._preview_ui_color
        ov.saved.connect(self._apply_name_update)

        # ── Gentle fade-in (200ms, ease-out) instead of an instant pop-in ────
        _fx = QGraphicsOpacityEffect(ov)
        ov.setGraphicsEffect(_fx)
        _fx.setOpacity(0.0)
        ov.show()
        _anim = QPropertyAnimation(_fx, b"opacity", ov)
        _anim.setDuration(200)
        _anim.setStartValue(0.0)
        _anim.setEndValue(1.0)
        _anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        _anim.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)
        ov._fade_anim = _anim  # keep a reference alive

        self._customize_overlay = ov

    def _open_customize_from_tool(self):
        """Main-thread slot invoked via _customize_sig (queued from the async thread).
        Opens the overlay and releases the tool's waiting thread when done."""
        try:
            self._open_customize()
            shown = bool(self._customize_overlay and self._customize_overlay.isVisible())
        except Exception as e:
            logger.error("open_jarvis_settings failed: %s", e)
            shown = False
        evt = self._customize_open_evt
        self._customize_open_evt = None
        if evt is not None:
            evt.shown = shown
            evt.set()

    # ── HUD Settings panel ──────────────────────────────────────────────────

    def attach_config(self, cfg):
        """Share the runtime AppConfig instance (attached by JarvisLive) so the
        settings panel edits the SAME object the voice/LLM pipeline uses."""
        self._app_config = cfg

    def _open_settings(self):
        cfg = self._app_config
        if cfg is None:
            from core.config import AppConfig
            cfg = AppConfig.load()
        if self._settings_overlay:
            self._settings_overlay.hide()
        cw = self.centralWidget()
        ov = SettingsOverlay(cfg, parent=cw)
        ow, oh = SettingsOverlay._OW, SettingsOverlay._OH
        oh = min(oh, cw.height() - 16)
        screen_w = QApplication.primaryScreen().availableGeometry().width()
        ow = min(ow, max(360, int(screen_w * 0.9)))
        ov.setGeometry(
            (cw.width()  - ow) // 2,
            (cw.height() - oh) // 2,
            ow, oh,
        )
        ov.applied.connect(self._on_settings_applied)

        # ── Gentle fade-in (200ms, ease-out) instead of an instant pop-in ────
        _fx = QGraphicsOpacityEffect(ov)
        ov.setGraphicsEffect(_fx)
        _fx.setOpacity(0.0)
        ov.show()
        _anim = QPropertyAnimation(_fx, b"opacity", ov)
        _anim.setDuration(200)
        _anim.setStartValue(0.0)
        _anim.setEndValue(1.0)
        _anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        _anim.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)
        ov._fade_anim = _anim  # keep a reference alive

        self._settings_overlay = ov

    def _open_settings_from_tool(self):
        """Main-thread slot invoked via _settings_sig (queued from any thread)."""
        try:
            self._open_settings()
            shown = bool(self._settings_overlay and self._settings_overlay.isVisible())
        except Exception as e:
            logger.error("open_hud_settings failed: %s", e)
            shown = False
        evt = self._settings_open_evt
        self._settings_open_evt = None
        if evt is not None:
            evt.shown = shown
            evt.set()

    def _on_settings_applied(self):
        self._log.append_log(
            "SYS: HUD settings applied — voice, LLM routing, AI keys, "
            "appearance & system config updated."
        )
        enabled = bool(getattr(self._app_config, "virtual_mouse_enabled", False))
        self._apply_virtual_mouse_enabled(enabled)
        self._update_vm_from_config()

    # ── Capabilities overlay ("what can you do?") ──────────────────────────

    def _open_capabilities(self):
        """Show the read-only capabilities list overlay (mirrors _open_settings)."""
        cw = self.centralWidget()
        ov = self._capabilities_overlay
        if ov is not None:
            ov.refresh()        # reflect any newly added/removed items live
            ov.hide()
        else:
            ov = CapabilitiesOverlay(parent=cw)
            self._capabilities_overlay = ov

        ow, oh = CapabilitiesOverlay._OW, CapabilitiesOverlay._OH
        oh = min(oh, cw.height() - 16)
        screen_w = QApplication.primaryScreen().availableGeometry().width()
        ow = min(ow, max(360, int(screen_w * 0.9)))
        ov.setGeometry(
            (cw.width()  - ow) // 2,
            (cw.height() - oh) // 2,
            ow, oh,
        )

        _fx = QGraphicsOpacityEffect(ov)
        ov.setGraphicsEffect(_fx)
        _fx.setOpacity(0.0)
        ov.show()
        _anim = QPropertyAnimation(_fx, b"opacity", ov)
        _anim.setDuration(200)
        _anim.setStartValue(0.0)
        _anim.setEndValue(1.0)
        _anim.setEasingCurve(QEasingCurve.Type.OutCubic)
        _anim.start(QPropertyAnimation.DeletionPolicy.DeleteWhenStopped)
        ov._fade_anim = _anim  # keep a reference alive



    def _preview_ui_color(self, hex_color: str):
        """Canlı önizleme — tüm arayüzü yeni renge boyar (config'e YAZMAZ)."""
        old = current_palette()
        if apply_ui_accent(hex_color):
            retheme_all_widgets(old, current_palette())

    def set_assistant_name(self, name: str):
        """Thread-safe public API: refresh every name-bearing UI element.
        MainWindow._name_sig queues to the GUI thread; does not persist."""
        self._name_sig.emit((name or get_assistant_name()).strip())

    def _apply_assistant_name_ui(self, name: str):
        """Slot for _name_sig: repaint the name across the whole UI."""
        self._assistant_name = name.strip() or get_assistant_name()
        display = self._assistant_name.upper()
        self.setWindowTitle(display)
        _bl = getattr(self, "_brand_lbl", None)
        if _bl is not None:
            _bl.setText(display)
        _tl = getattr(self, "_title_lbl", None)
        if _tl is not None:
            _tl.setText(display)
        _sl = getattr(self, "_sub_lbl", None)
        if _sl is not None:
            _sl.setText(get_subtitle())
        try:
            self._log._ai_name_lc = self._assistant_name.lower()
        except Exception:
            pass
        try:
            self.hud._assistant_name = display
        except Exception:
            pass

    def _apply_name_update(self, name: str, user_name: str, ui_color: str = ""):
        """Update all name/theme-dependent UI elements and persist to config.

        The canonical store is config.yaml (via the shared AppConfig instance,
        which keeps api_keys.json mirrored for legacy readers).  The direct
        api_keys.json write below is only a fallback when no AppConfig is
        attached yet.
        """
        self._apply_assistant_name_ui(name)

        color_changed = False
        if ui_color:
            old = current_palette()
            if apply_ui_accent(ui_color):
                # Tüm arayüzü (paneller, butonlar, kenarlıklar, HUD) canlı boya
                retheme_all_widgets(old, current_palette())
                color_changed = old["PRI"] != C.PRI

        try:
            cfg = getattr(self, "_app_config", None)
            if cfg is not None:
                kwargs = {
                    "assistant_name": self._assistant_name,
                    "user_name": user_name.strip(),
                }
                if ui_color:
                    kwargs["ui_color"] = ui_color.strip().lower()
                from config.themes import theme_manager as _tm
                if _tm.current:
                    kwargs["theme"] = _tm.current.name
                cfg.update(**kwargs)   # saves config.yaml AND mirrors api_keys.json
            else:
                data = _read_full_config()
                data["assistant_name"] = self._assistant_name
                data["user_name"] = user_name.strip()
                if ui_color:
                    data["ui_color"] = ui_color.strip().lower()
                from config.themes import theme_manager as _tm
                if _tm.current:
                    data["theme"] = _tm.current.name
                API_FILE.write_text(json.dumps(data, indent=4), encoding="utf-8")
            self._log.append_log(f"SYS: Identity updated — {self._assistant_name.upper()}")
            if color_changed:
                self._log.append_log(f"SYS: UI colour applied — {ui_color}")
        except Exception as e:
            self._log.append_log(f"ERR: Config save failed — {e}")

    # ── Clipboard intelligence ───────────────────────────────────────────────────

    def _on_clipboard_changed(self):
        try:
            text = QApplication.clipboard().text().strip()
            if len(text) >= 10:
                self._clipboard_sig.emit(text)
        except Exception:
            pass

    def _show_clipboard_panel(self, text: str):
        self._clipboard_panel.show_clipboard(text)
        self._position_clipboard_panel()

    def _position_clipboard_panel(self):
        cw = self.centralWidget()
        pw = ClipboardPanel._W
        ph = self._clipboard_panel.sizeHint().height() or ClipboardPanel._H
        x = (cw.width() - pw) // 2
        y = cw.height() - ph - 6
        self._clipboard_panel.setGeometry(x, y, pw, ph)
        self._clipboard_panel.raise_()

    def _on_clipboard_action(self, cmd: str):
        if self.on_text_command:
            threading.Thread(target=self.on_text_command, args=(cmd,), daemon=True).start()

    # ────────────────────────────────────────────────────────────────────────────

    def _do_interrupt(self):
        if self.on_interrupt:
            self.on_interrupt()

    def set_push_to_talk_key(self, key: str | None, handler):
        """Thread-safe: (re)wire the push-to-talk shortcut.  Emits on a signal
        so the QShortcut is created on the GUI thread."""
        self._ptt_sig.emit(str(key) if key else "", handler)

    def _apply_push_to_talk_key(self, key: str, handler):
        self.on_push_to_talk = handler
        if self._ptt_shortcut is not None:
            try:
                self._ptt_shortcut.setParent(None)
            except Exception:
                pass
            self._ptt_shortcut = None
        if not key:
            return
        try:
            sc = QShortcut(QKeySequence(str(key)), self)
            sc.activated.connect(self._do_push_to_talk)
            self._ptt_shortcut = sc
        except Exception as e:
            self._log.append_log(f"SYS: Push-to-talk key '{key}' invalid — {e}")

    def _do_push_to_talk(self):
        # STT capture blocks for the duration of an utterance, so never run it
        # on the GUI thread.
        if self.on_push_to_talk:
            threading.Thread(target=self.on_push_to_talk, daemon=True).start()

    def _toggle_mute(self):
        self._muted = not self._muted
        self.hud.muted = self._muted
        self._style_mute_btn()
        if self._muted:
            self._apply_state("MUTED")
            self._log.append_log("SYS: Microphone muted.")
        else:
            self._apply_state("LISTENING")
            self._log.append_log("SYS: Microphone active.")

    def _style_mute_btn(self):
        if self._muted:
            self._mute_btn.setText("🔇  MICROPHONE MUTED")
            self._mute_btn.setStyleSheet(f"""
                QPushButton {{
                    background: #140006; color: {C.MUTED_C};
                    border: 1px solid {C.MUTED_C}; border-radius: 3px;
                }}
            """)
        else:
            self._mute_btn.setText("🎙  MICROPHONE ACTIVE")
            self._mute_btn.setStyleSheet(f"""
                QPushButton {{
                    background: #00140a; color: {C.GREEN};
                    border: 1px solid {C.GREEN}; border-radius: 3px;
                }}
                QPushButton:hover {{ background: #001f10; }}
            """)

    def _send(self):
        txt = self._input_field.text().strip()
        if not txt: return
        self._input_field.clear()
        self._log.append_log(f"You: {txt}")
        if self.on_text_command:
            threading.Thread(target=self.on_text_command, args=(txt,), daemon=True).start()

    def _apply_state(self, state: str):
        self.hud.state    = state
        self.hud.speaking = (state == "SPEAKING")

    def _check_config(self) -> bool:
        if not API_FILE.exists(): return False
        try:
            d = json.loads(API_FILE.read_text(encoding="utf-8"))
            return bool(d.get("gemini_api_key")) and bool(d.get("os_system"))
        except Exception:
            return False

    def _show_setup(self):
        ov = SetupOverlay(self.centralWidget())
        cw = self.centralWidget()
        ow, oh = 460, 390
        ov.setGeometry(
            (cw.width()  - ow) // 2,
            (cw.height() - oh) // 2,
            ow, oh,
        )
        ov.done.connect(self._on_setup_done)
        ov.show()
        self._overlay = ov

    def _on_setup_done(self, key: str, os_name: str):
        os.makedirs(CONFIG_DIR, exist_ok=True)
        API_FILE.write_text(
            json.dumps({"gemini_api_key": key, "os_system": os_name}, indent=4),
            encoding="utf-8",
        )
        self._ready = True
        if self._overlay:
            self._overlay.hide()
            self._overlay = None
        self._apply_state("LISTENING")
        self._assistant_name = get_assistant_name()
        self._log.append_log(f"SYS: Initialised. OS={os_name.upper()}. {self._assistant_name} online.")

class _RootShim:
    def __init__(self, app: QApplication):
        self._app = app
    def mainloop(self):
        self._app.exec()
    def protocol(self, *_):
        pass
    def quit(self):
        self._app.quit()


class JarvisUI:
    def __init__(self, face_path: str, size=None):
        self._app = QApplication.instance() or QApplication(sys.argv)
        self._app.setStyle("Fusion")
        self._win = MainWindow(face_path)
        self._win.show()
        self.root = _RootShim(self._app)

    @property
    def muted(self) -> bool:
        return self._win._muted

    @muted.setter
    def muted(self, v: bool):
        if v != self._win._muted:
            self._win._toggle_mute()

    def set_assistant_name(self, name: str):
        """Thread-safe: repaint every name-bearing UI element (no persist)."""
        self._win.set_assistant_name(name)

    @property
    def current_file(self) -> str | None:
        return self._win._drop_zone.current_file()

    @property
    def on_text_command(self):
        return self._win.on_text_command

    @on_text_command.setter
    def on_text_command(self, cb):
        self._win.on_text_command = cb

    @property
    def on_remote_clicked(self):
        return self._win.on_remote_clicked

    @on_remote_clicked.setter
    def on_remote_clicked(self, cb):
        self._win.on_remote_clicked = cb

    @property
    def on_interrupt(self):
        return self._win.on_interrupt

    @on_interrupt.setter
    def on_interrupt(self, cb):
        self._win.on_interrupt = cb

    @property
    def on_gesture_action(self):
        return self._win.on_gesture_action

    @on_gesture_action.setter
    def on_gesture_action(self, cb):
        self._win.on_gesture_action = cb

    def flash(self, text: str):
        """Thread-safe: brief HUD confirmation flash (gesture feedback)."""
        try:
            self._win._gesture_flash_sig.emit(str(text))
        except Exception:
            pass

    def toggle_mute(self):
        """Thread-safe: toggle microphone mute (gesture path)."""
        try:
            self._win._toggle_mute_sig.emit()
        except Exception:
            pass

    def cycle_hud_view(self, direction: int = 1):
        """Thread-safe: cycle the HUD core view by *direction* (±1)."""
        try:
            self._win._view_cycle_sig.emit(int(direction))
        except Exception:
            pass

    def set_push_to_talk_key(self, key: str, handler):
        """Thread-safe: bind the push-to-talk keyboard shortcut to *handler*."""
        self._win.set_push_to_talk_key(key, handler)

    @property
    def on_close(self):
        return self._win.on_close

    @on_close.setter
    def on_close(self, cb):
        self._win.on_close = cb

    def notify_phone_connected(self) -> None:
        self._win.notify_phone_connected()

    def set_state(self, state: str):
        self._win._state_sig.emit(state)

    def push_amplitude(self, amp: float):
        """Thread-safe: push a normalized 0..1 voice amplitude to the HUD
        (computed in a worker thread; queued to the Qt main thread)."""
        try:
            self._win._amp_sig.emit(float(amp))
        except Exception:
            pass

    def write_log(self, text: str):
        self._win._log_sig.emit(text)

    def request_confirmation(self, title: str, text: str, timeout: float = 45.0):
        """Thread-safe consequential-action confirmation (main-thread modal).

        Each call creates its own ``ConfirmationRequest`` (payload-bound to the
        emitted signal), so concurrent confirmations cannot consume each
        other's responses. Timeout / window closed / ESC / any error →
        unanswered → fail closed. Returns the ``ConfirmationRequest`` object;
        ``.answer`` may be ``None`` (no answer) — treat None as No.
        """
        from core.action_guard import ConfirmationRequest
        state = ConfirmationRequest()
        try:
            self._win._confirm_sig.emit(title[:80], text[:600], state)
        except Exception:
            state.answer = False
            state.event.set()
            return state
        state.event.wait(timeout=timeout)
        return state

    def wait_for_api_key(self):
        while not self._win._ready:
            time.sleep(0.1)

    def show_content(self, title: str, text: str):
        """Thread-safe: display content in the panel below the HUD."""
        self._win._content_sig.emit(title[:48], text[:4000])

    def open_settings(self, timeout: float = 3.0) -> bool:
        """Thread-safe: open the in-app CustomizeOverlay on the main thread.
        Waits (up to *timeout* s) for confirmation it was actually shown."""
        evt = threading.Event()
        evt.shown = False
        self._win._customize_open_evt = evt
        self._win._customize_sig.emit()
        evt.wait(timeout=timeout)
        return bool(getattr(evt, "shown", False))

    def open_hud_settings(self, timeout: float = 3.0) -> bool:
        """Thread-safe: open the HUD settings panel (wake word, barge-in, TTS,
        local LLM) on the main thread. Waits for show confirmation."""
        evt = threading.Event()
        evt.shown = False
        self._win._settings_open_evt = evt
        self._win._settings_sig.emit()
        evt.wait(timeout=timeout)
        return bool(getattr(evt, "shown", False))

    def attach_config(self, cfg):
        """Share the runtime AppConfig instance with the settings UI."""
        self._win.attach_config(cfg)

    def set_virtual_mouse_enabled(self, enabled: bool):
        """Thread-safe: arm/disarm the virtual-mouse feature.  Enabling starts
        the gesture/camera pipeline (if not already running) so the raw
        landmark stream reaches the VirtualMachine; disabling exits MOUSE
        mode and stops a pipeline we auto-started for this feature."""
        self._win._vm_enable_sig.emit(bool(enabled))

    def prompt_reconfig(self):
        """Thread-safe: show the API key setup overlay (e.g. after an auth error)."""
        self._win._ready = False
        self._win._reconfig_sig.emit()

    def show_camera_frame(self, img_bytes: bytes):
        """Thread-safe: show a webcam frame in the small overlay (screen captures)."""
        self._win._camera_sig.emit(img_bytes)

    def start_camera_stream(self) -> None:
        """Thread-safe: start live camera feed in the full HUD area."""
        self._win.start_camera_stream()

    def stop_camera_stream(self) -> None:
        """Thread-safe: stop the live camera feed."""
        self._win.stop_camera_stream()

    @property
    def assistant_name(self) -> str:
        return self._win._assistant_name

    def start_speaking(self):
        self.set_state("SPEAKING")

    def stop_speaking(self):
        if not self.muted:
            self.set_state("LISTENING")

    # ── Right panel is always visible; stubs kept for API compatibility ─────
    def show_panel(self, name: str) -> bool:
        return True

    def hide_panel(self, name: str) -> bool:
        return True

    def toggle_panel(self, name: str) -> bool:
        return True

    def show_system_metrics(self):
        self._win._log.append_log("SYS: System metrics visible in right panel")

    def show_activity_log(self):
        self._win._log.append_log("SYS: Activity log visible in right panel")

    def show_file_upload(self):
        self._win._log.append_log("SYS: File upload visible in right panel")

    def show_command_panel(self):
        self._win._input_field.setFocus()
        
        
        
        
        

# ================================================================
# Dear Developer,
#
# Congratulations!
# You've reached the end of the most dangerous part of the project.
#
# Before editing this code, remember:
#
#   • ChatGPT may become confused.
#   • Claude may apologize.
#   • Gemini may hallucinate.
#   • GitHub Copilot may confidently make it worse.
#
# The code works.
# Leave it alone unless you completely understand it.
#
# If you don't...
# Future You will hate Present You.
#
# total_hours_wasted_here += 39
# ================================================================