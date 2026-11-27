"""Regenerate test/fixtures/stream_sse.txt.

The fixture mimics the real ``conversations:streamGenerate`` SSE stream: three
answer snapshots (partial, partial, complete), a title event, a history event
and a disconnect frame. Ids are synthetic; no network involved.
"""

from __future__ import annotations

import json
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "test" / "fixtures" / "stream_sse.txt"

CID = "c_1a2b3c4d5e6f7a8b"
RID = "r_1a2b3c4d5e6f7a8b"
RCID = "rc_1a2b3c4d5e6f7a8b"

PARTIAL = "Hello from the **web** build."
CODE = PARTIAL + "\n\n```python\nprint(1)\n```"
DONE = CODE + "\n\nDone."


def event(payload: dict) -> str:
    return "data: " + json.dumps(payload, separators=(",", ":")) + "\n\n"


def answer(text: str, *, state: str, final: bool) -> dict:
    return {
        "identifiers": {"conversationId": CID, "requestId": RID},
        "modelResponses": [
            {
                "responseId": RCID,
                "textResponse": {"text": text},
                "completeness": {"state": state},
                "detectedLanguage": "en",
            }
        ],
        "isFinalResponse": final,
        "usedTokenStreaming": True,
    }


def build() -> str:
    return "".join(
        [
            event(answer(PARTIAL, state="STATE_PARTIAL", final=False)),
            event(answer(CODE, state="STATE_PARTIAL", final=False)),
            event(answer(DONE, state="STATE_COMPLETE", final=True)),
            event({"identifiers": {"conversationId": CID, "requestId": RID}, "titleResponse": {"title": "Greeting"}}),
            event(
                {
                    "identifiers": {"conversationId": CID, "requestId": RID},
                    "historyVersion": "AwAAAAAAAAAQANM7mBjXKZT5CXrkIBo",
                }
            ),
            event(
                {
                    "identifiers": {"conversationId": CID, "requestId": RID},
                    "conversationContinuationIdentifiers": {"conversationId": CID, "sessionContinuationToken": ""},
                    "disconnectResponse": {},
                }
            ),
        ]
    )


if __name__ == "__main__":
    OUT.write_text(build(), encoding="utf-8")
    print(f"wrote {OUT} ({OUT.stat().st_size} bytes)")
