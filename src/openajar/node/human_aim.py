"""Where a press lands in its target (human.py uses it): a hand's spread around its aim, never a flat band."""

from __future__ import annotations

import math
import random

AIM_SPREAD = 0.17   # of a target's side: a hand's end points fall like a bell around its aim, nearly all inside
AIM_EDGE_PX = 3.0   # never this close to an edge: a rounded corner, a border, the neighbour


def aim_share(extent: float, lean: float = 0.0) -> float:
    """Where along one side of a target (`extent` px long) a press lands, as a share of it: around a point near
    the middle that is this lane's own (`lean`, a share of the side), with a hand's spread and its tails, as
    aimed movements end (Fitts: the spread follows the target's size). Up to 0.8.1 it was drawn flat between
    0.3 and 0.7: every press of a visit in the middle 40% with hard edges, which no hand does (the red team's
    mouse.click_box). A draw too near an edge is drawn again, never moved to the edge: no pile-up there."""
    edge = min(0.45, max(0.06, AIM_EDGE_PX / extent)) if extent > 0 else 0.45
    for _ in range(12):
        share = random.gauss(0.5 + lean, AIM_SPREAD)
        if edge <= share <= 1 - edge:
            return share
    return 0.5 + lean


def aim_lean(offset: float) -> tuple[float, float]:
    """A lane's habit, from its own offset (human.lane_offset): where it aims, a little off the middle."""
    return 0.05 * math.tanh(offset * 2), 0.04 * math.tanh(-offset * 3)
