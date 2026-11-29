"""The universal benchmark's node, on a cloud computer (scripts/universal-bench.sh up starts it, with no Docker).

One process holds, until it is stopped:
- the Daybreak site on 127.0.0.1 (site.py), and its checker behind a token;
- agentosd (intent.daemon: production's composition, the lanes allowed to reach loopback) in a throwaway home,
  its MCP on loopback, reached from the computer that runs the models through an ssh tunnel;
- the lanes: one per fixture task, `bench/u01` to `bench/u06` (Daybreak only), and one per public site,
  each listing only its domain;
- an agent grant on workspace `bench` with those domains and a commit ceiling, as the intent study's (a flow that
  clicks counts as commit until a person vouches, and nothing in the benchmark posts);
- the owner: every approval that waits is approved and written to `owner.jsonl`, so a run can count how often a
  person would have been asked.

It writes `info.json` (ports, tokens) into the home and serves until SIGTERM.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import secrets
import signal
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

from intent.node_main import cli, owner_loop

from universal import tasks as T
from universal.site import Daybreak, serve

WORKSPACE = T.WORKSPACE
PUBLIC = {"books": ("books.toscrape.com",), "quotes": ("quotes.toscrape.com",), "hn": ("news.ycombinator.com",)}


def lanes() -> dict[str, list[str]]:
    """A clean browser per fixture task (Daybreak only), and one per public site listing only its domain."""
    out = {t.lanes[0]: ["127.0.0.1"] for t in T.MAKE if t.node == "fixture"}
    out.update({f"{WORKSPACE}/{k}": list(v) for k, v in PUBLIC.items()})
    return out


def main() -> None:
    from openajar.core.config import NodeConfig, save_config
    from openajar.core.models import LaneSpec
    from openajar.dev.node import prepare_home
    from openajar.node.lanes import build_lane_manager

    home = Path(os.environ["OPENAJAR_HOME"])
    mcp_port, site_port, checker_port = (int(os.environ[k]) for k in ("BENCH_MCP_PORT", "BENCH_SITE_PORT",
                                                                       "BENCH_CHECKER_PORT"))
    prepare_home(home)
    base = int(os.environ.get("BENCH_DISPLAY_BASE", "180"))  # two nodes on one machine (new, baseline) take two
    cfg = NodeConfig(name="universal-node", home=home, mcp_host="127.0.0.1", mcp_port=mcp_port,
                     mcp_token=secrets.token_urlsafe(24), display_base=base, vnc_base=5000 + base,
                     viewer_base=6000 + base,
                     max_slots=2, max_warm_lanes=2, idle_seconds=3600, self_check=False)
    save_config(cfg)

    async def create() -> None:
        mgr = build_lane_manager(cfg)
        for lane, sites in lanes().items():
            await mgr.create(LaneSpec(id=lane, sites=sites))

    asyncio.run(create())
    args = ["grants", "issue", "--subject", "universal-bench", "--kind", "agent", "--ceiling", "commit", "--workspace",
            WORKSPACE, "--ttl", "2d", "--note", "the universal playbook benchmark"]
    for d in sorted({d for s in lanes().values() for d in s}):
        args += ["--domain", d]
    out = cli(home, *args)
    token = next((ln.strip() for ln in out.stdout.splitlines() if ln.strip().startswith("agt")), "")
    if not token:
        raise SystemExit(f"no agent grant: {out.stdout[-400:]} {out.stderr[-600:]}")
    checker_token = secrets.token_urlsafe(24)
    daybreak = Daybreak()
    stop = threading.Event()

    def site_thread() -> None:
        async def run() -> None:
            async with serve(daybreak, port=site_port, checker_port=checker_port, token=checker_token):
                while not stop.is_set():
                    await asyncio.sleep(0.5)
        asyncio.run(run())

    threading.Thread(target=site_thread, daemon=True).start()
    with (home / "daemon.out").open("ab") as out_f:
        daemon = subprocess.Popen([sys.executable, "-m", "intent.daemon"], env={**os.environ, "PYTHONUNBUFFERED": "1"},
                                  stdout=out_f, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                  start_new_session=True)
    (home / "daemon.pid").write_text(str(daemon.pid))  # the script stops this node's own daemon, never another's
    deadline = time.monotonic() + 180
    while time.monotonic() < deadline:
        if daemon.poll() is not None:
            raise SystemExit(f"agentosd exited: {(home / 'daemon.out').read_text(errors='replace')[-3000:]}")
        with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", mcp_port), 0.5):
            break
        time.sleep(0.3)
    threading.Thread(target=owner_loop, args=(home, stop), daemon=True).start()
    (home / "info.json").write_text(json.dumps({
        "mcp_port": mcp_port, "agent_token": token, "site": f"http://127.0.0.1:{site_port}",
        "checker_port": checker_port, "checker_token": checker_token, "lanes": lanes(), "home": str(home),
        "mcp_token": cfg.mcp_token}))
    print("ready", flush=True)

    def end(*_: object) -> None:
        stop.set()

    signal.signal(signal.SIGTERM, end)
    signal.signal(signal.SIGINT, end)
    while not stop.is_set() and daemon.poll() is None:
        time.sleep(0.5)
    if daemon.poll() is None:
        daemon.send_signal(signal.SIGTERM)
        with contextlib.suppress(subprocess.TimeoutExpired):
            daemon.wait(60)


if __name__ == "__main__":
    main()
