"""Scrape the Gemini web app's private web API with plain HTTP.

Public surface::

    from gemini_scraper import GeminiWebClient, ChatRef

    async with GeminiWebClient.from_config() as client:
        reply = await client.generate("hello")
        print(reply.text, reply.chat)
"""

from .errors import AuthError, GeminiError, ParseError, RateLimited, UpstreamError
from .models import Candidate, ChatRef, Reply, Tokens
from .session import GeminiWebClient

__version__ = "1.0.0"
__all__ = [
    "GeminiWebClient",
    "ChatRef",
    "Reply",
    "Candidate",
    "Tokens",
    "GeminiError",
    "AuthError",
    "UpstreamError",
    "RateLimited",
    "ParseError",
    "__version__",
]
