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


def rescued(node, accept: str = "never") -> str:
    """A repair as the rescue stop leaves it, written into the dev node's runner.db from here. `accept`: the node's
    rescue_accept (never: the repair stays open for the git round trip; proven, the default, saves it at once)."""
    store = RunnerStore(node.home / "runner.db")
    flow_service = FlowService(store)
    fv = flow_service.get("biz-a.social.post")
    run = Run(id="run_cli", flow_id=fv.id, flow_version=fv.version, params={"caption": "Hi", "image": "a.jpg"},
              lane="biz-a/social", proof={"own": True})  # its readback did not hold before the fix's step (D7.2)
    out = RepairService(store, flow_service, accept_mode=lambda: accept).on_rescued(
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


def test_with_the_default_accept_the_repair_is_a_version_already_and_a_push_marks_it_merged(node, tmp_path):
    """A5: rescue_accept proven (the default) saves the repair as the rescuer's version at once, so pull brings it
    to the file, and the push of that same version marks it merged."""
    rid = rescued(node, accept="proven")
    assert f"{rid}  accepted" in flows(node, "repairs").output
    root = tmp_path / "flows"
    assert flows(node, "pull", str(root)).exit_code == 0
    assert "name: Create" in (root / SEEDED).read_text()
    (root / SEEDED).write_text("# the owner's note\n" + (root / SEEDED).read_text())
    pushed = flows(node, "push", str(root), "--yes")
    assert pushed.exit_code == 0, pushed.output


def test_the_owner_accepts_a_repair_at_the_node_in_person_and_a_second_accept_saves_nothing(tmp_path, monkeypatch):
    """`openajar flows repair accept` on the node, as `openajar approvals approve` is: the owner's optional control
    (rescue_accept never here, so the node did not save it on its own), saved as the owner's."""
    from openajar.core.config import NodeConfig
    from openajar.runner.fakes import Harness
    from openajar.runner.flowfiles import load_flow

    home = tmp_path / "home"
    monkeypatch.setenv("OPENAJAR_HOME", str(home))
    h = Harness(home, services={"config": NodeConfig(home=home, rescue_accept="never")})  # runner.db at home
    example = Path(__file__).resolve().parents[2] / "examples" / "flows" / "acme" / "acme.linkedin.post.yaml"
    fv = h.flows.save(load_flow(example).definition, by="agent")[0]
    run = Run(id="run_1", flow_id=fv.id, flow_version=fv.version, params={"text": "Rye"}, lane="acme/linkedin",
              proof={"own": True})  # its readback did not hold before the fix's step acted (D7.2)
    alt = {"op": "add_alternate", "path": "7", "locator": {"role": "button", "name": "Publish",
                                                           "within": {"role": "dialog", "name": "Create post modal"}}}
    rp = h.runtime.require("repairs").on_rescued(run, {"flow": fv.id, "base": fv.version, "ops": [alt]},
                                                 RunStatus.SUCCEEDED_VERIFIED,
                                                 {"step": {"path": "7", "type": "click"},
                                                  "error": {"code": "element_not_found"}}, [])
    assert rp["touches_publishing"] and rp["state"] == "proven"
    h.runner.store.close()
    out = runner.invoke(app, ["flows", "repair", "accept", rp["id"], "--json"])
    assert out.exit_code == 0, out.output
    import json

    got = json.loads(out.output)
    assert got["state"] == "accepted" and got["decided"]["person"] is True and got["version"] == got["patched"]
    again = runner.invoke(app, ["flows", "repair", "accept", rp["id"]])
    assert again.exit_code == 0 and "accepted already" in again.output, again.output
    store = RunnerStore(home / "runner.db")
    svc = RepairService(store, FlowService(store))
    assert svc.reuse_for(fv.id, fv.version, "7", "element_not_found") is not None  # proven: reused (D6)
    assert len(FlowService(store).versions(fv.id)) == 2  # the patched version, saved once
    store.close()
    # reject is the owner's other optional control: it withdraws the repair and rolls its version back (A5)
    withdrawn = runner.invoke(app, ["flows", "repair", "reject", rp["id"], "--reason", "late"])
    assert withdrawn.exit_code == 0, withdrawn.output
    store = RunnerStore(home / "runner.db")
    svc = RepairService(store, FlowService(store))
    assert svc.get(rp["id"])["state"] == "rejected" and svc.get(rp["id"])["decided"]["rolled_back_to"] == fv.version
    assert FlowService(store).get(fv.id).version == fv.version  # the head is back on the version before
    assert svc.reuse_for(fv.id, fv.version, "7", "element_not_found") is None  # never reused again
    store.close()
