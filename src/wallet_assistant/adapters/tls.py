"""Certificates that every outgoing connection trusts."""

from __future__ import annotations

import os
import ssl
import tempfile
from functools import lru_cache
from pathlib import Path

# Between them the HTTP, AWS, Google and gRPC clients read these.
VARIABLES = ("SSL_CERT_FILE", "REQUESTS_CA_BUNDLE", "AWS_CA_BUNDLE", "GRPC_DEFAULT_SSL_ROOTS_FILE_PATH")


@lru_cache
def trust(ca_file: str) -> None:
    """Adds the certificates in `ca_file` to the public ones, for this process."""
    import certifi

    public = Path(os.environ.get("SSL_CERT_FILE") or certifi.where()).read_text(encoding="utf-8")
    own = Path(ca_file).read_text(encoding="utf-8")
    ssl.create_default_context(
        cadata=own
    )  # a file without a certificate is refused here, not at the first request
    with tempfile.NamedTemporaryFile("w", prefix="ca-", suffix=".pem", delete=False) as f:
        f.write(f"{public}\n{own}")
    os.environ.update(dict.fromkeys(VARIABLES, f.name))
