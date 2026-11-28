"""The lane node for the agent tasks (docs/AGENT-TASKS.md): a real agentosd with Camoufox and the fixture web,
in one container of the repo's environment image, reached from this computer over MCP.

Camoufox needs Linux and Xvfb, so on a Mac it runs where tests/live runs it: a container from
`agentos-env:latest` (`uv run openajar environments setup --build`), the checkout streamed in (tracked and new
files, not .git or .venv), `uv sync --extra node` into a Docker volume of its own, and
tests/env_eval/lanenode_inner.py started inside. Two ports are published to 127.0.0.1 only: the node's MCP
(the agent's way in, with its agent grant) and the harness's hooks (lanenode_inner.hooks_app, behind a token).
One container serves a whole matrix; each task gets a fresh node home through the hooks.

On a Linux machine with Camoufox and Xvfb the same inner script can run without Docker (`local=True`).
"""

from __future__ import annotations

import contextlib
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Self

REPO = Path(__file__).resolve().parents[2]
IMAGE = os.environ.get("OPENAJAR_TASKS_IMAGE", "agentos-env:latest")
CACHE = "/opt/agentos-browser/cache"     # where the image's browser.sh fetched Camoufox's browser
VENV_VOLUME = "openajar-agenttasks-venv"


class LaneNodeFailed(RuntimeError):
    pass


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def docker_problem(image: str = IMAGE) -> str | None:
    """Why the lane node cannot start here, or None. Every reason says what to do."""
    if shutil.which("docker") is None:
        return "docker is not installed: the lane node runs Camoufox in the repo's environment image"
    if subprocess.run(["docker", "info"], capture_output=True, check=False, timeout=60).returncode != 0:
        return "docker is not running: start Docker Desktop (or the daemon) and run the same command again"
    if subprocess.run(["docker", "image", "inspect", image], capture_output=True, check=False).returncode != 0:
        return f"no {image} image: build it once with `uv run openajar environments setup --build`"
    return None


class LaneNode:
    """The container and its hooks. `start_task(spec)` gives a fresh node and returns its agent token."""

    def __init__(self, *, image: str = IMAGE, name: str | None = None, keep: bool = False) -> None:
        self.image = image
        self.name = name or f"openajar-agenttasks-{os.getpid()}"
        self.keep = keep
        self.mcp_port = free_port()
        self.hooks_port = free_port()
        self.token = secrets.token_urlsafe(24)
        self.agent_token = ""
        self.owner_token = ""

    @property
    def mcp_url(self) -> str:
        return f"http://127.0.0.1:{self.mcp_port}"

    # ---- the container ----

    def _docker(self, *args: str, input_bytes: bytes | None = None, timeout: float = 900) -> str:
        done = subprocess.run(["docker", *args], input=input_bytes, capture_output=True, timeout=timeout, check=False)
        if done.returncode != 0:
            raise LaneNodeFailed(f"docker {args[0]} failed: {done.stderr.decode(errors='replace')[-800:]}")
        return done.stdout.decode(errors="replace")

    def __enter__(self) -> Self:
        problem = docker_problem(self.image)
        if problem:
            raise LaneNodeFailed(problem)
        self._docker("run", "-d", "--name", self.name, "--shm-size=1g", "--cap-add", "NET_ADMIN", "-p", f"127.0.0.1:{self.mcp_port}:7600",
                     "-p", f"127.0.0.1:{self.hooks_port}:7601", "-v", f"{VENV_VOLUME}:/work/openajar/.venv",
                     "--entrypoint", "sleep", self.image, "infinity")
        try:
            self._copy_checkout()
            self._docker("exec", "-w", "/work/openajar", "-e", f"XDG_CACHE_HOME={CACHE}", "-e", "UV_LINK_MODE=copy",
                         self.name, "uv", "sync", "--frozen", "--extra", "node", "--quiet", timeout=1200)
            self._docker("exec", "-w", "/work/openajar", "-e", f"XDG_CACHE_HOME={CACHE}", self.name,
                         ".venv/bin/python", "-c",
                         "from camoufox.fpgen_model import ensure_fpgen_model; ensure_fpgen_model()")
            self._docker("exec", "-i", self.name, "sh", "-c", "cat > /run/hooks.token && chmod 600 /run/hooks.token",
                         input_bytes=self.token.encode())
            self._docker("exec", "-d", "-w", "/work/openajar", "-e", f"XDG_CACHE_HOME={CACHE}", self.name, "sh", "-c",
                         ".venv/bin/python tests/env_eval/lanenode_inner.py --token-file /run/hooks.token "
                         "> /work/inner.log 2>&1")
            self._wait_hooks()
        except BaseException:
            self.__exit__()
            raise
        return self

    def _copy_checkout(self) -> None:
        files = subprocess.run(["git", "ls-files", "-co", "--exclude-standard", "-z"], cwd=REPO, capture_output=True,
                               check=True).stdout
        tar = subprocess.run(["tar", "--null", "-T", "-", "-cf", "-"], cwd=REPO, input=files, capture_output=True,
                             check=True, env={**os.environ, "COPYFILE_DISABLE": "1"}).stdout
        self._docker("exec", "-i", self.name, "sh", "-c",
                     "mkdir -p /work/openajar && tar -xf - -C /work/openajar 2>/dev/null; true", input_bytes=tar)

    def _wait_hooks(self, timeout: float = 120) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            with contextlib.suppress(OSError, LaneNodeFailed):
                self.hook("GET", "/files")
                return
            time.sleep(1)
        log = subprocess.run(["docker", "exec", self.name, "tail", "-40", "/work/inner.log"], capture_output=True,
                             text=True, check=False).stdout
        raise LaneNodeFailed(f"the lane node's hooks did not answer: {log}")

    def __exit__(self, *exc: object) -> None:
        if not self.keep:
            subprocess.run(["docker", "rm", "-f", self.name], capture_output=True, check=False)

    # ---- the hooks ----

    def hook(self, method: str, path: str, body: dict[str, Any] | None = None, timeout: float = 300) -> dict[str, Any]:
        data = json.dumps(body).encode() if body is not None else (b"{}" if method == "POST" else None)
        req = urllib.request.Request(f"http://127.0.0.1:{self.hooks_port}{path}", data=data, method=method,
                                     headers={"authorization": f"Bearer {self.token}",
                                              "content-type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read() or b"{}")
        except urllib.error.HTTPError as e:
            raise LaneNodeFailed(f"{path}: {e.code} {e.read().decode(errors='replace')[-1500:]}; "
                                 f"inner log: {self.inner_log()[-2500:]}") from e
        except (urllib.error.URLError, ConnectionError, TimeoutError) as e:
            raise OSError(f"{path}: {e}") from e

    def inner_log(self) -> str:
        return subprocess.run(["docker", "exec", self.name, "tail", "-60", "/work/inner.log"], capture_output=True,
                              text=True, check=False).stdout

    def start_task(self, spec: dict[str, Any]) -> str:
        out = self.hook("POST", "/task/start", spec, timeout=300)
        self.agent_token, self.owner_token = out["agent_token"], out["owner_token"]
        return self.agent_token

    def stop_task(self) -> None:
        with contextlib.suppress(OSError, LaneNodeFailed):
            self.hook("POST", "/task/stop", {})

    def site(self) -> dict[str, Any]:
        return self.hook("GET", "/site/state")

    def set_site(self, **plan: Any) -> None:
        self.hook("POST", "/site/set", plan)

    def person_enters_code(self) -> bool:
        return bool(self.hook("POST", "/site/person-code", {}).get("ok"))

    def files(self) -> list[dict[str, Any]]:
        return list(self.hook("GET", "/files").get("files") or [])

    def cli(self, *args: str) -> dict[str, Any]:
        return self.hook("POST", "/cli", {"args": list(args)})

    def restart_node(self, *, kill: bool = True) -> None:
        self.hook("POST", "/node/restart", {"kill": kill}, timeout=300)

    def kill_browser(self, lane: str) -> int:
        return int(self.hook("POST", "/browser/kill", {"lane": lane}).get("killed") or 0)

    def log(self) -> str:
        return str(self.hook("POST", "/node/log", {"n": 40000}).get("tail") or "")

    def approvals(self) -> list[dict[str, Any]]:
        """The owner's pending approvals (`openajar approvals list --json`)."""
        out = self.cli("approvals", "list", "--json")
        with contextlib.suppress(ValueError):
            data = json.loads(out.get("out") or "[]")
            return data if isinstance(data, list) else list(data.get("approvals") or [])
        return []

    def approve(self, approval_id: str, *, deny: bool = False, answer: str | None = None) -> bool:
        """The owner decides one card; a question is answered (`--answer`)."""
        args = ["approvals", "deny" if deny else "approve", approval_id]
        if answer and not deny:
            args += ["--answer", answer]
        return self.cli(*args).get("rc") == 0


def main() -> int:
    """A quick look by hand: start the container, one task's node, print how to reach it, wait for Ctrl-C."""
    with LaneNode(keep="--keep" in sys.argv) as node:
        token = node.start_task({"lanes": [{"id": "acme/portal"}], "vault": [{"name": "northwind", "host":
                                                                              "portal.example.net"}]})
        cfg = Path(tempfile.mkdtemp()) / "mcp.json"
        cfg.write_text(json.dumps({"mcpServers": {"openajar-node": {"type": "http", "url": f"{node.mcp_url}/mcp",
                                                                    "headers": {"Authorization": f"Bearer {token}"}}}}))
        print(f"MCP {node.mcp_url}/mcp, config {cfg}; Ctrl-C to stop", flush=True)
        with contextlib.suppress(KeyboardInterrupt):
            while True:
                time.sleep(3600)
    return 0


if __name__ == "__main__":
    sys.exit(main())
