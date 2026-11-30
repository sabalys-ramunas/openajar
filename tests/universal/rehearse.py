"""A rehearsal of the benchmark on this computer with no browser: `openajar dev up`'s node (the daemon's own
composition over the dev fakes) whose tabs also open Daybreak (fakeweb.py), and Daybreak's checker.

    PYTHONPATH=src:tests uv run python -m universal.rehearse      # serves until Ctrl-C; writes the info file
    BENCH_INFO=.node-home/universal/rehearse.json BENCH_LANE=biz-a/shop PYTHONPATH=src:tests \\
        uv run python -m universal.run make --way new --tasks u01 --cap 0.5

It finds bugs in the tools and the harness cheaply. Its numbers are a fake page's (no script, no network): the
benchmark's numbers come from the real browser on the cloud computer.
"""

from __future__ import annotations

import asyncio
import json
import os
import secrets
from pathlib import Path

from universal import fakeweb
from universal.site import Daybreak, serve


def free_port() -> int:
    import socket

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


INFO = Path(__file__).resolve().parents[2] / ".node-home" / "universal" / "rehearse.json"
CHECKER_PORT = int(os.environ.get("BENCH_CHECKER_PORT", "7832"))


async def main() -> None:
    from openajar.dev import node as devnode
    from openajar.dev import web

    daybreak = Daybreak()
    social = web.dev_site

    def merged():  # the dev site, and Daybreak beside it
        s = social()
        s.routes.update(fakeweb.site(daybreak).routes)
        return s

    web.dev_site = merged
    token = secrets.token_urlsafe(24)
    ready: asyncio.Future = asyncio.get_running_loop().create_future()
    stop = asyncio.Event()

    lanes_made: list[str] = []

    def announce(n: devnode.DevNode) -> None:
        from openajar.core.models import LaneSpec

        async def more() -> None:  # a clean browser per task, so no session finds another's flow on its own
            for t in ("u01", "u02", "u03", "u04", "u05", "u06"):
                await n.lanes.create(LaneSpec(id=f"biz-a/{t}"))
                lanes_made.append(f"biz-a/{t}")

        asyncio.get_running_loop().create_task(more())
        INFO.parent.mkdir(parents=True, exist_ok=True)
        INFO.write_text(json.dumps({"mcp_port": n.port, "agent_token": n.agent_token, "site": fakeweb.BASE,
                                    "checker_port": CHECKER_PORT, "checker_token": token, "home": str(n.home)}))
        if not ready.done():
            ready.set_result(n)
        print("ready", INFO, flush=True)

    async with serve(daybreak, port=free_port(), checker_port=CHECKER_PORT, token=token):
        await devnode.run(home=None, port=free_port(), seed_lanes=True, announce=announce, stop=stop)


if __name__ == "__main__":
    asyncio.run(main())
