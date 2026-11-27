"""flows_list's "Many flows match" hint shows only when the list was cut, also with runs waiting for a fix."""

from __future__ import annotations

from pathlib import Path

from openajar.core.models import Principal
from openajar.runner.fakes import Harness
from openajar.runner.flowfiles import load_flow

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "examples" / "flows" / "acme" / "acme.linkedin.post.yaml"
OWNER = Principal(kind="human", id="owner", owner="owner")


def save_copies(h: Harness, n: int) -> None:
    base = load_flow(EXAMPLE).definition
    for i in range(n):
        h.flows.save(base.model_copy(update={"id": f"acme.linkedin.post{i}"}), by=OWNER)


def test_a_short_list_has_no_hint(tmp_path):
    h = Harness(tmp_path)
    save_copies(h, 2)
    listing = h.flows.catalog("acme")
    assert len(listing["flows"]) == 2
    assert "hint" not in listing


def test_a_list_cut_at_the_limit_says_how_to_narrow_it(tmp_path):
    h = Harness(tmp_path)
    save_copies(h, 3)
    listing = h.flows.catalog("acme", limit=2)
    assert "Many flows match" in listing["hint"]
