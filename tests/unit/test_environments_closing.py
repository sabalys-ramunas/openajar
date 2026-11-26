"""An agent's close answers in seconds and the save goes on (openajar.environments.closing), on the fake disk
cloud of test_environments_saves: the machine goes only once the save is whole, a failed save keeps it, a node
that stops mid save saves it on start, and an open of the title waits for the save and resumes from it."""

from __future__ import annotations

import asyncio

import pytest
from test_environments_saves import TITLE, disk, node, opened, work_on_it  # noqa: F401 - node is the fixture

from openajar.environments import saving
from openajar.environments.picking import is_let_go
from openajar.policy.wrap import ToolCallError


def _slow_snapshot(node):  # noqa: F811
    """The provider's snapshot waits for the returned event (a Hetzner snapshot takes 31 to 200 s)."""
    cloud, release = node["cloud"], asyncio.Event()
    made = cloud.create_snapshot

    async def slow(*a, **kw):
        await release.wait()
        return await made(*a, **kw)

    cloud.create_snapshot = slow
    return release


async def _until(test, timeout_s: float = 20.0) -> None:
    loop = asyncio.get_running_loop()
    end = loop.time() + timeout_s
    while not test():
        assert loop.time() < end, "it did not happen in time"
        await asyncio.sleep(0.05)


async def test_a_close_answers_in_seconds_and_the_machine_goes_only_after_the_save(node, monkeypatch):  # noqa: F811
    mgr = node["mgr"]
    monkeypatch.setattr(mgr, "close_wait_s", 0.3)
    out = await opened(node, keep="save")
    work_on_it(disk(node, out["id"]) / "work" / "shop")
    release = _slow_snapshot(node)
    loop = asyncio.get_running_loop()
    t0 = loop.time()
    closed = await node["call"]("environment_close", on=out["on"])
    assert loop.time() - t0 < 5
    assert closed["state"] == "closing" and closed["keep"] == "save"
    assert f'continue {TITLE} in openajar' in closed["next"] and "deletes the machine only once" in closed["next"]
    assert "—" not in closed["next"]
    env = mgr.get(out["id"])
    assert env.state == "closing" and env.closed_reason == "closed by the agent"  # on the record, for a restart
    assert node["vms"].store.get(env.vm_id).live  # nothing is deleted before the save is whole
    seen = await node["call"]("environment", on=out["on"])
    assert seen["background"]["doing"] == "closing" and seen["background"]["step"]
    assert seen["state"] == "closing" and "closing in the background" in seen["next"]
    release.set()
    await _until(lambda: not mgr.get(out["id"]).open)
    env = mgr.get(out["id"])
    assert env.state == "closed" and env.last_save_id and env.vm_state == "deleted"
    assert mgr.saves().find(env.last_save_id)[0].snapshot is not None
    after = await node["call"]("environment", on=out["on"])
    assert after["state"] == "closed" and f"saved as {env.last_save_id}" in after["next"]


async def test_an_open_of_the_title_waits_for_the_save_and_resumes_from_it(node, monkeypatch):  # noqa: F811
    mgr = node["mgr"]
    monkeypatch.setattr(mgr, "close_wait_s", 0.2)
    first = await opened(node, keep="save")
    old = await node["call"]("environment_save", on=first["on"])  # an older save of the title
    work_on_it(disk(node, first["id"]) / "work" / "shop")
    release = _slow_snapshot(node)
    assert (await node["call"]("environment_close", on=first["on"]))["state"] == "closing"
    with pytest.raises(ToolCallError, match="^environment_not_ready") as err:  # no wait asked: nothing opened
        await node["call"]("environment_open", title=TITLE, wait_s=0, session="chat-2")
    assert "being saved and closed" in str(err.value) and "again in a minute" in str(err.value)
    assert [e.id for e in mgr.store.open()] == [first["id"]]
    asyncio.get_running_loop().call_later(0.5, release.set)
    again = await node["call"]("environment_open", title=TITLE, session="chat-2")
    new = mgr.get(first["id"]).last_save_id
    assert again["opened"] == "resumed" and again["resumed"]["save_id"] == new != old["save_id"]
    assert again["resumed"]["commits_restored"] == 2


async def test_a_failed_save_keeps_the_machine_lets_it_go_and_tells_the_owner(node, monkeypatch):  # noqa: F811
    mgr = node["mgr"]
    monkeypatch.setattr(mgr, "close_wait_s", 0.2)
    out = await opened(node, keep="save")
    gate = asyncio.Event()

    async def broken_commit(*a, **kw):
        await gate.wait()
        raise saving.SaveFailed("the vault cannot give the saves key")

    monkeypatch.setattr(mgr, "_commit_save", broken_commit)
    assert (await node["call"]("environment_close", on=out["on"]))["state"] == "closing"
    gate.set()
    await _until(lambda: mgr.get(out["id"]).state == "ready")
    env = mgr.get(out["id"])
    assert env.open and node["vms"].store.get(env.vm_id).live and "saves key" in env.save_error
    assert is_let_go(env) and any("could not be saved" in t for t, _ in node["told"])
    seen = await node["call"]("environment", on=out["on"])  # its chat's on still reads it
    assert "save failed" in seen["next"] and "takes it back" in seen["next"]
    calls = [c for c in seen["calls"] if c["tool"] == "environment_close"]
    assert calls and calls[0]["ok"] is False
    back = await node["call"]("environment_open", title=TITLE, session="chat-2")  # at once, no take_over
    assert back["id"] == out["id"] and back["opened"] == "attached"
    with pytest.raises(ToolCallError, match="^no_environment") as err:
        await node["call"]("environment", on=out["on"])
    assert "after this chat let it go" in str(err.value)


async def test_a_node_stopped_mid_save_saves_it_on_start_with_what_the_snapshot_stopped(node):  # noqa: F811
    """kill -9 while the snapshot ran: the record says closing, no task runs, the dev server was stopped."""
    mgr = node["mgr"]
    out = await opened(node, keep="save")
    work_on_it(disk(node, out["id"]) / "work" / "shop")
    service = {"cmd": "npm run dev -- --port 5173", "cwd": "/work/shop", "port": 5173}

    def killed(e):
        e.state, e.closed_reason = "closing", "closed by the agent"
        e.save_stopped = {"services": [service], "containers": []}

    mgr.store.update(out["id"], killed)
    await mgr.reap_once()
    env = mgr.get(out["id"])
    assert env.state == "closed" and env.last_save_id and env.vm_state == "deleted"
    m, _ = mgr.saves().find(env.last_save_id)
    assert m.snapshot is not None and service["cmd"] in [s.cmd for s in m.services]


async def test_a_close_with_discard_and_a_single_use_close_still_answer_when_done(node):  # noqa: F811
    out = await opened(node, keep="save")
    closed = await node["call"]("environment_close", on=out["on"], discard=True)
    assert closed["state"] == "closed" and closed["saves"]["made"] is None


async def test_keep_open_lets_it_go_and_the_next_chat_takes_it_at_once(node):  # noqa: F811
    mgr = node["mgr"]
    out = await opened(node, keep="save", session=None)
    kept = await node["call"]("environment_close", on=out["on"], keep_open=True, session=None)
    assert kept["kept_open"] is True and kept["machine"] == "kept" and kept["state"] == "ready"
    assert f'environment_open(title="{TITLE}")' in kept["next"] and "at once" in kept["next"]
    env = mgr.get(out["id"])
    assert env.open and is_let_go(env) and node["vms"].store.get(env.vm_id).live
    await node["call"]("environment", on=out["on"], session=None)  # its on works until another chat takes it
    listed = await node["call"]("environment", session="chat-9")
    assert "let go, held by no chat" in listed["open"][0]["use"]
    nxt = await node["call"]("environment_open", title=TITLE, session=None)  # a new chat, no take_over
    assert nxt["id"] == out["id"] and nxt["opened"] == "attached" and nxt["on"] != out["on"]
    with pytest.raises(ToolCallError, match="^no_environment") as err:
        await node["call"]("environment", on=out["on"], session=None)
    assert "after this chat let it go" in str(err.value)
    with pytest.raises(ToolCallError, match="^invalid"):
        await node["call"]("environment_close", on=nxt["on"], keep_open=True, discard=True, session=None)
