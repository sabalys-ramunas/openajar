"""A repair written into a flow file in git (docs/design/rescue.md 5.3, way 2), offline.

`patch_file_text` changes only what the repair changed. A file in the canonical form (what
`openajar flows pull` writes) becomes the patched flow's canonical bytes. A file with comments or a
layout of its own keeps both everywhere outside the changed parts: each top-level step the repair
changed (a step it relocates, the step steps are inserted before, a step it removes; for a step inside
a branch or a for_each, the top-level step that holds it) is written again in the canonical form, and
an added interruption goes into `interruptions` (written again in the canonical form when the file
has one, put right after `steps` when it has none). A comment inside a part written again is not
kept, and `Applied.kept` says which lines those were. When the file cannot be edited in place (the
steps are one flow-style list, or the result would not read as the patched flow), it is written
whole in the canonical form and `kept` says so.

`add_case` adds the case `openajar flows test` runs: the repair's recording, its params, and the
status the rescued run ended with. On the old flow the step fails, so the case fails; on the patched
flow it passes.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from openajar.core.errors import InvalidRequest
from openajar.runner.flowdoc import FlowDefinition
from openajar.runner.flowfiles import (
    RECORDING_SUFFIX,
    SUFFIX,
    TEST_SUFFIX,
    diff_text,
    dump_yaml,
    load_yaml,
    render,
)
from openajar.runner.flows import parse_definition

EXPECTED = {"proven": "succeeded_verified", "unproven": "succeeded_unverified"}


@dataclass
class Applied:
    flow_file: Path
    text: str
    kept: str
    diff: str
    recording: Path | None = None
    test_file: Path | None = None
    notes: list[str] = field(default_factory=list)


# ---------------------------------------------------------------- the flow file


def patch_file_text(text: str, old: FlowDefinition, new: FlowDefinition) -> tuple[str, str]:
    """(the file's new text, what of the old text was kept), for a file that holds `old`."""
    canon_old, canon_new = render(old), render(new)
    if text == canon_old:
        return canon_new, "the file was in the canonical form; it is now the patched flow's, byte for byte"
    try:
        out, dropped, parts = _splice(text, old, new, canon_new)
        if parse_definition(load_yaml(out, "")).content_hash() != new.content_hash():
            raise InvalidRequest("the edited file would not read as the patched flow")
    except (InvalidRequest, yaml.YAMLError, ValueError, KeyError, IndexError) as e:
        why = getattr(e, "message", None) or str(e).splitlines()[0]
        return canon_new, (f"the file was written whole in the canonical form, so its comments and layout were not "
                           f"kept ({why})")
    kept = f"kept byte for byte: everything but {', '.join(parts)}, which {'is' if len(parts) == 1 else 'are'} " \
           "written in the canonical form"
    if dropped:
        kept += "; comments inside it that are not kept: " + "; ".join(dropped)
    return out, kept


def _splice(text: str, old: FlowDefinition, new: FlowDefinition, canon_new: str) -> tuple[str, list[str], list[str]]:
    lines = text.splitlines()
    canon = canon_new.splitlines()
    mine, theirs = _root(text), _root(canon_new)
    a, b = old.canonical(), new.canonical()
    edits: list[tuple[int, int, list[str]]] = []  # (first line, last line, replacement), in the file
    parts: list[str] = []
    steps, canon_steps = _value(mine, "steps"), _value(theirs, "steps")
    if not isinstance(steps, yaml.SequenceNode) or steps.flow_style or len(steps.value) != len(a["steps"]):
        raise InvalidRequest("the file's steps are not a block list of the flow's steps")
    for i, (x, y) in enumerate(zip(a["steps"], b["steps"], strict=True)):
        if x == y:
            continue
        item, want = steps.value[i], canon_steps.value[i]
        first, last = item.start_mark.line, _last_line(item, lines)
        block = _shift(canon[want.start_mark.line:_last_line(want, canon) + 1],
                       item.start_mark.column - want.start_mark.column)
        edits.append((first, last, block))
        parts.append(f"step {i}")
    if a.get("interruptions") != b.get("interruptions"):
        edits.append(_interruptions(mine, theirs, lines, canon, steps))
        parts.append("interruptions")
    dropped: list[str] = []
    for first, last, block in sorted(edits, key=lambda e: e[0], reverse=True):
        dropped += [f"line {n + 1}: {lines[n].strip()}" for n in range(first, last + 1)
                    if lines[n].strip().startswith("#") or " #" in lines[n]]
        lines[first:last + 1] = block
    return "\n".join(lines) + "\n", sorted(dropped), parts


def _interruptions(mine: yaml.MappingNode, theirs: yaml.MappingNode, lines: list[str], canon: list[str],
                   steps: yaml.Node) -> tuple[int, int, list[str]]:
    key, want = _key(theirs, "interruptions")
    if key is None or want is None:
        raise InvalidRequest("the patched flow has no interruptions to write")
    have_key, have = _key(mine, "interruptions")
    if have_key is not None and have is not None:
        block = _shift(canon[key.start_mark.line:_last_line(want, canon) + 1],
                       have_key.start_mark.column - key.start_mark.column)
        return have_key.start_mark.line, _last_line(have, lines), block
    at = _last_line(steps, lines) + 1  # right after the steps, as the canonical form puts it
    block = _shift(canon[key.start_mark.line:_last_line(want, canon) + 1], _key_column(mine) - key.start_mark.column)
    return at, at - 1, block


def _root(text: str) -> yaml.MappingNode:
    node = yaml.compose(text, Loader=yaml.SafeLoader)
    if not isinstance(node, yaml.MappingNode) or node.flow_style:
        raise InvalidRequest("the file is not a block mapping")
    return node


def _key(node: yaml.MappingNode, name: str) -> tuple[yaml.Node | None, yaml.Node | None]:
    for k, v in node.value:
        if isinstance(k, yaml.ScalarNode) and k.value == name:
            return k, v
    return None, None


def _value(node: yaml.MappingNode, name: str) -> Any:
    return _key(node, name)[1]


def _key_column(node: yaml.MappingNode) -> int:
    return node.value[0][0].start_mark.column if node.value else 0


def _last_line(node: yaml.Node, lines: list[str]) -> int:
    """The last line that holds part of `node` (a block collection's end mark lies past its trailing
    comments and blank lines, so it is read from the scalars inside)."""
    last = _end(node)
    while last > node.start_mark.line and (not lines[last].strip() or lines[last].lstrip().startswith("#")):
        last -= 1
    return last


def _end(node: yaml.Node) -> int:
    if isinstance(node, yaml.ScalarNode) or getattr(node, "flow_style", False):
        m = node.end_mark
        return m.line - 1 if m.column == 0 and m.line > node.start_mark.line else m.line
    children: list[yaml.Node] = []
    if isinstance(node, yaml.MappingNode):
        children = [n for pair in node.value for n in pair]
    elif isinstance(node, yaml.SequenceNode):
        children = list(node.value)
    return max([_end(c) for c in children] or [node.start_mark.line])


def _shift(block: list[str], by: int) -> list[str]:
    if by >= 0:
        return [(" " * by + line) if line.strip() else line for line in block]
    return [line[-by:] if line[:-by].strip() == "" else line for line in block]


# ---------------------------------------------------------------- the test case


def case_for(repair: dict[str, Any], recording_name: str) -> dict[str, Any]:
    failure = repair.get("failure") or {}
    what = " ".join(str(failure[k]) for k in ("code",) if failure.get(k))
    name = f"repair {repair['id']}: step {failure.get('path', '?')} {what}".strip()
    return {"name": name, "recording": recording_name, "params": repair.get("test_params") or {},
            "expect": {"status": EXPECTED.get(repair.get("state", ""), "succeeded_verified")}}


def add_case(test_file: Path, flow_id: str, case: dict[str, Any]) -> str:
    """Add `case` to the flow's test file (made when missing). Its comments are kept: the case goes
    after the last one. Returns what was done, in words."""
    if not test_file.exists():
        test_file.write_text(dump_yaml({"flow": flow_id, "cases": [case]}), encoding="utf-8")
        return f"wrote {test_file.name} with the case"
    text = test_file.read_text(encoding="utf-8")
    data = load_yaml(text, str(test_file))
    cases = data.get("cases") if isinstance(data, dict) else None
    if isinstance(cases, list) and any(isinstance(c, dict) and c.get("name") == case["name"] for c in cases):
        return f"{test_file.name} has the case already"
    root = _root(text)
    node = _value(root, "cases")
    if not isinstance(node, yaml.SequenceNode) or node.flow_style or not node.value:
        whole = {"flow": flow_id, "cases": [*(cases if isinstance(cases, list) else [data]), case]}
        test_file.write_text(dump_yaml(whole), encoding="utf-8")
        return f"wrote {test_file.name} again in the canonical form with the case added (its comments were not kept)"
    lines = text.splitlines()
    at = _last_line(node, lines) + 1
    block = dump_yaml([case]).splitlines()
    lines[at:at] = _shift(block, node.value[-1].start_mark.column - 2)
    test_file.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return f"added the case to {test_file.name}"


# ---------------------------------------------------------------- all of it


def write_repair(flow_file: Path, current: FlowDefinition, patched: FlowDefinition, repair: dict[str, Any]) -> Applied:
    """Write the repair next to its flow: the flow file patched, the recording, the test case."""
    text = flow_file.read_text(encoding="utf-8")
    if current.content_hash() == patched.content_hash():
        new_text, kept = text, "the file holds the patched flow already; it was left as it is"
    else:
        new_text, kept = patch_file_text(text, current, patched)
    out = Applied(flow_file, new_text, kept, diff_text(text, new_text, str(flow_file), str(flow_file)))
    if new_text != text:
        flow_file.write_text(new_text, encoding="utf-8")
    recording = repair.get("recording")
    if not recording:
        out.notes.append("the repair kept no pages, so no recording or test case was written")
        return out
    out.recording = flow_file.with_name(f"{patched.id}.{repair['id']}{RECORDING_SUFFIX}")
    out.recording.write_text(dump_yaml({"format": 1, **recording}), encoding="utf-8")
    out.test_file = flow_file.with_name(patched.id + TEST_SUFFIX)
    out.notes.append(add_case(out.test_file, patched.id, case_for(repair, out.recording.name)))
    return out


def flow_file_of(root: Path, flow_id: str) -> Path | None:
    """The flow's file under `root` (a folder of flows, or the file itself)."""
    if root.is_file():
        return root if root.name == flow_id + SUFFIX else None
    found = sorted(root.rglob(flow_id + SUFFIX))
    return found[0] if found else None
