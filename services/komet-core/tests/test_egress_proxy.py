"""The agent engine's one way out (services/komet-egress/proxy.py): public addresses on ports 80 and 443, and nothing else."""
import asyncio
import importlib.util
from pathlib import Path

import pytest

REPO = Path(__file__).resolve().parents[3]
spec = importlib.util.spec_from_file_location("komet_egress", REPO / "services" / "komet-egress" / "proxy.py")
proxy = importlib.util.module_from_spec(spec)
spec.loader.exec_module(proxy)

NAMES = {"example.org": ["93.184.216.34"], "home.example": ["192.168.1.10"], "mixed.example": ["93.184.216.34", "10.0.0.5"],
         "six.example": ["2606:4700::1111"], "local.example": ["127.0.0.1"], "meta.example": ["169.254.169.254"]}


@pytest.mark.parametrize("address, is_public", [
    ("93.184.216.34", True), ("1.1.1.1", True), ("2606:4700::1111", True),
    ("127.0.0.1", False), ("10.1.2.3", False), ("172.17.0.1", False), ("192.168.0.1", False), ("169.254.169.254", False),
    ("100.64.0.1", False), ("0.0.0.0", False), ("224.0.0.1", False), ("255.255.255.255", False), ("::1", False), ("fe80::1", False),
    ("fd00::1", False), ("::ffff:192.168.1.1", False), ("::ffff:10.0.0.1", False), ("not an address", False), ("", False),
])
def test_only_public_addresses_of_the_internet_count_as_public(address, is_public):
    assert proxy.public(address) is is_public


@pytest.mark.parametrize("text, default, wanted", [
    ("example.org:443", 443, ("example.org", 443)), ("Example.ORG.", 80, ("example.org", 80)), ("example.org:80", 443, ("example.org", 80)),
    ("[2606:4700::1111]:443", 443, ("2606:4700::1111", 443)),
])
def test_a_host_and_an_allowed_port_are_read(text, default, wanted):
    assert proxy.target(text, default) == wanted


@pytest.mark.parametrize("text", ["example.org:22", "example.org:8080", "example.org:3090", "example.org:0", "example.org:x", "", ":443",
                                  "user@example.org", "example.org/path", "exa mple.org", "example.org\\x", "a" * 254, "example.org:443:1"])
def test_another_port_or_what_is_not_a_host_is_refused(text):
    with pytest.raises(proxy.Refused):
        proxy.target(text, 443)


class Bench:
    """The proxy on a local port, names looked up from a table, and one origin server standing in for every public address."""

    def __init__(self):
        self.log, self.connected, self.origin_saw = [], [], []

    async def lookup(self, host, port, type=None):
        if host not in NAMES:
            raise OSError("unknown")
        return [(None, None, None, "", (address, port)) for address in NAMES[host]]

    async def connect(self, address, port):
        self.connected.append((address, port))
        return await asyncio.open_connection("127.0.0.1", self.origin_port)

    async def origin(self, reader, writer):
        data = await reader.read(65536)
        self.origin_saw.append(data)
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 5\r\nConnection: close\r\n\r\nhello" if data.startswith(b"GET") else b"echo:" + data)
        await writer.drain()
        writer.close()

    async def __aenter__(self):
        self.origin_server = await asyncio.start_server(self.origin, "127.0.0.1", 0)
        self.origin_port = self.origin_server.sockets[0].getsockname()[1]
        made = proxy.Proxy(lookup=self.lookup, connect=self.connect, log=lambda host, port, verdict: self.log.append((host, port, verdict)))
        self.server = await asyncio.start_server(made.handle, "127.0.0.1", 0, limit=proxy.HEAD_LIMIT)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *_):
        for server in (self.server, self.origin_server):
            server.close()
            await server.wait_closed()

    async def ask(self, head: bytes, then: bytes = b"") -> bytes:
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        writer.write(head)
        await writer.drain()
        if then:
            assert (await reader.readuntil(b"\r\n\r\n")).startswith(b"HTTP/1.1 200")
            writer.write(then)
            await writer.drain()
        data = await asyncio.wait_for(reader.read(65536), 5)
        writer.close()
        return data


def run(coroutine):
    return asyncio.run(coroutine)


def test_a_tunnel_to_a_public_name_is_made_to_the_address_that_was_checked():
    async def scenario():
        async with Bench() as bench:
            assert await bench.ask(b"CONNECT example.org:443 HTTP/1.1\r\nHost: example.org:443\r\n\r\n", b"ping") == b"echo:ping"
            assert bench.connected == [("93.184.216.34", 443)] and bench.log == [("example.org", 443, "let through")]
            assert bench.origin_saw == [b"ping"]  # nothing of the CONNECT request itself goes on
    run(scenario())


def test_a_plain_request_goes_on_without_the_proxys_own_headers_and_without_the_path_in_the_log():
    async def scenario():
        async with Bench() as bench:
            answer = await bench.ask(b"GET http://example.org/a/b?key=secret HTTP/1.1\r\nHost: example.org\r\nProxy-Authorization: Basic abc\r\n"
                                     b"Proxy-Connection: keep-alive\r\nAccept: */*\r\n\r\n")
            assert answer.endswith(b"hello")
            assert bench.origin_saw == [b"GET /a/b?key=secret HTTP/1.1\r\nHost: example.org\r\nAccept: */*\r\nConnection: close\r\n\r\n"]
            assert bench.log == [("example.org", 80, "let through")] and "secret" not in repr(bench.log)
    run(scenario())


@pytest.mark.parametrize("head, why", [
    (b"CONNECT home.example:443 HTTP/1.1\r\n\r\n", "not a public address"),          # the home network
    (b"CONNECT mixed.example:443 HTTP/1.1\r\n\r\n", "not a public address"),         # one private address among public ones
    (b"CONNECT local.example:443 HTTP/1.1\r\n\r\n", "not a public address"),         # this computer
    (b"CONNECT meta.example:80 HTTP/1.1\r\n\r\n", "not a public address"),           # link-local
    (b"CONNECT 192.168.1.1:443 HTTP/1.1\r\n\r\n", "not a public address"),           # an address written out
    (b"CONNECT [::1]:443 HTTP/1.1\r\n\r\n", "not a public address"),
    (b"CONNECT 127.0.0.1:80 HTTP/1.1\r\n\r\n", "not a public address"),
    (b"CONNECT nowhere.example:443 HTTP/1.1\r\n\r\n", "unknown name"),
    (b"CONNECT example.org:22 HTTP/1.1\r\n\r\n", "port not allowed"),
    (b"CONNECT example.org:3090 HTTP/1.1\r\n\r\n", "port not allowed"),
    (b"GET http://home.example/ HTTP/1.1\r\nHost: home.example\r\n\r\n", "not a public address"),
    (b"GET /etc/passwd HTTP/1.1\r\nHost: example.org\r\n\r\n", "not a web address"),
    (b"GET ftp://example.org/ HTTP/1.1\r\n\r\n", "not a web address"),
])
def test_what_is_not_a_public_web_address_is_refused_and_nothing_is_connected(head, why):
    async def scenario():
        async with Bench() as bench:
            answer = await bench.ask(head)
            assert answer.startswith(b"HTTP/1.1 403") and bench.connected == [] and bench.origin_saw == []
            assert len(bench.log) == 1 and bench.log[0][2] == f"refused ({why})"
            assert "passwd" not in repr(bench.log) and (bench.log[0][0] != "?" or why == "not a web address")  # the host is named, a path never
    run(scenario())


@pytest.mark.parametrize("head", [b"hello\r\n\r\n", b"GET http://example.org/\r\n\r\n", b"CONNECT example.org:443 SPDY/3\r\n\r\n"])
def test_what_is_not_a_request_is_answered_as_such(head):
    async def scenario():
        async with Bench() as bench:
            assert (await bench.ask(head)).startswith(b"HTTP/1.1 400") and bench.connected == [] and bench.log == []
    run(scenario())


def test_an_address_that_cannot_be_reached_is_said_so():
    async def scenario():
        async with Bench() as bench:
            async def nothing(address, port):
                raise OSError("no route")
            bench.connect = nothing
            made = proxy.Proxy(lookup=bench.lookup, connect=nothing, log=lambda *line: bench.log.append(line))
            server = await asyncio.start_server(made.handle, "127.0.0.1", 0)
            bench.port = server.sockets[0].getsockname()[1]
            assert (await bench.ask(b"CONNECT six.example:443 HTTP/1.1\r\n\r\n")).startswith(b"HTTP/1.1 502")
            assert bench.log == [("six.example", 443, "not reached")]
            server.close()
            await server.wait_closed()
    run(scenario())


@pytest.mark.parametrize("host", ["update.googleapis.com", "accounts.google.com", "cf.browser-use.com", "clients2.google.com",
                                  "clients2.googleusercontent.com", "edgedl.me.gvt1.com", "UPDATE.googleapis.com."])
def test_a_call_the_engines_browser_makes_by_itself_is_refused_before_the_name_is_looked_up(host):
    async def scenario():
        async with Bench() as bench:
            looked = []

            async def lookup(name, port, type=None):
                looked.append(name)
                return [(None, None, None, "", ("93.184.216.34", port))]
            bench.lookup = lookup
            made = proxy.Proxy(lookup=lookup, connect=bench.connect, log=lambda *line: bench.log.append(line))
            server = await asyncio.start_server(made.handle, "127.0.0.1", 0, limit=proxy.HEAD_LIMIT)
            bench.port = server.sockets[0].getsockname()[1]
            try:
                answer = await bench.ask(f"CONNECT {host}:443 HTTP/1.1\r\n\r\n".encode())
            finally:
                server.close()
                await server.wait_closed()
            assert answer.startswith(b"HTTP/1.1 403") and looked == [] and bench.connected == []
            assert bench.log[0][2] == "refused (a background call nobody asked for)"
    run(scenario())


@pytest.mark.parametrize("host", ["example.org", "google.com", "www.google.com", "notgvt1.com", "duckduckgo.com", "googleapis.com"])
def test_a_name_that_only_resembles_one_of_them_is_not_refused_for_it(host):
    assert proxy.unasked(host) is False
