#!/usr/bin/env python3
"""Offline tests for the request knobs and the response contract. No network."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from gemini_scraper import envelope, modes  # noqa: E402
from gemini_scraper.models import ChatRef, Reply  # noqa: E402
from gemini_scraper.parser import (  # noqa: E402
    THINK_CLOSE,
    THINK_OPEN,
    ThinkingSplitter,
    estimate_tokens,
    split_thinking,
)


class ToolParsingTests(unittest.TestCase):
    def test_comma_string(self):
        self.assertEqual(modes.parse_tools("search, image"), ["search", "image"])

    def test_aliases_and_order(self):
        self.assertEqual(
            modes.parse_tools("research, IMG, web"),
            ["deepsearch", "image", "search"],
        )

    def test_duplicates_collapse_and_blanks_drop(self):
        self.assertEqual(modes.parse_tools("search,,search , image"), ["search", "image"])

    def test_none_is_empty(self):
        self.assertEqual(modes.parse_tools(None), [])

    def test_unknown_raises_with_the_valid_list(self):
        with self.assertRaises(modes.ToolError) as caught:
            modes.parse_tools("search, telepathy")
        self.assertIn("telepathy", str(caught.exception))
        self.assertIn("deepsearch", str(caught.exception))

    def test_music_is_not_a_tool(self):
        # Removed 2026-11-26: the build returns text for music, never audio.
        # A knob that cannot produce its artefact must stay rejected.
        for value in ("music", "audio", "song", "sound"):
            with self.assertRaises(modes.ToolError):
                modes.parse_tools(value)
        self.assertNotIn("music", modes.TOOLS)

    def test_bool_spellings(self):
        for value in ("1", "true", "YES", "on", True):
            self.assertTrue(modes.parse_bool(value), value)
        for value in ("0", "false", "no", "off", False):
            self.assertFalse(modes.parse_bool(value), value)
        self.assertFalse(modes.parse_bool(None))

    def test_bool_rejects_nonsense(self):
        with self.assertRaises(modes.ToolError):
            modes.parse_bool("probably")


class PromptCompositionTests(unittest.TestCase):
    def test_bare_ask_is_untouched(self):
        prompt, injected = modes.build_prompt("hello")
        self.assertEqual(prompt, "hello")
        self.assertEqual(injected, [])

    def test_system_goes_first_and_ask_last(self):
        prompt, injected = modes.build_prompt("hello", system="be terse")
        self.assertTrue(prompt.startswith(modes.PREAMBLE_HEADER))
        self.assertLess(prompt.index("be terse"), prompt.index("hello"))
        self.assertIn("User message:", prompt)
        self.assertEqual(len(injected), 1)

    def test_tools_and_think_add_one_line_each(self):
        prompt, injected = modes.build_prompt("draw a cat", tools=["image", "search"], think=True)
        self.assertEqual(len(injected), 3)
        self.assertIn("image generation", prompt)
        self.assertIn("web search", prompt)
        self.assertIn("thinking", prompt)

    def test_think_directive_never_quotes_the_tags(self):
        # The model echoes what it reads; literal tags in the preamble come back
        # as tag-shaped text inside the reasoning and break the split.
        self.assertNotIn(THINK_OPEN, modes.THINK_DIRECTIVE)
        self.assertNotIn(THINK_CLOSE, modes.THINK_DIRECTIVE)

    def test_empty_ask_refuses(self):
        with self.assertRaises(modes.ToolError):
            modes.build_prompt("   ")


class SplitTests(unittest.TestCase):
    def test_plain_text_is_all_answer(self):
        self.assertEqual(split_thinking("just this"), ("just this", ""))

    def test_tags_split(self):
        answer, reasoning = split_thinking(f"{THINK_OPEN}\nthink\n{THINK_CLOSE}\n\nfinal")
        self.assertEqual(answer, "final")
        self.assertEqual(reasoning, "think")

    def test_echoed_tags_do_not_eat_the_answer(self):
        raw = (
            f"{THINK_OPEN}\nfirst note, then I write {THINK_OPEN} and {THINK_CLOSE} around it\n"
            f"{THINK_CLOSE}\n\nthe real answer"
        )
        answer, reasoning = split_thinking(raw)
        self.assertEqual(answer, "the real answer")
        self.assertIn("first note", reasoning)

    def test_stray_closing_tag_is_stripped_from_the_answer(self):
        answer, _ = split_thinking("plain answer with a stray </thinking> in it")
        self.assertNotIn(THINK_CLOSE, answer)

    def test_unclosed_block_still_returns_reasoning(self):
        answer, reasoning = split_thinking(f"{THINK_OPEN}\nhalf a thought")
        self.assertEqual(answer, "")
        self.assertEqual(reasoning, "half a thought")

    def test_streaming_matches_buffered_split(self):
        raw = f"{THINK_OPEN}\nstep one\nstep two\n{THINK_CLOSE}\n\n42"
        splitter = ThinkingSplitter()
        thinking, output = [], []
        for char in raw:  # worst case: one character per frame
            for kind, text in splitter.feed(char):
                (thinking if kind == "thinking" else output).append(text)
        for kind, text in splitter.flush():
            (thinking if kind == "thinking" else output).append(text)

        answer, reasoning = split_thinking(raw)
        self.assertEqual("".join(output).strip(), answer)
        self.assertEqual("".join(thinking).strip(), reasoning)

    def test_streaming_drops_repeated_close_tag(self):
        splitter = ThinkingSplitter()
        out = []
        for delta in (f"{THINK_OPEN}\nhmm\n{THINK_CLOSE}\n\nanswer", f" {THINK_CLOSE} tail"):
            for kind, text in splitter.feed(delta):
                out.append((kind, text))
        for kind, text in splitter.flush():
            out.append((kind, text))
        answer = "".join(text for kind, text in out if kind == "output")
        self.assertNotIn(THINK_CLOSE, answer)
        self.assertIn("tail", answer)

    def test_token_estimate_is_positive_and_zero_for_empty(self):
        self.assertEqual(estimate_tokens(""), 0)
        self.assertGreater(estimate_tokens("hello world " * 10), 0)


class EnvelopeTests(unittest.TestCase):
    def test_shape_and_keys(self):
        reply = Reply(
            text=f"{THINK_OPEN}\nreasoning\n{THINK_CLOSE}\n\nHi! how can i help you today?",
            chat=ChatRef(cid="c_123", rid="r_456"),
        )
        payload = envelope.build(reply, "Hi", reply.chat.cid)
        self.assertEqual(
            list(payload),
            ["user", "thinking", "output", "tokens", "conversationId"],
        )
        self.assertEqual(payload["user"], "Hi")
        self.assertEqual(payload["output"], "Hi! how can i help you today?")
        self.assertEqual(payload["conversationId"], "c_123")
        self.assertTrue(payload["thinking"]["status"])
        self.assertEqual(payload["thinking"]["data"]["thought_process"], "reasoning")
        self.assertIsInstance(payload["tokens"], int)
        self.assertGreater(payload["tokens"], 0)

    def test_no_thinking_reports_false_and_empty_data(self):
        payload = envelope.build(Reply(text="plain"), "plain", "c_1")
        self.assertFalse(payload["thinking"]["status"])
        self.assertEqual(payload["thinking"]["data"], {})

    def test_upstream_thoughts_win_over_tags(self):
        reply = Reply(text="answer only", thoughts="native thoughts")
        payload = envelope.build(reply, "q", "c_1")
        self.assertTrue(payload["thinking"]["status"])
        self.assertEqual(payload["thinking"]["data"]["thought_process"], "native thoughts")

    def test_images_append_markdown_links(self):
        reply = Reply(text="here it is", images=["https://lh3.example/x.png"])
        payload = envelope.build(reply, "draw", "c_1")
        self.assertTrue(payload["output"].endswith("![](https://lh3.example/x.png)"))


if __name__ == "__main__":
    unittest.main(verbosity=2)
