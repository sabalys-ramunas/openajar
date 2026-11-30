"""A close always ends with the machine deleted and the record closed, or names what is left (field report
2026-11-29: environment ehxnugk75bs, closed by its agent with forget and discard, lost its ssh entry and its browser
lane, then its close stopped before the machine's delete and never ended. No error was logged, the record stayed
closing, the reaper skipped it while that close counted as running, the VM reaper held its machine for it, and
the machine stayed ready and billed; `openajar environments close --discard` only marked it again and promised a
pass that would not come).

Each step of a close before the delete is bounded and its own, so a step that never answers or fails is left
behind; a delete that does not end raises machine_left, naming the machine and how to delete it, and keeps the
record closing for the reaper's next pass; a background close's failure is logged and listed; and the owner's CLI
close asks the running node to close it now, or deletes the machine itself when no node runs. On the fake disk
cloud of test_environments_saves."""

from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace

import httpx
import pytest
from test_environments_checkpoints import _bridge
from test_environments_saves import disk, git, node, opened  # noqa: F401 - node is the fixture

from openajar.environments import cli as env_cli
from openajar.environments import close_cli  # noqa: F401  (its command joins the app)
from openajar.environments import manager as env_manager
from openajar.environments.errors import MachineLeft, UnsavedWork


def _vm(node, env_id: str):  # noqa: F811
    return node["vms"].store.get(node["mgr"].get(env_id).vm_id)


async def _gone(node, vm) -> bool:  # noqa: F811
    return await node["vms"].provider().get_server(vm.provider_id) is None


def hanging(release: asyncio.Event):
    """A step that never returns, and does not even take its cancellation, until the test releases it."""
    async def step(*_a, **_kw):
        while not release.is_set():
            try:
                await release.wait()
            except asyncio.CancelledError:
                continue

    return step


@pytest.fixture
def quick(monkeypatch):
    monkeypatch.setattr(env_manager, "TEARDOWN_STEP_S", 0.2)
    monkeypatch.setattr(env_manager, "DELETE_STEP_S", 0.5)
    release = asyncio.Event()
    yield release
    release.set()


async def test_a_forget_and_discard_close_whose_step_never_ends_still_deletes_the_machine(
        node, quick, monkeypatch, caplog):  # noqa: F811
    mgr = node["mgr"]
    out = await opened(node, keep="save")
    vm = _vm(node, out["id"])
    monkeypatch.setattr(mgr, "net_down", hanging(quick))
    with caplog.at_level(logging.WARNING, logger="openajar.environments"):
        closed = await node["call"]("environment_close", forget=True, discard=True)
    assert closed["state"] == "closed" and closed["machine"] == "deleted", closed
    assert await _gone(node, vm) and node["vms"].store.get(vm.id).state == "deleted"
    assert mgr.get(out["id"]).state == "closed"
    assert "went on without its network (no answer in 0 s)" in caplog.text


async def test_a_step_that_fails_is_logged_and_the_close_goes_on(node, quick, monkeypatch, caplog):  # noqa: F811
    mgr = node["mgr"]
    out = await opened(node, keep="none")
    vm = _vm(node, out["id"])

    async def broken(*_a, **_kw):
        raise RuntimeError("the port's last connection hung up")

    monkeypatch.setattr(env_manager, "ended", broken)
    with caplog.at_level(logging.WARNING, logger="openajar.environments"):
        env = await mgr.close(out["id"], discard=True, final=True, reason="closed by the agent (discarded)")
    assert env.state == "closed" and env.vm_state == "deleted" and await _gone(node, vm)
    assert "went on without its shared ports and sign-ins: the port's last connection hung up" in caplog.text


async def test_a_delete_that_does_not_end_names_the_machine_and_the_reaper_finishes_it(
        node, quick, monkeypatch):  # noqa: F811
    mgr = node["mgr"]
    out = await opened(node, keep="none")
    vm = _vm(node, out["id"])
    real = mgr._delete_machine
    monkeypatch.setattr(mgr, "_delete_machine", hanging(quick))
    with pytest.raises(MachineLeft) as e:
        await mgr.close(out["id"], discard=True, final=True, reason="closed by the agent (discarded)")
    msg = e.value.message
    assert f"its machine {vm.id} could not be deleted (no answer in time)" in msg, msg
    assert f"openajar vm destroy {vm.id}" in msg and f"openajar environments close {out['id']} --discard" in msg
    assert "—" not in msg
    assert mgr.get(out["id"]).state == "closing"  # never called closed while its machine may run
    monkeypatch.setattr(mgr, "_delete_machine", real)
    await mgr.reap_once()  # the reaper's next pass: the close's own reason (discarded), so no save, then the delete
    env = mgr.get(out["id"])
    assert env.state == "closed" and env.vm_state == "deleted" and await _gone(node, vm)


async def test_a_background_close_that_fails_is_logged_and_listed(node, quick, monkeypatch, caplog):  # noqa: F811
    mgr = node["mgr"]
    out = await opened(node, keep="none")
    monkeypatch.setattr(mgr, "_delete_machine", hanging(quick))
    with caplog.at_level(logging.WARNING, logger="openajar.environments"), pytest.raises(MachineLeft):
        await mgr.close_bounded(out["id"], discard=True, final=True, wait_s=5.0, reason="closed by the agent")
    assert "environment_close failed: environment" in caplog.text
    last = mgr.get(out["id"]).calls[-1]
    assert last.tool == "environment_close" and not last.ok and last.error == "machine_left"
    assert mgr.in_background(out["id"]) is None  # ended: the reaper is no longer held off it


async def test_the_owners_close_closes_one_marked_closing_now(node):  # noqa: F811
    """What an older CLI left: the record marked closing (discarded), which only a pass would act on."""
    mgr = node["mgr"]
    out = await opened(node, keep="save")
    vm = _vm(node, out["id"])

    def marked(e) -> None:
        e.state, e.closed_reason = "closing", "closed by the owner (openajar environments close) (discarded)"

    mgr.store.update(out["id"], marked)
    got = await mgr.owner_close(out["id"], discard=True)
    assert got["state"] == "closed" and got["machine"] == "deleted" and got["saved"] is None, got
    assert got["next"].startswith("closed: the machine is deleted") and await _gone(node, vm)
    assert (await mgr.owner_close(out["id"], discard=True))["already"] is True


async def test_the_owners_close_saves_a_keep_save_one_first(node):  # noqa: F811
    mgr = node["mgr"]
    out = await opened(node, keep="save")
    vm = _vm(node, out["id"])
    (disk(node, out["id"]) / "work" / "shop" / "notes.md").write_text("half done\n")
    got = await mgr.owner_close(out["id"], discard=False)
    assert got["state"] == "closed" and got["machine"] == "deleted" and got["saved"], got
    assert f"saved as {got['saved']}" in got["next"] and await _gone(node, vm)


async def test_the_owners_close_refuses_unpushed_work_without_discard(node):  # noqa: F811
    mgr = node["mgr"]
    out = await opened(node, keep="none")
    (disk(node, out["id"]) / "work" / "shop" / "notes.md").write_text("half done\n")
    with pytest.raises(UnsavedWork):
        await mgr.owner_close(out["id"], discard=False)
    assert mgr.get(out["id"]).state == "ready"


# ------------------------------------------------------------------ the CLI


@pytest.fixture
def cli(node, monkeypatch, request):  # noqa: F811
    from node_config_support import patch_node_config
    from typer.testing import CliRunner

    from openajar.api import ApiSettings, build_api

    home = node["mgr"].home
    api = build_api(node["rt"], ApiSettings(lane_pump_seconds=0, panel_dir=home / "no-panel"))
    cfg = node["rt"].get("config")
    toml = home / "node.toml"
    toml.write_text("")
    patch_node_config(request, monkeypatch, cfg, toml)

    async def run(*args: str, node_runs: bool = True):
        if node_runs:
            transport = _bridge(asyncio.get_running_loop(), api)
            monkeypatch.setattr(env_cli, "_http_client", lambda: httpx.Client(transport=transport))
        else:
            def refused() -> httpx.Client:
                def answer(request: httpx.Request) -> httpx.Response:
                    raise httpx.ConnectError("connection refused", request=request)

                return httpx.Client(transport=httpx.MockTransport(answer))

            monkeypatch.setattr(env_cli, "_http_client", refused)
            monkeypatch.setattr(env_cli, "_managers", lambda: (node["mgr"], node["vms"]))
        return await asyncio.to_thread(CliRunner().invoke, env_cli.app, ["--home", str(home), *args])

    return SimpleNamespace(run=run, api=api)


async def test_the_cli_close_asks_the_running_node_and_says_the_machine_is_deleted(node, cli):  # noqa: F811
    out = await opened(node, keep="save")
    vm = _vm(node, out["id"])
    res = await cli.run("close", out["id"], "--discard")
    assert res.exit_code == 0, res.output
    assert f"Environment {out['id']}" in res.output and "closed: the machine is deleted" in res.output, res.output
    assert "next pass" not in res.output and "agentosd" not in res.output
    assert node["mgr"].get(out["id"]).state == "closed" and await _gone(node, vm)


async def test_the_cli_close_with_no_node_running_deletes_the_machine_itself(node, cli):  # noqa: F811
    out = await opened(node, keep="none")
    vm = _vm(node, out["id"])
    res = await cli.run("close", out["id"], "--discard", node_runs=False)
    assert res.exit_code == 0, res.output
    assert f"Closed {out['id']}" in res.output and "its machine is deleted" in res.output, res.output
    env = node["mgr"].get(out["id"])
    assert env.state == "closed" and env.vm_state == "deleted" and await _gone(node, vm)


async def test_the_cli_close_with_no_node_says_only_the_node_saves(node, cli):  # noqa: F811
    out = await opened(node, keep="save")
    res = await cli.run("close", out["id"], node_runs=False)
    assert res.exit_code == 0, res.output
    assert "only the node saves it" in res.output and "--discard` deletes it now" in res.output, res.output
    assert node["mgr"].get(out["id"]).state == "closing"
