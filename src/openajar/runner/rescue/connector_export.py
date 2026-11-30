"""A connector flow's repair written back into connector.json (docs/design/rescue.md 5.3, scenario 16).

A compiled `connector.<site>.<op>` flow is the operation's steps with one step added: the preflight
the compiler puts right before the commit step (connectors.compile.compile_operation). So a compiled
top-level step path maps back to the operation's own one to one, but for that preflight:

    compiled i < preflight   ->  operation step i
    compiled i = preflight   ->  none (the compiler writes it from the commit block): refused
    compiled i > preflight   ->  operation step i - 1
    the rest of a path ('.then.0', '.steps.1') is the same in both

What maps and what does not:

    set_locator, add_alternate  the operation's step gets the locator (alternates are a connector
                                step's own field, connectors.steps)
    insert_steps                the steps go into the operation's own list right before the step (a
                                connector step has no `before`), so later steps move down one by one
    remove_step                 the step leaves the operation's list
    add_interruption            refused: an operation has no interruptions; write the dismiss steps
                                into the operation by hand, or keep the flow's rescue
    a path through '.before.'   refused: it names a step this same patch inserted

The patch is first held to the connector's strict rules on the compiled flow (patch.apply), the
operation must compile to exactly the repair's base, and the result must compile again. The version's
patch number goes up by one, so installing it replaces the installed one as an upgrade. A catalog
connector (installed from the signed catalog or the repository) is never changed in place: the result
goes to another directory, the owner's local override (docs/design/connectors.md 4.6).
"""

from __future__ import annotations

import copy
import json
import shutil
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from openajar.core.errors import InvalidRequest
from openajar.runner.connectors.compile import (
    CONNECTOR_FILE,
    ConnectorInvalid,
    compile_connector,
    compile_operation,
    load_connector,
    parse_connector,
)
from openajar.runner.names import CONNECTOR_PREFIX, is_connector_id
from openajar.runner.rescue.patch import AddInterruption, InsertSteps, RemoveStep, apply, parse_ops


@dataclass
class Exported:
    path: Path
    connector: str
    operation: str
    version: str
    same_contract: bool


def export_repair(svc: Any, repair: dict[str, Any], source: Path, out: Path | None, *,
                  sites: Any = None) -> Exported:
    """Write `repair` (a RepairService row) into the connector at `source`; see the module docstring."""
    flow = repair["flow"]
    if not is_connector_id(flow):
        raise InvalidRequest(f"repair {repair['id']} is for flow {flow}, not a connector operation: "
                             "write it into the flow file with `openajar flows repair apply`")
    key, _, operation = flow.removeprefix(CONNECTOR_PREFIX).partition(".")
    base = svc.base_of(repair)
    doc, root = load_connector(source)
    root = root.resolve()
    if doc.get("connector") != key or operation not in (doc.get("operations") or {}):
        raise InvalidRequest(f"{root / CONNECTOR_FILE} is not connector {key} with operation {operation}")
    compiled, _ = compile_operation(parse_connector(doc), operation, parse_connector(doc).operations[operation])
    if compiled.implementation != repair["base"]:
        raise InvalidRequest(f"{root / CONNECTOR_FILE} compiles {key}.{operation} to {compiled.implementation}, not "
                             f"the version repair {repair['id']} was made for ({repair['base']}): export from that "
                             "version of the connector")
    apply(base.definition, repair["ops"])  # the connector's strict rules, on the compiled flow
    new_doc = copy.deepcopy(doc)
    preflight = next((i for i, s in enumerate(base.definition.steps) if s.type == "preflight"), None)
    map_ops(new_doc["operations"][operation]["steps"], repair["ops"], preflight)
    new_doc["version"] = bump(str(doc["version"]))
    try:
        recompiled = compile_connector(new_doc, root=root, sites=sites)
    except ConnectorInvalid as e:
        raise InvalidRequest(f"the exported connector does not compile: {e.message}") from e
    target = _target(root, out, base.saved_by or {})
    if target != root:
        if not target.exists():
            shutil.copytree(root, target)
        target.mkdir(parents=True, exist_ok=True)
    path = target / CONNECTOR_FILE
    path.write_text(json.dumps(new_doc, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return Exported(path, key, operation, new_doc["version"],
                    recompiled.operations[operation].contract == compiled.contract)


def map_ops(steps: list[Any], ops: list[Any], preflight: int | None) -> None:
    """Apply the patch's operations to an operation's own steps (dicts), in place; InvalidRequest names
    every operation that cannot be mapped."""
    refused: list[str] = []
    inserts: list[tuple[list[Any], int, list[dict[str, Any]]]] = []
    removals: list[tuple[list[Any], int]] = []
    for n, op in enumerate(parse_ops(ops)):
        where = f"operation {n} ({op.op})"
        if isinstance(op, AddInterruption):
            refused.append(f"{where}: an operation in connector.json has no interruptions; write the steps that get "
                           f"past {op.interruption.when.describe()} into the operation by hand")
            continue
        try:
            container, i = _find(steps, operation_path(op.path, preflight))
        except InvalidRequest as e:
            refused.append(f"{where}: {e.message}")
            continue
        if isinstance(op, InsertSteps):
            inserts.append((container, i, [_plain(s) for s in op.steps]))
        elif isinstance(op, RemoveStep):
            removals.append((container, i))
        else:
            _relocate(container[i], op)
    if refused:
        raise InvalidRequest("the repair cannot be written into connector.json: " + "; ".join(refused))
    changes: dict[int, tuple[list[Any], dict[int, list[Any]], set[int]]] = {}
    for container, i, added in inserts:
        changes.setdefault(id(container), (container, {}, set()))[1].setdefault(i, []).extend(added)
    for container, i in removals:
        changes.setdefault(id(container), (container, {}, set()))[2].add(i)
    for container, added_at, removed in changes.values():
        for i in sorted(set(added_at) | removed, reverse=True):  # from the end, so no index moves
            if i in removed:
                del container[i]
            container[i:i] = added_at.get(i, [])


def operation_path(path: str, preflight: int | None) -> str:
    """A compiled flow's step path as the operation's own (see the module docstring)."""
    parts = path.split(".")
    if "before" in parts:
        raise InvalidRequest(f"step {path} is a step this patch inserted, and connector.json has no such step")
    top = int(parts[0])
    if preflight is not None and top == preflight:
        raise InvalidRequest(f"step {path} is the preflight the compiler adds from the commit block")
    if preflight is not None and top > preflight:
        top -= 1
    return ".".join([str(top), *parts[1:]])


def _find(steps: list[Any], path: str) -> tuple[list[Any], int]:
    parts = path.split(".")
    cur = steps
    for n in range(0, len(parts), 2):
        i = int(parts[n])
        if i >= len(cur):
            raise InvalidRequest(f"the operation has no step {path}")
        if n + 1 == len(parts):
            return cur, i
        nxt = cur[i].get(parts[n + 1])
        if not isinstance(nxt, list):
            raise InvalidRequest(f"the operation has no step {path}")
        cur = nxt
    raise InvalidRequest(f"the operation has no step {path}")


def _plain(step: Any) -> dict[str, Any]:
    """An inserted step as a connector author writes it: its type, then only what is not a default."""
    return {"type": step.type, **step.model_dump(mode="json", by_alias=True, exclude_none=True, exclude_defaults=True)}


def _relocate(step: dict[str, Any], op: Any) -> None:
    new = op.locator.model_dump(mode="json", by_alias=True, exclude_none=True, exclude_defaults=True)
    alts = [a for a in step.get("alternates") or [] if a != new]
    if op.op == "set_locator":
        step["locator"] = new
    else:
        alts.append(new)
    if alts:
        step["alternates"] = alts
    else:
        step.pop("alternates", None)


def bump(version: str) -> str:
    major, minor, patch = (int(x) for x in version.split("."))
    return f"{major}.{minor}.{patch + 1}"


def _target(root: Path, out: Path | None, saved_by: dict[str, Any]) -> Path:
    catalog = saved_by.get("kind") == "catalog"
    target = (out or root).resolve()
    if catalog and target == root.resolve():
        raise InvalidRequest("the installed operation is a catalog connector, which is never changed in place: "
                             "give --out, a directory for your local override")
    return target
