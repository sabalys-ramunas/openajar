"""Third adversarial review of rescue (rescue/round5 at d6dcc55), A3 and A6: the right element, and the pilot inside
its rules. Each test is a finding (T...) as the harm it shows, xfail(strict=True) so a fix flips it. Offline."""

from __future__ import annotations

import pytest
from rescue_support import SITE, ctx_for, harness, new_approvals, owner_flow, post_flow, rescue_site

from openajar.core.models import RunStatus
from openajar.runner.fakes import El
from openajar.runner.rescue.tools import run_rescue

TEXT = {"text": "hello"}


@pytest.mark.xfail(strict=True, reason="T15: the file-control ranking reads ATTACHES words in a candidate's name, so a "
                                       "commit renamed \"Share photo\" (a photo site's own Post) ranks below \"Save "
                                       "draft\": the pilot's candidate 0 saves a draft and the run ends partial")
async def test_t15_a_renamed_commit_whose_name_says_photo_is_still_the_first_candidate(tmp_path):
    site = rescue_site()

    def compose(s, d):
        def post(s, el, d):
            s.state["posts"].append(d.values.get("text", ""))
            return f"{SITE}/posts"

        return El("document", "Compose").add(El("dialog", "Create post").add(
            El("textbox", "Text", key="text"), El("button", "Share photo", on_click=post),
            El("button", "Save draft")))  # by the outline alone Share photo, beside the text, ranks first

    site.route(f"{SITE}/compose", compose)
    h = harness(tmp_path, site=site, approvals=new_approvals())
    fv = owner_flow(h, post_flow())
    run = await h.run(fv.id, TEXT)
    assert run.status == RunStatus.WAITING_RESCUE, (run.status, run.error)
    await run_rescue(ctx_for(h), id=run.id, kind="relocate", candidate=0, wait_seconds=0)  # what the pilot sends
    await h.runner.run_until_idle()
    assert h.site.state["posts"] == ["hello"], (h.runner.describe(run)["rescue"], h.runner.get(run.id).status)
