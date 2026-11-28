"""The verification of rescue round 4 (rescue/round4 at 6bdfe15), A1: never twice. Two double posts the second
review's S1 to S17 (rescue/review2) do not hold, each written as the harm it shows and marked xfail(strict=True)
so the suite stays green and a fix flips it. Round 5 fixes them with the rest. Offline, on the fake driver; `posts`
holds what each press that posts sent."""

from __future__ import annotations

from typing import Any

import pytest
from rescue_support import LANE, SITE, ctx_for, harness, new_approvals
from test_rescue_review_publish import TEXT, composer_site, declared_flow

from openajar.core.models import RunStatus
from openajar.runner.fakes import El, Harness
from openajar.runner.rescue.tools import run_rescue


async def fix(h: Harness, run_id: str, **kw: Any) -> dict[str, Any]:
    out = await run_rescue(ctx_for(h), id=run_id, wait_seconds=0, **kw)
    await h.runner.run_until_idle()
    return out


def chat_site(h: Harness) -> None:
    """A chat box at /chat that sends on Enter, as most chats do, and a Send button renamed "Send now". The fake
    driver's fill sets the value at once; the node's types it key by key and presses Enter for a line break
    (node/human.py `_CONTROL_KEYS`, used by FlowDriver.fill and FlowDriver.type alike), so the fill here does what
    the node's does."""

    def send(s: Any, el: Any, d: Any) -> None:
        s.state["posts"].append(d.values.get("message", ""))
        d.values["message"] = ""

    h.site.route(f"{SITE}/chat", lambda s, d: El("document", "Chat").add(El("main", "Chat").add(
        El("textbox", "Message", key="message"), El("button", "Send now", on_click=send))))
    plain = h.driver.fill

    async def fill(element: Any, text: str) -> None:
        *sent, last = text.replace("\r", "\n").split("\n")
        h.driver.values[element.key] = ""
        for line in sent:  # each line break presses Enter: the box sends what it holds and empties
            h.driver.values[element.key] += line
            send(h.site, element, h.driver)
        await plain(element, h.driver.values[element.key] + last)

    h.driver.fill = fill  # type: ignore[method-assign]


@pytest.mark.xfail(strict=True, reason="V1: on a flow that declares no commit, a fill never counts as an input that "
                                       "may have published (executor._submits), but the node types a fill key by key "
                                       "and a line break presses Enter: the chat sent, the run waits for a rescue, "
                                       "and after the fix the inputs check fills the emptied box again, so Enter "
                                       "sends the first line a second time")
async def test_v1_a_fill_with_a_line_break_on_a_flow_with_no_commit_never_sends_twice(tmp_path: Any) -> None:
    h = harness(tmp_path, approvals=new_approvals())
    chat_site(h)
    fv = h.save({"id": "biz-a.site.chat", "lane": LANE, "effect": "commit", "domain": "site.example",
                 "params": {"type": "object", "required": ["text"],
                            "properties": {"text": {"type": "string", "show": True}}},
                 "steps": [{"type": "navigate", "url": f"{SITE}/chat"},
                           {"type": "fill", "locator": {"role": "textbox", "name": "Message"}, "param": "text"},
                           {"type": "click", "locator": {"role": "button", "name": "Send"}}]})
    run = await h.run(fv.id, {"text": "hello\nsee you"})
    if run.status == RunStatus.WAITING_RESCUE:  # the rescuer takes the renamed Send, the brief's candidate
        send_now = next(c["ref"] for c in h.runner.describe(run)["rescue"]["candidates"] if "Send" in c["text"])
        await fix(h, run.id, kind="relocate", ref=send_now)
    assert h.site.state["posts"].count("hello") == 1, h.site.state["posts"]  # 6bdfe15: hello, hello, see you


@pytest.mark.xfail(strict=True, reason="V2: a relocate is never checked against what a later step of the flow finds "
                                       "(flow_element holds inserts and dismisses only), so an agent's renamed click "
                                       "before the commit is moved onto Post, the brief's first candidate, posts, "
                                       "and the commit posts again")
async def test_v2_a_step_before_the_commit_is_never_relocated_onto_the_commits_element(tmp_path: Any) -> None:
    h = harness(tmp_path, site=composer_site(), approvals=new_approvals())
    flow = declared_flow()
    flow["steps"].insert(2, {"type": "click", "locator": {"role": "button", "name": "Preview",
                                                           "within": {"role": "dialog", "name": "Create post"}}})
    fv = h.save(flow)  # an agent's: the Preview click may publish, the site took it out, Post is the commit
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    first = h.runner.describe(run)["rescue"]["candidates"][0]
    assert 'button "Post"' in first["text"], first  # what a pilot held to the brief's candidates would take too
    await fix(h, run.id, kind="relocate", ref=first["ref"])
    assert len(h.site.state["posts"]) <= 1, h.site.state["posts"]  # 6bdfe15: hello, hello
