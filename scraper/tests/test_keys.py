"""Stateless device keys: mint, verify, tamper, claim, revoke, usage."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from starlette.testclient import TestClient  # noqa: E402

from gemini_scraper import keys, security, usage  # noqa: E402
from gemini_scraper.server import ApiKeyMiddleware, app  # noqa: E402

MANAGED = (
    "GEMINI_API_KEY",
    "GEMINI_REQUIRE_KEY",
    "GEMINI_KEY_SECRET",
    "GEMINI_CLAIM_CODE",
    "GEMINI_REVOKED_KIDS",
    "GEMINI_HOSTED",
    "GEMINI_RATE_LIMIT",
    "VERCEL",
    "GEMINI_COOKIES",
    "GEMINI_COOKIES_B64",
    "GEMINI_COOKIE_FILE",
    "GEMINI_COOKIE_PERSIST",
)

DEVICE = "AbCdEf0123456789AbCdEf0123456789"
DEVICE_B = "ZzYyXwVuTsRqPoNnMlKjIhGfEdCbA987"


class KeyCase(unittest.TestCase):
    def setUp(self):
        self._saved = {key: os.environ.get(key) for key in MANAGED}
        for key in MANAGED:
            os.environ.pop(key, None)
        os.environ["GEMINI_API_KEY"] = "master-test-key"
        os.environ["GEMINI_REQUIRE_KEY"] = "1"
        os.environ["GEMINI_COOKIES_B64"] = "W10="

    def tearDown(self):
        for key, value in self._saved.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value

    # ------------------------------------------------------------ crypto

    def test_mint_and_verify_roundtrip(self):
        token = keys.mint(DEVICE)
        info = keys.verify(token)
        self.assertIsNotNone(info)
        self.assertEqual(info.device, DEVICE)
        self.assertTrue(info.kid)
        self.assertEqual(len(info.kid), 16)

    def test_deterministic_per_device(self):
        self.assertEqual(keys.mint(DEVICE), keys.mint(DEVICE))
        self.assertNotEqual(keys.mint(DEVICE), keys.mint(DEVICE_B))

    def test_tamper_rejected(self):
        token = keys.mint(DEVICE)
        head, payload, sig = token.split(".")
        self.assertIsNone(keys.verify(f"{head}.{payload[:-2]}AA.{sig}"))
        self.assertIsNone(keys.verify(f"{head}.{payload}.{'A' * len(sig)}"))
        self.assertIsNone(keys.verify("gk2.deadbeef.deadbeef"))
        self.assertIsNone(keys.verify(""))
        self.assertIsNone(keys.verify("not-a-key"))

    def test_secret_rotation_invalidates(self):
        token = keys.mint(DEVICE)
        self.assertIsNotNone(keys.verify(token))
        os.environ["GEMINI_KEY_SECRET"] = "rotate-me"
        self.assertIsNone(keys.verify(token))

    def test_disabled_without_any_secret(self):
        os.environ.pop("GEMINI_API_KEY", None)
        os.environ.pop("GEMINI_KEY_SECRET", None)
        self.assertFalse(keys.enabled())
        with self.assertRaises(keys.KeyError_):
            keys.mint(DEVICE)
        self.assertIsNone(keys.verify("gk1.a.b"))

    def test_revocation(self):
        token = keys.mint(DEVICE)
        info = keys.verify(token)
        os.environ["GEMINI_REVOKED_KIDS"] = f"{info.kid}, someotherkid"
        self.assertIsNone(keys.verify(token))
        os.environ["GEMINI_REVOKED_KIDS"] = ""
        self.assertIsNotNone(keys.verify(token))

    def test_device_fingerprint_rules(self):
        for bad in ("short", "has spaces here ok ok ok", "x" * 65, "", None):
            with self.assertRaises(keys.KeyError_):
                keys.mint(bad)
        keys.mint("a" * 16)
        keys.mint("A-b_9" * 4)

    # ------------------------------------------------------------ claims

    def test_claim_code_compare(self):
        os.environ["GEMINI_CLAIM_CODE"] = "one-time-code"
        self.assertTrue(keys.claim_code_matches("one-time-code"))
        self.assertFalse(keys.claim_code_matches("wrong"))
        os.environ["GEMINI_CLAIM_CODE"] = ""
        self.assertFalse(keys.claim_code_matches("one-time-code"))

    # --------------------------------------------------------- middleware

    def _client(self) -> TestClient:
        return TestClient(app)

    def test_gate_accepts_device_key(self):
        token = keys.mint(DEVICE)
        with self._client() as client:
            response = client.get(
                "/v1/usage", headers={"authorization": f"Bearer {token}"}
            )
            self.assertEqual(response.status_code, 200)
            body = response.json()
            self.assertEqual(body["key"]["kind"], "device")
            self.assertEqual(body["key"]["device"], DEVICE)
            self.assertIn("usage", body)

    def test_gate_rejects_garbage_but_honours_master(self):
        token = keys.mint(DEVICE)
        with self._client() as client:
            self.assertEqual(
                client.get("/v1/usage", headers={"x-api-key": token[:-6] + "xxxxxx"}).status_code,
                401,
            )
            ok = client.get("/v1/usage", headers={"x-api-key": "master-test-key"})
            self.assertEqual(ok.status_code, 200)
            self.assertEqual(ok.json()["key"]["kind"], "master")

    def test_claim_endpoint_flow(self):
        os.environ["GEMINI_CLAIM_CODE"] = "one-time-code"
        device = DEVICE
        with self._client() as client:
            denied = client.post(
                "/v1/keys/claim", json={"code": "wrong", "device": device}
            )
            self.assertEqual(denied.status_code, 401)

            ok = client.post("/v1/keys/claim", json={"code": "one-time-code", "device": device})
            self.assertEqual(ok.status_code, 200)
            key = ok.json()["key"]
            self.assertEqual(key, keys.mint(device))
            self.assertEqual(ok.json()["authorized_by"], "claim")

            master_path = client.post(
                "/v1/keys/claim",
                json={"device": DEVICE_B},
                headers={"authorization": "Bearer master-test-key"},
            )
            self.assertEqual(master_path.status_code, 200)
            self.assertEqual(master_path.json()["authorized_by"], "master")

            use = client.get("/v1/usage", headers={"authorization": f"Bearer {key}"})
            self.assertEqual(use.status_code, 200)

    def test_claim_is_self_serve_when_unlocked(self):
        # No GEMINI_CLAIM_CODE, no master header: the dashboard click must work.
        with self._client() as client:
            ok = client.post("/v1/keys/claim", json={"device": DEVICE})
            self.assertEqual(ok.status_code, 200)
            self.assertEqual(ok.json()["key"], keys.mint(DEVICE))

    def test_claim_needs_a_credential_when_locked(self):
        os.environ["GEMINI_CLAIM_CODE"] = "one-time-code"
        with self._client() as client:
            denied = client.post("/v1/keys/claim", json={"device": DEVICE})
            self.assertEqual(denied.status_code, 401)
            ok = client.post("/v1/keys/claim", json={"code": "one-time-code", "device": DEVICE})
            self.assertEqual(ok.status_code, 200)

    def test_usage_reports_its_instance(self):
        token = keys.mint(DEVICE)
        with self._client() as client:
            response = client.get("/v1/usage", headers={"authorization": f"Bearer {token}"})
            self.assertEqual(response.status_code, 200)
            body = response.json()
            self.assertEqual(body["instance"], usage.INSTANCE)
            self.assertEqual(body["usage"]["instance"], usage.INSTANCE)
            self.assertIn("boot", body)

    def test_usage_is_not_cached(self):
        token = keys.mint(DEVICE)
        with self._client() as client:
            response = client.get("/v1/usage", headers={"authorization": f"Bearer {token}"})
            self.assertEqual(response.headers.get("cache-control"), "no-store")

    def test_stream_accepts_key_in_query_for_event_source(self):
        # EventSource cannot set headers, so the two SSE paths take ?key=.
        token = keys.mint(DEVICE)
        with self._client() as client:
            accepted = client.get(f"/v1/stream?ask=ping&key={token}")
            self.assertNotEqual(accepted.status_code, 401)
            rejected = client.get("/v1/stream?ask=ping&key=nope")
            self.assertEqual(rejected.status_code, 401)

    def test_query_key_works_on_any_get(self):
        # Documented path for a browser address bar, curl one-liners, and
        # EventSource, which cannot set headers.
        token = keys.mint(DEVICE)
        with self._client() as client:
            for path in ("/v1/usage", "/v1/models", "/v1/config"):
                with self.subTest(path=path):
                    response = client.get(f"{path}?key={token}")
                    self.assertEqual(response.status_code, 200, path)

    def test_query_key_alias_api_key(self):
        token = keys.mint(DEVICE)
        with self._client() as client:
            response = client.get(f"/v1/usage?api_key={token}")
            self.assertEqual(response.status_code, 200)

    def test_query_key_reader_contract(self):
        # The chat route reaches upstream, so the reader is asserted directly:
        # GET/HEAD only, either name, first match wins.
        token = keys.mint(DEVICE)
        scope = lambda method, query: {  # noqa: E731 - a two-field scope stub
            "type": "http",
            "method": method,
            "query_string": query.encode(),
        }
        self.assertEqual(
            ApiKeyMiddleware._query_key(scope("GET", f"ask=ping&key={token}")), token
        )
        self.assertEqual(
            ApiKeyMiddleware._query_key(scope("GET", f"ask=ping&api_key={token}")), token
        )
        self.assertEqual(
            ApiKeyMiddleware._query_key(scope("HEAD", f"key={token}")), token
        )
        self.assertEqual(ApiKeyMiddleware._query_key(scope("POST", f"key={token}")), "")
        self.assertEqual(ApiKeyMiddleware._query_key(scope("GET", "ask=ping")), "")

    def test_query_key_is_not_accepted_on_post(self):
        token = keys.mint(DEVICE)
        with self._client() as client:
            response = client.post(f"/v1/chat?key={token}", json={"ask": "ping"})
            self.assertEqual(response.status_code, 401)

    def test_header_wins_over_a_bad_query_key(self):
        token = keys.mint(DEVICE)
        with self._client() as client:
            response = client.get(
                "/v1/usage?key=not-a-key", headers={"authorization": f"Bearer {token}"}
            )
            self.assertEqual(response.status_code, 200)

    def test_a_bad_query_key_is_rejected(self):
        with self._client() as client:
            self.assertEqual(client.get("/v1/usage?key=nope").status_code, 401)

    # ------------------------------------------------------------- usage

    def test_usage_tracker_bounds_and_merges(self):
        kid = "k" * 16
        usage.tag(kid, tokens=10, tools="image", cid="c_1:r_2")
        usage.record(kid, path="/v1/chat", status=200, ms=50.0)
        stats = usage.snapshot(kid)
        self.assertEqual(stats["requests"], 1)
        self.assertEqual(stats["tokens"], 10)
        self.assertEqual(stats["tools"], {"image": 1})
        self.assertEqual(stats["recent"][0]["cid"], "c_1:r_2")
        usage.record(kid, path="/v1/chat", status=500, ms=10.0)
        self.assertEqual(usage.snapshot(kid)["errors"], 1)
        self.assertIsNone(usage.snapshot(None)["first_seen"])
        self.assertEqual(usage.snapshot("never-seen")["requests"], 0)

    def test_dashboard_polls_do_not_count_as_usage(self):
        device = "DashboardPollDevice0123456789Ab"
        token = keys.mint(device)
        with self._client() as client:
            first = client.get("/v1/usage", headers={"authorization": f"Bearer {token}"})
            self.assertEqual(first.status_code, 200)
            self.assertEqual(first.json()["usage"]["requests"], 0)
            client.get("/v1/usage", headers={"authorization": f"Bearer {token}"})
            again = client.get("/v1/usage", headers={"authorization": f"Bearer {token}"})
            self.assertEqual(again.json()["usage"]["requests"], 0)


if __name__ == "__main__":
    unittest.main()
