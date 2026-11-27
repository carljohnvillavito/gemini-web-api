"""Per-key usage counters for the dashboard.

Honest scope, stated once: this is **process memory**, not a database. A warm
serverless instance accumulates a key's counters; a cold start begins again at
zero. The alternative -- a key store -- is exactly the thing this deployment
does not have, so the counters live beside the process that serves the request.

The dashboard merges these instance numbers with a browser-side ledger kept in
``localStorage``, which is what makes the history survive a cold start: the
device remembers, the server only reports what it saw.

Memory is bounded on both axes: at most :data:`MAX_KIDS` keys, at most
:data:`MAX_EVENTS` recent events per key, oldest evicted first.
"""

from __future__ import annotations

import secrets
import time
from collections import Counter, deque
from dataclasses import dataclass, field

# Each process is its own bucket. Serverless runs many of them, and the
# dashboard cannot tell them apart from the numbers alone, so the id travels
# with every snapshot and the browser sums distinct instances.
INSTANCE = secrets.token_hex(6)
BOOT = time.time()

MAX_KIDS = 2048
MAX_EVENTS = 20
PENDING_TTL = 15.0  # seconds between the handler tagging and the middleware recording


@dataclass
class _Stats:
    requests: int = 0
    tokens: int = 0
    errors: int = 0
    total_ms: float = 0.0
    first_seen: float = 0.0
    last_seen: float = 0.0
    tools: Counter = field(default_factory=Counter)
    recent: deque = field(default_factory=lambda: deque(maxlen=MAX_EVENTS))


_stats: dict[str, _Stats] = {}
_pending: dict[str, dict] = {}


def _stats_for(kid: str) -> _Stats:
    stats = _stats.get(kid)
    if stats is None:
        if len(_stats) >= MAX_KIDS:
            # Drop the least recently used fifth rather than grow without bound.
            for stale in sorted(_stats, key=lambda k: _stats[k].last_seen)[: MAX_KIDS // 5]:
                _stats.pop(stale, None)
        stats = _stats[kid] = _Stats(first_seen=time.time())
    return stats


def tag(kid: str | None, *, tokens: int = 0, tools: str = "", cid: str = "") -> None:
    """Attach handler-side facts to the request the middleware is about to close."""
    if not kid:
        return
    pending = _pending.get(kid)
    now = time.time()
    if pending is None or now - pending["ts"] > PENDING_TTL:
        pending = _pending[kid] = {"ts": now, "tokens": 0, "tools": "", "cid": ""}
    pending["tokens"] = max(0, int(tokens))
    pending["tools"] = tools or ""
    pending["cid"] = cid or ""
    pending["ts"] = now


def record(kid: str | None, *, path: str, status: int, ms: float) -> None:
    """Close one request. Called by the middleware after the response is sent."""
    if not kid:
        return
    stats = _stats_for(kid)
    now = time.time()
    pending = _pending.pop(kid, None)
    if pending and now - pending["ts"] <= PENDING_TTL:
        tokens, tools, cid = pending["tokens"], pending["tools"], pending["cid"]
    else:
        tokens, tools, cid = 0, "", ""
    stats.requests += 1
    stats.tokens += tokens
    stats.total_ms += max(0.0, ms)
    stats.last_seen = now
    if status >= 400:
        stats.errors += 1
    if tools:
        for tool in tools.split(","):
            tool = tool.strip()
            if tool:
                stats.tools[tool] += 1
    stats.recent.appendleft(
        {
            "ts": round(now, 3),
            "path": path,
            "status": status,
            "ms": round(max(0.0, ms), 1),
            "tokens": tokens,
            "tools": tools,
            "cid": cid,
        }
    )


def snapshot(kid: str | None) -> dict:
    """Usage for one key, shaped for the dashboard. Never exposes other keys."""
    if not kid or kid not in _stats:
        return {
            "requests": 0,
            "tokens": 0,
            "errors": 0,
            "avg_ms": 0,
            "tools": {},
            "first_seen": None,
            "last_seen": None,
            "recent": [],
            "scope": "instance",
            "instance": INSTANCE,
        }
    stats = _stats[kid]
    count = stats.requests or 0
    return {
        "requests": stats.requests,
        "tokens": stats.tokens,
        "errors": stats.errors,
        "avg_ms": round(stats.total_ms / count, 1) if count else 0,
        "tools": dict(stats.tools),
        "first_seen": round(stats.first_seen, 3) if stats.first_seen else None,
        "last_seen": round(stats.last_seen, 3) if stats.last_seen else None,
        "recent": list(stats.recent),
        "scope": "instance",
        "instance": INSTANCE,
    }
