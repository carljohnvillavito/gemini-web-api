"""Stateless device API keys.

The rule this module exists to enforce: **no key database**. A key is a signed
statement minted once per browser and stored by that browser — in
``localStorage`` — never on the server. Verification recomputes the signature, so
any instance, warm or cold, can validate a key it has never seen.

Key shape::

    gk1.<b64url(payload)>.<b64url(hmac_sha256(secret, "gk1." + payload_b64))>

Payload: ``{"v": 1, "d": "<device fingerprint>", "k": "<kid>"}`` where ``kid`` is
itself an HMAC of the device fingerprint. That makes issuance **deterministic**:
claiming from the same browser twice returns the identical key, so a device can
only ever own one, and re-issuing cannot multiply keys. Nothing is stored to
achieve that.

Secrets come from the environment:

* ``GEMINI_KEY_SECRET`` — the signing secret. Recommended on a hosted run.
* Fallback: derived from ``GEMINI_API_KEY`` so an existing deployment needs no
  new variable. Rotating the master key therefore rotates every device key.
* Neither present — device keys are disabled; the master key still works.

Revocation is the one thing a stateless scheme cannot infer, so it is explicit:
``GEMINI_REVOKED_KIDS`` (comma-separated kids) refuses those keys without any
storage. Revoking means editing an environment variable and redeploying.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import re
from dataclasses import dataclass

from . import security

PREFIX = "gk1"
DEVICE_RE = re.compile(r"^[A-Za-z0-9_-]{16,64}$")
_KID_DOMAIN = b"gemini-web-api|kid|"
_KEY_DOMAIN = b"gemini-web-api|device-key|"


class KeyError_(Exception):
    """Raised when a device key cannot be minted on this deployment."""


@dataclass(frozen=True, slots=True)
class DeviceKey:
    """A verified key, as seen by the request that presented it."""

    kid: str
    device: str
    display: str  # short suffix, safe to show and to bucket usage by


def secret() -> bytes | None:
    """Signing secret, or None when this deployment cannot mint device keys."""
    configured = security.key_secret()
    if configured:
        return hashlib.sha256(b"gwapi|secret|" + configured.encode("utf-8")).digest()
    master = security.api_key()
    if master:
        return hashlib.sha256(_KEY_DOMAIN + master.encode("utf-8")).digest()
    return None


def enabled() -> bool:
    return secret() is not None


def _b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def _unb64(text: str) -> bytes:
    padded = text + "=" * (-len(text) % 4)
    return base64.urlsafe_b64decode(padded.encode("ascii"))


def kid_for(device: str) -> str:
    """Deterministic key id for a device fingerprint."""
    key = secret()
    if key is None:
        raise KeyError_("device keys are disabled: set GEMINI_KEY_SECRET or GEMINI_API_KEY")
    return hmac.new(key, _KID_DOMAIN + device.encode("utf-8"), hashlib.sha256).hexdigest()[:16]


def mint(device: str) -> str:
    """Return the one key that belongs to ``device``. Idempotent by design."""
    if not DEVICE_RE.match(device or ""):
        raise KeyError_("device fingerprint must be 16-64 chars of [A-Za-z0-9_-]")
    key = secret()
    if key is None:
        raise KeyError_("device keys are disabled: set GEMINI_KEY_SECRET or GEMINI_API_KEY")
    payload = json.dumps({"v": 1, "d": device, "k": kid_for(device)}, separators=(",", ":"), sort_keys=True)
    payload_b64 = _b64(payload.encode("utf-8"))
    signing_input = f"{PREFIX}.{payload_b64}".encode("ascii")
    signature = _b64(hmac.new(key, signing_input, hashlib.sha256).digest())
    return f"{PREFIX}.{payload_b64}.{signature}"


def verify(token: str) -> DeviceKey | None:
    """Return the key's identity, or None for anything malformed, forged or revoked."""
    if not token:
        return None
    key = secret()
    if key is None:
        return None
    parts = token.strip().split(".")
    if len(parts) != 3 or parts[0] != PREFIX:
        return None
    _, payload_b64, signature = parts
    expected = _b64(hmac.new(key, f"{PREFIX}.{payload_b64}".encode("ascii"), hashlib.sha256).digest())
    if not hmac.compare_digest(expected, signature):
        return None
    try:
        payload = json.loads(_unb64(payload_b64))
    except (ValueError, json.JSONDecodeError):
        return None
    if not isinstance(payload, dict) or payload.get("v") != 1:
        return None
    device = payload.get("d")
    kid = payload.get("k")
    if not isinstance(device, str) or not isinstance(kid, str):
        return None
    if not DEVICE_RE.match(device):
        return None
    # The kid must be the one this device would be issued now: a payload cannot
    # smuggle a different id past verification.
    if not hmac.compare_digest(kid, kid_for(device)):
        return None
    if kid in security.revoked_kids():
        return None
    return DeviceKey(kid=kid, device=device, display=kid[:8])


def identity(token: str) -> DeviceKey | None:
    """Alias kept explicit for call sites that read better as ``identity``."""
    return verify(token)


def claim_code_matches(supplied: str) -> bool:
    expected = security.claim_code()
    if not expected:
        return False
    return hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8"))
