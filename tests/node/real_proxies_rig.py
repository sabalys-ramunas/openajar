"""Many accounts on one machine behind the owner's own static proxies, on real sites, with real Camoufox
browsers (docs/BENCH.md, "Many accounts with real static proxies").

The node home is made with the CLI first, as an owner does (docs/PROXIES.md), one company per proxy:

  openajar node init                                   # OPENAJAR_HOME=<home>
  openajar proxy add px2 HOST:PORT:USER                # the password on stdin, never on the command line
  openajar device create pc2 --proxy px2
  openajar lane create c2/web --device pc2
  # node.toml: own_proxy_per_account = true

Then, as root on the machine (Linux, Xvfb, Camoufox):

  python tests/node/real_proxies_rig.py firewall-up --home H     # log anything a lane sends not to a proxy
  python tests/node/real_proxies_rig.py check --home H --lanes c2/web,c3/web --expect c2/web=LV,c3/web=PL
  python tests/node/real_proxies_rig.py fanout --home H --lanes ...
  python tests/node/real_proxies_rig.py dead --home H --dead c1/web --lanes ...
  python tests/node/real_proxies_rig.py cut --home H --lane c2/web
  python tests/node/real_proxies_rig.py isolation --home H --lanes c2/web,c3/web
  python tests/node/real_proxies_rig.py firewall-read --home H

`check` writes <home>/real-manifest.json on its first run and compares every later run with it (`--again`
in the same process closes and opens each browser once more): the same proxy, exit, pin, timezone,
languages and cookies after a browser restart, a node restart (a new process) and a restore of the machine.

What it prints names a proxy by its label only. An exit address is shown as a short digest (`e1a2b3c4`), and
any text that could quote a proxy's host, user or password is redacted first. Pages read: ipinfo.io (the exit
and where it is), httpbin.org and the-internet.herokuapp.com (sites made for testing), books.toscrape.com,
and one STUN server for the WebRTC candidates; a handful of loads each per run.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import ipaddress
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parent))
from many_accounts_rig import rss_mb

# The node's services the lanes and the runner need. No policy service: the rig calls the tools as the node's
# own test does (FakeCtx), with no grant of a real agent (phase 2's agent tasks go through MCP with one).
SERVICES = ("openajar.api.events", "openajar.vault.service", "openajar.workspaces.service", "openajar.runner.service",
            "openajar.ops.service")
CHAIN, RIG_CHAIN = "OAJ_LANES", "OAJ_RIG"
LANE_CGROUP = "agentos.slice/agentos-lanes.slice"
RIG_SLICE = "oajrig.slice"
STUN = "stun:stun.l.google.com:19302"
TZ_OF = {"LV": "Europe/Riga", "PL": "Europe/Warsaw", "LT": "Europe/Vilnius", "EE": "Europe/Tallinn",
         "DE": "Europe/Berlin"}
COOKIE_DAYS = 30
FLOW_ID = "any.web.where"

INSIDE_JS = """
async () => {
  const info = await (await fetch('/json', {cache: 'no-store'})).json();
  const o = Intl.DateTimeFormat().resolvedOptions();
  return {info, timezone: o.timeZone, intl_locale: o.locale, language: navigator.language,
          languages: Array.from(navigator.languages || []), offset: new Date().getTimezoneOffset(),
          ua: navigator.userAgent, platform: navigator.platform, screen: [screen.width, screen.height],
          cores: navigator.hardwareConcurrency};
}
"""

RTC_JS = """
async (stun) => {
  const found = [];
  let sdp = '';
  try {
    const pc = new RTCPeerConnection({iceServers: [{urls: stun}]});
    pc.createDataChannel('x');
    pc.onicecandidate = (e) => { if (e.candidate && e.candidate.candidate) found.push(e.candidate.candidate); };
    await pc.setLocalDescription(await pc.createOffer());
    await new Promise((r) => setTimeout(r, 6000));
    sdp = (pc.localDescription && pc.localDescription.sdp) || '';
    pc.close();
  } catch (e) { found.push('error: ' + e); }
  return {found, sdp};
}
"""

COOKIE_SET_JS = """
(mark) => {
  document.cookie = 'js_' + mark + '=' + mark + '; max-age=MAX_AGE; path=/; secure; samesite=lax';
  localStorage.setItem('ls_' + mark, mark);
  return document.cookie;
}
""".replace("MAX_AGE", str(COOKIE_DAYS * 86400))

COOKIE_READ_JS = """
async () => {
  const server = await (await fetch('/cookies', {cache: 'no-store'})).json();
  return {server: server.cookies || {}, js: document.cookie, ls: Object.keys(localStorage)};
}
"""


def mark(lane: str) -> str:
    return lane.split("/")[0]


def exit_id(ip: str | None) -> str | None:
    return "e" + hashlib.sha256(ip.encode()).hexdigest()[:8] if ip else None


# ---------------------------------------------------------------- the home's proxies, never printed


class Secrets:
    """The home's proxies (secrets/proxies.json), to compare addresses and to redact text. Nothing of
    them is printed: a label stands for its proxy."""

    def __init__(self, home: Path):
        from openajar.core.config import load_config, load_proxies

        self.proxies = load_proxies(load_config(home))
        self.words = sorted({w for p in self.proxies.values() for w in (p.host, p.username, p.password,
                                                                         f"{p.host}:{p.port}") if w and len(w) > 3},
                            key=len, reverse=True)

    def redact(self, text: Any) -> str:
        out = str(text)
        for w in self.words:
            out = out.replace(w, "<redacted>")
        return out

    def label_of_addr(self, ip: str, port: int | None = None) -> str | None:
        for p in self.proxies.values():
            if p.host == ip and (port is None or int(p.port) == int(port)):
                return p.label
        return None


def browser_connections(pids: set[int]) -> list[tuple[str, int]]:
    """Remote (address, port) of every TCP connection the given processes hold (ss)."""
    out = subprocess.run(["ss", "-tnpH", "state", "all"], capture_output=True, text=True, check=False).stdout
    found = []
    for line in out.splitlines():
        owners = {int(p) for p in re.findall(r"pid=(\d+)", line)}
        if not owners & pids:
            continue
        cols = line.split()
        peer = cols[4] if len(cols) > 4 else ""
        host, _, port = peer.rpartition(":")
        host = host.strip("[]")
        if host in ("*", "0.0.0.0", "::") or not port.isdigit():
            continue
        found.append((host, int(port)))
    return found


def connections_of(mgr: Any, lane: str, secrets: Secrets) -> dict[str, Any]:
    """Where the lane's browser is connected: its own proxy, another proxy, or anything else."""
    from many_accounts_rig import process_tree

    lane_obj = mgr._lanes.get(lane)
    session = getattr(lane_obj, "session", None)
    if session is None or not getattr(session, "pid", None):
        return {"warm": False}
    own = _label_of_lane(mgr, lane)
    tally: dict[str, int] = {}
    for host, port in browser_connections(set(process_tree(session.pid))):
        if host.startswith("127.") or host == "::1":
            key = "loopback"
        else:
            label = secrets.label_of_addr(host, port)
            key = "own_proxy" if label == own else (f"other_proxy:{label}" if label else f"other:{exit_id(host)}")
        tally[key] = tally.get(key, 0) + 1
    return tally


def _label_of_lane(mgr: Any, lane: str) -> str | None:
    spec = mgr.store.require(lane).spec
    return mgr._label_of(spec)


# ---------------------------------------------------------------- the node


@contextlib.asynccontextmanager
async def node(home: Path, **override: Any):
    """The node's own composition (openajar.node.daemon.build_runtime) for this home, with the lanes and the
    runner started as agentosd starts them; no MCP server."""
    from openajar.core.config import load_config
    from openajar.node.daemon import build_runtime, start_services, stop_services

    cfg = load_config(home)
    if override:
        cfg = cfg.model_copy(update=override)
    runtime = build_runtime(cfg, services=SERVICES)
    await runtime.lanes.start()
    await start_services(runtime)
    try:
        yield runtime
    finally:
        with contextlib.suppress(Exception):
            await stop_services(runtime)
        await runtime.lanes.shutdown()


def node_ip() -> str | None:
    from openajar.node.lanes.quarantine import direct_exit_ip_probe

    try:
        return asyncio.run(direct_exit_ip_probe()())
    except Exception:  # noqa: BLE001
        return None


def machine_addresses() -> set[str]:
    out = subprocess.run(["ip", "-j", "addr"], capture_output=True, text=True, check=False).stdout
    found = set()
    for link in json.loads(out or "[]"):
        for a in link.get("addr_info", []):
            found.add(a.get("local", ""))
    return {a for a in found if a}


def _ips_in(text: str) -> set[str]:
    found = set()
    for token in re.findall(r"[0-9a-fA-F:.]{7,}", text):
        with contextlib.suppress(ValueError):
            found.add(str(ipaddress.ip_address(token)))
    return found


def judge_webrtc(rtc: dict[str, Any], exit_ip: str | None, machine: set[str]) -> dict[str, Any]:
    """Every address WebRTC shows (candidates and the offer) is the exit, an mDNS name or a placeholder."""
    text = " ".join(rtc.get("found", [])) + " " + rtc.get("sdp", "")
    shown = _ips_in(text) - {"0.0.0.0", "::", "127.0.0.1", "::1"}
    others = sorted(shown - ({exit_ip} if exit_ip else set()))
    return {"clean": not others and not (shown & machine), "candidates": len(rtc.get("found", [])),
            "types": sorted({c.split(" typ ")[1].split()[0] for c in rtc.get("found", []) if " typ " in c}),
            "shows_exit": bool(exit_ip and exit_ip in shown), "machine_shown": bool(shown & machine),
            "other_addresses": [exit_id(ip) for ip in others],
            "mdns": sum(".local" in c for c in rtc.get("found", []))}


async def inside(mgr: Any, lane: str, *, set_cookies: bool) -> dict[str, Any]:
    """What the account is, read inside its own browser."""
    m = mark(lane)
    async with mgr.using(lane) as page:
        await page.goto("https://ipinfo.io/json", wait_until="domcontentloaded", timeout=45_000)
        seen = await page.evaluate(INSIDE_JS)
        rtc = await page.evaluate(RTC_JS, STUN)
        if set_cookies:
            await page.goto(f"https://httpbin.org/response-headers?Set-Cookie=srv_{m}%3D{m}%3B%20Max-Age%3D"
                            f"{COOKIE_DAYS * 86400}%3B%20Path%3D%2F%3B%20Secure", timeout=45_000)
        await page.goto("https://httpbin.org/get", timeout=45_000)
        if set_cookies:
            await page.evaluate(COOKIE_SET_JS, m)
        cookies = await page.evaluate(COOKIE_READ_JS)
    return {"seen": seen, "rtc": rtc, "cookies": cookies}


def pin_facts(mgr: Any, lane: str) -> dict[str, Any]:
    from openajar.node.camoufox.engine import PIN_META
    from openajar.node.lanes.own_exit import expected_identity, pin_digest

    spec = mgr.store.require(lane).spec
    path = mgr.pin_path_for(spec) if spec.device else mgr.config.fingerprint_path(lane)
    data = json.loads(path.read_text())
    meta = data.get(PIN_META) if isinstance(data.get(PIN_META), dict) else {}
    return {"digest": pin_digest(path), **expected_identity(path),
            "languages": data.get("navigator.languages"), "locale_all": data.get("locale:all"),
            "webrtc_ip": data.get("webrtc:ipv4"),
            "country": (meta.get("geo") or {}).get("country"), "device": spec.device}


async def check_lane(mgr: Any, lane: str, secrets: Secrets, machine: set[str], expect: dict[str, str], *,
                     set_cookies: bool) -> dict[str, Any]:
    t0 = time.monotonic()
    try:
        info = await mgr.open(lane)
    except Exception as e:  # noqa: BLE001
        return {"lane": lane, "opened": False, "code": getattr(e, "code", type(e).__name__),
                "error": secrets.redact(getattr(e, "message", str(e)))[:600]}
    took = round(time.monotonic() - t0, 2)
    if info.state.value != "warm":
        return {"lane": lane, "opened": False, "state": info.state.value,
                "reason": secrets.redact(info.quarantine_reason or info.hold or "")[:600]}
    lane_obj = mgr._lanes[lane]
    rss = rss_mb(lane_obj.session.pid)
    try:
        got = await inside(mgr, lane, set_cookies=set_cookies)
    except Exception as e:  # noqa: BLE001 - a proxy that stops answering mid-page: what the lane did then
        info = mgr.get(lane)
        return {"lane": lane, "opened": False, "launched": True, "open_seconds": took, "rss_mb": rss,
                "self_check_exit": exit_id(getattr(lane_obj, "exit_ip", None)),
                "failed_in_page": secrets.redact(str(e).splitlines()[0])[:300], "state_after": info.state.value,
                "connections": connections_of(mgr, lane, secrets)}
    seen, info_ip = got["seen"], got["seen"]["info"]
    exit_ip = info_ip.get("ip")
    pin = pin_facts(mgr, lane)
    country = info_ip.get("country")
    lang_region = (seen["language"].split("-") + [""])[1].upper()
    switched = [e.detail for e in mgr.store.events(lane) if e.kind == "switched_in"]
    m = mark(lane)
    own_cookies = sorted(k for k in got["cookies"]["server"] if m in k)
    other_cookies = sorted(k for k in got["cookies"]["server"] if m not in k)
    own_ls = sorted(k for k in got["cookies"]["ls"] if m in k)
    other_ls = sorted(k for k in got["cookies"]["ls"] if m not in k and k.startswith("ls_"))
    out = {
        "lane": lane, "opened": True, "proxy": _label_of_lane(mgr, lane), "open_seconds": took,
        "switch_seconds": switched[-1].get("seconds") if switched else None, "rss_mb": rss,
        "exit": exit_id(exit_ip), "self_check_exit": exit_id(getattr(lane_obj, "exit_ip", None)),
        "exit_is_proxy_host": secrets.label_of_addr(exit_ip or "") == _label_of_lane(mgr, lane),
        "country": country, "city": info_ip.get("city"), "ipinfo_timezone": info_ip.get("timezone"),
        "org_kind": "hosting" if re.search(r"host|cloud|server|data ?cent", str(info_ip.get("org", "")), re.IGNORECASE)
        else "isp", "expected_country": expect.get(lane),
        "timezone": seen["timezone"], "language": seen["language"], "languages": seen["languages"],
        "intl_locale": seen["intl_locale"], "ua": seen["ua"][:120], "platform": seen["platform"],
        "screen": seen["screen"], "cores": seen["cores"],
        "pin": pin["digest"], "pin_timezone": pin.get("timezone"), "pin_language": pin.get("language"),
        "pin_languages": pin.get("languages"), "pin_locale_all": pin.get("locale_all"),
        "pin_country": pin.get("country"), "device": pin.get("device"),
        "pin_webrtc_is_exit": pin.get("webrtc_ip") == exit_ip,
        "webrtc": judge_webrtc(got["rtc"], exit_ip, machine),
        "own_cookies": own_cookies, "other_cookies": other_cookies, "own_storage": own_ls, "other_storage": other_ls,
        "connections": connections_of(mgr, lane, secrets),
    }
    out["exit_matched"] = bool(exit_ip) and out["exit"] == out["self_check_exit"] and \
        (not expect.get(lane) or country == expect[lane])
    out["timezone_matched"] = seen["timezone"] == pin.get("timezone") == info_ip.get("timezone") \
        == TZ_OF.get(country or "", info_ip.get("timezone"))
    out["language_matches_pin"] = seen["language"] == pin.get("language") and \
        (not pin.get("languages") or seen["languages"] == pin.get("languages"))
    out["language_region_is_country"] = lang_region == (country or "")
    return out


STABLE = ("proxy", "exit", "country", "timezone", "language", "languages", "pin", "ua", "platform", "screen",
          "cores", "own_cookies", "other_cookies", "own_storage", "other_storage", "device")


async def cmd_check(args: argparse.Namespace) -> dict[str, Any]:
    home = args.home
    secrets = Secrets(home)
    machine = machine_addresses() | ({node_ip()} - {None})
    expect = dict(x.split("=", 1) for x in args.expect.split(",")) if args.expect else {}
    manifest_path = home / "real-manifest.json"
    before = json.loads(manifest_path.read_text()) if manifest_path.exists() else {}
    known = set(before)  # each lane's baseline: its first check that opened (and set its cookies)
    prior = set(before)  # the lanes with a baseline from an earlier run, to compare this run with
    rounds: list[dict[str, Any]] = []
    async with node(home, max_warm_lanes=args.warm) as rt:
        mgr = rt.lanes
        for n in range(2 if args.again else 1):
            this = {}
            for lane in args.lanes:
                this[lane] = await check_lane(mgr, lane, secrets, machine, expect,
                                              set_cookies=lane not in known)
                if this[lane].get("opened") and lane not in known:
                    known.add(lane)
                    before[lane] = {**this[lane], "baseline_round": n}
            rounds.append(this)
            if args.again and n == 0:
                for lane in args.lanes:
                    await mgr.close(lane)  # a browser restart: closed, then opened again from its profile
    now = rounds[-1]
    manifest_path.write_text(json.dumps(before, indent=2, sort_keys=True))
    diff = {}
    for lane in args.lanes:
        if lane not in prior or not now[lane].get("opened"):
            continue  # no baseline from an earlier run (a new one was just made), or it did not open now
        d = {k: (before[lane].get(k), now[lane].get(k)) for k in STABLE if before[lane].get(k) != now[lane].get(k)}
        if d:
            diff[lane] = d
    within = {}
    if len(rounds) == 2:
        for lane in args.lanes:
            if not (rounds[0][lane].get("opened") and rounds[1][lane].get("opened")):
                continue
            d = {k: (rounds[0][lane].get(k), rounds[1][lane].get(k)) for k in STABLE
                 if rounds[0][lane].get(k) != rounds[1][lane].get(k)}
            if d:
                within[lane] = d
    opened = {lane: [r[lane].get("opened") for r in rounds] for lane in args.lanes}
    return {"rounds": rounds, "opened": opened, "compared": sorted(prior & set(args.lanes)),
            "same_as_manifest": not diff, "diff": diff,
            **({"browser_restart_same": not within, "browser_restart_diff": within} if args.again else {})}


# ---------------------------------------------------------------- one flow for several accounts


def where_flow() -> dict[str, Any]:
    """A read-only flow any account of `*/web` runs: its exit (from a site made for testing) must be the one
    its own account was given, then a real read of a public catalogue."""
    return {
        "id": FLOW_ID, "title": "Where am I, and the first books", "lane": "*/web", "effect": "read",
        "domain": "httpbin.org",
        "params": {"type": "object", "additionalProperties": False, "required": ["ip"],
                   "properties": {"ip": {"type": "string"}}},
        "steps": [
            {"type": "navigate", "url": "https://httpbin.org/ip"},
            {"type": "readback", "locator": {"css": "body"}, "condition": {"kind": "text", "contains": "${ip}"},
             "timeout_ms": 20_000},
            {"type": "navigate", "url": "https://books.toscrape.com/"},
            {"type": "readback", "locator": {"css": "div.page-header h1"},
             "condition": {"kind": "text", "contains": "All products"}, "timeout_ms": 20_000},
        ]}


def slow_flow(pages: int) -> dict[str, Any]:
    steps: list[dict[str, Any]] = []
    for i in range(1, pages + 1):
        steps += [{"type": "navigate", "url": f"https://books.toscrape.com/catalogue/page-{i}.html"},
                  {"type": "readback", "locator": {"css": "li.current"},
                   "condition": {"kind": "text", "contains": f"Page {i} of"}, "timeout_ms": 20_000},
                  {"type": "pause", "min_ms": 4000, "max_ms": 5000}]
    return {"id": "any.web.browse", "title": "Browse the catalogue slowly", "lane": "*/web", "effect": "read",
            "domain": "books.toscrape.com", "params": {"type": "object", "additionalProperties": False,
                                                        "properties": {}}, "steps": steps}


def _brief_run(r: dict[str, Any], secrets: Secrets) -> dict[str, Any]:
    err = r.get("error") or {}
    return {"on": r.get("on"), "status": r.get("status"), "attempts": r.get("attempts"),
            "error_code": err.get("code") if isinstance(err, dict) else None,
            "error": secrets.redact(err.get("message") if isinstance(err, dict) else err)[:400] if err else None,
            "fix": secrets.redact(err.get("fix"))[:300] if isinstance(err, dict) and err.get("fix") else None,
            "failed_step": r.get("failed_step") or (r.get("failure") or {}).get("step"),
            "summary": secrets.redact(r.get("summary"))[:300] if r.get("summary") else None}


async def _flow_run(rt: Any, **kw: Any) -> dict[str, Any]:
    from openajar.runner.fakes import FakeCtx
    from openajar.runner.tools import tool_specs

    flow_run = next(s for s in tool_specs(rt) if s.name == "flow_run").handler
    return await flow_run(FakeCtx(rt), **kw)


async def _run_status(rt: Any, run_id: str) -> dict[str, Any]:
    from openajar.runner.fakes import FakeCtx
    from openajar.runner.tools import tool_specs

    status = next(s for s in tool_specs(rt) if s.name == "run_status").handler
    return await status(FakeCtx(rt), id=run_id)


def _switches_since(mgr: Any, lanes: list[str], since: float) -> list[dict[str, Any]]:
    out = []
    for lane in lanes:
        for e in mgr.store.events(lane):
            if e.kind in ("switched_in", "switch_refused") and _ts(e) >= since:
                out.append({"lane": lane, "kind": e.kind, "exit": exit_id(e.detail.get("exit_ip")),
                            "seconds": e.detail.get("seconds"), "proxy": e.detail.get("proxy")})
    return out


def _ts(e: Any) -> float:
    at = getattr(e, "at", None) or getattr(e, "ts", None) or 0
    if isinstance(at, (int, float)):
        return float(at)
    with contextlib.suppress(Exception):
        from datetime import datetime
        return datetime.fromisoformat(str(at)).timestamp()
    return 0.0


async def cmd_fanout(args: argparse.Namespace) -> dict[str, Any]:
    home = args.home
    secrets = Secrets(home)
    out: dict[str, Any] = {"before": {}}
    exits: dict[str, str] = {}
    async with node(home, max_warm_lanes=args.warm) as rt:
        mgr = rt.lanes
        for lane in args.lanes:  # each account's own exit: the one its proxy was pinned to
            pin = mgr.store.proxy_exit(_label_of_lane(mgr, lane))
            exits[lane] = getattr(pin, "exit_ip", None) or "0.0.0.0"
            out["before"][lane] = {"exit": exit_id(exits[lane]) if pin else None}
        rt.flows.save(where_flow())
        runner = rt.require("runner")
        for parallel in (1, len(args.lanes)):
            for lane in args.lanes:
                await mgr.close(lane)
            since = time.time()
            t0 = time.monotonic()
            res = await _flow_run(rt, name=FLOW_ID, accounts=list(args.lanes),
                                  per_account={lane: {"ip": exits[lane]} for lane in args.lanes},
                                  parallel=parallel, wait_seconds=600)
            took = round(time.monotonic() - t0, 1)
            runs = [_brief_run(r, secrets) for r in res.get("accounts", [])]
            # a run that read another account's exit would fail its readback: each child read its own
            out[f"parallel_{parallel}"] = {
                "status": res.get("status"), "parallel_asked": parallel, "parallel": res.get("parallel"),
                "runner_max_concurrent": runner.max_concurrent, "seconds": took, "runs": runs,
                "counts": res.get("counts"), "switches": _switches_since(mgr, args.lanes, since),
                "peak_warm": None}
        out["memory_now_mb"] = {lane: rss_mb(mgr._lanes[lane].session.pid) for lane in args.lanes
                                if getattr(mgr._lanes.get(lane), "session", None) is not None}
    return out


# ---------------------------------------------------------------- dead proxies, a proxy cut mid-run


async def cmd_dead(args: argparse.Namespace) -> dict[str, Any]:
    home = args.home
    secrets = Secrets(home)
    out: dict[str, Any] = {"dead": {}, "others": {}}
    async with node(home, max_warm_lanes=args.warm) as rt:
        mgr = rt.lanes
        for lane in args.dead:
            t0 = time.monotonic()
            try:
                info = await mgr.open(lane)
                got = {"state": info.state.value,
                       "reason": secrets.redact(info.quarantine_reason or info.hold or "")[:700]}
            except Exception as e:  # noqa: BLE001
                got = {"raised": type(e).__name__, "code": getattr(e, "code", None),
                       "error": secrets.redact(getattr(e, "message", str(e)))[:700]}
            got["seconds"] = round(time.monotonic() - t0, 1)
            got["connections"] = connections_of(mgr, lane, secrets)
            got["events"] = [{"kind": e.kind, "detail": secrets.redact(json.dumps(e.detail))[:300]}
                             for e in mgr.store.events(lane)][-6:]
            out["dead"][lane] = got
        for lane in args.lanes:
            info = await mgr.open(lane)
            out["others"][lane] = {"state": info.state.value, "exit": exit_id(mgr._lanes[lane].exit_ip)
                                   if info.state.value == "warm" else None,
                                   "connections": connections_of(mgr, lane, secrets)}
        rt.flows.save(where_flow())
        exits = {lane: mgr._lanes[lane].exit_ip for lane in args.lanes}
        res = await _flow_run(rt, name=FLOW_ID, accounts=[*args.dead, *args.lanes],
                              per_account={**{lane: {"ip": "0.0.0.0"} for lane in args.dead},
                                           **{lane: {"ip": exits[lane]} for lane in args.lanes}},
                              wait_seconds=300)
        out["fanout"] = {"status": res.get("status"), "counts": res.get("counts"),
                         "runs": [_brief_run(r, secrets) for r in res.get("accounts", [])]}
        for lane in args.dead:
            out["dead"][lane]["after_fanout"] = {"state": mgr.get(lane).state.value,
                                                 "hold": secrets.redact(mgr.get(lane).hold or "")[:300]}
    return out


def iptables_cut(home: Path, label: str, on: bool) -> None:
    """Drop everything to `label`'s proxy (or stop dropping it). Its address is never printed."""
    secrets = Secrets(home)
    p = secrets.proxies[label]
    rule = ["OUTPUT", "-d", p.host, "-p", "tcp", "--dport", str(p.port), "-m", "comment", "--comment",
            f"oaj-cut-{label}", "-j", "DROP"]
    if on:
        subprocess.run(["iptables", "-I", *rule[:1], "1", *rule[1:]], check=True)
    else:
        while subprocess.run(["iptables", "-D", *rule], capture_output=True, check=False).returncode == 0:
            pass


async def cmd_cut(args: argparse.Namespace) -> dict[str, Any]:
    home = args.home
    secrets = Secrets(home)
    lane = args.lane
    label = None
    out: dict[str, Any] = {"lane": lane}
    async with node(home, max_warm_lanes=2) as rt:
        mgr = rt.lanes
        label = _label_of_lane(mgr, lane)
        out["proxy"] = label
        info = await mgr.open(lane)
        assert info.state.value == "warm", secrets.redact(info.quarantine_reason)
        before = mgr._lanes[lane].exit_ip
        out["exit_before"] = exit_id(before)
        rt.flows.save(slow_flow(args.pages))
        started = await _flow_run(rt, name="any.web.browse", on=lane, wait_seconds=0)
        run_id = started["id"]
        t_cut = None
        try:
            await asyncio.sleep(args.cut_after)  # the run is a few pages in (each page, then 4 to 5 s)
            st = await _run_status(rt, run_id)
            out["status_at_cut"] = {"status": st.get("status"), "done": st.get("done"),
                                    "steps_journaled": len(st.get("steps") or st.get("journal") or [])}
            iptables_cut(home, label, True)
            t_cut = time.monotonic()
            for _ in range(240):
                st = await _run_status(rt, run_id)
                if st.get("done") or st.get("status") in ("failed", "partial", "succeeded_verified",
                                                           "succeeded_unverified", "cancelled", "waiting"):
                    break
                await asyncio.sleep(1)
            out["run_after_cut"] = {**_brief_run(st, secrets), "seconds_after_cut": round(time.monotonic() - t_cut, 1),
                                    "done": st.get("done")}
            out["lane_after_cut"] = {"state": mgr.get(lane).state.value,
                                     "reason": secrets.redact(mgr.get(lane).quarantine_reason or
                                                              mgr.get(lane).hold or "")[:500]}
            await mgr.close(lane)
            info = await mgr.open(lane)  # while cut: it must not start another way
            out["open_while_cut"] = {"state": info.state.value,
                                     "reason": secrets.redact(info.quarantine_reason or info.hold or "")[:500]}
        finally:
            iptables_cut(home, label, False)
        t_back = time.monotonic()
        rt.flows.save(where_flow())
        res = await _flow_run(rt, name=FLOW_ID, on=lane, params={"ip": before}, wait_seconds=300)
        out["run_after_rule_gone"] = {**_brief_run(res, secrets), "seconds": round(time.monotonic() - t_back, 1),
                                      "by_itself": True}
        out["lane_after"] = {"state": mgr.get(lane).state.value, "exit": exit_id(mgr._lanes[lane].exit_ip)}
        out["same_exit_after"] = exit_id(mgr._lanes[lane].exit_ip) == exit_id(before)
    return out


async def _reopen_after(mgr: Any, lane: str, secrets: Secrets) -> dict[str, Any]:
    """Open the lane again once its proxy answers, the way a person would: a held lane is handed back first."""
    with contextlib.suppress(Exception):
        await mgr.close(lane)
    info = mgr.get(lane)
    steps = []
    if info.state.value == "quarantined":
        steps.append("quarantined: " + secrets.redact(info.quarantine_reason or "")[:300])
        with contextlib.suppress(Exception):
            await mgr.clear_quarantine(lane, by="owner")
            steps.append("quarantine cleared by the owner")
    try:
        info = await mgr.open(lane)
    except Exception as e:  # noqa: BLE001
        return {"steps": steps, "raised": type(e).__name__, "error": secrets.redact(str(e))[:400]}
    return {"steps": steps, "state": info.state.value,
            "exit": exit_id(mgr._lanes[lane].exit_ip) if info.state.value == "warm" else None,
            "reason": secrets.redact(info.quarantine_reason or info.hold or "")[:300]}


# ---------------------------------------------------------------- two accounts, one site, at once


LOGIN = ("https://the-internet.herokuapp.com/login", "tomsmith", "SuperSecretPassword!")  # the site's public test login


async def cmd_isolation(args: argparse.Namespace) -> dict[str, Any]:
    home = args.home
    a, b = args.lanes[:2]
    out: dict[str, Any] = {}
    async with node(home, max_warm_lanes=2) as rt:
        mgr = rt.lanes
        out["opens"] = {}
        for lane in (a, b):  # a proxy that flaps: try again, as a person would, a few times
            for attempt in range(1, 7):
                info = await mgr.open(lane)
                if info.state.value == "warm":
                    break
                await asyncio.sleep(20)
            out["opens"][lane] = {"attempts": attempt, "state": info.state.value}
            if info.state.value != "warm":
                return {**out, "both_warm": False}
        out["both_warm"] = all(mgr.get(x).state.value == "warm" for x in (a, b))

        async def as_account(lane: str, logs_in: bool) -> dict[str, Any]:
            m = mark(lane)
            async with mgr.using(lane) as page:
                await page.goto(f"https://httpbin.org/cookies/set?iso_{m}={m}", timeout=45_000)
                await page.evaluate("(m) => { localStorage.setItem('iso_' + m, m); sessionStorage.setItem('iso_' + m, m); }", m)
                if logs_in:
                    await page.goto(LOGIN[0], timeout=45_000)
                    await page.fill("#username", LOGIN[1])
                    await page.fill("#password", LOGIN[2])
                    await page.click("button[type=submit]")
                    await page.wait_for_url("**/secure", timeout=30_000)
                await asyncio.sleep(2)  # the other account works meanwhile
                await page.goto("https://httpbin.org/cookies", timeout=45_000)
                jar = await page.evaluate("() => JSON.parse(document.body.innerText).cookies")
                storage = await page.evaluate("() => ({ls: Object.keys(localStorage), ss: Object.keys(sessionStorage)})")
                await page.goto("https://the-internet.herokuapp.com/secure", timeout=45_000)
                secure_url = page.url
                text = await page.evaluate("() => document.body.innerText.slice(0, 400)")
            return {"cookies": sorted(jar), "storage": storage, "secure_page": secure_url.rsplit("/", 1)[-1],
                    "logged_in": "Secure Area" in text and "/secure" in secure_url}

        ra, rb = await asyncio.gather(as_account(a, True), as_account(b, False))
        out[a], out[b] = ra, rb
        out["shared_nothing"] = (not any(mark(a) in c for c in rb["cookies"]) and
                                 not any(mark(b) in c for c in ra["cookies"]) and
                                 not any(mark(a) in k for k in rb["storage"]["ls"] + rb["storage"]["ss"]) and
                                 not any(mark(b) in k for k in ra["storage"]["ls"] + ra["storage"]["ss"]) and
                                 ra["logged_in"] and not rb["logged_in"])
    return out


# ---------------------------------------------------------------- the firewall log


def cmd_firewall_up(args: argparse.Namespace) -> dict[str, Any]:
    """Log (not drop) every packet a lane's browser sends that is not to one of the home's proxies, and the
    same for the rig's own process tree (a browser starts there before it moves into its lane's scope)."""
    secrets = Secrets(args.home)
    # the lane slice must exist for the cgroup match: a unit that only holds it open
    subprocess.run(["systemd-run", "--unit=oaj-lanes-holder", "--slice=agentos-lanes.slice", "sleep", "infinity"],
                   capture_output=True, check=False)
    subprocess.run(["systemd-run", "--unit=oaj-rig-holder", f"--slice={RIG_SLICE}", "sleep", "infinity"],
                   capture_output=True, check=False)
    cg = subprocess.run(["systemctl", "show", "-p", "ControlGroup", "agentos-lanes.slice"], capture_output=True,
                        text=True, check=False).stdout.strip().split("=", 1)[-1].lstrip("/")
    rig_cg = RIG_SLICE
    for tool, lo in (("iptables", "127.0.0.0/8"), ("ip6tables", "::1/128")):
        for chain, prefix in ((CHAIN, "OAJ-LANE "), (RIG_CHAIN, "OAJ-RIG ")):
            subprocess.run([tool, "-N", chain], capture_output=True, check=False)
            subprocess.run([tool, "-F", chain], check=True)
            if tool == "iptables":
                for p in secrets.proxies.values():
                    subprocess.run([tool, "-A", chain, "-d", p.host, "-p", "tcp", "--dport", str(p.port), "-j", "RETURN",
                                    "-m", "comment", "--comment", f"proxy {p.label}"], check=True)
            subprocess.run([tool, "-A", chain, "-j", "LOG", "--log-prefix", prefix, "--log-uid"], check=True)
            subprocess.run([tool, "-A", chain, "-j", "RETURN"], check=True)
        for chain, path in ((CHAIN, cg or LANE_CGROUP), (RIG_CHAIN, rig_cg)):
            rule = ["OUTPUT", "-m", "cgroup", "--path", path, "-j", chain]
            if subprocess.run([tool, "-C", *rule], capture_output=True, check=False).returncode != 0:
                subprocess.run([tool, "-A", *rule], check=True)
    return {"lane_cgroup": cg, "rig_cgroup": rig_cg, "proxies": sorted(secrets.proxies)}


def cmd_firewall_read(args: argparse.Namespace) -> dict[str, Any]:
    secrets = Secrets(args.home)
    counts = {}
    for tool in ("iptables", "ip6tables"):
        out = subprocess.run([tool, "-L", CHAIN, "-v", "-n", "-x"], capture_output=True, text=True,
                             check=False).stdout
        for line in out.splitlines()[2:]:
            cols = line.split()
            if len(cols) < 3:
                continue
            what = re.search(r"/\* (proxy \S+) \*/", line)
            key = f"{tool}:{what.group(1) if what else cols[2]}"
            counts[key] = int(cols[0])
    since = args.since or "-6h"
    log = subprocess.run(["journalctl", "-k", "--since", since, "--no-pager", "-o", "short-iso"], capture_output=True,
                         text=True, check=False).stdout
    lane_lines = [ln for ln in log.splitlines() if "OAJ-LANE " in ln]
    rig_lines = [ln for ln in log.splitlines() if "OAJ-RIG " in ln]

    def dests(lines: list[str]) -> dict[str, int]:
        found: dict[str, int] = {}
        for ln in lines:
            dst = re.search(r"DST=(\S+)", ln)
            proto = re.search(r"PROTO=(\S+)", ln)
            dpt = re.search(r"DPT=(\d+)", ln)
            key = f"{proto.group(1) if proto else '?'}:{dst.group(1) if dst else '?'}:{dpt.group(1) if dpt else '?'}"
            found[key] = found.get(key, 0) + 1
        return found

    return {"chain_counters": counts, "lane_leaks": dests(lane_lines), "lane_leak_lines": len(lane_lines),
            "rig_direct": dests(rig_lines), "rig_direct_lines": len(rig_lines),
            "first_lane_leaks": [secrets.redact(ln)[:300] for ln in lane_lines[:5]]}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n", 1)[0])
    ap.add_argument("step", choices=["check", "fanout", "dead", "cut", "isolation", "firewall-up", "firewall-read"])
    ap.add_argument("--home", type=Path, required=True)
    ap.add_argument("--lanes", type=lambda s: [x for x in s.split(",") if x], default=[])
    ap.add_argument("--dead", type=lambda s: [x for x in s.split(",") if x], default=[])
    ap.add_argument("--lane")
    ap.add_argument("--expect", default="")
    ap.add_argument("--again", action="store_true", help="check: close and open each browser once more")
    ap.add_argument("--warm", type=int, default=1, help="max_warm_lanes for this run (1: every open is a switch)")
    ap.add_argument("--pages", type=int, default=8)
    ap.add_argument("--cut-after", type=float, default=15.0, help="cut: seconds into the run")
    ap.add_argument("--since")
    ap.add_argument("--out", type=Path)
    args = ap.parse_args()
    t0 = time.monotonic()
    step = {"check": cmd_check, "fanout": cmd_fanout, "dead": cmd_dead, "cut": cmd_cut, "isolation": cmd_isolation,
            "firewall-up": cmd_firewall_up, "firewall-read": cmd_firewall_read}[args.step]
    res = asyncio.run(step(args)) if asyncio.iscoroutinefunction(step) else step(args)
    text = Secrets(args.home).redact(json.dumps({"step": args.step, "seconds": round(time.monotonic() - t0, 1),
                                                 **res}, indent=2, sort_keys=True, default=str))
    if args.out:
        args.out.write_text(text)
    print(text)
    return 0


if __name__ == "__main__":
    sys.exit(main())
