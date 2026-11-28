"""Scenarios 2 and 3 of docs/design/rescue.md offline: `openajar flows test` on recordings where a cookie
banner shows on one visit and not on another, and where the Post button was renamed. The flow's
interruption and alternate get it past both with no rescue; without them it stops where a lane would."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from typer.testing import CliRunner

from openajar.runner.cli import app

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures" / "flows" / "rescue"
FLOW = "acme/acme.linkedin.share.yaml"
TEST = "acme/acme.linkedin.share.test.yaml"
runner = CliRunner()


def flows_test(*args: str):
    return runner.invoke(app, ["flows", "test", *args])


@pytest.fixture
def copy(tmp_path) -> Path:
    shutil.copytree(FIXTURE, tmp_path / "flows")
    return tmp_path / "flows"


def edit(path: Path, old: str, new: str) -> None:
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new, 1))


def test_the_banner_and_the_renamed_button_pass_with_no_rescue():
    result = flows_test(str(FIXTURE), "--verbose")
    assert result.exit_code == 0, result.output
    assert "4 of 4 cases passed" in result.output
    assert "step 1.int0.0 click            done" in result.output  # journaled under the step that met it


def test_without_the_interruption_the_covered_button_stops_the_run(copy):
    flow = copy / FLOW
    flow.write_text(flow.read_text().split("interruptions:")[0])
    result = flows_test(str(copy))
    assert result.exit_code == 1
    assert ('FAIL rejects the cookie banner, then posts  (failed)' in result.output)
    assert 'element_not_found: button "Start a post" is covered by dialog "Cookies"' in result.output
    assert "interruptions: expected cookie banner, got none" in result.output


def test_without_the_alternate_the_renamed_button_stops_the_run(copy):
    edit(copy / FLOW, "  alternates:\n  - role: button\n    name: Publish\n    within:\n      role: dialog\n"
                      "      name: Create post modal\n", "")
    result = flows_test(str(copy))
    assert result.exit_code == 1
    assert "PASS rejects the cookie banner, then posts" in result.output
    assert "FAIL posts with the button renamed to Publish  (partial)" in result.output
    assert ('step 3 (click): element_not_found: no element matches button "Post" within dialog "Create post modal"; '
            "no interruption cleared the way") in result.output
    assert "matched: step 3 did not run to done" in result.output


def test_a_wrong_expectation_says_what_matched(copy):
    edit(copy / TEST, "matched: {3: 1}\n    interruptions: []", "matched: {3: 0}\n    interruptions: []")
    result = flows_test(str(copy))
    assert result.exit_code == 1
    assert "matched: expected step 3 to match its locator, got alternate 1" in result.output
