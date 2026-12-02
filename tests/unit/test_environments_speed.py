"""How fast an environment comes up: the waits on the path from environment_open to `ready`, with no real
machine (the docker CLI, the cloud and the VM are fakes here; tests/unit/test_environments_docker.py runs
the real story).

Measured on the docker provider (2026-11-16, a small public repository): an open spent 0.9 s of its 4 s in
three fixed checks of the container, 0.25 s polls after the VM answered, and the repository check after
the plan instead of beside it."""

from __future__ import annotations

import asyncio
import json
import time

import pytest
from test_environments import node, opened  # noqa: F401  (node is a fixture)

from openajar.vms import docker
from openajar.vms.docker import DockerProvider, sshd_greets
from openajar.vms.models import VmError
from openajar.vms.provider import ServerSpec

USER_DATA = ("#cloud-config\nssh_keys:\n  ed25519_private: |\n    -----BEGIN-----\n    abc\n    -----END-----\n"
             "  ed25519_public: ssh-ed25519 AAAA host\n")


async def _listener(greeting: bytes | None) -> tuple[asyncio.Server, int]:
    """127.0.0.1:<port> that sends `greeting` (an sshd) or closes at once (docker's forward with nothing
    behind it yet)."""

    async def client(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        if greeting:
            writer.write(greeting)
            await writer.drain()
        writer.close()

    server = await asyncio.start_server(client, "127.0.0.1", 0)
    return server, server.sockets[0].getsockname()[1]


class FakeDocker(DockerProvider):
    """The docker CLI answered from memory: a container that runs (or stops) with its port on `port`."""

    def __init__(self, port: int, *, stops: bool = False):
        super().__init__()
        self.port, self.stops = port, stops
        self.calls: list[tuple[str, ...]] = []
        self._keys["key-1"] = ("ssh-ed25519 AAAA login", {})

    async def _run(self, *args: str, stdin: bytes | None = None, ok_codes: tuple[int, ...] = (0,),
                   timeout_s: float = docker.CALL_TIMEOUT_S, absent_ok: bool = False) -> str:
        self.calls.append(args)
        if args[0] == "create":
            return "c0ffee\n"
        if args[0] == "inspect":
            running = not self.stops
            return json.dumps([{"Id": "c0ffee", "Name": "/m1", "Config": {"Labels": {}},
                                "State": {"Running": running, "Status": "running" if running else "exited"},
                                "NetworkSettings": {"Ports": {"22/tcp": [{"HostPort": str(self.port)}]}}}])
        if args[0] == "logs":
            return "agentos-env: could not wall the machine off (iptables needs NET_ADMIN); not starting\n"
        return ""


def _spec() -> ServerSpec:
    return ServerSpec(name="agentos-vm-1", server_type="docker", image="agentos-env:latest", location="local",
                      user_data=USER_DATA, labels={}, ssh_key_id="key-1")


async def test_sshd_greets_only_with_its_banner():
    sshd, port = await _listener(b"SSH-2.0-OpenSSH_9.6\r\n")
    empty, empty_port = await _listener(None)
    try:
        assert await sshd_greets("127.0.0.1", port)
        assert not await sshd_greets("127.0.0.1", empty_port)  # docker accepts before sshd listens
    finally:
        sshd.close()
        empty.close()


async def test_a_docker_machine_is_made_as_soon_as_sshd_greets():
    """No fixed checks after `docker start` (they were 0.9 s of every open): sshd's banner ends the wait."""
    sshd, port = await _listener(b"SSH-2.0-OpenSSH_9.6\r\n")
    prov = FakeDocker(port)
    try:
        t = time.monotonic()
        server = await prov.create_server(_spec())
        took = time.monotonic() - t
    finally:
        sshd.close()
    assert server.status == "running" and server.ssh_port == port
    assert took < 0.5, took
    assert [c[0] for c in prov.calls].count("inspect") == 1


async def test_a_docker_machine_waits_while_its_port_has_no_sshd_yet(monkeypatch):
    """Docker's port forward answers before sshd runs: the wait goes on until the banner, briefly."""
    sshd, port = await _listener(None)
    prov = FakeDocker(port)
    monkeypatch.setattr(docker, "START_WAIT_S", 0.3)
    try:
        t = time.monotonic()
        server = await prov.create_server(_spec())
        took = time.monotonic() - t
    finally:
        sshd.close()
    assert server.status == "running"  # past the wait it is the boot probe's to wait on
    assert 0.25 <= took < 1.5, took
    assert [c[0] for c in prov.calls].count("inspect") > 2


async def test_a_docker_machine_whose_entrypoint_refuses_is_removed_with_its_words():
    prov = FakeDocker(1, stops=True)
    with pytest.raises(VmError, match="did not start: agentos-env: could not wall"):
        await prov.create_server(_spec())
    names = [c[0] for c in prov.calls]
    assert "rm" in names and ("network", "rm", "agentos-vm-1") in [c[:3] for c in prov.calls]


# ------------------------------------------------------------------ the VM answers: the bring-up goes on at once


def _bare_vms(tmp_path, *, provider=None, probe=None):
    """A VmManager on a fake cloud with no environments over it."""
    from openajar.core.runtime import Runtime
    from openajar.env.host import FakeHost
    from openajar.env.manager import EnvManager
    from openajar.env.paths import EnvSettings as TermSettings
    from openajar.env.sandbox import DirectLauncher
    from openajar.vms.manager import VmManager
    from openajar.vms.models import VmSettings
    from openajar.vms.provider import FakeProvider

    async def ok(remote, *, timeout_s=15):
        return True, ""

    envs = EnvManager(tmp_path, host=FakeHost(), launcher=DirectLauncher(), settings=TermSettings(proxy_port=0))
    rt = Runtime(envs=envs)
    prov = provider or FakeProvider()
    vms = VmManager(tmp_path, runtime=rt, provider=prov, settings=VmSettings(ssh_from=["198.51.100.7/32"]),
                    node_name="n1", probe=probe or ok)
    rt.register("vms", vms)
    return vms, envs, prov


async def test_wait_booted_wakes_when_the_boot_ends(tmp_path):
    async def slow_probe(remote, *, timeout_s=15):
        await asyncio.sleep(0.3)
        return True, ""

    vms, envs, _ = _bare_vms(tmp_path, probe=slow_probe)
    try:
        rec = await vms.create("env/eabcdefghjk", ttl_minutes=60, wait_s=0)
        assert rec.state == "booting"
        t = time.monotonic()
        assert await vms.wait_booted(rec.id, 5.0) is True
        assert time.monotonic() - t < 0.6 and vms.store.get(rec.id).state == "ready"
        assert await vms.wait_booted(rec.id, 5.0) is False  # no boot runs: nothing to wait for
    finally:
        await vms.shutdown()
        await envs.shutdown()


async def test_the_bring_up_goes_on_the_moment_the_vm_answers(node, monkeypatch):  # noqa: F811
    """The wait for the VM wakes on its boot's end: with a 10 s poll the open still takes no time."""
    from openajar.environments import bringup

    monkeypatch.setattr(bringup, "VM_POLL_S", 10.0)
    t = time.monotonic()
    out = await opened(node, repo="github.com/me/shop", wait_s=30)
    assert out["state"] == "ready" and time.monotonic() - t < 3.0


# ------------------------------------------------------------------ the repository's check beside the plan


async def test_the_repository_check_runs_while_the_open_is_planned(node, monkeypatch):  # noqa: F811
    """`git ls-remote` to the host (half a second) and the plan (the provider's types and images) at once."""
    mgr = node["mgr"]
    plan = mgr.plan

    async def slow_plan(*a, **kw):
        await asyncio.sleep(0.4)
        return await plan(*a, **kw)

    async def slow_repo(url, env, *, timeout_s=20, allow_file=False):
        await asyncio.sleep(0.4)
        return True, b""

    monkeypatch.setattr(mgr, "plan", slow_plan)
    mgr.repo_probe = slow_repo
    t = time.monotonic()
    out = await opened(node, repo="github.com/me/shop", wait_s=0)
    assert out["state"] in ("starting", "ready") and time.monotonic() - t < 0.75


async def test_a_plan_that_fails_still_says_so_first_and_stops_the_check(node, monkeypatch):  # noqa: F811
    from openajar.environments.errors import EnvironmentLimit

    mgr = node["mgr"]
    probed: list[str] = []
    stopped = asyncio.Event()

    async def refused(*a, **kw):
        await asyncio.sleep(0.05)
        raise EnvironmentLimit("at most 1 open at once")

    async def unreadable(url, env, *, timeout_s=20, allow_file=False):
        probed.append(url)
        try:
            await asyncio.sleep(5)
        except asyncio.CancelledError:
            stopped.set()
            raise
        return False, b"fatal: repository not found"

    monkeypatch.setattr(mgr, "plan", refused)
    mgr.repo_probe = unreadable
    with pytest.raises(Exception, match="at most 1 open at once"):
        await node["call"]("environment_open", title="Other", repo="github.com/me/gone", wait_s=0)
    await asyncio.wait_for(stopped.wait(), 1.0)
    assert probed and not mgr.store.open()


async def test_a_grant_that_may_not_open_one_never_probes_the_repository(node, monkeypatch):  # noqa: F811
    """The grant's check (local) comes before `git ls-remote` with the node's stored credential: a refused
    grant makes the node reach no host."""
    from openajar.core.models import Effect
    from openajar.policy.wrap import ToolCallError

    probed: list[str] = []

    async def probe(url, env, *, timeout_s=20, allow_file=False):
        probed.append(url)
        return True, b""

    mgr = node["mgr"]
    plan = mgr.plan

    async def slow_plan(*a, **kw):  # a plan that waits on the provider, as a real one does
        await asyncio.sleep(0.1)
        return await plan(*a, **kw)

    monkeypatch.setattr(mgr, "plan", slow_plan)
    mgr.repo_probe = probe
    _grant, token = node["policy"].issue(subject={"id": "agent-2"}, workspaces=["*"], ceiling=Effect.COMMIT,
                                         specials={"vm": {"lanes": ["dev/*"]}, "exec": {}})  # VMs, not env/*
    with pytest.raises(ToolCallError, match="env/"):
        await node["call"]("environment_open", title="Not mine to open", repo="github.com/me/private", tok=token,
                           wait_s=0)
    await asyncio.sleep(0.05)
    assert probed == [] and not mgr.store.open()


# ------------------------------------------------------------------ the provider's types, read before an open needs them


async def test_the_reaper_keeps_the_server_types_fresh_so_no_open_waits_for_them(tmp_path):
    from test_vms import Clock

    from openajar.core.runtime import Runtime
    from openajar.vms.manager import OFFERS_TTL, VmManager
    from openajar.vms.models import VmSettings
    from openajar.vms.provider import FakeProvider

    class Counting(FakeProvider):
        reads = 0

        async def server_types(self):
            Counting.reads += 1
            return await super().server_types()

    clock = Clock()
    vms = VmManager(tmp_path, runtime=Runtime(), provider=Counting(), settings=VmSettings(), node_name="n1",
                    clock=clock)
    await vms.fresh_offers()  # the reaper's first round, a second after the node starts
    assert Counting.reads == 1
    await vms.plan("env/eabcdefghjk", ttl_minutes=60)
    await vms.fresh_offers()
    assert Counting.reads == 1  # the open used them; still fresh
    clock.advance(seconds=OFFERS_TTL.total_seconds() - 60)  # stale within two rounds: read again now
    await vms.fresh_offers()
    assert Counting.reads == 2
    clock.advance(seconds=OFFERS_TTL.total_seconds() - 1)
    await vms.plan("env/eabcdefghjk", ttl_minutes=60)
    assert Counting.reads == 2 and vms._offers is not None and clock() - vms._offers[0] < OFFERS_TTL


# ------------------------------------------------------------------ the tunnels beside the setup check and the clone

TITLE_FAIL = "Broken machine"


def _timeline(n, monkeypatch, *, tunnel_s: float = 0.0, setup_s: float = 0.0, gateway: int | None = None):
    """Record when the tunnel, the setup check, the git config and the clone start and end."""
    from openajar.environments import machine as mach

    mgr, fake = n["mgr"], n["machine"]
    seen: list[tuple[str, float]] = []
    exec_ = fake.exec

    async def exec_timed(lane_id, cmd, **kw):
        if cmd == mach.SETUP_STATE:
            seen.append(("setup start", time.monotonic()))
            await asyncio.sleep(setup_s)
            seen.append(("setup end", time.monotonic()))
        if "git clone" in cmd:
            seen.append(("clone start", time.monotonic()))
        return await exec_(lane_id, cmd, **kw)

    async def open_tunnel(env):
        seen.append(("tunnel start", time.monotonic()))
        await asyncio.sleep(tunnel_s)
        seen.append(("tunnel end", time.monotonic()))
        return gateway

    async def git_setup(env, **kw):
        seen.append(("git", time.monotonic()))

    monkeypatch.setattr(n["envs"], "exec", exec_timed)
    monkeypatch.setattr(mgr, "_open_tunnel", open_tunnel)
    monkeypatch.setattr(mgr, "_git_setup", git_setup)
    return seen


def _at(seen, what):
    return next(t for name, t in seen if name == what)


async def test_the_tunnels_connect_while_the_setup_check_runs_and_git_waits_for_it(node, monkeypatch):  # noqa: F811
    seen = _timeline(node, monkeypatch, tunnel_s=0.05, setup_s=0.3, gateway=43129)
    out = await opened(node, repo="github.com/me/shop", wait_s=30)
    assert out["state"] == "ready"
    assert _at(seen, "tunnel start") < _at(seen, "setup end")       # connected beside the check
    assert _at(seen, "tunnel end") < _at(seen, "setup end")
    assert _at(seen, "git") >= _at(seen, "setup end")               # git is there once the setup is done


async def test_a_public_clone_does_not_wait_for_the_tunnels(node, monkeypatch):  # noqa: F811
    seen = _timeline(node, monkeypatch, tunnel_s=0.4)
    t = time.monotonic()
    out = await opened(node, repo="github.com/me/shop", wait_s=30)
    assert out["state"] == "ready" and out["workdir"] == "/work/shop"
    assert _at(seen, "clone start") < _at(seen, "tunnel end")       # straight from its host
    assert time.monotonic() - t >= 0.4                              # ready still means the tunnels are up


async def test_a_clone_through_the_gateway_waits_for_the_tunnels(node, monkeypatch):  # noqa: F811
    seen = _timeline(node, monkeypatch, tunnel_s=0.2, gateway=43129)
    monkeypatch.setattr(node["mgr"], "_through_gateway", lambda env: True)
    out = await opened(node, repo="github.com/me/shop", wait_s=30)
    assert out["state"] == "ready"
    assert _at(seen, "clone start") >= _at(seen, "git") >= _at(seen, "tunnel end")


async def test_a_clone_on_a_closed_network_waits_for_the_tunnels(node):  # noqa: F811
    from types import SimpleNamespace

    mgr = node["mgr"]
    closed = SimpleNamespace(network="limited", repo="github.com/me/shop", terminal_lane="env/e1")
    assert mgr._clone_waits(closed)  # its proxy goes over them
    assert not mgr._clone_waits(SimpleNamespace(**{**vars(closed), "network": "full"}))


async def test_a_setup_that_fails_stops_the_tunnels_beside_it(node, monkeypatch):  # noqa: F811
    from openajar.policy.wrap import ToolCallError

    seen = _timeline(node, monkeypatch, tunnel_s=5.0)
    node["machine"].setup = "status: error"
    t = time.monotonic()
    with pytest.raises(ToolCallError, match="setup failed"):
        await node["call"]("environment_open", title=TITLE_FAIL, repo="github.com/me/shop", wait_s=30)
    assert time.monotonic() - t < 2.0                               # the tunnels were not waited for
    assert "tunnel start" in [n for n, _ in seen] and "tunnel end" not in [n for n, _ in seen]


# ------------------------------------------------------------------ the clouds: one connection to their API


@pytest.mark.parametrize("which", ["hetzner", "digitalocean", "morph"])
async def test_a_cloud_keeps_one_client_for_its_calls_and_closes_it(monkeypatch, which):
    import httpx

    from openajar.vms import keptclient

    made: list[httpx.AsyncClient] = []

    class Counted(httpx.AsyncClient):
        def __init__(self, *a, **kw):
            super().__init__(*a, **kw)
            made.append(self)

    monkeypatch.setattr(keptclient.httpx, "AsyncClient", Counted)

    def handler(req: httpx.Request) -> httpx.Response:
        assert req.headers["Authorization"] == "Bearer tok-SECRET"
        return httpx.Response(200, json={})

    if which == "hetzner":
        from openajar.vms.hetzner import HetznerProvider as P
    elif which == "digitalocean":
        from openajar.vms.digitalocean import DigitalOceanProvider as P
    else:
        from openajar.vms.morph import MorphProvider as P
    p = P("tok-SECRET", transport=httpx.MockTransport(handler))
    await asyncio.gather(p._call("GET", "/a"), p._call("GET", "/b"))
    await p._call("GET", "/c")
    assert len(made) == 1 and not made[0].is_closed  # three calls, two at once, one client
    await p.aclose()
    assert made[0].is_closed
    await p._call("GET", "/d")
    assert len(made) == 2  # a call after the close opens a new one
    await p.aclose()


async def test_the_node_closes_the_clouds_connection_when_it_stops(tmp_path):
    from openajar.vms.provider import FakeProvider

    class Closing(FakeProvider):
        closed = False

        async def aclose(self):
            Closing.closed = True

    vms, envs, _ = _bare_vms(tmp_path, provider=Closing())
    await vms.shutdown()
    await envs.shutdown()
    assert Closing.closed


async def test_hetzner_asks_after_an_action_every_second_at_first(monkeypatch):
    import httpx

    from openajar.vms import hetzner

    slept: list[float] = []
    real_sleep = asyncio.sleep

    async def sleep(s):
        slept.append(s)
        await real_sleep(0)

    asked = 0

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal asked
        asked += 1
        status = "success" if asked > 12 else "running"
        return httpx.Response(200, json={"action": {"id": 5, "status": status}})

    monkeypatch.setattr(hetzner.asyncio, "sleep", sleep)
    p = hetzner.HetznerProvider("tok", transport=httpx.MockTransport(handler))
    await p._wait_action({"id": 5, "status": "running"})
    await p.aclose()
    assert slept[:hetzner.ACTION_FAST_POLLS] == [1.0] * hetzner.ACTION_FAST_POLLS and slept[-1] == 3.0


# ------------------------------------------------------------------ the calls before a server is made


def _slow_cloud(tmp_path, *, image_fails: bool = False, probe=None, firewall_s: float = 0.2):
    from openajar.vms.provider import FakeProvider

    class SlowCloud(FakeProvider):
        """Each call before the server is one API round trip (0.2 s here)."""

        async def ensure_firewall(self, name, labels, ssh_from):
            await asyncio.sleep(firewall_s)
            return await super().ensure_firewall(name, labels, ssh_from)

        async def resolve_image(self, image):
            await asyncio.sleep(0.2)
            if image_fails:
                raise VmError("no snapshot named dev; build it with `openajar vm image build dev`")
            return await super().resolve_image(image)

        async def create_ssh_key(self, name, public_key, labels):
            await asyncio.sleep(0.2)
            return await super().create_ssh_key(name, public_key, labels)

        async def locations(self):
            await asyncio.sleep(0.2)
            return await super().locations()

    return _bare_vms(tmp_path, provider=SlowCloud(), probe=probe)


async def test_the_calls_before_a_server_is_made_go_at_once(tmp_path):
    vms, envs, prov = _slow_cloud(tmp_path)
    try:
        await vms.plan("dev/a", ttl_minutes=60)  # the types, read once (the reaper keeps them fresh)
        t = time.monotonic()
        rec = await vms.create("dev/a", ttl_minutes=60, wait_s=0)
        took = time.monotonic() - t
        assert rec.provider_id in prov.servers and prov.keys == {}  # the key went once the server existed
        assert took < 0.6, took  # three round trips of 0.2 s at once, then the key's: not four in a row
    finally:
        await vms.shutdown()
        await envs.shutdown()


async def test_a_failure_before_the_server_says_its_own_words_and_leaves_no_key(tmp_path):
    vms, envs, prov = _slow_cloud(tmp_path, image_fails=True)
    try:
        with pytest.raises(VmError, match="no snapshot named dev"):
            await vms.create("dev/a", ttl_minutes=60, wait_s=0)
        assert prov.keys == {} and prov.servers == {}
    finally:
        await vms.shutdown()
        await envs.shutdown()


async def test_an_open_cancelled_before_the_server_leaves_no_ssh_key(tmp_path):
    """environment_close while "VM create" still waits for the firewall: the key comes only after the
    calls beside it, so a cancel among them leaves none at the provider."""
    vms, envs, prov = _slow_cloud(tmp_path, firewall_s=1.0)
    try:
        await vms.plan("dev/a", ttl_minutes=60)
        task = asyncio.create_task(vms.create("dev/a", ttl_minutes=60, wait_s=0))
        await asyncio.sleep(0.3)
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        assert prov.keys == {} and prov.servers == {}
    finally:
        await vms.shutdown()
        await envs.shutdown()


async def test_a_booting_vm_is_probed_every_second(tmp_path):
    """SSH refuses at once while the VM boots; a probe each second notices it up to 2 s sooner than every 3 s."""
    from openajar.vms import booting as m

    tries: list[float] = []

    async def late(remote, *, timeout_s=15):
        tries.append(time.monotonic())
        return len(tries) >= 3, "Connection refused"

    assert m.BOOT_POLL_S <= 1.0
    vms, envs, _ = _slow_cloud(tmp_path, probe=late)
    try:
        rec = await vms.create("dev/a", ttl_minutes=60, wait_s=10)
        assert rec.state == "ready" and len(tries) == 3 and tries[-1] - tries[0] < 2.5
    finally:
        await vms.shutdown()
        await envs.shutdown()


# ------------------------------------------------------------------ a server that goes while it boots (U2-11)


def _vanishing(tmp_path, monkeypatch, *, gone: str = "404", times: int = 1):
    """A cloud whose first `times` servers never answer SSH and go away (a 404, or stopped with gone="off")
    a moment after they are made; later ones boot."""
    from openajar.vms import booting

    monkeypatch.setattr(booting, "SERVER_CHECK_S", 0.05)
    monkeypatch.setattr(booting, "BOOT_POLL_S", 0.01)
    bad: set[str] = set()

    async def probe(remote, *, timeout_s=15):
        return remote.host not in bad, "ssh: connect to host: Operation timed out"

    vms, envs, prov = _bare_vms(tmp_path, probe=probe)
    made = prov.create_server
    count = 0

    async def create_server(spec):
        nonlocal count
        s = await made(spec)
        count += 1
        if count <= times:
            bad.add(s.ipv4)

            async def go():
                await asyncio.sleep(0.05)
                if gone == "404":
                    prov.servers.pop(s.id, None)
                else:
                    prov.servers[s.id].status = gone

            asyncio.get_running_loop().create_task(go())
        return s

    prov.create_server = create_server
    vms.settings = vms.settings.model_copy(update={"boot_timeout_s": 30})
    return vms, envs, prov


@pytest.mark.parametrize("gone", ["404", "off"])
async def test_a_server_that_goes_while_it_boots_is_replaced_at_once(tmp_path, monkeypatch, gone):
    from test_vms import Clock

    vms, envs, prov = _vanishing(tmp_path, monkeypatch, gone=gone)
    try:
        t = time.monotonic()
        rec = await vms.create("dev/a", ttl_minutes=60, wait_s=10)
        assert time.monotonic() - t < 2.0  # not the 30 s boot timeout
        assert rec.state == "ready" and rec.replaced == 1, rec
        assert len(prov.servers) == 1 and rec.provider_id in prov.servers
        if gone == "off":  # the stopped one still existed: deleted by its id, read back just before
            assert len(prov.deleted) == 1
        assert rec.cost_eur(Clock()()) == 2 * rec.price_hourly_eur  # both started hours are billed
    finally:
        await vms.shutdown()
        await envs.shutdown()


async def test_a_second_server_that_goes_fails_the_boot_at_once(tmp_path, monkeypatch):
    vms, envs, _prov = _vanishing(tmp_path, monkeypatch, times=2)
    try:
        t = time.monotonic()
        rec = await vms.create("dev/a", ttl_minutes=60, wait_s=10)
        assert time.monotonic() - t < 2.0
        assert rec.state == "failed" and "no such server any more" in rec.error and rec.replaced == 1
    finally:
        await vms.shutdown()
        await envs.shutdown()


async def test_a_boot_picked_up_again_is_never_replaced(tmp_path, monkeypatch):
    """A paused machine's resume and a boot the reaper picks up after a restart have no cloud-config:
    a new server would not hold what that one held, so the boot fails at once instead."""
    vms, envs, _prov = _vanishing(tmp_path, monkeypatch)
    try:
        rec = await vms.create("dev/a", ttl_minutes=60, wait_s=0)
        task = vms._boots[rec.id]
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        t = time.monotonic()
        await vms._boot(rec.id)
        fresh = vms.store.get(rec.id)
        assert time.monotonic() - t < 2.0 and fresh.state == "failed" and fresh.replaced == 0
    finally:
        await vms.shutdown()
        await envs.shutdown()


async def test_an_image_build_stops_at_once_when_its_server_goes(tmp_path, monkeypatch):
    vms, envs, _prov = _vanishing(tmp_path, monkeypatch)
    try:
        t = time.monotonic()
        with pytest.raises(VmError, match="no such server any more"):
            await vms.build_image("dev", script="true")
        assert time.monotonic() - t < 2.0
    finally:
        await vms.shutdown()
        await envs.shutdown()


# ------------------------------------------------------------------ size="build": the largest the owner allows


async def test_a_build_gets_the_largest_size_the_limits_allow_and_says_its_price(node):  # noqa: F811
    from openajar.environments.models import EnvSettings

    out = await opened(node, repo="github.com/me/shop", size="build", wait_s=30)
    m = out["machine"]
    assert m["size"] == "large" and m["server_type"] == "cpx42"  # the fake cloud sells no xlarge
    assert m["build"] == ("size build: large, the largest this node allows, at EUR 0.0400 an hour; run the build "
                          "with every core (make -j$(nproc), pytest -n auto)")
    node["mgr"].settings = EnvSettings(default_keep="none", max_size="medium")
    assert await node["mgr"].size_for_build(hours=None, keep=None) == "medium"
    node["mgr"].settings = EnvSettings(default_keep="none", monthly_eur=0.05)  # 0.04 is booked: only small fits
    assert await node["mgr"].size_for_build(hours=1, keep=None) == "small"


async def test_the_size_argument_names_build(node):  # noqa: F811
    from openajar.environments.tools import environment_open

    assert "or build (builds and test suites: the largest allowed)" in environment_open.__doc__


# ------------------------------------------------------------------ a warm machine's browser, started ahead


class _AheadVb:
    """VmBrowsers' surface vmahead uses: the control script's calls are recorded and answered."""

    def __init__(self, svc):
        self.svc, self.engine, self.builds, self.calls = svc, None, {}, []

    def wants_desktop(self):
        return True

    async def ctl(self, env, action, **kw):
        self.calls.append((action, kw))
        if action == "display":
            return {"ok": True, "desktop": True}
        return {"ok": True, "port": kw.get("port"), "running": {"config": {"navigator.userAgent": "x"}}, "keys": {}}


def _ahead_svc(tmp_path, *, pool=()):
    from types import SimpleNamespace

    from openajar.core.models import utcnow

    return SimpleNamespace(home=tmp_path, browser_proxy_pool=lambda: list(pool), owner_proxies=dict,
                           store=SimpleNamespace(open=list), _clock=utcnow, _get=lambda name: None,
                           browser_language=lambda: "exit", proxy_probe=None)


async def test_a_warm_machine_starts_the_screen_and_a_new_device_as_a_first_launch_would(tmp_path):
    from openajar.environments import vmahead

    vb = _AheadVb(_ahead_svc(tmp_path))
    assert await vmahead.start(vb, "vm_1", "env/warm-abc")
    (shown, screen), (started, browser) = vb.calls
    assert shown == "display" and screen["desktop"]["title"] == "" and screen["keep"] is True
    assert started == "browser" and "report_prefs" in browser and "pin" not in browser  # a fresh draw, read back
    assert browser["own_titlebar"] is True and browser["ws_path"].startswith("/")
    assert not list(tmp_path.rglob("*.json"))  # nothing pinned for the machine itself
    ahead = vmahead._store(vb)["vm_1"]
    assert ahead.label is None and ahead.ws_path == browser["ws_path"]
    # where an environment's browser listens since 0.8.2: a loopback address and port drawn for it, never 127.0.0.1
    assert browser["host"].startswith("127.") and browser["host"] != "127.0.0.1"
    assert ahead.at == (browser["host"], browser["port"]) and vmahead.place(vb, "vm_1") == ahead.at


async def test_no_browser_ahead_when_no_proxy_of_the_pool_is_known(tmp_path):
    from openajar.environments import vmahead

    vb = _AheadVb(_ahead_svc(tmp_path, pool=["lt1"]))  # in the pool, not in proxies.json: the open fails closed
    assert not await vmahead.start(vb, "vm_1", "env/warm-abc") and vb.calls == []


def test_an_open_adopts_the_browser_ahead_only_when_it_would_start_the_same_one():
    from types import SimpleNamespace

    from openajar.environments import vmahead

    vb = SimpleNamespace()
    env = SimpleNamespace(id="e1", vm_id="vm_1")
    fresh, pinned = SimpleNamespace(pin=None), SimpleNamespace(pin=object())

    at = ("127.4.5.6", 41234)

    def ahead(key="k"):
        vmahead._store(vb)["vm_1"] = vmahead.Ahead(key, "/p", {"running": {}}, None, at)

    ahead()
    assert vmahead.place(vb, "vm_1") == at  # the environment's tunnel opens to the warm machine's own draw
    assert vmahead.adopt(vb, env, "k", fresh, at).ws_path == "/p"
    assert vmahead.adopt(vb, env, "k", fresh, at) is None  # once
    ahead()
    assert vmahead.adopt(vb, env, "k", pinned, at) is None  # a resumed title's own device: never the drawn one
    assert vmahead._store(vb) == {}  # thrown away: the open's own start replaces it
    ahead("other settings")
    assert vmahead.adopt(vb, env, "k", fresh, at) is None
    ahead()
    assert vmahead.adopt(vb, env, "k", fresh, ("127.9.9.9", 40000)) is None  # its tunnel carries another place


def test_the_launch_key_sees_every_input():
    from openajar.environments.vmahead import launch_key

    base = launch_key({"locale": "lt-LT", "config": {"timezone": "Europe/Vilnius"}}, {"keys": {"layout": "lt"}}, True)
    assert base == launch_key({"config": {"timezone": "Europe/Vilnius"}, "locale": "lt-LT"}, {"keys": {"layout": "lt"}},
                              True)
    assert base != launch_key({"locale": "lt-LT", "config": {"timezone": "Europe/Riga"}}, {"keys": {"layout": "lt"}}, True)
    assert base != launch_key({"locale": "lt-LT", "config": {"timezone": "Europe/Vilnius"}}, {"keys": {"layout": "lt"}},
                              False)
