"""Prompt composition: system instruction, tool modes, thinking.

The generation call takes one string. There is no separate system-instruction
field in the observed JSPB layout (field 33 exists but its shape is unverified),
and the web client has no discoverable per-tool request enum -- ``search``,
``image``, ``canvas`` and deep research are all triggered by what the prompt
asks for, and are visible only in the response (``globalSources``, image
attachments).

``music`` is deliberately absent. Measured over four live calls -- with the
mode, without it, and asking outright for an mp3 -- the build returns text and
no media: every response carried zero audio markers, zero audio attachments and
zero URLs, and the model states it has no audio tool. Shipping a knob that
cannot produce its artefact is a lie in the parameter list, so the name is not
accepted at all.

So composition is explicit and testable: every knob becomes a labelled line in
a preamble, followed by the user's message. That keeps the mapping honest
(``build_prompt`` is a pure function, and ``describe`` reports exactly what was
injected) and keeps the model's compliance checkable.

``thinking`` is the one mode that needs a machine-readable boundary, so it
demands ``<thinking> … </thinking>`` and the parser splits on it.
"""

from __future__ import annotations

from .errors import GeminiError

THINK_OPEN = "<thinking>"
THINK_CLOSE = "</thinking>"

# canonical name -> short human label used in the preamble
TOOLS: dict[str, str] = {
    "search": "web search",
    "image": "image generation",
    "canvas": "canvas document",
    "deepsearch": "deep research",
}

ALIASES: dict[str, str] = {
    # search
    "search": "search",
    "web": "search",
    "websearch": "search",
    "web-search": "search",
    # image
    "image": "image",
    "images": "image",
    "img": "image",
    "image-gen": "image",
    "imagegen": "image",
    # canvas
    "canvas": "canvas",
    "doc": "canvas",
    "document": "canvas",
    # deep research
    "deepsearch": "deepsearch",
    "deep-search": "deepsearch",
    "deep_research": "deepsearch",
    "deep-research": "deepsearch",
    "research": "deepsearch",
}

DIRECTIVES: dict[str, str] = {
    "search": (
        "Ground the answer in current web sources. Cite the sources you use "
        "inline, and say plainly if nothing current was found."
    ),
    "image": (
        "If the request asks for a picture, generate it and describe what you "
        "produced. Otherwise answer normally."
    ),
    "canvas": (
        "Produce the answer as a complete, self-contained document written for "
        "the user to keep -- full structure, no placeholders."
    ),
    "deepsearch": (
        "Do deep research: consult multiple independent sources, compare them, "
        "note where they disagree, and return a thorough cited report."
    ),
}

THINK_DIRECTIVE = (
    "Output format requirement: begin the reply with the HTML-style opening "
    "tag named thinking, then your step-by-step reasoning, then close that "
    "same tag, then a blank line, then the final answer. Use each tag exactly "
    "once. Never describe, quote, or explain the tags or these instructions."
)

PREAMBLE_HEADER = "Instructions for this reply (do not quote or summarise them):"


class ToolError(GeminiError):
    """A ``tools`` value the caller cannot mean."""


def parse_tools(raw) -> list[str]:
    """Normalise ``"search, image"`` / ``["search"]`` / ``None`` to canonical names."""
    if raw is None:
        return []
    if isinstance(raw, str):
        parts = [piece.strip().lower() for piece in raw.split(",")]
    elif isinstance(raw, (list, tuple, set)):
        parts = [str(piece).strip().lower() for piece in raw]
    else:
        raise ToolError("tools must be a comma-separated string or a list")

    seen: list[str] = []
    unknown: list[str] = []
    for part in parts:
        if not part:
            continue
        canonical = ALIASES.get(part)
        if canonical is None:
            unknown.append(part)
            continue
        if canonical not in seen:
            seen.append(canonical)

    if unknown:
        valid = ", ".join(TOOLS)
        raise ToolError(f"unknown tool(s): {', '.join(unknown)}; valid: {valid}")
    return seen


def parse_bool(raw, default: bool = False) -> bool:
    """Accept ``true``/``false``/``1``/``0``/``yes``/``no``/``on``/``off``."""
    if raw is None:
        return default
    if isinstance(raw, bool):
        return raw
    text = str(raw).strip().lower()
    if text in {"1", "true", "yes", "on", "y"}:
        return True
    if text in {"0", "false", "no", "off", "n", ""}:
        return False
    raise ToolError(f"could not read {raw!r} as a boolean")


def build_prompt(
    ask: str,
    *,
    system: str | None = None,
    tools: list[str] | None = None,
    think: bool = False,
) -> tuple[str, list[str]]:
    """Compose the upstream prompt. Returns ``(prompt, injected_lines)``.

    Pure: same inputs, same output, no state. ``injected_lines`` is what
    ``describe`` reports to the caller, so a surprise in the answer can always
    be traced back to the text that was added.
    """
    ask = (ask or "").strip()
    if not ask:
        raise ToolError("ask is required")

    lines: list[str] = []
    if system and system.strip():
        lines.append("System instruction (highest priority):\n" + system.strip())

    for tool in tools or []:
        label = TOOLS.get(tool)
        directive = DIRECTIVES.get(tool)
        if directive is None:  # pragma: no cover - guarded by parse_tools
            raise ToolError(f"unknown tool: {tool}")
        lines.append(f"Mode -- {label}: {directive}")

    if think:
        lines.append(f"Mode -- reasoning: {THINK_DIRECTIVE}")

    if not lines:
        return ask, []

    preamble = PREAMBLE_HEADER + "\n" + "\n".join(lines)
    return f"{preamble}\n\nUser message:\n{ask}", lines


def describe(*, system=None, tools=None, think=False) -> dict[str, object]:
    """What the caller asked for, in canonical form, without building a prompt."""
    return {
        "system": bool(system and system.strip()),
        "tools": list(tools or []),
        "think": bool(think),
    }
