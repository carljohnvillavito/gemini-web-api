"""The HTTP client. No browser, no Selenium -- plain httpx against the web API.

Lifecycle::

    client = GeminiWebClient(cookies)          # cookies: {'__Secure-1PSID': ...}
    await client.open()                        # scrapes page config, signs requests
    reply = await client.generate("hi")
    await client.close()

or ``async with GeminiWebClient.from_config() as client: ...``

Transport, as observed from the current web client:

* ``POST https://geminiweb-pa.clients6.google.com/v1/conversations:streamGenerate?alt=sse``
* body: JSPB array ``[["prompt"],["en"],["c_...","r_..."]]``
* ``Authorization: SAPISIDHASH <ts>_<sha1(ts + " " + SAPISID + " " + origin)>``
* ``X-Goog-Api-Key: <d2zJAe from the page config>``
* response: server-sent events carrying JSON snapshots of the answer

``generate`` buffers; ``astream`` diffs the snapshots into text deltas. Both
keep the last reply on ``client.last_reply`` so the caller can continue the chat.
"""

from __future__ import annotations

import asyncio
import json
from typing import AsyncIterator

import httpx

from . import payloads
from .auth import CookieJar, fetch_page_tokens, rotate_1psidts, sapisid_hash
from .config import load_cookies, save_cookies
from .constants import (
    API_KEY_FALLBACK,
    APP_URL,
    AUTHUSER,
    CONNECT_TIMEOUT,
    EXTRA_HEADERS,
    GENERATE_HOST_FALLBACK,
    GENERATE_PATH,
    GENERATE_QUERY,
    HTTP2,
    ORIGIN,
    READ_TIMEOUT,
    USER_AGENT,
)
from .errors import AuthError, ParseError, RateLimited, UpstreamError
from .models import ChatRef, Reply, Tokens
from .parser import parse_event, parse_reply


def _retry_after(response: httpx.Response) -> float | None:
    raw = response.headers.get("retry-after")
    if not raw:
        return None
    try:
        return float(raw)
    except ValueError:
        return None


class GeminiWebClient:
    """One upstream session: cookie jar, page config, signed requests."""

    def __init__(
        self,
        cookies: dict[str, str],
        *,
        shape: str | None = None,
        persist_cookies: bool = True,
        timeout: httpx.Timeout | None = None,
        extra_headers: dict[str, str] | None = None,
    ):
        self.jar = CookieJar(cookies)
        self.shape = payloads.resolve_shape(shape)
        self.tokens: Tokens | None = None
        self.last_reply: Reply | None = None
        self.last_body: str = ""
        self.last_status: int = 0
        self._auth: str | None = None
        self._persist = persist_cookies
        self._extra = dict(extra_headers or EXTRA_HEADERS)
        self._timeout = timeout or httpx.Timeout(READ_TIMEOUT, connect=CONNECT_TIMEOUT)
        self._client: httpx.AsyncClient | None = None

    # ------------------------------------------------------------------ setup

    @classmethod
    def from_config(cls, **kwargs) -> "GeminiWebClient":
        return cls(load_cookies(), **kwargs)

    async def open(self) -> "GeminiWebClient":
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=self._timeout,
                follow_redirects=True,
                http2=HTTP2,
            )
        await self.ensure_tokens(force=True)
        return self

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def __aenter__(self) -> "GeminiWebClient":
        return await self.open()

    async def __aexit__(self, *exc_info) -> None:
        await self.close()

    async def ensure_tokens(self, force: bool = False) -> Tokens:
        if self.tokens is not None and not force:
            return self.tokens
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=self._timeout,
                follow_redirects=True,
                http2=HTTP2,
            )
        self.tokens = await fetch_page_tokens(self._client, self.jar)
        self._auth = sapisid_hash(self.jar)
        self._save()
        return self.tokens

    # -------------------------------------------------------------- plumbing

    def _save(self) -> None:
        if self._persist and self.jar.changed:
            save_cookies(self.jar.as_dict())
            self.jar.changed = False

    def _url(self) -> str:
        host = (self.tokens.host if self.tokens else None) or GENERATE_HOST_FALLBACK
        return host.rstrip("/") + GENERATE_PATH

    def _headers(self) -> dict[str, str]:
        headers = {
            "cookie": self.jar.header(),
            "content-type": "application/json+protobuf",
            "accept": "text/event-stream",
            "accept-language": "en-US,en;q=0.9",
            "user-agent": USER_AGENT,
            "origin": ORIGIN,
            "referer": APP_URL,
            "x-goog-authuser": AUTHUSER,
            "x-goog-api-key": (self.tokens.api_key if self.tokens else None) or API_KEY_FALLBACK,
        }
        headers["authorization"] = self._auth or sapisid_hash(self.jar)
        headers.update(self._extra)
        return headers

    async def _refresh(self, *, rotate: bool) -> None:
        if self._client is None:
            raise UpstreamError("client is closed; call open() first")
        if rotate:
            await rotate_1psidts(self._client, self.jar)
        self.tokens = await fetch_page_tokens(self._client, self.jar)
        self._auth = sapisid_hash(self.jar)
        self._save()

    async def _open_stream(self, prompt: str, chat: ChatRef | None) -> httpx.Response:
        """POST the prompt and return a 200 response with the body unread."""
        if self._client is None:
            raise UpstreamError("client is closed; call open() first")

        attempt = 0
        while True:
            await self.ensure_tokens()
            body = payloads.build_body(prompt, chat, self.shape)
            request = self._client.build_request(
                "POST",
                self._url(),
                params=GENERATE_QUERY,
                headers=self._headers(),
                content=body,
            )
            try:
                response = await self._client.send(request, stream=True)
            except httpx.HTTPError as exc:
                raise UpstreamError(f"network error talking to Gemini: {exc}") from exc

            self.jar.absorb_set_cookie(response.headers.get_list("set-cookie"))
            self._save()
            self.last_status = response.status_code
            if response.status_code == 200:
                return response

            text = (await response.aread()).decode("utf-8", "replace")
            await response.aclose()

            if response.status_code in (401, 403):
                if attempt < 1:
                    attempt += 1
                    await self._refresh(rotate=True)
                    continue
                raise AuthError(
                    f"HTTP {response.status_code} from the generation endpoint; the "
                    "session is no longer accepted. Re-copy cookies from a logged-in "
                    "browser. Upstream said: " + text[:300]
                )

            if response.status_code == 400:
                if attempt < 1:
                    attempt += 1
                    await self._refresh(rotate=False)
                    continue
                raise UpstreamError(
                    "HTTP 400: the request body was rejected. The payload layout "
                    "may have moved; run `raw` for the exact body. Upstream said: "
                    + text[:300],
                    status=400,
                    body=text,
                )

            if response.status_code == 429:
                raise RateLimited(
                    "upstream rate limit (HTTP 429)",
                    retry_after=_retry_after(response),
                    status=429,
                    body=text,
                )

            if response.status_code >= 500 and attempt < 1:
                attempt += 1
                await asyncio.sleep(0.6)
                continue

            raise UpstreamError(
                f"HTTP {response.status_code} from the generation endpoint",
                status=response.status_code,
                body=text,
            )

    # ------------------------------------------------------------------- API

    async def generate(self, prompt: str, chat: ChatRef | None = None) -> Reply:
        response = await self._open_stream(prompt, chat)
        try:
            self.last_body = (await response.aread()).decode("utf-8", "replace")
        finally:
            await response.aclose()

        reply = parse_reply(self.last_body)
        reply.status = self.last_status
        self.last_reply = reply
        return reply

    async def astream(self, prompt: str, chat: ChatRef | None = None) -> AsyncIterator[str]:
        response = await self._open_stream(prompt, chat)
        collected: list[str] = []
        previous = ""
        try:
            async for line in response.aiter_lines():
                collected.append(line)
                if not line.startswith("data:"):
                    continue
                payload = line[5:].strip()
                if not payload or payload == "[DONE]":
                    continue
                try:
                    event = json.loads(payload)
                except json.JSONDecodeError:
                    continue
                if not isinstance(event, dict):
                    continue

                digest = parse_event(event)
                if digest["error"]:
                    raise UpstreamError(
                        digest["error"],
                        status=self.last_status,
                        body="\n".join(collected),
                    )

                text = digest["text"]
                if not text or text == previous:
                    continue
                delta = text[len(previous):] if text.startswith(previous) else text
                previous = text
                if delta:
                    yield delta
        finally:
            await response.aclose()

        self.last_body = "\n".join(collected)
        try:
            reply = parse_reply(self.last_body)
        except (ParseError, UpstreamError):
            reply = Reply(text=previous) if previous else None
        if reply is not None:
            reply.status = self.last_status
        self.last_reply = reply

    async def raw(self, prompt: str, chat: ChatRef | None = None) -> str:
        """Return the undecoded response body, for debugging the wire format."""
        response = await self._open_stream(prompt, chat)
        try:
            self.last_body = (await response.aread()).decode("utf-8", "replace")
        finally:
            await response.aclose()
        return self.last_body
