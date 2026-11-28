"""Second adversarial review of round 4 (6bdfe15), area 7: with rescue off and no new fields, a run must behave as it
did on 87be1df (before rescue). Self-contained on runner.fakes, so the same test runs on 87be1df, where it passes."""

from __future__ import annotations

import pytest

from openajar.core.driver import DriverTimeout
from openajar.core.models import RunStatus
from openajar.runner.fakes import El, FakeSite, Harness

SITE = "https://chat.example"


def chat_site() -> FakeSite:
    """/chat: a message box that sends on Enter and empties itself, as every chat does; /chat shows what was sent."""
    site = FakeSite()
    site.state = {"sent": []}

    def chat(s, d):
        main = El("main", "Chat")
        for i, text in enumerate(s.state["sent"]):
            main.add(El("article", f"Message {i}", text=text))
        main.add(El("textbox", "Message", key="msg"))
        if s.state["sent"]:
            main.add(El("status", "Sent"))
        return El("document", "Chat").add(main)

    site.route(f"{SITE}/chat", chat)
    return site


def chat_flow():
    return {
        "id": "biz-a.chat.send", "lane": "biz-a/chat", "effect": "commit", "domain": "chat.example",
        "params": {"type": "object", "required": ["text"], "properties": {"text": {"type": "string", "show": True}}},
        "steps": [
            {"type": "navigate", "url": f"{SITE}/chat"},
            {"type": "type", "locator": {"role": "textbox", "name": "Message"}, "param": "text"},  # the caller passes the text with its Enter
            {"type": "wait_for", "locator": {"role": "status", "name": "Sent"}, "state": "visible",
             "timeout_ms": 1000},
            {"type": "readback", "locator": {"role": "article", "within": {"role": "main"}},
             "condition": {"kind": "count", "equals": 1}},
        ],
    }


@pytest.mark.xfail(strict=True, reason="S16: with rescue off, a run that retried after a transient failure now reads "
                                       "back what it typed before the commit (inputs.entered), so a message typed "
                                       "with Enter that sent and emptied the box ends inputs_changed instead of "
                                       "verified as on 87be1df")
async def test_s16_with_rescue_off_a_retry_after_a_sent_message_still_ends_verified(tmp_path):
    site = chat_site()
    h = Harness(tmp_path, site=site)  # rescue off: the runner's default

    def enter_sends(op, target, d):
        if op == "type" and "\n" in d.values.get("msg", ""):
            site.state["sent"].append(d.values["msg"].strip())
            d.values["msg"] = ""
            d._render()

    flaky = {"n": 0}

    def slow_once(op, target, d):  # the wait's first look times out before it reads anything: a transient retry
        if op == "find" and getattr(target, "name", None) == "Sent" and not flaky["n"]:
            flaky["n"] += 1
            raise DriverTimeout("the page was slow")

    h.driver.after_hooks.append(enter_sends)
    h.driver.hooks.append(slow_once)
    fv = h.save(chat_flow())
    run = await h.run(fv.id, {"text": "hello\n"})
    for _ in range(5):
        if h.runner.get(run.id).status not in (RunStatus.QUEUED, RunStatus.RUNNING):
            break
        h.clock.advance(120)
        await h.runner.run_until_idle()
    done = h.runner.get(run.id)
    assert site.state["sent"] == ["hello"], (done.status, done.error, h.driver.log)
    assert done.status == RunStatus.SUCCEEDED_VERIFIED, (done.status, done.error)
