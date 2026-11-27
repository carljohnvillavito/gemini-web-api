"""Where the session cookies come from, and where they may be written.

Resolution order for cookies, first hit wins:

1. ``GEMINI_COOKIES_B64`` -- base64 of any accepted cookie payload. This is the
   shape used on hosted deployments: the whole jar lives in one encrypted-at-rest
   environment variable and never touches disk.
2. ``GEMINI_COOKIES`` -- raw cookie header, JSON object/array, Netscape
   ``cookies.txt`` blob, or a path to any of those files.
3. ``GEMINI_COOKIE_FILE`` pointing at a JSON/Netscape file.
4. ``$XDG_CONFIG_HOME/gemini-web-api/cookies.json`` (default
   ``~/.config/gemini-web-api/cookies.json``).

Persistence is best-effort and never fatal: a read-only filesystem (Vercel) or
an env-sourced jar must not break a request. Rotation still happens in memory;
it is simply not written back when the source is the environment.
"""

from __future__ import annotations

import base64
import binascii
import json
import os
from pathlib import Path

from .errors import AuthError
from .security import env_flag, is_hosted


def _config_dir() -> Path:
    return Path(
        os.environ.get("GEMINI_CONFIG_DIR")
        or Path(os.environ.get("XDG_CONFIG_HOME", Path.home() / ".config")) / "gemini-web-api"
    )


CONFIG_DIR = _config_dir()
COOKIE_FILE = CONFIG_DIR / "cookies.json"


def _read_if_file(value: str) -> str:
    path = Path(value)
    try:
        if path.is_file():
            return path.read_text(encoding="utf-8")
    except OSError:
        pass
    return value


def _decode_b64(raw: str) -> str:
    compact = "".join(raw.split())
    try:
        return base64.b64decode(compact, validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError, ValueError) as exc:
        raise AuthError("GEMINI_COOKIES_B64 is not valid base64-encoded UTF-8") from exc


def cookie_source() -> str | None:
    """Return ``"env"``, ``"file"`` or ``None`` without decoding the jar."""
    if os.environ.get("GEMINI_COOKIES_B64", "").strip():
        return "env"
    if os.environ.get("GEMINI_COOKIES", "").strip():
        return "env"
    explicit = os.environ.get("GEMINI_COOKIE_FILE", "").strip()
    if explicit and Path(explicit).is_file():
        return "file"
    if COOKIE_FILE.is_file():
        return "file"
    return None


def load_cookies() -> dict[str, str] | None:
    """Return the cookie map, or None when nothing is configured."""
    b64 = os.environ.get("GEMINI_COOKIES_B64", "").strip()
    if b64:
        return parse_cookie_input(_decode_b64(b64))

    raw = os.environ.get("GEMINI_COOKIES", "").strip()
    if raw:
        return parse_cookie_input(_read_if_file(raw))

    explicit = os.environ.get("GEMINI_COOKIE_FILE", "").strip()
    if explicit:
        try:
            if Path(explicit).is_file():
                return parse_cookie_input(Path(explicit).read_text(encoding="utf-8"))
        except OSError as exc:
            raise AuthError(f"cannot read GEMINI_COOKIE_FILE: {exc}") from exc

    if COOKIE_FILE.is_file():
        return parse_cookie_input(COOKIE_FILE.read_text(encoding="utf-8"))
    return None


def persistence_allowed() -> bool:
    """Disk writes are opt-out on hosted runs and always off for env jars."""
    if cookie_source() == "env":
        return False
    return env_flag("GEMINI_COOKIE_PERSIST", not is_hosted())


def save_cookies(cookies: dict[str, str]) -> Path | None:
    """Persist the rotated jar when the runtime allows it.

    Never raises: rotation is opportunistic, and a serverless filesystem is
    read-only. The in-memory jar stays authoritative for the process.
    """
    if not persistence_allowed():
        return None
    try:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        COOKIE_FILE.write_text(json.dumps(cookies, indent=2) + "\n", encoding="utf-8")
        try:
            COOKIE_FILE.chmod(0o600)
        except OSError:
            pass
        return COOKIE_FILE
    except OSError:
        return None


def parse_cookie_input(raw: str) -> dict[str, str]:
    """Accept a Cookie: header, a JSON map, or a Netscape cookies.txt dump."""
    from .auth import parse_cookies

    return parse_cookies(raw)
