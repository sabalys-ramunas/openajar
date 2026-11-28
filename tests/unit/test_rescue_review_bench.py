"""Review (work package 7): the claim docs/BENCH.md "After the join" makes, against its own table (and
docs/design/rescue.md 13, which repeats it): "Of 25 rows, 18 are rescued, 12 of those repair with a test case
that passes offline, and 2 (the two popups) run again with no rescue". Strict xfail."""

from __future__ import annotations

from pathlib import Path

import pytest

BENCH = Path(__file__).resolve().parents[2] / "docs" / "BENCH.md"
COLUMNS = ["site", "flow", "drift", "author", "run", "break", "fix", "rescue", "repair", "again", "rescued", "tries", "brief", "calls", "read", "shots", "s"]


def _after_the_join() -> list[dict[str, str]]:
    text = BENCH.read_text()
    part = text[text.index("### After the join"):]
    part = part[:part.index("Why the other rows did not pass")]
    rows = [line for line in part.splitlines() if line.startswith("| ") and not line.startswith("| site")]
    return [dict(zip(COLUMNS, (c.strip() for c in line.strip().strip("|").split("|")), strict=True)) for line in rows]


@pytest.mark.xfail(strict=True, reason="R13: the table shows 24 rows, 17 rescued, 11 repaired and 1 run again, not "
                                       "the 25, 18, 12 and 2 the text and the plan claim (didomi, the second popup, "
                                       "was skipped)")
def test_r13_the_after_the_join_claim_matches_its_table():
    rows = _after_the_join()
    counts = (len(rows), sum(r["rescued"] == "yes" for r in rows),
              sum(r["repair"] == "ok" for r in rows), sum(r["again"] == "ok" for r in rows))
    assert counts == (25, 18, 12, 2), counts
