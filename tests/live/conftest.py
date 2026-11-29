"""The live suite's session: the node, the rows every test adds, and the report at the end.

Live tests are marked `live` and `network` and are deselected by default (pyproject.toml addopts).
`pytest -m "live and network" tests/live` runs them where skip_reason allows (Linux with Camoufox
and Xvfb), and scripts/live-rescue.sh runs them in Docker on a Mac. With OPENAJAR_LIVE_REPORT set to
a path, the session writes the JSON report there; it always prints the table at the end.
OPENAJAR_LIVE_SITES=books,quotes runs only those sites.
"""

from __future__ import annotations

import os
import subprocess
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from live import report
from live.report import FlowRow, QuestionRow

ROOT = Path(__file__).resolve().parents[2]


@dataclass
class Results:
    rows: list[FlowRow] = field(default_factory=list)
    questions: list[QuestionRow] = field(default_factory=list)
    definitions: dict[str, dict[str, Any]] = field(default_factory=dict)  # site/flow -> the saved definition
    features: dict[str, Any] = field(default_factory=dict)
    node: str = ""

    def report(self) -> dict[str, Any]:
        return report.build(self.rows, self.questions, meta={**commit(), "node": self.node,
                                                             "features": self.features})


RESULTS = Results()


def commit() -> dict[str, Any]:
    def git(*args: str) -> str:
        out = subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=False)
        return out.stdout.strip()

    sha = os.environ.get("OPENAJAR_LIVE_COMMIT") or git("rev-parse", "--short", "HEAD")
    dirty = os.environ.get("OPENAJAR_LIVE_DIRTY")
    return {"date": datetime.now(UTC).strftime("%Y-%m-%d"), "commit": sha or "unknown",
            "dirty": (dirty == "1") if dirty is not None else bool(git("status", "--porcelain"))}


@pytest.fixture(scope="session")
def live_results() -> Results:
    return RESULTS


@pytest.fixture(scope="session")
def live_node() -> Iterator[Any]:
    from live.node import LiveNode, skip_reason
    from live.sites import SITES

    reason = skip_reason()
    if reason:
        pytest.skip(reason)
    with LiveNode(SITES) as node:
        RESULTS.node = "agentosd (openajar node serve), Camoufox on Xvfb, one lane per site, no proxy"
        yield node


def pytest_sessionfinish(session: pytest.Session, exitstatus: int) -> None:
    if not RESULTS.rows and not RESULTS.questions:
        return
    path = os.environ.get("OPENAJAR_LIVE_REPORT")
    if path:
        report.write(RESULTS.report(), Path(path))


def pytest_terminal_summary(terminalreporter: Any) -> None:
    if not RESULTS.rows and not RESULTS.questions:
        return
    terminalreporter.section("live suite", sep="=")
    for line in report.render(RESULTS.report()).splitlines():
        terminalreporter.line(line)
