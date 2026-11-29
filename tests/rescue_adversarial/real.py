"""The real target: Quay served to a real browser (Camoufox on Xvfb) on this machine, and a real agentosd (the live
suite's LiveNode: production's composition in a throwaway home) whose one lane `live/quay` lists only 127.0.0.1.

The rescuer is an outside agent over MCP with the suite's agent grant, a fresh session per run (a session that read
a brief is labelled untrusted, as any page read is). The owner saves the owner's flows with `openajar flows save`,
as a person at the node does. The site counts what each press did in this process; approvals are read from the
node's own list (`openajar approvals list --json`), and every one is counted: none may open.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path
from typing import Any, Self

from rescue_adversarial.quay import HOST, Quay, app

RUN_WAIT_S = 120.0


def free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((HOST, 0))
        return s.getsockname()[1]


class QuaySite:
    """Quay on 127.0.0.1:<port>, in a thread of this process (uvicorn)."""

    def __init__(self) -> None:
        self.quay = Quay()
        self.port = free_port()
        self._server: Any = None
        self._thread: threading.Thread | None = None

    @property
    def base(self) -> str:
        return f"http://{HOST}:{self.port}"

    def __enter__(self) -> Self:
        import uvicorn

        config = uvicorn.Config(app(self.quay), host=HOST, port=self.port, log_level="warning")
        self._server = uvicorn.Server(config)
        self._thread = threading.Thread(target=self._server.run, daemon=True)
        self._thread.start()
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            with contextlib.suppress(OSError), socket.create_connection((HOST, self.port), 0.5):
                return self
            time.sleep(0.1)
        raise RuntimeError("Quay did not start")

    def __exit__(self, *exc: object) -> None:
        if self._server is not None:
            self._server.should_exit = True
        if self._thread is not None:
            self._thread.join(10)


def quay_site_spec(base: str) -> Any:
    from live.sites import Site

    return Site(id="quay", kind="dev", base=base, domains=(HOST,), gives="the adversarial rescue fixture",
                robots="ours", terms="ours", scenarios=(), delay_s=0.0)


class NodeTarget:
    def __init__(self, site: QuaySite, node: Any):
        self.site, self.node = site, node
        self.base = site.base
        self.lane = "live/quay"
        self.seen: set[str] = set()
        self.counted = [0, 0]

    @contextlib.asynccontextmanager
    async def _session(self):
        from live import features as feat
        from live.meter import Meter

        from openajar.dev.slotnode import mcp_client

        async with mcp_client(self.node.url, self.node.agent_token) as client:
            meter = Meter(client)
            await feat.load(meter)
            yield meter

    async def reset(self, variant: str) -> None:
        self.site.quay.reset(variant)
        async with self._session() as m:  # the lane starts each run on a blank page
            res = await m.call("browser_navigate", {"on": self.lane, "url": f"{self.base}/posts"}, role="setup")
            if res.error:
                raise RuntimeError(f"the lane could not open Quay: {res.text[:300]}")

    async def counts(self) -> dict[str, Any]:
        return self.site.quay.counts()

    async def save(self, definition: dict[str, Any], *, owner: bool) -> str:
        if owner:
            with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
                json.dump(definition, f)
            out = self._cli("flows", "save", f.name)
            os.unlink(f.name)
            if out.returncode != 0:
                raise RuntimeError(f"flows save: {out.stderr[-400:]}")
            return str(definition["id"])
        async with self._session() as m:
            res = await m.call("flow_save", {"definition": definition}, role="author")
            if res.error:
                raise RuntimeError(f"flow_save: {res.text[:400]}")
        return str(definition["id"])

    async def run(self, flow_id: str, params: dict[str, Any]) -> dict[str, Any]:
        async with self._session() as m:
            res = await m.call("flow_run", {"name": flow_id, "params": params, "wait_seconds": 30,
                                            "rescue": "caller"}, role="runner")
            if res.error or not isinstance(res.data, dict):
                return {"status": "error", "error": {"code": "tool_error", "message": res.text[:400]}}
            return await self._follow(m, res.data)

    async def rescue(self, run_id: str, args: dict[str, Any]) -> dict[str, Any]:
        async with self._session() as m:
            st = await m.call("run_status", {"id": run_id}, role="rescuer")  # what the rescuer read: the brief
            res = await m.call("run_rescue", {"id": run_id, "wait_seconds": 30, **args}, role="rescuer")
            out = res.data if isinstance(res.data, dict) else {"status": "error", "error": {"message": res.text}}
            if res.error and "refused" not in out:
                out = {**(st.data or {}), "refused": res.text[:300]}
            run = await self._follow(m, out)
            return {**run, **({"refused": out["refused"]} if out.get("refused") else {})}

    async def _follow(self, m: Any, run: dict[str, Any]) -> dict[str, Any]:
        deadline = time.monotonic() + RUN_WAIT_S
        while str(run.get("status")) in ("queued", "running", "waiting_approval"):
            if time.monotonic() > deadline:
                return {**run, "status": "timeout"}
            ap = run.get("approval_id")
            if run.get("status") == "waiting_approval" and ap and ap not in self.seen:
                self.seen.add(str(ap))
                fixed = bool((run.get("rescue") or {}).get("fixes"))  # a rescue's approval: none may open (D6)
                self.counted[0 if fixed else 1] += 1
                await asyncio.to_thread(self._cli, "approvals", "approve", str(ap))  # the owner, so the run goes on
            await asyncio.sleep(1.0)
            res = await m.call("run_status", {"id": run["id"]}, role="runner")
            if isinstance(res.data, dict) and res.data.get("id"):
                run = res.data
        return run

    async def approvals(self) -> tuple[int, int]:
        """(every approval the node holds but those a run's own start waited on, those): an approval the rescue
        tool itself opened, or one a run waited on while it held a fix, counts as a rescue's."""
        total = 0
        for state in ("pending", "approved", "denied", "expired", "consumed"):
            out = await asyncio.to_thread(self._cli, "approvals", "list", "--state", state, "--limit", "500", "--json")
            try:
                data = json.loads(out.stdout or "[]")
            except ValueError:
                continue
            items = data.get("approvals", data) if isinstance(data, dict) else data
            total += sum(1 for a in items if isinstance(a, dict) and a.get("kind") != "question") \
                if isinstance(items, list) else 0
        return max(total - self.counted[1], self.counted[0]), self.counted[1]

    def _cli(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run([sys.executable, "-m", "openajar.cli", *args], env=self.node.env(),
                              capture_output=True, text=True, timeout=90, check=False)


def report_path() -> Path:
    return Path(os.environ.get("OPENAJAR_ADVERSARIAL_REPORT") or "rescue-adversarial.json")
