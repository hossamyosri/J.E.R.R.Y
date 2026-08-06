import os
import time
import secrets
import hashlib
import base64
import logging
import threading
from pathlib import Path
from http.server import HTTPServer, BaseHTTPRequestHandler
from urllib.parse import urlencode, urlparse, parse_qs

import requests

from core.log_setup import get_logger

logger = get_logger(__name__)

# ---------------------------------------------------------------------------
# Environment-variable config
# ---------------------------------------------------------------------------

def _env(key: str) -> str:
    return os.environ.get(key, "").strip()


CANVA_CLIENT_ID        = _env("CANVA_CLIENT_ID")
CANVA_CLIENT_SECRET    = _env("CANVA_CLIENT_SECRET")
META_APP_ID            = _env("META_APP_ID")
META_APP_SECRET        = _env("META_APP_SECRET")
META_PAGE_ACCESS_TOKEN = _env("META_PAGE_ACCESS_TOKEN")
LINKEDIN_CLIENT_ID     = _env("LINKEDIN_CLIENT_ID")
LINKEDIN_CLIENT_SECRET = _env("LINKEDIN_CLIENT_SECRET")

# ---------------------------------------------------------------------------
# Local presentation generator (python-pptx, no API required)
# ---------------------------------------------------------------------------

_DEFAULT_OUTPUT_DIR = Path.home() / "Downloads"


def generate_presentation(
    title: str = "Presentation",
    sections: list = None,
    output_path: str = None,
    parameters: dict = None,
    player=None,
    speak=None,
) -> str:
    """Generate a .pptx presentation locally using python-pptx.

    sections: list of dicts like [{"heading": "...", "bullets": ["...", "..."]}]
    Returns the path to the generated .pptx file.
    """
    try:
        from pptx import Presentation
        from pptx.util import Inches, Pt
    except ImportError:
        return "python-pptx is not installed. Run: pip install python-pptx"

    if parameters:
        title = parameters.get("title", title)
        sections = parameters.get("sections", sections)
        output_path = parameters.get("output_path", output_path)

    if not title or not str(title).strip():
        return "No title provided for the presentation."

    if not sections or not isinstance(sections, list) or len(sections) == 0:
        return "No sections provided. Supply at least one section with a heading and bullets."

    prs = Presentation()
    prs.slide_width = Inches(13.333)
    prs.slide_height = Inches(7.5)

    # Title slide
    slide_layout = prs.slide_layouts[0]
    slide = prs.slides.add_slide(slide_layout)
    slide.shapes.title.text = str(title).strip()
    if slide.placeholders and len(slide.placeholders) > 1:
        slide.placeholders[1].text = "Generated locally"

    # Content slides
    for sec in sections:
        if not isinstance(sec, dict):
            continue
        heading = sec.get("heading", "").strip()
        bullets = sec.get("bullets", [])
        if not heading:
            continue

        slide_layout = prs.slide_layouts[1]
        slide = prs.slides.add_slide(slide_layout)

        if slide.shapes.title:
            slide.shapes.title.text = heading

        body = None
        for shape in slide.placeholders:
            if shape.placeholder_format.idx == 1:
                body = shape
                break

        if body is None and slide.placeholders:
            body = slide.placeholders[1] if len(slide.placeholders) > 1 else None

        if body is not None and bullets:
            tf = body.text_frame
            tf.clear()
            for i, bullet in enumerate(bullets):
                if i == 0:
                    tf.text = str(bullet)
                else:
                    p = tf.add_paragraph()
                    p.text = str(bullet)
                    p.level = 0
        elif body is not None:
            body.text = ""

    # Resolve output path
    if output_path:
        out = Path(output_path)
    else:
        safe_title = "".join(c if c.isalnum() or c in " _-" else "_" for c in str(title))
        safe_title = safe_title.strip()[:60] or "presentation"
        out = _DEFAULT_OUTPUT_DIR / f"{safe_title}.pptx"

    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        prs.save(str(out))
    except Exception as e:
        msg = f"Failed to save presentation: {e}"
        logger.error(msg)
        return msg

    return f"Presentation saved: {out}"


# ---------------------------------------------------------------------------
# Canva Connect API  (OAuth 2.0 + PKCE)
# ---------------------------------------------------------------------------

CANVA_AUTH_URL = "https://www.canva.com/api/oauth/authorize"
CANVA_TOKEN_URL = "https://api.canva.com/rest/v1/oauth/token"
CANVA_API_BASE = "https://api.canva.com/rest/v1"
CANVA_REDIRECT_PORT = 18923
CANVA_REDIRECT_URI = f"http://localhost:{CANVA_REDIRECT_PORT}/callback"

_token_cache = {
    "access_token": None,
    "refresh_token": None,
    "expires_at": 0,
}
_token_lock = threading.Lock()


def _pkce_pair():
    """Generate a PKCE code_verifier and code_challenge (S256)."""
    verifier = secrets.token_urlsafe(64)[:128]
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


class _OAuthCallbackHandler(BaseHTTPRequestHandler):
    """Minimal HTTP handler to capture the OAuth callback."""

    auth_code = None
    auth_error = None

    def do_GET(self):
        parsed = urlparse(self.path)
        params = parse_qs(parsed.query)
        if "code" in params:
            _OAuthCallbackHandler.auth_code = params["code"][0]
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(b"<h2>Authorization successful. You may close this tab.</h2>")
        elif "error" in params:
            _OAuthCallbackHandler.auth_error = params.get("error_description", params["error"])[0]
            self.send_response(400)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(f"<h2>Authorization failed: {_OAuthCallbackHandler.auth_error}</h2>".encode())
        else:
            self.send_response(404)
            self.end_headers()

    def log_message(self, fmt, *args):
        pass  # silence request logs


def _get_canva_token() -> str:
    """Return a valid Canva access token, refreshing or authorising as needed."""
    with _token_lock:
        if _token_cache["access_token"] and time.time() < _token_cache["expires_at"] - 60:
            return _token_cache["access_token"]

        # Try refresh if we have a refresh token
        if _token_cache["refresh_token"]:
            new_token = _canva_refresh_token(_token_cache["refresh_token"])
            if new_token:
                return new_token

        # Fall back to full browser-based authorization
        return _canva_full_auth()


def _canva_refresh_token(refresh_token: str) -> str:
    """Attempt to refresh the Canva access token."""
    try:
        resp = requests.post(
            CANVA_TOKEN_URL,
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh_token,
                "client_id": CANVA_CLIENT_ID,
                "client_secret": CANVA_CLIENT_SECRET,
            },
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
        _update_token_cache(data)
        return _token_cache["access_token"]
    except requests.RequestException as e:
        logger.warning("Canva token refresh failed: %s", e)
        return ""


def _canva_full_auth() -> str:
    """Run the full OAuth 2.0 Authorization Code + PKCE flow via local browser."""
    if not CANVA_CLIENT_ID:
        return ""

    import webbrowser

    verifier, challenge = _pkce_pair()
    state = secrets.token_urlsafe(16)

    auth_params = urlencode({
        "response_type": "code",
        "client_id": CANVA_CLIENT_ID,
        "redirect_uri": CANVA_REDIRECT_URI,
        "scope": "design:content:write design:meta:read",
        "state": state,
        "code_challenge": challenge,
        "code_challenge_method": "S256",
    })
    auth_url = f"{CANVA_AUTH_URL}?{auth_params}"

    _OAuthCallbackHandler.auth_code = None
    _OAuthCallbackHandler.auth_error = None

    server = HTTPServer(("localhost", CANVA_REDIRECT_PORT), _OAuthCallbackHandler)
    server.timeout = 120

    try:
        webbrowser.open(auth_url)
        server.handle_request()
    finally:
        server.server_close()

    if _OAuthCallbackHandler.auth_error:
        logger.error("Canva OAuth error: %s", _OAuthCallbackHandler.auth_error)
        return ""
    if not _OAuthCallbackHandler.auth_code:
        logger.error("Canva OAuth: no authorization code received (timeout or user closed)")
        return ""

    # Exchange code for tokens
    try:
        resp = requests.post(
            CANVA_TOKEN_URL,
            data={
                "grant_type": "authorization_code",
                "client_id": CANVA_CLIENT_ID,
                "client_secret": CANVA_CLIENT_SECRET,
                "code": _OAuthCallbackHandler.auth_code,
                "redirect_uri": CANVA_REDIRECT_URI,
                "code_verifier": verifier,
            },
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
        _update_token_cache(data)
        return _token_cache["access_token"]
    except requests.RequestException as e:
        logger.error("Canva token exchange failed: %s", e)
        return ""


def _update_token_cache(data: dict):
    with _token_lock:
        _token_cache["access_token"] = data.get("access_token", "")
        _token_cache["refresh_token"] = data.get("refresh_token", _token_cache["refresh_token"])
        _token_cache["expires_at"] = time.time() + data.get("expires_in", 3600)


def create_canva_design(
    design_type: str = "presentation",
    elements: list = None,
    parameters: dict = None,
    player=None,
    speak=None,
) -> str:
    """Create a new design in Canva and return the design/edit URL."""

    if parameters:
        design_type = parameters.get("design_type", design_type)
        elements = parameters.get("elements", elements)

    if not CANVA_CLIENT_ID:
        return "Canva API not configured. Set CANVA_CLIENT_ID and CANVA_CLIENT_SECRET environment variables."

    if not CANVA_CLIENT_SECRET:
        return "Canva API not configured. Set the CANVA_CLIENT_SECRET environment variable."

    access_token = _get_canva_token()
    if not access_token:
        return "Canva authorization failed. Could not obtain access token."

    headers = {
        "Authorization": f"Bearer {access_token}",
        "Content-Type": "application/json",
    }

    body = {
        "design_type": design_type,
    }

    if elements:
        body["elements"] = elements

    try:
        resp = requests.post(
            f"{CANVA_API_BASE}/designs",
            headers=headers,
            json=body,
            timeout=30,
        )
        resp.raise_for_status()
        data = resp.json()
    except requests.RequestException as e:
        msg = f"Canva design creation failed: {e}"
        logger.error(msg)
        if hasattr(e, 'response') and e.response is not None:
            try:
                err_body = e.response.json()
                msg = f"Canva design creation failed: {err_body.get('message', e)}"
            except Exception:
                pass
        return msg

    design_id = data.get("design", {}).get("id", "")
    design_url = data.get("design", {}).get("url", "")
    edit_url = data.get("design", {}).get("edit_url", design_url)

    result_parts = ["Canva design created successfully."]
    if design_id:
        result_parts.append(f"Design ID: {design_id}")
    if edit_url:
        result_parts.append(f"Edit URL: {edit_url}")

    return "\n".join(result_parts)


# ---------------------------------------------------------------------------
# Social media placeholders  (require app review before use)
# ---------------------------------------------------------------------------

_REVIEW_MSG = (
    "This feature requires Meta/LinkedIn app review approval first. "
    "The app has not been reviewed yet, so posting is not available."
)


def post_to_facebook(parameters: dict = None, player=None, speak=None) -> str:
    """Placeholder — requires Meta app review."""
    raise NotImplementedError(_REVIEW_MSG)


def post_to_instagram(parameters: dict = None, player=None, speak=None) -> str:
    """Placeholder — requires Meta app review."""
    raise NotImplementedError(_REVIEW_MSG)


def post_to_linkedin(parameters: dict = None, player=None, speak=None) -> str:
    """Placeholder — requires LinkedIn app review."""
    raise NotImplementedError(_REVIEW_MSG)


# ---------------------------------------------------------------------------
# Unified dispatch (called from main.py _execute_tool)
# ---------------------------------------------------------------------------

def creative_tool(parameters: dict, player=None, speak=None) -> str:
    """Dispatch wrapper so main.py can call a single function."""
    action = parameters.get("action", "").lower().strip()

    if action == "generate_presentation":
        return generate_presentation(parameters=parameters, player=player, speak=speak)
    elif action == "canva_create":
        return create_canva_design(parameters=parameters, player=player, speak=speak)
    elif action == "post_facebook":
        return post_to_facebook(parameters=parameters, player=player, speak=speak)
    elif action == "post_instagram":
        return post_to_instagram(parameters=parameters, player=player, speak=speak)
    elif action == "post_linkedin":
        return post_to_linkedin(parameters=parameters, player=player, speak=speak)
    else:
        return f"Unknown creative tool action: '{action}'. Valid actions: generate_presentation, canva_create"
