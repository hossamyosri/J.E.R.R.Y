"""Phase 1 tests â€” dashboard network isolation (hardening).

Covers: default localhost binding, fail-closed LAN activation, LAN
deactivation (listener stop + credential invalidation), authentication of
protected endpoints, and CDN/vendor asset integrity fail-closed serving.

No real JARViS runtime is launched; the dashboard server is exercised only
through in-process objects and FastAPI TestClient.  No microphone, camera,
database, or LAN/network activity.
"""

import asyncio
import socket
import threading

import pytest

from dashboard import server as ds

pytestmark = pytest.mark.skipif(
    not ds._DEPS_OK, reason="fastapi/uvicorn not installed"
)


def _make_server() -> "ds.DashboardServer":
    s = ds.DashboardServer()
    s._ip = "127.0.0.2"          # loopback alias: representative LAN address, never hits a real NIC
    s._password_hash = None
    s._tokens.clear()
    s._token_keys.clear()
    s._pending_keys.clear()
    s._device_sessions.clear()
    return s


class _FakeServer:
    def __init__(self):
        self.should_exit = False


class _FakeWS:
    def __init__(self):
        self.closed_with = None

    async def close(self, code=None):
        self.closed_with = code


def _set_lan(s, enabled: bool):
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = None
    if loop is None:
        return s.set_lan_access(enabled)
    return s.set_lan_access(enabled)


# â”€â”€ 1. default binding is localhost and phone control is off â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def test_default_binding_is_localhost_and_phone_disabled():
    s = ds.DashboardServer()
    try:
        assert s._bind_host == "127.0.0.1"
        assert s.is_lan_enabled() is False
    finally:
        s.set_lan_access(False)


def test_https_alias_listener_removed():
    # The old 5635 HTTPS alias must stay removed (single listener policy).
    assert not hasattr(ds.DashboardServer, "_serve_alias")


# â”€â”€ 2. fail-closed LAN activation â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def test_lan_enable_refused_without_password():
    s = _make_server()
    try:
        assert s.set_lan_access(True) is False
        assert s.is_lan_enabled() is False
        assert s._bind_host == "127.0.0.1"
    finally:
        s.set_lan_access(False)


def test_lan_enable_refused_without_tls(monkeypatch):
    pytestmark2 = None  # (kept local; module-level skipif still applies)
    s = _make_server()
    # botched _ssl_enabled â†’ no TLS â†’ fail closed even with a password set
    monkeypatch.setattr(ds.DashboardServer, "_ssl_enabled", staticmethod(lambda: False))
    s.set_password("testpw-1234")
    try:
        assert s._password_hash is not None, "bcrypt must be available for this test"
        assert s.set_lan_access(True) is False
        assert s.is_lan_enabled() is False
        assert s._bind_host == "127.0.0.1"
    finally:
        s.set_lan_access(False)


def test_lan_enable_succeeds_with_password_tls_and_bind(monkeypatch):
    s = _make_server()
    monkeypatch.setattr(ds.DashboardServer, "_ssl_enabled", staticmethod(lambda: True))
    s.set_password("testpw-1234")
    try:
        assert s.set_lan_access(True) is True
        assert s.is_lan_enabled() is True
        assert s._bind_host == "127.0.0.2"          # LAN interface address only
    finally:
        s.set_lan_access(False)


def test_lan_enable_refused_when_port_unavailable(monkeypatch):
    s = _make_server()
    monkeypatch.setattr(ds.DashboardServer, "_ssl_enabled", staticmethod(lambda: True))
    s.set_password("testpw-1234")
    blocker = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    blocker.bind(("127.0.0.2", ds.PORT))
    blocker.listen(1)
    try:
        assert s.set_lan_access(True) is False       # bind check fails â†’ fail closed
        assert s.is_lan_enabled() is False
        assert s._bind_host == "127.0.0.1"
    finally:
        blocker.close()
        s.set_lan_access(False)


# â”€â”€ 3. LAN deactivation: stop listeners + invalidate credentials â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def test_lan_disable_stops_listeners_and_invalidates_all_phone_state():
    s = _make_server()
    fake_server = _FakeServer()
    s._servers.append(fake_server)

    async def scenario():
        s.set_password("testpw-1234")   # persistent auth gate for LAN mode
        assert s.set_lan_access(True) is True
        s._tokens.add("tok1")
        s._token_keys["tok1"] = "sesskey"
        s._pending_keys["ABC123"] = 99999999999.0
        s._device_sessions["dev1"] = {"session_key": "sesskey"}
        # real phone sessions that must be dropped on disable
        ws_main = _FakeWS()
        ws_audio = _FakeWS()
        s._clients.add(ws_main)
        s._phone_audio_out_clients.add(ws_audio)
        s._phone_audio_queue.put_nowait(b"x")
        # user disables phone control
        assert s.set_lan_access(False) is True
        # let scheduled close() tasks run to completion
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        # phone credentials invalidated
        assert not s._tokens
        assert not s._token_keys
        assert not s._pending_keys
        assert not s._device_sessions
        assert s.is_lan_enabled() is False
        assert s._bind_host == "127.0.0.1"
        # listener asked to stop
        assert fake_server.should_exit is True
        # current connections ordered closed
        assert ws_main.closed_with == 4001
        assert ws_audio.closed_with == 4001

    asyncio.run(scenario())


# â”€â”€ 4. authentication: unauthenticated requests get no protected surface â”€â”€â”€â”€

def _client_for(s):
    from fastapi.testclient import TestClient
    return TestClient(s.app)


def test_unauthenticated_protected_api_is_denied():
    s = _make_server()
    c = _client_for(s)
    for method, url, body in [
        ("post", "/api/command", {"text": "shutdown now"}),
        ("post", "/api/wake", {}),
        ("post", "/api/set-password", {"password": "x12345"}),
        ("post", "/api/revoke-devices", {}),
        ("post", "/api/interrupt", {}),
        ("post", "/api/memory/delete", {}),
    ]:
        r = getattr(c, method)(url, json=body)
        assert r.status_code == 401, (method, url, r.status_code)
    # download surface requires a token too
    r = c.get("/uploads/anything.txt")
    assert r.status_code == 401


def test_command_requires_exact_valid_token():
    s = _make_server()
    c = _client_for(s)
    r = c.post("/api/command", json={"text": "hello"},
               headers={"Authorization": "Bearer WRONG"})
    assert r.status_code == 401
    s._tokens.add("TOKEN")
    r = c.post("/api/command", json={"text": "hello"},
               headers={"Authorization": "Bearer TOKEN"})
    assert r.status_code == 200
    # draining the queue proves nothing leaked to the assistant from the
    # unauthenticated attempt
    drained = []
    try:
        while True:
            drained.append(s._command_queue.get_nowait())
    except Exception:
        pass
    assert drained == ["hello"]


def test_websocket_requires_valid_token():
    s = _make_server()
    c = _client_for(s)
    with pytest.raises(Exception):
        with c.websocket_connect("/ws?token=BAD"):
            pass


# â”€â”€ 5. vendor/crypto bundle integrity is enforced (fail closed) â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def test_vendor_bundle_fail_closed_on_tamper(tmp_path, monkeypatch):
    import json
    asst_dir = tmp_path / "vendor"
    asst_dir.mkdir()
    (asst_dir / "three.min.js").write_text("/* tampered */", encoding="utf-8")

    monkeypatch.setattr(ds, "_VENDOR_DIR", asst_dir)

    s = _make_server()
    c = _client_for(s)
    r = c.get("/static/vendor/three.min.js")
    assert r.status_code == 503                    # tampered local bundle refused
    r = c.get("/static/vendor/unknown-bundle.js")
    assert r.status_code == 404


def test_crypto_bundle_fail_closed_when_missing_or_tampered(tmp_path, monkeypatch):
    bad = tmp_path / "crypto-js.min.js"
    bad.write_text("/* tampered */", encoding="utf-8")
    monkeypatch.setattr(ds, "_CRYPTOJS_FILE", bad)
    s = _make_server()
    c = _client_for(s)
    r = c.get("/static/crypto.js")
    assert r.status_code == 503                    # no CDN redirect fallback
    body = r.json()
    assert "error" in body


def test_vendor_and_crypto_integrity_pass_on_real_bundle():
    # Sanity: the shipped, trusted bundles present in this repo must pass.
    for path, expected in [(ds._CRYPTOJS_FILE, ds._CRYPTOJS_SHA256)] + [
        (ds._VENDOR_DIR / name, expected)
        for name, (_mt, expected) in ds._VENDOR_ASSETS.items()
    ]:
        assert ds._integrity_ok(path, expected), path


# â”€â”€ 6. dashboard lifecycle helpers used by main.py teardown â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€â”€

def test_trigger_shutdown_and_noop_outside_loop():
    s = _make_server()
    fake = _FakeServer()
    s._servers.append(fake)
    s.trigger_shutdown()
    assert fake.should_exit is True


# ═══ REGRESSION: LAN listener lifecycle — enable/disable/rebind (review MED-2)
#
# The serve loop is exercised with a fake uvicorn server via the
# `_server_factory`/`_uvicorn_config` seams; no real socket binds beyond the
# in-process bind checks, nothing listens on 0.0.0.0.

class _FakeUvicornConfig:
    def __init__(self, host):
        self.host = host


class _FakeUvicornServer:
    """uvicorn.Server stand-in: started until should_exit is set."""
    def __init__(self, cfg, failures: dict):
        self.host   = cfg.host
        self._failures = failures        # host -> count of failed starts
        self.started = False
        self.should_exit = False

    async def serve(self):
        fails = self._failures.get(self.host, 0)
        if fails:
            self._failures[self.host] = fails - 1
            return                        # startup failed (e.g. bind error)
        self.started = True
        try:
            while not self.should_exit:
                await asyncio.sleep(0.005)
        finally:
            self.started = False


class _RebindHarness:
    """Runs DashboardServer.serve() on its own asyncio loop in a daemon thread
    with the fake uvicorn seams, giving the test synchronous control."""

    def __init__(self, monkeypatch, fail_lan_binds: bool = False):
        s = _make_server()
        s.set_password("testpw-1234")
        monkeypatch.setattr(ds.DashboardServer, "_ssl_enabled",
                            staticmethod(lambda: True))
        monkeypatch.setattr(ds.DashboardServer, "_uvicorn_config",
                            lambda self, host: _FakeUvicornConfig(host))
        monkeypatch.setattr(
            s, "_server_factory",
            lambda cfg: _DeadServer(cfg) if (fail_lan_binds and cfg.host != "127.0.0.1")
            else _FakeUvicornServer(cfg, {}),
        )
        self.s = s

    def start(self):
        import threading as _th
        self._err = []

        def runner():
            try:
                asyncio.run(self.s.serve())
            except Exception as e:
                self._err.append(e)
        self._t = _th.Thread(target=runner, daemon=True)
        self._t.start()
        assert not self._err, self._err
        self._wait(lambda: self.s._active_host is not None, 2.0,
                   "listener never became active")

    @staticmethod
    def _wait(cond, timeout, msg):
        import time
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if cond():
                return True
            time.sleep(0.01)
        raise AssertionError(f"{msg} (timeout {timeout}s)")

    @staticmethod
    def _wait(cond, timeout, msg):
        import time
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if cond():
                return True
            time.sleep(0.01)
        raise AssertionError(f"{msg} (timeout {timeout}s)")


def test_enable_before_start_binds_lan_when_serve_begins(monkeypatch):
    h = _RebindHarness(monkeypatch)
    s = h.s
    try:
        assert s.set_lan_access(True) is True
        assert s._bind_host == "127.0.0.2"        # configured intent is LAN
    finally:
        s.set_lan_access(False)


def test_enable_while_running_rebinds_listener_to_lan(monkeypatch):
    h = _RebindHarness(monkeypatch)
    s = h.s
    try:
        h.start()
        assert s._active_host == "127.0.0.1"      # started on loopback
        hosts_seen = [s._active_host]
        assert s.set_lan_access(True) is True
        h._wait(lambda: s._active_host == "127.0.0.2", 3.0,
                "listener did not rebind to LAN interface")
        hosts_seen.append(s._active_host)
        assert hosts_seen == ["127.0.0.1", "127.0.0.2"]
        # advertised URL is truthful (LAN interface, LAN bound)
        assert s.get_url().startswith("https://127.0.0.2:")
        assert s.get_manual_url().startswith("https://127.0.0.2:")
        # fail-closed advertising gate
        assert s.wait_bind(timeout=0.3) is True
    finally:
        s.set_lan_access(False)
        # lifecycle: disable falls back to the loopback baseline, it does not
        # terminate the local dashboard
        h._wait(lambda: s._active_host == "127.0.0.1", 3.0,
                "listener did not fall back to the loopback baseline")
        s.trigger_shutdown()                       # app-close teardown
        h._wait(lambda: s._active_host is None and not s._servers, 2.0,
                "listener did not stop after trigger_shutdown")


def test_disable_while_running_falls_back_to_localhost(monkeypatch):
    h = _RebindHarness(monkeypatch)
    s = h.s
    h.start()
    assert s._active_host == "127.0.0.1"
    assert s.set_lan_access(True) is True
    h._wait(lambda: s._active_host == "127.0.0.2", 3.0,
            "listener did not rebind to LAN")
    s._tokens.add("tok1")
    s.set_lan_access(False)
    # phone credentials are gone, LAN flag is off, and the listener returns
    # to the loopback baseline — the local dashboard is NOT terminated
    assert s.is_lan_enabled() is False
    h._wait(lambda: "tok1" not in s._tokens, 1.0, "tokens not invalidated")
    h._wait(lambda: not s._device_sessions and not s._pending_keys, 1.0,
            "sessions/pairing keys not invalidated")
    h._wait(lambda: s._active_host == "127.0.0.1", 3.0,
            "listener did not fall back to the loopback baseline")
    assert s._bind_host == "127.0.0.1"
    assert s.get_url().startswith("https://127.0.0.1:")
    assert s.wait_bind(timeout=0.3) is False       # LAN-gated, not loopback
    s.trigger_shutdown()                            # app-close teardown
    h._wait(lambda: s._active_host is None and not s._servers, 2.0,
            "listener did not stop after trigger_shutdown")


def test_failed_rebind_reverts_lan_fail_closed(monkeypatch):
    # First (loopback) start succeeds; any LAN-interface start fails.
    h = _RebindHarness(monkeypatch, fail_lan_binds=True)
    s = h.s
    h.start()
    assert s._active_host == "127.0.0.1"
    assert s.set_lan_access(True) is True
    h._wait(lambda: s.is_lan_enabled() is False, 3.0,
            "LAN was not reverted to OFF after bind failure")
    # a failed LAN rebind must NOT kill the baseline localhost dashboard
    h._wait(lambda: s._active_host == "127.0.0.1", 3.0,
            "listener did not fall back to the loopback baseline")
    assert s._bind_host == "127.0.0.1"
    assert s.get_url().startswith("https://127.0.0.1:")   # truth: loopback only
    assert s.wait_bind(timeout=0.2) is False            # no LAN URL advertised
    assert not s._tokens and not s._pending_keys        # no stale auth state


class _DeadServer:
    """Fake uvicorn server whose startup never completes (bind error)."""
    def __init__(self, cfg):
        self.host = cfg.host
        self.started = False
        self.should_exit = False

    async def serve(self):
        return

