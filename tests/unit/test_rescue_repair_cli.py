"""`openajar flows repairs | repair apply | stats` against the dev node over HTTP, with the agent grant,
then push (the node marks the repair merged) and pull (nothing changes): scenario 15 end to end."""

from __future__ import annotations

from pathlib import Path

import pytest
from dev_node_support import dev_node_thread
from typer.testing import CliRunner

from openajar.core.models import RunStatus
from openajar.runner.cli import app
from openajar.runner.fakes import BASE
from openajar.runner.flows import FlowService
from openajar.runner.records import Run
from openajar.runner.rescue.repairs import RepairService
from openajar.runner.store import RunnerStore

runner = CliRunner()
SEEDED = Path("biz-a") / "biz-a.social.post.yaml"
NEW_POST = {"op": "add_alternate", "path": "3", "locator": {"role": "button", "name": "Create"}}
PAGE = {"url": f"{BASE}/", "outline": '- main\n  - button "Create"\n'}


@pytest.fixture
def node(tmp_path, monkeypatch):
    with dev_node_thread(tmp_path / "node") as dev:
        monkeypatch.setenv("OPENAJAR_TOKEN", dev.agent_token)
        yield dev


def flows(node, *args: str, input: str | None = None):
    return runner.invoke(app, ["flows", *args, "--url", f"http://127.0.0.1:{node.port}"], input=input)


def rescued(node) -> str:
    """A repair as the rescue stop leaves it, written into the dev node's runner.db from here."""
    store = RunnerStore(node.home / "runner.db")
    flow_service = FlowService(store)
    fv = flow_service.get("biz-a.social.post")
    run = Run(id="run_cli", flow_id=fv.id, flow_version=fv.version, params={"caption": "Hi", "image": "a.jpg"},
              lane="biz-a/social")
    out = RepairService(store, flow_service).on_rescued(
        run, {"flow": fv.id, "base": fv.version, "ops": [NEW_POST]}, RunStatus.SUCCEEDED_VERIFIED,
        {"step": {"path": "3", "type": "click", "locator_text": 'button "New post"'},
         "error": {"code": "element_not_found"}}, [PAGE])
    store.close()
    assert out is not None
    return out["id"]


def test_list_apply_push_marks_merged_and_pull_changes_nothing(node, tmp_path):
    rid = rescued(node)
    root = tmp_path / "flows"
    listed = flows(node, "repairs")
    assert listed.exit_code == 0, listed.output
    assert f"{rid}  proven    biz-a.social.post  (step 3 element_not_found, 1 runs)" in listed.output
    assert '    step 3 also finds button "Create"' in listed.output
    assert flows(node, "pull", str(root)).exit_code == 0
    path = root / SEEDED
    path.write_text("# the owner's note\n" + path.read_text())
    applied = flows(node, "repair", "apply", str(root))
    assert applied.exit_code == 0, applied.output
    assert "+  alternates:\n+  - role: button\n+    name: Create\n" in applied.output
    assert "kept byte for byte: everything but step 3" in applied.output
    assert (root / "biz-a" / f"biz-a.social.post.{rid}.recording.yaml").is_file()
    assert "added the case" in applied.output or "wrote biz-a.social.post.test.yaml" in applied.output
    assert path.read_text().startswith("# the owner's note\n")
    pushed = flows(node, "push", str(root), "--yes")
    assert pushed.exit_code == 0, pushed.output
    assert f"repair {rid} is merged" in pushed.output
    assert f"{rid}  merged" in flows(node, "repairs").output
    before = {p: p.read_bytes() for p in root.rglob("*") if p.is_file()}
    pulled = flows(node, "pull", str(root))
    assert "0 written, 1 unchanged" in pulled.output
    assert {p: p.read_bytes() for p in root.rglob("*") if p.is_file()} == before
    stats = flows(node, "stats")
    assert stats.exit_code == 0 and "1 rescues" in stats.output and "0 repairs waiting" in stats.output
