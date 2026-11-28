"""The dev node (openajar dev up's composition) in this process, as the live suite's target: the whole
harness with no network and no browser (tests/live/test_harness.py, and the rescue measure of the evals,
tests/env_eval/rescue.py). The owner's approve of a run's own start runs in this process as the CLI would run it;
nothing about a rescue asks the owner (docs/design/rescue.md 13, D6).
"""

from __future__ import annotations

import asyncio
import socket
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from live import stages


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


@asynccontextmanager
async def dev_node(home: Path):
    from openajar.dev.node import run

    announced: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
    stop = asyncio.Event()
    task = asyncio.create_task(run(home=home, port=free_port(), seed_lanes=True,
                                   announce=lambda n: announced.done() or announced.set_result(n), stop=stop))
    try:
        yield await asyncio.wait_for(announced, 30)
    finally:
        stop.set()
        await asyncio.wait_for(task, 30)


async def no_pause(seconds: float) -> None:
    return None


def approve_here(home: Path, approval_id: str) -> bool:
    """What `openajar approvals approve` does (live.node.approve_in), in this process: the CLI's start
    alone takes seconds on a Mac."""
    from openajar.core.config import load_config
    from openajar.policy.service import PolicyService

    PolicyService(home, node_config=load_config(home)).approvals.decide(approval_id, "approve", by="owner:cli")
    return True


def dev_target(node: Any) -> stages.Target:
    async def approve(approval_id: str) -> bool:
        return await asyncio.to_thread(approve_here, node.home, approval_id)

    return stages.Target(url=node.mcp_url, token=node.agent_token, approve=approve,
                         lane_of=lambda site: "biz-a/social", pause=no_pause, poll_s=0.1)
