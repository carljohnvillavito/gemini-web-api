"""Prompt-level tool calls for OpenAI-compatible clients.

The upstream is a web chat with no function-calling API, so a coding agent
that sends ``tools[]`` gets prose back and stalls. These tests pin the bridge
that renders schemas into the prompt and parses the fenced reply back into
real ``tool_calls``.
"""

from __future__ import annotations

import json
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

# Import order matters: the gate reads the environment, so a hosted flag left
# over from another suite would turn these requests into 401s.
for _flag in ("VERCEL", "AWS_LAMBDA_FUNCTION_NAME", "GEMINI_HOSTED", "GEMINI_API_KEY"):
    os.environ.pop(_flag, None)

from starlette.testclient import TestClient  # noqa: E402

from gemini_scraper import server  # noqa: E402
from gemini_scraper.models import ChatRef, Reply  # noqa: E402


TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "read_file",
            "description": "Read a file from disk.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "bash",
            "description": "Run a shell command.",
            "parameters": {"type": "object", "properties": {"command": {"type": "string"}}},
        },
    },
]


class FakeClient:
    """Stands in for the upstream session; replays canned replies."""

    def __init__(self, *texts: str) -> None:
        self.texts = list(texts)
        self.prompts: list[str] = []
        self.last_reply: Reply | None = None

    async def generate(self, prompt, chat=None):
        self.prompts.append(prompt)
        text = self.texts.pop(0) if self.texts else ""
        self.last_reply = Reply(text=text, chat=ChatRef("c_test", "r_test"))
        return self.last_reply

    async def astream(self, prompt, chat=None):
        self.prompts.append(prompt)
        text = self.texts.pop(0) if self.texts else ""
        for index in range(0, len(text), 8):
            yield text[index:index + 8]
        self.last_reply = Reply(text=text, chat=ChatRef("c_test", "r_test"))


def _post(body: dict, fake: FakeClient):
    with patch.object(server.engine, "get", new=AsyncMock(return_value=fake)):
        with TestClient(server.app) as client:
            return client.post("/v1/chat/completions", json=body)


class ToolSpecTests(unittest.TestCase):
    def test_openai_shape_and_flat_shape_both_normalise(self):
        specs = server._tool_specs(
            TOOLS + [{"name": "grep", "description": "search", "parameters": {"type": "object"}}]
        )
        self.assertEqual([s["name"] for s in specs], ["read_file", "bash", "grep"])
        self.assertEqual(specs[0]["parameters"]["required"], ["path"])
        self.assertEqual(specs[2]["description"], "search")

    def test_nameless_entries_are_dropped_not_trusted(self):
        self.assertEqual(server._tool_specs([{"type": "function", "function": {}}, "junk"]), [])
        self.assertEqual(server._tool_specs(None), [])


class TranscriptTests(unittest.TestCase):
    def test_tool_results_and_assistant_calls_keep_their_labels(self):
        prompt = server.agent_messages_to_prompt(
            [
                {"role": "system", "content": "be terse"},
                {"role": "user", "content": "list the dir"},
                {
                    "role": "assistant",
                    "content": None,
                    "tool_calls": [
                        {
                            "id": "call_1",
                            "type": "function",
                            "function": {"name": "bash", "arguments": '{"command":"ls"}'},
                        }
                    ],
                },
                {"role": "tool", "name": "bash", "content": "a.py\nb.py"},
                {"role": "assistant", "content": "two files"},
            ]
        )
        self.assertIn("System: be terse", prompt)
        self.assertIn("User: list the dir", prompt)
        self.assertIn('Assistant called: bash({"command":"ls"})', prompt)
        self.assertIn("Tool result (bash): a.py\nb.py", prompt)
        self.assertIn("Assistant: two files", prompt)


class ParseTests(unittest.TestCase):
    def setUp(self):
        self.names = {"read_file", "bash"}

    def test_fenced_call(self):
        calls, attempted = server._extract_calls(
            'sure\n```json\n{"tool": "read_file", "arguments": {"path": "a.py"}}\n```', self.names
        )
        self.assertEqual(calls, [("read_file", {"path": "a.py"})])
        self.assertTrue(attempted)

    def test_bare_object_without_fence(self):
        calls, _ = server._extract_calls(
            '{"tool": "bash", "arguments": {"command": "ls"}}', self.names
        )
        self.assertEqual(calls, [("bash", {"command": "ls"})])

    def test_parallel_array_and_stringified_arguments(self):
        text = (
            "```json\n["
            '{"tool": "bash", "arguments": "{\\"command\\": \\"ls\\"}"},'
            '{"tool": "read_file", "arguments": {"path": "b.py"}}'
            "]\n```"
        )
        calls, _ = server._extract_calls(text, self.names)
        self.assertEqual(calls, [("bash", {"command": "ls"}), ("read_file", {"path": "b.py"})])

    def test_unknown_tool_is_an_attempt_but_not_a_call(self):
        calls, attempted = server._extract_calls(
            '```json\n{"tool": "delete_everything", "arguments": {}}\n```', self.names
        )
        self.assertEqual(calls, [])
        self.assertTrue(attempted)

    def test_plain_prose_is_not_an_attempt(self):
        calls, attempted = server._extract_calls(
            "Here is how you read a file: open it and call .read().", self.names
        )
        self.assertEqual(calls, [])
        self.assertFalse(attempted)

    def test_json_that_is_not_a_call_is_left_alone(self):
        calls, attempted = server._extract_calls('```json\n{"answer": 42}\n```', self.names)
        self.assertEqual(calls, [])
        self.assertFalse(attempted)


class RouteTests(unittest.TestCase):
    def test_tool_call_becomes_openai_tool_calls(self):
        fake = FakeClient('```json\n{"tool": "read_file", "arguments": {"path": "a.py"}}\n```')
        response = _post(
            {
                "model": "gemini-web",
                "messages": [{"role": "user", "content": "read a.py"}],
                "tools": TOOLS,
            },
            fake,
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        choice = body["choices"][0]
        self.assertEqual(choice["finish_reason"], "tool_calls")
        self.assertIsNone(choice["message"]["content"])
        call = choice["message"]["tool_calls"][0]
        self.assertEqual(call["type"], "function")
        self.assertEqual(call["function"]["name"], "read_file")
        self.assertEqual(json.loads(call["function"]["arguments"]), {"path": "a.py"})
        self.assertTrue(call["id"].startswith("call_"))

    def test_prose_reply_passes_through_as_content(self):
        fake = FakeClient("Nothing to run; the file already exists.")
        response = _post(
            {
                "messages": [{"role": "user", "content": "do you need a tool?"}],
                "tools": TOOLS,
            },
            fake,
        )
        body = response.json()
        self.assertEqual(body["choices"][0]["finish_reason"], "stop")
        self.assertEqual(
            body["choices"][0]["message"]["content"], "Nothing to run; the file already exists."
        )
        self.assertNotIn("tool_calls", body["choices"][0]["message"])

    def test_schemas_reach_the_prompt_and_plain_calls_do_not(self):
        fake = FakeClient("ok")
        _post(
            {
                "messages": [{"role": "user", "content": "hi"}],
                "tools": TOOLS,
            },
            fake,
        )
        self.assertIn("read_file", fake.prompts[0])
        self.assertIn('"required":["path"]', fake.prompts[0])

        plain = FakeClient("ok")
        _post({"messages": [{"role": "user", "content": "hi"}]}, plain)
        self.assertNotIn("You can call tools", plain.prompts[0])
        self.assertEqual(plain.prompts[0], "hi")

    def test_tool_choice_none_disables_the_bridge(self):
        fake = FakeClient("just talking")
        _post(
            {
                "messages": [{"role": "user", "content": "hi"}],
                "tools": TOOLS,
                "tool_choice": "none",
            },
            fake,
        )
        self.assertNotIn("You can call tools", fake.prompts[0])

    def test_one_repair_round_trip_on_a_malformed_call(self):
        fake = FakeClient(
            '```json\n{"tool": "rm_rf", "arguments": {}}\n```',
            '```json\n{"tool": "bash", "arguments": {"command": "ls"}}\n```',
        )
        response = _post(
            {
                "messages": [{"role": "user", "content": "list files"}],
                "tools": TOOLS,
            },
            fake,
        )
        body = response.json()
        self.assertEqual(len(fake.prompts), 2)
        self.assertIn("did not contain a valid tool call", fake.prompts[1])
        self.assertEqual(
            body["choices"][0]["message"]["tool_calls"][0]["function"]["name"], "bash"
        )

    def test_repair_is_bounded_to_one_attempt(self):
        fake = FakeClient("```json\n{\"tool\": \"nope\"}\n```", "still prose")
        response = _post(
            {"messages": [{"role": "user", "content": "x"}], "tools": TOOLS},
            fake,
        )
        self.assertEqual(len(fake.prompts), 2)
        self.assertEqual(response.json()["choices"][0]["finish_reason"], "stop")

    def test_stream_emits_a_tool_call_delta_then_finishes(self):
        fake = FakeClient('```json\n{"tool": "bash", "arguments": {"command": "ls"}}\n```')
        response = _post(
            {
                "messages": [{"role": "user", "content": "list"}],
                "tools": TOOLS,
                "stream": True,
            },
            fake,
        )
        lines = [
            json.loads(line[len("data: "):])
            for line in response.text.splitlines()
            if line.startswith("data: {")
        ]
        deltas = [chunk["choices"][0]["delta"] for chunk in lines]
        finishes = [chunk["choices"][0]["finish_reason"] for chunk in lines]
        self.assertEqual(deltas[0]["role"], "assistant")
        self.assertEqual(deltas[1]["tool_calls"][0]["function"]["name"], "bash")
        self.assertIn("tool_calls", finishes)
        self.assertIn("data: [DONE]", response.text)

    def test_stream_text_reply_is_chunked_and_stops(self):
        fake = FakeClient("line one\n\nline two")
        response = _post(
            {"messages": [{"role": "user", "content": "x"}], "tools": TOOLS, "stream": True},
            fake,
        )
        text = "".join(
            json.loads(line[len("data: "):])["choices"][0]["delta"].get("content", "")
            for line in response.text.splitlines()
            if line.startswith("data: {")
        )
        self.assertEqual(text, "line one\n\nline two\n\n")


class StreamFrameTests(unittest.TestCase):
    def test_agent_stream_frames_are_all_chunks(self):
        fake = FakeClient('```json\n{"tool": "bash", "arguments": {"command": "ls"}}\n```')
        response = _post(
            {"messages": [{"role": "user", "content": "list"}], "tools": TOOLS, "stream": True},
            fake,
        )
        frames = [
            json.loads(line[len("data: "):])
            for line in response.text.splitlines()
            if line.startswith("data: {")
        ]
        self.assertTrue(frames)
        for frame in frames:
            # A frame without "choices" is not a chunk and strict OpenAI
            # clients abort the stream on it.
            self.assertIn("choices", frame)
            self.assertEqual(frame["object"], "chat.completion.chunk")
        self.assertEqual(frames[-1]["choices"][0]["finish_reason"], "tool_calls")
        self.assertEqual(frames[-1]["conversation_id"], "c_test")

    def test_plain_stream_frames_are_all_chunks(self):
        fake = FakeClient("hello there")
        response = _post({"messages": [{"role": "user", "content": "hi"}], "stream": True}, fake)
        frames = [
            json.loads(line[len("data: "):])
            for line in response.text.splitlines()
            if line.startswith("data: {")
        ]
        self.assertTrue(frames)
        for frame in frames:
            self.assertIn("choices", frame)
        self.assertEqual(frames[-1]["choices"][0]["finish_reason"], "stop")
        self.assertEqual(frames[-1]["conversation_id"], "c_test")
        text = "".join(f["choices"][0]["delta"].get("content", "") for f in frames)
        self.assertEqual(text, "hello there")


class StreamSplitTests(unittest.TestCase):
    def test_empty_text_yields_nothing(self):
        self.assertEqual(server._split_for_stream(""), [])

    def test_long_paragraph_is_cut_on_a_word_boundary(self):
        pieces = server._split_for_stream("word " * 200, size=50)
        self.assertGreater(len(pieces), 1)
        for piece in pieces[:-1]:
            self.assertLessEqual(len(piece), 50)


if __name__ == "__main__":
    unittest.main()
