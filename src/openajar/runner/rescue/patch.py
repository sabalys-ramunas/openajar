"""Patches: the operations a fix becomes, applied to one flow version (docs/design/rescue.md 5.1).

A patch is `{flow, base, ops}`: the flow id, the content hash of the version it was made against,
and a short list of operations addressed by step path:

    set_locator      the step at `path` finds its element with `locator`; the old one is dropped
    add_alternate    `locator` joins the step's alternates (tried in order after the primary)
    add_interruption a new interruption (a cookie banner and how to dismiss it) for the whole flow
    insert_steps     `steps` (click, press, wait_for, pause) run right before the step at `path`
    remove_step      the step at `path` (a wait_for, scroll_to or pause) no longer does anything
    add_list_alternate, set_extract_wait, set_extract_scroll
                     an extract's list read another way, waited for longer, or scrolled (rescue/lists.py)

How a patch addresses steps, and why no path ever moves
--------------------------------------------------------

A step's path ('7', '5.then.0', '6.steps.1') is how the run journal, a resume, a patch and a
repair's statistics name it, so a patch never renumbers a step that already exists:

- Inserted steps are kept in a `before` list on the step they precede, never spliced into the
  list. Steps inserted before step 7 are '7.before.0', '7.before.1', ...; step 7 stays '7' and
  step 8 stays '8'. A run that journaled steps 0 to 6 and failed at 7 goes on under the patched
  flow: 0 to 6 keep their journal, the new steps run as '7.before.<i>', then step 7 runs again.
  The same holds inside a branch arm or a for_each body ('6.steps.1.before.0'; in the journal
  '6.each2.1.before.0'), where earlier iterations have journaled the body's paths already. A later
  insert before the same step adds to the end of its `before` list, so those paths stay too.
- A removed step becomes a pause labelled 'removed: ...' in the same place (it keeps any steps inserted
  before it), so the steps after it keep their paths: of 0 ms, or for a removed wait_for of its timeout
  (D7.5), since what it waited for may need that long on another run.
- An interruption is added to the end of the flow's `interruptions`, so the ones there keep their
  place ('interruptions.<k>.steps.<i>', steps.interruption_steps).

The patched definition is the saved one too: a repair accepted as a new version, or written into
the YAML file in git, holds the same `before` lists and pauses, so its paths are the paths the
journal and the repair's evidence used, and the file's diff shows only the steps that changed.

Because no operation moves a path, every operation of a patch addresses the version the patch was
made against (`base`), whatever came before it in the patch. The one exception is a path that an
earlier operation of the same patch made ('7.before.0' after an insert before 7): it is resolved in
order, and `rebase` checks it like any other path.

Everything is pure: `apply` never changes the definition it is given, and its result is parsed by
flows.parse_definition, the check every saved flow passes, then held to check_fix_scope. Every
refusal is a PatchRefused whose `reason` says which kind it is (REASONS).
"""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Sequence
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, BaseModel, Field, TypeAdapter, ValidationError, model_validator

from openajar.core.errors import InvalidRequest
from openajar.core.locator import Locator, StrictModel
from openajar.runner.connectors.steps import is_structural
from openajar.runner.flowdoc import FlowDefinition
from openajar.runner.flows import parse_definition, validation_message
from openajar.runner.rescue.lists import (
    AddListAlternate,
    ListOpRefused,
    SetExtractScroll,
    SetExtractWait,
    apply_list_op,
    same_extract,
)
from openajar.runner.steps import (
    ACTION_TYPES,
    FIX_STEP_TYPES,
    LOCATOR_STEP_TYPES,
    MAX_ALTERNATES,
    MAX_BEFORE,
    MAX_INTERRUPTIONS,
    Interruption,
    Step,
    check_added_steps,
    may_publish,
    static_path,
    step_at,
)

MAX_OPS = 20
# why a patch was refused (PatchRefused.reason)
REASONS = (
    "invalid",          # not a patch, or the patched flow is not a valid flow (the message says where)
    "bad_path",         # the path names no step of the flow
    "wrong_step",       # the step there cannot take this operation
    "duplicate",        # the locator or the interruption is there already
    "limit",            # more alternates, inserted steps, interruptions or operations than allowed
    "out_of_scope",     # the result differs in something a fix may not change (check_fix_scope)
    "connector_rule",   # a compiled connector flow's strict rules (structural commit path, inputs)
    "wrong_base",       # the patch is for another flow or another version: rebase it
    "rebase_conflict",  # the newer version no longer holds the steps the patch addresses
)
REMOVABLE_TYPES = frozenset({"wait_for", "scroll_to", "pause"})
REMOVED_PREFIX = "removed: "
_PATH_RE = re.compile(r"^\d{1,3}(?:\.(?:then|else|steps|before)\.\d{1,3})*$")
_CHILD_KEYS = ("then", "else", "steps")


class PatchRefused(InvalidRequest):
    """A patch that cannot be applied or rebased. `reason` is one of REASONS, `message` says why in
    plain words. It is an InvalidRequest on every surface (code `invalid`): the reason is for the
    rescue and repair code, which tells the rescuer or the owner what to send instead."""

    def __init__(self, reason: str, message: str):
        if reason not in REASONS:
            raise ValueError(f"unknown patch refusal reason {reason!r}")
        super().__init__(message)
        self.reason = reason


# ---------------------------------------------------------------- the operations


def _step_path(value: str) -> str:
    path = static_path(value.strip())  # a journal path ('6.each2.1') names the definition's step
    if not _PATH_RE.fullmatch(path):
        raise ValueError(f"{value!r} is not a step path like '7', '5.then.0', '6.steps.1' or '7.before.0'")
    return path


StepPath = Annotated[str, AfterValidator(_step_path)]


class SetLocator(StrictModel):
    """The step at `path` finds its element with `locator` from now on. The old locator is dropped,
    and the new one leaves the alternates if it was one of them."""

    op: Literal["set_locator"]
    path: StepPath
    locator: Locator


class AddAlternate(StrictModel):
    """`locator` is added to the end of the step's alternates, after the primary and the ones there."""

    op: Literal["add_alternate"]
    path: StepPath
    locator: Locator


class AddInterruption(StrictModel):
    """A new interruption, added to the end of the flow's interruptions."""

    op: Literal["add_interruption"]
    interruption: Interruption


class InsertSteps(StrictModel):
    """`steps` run right before the step at `path`: they go to the end of its `before` list."""

    op: Literal["insert_steps"]
    path: StepPath
    steps: list[Step] = Field(min_length=1, max_length=MAX_BEFORE)

    @model_validator(mode="after")
    def _kinds(self) -> InsertSteps:
        check_added_steps(self.steps, "inserted step")
        return self


class RemoveStep(StrictModel):
    """The step at `path` becomes a pause of 0 ms labelled 'removed: ...', in the same place."""

    op: Literal["remove_step"]
    path: StepPath


Op = Annotated[SetLocator | AddAlternate | AddInterruption | InsertSteps | RemoveStep | AddListAlternate | SetExtractWait
              | SetExtractScroll, Field(discriminator="op")]
_OPS: TypeAdapter[list[Any]] = TypeAdapter(list[Op])


class Patch(StrictModel):
    """Operations on one flow version: `base` is that version's content hash."""

    flow: str = Field(min_length=1, max_length=200)
    base: str = Field(pattern=r"^sha256:[0-9a-f]{16}$")
    ops: list[Op] = Field(min_length=1, max_length=MAX_OPS)


def parse_ops(ops: Sequence[Any]) -> list[Any]:
    """Operations as models (dicts or models in), each a fresh copy. PatchRefused when one is not valid."""
    if isinstance(ops, str | bytes) or not isinstance(ops, Sequence):
        raise PatchRefused("invalid", "ops is a list of operations")
    if not ops:
        raise PatchRefused("invalid", "a patch holds at least one operation")
    if len(ops) > MAX_OPS:
        raise PatchRefused("limit", f"a patch holds at most {MAX_OPS} operations, not {len(ops)}")
    raw = [_dump(o) if isinstance(o, BaseModel) else o for o in ops]
    try:
        return _OPS.validate_python(raw)
    except ValidationError as e:
        raise PatchRefused("invalid", f"invalid patch operation: {validation_message(e)}") from e


def parse_patch(data: Patch | dict[str, Any]) -> Patch:
    """A patch document as a Patch (a fresh copy). PatchRefused when it is not one."""
    raw = _dump(data) if isinstance(data, BaseModel) else data
    if not isinstance(raw, dict):
        raise PatchRefused("invalid", "a patch is an object with flow, base and ops")
    try:
        return Patch.model_validate(raw)
    except ValidationError as e:
        raise PatchRefused("invalid", f"invalid patch: {validation_message(e)}") from e


def dedupe_key(patch: Patch | dict[str, Any]) -> str:
    """The same for two patches with the same flow, base and operations (in order), however they
    were written (a default spelled out or left out): one repair with a count, not two."""
    blob = json.dumps(_dump(parse_patch(patch)), sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "sha256:" + hashlib.sha256(blob.encode()).hexdigest()[:16]


# ---------------------------------------------------------------- applying


def apply(definition: FlowDefinition, ops: Sequence[Any]) -> FlowDefinition:
    """The flow with `ops` applied, as a new FlowDefinition; `definition` is never changed. The result
    is parsed as a saved flow is (flows.parse_definition), held to check_fix_scope and, for a compiled
    connector flow, to the connector's strict rules. Raises PatchRefused for every refusal."""
    parsed = parse_ops(ops)
    doc = definition.canonical()  # a fresh copy
    for n, op in enumerate(parsed):
        _apply_op(doc, op, n)
    try:
        result = parse_definition(doc)
    except InvalidRequest as e:
        raise PatchRefused("invalid", f"the patched flow is not valid: {e.message}") from e
    check_fix_scope(definition, result)
    if result.connector is not None:
        _connector_rules(result, parsed)
    return result


def apply_patch(definition: FlowDefinition, patch: Patch | dict[str, Any]) -> FlowDefinition:
    """apply() for a whole patch, refused (wrong_base) unless it was made for this flow version."""
    p = parse_patch(patch)
    if p.flow != definition.id:
        raise PatchRefused("wrong_base", f"the patch is for flow {p.flow}, not {definition.id}")
    version = definition.content_hash()
    if p.base != version:
        raise PatchRefused("wrong_base", f"the patch was made for version {p.base}, not {version}: rebase it first")
    return apply(definition, p.ops)


def _dump(model: BaseModel) -> Any:
    return model.model_dump(mode="json", by_alias=True, exclude_none=True)


def _apply_op(doc: dict[str, Any], op: Any, n: int) -> None:
    where = f"operation {n} ({op.op})"
    if isinstance(op, AddInterruption):
        have = list(doc.get("interruptions") or [])
        if any(i.get("name") == op.interruption.name for i in have):
            raise PatchRefused("duplicate", f"{where}: the flow already has an interruption named "
                                            f"{op.interruption.name!r}")
        if len(have) >= MAX_INTERRUPTIONS:
            raise PatchRefused("limit", f"{where}: a flow has at most {MAX_INTERRUPTIONS} interruptions")
        doc["interruptions"] = [*have, _dump(op.interruption)]
        return
    container, i = _find(doc["steps"], op.path, where)
    if isinstance(op, AddListAlternate | SetExtractWait | SetExtractScroll):
        try:
            apply_list_op(container[i], op, where)
        except ListOpRefused as e:
            raise PatchRefused(e.reason, e.message) from e
    elif isinstance(op, SetLocator | AddAlternate):
        _relocate(container[i], op, where)
    elif isinstance(op, InsertSteps):
        _insert(container, i, op, where)
    else:
        container[i] = _removed(container[i], op.path, where)


def _find(steps: list[Any], path: str, where: str) -> tuple[list[Any], int]:
    """(the list that holds the step at `path`, its index there), inside `steps` as dicts."""
    parts = path.split(".")
    cur = steps
    for n in range(0, len(parts), 2):
        i = int(parts[n])
        if i >= len(cur):
            raise PatchRefused("bad_path", f"{where}: the flow has no step {path}")
        if n + 1 == len(parts):
            return cur, i
        step, key = cur[i], parts[n + 1]
        nxt = None
        if (key in ("then", "else") and step.get("type") == "branch") or (
                key == "steps" and step.get("type") == "for_each") or key == "before":
            nxt = step.get(key)
        if not isinstance(nxt, list):
            raise PatchRefused("bad_path", f"{where}: the flow has no step {path}")
        cur = nxt
    raise PatchRefused("bad_path", f"{where}: the flow has no step {path}")  # unreachable: the path regex


def feeds_proof(step: Any) -> bool:
    """A readback step, or a step that saves a value (a baseline a readback compares with): what it finds decides
    whether the run is proven, so a fix never moves it, nor gives it an alternate (a wrong element would then prove
    the run).

    A step whose own readback has no locator reads the element it acts on (review R5). Since round 6 it may be
    moved: its readback is read before it acts on the new element, and it proves the run only when it did not hold
    then and names what the run entered (D7.2, executor and rescue.own_proof); a toggle's "pressed" that any toggle
    meets proves nothing, and the run ends unverified (the real-agent matrix's f10: an agent's own recorded flow
    could not be rescued for a renamed button)."""
    get = step.get if isinstance(step, dict) else lambda k: getattr(step, k, None)
    return get("type") == "readback" or bool(get("save_as"))


def _relocate(step: dict[str, Any], op: SetLocator | AddAlternate, where: str) -> None:
    t = step.get("type")
    if t not in LOCATOR_STEP_TYPES or "locator" not in step:
        raise PatchRefused("wrong_step", f"{where}: step {op.path} ({t}) has no locator a fix can change")
    if feeds_proof(step):
        raise PatchRefused("wrong_step", f"{where}: step {op.path} ({t}) reads what proves the run (a readback, or "
                                         "a value saved for one), and a fix never changes what proves a run")
    new = _dump(op.locator)
    alts = list(step.get("alternates") or [])
    if isinstance(op, SetLocator):
        if new == step["locator"]:
            raise PatchRefused("duplicate", f"{where}: step {op.path} already finds its element with this locator")
        step["locator"] = new
        alts = [a for a in alts if a != new]
    else:
        if new == step["locator"] or new in alts:
            raise PatchRefused("duplicate", f"{where}: step {op.path} already has this locator")
        if len(alts) >= MAX_ALTERNATES:
            raise PatchRefused("limit", f"{where}: step {op.path} already has {MAX_ALTERNATES} alternates, the most "
                                        "a step takes: replace its locator instead (set_locator)")
        alts.append(new)
    if alts:
        step["alternates"] = alts
    else:
        step.pop("alternates", None)


def _insert(container: list[Any], i: int, op: InsertSteps, where: str) -> None:
    step = container[i]
    t = step.get("type")
    if op.path.split(".")[-2:-1] == ["before"]:
        raise PatchRefused("wrong_step", f"{where}: step {op.path} was inserted itself, and steps are inserted only "
                                         "before a step of the flow's own (relocate or remove that one instead)")
    if t == "read_json" or (t == "assert_identity" and _watched(container, i)):
        raise PatchRefused("wrong_step", f"{where}: step {op.path} ({t}) belongs to the page load a read_json "
                                         "watches, and nothing goes between them")
    if i > 0 and container[i - 1].get("type") == "preflight":
        raise PatchRefused("wrong_step", f"{where}: the preflight runs right before step {op.path} (the commit), "
                                         "and nothing goes between them")
    have = list(step.get("before") or [])
    if len(have) + len(op.steps) > MAX_BEFORE:
        raise PatchRefused("limit", f"{where}: at most {MAX_BEFORE} steps are inserted before one step")
    step["before"] = [*have, *(_dump(s) for s in op.steps)]


def _watched(container: list[Any], i: int) -> bool:
    """An assert_identity between a navigate and the read_json that watches its load."""
    for nxt in container[i + 1:]:
        if nxt.get("type") != "assert_identity":
            return nxt.get("type") == "read_json"
    return False


def is_removed(step: Any) -> bool:
    """A step remove_step took out: a pause labelled 'removed: ...' (of 0 ms, or of a removed wait's timeout)."""
    get = step.get if isinstance(step, dict) else lambda k: getattr(step, k, None)
    return get("type") == "pause" and str(get("label") or "").startswith(REMOVED_PREFIX)


def _removed(step: dict[str, Any], path: str, where: str) -> dict[str, Any]:
    t = step.get("type")
    if is_removed(step):
        raise PatchRefused("wrong_step", f"{where}: step {path} is removed already")
    if t not in REMOVABLE_TYPES:
        raise PatchRefused("wrong_step", f"{where}: step {path} is a {t}, and a fix removes only a wait_for, a "
                                         "scroll_to or a pause, never an input, a navigation, a check or a readback")
    if step.get("save_as"):
        raise PatchRefused("wrong_step", f"{where}: step {path} saves {step['save_as']!r}, which a later step may "
                                         "use, so a fix does not remove it")
    what = step.get("label") or " ".join(
        [t, *([Locator.model_validate(step["locator"]).describe()] if step.get("locator") else [])])
    # a removed wait_for waits its whole timeout instead (D7.5, T11): what it waited for (an upload, a save) may still
    # need that long on another run, where the stop's own wait does not give it the time
    ms = int(step.get("timeout_ms", 15_000)) if t == "wait_for" else 0
    out: dict[str, Any] = {"type": "pause", "min_ms": ms, "max_ms": ms, "label": (REMOVED_PREFIX + what)[:200]}
    if step.get("before"):
        out["before"] = step["before"]  # what was inserted before it still runs there
    return out


# ---------------------------------------------------------------- what a fix may change


def check_fix_scope(before: FlowDefinition, after: FlowDefinition) -> None:
    """Refuse (out_of_scope) a result that differs from the original in anything but where existing
    steps find their element (the locator and alternates of a step that takes alternates and feeds no
    proof), interruptions added at the end, steps inserted before a step (click, press, wait_for,
    pause) and steps removed (a wait_for, scroll_to or pause turned into a 'removed' pause). So no
    param, typed value, URL, lane, effect, preflight, readback, condition or assert_identity changes
    through a patch (docs/design/rescue.md, section 2)."""
    old, new = before.canonical(), after.canonical()
    for key in sorted((set(old) | set(new)) - {"steps", "interruptions"}):
        if old.get(key) != new.get(key):
            raise PatchRefused("out_of_scope", f"a fix cannot change the flow's {key}")
    had, has = old.get("interruptions") or [], new.get("interruptions") or []
    if has[:len(had)] != had:
        raise PatchRefused("out_of_scope", "a fix adds interruptions at the end and never changes or removes one")
    _same_steps(old["steps"], new["steps"], "")


def _same_steps(old: list[Any], new: list[Any], prefix: str) -> None:
    if len(old) != len(new):
        where = f" at {prefix.rstrip('.')}" if prefix else ""
        raise PatchRefused("out_of_scope", f"a fix never adds a step to the flow's own lists or takes one out{where}: "
                                           "inserted steps go in a step's `before`, and a removed step becomes a pause")
    for i, (a, b) in enumerate(zip(old, new, strict=True)):
        _same_step(a, b, f"{prefix}{i}")


def _same_step(a: dict[str, Any], b: dict[str, Any], path: str) -> None:
    t = a.get("type")
    if is_removed(b) and not is_removed(a):
        if t not in REMOVABLE_TYPES or a.get("save_as"):
            raise PatchRefused("out_of_scope", f"step {path} ({t}) cannot be removed by a fix")
        _same_before(a, b, path)
        return
    if t != b.get("type"):
        raise PatchRefused("out_of_scope", f"step {path} is a {t}, and a fix cannot make it a {b.get('type')}")
    if t == "extract":  # a list fix: shapes added and a longer wait, never a check (rescue/lists.py)
        problem = same_extract(a, b, path)
        if problem:
            raise PatchRefused("out_of_scope", problem)
        _same_before(a, b, path)
        return
    movable = t in LOCATOR_STEP_TYPES and not feeds_proof(a) and "locator" in a
    skip = {"before", *_CHILD_KEYS, *(("locator", "alternates") if movable else ())}
    rest_a = {k: v for k, v in a.items() if k not in skip}
    rest_b = {k: v for k, v in b.items() if k not in skip}
    if rest_a != rest_b:
        changed = sorted(k for k in set(rest_a) | set(rest_b) if rest_a.get(k) != rest_b.get(k))
        raise PatchRefused("out_of_scope", f"a fix cannot change {', '.join(changed)} of step {path} ({t})")
    if movable and "locator" not in b:
        raise PatchRefused("out_of_scope", f"a fix cannot take the locator off step {path} ({t})")
    for key in _CHILD_KEYS:
        if key in a or key in b:
            _same_steps(a.get(key) or [], b.get(key) or [], f"{path}.{key}.")
    _same_before(a, b, path)


def _same_before(a: dict[str, Any], b: dict[str, Any], path: str) -> None:
    had, has = a.get("before") or [], b.get("before") or []
    if len(has) < len(had):
        raise PatchRefused("out_of_scope", f"a fix never takes out a step inserted before step {path}: it becomes a pause")
    for j, (x, y) in enumerate(zip(had, has[:len(had)], strict=True)):
        _same_step(x, y, f"{path}.before.{j}")
    for j, y in enumerate(has[len(had):], start=len(had)):
        if y.get("type") not in FIX_STEP_TYPES:
            raise PatchRefused("out_of_scope", f"step {path}.before.{j} is a {y.get('type')}: a fix inserts only "
                                               "click, press, wait_for and pause")


def added_publishing_step(definition: FlowDefinition, op: Any) -> bool:
    """Does this operation add a step that may publish (an inserted click or press, or one inside a new
    interruption)? Every added input step may: its marks come from no owner (a rescuer's `publishes` is
    never kept, rescue/fixes.py), and nothing at the request level stops a plain flow's click from
    publishing (docs/design/rescue.md 13, D2). The one exception is a compiled connector flow, whose run
    the lane's egress guard holds to its one declared commit request (node.egress.FlowCommit): there the
    node marks an added click "publishes": false, and that mark holds."""
    if isinstance(op, InsertSteps):
        added = op.steps
    elif isinstance(op, AddInterruption):
        added = op.interruption.steps
    else:
        return False
    connector = definition.connector is not None
    return any(s.type in ACTION_TYPES and not (connector and getattr(s, "publishes", None) is False) for s in added)


def touches_publishing_step(definition: FlowDefinition, patch: Patch | Sequence[Any], owner_saved: bool) -> bool:
    """Does this patch touch a step that may publish? One of its operations addresses a step that may
    publish (steps.may_publish: an input step, unless the owner marked it "publishes": false), whether it
    changes that step's locator or inserts steps right before it, or addresses an inserted step that may
    publish, or it adds a step that may publish (an inserted click or press, an interruption's:
    added_publishing_step), whatever the flow's effect already is. Nobody is asked because of it (D6): a
    repair records it (`touches_publishing`) for the panel and the owner to read."""
    ops = patch.ops if isinstance(patch, Patch) else parse_ops(patch)
    for n, op in enumerate(ops):
        if added_publishing_step(definition, op):
            return True
        path = getattr(op, "path", None)
        if path is None:
            continue
        step = _step_or_none(definition, path)
        if step is None and n:  # a path an earlier operation of this patch made
            step = _step_or_none(apply(definition, ops[:n]), path)
        if step is not None and may_publish(step, owner_saved=owner_saved):
            return True
    return False


def _step_or_none(definition: FlowDefinition, path: str) -> Any:
    try:
        return step_at(definition.steps, path)
    except (KeyError, IndexError, ValueError):
        return None


# ---------------------------------------------------------------- rebasing


def rebase(patch: Patch | dict[str, Any], old_definition: FlowDefinition, new_definition: FlowDefinition) -> Patch:
    """The patch moved from the version it was made for (`old_definition`, its `base`) onto a newer
    version of the same flow. Refused (rebase_conflict) unless every path it addresses still holds a
    step of the same type with the same primary locator, checked in order as the operations apply
    (so a path an earlier operation made is checked in the newer version too), and the result is a
    valid patched flow. The operations are kept as they are; only `base` changes."""
    p = parse_patch(patch)
    old_version = old_definition.content_hash()
    if p.flow != old_definition.id or p.base != old_version:
        raise PatchRefused("wrong_base", f"the patch was made for {p.flow} {p.base}, not {old_definition.id} "
                                         f"{old_version}")
    if new_definition.id != old_definition.id:
        raise PatchRefused("rebase_conflict", f"{new_definition.id} is another flow than {old_definition.id}")
    new_version = new_definition.content_hash()
    if new_version == old_version:
        return p
    old_doc, new_doc = old_definition.canonical(), new_definition.canonical()
    for n, op in enumerate(p.ops):
        path = getattr(op, "path", None)
        try:
            if path is not None:
                _same_target(old_doc, new_doc, path, f"operation {n} ({op.op})")
            _apply_op(old_doc, op, n)
            _apply_op(new_doc, op, n)
        except PatchRefused as e:
            raise PatchRefused("rebase_conflict", f"the patch does not fit version {new_version}: {e.message}") from e
    moved = p.model_copy(update={"base": new_version}, deep=True)
    try:
        apply(new_definition, moved.ops)
    except PatchRefused as e:
        raise PatchRefused("rebase_conflict", f"the patch does not fit version {new_version}: {e.message}") from e
    return moved


def _same_target(old_doc: dict[str, Any], new_doc: dict[str, Any], path: str, where: str) -> None:
    oc, oi = _find(old_doc["steps"], path, where)
    nc, ni = _find(new_doc["steps"], path, where)
    a, b = oc[oi], nc[ni]
    if a.get("type") != b.get("type") or a.get("locator") != b.get("locator"):
        raise PatchRefused("rebase_conflict", f"{where}: step {path} is {_shown(b)} in the newer version, not "
                                              f"{_shown(a)}")


def _shown(step: dict[str, Any]) -> str:
    loc = step.get("locator")
    return f"a {step.get('type')}" + (f" on {Locator.model_validate(loc).describe()}" if loc else "")


# ---------------------------------------------------------------- compiled connector flows


def _connector_rules(result: FlowDefinition, ops: list[Any]) -> None:
    """A compiled connector flow keeps the connector lint's rules (connectors.lint) through a patch: a
    new locator on the commit path (every top-level step up to the commit step) has a structural part,
    `nth` comes with an anchor, and an added input step is marked "publishes": false, because only the
    commit step of a connector publishes."""
    label = ((result.connector or {}).get("commit") or {}).get("step")
    commit = next((i for i, s in enumerate(result.steps) if label and s.label == label), None)
    for n, op in enumerate(ops):
        where = f"operation {n} ({op.op})"
        on_path = commit is not None and hasattr(op, "path") and int(op.path.split(".")[0]) <= commit
        added: list[Any] = []
        if isinstance(op, SetLocator | AddAlternate):
            _connector_locator(_dump(op.locator), on_path, where)
        elif isinstance(op, InsertSteps):
            added = op.steps
        elif isinstance(op, AddInterruption):
            added = op.interruption.steps
            _connector_locator(_dump(op.interruption.when), False, where)
        for step in added:
            if step.type in ACTION_TYPES and getattr(step, "publishes", None) is not False:
                raise PatchRefused("connector_rule", f'{where}: only the commit step of a connector publishes: mark '
                                                     f'the added {step.type} "publishes": false')
            if getattr(step, "locator", None) is not None:
                _connector_locator(_dump(step.locator), on_path, where)


def _connector_locator(loc: dict[str, Any], on_commit_path: bool, where: str) -> None:
    cur: Any = loc
    while isinstance(cur, dict):
        if cur.get("nth") is not None and cur.get("within") is None:
            raise PatchRefused("connector_rule", f"{where}: nth without an anchor (within) depends on page order")
        cur = cur.get("within")
    if on_commit_path and not is_structural(loc):
        raise PatchRefused("connector_rule", f"{where}: a locator on a connector's commit path needs a structural "
                                             "part (attr, within, or a role without a name), not a name or css alone")
