"""komet-egress: the one way out of the agent engine to the internet, when the owner has switched it on.

The engine has no route out of its own. With the internet on it is given this proxy's address, and the proxy
lets a request through only when it goes to a public address on port 80 or 443. The names it is asked for are
looked up here; if any address a name stands for is private (this computer, the home network, another
container, a link-local or reserved range) the request is refused, and the connection is made to the address
that was checked, so a name cannot change its meaning between the check and the use. Nothing is cached, read
or changed on the way: an https request is a tunnel this proxy cannot see into.

A few names are refused whoever asks (UNASKED): the places the engine's own browser and its library call by
themselves when they start, to look for updates, an account or a logo. Nobody asked for those calls, so they do
not leave this computer; the name is not even looked up.

One line a request goes to standard output: the time, the host and port, and what was decided. A web address's
path is not written down.
"""
from __future__ import annotations

import asyncio
import ipaddress
import socket
import sys
import time

PORTS = (80, 443)
HEAD_LIMIT = 64 * 1024
CONNECT_SECONDS, IDLE_SECONDS, MAX_OPEN = 10.0, 300.0, 128
# The engine's browser asks for these each time it starts, with nothing asked of it. The browser's policy file
# (services/komet-engine/browser-policy.json) stops most of them at the source; the last three still came. A name here,
# and every name under it, is refused before it is looked up.
UNASKED = ("update.googleapis.com", "accounts.google.com", "cf.browser-use.com", "clients2.google.com",
           "clients2.googleusercontent.com", "gvt1.com")
REFUSED = b"HTTP/1.1 403 Forbidden\r\nContent-Type: text/plain\r\nConnection: close\r\n\r\nKOMET does not let the agent reach that address.\n"
BAD = b"HTTP/1.1 400 Bad Request\r\nContent-Type: text/plain\r\nConnection: close\r\n\r\nNot a request this proxy takes.\n"
GONE = b"HTTP/1.1 502 Bad Gateway\r\nContent-Type: text/plain\r\nConnection: close\r\n\r\nThat address could not be reached.\n"


class Refused(Exception):
    pass


def public(address: str) -> bool:
    """A public address of the internet: not this computer, a private or shared network, link-local, multicast or reserved."""
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    if ip.version == 6 and ip.ipv4_mapped is not None:
        ip = ip.ipv4_mapped
    return ip.is_global and not ip.is_multicast


def target(text: str, default: int) -> tuple[str, int]:
    """host and port of `host`, `host:port` or `[v6]:port`; Refused for anything else or a port that is not allowed."""
    text = text.strip()
    if text.startswith("["):
        host, _, rest = text[1:].partition("]")
        port = rest[1:] if rest.startswith(":") else ""
    elif text.count(":") <= 1:
        host, _, port = text.partition(":")
    else:  # an IPv6 address is written in brackets
        raise Refused("not a host")
    if not host or len(host) > 253 or any(ch <= " " or ch in "/\\@#?%" for ch in host):
        raise Refused("not a host")
    try:
        number = int(port) if port else default
    except ValueError:
        raise Refused("not a port") from None
    if number not in PORTS:
        raise Refused("port not allowed")
    return host.lower().rstrip("."), number


def unasked(host: str) -> bool:
    """One of the names the engine's browser calls by itself, or a name under one."""
    return any(host == name or host.endswith("." + name) for name in UNASKED)


async def resolve(host: str, port: int, lookup=None) -> str:
    """One public address of the host. Refused when the name stands for nothing or for any address that is not public,
    or is one nobody asked for (UNASKED)."""
    if unasked(host):
        raise Refused("a background call nobody asked for")
    try:
        ipaddress.ip_address(host)
    except ValueError:
        pass
    else:  # an address written out: it stands for itself
        if not public(host):
            raise Refused("not a public address")
        return host
    loop = asyncio.get_running_loop()
    try:
        found = await (lookup or loop.getaddrinfo)(host, port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        raise Refused("unknown name") from None
    addresses = [item[4][0] for item in found]
    if not addresses or not all(public(address) for address in addresses):
        raise Refused("not a public address")
    return addresses[0]


def say(host: str, port: int, verdict: str) -> None:
    sys.stdout.write(f"{time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime())} {host}:{port} {verdict}\n")
    sys.stdout.flush()


async def pump(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while True:
            data = await asyncio.wait_for(reader.read(65536), IDLE_SECONDS)
            if not data:
                break
            writer.write(data)
            await writer.drain()
    except (TimeoutError, OSError, asyncio.IncompleteReadError):
        pass
    finally:
        try:
            writer.close()
        except OSError:
            pass


class Proxy:
    def __init__(self, *, lookup=None, connect=None, log=say):
        self._lookup, self._connect, self._log, self._open = lookup, connect or asyncio.open_connection, log, 0

    async def handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if self._open >= MAX_OPEN:
            writer.close()
            return
        self._open += 1
        host, port = "?", 0
        try:
            try:
                head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), CONNECT_SECONDS)
            except (TimeoutError, asyncio.IncompleteReadError, asyncio.LimitOverrunError, OSError):
                writer.write(BAD)
                return
            lines = head.decode("latin-1").split("\r\n")
            parts = lines[0].split(" ")
            if len(parts) != 3 or not parts[2].startswith("HTTP/1."):
                writer.write(BAD)
                return
            method, where = parts[0].upper(), parts[1]
            try:
                if method == "CONNECT":
                    host = "".join(ch for ch in where[:120] if " " < ch < "\x7f")  # what was asked for, should it be refused
                    host, port = target(where, 443)
                    first = b""
                else:
                    if not where.lower().startswith("http://"):
                        raise Refused("not a web address")
                    authority, _, path = where[7:].partition("/")
                    host = "".join(ch for ch in authority[:120] if " " < ch < "\x7f")
                    host, port = target(authority, 80)
                    kept = [line for line in lines[1:] if line and not line.lower().startswith(("proxy-", "connection:"))]
                    first = ("\r\n".join([f"{parts[0]} /{path} {parts[2]}", *kept, "Connection: close"]) + "\r\n\r\n").encode("latin-1")
                address = await resolve(host, port, self._lookup)
            except Refused as why:
                self._log(host, port, f"refused ({why})")
                writer.write(REFUSED)
                return
            try:
                far_reader, far_writer = await asyncio.wait_for(self._connect(address, port), CONNECT_SECONDS)
            except (TimeoutError, OSError):
                self._log(host, port, "not reached")
                writer.write(GONE)
                return
            self._log(host, port, "let through")
            if method == "CONNECT":
                writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
                await writer.drain()
            else:
                far_writer.write(first)
                await far_writer.drain()
            await asyncio.gather(pump(reader, far_writer), pump(far_reader, writer))
        finally:
            self._open -= 1
            try:
                await writer.drain()
            except OSError:
                pass
            writer.close()


async def main(port: int = 3128) -> None:
    server = await asyncio.start_server(Proxy().handle, "0.0.0.0", port, limit=HEAD_LIMIT)
    async with server:
        await server.serve_forever()


if __name__ == "__main__":
    asyncio.run(main())
