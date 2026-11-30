"""A flow that uses none of the rescue fields (alternates, interruptions, rescue, before) reads, hashes
and renders exactly as it did before they existed (docs/design/rescue.md 3), so no saved version, no
standing approval bound to one and no flow file in git changes.

The fixtures were written by the code before those fields were added:

- tests/fixtures/flows/canonical_baseline.jsonl.gz: every distinct flow (533, gzipped JSON lines) the flow, connector, runner,
  workflow and site API unit tests validated and hashed, as {hash, canonical}, recorded by wrapping
  FlowDefinition.content_hash during a run of those tests;
- tests/fixtures/flows/source_hashes.json: the content hash of every flow file under examples/, every
  operation of the connectors under connectors/, and every valid flow of the recorder's golden output.
"""

from __future__ import annotations

import gzip
import json
from pathlib import Path

import pytest

from openajar.runner.connectors.compile import compile_path
from openajar.runner.flowfiles import find_files, load_yaml, render
from openajar.runner.flows import parse_definition

ROOT = Path(__file__).resolve().parents[2]
FIXTURES = ROOT / "tests" / "fixtures" / "flows"


def baseline() -> list[dict]:
    lines = gzip.decompress((FIXTURES / "canonical_baseline.jsonl.gz").read_bytes()).decode().splitlines()
    return [json.loads(line) for line in lines if line.strip()]


def test_every_recorded_flow_reads_and_hashes_as_before():
    records = baseline()
    assert len(records) > 200  # the recording covered the suites, not a handful
    moved = []
    for rec in records:
        defn = parse_definition(rec["canonical"])
        if defn.content_hash() != rec["hash"] or defn.canonical() != rec["canonical"]:
            moved.append(f"{rec['canonical'].get('id')}: {rec['hash']} -> {defn.content_hash()}")
    assert moved == []


def current_source_hashes() -> dict[str, str]:
    out: dict[str, str] = {}
    for f in find_files([ROOT / "examples" / "flows"]):
        out[str(f.relative_to(ROOT))] = parse_definition(load_yaml(f.read_text(), str(f))).content_hash()
    for c in sorted((ROOT / "connectors").glob("*/connector.json")):
        for name, op in sorted(compile_path(c).operations.items()):
            out[f"{c.relative_to(ROOT)}#{name}"] = op.implementation
    golden = json.loads((ROOT / "tests" / "unit" / "golden" / "recorder_build" / "expected.json").read_text())
    for key, flows in sorted(golden.items()):
        for i, flow in enumerate(flows):
            if isinstance(flow, dict) and "steps" in flow and "lane" in flow:
                try:
                    out[f"golden:{key}:{i}"] = parse_definition(flow).content_hash()
                except Exception:  # noqa: BLE001, S112 - not every golden entry is a whole flow
                    continue
    return out


def test_the_repos_flows_and_connectors_keep_their_versions():
    want = json.loads((FIXTURES / "source_hashes.json").read_text())
    assert current_source_hashes() == want


@pytest.mark.parametrize("path", find_files([ROOT / "examples" / "flows"]), ids=lambda p: p.name)
def test_example_flow_files_render_to_the_same_bytes(path):
    text = path.read_text()
    assert render(parse_definition(load_yaml(text, str(path)))) == text
