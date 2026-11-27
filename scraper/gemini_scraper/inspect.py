"""Classify a cookie blob without needing it to work.

A logged-out cookie jar is not a session -- Google hands anonymous visitors a
handful of tracking cookies (NID, AEC, SOCS) and no __Secure-1PSID. That is
still useful: it exercises the failure paths, and it tells you exactly which
wall you hit (anonymous, expired, consent, region, block) instead of a generic
401.
"""

from __future__ import annotations

import httpx

from .auth import CookieJar, extract_tokens
from .constants import APP_URL, USER_AGENT
from .errors import AuthError

SESSION_MARKERS = ("SID", "HSID", "SSID", "APISID", "SAPISID")
TRACKING_MARKERS = ("NID", "AEC", "SOCS", "CONSENT")

BLOCK_MARKERS = (
    "unusual traffic",
    "/sorry/",
    "Our systems have detected unusual traffic",
    "g-recaptcha",
)

SIGNIN_MARKERS = (
    "accounts.google.com/servicelogin",
    "/signin/v2/",
    'href="/signin',
    "sign in to continue",
)


def _has_signin_wall(lowered: str) -> bool:
    return any(marker in lowered for marker in SIGNIN_MARKERS)


def _cookie_shape(cookies: dict[str, str]) -> dict[str, object]:
    return {
        "total": len(cookies),
        "has_1psid": "__Secure-1PSID" in cookies,
        "has_1psidts": "__Secure-1PSIDTS" in cookies,
        "has_sapisid": any(cookies.get(name) for name in ("SAPISID", "__Secure-3PAPISID", "__Secure-1PAPISID")),
        "session_markers": sorted(k for k in cookies if k in SESSION_MARKERS),
        "tracking_markers": sorted(k for k in cookies if k in TRACKING_MARKERS),
        "other": sorted(
            k for k in cookies if k not in ("__Secure-1PSID", "__Secure-1PSIDTS") and k not in SESSION_MARKERS
        ),
    }


def classify(cookies: dict[str, str], *, status: int, final_url: str, html: str, at: str | None) -> dict[str, object]:
    lowered = html.lower() if html else ""
    has_signer = any(cookies.get(name) for name in ("SAPISID", "__Secure-3PAPISID", "__Secure-1PAPISID"))
    if at and has_signer:
        state = "usable"
        reason = "app HTML carried SNlM0e and the jar carries SAPISID; this session can generate"
    elif at:
        state = "signer-missing"
        reason = (
            "app shell loaded but there is no SAPISID cookie: every generation "
            "request is signed with SAPISIDHASH, so re-copy the full google.com jar"
        )
    elif any(marker.lower() in lowered for marker in BLOCK_MARKERS):
        state = "blocked"
        reason = "Google served an anti-bot challenge instead of the app"
    elif "consent.google.com" in final_url or "consent.google.com" in lowered:
        state = "consent"
        reason = "account is held on a consent screen; accept it once in a browser"
    elif "accounts.google.com" in final_url or _has_signin_wall(lowered):
        state = "expired" if "__Secure-1PSID" in cookies else "anonymous"
        reason = (
            "1PSID present but ignored -- stale cookie from a signed-out or "
            "different-profile session, or the session was revoked"
            if "__Secure-1PSID" in cookies
            else "no __Secure-1PSID at all: this is a logged-out jar, not a session"
        )
    elif status == 200 and "SNlM0e" not in html and "gemini" in lowered:
        state = "shell-only"
        reason = "page loaded but the app shell is gated; usually region or account eligibility"
    else:
        state = "unknown"
        reason = f"unclassified response (HTTP {status})"

    return {
        "state": state,
        "reason": reason,
        "http_status": status,
        "final_url": final_url,
        "at_token": (at[:8] + "…") if at else None,
        "html_bytes": len(html or ""),
    }


async def inspect(cookies: dict[str, str] | None, *, timeout: float = 30.0) -> dict[str, object]:
    cookies = cookies or {}
    report: dict[str, object] = {"cookies": _cookie_shape(cookies)}

    if not cookies:
        report["result"] = {
            "state": "anonymous",
            "reason": "no cookies supplied at all",
            "http_status": None,
            "final_url": None,
            "at_token": None,
            "html_bytes": 0,
        }
        return report

    try:
        jar = CookieJar(cookies)
    except AuthError as exc:
        report["result"] = {
            "state": "anonymous",
            "reason": str(exc),
            "http_status": None,
            "final_url": None,
            "at_token": None,
            "html_bytes": 0,
        }
        return report

    async with httpx.AsyncClient(
        cookies=jar.as_dict(), headers={"user-agent": USER_AGENT}, follow_redirects=True, timeout=timeout
    ) as client:
        try:
            resp = await client.get(APP_URL)
        except httpx.HTTPError as exc:
            report["result"] = {
                "state": "unreachable",
                "reason": f"network error: {exc}",
                "http_status": None,
                "final_url": None,
                "at_token": None,
                "html_bytes": 0,
            }
            return report
        at = None
        try:
            tokens = extract_tokens(resp.text)
            report["tokens"] = {
                "at": True,
                "bl": tokens.bl,
                "fsid": tokens.fsid,
                "api_key": bool(tokens.api_key),
                "host": tokens.host,
            }
            at = tokens.at
        except AuthError:
            at = None
        report["result"] = classify(
            jar.as_dict(),
            status=resp.status_code,
            final_url=str(resp.url),
            html=resp.text,
            at=at,
        )

    return report
