"""Endpoints, headers and tuning knobs for the Gemini web app.

The web client moved generation off ``/_/BardChatUi/.../StreamGenerate`` and
onto the ESF host that serves the "boq" UI::

    POST https://geminiweb-pa.clients6.google.com/v1/conversations:streamGenerate?alt=sse

That endpoint authenticates with a ``SAPISIDHASH`` Authorization header (built
from the ``SAPISID`` cookie) plus the API key the page config ships as
``d2zJAe``. Both the host and the key are scraped from the app HTML at runtime;
the fallbacks below only cover a page shell that failed to expose them.
"""

from __future__ import annotations

import json
import os

ORIGIN = "https://gemini.google.com"
APP_URL = f"{ORIGIN}/app"

# Fallbacks, used only when the page config omits the value. The page is the
# source of truth: Google rotates both the host and the key with builds.
GENERATE_HOST_FALLBACK = "https://geminiweb-pa.clients6.google.com"
GENERATE_PATH = "/v1/conversations:streamGenerate"
GENERATE_QUERY = {"alt": "sse"}
API_KEY_FALLBACK = "AIzaSyAPW83vB9zFQqfpMup_cMJdELqDQkWvTho"

ROTATE_COOKIES_URL = "https://accounts.google.com/RotateCookies"

DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

# __Secure-1PSID gates the app shell (page config); SAPISID signs the request.
COOKIE_KEYS: tuple[str, ...] = ("__Secure-1PSID", "SAPISID", "__Secure-1PSIDTS")
REQUIRED_COOKIE = "__Secure-1PSID"
AUTH_COOKIES: tuple[str, ...] = ("SAPISID", "__Secure-3PAPISID", "__Secure-1PAPISID")

# Body for the cookie-rotation endpoint. It accepts an opaque literal; the
# values carry no session data, they only select the rotate flow.
ROTATE_BODY = '[000,"-0000000000000000000","-0000000000000000000",null,null,null,null,null,null,null]'

# Extra headers are version-bound in the web client (x-goog-ext-*). They change
# with builds, so they are injected from the environment rather than guessed.
_EXTRA_RAW = os.environ.get("GEMINI_EXTRA_HEADERS", "").strip()


def _load_extra_headers() -> dict[str, str]:
    if not _EXTRA_RAW:
        return {}
    try:
        data = json.loads(_EXTRA_RAW)
    except json.JSONDecodeError:
        return {}
    if not isinstance(data, dict):
        return {}
    return {str(k): str(v) for k, v in data.items()}


EXTRA_HEADERS: dict[str, str] = _load_extra_headers()

USER_AGENT = os.environ.get("GEMINI_USER_AGENT", DEFAULT_USER_AGENT)

# Body layout. "default" sends the interface locale; "minimal" omits it. Kept
# as a knob because the parser on Google's side occasionally rejects the
# locale message on accounts with an unset interface language.
PAYLOAD_SHAPES: tuple[str, ...] = ("default", "minimal")
PAYLOAD_SHAPE = os.environ.get("GEMINI_PAYLOAD_SHAPE", "default").strip().lower()

# Interface locale sent in the request body (field 2, Locale.language_code).
LOCALE = os.environ.get("GEMINI_LOCALE", "en").strip() or "en"

# Google account index for multi-profile browsers (X-Goog-AuthUser).
AUTHUSER = os.environ.get("GEMINI_AUTHUSER", "0").strip() or "0"

HTTP2 = os.environ.get("GEMINI_HTTP2", "").strip() in {"1", "true", "yes"}

CONNECT_TIMEOUT = float(os.environ.get("GEMINI_CONNECT_TIMEOUT", "15"))
READ_TIMEOUT = float(os.environ.get("GEMINI_READ_TIMEOUT", "180"))

MAX_RETRIES = int(os.environ.get("GEMINI_MAX_RETRIES", "2"))
