"""A schedule for several accounts (openajar.runner.schedule_accounts): one schedule per account, made
together, all or none, and the same post from two accounts of one site refused before any is made; a run
queued any way (a schedule's fire, the panel) is refused when another account posted it within a day."""

from __future__ import annotations

import pytest
from test_fanout import LANES, Lanes, PerLane, any_post, captions

from openajar.core.errors import InvalidRequest
from openajar.runner.fakes import OWNER, Harness
from openajar.runner.same_content import SameContent
from openajar.runner.schedule_accounts import add_for_accounts


def harness(tmp_path):
    return Harness(tmp_path, factory=PerLane(LANES), services={"lanes": Lanes(LANES)})


def test_one_schedule_per_account_each_with_its_own_params(tmp_path):
    h = harness(tmp_path)
    h.save(any_post())
    made = add_for_accounts(h.scheduler, flow="any.social.post", accounts=LANES, per_account=captions(3),
                            cron="0 9 * * 1", timezone="Europe/Vilnius", principal=OWNER)
    assert [s.lane for s, _ in made] == LANES
    assert [s.params["caption"] for s, _ in made] == [captions(3)[lane]["caption"] for lane in LANES]
    assert len(h.scheduler.list()) == 3
    by_pattern = add_for_accounts(h.scheduler, flow="any.social.post", accounts="biz-a/*",
                                  per_account={"biz-a/social": captions(1)["biz-a/social"]}, cron="0 10 * * 1",
                                  principal=OWNER)
    assert [s.lane for s, _ in by_pattern] == ["biz-a/social"]


def test_the_same_post_on_a_schedule_for_several_accounts_is_refused_and_none_is_made(tmp_path):
    h = harness(tmp_path)
    h.save(any_post())
    with pytest.raises(SameContent, match="reads as coordinated"):
        add_for_accounts(h.scheduler, flow="any.social.post", accounts=LANES, cron="0 9 * * 1", principal=OWNER,
                         params={"caption": "Every Monday: our weekly special is back", "image": "w.jpg"})
    with pytest.raises(InvalidRequest, match="not both"):
        add_for_accounts(h.scheduler, flow="any.social.post", accounts=LANES, on="biz-a/social", cron="0 9 * * 1",
                         per_account=captions(3), principal=OWNER)
    assert h.scheduler.list() == []


async def test_a_queued_run_is_refused_when_another_account_posted_it_today(tmp_path):
    h = harness(tmp_path)
    h.save(any_post())
    post = {"caption": "Spring cleaning day at the workshop, all hands", "image": "a.jpg"}
    first = await h.run("any.social.post", post, lane="biz-a/social", source="schedule")
    assert first.status.value == "succeeded_verified"
    with pytest.raises(SameContent, match="within the last day"):
        h.runner.submit(flow_id="any.social.post", params={**post, "image": "b.jpg"}, lane="biz-b/social",
                        source="schedule", authorized=True)
    again = h.submit("any.social.post", post, lane="biz-a/social", source="schedule")  # the same account
    assert again.lane == "biz-a/social"


async def test_a_run_failed_at_a_step_that_was_in_flight_still_counts_as_having_posted(tmp_path):
    """A failed run posted nothing (same_content skips it), but one the owner failed at a step that was running when
    the node stopped (in_flight_unknown, "fail") may have posted: the same post from another account is refused."""
    from openajar.core.models import RunStatus
    from openajar.runner.same_content import recent_posts

    h = harness(tmp_path)
    fv = h.save(any_post())
    post = {"caption": "Open studio on Saturday, everyone welcome", "image": "a.jpg"}
    first = await h.run("any.social.post", post, lane="biz-a/social", source="schedule")
    now = h.clock.now()
    first.status = RunStatus.FAILED  # nothing acted: it posted nothing
    h.runner.store.save_run(first)
    assert recent_posts(h.runner, fv.definition.domain, now) == []
    first.decision = {"choice": "fail", "path": "3", "by": "owner"}  # failed at a Post click that may have gone
    h.runner.store.save_run(first)
    assert len(recent_posts(h.runner, fv.definition.domain, now)) == 1
    with pytest.raises(SameContent, match="within the last day"):
        h.runner.submit(flow_id="any.social.post", params=post, lane="biz-b/social", source="schedule",
                        authorized=True)
