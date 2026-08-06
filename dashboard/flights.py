"""dashboard/flights.py — live flight data via the free OpenSky Network API.

OpenSky is the free (no API key) real-time source used here.  Two public
endpoints are consumed:

* ``/api/states/all``            → live aircraft states (position, speed, heading)
* ``/api/flights/aircraft``      → per-aircraft flight history (departure/arrival)

Live states are cached briefly so the web globe polls without hammering the
anonymous quota.  Airport codes are resolved against a bundled ``airports.json``
so the UI can draw origin → destination arcs and label the route.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from pathlib import Path

try:
    import requests as _requests
    _HTTP_OK = True
except ImportError:
    _requests = None
    _HTTP_OK = False

logger = logging.getLogger(__name__)

OPENSKY_LIVE      = "https://opensky-network.org/api/states/all"
OPENSKY_AIRCRAFT  = "https://opensky-network.org/api/flights/aircraft"
OPENSKY_TIMEOUT   = 15
LIVE_CACHE_TTL    = 25.0
ROUTE_WINDOW_DAYS = 7

AIRPORTS_FILE = Path(__file__).parent / "static" / "airports.json"

_lock    = threading.Lock()
_cache   = {"ts": 0.0, "data": None}


def _airport_db() -> dict:
    """Lazy-loaded dict: ICAO → airport record (bundled airports.json)."""
    if getattr(_airport_db, "_db", None) is not None:
        return _airport_db._db
    db: dict = {}
    try:
        rows = json.loads(AIRPORTS_FILE.read_text(encoding="utf-8"))
        for row in rows:
            icao = str(row.get("icao") or "").upper()
            if icao:
                db[icao] = row
    except Exception as e:
        logger.warning("airports.json load failed: %s", e)
    _airport_db._db = db
    return db


def _clean_callsign(raw) -> str:
    return (str(raw or "").strip().rstrip("\x00")) or ""


def fetch_live_flights(max_age: float = LIVE_CACHE_TTL) -> dict:
    """Return live aircraft states (cached). Never raises."""
    with _lock:
        if _cache["data"] is not None and time.time() - _cache["ts"] < max_age:
            return _cache["data"]

    aircraft: list[dict] = []
    if _HTTP_OK:
        try:
            resp = _requests.get(
                OPENSKY_LIVE,
                params={"lamin": -90, "lomin": -180, "lamax": 90, "lomax": 180},
                timeout=OPENSKY_TIMEOUT,
            )
            resp.raise_for_status()
            states = (resp.json() or {}).get("states") or []
            for s in states:
                try:
                    # Field layout: 0 icao24 · 1 callsign · 2 origin_country ·
                    # 3 time_position · 4 last_contact · 5 lon · 6 lat ·
                    # 7 baro_altitude · 8 on_ground · 9 velocity ·
                    # 10 true_track · 11 vertical_rate · 12 sensors · ...
                    lon = s[5]
                    lat = s[6]
                    if lon is None or lat is None:
                        continue
                    velocity = s[9]
                    if velocity is None or velocity < 50:   # skip taxis/stale
                        continue
                    icao24 = str(s[0] or "").upper()
                    aircraft.append({
                        "icao24": icao24,
                        "callsign": _clean_callsign(s[1]) or icao24,
                        "origin_country": str(s[2] or ""),
                        "lat": round(float(lat), 4),
                        "lon": round(float(lon), 4),
                        "altitude": s[7],
                        "velocity": round(float(velocity), 1),
                        "heading": s[10],
                        "vertical_rate": s[11],
                        "on_ground": bool(s[8]) if s[8] is not None else False,
                    })
                except Exception:
                    continue
        except Exception as e:
            logger.warning("OpenSky live fetch failed: %s", e)
    else:
        logger.warning("requests not installed — live flights unavailable.")

    result = {"time": int(time.time()), "aircraft": aircraft}
    with _lock:
        _cache["ts"] = time.time()
        _cache["data"] = result
    return result


def _resolve_airport(icao: str) -> dict:
    icao = (icao or "").strip().upper()
    return _airport_db().get(icao, {"icao": icao})


def fetch_aircraft_route(icao24: str) -> dict:
    """Best-effort route summary for one aircraft via the free API."""
    icao24 = (icao24 or "").strip().lower()
    if not icao24:
        return {"ok": False, "error": "missing_icao24"}

    if not _HTTP_OK:
        return {"ok": False, "error": "no_http_client"}

    now   = int(time.time())
    begin = now - ROUTE_WINDOW_DAYS * 86400
    try:
        resp = _requests.get(
            OPENSKY_AIRCRAFT,
            params={"icao24": icao24, "begin": begin, "end": now},
            timeout=OPENSKY_TIMEOUT,
        )
        resp.raise_for_status()
        flights = resp.json() or []
    except Exception as e:
        return {"ok": False, "error": str(e)}

    if not flights:
        return {"ok": False, "error": "no_flight_found"}

    latest = max(flights, key=lambda x: x.get("lastSeen") or 0)
    dep     = (latest.get("estDepartureAirport") or "").upper()
    arr     = (latest.get("estArrivalAirport") or "").upper()

    dep_rec = _resolve_airport(dep)
    arr_rec = _resolve_airport(arr)
    if dep:
        dep_rec["icao"] = dep
    if arr:
        arr_rec["icao"] = arr

    return {
        "ok": True,
        "icao24": icao24,
        "callsign": _clean_callsign(latest.get("callsign")),
        "departure": dep_rec,
        "arrival": arr_rec,
        "first_seen": latest.get("firstSeen"),
        "last_seen": latest.get("lastSeen"),
        "est_departure_time": latest.get("firstSeen"),
        "est_arrival_time":   latest.get("lastSeen"),
    }
