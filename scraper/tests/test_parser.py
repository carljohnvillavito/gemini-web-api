#!/usr/bin/env python3
"""Offline tests for the parser, payloads and cookie handling. No network."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from gemini_scraper import payloads  # noqa: E402
from gemini_scraper.auth import CookieJar, extract_tokens, parse_cookies, sapisid_hash  # noqa: E402
from gemini_scraper.errors import AuthError, ParseError, UpstreamError  # noqa: E402
from gemini_scraper.models import ChatRef  # noqa: E402
from gemini_scraper.parser import iter_events, parse_reply, probe  # noqa: E402

FIXTURE = Path(__file__).resolve().parent.parent.parent / "test" / "fixtures" / "stream_sse.txt"


class ParserTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.body = FIXTURE.read_text(encoding="utf-8")

    def test_events_decode(self):
        events = list(iter_events(self.body))
        self.assertEqual(len(events), 6)
        self.assertTrue(all(isinstance(event, dict) for event in events))

    def test_candidate_text(self):
        reply = parse_reply(self.body)
        self.assertIn("Hello from the **web** build.", reply.text)
        self.assertIn("```python", reply.text)
        self.assertIn("Done.", reply.text)
        self.assertEqual(len(reply.candidates), 1)
        self.assertEqual(reply.candidates[0].rcid, "rc_1a2b3c4d5e6f7a8b")

    def test_chat_ref(self):
        reply = parse_reply(self.body)
        self.assertIsNotNone(reply.chat)
        self.assertEqual(reply.chat.cid, "c_1a2b3c4d5e6f7a8b")
        self.assertEqual(reply.chat.rid, "r_1a2b3c4d5e6f7a8b")
        self.assertEqual(reply.chat.rcid, "rc_1a2b3c4d5e6f7a8b")

    def test_title_and_final(self):
        reply = parse_reply(self.body)
        self.assertEqual(reply.title, "Greeting")
        self.assertTrue(reply.is_final)

    def test_last_snapshot_wins(self):
        """Every event carries a full snapshot; the last one is the answer."""
        reply = parse_reply(self.body)
        self.assertEqual(reply.text.count("Hello from"), 1)
        self.assertTrue(reply.text.endswith("Done."))

    def test_empty_body_raises_upstream(self):
        with self.assertRaises(UpstreamError):
            parse_reply("")

    def test_json_error_object(self):
        body = '{"error":{"code":400,"message":"Invalid value at \'query\'"}}'
        with self.assertRaises(UpstreamError) as ctx:
            parse_reply(body)
        self.assertIn("Invalid value", str(ctx.exception))

    def test_array_error_frame(self):
        body = "data: [13,\"Internal error encountered.\"]\n\n"
        with self.assertRaises(UpstreamError) as ctx:
            parse_reply(body)
        self.assertIn("Internal error encountered", str(ctx.exception))

    def test_probe_digest(self):
        digest = probe(self.body)
        self.assertTrue(digest["ok"])
        self.assertEqual(digest["chat"], ["c_1a2b3c4d5e6f7a8b", "r_1a2b3c4d5e6f7a8b"])
        self.assertEqual(digest["title"], "Greeting")


class CookieTests(unittest.TestCase):
    def test_header_string(self):
        jar = parse_cookies("__Secure-1PSID=abc; SAPISID=def; NID=1")
        self.assertEqual(jar["__Secure-1PSID"], "abc")
        self.assertEqual(jar["NID"], "1")

    def test_json_object(self):
        jar = parse_cookies('{"__Secure-1PSID": "abc"}')
        self.assertEqual(jar["__Secure-1PSID"], "abc")

    def test_json_array_extension_export(self):
        raw = json.dumps(
            [
                {"name": "__Secure-1PSID", "value": "abc", "domain": ".google.com"},
                {"name": "SAPISID", "value": "def", "domain": ".google.com"},
            ]
        )
        jar = parse_cookies(raw)
        self.assertEqual(jar["__Secure-1PSID"], "abc")
        self.assertEqual(jar["SAPISID"], "def")

    def test_netscape(self):
        line = ".google.com\tTRUE\t/\tTRUE\t0\t__Secure-1PSID\tabc"
        jar = parse_cookies(f"# Netscape HTTP Cookie File\n{line}")
        self.assertEqual(jar["__Secure-1PSID"], "abc")

    def test_missing_required_cookie(self):
        with self.assertRaises(AuthError):
            CookieJar({"NID": "1"})

    def test_set_cookie_absorb(self):
        jar = CookieJar({"__Secure-1PSID": "abc"})
        dirty = jar.absorb_set_cookie(["__Secure-1PSIDTS=new; Path=/; Secure; HttpOnly"])
        self.assertTrue(dirty)
        self.assertEqual(jar.get("__Secure-1PSIDTS"), "new")

    def test_sapisid_hash_shape(self):
        jar = CookieJar({"__Secure-1PSID": "abc", "SAPISID": "sid"})
        header = sapisid_hash(jar)
        self.assertTrue(header.startswith("SAPISIDHASH "))
        stamp, digest = header.split(" ", 1)[1].split("_", 1)
        self.assertTrue(stamp.isdigit())
        self.assertEqual(len(digest), 40)

    def test_sapisid_hash_requires_signer(self):
        jar = CookieJar({"__Secure-1PSID": "abc"})
        with self.assertRaises(AuthError):
            sapisid_hash(jar)


class TokenTests(unittest.TestCase):
    def test_extract(self):
        html = (
            'foo{"SNlM0e":"AT-TOKEN","cfb2h":"boq_assistant-bard-web-server_20260101",'
            '"FdrFJe":"-1234567890","d2zJAe":"AIzaTESTKEY",'
            '"GK6dn":"https://geminiweb-pa.clients6.google.com"}'
        )
        tokens = extract_tokens(html)
        self.assertEqual(tokens.at, "AT-TOKEN")
        self.assertIn("boq_assistant", tokens.bl)
        self.assertEqual(tokens.fsid, "-1234567890")
        self.assertEqual(tokens.api_key, "AIzaTESTKEY")
        self.assertEqual(tokens.host, "https://geminiweb-pa.clients6.google.com")

    def test_extract_falls_back_when_config_omits_host(self):
        html = '{"SNlM0e":"AT-TOKEN","cfb2h":"boq_x"}'
        tokens = extract_tokens(html)
        self.assertTrue(tokens.api_key)
        self.assertTrue(tokens.host.startswith("https://"))

    def test_signin_redirect(self):
        with self.assertRaises(AuthError):
            extract_tokens('<a href="https://accounts.google.com/ServiceLogin?x=1">')


class PayloadTests(unittest.TestCase):
    def test_default_body(self):
        body = payloads.build_body("hi")
        self.assertEqual(json.loads(body), [["hi"], ["en"]])

    def test_body_with_chat_ref(self):
        ref = ChatRef("c_x", "r_y")
        body = payloads.build_body("hi", ref)
        self.assertEqual(json.loads(body), [["hi"], ["en"], ["c_x", "r_y"]])

    def test_minimal_shape(self):
        inner = payloads.build_inner("hi", shape="minimal")
        self.assertEqual(inner, [["hi"]])

    def test_minimal_shape_keeps_position_for_chat_ref(self):
        ref = ChatRef("c_x", "r_y")
        inner = payloads.build_inner("hi", ref, shape="minimal")
        self.assertEqual(inner, [["hi"], None, ["c_x", "r_y"]])

    def test_no_spaces_in_serialized_body(self):
        self.assertEqual(payloads.build_body("a b"), '[["a b"],["en"]]')


class ClassifyTests(unittest.TestCase):
    """Offline checks on the cookie-state classifier."""

    def test_usable(self):
        from gemini_scraper.inspect import classify

        result = classify(
            {"__Secure-1PSID": "x", "SAPISID": "y"},
            status=200,
            final_url="https://gemini.google.com/app",
            html="",
            at="AT",
        )
        self.assertEqual(result["state"], "usable")

    def test_signer_missing(self):
        from gemini_scraper.inspect import classify

        result = classify(
            {"__Secure-1PSID": "x"},
            status=200,
            final_url="https://gemini.google.com/app",
            html="",
            at="AT",
        )
        self.assertEqual(result["state"], "signer-missing")

    def test_anonymous(self):
        from gemini_scraper.inspect import classify

        result = classify(
            {"NID": "1"},
            status=200,
            final_url="https://gemini.google.com/app",
            html='<a href="/signin/v2/">Sign in</a>',
            at=None,
        )
        self.assertEqual(result["state"], "anonymous")

    def test_expired_when_1psid_ignored(self):
        from gemini_scraper.inspect import classify

        result = classify(
            {"__Secure-1PSID": "stale"},
            status=200,
            final_url="https://gemini.google.com/app",
            html='<a href="https://accounts.google.com/ServiceLogin?continue=x">Sign in</a>',
            at=None,
        )
        self.assertEqual(result["state"], "expired")

    def test_consent(self):
        from gemini_scraper.inspect import classify

        result = classify(
            {"__Secure-1PSID": "x"},
            status=200,
            final_url="https://consent.google.com/ml?continue=x",
            html="",
            at=None,
        )
        self.assertEqual(result["state"], "consent")

    def test_blocked(self):
        from gemini_scraper.inspect import classify

        result = classify(
            {"__Secure-1PSID": "x"},
            status=429,
            final_url="https://gemini.google.com/sorry/index",
            html="Our systems have detected unusual traffic",
            at=None,
        )
        self.assertEqual(result["state"], "blocked")


if __name__ == "__main__":
    unittest.main(verbosity=2)
