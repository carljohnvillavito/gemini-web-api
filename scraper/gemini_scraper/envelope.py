"""The response contract.

Every generation surface returns this shape, whether it came over HTTP, the
CLI, or the REPL::

    {
      "user": "Hi",
      "thinking": {"status": true, "data": {"thought_process": "..."}},
      "output": "Hi! how can i help you today?",
      "tokens": 12,
      "conversationId": "c_..."
    }

``tokens`` is an estimate -- the stream carries no usage metadata -- and
``thinking.status`` is a fact about what came back, not an echo of the request:
it is ``true`` only when reasoning text was actually recovered.
"""

from __future__ import annotations

from .models import Reply
from .parser import estimate_tokens, split_thinking


def build(reply: Reply, ask: str, conversation_id: str | None = None) -> dict:
    answer, tagged = split_thinking(reply.text or "")
    thoughts = (getattr(reply, "thoughts", "") or tagged).strip()

    if reply.images:
        markers = "\n".join(f"![]({url})" for url in reply.images)
        answer = f"{answer}\n\n{markers}".strip()

    return {
        "user": ask,
        "thinking": {
            "status": bool(thoughts),
            "data": {"thought_process": thoughts} if thoughts else {},
        },
        "output": answer,
        "tokens": estimate_tokens(answer + thoughts),
        "conversationId": conversation_id,
    }
