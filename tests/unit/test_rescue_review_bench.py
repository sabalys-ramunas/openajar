"""Review (work package 7): the claim docs/BENCH.md makes under each live table, against that table (and
docs/design/rescue.md 13, which repeats it). R13 found the "After the join" text claiming 25 rows, 18 rescued,
12 repaired and 2 run again where its table held 24, 17, 11 and 1; round 3 corrected the text, and this compares
every dated table's sentence with the table as it now is, so a claim can never drift from its rows again."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

BENCH = Path(__file__).resolve().parents[2] / "docs" / "BENCH.md"
CLAIM = re.compile(r"The table holds (\d+)\s+rows: (\d+) are rescued, (\d+) of those repair with a test case that "
                   r"passes\s+offline, and (\d+)")


def _section(title: str) -> str:
    text = BENCH.read_text()
    part = text[text.index(title):]
    return part[:part.index("Why the other rows did not pass")]


def _rows(part: str) -> list[dict[str, str]]:
    """The rows of the section's flow table (its header starts `| site`), not of a comparison table above it."""
    lines = part.splitlines()
    start = next(i for i, line in enumerate(lines) if line.startswith("| site |"))
    head = [c.strip() for c in lines[start].strip().strip("|").split("|")]
    body = [line for line in lines[start + 1:] if line.startswith("| ")]
    return [dict(zip(head, (c.strip() for c in line.strip().strip("|").split("|")), strict=True)) for line in body]


@pytest.mark.parametrize("title", ["### After the join", "### Round 4"])
def test_r13_each_tables_claim_matches_its_rows(title):
    part = _section(title)
    claim = CLAIM.search(" ".join(part.split()))
    assert claim is not None, f"{title}: no claim sentence"
    rows = _rows(part)
    counts = (len(rows), sum(r["rescued"] == "yes" for r in rows), sum(r["repair"] == "ok" for r in rows),
              sum(r["run again"] == "ok" for r in rows))
    assert counts == tuple(int(n) for n in claim.groups()), (title, counts, claim.groups())


def test_r13_the_after_the_join_table_is_the_one_the_review_counted():
    rows = _rows(_section("### After the join"))
    assert (len(rows), sum(r["rescued"] == "yes" for r in rows)) == (24, 17)
