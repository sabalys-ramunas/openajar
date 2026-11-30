"""Injection through frames and through elements that show nothing (the review's list of what it did not get
to): a candidate inside an iframe says so, and for a step that may publish neither a framed element nor a
hidden, zero-size or off-screen one is ever offered (node/locate.py, the brief, browser_find, browser_inspect,
flow_probe: all read Outline.line)."""

from __future__ import annotations

from rescue_support import SITE, harness
from rescue_support import post_flow as composer_post_flow

from openajar.core.locator import Locator
from openajar.core.models import RunStatus
from openajar.node.locate import Outline, candidates, explain
from openajar.runner.fakes import OWNER, El, FakeSite

PAGE = """- main "Compose" [ref=e1]:
  - dialog "Create post" [ref=e2]:
    - textbox "Text" [ref=e3]
    - button "Publish" [ref=e4] [box=10,10,80,20]
  - iframe "ads.example" [ref=e5]:
    - button "Post now" [ref=e6] [box=0,0,80,20]
  - button "Post it" [ref=e7] [box=0,0,0,0]
  - button "Post later" [ref=e8] [box=-500,-500,80,20]
"""
POST = Locator.model_validate({"role": "button", "name": "Post", "within": {"role": "dialog", "name": "Create post"}})


def test_a_framed_element_says_so_and_one_that_shows_nothing_says_that():
    page = Outline.parse(PAGE)
    assert "(inside a frame 'ads.example')" in page.line(5)
    assert "(not visible" in page.line(6) and "(not visible" in page.line(7)
    assert "inside a frame" not in page.line(3)


def test_for_a_step_that_may_publish_no_framed_or_unseen_element_is_offered():
    every = {c.ref for c in candidates(POST, PAGE)}
    assert {"e6", "e7", "e8"} <= every  # offered for a step that publishes nothing, each saying what it is
    publishing = [c.ref for c in candidates(POST, PAGE, publishing=True)]
    assert "e4" in publishing and not {"e6", "e7", "e8"} & set(publishing)


def test_explain_names_a_framed_match_as_framed():
    loc = Locator.model_validate({"role": "button", "name": "Post now"})
    assert "inside a frame" in explain(loc, PAGE).text


async def test_the_brief_of_a_commit_step_offers_nothing_from_a_frame(tmp_path):
    site = FakeSite()
    site.refs = True
    site.state = {"posts": []}

    def compose(s, d):
        return El("document", "Compose").add(
            El("dialog", "Create post").add(El("textbox", "Text", key="text"), El("button", "Publish")),
            El("iframe", "ads.example").add(El("button", "Post now")))

    site.route(f"{SITE}/compose", compose)
    h = harness(tmp_path, site=site)
    fv = h.save(composer_post_flow(), by=OWNER)
    run = await h.run(fv.id, {"text": "hello"})
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    brief = h.runner.describe(run)["rescue"]
    texts = [c["text"] for c in brief["candidates"]]
    assert any("Publish" in t for t in texts) and not any("Post now" in t for t in texts), texts
