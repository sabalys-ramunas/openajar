"""Many accounts on one machine, with real Camoufox browsers (docs/design/many-accounts.md): a switch puts
each account behind its own proxy, with its own exit, timezone and language, every time, and nothing of
one account is visible to another, channel by channel.

Run on a Linux machine with Xvfb, x11vnc and Camoufox (an openajar environment, as root for the DNS
capture):
  uv run pytest -m node tests/node/test_many_accounts_node.py -q -s
Throwaway lanes only, under .node-home/ of this checkout, behind test proxies of our own on loopback
(tests/node/many_accounts_rig.py), against the fixture site on 127.0.0.1. No account, no third party.
OPENAJAR_TEST_RESULTS=<file> keeps the measurements (switch time, memory per lane) as JSON.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import shutil
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path

import pytest
from many_accounts_rig import (
    ACCOUNTS,
    LABELS,
    READ_JS,
    RTC_JS,
    WRITE_JS,
    LoopProxy,
    Site,
    _prepare,
    _verify,
    build_manager,
    fake_exits,
    mark,
    rss_mb,
    sqlite_rows,
)

from openajar.core.models import LaneSpec, LaneState
from openajar.node.camoufox.engine import browser_pids_under
from openajar.node.display import kill_processes

pytestmark = [
    pytest.mark.node,
    pytest.mark.skipif(sys.platform != "linux", reason="needs a Linux node with Xvfb, x11vnc and Camoufox"),
]

ROOT = Path(os.environ.get("OPENAJAR_TEST_ROOT", Path(__file__).resolve().parents[2] / ".node-home"))
RESULTS = os.environ.get("OPENAJAR_TEST_RESULTS")
LANES = list(ACCOUNTS)
A, B, C = LANES


def keep(name: str, data) -> None:
    print(f"\n[many-accounts] {name}: {json.dumps(data, sort_keys=True)}")
    if RESULTS:
        path = Path(RESULTS)
        doc = json.loads(path.read_text()) if path.exists() else {}
        doc[name] = data
        path.write_text(json.dumps(doc, indent=2, sort_keys=True))


@pytest.fixture
def home():
    d = ROOT / f"many-{uuid.uuid4().hex[:8]}"
    d.mkdir(parents=True)
    yield d
    shutil.rmtree(d, ignore_errors=True)


@pytest.fixture
def site():
    s = Site()
    yield s
    s.stop()


@pytest.fixture
def proxies(site):
    from many_accounts_rig import free_port

    port = free_port()  # one port, each proxy on its own loopback address
    ps = {lane: LoopProxy(ip, site.port, port=port).start() for lane, (ip, _) in ACCOUNTS.items()}
    undo = fake_exits(ps)
    yield ps
    undo()
    for p in ps.values():
        p.stop()


@pytest.fixture
async def node(home, site, proxies):
    made = []

    async def make(**cfg):
        mgr = build_manager(home, site, proxies, **cfg)
        await mgr.start()
        made.append(mgr)
        for lane in LANES:
            if mgr.store.get(lane) is None:
                await mgr.create(LaneSpec(id=lane, proxy_label=LABELS[lane]))
        return mgr

    yield make
    for mgr in made:
        await mgr.shutdown()
    leftover = browser_pids_under(home)
    await kill_processes(leftover)
    assert not leftover, f"browsers left running after the test: {leftover}"


def pin_of(mgr, lane) -> dict:
    data = json.loads(mgr.config.fingerprint_path(lane).read_text())
    return {"timezone": data.get("timezone"), "language": data.get("navigator.language") or data.get("locale:language")}


async def visit(mgr, site, lane, path, js=READ_JS, arg=None):
    async with mgr.using(lane) as page:
        await page.goto(site.url(path))
        return await (page.evaluate(js, arg) if arg is not None else page.evaluate(js))


# ---------------------------------------------------------------- the switch


async def test_each_switch_puts_the_account_behind_its_own_exit_with_its_own_clock_and_language(node, site, proxies):
    mgr = await node(max_warm_lanes=1)  # one browser at a time: every open is a switch
    seen, switches = [], []
    for lane in (A, B, C, A, B, C, A):
        t0 = time.monotonic()
        info = await mgr.open(lane)
        took = time.monotonic() - t0
        assert info.state == LaneState.WARM, info.quarantine_reason
        rss = rss_mb(mgr._lanes[lane].session.pid)
        got = await visit(mgr, site, lane, f"/page?lane={mark(lane)}")
        seen.append((lane, got["ip"], got["timezone"], got["language"]))
        switches.append({"to": lane, "seconds": round(took, 2), "rss_mb": rss})
    for lane, ip, tz, lang in seen:
        assert ip == ACCOUNTS[lane][0], (lane, ip)  # its own exit, read inside its browser, every time
        assert (tz, lang.split("-")[0]) == (pin_of(mgr, lane)["timezone"], pin_of(mgr, lane)["language"].split("-")[0])
    zones = {lane: tz for lane, _, tz, _ in seen}
    assert len(set(zones.values())) == 3, zones  # three places, one per account
    for lane in LANES:
        own = ACCOUNTS[lane][0]
        assert site.peers(f"lane={mark(lane)}") == {own}  # never another account's exit, never direct
        for other in LANES:
            if other != lane:
                assert not proxies[other].saw(f"lane={mark(lane)}"), (lane, other)
    assert "127.0.0.1" not in {h["peer"] for h in site.hits}  # nothing reached the site around a proxy
    events = {lane: [e.detail for e in mgr.store.events(lane) if e.kind == "switched_in"] for lane in LANES}
    for lane in LANES:
        assert {e["exit_ip"] for e in events[lane]} == {ACCOUNTS[lane][0]}
        assert len({e["pin"] for e in events[lane]}) == 1  # the same device every launch
    first = {lane: next(s for s in switches if s["to"] == lane) for lane in LANES}
    later = [s for s in switches[3:]]
    keep("switch", {"first_launch": first, "switches": later,
                    "switch_seconds_median": sorted(s["seconds"] for s in later)[len(later) // 2],
                    "rss_mb_median": sorted(s["rss_mb"] for s in later)[len(later) // 2],
                    "zones": zones})


# ---------------------------------------------------------------- storage, cache, history, forms


async def test_storage_cache_history_and_forms_stay_with_their_account(node, site):
    mgr = await node(max_warm_lanes=1)
    wrote = await visit(mgr, site, A, f"/page?lane={mark(A)}", WRITE_JS, mark(A))
    assert wrote["cached"] == "1"  # A's HTTP cache now holds /cached
    async with mgr.using(A) as page:  # a form A sends, and a page A visits: its autofill and history
        await page.goto(site.url(f"/form?lane={mark(A)}"))
        await page.fill("#company", f"Company {mark(A)} secret")
        await page.click("#send")
        await page.wait_for_url("**/thanks**")
        await page.goto(site.url(f"/secret-{mark(A)}-page?lane={mark(A)}"))
    b = await visit(mgr, site, B, f"/page?lane={mark(B)}")
    a = await visit(mgr, site, A, f"/page?lane={mark(A)}&again=1")
    nothing_of_a = [x for x in [b["cookies"], b["server_cookies"], *b["ls"], *b["ss"], *map(str, b["idb"]),
                                *map(str, b["sw"] if isinstance(b["sw"], list) else []),
                                *map(str, b["caches"] if isinstance(b["caches"], list) else [])]
                    if mark(A) in x]
    assert nothing_of_a == [], nothing_of_a
    assert b["cached"] == "2" and a["cached"] == "1"  # B fetched for itself; A's copy stayed A's
    assert f"c_{mark(A)}=1" in a["cookies"] and f"srv_{mark(A)}=1" in a["server_cookies"]
    assert f"ls_{mark(A)}" in a["ls"] and f"idb_{mark(A)}" in a["idb"]
    assert a["ss"] == []  # session storage ends with the browser, as in any browser
    if wrote["sw"] == "registered":
        assert a["sw"] and all(mark(A) in u for u in a["sw"]) and b["sw"] == []
    if wrote["cs"] == "put":
        assert a["caches"] == [f"c_{mark(A)}"] and b["caches"] == []
    for lane in LANES:
        await mgr.close(lane)
    pa, pb = mgr.config.profile_dir(A), mgr.config.profile_dir(B)
    secret = f"Company {mark(A)} secret"
    # Camoufox turns form history and saved passwords off (browser.formfill.enable, signon.rememberSignons):
    # no profile keeps what a form was given, so there is nothing to offer another account; logins come
    # from the vault, bound to their own lane
    for profile in (pa, pb):
        assert sqlite_rows(profile / "formhistory.sqlite", "SELECT value FROM moz_formhistory") == []
        assert secret not in (profile / "logins.json").read_text() if (profile / "logins.json").exists() else True
    assert any(f"secret-{mark(A)}" in u for (u,) in sqlite_rows(pa / "places.sqlite", "SELECT url FROM moz_places"))
    assert not any(mark(A) in u for (u,) in sqlite_rows(pb / "places.sqlite", "SELECT url FROM moz_places"))
    assert not any(mark(A) in n for (n,) in sqlite_rows(pb / "cookies.sqlite", "SELECT name FROM moz_cookies"))
    keep("storage", {"service_worker": wrote["sw"], "cache_storage": wrote["cs"], "b_saw": b, "a_saw_again": a})


# ---------------------------------------------------------------- display, clipboard, downloads


def x_env(viewer) -> dict:
    return {**os.environ, "DISPLAY": viewer.display, **({"XAUTHORITY": viewer.xauthority} if viewer.xauthority else {})}


def window_names(viewer) -> str:
    out = subprocess.run(["xwininfo", "-root", "-tree"], env=x_env(viewer), capture_output=True, text=True, timeout=20,
                         check=False)
    return out.stdout


def clipboard(viewer) -> str:
    out = subprocess.run(["xclip", "-o", "-selection", "clipboard"], env=x_env(viewer), capture_output=True,
                         text=True, timeout=5, check=False)
    return out.stdout if out.returncode == 0 else ""


@pytest.mark.skipif(not (shutil.which("xclip") and shutil.which("xwininfo")), reason="needs xclip and xwininfo")
async def test_side_by_side_each_account_has_its_own_screen_clipboard_and_downloads(node, site):
    from openajar.node.files import LaneFiles

    mgr = await node(max_warm_lanes=2)
    for lane in (A, B):
        async with mgr.using(lane) as page:
            await page.goto(site.url(f"/clip?lane={mark(lane)}"))
            await page.click("#copy")
            await page.wait_for_timeout(500)
            async with page.expect_download() as dl:
                await page.evaluate("(u) => { const a = document.createElement('a'); a.href = u; a.download = ''; "
                                    "document.body.appendChild(a); a.click(); }", site.url(f"/download?lane={mark(lane)}"))
            await (await dl.value).path()
    viewers = {lane: mgr._lanes[lane].viewer for lane in (A, B)}
    assert viewers[A].display != viewers[B].display
    for lane, other in ((A, B), (B, A)):
        names = window_names(viewers[lane])
        assert f"many {mark(lane)} clip" in names and f"many {mark(other)}" not in names
        assert clipboard(viewers[lane]) == f"clip-{mark(lane)}-secret"
    for lane, other in ((A, B), (B, A)):
        await asyncio.sleep(1.0)
        files = LaneFiles(mgr.config.lane_dir(lane) / "files").list("outbox")
        assert [f.name for f in files] == [f"{mark(lane)}.csv"], files
        assert not any(mark(other) in f.name for f in files)
    keep("screens", {lane: viewers[lane].display for lane in (A, B)})


# ---------------------------------------------------------------- DNS and WebRTC


async def test_names_and_webrtc_never_leave_around_the_account_proxy(node, site):
    mgr = await node(max_warm_lanes=1)
    await mgr.open(B)
    stun = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    stun.bind(("127.0.0.1", 0))
    stun.settimeout(0.2)
    port = stun.getsockname()[1]
    capture = None
    if shutil.which("tcpdump") and os.geteuid() == 0:
        argv = ["tcpdump", "-l", "-n", "-i", "any", "-s", "0", "-A", "udp port 53 or tcp port 53"]
        capture = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,  # noqa: ASYNC220
                                   text=True)
        await asyncio.sleep(1.5)
    try:
        with contextlib.suppress(OSError):  # the capture's positive control: a lookup it must see
            await asyncio.to_thread(socket.getaddrinfo, "capture-control.example", 80)
        async with mgr.using(B) as page:
            await page.goto(site.url(f"/prefetch?lane={mark(B)}"))
            await page.hover("a")
            await page.wait_for_timeout(3000)
            candidates = await page.evaluate(RTC_JS % port)
        got = []
        for _ in range(10):
            try:
                got.append(stun.recvfrom(2048))
            except TimeoutError:
                pass
    finally:
        stun.close()
        dns = ""
        if capture is not None:
            capture.terminate()
            dns = capture.communicate(timeout=10)[0]
    assert got == []  # no STUN packet went straight from the machine
    reflexive = {c.split()[4] for c in candidates if " typ srflx " in c}
    assert reflexive <= {ACCOUNTS[B][1]}, reflexive  # WebRTC shows B's own exit, never the machine's
    machine = set(socket.gethostbyname_ex(socket.gethostname())[2]) - {"127.0.0.1", "127.0.1.1"}
    assert not any(ip in c for c in candidates for ip in machine), candidates
    if capture is not None:
        assert "capture-control" in dns  # the capture sees the machine's lookups
        assert f"leak-{mark(B)}" not in dns  # no name of the page was looked up on the machine
    keep("dns_webrtc", {"candidates": candidates, "dns_captured": capture is not None,
                        "dns_leaks": [line for line in dns.splitlines() if "leak-" in line][:5]})


# ---------------------------------------------------------------- a proxy down or moved


async def test_a_proxy_down_holds_its_account_only_and_never_falls_back(node, site, proxies):
    mgr = await node(max_warm_lanes=3)
    assert (await mgr.open(A)).state == LaneState.WARM
    await mgr.close(A)
    proxies[B].stop()
    info = await mgr.open(B)
    assert info.state == LaneState.QUARANTINED and "proxy pb" in info.quarantine_reason
    for lane in (A, C):
        assert (await mgr.open(lane)).state == LaneState.WARM
    assert not site.peers(f"lane={mark(B)}") and "127.0.0.1" not in {h["peer"] for h in site.hits}
    proxies[B].start()
    assert (await mgr.open(B)).state == LaneState.WARM
    assert (await visit(mgr, site, B, f"/page?lane={mark(B)}"))["ip"] == ACCOUNTS[B][0]
    keep("proxy_down", {"reason": info.quarantine_reason})


async def test_an_exit_that_moved_holds_its_account(node, site, proxies):
    mgr = await node(max_warm_lanes=3)
    assert (await mgr.open(C)).state == LaneState.WARM
    await mgr.close(C)
    proxies[C].stop()
    proxies[C].out_ip = "127.0.0.9"  # the same proxy now leaves from another address
    proxies[C].start()
    info = await mgr.open(C)
    assert info.state == LaneState.QUARANTINED and "127.0.0.9" in info.quarantine_reason
    assert (await mgr.open(A)).state == LaneState.WARM
    keep("exit_moved", {"reason": info.quarantine_reason})


# ---------------------------------------------------------------- a restart of the node


async def test_a_restart_keeps_each_account_exactly_as_it_was(home):
    before = await _prepare(home)
    after = await _verify(home)
    assert after["same"], after["diff"]
    for lane in LANES:
        assert before[lane]["exit_ip"] == ACCOUNTS[lane][0] and before[lane]["other_marks"] == []
        assert len(before[lane]["own_marks"]) >= 2
    keep("restart", {"before": before, "after": after["now"]})


# ---------------------------------------------------------------- one call, three accounts


async def test_one_flow_run_posts_for_three_accounts_each_as_itself(node, site):
    from openajar.core.runtime import Runtime
    from openajar.node.flow_driver import driver_factory
    from openajar.runner.fakes import FakeCtx
    from openajar.runner.same_content import SameContent
    from openajar.runner.service import build
    from openajar.runner.tools import tool_specs

    mgr = await node(max_warm_lanes=1)  # one browser at a time: the machine switches account to account
    SHOP = "shop.test"  # a name only each account's own proxy resolves
    runtime = Runtime(lanes=mgr)
    runner = build(runtime, home=mgr.config.home, driver_factory=driver_factory(runtime), max_concurrent=2,
                   dispatch_interval_s=0.2)
    runtime.flows.save({
        "id": "any.site.post", "title": "Post a note", "lane": "*/site", "effect": "commit", "domain": "shop.test",
        "params": {"type": "object", "additionalProperties": False, "required": ["text"],
                   "properties": {"text": {"type": "string", "show": True}}},
        "steps": [
            {"type": "navigate", "url": site.url("/compose", SHOP)},
            {"type": "fill", "locator": {"role": "textbox", "name": "Text"}, "param": "text",
             "readback": {"condition": {"kind": "value", "equals": "${text}"}}},
            {"type": "click", "locator": {"role": "button", "name": "Post"}, "writes": True},
            {"type": "readback", "url": site.url("/mine", SHOP), "locator": {"css": "#mine"},
             "condition": {"kind": "text", "contains": "${text}"}},
        ]})
    flow_run = next(s for s in tool_specs(runtime) if s.name == "flow_run").handler
    texts = {A: "Biz A: our autumn menu is out", B: "Biz B opens a second shop", C: "Biz C is hiring two mechanics"}
    await runner.start()
    try:
        t0 = time.monotonic()
        out = await flow_run(FakeCtx(runtime), name="any.site.post", accounts=LANES,
                             per_account={lane: {"text": t} for lane, t in texts.items()}, wait_seconds=110)
        took = time.monotonic() - t0
        with pytest.raises(SameContent, match="reads as coordinated"):
            await flow_run(FakeCtx(runtime), name="any.site.post", accounts=[A, B], params={"text": "Same words"})
    finally:
        await runner.stop()
    assert out["status"] == "succeeded_verified", [a.get("error") for a in out["accounts"]]
    assert [a["on"] for a in out["accounts"]] == LANES and out["parallel"] == 1
    assert sorted((p["peer"], p["text"]) for p in site.posts) == sorted(
        (ACCOUNTS[lane][0], t) for lane, t in texts.items())  # each posted from its own exit, as itself
    keep("fanout", {"seconds": round(took, 1), "accounts": [{"on": a["on"], "status": a["status"],
                                                            "summary": a["summary"]} for a in out["accounts"]]})
