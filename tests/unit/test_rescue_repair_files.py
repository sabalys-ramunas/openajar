"""A repair written into the flow file in git (scenario 15), and a connector repair into connector.json
(scenario 16): only the changed step differs, comments elsewhere survive, the new test case fails on the
old flow and passes on the patched one, and what cannot be mapped is refused and named."""

from __future__ import annotations

import json
import shutil
from pathlib import Path

import pytest
from connector_samples import SITES, commit_op, connector, write_dir

from openajar.core.errors import InvalidRequest
from openajar.core.models import Principal, RunStatus
from openajar.runner.connectors.service import ConnectorService
from openajar.runner.fakes import OWNER, Harness
from openajar.runner.flowfiles import load_flow, load_yaml, render
from openajar.runner.flows import parse_definition
from openajar.runner.flowtest import run_test_file
from openajar.runner.records import Run
from openajar.runner.rescue.connector_export import export_repair, operation_path
from openajar.runner.rescue.patch import apply
from openajar.runner.rescue.repair_files import add_case, patch_file_text, write_repair

ROOT = Path(__file__).resolve().parents[2]
EXAMPLE = ROOT / "examples" / "flows" / "acme"
FLOW = "acme.linkedin.post"
DIALOG = {"role": "dialog", "name": "Create post modal"}
ALT_7 = {"op": "add_alternate", "path": "7", "locator": {"role": "button", "name": "Publish", "within": DIALOG}}
# the primary replaced: a replay passes with it before the executor tries alternates (work package 2)
SET_7 = {"op": "set_locator", "path": "7", "locator": {"role": "button", "name": "Publish", "within": DIALOG}}
BANNER = {"op": "add_interruption", "interruption": {
    "name": "cookie banner", "when": {"role": "dialog", "name": "Cookies"},
    "steps": [{"type": "click", "locator": {"role": "button", "name": "Reject all",
                                            "within": {"role": "dialog", "name": "Cookies"}}}]}}
COMMENTED = """# Acme's company page post, kept in git.
id: acme.linkedin.post
title: Post on the Acme Bakery company page
"""


@pytest.fixture
def flows(tmp_path) -> Path:
    shutil.copytree(EXAMPLE, tmp_path / "acme")
    return tmp_path / "acme"


def with_comments(path: Path) -> str:
    """The example flow file with comments of the owner's own: at the top, above step 3, inside step 7."""
    text = path.read_text()
    text = COMMENTED + text.split("\n", 2)[2]  # keep the rest as it is
    text = text.replace("- type: click\n  locator:\n    role: button\n    name: Start a post\n",
                        "# opens the share box\n- type: click\n  locator:\n    role: button\n    name: Start a post\n")
    text = text.replace("    name: Post\n    within:", "    name: Post  # the commit button\n    within:")
    path.write_text(text)
    return text


def redesign_recording(flows: Path) -> dict:
    """The worked example's own page, after a redesign renamed Post to Publish, all the way to the post."""
    text = (flows / "company-page.recording.yaml").read_text()
    text = text.replace('button "Post"', 'button "Publish"').replace('after: click button "Post"',
                                                                     'after: click button "Publish"')
    data = load_yaml(text, "")
    return {"note": "the redesign", "pages": data["pages"]}


def repair(flows: Path, **kw) -> dict:
    fv = load_flow(flows / f"{FLOW}.yaml").definition
    return {"id": "rp_0123456789ab", "flow": FLOW, "base": fv.content_hash(), "state": "proven",
            "ops": [ALT_7], "failure": {"path": "7", "type": "click", "code": "element_not_found"},
            "recording": redesign_recording(flows), "test_params": {"text": "Fresh rye is out of the oven"}, **kw}


def changed_lines(old: str, new: str) -> list[str]:
    import difflib

    return [line for line in difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=0)
            if line[:1] in "+-" and not line.startswith(("+++", "---"))]


# ---------------------------------------------------------------- the flow file


def test_a_canonical_file_becomes_the_patched_flows_canonical_bytes(flows):
    path = flows / f"{FLOW}.yaml"
    old = load_flow(path).definition
    path.write_text(render(old))
    new = apply(old, [ALT_7])
    text, kept = patch_file_text(path.read_text(), old, new)
    assert text == render(new) and "canonical form" in kept
    assert changed_lines(render(old), text) == ["+  alternates:", "+  - role: button", "+    name: Publish",
                                                "+    within:", "+      role: dialog",
                                                "+      name: Create post modal"]


def test_a_file_with_comments_keeps_them_and_only_the_changed_step_differs(flows):
    path = flows / f"{FLOW}.yaml"
    before = with_comments(path)
    old = load_flow(path).definition
    new = apply(old, [ALT_7])
    text, kept = patch_file_text(before, old, new)
    assert parse_definition(load_yaml(text, "")).content_hash() == new.content_hash()
    assert text.startswith(COMMENTED) and "# opens the share box\n" in text
    assert changed_lines(before, text) == ["-    name: Post  # the commit button", "+    name: Post", "+    within:",
                                           "+      role: dialog", "+      name: Create post modal",
                                           "+  alternates:", "+  - role: button", "+    name: Publish"]
    assert kept == ("kept byte for byte: everything but step 7, which is written in the canonical form; comments "
                    "inside it that are not kept: line 67: name: Post  # the commit button")


def test_an_interruption_goes_after_the_steps_and_replaces_one_already_there(flows):
    path = flows / f"{FLOW}.yaml"
    before = with_comments(path) + "# the end\n"
    old = load_flow(path).definition
    new = apply(old, [BANNER])
    text, kept = patch_file_text(before, old, new)
    assert parse_definition(load_yaml(text, "")).content_hash() == new.content_hash()
    assert text.endswith("        name: Cookies\n# the end\n") and "everything but interruptions" in kept
    second = {**BANNER, "interruption": {**BANNER["interruption"], "name": "rate us",
                                         "when": {"role": "dialog", "name": "Rate us"}}}
    newer = apply(new, [second])
    again, _ = patch_file_text(text, new, newer)
    assert parse_definition(load_yaml(again, "")).content_hash() == newer.content_hash()
    assert again.startswith(COMMENTED) and again.endswith("# the end\n")


def test_a_file_that_cannot_be_edited_in_place_is_written_whole_and_says_so(flows):
    path = flows / f"{FLOW}.yaml"
    old = load_flow(path).definition
    data = old.canonical()
    import yaml

    flat = "# mine\n" + yaml.safe_dump({**data, "steps": data["steps"]}, default_flow_style=True, width=100000)
    new = apply(old, [ALT_7])
    text, kept = patch_file_text(flat, old, new)
    assert text == render(new) and kept.startswith("the file was written whole in the canonical form")


# ---------------------------------------------------------------- the test case (scenario 15)


async def test_the_new_case_fails_on_the_old_flow_and_passes_on_the_patched_one(flows):
    path = flows / f"{FLOW}.yaml"
    before = with_comments(path)
    old = load_flow(path).definition
    applied = write_repair(path, old, apply(old, [SET_7]), repair(flows, ops=[SET_7]))
    assert applied.recording == flows / f"{FLOW}.rp_0123456789ab.recording.yaml"
    assert applied.notes == [f"added the case to {FLOW}.test.yaml"]
    test_file = flows / f"{FLOW}.test.yaml"
    new_case = "repair rp_0123456789ab: step 7 element_not_found"
    passed = await run_test_file(test_file)
    results = {c.name: c for c in passed.cases}
    assert passed.error is None and results[new_case].passed, results[new_case].problems
    path.write_text(before)  # the old flow, with the new test and recording beside it
    failed = await run_test_file(test_file)
    case = {c.name: c for c in failed.cases}[new_case]
    assert not case.passed and case.run["status"] == "partial"
    assert "element_not_found" in case.problems[0]


def test_add_case_keeps_the_test_files_comments_and_is_done_once(flows):
    test_file = flows / f"{FLOW}.test.yaml"
    test_file.write_text("# the owner's tests\n" + test_file.read_text() + "# last line\n")
    case = {"name": "repair rp_1", "recording": "x.recording.yaml", "params": {"text": "a"},
            "expect": {"status": "succeeded_verified"}}
    assert add_case(test_file, FLOW, case) == f"added the case to {FLOW}.test.yaml"
    text = test_file.read_text()
    assert text.startswith("# the owner's tests\n") and text.endswith("# last line\n")
    assert [c["name"] for c in load_yaml(text, "")["cases"]][-1] == "repair rp_1"
    assert add_case(test_file, FLOW, case) == f"{FLOW}.test.yaml has the case already"
    fresh = flows / "new.test.yaml"
    assert add_case(fresh, "new", case).startswith("wrote new.test.yaml")


def test_applying_again_changes_nothing(flows):
    path = flows / f"{FLOW}.yaml"
    old = load_flow(path).definition
    new = apply(old, [ALT_7])
    write_repair(path, old, new, repair(flows))
    once = {p.name: p.read_bytes() for p in flows.iterdir()}
    again = write_repair(path, load_flow(path).definition, new, repair(flows))
    assert again.diff == "" and "already" in again.kept
    assert {p.name: p.read_bytes() for p in flows.iterdir()} == once


# ---------------------------------------------------------------- connectors (scenario 16)


def install(tmp_path: Path, h: Harness) -> tuple[Path, object]:
    source = write_dir(tmp_path / "connectors", connector({"post_photo": commit_op()}))
    ConnectorService(h.flows, sites=SITES).install_dir(source, by=OWNER)
    return source, h.flows.get("connector.social.post_photo")


def connector_repair(h: Harness, fv, *ops) -> dict:
    run = Run(id="run_c", flow_id=fv.id, flow_version=fv.version, params={"caption": "x"}, lane="biz-a/social")
    out = h.runtime.require("repairs").on_rescued(run, {"flow": fv.id, "base": fv.version, "ops": list(ops)},
                                                  RunStatus.SUCCEEDED_VERIFIED,
                                                  {"step": {"path": "2"}, "error": {"code": "element_not_found"}}, [])
    return h.runtime.require("repairs").get(out["id"])


def test_a_connector_repair_exports_to_the_operations_own_steps(tmp_path):
    h = Harness(tmp_path)
    source, fv = install(tmp_path, h)
    steps = [s.type for s in fv.definition.steps]
    assert steps[5] == "preflight"  # the compiler's, right before the commit click
    new_post = {"op": "add_alternate", "path": "2",
                "locator": {"role": "button", "name": "Create", "within": {"role": "main"}}}
    share = {"op": "add_alternate", "path": "6",
             "locator": {"role": "button", "name": "Publish", "within": {"role": "dialog"}}}
    escape = {"op": "insert_steps", "path": "2", "steps": [{"type": "press", "key": "Escape", "publishes": False}]}
    rp = connector_repair(h, fv, new_post, share, escape)
    svc = h.runtime.require("repairs")
    with pytest.raises(InvalidRequest, match="never changed in place"):
        export_repair(svc, rp, source, None, sites=SITES)
    out = export_repair(svc, rp, source, tmp_path / "override", sites=SITES)
    doc = json.loads(out.path.read_text())
    assert out.version == "1.0.1" and doc["version"] == "1.0.1" and out.same_contract  # a locator repair
    op_steps = doc["operations"]["post_photo"]["steps"]
    assert op_steps[2] == {"type": "press", "key": "Escape", "publishes": False}  # inserted into the list
    assert op_steps[3]["alternates"] == [{"role": "button", "name": "Create", "within": {"role": "main"}}]
    assert op_steps[6]["label"] == "share"
    assert op_steps[6]["alternates"] == [{"role": "button", "name": "Publish", "within": {"role": "dialog"}}]
    original = json.loads((source / "connector.json").read_text())
    assert original["version"] == "1.0.0" and "alternates" not in json.dumps(original)  # the source is untouched


def test_what_cannot_be_mapped_to_connector_json_is_refused_and_named(tmp_path):
    h = Harness(tmp_path)
    source, fv = install(tmp_path, h)
    banner = {"op": "add_interruption", "interruption": {
        "name": "cookies", "when": {"role": "dialog", "name": "Cookies"},
        "steps": [{"type": "click", "locator": {"role": "button", "name": "OK", "within": {"role": "dialog"}},
                   "publishes": False}]}}
    rp = connector_repair(h, fv, banner)
    with pytest.raises(InvalidRequest, match="no interruptions"):
        export_repair(h.runtime.require("repairs"), rp, source, tmp_path / "o", sites=SITES)
    with pytest.raises(InvalidRequest, match="preflight the compiler adds"):
        operation_path("5", 5)
    with pytest.raises(InvalidRequest, match="this patch inserted"):
        operation_path("4.before.0", 5)
    assert operation_path("6", 5) == "5" and operation_path("2", 5) == "2" and operation_path("7.then.1", 5) == "6.then.1"


def test_a_connector_repair_is_never_accepted_as_a_flow_version(tmp_path):
    h = Harness(tmp_path)
    _, fv = install(tmp_path, h)
    rp = connector_repair(h, fv, {"op": "add_alternate", "path": "2",
                                  "locator": {"role": "button", "name": "Create", "within": {"role": "main"}}})
    with pytest.raises(InvalidRequest, match="connector repair export"):
        h.runtime.require("repairs").plan_accept(rp["id"])
    assert Principal  # the owner installs the override; nothing here saves a connector.* flow
