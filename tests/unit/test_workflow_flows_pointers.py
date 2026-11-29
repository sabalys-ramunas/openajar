"""Item 3 of the second round on the agent task suite of 2026-11-28 (test_haiku_paths_round_two.py): "our routine"
sent agents to the workflow tools, whose list was empty because the owner's routines are flows. f03 and f07
Sonnet built a workflow around the flow, f06 Haiku said no routine existed, f10 Haiku saved a workflow with no
operation instead of recording a flow. The workflow tools now say where the flows are."""

from __future__ import annotations

import pytest
from test_workflow_access import POST, READ, ToolCtx, node  # noqa: F401 - the fixture
from workflow_support import action, workflow

from openajar.core.errors import InvalidRequest
from openajar.runner.workflows import tools as wf_tools


async def test_an_empty_workflow_list_says_the_routines_are_flows(node):  # noqa: F811
    listed = await wf_tools.workflow_list(ToolCtx(node))
    assert listed["workflows"] == [] and "flows_list" in listed["note"] and "flow_run" in listed["note"]
    assert "flow_record_start" in listed["note"] and "—" not in listed["note"]
    node.wf.save(workflow(action("look", READ)), wf_tools._actor(ToolCtx(node)))
    assert "note" not in await wf_tools.workflow_list(ToolCtx(node))


async def test_the_catalog_says_a_flow_runs_once_with_flow_run(node):  # noqa: F811
    catalog = await wf_tools.workflow_catalog(ToolCtx(node))
    assert any(op["id"] == POST for op in catalog["operations"])
    assert "flow_run(name=<its id>)" in catalog["flows"]


async def test_a_step_with_no_operation_says_to_record_a_flow(node):  # noqa: F811
    with pytest.raises(InvalidRequest) as e:
        await wf_tools.workflow_save(ToolCtx(node), definition=workflow(
            {"id": "post", "kind": "action", "label": "post the update", "operation": "tag:post.publish"}))
    assert e.value.message.startswith('Choose what "post the update" does.')
    assert "flow_record_start" in e.value.message and e.value.problems[0]["code"] == "unknown_operation"
