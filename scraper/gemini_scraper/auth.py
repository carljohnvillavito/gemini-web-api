"""Cookie handling, page-config scraping, request signing, cookie rotation."""

from __future__ import annotations

import hashlib
import json
import re
import time
from http.cookies import SimpleCookie

import httpx

from .constants import (
    API_KEY_FALLBACK,
    APP_URL,
    AUTH_COOKIES,
    COOKIE_KEYS,
    GENERATE_HOST_FALLBACK,
    ORIGIN,
    REQUIRED_COOKIE,
    ROTATE_BODY,
    ROTATE_COOKIES_URL,
    USER_AGENT,
)
from .errors import AuthError
from .models import Tokens

# The HTML carries page config as flat string properties. Values observed:
#   "SNlM0e":"AFk0..."                  legacy XHR token
#   "cfb2h":"boq_gemini-web-..._p0"     build label
#   "FdrFJe":"1910499605..."            server session id
#   "d2zJAe":"AIza..."                  ESF API key
#   "GK6dn":"https://geminiweb-pa..."   generation host
_TOKEN_PATTERNS = {
    "at": re.compile(r'"SNlM0e"\s*:\s*"([^"]+)"'),
    "bl": re.compile(r'"cfb2h"\s*:\s*"([^"]+)"'),
    "fsid": re.compile(r'"FdrFJe"\s*:\s*"([^"]+)"'),
    "api_key": re.compile(r'"d2zJAe"\s*:\s*"([^"]+)"'),
    "host": re.compile(r'"GK6dn"\s*:\s*"(https?://[^"]+)"'),
}

_COOKIE_PAIR = re.compile(r"[^=;,\s]+=[^;]*")


def parse_cookies(raw: str) -> dict[str, str]:
    """Best-effort parser for the three shapes people actually paste."""
    text = raw.strip()
    if not text:
        raise AuthError("empty cookie input")

    if text.startswith("{") or text.startswith("["):
        try:
            data = json.loads(text)
        except json.JSONDecodeError as exc:
            raise AuthError(f"cookie JSON is not valid: {exc}") from exc
        if isinstance(data, dict):
            jar = {str(k): str(v) for k, v in data.items() if v is not None}
            if jar:
                return jar
            raise AuthError("cookie JSON was an object but contained no pairs")
        if isinstance(data, list):
            # Browser-extension export: [{"name": ..., "value": ..., "domain": ...}, ...]
            jar = {}
            for entry in data:
                if not isinstance(entry, dict):
                    continue
                name = entry.get("name")
                value = entry.get("value")
                if name and value is not None:
                    jar[str(name)] = str(value)
            if jar:
                return jar
            raise AuthError("cookie JSON array contained no name/value pairs")
        raise AuthError("cookie JSON was neither an object nor an array")

    # Netscape cookies.txt: 7 tab-separated columns, name at index 5.
    if "\t" in text and any(line.count("\t") >= 6 for line in text.splitlines()):
        jar: dict[str, str] = {}
        for line in text.splitlines():
            if not line.strip() or line.startswith("#"):
                continue
            parts = line.split("\t")
            if len(parts) >= 7:
                jar[parts[5].strip()] = parts[6].strip()
        if jar:
            return jar

    # Cookie: header string.
    header = text
    for prefix in ("cookie:", "Cookie:"):
        if header.startswith(prefix):
            header = header[len(prefix):]
            break
    jar = {}
    for chunk in header.split(";"):
        chunk = chunk.strip()
        if "=" in chunk:
            name, _, value = chunk.partition("=")
            jar[name.strip()] = value.strip()
    if not jar:
        raise AuthError("could not parse cookies: expected 'name=value; name=value'")
    return jar


def extract_tokens(html: str) -> Tokens:
    found = {
        key: (pattern.search(html) or [None, None])[1]
        for key, pattern in _TOKEN_PATTERNS.items()
    }
    at, bl = found["at"], found["bl"]
    if not at:
        if "accounts.google.com/ServiceLogin" in html or "/signin" in html:
            raise AuthError(
                "Google redirected to the sign-in page: the __Secure-1PSID cookie "
                "is expired. Re-copy cookies from a logged-in browser."
            )
        if "consent.google.com" in html:
            raise AuthError(
                "account is stuck on a consent screen; open gemini.google.com in a "
                "browser, accept it once, then re-copy cookies."
            )
        raise AuthError(
            "no SNlM0e token in the app HTML -- cookies lack access or the page "
            "shell changed. Run `doctor` for the raw status."
        )
    if not bl:
        raise AuthError("no cfb2h build label in the app HTML; page shell changed")
    return Tokens(
        at=at,
        bl=bl,
        fsid=found["fsid"],
        api_key=found["api_key"] or API_KEY_FALLBACK,
        host=(found["host"] or GENERATE_HOST_FALLBACK).rstrip("/"),
    )


def sapisid_hash(jar: "CookieJar", origin: str = ORIGIN) -> str:
    """Authorization header value the ESF host expects.

    ``SAPISIDHASH <unix_seconds>_<sha1("<seconds> <SAPISID> <origin>")>``
    """
    value = None
    for name in AUTH_COOKIES:
        candidate = jar.get(name)
        if candidate:
            value = candidate
            break
    if not value:
        raise AuthError(
            "no SAPISID cookie: the generation endpoint signs every request with "
            "SAPISIDHASH. Copy the full google.com cookie set from a logged-in "
            "browser, including SAPISID (and __Secure-3PAPISID)."
        )
    seconds = int(time.time())
    digest = hashlib.sha1(f"{seconds} {value} {origin}".encode()).hexdigest()
    return f"SAPISIDHASH {seconds}_{digest}"


class CookieJar:
    """Mutable cookie map with a canonical header form."""

    def __init__(self, cookies: dict[str, str]):
        self._data = {str(k): str(v) for k, v in cookies.items()}
        missing = REQUIRED_COOKIE not in self._data
        self.changed = False
        if missing:
            raise AuthError(
                f"{REQUIRED_COOKIE} is missing. That cookie is the whole session; "
                "copy it from gemini.google.com devtools -> Application -> Cookies."
            )

    def __contains__(self, name: str) -> bool:
        return name in self._data

    def get(self, name: str, default: str | None = None) -> str | None:
        return self._data.get(name, default)

    def items(self):
        return self._data.items()

    def as_dict(self) -> dict[str, str]:
        return dict(self._data)

    def header(self) -> str:
        return "; ".join(f"{k}={v}" for k, v in self._data.items())

    def has_auth_cookie(self) -> bool:
        return any(self._data.get(name) for name in AUTH_COOKIES)

    def update(self, other: dict[str, str]) -> bool:
        dirty = False
        for key, value in other.items():
            if value and self._data.get(key) != value:
                self._data[key] = value
                dirty = True
        self.changed = self.changed or dirty
        return dirty

    def absorb_set_cookie(self, headers: list[str]) -> bool:
        """Merge Set-Cookie headers, ignoring attributes and expiry bookkeeping."""
        incoming: dict[str, str] = {}
        for raw in headers or []:
            jar = SimpleCookie()
            try:
                jar.load(raw)
            except Exception:  # SimpleCookie is picky about modern cookie attrs
                pair = raw.split(";", 1)[0]
                if "=" in pair:
                    name, _, value = pair.partition("=")
                    incoming[name.strip()] = value.strip()
                continue
            for name, morsel in jar.items():
                if morsel.value:
                    incoming[name] = morsel.value
        return self.update(incoming)


async def fetch_page_tokens(client: httpx.AsyncClient, jar: CookieJar) -> Tokens:
    """Load /app and scrape the page config: build label, API key, host."""
    try:
        resp = await client.get(
            APP_URL,
            headers={
                "accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "accept-language": "en-US,en;q=0.9",
                "user-agent": USER_AGENT,
                "cookie": jar.header(),
            },
            follow_redirects=True,
        )
    except httpx.HTTPError as exc:
        raise AuthError(f"could not reach gemini.google.com: {exc}") from exc

    jar.absorb_set_cookie(resp.headers.get_list("set-cookie"))
    if resp.status_code != 200:
        raise AuthError(
            f"app page returned HTTP {resp.status_code} (expected 200); "
            "usually an expired cookie or a region block"
        )
    return extract_tokens(resp.text)


async def rotate_1psidts(client: httpx.AsyncClient, jar: CookieJar) -> str | None:
    """Ask Google for a fresh __Secure-1PSIDTS. Returns the new value or None."""
    try:
        resp = await client.post(
            ROTATE_COOKIES_URL,
            headers={
                "content-type": "application/json",
                "user-agent": USER_AGENT,
                "origin": "https://accounts.google.com",
                "referer": "https://accounts.google.com/",
                "cookie": jar.header(),
            },
            content=ROTATE_BODY.encode(),
        )
    except httpx.HTTPError:
        return None

    jar.absorb_set_cookie(resp.headers.get_list("set-cookie"))
    return jar.get("__Secure-1PSIDTS")


def summary(jar: CookieJar) -> dict[str, object]:
    return {
        "cookies_present": sorted(jar.as_dict().keys()),
        "has_1psid": "__Secure-1PSID" in jar,
        "has_1psidts": "__Secure-1PSIDTS" in jar,
        "has_auth_cookie": jar.has_auth_cookie(),
        "expected_keys": list(COOKIE_KEYS),
    }
