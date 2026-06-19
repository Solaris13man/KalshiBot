"""RSA-PSS request signing for the Kalshi v2 REST API.

Verified against Kalshi docs (2026):
  * Signing message = ``timestamp + HTTP method + request path``.
  * ``timestamp`` is the current Unix time in **milliseconds** (string).
  * The path is signed **without** the query string (e.g. sign
    ``/trade-api/v2/portfolio/orders`` even when the URL carries ``?limit=5``).
  * Algorithm: RSA-PSS, SHA-256 digest, MGF1-SHA256, salt length == digest
    length (32 bytes). Signature is base64-encoded.
  * Headers: ``KALSHI-ACCESS-KEY``, ``KALSHI-ACCESS-TIMESTAMP`` (the same ms
    value that was signed), ``KALSHI-ACCESS-SIGNATURE``.
"""

from __future__ import annotations

import base64
import time

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.asymmetric.rsa import RSAPrivateKey


def now_ms() -> str:
    """Current Unix time in milliseconds, as a string."""
    return str(int(time.time() * 1000))


def signing_message(timestamp_ms: str, method: str, path: str) -> str:
    """Build the exact message string that gets signed."""
    return f"{timestamp_ms}{method.upper()}{path}"


def sign_message(private_key: RSAPrivateKey, message: str) -> str:
    """Return the base64 RSA-PSS signature of ``message``."""
    signature = private_key.sign(
        message.encode("utf-8"),
        padding.PSS(
            mgf=padding.MGF1(hashes.SHA256()),
            salt_length=hashes.SHA256.digest_size,
        ),
        hashes.SHA256(),
    )
    return base64.b64encode(signature).decode("ascii")


class KalshiSigner:
    """Produces signed auth headers for Kalshi requests."""

    def __init__(self, key_id: str, private_key: RSAPrivateKey) -> None:
        self._key_id = key_id
        self._private_key = private_key

    def headers(self, method: str, path: str, timestamp_ms: str | None = None) -> dict[str, str]:
        """Return the three auth headers for ``method`` on ``path``.

        ``path`` must be the request path **without** the query string and must
        include the API prefix, e.g. ``/trade-api/v2/markets``.
        """
        ts = timestamp_ms or now_ms()
        message = signing_message(ts, method, path)
        signature = sign_message(self._private_key, message)
        return {
            "KALSHI-ACCESS-KEY": self._key_id,
            "KALSHI-ACCESS-TIMESTAMP": ts,
            "KALSHI-ACCESS-SIGNATURE": signature,
        }
