"""Decode the SSE stream returned by ``conversations:streamGenerate``.

The wire format is server-sent events carrying JSON documents::

    data: {"identifiers":{"conversationId":"c_...","requestId":"r_..."},
           "modelResponses":[{"responseId":"rc_...",
                              "textResponse":{"text":"..."},
                              "completeness":{"state":"STATE_PARTIAL"}}],
           "isFinalResponse":false}

Later events carry ``titleResponse.title`` and a final ``isFinalResponse:true``
with ``completeness.state == "STATE_COMPLETE"``. Text arrives as a full snapshot
per event, not a delta, so the parser keeps the longest snapshot per response
id and the stream layer diffs snapshots into deltas.

Request-level failures come back as a bare JSON object
(``{"error":{"code":400,"message":"..."}}``) or, from the older surface, as a
short array (``[13,"Internal error encountered."]``). Both are normalised into
``{"error": {...}}`` here so callers only handle one shape.
"""

from __future__ import annotations

import json
import re
from typing import Any, Iterator

from .errors import ParseError, UpstreamError
from .models import Candidate, ChatRef, Reply

_CONVERSATION_ID = re.compile(r"^c_[A-Za-z0-9_\-]{4,}$")
_REQUEST_ID = re.compile(r"^r_[A-Za-z0-9_\-]{4,}$")
_SCAN_LIMIT = 20_000


def _normalise(obj: Any) -> Iterator[dict]:
    if isinstance(obj, dict):
        yield obj
    elif isinstance(obj, list) and len(obj) >= 2 and isinstance(obj[0], int) and isinstance(obj[1], str):
        yield {"error": {"code": obj[0], "message": obj[1]}}


def _flush(lines: list[str]) -> Iterator[dict]:
    if not lines:
        return
    raw = "\n".join(lines).strip()
    if not raw or raw == "[DONE]":
        return
    try:
        obj = json.loads(raw)
    except json.JSONDecodeError:
        # Some builds emit one document per data line without blank separators.
        for line in lines:
            line = line.strip()
            if not line or line == "[DONE]":
                continue
            try:
                yield from _normalise(json.loads(line))
            except json.JSONDecodeError:
                continue
        return
    yield from _normalise(obj)


def iter_events(body: str) -> Iterator[dict]:
    """Yield every JSON event in an SSE body, in arrival order."""
    text = body.strip()
    if not text:
        return

    # A bare JSON object is how the ESF surface reports request-level failures.
    if text.startswith("{"):
        try:
            obj = json.loads(text)
        except json.JSONDecodeError:
            obj = None
        if isinstance(obj, dict):
            yield obj
            return

    buffer: list[str] = []
    for line in body.splitlines():
        if line.startswith("data:"):
            buffer.append(line[5:].lstrip())
            continue
        if not line.strip():
            yield from _flush(buffer)
            buffer = []
    yield from _flush(buffer)


def _text_of(model_response: dict) -> str:
    text_response = model_response.get("textResponse")
    if isinstance(text_response, dict):
        text = text_response.get("text")
        if isinstance(text, str):
            return text
    return ""


def _complete_of(model_response: dict) -> bool:
    completeness = model_response.get("completeness")
    if isinstance(completeness, dict):
        return completeness.get("state") == "STATE_COMPLETE"
    return False


def _urls(node: Any, depth: int = 0) -> list[str]:
    if depth > 6:
        return []
    found: list[str] = []
    if isinstance(node, dict):
        for value in node.values():
            found.extend(_urls(value, depth + 1))
    elif isinstance(node, list):
        for value in node:
            found.extend(_urls(value, depth + 1))
    elif isinstance(node, str) and node.startswith("https://") and len(node) < 2048:
        found.append(node)
    return found


def _images(event: dict) -> list[str]:
    urls: list[str] = []
    for model_response in event.get("modelResponses") or []:
        if not isinstance(model_response, dict):
            continue
        attachments = model_response.get("attachments")
        if isinstance(attachments, dict):
            for value in _urls(attachments):
                if value not in urls:
                    urls.append(value)
    return urls


def _chat_of(event: dict) -> ChatRef | None:
    identifiers = event.get("identifiers")
    if not isinstance(identifiers, dict):
        return None
    cid = identifiers.get("conversationId")
    rid = identifiers.get("requestId")
    if isinstance(cid, str) and isinstance(rid, str) and _CONVERSATION_ID.match(cid) and _REQUEST_ID.match(rid):
        return ChatRef(cid=cid, rid=rid)
    return None


def _error_of(event: dict) -> str | None:
    error = event.get("error")
    if isinstance(error, dict):
        message = error.get("message") or error.get("status") or "unknown error"
        code = error.get("code")
        return f"upstream error {code}: {message}" if code is not None else str(message)
    if isinstance(error, str) and error:
        return error
    return None


def parse_event(event: dict) -> dict:
    """Reduce one raw event to the values the transport layer needs."""
    text = ""
    thoughts = ""
    final = event.get("isFinalResponse") is True
    for model_response in event.get("modelResponses") or []:
        if not isinstance(model_response, dict):
            continue
        candidate_text = _text_of(model_response)
        if len(candidate_text) > len(text):
            text = candidate_text
        candidate_thoughts = _thoughts_of(model_response)
        if len(candidate_thoughts) > len(thoughts):
            thoughts = candidate_thoughts
        if _complete_of(model_response):
            final = True

    title = None
    title_response = event.get("titleResponse")
    if isinstance(title_response, dict):
        candidate_title = title_response.get("title")
        if isinstance(candidate_title, str) and candidate_title.strip():
            title = candidate_title.strip()

    return {
        "text": text,
        "chat": _chat_of(event),
        "title": title,
        "is_final": final,
        "error": _error_of(event),
        "images": _images(event),
        "thoughts": thoughts,
    }


def parse_reply(body: str, prev_text: str = "") -> Reply:
    events = 0
    chunks = 0
    order: list[str] = []
    candidates: dict[str, Candidate] = {}
    chat: ChatRef | None = None
    title: str | None = None
    is_final = False
    images: list[str] = []
    thoughts = ""
    error: str | None = None

    for event in iter_events(body):
        events += 1
        digest = parse_event(event)

        if digest["error"]:
            error = digest["error"]
        if digest["chat"] is not None:
            chat = digest["chat"]
        if digest["title"]:
            title = digest["title"]
        if digest["is_final"]:
            is_final = True
        if len(digest["thoughts"]) > len(thoughts):
            thoughts = digest["thoughts"]
        for url in digest["images"]:
            if url not in images:
                images.append(url)

        for model_response in event.get("modelResponses") or []:
            if not isinstance(model_response, dict):
                continue
            rcid = model_response.get("responseId")
            if not isinstance(rcid, str) or not rcid:
                rcid = f"rc_{len(order)}"
            text = _text_of(model_response)
            chunks += 1
            if rcid in candidates:
                if text:
                    candidates[rcid].text = text
            else:
                candidates[rcid] = Candidate(rcid=rcid, text=text, index=len(order))
                order.append(rcid)
            if _complete_of(model_response):
                is_final = True

    if not events:
        raise UpstreamError(
            "no SSE events in the response -- the endpoint answered with an "
            "unrecognised body. Re-run `doctor --raw` to inspect it.",
            body=body,
        )

    if error and not candidates:
        raise UpstreamError(error, body=body)

    pool = [candidates[key] for key in order if candidates[key].text.strip()]
    if not pool:
        raise ParseError(
            "stream decoded but contained no response text"
            + (f" ({error})" if error else "")
            + "; the event layout may have changed"
        )

    chosen = max(pool, key=lambda candidate: len(candidate.text))
    if chat is not None:
        chat.rcid = chosen.rcid

    return Reply(
        text=chosen.text or prev_text,
        candidates=pool,
        chat=chat,
        chunks=chunks,
        title=title,
        is_final=is_final,
        images=images,
        thoughts=thoughts,
    )


def probe(body: str) -> dict[str, object]:
    """Structural digest of a body, used by `doctor --raw`."""
    try:
        reply = parse_reply(body)
    except (ParseError, UpstreamError) as exc:
        return {"ok": False, "error": str(exc), "bytes": len(body), "preview": body[:400]}
    return {
        "ok": True,
        "bytes": len(body),
        "chunks": reply.chunks,
        "candidates": [{"rcid": candidate.rcid, "chars": len(candidate.text)} for candidate in reply.candidates],
        "chat": reply.chat.as_list() if reply.chat else None,
        "title": reply.title,
        "final": reply.is_final,
        "text_head": reply.text[:200],
    }


# --------------------------------------------------------------- thought modes

THINK_OPEN = "<thinking>"
THINK_CLOSE = "</thinking>"


def estimate_tokens(text: str) -> int:
    """Rough completion-token count.

    The stream carries no usage metadata -- ``usedTokenStreaming`` is a boolean
    about transport, not a count -- so this is an estimate from characters.
    Four characters per token is the usual English approximation and is wrong
    in both directions on code and non-Latin text.
    """
    if not text:
        return 0
    return max(1, round(len(text) / 4))


class ThinkingSplitter:
    """Split a text stream into reasoning and answer halves.

    The model is told to wrap reasoning in ``<thinking>`` tags, so the split
    has to survive the tag arriving across two deltas. Both states hold back a
    partial-tag tail and only release text they can prove is not a tag.
    """

    def __init__(self) -> None:
        self._pending = ""
        self._state = "unknown"  # unknown -> thinking -> answer
        self.thinking = ""
        self.answer = ""
        self.saw_thinking = False

    def feed(self, delta: str) -> list[tuple[str, str]]:
        if not delta:
            return []
        self._pending += delta
        return self._drain(final=False)

    def flush(self) -> list[tuple[str, str]]:
        return self._drain(final=True)

    def _drain(self, *, final: bool) -> list[tuple[str, str]]:
        events: list[tuple[str, str]] = []
        while True:
            if self._state == "unknown":
                if not final and len(self._pending) < len(THINK_OPEN) and THINK_OPEN.startswith(self._pending):
                    return events
                if self._pending.startswith(THINK_OPEN):
                    self._pending = self._pending[len(THINK_OPEN) :]
                    self._state = "thinking"
                    self.saw_thinking = True
                    continue
                self._state = "answer"
                continue

            if self._state == "thinking":
                index = self._pending.find(THINK_CLOSE)
                if index == -1:
                    keep = 0 if final else len(THINK_CLOSE) - 1
                    if len(self._pending) > keep:
                        emit = self._pending[:-keep] if keep else self._pending
                        self._pending = self._pending[-keep:] if keep else ""
                        if emit:
                            self.thinking += emit
                            events.append(("thinking", emit))
                    return events
                emit = self._pending[:index]
                self._pending = self._pending[index + len(THINK_CLOSE) :]
                if emit:
                    self.thinking += emit
                    events.append(("thinking", emit))
                self._state = "answer"
                continue

            # Answer state: any further thinking tags are stray markup -- drop
            # them rather than letting them reach the caller. The model is told
            # to use each tag once, and a repeated tag after the close is noise.
            index = min(
                [i for i in (self._pending.find(THINK_OPEN), self._pending.find(THINK_CLOSE)) if i != -1],
                default=-1,
            )
            if index == -1:
                keep = 0 if final else len(THINK_CLOSE) - 1
                if len(self._pending) > keep:
                    emit = self._pending[:-keep] if keep else self._pending
                    self._pending = self._pending[-keep:] if keep else ""
                    if emit:
                        self.answer += emit
                        events.append(("output", emit))
                return events
            emit = self._pending[:index]
            self._pending = self._pending[index:]
            if emit:
                self.answer += emit
                events.append(("output", emit))
            if self._pending.startswith(THINK_CLOSE):
                self._pending = self._pending[len(THINK_CLOSE) :]
            elif self._pending.startswith(THINK_OPEN):
                self._pending = self._pending[len(THINK_OPEN) :]
            else:  # partial trailing tag: keep it for the next feed
                return events


def _strip_tags(text: str) -> str:
    return text.replace(THINK_OPEN, "").replace(THINK_CLOSE, "").strip()


def split_thinking(text: str) -> tuple[str, str]:
    """Return ``(answer, reasoning)`` for a finished buffer.

    Works on the raw text, not on a running split: a model that quotes the tag
    names inside its own reasoning produces a second closing tag, and the last
    one is the real boundary. Requires an opening tag before the last close, so
    a stray closing tag in ordinary prose is just markup and gets stripped.
    """
    text = text or ""
    opened_at = text.find(THINK_OPEN)
    closing_at = text.rfind(THINK_CLOSE)

    if opened_at == -1:
        return _strip_tags(text), ""

    body_at = opened_at + len(THINK_OPEN)
    if closing_at < body_at:
        return _strip_tags(text[:opened_at]), _strip_tags(text[body_at:])

    reasoning = _strip_tags(text[body_at:closing_at])
    tail = text[closing_at + len(THINK_CLOSE) :]
    answer = _strip_tags(text[:opened_at] + tail)
    return answer, reasoning


def _thought_strings(node: Any, depth: int = 0) -> list[str]:
    if depth > 5:
        return []
    found: list[str] = []
    if isinstance(node, dict):
        for value in node.values():
            found.extend(_thought_strings(value, depth + 1))
    elif isinstance(node, list):
        for value in node:
            found.extend(_thought_strings(value, depth + 1))
    elif isinstance(node, str) and node.strip():
        found.append(node.strip())
    return found


def _thoughts_of(model_response: dict) -> str:
    thoughts = model_response.get("thoughts")
    if not isinstance(thoughts, (dict, list)) or not thoughts:
        return ""
    return "\n\n".join(_thought_strings(thoughts))
