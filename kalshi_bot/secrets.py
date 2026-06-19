"""Secret loading — env only, decoded in memory, never written to disk or logged.

Hard rules (see spec §3, §13):
  * Read everything from environment variables. Never read secrets from a
    committed file.
  * The Kalshi RSA private key arrives as a single-line base64 string in
    ``KALSHI_PRIVATE_KEY_B64``. Decode to PEM bytes in memory at runtime; never
    persist the decoded key.
  * Never log secret values.
"""

from __future__ import annotations

import base64
import binascii
import os

from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey


class MissingSecretError(RuntimeError):
    """Raised when a required environment variable is absent."""


def require_env(name: str) -> str:
    """Return the value of ``name`` or raise a clear, named error.

    The error message contains the variable name but never any value.
    """
    value = os.environ.get(name)
    if value is None or value == "":
        raise MissingSecretError(
            f"Required environment variable {name!r} is missing or empty."
        )
    return value


def load_private_key_pem() -> bytes:
    """Decode ``KALSHI_PRIVATE_KEY_B64`` into PEM bytes, in memory only."""
    b64 = require_env("KALSHI_PRIVATE_KEY_B64")
    try:
        pem = base64.b64decode(b64, validate=True)
    except (binascii.Error, ValueError) as exc:  # pragma: no cover - defensive
        raise MissingSecretError(
            "KALSHI_PRIVATE_KEY_B64 is not valid base64."
        ) from exc
    if b"PRIVATE KEY" not in pem:
        raise MissingSecretError(
            "KALSHI_PRIVATE_KEY_B64 did not decode to a PEM private key."
        )
    return pem


def load_private_key() -> RSAPrivateKey:
    """Return the in-memory RSA private key object for request signing."""
    pem = load_private_key_pem()
    key = serialization.load_pem_private_key(pem, password=None)
    if not isinstance(key, RSAPrivateKey):
        raise MissingSecretError("Kalshi private key is not an RSA key.")
    return key
