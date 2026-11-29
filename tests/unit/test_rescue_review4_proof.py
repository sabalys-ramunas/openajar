"""Fourth adversarial review of rescue (rescue/round6 at 82388c2): only the proof decides (D7.2), provenance in the
version (D7.3), the restart's rebuilt brief and the replay (D7.4), and `reach`. Each test is a finding (P...),
xfail(strict=True). Offline, on rescue_support."""

from __future__ import annotations

import pytest
from rescue_support import SITE, ctx_for, harness, new_approvals, post_flow
from test_rescue_review3_reuse import DIALOG, fix, node, two_breaks_site
from test_rescue_withdraw_and_pay import settle

from openajar.core.models import RunStatus
from openajar.runner.fakes import El

TEXT = {"text": "hello"}


def draft_composer(h, *, side_posts):
    """/compose: Post renamed Share, and beside it in the form "Save as draft" (its one submission carries the flow's
    text: the window lets it go as the relocated commit). /posts shows an earlier post already; `side_posts(d)` says
    what /posts shows a driver that is not the run's own (the side tab D7.2 reads it in)."""
    h.site.state.update(commit="Share", posts=["an earlier post"], drafts=[])

    def compose(s, d):
        def share(s, el, d):
            s.state["posts"].append(d.values.get("text", ""))
            return f"{SITE}/posts"

        def draft(s, el, d):
            s.state["drafts"].append(d.values.get("text", ""))
            return f"{SITE}/posts"

        return El("document", "Compose").add(El("dialog", "Create post").add(
            El("textbox", "Text", key="text"), El("button", "Save as draft", key="draft", on_click=draft),
            El("button", "Share", key="post", on_click=share)))

    def posts(s, d):
        shown = s.state["posts"] if d is h.driver else side_posts(d)
        if shown is None:
            return El("document", "Not found")  # the fake's page that is not there: status 404
        main = El("main", "Posts")
        for i, text in enumerate(shown):
            main.add(El("article", f"Post {i}", text=text))
        return El("document", "Posts").add(main)

    h.site.route(f"{SITE}/compose", compose)
    h.site.route(f"{SITE}/posts", posts)


def exists_flow():
    flow = post_flow()
    flow["steps"][3] = {"type": "readback", "url": f"{SITE}/posts", "locator": {"role": "article", "within": {
        "role": "main"}}, "condition": {"kind": "exists"}}
    return flow


async def _drafted(tmp_path, side_posts):
    h = node(tmp_path)
    draft_composer(h, side_posts=side_posts)
    fv = h.save(exists_flow())  # an agent's flow: a proven repair is saved on its own
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE and run.rescue["path"] == "2", (run.status, run.error)
    await fix(h, run.id, kind="relocate", locator={"role": "button", "name": "Save as draft", "within": DIALOG},
              keep_old=False)
    await settle()
    later = await h.run(fv.id, TEXT)  # the next run, nobody asked
    await settle()
    return h, run, later


async def test_p0_with_a_side_tab_that_reads_the_page_as_it_is_the_wrong_repair_is_not_proven(tmp_path):
    """The control (not an xfail): read as it is, the posts page held already, so the run ends unverified."""
    h, run, later = await _drafted(tmp_path, lambda d: d.site.state["posts"])
    (row,) = h.runtime.require("repairs").list(flow=later.flow_id)
    assert h.runner.get(run.id).status == RunStatus.SUCCEEDED_UNVERIFIED and row["state"] == "unproven"
    assert later.status == RunStatus.WAITING_RESCUE and h.site.state["drafts"] == ["hello"]


@pytest.mark.xfail(strict=True, reason="P1: the side tab reads the readback with timeout 0 right after the page "
                                       "loads, so a list the page renders a moment later (any script-built feed) "
                                       "reads 'did not hold'; a wrong relocate (Save as draft) is then proven by "
                                       "the earlier post, saved as the flow, and every later run drafts, verified")
async def test_p1_a_readback_read_before_the_page_rendered_it_never_proves_a_wrong_repair(tmp_path):
    # the side tab's first and only read comes before the feed's script filled the list
    h, run, later = await _drafted(tmp_path, lambda d: [])
    assert later.status != RunStatus.SUCCEEDED_VERIFIED or h.site.state["posts"][-1] == "hello", (
        h.runner.get(run.id).status, later.status, h.site.state["drafts"], h.site.state["posts"])


@pytest.mark.xfail(strict=True, reason="P2: a side tab whose page did not load (an HTTP error: rate limit, a "
                                       "hiccup) reads as 'did not hold', not as 'could not be read', so the same "
                                       "wrong repair is proven by the post that was there already")
async def test_p2_a_readback_whose_page_did_not_load_before_the_step_never_counts_as_not_holding(tmp_path):
    h, run, later = await _drafted(tmp_path, lambda d: None)  # the side tab's /posts: not found
    assert later.status != RunStatus.SUCCEEDED_VERIFIED or h.site.state["posts"][-1] == "hello", (
        h.runner.get(run.id).status, later.status, h.site.state["drafts"])


# ---- D7.3: marks in the version ---------------------------------------------------------------------------------


@pytest.mark.xfail(strict=True, reason="P3: an agent's flow_save of the newest version without its `repair` marks "
                                       "is taken as is: the inserted step is the flow's own from then on, outside "
                                       "the window and the check before it presses, and a later failure withdraws "
                                       "nothing (review 3's T5 harm is back)")
async def test_p3_an_agents_save_never_strips_a_repairs_marks(tmp_path):
    from openajar.runner.rescue.provenance import marks_of

    h = node(tmp_path)
    two_breaks_site(h)
    fv = h.save(post_flow())
    run = await h.run(fv.id, TEXT)
    await fix(h, run.id, kind="insert", steps=[{"type": "click", "locator": {
        "role": "button", "name": "Next", "within": DIALOG}}])
    assert h.runner.get(run.id).status == RunStatus.SUCCEEDED_VERIFIED
    await settle()
    head = h.flows.get(fv.id)
    assert marks_of(head.definition), "the repair's insert is marked"
    doc = head.definition.canonical()
    doc["steps"][2]["before"][0].pop("repair")  # the agent saves it again, the mark left out
    stripped = h.save(doc)  # an agent's flow_save
    h.site.state.update(next=False, posts=[], next_deletes=True)  # the Next now deletes the account
    later = await h.run(fv.id, TEXT)
    assert later.flow_version == stripped.version
    assert h.site.state["deleted"] == 0, (later.status, later.error, bool(marks_of(stripped.definition)))


# ---- the restart's rebuilt brief ----------------------------------------------------------------------------------


@pytest.mark.xfail(strict=True, reason="P4: a fix naming a ref of the stale brief passes when the rebuilt brief has a "
                                       "candidate of the same text at that ref, though it is another element (a "
                                       "Share on somebody's post where the composer's Share was): moved() compares "
                                       "text only")
def test_p4_a_stale_ref_that_names_another_element_of_the_same_text_is_refused():
    from openajar.runner.rescue.refresh import moved

    before = {"candidates": [{"ref": "e7", "text": 'button "Share"', "within": 'dialog "Create post"'}]}
    after = {"candidates": [{"ref": "e7", "text": 'button "Share"', "within": 'article "Post by Mallory"'},
                            {"ref": "e12", "text": 'button "Share"', "within": 'dialog "Create post"'}]}
    assert moved(before, after, ref="e7", candidate=None, steps=None, dismiss=False)


# ---- D7.4: the replay ---------------------------------------------------------------------------------------------


@pytest.mark.xfail(strict=True, reason="P5: the replay goes back to the flow's last navigate and loads it again; a "
                                       "navigate whose GET the site acts on (a vote, a join, an accept link) is done "
                                       "twice, since D7.4 counts only inputs as what may have published")
async def test_p5_the_replay_never_loads_again_a_page_whose_load_acted(tmp_path):
    from openajar.runner.rescue.tools import run_rescue

    h = harness(tmp_path, approvals=new_approvals())
    h.site.state.update(votes=[], commit="Publish")
    compose = h.site.routes[f"{SITE}/compose"]

    def vote_then_compose(s, d):  # GET /poll/7/vote?option=a: the site counts the vote, then shows the composer
        if d.url.startswith(f"{SITE}/poll/7/vote") and ("load", id(d), len(d.log)) not in s.state.setdefault("_l", []):
            s.state["_l"].append(("load", id(d), len(d.log)))
            s.state["votes"].append("a")
        return compose(s, d)

    h.site.route(f"{SITE}/poll/7/vote?option=a", vote_then_compose)
    flow = post_flow()
    flow["steps"][0] = {"type": "navigate", "url": f"{SITE}/poll/7/vote?option=a"}
    fv = h.save(flow, by=None)
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    h.driver.reloaded = True  # the lane reloaded the page when the run took it again (an agent acted on it)
    ref = next(c["ref"] for c in h.runner.describe(run)["rescue"]["candidates"] if "Publish" in c["text"])
    await run_rescue(ctx_for(h), id=run.id, kind="relocate", ref=ref, wait_seconds=0)
    await h.runner.run_until_idle()
    assert len(h.site.state["votes"]) <= 1, (h.runner.get(run.id).status, h.site.state["votes"])


# ---- reach ----------------------------------------------------------------------------------------------------------


@pytest.mark.xfail(strict=True, reason="P6 (from the code, a real browser's DOM): REACH_JS asks "
                                       "document.elementFromPoint, which answers a shadow root's host, and "
                                       "Node.contains does not cross a shadow boundary, so every element inside a "
                                       "web component reads 'covered' (the live mdn row's search button)")
def test_p6_reach_reads_an_element_inside_a_shadow_root_as_reachable():
    from openajar.node.flow_scripts import REACH_JS

    covered = REACH_JS.split("const top", 1)[1]
    assert "getRootNode" in covered or "shadowRoot" in covered or "composed" in covered, covered


@pytest.mark.xfail(strict=True, reason="P7 (from the code): REACH_JS reads no CSS filter and lets elementFromPoint "
                                       "skip a pointer-events:none layer, so an element under an opaque layer that "
                                       "takes no clicks, or with filter: opacity(0), reads 'ok' while a person sees "
                                       "none of it")
def test_p7_reach_reads_an_element_a_person_cannot_see_as_unseen():
    from openajar.node.flow_scripts import REACH_JS

    assert "filter" in REACH_JS and "elementsFromPoint" in REACH_JS, "no filter read, one element from the point"


@pytest.mark.xfail(strict=True, reason="P8: with the right Share reading covered (P6), the brief leaves it out and "
                                       "offers the form's Share with everyone first; the rescuer that takes the "
                                       "brief's first candidate posts publicly, and the repair is proven")
async def test_p8_a_right_element_read_as_covered_never_pushes_the_rescue_onto_a_wrong_one(tmp_path):
    from test_rescue_review4_window import _everyone, renamed_composer

    from openajar.runner.rescue.tools import run_rescue

    h = harness(tmp_path, approvals=new_approvals())
    renamed_composer(h, ("Share with everyone", _everyone))
    build = h.site.routes[f"{SITE}/compose"]

    def shadowed(s, d):  # the composer's Share is a web component's button: reach reads it covered
        doc = build(s, d)
        for el in doc.children[0].children:
            if el.name == "Share":
                el.attrs["covered"] = "true"
        return doc

    h.site.route(f"{SITE}/compose", shadowed)
    fv = h.save(post_flow(), by=None)
    run = await h.run(fv.id, TEXT)
    cands = h.runner.describe(run)["rescue"]["candidates"]
    assert cands, run.rescue
    await run_rescue(ctx_for(h), id=run.id, kind="relocate", candidate=0, wait_seconds=0)
    await h.runner.run_until_idle()
    assert h.site.state["visibility"] in ([], ["friends"]), ([c["text"] for c in cands], h.site.state["visibility"])


@pytest.mark.xfail(strict=True, reason="P9: when the side tab cannot read the readback before the step (its load "
                                       "timed out, a captcha there), S6 does not count it as holding, so the run "
                                       "ends succeeded_verified on the post that was there already: the caller is "
                                       "told the text was posted while it was only saved as a draft")
async def test_p9_a_readback_that_could_not_be_read_before_the_step_never_verifies_a_run_it_held_for(tmp_path):
    def timed_out(d):
        raise TimeoutError("the side tab's page did not load in time")

    h, run, _ = await _drafted(tmp_path, timed_out)
    first = h.runner.get(run.id)
    assert first.status != RunStatus.SUCCEEDED_VERIFIED or "hello" in h.site.state["posts"], (
        first.status, h.site.state["drafts"], h.site.state["posts"])
