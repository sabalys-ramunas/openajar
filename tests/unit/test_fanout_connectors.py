"""A connector operation for several surfaces (openajar.runner.fanout through the `<site>_<op>` tools):
one run per surface, each acting as its own account through its own binding."""

from __future__ import annotations

from contextlib import asynccontextmanager

import pytest
from connector_samples import SITES, bind, commit_op, connector, connector_site, live

from openajar.core.errors import InvalidRequest
from openajar.runner.connectors.compile import compile_connector
from openajar.runner.connectors.service import ConnectorService
from openajar.runner.fakes import OWNER, FakeCtx, FakeDriver, FakeLanes, FakeNotifier, Harness
from openajar.runner.same_content import SameContent
from openajar.runner.tools import tool_specs

SURFACES = ["biz-a/social", "biz-b/social"]


def setup(tmp_path):
    sites = {s: connector_site(account=s.split("/")[0]) for s in SURFACES}
    drivers = {s: FakeDriver(site) for s, site in sites.items()}
    for d in drivers.values():
        live(d)

    def factory(lane_id):
        @asynccontextmanager
        async def cm():
            drivers[lane_id].lane = lane_id
            yield drivers[lane_id]

        return cm()

    files = type("Files", (), {"inbox_dir": lambda self, lane: tmp_path / "lanes" / lane / "files" / "inbox"})()
    for s in SURFACES:
        inbox = files.inbox_dir(s)
        inbox.mkdir(parents=True)
        (inbox / f"{s[4]}.jpg").write_bytes(f"photo of {s}".encode())
        (inbox / "sale.jpg").write_bytes(b"one sale banner for everyone")
    h = Harness(tmp_path, services={"lanes": FakeLanes(SURFACES), "notifier": FakeNotifier(), "files": files},
                factory=factory, dispatch_interval_s=0.02)
    doc = connector({"post_photo": commit_op()})
    ConnectorService(h.flows, sites=SITES).install(compile_connector(doc, sites=SITES), by=OWNER)
    for s in SURFACES:
        ws = s.split("/")[0]
        bind(h, id=s, lane=s, acts_as={"kind": "account", "user_id": ws})
    return h, sites


async def test_one_call_posts_as_each_surface_with_its_own_words(tmp_path):
    h, sites = setup(tmp_path)
    tool = next(s for s in tool_specs(h.runtime) if s.name == "social_post_photo")
    per = {"biz-a/social": {"caption": "A's autumn menu is out today", "image": "a.jpg"},
           "biz-b/social": {"caption": "B opens a second shop in Kaunas", "image": "b.jpg"}}
    await h.runner.start()
    try:
        out = await tool.handler(FakeCtx(h.runtime), accounts=SURFACES, per_account=per, wait_seconds=10)
    finally:
        await h.runner.stop()
    assert out["kind"] == "fanout" and out["status"] == "succeeded_verified", [a.get("error") for a in out["accounts"]]
    for s in SURFACES:
        assert [p["caption"] for p in sites[s].state["posts"]] == [per[s]["caption"]]
    runs = [h.runner.get(a["id"]) for a in out["accounts"]]
    assert [r.surface for r in runs] == SURFACES and all(r.parent == out["id"] for r in runs)
    assert [r.params["acts_as_id"] for r in runs] == ["biz-a", "biz-b"]  # each acts as itself


async def test_the_same_post_on_two_surfaces_is_refused(tmp_path):
    h, sites = setup(tmp_path)
    tool = next(s for s in tool_specs(h.runtime) if s.name == "social_post_photo")
    with pytest.raises(SameContent, match="reads as coordinated"):
        await tool.handler(FakeCtx(h.runtime), accounts=SURFACES,
                           caption="Black Friday: everything 30% off", image="sale.jpg")
    with pytest.raises(InvalidRequest, match="not both"):
        await tool.handler(FakeCtx(h.runtime), accounts=SURFACES, on="biz-a/social", caption="x", image="y")
    with pytest.raises(InvalidRequest, match="pass on"):
        await tool.handler(FakeCtx(h.runtime), caption="x", image="y")
    assert h.store.list_runs() == [] and all(s.state["posts"] == [] for s in sites.values())
