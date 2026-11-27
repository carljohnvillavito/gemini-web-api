"""Request body builders for the ESF ``conversations:streamGenerate`` call.

The body is a JSPB "Fava" array -- protobuf field numbers expressed as list
positions, with no field names. The shape the web client sends today::

    [
      ["<prompt>"],                 # 1  query (UserQuery.text)
      ["en"],                       # 2  interface_locale (Locale.language_code)
      ["c_...", "r_..."]            # 3  identifiers (conversationId, requestId)
    ]

Element 3 is only present when continuing an existing conversation; for the
first turn the server mints both ids and returns them in every event's
``identifiers`` object. ``GEMINI_PAYLOAD_SHAPE=minimal`` drops the locale for
accounts whose interface language is unset and rejects the Locale message.
"""

from __future__ import annotations

import json

from .constants import LOCALE, PAYLOAD_SHAPE

DEFAULT_SHAPE = "default"


def resolve_shape(shape: str | None = None) -> str:
    return (shape or PAYLOAD_SHAPE or DEFAULT_SHAPE).strip().lower()


def build_inner(
    prompt: str,
    chat_ref=None,
    shape: str | None = None,
    locale: str | None = None,
) -> list:
    body: list = [[prompt]]

    if resolve_shape(shape) != "minimal":
        body.append([locale or LOCALE])

    if chat_ref is not None:
        while len(body) < 2:
            body.append(None)
        body.append([chat_ref.cid, chat_ref.rid])

    return body


def build_body(
    prompt: str,
    chat_ref=None,
    shape: str | None = None,
    locale: str | None = None,
) -> str:
    """Serialize the request body exactly as the client does (no spaces)."""
    return json.dumps(
        build_inner(prompt, chat_ref, shape, locale),
        separators=(",", ":"),
        ensure_ascii=False,
    )


def debug_dump(
    prompt: str,
    chat_ref=None,
    shape: str | None = None,
    locale: str | None = None,
) -> dict[str, object]:
    body = build_body(prompt, chat_ref, shape, locale)
    return {
        "shape": resolve_shape(shape),
        "locale": locale or LOCALE,
        "content_type": "application/json+protobuf",
        "body": body,
        "body_decoded": json.loads(body),
    }
