"""Phase 9 tests — MED-5: dashboard assets are local-only, fail closed.

The dashboard plays host to bearer tokens; remote JavaScript or assets must
never be pulled as "fallbacks" when local integrity-pinned vendor bundles
fail (that defeats the server-side pinning contract, server.py
``_VENDOR_ASSETS`` / ``_ensure_vendor_files``).

These are static policy tests over ``dashboard/static/app.html``: they hold
without launching the app, the dashboard server, or any network client.
"""

import re
from pathlib import Path

import pytest

_FILES = (
    "https?://",        # absolute external URLs
    "unpkg",            # remote vendor host (bundles + textures)
    "cdnjs",            # remote vendor host (bundles)
    "jsdelivr",         # remote vendor host
    "cloudflare",       # remote CDN host
)
_EXTERNAL = re.compile("|".join(_FILES))

_APP_HTML = Path(__file__).resolve().parent.parent / "dashboard" / "static" / "app.html"


@pytest.fixture(scope="module")
def app_html() -> str:
    assert _APP_HTML.exists(), "app.html missing — dashboard client untestable"
    return _APP_HTML.read_text(encoding="utf-8", errors="replace")


# ── 1/3. no runtime external CDN fallback remains + normative path intact ─

def test_no_external_cdnn_references_anywhere(app_html):
    hits = _EXTERNAL.findall(app_html)
    assert not hits, f"external CDN references remain in app.html: {hits}"


def test_local_vendor_bundles_are_the_only_script_source(app_html):
    for bundle in ("/static/vendor/three.min.js",
                   "/static/vendor/globe.gl.min.js",
                   "/static/vendor/countries.geo.json"):
        assert bundle in app_html, f"local pin missing: {bundle}"
    # exactly one loadScript for each bundle path — the normal local path
    # must not have been duplicated or rewired
    assert app_html.count("loadScript('/static/vendor/three.min.js')") == 1
    assert app_html.count("loadScript('/static/vendor/globe.gl.min.js')") == 1


def test_vendor_paths_are_never_absolute_http(app_html):
    srcs = re.findall(r"loadScript\(\s*['\"]([^'\"]+)['\"]", app_html)
    resp = [l.strip() for l in app_html.splitlines() if ".globeImageUrl" in l]
    for s in srcs:
        assert s.startswith("/static/"), f"non-local script source: {s}"


# ── 2. fail closed: a missing/pinned-fail asset shows a local error state ─

def test_vendor_load_failure_fails_closed_locally(app_html):
    # The catch-path around local bundle loading must surface an error
    # message and stop (no remote retry, no silent degrade).
    fail_msgs = [
        "Globe libraries unavailable locally",
        "integrity-pinned vendor bundles failed to load",
    ]
    for m in fail_msgs:
        assert m in app_html, f"fail-closed message missing: {m}"
    assert "fall back to CDN" not in app_html


# ── 4. textures never load from a remote source ──────────────────────────

def test_textures_only_reference_local_vendor_paths(app_html):
    img_refs = re.findall(r"['\"](/static/vendor/img/[^'\"]+)['\"]", app_html)
    assert img_refs, "local-only texture wiring missing"
    for ref in img_refs:
        assert ref.startswith("/static/vendor/img/"), ref
    # remote texture loading (protocol-relative '//host/…') must be gone:
    # the only remaining '//' are JS line comments with no scheme-relative URL
    scheme_relative = re.findall(r"['\"]//[a-z0-9]", app_html)
    assert not scheme_relative, scheme_relative
