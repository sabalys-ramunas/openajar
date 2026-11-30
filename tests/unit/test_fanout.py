"""One flow for several accounts on one machine (openajar.runner.fanout, docs/design/many-accounts.md):
one parent, one child run per account, each on its own lane with its own authorization, pace and holds,
and the same post from several accounts of one site refused (openajar.runner.same_content)."""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from datetime import timedelta

import pytest

from openajar.core.errors import InvalidRequest, NotFound, PolicyDenied
from openajar.core.models import ControlState, LaneControl, RunStatus
from openajar.runner import fanout
from openajar.runner.fakes import (
    BASE,
    FakeApprovals,
    FakeCtx,
    FakeDriver,
    FakeLanes,
    FakePolicy,
    Harness,
    post_flow,
    social_site,
)
from openajar.runner.same_content import SameContent
from openajar.runner.tools import tool_specs

LANES = ["biz-a/social", "biz-b/social", "biz-c/social"]


def any_post() -> dict:
    return post_flow(id="any.social.post", lane="*/social")


def read_flow() -> dict:
    return {"id": "any.social.read", "lane": "*/social", "effect": "read", "domain": "social.example",
            "params": {"properties": {"caption": {"type": "string"}}},
            "steps": [{"type": "navigate", "url": f"{BASE}/"}]}


class Lanes(FakeLanes):
    def list(self):
        return list(self.info.values())


class PerLane:
    """A driver factory with one fake site per lane (each account its own posts), recording how many
    lanes run at once."""

    def __init__(self, lanes: list[str], hold_s: float = 0.0):
        self.sites = {}
        for lane in lanes:
            site = social_site()
            site.state["account"] = lane.split("/")[0]
            self.sites[lane] = site
        self.drivers = {lane: FakeDriver(site) for lane, site in self.sites.items()}
        self.active, self.most, self.hold_s, self.entered = 0, 0, hold_s, []

    def __call__(self, lane_id: str):
        @asynccontextmanager
        async def cm():
            self.active += 1
            self.most = max(self.most, self.active)
            self.entered.append(lane_id)
            try:
                if self.hold_s:
                    await asyncio.sleep(self.hold_s)
                d = self.drivers[lane_id]
                d.lane = lane_id
                yield d
            finally:
                self.active -= 1

        return cm()


def harness(tmp_path, *, lanes=None, factory=None, **kw):
    lanes = lanes if lanes is not None else Lanes(LANES)
    factory = factory or PerLane(list(lanes.info))
    services = {"lanes": lanes, **kw.pop("services", {})}
    h = Harness(tmp_path, factory=factory, services=services, dispatch_interval_s=0.02, **kw)
    return h, factory


def flow_run(h):
    return next(s for s in tool_specs(h.runtime) if s.name == "flow_run").handler


def captions(n: int) -> dict:
    words = ["Autumn at the lake with the whole team", "Our new office opens on Monday morning",
             "Three tips for winter tyres from the workshop"]
    return {lane: {"caption": words[i], "image": f"{lane.split('/')[0]}.jpg"} for i, lane in enumerate(LANES[:n])}


async def test_one_call_runs_a_flow_for_three_accounts_and_returns_one_result_each(tmp_path):
    h, factory = harness(tmp_path)
    h.save(any_post())
    ctx = FakeCtx(h.runtime)
    await h.runner.start()
    try:
        out = await flow_run(h)(ctx, name="any.social.post", accounts=LANES, per_account=captions(3), wait_seconds=10)
    finally:
        await h.runner.stop()
    assert out["kind"] == "fanout" and out["id"].startswith("fan_") and out["status"] == "succeeded_verified"
    assert out["done"] and [a["on"] for a in out["accounts"]] == LANES
    assert {a["status"] for a in out["accounts"]} == {"succeeded_verified"}
    for lane, acc in zip(LANES, out["accounts"], strict=True):
        run = h.runner.get(acc["id"])
        assert run.lane == lane and run.parent == out["id"]
        assert factory.sites[lane].state["posts"][0]["caption"] == captions(3)[lane]["caption"]
        assert len(factory.sites[lane].state["posts"]) == 1  # each account posted once, as itself
    assert [a["lane_id"] for a in ctx.authorized] == LANES  # one authorization per account
    again = await next(s for s in tool_specs(h.runtime) if s.name == "run_status").handler(ctx, id=out["id"])
    assert again["status"] == "succeeded_verified" and len(again["accounts"]) == 3


async def test_the_same_post_from_several_accounts_of_one_site_is_refused_whole(tmp_path):
    h, _factory = harness(tmp_path)
    h.save(any_post())
    ctx = FakeCtx(h.runtime)
    with pytest.raises(SameContent, match="reads as coordinated") as e:
        await flow_run(h)(ctx, name="any.social.post", accounts=LANES,
                          params={"caption": "Big autumn sale, 20% off everything", "image": "a.jpg"})
    assert e.value.code == "same_content" and e.value.details["same"] in ("text", "media")
    assert ctx.authorized == [] and h.store.list_runs() == []  # nothing authorized, nothing queued
    near = {LANES[0]: {"caption": "Big autumn sale this week: 20% off everything in the shop!", "image": "a.jpg"},
            LANES[1]: {"caption": "big autumn sale this week, 20 % off everything in the shop", "image": "b.jpg"}}
    with pytest.raises(SameContent, match="same text"):
        await flow_run(h)(ctx, name="any.social.post", accounts=LANES[:2], per_account=near)
    with pytest.raises(SameContent, match="same media"):
        await flow_run(h)(ctx, name="any.social.post", accounts=LANES[:2],
                          per_account={k: {**v, "image": "logo.png"} for k, v in captions(2).items()})
    assert h.store.list_runs() == []


async def test_the_same_picture_in_each_inbox_is_the_same_media(tmp_path):
    files = type("Files", (), {"inbox_dir": lambda self, lane: tmp_path / "lanes" / lane / "files" / "inbox"})()
    h, _ = harness(tmp_path, services={"files": files})
    h.save(any_post())
    for lane in LANES[:2]:
        inbox = tmp_path / "lanes" / lane / "files" / "inbox"
        inbox.mkdir(parents=True)
        (inbox / f"{lane.split('/')[0]}.jpg").write_bytes(b"\xff\xd8\xff the same photo bytes")
    ctx = FakeCtx(h.runtime)
    per = {LANES[0]: {"caption": captions(2)[LANES[0]]["caption"], "image": "biz-a.jpg"},
           LANES[1]: {"caption": captions(2)[LANES[1]]["caption"], "image": "biz-b.jpg"}}
    with pytest.raises(SameContent, match="same media"):
        await flow_run(h)(ctx, name="any.social.post", accounts=LANES[:2], per_account=per, wait_seconds=0)
    (tmp_path / "lanes" / LANES[1] / "files" / "inbox" / "biz-b.jpg").write_bytes(b"\xff\xd8\xff another photo")
    out = await flow_run(h)(ctx, name="any.social.post", accounts=LANES[:2], per_account=per, wait_seconds=0)
    assert len(out["accounts"]) == 2  # other bytes under other names: two posts


async def test_a_read_fans_out_freely_with_the_same_params(tmp_path):
    h, factory = harness(tmp_path)
    h.save(read_flow())
    ctx = FakeCtx(h.runtime)
    await h.runner.start()
    try:
        out = await flow_run(h)(ctx, name="any.social.read", accounts="*/social",
                                params={"caption": "the same words for everyone, word for word"}, wait_seconds=10)
    finally:
        await h.runner.stop()
    assert out["status"] == "succeeded_unverified" and sorted(factory.entered) == LANES  # a read: no readback


async def test_a_post_another_account_made_within_a_day_is_refused_then_allowed_after(tmp_path):
    h, _ = harness(tmp_path)
    h.save(any_post())
    ctx = FakeCtx(h.runtime)
    text = {"caption": "We are hiring two mechanics for the new workshop", "image": "a.jpg"}
    await h.runner.start()
    try:
        first = await flow_run(h)(ctx, name="any.social.post", on="biz-a/social", params=text, wait_seconds=10)
        assert first["status"] == "succeeded_verified"
        with pytest.raises(SameContent, match="within the last day"):
            await flow_run(h)(ctx, name="any.social.post", on="biz-b/social", params={**text, "image": "b.jpg"})
        with pytest.raises(SameContent, match="within the last day"):
            await flow_run(h)(ctx, name="any.social.post", accounts=LANES[1:],
                              per_account={LANES[1]: {**text, "image": "b.jpg"},
                                           LANES[2]: {"caption": "Something else entirely for C", "image": "c.jpg"}})
        h.clock.advance(timedelta(days=1, minutes=1).total_seconds())
        later = await flow_run(h)(ctx, name="any.social.post", on="biz-b/social", params={**text, "image": "b.jpg"},
                                  wait_seconds=10)
    finally:
        await h.runner.stop()
    assert later["status"] == "succeeded_verified"


async def test_a_hold_on_one_account_stops_that_account_only(tmp_path):
    lanes = Lanes(LANES)
    lanes.info["biz-b/social"].control = LaneControl(state=ControlState.PAUSED, by="openajar",
                                                     reason="needs_human:captcha")
    h, factory = harness(tmp_path, lanes=lanes)
    h.save(any_post())
    ctx = FakeCtx(h.runtime)
    await h.runner.start()
    try:
        out = await flow_run(h)(ctx, name="any.social.post", accounts=LANES, per_account=captions(3), wait_seconds=3)
    finally:
        await h.runner.stop()
    by = {a["on"]: a for a in out["accounts"]}
    assert by["biz-a/social"]["status"] == by["biz-c/social"]["status"] == "succeeded_verified"
    assert by["biz-b/social"]["status"] == "queued" and "deferred" in by["biz-b/social"]["summary"]
    assert out["status"] == "running" and not out["done"]
    assert "biz-b/social" not in factory.entered and factory.sites["biz-b/social"].state["posts"] == []


async def test_parallel_one_runs_one_account_at_a_time(tmp_path):
    lanes = Lanes(LANES)
    h, factory = harness(tmp_path, lanes=lanes, factory=PerLane(LANES, hold_s=0.15), max_concurrent=3)
    h.save(read_flow())
    ctx = FakeCtx(h.runtime)
    await h.runner.start()
    try:
        one = await flow_run(h)(ctx, name="any.social.read", accounts=LANES, parallel=1, wait_seconds=10)
        factory.most = 0
        lanes.config = type("C", (), {"max_warm_lanes": 3})()
        many = await flow_run(h)(ctx, name="any.social.read", accounts=LANES, params={"caption": "x"},
                                 wait_seconds=10)
    finally:
        await h.runner.stop()
    assert one["status"] == many["status"] == "succeeded_unverified"
    assert one["parallel"] == 1 and many["parallel"] == 3
    assert factory.most == 3  # side by side up to the warm cap
    with pytest.raises(InvalidRequest, match="parallel"):
        await flow_run(h)(ctx, name="any.social.read", accounts=LANES, parallel=0)


async def test_parallel_one_never_overlaps(tmp_path):
    h, factory = harness(tmp_path, factory=PerLane(LANES, hold_s=0.1), max_concurrent=3)
    h.save(read_flow())
    await h.runner.start()
    try:
        out = await flow_run(h)(FakeCtx(h.runtime), name="any.social.read", accounts=LANES, parallel=1,
                                wait_seconds=10)
    finally:
        await h.runner.stop()
    assert out["status"] == "succeeded_unverified" and factory.most == 1


async def test_each_account_asks_its_own_approval_and_a_cancel_stops_them_all(tmp_path):
    approvals = FakeApprovals()
    h, _ = harness(tmp_path, services={"approvals": approvals})
    h.save(any_post())
    ctx = FakeCtx(h.runtime, policy=FakePolicy(approvals))
    out = await flow_run(h)(ctx, name="any.social.post", accounts=LANES, per_account=captions(3), wait_seconds=0)
    assert out["status"] == "waiting" and len({a["approval_id"] for a in out["accounts"]}) == 3
    cancel = next(s for s in tool_specs(h.runtime) if s.name == "run_cancel").handler
    done = await cancel(ctx, id=out["id"])
    assert done["status"] == "cancelled" and {a["status"] for a in done["accounts"]} == {"cancelled"}


async def test_retries_get_the_same_fanout(tmp_path):
    approvals = FakeApprovals()
    h, _ = harness(tmp_path, services={"approvals": approvals})
    h.save(any_post())
    ctx = FakeCtx(h.runtime, policy=FakePolicy(approvals))
    args = {"name": "any.social.post", "accounts": LANES, "per_account": captions(3),
            "wait_seconds": 0}
    keyed = await flow_run(h)(ctx, idempotency_key="k1", **args)
    again = await flow_run(h)(ctx, idempotency_key="k1", **args)
    assert again["duplicate"] and again["id"] == keyed["id"]
    with pytest.raises(InvalidRequest, match="another fan-out"):
        await flow_run(h)(ctx, idempotency_key="k1", **{**args, "accounts": LANES[:2],
                                                         "per_account": captions(2)})
    assert {r.idempotency_key for r in h.store.list_runs()} == {f"k1/{lane}" for lane in LANES}


async def test_a_refused_account_is_recorded_and_the_others_go_on(tmp_path):
    h, _factory = harness(tmp_path)
    h.save(any_post())

    class Paced(FakeCtx):
        async def authorize(self, effect, *, lane_id=None, **kw):
            if lane_id == "biz-b/social":
                raise PolicyDenied("biz-b/social may next post at 14:00 (lane time)")
            return await super().authorize(effect, lane_id=lane_id, **kw)

    ctx = Paced(h.runtime)
    await h.runner.start()
    try:
        out = await flow_run(h)(ctx, name="any.social.post", accounts=LANES, per_account=captions(3), wait_seconds=10)
    finally:
        await h.runner.stop()
    by = {a["on"]: a for a in out["accounts"]}
    assert by["biz-b/social"]["status"] == "refused" and "14:00" in by["biz-b/social"]["error"]["message"]
    assert by["biz-a/social"]["status"] == by["biz-c/social"]["status"] == "succeeded_verified"
    assert out["status"] == "partial"


async def test_accounts_outside_the_grant_are_never_named_back(tmp_path):
    h, _ = harness(tmp_path)
    h.save(read_flow())

    class OnlyA(FakeCtx):
        def can_access_lane(self, lane_id):
            return lane_id.startswith("biz-a/")

    owner = FakeCtx(h.runtime)
    out = await flow_run(h)(owner, name="any.social.read", accounts=LANES, wait_seconds=0)
    status = next(s for s in tool_specs(h.runtime) if s.name == "run_status").handler
    a = await status(OnlyA(h.runtime), id=out["id"])
    assert [x["on"] for x in a["accounts"]] == ["biz-a/social"] and a["hidden"] == 2

    class NoOne(FakeCtx):
        def can_access_lane(self, lane_id):
            return False

    with pytest.raises(NotFound):
        await status(NoOne(h.runtime), id=out["id"])
    with pytest.raises(PolicyDenied, match="does not reach"):
        await flow_run(h)(OnlyA(h.runtime), name="any.social.read", accounts=LANES)


async def test_what_a_fanout_takes(tmp_path):
    h, _ = harness(tmp_path)
    h.save(read_flow())
    h.save(post_flow())  # bound to one browser
    ctx = FakeCtx(h.runtime)
    run = flow_run(h)
    with pytest.raises(InvalidRequest, match="at most 10"):
        await run(ctx, name="any.social.read", accounts=[f"biz-{i}/social" for i in range(11)])
    with pytest.raises(InvalidRequest, match="bound to one browser"):
        await run(ctx, name="biz-a.social.post", accounts=LANES)
    with pytest.raises(InvalidRequest, match="not both"):
        await run(ctx, name="any.social.read", accounts=LANES, on="biz-a/social")
    with pytest.raises(InvalidRequest, match="not one of the accounts"):
        await run(ctx, name="any.social.read", accounts=LANES[:1], per_account={"biz-z/social": {}})
    with pytest.raises(InvalidRequest, match="go with accounts"):
        await run(ctx, name="any.social.read", on="biz-a/social", parallel=2)
    with pytest.raises(InvalidRequest, match="does not match"):
        await run(ctx, name="any.social.read", accounts=["biz-a/blog"])
    with pytest.raises(InvalidRequest, match="no browser on this node matches"):
        await run(ctx, name="any.social.read", accounts="*/blog")
    assert h.store.list_runs() == []


async def test_the_typed_tool_of_a_pattern_flow_fans_out(tmp_path):
    h, factory = harness(tmp_path)
    h.save(read_flow())
    tool = next(s for s in tool_specs(h.runtime) if s.name == "flow_any_social_read")
    schema = tool.handler.__openajar_input_schema__
    assert "on" not in schema["required"] and {"accounts", "per_account", "parallel"} <= set(schema["properties"])
    await h.runner.start()
    try:
        out = await tool.handler(FakeCtx(h.runtime), accounts=LANES[:2], wait_seconds=10)
        with pytest.raises(InvalidRequest, match="pass on"):
            await tool.handler(FakeCtx(h.runtime))
    finally:
        await h.runner.stop()
    assert out["kind"] == "fanout" and out["status"] == "succeeded_unverified"
    assert sorted(factory.entered) == LANES[:2]


async def test_status_of_children():
    def run(status):
        return type("R", (), {"status": status})()

    v, u, f, c = (RunStatus.SUCCEEDED_VERIFIED, RunStatus.SUCCEEDED_UNVERIFIED, RunStatus.FAILED,
                  RunStatus.CANCELLED)
    assert fanout.status_of([run(v), run(v)], 0) == "succeeded_verified"
    assert fanout.status_of([run(v), run(u)], 0) == "succeeded_unverified"
    assert fanout.status_of([run(v), run(f)], 0) == "partial"
    assert fanout.status_of([run(v)], 1) == "partial"
    assert fanout.status_of([run(f), run(c)], 0) == "failed"
    assert fanout.status_of([run(c), run(c)], 0) == "cancelled"
    assert fanout.status_of([run(v), run(RunStatus.QUEUED)], 0) == "running"
    assert fanout.status_of([run(v), run(RunStatus.WAITING_APPROVAL)], 0) == "waiting"
