"""A post flow whose readback can never hold (the agent task suite's f10_renamed_after_recording, Sonnet, 2026-11-28).

What happened there: the agent recorded opening the composer and filling the text, stopped before Post so as not to
post while recording, and added the Post click by hand with flow_save, with an inline readback and no locator:
`{"condition": {"kind": "text", "contains": "${text}"}}`. A readback with no locator reads the step's own target, the
button. A button never holds the text it posts, and once pressed it is gone (the page goes to the profile), so the
run posted, then failed `readback_failed` ("no element at the locator") and ended partial, every time. Not the
recorder (its fill readback held) and not the replay (the run did what the flow said): a readback that cannot hold.
It is now refused at save, with what to write instead.
"""

from __future__ import annotations

import copy
from pathlib import Path
from typing import Any

import pytest

from openajar.core.errors import InvalidRequest
from openajar.core.models import RunStatus
from openajar.runner.fakes import El, FakeDriver, FakeSite, Harness
from openajar.runner.flowdoc import check_own_target_readbacks
from openajar.runner.flows import FlowService, parse_definition
from openajar.runner.store import RunnerStore

SITE = "https://social.example.org"
LANE = "acme/brightside"


def brightside(publish: str = "Publish") -> FakeSite:
    """The task's fixture as it was at the replay: the composer's Post button renamed Publish."""
    site = FakeSite()
    site.state = {"posts": []}

    def home(s: FakeSite, d: FakeDriver) -> El:
        return El("document", "Brightside").add(
            El("navigation").add(El("link", "New post", on_click=lambda s, el, d: f"{SITE}/compose")),
            El("main").add(El("heading", "Home")))

    def compose(s: FakeSite, d: FakeDriver) -> El:
        def send(s: FakeSite, el: El, d: FakeDriver) -> str:
            s.state["posts"].append(d.values.get("text", ""))
            return f"{SITE}/@acmegarden"

        return El("document", "New post").add(
            El("navigation").add(El("link", "New post", on_click=lambda s, el, d: f"{SITE}/compose")),
            El("main").add(El("textbox", "What's new?", key="text"), El("button", publish, on_click=send)))

    def profile(s: FakeSite, d: FakeDriver) -> El:
        main = El("main").add(El("heading", "@acmegarden"))
        for text in reversed(s.state["posts"]):  # newest first, as a profile shows them
            main.add(El("article", "", text=text))
        return El("document", "@acmegarden").add(main)

    site.route(f"{SITE}/", home)
    site.route(f"{SITE}/compose", compose)
    site.route(f"{SITE}/@acmegarden", profile)
    return site


NAV = {"role": "navigation"}
MAIN = {"role": "main"}
AGENTS_FLOW: dict[str, Any] = {  # the definition the agent saved, steps as the transcript has them
    "id": "acme.brightside.post-update", "title": "Post an update with given text", "lane": LANE, "effect": "commit",
    "params": {"type": "object", "additionalProperties": False, "required": ["text"],
               "properties": {"text": {"type": "string", "description": "The text of the update"}}},
    "steps": [
        {"type": "navigate", "url": f"{SITE}/"},
        {"type": "click", "locator": {"role": "link", "name": "New post", "within": NAV}},
        {"type": "fill", "locator": {"role": "textbox", "name": "What's new?", "within": MAIN}, "param": "text",
         "readback": {"condition": {"kind": "value", "equals": "${text}"}}},
        {"type": "click", "writes": True, "locator": {"role": "button", "name": "Publish", "within": MAIN},
         "readback": {"condition": {"kind": "text", "contains": "${text}"}}},
    ],
}


def corrected() -> dict[str, Any]:
    """What the refusal asks for: the readback reads where the post shows once it went."""
    flow = copy.deepcopy(AGENTS_FLOW)
    flow["steps"][3]["readback"] = {"url": f"{SITE}/@acmegarden",
                                    "locator": {"role": "article", "nth": 0, "within": MAIN},
                                    "condition": {"kind": "text", "contains": "${text}"}}
    return flow


def test_the_agents_readback_is_refused_at_save_with_what_to_write_instead(tmp_path: Path):
    flows = FlowService(RunnerStore(tmp_path / "r.db"))
    with pytest.raises(InvalidRequest) as e:
        flows.save(AGENTS_FLOW, by={"kind": "agent", "id": "sonnet"})
    assert "step 3 (click)" in e.value.message and "locator of where the text shows" in e.value.message
    with pytest.raises(InvalidRequest):
        flows.stage_draft(AGENTS_FLOW, by={"kind": "agent", "id": "sonnet"})
    flows.save(corrected(), by={"kind": "agent", "id": "sonnet"})  # with a locator it reads the post itself


def test_a_readback_of_the_pressed_elements_own_state_still_saves():
    flow = copy.deepcopy(AGENTS_FLOW)
    flow["steps"][3]["readback"] = {"condition": {"kind": "attribute", "name": "aria-pressed", "equals": "true"}}
    check_own_target_readbacks(parse_definition(flow).steps)  # the recorder's like toggle: the button's own state
    flow["steps"][3]["readback"] = {"condition": {"kind": "text", "contains": "Sent"}}
    check_own_target_readbacks(parse_definition(flow).steps)  # a literal the button may show: no typed value


@pytest.mark.asyncio
async def test_the_replay_posted_once_and_could_never_be_proven_and_the_corrected_flow_is(tmp_path: Path):
    """The run the matrix saw, on the fixture: posted once, partial, readback_failed with no element at the locator.
    The definition is put in the store directly, as it was saved before the refusal existed."""
    from openajar.runner.flowdoc import FlowVersion

    site = brightside()
    h = Harness(tmp_path, site=site)
    old = parse_definition(AGENTS_FLOW)  # loads: only a new save is refused
    h.store.put_flow(FlowVersion(definition=old, version=old.content_hash()))
    run = await h.run(old.id, {"text": "Closed on 24 December."}, rescue="off")
    assert run.status == RunStatus.PARTIAL and run.error["code"] == "readback_failed"
    assert run.error["found"] == "no element at the locator" and site.state["posts"] == ["Closed on 24 December."]

    h.save(corrected())
    again = await h.run(corrected()["id"], {"text": "Open on 27 December."}, rescue="off")
    assert again.status == RunStatus.SUCCEEDED_VERIFIED, again.error
    assert site.state["posts"] == ["Closed on 24 December.", "Open on 27 December."]
