"""The egress forwarder: the only way out of an isolated lane.

An isolated lane has its own network namespace with nothing but loopback. The node opens a
listening socket *inside* that namespace (127.0.0.1:3128) and serves it from the host side
with this forwarder, so proxy-aware programs (HTTP_PROXY / HTTPS_PROXY) can reach allowlisted
hosts and everything else (direct TCP, UDP, DNS) has no route at all.

- CONNECT host:port for HTTPS (and any TLS), absolute-form requests for plain HTTP.
- The allowlist is enforced on the host name the client asked for. Names are resolved on
  the host, and the resolved address must be public unless the entry is an explicit IP,
  so a lane cannot reach the node's own loopback services or the private network.
- Optionally chains to an upstream proxy with credentials (the lane's identity proxy); the
  credentials never enter the lane.
- Plain HTTP is forwarded one request per connection (Connection: close, bodies only by
  Content-Length), so pipelining cannot smuggle a second request to another host.
"""

from __future__ import annotations

import asyncio
import base64
import ipaddress
import logging
import random
import socket
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

from openajar.env.models import EgressStats

log = logging.getLogger("openajar.env.netproxy")

DEFAULT_PORTS = frozenset({80, 443})
HOP_HEADERS = {"proxy-connection", "proxy-authorization", "connection", "keep-alive", "te", "trailer",
               "upgrade"}


def split_hostport(target: str, default_port: int = 443) -> tuple[str, int]:
    target = target.strip()
    if target.startswith("["):
        host, _, rest = target[1:].partition("]")
        port = int(rest[1:]) if rest.startswith(":") else default_port
        return host.lower(), port
    if target.count(":") == 1:
        host, port = target.rsplit(":", 1)
        return host.lower().rstrip("."), int(port)
    return target.lower().rstrip("."), default_port


def _is_ip(host: str) -> bool:
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        return False


def entry_matches(entry: str, host: str, port: int) -> bool:
    e_host, e_port = (entry.rsplit(":", 1) if entry.count(":") == 1 else (entry, None))
    if e_port is not None:
        if int(e_port) != port:
            return False
    elif port not in DEFAULT_PORTS:
        return False
    if e_host.startswith("*."):
        return host.endswith(e_host[1:])
    if e_host.startswith("."):
        return host == e_host[1:] or host.endswith(e_host)
    return host == e_host


@dataclass
class EgressPolicy:
    allowlist: list[str]
    default: str = "allow"           # what an empty allowlist means: "allow" (public hosts) or "deny"
    allow_private: bool = False      # tests only

    def check(self, host: str, port: int) -> tuple[bool, str]:
        if not host or any(c in host for c in " /\\@"):
            return False, "malformed host"
        if self.allowlist:
            if any(entry_matches(e, host, port) for e in self.allowlist):
                return True, "allowlisted"
            return False, f"{host}:{port} is not on this lane's allowlist"
        if self.default == "deny":
            return False, "this lane allows no egress (empty allowlist)"
        if port not in DEFAULT_PORTS:
            return False, f"port {port} is not allowed (only 80 and 443 without an allowlist entry)"
        return True, "open egress"

    def explicit_ip(self, host: str) -> bool:
        return any(e.split(":")[0] == host for e in self.allowlist)


@dataclass
class Upstream:
    host: str
    port: int
    username: str | None = None
    password: str | None = None

    def auth_header(self) -> str:
        if not self.username:
            return ""
        token = base64.b64encode(f"{self.username}:{self.password or ''}".encode()).decode()
        return f"Proxy-Authorization: Basic {token}\r\n"


# How an upstream refuses for a moment (_tunnelled): its own no to this client. Not 502 or 503, which is how it
# says that a name does not exist or a host cannot be reached: asked again, every failed request of a page
# took the waits below, 1.9 s for a made-up name where the proxy alone takes 0.1 s (the red team's F36).
UPSTREAM_BUSY = frozenset({"403", "429"})
UPSTREAM_AGAIN_S = ((0.3, 0.6), (0.9, 1.5))  # the waits before it is asked again, each drawn from its range
REFUSALS_HELD = 16  # refused clients kept waiting at once (Forwarder.refusal_wait)


class _Stale(Exception):
    """An origin connection kept from an earlier request was closed by the origin meanwhile."""


class _Kept:
    """The origin connection a client's connection keeps between its plain-http requests."""

    def __init__(self) -> None:
        self.key: tuple[str, int] | None = None
        self.streams: tuple[asyncio.StreamReader, asyncio.StreamWriter] | None = None

    def take(self, key: tuple[str, int]) -> tuple[asyncio.StreamReader, asyncio.StreamWriter] | None:
        """The kept connection when it goes to `key` and is still open; any other is closed."""
        streams, was = self.streams, self.key
        self.key = self.streams = None
        if streams is None:
            return None
        if was == key and not streams[1].is_closing() and not streams[0].at_eof():
            return streams
        streams[1].close()
        return None

    def keep(self, key: tuple[str, int], reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.close()
        self.key, self.streams = key, (reader, writer)

    def close(self) -> None:
        if self.streams is not None:
            self.streams[1].close()
        self.key = self.streams = None


class Forwarder:
    def __init__(self, lane_id: str, policy: EgressPolicy, *, upstream: Upstream | None = None,
                 on_event: Callable[[dict], None] | None = None, max_conns: int = 64,
                 idle_timeout: float = 300.0, connect_timeout: float = 15.0, tunnel_http: bool = False):
        self.lane_id = lane_id
        self.policy = policy
        self.upstream = upstream
        # Plain http through the upstream as a CONNECT to the host's port, then the request in origin form:
        # the upstream's credentials are then never in a request whose target and headers the client chose
        # (a proxy that passed Proxy-Authorization on would hand them to that host).
        self.tunnel_http = tunnel_http
        self.refusal_wait: Callable[[], float] | None = None  # seconds a refused client waits (_refused); None: none
        self.upstream_again_s: tuple[tuple[float, float], ...] = UPSTREAM_AGAIN_S  # before a busy upstream is asked again
        # A browser's own forwarder (browserproxy.as_a_browsers): a plain-http request is never answered in
        # words of ours. A page on an http origin reads the status, the body and the header names of what its
        # own origin answers, and read "openajar egress: ..." with X-Agentos-Egress there (the red team's F32).
        # Its connection is closed with no answer instead, which is what a browser with no proxy has when a
        # connection fails. A CONNECT keeps its answer: no page reads a proxy's answer to a CONNECT.
        self.quiet = False
        self._tunnels: set[asyncio.StreamWriter] = set()  # clients that asked for a CONNECT
        self._holding = 0
        self.on_event = on_event
        self.idle_timeout = idle_timeout
        self.connect_timeout = connect_timeout
        self.stats = EgressStats()
        self._sem = asyncio.Semaphore(max_conns)
        self._servers: list[asyncio.Server] = []
        self._tasks: set[asyncio.Task] = set()

    async def serve(self, sock) -> asyncio.Server:
        """Serve a listening socket (typically created inside the lane's network namespace)."""
        sock.setblocking(False)
        server = await asyncio.start_server(self._client, sock=sock)
        self._servers.append(server)
        return server

    async def close(self) -> None:
        for s in self._servers:
            s.close()
        for t in list(self._tasks):
            t.cancel()
        for s in self._servers:
            try:
                await asyncio.wait_for(s.wait_closed(), 2)
            except Exception:  # noqa: BLE001
                log.debug("forwarder for %s closed with open clients", self.lane_id)
        self._servers.clear()

    # ------------------------------------------------------------------ internals
    def _event(self, host: str, port: int, allowed: bool, reason: str) -> None:
        if allowed:
            self.stats.allowed += 1
        else:
            self.stats.denied += 1
            self.stats.last_denied = f"{host}:{port}"
        if self.on_event:
            try:
                self.on_event({"lane": self.lane_id, "host": host, "port": port, "allowed": allowed,
                               "reason": reason})
            except Exception:
                log.exception("egress event hook failed")

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        task = asyncio.current_task()
        if task:
            self._tasks.add(task)
        try:
            if self._sem.locked():
                await self._reply(writer, 503, "too many connections from this lane")
                return
            async with self._sem:
                await self._handle(reader, writer)
        except (TimeoutError, ConnectionError, asyncio.IncompleteReadError):
            pass
        except asyncio.CancelledError:
            pass
        except Exception:
            log.exception("forwarder error")
        finally:
            if task:
                self._tasks.discard(task)
            writer.close()

    async def _refused(self, writer: asyncio.StreamWriter, why: str) -> None:
        """A destination this forwarder does not carry: 403 at once. With `refusal_wait` (a browser's own
        forwarder on an open network, where the only refusals are addresses no site can be at) the client waits
        first, as a browser with no proxy waits on such an address, and gets a gateway's timeout: an answer in
        milliseconds told a page that a filtering proxy sits beside the browser (the red team's
        proxy.private_answer). At most REFUSALS_HELD wait at once; the rest are answered at once."""
        wait = self.refusal_wait
        if wait is None or self._holding >= REFUSALS_HELD:
            await self._reply(writer, 403, why)
            return
        self._holding += 1
        try:
            await asyncio.sleep(max(0.0, float(wait())))
        finally:
            self._holding -= 1
        await self._reply(writer, 504, why)

    def _muted(self, writer: asyncio.StreamWriter, status: int, message: str) -> bool:
        """True when this answer must not be written (`quiet`, and the client did not ask for a CONNECT): the
        connection is dropped, and the reason goes to the log."""
        if not self.quiet or writer in self._tunnels:
            return False
        log.info("forwarder for %s: closed a plain-http request with no answer (%d: %s)", self.lane_id, status, message)
        transport = writer.transport
        if transport is not None:
            transport.abort()
        return True

    async def _reply(self, writer: asyncio.StreamWriter, status: int, message: str) -> None:
        if self._muted(writer, status, message):
            return
        reason = {400: "Bad Request", 403: "Forbidden", 411: "Length Required", 431: "Headers Too Large",
                  502: "Bad Gateway", 503: "Service Unavailable", 504: "Gateway Timeout"}.get(status, "Error")
        body = f"openajar egress: {message}\n".encode()
        writer.write(f"HTTP/1.1 {status} {reason}\r\nContent-Type: text/plain\r\nX-Agentos-Egress: denied\r\n"
                     f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body)
        try:
            await writer.drain()
        except ConnectionError:
            pass

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        """One client connection: a CONNECT, or plain-http requests one after another while the client keeps it
        (a browser's keep-alive; each one is checked against the policy as the first was)."""
        kept = _Kept()
        try:
            first = True
            while True:
                try:
                    head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 30 if first else self.idle_timeout)
                except asyncio.LimitOverrunError:
                    await self._reply(writer, 431, "request headers too large")
                    return
                except (asyncio.IncompleteReadError, TimeoutError):
                    if first:
                        raise
                    return  # the client is done with the connection it kept
                lines = head.decode("latin-1").split("\r\n")
                try:
                    method, target, version = lines[0].split(" ", 2)
                except ValueError:
                    await self._reply(writer, 400, "malformed request line")
                    return
                headers = [h for h in lines[1:] if h]
                if method.upper() == "CONNECT":
                    kept.close()
                    self._tunnels.add(writer)
                    try:
                        await self._connect(reader, writer, target)
                    finally:
                        self._tunnels.discard(writer)
                    return
                if not await self._http(reader, writer, method, target, version, headers, kept):
                    return
                first = False
        finally:
            kept.close()

    async def _resolve(self, host: str, port: int) -> list[str]:
        if _is_ip(host):
            addrs = [host]
        else:
            loop = asyncio.get_running_loop()
            infos = await asyncio.wait_for(loop.getaddrinfo(host, port, type=socket.SOCK_STREAM), self.connect_timeout)
            addrs = list(dict.fromkeys(i[4][0] for i in infos))
        if self.policy.allow_private or self.policy.explicit_ip(host):
            return addrs
        public = [a for a in addrs if ipaddress.ip_address(a).is_global]
        return public

    async def _open(self, host: str, port: int):
        """Connect to the target (directly) or to the upstream proxy. Returns (reader, writer)."""
        if self.upstream:
            return await asyncio.wait_for(asyncio.open_connection(self.upstream.host, self.upstream.port),
                                          self.connect_timeout)
        addrs = await self._resolve(host, port)
        if not addrs:
            raise PermissionError(f"{host} resolves only to private or local addresses")
        last: Exception | None = None
        for addr in addrs:
            try:
                return await asyncio.wait_for(asyncio.open_connection(addr, port), self.connect_timeout)
            except (TimeoutError, OSError) as e:
                last = e
        raise ConnectionError(f"cannot reach {host}:{port}: {last}")

    def _unreachable(self, e: BaseException) -> str:
        """The 502's words for a connection that did not open. With an upstream the error names the upstream's
        own address, which is the owner's to know: it goes to the log here, never to the client."""
        if not self.upstream:
            return str(e)
        log.info("forwarder for %s: its upstream proxy did not answer: %s", self.lane_id, e)
        return "the upstream proxy did not answer"

    async def _ask_tunnel(self, up_r, up_w, host: str, port: int) -> str | None:
        """CONNECT host:port at the upstream, with its credentials. None when the tunnel is open, else the
        upstream's status ("000" for an answer that is no HTTP). No answer raises."""
        assert self.upstream is not None
        hp = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
        up_w.write(f"CONNECT {hp} HTTP/1.1\r\nHost: {hp}\r\n{self.upstream.auth_header()}\r\n".encode())
        await up_w.drain()
        try:
            resp = await asyncio.wait_for(up_r.readuntil(b"\r\n\r\n"), self.connect_timeout)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError) as e:
            raise ConnectionError("the upstream closed before it answered") from e
        status = resp.split(b" ", 2)[1].decode(errors="replace") if b" " in resp else "000"
        return None if status == "200" else status

    async def _tunnelled(self, host: str, port: int):
        """A tunnel to host:port through the upstream: (reader, writer), or the status it refused with. An
        upstream that refuses as a busy one does (UPSTREAM_BUSY: a connection cap, a moment's overload) is
        asked again on a new connection after a short wait, so one refused request among a page's hundred is
        not a resource the page lost or a navigation that failed. A refusal of the credentials (407) and every
        other status is final at once."""
        status = "000"
        for wait in (None, *self.upstream_again_s):
            if wait is not None:
                await asyncio.sleep(random.uniform(*wait))
            up_r, up_w = await self._open(host, port)
            try:
                refused = await self._ask_tunnel(up_r, up_w, host, port)
            except BaseException:
                up_w.close()
                raise
            if refused is None:
                return up_r, up_w
            up_w.close()
            status = refused
            if status not in UPSTREAM_BUSY:
                break
        return status

    async def _reach(self, writer, host: str, port: int, *, tunnel: bool):
        """The connection one request goes out on: to the target itself, to the upstream, or (tunnel) through
        the upstream's CONNECT. None when it did not open: the client then has its refusal or its 502."""
        try:
            got = await self._tunnelled(host, port) if tunnel else await self._open(host, port)
        except PermissionError as e:
            self._event(host, port, False, str(e))
            await self._refused(writer, str(e))
            return None
        except (TimeoutError, OSError, ConnectionError) as e:
            await self._reply(writer, 502, self._unreachable(e))
            return None
        if isinstance(got, str):
            await self._reply(writer, 502, f"upstream proxy refused ({got})")
            return None
        return got

    async def _connect(self, reader, writer, target: str) -> None:
        try:
            host, port = split_hostport(target, 443)
        except ValueError:
            await self._reply(writer, 400, "malformed CONNECT target")
            return
        ok, why = self.policy.check(host, port)
        self._event(host, port, ok, why)
        if not ok:
            await self._refused(writer, why)
            return
        up = await self._reach(writer, host, port, tunnel=self.upstream is not None)
        if up is None:
            return
        up_r, up_w = up
        try:
            writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
            await writer.drain()
            await self._splice(reader, writer, up_r, up_w)
        finally:
            up_w.close()

    async def _http(self, reader, writer, method: str, target: str, version: str, headers: list[str],
                    kept: _Kept | None = None) -> bool:
        """One plain-http request. True when the client's connection may carry another (it asked to keep it, and
        the answer ended where it said it would); the origin's connection then waits in `kept` for it."""
        u = urlsplit(target)
        if u.scheme != "http" or not u.hostname:
            await self._reply(writer, 400, "only absolute http:// requests or CONNECT are accepted")
            return False
        host, port = u.hostname.lower().rstrip("."), u.port or 80
        ok, why = self.policy.check(host, port)
        self._event(host, port, ok, why)
        if not ok:
            await self._refused(writer, why)
            return False
        length = 0
        out_headers = []
        kept_alive = False
        for h in headers:
            name, _, value = h.partition(":")
            lname = name.strip().lower()
            if lname == "connection" and value.strip().lower() == "keep-alive" and not kept_alive:
                # a browser's own line, kept as it wrote it and where it wrote it: an origin that got
                # `Connection: close` at the end of the headers saw a request no Firefox sends. The answer
                # is read to its own end here (_answer), and the connection is kept as the line says.
                out_headers.append(h)
                kept_alive = True
                continue
            if lname in HOP_HEADERS:
                continue
            if lname == "transfer-encoding":
                await self._reply(writer, 411, "chunked request bodies are not forwarded; send Content-Length")
                return False
            if lname == "content-length":
                try:
                    length = int(value.strip())
                except ValueError:
                    await self._reply(writer, 400, "bad Content-Length")
                    return False
            out_headers.append(h)
        if not any(h.lower().startswith("host:") for h in out_headers):
            out_headers.insert(0, f"Host: {u.netloc}")
        if not kept_alive:
            out_headers.append("Connection: close")
        if self.upstream and not self.tunnel_http:
            line = f"{method} {target} {version}\r\n"
            extra = self.upstream.auth_header()
        else:
            path = u.path or "/"
            if u.query:
                path += "?" + u.query
            line = f"{method} {path} {version}\r\n"
            extra = ""
        request = (line + "\r\n".join(out_headers) + "\r\n" + extra + "\r\n").encode("latin-1")
        # the origin's connection this client kept from its request before, when it is to the same place: a
        # browser sends a page's requests on a few connections, and an origin that saw one connection a request
        # from a client that says keep-alive saw no browser
        waiting = kept.take((host, port)) if kept is not None and kept_alive else None
        for _attempt in range(2):
            up = waiting or await self._reach(writer, host, port, tunnel=bool(self.upstream and self.tunnel_http))
            if up is None:
                return False
            up_r, up_w = up
            again = False
            try:
                up_w.write(request)
                await up_w.drain()
                body = asyncio.create_task(self._copy(reader, up_w, limit=length, eof=False, out=True))
                try:
                    if kept_alive:
                        again = await self._answer(up_r, writer, method, reused=waiting is not None and not length)
                    else:
                        await self._copy(up_r, writer, limit=None, eof=True, out=False)
                finally:
                    if not body.done():  # the answer came before the request's body was through: nothing to keep
                        body.cancel()
                        again = False
                if again and kept is not None:
                    kept.keep((host, port), up_r, up_w)
                    return True
                return False
            except _Stale:
                waiting = None  # the origin had closed the kept connection: once more, on a new one
            finally:
                if not (again and kept is not None):
                    up_w.close()
        return False

    async def _answer(self, up_r: asyncio.StreamReader, writer: asyncio.StreamWriter, method: str, *,
                      reused: bool = False) -> bool:
        """One answer from an origin that was asked to keep the connection, passed on as the origin wrote it, up
        to its own end (its Content-Length, its last chunk, or the origin's close when it names neither), since
        the origin will not close after it. True when both connections can carry another request. `reused`: on
        a connection kept from an earlier request, an origin that closed it meanwhile raises _Stale."""
        try:
            while True:
                head = await asyncio.wait_for(up_r.readuntil(b"\r\n\r\n"), self.idle_timeout)
                lines = head[:-4].split(b"\r\n")
                status = int(lines[0].split(b" ", 2)[1])
                self.stats.bytes_in += len(head)
                writer.write(head)
                await writer.drain()
                if not 100 <= status < 200 or status == 101:
                    break  # 100 Continue and the like: the answer itself follows
        except asyncio.LimitOverrunError:  # headers past the reader's limit: as it comes, to the origin's close
            await self._copy(up_r, writer, limit=None, eof=True, out=False)
            return False
        except asyncio.IncompleteReadError as e:  # the origin closed inside its headers: what there was
            if reused and not e.partial:
                raise _Stale from None
            writer.write(e.partial)
            return False
        except (ValueError, IndexError):
            raise ConnectionError("the origin's answer is no HTTP response") from None
        seen: dict[bytes, bytes] = {}
        for line in lines[1:]:
            name, _, value = line.partition(b":")
            seen.setdefault(name.strip().lower(), value.strip())
        closing = b"close" in seen.get(b"connection", b"").lower() or lines[0].startswith(b"HTTP/1.0")
        if method.upper() == "HEAD" or status in (204, 304):
            return not closing
        if b"chunked" in seen.get(b"transfer-encoding", b"").lower():
            return await self._chunks(up_r, writer) and not closing
        if b"content-length" in seen:
            try:
                left = int(seen[b"content-length"])
            except ValueError:
                raise ConnectionError("the origin's Content-Length is no number") from None
            return await self._copy(up_r, writer, limit=left, eof=False, out=False) == left and not closing
        await self._copy(up_r, writer, limit=None, eof=True, out=False)
        return False

    async def _chunks(self, up_r: asyncio.StreamReader, writer: asyncio.StreamWriter) -> bool:
        """A chunked body, as it is, up to and with its last chunk and trailers. True when it ended there."""
        while True:
            line = await asyncio.wait_for(up_r.readline(), self.idle_timeout)
            if not line:
                return False
            writer.write(line)
            try:
                size = int(line.split(b";", 1)[0].strip() or b"0", 16)
            except ValueError:
                raise ConnectionError("the origin's chunk size is no number") from None
            if size < 0:
                raise ConnectionError("the origin's chunk size is no number")
            if size == 0:
                while line not in (b"\r\n", b"\n", b""):  # trailers, to the empty line
                    line = await asyncio.wait_for(up_r.readline(), self.idle_timeout)
                    writer.write(line)
                await writer.drain()
                return line != b""
            if await self._copy(up_r, writer, limit=size + 2, eof=False, out=False) != size + 2:  # the chunk and its CRLF
                return False

    async def _copy(self, src: asyncio.StreamReader, dst: asyncio.StreamWriter, *, limit: int | None,
                    eof: bool, out: bool) -> int:
        """Pass on up to `limit` bytes (all of them with None). Returns how many went through."""
        remaining, passed = limit, 0
        try:
            while remaining is None or remaining > 0:
                n = 65536 if remaining is None else min(65536, remaining)
                data = await asyncio.wait_for(src.read(n), self.idle_timeout)
                if not data:
                    break
                if out:
                    self.stats.bytes_out += len(data)
                else:
                    self.stats.bytes_in += len(data)
                dst.write(data)
                await dst.drain()
                passed += len(data)
                if remaining is not None:
                    remaining -= len(data)
            if eof and dst.can_write_eof():
                dst.write_eof()
        except (TimeoutError, ConnectionError, OSError):
            pass
        return passed

    async def _splice(self, cr, cw, ur, uw) -> None:
        a = asyncio.create_task(self._copy(cr, uw, limit=None, eof=True, out=True))
        b = asyncio.create_task(self._copy(ur, cw, limit=None, eof=True, out=False))
        done, _ = await asyncio.wait({a, b}, return_when=asyncio.FIRST_COMPLETED)
        if b in done:
            a.cancel()   # the far side is gone: nothing more can be delivered
            return
        # the lane half-closed: let the response finish
        try:
            await asyncio.wait_for(b, self.idle_timeout)
        except TimeoutError:
            b.cancel()
