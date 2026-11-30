"""The study's node, inside the environment image on Docker or on a cloud computer (scripts/intent-study.sh starts it).

One process holds, until it is stopped:
- the Harbor site on 127.0.0.1 (site.py), and its checker on 0.0.0.0 behind a token;
- agentosd (daemon.py: production's composition) in a throwaway home, its MCP on 0.0.0.0 inside the
  container, which the script publishes on this computer's loopback only;
- the lanes: `study/harbor` (Harbor only) and one per practice site, each listing only its domains, no
  proxy, the exit self-check off (a lane with no proxy has nothing to compare);
- an agent grant on workspace `study` with those domains and a commit ceiling;
- the owner: every approval that waits is approved and written to `owner.jsonl`, so a run can count how
  many times a person would have been asked.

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

from intent.site import Harbor, serve

WORKSPACE = "study"
PRACTICE = {"books": ("books.toscrape.com",), "quotes": ("quotes.toscrape.com",),
            "internet": ("the-internet.herokuapp.com",)}
HARBOR_LANE = f"{WORKSPACE}/harbor"
CHALLENGE_LANES = 10  # a lane a challenge held stays held for a person: each challenge run gets a fresh one


def lanes() -> dict[str, list[str]]:
    out = {HARBOR_LANE: ["127.0.0.1"]}
    out.update({f"{HARBOR_LANE}-c{i:02d}": ["127.0.0.1"] for i in range(1, CHALLENGE_LANES + 1)})
    out.update({f"{WORKSPACE}/{k}": list(v) for k, v in PRACTICE.items()})
    return out


def cli(home: Path, *args: str, timeout: float = 60) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, "-m", "openajar.cli", *args], env={**os.environ, "OPENAJAR_HOME": str(home)},
                          capture_output=True, text=True, timeout=timeout, check=False)


def owner_loop(home: Path, stop: threading.Event) -> None:
    log = home / "owner.jsonl"
    seen: set[str] = set()
    while not stop.wait(2.0):
        out = cli(home, "approvals", "list", "--json")
        try:
            pending = json.loads(out.stdout or "[]")
        except ValueError:
            continue
        items = pending.get("approvals", pending) if isinstance(pending, dict) else pending
        for ap in items if isinstance(items, list) else []:
            aid = str(ap.get("id") or "")
            if not aid or aid in seen or ap.get("kind") == "question":
                continue
            seen.add(aid)
            done = cli(home, "approvals", "approve", aid)
            with log.open("a") as f:
                f.write(json.dumps({"t": time.time(), "id": aid, "ok": done.returncode == 0,
                                    "summary": str(ap.get("summary") or ap.get("title") or "")[:200],
                                    "effect": ap.get("effect"), "tool": ap.get("tool")}) + "\n")


def main() -> None:
    from openajar.core.config import NodeConfig, save_config
    from openajar.core.models import LaneSpec
    from openajar.dev.node import prepare_home
    from openajar.node.lanes import build_lane_manager

    home = Path(os.environ["OPENAJAR_HOME"])
    mcp_port, site_port, checker_port = (int(os.environ[k]) for k in ("STUDY_MCP_PORT", "STUDY_SITE_PORT",
                                                                       "STUDY_CHECKER_PORT"))
    prepare_home(home)
    bind = os.environ.get("STUDY_BIND", "0.0.0.0")  # inside Docker; on a cloud computer loopback (an ssh tunnel)
    cfg = NodeConfig(name="intent-node", home=home, mcp_host=bind, mcp_bind_any=bind != "127.0.0.1", mcp_port=mcp_port,
                     mcp_token=secrets.token_urlsafe(24), display_base=180, vnc_base=5180, viewer_base=6180,
                     max_slots=2, max_warm_lanes=1, idle_seconds=3600, self_check=False,
                     rescue_intent=os.environ.get("STUDY_RESCUE_INTENT") == "1")
    save_config(cfg)

    async def create() -> None:
        mgr = build_lane_manager(cfg)
        for lane, sites in lanes().items():
            await mgr.create(LaneSpec(id=lane, sites=sites))

    asyncio.run(create())
    args = ["grants", "issue", "--subject", "intent-study", "--kind", "agent", "--ceiling", "commit", "--workspace",
            WORKSPACE, "--ttl", "2d", "--note", "the intent study"]
    for d in sorted({d for s in lanes().values() for d in s}):
        args += ["--domain", d]
    out = cli(home, *args)
    token = next((ln.strip() for ln in out.stdout.splitlines() if ln.strip().startswith("agt")), "")
    if not token:
        raise SystemExit(f"no agent grant: {out.stdout[-400:]} {out.stderr[-600:]}")
    checker_token = secrets.token_urlsafe(24)
    harbor = Harbor()
    stop = threading.Event()

    def site_thread() -> None:
        async def run() -> None:
            async with serve(harbor, port=site_port, checker_port=checker_port, token=checker_token,
                             checker_host=bind):
                while not stop.is_set():
                    await asyncio.sleep(0.5)
        asyncio.run(run())

    threading.Thread(target=site_thread, daemon=True).start()
    with (home / "daemon.out").open("ab") as out_f:
        daemon = subprocess.Popen([sys.executable, "-m", "intent.daemon"], env={**os.environ, "PYTHONUNBUFFERED": "1"},
                                  stdout=out_f, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                  start_new_session=True)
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
        "checker_port": checker_port, "checker_token": checker_token, "lanes": lanes(), "home": str(home)}))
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
