"""Nothing of account A is visible to account B on one machine: the channels a unit test can prove (the
browser's own channels, with real browsers, are tests/node/test_many_accounts_node.py). Each account's
login fills only on its own lane, each account's run keeps its own params, journal and step state, each
lane has its own directories (profile, pin, files) and its own display, and a fan-out's view never names
an account outside the caller's grant."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from test_fanout import LANES, Lanes, PerLane, any_post, captions
from test_lanes import make
from test_vault_support import login_form

from openajar.core.models import LaneSpec
from openajar.runner.fakes import FakeCtx, Harness
from openajar.runner.tools import tool_specs
from openajar.vault.models import EntryKind, EntryMeta
from openajar.vault.policy import Reason, Sink, decide

NOW = datetime(2026, 11, 29, tzinfo=UTC)
ORIGIN = "https://www.instagram.com"


def entry(lane: str) -> EntryMeta:
    return EntryMeta(id=f"v_{lane[4]}", name=f"login {lane}", kind=EntryKind.PASSWORD, domain="instagram.com",
                     hosts=[], lanes=[lane], has_username=True, has_secret=True, has_totp=False,
                     created_at=NOW, updated_at=NOW)


@pytest.mark.parametrize("sink", [Sink.FORM_USERNAME, Sink.FORM_PASSWORD])
def test_each_accounts_login_fills_on_its_own_lane_only(sink):
    fields = login_form(ORIGIN)
    field = next(f for f in fields if f.locator == ("pass" if sink is Sink.FORM_PASSWORD else "user"))
    for owner in LANES:
        for lane in LANES:
            d = decide(entry(owner), lane_id=lane, sink=sink, url=f"{ORIGIN}/login", field=field, fields=fields)
            if lane == owner:
                assert d.allowed, (owner, lane, d.reason)
            else:
                assert not d.allowed and d.reason is Reason.LANE_NOT_BOUND, (owner, lane)


async def test_each_accounts_run_keeps_its_own_params_journal_and_state(tmp_path):
    h = Harness(tmp_path, factory=PerLane(LANES), services={"lanes": Lanes(LANES)}, dispatch_interval_s=0.02)
    h.save(any_post())
    ctx = FakeCtx(h.runtime)
    tools = {s.name: s.handler for s in tool_specs(h.runtime)}
    await h.runner.start()
    try:
        out = await tools["flow_run"](ctx, name="any.social.post", accounts=LANES, per_account=captions(3),
                                      wait_seconds=10)
    finally:
        await h.runner.stop()
    runs = {a["on"]: h.runner.get(a["id"]) for a in out["accounts"]}
    for lane, run in runs.items():
        others = [captions(3)[o]["caption"] for o in LANES if o != lane]
        assert run.params == captions(3)[lane]  # only its own params
        status = await tools["run_status"](ctx, id=run.id)
        text = repr(status) + repr(h.store.steps(run.id)) + repr(h.store.step_states(run.id))
        assert not any(o in text for o in others), lane  # nothing of another account in its journal
        assert status["lane"] == lane and status["parent"] == out["id"]
    # the parent keeps no output of any child: each result stays on its own run
    from openajar.runner.fanout import fanouts

    doc = fanouts(h.runner).get(out["id"])
    assert set(doc) >= {"children", "asked"} and "output" not in repr(doc["children"])


async def test_each_lane_has_its_own_directories_and_display(tmp_path):
    mgr, engine, _displays, _ = make(tmp_path, max_warm_lanes=3, self_check=False)
    for lane in LANES:
        await mgr.create(LaneSpec(id=lane))
        await mgr.open(lane)
    profiles = {mgr.config.profile_dir(lane) for lane in LANES}
    pins = {mgr.config.fingerprint_path(lane) for lane in LANES}
    files = {mgr.config.lane_dir(lane) / "files" for lane in LANES}
    assert len(profiles) == len(pins) == len(files) == 3
    for a in LANES:
        for b in LANES:
            if a != b:
                assert not mgr.config.lane_dir(a).is_relative_to(mgr.config.lane_dir(b))
    launched = {lane: (display, proxy) for lane, display, proxy in engine.launches}
    assert len({d for d, _ in launched.values()}) == 3  # one X display (screen, clipboard, windows) each
    assert len(engine.sessions) == 3 and len({s.pid for s in engine.sessions}) == 3  # one browser process each
