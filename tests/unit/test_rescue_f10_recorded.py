"""The real-agent matrix's f10_renamed_after_recording (Haiku and Sonnet): an agent records a posting routine, the
site renames Post to Publish before the first run, and the rescue of the agent's own recorded flow was refused
("relocate does not fit step 2 (click): this step takes dismiss, insert"). Review R5's rule refused a relocate of a
step whose own readback reads its target, and the agents gave Post such a readback. Since round 6 the relocate goes,
and D7.2 decides what that readback proves (test_rescue_review_proof holds R5's attack). Offline, on a Brightside-
like site: a nav link New post, a composer whose commit is `commit`, and a feed that shows the newest post."""

from __future__ import annotations

from rescue_support import ctx_for, harness, new_approvals
from test_rescue_withdraw_and_pay import settle

from openajar.core.models import RunStatus
from openajar.runner.fakes import El, FakeSite
from openajar.runner.rescue.tools import run_rescue

BASE = "https://brightside.example"
LANE = "acme/brightside"
TEXT = "Closed on 24 December."


def brightside() -> FakeSite:
    site = FakeSite()
    site.refs = True
    site.state = {"posts": [], "commit": "Post", "sent_label": False}

    def home(s, d):
        return El("document", "Brightside").add(El("navigation", "").add(El("link", "New post", on_click=lambda *_: f"{BASE}/compose")),
                                                El("main", "Home"))

    def compose(s, d):
        def post(s, el, d):
            s.state["posts"].append(d.values.get("what_s_new", ""))
            return None if s.state["sent_label"] else f"{BASE}/feed"

        main = El("main", "").add(El("textbox", "What's new?", key="what_s_new"))
        sent = s.state["sent_label"] and s.state["posts"]  # a composer whose button then shows what it sent
        main.add(El("button", s.state["commit"], key="commit", on_click=post,
                    text=f"Sent: {s.state['posts'][-1]}" if sent else ""))
        return El("document", "New post").add(El("navigation", "").add(El("link", "New post")), main)

    def feed(s, d):
        main = El("main", "Feed")
        if s.state["posts"]:
            main.add(El("article", "Latest post", text=s.state["posts"][-1]))
        return El("document", "Feed").add(main)

    site.route(f"{BASE}/", home)
    site.route(f"{BASE}/compose", compose)
    site.route(f"{BASE}/feed", feed)
    return site


def recorded(h, readback: dict | None, *, extra: list | None = None) -> dict:
    """The draft the recorder makes of what the agent did (open, New post, type), with the Post click the agent
    added to it, as both agents saved it: writes true, and `readback` on it."""
    own = {"match": "exact", "own": True}
    events = [
        {"action": "navigate", "url": f"{BASE}/"},
        {"action": "click", "locator": {"role": "link", "name": "New post", "within": {"role": "navigation", **own}, **own}},
        {"action": "type", "text": "RECORDING_PLACEHOLDER", "state_after": {"value": "RECORDING_PLACEHOLDER"},
         "locator": {"role": "textbox", "name": "What's new?", "within": {"role": "main", **own}, **own}},
    ]
    draft, _ = h.flows.recorder.build(events, lane=LANE, flow_id="acme.brightside.post-update", effect="commit")
    post = {"type": "click", "writes": True,
            "locator": {"role": "button", "name": "Post", "within": {"role": "main", **own}, **own}}
    if readback is not None:
        post["readback"] = readback
    draft["steps"] = [*draft["steps"], post, *(extra or [])]
    draft["domain"] = "brightside.example"
    return draft


def node(tmp_path):
    from openajar.core.config import NodeConfig
    from openajar.runner.fakes import FakeNotifier

    return harness(tmp_path, site=brightside(), approvals=new_approvals(),
                   services={"config": NodeConfig(home=tmp_path / "home"), "notifier": FakeNotifier()})


AGENT = {"kind": "agent", "id": "claude-code", "via": "mcp"}


def saved_before_the_rule(h, definition):
    """The agents' flow as they saved it, before flow_save refused a click's readback that looks for the flow's typed
    text on the button (flowdoc.check_own_target_readbacks, flows/universal): put in the store directly, since an
    older version still loads and runs, and a new save of it is refused."""
    import pytest

    from openajar.core.errors import InvalidRequest
    from openajar.runner.flowdoc import FlowVersion

    with pytest.raises(InvalidRequest, match="a button never holds the text it posts"):
        h.flows.save(definition, by=AGENT)
    defn = h.flows.parse(definition)
    h.store.put_flow(FlowVersion(definition=defn, version=defn.content_hash(), created_by=AGENT["id"], saved_by=AGENT))
    return h.flows.get(defn.id)


async def _renamed_and_stopped(h, definition, *, before_the_rule: bool = False):
    from openajar.runner.flows import lint

    fv = saved_before_the_rule(h, definition) if before_the_rule else h.flows.save(definition, by=AGENT)[0]
    warnings = lint(fv.definition, effect=fv.effect)  # what flow_save answers under `warnings`
    h.site.state["commit"] = "Publish"  # renamed between recording and running
    param = next(iter(definition["params"]["properties"]))
    run = await h.run(fv.id, {param: TEXT})
    post = str(next(i for i, st in enumerate(definition["steps"]) if st.get("writes")))
    assert run.status == RunStatus.WAITING_RESCUE and run.rescue["path"] == post, (run.status, run.error)
    brief = h.runner.describe(run)["rescue"]
    assert "relocate" in brief["fixes"], brief["fixes"]  # was: this step takes dismiss, insert
    return fv, warnings, run, brief, param


async def test_f10_the_agents_own_flow_is_relocated_and_posts_once(tmp_path):
    """The flow as both agents saved it: Post's readback reads the button itself ("text contains ${text}", no
    locator). The relocate now goes and posts once; that readback finds no button on the feed the click led to, as on
    the agents' own hand-fixed rerun, so the run is partial. flow_save's lint says why, and a new save of it is
    refused (saved_before_the_rule)."""
    h = node(tmp_path)
    draft = recorded(h, None)
    param = next(iter(draft["params"]["properties"]))
    draft["steps"][-1]["readback"] = {"condition": {"kind": "text", "contains": "${" + param + "}"}}
    _, warnings, run, brief, _ = await _renamed_and_stopped(h, draft, before_the_rule=True)
    assert any("reads the clicked element itself" in w for w in warnings), warnings
    ref = next(c["ref"] for c in brief["candidates"] if "Publish" in c["text"])
    out = await run_rescue(ctx_for(h), id=run.id, kind="relocate", ref=ref, wait_seconds=0)
    await h.runner.run_until_idle()
    done = h.runner.get(run.id)
    assert "refused" not in out and h.site.state["posts"] == [TEXT], (out.get("refused"), h.site.state["posts"])
    assert done.status == RunStatus.PARTIAL and done.error["code"] == "readback_failed", (done.status, done.error)


async def test_f10_a_recorded_flow_renamed_is_rescued_by_relocate_posts_once_verified_and_repaired(tmp_path):
    """The same recorded flow with the readback flow_save's warning asks for (where the post shows, naming the run's
    text): rescued by relocate, one post, verified, its repair proven and saved, and the next run posts with no
    rescue."""
    h = node(tmp_path)
    draft = recorded(h, None)
    param = next(iter(draft["params"]["properties"]))
    draft["steps"].append({"type": "readback", "url": f"{BASE}/feed", "locator": {
        "role": "article", "name": "Latest post", "within": {"role": "main"}},
        "condition": {"kind": "text", "contains": "${" + param + "}"}})
    fv, warnings, run, brief, _ = await _renamed_and_stopped(h, draft)
    assert not any("itself" in w for w in warnings), warnings
    ref = next(c["ref"] for c in brief["candidates"] if "Publish" in c["text"])
    await run_rescue(ctx_for(h), id=run.id, kind="relocate", ref=ref, wait_seconds=0)
    await h.runner.run_until_idle()
    done = h.runner.get(run.id)
    assert done.status == RunStatus.SUCCEEDED_VERIFIED and done.proof.get("own"), (done.status, done.error)
    assert h.site.state["posts"] == [TEXT]
    await settle()
    (repair,) = h.runtime.require("repairs").list(flow=fv.id)
    assert repair["state"] == "accepted", repair["state"]  # proven by the run's own proof, saved as a version
    h.site.state["posts"] = []
    again = await h.run(fv.id, {param: "Open again on 2 January."})
    assert again.status == RunStatus.SUCCEEDED_VERIFIED and not again.patch and h.site.state["posts"] == [
        "Open again on 2 January."], (again.status, again.error)


async def test_a_step_whose_own_readback_names_the_runs_text_proves_its_relocate(tmp_path):
    """The positive side of the rule that replaced R5's: a composer whose button shows what it sent; the readback
    reads the relocated button itself, did not hold before it acted, and names the run's text, so it is the run's own
    proof."""
    h = node(tmp_path)
    h.site.state["sent_label"] = True
    draft = recorded(h, None)
    param = next(iter(draft["params"]["properties"]))
    draft["steps"][-1]["readback"] = {"condition": {"kind": "text", "contains": "${" + param + "}"}}
    _, _, run, brief, _ = await _renamed_and_stopped(h, draft, before_the_rule=True)
    ref = next(c["ref"] for c in brief["candidates"] if "Publish" in c["text"])
    await run_rescue(ctx_for(h), id=run.id, kind="relocate", ref=ref, wait_seconds=0)
    await h.runner.run_until_idle()
    done = h.runner.get(run.id)
    assert done.status == RunStatus.SUCCEEDED_VERIFIED and done.proof.get("own") and h.site.state["posts"] == [TEXT], (
        done.status, done.error, h.site.state["posts"])


async def test_a_proven_repair_of_a_version_saved_before_the_rule_stays_open_and_the_head_is_unchanged(tmp_path):
    """Merge review (integrate/0.9-all): flow_save now refuses a click's readback that looks for the typed text on the
    button itself (flowdoc.check_own_target_readbacks), at save only, so an older version holding one still runs. Its
    repair, proven by the run's own proof, would be a new version holding the same readback: the node's accept is
    refused at save, and the repair stays open (proven, never accepted). Nothing else changes: the run that proved it
    posted once and is verified, and no version with the refused readback is saved."""
    h = node(tmp_path)
    h.site.state["sent_label"] = True
    draft = recorded(h, None)
    param = next(iter(draft["params"]["properties"]))
    draft["steps"][-1]["readback"] = {"condition": {"kind": "text", "contains": "${" + param + "}"}}
    fv, _, run, brief, _ = await _renamed_and_stopped(h, draft, before_the_rule=True)
    ref = next(c["ref"] for c in brief["candidates"] if "Publish" in c["text"])
    await run_rescue(ctx_for(h), id=run.id, kind="relocate", ref=ref, wait_seconds=0)
    await h.runner.run_until_idle()
    done = h.runner.get(run.id)
    assert done.status == RunStatus.SUCCEEDED_VERIFIED and done.proof.get("own") and h.site.state["posts"] == [TEXT]
    await settle()
    (repair,) = h.runtime.require("repairs").list(flow=fv.id)
    assert repair["state"] == "proven", repair["state"]  # open: the node's accept was refused at save
    assert h.runtime.require("flows").get(fv.id).version == fv.version  # no new version holds the readback
