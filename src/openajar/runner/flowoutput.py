"""What a plain flow's run returns: the records its extract steps read, under the names `outputs` gives them.

A flow an agent or a person saved reads a list (an extract, alone or inside a for_each) and names it in
`outputs` ({"articles": "article"}). The run's `output` is then, as a connector's is:

    {"data": {"articles": {"items": [...], "count": 5, "total": 5, "truncated": false}},
     "untrusted_fields": ["articles.items[].title", ...], "private_fields": [...],
     "truncated": false, "checked": true, "source": {...}}

Only the fields the extract declares leave the run, typed and capped (runner.readvalues), never a page,
an outline or a body. Every field a page wrote is untrusted: a field is trusted only when its `format` holds
it to a shape (date-time, integer, number), whatever its `untrusted` mark says, because a flow's author can be
an agent and a page's words can carry orders. `run_status`, `flow_run` and a flow's own tool label the caller
with them (runner.connectors.taint.label_context), as a snapshot of the same page would.

`checked`: every list an output names passed its step's checks (runner.steps.ExtractStep.checked). For a flow
that only reads, that is the proof: the run ends `succeeded_verified`, as a connector's read does.
"""

from __future__ import annotations

from typing import Any

from openajar.runner.execution import ExecState
from openajar.runner.readvalues import OUTPUT_CAP, cap_output
from openajar.runner.steps import ExtractStep, iter_steps

SHAPED = frozenset({"date-time", "integer", "number"})


def extract_steps(definition: Any) -> dict[str, ExtractStep]:
    """save_as -> the extract step that saves it, anywhere in the flow (a for_each's body too)."""
    return {s.save_as: s for _, s in iter_steps(definition.steps) if isinstance(s, ExtractStep)}


def is_checked(definition: Any) -> bool:
    """Does every list the flow returns have checks (at least one record, a field that must be there)?"""
    outputs = getattr(definition, "outputs", None) or {}
    steps = extract_steps(definition)
    return bool(outputs) and all(steps[saved].checked for saved in outputs.values() if saved in steps)


def plain_output(state: ExecState, now: str) -> tuple[dict[str, Any] | None, list[str]]:
    """(Run.output, problems) for a plain flow with outputs; (None, []) for one without."""
    outputs = state.flow.outputs or {}
    if not outputs or state.flow.connector is not None:
        return None, []
    steps = extract_steps(state.flow)
    saved = state.scope["vars"]
    data: dict[str, Any] = {}
    untrusted: list[str] = []
    private: list[str] = []
    for name, key in sorted(outputs.items()):
        value = saved.get(key)
        if not isinstance(value, dict):
            value = {"items": [], "count": 0, "total": 0, "truncated": False}  # a loop that ran no time
        data[name] = {k: value.get(k) for k in ("items", "count", "total", "truncated")}
        step = steps[key]
        for field_name, f in sorted(step.fields.items()):
            if f.format not in SHAPED or f.untrusted:
                untrusted.append(f"{name}.items[].{field_name}")
            if f.private:
                private.append(f"{name}.items[].{field_name}")
    data, capped = cap_output(data)
    if data is None:
        return None, [f"data: over the {OUTPUT_CAP // 1024} KB cap with nothing to trim"]
    truncated = capped or any(key in state.truncated for key in outputs.values())
    output = {"data": data, "untrusted_fields": untrusted, "private_fields": private, "truncated": truncated,
              "checked": is_checked(state.flow),
              "source": {"flow": state.flow.id, "flow_version": state.run.flow_version, "lane": state.run.lane,
                         "read_at": now}}
    return state.scrub(output), []
