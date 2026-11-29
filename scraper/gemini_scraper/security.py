"""Deployment security: secret handling, the bearer gate, limits, headers.

Everything here is driven by environment variables so the same code runs on a
laptop and on a serverless host without a config file:

===========================  ============================================
``GEMINI_API_KEY``           shared secret required on every ``/v1`` route
``GEMINI_REQUIRE_KEY``       force the gate on/off (default: on when hosted)
``GEMINI_ALLOWED_ORIGINS``   comma-separated CORS allowlist (default: none)
``GEMINI_RATE_LIMIT``        generation requests per minute per client
``GEMINI_MAX_BODY``          request body ceiling in bytes
``GEMINI_ENABLE_RAW``        expose ``/v1/raw`` (default: off when hosted)
===========================  ============================================

The failure mode is deliberate: on a hosted runtime (Vercel sets ``VERCEL``)
the gate is *on* and, with no key configured, every generation route answers
503 rather than serving an unauthenticated proxy to someone's Google account.
Local development keeps the old open behaviour unless a key is set.
"""

from __future__ import annotations

import asyncio
import hmac
import os
import time
from collections import deque

TRUTHY = {"1", "true", "yes", "on", "enabled"}
FALSY = {"0", "false", "no", "off", "disabled"}

CSP = (
    "default-src 'none'; "
    "script-src 'self'; "
    "style-src 'self'; "
    "img-src 'self' data: https://*.googleusercontent.com https://lh3.googleusercontent.com; "
    "font-src 'self'; "
    "connect-src 'self'; "
    "manifest-src 'self'; "
    "base-uri 'none'; "
    "form-action 'none'; "
    "frame-ancestors 'none'"
)

BASE_HEADERS = {
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "no-referrer",
    "permissions-policy": "geolocation=(), microphone=(), camera=(), payment=(), usb=()",
    "cross-origin-opener-policy": "same-origin",
    "cross-origin-resource-policy": "same-origin",
}


def env_flag(name: str, default: bool = False) -> bool:
    raw = os.environ.get(name)
    if raw is None:
        return default
    value = raw.strip().lower()
    if value in TRUTHY:
        return True
    if value in FALSY:
        return False
    return default


def is_hosted() -> bool:
    """True on a serverless/edge runtime or when explicitly marked hosted."""
    if os.environ.get("VERCEL") or os.environ.get("AWS_LAMBDA_FUNCTION_NAME"):
        return True
    return env_flag("GEMINI_HOSTED", False)


def api_key() -> str:
    return os.environ.get("GEMINI_API_KEY", "").strip()


def require_key() -> bool:
    return env_flag("GEMINI_REQUIRE_KEY", is_hosted() or bool(api_key()))


def gate_state() -> tuple[bool, str | None]:
    """Return ``(ready, reason)`` for the bearer gate.

    ``ready=False`` means the deployment is misconfigured: the gate is on but no
    key exists, so generation routes must refuse instead of serving openly.
    """
    if not require_key():
        return True, None
    if not api_key():
        return False, (
            "server is in keyed mode but GEMINI_API_KEY is unset; "
            "set a secret before serving generation routes"
        )
    return True, None


def key_matches(supplied: str) -> bool:
    expected = api_key()
    if not expected:
        return False
    return hmac.compare_digest(supplied.encode(), expected.encode())


def key_secret() -> str:
    """Signing secret for stateless device keys.

    Empty means "derive from the master key" (see :mod:`keys`). Kept separate so
    rotating device keys does not have to rotate the master key as well.
    """
    return os.environ.get("GEMINI_KEY_SECRET", "").strip()


def claim_code() -> str:
    """One-time code a browser exchanges for its own device key."""
    return os.environ.get("GEMINI_CLAIM_CODE", "").strip()


def revoked_kids() -> frozenset[str]:
    raw = os.environ.get("GEMINI_REVOKED_KIDS", "").strip()
    if not raw:
        return frozenset()
    return frozenset(part.strip() for part in raw.split(",") if part.strip())


def allowed_origins() -> list[str]:
    raw = os.environ.get("GEMINI_ALLOWED_ORIGINS", "").strip()
    if raw:
        return [origin.strip() for origin in raw.split(",") if origin.strip()]
    # Local, keyless development keeps the historical permissive CORS.
    return [] if require_key() else ["*"]


def rate_limit_per_minute() -> int:
    raw = os.environ.get("GEMINI_RATE_LIMIT", "").strip()
    if raw:
        try:
            return max(0, int(raw))
        except ValueError:
            return 30 if is_hosted() else 0
    return 30 if is_hosted() else 0


def max_body_bytes() -> int:
    raw = os.environ.get("GEMINI_MAX_BODY", "").strip()
    if raw:
        try:
            return max(1024, int(raw))
        except ValueError:
            pass
    # A coding agent sends its whole system prompt, every tool schema and the
    # transcript on each turn; 64 KiB rejects the first real request. 1 MiB
    # matches the Node gateway and still bounds the function's memory.
    return 1024 * 1024


def raw_enabled() -> bool:
    return env_flag("GEMINI_ENABLE_RAW", not is_hosted())


def client_id(scope) -> str:
    """Best-effort client identity for rate limiting.

    Behind a proxy the peer address is the proxy, so the forwarded chain's first
    hop is used. Values are attacker-controlled, which is fine for bucketing as
    long as the bucket table is bounded (it is).
    """
    headers = {k.lower(): v for k, v in scope.get("headers") or []}
    if is_hosted():
        forwarded = headers.get(b"x-forwarded-for", b"").decode("latin-1")
        first = forwarded.split(",")[0].strip()
        if first:
            return first[:64]
        real = headers.get(b"x-real-ip", b"").decode("latin-1").strip()
        if real:
            return real[:64]
    client = scope.get("client")
    if client:
        return str(client[0])[:64]
    return "unknown"


class RateLimiter:
    """Sliding-window limiter, one window per client.

    Memory is bounded: the bucket table is pruned past ``MAX_KEYS``. On a
    serverless host each warm instance keeps its own table, so the effective
    ceiling scales with instance count -- documented, not pretended otherwise.
    """

    MAX_KEYS = 4096

    def __init__(self, limit_per_minute: int):
        self.limit = limit_per_minute
        self._hits: dict[str, deque[float]] = {}
        self._lock = asyncio.Lock()

    async def check(self, key: str) -> tuple[bool, int, int]:
        """Return ``(allowed, remaining, retry_after_seconds)``."""
        if self.limit <= 0:
            return True, self.limit, 0
        now = time.monotonic()
        window = 60.0
        async with self._lock:
            hits = self._hits.get(key)
            if hits is None:
                if len(self._hits) >= self.MAX_KEYS:
                    self._prune(now, window)
                hits = self._hits[key] = deque()
            while hits and now - hits[0] > window:
                hits.popleft()
            if len(hits) >= self.limit:
                retry = int(window - (now - hits[0])) + 1
                return False, 0, max(1, retry)
            hits.append(now)
            return True, max(0, self.limit - len(hits)), 0

    def _prune(self, now: float, window: float) -> None:
        for key in list(self._hits):
            hits = self._hits[key]
            while hits and now - hits[0] > window:
                hits.popleft()
            if not hits:
                del self._hits[key]
        # Still full: drop the oldest third rather than grow without bound.
        if len(self._hits) >= self.MAX_KEYS:
            for key in list(self._hits)[: self.MAX_KEYS // 3]:
                del self._hits[key]


def health_public_state() -> dict:
    """Non-secret diagnostics that are safe to expose on a public deployment."""
    return {
        "hosted": is_hosted(),
        "key_required": require_key(),
        "rate_limit_per_minute": rate_limit_per_minute(),
        "raw_enabled": raw_enabled(),
        "device_keys": bool(key_secret() or api_key()),
        "claim_enabled": bool(claim_code()),
    }
