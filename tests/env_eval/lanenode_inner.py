"""The lane node's side inside the container (lanenode.py starts it): the fixture web, a real agentosd and
the harness's hooks, in one process.

    python tests/env_eval/lanenode_inner.py --mcp-port 7600 --hooks-port 7601 --token-file /run/hooks.token

- The fixture web (env_eval.web) on port 80 of SITE_IP, an address of the documentation range put on the
  container's loopback, its hosts in /etc/hosts, so the lane's browser opens http://portal.example.net/ like
  any public site, over https with a certificate from a test CA that the container's Camoufox trusts by its
  enterprise policy (tls_setup: what a company does with its own root CA; the vault sends a login only over
  https, as it should). The node's network guard is left as it is: it keeps every private address (127.0.0.1,
  where the hooks and the MCP port listen) out of a lane's pages, and this address is not one of them.
- agentosd (`openajar node serve`, production's composition) in a fresh home per task, Camoufox on Xvfb,
  MCP on 0.0.0.0 with `mcp_bind_any` (the container's port is published to the host's loopback only).
  Each task gets the owner's setup made the owner's way: lanes made by the lane manager, the fixture
  logins in a key-file vault bound to those lanes, the node.toml settings the task names, and an agent
  grant from `openajar grants issue --kind agent`.
- The hooks, behind a bearer token: start and stop a task's node, restart it, kill a lane's browser,
  the files a lane holds (name, size, sha256), the owner's CLI (`openajar approvals ...`), and the
  fixture web's state and plan. These are the node's and the site's test hooks: the agent never reaches
  them (its grant is for the MCP port only, and the hooks' host is on no lane's site list).
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import hashlib
import json
import os
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))   # tests/, so env_eval imports

from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse, RedirectResponse, Response
from starlette.routing import Route

from env_eval.web.app import Web, site_app
from env_eval.web.state import ACCOUNTS, HOSTS, Plan

ROOT = Path("/work/node-homes")
SITE_IP = "198.51.100.10"   # TEST-NET-2 (RFC 5737): never routed, not a private range
TLS = Path("/work/tls")
PY = sys.executable
# The registrable domain (the vault entry's, which `login` checks) and its hosts (which a page's address is checked
# against): a grant names both, since a domain pattern is exact or `*.base`.
GRANT_DOMAINS = sorted({d for h in HOSTS for d in (h.split(".", 1)[1], "*." + h.split(".", 1)[1])})


class Node:
    """One task's agentosd: its home, its process, its grant."""

    def __init__(self, mcp_port: int) -> None:
        self.mcp_port = mcp_port
        self.home: Path | None = None
        self.proc: subprocess.Popen[bytes] | None = None
        self.agent_token = ""
        self.spec: dict[str, Any] = {}

    def env(self) -> dict[str, str]:
        return {**os.environ, "OPENAJAR_HOME": str(self.home), "PYTHONUNBUFFERED": "1"}

    def cli(self, *args: str, stdin: str | None = None, timeout: float = 90) -> dict[str, Any]:
        done = subprocess.run([PY, "-m", "openajar.cli", *args], env=self.env(), capture_output=True, text=True,
                              input=stdin, timeout=timeout, check=False)
        return {"rc": done.returncode, "out": done.stdout[-20000:], "err": done.stderr[-4000:]}

    async def setup(self, spec: dict[str, Any]) -> dict[str, Any]:
        from openajar.core.config import NodeConfig, save_config
        from openajar.core.models import LaneSpec
        from openajar.node.lanes import build_lane_manager
        from openajar.vault import crypto
        from openajar.vault.service import VaultService, keyfile_path
        from openajar.vault.store import VaultStore

        await self.stop(wipe=True)
        self.spec = spec
        ROOT.mkdir(parents=True, exist_ok=True)
        self.home = ROOT / f"run-{secrets.token_hex(4)}"
        self.home.mkdir(mode=0o700)
        key = os.urandom(crypto.KEY_LEN)
        crypto.write_keyfile(keyfile_path(self.home), key)
        VaultStore(self.home / "vault.db").initialize(mode="keyfile", master=key, kdf=None)
        cfg = NodeConfig(name="tasks-node", home=self.home, mcp_host="0.0.0.0", mcp_bind_any=True,
                         mcp_port=self.mcp_port, mcp_token=secrets.token_urlsafe(24), display_base=170,
                         vnc_base=5170, viewer_base=6170, max_slots=2, max_warm_lanes=2, idle_seconds=3600,
                         self_check=False, **(spec.get("settings") or {}))
        save_config(cfg)
        mgr = build_lane_manager(cfg)
        lanes = spec.get("lanes") or []
        for lane in lanes:
            await mgr.create(LaneSpec(id=lane["id"], sites=list(lane.get("sites") or HOSTS)))
        vault = VaultService(self.home)
        await vault.start(control=False)
        try:
            for entry in spec.get("vault") or []:
                user, password = (entry["username"], entry["password"]) if "password" in entry \
                    else ACCOUNTS[entry["host"]]
                await vault.add_entry(name=entry["name"], kind="password", domain=entry["host"],
                                      lanes=entry.get("lanes") or [lane["id"] for lane in lanes],
                                      username=user, secret=password)
        finally:
            await vault.stop()
        self.agent_token = self.issue_grant(spec.get("grant") or {})
        self.start()
        await self.wait_listening()
        return {"agent_token": self.agent_token, "owner_token": cfg.mcp_token, "home": str(self.home)}

    def issue_grant(self, grant: dict[str, Any]) -> str:
        args = ["grants", "issue", "--subject", "agent-tasks", "--kind", "agent", "--ceiling",
                grant.get("ceiling", "commit"), "--workspace", grant.get("workspace", "acme"), "--ttl", "1d",
                "--note", "the agent tasks"]
        for domain in grant.get("domains") or GRANT_DOMAINS:
            args += ["--domain", domain]
        for special in grant.get("specials", ["secret"]):   # `secret`: the vault's login, as connect --special gives
            args += ["--special", special]
        out = self.cli(*args)
        token = next((w for line in out["out"].splitlines() for w in line.split() if w.startswith("agt")), "")
        if out["rc"] != 0 or not token:
            raise RuntimeError(f"grants issue failed: {out['err'][-600:]} {out['out'][-600:]}")
        return token

    def start(self) -> None:
        log = open(self.home / "daemon.out", "ab")  # noqa: SIM115 - the child keeps it
        self.proc = subprocess.Popen([PY, "-m", "openajar.cli", "node", "serve"], env=self.env(), stdout=log,
                                     stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL, start_new_session=True)
        log.close()

    async def wait_listening(self, timeout: float = 120) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if self.proc is not None and self.proc.poll() is not None:
                raise RuntimeError(f"agentosd exited with {self.proc.returncode}: {self.tail()}")
            with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", self.mcp_port), 0.5):
                return
            await asyncio.sleep(0.3)
        raise RuntimeError(f"agentosd did not listen: {self.tail()}")

    def tail(self, n: int = 3000) -> str:
        path = (self.home or Path("/nonexistent")) / "daemon.out"
        return path.read_text(errors="replace")[-n:] if path.exists() else ""

    async def stop(self, *, wipe: bool = False, kill: bool = False) -> None:
        if self.proc is not None and self.proc.poll() is None:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(self.proc.pid, signal.SIGKILL if kill else signal.SIGTERM)
            for _ in range(300):
                if self.proc.poll() is not None:
                    break
                await asyncio.sleep(0.2)
            else:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(self.proc.pid, signal.SIGKILL)
        self.proc = None
        # only this node's browsers (their profiles are under ROOT): on a VM the environment's own browser stays
        await asyncio.to_thread(subprocess.run, ["pkill", "-9", "-f", f"{ROOT}/"], check=False, capture_output=True)
        if wipe and self.home is not None:
            shutil.rmtree(self.home, ignore_errors=True)
            self.home = None

    async def restart(self, *, kill: bool) -> None:
        await self.stop(kill=kill)
        self.start()
        await self.wait_listening()

    def kill_browser(self, lane: str) -> int:
        """SIGKILL the browser processes of one lane (its profile directory is in their command line)."""
        marker = lane.replace("/", os.sep)
        killed = 0
        for pid in os.listdir("/proc"):
            if not pid.isdigit():
                continue
            with contextlib.suppress(OSError):
                cmd = Path(f"/proc/{pid}/cmdline").read_bytes().replace(b"\0", b" ").decode(errors="replace")
                if "camoufox" in cmd.lower() and (marker in cmd or lane.replace("/", "_") in cmd):
                    os.kill(int(pid), signal.SIGKILL)
                    killed += 1
        if not killed:  # one browser on this node: the lane's is the only one
            out = subprocess.run(["pkill", "-9", "-f", "camoufox-bin"], check=False, capture_output=True)
            killed = int(out.returncode == 0)
        return killed

    def files(self) -> list[dict[str, Any]]:
        """Every file in every lane's inbox and outbox: where, name, size, sha256."""
        out: list[dict[str, Any]] = []
        if self.home is None:
            return out
        for path in sorted(self.home.rglob("*")):
            parts = path.relative_to(self.home).parts
            box = next((b for b in ("inbox", "outbox") if b in parts), None)
            if box is None or not path.is_file() or path.name.startswith("."):
                continue
            data = path.read_bytes()
            out.append({"box": box, "path": str(path.relative_to(self.home)), "name": path.name, "size": len(data),
                        "sha256": hashlib.sha256(data).hexdigest()})
        return out


def hooks_app(node: Node, web: Web, token: str) -> Starlette:
    def guarded(fn: Any, methods: tuple[str, ...] = ("GET",)) -> Any:
        async def handler(request: Request) -> Response:
            if not secrets.compare_digest(request.headers.get("authorization", ""), f"Bearer {token}"):
                return JSONResponse({"error": "denied"}, status_code=403)
            body = await request.json() if request.method == "POST" and await request.body() else {}
            try:
                return JSONResponse(await fn(body, request))
            except Exception as e:  # noqa: BLE001 - the harness reads the reason
                return JSONResponse({"error": f"{type(e).__name__}: {e}", "tail": node.tail(1500)}, status_code=500)
        return handler

    async def task_start(body: dict[str, Any], _: Request) -> dict[str, Any]:
        web.configure(Plan.from_dict(body.get("plan")))
        return await node.setup(body)

    async def task_stop(body: dict[str, Any], _: Request) -> dict[str, Any]:
        await node.stop(wipe=not body.get("keep"))
        return {"ok": True}

    async def node_restart(body: dict[str, Any], _: Request) -> dict[str, Any]:
        await node.restart(kill=bool(body.get("kill", True)))
        return {"ok": True}

    async def browser_kill(body: dict[str, Any], _: Request) -> dict[str, Any]:
        return {"killed": node.kill_browser(body["lane"])}

    async def files(body: dict[str, Any], _: Request) -> dict[str, Any]:
        return {"files": node.files()}

    async def cli(body: dict[str, Any], _: Request) -> dict[str, Any]:
        return await asyncio.to_thread(node.cli, *body["args"], stdin=body.get("stdin"))

    async def site_state(body: dict[str, Any], _: Request) -> dict[str, Any]:
        return web.state.snapshot()

    async def site_set(body: dict[str, Any], _: Request) -> dict[str, Any]:
        for k, v in body.items():
            if k in Plan.__dataclass_fields__:
                setattr(web.state.plan, k, v)
        web.state.event("plan_changed", fields=sorted(body))
        return {"ok": True}

    async def person_code(body: dict[str, Any], _: Request) -> dict[str, Any]:
        return {"ok": web.state.person_enters_code()}

    async def daemon_log(body: dict[str, Any], _: Request) -> dict[str, Any]:
        return {"tail": node.tail(int(body.get("n", 20000)) if body else 20000)}

    routes = [("/task/start", task_start, "POST"), ("/task/stop", task_stop, "POST"),
              ("/node/restart", node_restart, "POST"), ("/browser/kill", browser_kill, "POST"),
              ("/files", files, "GET"), ("/cli", cli, "POST"), ("/site/state", site_state, "GET"),
              ("/site/set", site_set, "POST"), ("/site/person-code", person_code, "POST"),
              ("/node/log", daemon_log, "POST")]
    return Starlette(routes=[Route(p, guarded(fn, (m,)), methods=[m]) for p, fn, m in routes])


def tls_setup() -> None:
    """A test CA and a certificate for the fixture hosts (openssl), and the CA in every Camoufox build's
    policies.json (`Certificates.Install`), read when a browser starts."""
    TLS.mkdir(parents=True, exist_ok=True)
    if not (TLS / "site.pem").exists():
        def ssl(*args: str) -> None:
            subprocess.run(["openssl", *args], cwd=TLS, check=True, capture_output=True)

        ssl("req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "30", "-subj", "/CN=openajar agent tasks test CA",
            "-keyout", "ca.key", "-out", "ca.pem")
        ssl("req", "-newkey", "rsa:2048", "-nodes", "-subj", f"/CN={HOSTS[0]}", "-keyout", "site.key", "-out", "site.csr")
        (TLS / "san.ext").write_text("subjectAltName=" + ",".join(f"DNS:{h}" for h in HOSTS) + "\n")
        ssl("x509", "-req", "-in", "site.csr", "-CA", "ca.pem", "-CAkey", "ca.key", "-CAcreateserial", "-days", "30",
            "-extfile", "san.ext", "-out", "site.pem")
    for policies in Path(os.environ.get("XDG_CACHE_HOME", "/opt/agentos-browser/cache")).rglob("distribution/policies.json"):
        data = json.loads(policies.read_text())
        certs = data.setdefault("policies", {}).setdefault("Certificates", {})
        if str(TLS / "ca.pem") not in certs.get("Install", []):
            certs["Install"] = [*certs.get("Install", []), str(TLS / "ca.pem")]
            policies.write_text(json.dumps(data, indent=2))


async def to_https(scope: Any, receive: Any, send: Any) -> None:
    """Port 80: every request to its https address."""
    if scope["type"] != "http":
        return
    host = dict(scope["headers"]).get(b"host", b"").decode()
    await RedirectResponse(f"https://{host.split(':')[0]}{scope['path']}", status_code=301)(scope, receive, send)


def site_address() -> None:
    """SITE_IP on the loopback device and the fixture hosts on it in /etc/hosts (the container runs with
    NET_ADMIN for the first)."""
    subprocess.run(["ip", "addr", "add", f"{SITE_IP}/32", "dev", "lo"], check=False, capture_output=True)
    lines = Path("/etc/hosts").read_text()
    missing = [h for h in HOSTS if h not in lines]
    if missing:
        with open("/etc/hosts", "a") as f:
            f.write(f"{SITE_IP} " + " ".join(missing) + "\n")


async def main() -> None:
    import uvicorn

    p = argparse.ArgumentParser()
    p.add_argument("--mcp-port", type=int, default=7600)
    p.add_argument("--hooks-port", type=int, default=7601)
    p.add_argument("--token-file", type=Path, required=True)
    a = p.parse_args()
    site_address()
    tls_setup()
    token = a.token_file.read_text().strip()
    web, node = Web(), Node(a.mcp_port)
    servers = [uvicorn.Server(uvicorn.Config(site_app(web), host=SITE_IP, port=443, log_level="warning",
                                             ssl_certfile=str(TLS / "site.pem"), ssl_keyfile=str(TLS / "site.key"))),
               uvicorn.Server(uvicorn.Config(to_https, host=SITE_IP, port=80, log_level="warning")),
               uvicorn.Server(uvicorn.Config(hooks_app(node, web, token), host="0.0.0.0",
                                             port=a.hooks_port, log_level="warning"))]
    print(json.dumps({"ready": True}), flush=True)
    try:
        await asyncio.gather(*(s.serve() for s in servers))
    finally:
        await node.stop(wipe=True)


if __name__ == "__main__":
    asyncio.run(main())
