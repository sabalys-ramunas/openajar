"""Repairs: a rescued run's fix, kept as a patch with its evidence (docs/design/rescue.md 5.2 to 5.4).

The two receivers the rescue stop (work package 3) calls, and nothing else of this module:

    RepairService.on_rescued(run, patch, outcome, brief, pages, *, by=None) -> dict | None
        When a rescued run ends (any terminal status). `run` is the Run (records.Run), `patch` the
        patch its fixes became (patch.Patch or its dict: {flow, base, ops}), `outcome` the run's
        final status (RunStatus or its value), `brief` the brief the rescuer was given (section
        4.3: step.path, step.type, step.locator_text, error.code), `pages` the page states the run
        saw, oldest first, each {url, title?, after?, signal?, outline} as a recording holds them
        (flowtest.RecordedPage): at least the page at the failure and the one after the fix, and
        from the run's first navigate for the test case to replay the whole run. `by` says who
        rescued: {"kind": "caller" | "pilot" | "reuse", "id": ..., "cost_usd": 0.04}. Returns the
        repair's public view, or None when there was nothing to keep.

    RepairService.reuse_for(flow, version, path, code) -> dict | None
        Before a run stops at a failed step: the proven repair for this flow version, step path
        (a journal path is fine) and failure code, as {"id", "flow", "base", "ops"}, counted as one
        reuse. None when there is none to reuse (section 5.3, last paragraph).

States: `proven` (the run ended succeeded_verified), `unproven` (succeeded_unverified), `failed`
(anything else) while it is open; then `accepted` (saved as a new version through flow_save's
path), `merged` (the flow's source caught up: a save of exactly the patched hash, as after
`openajar flows push`) or `rejected` (with a reason). Two identical patches to one version are
one repair with a count (patch.dedupe_key).

Nothing stored or shown holds a hidden param or a vault value: the operations, the failure and the
recording go through the run's scrubber (FlowService.scrubber: every param the flow does not mark
`show`, then the vault's values) before they are written, so a value becomes `${name}`.
"""

from __future__ import annotations

import logging
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

from openajar.core.errors import InvalidRequest, NotFound
from openajar.core.models import Effect, parse_lane_id
from openajar.runner.flowdoc import FlowDefinition, FlowVersion
from openajar.runner.flows import FlowService
from openajar.runner.names import is_connector_id
from openajar.runner.rescue.patch import (
    AddInterruption,
    InsertSteps,
    Patch,
    PatchRefused,
    apply,
    dedupe_key,
    parse_ops,
    parse_patch,
    rebase,
    touches_publishing_step,
)
from openajar.runner.rescue.repair_store import RepairStore
from openajar.runner.steps import ACTION_TYPES, static_path, step_at
from openajar.runner.store import RunnerStore
from openajar.runner.util import Clock, Scrubber, clip_text, iso, new_id

log = logging.getLogger("openajar.runner")

OPEN = ("proven", "unproven", "failed")
STATES = (*OPEN, "accepted", "merged", "rejected")
ACCEPT_MODES = ("never", "proven_reads", "proven")
DEFAULT_ACCEPT = "proven_reads"
# who saves a repair the node accepts on its own (rescue_accept): never the owner, so it lowers nothing
NODE_SAVER = {"kind": "agent", "id": "openajar-repairs", "owner": "owner", "via": "repair"}
MAX_RUNS_KEPT = 20
MAX_REASON = 500
_GOOD = {"succeeded_verified": "proven", "succeeded_unverified": "unproven"}
_RANK = {"failed": 0, "unproven": 1, "proven": 2}


def state_for(outcome: Any) -> str:
    return _GOOD.get(str(getattr(outcome, "value", outcome)), "failed")


class RepairService:
    def __init__(self, store: RunnerStore, flows: FlowService, *, clock: Clock | None = None, runtime: Any = None,
                 accept_mode: Callable[[], str] | None = None, reuse_approved: Callable[[], bool] | None = None):
        self.store = RepairStore(store)
        self.flows = flows
        self.clock = clock or flows.clock
        self.runtime = runtime
        self._accept_mode = accept_mode
        self._reuse_approved = reuse_approved
        self._deciding: set[str] = set()  # a repair being accepted: its own save is no merge
        flows.on_change(self._saved)

    # ------------------------------------------------------------ the rescue stop's two receivers

    def on_rescued(self, run: Any, patch: Patch | dict[str, Any], outcome: Any, brief: dict[str, Any] | None,
                   pages: list[dict[str, Any]] | None, *, by: dict[str, Any] | None = None) -> dict[str, Any] | None:
        """Keep a rescued run's fix as a repair (see the module docstring). Never raises: a repair that
        cannot be kept is logged, and the run's own result stands."""
        try:
            return self._record(run, patch, outcome, brief or {}, pages or [], by or {})
        except Exception:  # the run is over; a repair that cannot be kept must not change that
            log.exception("the repair of run %s could not be kept", getattr(run, "id", "?"))
            return None

    def reuse_for(self, flow: str, version: str, path: str, code: str) -> dict[str, Any] | None:
        """The repair a run of `flow` at `version` may apply on its own when step `path` fails with
        `code`, counted as one reuse; None when there is none. Never an unproven or failed one, and a
        repair of a step that may publish only once a person accepted it."""
        want = static_path(str(path))
        approved_ok = self.reuse_approved()
        for doc in self.store.list(flow=flow, base=version, states=("proven", "accepted", "merged")):
            failure = doc.get("failure") or {}
            if failure.get("path") != want or failure.get("code") != code or not reusable(doc, approved_ok):
                continue
            self.store.change(self._reused_now(), repair_id=doc["id"])
            out = {"id": doc["id"], "flow": doc["flow"], "base": doc["base"], "ops": doc["ops"]}
            if covered_by_approval(doc, approved_ok):
                out["approved"] = doc["approved"]
            return out
        return None

    def _reused_now(self) -> Callable[[dict[str, Any] | None], dict[str, Any] | None]:
        stamp = iso(self.clock.now())

        def count(d: dict[str, Any] | None) -> dict[str, Any] | None:
            return {**d, "reused": int(d.get("reused", 0)) + 1, "updated_at": stamp} if d is not None else None

        return count

    def reuse_approved(self) -> bool:
        """The node's rescue_reuse_approved switch (off by default): may a person's yes to a fix at rescue
        time cover the reuse of exactly that patch on exactly that flow version?"""
        if self._reuse_approved is not None:
            return bool(self._reuse_approved())
        cfg = self.runtime.get("config") if self.runtime is not None else None
        return bool(getattr(cfg, "rescue_reuse_approved", False))

    def tried_for(self, flow: str, version: str, path: str) -> list[dict[str, Any]]:
        """The locators earlier fixes of step `path` gave it and that did not hold: a repair whose run then
        failed (its readback said the element was the wrong one) or that a person rejected. A later stop at the
        same step names them in its brief and ranks them last, so a rescuer tries the next candidate. Each is
        {"id", "locator"}, the locator masked as stored."""
        want = static_path(str(path))
        out: list[dict[str, Any]] = []
        for doc in self.store.list(flow=flow, base=version, states=("failed", "rejected")):
            for op in doc.get("ops") or []:
                if op.get("op") in ("add_alternate", "set_locator") and static_path(str(op.get("path"))) == want:
                    out.append({"id": doc["id"], "locator": op.get("locator")})
        return out

    # ------------------------------------------------------------ keeping one

    def _record(self, run: Any, patch: Patch | dict[str, Any], outcome: Any, brief: dict[str, Any],
                pages: list[dict[str, Any]], by: dict[str, Any]) -> dict[str, Any] | None:
        p = parse_patch(patch)
        fv = self.flows.get(p.flow, p.base)
        scrub = self.flows.scrubber(fv, dict(getattr(run, "params", None) or {}))
        ops = scrub([_dump(op) for op in p.ops])  # a hidden value in a locator becomes ${name}
        try:
            patched = apply(fv.definition, ops)
        except PatchRefused as e:  # masking moved it out of what a fix may change: keep nothing
            log.warning("run %s: its patch does not apply once masked (%s)", getattr(run, "id", "?"), e.message)
            return None
        masked = Patch.model_validate({"flow": p.flow, "base": p.base, "ops": ops})
        key = dedupe_key(masked)
        state = state_for(outcome)
        now = iso(self.clock.now())
        kind = str(by.get("kind") or "caller")
        cost = float(by.get("cost_usd") or 0.0)
        entry = {"run": getattr(run, "id", None), "outcome": str(getattr(outcome, "value", outcome)), "at": now,
                 "by": kind, **({"cost_usd": cost} if cost else {})}
        approved = _approval(by.pop("approved", None), p, scrub, key)
        seen: dict[str, Any] = {}

        def count(doc: dict[str, Any] | None) -> dict[str, Any]:  # inside one write transaction (store.change)
            seen["created"] = doc is None
            if doc is None:
                doc = {"id": new_id("rp"), "flow": p.flow, "base": p.base, "patched": patched.content_hash(),
                       "key": key, "ops": ops, "state": state, "lane": getattr(run, "lane", None),
                       "failure": _failure(scrub(brief)),
                       "by": scrub({k: v for k, v in by.items() if k != "cost_usd"}),
                       "touches_publishing": touches_publishing_step(fv.definition, masked, owner_saved=fv.owner_saved),
                       "recording": _recording(scrub, pages, fv),
                       "test_params": case_params(fv, dict(getattr(run, "params", None) or {})),
                       "count": 0, "rescues": 0, "proven_runs": 0, "proven_rescues": 0, "reused": 0, "cost_usd": 0.0,
                       "runs": [], "created_at": now}
            if approved is not None:  # a person said yes to exactly this patch, at a rescue of this version
                doc["approved"] = {**approved, "run": getattr(run, "id", None)}
            seen["before"] = doc["state"]
            if doc["state"] in OPEN and _RANK[state] > _RANK[doc["state"]]:
                doc["state"] = state  # a later run proved what an earlier one could not
            doc["count"] += 1
            doc["rescues"] += 0 if kind == "reuse" else 1
            doc["proven_runs"] += 1 if state == "proven" else 0
            doc["proven_rescues"] = int(doc.get("proven_rescues", 0)) + (
                1 if state == "proven" and kind != "reuse" else 0)
            doc["cost_usd"] = round(float(doc.get("cost_usd", 0.0)) + cost, 6)
            doc["runs"] = [*doc["runs"], entry][-MAX_RUNS_KEPT:]
            doc["last_outcome"] = entry["outcome"]
            doc["updated_at"] = now
            return doc

        doc = self.store.change(count, key=key)
        assert doc is not None
        created, before = seen["created"], seen["before"]
        if created or doc["state"] != before:
            self._emit(doc)
        if doc["state"] == "proven":
            self._auto_accept(doc)
        return self.view(self.store.get(doc["id"]) or doc)

    # ------------------------------------------------------------ reads

    def get(self, repair_id: str) -> dict[str, Any]:
        doc = self.store.get(str(repair_id))
        if doc is None:
            raise NotFound(f"repair {repair_id!r} is not on this node (see flow_repairs)")
        return doc

    def list(self, *, flow: str | None = None, state: str | None = None, limit: int = 200) -> list[dict[str, Any]]:
        if state is not None and state not in STATES:
            raise InvalidRequest(f"state is one of {', '.join(STATES)}, not {state!r}")
        return self.store.list(flow=flow, states=(state,) if state else (), limit=limit)

    def base_of(self, doc: dict[str, Any]) -> FlowVersion:
        return self.flows.get(doc["flow"], doc["base"])

    def patched_definition(self, doc: dict[str, Any]) -> FlowDefinition:
        return apply(self.base_of(doc).definition, doc["ops"])

    def view(self, doc: dict[str, Any], *, definition: bool = False, recording: bool = False) -> dict[str, Any]:
        """A repair as the tools and the panel show it: small unless asked for the definition or the
        recording (both already masked)."""
        out = {k: doc.get(k) for k in ("id", "flow", "base", "patched", "state", "lane", "failure", "ops", "count",
                                       "rescues", "proven_runs", "reused", "cost_usd", "touches_publishing",
                                       "approved", "created_at", "updated_at")}
        out["changes"] = describe_ops(doc["ops"])
        out["evidence"] = {"runs": doc.get("runs", [])[-5:], "last_outcome": doc.get("last_outcome"),
                           "pages": len((doc.get("recording") or {}).get("pages") or [])}
        if doc.get("decided"):
            out["decided"] = doc["decided"]
        if doc.get("rebased_onto"):
            out["rebased_onto"] = doc["rebased_onto"]
        if definition:
            out["definition"] = self.patched_definition(doc).canonical()
        if recording:
            out["recording"] = doc.get("recording")
            out["test_params"] = doc.get("test_params") or {}
        return out

    # ------------------------------------------------------------ accept and reject

    def accepted_already(self, repair_id: str) -> dict[str, Any] | None:
        """A repair accepted before (by a person, an agent or the node on its own): its view with the
        version that accept produced, so a second accept (an agent retrying after a timeout) gets the
        same answer and nothing is saved again. None for any other state."""
        doc = self.get(repair_id)
        if doc["state"] != "accepted":
            return None
        out = self.view(doc)
        version = (doc.get("decided") or {}).get("version") or doc["patched"]
        return {**out, "version": version,
                "message": f"Repair {doc['id']} was accepted already as version {version}; nothing was saved again."}

    def accept_in_person(self, repair_id: str, *, owner: Any, by: dict[str, Any]) -> dict[str, Any]:
        """The owner's Accept at the node (`openajar flows repair accept`): the patched flow saved as `owner`, the
        decision a person's. A repair accepted already answers as accepted_already does."""
        again = self.accepted_already(repair_id)
        if again is not None:
            return again
        plan, defn = self.plan_accept(repair_id)
        fv = None
        if defn is not None:
            with self.deciding(plan["id"]):
                fv = self.flows.save(defn, by=owner)[0]
        out = self.accepted(plan, fv, by=by, person=True)
        return {**out, "version": out["decided"]["version"]}

    def plan_accept(self, repair_id: str) -> tuple[dict[str, Any], FlowDefinition | None]:
        """(the repair, the definition to save), or (the repair, None) when the flow already is the
        patched version. The flow moved on since `base`: the patch is rebased onto the head, or refused
        with the reason (InvalidRequest, from patch.rebase)."""
        doc = self.get(repair_id)
        if doc["state"] not in ("proven", "unproven"):
            why = {"failed": "its run did not succeed, so it proves nothing: reject it, or rescue the flow again",
                   "accepted": "it is accepted already", "merged": "the flow's source has it already (merged)",
                   "rejected": "it was rejected"}[doc["state"]]
            raise InvalidRequest(f"repair {doc['id']} cannot be accepted: {why}")
        if is_connector_id(doc["flow"]):
            raise InvalidRequest(f"{doc['flow']} is an installed connector operation: export the repair with "
                                 "`openajar connector repair export` and install it as a local override")
        base = self.base_of(doc)
        head = self.flows.get(doc["flow"])
        if head.version == doc["patched"]:
            return doc, None
        if head.version == base.version:
            return doc, apply(base.definition, doc["ops"])
        try:
            moved = rebase({"flow": doc["flow"], "base": doc["base"], "ops": doc["ops"]}, base.definition,
                           head.definition)
            return {**doc, "rebased_onto": head.version}, apply(head.definition, moved.ops)
        except PatchRefused as e:
            raise PatchRefused(e.reason, f"{doc['flow']} has a newer version ({head.version}) than the one repair "
                                         f"{doc['id']} was made for ({doc['base']}), and the repair cannot move onto "
                                         f"it: {e.message}") from e

    def accepted(self, doc: dict[str, Any], fv: FlowVersion | None, *, by: dict[str, Any], person: bool) -> dict:
        """Mark a repair accepted once its definition is saved (`fv`, or None when it was there already)."""
        doc = {**self.get(doc["id"]), **({"rebased_onto": doc["rebased_onto"]} if doc.get("rebased_onto") else {})}
        doc["state"] = "accepted"
        doc["decided"] = {"state": "accepted", "by": by, "person": person, "at": iso(self.clock.now()),
                          "version": fv.version if fv is not None else doc["patched"]}
        doc["updated_at"] = doc["decided"]["at"]
        self.store.put(doc)
        self._emit(doc)
        return self.view(doc)

    @contextmanager
    def deciding(self, repair_id: str) -> Iterator[None]:
        """While a repair's definition is saved by its accept: that save is not read as a merge."""
        self._deciding.add(repair_id)
        try:
            yield
        finally:
            self._deciding.discard(repair_id)

    def reject(self, repair_id: str, reason: str, *, by: dict[str, Any], person: bool) -> dict[str, Any]:
        doc = self.get(repair_id)
        reason = clip_text(str(reason or "").strip(), MAX_REASON)
        if not reason:
            raise InvalidRequest("say why the repair is rejected (reason)")
        now = iso(self.clock.now())

        def close(d: dict[str, Any] | None) -> dict[str, Any]:  # in one write transaction: two rejects, one wins
            if d is None or d["state"] not in OPEN:
                state = d["state"] if d is not None else "gone"
                raise InvalidRequest(f"repair {doc['id']} is {state} already: only an open repair is rejected")
            return {**d, "state": "rejected", "updated_at": now,
                    "decided": {"state": "rejected", "by": by, "person": person, "at": now, "reason": reason}}

        done = self.store.change(close, repair_id=doc["id"])
        assert done is not None
        self._emit(done)
        return self.view(done)

    # ------------------------------------------------------------ on its own

    def accept_mode(self) -> str:
        mode = self._accept_mode() if self._accept_mode is not None else _config_mode(self.runtime)
        return mode if mode in ACCEPT_MODES else DEFAULT_ACCEPT

    def may_accept_alone(self, doc: dict[str, Any]) -> str | None:
        """Why the node may save this repair as a new version on its own under rescue_accept, or None
        when it may not."""
        mode = self.accept_mode()
        if mode == "never" or doc["state"] != "proven" or doc.get("touches_publishing") or is_connector_id(doc["flow"]):
            return None
        base = self.base_of(doc)
        patched = apply(base.definition, doc["ops"])
        now = patched.effective_effect(owner_saved=False)[0]
        if (now.rank or 0) > (base.effect.rank or 0):
            return None  # saved by the node it would read above the version it repairs
        if mode == "proven":
            return "proven"
        draft = Effect.DRAFT.rank or 0
        if (base.effect.rank or 0) > draft or (now.rank or 0) > draft or touches_input(base.definition, doc["ops"]):
            return None
        return "proven_reads"

    def _auto_accept(self, doc: dict[str, Any]) -> None:
        try:
            if self.may_accept_alone(doc) is None:
                return
            plan, defn = self.plan_accept(doc["id"])
            fv = None
            if defn is not None:
                with self.deciding(plan["id"]):
                    fv = self.flows.save(defn, by=dict(NODE_SAVER), agent=True)[0]
            self.accepted(plan, fv, by=dict(NODE_SAVER), person=False)
        except (InvalidRequest, NotFound) as e:
            log.info("repair %s stays open: %s", doc["id"], e.message)

    def _saved(self, flow_id: str, fv: FlowVersion) -> None:
        """A flow saved with exactly a repair's patched hash: its source has caught up (merged)."""
        for doc in self.store.list(flow=flow_id, states=OPEN, patched=fv.version):
            if doc["id"] in self._deciding:
                continue
            now = iso(self.clock.now())
            doc.update(state="merged", updated_at=now,
                       decided={"state": "merged", "at": now, "version": fv.version, "by": fv.saved_by})
            self.store.put(doc)
            self._emit(doc)

    # ------------------------------------------------------------ the event

    def _emit(self, doc: dict[str, Any]) -> None:
        """flow.repaired through the node's events (a workflow trigger or a webhook carries it on)."""
        events = self.runtime.get("event_queue") if self.runtime is not None else None
        lane = doc.get("lane")
        if events is None or not lane:
            return
        try:
            workspace, _ = parse_lane_id(lane)
            failure = doc.get("failure") or {}
            facts = {"repair_id": doc["id"], "flow": doc["flow"], "base": doc["base"], "patched": doc["patched"],
                     "state": doc["state"], "step": failure.get("path"), "code": failure.get("code"),
                     "count": int(doc.get("count", 0)), "ops": len(doc["ops"])}
            events.emit({"source": "flow", "kind": "flow.repaired", "workspace": workspace, "lane": lane,
                         "dedupe_key": f"repair:{doc['id']}:{doc['state']}",
                         "facts": {k: v for k, v in facts.items() if v is not None}})
        except Exception:  # an event that cannot be written never changes the repair
            log.exception("flow.repaired could not be recorded for %s", doc.get("id"))


# ---------------------------------------------------------------- rules


def reusable(doc: dict[str, Any], approved_ok: bool = False) -> bool:
    """A repair the next run of its version may apply on its own: proven by its last run (or accepted
    or merged since), and, when it touches a step that may publish (or adds one), accepted by a person.
    With the node's rescue_reuse_approved switch on (`approved_ok`), a person's yes to exactly this patch at
    a rescue of exactly this version covers it too (covered_by_approval); never a rebased or changed one."""
    proven = doc["state"] in ("proven", "accepted", "merged") and doc.get("last_outcome") == "succeeded_verified"
    if doc.get("touches_publishing"):
        accepted = doc["state"] == "accepted" and bool((doc.get("decided") or {}).get("person"))
        return accepted or (proven and covered_by_approval(doc, approved_ok))
    return proven


def covered_by_approval(doc: dict[str, Any], approved_ok: bool) -> bool:
    """The one check the rescue_reuse_approved switch turns on: the person's yes recorded on the repair was
    for this very patch (its dedupe key holds the flow, the base version and every operation)."""
    yes = doc.get("approved") or {}
    return approved_ok and bool(yes.get("key")) and yes.get("key") == doc.get("key")


def _approval(approved: Any, p: Patch, scrub: Scrubber, key: str) -> dict[str, Any] | None:
    """What a person approved at the run's last fix, kept when it is exactly the patch the repair holds:
    {key, by, at, approval}. A yes to a patch a later fix then changed covers nothing."""
    if not isinstance(approved, dict) or not approved.get("ops"):
        return None
    try:
        yes_key = dedupe_key(Patch.model_validate({"flow": p.flow, "base": p.base, "ops": scrub(approved["ops"])}))
    except (ValueError, PatchRefused):
        return None
    if yes_key != key:
        return None
    return {"key": key, "by": approved.get("by") or "owner", "at": approved.get("at"),
            "approval": approved.get("approval")}


def touches_input(definition: FlowDefinition, ops: list[Any]) -> bool:
    """An operation addresses an input step (click, type, fill, select, press, upload), or adds one
    (an inserted step or an interruption's)."""
    for op in parse_ops(ops):
        if isinstance(op, AddInterruption):
            if any(s.type in ACTION_TYPES for s in op.interruption.steps):
                return True
            continue
        if isinstance(op, InsertSteps) and any(s.type in ACTION_TYPES for s in op.steps):
            return True
        try:
            step = step_at(definition.steps, op.path)
        except (KeyError, IndexError, ValueError):
            return True  # a step this patch made: count it as one
        if step.type in ACTION_TYPES:
            return True
    return False


def describe_ops(ops: list[Any]) -> list[str]:
    """The patch in words, for the panel and the CLI: old locator, new locator, added interruption."""
    out = []
    for op in parse_ops(ops):
        if isinstance(op, AddInterruption):
            i = op.interruption
            out.append(f"interruption {i.name!r}: when {i.when.describe()} shows, "
                       + ", then ".join(_step_words(s) for s in i.steps))
        elif isinstance(op, InsertSteps):
            out.append(f"before step {op.path}: " + ", then ".join(_step_words(s) for s in op.steps))
        elif op.op == "remove_step":
            out.append(f"step {op.path} no longer runs")
        elif op.op == "set_locator":
            out.append(f"step {op.path} finds {op.locator.describe()} instead")
        else:
            out.append(f"step {op.path} also finds {op.locator.describe()}")
    return out


def _step_words(step: Any) -> str:
    loc = getattr(step, "locator", None)
    if step.type == "press":
        return f"press {getattr(step, 'key', '')}"
    if step.type == "pause":
        return "pause"
    return f"{step.type} {loc.describe()}" if loc is not None else step.type


def _failure(brief: dict[str, Any]) -> dict[str, Any]:
    step = brief.get("step") or {}
    error = brief.get("error") or {}
    path = step.get("path")
    return {k: v for k, v in {
        "path": static_path(str(path)) if path is not None else None, "type": step.get("type"),
        "locator_text": clip_text(str(step.get("locator_text") or ""), 300) or None,
        "code": error.get("code"), "found": clip_text(str(error.get("found") or ""), 200) or None,
        "url": brief.get("url"),
    }.items() if v is not None}


def case_params(fv: FlowVersion, params: dict[str, Any]) -> dict[str, Any]:
    """The params a test case of this repair runs with: a value the flow shows as it was, a hidden one
    as a made-up value of its type (the recording shows ${name} where the real one was)."""
    shown = FlowService.shown_params(fv)
    props = fv.definition.params.get("properties", {})
    out: dict[str, Any] = {}
    for name in sorted(set(params) | {k for k in fv.definition.params.get("required", [])}):
        if name in shown and name in params:
            out[name] = params[name]
            continue
        out[name] = _stand_in(name, props.get(name) if isinstance(props.get(name), dict) else {})
    return out


def _stand_in(name: str, prop: dict[str, Any]) -> Any:
    if "default" in prop:
        return prop["default"]
    enum = prop.get("enum")
    if isinstance(enum, list) and enum:
        return enum[0]
    kind = prop.get("type")
    kind = next((k for k in kind if k != "null"), "string") if isinstance(kind, list) else kind
    return {"integer": 1, "number": 1, "boolean": True, "array": [], "object": {}}.get(str(kind), f"example {name}")


def _recording(scrub: Scrubber, pages: list[dict[str, Any]], fv: FlowVersion) -> dict[str, Any] | None:
    """The pages as a recording `openajar flows test` reads, masked; None when there is none."""
    from openajar.runner.flowtest import Recording

    kept = [{k: v for k, v in (p or {}).items() if k in ("url", "title", "after", "signal", "outline") and v}
            for p in pages]
    kept = [p for p in kept if p.get("outline") and p.get("url")]
    if not kept:
        return None
    note = f"pages a rescued run of {fv.id} saw, kept with its repair"
    try:
        return Recording.model_validate({"format": 1, "note": note, "pages": scrub(kept)}).model_dump(
            mode="json", exclude_defaults=True)
    except ValueError as e:
        log.warning("the pages of a repair of %s are not a recording: %s", fv.id, str(e)[:200])
        return None


def _config_mode(runtime: Any) -> str:
    cfg = runtime.get("config") if runtime is not None else None
    return str(getattr(cfg, "rescue_accept", DEFAULT_ACCEPT) or DEFAULT_ACCEPT)


def _dump(op: Any) -> Any:
    return op.model_dump(mode="json", by_alias=True, exclude_none=True)


def build(runner: Any, runtime: Any, *, register: bool = True) -> RepairService:
    """The repairs service on a runner (openajar.runner.service.build): flows_list reads its numbers,
    and the runtime serves it as "repairs" (the tools, the panel routes, the rescue stop)."""
    from openajar.runner.rescue.stats import flow_numbers

    svc = RepairService(runner.store, runner.flows, clock=runner.clock, runtime=runtime)
    runner.flows.numbers = lambda flow=None: flow_numbers(svc.store, flow)
    if register and runtime is not None:
        runtime.register("repairs", svc)
    return svc
