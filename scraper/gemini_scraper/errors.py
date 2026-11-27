"""Exception types. Every failure mode the caller can act on has its own class."""

from __future__ import annotations


class GeminiError(Exception):
    """Base class for every scraper failure."""


class AuthError(GeminiError):
    """Cookies are missing, expired, or the account cannot use the web chat."""


class UpstreamError(GeminiError):
    """Google answered, but not with something usable."""

    def __init__(self, message: str, *, status: int | None = None, body: str | None = None):
        super().__init__(message)
        self.status = status
        self.body = body or ""

    def snippet(self, limit: int = 600) -> str:
        return self.body[:limit]


class RateLimited(UpstreamError):
    """HTTP 429 or an equivalent quota signal."""

    def __init__(self, message: str, *, retry_after: float | None = None, **kw):
        super().__init__(message, **kw)
        self.retry_after = retry_after


class ParseError(GeminiError):
    """The response arrived but no candidate text could be recovered."""
