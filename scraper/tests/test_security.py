"""Deployment hardening: env gates, headers, limits, cookie sourcing."""

from __future__ import annotations

import base64
import json
import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from starlette.testclient import TestClient  # noqa: E402

from gemini_scraper import config, security  # noqa: E402
from gemini_scraper.server import app  # noqa: E402

MANAGED = (
    "GEMINI_API_KEY",
    "GEMINI_REQUIRE_KEY",
    "GEMINI_ALLOWED_ORIGINS",
    "GEMINI_RATE_LIMIT",
    "GEMINI_MAX_BODY",
    "GEMINI_ENABLE_RAW",
    "GEMINI_COOKIES",
    "GEMINI_COOKIES_B64",
    "GEMINI_COOKIE_FILE",
    "GEMINI_COOKIE_PERSIST",
    "GEMINI_HOSTED",
    "VERCEL",
)


class EnvCase(unittest.TestCase):
    def setUp(self):
        self._saved = {key: os.environ.get(key) for key in MANAGED}
        for key in MANAGED:
            os.environ.pop(key, None)

    def tearDown(self):
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value


class GateTests(EnvCase):
    def test_local_defaults_to_open(self):
        self.assertFalse(security.require_key())
        self.assertEqual(security.gate_state(), (True, None))

    def test_key_turns_the_gate_on(self):
        os.environ["GEMINI_API_KEY"] = "s3cret"
        self.assertTrue(security.require_key())
        self.assertTrue(security.key_matches("s3cret"))
        self.assertFalse(security.key_matches("s3cre"))
        self.assertFalse(security.key_matches(""))

    def test_hosted_without_key_fails_closed(self):
        os.environ["VERCEL"] = "1"
        self.assertTrue(security.require_key())
        ready, reason = security.gate_state()
        self.assertFalse(ready)
        self.assertIn("GEMINI_API_KEY", reason or "")

    def test_explicit_opt_out_on_hosted(self):
        os.environ["VERCEL"] = "1"
        os.environ["GEMINI_REQUIRE_KEY"] = "0"
        self.assertFalse(security.require_key())


class LimitsTests(EnvCase):
    def test_defaults(self):
        self.assertEqual(security.allowed_origins(), ["*"])
        self.assertEqual(security.rate_limit_per_minute(), 0)
        self.assertTrue(security.raw_enabled())
        self.assertEqual(security.max_body_bytes(), 1024 * 1024)

    def test_hosted_defaults(self):
        os.environ["VERCEL"] = "1"
        self.assertEqual(security.allowed_origins(), [])
        self.assertEqual(security.rate_limit_per_minute(), 30)
        self.assertFalse(security.raw_enabled())

    def test_explicit_values(self):
        os.environ["GEMINI_ALLOWED_ORIGINS"] = "https://a.test, https://b.test"
        os.environ["GEMINI_RATE_LIMIT"] = "7"
        os.environ["GEMINI_MAX_BODY"] = "2048"
        os.environ["GEMINI_ENABLE_RAW"] = "1"
        self.assertEqual(security.allowed_origins(), ["https://a.test", "https://b.test"])
        self.assertEqual(security.rate_limit_per_minute(), 7)
        self.assertEqual(security.max_body_bytes(), 2048)
        self.assertTrue(security.raw_enabled())

    def test_csp_is_strict(self):
        self.assertIn("frame-ancestors 'none'", security.CSP)
        self.assertIn("script-src 'self'", security.CSP)
        self.assertNotIn("unsafe-inline", security.CSP)


class RateLimiterTests(unittest.IsolatedAsyncioTestCase):
    async def test_window_refuses_and_reports(self):
        limiter = security.RateLimiter(2)
        self.assertEqual((await limiter.check("ip"))[:2], (True, 1))
        self.assertEqual((await limiter.check("ip"))[:2], (True, 0))
        allowed, remaining, retry = await limiter.check("ip")
        self.assertFalse(allowed)
        self.assertEqual(remaining, 0)
        self.assertGreaterEqual(retry, 1)

    async def test_independent_clients_and_disabled(self):
        limiter = security.RateLimiter(1)
        self.assertTrue((await limiter.check("a"))[0])
        self.assertTrue((await limiter.check("b"))[0])
        self.assertFalse((await limiter.check("a"))[0])
        self.assertTrue((await security.RateLimiter(0).check("a"))[0])


class CookieSourcingTests(EnvCase):
    def test_base64_jar(self):
        payload = base64.b64encode(
            json.dumps([{"name": "SAPISID", "value": "abc"}, {"name": "OTHER", "value": "1"}]).encode()
        ).decode()
        os.environ["GEMINI_COOKIES_B64"] = payload
        self.assertEqual(config.cookie_source(), "env")
        self.assertEqual(config.load_cookies(), {"SAPISID": "abc", "OTHER": "1"})
        self.assertFalse(config.persistence_allowed())
        self.assertIsNone(config.save_cookies({"SAPISID": "abc"}))

    def test_bad_base64_is_explicit(self):
        os.environ["GEMINI_COOKIES_B64"] = "%%%not-base64%%%"
        with self.assertRaises(Exception):
            config.load_cookies()

    def test_hosted_never_persists(self):
        os.environ["VERCEL"] = "1"
        self.assertFalse(config.persistence_allowed())


class HttpSurfaceTests(EnvCase):
    def setUp(self):
        super().setUp()
        self.client = TestClient(app)

    def tearDown(self):
        self.client.close()
        super().tearDown()

    def test_landing_page_and_assets(self):
        page = self.client.get("/")
        self.assertEqual(page.status_code, 200)
        self.assertIn("gemini-web-api", page.text)
        self.assertIn("frame-ancestors 'none'", page.headers["content-security-policy"])
        self.assertEqual(page.headers["x-frame-options"], "DENY")
        self.assertEqual(page.headers["x-content-type-options"], "nosniff")
        self.assertNotIn('style="', page.text)

        self.assertEqual(self.client.get("/play").status_code, 200)
        css = self.client.get("/static/app.css")
        self.assertEqual(css.status_code, 200)
        self.assertIn("text/css", css.headers["content-type"])
        self.assertEqual(self.client.get("/static/play.js").status_code, 200)

    def test_health_has_no_secret_path(self):
        os.environ["VERCEL"] = "1"  # hosted health must not leak the jar path
        data = self.client.get("/health").json()
        self.assertTrue(data["ok"])
        self.assertNotIn("cookie_file", data)
        self.assertIn("key_required", data)

    def test_raw_is_gated_by_env(self):
        os.environ["GEMINI_ENABLE_RAW"] = "0"
        response = self.client.get("/v1/raw", params={"ask": "x"})
        self.assertEqual(response.status_code, 404)
        self.assertEqual(response.json()["error"]["type"], "NotFound")

    def test_bearer_required_when_key_set(self):
        os.environ["GEMINI_API_KEY"] = "k" * 16
        self.assertEqual(self.client.get("/v1/chat", params={"ask": "x"}).status_code, 401)
        self.assertEqual(self.client.get("/", headers={}).status_code, 200)
        # A valid key gets past the gate and hits parameter validation, not upstream.
        response = self.client.get("/v1/chat", headers={"authorization": "Bearer " + "k" * 16})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["error"]["type"], "ValueError")

    def test_missing_key_on_hosted_is_503(self):
        os.environ["VERCEL"] = "1"
        response = self.client.get("/v1/chat", params={"ask": "x"})
        self.assertEqual(response.status_code, 503)
        self.assertEqual(response.json()["error"]["type"], "NotConfigured")

    def test_oversized_body_is_413(self):
        os.environ["GEMINI_MAX_BODY"] = "1024"
        response = self.client.post("/v1/chat", json={"ask": "x" * 4096})
        self.assertEqual(response.status_code, 413)


if __name__ == "__main__":
    unittest.main(verbosity=2)
