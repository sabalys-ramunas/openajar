"""The rig of tests/node/test_many_accounts_node.py: three accounts on one machine, each behind a test
proxy of its own, and a fixture site that tells which exit each request came from.

Nothing here reaches a third party. Each test proxy is a small HTTP proxy of ours, on its own loopback
address (127.0.0.2, .3, .4, ...), that connects onwards FROM that address, so the fixture site (on
127.0.0.1) sees each account's exit as that address, and that only serves `localhost` and names under
`.test` (which only it resolves): a browser that left without its proxy could not reach them at all, and
one that went direct to localhost would show up as 127.0.0.1. Every request each proxy carried is logged.

Camoufox places a new lane where its proxy exits (a public IP lookup and the GeoIP database). The test
proxies are on loopback, so `fake_exits()` answers that lookup with a stand-in public address per proxy
(one in Lithuania, one in Germany, one in France), and each account's pin gets that country's timezone
and language. No request is made for it.

As a script, on the VM, for the save and restore of the machine:
  python tests/node/many_accounts_rig.py prepare --home /work/many-home   # lanes, logins-like marks, manifest
  python tests/node/many_accounts_rig.py verify --home /work/many-home    # same exits, pins and marks
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import os
import shutil
import socket
import sqlite3
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

ACCOUNTS = {  # lane: (its proxy's loopback address, the public address its proxy stands in for)
    "biz-a/site": ("127.0.0.2", "78.56.0.1"),     # Lithuania
    "biz-b/site": ("127.0.0.3", "79.192.0.1"),    # Germany
    "biz-c/site": ("127.0.0.4", "90.0.0.1"),      # France
}
LABELS = {lane: "p" + lane[4] for lane in ACCOUNTS}  # biz-a/site -> pa


def mark(lane: str) -> str:
    return lane.split("/")[0]


# ---------------------------------------------------------------- the fixture site

READ_JS = """
async () => {
  const out = {cookies: document.cookie, ls: Object.keys(localStorage), ss: Object.keys(sessionStorage)};
  out.idb = await new Promise((res) => {
    const r = indexedDB.open('db', 1);
    r.onupgradeneeded = () => r.result.createObjectStore('s');
    r.onsuccess = () => { const q = r.result.transaction('s').objectStore('s').getAllKeys();
                          q.onsuccess = () => { res(q.result); r.result.close(); }; };
    r.onerror = () => res('error');
  });
  out.sw = navigator.serviceWorker ? (await navigator.serviceWorker.getRegistrations()).map(
      (r) => (r.active || r.installing || r.waiting || {}).scriptURL || 'pending') : 'unsupported';
  out.caches = self.caches ? await caches.keys() : 'unsupported';
  out.cached = await (await fetch('/cached?k=shared')).text();
  out.server_cookies = await (await fetch('/echo-cookie', {cache: 'no-store'})).text();
  out.ip = await (await fetch('/ip', {cache: 'no-store'})).text();
  out.timezone = Intl.DateTimeFormat().resolvedOptions().timeZone;
  out.language = navigator.language;
  return out;
}
"""

WRITE_JS = """
async (lane) => {
  document.cookie = 'c_' + lane + '=1; max-age=86400; path=/';
  localStorage.setItem('ls_' + lane, '1');
  sessionStorage.setItem('ss_' + lane, '1');
  await new Promise((res, rej) => {
    const r = indexedDB.open('db', 1);
    r.onupgradeneeded = () => r.result.createObjectStore('s');
    r.onsuccess = () => { const tx = r.result.transaction('s', 'readwrite');
                          tx.objectStore('s').put('1', 'idb_' + lane);
                          tx.oncomplete = () => { r.result.close(); res(); }; };
    r.onerror = rej;
  });
  let sw = 'unsupported';
  if (navigator.serviceWorker) {
    try { await navigator.serviceWorker.register('/sw.js?lane=' + lane); sw = 'registered'; }
    catch (e) { sw = 'error: ' + e; }
  }
  let cs = 'unsupported';
  if (self.caches) { const c = await caches.open('c_' + lane); await c.put('/x_' + lane, new Response('1')); cs = 'put'; }
  const cached = await (await fetch('/cached?k=shared')).text();
  return {sw, cs, cached};
}
"""

RTC_JS = """
async () => {
  const found = [];
  try {
    const pc = new RTCPeerConnection({iceServers: [{urls: 'stun:127.0.0.1:%d'}]});
    pc.createDataChannel('x');
    pc.onicecandidate = (e) => { if (e.candidate) found.push(e.candidate.candidate); };
    await pc.setLocalDescription(await pc.createOffer());
    await new Promise((r) => setTimeout(r, 4000));
    pc.close();
  } catch (e) { found.push('error: ' + e); }
  return found;
}
"""

PAGE = """<!doctype html><html><head><title>{title}</title>{head}</head>
<body><h1>{title}</h1>{body}</body></html>"""


class Site:
    """The fixture site on 127.0.0.1: who asked (the peer address each request came from) for every path."""

    def __init__(self, port: int = 0):
        self.hits: list[dict[str, str]] = []
        self.posts: list[dict[str, str]] = []
        self.counts: dict[str, int] = {}
        site = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.0"

            def log_message(self, *a: Any) -> None:
                pass

            def do_GET(self) -> None:
                url = urlsplit(self.path)
                q = {k: v[0] for k, v in parse_qs(url.query).items()}
                site.hits.append({"peer": self.client_address[0], "path": self.path, "host": self.headers.get("Host", "")})
                body, ctype, extra = site.answer(url.path, q, self)
                data = body.encode() if isinstance(body, str) else body
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                for k, v in extra:
                    self.send_header(k, v)
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def url(self, path: str, host: str = "localhost") -> str:
        return f"http://{host}:{self.port}{path}"

    def answer(self, path: str, q: dict[str, str], req: Any) -> tuple[Any, str, list[tuple[str, str]]]:
        html = "text/html; charset=utf-8"
        nocache = [("Cache-Control", "no-store")]
        lane = q.get("lane", "")
        if path == "/ip":
            return req.client_address[0], "text/plain", [*nocache, ("Access-Control-Allow-Origin", "*")]
        if path == "/echo-cookie":
            return req.headers.get("Cookie", ""), "text/plain", nocache
        if path == "/cached":
            key = "cached:" + q.get("k", "")
            self.counts[key] = self.counts.get(key, 0) + 1
            return str(self.counts[key]), "text/plain", [("Cache-Control", "max-age=3600")]
        if path == "/sw.js":
            return "self.addEventListener('fetch', () => {});", "application/javascript", nocache
        if path == "/page":
            return (PAGE.format(title=f"many {lane}", head="", body=f"<p>{lane}</p>"), html,
                    [*nocache, ("Set-Cookie", f"srv_{lane}=1; Max-Age=86400; Path=/")])
        if path == "/form":
            body = ("<form action='/thanks' method='get'><input name='company' id='company' autocomplete='on'>"
                    "<button id='send'>Send</button></form>")
            return PAGE.format(title=f"many {lane} form", head="", body=body), html, nocache
        if path == "/clip":
            body = (f"<textarea id='t'>clip-{lane}-secret</textarea><button id='copy' onclick=\""
                    "document.getElementById('t').select(); document.execCommand('copy')\">Copy</button>")
            return PAGE.format(title=f"many {lane} clip", head="", body=body), html, nocache
        if path == "/prefetch":
            head = "".join(f"<link rel='{rel}' href='//leak-{lane}-{rel}.example/'>"
                           for rel in ("dns-prefetch", "preconnect", "prefetch"))
            body = f"<a href='http://leak-{lane}-link.example/'>a link</a><img src='http://leak-{lane}-img.example/x.png'>"
            return PAGE.format(title=f"many {lane} prefetch", head=head, body=body), html, nocache
        if path == "/compose":
            body = ("<form action='/posted' method='get'><label for='text'>Text</label>"
                    "<input id='text' name='text'><button type='submit'>Post</button></form>")
            return PAGE.format(title="compose", head="", body=body), html, nocache
        if path == "/posted":
            self.posts.append({"peer": req.client_address[0], "text": q.get("text", "")})
            return PAGE.format(title="posted", head="", body="<p>posted</p>"), html, nocache
        if path == "/mine":  # what was posted from the exit asking: the account's own posts
            items = "".join(f"<li>{p['text']}</li>" for p in self.posts if p["peer"] == req.client_address[0])
            return PAGE.format(title="mine", head="", body=f"<ul id='mine'>{items}</ul>"), html, nocache
        if path == "/download":
            return f"report of {lane}\n", "text/csv", [("Content-Disposition", f"attachment; filename={lane}.csv")]
        return PAGE.format(title=f"many {lane} {path}", head="", body=path), html, nocache

    def peers(self, needle: str) -> set[str]:
        """The exits requests whose path holds `needle` came from."""
        return {h["peer"] for h in self.hits if needle in h["path"]}

    def stop(self) -> None:
        self.server.shutdown()
        self.server.server_close()


# ---------------------------------------------------------------- the test proxies


@dataclass
class LoopProxy:
    """An HTTP proxy of ours on `ip` that connects onwards from `ip`, to the fixture site only."""
    ip: str
    site_port: int
    port: int = 0
    out_ip: str | None = None  # the address it connects onwards from (its exit): its own, unless moved
    log: list[dict[str, str]] = field(default_factory=list)
    _server: Any = None
    _loop: Any = None
    _thread: Any = None

    def start(self) -> LoopProxy:
        ready = threading.Event()

        def run() -> None:
            self._loop = asyncio.new_event_loop()
            self._server = self._loop.run_until_complete(asyncio.start_server(self._client, self.ip, self.port))
            self.port = self._server.sockets[0].getsockname()[1]
            ready.set()
            self._loop.run_forever()

        self._thread = threading.Thread(target=run, daemon=True)
        self._thread.start()
        ready.wait(5)
        return self

    def stop(self) -> None:
        if self._loop is None:
            return

        async def close() -> None:
            self._server.close()
            await self._server.wait_closed()

        asyncio.run_coroutine_threadsafe(close(), self._loop).result(5)
        self._loop.call_soon_threadsafe(self._loop.stop)
        self._thread.join(5)
        self._loop = None

    def _target(self, host: str) -> tuple[str, int] | None:
        name, _, port = host.rpartition(":") if host.count(":") == 1 else (host, "", "")
        if name in ("localhost", "127.0.0.1") or name.endswith(".test"):
            return "127.0.0.1", int(port) if port else self.site_port
        return None

    async def _client(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 30)
        except Exception:  # noqa: BLE001 - a client that went away
            writer.close()
            return
        line = head.split(b"\r\n", 1)[0].decode("latin-1")
        method, target, *_ = line.split(" ")
        self.log.append({"method": method, "target": target, "client": writer.get_extra_info("peername")[0]})
        if method == "CONNECT":
            host, rest = target, b""
        else:
            u = urlsplit(target)
            host = u.netloc
            path = (u.path or "/") + (f"?{u.query}" if u.query else "")
            rest = head.replace(line.encode("latin-1"), f"{method} {path} HTTP/1.0".encode(), 1)
        to = self._target(host)
        if to is None:
            writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            await writer.drain()
            writer.close()
            return
        try:
            up_r, up_w = await asyncio.open_connection(to[0], to[1], local_addr=(self.out_ip or self.ip, 0))
        except OSError:
            writer.write(b"HTTP/1.1 502 Bad Gateway\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            writer.close()
            return
        if method == "CONNECT":
            writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
        else:
            up_w.write(rest)
        await asyncio.gather(_pipe(reader, up_w), _pipe(up_r, writer), return_exceptions=True)

    def saw(self, needle: str) -> bool:
        return any(needle in e["target"] for e in self.log)


async def _pipe(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> None:
    try:
        while data := await r.read(65536):
            w.write(data)
            await w.drain()
    finally:
        with contextlib.suppress(Exception):
            w.close()


def fake_exits(proxies: dict[str, LoopProxy]):
    """Patch Camoufox's public IP lookup: each test proxy stands in for one public address."""
    import camoufox.ip
    import camoufox.utils

    by_ip = {p.ip: ACCOUNTS[lane][1] for lane, p in proxies.items()}

    def public_ip(proxy: str | None = None) -> str:
        for ip, public in by_ip.items():
            if proxy and f"{ip}:" in proxy:
                return public
        raise RuntimeError(f"no stand-in exit for {proxy!r}")

    saved = [(m, m.public_ip) for m in (camoufox.ip, camoufox.utils)]
    for m in (camoufox.ip, camoufox.utils):
        m.public_ip = public_ip
    return lambda: [setattr(m, "public_ip", f) for m, f in saved]


# ---------------------------------------------------------------- the node


def build_manager(home: Path, site: Site, proxies: dict[str, LoopProxy], **cfg: Any) -> Any:
    from openajar.core.config import NodeConfig
    from openajar.core.models import ProxyConfig
    from openajar.node.camoufox.engine import CamoufoxEngine
    from openajar.node.display import DisplayManagerImpl
    from openajar.node.lanes import LaneManagerImpl
    from openajar.node.store import LaneStore

    base = int(os.environ.get("OPENAJAR_TEST_DISPLAY_BASE", "410"))
    config = NodeConfig(home=home, display_base=base, vnc_base=5410, viewer_base=6410, max_slots=6,
                        **{"max_warm_lanes": 1, "self_check": True, "own_proxy_per_account": True,
                           "memory_floor_mb": 256, "disk_floor_bytes": 256 * 1024**2, **cfg})
    labels = {LABELS[lane]: ProxyConfig(label=LABELS[lane], host=p.ip, port=p.port) for lane, p in proxies.items()}
    engine = CamoufoxEngine(identity_os=["linux"])
    return LaneManagerImpl(config, LaneStore(config.db_path), engine, DisplayManagerImpl(config), lambda: dict(labels),
                           self_check_url=site.url("/ip"))


def process_tree(pid: int) -> list[int]:
    kids: dict[int, list[int]] = {}
    for entry in Path("/proc").iterdir():
        if entry.name.isdigit():
            try:
                ppid = int((entry / "stat").read_text().rsplit(")", 1)[1].split()[1])
            except (OSError, IndexError, ValueError):
                continue
            kids.setdefault(ppid, []).append(int(entry.name))
    out, todo = [], [pid]
    while todo:
        p = todo.pop()
        out.append(p)
        todo += kids.get(p, [])
    return out


def rss_mb(pid: int) -> float:
    """Resident memory of a browser and every process under it (PSS where the kernel gives it)."""
    total = 0
    for p in process_tree(pid):
        try:
            rollup = Path(f"/proc/{p}/smaps_rollup").read_text()
            total += next(int(line.split()[1]) for line in rollup.splitlines() if line.startswith("Pss:"))
        except (OSError, StopIteration, ValueError):
            continue
    return round(total / 1024, 1)


def sqlite_rows(path: Path, sql: str) -> list[tuple]:
    """Rows of a closed profile's database, read from a copy."""
    if not path.exists():
        return []
    with tempfile.TemporaryDirectory() as d:
        copy = Path(d) / path.name
        shutil.copy(path, copy)
        for suffix in ("-wal", "-shm"):
            if Path(str(path) + suffix).exists():
                shutil.copy(str(path) + suffix, str(copy) + suffix)
        con = sqlite3.connect(copy)
        try:
            return con.execute(sql).fetchall()
        finally:
            con.close()


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


# ---------------------------------------------------------------- save and restore of the machine


async def _prepare(home: Path) -> dict[str, Any]:
    from openajar.core.models import LaneSpec

    site, proxies, undo, mgr = _up(home)
    out: dict[str, Any] = {}
    try:
        await mgr.start()
        for lane in ACCOUNTS:
            if mgr.store.get(lane) is None:
                await mgr.create(LaneSpec(id=lane, proxy_label=LABELS[lane]))
            async with mgr.using(lane) as page:
                await page.goto(site.url(f"/page?lane={mark(lane)}"))
                await page.evaluate(WRITE_JS, mark(lane))
                seen = await page.evaluate(READ_JS)
            out[lane] = _identity(mgr, lane, seen)
    finally:
        await _down(site, proxies, undo, mgr)
    (home / "many-manifest.json").write_text(json.dumps(out, indent=2, sort_keys=True))
    return out


async def _verify(home: Path) -> dict[str, Any]:
    before = json.loads((home / "many-manifest.json").read_text())
    site, proxies, undo, mgr = _up(home)
    now: dict[str, Any] = {}
    try:
        await mgr.start()
        for lane in ACCOUNTS:
            async with mgr.using(lane) as page:
                await page.goto(site.url(f"/page?lane={mark(lane)}&again=1"))
                seen = await page.evaluate(READ_JS)
            now[lane] = _identity(mgr, lane, seen)
    finally:
        await _down(site, proxies, undo, mgr)
    diff = {lane: {k: (before[lane].get(k), v) for k, v in now[lane].items() if before[lane].get(k) != v}
            for lane in ACCOUNTS}
    return {"same": all(not d for d in diff.values()), "diff": diff, "now": now}


def _identity(mgr: Any, lane: str, seen: dict[str, Any]) -> dict[str, Any]:
    pin = mgr.config.fingerprint_path(lane)
    own = mark(lane)
    return {"exit_ip": seen["ip"], "timezone": seen["timezone"], "language": seen["language"],
            "pin": hashlib.sha256(pin.read_bytes()).hexdigest()[:16],
            "proxy_exit_pin": getattr(mgr.store.proxy_exit(LABELS[lane]), "exit_ip", None),
            "own_marks": sorted(x for x in [*seen["ls"], *seen["idb"], *seen["cookies"].split("; ")] if own in x),
            "other_marks": sorted(x for x in [*seen["ls"], *seen["idb"], *seen["cookies"].split("; ")]
                                  if any(mark(o) in x for o in ACCOUNTS if o != lane))}


def _up(home: Path) -> tuple[Site, dict[str, LoopProxy], Any, Any]:
    home.mkdir(parents=True, exist_ok=True)
    ports = home / "many-ports.json"
    fixed = json.loads(ports.read_text()) if ports.exists() else {"site": free_port(), "proxy": free_port()}
    ports.write_text(json.dumps(fixed))
    site = Site(fixed["site"])
    proxies = {lane: LoopProxy(ip, site.port, port=fixed["proxy"]).start() for lane, (ip, _) in ACCOUNTS.items()}
    undo = fake_exits(proxies)
    return site, proxies, undo, build_manager(home, site, proxies)


async def _down(site: Site, proxies: dict[str, LoopProxy], undo: Any, mgr: Any) -> None:
    with contextlib.suppress(Exception):
        await mgr.shutdown()
    for p in proxies.values():
        p.stop()
    site.stop()
    undo()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    ap.add_argument("step", choices=["prepare", "verify"])
    ap.add_argument("--home", type=Path, required=True)
    args = ap.parse_args()
    t0 = time.monotonic()
    out = asyncio.run(_prepare(args.home) if args.step == "prepare" else _verify(args.home))
    print(json.dumps({"step": args.step, "seconds": round(time.monotonic() - t0, 1), **(
        out if args.step == "verify" else {"manifest": out})}, indent=2, sort_keys=True))
    return 0 if args.step == "prepare" or out["same"] else 1


if __name__ == "__main__":
    sys.exit(main())
