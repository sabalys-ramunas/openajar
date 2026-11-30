import asyncio
import base64
import socket

import pytest

from openajar.env.netproxy import EgressPolicy, Forwarder, Upstream, entry_matches, split_hostport


def test_entry_matching():
    assert entry_matches("example.com", "example.com", 443)
    assert not entry_matches("example.com", "www.example.com", 443)
    assert entry_matches("*.example.com", "www.example.com", 443)
    assert not entry_matches("*.example.com", "example.com", 443)
    assert entry_matches(".example.com", "example.com", 80) and entry_matches(".example.com", "a.example.com", 80)
    assert not entry_matches("example.com", "example.com", 22)
    assert entry_matches("example.com:8443", "example.com", 8443)
    assert not entry_matches("example.com:8443", "example.com", 443)
    assert not entry_matches("example.com", "example.com.evil.net", 443)
    assert split_hostport("[::1]:8080") == ("::1", 8080)
    assert split_hostport("Example.com.") == ("example.com", 443)


def test_policy_decisions():
    p = EgressPolicy(["example.com"], "allow")
    assert p.check("example.com", 443)[0]
    ok, why = p.check("other.org", 443)
    assert not ok and "allowlist" in why
    assert not EgressPolicy([], "deny").check("example.com", 443)[0]
    assert EgressPolicy([], "allow").check("example.com", 443)[0]
    assert not EgressPolicy([], "allow").check("example.com", 25)[0]
    assert not p.check("exa mple.com", 443)[0]


async def _server(handler):
    srv = await asyncio.start_server(handler, "127.0.0.1", 0)
    return srv, srv.sockets[0].getsockname()[1]


async def _forwarder(policy, upstream=None):
    fwd = Forwarder("ws/x", policy, upstream=upstream, connect_timeout=3)
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen()
    port = s.getsockname()[1]
    await fwd.serve(s)
    return fwd, port


async def _request(port, data: bytes, read_all=True) -> bytes:
    r, w = await asyncio.open_connection("127.0.0.1", port)
    w.write(data)
    await w.drain()
    out = await asyncio.wait_for(r.read() if read_all else r.readuntil(b"\r\n\r\n"), 5)
    w.close()
    return out


@pytest.fixture
async def echo():
    async def handle(r, w):
        while data := await r.read(65536):
            w.write(data)
            await w.drain()
        w.close()
    srv, port = await _server(handle)
    yield port
    srv.close()


async def test_connect_tunnel_to_an_explicitly_allowlisted_address(echo):
    fwd, port = await _forwarder(EgressPolicy([f"127.0.0.1:{echo}"], "deny"))
    r, w = await asyncio.open_connection("127.0.0.1", port)
    w.write(f"CONNECT 127.0.0.1:{echo} HTTP/1.1\r\nHost: x\r\n\r\n".encode())
    assert b"200" in await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 5)
    w.write(b"ping")
    assert await asyncio.wait_for(r.readexactly(4), 5) == b"ping"
    w.close()
    assert fwd.stats.allowed == 1 and fwd.stats.bytes_out >= 4
    await fwd.close()


async def test_not_allowlisted_is_refused_with_403():
    fwd, port = await _forwarder(EgressPolicy(["example.com"], "deny"))
    out = await _request(port, b"CONNECT other.org:443 HTTP/1.1\r\n\r\n")
    assert out.startswith(b"HTTP/1.1 403") and b"X-Agentos-Egress: denied" in out and b"allowlist" in out
    assert fwd.stats.denied == 1 and fwd.stats.last_denied == "other.org:443"
    await fwd.close()


async def test_private_and_loopback_destinations_are_refused():
    fwd, port = await _forwarder(EgressPolicy([], "allow"))
    out = await _request(port, b"CONNECT 127.0.0.1:443 HTTP/1.1\r\n\r\n")
    assert out.startswith(b"HTTP/1.1 403") and b"private or local" in out
    out = await _request(port, b"CONNECT localhost:443 HTTP/1.1\r\n\r\n")
    assert out.startswith(b"HTTP/1.1 403")
    await fwd.close()


async def test_plain_http_is_one_request_per_connection():
    seen = []

    async def origin(r, w):
        data = await r.read(65536)
        seen.append(data)
        w.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
        await w.drain()
        w.close()
    srv, oport = await _server(origin)
    fwd, port = await _forwarder(EgressPolicy([f"127.0.0.1:{oport}"], "deny"))
    req = (f"GET http://127.0.0.1:{oport}/a?b=1 HTTP/1.1\r\nHost: 127.0.0.1:{oport}\r\nProxy-Connection: keep-alive\r\n\r\n"
           f"GET http://evil.example/x HTTP/1.1\r\nHost: evil.example\r\n\r\n").encode()
    out = await _request(port, req)
    assert out.endswith(b"ok")
    assert len(seen) == 1
    head = seen[0].decode()
    assert head.startswith("GET /a?b=1 HTTP/1.1") and "Connection: close" in head
    assert "Proxy-Connection" not in head and "evil.example" not in head
    out = await _request(port, f"POST http://127.0.0.1:{oport}/ HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\n".encode())
    assert out.startswith(b"HTTP/1.1 411")
    out = await _request(port, b"GET /relative HTTP/1.1\r\n\r\n")
    assert out.startswith(b"HTTP/1.1 400")
    await fwd.close()
    srv.close()


async def test_chains_to_an_upstream_proxy_with_credentials(echo):
    seen = []

    async def upstream(r, w):
        head = (await r.readuntil(b"\r\n\r\n")).decode()
        seen.append(head)
        if head.startswith("CONNECT"):
            er, ew = await asyncio.open_connection("127.0.0.1", echo)
            w.write(b"HTTP/1.1 200 OK\r\n\r\n")
            await w.drain()

            async def pipe(a, b):
                while data := await a.read(65536):
                    b.write(data)
                    await b.drain()
                b.close()
            await asyncio.gather(pipe(r, ew), pipe(er, w))
        else:
            w.write(b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\n\r\nvia")
            await w.drain()
            w.close()
    srv, uport = await _server(upstream)
    fwd, port = await _forwarder(EgressPolicy(["example.test"], "deny"),
                                 upstream=Upstream("127.0.0.1", uport, "user", "s3cret"))
    r, w = await asyncio.open_connection("127.0.0.1", port)
    w.write(b"CONNECT example.test:443 HTTP/1.1\r\n\r\n")
    assert b"200" in await asyncio.wait_for(r.readuntil(b"\r\n\r\n"), 5)
    w.write(b"hello")
    assert await asyncio.wait_for(r.readexactly(5), 5) == b"hello"
    w.close()
    token = base64.b64encode(b"user:s3cret").decode()
    assert seen[0].startswith("CONNECT example.test:443") and f"Proxy-Authorization: Basic {token}" in seen[0]
    out = await _request(port, b"GET http://example.test/p HTTP/1.1\r\nHost: example.test\r\n\r\n")
    assert out.endswith(b"via")
    assert seen[1].startswith("GET http://example.test/p HTTP/1.1") and token in seen[1]
    out = await _request(port, b"CONNECT nope.test:443 HTTP/1.1\r\n\r\n")
    assert out.startswith(b"HTTP/1.1 403") and len(seen) == 2
    await fwd.close()
    srv.close()


FIREFOX = ("User-Agent: Mozilla/5.0 (X11; Linux x86_64; rv:158.0) Gecko/20100101 Firefox/158.0\r\nAccept: text/html\r\n"
           "Accept-Language: lt,en-US;q=0.9,en;q=0.8\r\nAccept-Encoding: gzip, deflate\r\nConnection: keep-alive\r\n"
           "Upgrade-Insecure-Requests: 1\r\nPriority: u=0, i\r\n\r\n")


async def _answer_of(reader) -> bytes:
    """One answer off a kept connection: its head, and its body by its own length (a chunked one to its end)."""
    head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 3)
    if b"100 Continue" in head:
        head += await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 3)
    if b"chunked" in head:
        return head + await asyncio.wait_for(reader.readuntil(b"0\r\n"), 3) + await reader.readuntil(b"\r\n\r\n")
    length = [int(ln.split(b":")[1]) for ln in head.split(b"\r\n") if ln.lower().startswith(b"content-length")]
    return head + (await asyncio.wait_for(reader.readexactly(length[0]), 3) if length and b" 304 " not in head else b"")


async def test_a_browsers_plain_http_requests_reach_the_origin_as_it_wrote_them_on_a_connection_it_keeps():
    """Firefox's own header lines in its own order, `Connection: keep-alive` among them, and its next request
    on the same connection: an origin that got `Connection: close` at the end, or one connection a request
    from a client that says keep-alive, saw no Firefox. Each answer still ends where it says."""
    seen: list[list[str]] = []
    answers = [b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\nConnection: keep-alive\r\nKeep-Alive: timeout=5\r\n\r\nok",
               b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n3\r\nabc\r\n2;x=1\r\nde\r\n0\r\nX-T: 1\r\n\r\n",
               b"HTTP/1.1 304 Not Modified\r\nETag: \"a\"\r\n\r\n",
               b"HTTP/1.1 100 Continue\r\n\r\nHTTP/1.1 200 OK\r\nContent-Length: 1\r\n\r\nz"]

    async def origin(r, w):
        mine: list[str] = []
        seen.append(mine)
        while True:  # it keeps the connection, as it was asked to
            try:
                mine.append((await r.readuntil(b"\r\n\r\n")).decode())
            except asyncio.IncompleteReadError:
                break
            w.write(answers[sum(len(c) for c in seen) - 1])
            await w.drain()
        w.close()
    srv, oport = await _server(origin)
    fwd, port = await _forwarder(EgressPolicy([f"127.0.0.1:{oport}"], "deny"))
    host = f"Host: 127.0.0.1:{oport}\r\n"
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    got = []
    for path in "abcd":
        writer.write(f"GET http://127.0.0.1:{oport}/{path} HTTP/1.1\r\n{host}{FIREFOX}".encode())
        await writer.drain()
        got.append(await _answer_of(reader))
    assert len(seen) == 1  # four requests, one connection to the origin
    assert seen[0] == [f"GET /{path} HTTP/1.1\r\n{host}{FIREFOX}" for path in "abcd"]  # line for line
    assert got[0] == answers[0] and got[1] == answers[1]  # and the answers as the origin wrote them
    assert got[2] == answers[2] and got[3] == answers[3]
    # a request to a host off the list on the same kept connection is refused like any first one
    writer.write(f"GET http://evil.example/x HTTP/1.1\r\nHost: evil.example\r\n{FIREFOX}".encode())
    await writer.drain()
    assert (await asyncio.wait_for(reader.read(200), 3)).startswith(b"HTTP/1.1 403")
    writer.close()
    assert all("evil.example" not in line for line in seen[0])
    await fwd.close()
    srv.close()


async def test_a_refusal_can_wait_as_an_address_no_site_is_at_does_in_a_browser_with_no_proxy():
    fwd, port = await _forwarder(EgressPolicy([], "deny"))
    began = asyncio.get_running_loop().time()
    out = await _request(port, b"CONNECT 10.255.255.1:443 HTTP/1.1\r\nHost: 10.255.255.1:443\r\n\r\n")
    assert out.startswith(b"HTTP/1.1 403") and asyncio.get_running_loop().time() - began < 0.4  # at once, by default
    fwd.refusal_wait = lambda: 0.6
    began = asyncio.get_running_loop().time()
    out = await _request(port, b"GET http://10.255.255.1/ HTTP/1.1\r\nHost: 10.255.255.1\r\n\r\n")
    assert out.startswith(b"HTTP/1.1 504") and asyncio.get_running_loop().time() - began >= 0.55
    fwd._holding = 16  # as many as may wait are waiting: the next is answered at once
    began = asyncio.get_running_loop().time()
    out = await _request(port, b"GET http://10.255.255.1/ HTTP/1.1\r\nHost: 10.255.255.1\r\n\r\n")
    assert out.startswith(b"HTTP/1.1 403") and asyncio.get_running_loop().time() - began < 0.4
    await fwd.close()


async def test_an_origin_that_closed_a_kept_connection_gets_the_request_on_a_new_one():
    conns = []

    async def origin(r, w):
        conns.append(1)
        await r.readuntil(b"\r\n\r\n")
        w.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
        await w.drain()
        w.close()  # it says nothing of closing, and closes
    srv, oport = await _server(origin)
    fwd, port = await _forwarder(EgressPolicy([f"127.0.0.1:{oport}"], "deny"))
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    for _ in range(2):
        writer.write(f"GET http://127.0.0.1:{oport}/ HTTP/1.1\r\nHost: 127.0.0.1:{oport}\r\n{FIREFOX}".encode())
        await writer.drain()
        assert (await _answer_of(reader)).endswith(b"ok")
        await asyncio.sleep(0.1)
    assert len(conns) == 2
    writer.close()
    await fwd.close()
    srv.close()


async def test_plain_http_through_an_upstream_can_ride_a_tunnel_so_its_credentials_stay_out_of_the_request():
    seen = []

    async def upstream(r, w):
        seen.append((await r.readuntil(b"\r\n\r\n")).decode())
        w.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
        await w.drain()
        seen.append((await r.readuntil(b"\r\n\r\n")).decode())
        w.write(b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\n\r\nvia")
        await w.drain()
        w.close()
    srv, uport = await _server(upstream)
    fwd = Forwarder("ws/x", EgressPolicy(["example.test"], "deny"), connect_timeout=3, tunnel_http=True,
                    upstream=Upstream("127.0.0.1", uport, "user", "s3cret"))
    lsock = socket.socket()
    lsock.bind(("127.0.0.1", 0))
    lsock.listen()
    await fwd.serve(lsock)
    out = await _request(lsock.getsockname()[1],
                         b"GET http://example.test/p?q=1 HTTP/1.1\r\nHost: example.test\r\nX-Mine: 1\r\n\r\n")
    assert out.endswith(b"via")
    assert seen[0].startswith("CONNECT example.test:80 ") and "Proxy-Authorization: Basic " in seen[0]
    assert seen[1].startswith("GET /p?q=1 HTTP/1.1") and "X-Mine: 1" in seen[1]
    assert "proxy-authorization" not in seen[1].lower()
    await fwd.close()
    srv.close()


async def test_an_upstream_that_does_not_answer_is_not_named_to_the_client():
    dead = socket.socket()
    dead.bind(("127.0.0.1", 0))  # bound, never listening: connections are refused
    uport = dead.getsockname()[1]
    fwd, port = await _forwarder(EgressPolicy(["example.test"], "deny"),
                                 upstream=Upstream("127.0.0.1", uport, "user", "s3cret"))
    for request in (b"CONNECT example.test:443 HTTP/1.1\r\n\r\n",
                    b"GET http://example.test/ HTTP/1.1\r\nHost: example.test\r\n\r\n"):
        out = await _request(port, request)
        assert out.startswith(b"HTTP/1.1 502") and b"the upstream proxy did not answer" in out
        assert str(uport).encode() not in out and b"127.0.0.1" not in out
    await fwd.close()
    dead.close()


async def _refusing_upstream(statuses: list[str], asked: list[str]):
    """An upstream that answers each CONNECT with the next status of `statuses` (the last one for good)."""
    async def upstream(r, w):
        asked.append((await r.readuntil(b"\r\n\r\n")).decode().split("\r\n")[0])
        status = statuses.pop(0) if len(statuses) > 1 else statuses[0]
        if status == "200":
            w.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            await w.drain()
            w.write(await r.read(100))  # an echo, so the tunnel is seen to carry bytes
            await w.drain()
        else:
            w.write(f"HTTP/1.1 {status} No\r\nX-Response-Origin: proxy-server\r\nContent-Length: 0\r\n\r\n".encode())
            await w.drain()
        w.close()
    return await _server(upstream)


async def test_an_upstream_that_refuses_for_a_moment_is_asked_again_on_a_new_connection():
    """A proxy with a connection cap answers 403 now and then: one refused request among a page's hundred is
    asked again, so the page does not lose a resource or a navigation."""
    asked: list[str] = []
    srv, uport = await _refusing_upstream(["403", "429", "200"], asked)
    fwd, port = await _forwarder(EgressPolicy(["example.test"], "deny"),
                                 upstream=Upstream("127.0.0.1", uport, "user", "s3cret"))
    fwd.upstream_again_s = ((0.0, 0.01), (0.0, 0.01))
    reader, writer = await asyncio.open_connection("127.0.0.1", port)
    writer.write(b"CONNECT example.test:443 HTTP/1.1\r\n\r\n")
    await writer.drain()
    assert (await reader.readuntil(b"\r\n\r\n")).startswith(b"HTTP/1.1 200")
    writer.write(b"ping")
    await writer.drain()
    assert await reader.read(4) == b"ping"
    assert asked == ["CONNECT example.test:443 HTTP/1.1"] * 3
    writer.close()
    await fwd.close()
    srv.close()


async def test_an_upstream_that_keeps_refusing_or_refuses_the_credentials_is_a_502_with_its_status():
    # 502 and 503 are how an upstream says that a name does not exist or a host cannot be reached: asked again,
    # every failed request of a page would take the waits (the red team's F36)
    for statuses, asks, status in ((["403"], 3, b"403"), (["407"], 1, b"407"), (["404"], 1, b"404"),
                                   (["502"], 1, b"502"), (["503"], 1, b"503")):
        asked: list[str] = []
        srv, uport = await _refusing_upstream(list(statuses), asked)
        fwd, port = await _forwarder(EgressPolicy(["example.test"], "deny"),
                                     upstream=Upstream("127.0.0.1", uport, "user", "s3cret"))
        fwd.upstream_again_s = ((0.0, 0.01), (0.0, 0.01))
        out = await _request(port, b"CONNECT example.test:443 HTTP/1.1\r\n\r\n")
        assert out.startswith(b"HTTP/1.1 502") and b"upstream proxy refused (" + status + b")" in out
        assert len(asked) == asks  # the credentials' refusal and a plain no are final at once
        await fwd.close()
        srv.close()


async def test_plain_http_in_a_tunnel_is_asked_again_too():
    asked: list[str] = []

    async def upstream(r, w):
        asked.append((await r.readuntil(b"\r\n\r\n")).decode().split("\r\n")[0])
        if len(asked) == 1:
            w.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\n\r\n")
        else:
            w.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            await w.drain()
            await r.readuntil(b"\r\n\r\n")
            w.write(b"HTTP/1.1 200 OK\r\nContent-Length: 3\r\n\r\nvia")
        await w.drain()
        w.close()
    srv, uport = await _server(upstream)
    fwd = Forwarder("ws/x", EgressPolicy(["example.test"], "deny"), connect_timeout=3, tunnel_http=True,
                    upstream=Upstream("127.0.0.1", uport, "user", "s3cret"))
    fwd.upstream_again_s = ((0.0, 0.01),)
    lsock = socket.socket()
    lsock.bind(("127.0.0.1", 0))
    lsock.listen()
    await fwd.serve(lsock)
    out = await _request(lsock.getsockname()[1], b"GET http://example.test/ HTTP/1.1\r\nHost: example.test\r\n\r\n")
    assert out.endswith(b"via") and asked == ["CONNECT example.test:80 HTTP/1.1"] * 2
    await fwd.close()
    srv.close()


async def test_a_quiet_forwarder_never_answers_a_plain_http_request_in_its_own_words():
    """A browser's forwarder: a page on an http origin reads the status, body and header names of what its own
    origin answers, and read "openajar egress: ..." and X-Agentos-Egress there (the red team's F32). Quiet, the
    connection is closed with no answer; a CONNECT keeps its answer, which no page reads."""
    asked: list[str] = []
    srv, uport = await _refusing_upstream(["403"], asked)
    fwd, port = await _forwarder(EgressPolicy(["example.test"], "deny"),
                                 upstream=Upstream("127.0.0.1", uport, "user", "s3cret"))
    fwd.upstream_again_s, fwd.tunnel_http, fwd.quiet = (), True, True

    async def said(request: bytes) -> bytes:
        try:
            return await _request(port, request)
        except ConnectionError:
            return b""

    plain = (b"GET http://example.test/ HTTP/1.1\r\nHost: example.test\r\n\r\n",          # the upstream refuses
             b"GET http://not-listed.test/ HTTP/1.1\r\nHost: not-listed.test\r\n\r\n",    # the policy refuses
             b"nonsense\r\n\r\n",                                                        # no request line
             b"POST http://example.test/ HTTP/1.1\r\nTransfer-Encoding: chunked\r\n\r\n",  # a body we do not carry
             b"GET http://example.test/ HTTP/1.1\r\nX-Big: " + b"a" * 70_000 + b"\r\n\r\n")  # past the reader's limit
    for request in plain:
        assert await said(request) == b"", request[:40]
    out = await said(b"CONNECT example.test:443 HTTP/1.1\r\n\r\n")
    assert out.startswith(b"HTTP/1.1 502") and b"upstream proxy refused (403)" in out
    fwd.quiet = False  # a program's forwarder says why, as before
    out = await said(plain[1])
    assert out.startswith(b"HTTP/1.1 403") and b"openajar egress" in out
    await fwd.close()
    srv.close()
