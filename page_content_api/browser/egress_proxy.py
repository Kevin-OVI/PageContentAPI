"""Local filtering forward proxy that Chrome is forced through.

The initial URL check in the route cannot see what the browser does afterwards (HTTP redirects,
JS navigations, iframes, subresources, DNS rebinding). Every connection Chrome opens goes through
this proxy, which resolves the destination itself, refuses anything that is not a public address,
and connects to the very address it vetted.
"""
import asyncio
import logging
from typing import Callable
from urllib.parse import urlsplit

from ..validation import BlockedDestinationError, resolve_public_addresses

LOGGER = logging.getLogger(__name__)

_HEAD_TIMEOUT_SECONDS = 15
_CONNECT_TIMEOUT_SECONDS = 10
_IDLE_TIMEOUT_SECONDS = 120
_CHUNK_SIZE = 65536

# Hop-by-hop headers that must not be forwarded to the origin.
_DROPPED_HEADERS = {"connection", "proxy-connection", "proxy-authorization", "keep-alive"}

_Resolver = Callable[[str, int | None], list[str]]


class _BadRequest(Exception):
    pass


def _parse_authority(authority: str, default_port: int | None) -> tuple[str, int]:
    if authority.startswith("["):
        host, _, rest = authority[1:].partition("]")
        port_text = rest.removeprefix(":")
    else:
        host, _, port_text = authority.rpartition(":") if ":" in authority else (authority, "", "")
    if not host:
        raise _BadRequest("Missing host")
    if port_text:
        if not port_text.isdigit():
            raise _BadRequest("Invalid port")
        port = int(port_text)
    elif default_port is not None:
        port = default_port
    else:
        raise _BadRequest("Missing port")
    if not 0 < port < 65536:
        raise _BadRequest("Invalid port")
    return host, port


async def _respond(writer: asyncio.StreamWriter, status: int, reason: str) -> None:
    try:
        writer.write(
            f"HTTP/1.1 {status} {reason}\r\nContent-Length: 0\r\nConnection: close\r\n\r\n".encode("latin-1"),
        )
        await writer.drain()
    except OSError:
        pass


async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while True:
            chunk = await asyncio.wait_for(reader.read(_CHUNK_SIZE), _IDLE_TIMEOUT_SECONDS)
            if not chunk:
                break
            writer.write(chunk)
            await writer.drain()
    except (OSError, asyncio.TimeoutError):
        pass
    finally:
        try:
            if writer.can_write_eof():
                writer.write_eof()
        except OSError:
            pass


class EgressProxy:
    def __init__(self, resolver: _Resolver = resolve_public_addresses, host: str = "127.0.0.1"):
        self._resolver = resolver
        self._host = host
        self._server: asyncio.Server | None = None
        self._tasks: set[asyncio.Task] = set()

    async def start(self) -> str:
        self._server = await asyncio.start_server(self._handle, self._host, 0)
        port = self._server.sockets[0].getsockname()[1]
        url = f"http://{self._host}:{port}"
        LOGGER.info("Egress proxy listening on %s", url)
        return url

    async def close(self) -> None:
        if self._server is None:
            return
        self._server.close()
        tasks = list(self._tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self._server.wait_closed()
        self._server = None
        LOGGER.info("Egress proxy closed")

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task is not None:
            self._tasks.add(task)
        try:
            await self._serve(reader, writer)
        except asyncio.CancelledError:
            pass
        except Exception:  # pragma: no cover - defensive fallback
            LOGGER.exception("Egress proxy failure")
        finally:
            writer.close()
            if task is not None:
                self._tasks.discard(task)

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), _HEAD_TIMEOUT_SECONDS)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, asyncio.TimeoutError, OSError):
            await _respond(writer, 400, "Bad Request")
            return

        lines = head[:-4].decode("latin-1").split("\r\n")
        parts = lines[0].split(" ")
        if len(parts) != 3 or not parts[2].startswith("HTTP/1."):
            await _respond(writer, 400, "Bad Request")
            return
        method, target, _version = parts

        try:
            if method.upper() == "CONNECT":
                host, port = _parse_authority(target, None)
                forwarded_head = None
            else:
                split = urlsplit(target)
                if split.scheme != "http" or not split.netloc:
                    raise _BadRequest("Only absolute http:// URLs are proxied")
                if "@" in split.netloc:
                    raise _BadRequest("Userinfo is not allowed")
                host, port = _parse_authority(split.netloc, 80)
                path = split.path or "/"
                if split.query:
                    path += f"?{split.query}"
                headers = [
                    line for line in lines[1:]
                    if line and line.partition(":")[0].strip().lower() not in _DROPPED_HEADERS
                ]
                forwarded_head = "\r\n".join([f"{method} {path} HTTP/1.1", *headers, "Connection: close", "", ""])
        except _BadRequest as exc:
            LOGGER.warning("Egress proxy rejected malformed request %r: %s", lines[0][:200], exc)
            await _respond(writer, 400, "Bad Request")
            return

        try:
            addresses = await asyncio.to_thread(self._resolver, host, port)
        except BlockedDestinationError as exc:
            LOGGER.warning("Egress proxy blocked %s:%d: %s", host, port, exc)
            await _respond(writer, 403, "Forbidden")
            return

        upstream = await self._connect(addresses, port)
        if upstream is None:
            await _respond(writer, 502, "Bad Gateway")
            return
        upstream_reader, upstream_writer = upstream

        try:
            if forwarded_head is None:
                writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
                await writer.drain()
            else:
                upstream_writer.write(forwarded_head.encode("latin-1"))
                await upstream_writer.drain()

            await asyncio.gather(_pipe(reader, upstream_writer), _pipe(upstream_reader, writer))
        finally:
            upstream_writer.close()
        return

    @staticmethod
    async def _connect(
            addresses: list[str],
            port: int,
    ) -> tuple[asyncio.StreamReader, asyncio.StreamWriter] | None:
        for address in addresses:
            try:
                return await asyncio.wait_for(asyncio.open_connection(address, port), _CONNECT_TIMEOUT_SECONDS)
            except (OSError, asyncio.TimeoutError):
                continue
        return None
