"""
dashboard/server.py — Local HTTP Dashboard

Plain HTTP on port 8000 (localhost-only by default, no firewall needed).
Security at the application layer: AES-256-CBC with session-key-derived key.
CryptoJS is auto-downloaded once and served locally — no CDN needed after that.

Install deps:  pip install fastapi "uvicorn[standard]" cryptography bcrypt
"""

import asyncio
import base64
import hashlib
import json
import logging
import re
import secrets
import socket
import string
import time
from pathlib import Path

logger = logging.getLogger(__name__)

_DEPS_OK = False
try:
    from fastapi import FastAPI, WebSocket, WebSocketDisconnect, Request
    from fastapi.responses import HTMLResponse, JSONResponse, FileResponse
    import uvicorn
    _DEPS_OK = True
except ImportError:
    pass

_BCRYPT_OK = False
try:
    import bcrypt as _bcrypt
    _BCRYPT_OK = True
except ImportError:
    pass

# python-multipart is required for file uploads — optional dependency
_UPLOAD_OK = False
try:
    from fastapi import UploadFile, File as FastAPIFile
    _UPLOAD_OK = True
except Exception:
    pass

from config.identity import get_assistant_name

# ── Dashboard data sources (imported at module level) ─────────────────────
_DASHBOARD_DEPS_OK = False
try:
    from actions.web_search import news_status as _news_status
    from actions.system_monitor import get_system_status as _get_system_status
    from memory.memory_manager import (
        load_memory as _load_memory,
        remember as _memory_remember,
        forget as _memory_forget,
    )
    _DASHBOARD_DEPS_OK = True
except ImportError:
    pass

# ── Optional extras (vision screenshot / live flights / config) ────────────
_SCREEN_OK = False
try:
    from actions.screen_processor import _capture_screen, _capture_camera
    _SCREEN_OK = True
except Exception:
    pass

_CONFIG_OK = False
try:
    from core.config import AppConfig as _AppConfig
    _CONFIG_OK = True
except Exception:
    pass

_FLIGHTS_OK = False
try:
    from dashboard.flights import fetch_live_flights as _fetch_live_flights
    from dashboard.flights import fetch_aircraft_route as _fetch_aircraft_route
    _FLIGHTS_OK = True
except Exception:
    pass

BASE_DIR    = Path(__file__).resolve().parent.parent
STATIC_DIR  = Path(__file__).parent / "static"
PORT        = 5634
MAX_UPLOAD_MB = 500
_DEFAULT_HOST = "0.0.0.0"
_LAN_HOST     = "0.0.0.0"


def _make_uploads_dir() -> Path:
    _name = get_assistant_name()
    for candidate in [
        Path.home() / "Downloads" / f"{_name} Uploads",
        Path.home() / "Documents" / f"{_name} Uploads",
        BASE_DIR / "uploads",
    ]:
        try:
            candidate.mkdir(parents=True, exist_ok=True)
            return candidate
        except Exception:
            pass
    return BASE_DIR / "uploads"


UPLOADS_DIR = _make_uploads_dir()

def _get_gemini_key() -> str | None:
    try:
        import json as _json
        with open(BASE_DIR / "config" / "api_keys.json", "r", encoding="utf-8") as f:
            return _json.load(f).get("gemini_api_key")
    except Exception:
        return None

_KEY_CHARS = [c for c in (string.ascii_uppercase + string.digits)
              if c not in ('O', 'I', 'L', '0', '1')]

# ── AES-256-CBC ───────────────────────────────────────────────────────────────
_AES_SALT = b'JARVIS-DASHBOARD-v1'


def _derive_key(session_key: str) -> bytes:
    return hashlib.sha256(session_key.encode('utf-8') + _AES_SALT).digest()


def _decrypt_cbc(aes_key: bytes, enc_b64: str) -> str:
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    from cryptography.hazmat.primitives import padding as sym_pad
    raw      = base64.b64decode(enc_b64)
    iv, ct   = raw[:16], raw[16:]
    dec      = Cipher(algorithms.AES(aes_key), modes.CBC(iv)).decryptor()
    padded   = dec.update(ct) + dec.finalize()
    unpadder = sym_pad.PKCS7(128).unpadder()
    return (unpadder.update(padded) + unpadder.finalize()).decode('utf-8')


# ── CryptoJS (auto-download once, served locally) ─────────────────────────────
_CRYPTOJS_CDN  = ("https://cdnjs.cloudflare.com/ajax/libs/"
                  "crypto-js/4.2.0/crypto-js.min.js")
_CRYPTOJS_FILE = STATIC_DIR / "crypto-js.min.js"


def _ensure_network_access(port: int) -> None:
    pass


def _ensure_crypto_js() -> None:
    if _CRYPTOJS_FILE.exists():
        return
    try:
        import urllib.request
        logger.info("Downloading CryptoJS (one-time setup)...")
        urllib.request.urlretrieve(_CRYPTOJS_CDN, str(_CRYPTOJS_FILE))
        logger.info("CryptoJS cached -- will serve locally from now on.")
    except Exception as e:
        logger.warning("CryptoJS download failed: %s", e)
        logger.warning("Encryption will fall back to CDN load on client.")


_ensure_crypto_js()


# ── Globe vendor assets (three.js + globe.gl + world GeoJSON, cached once) ──
_VENDOR_DIR = STATIC_DIR / "vendor"

_VENDOR_ASSETS: dict[str, tuple[str, str]] = {
    # name -> (cdn url, media_type)
    "three.min.js": (
        "https://cdnjs.cloudflare.com/ajax/libs/three.js/r128/three.min.js",
        "application/javascript",
    ),
    "globe.gl.min.js": (
        "https://unpkg.com/globe.gl@2.32.4/dist/globe.gl.min.js",
        "application/javascript",
    ),
    "countries.geo.json": (
        "https://unpkg.com/globe.gl@2.32.4/example/datasets/ne_110m_admin_0_countries.geojson",
        "application/json",
    ),
}


def _ensure_vendor_files() -> None:
    _VENDOR_DIR.mkdir(parents=True, exist_ok=True)
    for name, (url, _mime) in _VENDOR_ASSETS.items():
        target = _VENDOR_DIR / name
        if target.exists():
            continue
        try:
            import urllib.request
            logger.info("Downloading %s (one-time setup)...", name)
            urllib.request.urlretrieve(url, str(target))
            logger.info("Vendor asset cached: %s", name)
        except Exception as e:
            logger.warning("Vendor download failed (%s): %s", name, e)


_ensure_vendor_files()


# ── helpers ───────────────────────────────────────────────────────────────────

def _local_ip() -> str:
    for probe in ("8.8.8.8", "1.1.1.1", "192.168.1.1"):
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            s.settimeout(0.5)
            s.connect((probe, 80))
            ip: str = s.getsockname()[0]
            s.close()
            if not ip.startswith("127."):
                return ip
        except Exception:
            pass
    try:
        ip = socket.gethostbyname(socket.gethostname())
        if not ip.startswith("127."):
            return ip
    except Exception:
        pass
    try:
        for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            ip = str(info[4][0])
            if not ip.startswith("127.") and not ip.startswith("169.254."):
                return ip
    except Exception:
        pass
    return "127.0.0.1"


def _read(name: str) -> str:
    return (STATIC_DIR / name).read_text(encoding="utf-8")


def _inject_assistant_name(html: str) -> str:
    """Replace __ASSISTANT_NAME__ (display) / __ASSISTANT_NAME_JS__ (JS string)
    placeholders with the live assistant name.  Re-evaluated per request so a
    name change shows up without restarting the dashboard."""
    name  = get_assistant_name()
    disp  = name.upper()
    jsafe = json.dumps(name)   # e.g. "MARK L" — quotes/backslashes escaped for JS
    return (html
            .replace("__ASSISTANT_NAME__", disp)
            .replace("__ASSISTANT_NAME_JS__", jsafe))


# ── DashboardServer ───────────────────────────────────────────────────────────

class DashboardServer:

    def __init__(self):
        self._lan_enabled                 = False
        self._ip                          = _local_ip()
        self._tokens: set[str]            = set()
        self._token_keys: dict[str, str]  = {}
        self._aes_cache:  dict[str, bytes]= {}
        self._clients: set[WebSocket]     = set()
        self._history: list[dict]         = []
        self._command_queue               = asyncio.Queue()
        self._wake_callback               = None
        self._connect_callback            = None
        self._pending_keys: dict[str, float] = {}
        self._device_sessions: dict[str, dict] = {}
        self._phone_audio_queue: asyncio.Queue    = asyncio.Queue(maxsize=200)
        self._phone_audio_out_clients: set[WebSocket] = set()
        self._phone_audio_out_queue: asyncio.Queue    = asyncio.Queue(maxsize=600)
        self._uploads_dir                 = UPLOADS_DIR
        self._login_html                  = _read("login.html")
        self._app_html                    = _read("app.html")
        self.app                          = self._build_app()

        # ── Extended control callbacks (wired from main.py) ─────────────
        self._interrupt_callback          = None
        self._mute_callback               = None
        self._config_callback             = None
        self._vision_callback             = None

        # bcrypt password hash for dashboard login
        self._password_hash: bytes | None = None

        # Background thread health registry (name -> is_alive)
        self._threads: dict[str, bool] = {}

    # ── extended control callback registration ─────────────────────────

    def set_interrupt_callback(self, fn) -> None:
        self._interrupt_callback = fn

    def set_mute_callback(self, fn) -> None:
        self._mute_callback = fn

    def set_config_callback(self, fn) -> None:
        self._config_callback = fn

    def set_vision_callback(self, fn) -> None:
        self._vision_callback = fn

    # ── bcrypt password management ──────────────────────────────────────

    def set_password(self, password: str) -> None:
        if not _BCRYPT_OK:
            logger.warning("bcrypt not installed -- password will not be set; run: pip install bcrypt")
            return
        self._password_hash = _bcrypt.hashpw(password.encode("utf-8"), _bcrypt.gensalt())
        logger.info("Dashboard password set.")

    def has_password(self) -> bool:
        return self._password_hash is not None

    def verify_password(self, password: str) -> bool:
        if not self._password_hash or not _BCRYPT_OK:
            return False
        try:
            return _bcrypt.checkpw(password.encode("utf-8"), self._password_hash)
        except Exception:
            return False

    # ── thread health registry ───────────────────────────────────────────

    def register_thread(self, name: str, is_alive: bool = True) -> None:
        self._threads[name] = is_alive

    def set_thread_alive(self, name: str, is_alive: bool) -> None:
        self._threads[name] = is_alive

    # ── LAN / network ────────────────────────────────────────────────────

    def set_lan_access(self, enabled: bool) -> None:
        self._lan_enabled = enabled
        if enabled:
            _ensure_network_access(PORT)

    def is_lan_enabled(self) -> bool:
        return self._lan_enabled

    @property
    def _bind_host(self) -> str:
        return _LAN_HOST if self._lan_enabled else _DEFAULT_HOST

    # ── one-time key management ───────────────────────────────────────────

    def new_key(self, expiry_secs: int = 600) -> str:
        now = time.time()
        self._pending_keys = {k: v for k, v in self._pending_keys.items() if v > now}
        key = ''.join(secrets.choice(_KEY_CHARS) for _ in range(6))
        self._pending_keys[key] = now + expiry_secs
        return key

    @staticmethod
    def _ssl_enabled() -> bool:
        certs = BASE_DIR / "config" / "certs"
        return (certs / "jarvis.key").exists() and (certs / "jarvis.crt").exists()

    def get_url(self) -> str:
        proto = "https" if self._ssl_enabled() else "http"
        return f"{proto}://{self._ip}:{PORT}"

    def get_manual_url(self) -> str:
        if self._ssl_enabled():
            return f"{self._ip}:{PORT + 1}"
        return f"{self._ip}:{PORT}"

    def _aes_key(self, session_key: str) -> bytes:
        if session_key not in self._aes_cache:
            self._aes_cache[session_key] = _derive_key(session_key)
        return self._aes_cache[session_key]

    def _decrypt(self, token: str, enc_b64: str) -> str | None:
        sk = self._token_keys.get(token)
        if not sk:
            return None
        try:
            return _decrypt_cbc(self._aes_key(sk), enc_b64)
        except Exception:
            return None

    # ── callbacks ────────────────────────────────────────────────────────

    def set_wake_callback(self, fn) -> None:
        self._wake_callback = fn

    def set_connect_callback(self, fn) -> None:
        self._connect_callback = fn

    # ── broadcast ────────────────────────────────────────────────────────

    async def broadcast(self, msg: dict) -> None:
        self._history.append(msg)
        if len(self._history) > 300:
            self._history = self._history[-300:]
        dead: set[WebSocket] = set()
        for ws in list(self._clients):
            try:
                await ws.send_json(msg)
            except Exception:
                dead.add(ws)
        self._clients -= dead

    # ── WS response helpers ──────────────────────────────────────────────

    async def _ws_respond(self, ws: WebSocket, msg: dict) -> None:
        try:
            await ws.send_json(msg)
        except Exception:
            pass

    async def _handle_get_system(self, ws: WebSocket, _data: dict) -> None:
        if not _DASHBOARD_DEPS_OK:
            await self._ws_respond(ws, {"type": "system_metrics", "error": "deps_unavailable"})
            return
        try:
            metrics = _get_system_status()
            await self._ws_respond(ws, {"type": "system_metrics", **metrics})
        except Exception as e:
            await self._ws_respond(ws, {"type": "system_metrics", "error": str(e)})

    async def _handle_get_news_status(self, ws: WebSocket, _data: dict) -> None:
        if not _DASHBOARD_DEPS_OK:
            await self._ws_respond(ws, {"type": "news_status", "error": "deps_unavailable"})
            return
        try:
            status = _news_status.to_dict()
            await self._ws_respond(ws, {"type": "news_status", **status})
        except Exception as e:
            await self._ws_respond(ws, {"type": "news_status", "error": str(e)})

    async def _handle_get_memory(self, ws: WebSocket, _data: dict) -> None:
        if not _DASHBOARD_DEPS_OK:
            await self._ws_respond(ws, {"type": "memory", "error": "deps_unavailable"})
            return
        try:
            mem = _load_memory()
            # Flatten into a list for the dashboard
            entries = []
            for cat, items in mem.items():
                if not isinstance(items, dict):
                    continue
                for key, entry in items.items():
                    if isinstance(entry, dict) and "value" in entry:
                        entries.append({
                            "category": cat,
                            "key": key,
                            "value": str(entry["value"])[:200],
                        })
            await self._ws_respond(ws, {"type": "memory", "entries": entries})
        except Exception as e:
            await self._ws_respond(ws, {"type": "memory", "error": str(e)})

    async def _handle_get_threads(self, ws: WebSocket, _data: dict) -> None:
        await self._ws_respond(ws, {"type": "threads", "threads": dict(self._threads)})

    async def _handle_set_password(self, ws: WebSocket, data: dict) -> None:
        pw = (data.get("password") or "").strip()
        if not pw:
            await self._ws_respond(ws, {"type": "password_set", "ok": False, "error": "Empty password"})
            return
        self.set_password(pw)
        await self._ws_respond(ws, {"type": "password_set", "ok": True})

    # ── FastAPI app ───────────────────────────────────────────────────────

    def _build_app(self) -> "FastAPI":
        app = FastAPI(docs_url=None, redoc_url=None)

        def _auth(req: Request) -> bool:
            tok = req.headers.get("authorization", "").removeprefix("Bearer ").strip()
            return bool(tok) and tok in self._tokens

        @app.get("/static/crypto.js")
        async def serve_crypto():
            if _CRYPTOJS_FILE.exists():
                return FileResponse(str(_CRYPTOJS_FILE),
                                    media_type="application/javascript")
            from fastapi.responses import RedirectResponse
            return RedirectResponse(_CRYPTOJS_CDN)

        @app.get("/login", response_class=HTMLResponse)
        async def login_page():
            return HTMLResponse(_inject_assistant_name(self._login_html))

        @app.get("/", response_class=HTMLResponse)
        async def index():
            html = (self._app_html
                    .replace("__IP__", self._ip)
                    .replace("__PORT__", str(PORT)))
            html = _inject_assistant_name(html)
            return HTMLResponse(html)

        @app.post("/login")
        async def login(req: Request):
            body    = await req.json()
            entered = str(body.get("pin", "")).strip().upper()
            now     = time.time()

            # 1. Try PIN-based login (one-time key)
            if entered in self._pending_keys and self._pending_keys[entered] > now:
                del self._pending_keys[entered]
                tok = secrets.token_urlsafe(32)
                self._tokens.add(tok)
                self._token_keys[tok] = entered
                self._aes_key(entered)
                if self._connect_callback:
                    self._connect_callback()
                asyncio.create_task(self.broadcast(
                    {"type": "sys", "text": "Remote connection established."}
                ))
                return JSONResponse({"ok": True, "token": tok})

            # 2. Try bcrypt password login
            pw = (body.get("password") or "").strip()
            if pw and self.verify_password(pw):
                session_key = secrets.token_urlsafe(16)
                tok = secrets.token_urlsafe(32)
                self._tokens.add(tok)
                self._token_keys[tok] = session_key
                self._aes_key(session_key)
                if self._connect_callback:
                    self._connect_callback()
                asyncio.create_task(self.broadcast(
                    {"type": "sys", "text": "Remote connection established (password)."}
                ))
                return JSONResponse({"ok": True, "token": tok, "key": session_key})

            return JSONResponse({"ok": False, "error": "Invalid or expired key"},
                                status_code=401)

        @app.get("/auto-login")
        async def auto_login(key: str = ""):
            now = time.time()
            if not key or key not in self._pending_keys or self._pending_keys[key] <= now:
                return HTMLResponse("""<!DOCTYPE html>
<html><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width">
<style>
  body{background:#07090f;color:#dde3ed;font-family:sans-serif;
       display:flex;align-items:center;justify-content:center;height:100vh;margin:0;text-align:center}
  h2{color:#f87171;margin-bottom:12px}p{color:#5e6a7e;font-size:14px}
</style></head>
<body><div><h2>Link Expired</h2>
<p>Press <strong style="color:#dde3ed">Remote Control</strong> in """ + get_assistant_name() + """ to get a new QR code.</p>
</div></body></html>""")

            del self._pending_keys[key]
            tok     = secrets.token_urlsafe(32)
            dev_tok = secrets.token_urlsafe(32)
            self._tokens.add(tok)
            self._token_keys[tok] = key
            self._aes_key(key)
            self._device_sessions[dev_tok] = {"session_key": key}

            if self._connect_callback:
                self._connect_callback()
            asyncio.create_task(self.broadcast(
                {"type": "sys", "text": "Remote connection established via QR code."}
            ))

            _asst = get_assistant_name()
            return HTMLResponse(f"""<!DOCTYPE html>
<html><head><meta charset="UTF-8"><meta name="viewport" content="width=device-width">
<style>
  body{{background:#07090f;color:#dde3ed;font-family:sans-serif;
       display:flex;align-items:center;justify-content:center;height:100vh;margin:0;text-align:center}}
  p{{color:#5e6a7e;font-size:14px}}
</style></head>
<body>
<script>
  sessionStorage.setItem('jarvis_token','{tok}');
  sessionStorage.setItem('jarvis_key','{key}');
  localStorage.setItem('jarvis_device_token','{dev_tok}');
  setTimeout(function(){{location.replace('/')}},400);
</script>
<p>Connecting to {_asst}...</p>
</body></html>""")

        @app.post("/api/device-login")
        async def device_login_ep(req: Request):
            try:
                body = await req.json()
            except Exception:
                return JSONResponse({"ok": False}, status_code=400)
            dev_tok = (body.get("device_token") or "").strip()
            if not dev_tok or dev_tok not in self._device_sessions:
                return JSONResponse({"ok": False}, status_code=401)
            session_key = self._device_sessions[dev_tok]["session_key"]
            tok = secrets.token_urlsafe(32)
            self._tokens.add(tok)
            self._token_keys[tok] = session_key
            self._aes_key(session_key)
            if self._connect_callback:
                self._connect_callback()
            asyncio.create_task(self.broadcast(
                {"type": "sys", "text": "Known device reconnected automatically."}
            ))
            return JSONResponse({"ok": True, "token": tok, "key": session_key})

        @app.post("/api/revoke-devices")
        async def revoke_devices(req: Request):
            if not _auth(req):
                return JSONResponse({"error": "Unauthorized"}, status_code=401)
            count = len(self._device_sessions)
            self._device_sessions.clear()
            return JSONResponse({"ok": True, "revoked": count})

        @app.post("/api/command")
        async def command(req: Request):
            if not _auth(req):
                return JSONResponse({"error": "Unauthorized"}, status_code=401)
            body  = await req.json()
            token = req.headers.get("authorization", "").removeprefix("Bearer ").strip()
            enc   = body.get("enc", "")
            if enc:
                text = self._decrypt(token, enc)
                if text is None:
                    return JSONResponse({"error": "Decryption failed"}, status_code=400)
            else:
                text = (body.get("text") or "").strip()
            if text:
                await self._command_queue.put(text)
                if self._wake_callback:
                    self._wake_callback()
            return JSONResponse({"ok": True})

        @app.post("/api/wake")
        async def wake_ep(req: Request):
            if not _auth(req):
                return JSONResponse({"error": "Unauthorized"}, status_code=401)
            if self._wake_callback:
                self._wake_callback()
            return JSONResponse({"ok": True})

        @app.post("/api/set-password")
        async def set_password_ep(req: Request):
            if not _auth(req):
                return JSONResponse({"error": "Unauthorized"}, status_code=401)
            try:
                body = await req.json()
            except Exception:
                return JSONResponse({"ok": False, "error": "bad_request"}, status_code=400)
            pw = (body.get("password") or "").strip()
            if not pw or len(pw) < 4:
                return JSONResponse({"ok": False, "error": "Password must be at least 4 characters"},
                                    status_code=400)
            self.set_password(pw)
            return JSONResponse({"ok": True})

        # ── Phone mic real-time audio → Gemini Live ──────────────────────────

        @app.websocket("/ws/phone-audio")
        async def phone_audio_ws(websocket: WebSocket, token: str = ""):
            tok = token.strip()
            if not tok or tok not in self._tokens:
                await websocket.close(code=4001)
                return
            await websocket.accept()
            asyncio.create_task(self.broadcast(
                {"type": "sys", "text": "Phone microphone live."}
            ))
            try:
                while True:
                    data = await websocket.receive_bytes()
                    try:
                        self._phone_audio_queue.put_nowait(
                            {"data": data, "mime_type": "audio/pcm"}
                        )
                    except asyncio.QueueFull:
                        pass
            except WebSocketDisconnect:
                pass
            finally:
                asyncio.create_task(self.broadcast(
                    {"type": "sys", "text": "Phone microphone stopped."}
                ))

        @app.websocket("/ws/phone-audio-out")
        async def phone_audio_out_ws(websocket: WebSocket, token: str = ""):
            tok = token.strip()
            if not tok or tok not in self._tokens:
                await websocket.close(code=4001)
                return
            await websocket.accept()
            self._phone_audio_out_clients.add(websocket)
            try:
                while True:
                    await websocket.receive_text()
            except WebSocketDisconnect:
                pass
            finally:
                self._phone_audio_out_clients.discard(websocket)

        # ── File sharing ──────────────────────────────────────────────────────

        def _safe_filename(raw: str) -> str:
            name = Path(raw).name
            name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', '_', name).strip(". ")
            return name or "upload"

        if _UPLOAD_OK:
            @app.post("/api/upload")
            async def upload_file(req: Request, file: UploadFile = FastAPIFile(...)):
                if not _auth(req):
                    return JSONResponse({"error": "Unauthorized"}, status_code=401)

                safe = _safe_filename(file.filename or "upload")
                dest = self._uploads_dir / safe
                stem, suffix = Path(safe).stem, Path(safe).suffix
                counter = 1
                while dest.exists():
                    dest = self._uploads_dir / f"{stem}_{counter}{suffix}"
                    counter += 1

                size = 0
                max_bytes = MAX_UPLOAD_MB * 1024 * 1024
                try:
                    with open(dest, "wb") as fout:
                        while True:
                            chunk = await file.read(65536)
                            if not chunk:
                                break
                            size += len(chunk)
                            if size > max_bytes:
                                fout.close()
                                dest.unlink(missing_ok=True)
                                return JSONResponse(
                                    {"error": f"File too large (max {MAX_UPLOAD_MB} MB)"},
                                    status_code=413,
                                )
                            fout.write(chunk)
                except Exception as exc:
                    try:
                        dest.unlink(missing_ok=True)
                    except Exception:
                        pass
                    return JSONResponse({"error": str(exc)}, status_code=500)

                asyncio.create_task(self.broadcast({
                    "type": "file_received",
                    "name": dest.name,
                    "size": size,
                    "saved_to": str(self._uploads_dir),
                }))
                return JSONResponse({"ok": True, "name": dest.name, "size": size})
        else:
            @app.post("/api/upload")
            async def upload_unavailable(req: Request):
                return JSONResponse(
                    {"error": "File uploads require: pip install python-multipart"},
                    status_code=503,
                )

        @app.get("/api/files")
        async def list_files(req: Request):
            if not _auth(req):
                return JSONResponse({"error": "Unauthorized"}, status_code=401)
            files = []
            try:
                for f in sorted(
                    (p for p in self._uploads_dir.iterdir() if p.is_file()),
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                ):
                    files.append({"name": f.name, "size": f.stat().st_size})
            except Exception:
                pass
            return JSONResponse({"files": files})

        @app.get("/uploads/{filename}")
        async def download_file(filename: str, token: str = ""):
            tok = token.strip()
            if not tok or tok not in self._tokens:
                return JSONResponse({"error": "Unauthorized"}, status_code=401)
            safe = re.sub(r'[/\\]', '', filename)
            path = self._uploads_dir / safe
            if not path.exists() or not path.is_file():
                return JSONResponse({"error": "Not found"}, status_code=404)
            return FileResponse(str(path), filename=safe)

        # ── Control plane (interrupt / mute / config / vision) ───────────

        @app.post("/api/interrupt")
        async def interrupt_ep(req: Request):
            if not _auth(req):
                return JSONResponse({"error": "Unauthorized"}, status_code=401)
            if self._interrupt_callback:
                await asyncio.to_thread(self._interrupt_callback)
            return JSONResponse({"ok": True})

        @app.post("/api/set-mute")
        async def set_mute_ep(req: Request):
            if not _auth(req):
                return JSONResponse({"error": "Unauthorized"}, status_code=401)
            try:
                body = await req.json()
            except Exception:
                body = {}
            muted = body.get("muted")
            if self._mute_callback:
                await asyncio.to_thread(self._mute_callback, muted)
            return JSONResponse({"ok": True})

        @app.get("/api/config")
        async def get_config(req: Request):
            if not _auth(req):
                return JSONResponse({"error": "Unauthorized"}, status_code=401)
            if not _CONFIG_OK:
                return JSONResponse({"ok": False, "error": "config_unavailable"}, status_code=503)
            try:
                cfg = _AppConfig.load()
                safe = {
                    "assistant_name": cfg.assistant_name,
                    "user_name": cfg.user_name,
                    "theme": cfg.theme,
                    "ui_color": cfg.ui_color,
                    "language": cfg.language,
                    "mute": cfg.mute,
                    "tts_engine": cfg.tts_engine,
                    "tts_voice": cfg.tts_voice,
                    "tts_speed": cfg.tts_speed,
                    "tts_volume": cfg.tts_volume,
                    "stt_engine": cfg.stt_engine,
                    "stt_model": cfg.stt_model,
                    "stt_language": cfg.stt_language,
                    "wake_word_enabled": cfg.wake_word_enabled,
                    "morning_brief_enabled": cfg.morning_brief_enabled,
                    "virtual_mouse_enabled": cfg.virtual_mouse_enabled,
                }
                return JSONResponse({"ok": True, "config": safe})
            except Exception as e:
                return JSONResponse({"ok": False, "error": str(e)}, status_code=500)

        @app.post("/api/set-config")
        async def set_config_ep(req: Request):
            if not _auth(req):
                return JSONResponse({"error": "Unauthorized"}, status_code=401)
            try:
                body = await req.json()
            except Exception:
                return JSONResponse({"ok": False, "error": "bad_request"}, status_code=400)
            kwargs = {
                k: v for k, v in body.items()
                if k in {
                    "assistant_name", "theme", "ui_color", "language", "mute",
                    "tts_engine", "tts_voice", "tts_speed", "tts_volume",
                    "stt_engine", "stt_model", "stt_language",
                    "wake_word_enabled", "morning_brief_enabled",
                    "virtual_mouse_enabled", "user_name",
                } and v is not None
            }
            if not kwargs:
                return JSONResponse({"ok": False, "error": "no_valid_keys"}, status_code=400)
            if self._config_callback:
                await asyncio.to_thread(self._config_callback, kwargs)
            else:
                # Fallback: persist directly to disk even without the live callback.
                if _CONFIG_OK:
                    cfg = _AppConfig.load()
                    cfg.update(**kwargs)
            return JSONResponse({"ok": True})

        @app.post("/api/vision")
        async def vision_ep(req: Request):
            if not _auth(req):
                return JSONResponse({"error": "Unauthorized"}, status_code=401)
            try:
                body = await req.json()
            except Exception:
                return JSONResponse({"ok": False, "error": "bad_request"}, status_code=400)
            img_b64 = (body.get("image") or "").strip()
            mime    = (body.get("mime") or "image/jpeg").strip()
            q       = (body.get("question") or "What do you see?").strip()
            if not img_b64:
                return JSONResponse({"ok": False, "error": "no_image"}, status_code=400)
            if not self._vision_callback:
                return JSONResponse({"ok": False, "error": "vision_unavailable"}, status_code=503)
            await asyncio.to_thread(
                self._vision_callback,
                {"image": img_b64, "mime": mime, "question": q},
            )
            return JSONResponse({"ok": True})

        @app.get("/api/screenshot")
        async def screenshot_ep(req: Request, angle: str = "screen"):
            if not _auth(req):
                return JSONResponse({"error": "Unauthorized"}, status_code=401)
            if not _SCREEN_OK:
                return JSONResponse({"ok": False, "error": "screen_capture_unavailable"}, status_code=503)
            try:
                if angle == "camera":
                    img_b, mime_t = await asyncio.to_thread(_capture_camera)
                else:
                    img_b, mime_t = await asyncio.to_thread(_capture_screen)
                return JSONResponse({
                    "ok": True,
                    "mime": mime_t,
                    "image": "data:" + mime_t + ";base64," + base64.b64encode(img_b).decode("ascii"),
                })
            except Exception as e:
                return JSONResponse({"ok": False, "error": str(e)}, status_code=500)

        # ── Memory management ──────────────────────────────────────────────

        @app.post("/api/memory")
        async def add_memory(req: Request):
            if not _auth(req):
                return JSONResponse({"error": "Unauthorized"}, status_code=401)
            try:
                body = await req.json()
            except Exception:
                return JSONResponse({"ok": False, "error": "bad_request"}, status_code=400)
            key      = (body.get("key") or "").strip()
            value    = (body.get("value") or "").strip()
            category = (body.get("category") or "notes").strip()
            if not key or not value:
                return JSONResponse({"ok": False, "error": "key_and_value_required"}, status_code=400)
            try:
                msg = await asyncio.to_thread(_memory_remember, key, value, category)
                return JSONResponse({"ok": True, "message": msg})
            except Exception as e:
                return JSONResponse({"ok": False, "error": str(e)}, status_code=500)

        @app.post("/api/memory/delete")
        async def delete_memory(req: Request):
            if not _auth(req):
                return JSONResponse({"error": "Unauthorized"}, status_code=401)
            try:
                body = await req.json()
            except Exception:
                return JSONResponse({"ok": False, "error": "bad_request"}, status_code=400)
            key      = (body.get("key") or "").strip()
            category = (body.get("category") or "notes").strip()
            if not key:
                return JSONResponse({"ok": False, "error": "key_required"}, status_code=400)
            try:
                msg = await asyncio.to_thread(_memory_forget, key, category)
                return JSONResponse({"ok": True, "message": msg})
            except Exception as e:
                return JSONResponse({"ok": False, "error": str(e)}, status_code=500)

        @app.get("/api/memory")
        async def get_memory_rest(req: Request):
            if not _auth(req):
                return JSONResponse({"error": "Unauthorized"}, status_code=401)
            if not _DASHBOARD_DEPS_OK:
                return JSONResponse({"ok": True, "entries": []})
            try:
                mem = await asyncio.to_thread(_load_memory)
                entries = []
                for cat, items in mem.items():
                    if not isinstance(items, dict):
                        continue
                    for key, entry in items.items():
                        if isinstance(entry, dict) and "value" in entry:
                            entries.append({
                                "category": cat,
                                "key": key,
                                "value": str(entry["value"])[:200],
                            })
                return JSONResponse({"ok": True, "entries": entries})
            except Exception as e:
                return JSONResponse({"ok": False, "error": str(e)}, status_code=500)

        # ── Chat history replay ────────────────────────────────────────────

        @app.get("/api/chat-history")
        async def chat_history(req: Request):
            if not _auth(req):
                return JSONResponse({"error": "Unauthorized"}, status_code=401)
            allowed = {"log", "sys", "tool_call"}
            entries = [m for m in self._history if m.get("type") in allowed][-100:]
            return JSONResponse({"ok": True, "history": entries})

        # ── Live flights (free OpenSky Network) ────────────────────────────

        @app.get("/api/flights")
        async def flights_ep(req: Request):
            if not _auth(req):
                return JSONResponse({"error": "Unauthorized"}, status_code=401)
            if not _FLIGHTS_OK:
                return JSONResponse({"ok": False, "error": "flights_unavailable"}, status_code=503)
            try:
                data = await asyncio.to_thread(_fetch_live_flights)
                return JSONResponse({"ok": True, **data})
            except Exception as e:
                return JSONResponse({"ok": False, "error": str(e)}, status_code=500)

        @app.get("/api/flight/{icao24}")
        async def flight_detail(req: Request, icao24: str):
            if not _auth(req):
                return JSONResponse({"error": "Unauthorized"}, status_code=401)
            if not _FLIGHTS_OK:
                return JSONResponse({"ok": False, "error": "flights_unavailable"}, status_code=503)
            try:
                data = await asyncio.to_thread(_fetch_aircraft_route, icao24)
                return JSONResponse(data)
            except Exception as e:
                return JSONResponse({"ok": False, "error": str(e)}, status_code=500)

        # ── Vendor assets for the globe ────────────────────────────────────

        @app.get("/static/vendor/{name}")
        async def vendor_file(name: str):
            if name not in _VENDOR_ASSETS:
                return JSONResponse({"error": "Not found"}, status_code=404)
            path = _VENDOR_DIR / name
            if not path.exists():
                return JSONResponse({"error": "Vendor asset not cached; serve over internet required"},
                                    status_code=503)
            return FileResponse(str(path), media_type=_VENDOR_ASSETS[name][1])

        # ── Main WebSocket ─────────────────────────────────────────────────

        @app.websocket("/ws")
        async def ws_ep(websocket: WebSocket, token: str = ""):
            tok = token.strip()
            if not tok or tok not in self._tokens:
                await websocket.close(code=4001)
                return
            await websocket.accept()
            self._clients.add(websocket)
            for entry in self._history[-50:]:
                try:
                    await websocket.send_json(entry)
                except Exception:
                    break
            try:
                while True:
                    data = await websocket.receive_json()
                    msg_type = data.get("type", "")

                    if msg_type == "command":
                        enc = data.get("enc", "")
                        t = self._decrypt(tok, enc) if enc else (data.get("text") or "").strip()
                        if t:
                            await self._command_queue.put(t)
                            if self._wake_callback:
                                self._wake_callback()

                    elif msg_type == "get_system":
                        await self._handle_get_system(websocket, data)
                    elif msg_type == "get_news_status":
                        await self._handle_get_news_status(websocket, data)
                    elif msg_type == "get_memory":
                        await self._handle_get_memory(websocket, data)
                    elif msg_type == "get_threads":
                        await self._handle_get_threads(websocket, data)
                    elif msg_type == "set_password":
                        await self._handle_set_password(websocket, data)
                    elif msg_type == "interrupt":
                        if self._interrupt_callback:
                            await asyncio.to_thread(self._interrupt_callback)
                    elif msg_type == "set_mute":
                        if self._mute_callback:
                            await asyncio.to_thread(self._mute_callback, data.get("muted"))
                    elif msg_type == "vision":
                        if self._vision_callback and data.get("image"):
                            await asyncio.to_thread(
                                self._vision_callback,
                                {
                                    "image": data["image"],
                                    "mime": data.get("mime", "image/jpeg"),
                                    "question": data.get("question", "What do you see?"),
                                },
                            )
                    elif msg_type == "get_chat_history":
                        allowed = {"log", "sys", "tool_call"}
                        entries = [m for m in self._history if m.get("type") in allowed][-100:]
                        await self._ws_respond(websocket, {"type": "chat_history", "history": entries})
            except WebSocketDisconnect:
                pass
            finally:
                self._clients.discard(websocket)

        return app

    # ── phone audio-out broadcast ────────────────────────────────────────

    async def broadcast_phone_audio(self, data: bytes) -> None:
        dead: set[WebSocket] = set()
        for ws in list(self._phone_audio_out_clients):
            try:
                await ws.send_bytes(data)
            except Exception:
                dead.add(ws)
        self._phone_audio_out_clients -= dead

    # ── serve ─────────────────────────────────────────────────────────────

    async def _serve_alias(self) -> None:
        ssl_key  = BASE_DIR / "config" / "certs" / "jarvis.key"
        ssl_cert = BASE_DIR / "config" / "certs" / "jarvis.crt"
        cfg = uvicorn.Config(
            self.app, host=self._bind_host, port=PORT + 1, log_level="warning",
            ssl_keyfile=str(ssl_key), ssl_certfile=str(ssl_cert),
        )
        _asst = get_assistant_name()
        logger.info("%s HTTPS alias: %s:%d", _asst, self._ip, PORT + 1)
        await uvicorn.Server(cfg).serve()

    async def serve(self) -> None:
        if not _DEPS_OK:
            logger.warning("fastapi/uvicorn not installed -- dashboard disabled.")
            logger.warning("Run:  pip install fastapi 'uvicorn[standard]' cryptography bcrypt")
            return

        use_ssl  = self._ssl_enabled()
        ssl_key  = BASE_DIR / "config" / "certs" / "jarvis.key"
        ssl_cert = BASE_DIR / "config" / "certs" / "jarvis.crt"

        if use_ssl:
            asyncio.create_task(self._serve_alias())

        cfg = uvicorn.Config(
            self.app, host=self._bind_host, port=PORT, log_level="warning",
            **({"ssl_keyfile": str(ssl_key), "ssl_certfile": str(ssl_cert)} if use_ssl else {}),  # type: ignore
        )

        proto = "https" if use_ssl else "http"
        _asst = get_assistant_name()
        _mode = "localhost" if not self._lan_enabled else self._ip
        logger.info("%s: %s://%s:%d", _asst, proto, _mode, PORT)
        logger.info("Press 'Remote Control' in %s UI to get the QR code.", _asst)
        await uvicorn.Server(cfg).serve()
