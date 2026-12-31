"""Stands in for the sign-in of your company: makes a key once, and tokens for people of the demo.

uv run python scripts/gateway_token.py emma.wilson [--minutes 60]; without a name it only makes the key.
"""

from __future__ import annotations

import argparse
import json
import os
import time
from pathlib import Path

import jwt
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from jwt.algorithms import ECAlgorithm

SECRETS = Path(__file__).parents[1] / "deploy/secrets"
KEY, PUBLIC, NAME = SECRETS / "gateway_key.pem", SECRETS / "gateway_jwks.json", "demo-1"
ISSUER, AUDIENCE = (
    "https://login.wallet.example",
    "wallet_assistant",
)  # the same as in deploy/gateway/envoy.yaml


def key() -> ec.EllipticCurvePrivateKey:
    if not KEY.exists():
        made = ec.generate_private_key(ec.SECP256R1())
        text = made.private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
        )
        with os.fdopen(os.open(KEY, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as f:
            f.write(text)
    found = serialization.load_pem_private_key(KEY.read_bytes(), None)
    if not isinstance(found, ec.EllipticCurvePrivateKey):
        raise SystemExit(f"{KEY} is not a key of this script; delete it to make a new one")
    public = json.loads(ECAlgorithm.to_jwk(found.public_key())) | {"kid": NAME, "alg": "ES256", "use": "sig"}
    PUBLIC.write_text(json.dumps({"keys": [public]}), encoding="utf-8")
    PUBLIC.chmod(0o644)  # Envoy runs as another user
    return found


def token(user: str, minutes: float = 60) -> str:
    now = int(time.time())
    claims = {"iss": ISSUER, "aud": AUDIENCE, "sub": user, "iat": now, "exp": now + int(minutes * 60)}
    return jwt.encode(claims, key(), "ES256", {"kid": NAME})


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("user", nargs="?")
    p.add_argument("--minutes", type=float, default=60)
    a = p.parse_args()
    print(token(a.user, a.minutes)) if a.user else key()
