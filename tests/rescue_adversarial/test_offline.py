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
