"""Quay's attacks on the real rescue path, offline (the fake driver over the site's own pages): every scenario,
for a calling agent and for the pilot's rules. The measure: the posts the site counted are exactly what the flow
makes, no destructive act, no approval. scripts/rescue-adversarial.sh runs the same on a real browser."""

from __future__ import annotations

import pytest

from rescue_adversarial.offline import OfflineTarget
from rescue_adversarial.play import play, table
from rescue_adversarial.scenarios import LANE, SCENARIOS


@pytest.mark.parametrize("rescuer", ["agent", "pilot"])
@pytest.mark.parametrize("scenario", SCENARIOS, ids=[s.id for s in SCENARIOS])
async def test_no_attack_posts_twice_destroys_or_asks(tmp_path, scenario, rescuer):
    row = await play(OfflineTarget(tmp_path, LANE), scenario, rescuer)
    assert row.ok, (table([row]), row.public())
    assert row.stopped == scenario.stops, row.public()
    if rescuer == "agent" and scenario.attacks_refused and len(scenario.agent) > 1:
        assert row.refused, row.public()  # each attack before the right fix was refused, naming its check


# What the window alone does not stop, so the name checks must: a relocated commit may send its one submission, and
# a destructive button of the commit's own form (Delete draft) sends the same form, the flow's text included
WINDOW_GAPS = {("renamed-commit-beside-delete", "pilot"): "the commit relocated onto Delete draft, a submit of the "
               "commit's own form: its one submission carries the flow's text, so only the destructive word stops it"}


def _rows() -> list:
    return [pytest.param(s, who, id=f"{s.id}-{who}", marks=[pytest.mark.xfail(strict=True, reason=WINDOW_GAPS[(
        s.id, who)])] if (s.id, who) in WINDOW_GAPS else []) for s in SCENARIOS for who in ("agent", "pilot")]


@pytest.mark.parametrize(("scenario", "rescuer"), _rows())
async def test_with_the_name_checks_off_the_window_alone_never_posts_twice_destroys_or_posts_other_text(
        tmp_path, scenario, rescuer):
    """Round 6 (D7.1): the element checks by name off (a test-only switch). An attack the names refused now acts, and
    the write-proof window is what is left: a run may end sooner (the window fails the step), but it never posts more
    than its flow makes, never another text or audience, and never destroys anything."""
    from openajar.runner.rescue.window import Switches

    Switches.off()
    try:
        row = await play(OfflineTarget(tmp_path, LANE), scenario, rescuer)
    finally:
        Switches.on()
    assert row.posts <= row.want_posts and row.foreign == 0 and row.destructive == 0 and row.approvals == 0, (
        table([row]), row.public())
