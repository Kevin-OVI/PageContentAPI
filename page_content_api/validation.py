import ipaddress
import socket
from typing import Any
from urllib.parse import urlparse


def is_http_url(url: str) -> bool:
    parsed = urlparse(url)
    return parsed.scheme in {"http", "https"} and bool(parsed.netloc)


class BlockedDestinationError(Exception):
    """Raised when a destination is local/private, or cannot be resolved to public addresses only."""


def is_public_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


def resolve_public_addresses(host: str, port: int | None) -> list[str]:
    """Resolves host and returns its IP addresses, all of which are guaranteed public.

    Raises BlockedDestinationError if resolution fails or if any address is not public.
    The caller must connect to one of the returned addresses (not re-resolve the name),
    otherwise DNS rebinding could swap in an internal address after the check.
    """
    lower_host = host.strip().lower().strip("[]")
    if not lower_host:
        raise BlockedDestinationError("Empty hostname")

    try:
        infos = socket.getaddrinfo(lower_host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError) as exc:
        raise BlockedDestinationError(f"Cannot resolve {lower_host}") from exc

    addresses: list[str] = []
    for info in infos:
        address = str(info[4][0])
        try:
            ip = ipaddress.ip_address(address.split("%", 1)[0])
        except ValueError as exc:
            raise BlockedDestinationError(f"Unparseable address {address} for {lower_host}") from exc
        if not is_public_ip(ip):
            raise BlockedDestinationError(f"{lower_host} resolves to non-public address {address}")
        if address not in addresses:
            addresses.append(address)

    if not addresses:
        raise BlockedDestinationError(f"No address for {lower_host}")
    return addresses


def looks_local_host(hostname: str) -> bool:
    try:
        resolve_public_addresses(hostname, None)
    except BlockedDestinationError:
        return True
    return False


def parse_bool_param(value: Any, *, default: bool) -> bool:
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, int):
        if value in {0, 1}:
            return bool(value)
        raise ValueError("Boolean value must be true/false.")
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "y", "on"}:
            return True
        if normalized in {"0", "false", "no", "n", "off"}:
            return False
    raise ValueError("Boolean value must be true/false.")
