"""Validate Host and Origin before dispatching MCP HTTP requests."""

import re
from ipaddress import IPv6Address, ip_address

from pydantic import BaseModel, Field
from starlette.datastructures import Headers
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

_LOOPBACK_HOSTS = ("localhost", "127.0.0.1", "[::1]")
_DNS_LABEL = r"[a-zA-Z0-9](?:[a-zA-Z0-9-]{0,61}[a-zA-Z0-9])?"
# A trailing dot marks an absolute DNS name (RFC 3986 §3.2.2); allow it in the
# authority and normalize it away before exact allowlist comparison.
_AUTHORITY = re.compile(
    rf"(\[[a-fA-F0-9:.]+\]|{_DNS_LABEL}(?:\.{_DNS_LABEL})*\.?)(?::([0-9]{{1,5}}))?"
)


def _valid_authority(value: str) -> bool:
    match = _AUTHORITY.fullmatch(value)
    if not match:
        return False
    host, port = match.groups()
    if host.startswith("["):
        try:
            IPv6Address(host[1:-1])
        except ValueError:
            return False
    return port is None or int(port) <= 65535


def _strip_root_dot(value: str) -> str:
    # A trailing dot is the DNS root label (never a digit port); otherwise it can
    # only sit between host and port, e.g. "svc.cluster.local.:8000".
    if value.startswith("["):
        return value
    if value.endswith("."):
        return value[:-1]
    host, sep, port = value.rpartition(":")
    if (port.isdecimal() or port == "*") and host.endswith("."):
        return f"{host[:-1]}{sep}{port}"
    return value


def _matches_allowlist(value: str, allowed: set[str]) -> bool:
    value = _strip_root_dot(value)
    base, _, port = value.rpartition(":")
    return value in allowed or (port.isdecimal() and f"{base}:*" in allowed)


class TransportSecuritySettings(BaseModel):
    bind_host: str = "127.0.0.1"
    allowed_hosts: list[str] = Field(default_factory=list)
    allowed_origins: list[str] = Field(default_factory=list)


class TransportSecurityMiddleware:
    def __init__(self, app: ASGIApp, settings: TransportSecuritySettings):
        self.app = app
        hosts = set()
        is_loopback = settings.bind_host.lower() == "localhost"
        try:
            bind_ip = ip_address(settings.bind_host)
        except ValueError:
            pass
        else:
            is_loopback = bind_ip.is_loopback
            if not bind_ip.is_unspecified:
                hosts.add(f"[{bind_ip}]" if bind_ip.version == 6 else str(bind_ip))
        if is_loopback:
            hosts.update(_LOOPBACK_HOSTS)
        # Normalize configured entries the same way as request values, so an
        # allowlist written with a trailing root dot still matches.
        self.allowed_hosts = hosts | {f"{host}:*" for host in hosts} | {
            _strip_root_dot(host.lower()) for host in settings.allowed_hosts
        }

        self.allowed_origins = {_strip_root_dot(origin) for origin in settings.allowed_origins}
        if not self.allowed_origins and is_loopback:
            for scheme in ("http", "https"):
                for host in _LOOPBACK_HOSTS:
                    origin = f"{scheme}://{host}"
                    self.allowed_origins.update((origin, f"{origin}:*"))

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http":
            headers = Headers(scope=scope)
            hosts = headers.getlist("host")
            if len(hosts) != 1 or not _valid_authority(hosts[0]) or not _matches_allowlist(
                hosts[0].lower(), self.allowed_hosts
            ):
                await PlainTextResponse("Invalid Host header", status_code=421)(scope, receive, send)
                return

            origins = headers.getlist("origin")
            if origins:
                scheme, _, authority = origins[0].partition("://")
                if (
                    len(origins) != 1
                    or scheme not in ("http", "https")
                    or not _valid_authority(authority)
                    or not _matches_allowlist(origins[0], self.allowed_origins)
                ):
                    await PlainTextResponse("Invalid Origin header", status_code=403)(scope, receive, send)
                    return

        await self.app(scope, receive, send)
