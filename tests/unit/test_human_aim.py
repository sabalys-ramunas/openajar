"""Where a press lands in its target (human_aim.aim_share) and how long an unanswered dialog waits
(dialogs.DialogGuard._patience): a hand's spread, never a constant a site could read."""

from __future__ import annotations

import statistics

from openajar.node import human, human_aim
from openajar.node.interaction.dialogs import DialogGuard


def test_a_press_lands_like_a_hands_around_the_middle_with_tails_and_never_at_an_edge():
    for extent in (22.0, 120.0, 640.0):
        shares = [human_aim.aim_share(extent) for _ in range(4000)]
        edge = max(0.06, human_aim.AIM_EDGE_PX / extent)
        assert all(edge <= s <= 1 - edge for s in shares)
        assert 0.47 < statistics.fmean(shares) < 0.53 and 0.12 < statistics.pstdev(shares) < 0.19
        outside = sum(not 0.3 <= s <= 0.7 for s in shares) / len(shares)
        assert 0.12 < outside < 0.35  # up to 0.8.1 none was: flat between 0.3 and 0.7 with hard edges
        # no pile-up where a draw was refused: the outermost tenth of the allowed band holds few presses
        assert sum(s < edge + 0.02 for s in shares) / len(shares) < 0.02
    assert human_aim.aim_share(4.0) == 0.5 or 0.45 <= human_aim.aim_share(4.0) <= 0.55  # a sliver: its middle
    assert 0.3 < human_aim.aim_share(0.0) < 0.7


def test_a_lane_aims_a_little_off_the_middle_in_its_own_way():
    leans = {human_aim.aim_lean(offset / 10) for offset in range(-15, 16)}
    assert len(leans) > 25 and all(abs(x) <= 0.05 and abs(y) <= 0.04 for x, y in leans)
    assert human_aim.aim_lean(0.0) == (0.0, 0.0) and human_aim.aim_lean(0.3) == human_aim.aim_lean(0.3)


def test_an_unanswered_dialog_waits_about_a_minute_and_never_the_same_time_twice():
    guard = DialogGuard(timeout=60.0)
    waits = [guard._patience() for _ in range(500)]
    assert len({round(w, 3) for w in waits}) > 450 and all(39 <= w <= 96 for w in waits)
    assert 55 < statistics.median(waits) < 65
    assert DialogGuard(timeout=0.2)._patience() == 0.2  # a test's short wait stays exact


def test_a_chord_is_its_modifiers_first_then_its_key():
    assert human._chord("Control+v") == ["Control", "v"] and human._chord("Control+Shift+Tab") == ["Control", "Shift", "Tab"]
    assert human._chord("Enter") == ["Enter"] and human._chord("+") == ["+"] and human._chord("Control++") == ["Control", "+"]


class _Keys:
    def __init__(self, log):
        self.log = log

    async def down(self, key):
        self.log.append(("down", key))

    async def up(self, key):
        self.log.append(("up", key))

    async def press(self, key, delay=0):
        self.log.append(("press", key, delay))


class _ChordPage:
    def __init__(self):
        self.log: list = []
        self.keyboard = _Keys(self.log)

    async def wait_for_timeout(self, ms):
        self.log.append(("wait", ms))


async def test_a_chord_is_pressed_as_fingers_press_one(monkeypatch):
    async def nothing(*a, **kw):
        return None

    monkeypatch.setattr(human, "still", nothing)
    monkeypatch.setattr(human, "_pause", nothing)
    page = _ChordPage()
    await human.press(page, "Control+v")
    kinds = [e[0] for e in page.log]
    assert kinds == ["down", "wait", "press", "wait", "up"]  # the modifier first, the key a moment after, then let go
    assert page.log[0] == ("down", "Control") and page.log[2][:2] == ("press", "v") and page.log[4] == ("up", "Control")
    assert 45 <= page.log[1][1] <= 130 and 50 <= page.log[2][2] <= 130
    page = _ChordPage()
    await human.press(page, "Enter")
    assert [e[:2] for e in page.log] == [("press", "Enter")]  # one key is one press, as before
