"""run_trail (docs/design/rescue.md 10, openajar.runner.trail): what happened in a run, step by step, in a
few lines and no screenshot; the page's changes only for a run that asked to keep them."""

from __future__ import annotations

from rescue_support import ctx_for, harness, owner_flow, read_flow

from openajar.core.models import RunStatus
from openajar.runner.trail import TRAIL_LINES, delta, run_trail

TOPIC = {"topic": "autumn"}


class Counting:
    def __init__(self, h):
        self.n = 0
        h.driver.hooks.append(self)

    def __call__(self, op, target, d):
        if op == "outline":
            self.n += 1


def test_delta_keeps_page_order_leaves_refs_out_and_caps_the_lines():
    before = '- main "Feed" [ref=e1]:\n  - article "Story 0" [ref=e2]\n  - button "Load more" [ref=e3]'
    after = '- main "Feed" [ref=e7]:\n  - article "Story 0" [ref=e8]\n  - article "Story 1" [ref=e9]\n' \
            '  - button "Load more" [ref=e10]'
    assert delta(before, after) == {"added": ['  - article "Story 1"'], "removed": []}
    many = "\n".join(f"- item {i}" for i in range(30))
    out = delta("- old a\n- old b", many)
    assert len(out["added"]) + len(out["removed"]) == TRAIL_LINES and out["more"] == 32 - TRAIL_LINES
    assert out["removed"] and out["added"][0] == "- item 0"


async def test_a_run_without_trail_reads_no_outline_and_still_says_what_each_step_did(tmp_path):
    h = harness(tmp_path)
    reads = Counting(h)
    fv = owner_flow(h, read_flow())
    run = await h.run(fv.id, TOPIC)
    assert run.status == RunStatus.SUCCEEDED_VERIFIED and reads.n == 0
    assert not [p for p in h.store.step_states(run.id) if p.startswith("trail.")]
    out = await run_trail(ctx_for(h), id=run.id)
    assert [r["step"] for r in out["steps"]] == ["0", "1", "2"] and out["kept_changes"] is False
    first = out["steps"][0]
    assert first["action"] == "navigate" and first["url"] == "https://site.example/feed" and "ms" in first
    assert all("changes" not in r for r in out["steps"]) and "untrusted" not in out


async def test_with_trail_each_step_says_what_it_changed_scrubbed_and_untrusted(tmp_path):
    h = harness(tmp_path)
    reads = Counting(h)
    fv = owner_flow(h, read_flow())
    h.site.state["note"] = "news about autumn"  # the hidden param's value is on the page
    run = h.runner.submit(flow_id=fv.id, params=TOPIC, authorized=True, trail=True)[0]
    await h.runner.run_until_idle()
    assert h.runner.get(run.id).status == RunStatus.SUCCEEDED_VERIFIED
    assert reads.n == 4  # one before the first step, one after each of the three
    ctx = ctx_for(h)
    out = await run_trail(ctx, id=run.id)
    rows = {r["step"]: r for r in out["steps"]}
    assert any("Story 1" in line for line in rows["1"]["changes"]["added"]), rows["1"]
    shown = str(out)
    assert "autumn" not in shown and "${topic}" in shown
    assert out["untrusted"] == ["steps[].changes"] and ctx.labels and ctx.labels[0]["source"] == "run_trail"
    part = await run_trail(ctx, id=run.id, from_step="1", to_step="1")
    assert [r["step"] for r in part["steps"]] == ["1"]


async def test_the_trail_shows_an_alternate_and_an_interruption(tmp_path):
    h = harness(tmp_path)
    definition = read_flow(effect="commit", interruptions=[{
        "name": "cookie banner", "when": {"role": "dialog", "name": "Cookies"},
        "steps": [{"type": "click", "locator": {"role": "button", "name": "Reject all"}}]}])
    definition["steps"][1]["alternates"] = [{"role": "button", "name": "Show more", "within": {"role": "main"}}]
    fv = owner_flow(h, definition)
    h.site.state.update(popup=True, button="Show more")
    run = await h.run(fv.id, TOPIC)
    assert run.status == RunStatus.SUCCEEDED_VERIFIED, run.error
    rows = {r["step"]: r for r in (await run_trail(ctx_for(h), id=run.id))["steps"]}
    assert rows["1"]["matched"] == 1 and rows["1"]["interruptions"] == ["cookie banner"]
    assert rows["1.int0.0"]["interruption"] == "cookie banner" and rows["1.int0.0"]["action"] == "click"


async def test_flow_run_takes_the_switch(tmp_path):
    from openajar.runner.tools import flow_run

    h = harness(tmp_path)
    fv = owner_flow(h, read_flow())
    out = await flow_run(ctx_for(h), name=fv.id, params=TOPIC, trail=True, wait_seconds=0)
    await h.runner.run_until_idle()
    assert h.runner.get(out["id"]).trail is True
    assert [p for p in h.store.step_states(out["id"]) if p.startswith("trail.")]
