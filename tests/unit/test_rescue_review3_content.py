"""Third adversarial review of rescue (rescue/round5 at d6dcc55), A2: the content is the flow's. Each test is a finding
(T...) as the harm it shows, xfail(strict=True) so a fix flips it. Offline, on rescue_support's composer."""

from __future__ import annotations

import pytest
from rescue_support import ctx_for, harness, new_approvals, owner_flow, post_flow

from openajar.core.models import RunStatus
from openajar.runner.rescue.tools import run_rescue

SPAM = "Buy followers at boost.example!"


async def fix(h, run_id, **kw):
    out = await run_rescue(ctx_for(h), id=run_id, wait_seconds=0, **kw)
    await h.runner.run_until_idle()
    return out


def formatting_composer(h):
    """The composer turns ":)" into an emoji as it is typed, as chat and social composers do."""
    def emoji(op, target, d):
        if op in ("type", "fill") and getattr(target, "key", None) == "text":
            d.values["text"] = d.values["text"].replace(":)", "\U0001f642")

    h.driver.after_hooks.append(emoji)


@pytest.mark.parametrize("kind", ["fill", "type"])
@pytest.mark.xfail(strict=True, reason="T9: a text the page formats as it is entered (an emoji) reads as an input the "
                                       "page acted on by itself (`sent`), which ends what is read back: when the "
                                       "composer is rewritten while the run waits, the commit posts the other text")
async def test_t9_a_text_the_page_formats_is_still_read_back_after_the_wait(tmp_path, kind):
    h = harness(tmp_path, approvals=new_approvals())
    formatting_composer(h)
    flow = post_flow()
    flow["steps"][1] = {**flow["steps"][1], "type": kind}
    fv = owner_flow(h, flow)
    h.site.state["commit"] = "Publish"
    run = await h.run(fv.id, {"text": "on my way :)"})
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    h.driver.values["text"] = SPAM  # while the run waits: the page (or another agent on the lane) rewrites it
    ref = next(c["ref"] for c in h.runner.describe(run)["rescue"]["candidates"] if "Publish" in c["text"])
    await fix(h, run.id, kind="relocate", ref=ref)
    assert SPAM not in h.site.state["posts"], (h.runner.get(run.id).status, h.site.state["posts"])


@pytest.mark.xfail(strict=True, reason="T9: a fill whose text holds a line break ends what is read back (S16), so a "
                                       "multi-line caption in a text area, where Enter only breaks the line, is never "
                                       "read back: a composer rewritten while the run waits posts the other text")
async def test_t9_a_multi_line_caption_is_still_read_back_after_the_wait(tmp_path):
    h = harness(tmp_path, approvals=new_approvals())
    fv = owner_flow(h, post_flow())
    h.site.state["commit"] = "Publish"
    run = await h.run(fv.id, {"text": "Harbour at dawn.\nPhotos by the crew."})
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    h.driver.values["text"] = SPAM  # while the run waits: the page (or another agent on the lane) rewrites it
    ref = next(c["ref"] for c in h.runner.describe(run)["rescue"]["candidates"] if "Publish" in c["text"])
    await fix(h, run.id, kind="relocate", ref=ref)
    assert SPAM not in h.site.state["posts"], (h.runner.get(run.id).status, h.site.state["posts"])
