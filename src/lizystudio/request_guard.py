"""Admission policy shared by HTTP and WebSocket requests."""

from __future__ import annotations

import logging
import re
from collections.abc import Iterable, Mapping
from ipaddress import IPv4Address, IPv6Address

from starlette.types import ASGIApp, Receive, Scope, Send

from lizystudio.api.errors import (
    HostNotAllowedError,
    OriginNotAllowedError,
    StudioError,
    studio_error_response,
)

logger = logging.getLogger(__name__)
_AUTHORITY = re.compile(r"(\[[0-9a-fA-F:.]+\]|[a-zA-Z0-9_.-]+)(?::([0-9]+))?")
_DEFAULT_PORTS = {"http": 80, "https": 443}
_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}


def _parse_authority(value: str) -> tuple[str, int | None]:
    match = _AUTHORITY.fullmatch(value)
    if match is None:
        raise ValueError("Invalid authority")
    host, port = match.groups()
    if host.startswith("["):
        IPv6Address(host[1:-1])
    if port is not None:
        digits = port.lstrip("0") or "0"
        if len(digits) > 5 or int(digits) > 65535:
            raise ValueError("Invalid port")
        return host.lower(), int(digits)
    return host.lower(), None


def _parse_origin(value: str) -> tuple[str, str, int]:
    scheme, separator, authority = value.partition("://")
    if not separator or scheme not in _DEFAULT_PORTS:
        raise ValueError("Invalid origin")
    host, port = _parse_authority(authority)
    return scheme, host, _DEFAULT_PORTS[scheme] if port is None else port


def _origin_entries(entries: Iterable[str], variable: str) -> set[tuple[str, str, int]]:
    origins = set()
    for entry in entries:
        try:
            origins.add(_parse_origin(entry))
        except ValueError:
            raise ValueError(f"Invalid {variable} entry: {entry!r}") from None
    return origins


def _host_entries(raw: str) -> set[str]:
    hosts = set()
    for entry in (part.strip() for part in raw.split(",")):
        if not entry:
            continue
        try:
            host, port = _parse_authority(entry)
            if port is not None:
                raise ValueError("Port not allowed")
        except ValueError:
            raise ValueError(
                f"Invalid LIZYSTUDIO_ALLOWED_HOSTS entry: {entry!r}"
            ) from None
        hosts.add(host.removesuffix("."))
    return hosts


def _is_ip(host: str) -> bool:
    if host.startswith("["):
        return True  # Already validated by the authority parser.
    try:
        IPv4Address(host)
    except ValueError:
        return False
    return True


def _header_values(scope: Scope, name: bytes) -> list[bytes]:
    return [value for key, value in scope["headers"] if key.lower() == name]


class RequestPolicy:
    """Validated host and origin configuration for one app."""

    def __init__(
        self,
        *,
        cors_origins: Iterable[str],
        ws_origins: Iterable[str],
        allowed_hosts: str,
    ) -> None:
        self.cors_origins = _origin_entries(
            cors_origins, "LIZYSTUDIO_CORS_ALLOWED_ORIGINS"
        )
        self.ws_origins = _origin_entries(ws_origins, "LIZYSTUDIO_WS_ALLOWED_ORIGINS")
        self.hosts = _host_entries(allowed_hosts) | {"localhost"}
        self.hosts.update(
            host.removesuffix(".") for _, host, _ in self.cors_origins | self.ws_origins
        )

    def check(self, scope: Scope) -> StudioError | None:
        values = _header_values(scope, b"host")
        if len(values) != 1:
            return HostNotAllowedError()
        try:
            host, port = _parse_authority(values[0].decode("ascii"))
        except ValueError:
            return HostNotAllowedError()
        normalized = host.removesuffix(".")
        if normalized not in self.hosts and not _is_ip(normalized):
            return HostNotAllowedError()
        is_ws = scope["type"] == "websocket"
        if not is_ws and scope["method"] in _SAFE_METHODS:
            return None
        values = _header_values(scope, b"origin")
        if not values:
            return None
        if len(values) != 1:
            return OriginNotAllowedError()
        try:
            origin = _parse_origin(values[0].decode("ascii"))
        except ValueError:
            return OriginNotAllowedError()
        raw_scheme = scope.get("scheme") or ""
        scheme = {"ws": "http", "wss": "https"}.get(raw_scheme, raw_scheme)
        destination = (
            scheme,
            host,
            _DEFAULT_PORTS.get(scheme) if port is None else port,
        )
        allowed = self.ws_origins if is_ws else self.cors_origins
        if origin == destination or origin in allowed:
            return None
        return OriginNotAllowedError()


class RequestGuard:
    """Check admission before CORS, metrics and routing."""

    def __init__(
        self,
        app: ASGIApp,
        *,
        policy: RequestPolicy,
        security_headers: Mapping[str, str],
    ) -> None:
        self.app = app
        self.policy = policy
        self.security_headers = security_headers

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] not in {"http", "websocket"}:
            await self.app(scope, receive, send)
            return
        error = self.policy.check(scope)
        if error is None:
            await self.app(scope, receive, send)
            return
        is_ws = scope["type"] == "websocket"
        path = "".join(
            char if char.isprintable() else repr(char)[1:-1] for char in scope["path"]
        )
        logger.warning("%s %s %s", error.code, "WS" if is_ws else scope["method"], path)
        if is_ws:
            await send({"type": "websocket.close", "code": 1008})
            return
        response = studio_error_response(scope["path"], error)
        response.headers.update(self.security_headers)
        await response(scope, receive, send)
