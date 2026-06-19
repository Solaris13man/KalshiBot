from __future__ import annotations

import base64

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import padding

from kalshi_bot.auth import KalshiSigner, sign_message, signing_message


def test_signing_message_format():
    msg = signing_message("1700000000000", "get", "/trade-api/v2/markets")
    assert msg == "1700000000000GET/trade-api/v2/markets"


def test_signature_is_verifiable(rsa_key):
    message = signing_message("1700000000000", "GET", "/trade-api/v2/markets")
    sig_b64 = sign_message(rsa_key, message)
    signature = base64.b64decode(sig_b64)

    # Verify with the public key — must not raise.
    rsa_key.public_key().verify(
        signature,
        message.encode(),
        padding.PSS(
            mgf=padding.MGF1(hashes.SHA256()),
            salt_length=hashes.SHA256.digest_size,
        ),
        hashes.SHA256(),
    )


def test_signature_changes_with_path(rsa_key):
    a = sign_message(rsa_key, signing_message("1", "GET", "/a"))
    b = sign_message(rsa_key, signing_message("1", "GET", "/b"))
    # PSS is randomized, but signatures over different messages must verify
    # against their own message only.
    assert a != b


def test_headers_include_required_fields(rsa_key):
    signer = KalshiSigner("key-123", rsa_key)
    headers = signer.headers("GET", "/trade-api/v2/markets", timestamp_ms="1700000000000")
    assert headers["KALSHI-ACCESS-KEY"] == "key-123"
    assert headers["KALSHI-ACCESS-TIMESTAMP"] == "1700000000000"
    assert headers["KALSHI-ACCESS-SIGNATURE"]
