"""A real agentosd for the live suite: Camoufox on Xvfb, real network, in a throwaway home.

The composition is production's (`openajar node serve`), with these settings for the suite:
- one browser at a time (max_warm_lanes = 1), one lane per site (`live/<site>`) whose site list holds
  only that site's domains, and no proxy: the lane leaves from this machine's own address;
- the exit self-check is off: a lane with no proxy has nothing to compare;
- an agent grant (`openajar grants issue --kind agent`) on workspace `live` with every site's domains
  and a commit ceiling, because the node counts every click a flow makes as commit. The suite holds
  only that grant. The owner approves what waits for a person through `openajar approvals approve`.

The home is under the checkout's `.node-home/live/` (never /tmp, a tmpfs on Ubuntu), removed after.
It runs only where the real browser does: Linux with Camoufox and Xvfb. skip_reason says why not.
On a Mac, scripts/live-rescue.sh runs the suite in the repo's environment image on Docker.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib.util
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
from collections.abc import Callable, Iterable
from pathlib import Path
from typing import Any, Self

from live.sites import Site

HOME_ROOT = Path(__file__).resolve().parents[2] / ".node-home" / "live"  # gitignored, on disk
WORKSPACE = "live"
FRESH_LANE = f"{WORKSPACE}/fresh"


def skip_reason(*, platform: str = sys.platform, which: Callable[[str], str | None] = shutil.which,
                has_module: Callable[[str], Any] = importlib.util.find_spec,
                env: dict[str, str] | None = None) -> str | None:
    """Why the live suite cannot run here, or None. Every reason says how to run it instead."""
    env = os.environ if env is None else env
    how = "run scripts/live-rescue.sh (on a Mac it runs the suite in Docker)"
    if not platform.startswith("linux"):
        return f"the real browser needs Linux with Camoufox and Xvfb: {how}"
    if which("Xvfb") is None:
        return f"Xvfb is not installed: {how}"
    for module in ("camoufox", "playwright"):
        if has_module(module) is None:
            return f"{module} is not installed (uv sync --extra node): {how}"
    if env.get("OPENAJAR_TEST_NO_INTERNET") == "1":
        return "this machine has no way out (OPENAJAR_TEST_NO_INTERNET=1), and the live suite needs real sites"
    return None


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _in_thread(make_coro: Callable[[], Any]) -> None:
    errors: list[BaseException] = []

    def target() -> None:
        try:
            asyncio.run(make_coro())
        except BaseException as e:  # noqa: BLE001 - raised again below
            errors.append(e)

    t = threading.Thread(target=target)
    t.start()
    t.join()
    if errors:
        raise errors[0]


class LiveNode:
    def __init__(self, sites: Iterable[Site], *, root: Path | None = None, keep_home: bool = False,
                 display_base: int | None = None) -> None:
        self.sites = list(sites)
        self.root = Path(root or os.environ.get("OPENAJAR_TEST_ROOT") or HOME_ROOT).expanduser()
        self.keep_home = keep_home
        env_base = os.environ.get("OPENAJAR_TEST_DISPLAY_BASE")
        self.display_base = display_base or (int(env_base) if env_base else 170)
        self.proc: subprocess.Popen[bytes] | None = None
        self.home = Path()
        self.port = 0
        self.agent_token = ""

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/mcp"

    def env(self) -> dict[str, str]:
        return {**os.environ, "OPENAJAR_HOME": str(self.home), "PYTHONUNBUFFERED": "1"}

    def __enter__(self) -> Self:
        from openajar.core.config import NodeConfig, save_config
        from openajar.core.models import LaneSpec
        from openajar.dev.node import prepare_home
        from openajar.node.lanes import build_lane_manager

        self.root.mkdir(parents=True, exist_ok=True)
        self.home = Path(tempfile.mkdtemp(prefix="run-", dir=self.root))
        self.home.chmod(0o700)
        prepare_home(self.home)
        self.port = free_port()
        d = self.display_base
        cfg = NodeConfig(name="live-node", home=self.home, mcp_host="127.0.0.1", mcp_port=self.port,
                         mcp_token=secrets.token_urlsafe(24), display_base=d, vnc_base=5000 + d,
                         viewer_base=6000 + d, max_slots=2, max_warm_lanes=1, idle_seconds=3600,
                         self_check=False)
        save_config(cfg)

        async def create() -> None:
            mgr = build_lane_manager(cfg)
            for s in self.sites:
                await mgr.create(LaneSpec(id=s.lane, sites=list(s.domains)))
            # a lane no test has used yet, for findings that only show on a fresh profile (test_findings.py)
            await mgr.create(LaneSpec(id=FRESH_LANE, sites=sorted({d for s in self.sites for d in s.domains})))

        _in_thread(create)
        self.agent_token = self.issue_grant()
        out = open(self.home / "daemon.out", "ab")
        try:
            self.proc = subprocess.Popen([sys.executable, "-m", "openajar.cli", "node", "serve"], env=self.env(),
                                         stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                         start_new_session=True)
        finally:
            out.close()
        deadline = time.monotonic() + 120
        while time.monotonic() < deadline:
            if self.proc.poll() is not None:
                raise RuntimeError(f"agentosd exited with {self.proc.returncode}: {self.tail()}")
            with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", self.port), 0.5):
                return self
            time.sleep(0.2)
        raise RuntimeError(f"agentosd did not listen on {self.port}: {self.tail()}")

    def __exit__(self, *exc: object) -> None:
        if self.proc is not None and self.proc.poll() is None:
            self.proc.send_signal(signal.SIGTERM)
            try:
                self.proc.wait(90)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait(10)
        if not self.keep_home:
            shutil.rmtree(self.home, ignore_errors=True)

    def issue_grant(self) -> str:
        args = [sys.executable, "-m", "openajar.cli", "grants", "issue", "--subject", "live-suite", "--kind", "agent",
                "--ceiling", "commit", "--workspace", WORKSPACE, "--ttl", "1d", "--note", "the live suite"]
        for domain in sorted({d for s in self.sites for d in s.domains}):
            args += ["--domain", domain]
        out = subprocess.run(args, env=self.env(), capture_output=True, text=True, timeout=60, check=False)
        token = next((line.strip() for line in out.stdout.splitlines() if line.strip().startswith("agt")), "")
        if out.returncode != 0 or not token:
            raise RuntimeError(f"could not issue the agent grant: {out.stderr[-600:]}")
        return token

    async def approve(self, approval_id: str) -> bool:
        """The owner, present, approves one approval (`openajar approvals approve`)."""
        return await asyncio.to_thread(approve_in, self.home, approval_id)

    async def accept(self, repair_id: str) -> dict[str, Any] | None:
        return await asyncio.to_thread(accept_in, self.home, repair_id)

    def tail(self, n: int = 3000) -> str:
        path = self.home / "daemon.out"
        return path.read_text(errors="replace")[-n:] if path.exists() else ""

    def target(self) -> Any:
        from live.stages import Target

        return Target(url=self.url, token=self.agent_token, approve=self.approve, lane_of=lambda s: s.lane,
                      accept=self.accept,
                      cli_env={"OPENAJAR_HOME": str(self.home), "OPENAJAR_TOKEN": self.agent_token,
                               "OPENAJAR_URL": f"http://127.0.0.1:{self.port}"})


def accept_in(home: Path, repair_id: str) -> dict[str, Any] | None:
    """The owner, present at the node, accepts a repair in person (`openajar flows repair accept`)."""
    out = subprocess.run([sys.executable, "-m", "openajar.cli", "flow", "repair", "accept", repair_id, "--json"],
                         env={**os.environ, "OPENAJAR_HOME": str(home)}, capture_output=True, text=True,
                         timeout=120, check=False)
    if out.returncode != 0:
        return {"error": (out.stderr or out.stdout)[-300:]}
    try:
        return json.loads(out.stdout)
    except ValueError:
        return {"error": out.stdout[-300:]}


def approve_in(home: Path, approval_id: str) -> bool:
    out = subprocess.run([sys.executable, "-m", "openajar.cli", "approvals", "approve", approval_id],
                         env={**os.environ, "OPENAJAR_HOME": str(home)}, capture_output=True, text=True,
                         timeout=60, check=False)
    return out.returncode == 0
