"""HTTP to addresses that users or models choose: public hosts only, and exactly the address that was checked."""

from __future__ import annotations

import asyncio
import ipaddress
import socket
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from typing import Any

import httpx

from wallet_assistant.domain.errors import ValidationFailed


async def resolve(
    url: str, what: str, *, private: bool = False, schemes: tuple[str, ...] = ("https",)
) -> tuple[httpx.URL, str]:
    """The parsed URL and the address to connect to. `private` allows internal networks, for development."""
    try:
        target = httpx.URL(url)
    except (httpx.InvalidURL, TypeError):
        raise ValidationFailed(f"the {what} URL is not valid") from None
    if target.scheme not in schemes and not (private and target.scheme == "http"):
        raise ValidationFailed(f"{what} URLs must use {' or '.join(schemes)}")
    if not target.host or target.userinfo:
        raise ValidationFailed(f"the {what} URL is not valid")
    try:
        port = target.port or (443 if target.scheme == "https" else 80)
        found = await asyncio.get_running_loop().getaddrinfo(target.host, port, type=socket.SOCK_STREAM)
    except (OSError, ValueError):
        raise ValidationFailed(f"the {what} host cannot be resolved") from None
    addresses = [str(f[4][0]) for f in found]
    if not private and any(not _public(a) for a in addresses):
        raise ValidationFailed(f"the {what} host is not a public address")
    return target, addresses[0]


def _public(address: str) -> bool:
    ip = ipaddress.ip_address(address.split("%")[0])
    return ip.is_global and not ip.is_multicast


@asynccontextmanager
async def request(
    method: str, target: httpx.URL, address: str, headers: dict[str, str], seconds: float, **options: Any
) -> AsyncGenerator[httpx.Response]:
    """Connects to `address`, so a second DNS answer cannot lead somewhere else. Redirects are not followed."""
    port, host = (
        f":{target.port}" if target.port else "",
        target.raw_host.decode("ascii"),
    )  # names like örnek.com in their ASCII form
    async with (
        httpx.AsyncClient(
            timeout=seconds, follow_redirects=False, trust_env=False, verify=httpx.create_ssl_context()
        ) as http,
        http.stream(
            method,
            target.copy_with(host=address),
            headers={**headers, "Host": f"{host}{port}"},
            extensions={"sni_hostname": host},
            **options,
        ) as reply,
    ):
        yield reply
