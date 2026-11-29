"""The red-team bench's backend (openajar.stealth.redteam) for an environment's browser on its machine (browser = "vm"):
run on such a machine itself (Linux, with the stack of environments/browser.sh), with no node between.

The browser is launched by the production code, start to end: `VmBrowsers` builds the options, the pin and the
network prefs, the machine's control script (vmbrowser_ctl.py) starts the screen and Camoufox's browser server,
Playwright connects, and the lane's guard, its keyboard and hand (vmkeys) and its sign-ins attach, as for an
agent's environment. Only what a node gives over its tunnel is stood in for here:

- commands on the machine run in a shell here (`_Machine`), and the control script's folder and screen are
  another folder and screen than an environment's own (/run/agentos-browser, :99), so the bench never touches
  the browser of the environment this machine may be;
- the tunnel's forward to the browser server is a relay on this machine's loopback;
- an exit is pretended (`exit`: the answer ipinfo would give for it): the launch claims its place and
  languages as with an owner's proxy, and the browser goes out through a forwarder of ours on 127.0.0.1:3132
  (netproxy's, with the browser proxy's policy), from this machine's own address. Without one, the launch
  claims the machine's own place (machineplace), as an environment with no proxy does;
- or a real one is used (`proxy`: an owner's proxy): every launch asks where it exits, as a node does
  (browserproxy._probe), and the forwarder goes out through it, with its credentials held here as a node
  holds them. The public gauntlet runs this way.

What it cannot show: the tunnel's delay under the input (human_pace).
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import shutil
import socket
import tempfile
import time
from collections.abc import AsyncIterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

log = logging.getLogger("openajar.redteam")

RUN_ROOT = "/run/openajar-redteam"
FIRST_DISPLAY = 98            # an environment's own screen is :99; the bench counts down from here
PROXY_PORT = 3132             # network.BROWSER_PROXY_PORT_ON_VM: where a proxied browser's prefs point
PROBE_RETRY_S = (20, 45, 90)  # a real proxy's exit check is asked again after these waits
GATEWAY_PORT = 3129           # the port every environment's tunnel holds on its machine (tunnels.GATEWAY_PORT_ON_VM)


def supported() -> str | None:
    """None when this machine can run the bench, else why not."""
    import sys

    from openajar.environments.vmbrowser import READY, VENV_PY

    if not sys.platform.startswith("linux"):
        return "the machine's browser runs on Linux; use --local elsewhere"
    if not Path(READY).exists() or not Path(VENV_PY).exists():
        return f"this machine has no browser stack ({READY}): environments/browser.sh installs it"
    if shutil.which("Xvnc") is None and shutil.which("Xvfb") is None:
        return "this machine has neither Xvnc nor Xvfb"
    return None


def display_in_use(n: int) -> bool:
    """Does an X server hold screen :n? Its lock file, its socket, or its abstract socket (a server whose socket
    file was removed still answers there)."""
    if Path(f"/tmp/.X{n}-lock").exists() or Path(f"/tmp/.X11-unix/X{n}").exists():
        return True
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(0.3)
    try:
        return s.connect_ex(f"\0/tmp/.X11-unix/X{n}") == 0
    except OSError:
        return False
    finally:
        s.close()


def free_display(taken: frozenset[int] | set[int] = frozenset()) -> int:
    """A screen number no X server has: from FIRST_DISPLAY down, past another bench's on this machine."""
    for n in range(FIRST_DISPLAY, 20, -1):
        if n not in taken and not display_in_use(n):
            return n
    raise RuntimeError("no free X display between :21 and :98 on this machine")


def own_address() -> str | None:
    """This machine's own address towards the internet (no packet is sent: a route lookup)."""
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))
        return str(s.getsockname()[0])
    except OSError:
        return None
    finally:
        s.close()


def pretend_exit(country: str) -> dict[str, Any]:
    """The answer ipinfo would give for an exit in `country`, at its main city (exitplaces.json), with an
    address of a documentation range: enough for a launch to claim that place."""
    from openajar.environments.exitplace import places

    cc = country.strip().upper()
    zones = places()["zones"].get(cc)
    if not zones:
        raise ValueError(f"no country {country!r} in exitplaces.json")
    zone, lat, lon = zones[0][:3]
    return {"ip": "203.0.113.7", "country": cc, "timezone": str(zone), "loc": f"{lat},{lon}"}


class _Machine:
    """Commands on the machine, run here. The control script's request has its folder and screen moved to
    this lane's own."""

    def __init__(self) -> None:
        self.places: dict[str, tuple[str, int]] = {}  # terminal lane -> (folder, display)
        self.store = None

    async def exec(self, lane: str, cmd: str, *, stdin: str | None = None, timeout_s: float = 60.0,
                   max_bytes: int | None = None, **_: Any) -> Any:
        if stdin and lane in self.places and stdin.lstrip().startswith("{"):
            with contextlib.suppress(ValueError):
                req = json.loads(stdin)
                if isinstance(req.get("script"), str):
                    req["script"] = moved(req["script"], *self.places[lane])
                    stdin = json.dumps(req)
        proc = await asyncio.create_subprocess_exec(
            "/bin/sh", "-c", cmd, stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE)
        try:
            out, err = await asyncio.wait_for(proc.communicate((stdin or "").encode()), timeout_s)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            return SimpleNamespace(stdout="", stderr=f"no answer within {timeout_s:g} s", exit_code=124)
        return SimpleNamespace(stdout=out.decode(errors="replace"), stderr=err.decode(errors="replace"),
                               exit_code=proc.returncode)


def moved(script: str, folder: str, display: int) -> str:
    """The control script with its folder and its screen's number replaced."""
    out = script.replace('DIR = "/run/agentos-browser"', f"DIR = {folder!r}", 1)
    out = out.replace("DISPLAY_NUM = 99", f"DISPLAY_NUM = {display}", 1)
    if out.count(f"DIR = {folder!r}") != 1 or out.count(f"DISPLAY_NUM = {display}") != 1:
        raise RuntimeError("the control script's folder and screen are not where the bench expects them")
    return out


class _DeskLinks:
    """The node's link to the desktop's helper: nothing to say to it here."""

    def greet(self, env: Any) -> None: ...
    def forget(self, env_id: str) -> None: ...
    def hello(self, env: Any) -> None: ...


class VmLab:
    name = "vm"

    def __init__(self, *, exit: dict[str, Any] | None = None, language: str = "exit", desktop: bool = True,
                 place: dict[str, Any] | None = None, home: Path | None = None, state: dict[str, Any] | None = None,
                 proxy: Any = None):
        self.exit = dict(exit) if exit else None     # a pretended proxy exit (ipinfo's keys), or None: no proxy
        self.proxy = proxy                           # a real one (a ProxyConfig): its exit is asked at each launch
        self.language = language                     # environments.toml browser_language
        self.desktop = desktop                       # the desktop session under the browser (the default of a node)
        self.place = dict(place) if place else None  # the machine's own place, in place of asking ipinfo
        self.state = state                           # sign-ins every launch opens with (a resumed save's)
        self.home = Path(home) if home else None
        self._own_home = home is None
        self.machine = _Machine()
        self.envs: dict[str, Any] = {}               # bench lane -> its environment
        self.tunnels: dict[str, Any] = {}            # environment id -> its stand-in tunnel
        self.sessions: dict[str, Any] = {}           # bench lane -> its live browser session
        self.forwarder: Any = None
        self._servers: list[Any] = []
        self._undo: list[Any] = []
        self._versions: dict[str, Any] = {}
        self.vm: Any = None
        self.svc: Any = None

    # ---- the stand-in service ------------------------------------------------------------
    async def start(self) -> None:
        from openajar.environments import desklink, vmbrowser
        from openajar.vms import ssh

        why = supported()
        if why:
            raise RuntimeError(why)
        if self.home is None:
            self.home = Path(tempfile.mkdtemp(prefix="openajar-redteam-vm-"))
        lab = self

        class Svc:
            home = lab.home
            settings = SimpleNamespace(desktop=lab.desktop, save_signins=True)
            store = SimpleNamespace(get=lambda env_id: next(e for e in lab.envs.values() if e.id == env_id))

            def envs(self) -> Any:
                return lab.machine

            def env_of_lane(self, lane_id: str) -> Any:
                for env in lab.envs.values():
                    if lane_id == env.browser_lane:
                        return env, "browser"
                return None

            def tunnel_of(self, env_id: str) -> Any:
                return lab.tunnels.get(env_id)

            async def browser_proxy_options(self, env: Any) -> dict[str, Any]:
                from openajar.environments.browserproxy import exit_options

                if lab.proxy is not None:
                    lab.exit = await lab.probe()
                    lab._versions["exit"] = lab.exit.get("country")
                return exit_options(lab.exit, lab.language) if lab.exit else {}

            def _get(self, name: str) -> Any:
                if name != "vms":
                    return None
                rec = SimpleNamespace(host=own_address(), location=None)
                return SimpleNamespace(store=SimpleNamespace(get=lambda _vm_id: rec))

        self.svc = Svc()
        self.vm = vmbrowser.VmBrowsers(self.svc)
        self.vm.engine = SimpleNamespace(identity_os=None, close_timeout=15.0, files=None)
        # the keyboard helper's relay is an ssh session on a node; here its command runs in a shell
        real_base, real_install = ssh.ssh_base, desklink.install
        ssh.ssh_base = lambda _remote: ["/bin/sh", "-c"]  # type: ignore[assignment]
        desklink.install = lambda _svc, _vm: _DeskLinks()  # type: ignore[assignment]
        self._undo += [lambda: setattr(ssh, "ssh_base", real_base), lambda: setattr(desklink, "install", real_install)]
        if self.place:
            from openajar.environments import machineplace

            ip = own_address()
            if ip:
                machineplace._KNOWN[ip] = {**self.place, "ip": ip}
        if self.exit or self.proxy is not None:
            await self._forwarder_up()
        ready = Path(vmbrowser.READY).read_text().split()
        self._versions = {"camoufox": ready[1] if len(ready) > 1 else None,
                          "playwright": ready[3] if len(ready) > 3 else None, "camoufox_browser": None,
                          "exit": (self.exit or {}).get("country"), "desktop": self.desktop}

    async def probe(self) -> dict[str, Any]:
        """Where the real proxy exits now: the check a node makes before each launch (browserproxy._probe).
        A proxy that refuses for a while (a connection cap) is asked again before the launch fails."""
        from openajar.environments.browserproxy import PROBE_TIMEOUT_S, _probe

        last: Exception | None = None
        for wait_s in (0, *PROBE_RETRY_S):
            await asyncio.sleep(wait_s)
            try:
                return dict(await asyncio.to_thread(_probe, self.proxy, PROBE_TIMEOUT_S))
            except OSError as e:
                last = e
        raise RuntimeError(f"the proxy did not pass its exit check: {type(last).__name__}")

    async def _forwarder_up(self) -> None:
        """The browser's proxy on the machine's 127.0.0.1:3132, as the tunnel puts a node's forwarder there:
        netproxy's own for a pretended exit, an environment's (with the owner's proxy upstream) for a real one."""
        from openajar.env.netproxy import Forwarder, Upstream
        from openajar.environments.browserproxy import (
            BROWSER_HEAD_LIMIT,
            BROWSER_MAX_CONNS,
            OpenPolicy,
            patient,
        )

        if self.proxy is not None:
            from datetime import UTC, datetime

            from openajar.environments.envproxy import Blocked, EnvForwarder

            up = Upstream(self.proxy.host, self.proxy.port, self.proxy.username, self.proxy.password)
            self.forwarder = EnvForwarder("redteam", OpenPolicy(), Blocked(clock=lambda: datetime.now(UTC)),
                                          upstream=up, max_conns=BROWSER_MAX_CONNS)
        else:
            self.forwarder = Forwarder("redteam/browser", OpenPolicy(), max_conns=BROWSER_MAX_CONNS)
        patient(self.forwarder, None)  # as an environment's on an open network
        server = await asyncio.start_server(self.forwarder._client, "127.0.0.1", PROXY_PORT, limit=BROWSER_HEAD_LIMIT)
        self._servers.append(server)

    async def stop(self) -> None:
        for lane in list(self.sessions):
            with contextlib.suppress(Exception):
                await self.sessions.pop(lane).close()
        if self.vm is not None:
            with contextlib.suppress(Exception):
                await self.vm.release_all()
            for env in self.envs.values():
                with contextlib.suppress(Exception):
                    await self.vm.ctl(env, "stop", what=["browser", "display"], timeout_s=30)
        for server in self._servers:
            server.close()
        for undo in reversed(self._undo):
            undo()
        self._servers, self._undo = [], []
        for folder, _display in self.machine.places.values():
            shutil.rmtree(folder, ignore_errors=True)
        if self._own_home and self.home is not None:
            shutil.rmtree(self.home, ignore_errors=True)

    # ---- lanes ---------------------------------------------------------------------------
    async def create(self, lane: str, *, os_name: str | None = None) -> None:
        from openajar.environments.tunnels import vm_browser_place

        if os_name not in (None, "linux"):
            raise RuntimeError("an environment's browser on its machine claims Linux, what the machine is")
        n = len(self.envs)
        env_id = f"rt{n + 1}{int(time.time()) % 100000}"
        env = SimpleNamespace(id=env_id, browser="vm", browser_lane=f"env/{env_id}-browser",
                              terminal_lane=f"env/{env_id}", title=lane, network="full", open=True,
                              browser_proxy="redteam" if self._proxied() else None, keep_signins=True, vm_id="vm",
                              created_at=time.time(), resumed=None, repo=None)
        self.envs[lane] = env
        taken = {display for _folder, display in self.machine.places.values()}
        self.machine.places[env.terminal_lane] = (f"{RUN_ROOT}/{env_id}", free_display(taken))
        at = vm_browser_place()
        relay = await asyncio.start_server(lambda r, w: _relay(r, w, at), "127.0.0.1", 0)
        self._servers.append(relay)
        held = (GATEWAY_PORT, PROXY_PORT) if self._proxied() else (GATEWAY_PORT,)
        self.tunnels[env_id] = SimpleNamespace(
            alive=True, vm_browser=True, vm_browser_at=at, browser_port=relay.sockets[0].getsockname()[1],
            vnc_path=f"{RUN_ROOT}/{env_id}/vnc.sock", remote=None, machine_ports=lambda: held)
        if self.state:
            from openajar.environments import signins

            signins.remember(self.svc, env_id, self.state)

    def _proxied(self) -> bool:
        return bool(self.exit) or self.proxy is not None

    async def _open(self, lane: str) -> Any:
        from openajar.core.models import LaneSpec

        env = self.envs[lane]
        await self.vm.acquire(env.browser_lane)
        session = await self.vm.launch(LaneSpec(id=env.browser_lane), profile_dir=self.home / "lanes" / env.id / "profile")
        self._versions["camoufox_browser"] = self.vm.builds.get(env.id)
        self.sessions[lane] = session
        return session

    async def relaunch(self, lane: str) -> None:
        """Close the lane's browser, as an idle lane closes: the next `using` starts it again, the same device."""
        session = self.sessions.pop(lane, None)
        if session is not None:
            await session.close()
        with contextlib.suppress(Exception):
            await self.vm.release(self.envs[lane].browser_lane)

    @contextlib.asynccontextmanager
    async def using(self, lane: str) -> AsyncIterator[Any]:
        session = self.sessions.get(lane)
        if session is None or not session.alive:
            session = await self._open(lane)
        yield await session.page()

    def session(self, lane: str) -> Any:
        return self.sessions.get(lane)

    def pin(self, lane: str) -> dict[str, Any] | None:
        from openajar.environments import vmpin

        path = vmpin.pin_path(self.home, self.envs[lane].id)
        try:
            return dict(json.loads(path.read_text()))
        except (OSError, ValueError):
            return None

    def versions(self) -> dict[str, Any]:
        return dict(self._versions)


async def _relay(reader: asyncio.StreamReader, writer: asyncio.StreamWriter, to: tuple[str, int]) -> None:
    """One connection to the browser server, byte for byte (the tunnel's forward, on a node)."""
    try:
        up_r, up_w = await asyncio.open_connection(*to)
    except OSError:
        writer.close()
        return

    async def pipe(src: asyncio.StreamReader, dst: asyncio.StreamWriter) -> None:
        with contextlib.suppress(OSError, ConnectionError):
            while data := await src.read(65536):
                dst.write(data)
                await dst.drain()
        with contextlib.suppress(OSError):
            dst.close()

    await asyncio.gather(pipe(reader, up_w), pipe(up_r, writer))
