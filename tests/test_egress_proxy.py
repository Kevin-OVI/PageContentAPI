import asyncio

import pytest
from aiohttp import web

from page_content_api.browser.egress_proxy import EgressProxy


def _allow_loopback(host, port):
    return ["127.0.0.1"]


async def _send(proxy_url: str, request: bytes) -> bytes:
    host, port = proxy_url.removeprefix("http://").split(":")
    reader, writer = await asyncio.open_connection(host, int(port))
    writer.write(request)
    await writer.drain()
    data = await asyncio.wait_for(reader.read(), 5)
    writer.close()
    return data


@pytest.fixture
async def origin():
    async def hello(request):
        return web.Response(text="hello from origin")

    app = web.Application()
    app.router.add_get("/hello", hello)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    yield port
    await runner.cleanup()


@pytest.fixture
async def blocking_proxy():
    proxy = EgressProxy()  # real resolver: loopback must be refused
    url = await proxy.start()
    yield url
    await proxy.close()


@pytest.fixture
async def permissive_proxy():
    proxy = EgressProxy(resolver=_allow_loopback)
    url = await proxy.start()
    yield url
    await proxy.close()


@pytest.mark.asyncio
async def test_blocks_connect_to_loopback(blocking_proxy, origin):
    response = await _send(blocking_proxy, f"CONNECT 127.0.0.1:{origin} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
    assert response.startswith(b"HTTP/1.1 403")


@pytest.mark.asyncio
async def test_blocks_plain_http_to_loopback(blocking_proxy, origin):
    response = await _send(
        blocking_proxy,
        f"GET http://127.0.0.1:{origin}/hello HTTP/1.1\r\nHost: 127.0.0.1:{origin}\r\n\r\n".encode(),
    )
    assert response.startswith(b"HTTP/1.1 403")
    assert b"hello from origin" not in response


@pytest.mark.asyncio
async def test_blocks_metadata_address(blocking_proxy):
    response = await _send(blocking_proxy, b"GET http://169.254.169.254/latest HTTP/1.1\r\nHost: x\r\n\r\n")
    assert response.startswith(b"HTTP/1.1 403")


@pytest.mark.asyncio
async def test_rejects_malformed_and_non_proxy_requests(blocking_proxy):
    assert (await _send(blocking_proxy, b"GET /relative HTTP/1.1\r\nHost: x\r\n\r\n")).startswith(b"HTTP/1.1 400")
    assert (await _send(blocking_proxy, b"GET ftp://example.com/ HTTP/1.1\r\n\r\n")).startswith(b"HTTP/1.1 400")
    assert (await _send(blocking_proxy, b"CONNECT example.com HTTP/1.1\r\n\r\n")).startswith(b"HTTP/1.1 400")
    assert (await _send(blocking_proxy, b"garbage\r\n\r\n")).startswith(b"HTTP/1.1 400")


@pytest.mark.asyncio
async def test_forwards_plain_http_to_vetted_address(permissive_proxy, origin):
    response = await _send(
        permissive_proxy,
        f"GET http://rebind.example:{origin}/hello HTTP/1.1\r\nHost: rebind.example:{origin}\r\n"
        f"Proxy-Connection: keep-alive\r\n\r\n".encode(),
    )
    assert response.startswith(b"HTTP/1.1 200")
    assert response.endswith(b"hello from origin")


@pytest.mark.asyncio
async def test_connect_tunnel_to_vetted_address(permissive_proxy, origin):
    host, port = permissive_proxy.removeprefix("http://").split(":")
    reader, writer = await asyncio.open_connection(host, int(port))
    writer.write(f"CONNECT rebind.example:{origin} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
    await writer.drain()
    established = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 5)
    assert established.startswith(b"HTTP/1.1 200")

    writer.write(f"GET /hello HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n".encode())
    await writer.drain()
    body = await asyncio.wait_for(reader.read(), 5)
    writer.close()
    assert body.endswith(b"hello from origin")

