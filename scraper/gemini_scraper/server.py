"""HTTP surface: landing page, playground, JSON chat, SSE, OpenAI shim.

Run::

    python3 -m gemini_scraper.server               # 127.0.0.1:8787
    GEMINI_HOST=0.0.0.0 GEMINI_PORT=8787 ...       # expose on the LAN

Endpoints
---------
GET  /                      documentation landing page
GET  /play                  interactive playground (streams answers)
GET  /health                liveness + cookie/build state, never 500s
GET  /v1/models             OpenAI-style model list
GET  /v1/chat               ?ask=...&system=...&id=...&think=...&tools=...
GET  /v1/chat/stream        same params, text/event-stream out
POST /v1/chat/completions   OpenAI chat.completions, stream supported
GET  /v1/raw                raw upstream body (disabled on hosted runs)
GET  /v1/config             non-secret runtime config

Security is environment-driven; see :mod:`gemini_scraper.security`. On a hosted
runtime the bearer gate is on by default and generation routes fail closed when
``GEMINI_API_KEY`` is missing.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import time
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import unquote

from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.cors import CORSMiddleware
from starlette.responses import HTMLResponse, JSONResponse, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles

from . import __version__, envelope, keys, modes, security, usage
from .config import COOKIE_FILE, cookie_source, load_cookies
from .constants import PAYLOAD_SHAPE
from .errors import AuthError, GeminiError, RateLimited, UpstreamError
from .models import ChatRef, Reply
from .parser import ThinkingSplitter, estimate_tokens
from .session import GeminiWebClient

HERE = Path(__file__).parent
WEB = HERE / "web"
started_at = time.time()


class Engine:
    """Single upstream session shared by every request.

    The web API is one browser session; parallel StreamGenerate calls on the
    same conversation interleave badly, so calls are serialised behind a lock
    and conversations are tracked by the ``c_`` id the server hands back.
    """

    def __init__(self) -> None:
        self._client: GeminiWebClient | None = None
        self._lock = asyncio.Lock()
        self.conversations: dict[str, ChatRef] = {}

    async def get(self) -> GeminiWebClient:
        async with self._lock:
            if self._client is None:
                self._client = await GeminiWebClient.from_config().open()
            return self._client

    def remember(self, chat: ChatRef | None) -> str | None:
        if chat is None:
            return None
        self.conversations[chat.cid] = chat
        return chat.cid

    async def close(self) -> None:
        if self._client is not None:
            await self._client.close()
            self._client = None


engine = Engine()


def _error(exc: Exception, status: int = 502) -> JSONResponse:
    if isinstance(exc, AuthError):
        status = 401
    elif isinstance(exc, RateLimited):
        status = 429
    elif isinstance(exc, UpstreamError):
        status = 502
    elif isinstance(exc, ValueError):
        status = 400
    payload = {
        "error": {
            "type": type(exc).__name__,
            "message": str(exc),
        }
    }
    if isinstance(exc, UpstreamError) and exc.body:
        payload["error"]["upstream_head"] = exc.snippet(400)
    return JSONResponse(payload, status_code=status)


async def _read_json(request) -> dict:
    limit = security.max_body_bytes()
    declared = request.headers.get("content-length")
    if declared:
        try:
            if int(declared) > limit:
                raise ValueError(f"body exceeds {limit} bytes")
        except ValueError as exc:
            if "exceeds" in str(exc):
                raise
            raise ValueError("content-length is not a number") from exc

    chunks = bytearray()
    async for chunk in request.stream():
        chunks.extend(chunk)
        if len(chunks) > limit:
            raise ValueError(f"body exceeds {limit} bytes")
    if not chunks:
        return {}
    try:
        data = json.loads(chunks)
    except json.JSONDecodeError as exc:
        raise ValueError(f"body is not valid JSON: {exc}") from exc
    if not isinstance(data, dict):
        raise ValueError("body must be a JSON object")
    return data


def _chat_for(conversation_id: str | None) -> ChatRef | None:
    """Resolve a conversation pointer.

    The in-process map covers warm instances. ``c_...:r_...`` carries both ids
    and therefore survives a stateless deployment: the rid is what the upstream
    needs to continue a thread, so a client that keeps the pair can pick the
    conversation back up on any instance.
    """
    if not conversation_id:
        return None
    known = engine.conversations.get(conversation_id)
    if known is not None:
        return known
    cid, sep, rid = conversation_id.partition(":")
    if sep and cid.startswith("c_") and rid.startswith("r_"):
        return ChatRef(cid=cid, rid=rid)
    return None


def _remember(reply: Reply | None) -> str | None:
    return engine.remember(reply.chat if reply else None)


def _with_rid(response, reply: Reply | None):
    """Echo the upstream request id so stateless clients can resume."""
    if reply is not None and reply.chat is not None:
        response.headers["x-gemini-request-id"] = reply.chat.rid
    return response



ASK_KEYS = ("ask", "prompt", "message", "input")
SYSTEM_KEYS = ("system", "system_prompt", "instruction")
ID_KEYS = ("id", "conversation_id", "conversationId")
THINK_KEYS = ("think", "thinking")
TOOL_KEYS = ("tools", "tool")


class RequestParams:
    """Normalised query/body parameters for one generation call.

    GET and POST are the same contract: query string and JSON body are merged,
    body wins, and either can name the fields as ``ask``/``system``/``id``/
    ``think``/``tools``. The older ``prompt``/``conversation_id`` spellings are
    kept so existing callers do not break.
    """

    __slots__ = ("ask", "system", "conversation_id", "think", "tools", "prompt", "injected")

    def __init__(self, merged: dict):
        def first(keys):
            for key in keys:
                if key in merged and merged[key] not in (None, ""):
                    return merged[key]
            return None

        ask = first(ASK_KEYS)
        if not isinstance(ask, str) or not ask.strip():
            raise ValueError("'ask' is required")

        system = first(SYSTEM_KEYS)
        conversation_id = first(ID_KEYS)

        self.ask = ask
        self.system = system if isinstance(system, str) else None
        self.conversation_id = str(conversation_id) if conversation_id else None
        self.tools = modes.parse_tools(first(TOOL_KEYS))
        self.think = modes.parse_bool(first(THINK_KEYS), False)
        self.prompt, self.injected = modes.build_prompt(
            self.ask, system=self.system, tools=self.tools, think=self.think
        )


async def _params(request) -> "RequestParams":
    merged: dict = dict(request.query_params)
    if request.method == "POST":
        merged.update(await _read_json(request))
    return RequestParams(merged)


def _envelope(reply: Reply, params: "RequestParams", conversation_id: str | None) -> dict:
    return envelope.build(reply, params.ask, conversation_id)


def _kid(request) -> str | None:
    """Key identity attached by the gate; ``None`` on an open local run."""
    try:
        return getattr(request.state, "gemini_kid", None)
    except (AttributeError, KeyError):
        return None


def _tag(request, reply: Reply | None, params: "RequestParams", cid: str | None) -> None:
    """Hand one request's facts to the usage tracker the middleware will close."""
    if reply is None:
        return
    usage.tag(
        _kid(request),
        tokens=estimate_tokens(reply.text + (getattr(reply, "thoughts", "") or "")),
        tools=",".join(params.tools or []),
        cid=cid or "",
    )


# --------------------------------------------------------------------- handlers


def _page(name: str) -> HTMLResponse:
    return HTMLResponse((WEB / name).read_text(encoding="utf-8"))


async def landing(_request):
    return _page("index.html")


async def playground(_request):
    return _page("play.html")


async def dashboard(_request):
    return _page("dashboard.html")


claim_limiter = security.RateLimiter(6)


def _presented_key(request) -> str:
    supplied = (request.headers.get("x-api-key") or "").strip()
    auth = request.headers.get("authorization") or ""
    if not supplied and auth.lower().startswith("bearer "):
        supplied = auth[7:].strip()
    return supplied


async def v1_claim_key(request) -> JSONResponse:
    """Mint this browser's device key.

    Self-serve by default: a browser posts its random device id and gets its
    key, no code, no account. Setting ``GEMINI_CLAIM_CODE`` re-locks minting to
    code holders (the master key always mints). A device key can never mint —
    only the code or the master may. Rate limited to 6 attempts/min per client.
    """
    if not keys.enabled():
        return JSONResponse(
            {
                "error": {
                    "type": "NotConfigured",
                    "message": "device keys are disabled: set GEMINI_KEY_SECRET or GEMINI_API_KEY",
                }
            },
            status_code=503,
        )
    allowed, _remaining, retry_after = await claim_limiter.check(security.client_id(request.scope))
    if not allowed:
        response = JSONResponse(
            {"error": {"type": "RateLimited", "message": "too many claim attempts; wait a minute"}},
            status_code=429,
        )
        response.headers["retry-after"] = str(retry_after)
        return response
    try:
        body = await _read_json(request)
    except ValueError as exc:
        return _error(exc, 400)

    device = body.get("device")
    code = body.get("code")
    if not isinstance(device, str) or not keys.DEVICE_RE.match(device):
        return _error(ValueError("device fingerprint must be 16-64 chars of [A-Za-z0-9_-]"), 400)

    master_ok = security.key_matches(_presented_key(request))
    locked = bool(security.claim_code())
    code_ok = isinstance(code, str) and keys.claim_code_matches(code)
    if locked and not (master_ok or code_ok):
        response = JSONResponse(
            {"error": {"type": "Unauthorized", "message": "claim code is missing or wrong"}},
            status_code=401,
        )
        response.headers["www-authenticate"] = 'Bearer realm="gemini-web-api"'
        return response

    token = keys.mint(device)
    info = keys.verify(token)
    if info is None:  # pragma: no cover - only if the secret changed mid-request
        return _error(GeminiError("issued key failed verification"), 500)
    return JSONResponse(
        {
            "key": token,
            "kid": info.kid,
            "display": info.display,
            "device": info.device,
            "authorized_by": "master" if master_ok else ("claim" if locked else "open"),
            "usage_endpoint": "/v1/usage",
            "note": "store this in the browser; it is not recoverable from the server",
        },
        headers={"cache-control": "no-store"},
    )


async def v1_usage(request) -> JSONResponse:
    kid = _kid(request)
    identity = getattr(request.state, "gemini_identity", None)
    stats = usage.snapshot(kid)
    return JSONResponse(
        {
            "instance": usage.INSTANCE,
            "boot": round(usage.BOOT, 3),
            "key": {
                "kid": kid,
                "display": getattr(identity, "display", None),
                "device": getattr(identity, "device", None),
                "kind": "master" if kid == "master" else ("open" if kid is None else "device"),
            },
            "usage": stats,
            "limits": {
                "rate_limit_per_minute": security.rate_limit_per_minute(),
                "max_body_bytes": security.max_body_bytes(),
                "raw_enabled": security.raw_enabled(),
            },
        },
        # A cached snapshot would freeze the dashboard on a stale instance.
        headers={"cache-control": "no-store"},
    )


async def v1_usage_stream(request) -> StreamingResponse:
    """Push this instance's usage every 2s so the dashboard moves live.

    A poll only samples whichever instance answers it; a held stream pins one
    instance and shows its counters as they change. The connection closes after
    ~55s (Vercel caps a function at 60s) and the browser reconnects on its own,
    which also re-discovers the instance it lands on.
    """
    kid = _kid(request)
    identity = getattr(request.state, "gemini_identity", None)
    key_block = {
        "kid": kid,
        "display": getattr(identity, "display", None),
        "device": getattr(identity, "device", None),
        "kind": "master" if kid == "master" else ("open" if kid is None else "device"),
    }

    async def body():
        deadline = time.time() + 55.0
        yield b"retry: 2000\n\n"
        while time.time() < deadline:
            payload = {
                "instance": usage.INSTANCE,
                "boot": round(usage.BOOT, 3),
                "key": key_block,
                "usage": usage.snapshot(kid),
            }
            yield f"data: {json.dumps(payload)}\n\n".encode()
            await asyncio.sleep(2.0)
        yield b"event: end\ndata: {}\n\n"

    return StreamingResponse(
        body(),
        media_type="text/event-stream",
        headers={
            "cache-control": "no-cache, no-transform",
            "connection": "keep-alive",
            "x-accel-buffering": "no",
        },
    )


async def health(_request) -> JSONResponse:
    client = engine._client
    cookies = None
    try:
        cookies = load_cookies()
    except GeminiError:
        cookies = None
    state = {
        "ok": True,
        "version": __version__,
        "uptime_s": round(time.time() - started_at, 1),
        "cookies_configured": bool(cookies),
        "cookie_source": cookie_source(),
        "engine_open": client is not None,
        "tokens": bool(client and client.tokens),
        "build_label": client.tokens.bl if client and client.tokens else None,
        "api_key_loaded": bool(client and client.tokens and client.tokens.api_key),
        "generation_host": (client.tokens.host if client and client.tokens else None),
        "payload_shape": client.shape if client else PAYLOAD_SHAPE,
        "shape_options": ["default", "minimal"],
        "conversations": len(engine.conversations),
    }
    state.update(security.health_public_state())
    if not security.is_hosted():
        state["cookie_file"] = str(COOKIE_FILE)
    else:
        state["generation_host"] = None
    return JSONResponse(state)


async def v1_config(_request) -> JSONResponse:
    client = engine._client
    return JSONResponse(
        {
            "target": "https://gemini.google.com/app",
            "model": "gemini-web",
            "payload_shape": client.shape if client else PAYLOAD_SHAPE,
            "tokens_loaded": bool(client and client.tokens),
            "requires_api_key": security.require_key(),
            "key_configured": bool(security.api_key()),
            "device_keys": keys.enabled(),
            "claim_code_set": bool(security.claim_code()),
            "tools": sorted(modes.TOOLS),
            "rate_limit_per_minute": security.rate_limit_per_minute(),
            "raw_enabled": security.raw_enabled(),
        }
    )



async def v1_models(_request) -> JSONResponse:
    created = int(started_at)
    return JSONResponse(
        {
            "object": "list",
            "data": [
                {"id": "gemini-web", "object": "model", "created": created, "owned_by": "google-web"},
                {"id": "gemini-web-flash", "object": "model", "created": created, "owned_by": "google-web"},
            ],
        }
    )


async def v1_chat(request):
    # `?stream=1` on the JSON endpoint is a courtesy alias: the streaming route
    # is a different URL, and a client that guesses wrong should still get SSE.
    if (request.query_params.get("stream") or "").strip().lower() in ("1", "true", "yes"):
        return await v1_chat_stream(request)
    try:
        params = await _params(request)
    except (ValueError, GeminiError) as exc:
        return _error(exc, 400)
    try:
        client = await engine.get()
        reply = await client.generate(params.prompt, _chat_for(params.conversation_id))
        cid = _remember(reply)
        _tag(request, reply, params, cid)
        return _with_rid(JSONResponse(_envelope(reply, params, cid)), reply)
    except GeminiError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001 - surface the real reason, not a 500 shell
        return _error(exc, 500)


def _sse(payload: dict) -> bytes:
    return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode()


async def _stream_chat(params: "RequestParams", kid: str | None = None):
    """SSE frames: thinking_delta / delta, then done with the envelope fields."""
    splitter = ThinkingSplitter()
    yield _sse({"event": "start", "think": params.think, "tools": params.tools})
    try:
        client = await engine.get()
        chat = _chat_for(params.conversation_id)
        started = False
        async for delta in client.astream(params.prompt, chat):
            for kind, text in splitter.feed(delta):
                if not text:
                    continue
                if kind == "output" and not started:
                    text = text.lstrip("\n")
                    started = True
                if not text:
                    continue
                yield _sse({"thinking_delta": text} if kind == "thinking" else {"delta": text})
        for kind, text in splitter.flush():
            if not text:
                continue
            if kind == "output" and not started:
                text = text.lstrip("\n")
                started = True
            if not text:
                continue
            yield _sse({"thinking_delta": text} if kind == "thinking" else {"delta": text})

        reply = client.last_reply
        cid = _remember(reply)
        thoughts = (getattr(reply, "thoughts", "") or splitter.thinking).strip()
        answer = splitter.answer.strip()
        tokens = estimate_tokens(answer + thoughts)
        usage.tag(kid, tokens=tokens, tools=",".join(params.tools or []), cid=cid or "")
        yield _sse(
            {
                "event": "done",
                "user": params.ask,
                "thinking": {
                    "status": bool(thoughts),
                    "data": {"thought_process": thoughts} if thoughts else {},
                },
                "output": answer,
                "tokens": tokens,
                "conversationId": cid,
                "requestId": reply.chat.rid if reply and reply.chat else None,
                "chunks": reply.chunks if reply else 0,
            }
        )
    except GeminiError as exc:
        yield _sse({"event": "error", "type": type(exc).__name__, "message": str(exc)})
    except Exception as exc:  # noqa: BLE001
        yield _sse({"event": "error", "type": type(exc).__name__, "message": str(exc)})
    finally:
        yield b"data: [DONE]\n\n"


async def v1_chat_stream(request) -> StreamingResponse:
    try:
        params = await _params(request)
    except (ValueError, GeminiError) as exc:
        return _error(exc, 400)
    return StreamingResponse(
        _stream_chat(params, _kid(request)),
        media_type="text/event-stream",
        headers={
            "cache-control": "no-cache, no-transform",
            "connection": "keep-alive",
            "x-accel-buffering": "no",
        },
    )


async def v1_raw(request) -> JSONResponse:
    if not security.raw_enabled():
        return JSONResponse(
            {"error": {"type": "NotFound", "message": "/v1/raw is disabled on this deployment"}},
            status_code=404,
        )
    try:
        params = await _params(request)
        client = await engine.get()
        raw = await client.raw(params.prompt)
        from .parser import probe

        return JSONResponse(
            {
                "status": 200,
                "bytes": len(raw),
                "probe": probe(raw),
                "body_head": raw[:20000],
            }
        )
    except GeminiError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001
        return _error(exc, 500)


# ------------------------------------------------------- OpenAI compatibility


def messages_to_prompt(messages: list) -> str:
    parts: list[str] = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        role = message.get("role", "user")
        content = message.get("content", "")
        if isinstance(content, list):
            content = "".join(
                part.get("text", "") for part in content if isinstance(part, dict)
            )
        if not isinstance(content, str):
            content = str(content)
        if role == "system":
            parts.append(f"System: {content}")
        elif role == "assistant":
            parts.append(f"Assistant: {content}")
        else:
            parts.append(content)
    return "\n\n".join(part for part in parts if part.strip())


def _completion_id() -> str:
    return "chatcmpl-" + secrets.token_hex(12)


# --------------------------------------------------- prompt-level tool calls
#
# The upstream is a web chat, not a tool-calling model: it has no notion of
# function schemas, so a client that sends ``tools[]`` (every coding agent
# does) would get prose back and stall in its loop. The bridge below renders
# the schemas into the prompt, asks for one fenced JSON object per call, and
# parses that back into real OpenAI ``tool_calls``. It is emulation, so it is
# allowed to fail -- when the model answers in prose the reply is passed
# through unchanged and the client sees ordinary text.

TOOL_PROTOCOL = """You can call tools. A tool call is the ONLY thing in your reply: one fenced json block, no prose around it.

```json
{"tool": "tool_name", "arguments": {"arg": "value"}}
```

Rules:
- Use the exact tool name from the list below.
- "arguments" must be an object that satisfies that tool's parameters schema.
- One call per reply. Never invent a tool that is not listed.
- If no tool is needed, reply in plain prose with no fenced block at all.
- After a tool result arrives, either call another tool or answer in prose."""

FENCE_RE = re.compile(r"```(?:json)?[ \t]*\n?([\s\S]{0,20000}?)```", re.IGNORECASE)
MAX_TOOL_PROMPT = 24000


def _tool_specs(tools) -> list[dict]:
    """Normalise the shapes clients send into ``{name, description, parameters}``.

    OpenAI nests the definition under ``function``; a few clients (and the
    Anthropic-style shims) send it flat. Both are accepted, and anything
    without a usable name is dropped rather than trusted.
    """
    specs: list[dict] = []
    if not isinstance(tools, list):
        return specs
    for entry in tools:
        if not isinstance(entry, dict):
            continue
        fn = entry.get("function")
        if not isinstance(fn, dict):
            fn = entry
        name = fn.get("name")
        if not isinstance(name, str) or not name.strip():
            continue
        parameters = fn.get("parameters") or fn.get("input_schema") or {"type": "object"}
        if not isinstance(parameters, dict):
            parameters = {"type": "object"}
        specs.append(
            {
                "name": name.strip(),
                "description": str(fn.get("description") or "").strip(),
                "parameters": parameters,
            }
        )
    return specs


def agent_messages_to_prompt(messages: list) -> str:
    """Flatten a transcript without losing tool structure.

    ``role: "tool"`` results and assistant ``tool_calls`` are the only way an
    agent loop makes sense, so they are labelled instead of concatenated
    blindly -- an unlabelled blob reads as a user turn to the model.
    """
    parts: list[str] = []
    for message in messages:
        if not isinstance(message, dict):
            continue
        role = message.get("role", "user")
        content = message.get("content", "")
        if isinstance(content, list):
            content = "".join(
                part.get("text", "") for part in content if isinstance(part, dict)
            )
        if content is None:
            content = ""
        if not isinstance(content, str):
            content = str(content)

        if role == "tool":
            label = message.get("name") or message.get("tool_call_id") or "tool"
            parts.append(f"Tool result ({label}): {content}")
        elif role == "assistant":
            calls = message.get("tool_calls")
            if isinstance(calls, list) and calls:
                rendered = []
                for call in calls:
                    if not isinstance(call, dict):
                        continue
                    fn = call.get("function") if isinstance(call.get("function"), dict) else call
                    rendered.append(f"{fn.get('name')}({fn.get('arguments') or '{}'})")
                if rendered:
                    parts.append("Assistant called: " + "; ".join(rendered))
            if content.strip():
                parts.append(f"Assistant: {content}")
        elif role == "system":
            parts.append(f"System: {content}")
        else:
            parts.append(f"User: {content}")
    return "\n\n".join(part for part in parts if part.strip())


def _tool_prompt(prompt: str, specs: list[dict]) -> str:
    lines = [TOOL_PROTOCOL, "", "Tools:"]
    for spec in specs:
        lines.append(f"- {spec['name']}: {spec['description'] or 'no description'}")
        schema = json.dumps(spec["parameters"], ensure_ascii=False, separators=(",", ":"))
        lines.append(f"  parameters: {schema[:4000]}")
    head = "\n".join(lines)
    return f"{head[:MAX_TOOL_PROMPT]}\n\nConversation:\n{prompt}"


def _extract_calls(text: str, names: set[str]) -> tuple[list[tuple[str, dict]], bool]:
    """Return ``(calls, attempted)``.

    ``attempted`` is true when the reply contained something shaped like a
    call -- a fenced JSON object with a name -- but the name did not match a
    real tool. That is the only case worth a repair round trip; prose that
    merely happens to contain braces is not.
    """
    text = text or ""
    blocks = [block.strip() for block in FENCE_RE.findall(text)]
    if not blocks:
        start = text.find("{")
        if start != -1:
            blocks = [text[start:].strip()]

    attempted = False
    for block in blocks:
        try:
            data = json.loads(block)
        except Exception:
            continue
        entries = data if isinstance(data, list) else [data]
        calls: list[tuple[str, dict]] = []
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            raw_name = entry.get("tool")
            if isinstance(raw_name, dict):
                arguments = raw_name.get("arguments", entry.get("arguments", {}))
                raw_name = raw_name.get("name")
            else:
                arguments = entry.get("arguments", entry.get("parameters", {}))
                if raw_name is None:
                    raw_name = entry.get("name")
                if raw_name is None and isinstance(entry.get("function"), dict):
                    fn = entry["function"]
                    raw_name = fn.get("name")
                    arguments = fn.get("arguments", arguments)
            if not isinstance(raw_name, str):
                continue
            attempted = True
            if isinstance(arguments, str):
                try:
                    arguments = json.loads(arguments)
                except Exception:
                    arguments = {"value": arguments}
            if not isinstance(arguments, dict):
                arguments = {"value": arguments}
            if raw_name.strip() in names:
                calls.append((raw_name.strip(), arguments))
        if calls:
            return calls, True
    return [], attempted


def _tool_call_payload(calls: list[tuple[str, dict]]) -> list[dict]:
    return [
        {
            "id": "call_" + secrets.token_hex(8),
            "type": "function",
            "function": {
                "name": name,
                "arguments": json.dumps(args, ensure_ascii=False),
            },
        }
        for name, args in calls
    ]


REPAIR_SUFFIX = (
    "\n\nYour last reply did not contain a valid tool call. Reply again with "
    "ONLY the fenced json block using a tool name from the list, or plain "
    "prose if no tool is needed."
)


async def _agent_completions(request, body: dict, messages: list, specs: list[dict]):
    """Tool-aware completion. Buffered on purpose.

    A streamed reply cannot be un-streamed once the model turns out to have
    emitted a tool call, so the upstream call is collected first and the SSE
    framing is produced afterwards. Agents do not render tokens, so the only
    cost is latency on the first byte.
    """
    completion_id = _completion_id()
    created = int(time.time())
    model = body.get("model") or "gemini-web"
    conversation_id = body.get("conversation_id")
    stream = bool(body.get("stream"))
    names = {spec["name"] for spec in specs}
    prompt = _tool_prompt(agent_messages_to_prompt(messages), specs)

    try:
        client = await engine.get()
        reply = await client.generate(prompt, _chat_for(conversation_id))
        calls, attempted = _extract_calls(reply.text, names)
        if attempted and not calls:
            retry = await client.generate(prompt + REPAIR_SUFFIX, _chat_for(conversation_id))
            retry_calls, _ = _extract_calls(retry.text, names)
            if retry_calls:
                calls = retry_calls
                reply = retry
        text = reply.text
        cid = _remember(reply)
        usage.tag(
            _kid(request),
            tokens=max(1, (len(text) + len(prompt)) // 4),
            tools="agent",
            cid=cid or "",
        )
    except GeminiError as exc:
        return _error(exc)
    except Exception as exc:  # noqa: BLE001
        return _error(exc, 500)

    tool_calls = _tool_call_payload(calls)
    usage_block = {
        "prompt_tokens": max(1, len(prompt) // 4),
        "completion_tokens": max(1, len(text) // 4),
        "total_tokens": max(2, (len(prompt) + len(text)) // 4),
    }

    if not stream:
        message = {"role": "assistant", "content": None if tool_calls else text}
        if tool_calls:
            message["tool_calls"] = tool_calls
        return JSONResponse(
            {
                "id": completion_id,
                "object": "chat.completion",
                "created": created,
                "model": model,
                "choices": [
                    {
                        "index": 0,
                        "message": message,
                        "finish_reason": "tool_calls" if tool_calls else "stop",
                    }
                ],
                "usage": usage_block,
                "conversation_id": cid,
            }
        )

    def chunk(delta: dict, finish=None, extra: dict | None = None) -> bytes:
        payload = {
            "id": completion_id,
            "object": "chat.completion.chunk",
            "created": created,
            "model": model,
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
        }
        if extra:
            payload.update(extra)
        return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode()

    def body_iter():
        yield chunk({"role": "assistant", "content": ""})
        if tool_calls:
            yield chunk(
                {
                    "tool_calls": [
                        {
                            "index": index,
                            "id": call["id"],
                            "type": "function",
                            "function": call["function"],
                        }
                        for index, call in enumerate(tool_calls)
                    ]
                }
            )
            yield chunk({}, "tool_calls", {"conversation_id": cid} if cid else None)
        else:
            # Split on paragraph boundaries so a client that does render
            # progressively still gets several chunks out of a buffered reply.
            for piece in _split_for_stream(text):
                yield chunk({"content": piece})
            yield chunk({}, "stop", {"conversation_id": cid} if cid else None)
        yield b"data: [DONE]\n\n"

    return StreamingResponse(
        body_iter(),
        media_type="text/event-stream",
        headers={"cache-control": "no-cache, no-transform", "x-accel-buffering": "no"},
    )


def _split_for_stream(text: str, size: int = 240) -> list[str]:
    if not text:
        return []
    pieces: list[str] = []
    for paragraph in text.split("\n\n"):
        while len(paragraph) > size:
            cut = paragraph.rfind(" ", 0, size)
            if cut < size // 2:
                cut = size
            pieces.append(paragraph[:cut])
            paragraph = paragraph[cut:]
        pieces.append(paragraph + "\n\n")
    return pieces


async def v1_completions(request):
    try:
        body = await _read_json(request)
        messages = body.get("messages")
        if not isinstance(messages, list) or not messages:
            raise ValueError("'messages' must be a non-empty array")
        specs = _tool_specs(body.get("tools"))
        if body.get("tool_choice") == "none":
            specs = []
        prompt = agent_messages_to_prompt(messages) if specs else messages_to_prompt(messages)
        if not prompt.strip():
            raise ValueError("messages contained no text")
    except ValueError as exc:
        return _error(exc, 400)

    if specs:
        return await _agent_completions(request, body, messages, specs)

    completion_id = _completion_id()
    created = int(time.time())
    model = body.get("model") or "gemini-web"
    conversation_id = body.get("conversation_id")
    stream = bool(body.get("stream"))

    if not stream:
        try:
            client = await engine.get()
            reply = await client.generate(prompt, _chat_for(conversation_id))
            cid = _remember(reply)
            usage.tag(
                _kid(request),
                tokens=max(1, len(reply.text) // 4),
                tools="",
                cid=cid or "",
            )
            return JSONResponse(
                {
                    "id": completion_id,
                    "object": "chat.completion",
                    "created": created,
                    "model": model,
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": reply.text},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {
                        "prompt_tokens": max(1, len(prompt) // 4),
                        "completion_tokens": max(1, len(reply.text) // 4),
                        "total_tokens": max(2, (len(prompt) + len(reply.text)) // 4),
                    },
                    "conversation_id": cid,
                }
            )
        except GeminiError as exc:
            return _error(exc)
        except Exception as exc:  # noqa: BLE001
            return _error(exc, 500)

    async def stream_body():
        def chunk(delta: dict, finish=None, extra: dict | None = None) -> bytes:
            payload = {
                "id": completion_id,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model,
                "choices": [{"index": 0, "delta": delta, "finish_reason": finish}],
            }
            if extra:
                payload.update(extra)
            return f"data: {json.dumps(payload, ensure_ascii=False)}\n\n".encode()

        yield chunk({"role": "assistant", "content": ""})
        try:
            client = await engine.get()
            async for delta in client.astream(prompt, _chat_for(conversation_id)):
                yield chunk({"content": delta})
            reply = client.last_reply
            cid = _remember(reply)
            usage.tag(
                _kid(request),
                tokens=max(1, len(reply.text) // 4) if reply else 0,
                tools="",
                cid=cid or "",
            )
            # The id rides on the finish chunk: a frame without "choices" is
            # not a valid OpenAI chunk and strict clients reject the stream.
            yield chunk({}, "stop", {"conversation_id": cid} if cid else None)
        except GeminiError as exc:
            yield f"data: {json.dumps({'error': {'type': type(exc).__name__, 'message': str(exc)}})}\n\n".encode()
        except Exception as exc:  # noqa: BLE001
            yield f"data: {json.dumps({'error': {'type': type(exc).__name__, 'message': str(exc)}})}\n\n".encode()
        finally:
            yield b"data: [DONE]\n\n"

    return StreamingResponse(
        stream_body(),
        media_type="text/event-stream",
        headers={"cache-control": "no-cache, no-transform", "x-accel-buffering": "no"},
    )


class ApiKeyMiddleware:
    """Bearer gate. Pages and the liveness probe stay open; data does not.

    Two credential kinds pass: the deployment's master key and a signed device
    key (see :mod:`keys`). The key itself is never stored here -- verification
    recomputes the signature and discards. Whatever identity matched is pinned
    onto ``scope["state"]`` so handlers and the usage tracker can see it.
    """

    OPEN_PATHS = {"/", "/play", "/dashboard", "/health", "/favicon.ico", "/v1/keys/claim"}
    OPEN_PREFIXES = ("/static/",)
    # A key may ride in the query string on GET/HEAD: EventSource cannot set
    # headers at all, and a browser address bar or a pasted URL is the shortest
    # path to a first request. POST stays header-only -- it has headers and a
    # body, so there is no reason to put a credential in the path. A query
    # credential can end up in proxy and access logs; headers are the default
    # and win when both are present.
    QUERY_KEY_NAMES = ("key", "api_key")

    @classmethod
    def _query_key(cls, scope) -> str:
        if scope.get("method") not in ("GET", "HEAD"):
            return ""
        raw = (scope.get("query_string") or b"").decode("latin-1")
        for pair in raw.split("&"):
            name, _, value = pair.partition("=")
            if name in cls.QUERY_KEY_NAMES:
                return unquote(value).strip()
        return ""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope.get("path", "")
        if path in self.OPEN_PATHS or path.startswith(self.OPEN_PREFIXES):
            return await self.app(scope, receive, send)

        ready, reason = security.gate_state()
        if not ready:
            return await self._deny(scope, receive, send, 503, "NotConfigured", reason or "server not configured")

        headers = {key.lower(): value for key, value in scope.get("headers") or []}
        supplied = headers.get(b"x-api-key", b"").decode("latin-1").strip()
        auth = headers.get(b"authorization", b"").decode("latin-1")
        if not supplied and auth.lower().startswith("bearer "):
            supplied = auth[7:].strip()
        if not supplied:
            supplied = self._query_key(scope)

        kid, identity = self._identify(supplied)
        if kid is None and security.require_key():
            return await self._deny(
                scope, receive, send, 401, "Unauthorized", "missing or bad API key"
            )
        state = scope.setdefault("state", {})
        state["gemini_kid"] = kid
        state["gemini_identity"] = identity
        return await self.app(scope, receive, send)

    def _identify(self, supplied: str):
        """Return ``(kid, identity)``; ``kid=None`` means open mode saw no key."""
        if security.key_matches(supplied):
            return "master", None
        info = keys.verify(supplied)
        if info is not None:
            return info.kid, info
        return None, None

    async def _deny(self, scope, receive, send, status, kind, message):
        response = JSONResponse(
            {"error": {"type": kind, "message": message}}, status_code=status
        )
        if status == 401:
            response.headers["www-authenticate"] = 'Bearer realm="gemini-web-api"'
        await response(scope, receive, send)


class UsageMiddleware:
    """Close the usage record for one request, keyed by the gate's identity.

    Innermost on purpose: by the time a request gets here, the gate has already
    attached ``gemini_kid``, so ``record`` sees exactly the key that served it
    and nothing else does.
    """

    MEASURED_PREFIX = "/v1/"
    # Self-reporting and key minting are not usage; counting them would let a
    # polling dashboard inflate its own numbers.
    SKIP_PATHS = frozenset({"/v1/usage", "/v1/usage/stream", "/v1/keys/claim"})

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if (
            scope["type"] != "http"
            or not path.startswith(self.MEASURED_PREFIX)
            or path in self.SKIP_PATHS
        ):
            return await self.app(scope, receive, send)

        path = scope.get("path", "")
        kid = (scope.get("state") or {}).get("gemini_kid")
        started = time.perf_counter()
        status = 500

        async def send_capturing(message):
            nonlocal status
            if message["type"] == "http.response.start":
                status = message.get("status", status)
            await send(message)

        try:
            return await self.app(scope, receive, send_capturing)
        finally:
            usage.record(
                kid,
                path=path,
                status=status,
                ms=(time.perf_counter() - started) * 1000.0,
            )


class BodySizeMiddleware:
    """Reject oversized POST bodies before a handler reads them."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http" or scope.get("method") in ("GET", "HEAD", "OPTIONS"):
            return await self.app(scope, receive, send)
        limit = security.max_body_bytes()
        declared = {key.lower(): value for key, value in scope.get("headers") or []}.get(
            b"content-length"
        )
        if declared:
            try:
                too_big = int(declared) > limit
            except ValueError:
                too_big = True
            if too_big:
                response = JSONResponse(
                    {"error": {"type": "ValueError", "message": f"body exceeds {limit} bytes"}},
                    status_code=413,
                )
                return await response(scope, receive, send)
        return await self.app(scope, receive, send)


class RateLimitMiddleware:
    """Per-client sliding window on generation routes."""

    def __init__(self, app):
        self.app = app
        self.limiter = security.RateLimiter(security.rate_limit_per_minute())

    async def __call__(self, scope, receive, send):
        path = scope.get("path", "")
        if scope["type"] != "http" or not path.startswith("/v1/") or scope.get("method") == "OPTIONS":
            return await self.app(scope, receive, send)

        allowed, remaining, retry_after = await self.limiter.check(security.client_id(scope))
        if not allowed:
            response = JSONResponse(
                {
                    "error": {
                        "type": "RateLimited",
                        "message": f"rate limit is {self.limiter.limit} requests/minute",
                    }
                },
                status_code=429,
            )
            response.headers["retry-after"] = str(retry_after)
            return await response(scope, receive, send)

        async def send_with_limits(message):
            if message["type"] == "http.response.start":
                headers = message.setdefault("headers", [])
                headers.append((b"x-ratelimit-limit", str(self.limiter.limit).encode()))
                headers.append((b"x-ratelimit-remaining", str(remaining).encode()))
            await send(message)

        return await self.app(scope, receive, send_with_limits)


class SecurityHeadersMiddleware:
    """Hardened response headers, including the page CSP."""

    HTML_PATHS = {"/", "/play", "/dashboard"}

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)
        path = scope.get("path", "")

        async def send_wrapper(message):
            if message["type"] == "http.response.start":
                headers = message.setdefault("headers", [])
                present = {key.lower() for key, _ in headers}
                for name, value in security.BASE_HEADERS.items():
                    key = name.encode()
                    if key not in present:
                        headers.append((key, value.encode()))
                        present.add(key)
                if path in self.HTML_PATHS and b"content-security-policy" not in present:
                    headers.append((b"content-security-policy", security.CSP.encode()))
                forwarded = dict(scope.get("headers") or []).get(b"x-forwarded-proto", b"")
                if forwarded.decode("latin-1").lower() == "https":
                    headers.append(
                        (b"strict-transport-security", b"max-age=31536000; includeSubDomains")
                    )
            await send(message)

        return await self.app(scope, receive, send_wrapper)


@asynccontextmanager
async def lifespan(_app):
    yield
    await engine.close()


routes = [
    Route("/", landing, methods=["GET"]),
    Route("/play", playground, methods=["GET"]),
    Route("/dashboard", dashboard, methods=["GET"]),
    Route("/health", health, methods=["GET"]),
    Route("/v1/config", v1_config, methods=["GET"]),
    Route("/v1/models", v1_models, methods=["GET"]),
    Route("/v1/chat", v1_chat, methods=["GET", "POST"]),
    Route("/v1/ask", v1_chat, methods=["GET", "POST"]),
    Route("/v1/chat/stream", v1_chat_stream, methods=["GET", "POST"]),
    Route("/v1/stream", v1_chat_stream, methods=["GET", "POST"]),
    Route("/v1/chat/completions", v1_completions, methods=["POST"]),
    Route("/v1/keys/claim", v1_claim_key, methods=["POST"]),
    Route("/v1/usage", v1_usage, methods=["GET"]),
    Route("/v1/usage/stream", v1_usage_stream, methods=["GET"]),
    Route("/v1/raw", v1_raw, methods=["GET", "POST"]),
    Mount("/static", app=StaticFiles(directory=WEB), name="static"),
]

app = Starlette(
    routes=routes,
    middleware=[
        Middleware(SecurityHeadersMiddleware),
        Middleware(
            CORSMiddleware,
            allow_origins=security.allowed_origins(),
            allow_methods=["GET", "POST", "OPTIONS"],
            allow_headers=["authorization", "content-type", "x-api-key"],
            expose_headers=["x-gemini-request-id", "x-ratelimit-limit", "x-ratelimit-remaining"],
            max_age=600,
        ),
        Middleware(BodySizeMiddleware),
        Middleware(RateLimitMiddleware),
        Middleware(ApiKeyMiddleware),
        Middleware(UsageMiddleware),
    ],
    lifespan=lifespan,
)


def main() -> None:
    import uvicorn

    host = os.environ.get("GEMINI_HOST", "127.0.0.1")
    port = int(os.environ.get("GEMINI_PORT", "8787"))
    uvicorn.run(app, host=host, port=port, log_level=os.environ.get("GEMINI_LOG", "info"))


if __name__ == "__main__":
    main()
