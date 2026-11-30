import ipaddress
import socket

import pytest

from page_content_api.validation import (
    BlockedDestinationError,
    is_http_url,
    is_public_ip,
    looks_local_host,
    parse_bool_param,
    resolve_public_addresses,
)


def test_is_http_url():
    assert is_http_url("http://example.com")
    assert is_http_url("https://example.com/path")
    assert not is_http_url("ftp://example.com")
    assert not is_http_url("example.com")
    assert not is_http_url("http:///nohost")


def test_looks_local_host_basic():
    assert looks_local_host("localhost")
    assert looks_local_host("127.0.0.1")
    assert looks_local_host("::1")
    assert looks_local_host("192.168.0.1")
    assert looks_local_host("10.0.0.1")
    assert not looks_local_host("8.8.8.8")


def test_looks_local_host_unresolvable():
    assert looks_local_host("not-a-real-host.invalid")


@pytest.mark.parametrize(
    "value,expected",
    [
        (True, True),
        (False, False),
        ("true", True),
        ("false", False),
        ("1", True),
        ("0", False),
        ("yes", True),
        ("no", False),
        ("on", True),
        ("off", False),
        ("Y", True),
        ("N", False),
        (1, True),
        (0, False),
    ],
)
def test_parse_bool_param_valid(value, expected):
    assert parse_bool_param(value, default=False) is expected


def test_parse_bool_param_default():
    assert parse_bool_param(None, default=True) is True
    assert parse_bool_param(None, default=False) is False


def test_parse_bool_param_invalid():
    with pytest.raises(ValueError):
        parse_bool_param("maybe", default=True)
    with pytest.raises(ValueError):
        parse_bool_param(2, default=True)


@pytest.mark.parametrize(
    "address,expected",
    [
        ("8.8.8.8", True),
        ("2001:4860:4860::8888", True),
        ("0.0.0.0", False),
        ("127.0.0.1", False),
        ("10.0.0.1", False),
        ("100.64.0.1", False),
        ("169.254.169.254", False),
        ("::1", False),
        ("::ffff:127.0.0.1", False),
        ("::ffff:8.8.8.8", True),
        ("fd00::1", False),
        ("fe80::1", False),
        ("224.0.0.1", False),
    ],
)
def test_is_public_ip(address, expected):
    assert is_public_ip(ipaddress.ip_address(address)) is expected


def _fake_getaddrinfo(*addresses):
    return lambda host, port, **kwargs: [(0, 0, 0, "", (address, 0)) for address in addresses]


def test_resolve_public_addresses_returns_vetted_addresses(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo("8.8.8.8", "8.8.4.4", "8.8.8.8"))
    assert resolve_public_addresses("example.com", 443) == ["8.8.8.8", "8.8.4.4"]


def test_resolve_public_addresses_blocks_if_any_address_is_private(monkeypatch):
    monkeypatch.setattr(socket, "getaddrinfo", _fake_getaddrinfo("8.8.8.8", "10.0.0.5"))
    with pytest.raises(BlockedDestinationError):
        resolve_public_addresses("rebind.example", 80)


def test_resolve_public_addresses_blocks_unresolvable(monkeypatch):
    def fail(*args, **kwargs):
        raise socket.gaierror("nope")

    monkeypatch.setattr(socket, "getaddrinfo", fail)
    with pytest.raises(BlockedDestinationError):
        resolve_public_addresses("not-a-real-host.invalid", 80)


@pytest.mark.parametrize("host", ["0.0.0.0", "100.64.0.1", "169.254.169.254", "[::1]", "::ffff:127.0.0.1"])
def test_looks_local_host_extra_ranges(host):
    assert looks_local_host(host)
