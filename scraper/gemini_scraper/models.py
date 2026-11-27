"""Plain data carried between the scraper stages."""

from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(slots=True)
class Tokens:
    """Per-page-load values scraped out of the app HTML."""

    at: str  # SNlM0e -- legacy XHR token, still scraped for diagnostics
    bl: str  # cfb2h -- build label
    fsid: str | None = None  # FdrFJe -- server session id
    api_key: str | None = None  # d2zJAe -- ESF API key
    host: str | None = None  # GK6dn -- generation host


@dataclass(slots=True)
class ChatRef:
    """Pointer into a server-side conversation, required to continue one.

    ``cid`` is the ``c_...`` conversation id and ``rid`` is the ``r_...``
    request id of the turn being answered. Both come back in every SSE event's
    ``identifiers`` object.
    """

    cid: str
    rid: str
    rcid: str | None = None  # response id, rc_... (informational)

    def as_list(self) -> list:
        return [self.cid, self.rid]


@dataclass(slots=True)
class Candidate:
    """One model response inside the stream."""

    rcid: str
    text: str
    index: int = 0
    thought: bool = False


@dataclass(slots=True)
class Reply:
    text: str
    candidates: list[Candidate] = field(default_factory=list)
    chat: ChatRef | None = None
    chunks: int = 0
    status: int = 200
    title: str | None = None
    is_final: bool = False
    images: list[str] = field(default_factory=list)
    thoughts: str = ""  # upstream ``thoughts`` text, when the build returns any
