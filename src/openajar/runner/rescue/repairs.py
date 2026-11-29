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
        reuse. None when there is none to reuse (section 5.3, last paragraph). Any proven repair, of a
        step that may publish too: nobody is asked (docs/design/rescue.md 13, D6 and A5); the runner holds
        its elements to the element checks on the page before it applies it.

States: `proven` (the run ended succeeded_verified), `unproven` (succeeded_unverified), `failed`
(anything else) while it is open; then `accepted` (saved as a new version through flow_save's
path, by the node on its own under rescue_accept, as the rescuer's version), `merged` (the flow's
source caught up: a save of exactly the patched hash, as after `openajar flows push`) or `rejected`
(with a reason: the owner withdrew it). A repair that stops proving itself (a run that reused it did
not end verified, because of what it changed) is withdrawn on its own: `failed`, never reused again,
the version its accept produced rolled back when nothing was saved since, and the owner told once.
Two identical patches to one version are one repair with a count (patch.dedupe_key).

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
from openajar.runner.rescue.lists import LIST_OPS
from openajar.runner.rescue.lists import describe as describe_list_op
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
from openajar.runner.rescue.provenance import mark
from openajar.runner.rescue.repair_store import RepairStore
from openajar.runner.steps import ACTION_TYPES, static_path, step_at
from openajar.runner.store import RunnerStore
from openajar.runner.util import Clock, Scrubber, clip_text, iso, new_id

log = logging.getLogger("openajar.runner")

OPEN = ("proven", "unproven", "failed")
STATES = (*OPEN, "accepted", "merged", "rejected")
ACCEPT_MODES = ("never", "proven_reads", "proven")
DEFAULT_ACCEPT = "proven"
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
                 accept_mode: Callable[[], str] | None = None):
        self.store = RepairStore(store)
        self.flows = flows
        self.clock = clock or flows.clock
        self.runtime = runtime
        self._accept_mode = accept_mode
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
        `code`, counted as one reuse; None when there is none. Never an unproven, failed or withdrawn one."""
        want = static_path(str(path))
        for doc in self.store.list(flow=flow, base=version, states=("proven", "accepted", "merged")):
            failure = doc.get("failure") or {}
            if failure.get("path") != want or failure.get("code") != code or not reusable(doc):
                continue
            self.store.change(self._reused_now(), repair_id=doc["id"])
            return {"id": doc["id"], "flow": doc["flow"], "base": doc["base"], "ops": doc["ops"]}
        return None

    def _reused_now(self) -> Callable[[dict[str, Any] | None], dict[str, Any] | None]:
        stamp = iso(self.clock.now())

        def count(d: dict[str, Any] | None) -> dict[str, Any] | None:
            return {**d, "reused": int(d.get("reused", 0)) + 1, "updated_at": stamp} if d is not None else None

        return count

    def on_run_ended(self, run: Any) -> None:
        """A run of a version that holds steps from a repair the node saved (their marks, D7.3: whatever was saved on
        top since) counts as a reuse of each such repair (review 2's S5, review 3's T5): when it did not end verified
        because of what a repair changed, that repair is withdrawn and its change rolled back or taken out, as for a
        run that reused it at a stop. Never raises."""
        from openajar.runner.rescue.provenance import marks_of

        try:
            status = str(getattr(getattr(run, "status", None), "value", getattr(run, "status", "")))
            if status in ("succeeded_verified", "cancelled") or not getattr(run, "flow_id", None):
                return
            try:
                held = marks_of(self.flows.get(run.flow_id, getattr(run, "flow_version", None)).definition).repairs()
            except NotFound:
                return
            for rid in sorted(held):
                doc = self.store.get(rid)
                if doc is None or doc["state"] != "accepted":
                    continue
                why = _did_not_hold(doc, run, other_fix=bool(_stops(run)))
                if why is not None:
                    self.withdraw(doc["id"], why, run=getattr(run, "id", None))
        except Exception:  # the run is over; a withdrawal that cannot be made must not change that
            log.exception("the repairs of run %s could not be checked", getattr(run, "id", "?"))

    def tried_for(self, flow: str, version: str, path: str) -> list[dict[str, Any]]:
        """The locators earlier fixes of step `path` gave it and that did not hold: a repair whose run then
        failed (its readback said the element was the wrong one) or that a person rejected. A later stop at the
        same step names them in its brief and ranks them last, so a rescuer tries the next candidate. Each is
        {"id", "locator"}, the locator masked as stored; one proven before it was withdrawn says `proven` (ranked
        first instead: T13)."""
        want = static_path(str(path))
        out: list[dict[str, Any]] = []
        for doc in self.store.list(flow=flow, base=version, states=("failed", "rejected")):
            # proven before it was withdrawn (a run of it failed later): its element was right then, so it is not
            # ranked last but first (T13)
            proven = bool(int(doc.get("proven_runs") or 0)) and doc["state"] == "failed"
            for op in doc.get("ops") or []:
                if op.get("op") in ("add_alternate", "set_locator") and static_path(str(op.get("path"))) == want:
                    out.append({"id": doc["id"], "locator": op.get("locator"), **({"proven": True} if proven else {})})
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
        if state == "proven" and not (getattr(run, "proof", None) or {}).get("own"):
            state = "unproven"  # its readback could have held before the step acted: not this run's proof (D7.2)
        now = iso(self.clock.now())
        kind = str(by.get("kind") or "caller")
        cost = float(by.get("cost_usd") or 0.0)
        entry = {"run": getattr(run, "id", None), "outcome": str(getattr(outcome, "value", outcome)), "at": now,
                 "by": kind, **({"cost_usd": cost} if cost else {})}
        reused = [str(r) for r in by.pop("reused", None) or []]  # repairs this run applied on their own
        seen: dict[str, Any] = {}

        def count(doc: dict[str, Any] | None) -> dict[str, Any]:  # inside one write transaction (store.change)
            seen["created"] = doc is None
            if doc is None:
                rid = new_id("rp")  # its version is the patched flow with the repair's marks (D7.3): hashed with them
                doc = {"id": rid, "flow": p.flow, "base": p.base, "patched": mark(patched, fv.definition, rid).content_hash(),
                       "plain": patched.content_hash(),  # the same change saved without the marks: a merge too
                       "key": key, "ops": ops, "state": state, "lane": getattr(run, "lane", None),
                       "failure": _failure(scrub(brief)),
                       "by": scrub({k: v for k, v in by.items() if k != "cost_usd"}),
                       "touches_publishing": touches_publishing_step(fv.definition, masked, owner_saved=fv.owner_saved),
                       "recording": _recording(scrub, pages, fv),
                       "test_params": case_params(fv, dict(getattr(run, "params", None) or {})),
                       "count": 0, "rescues": 0, "proven_runs": 0, "proven_rescues": 0, "reused": 0, "cost_usd": 0.0,
                       "runs": [], "created_at": now}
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
        self._withdraw_reused(run, reused, outcome, doc["id"])
        if doc["state"] == "proven":
            self._auto_accept(doc)
        return self.view(self.store.get(doc["id"]) or doc)

    # ------------------------------------------------------------ a repair that stops proving itself

    def _withdraw_reused(self, run: Any, reused: list[str], outcome: Any, own: str) -> None:
        """A repair a run reused, whose run did not end verified because of what the repair changed: withdrawn."""
        if state_for(outcome) == "proven":
            return
        for rid in reused:
            doc = self.store.get(rid)
            if doc is None or doc["state"] not in ("proven", "accepted", "merged"):
                continue
            why = _did_not_hold(doc, run, other_fix=rid != own)
            if why is not None:
                self.withdraw(rid, why, run=getattr(run, "id", None))

    def withdraw(self, repair_id: str, reason: str, *, run: str | None = None, by: dict[str, Any] | None = None,
                 person: bool = False, state: str = "failed") -> dict[str, Any]:
        """The repair is never reused again (`state`: failed when it stopped proving itself, rejected when the
        owner withdrew it), the version its accept produced is rolled back to the one before when nothing was
        saved since, and the owner gets one notification (a notice, not a question)."""
        doc = self.get(repair_id)
        now = iso(self.clock.now())
        decided = doc.get("decided") or {}
        rolled = self._roll_back(doc) if doc["state"] == "accepted" else None
        undone, holds = (None, False) if rolled or doc["state"] != "accepted" else self._undo(doc)
        doc.update(state=state, updated_at=now,
                   decided={"state": "rejected" if state == "rejected" else "withdrawn", "at": now,
                            "by": by or dict(NODE_SAVER), "person": person, "reason": clip_text(reason, MAX_REASON),
                            "run": run, "accepted": decided or None, "rolled_back_to": rolled,
                            **({"undone_in": undone} if undone else {}), **({"head_holds": True} if holds else {})})
        self.store.put(doc)
        self._emit(doc)
        if not person:
            self._notice(doc, reason, rolled, undone=undone, holds=holds)
        return self.view(doc)

    def _undo(self, doc: dict[str, Any]) -> tuple[str | None, bool]:
        """When the version the repair's accept produced is no longer the head (something was saved on top), the
        repair's own changes taken out of the head in a new version (rescue/repair_undo.py). (that version, does
        the head still hold the repair because nothing could be saved)."""
        from openajar.runner.rescue.repair_undo import undone

        try:
            head = self.flows.get(doc["flow"])
            origin = self.flows.get(doc["flow"], doc.get("rebased_onto") or doc["base"]).definition
            ops = doc["ops"]
            if doc.get("rebased_onto"):
                ops = rebase({"flow": doc["flow"], "base": doc["base"], "ops": ops}, self.base_of(doc).definition,
                             origin).ops
            fixed = undone(head.definition, origin, list(ops))
            if fixed is None:
                return None, False
            from openajar.runner.rescue.provenance import unmark

            fixed = unmark(fixed, doc["id"])  # what is left of it is no longer the repair's
            with self.deciding(doc["id"]):
                fv = self.flows.save(fixed, by=dict(NODE_SAVER), agent=True)[0]
            return str(fv.version), False
        except (InvalidRequest, NotFound) as e:
            log.info("repair %s: its steps were not taken out of the newest version: %s", doc["id"], e.message)
            return None, True

    def _roll_back(self, doc: dict[str, Any]) -> str | None:
        """The flow's head back on the version before the one this repair's accept produced, when that is still
        the head (nothing was saved since). The version it returns to keeps who saved it."""
        produced = (doc.get("decided") or {}).get("version")
        before = doc.get("rebased_onto") or doc["base"]
        try:
            head = self.flows.get(doc["flow"])
            if not produced or head.version != produced or produced == before:
                return None
            with self.deciding(doc["id"]):
                self.flows.save(self.flows.get(doc["flow"], before).definition, by=dict(NODE_SAVER), agent=True)
        except (InvalidRequest, NotFound) as e:
            log.info("repair %s: its version was not rolled back: %s", doc["id"], e.message)
            return None
        return str(before)

    def _notice(self, doc: dict[str, Any], reason: str, rolled: str | None, *, undone: str | None = None,
                holds: bool = False) -> None:
        runner = self.runtime.get("runner") if self.runtime is not None else None
        notify = getattr(runner, "_notify", None)
        if not callable(notify):
            return
        if holds:  # never "no run uses it again" while the newest version still has its steps
            back = (" A newer version was saved on top of it and still holds its change, and the node could not take "
                    "it out: runs of that version still use it. Put the step back as it was with flow_save.")
        elif undone:
            back = (f" A newer version was saved on top of it, so its change was taken out of that one as version "
                    f"{undone}: no run uses it again.")
        else:
            back = " No run uses it again." + (f" The flow is back on version {rolled}." if rolled else "")
        body = (f"Repair {doc['id']} of {doc['flow']} (step {(doc.get('failure') or {}).get('path')}) stopped "
                f"proving itself, so the node withdrew it.{back} Why: {clip_text(reason, 300)}")
        try:
            notify("A repair was withdrawn", body, level="warning",
                   data={"kind": "repair_withdrawn", "repair_id": doc["id"], "flow": doc["flow"]})
        except Exception:  # a notice that cannot go never changes the repair
            log.exception("the notice for repair %s could not be sent", doc["id"])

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
        """The repaired flow as the node saves and exports it: the patch applied, its steps marked as the repair's."""
        base = self.base_of(doc).definition
        return mark(apply(base, doc["ops"]), base, doc["id"])

    def view(self, doc: dict[str, Any], *, definition: bool = False, recording: bool = False) -> dict[str, Any]:
        """A repair as the tools and the panel show it: small unless asked for the definition or the
        recording (both already masked)."""
        out = {k: doc.get(k) for k in ("id", "flow", "base", "patched", "state", "lane", "failure", "ops", "count",
                                       "rescues", "proven_runs", "reused", "cost_usd", "touches_publishing",
                                       "created_at", "updated_at")}
        out["changes"] = describe_ops(doc["ops"])
        out["evidence"] = {"runs": doc.get("runs", [])[-5:], "last_outcome": doc.get("last_outcome"),
                           "pages": len((doc.get("recording") or {}).get("pages") or [])}
        if doc.get("decided"):
            out["decided"] = doc["decided"]
        if doc.get("rebased_onto"):
            out["rebased_onto"] = doc["rebased_onto"]
        if doc.get("not_saved") and doc["state"] in OPEN:  # the node's save of it was refused: the owner was told
            out["not_saved"] = doc["not_saved"]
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
        with the reason (InvalidRequest, from patch.rebase). The steps the repair added or changed carry its mark
        (D7.3, rescue/provenance.py), whoever accepts: a later save without the mark makes them the flow's own."""
        doc, defn, origin = self._planned(repair_id)
        return doc, (mark(defn, origin, doc["id"]) if defn is not None else None)

    def _planned(self, repair_id: str) -> tuple[dict[str, Any], FlowDefinition | None, FlowDefinition]:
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
            return doc, None, head.definition
        if head.version == base.version:
            return doc, apply(base.definition, doc["ops"]), base.definition
        try:
            moved = rebase({"flow": doc["flow"], "base": doc["base"], "ops": doc["ops"]}, base.definition,
                           head.definition)
            return {**doc, "rebased_onto": head.version}, apply(head.definition, moved.ops), head.definition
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
        """The owner's optional Reject: withdraw this repair (never reused again) and roll back the version its
        accept produced, when nothing was saved since. A merged or rejected one stays as it is."""
        doc = self.get(repair_id)
        reason = clip_text(str(reason or "").strip(), MAX_REASON)
        if not reason:
            raise InvalidRequest("say why the repair is rejected (reason)")
        if doc["state"] in ("merged", "rejected"):
            raise InvalidRequest(f"repair {doc['id']} is {doc['state']} already: only an open or accepted repair is "
                                 "rejected")
        return self.withdraw(doc["id"], reason, by=by, person=person, state="rejected")

    # ------------------------------------------------------------ on its own

    def accept_mode(self) -> str:
        mode = self._accept_mode() if self._accept_mode is not None else _config_mode(self.runtime)
        return mode if mode in ACCEPT_MODES else DEFAULT_ACCEPT

    def may_accept_alone(self, doc: dict[str, Any]) -> str | None:
        """Why the node may save this repair as a new version on its own under rescue_accept, or None
        when it may not."""
        mode = self.accept_mode()
        if mode == "never" or doc["state"] != "proven" or is_connector_id(doc["flow"]):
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
            self._not_saved(doc["id"], e.message)

    def _not_saved(self, repair_id: str, why: str) -> None:
        """The node's own save of a proven repair was refused: nothing was saved (right), but every run of the old
        version needs a rescue at that step again until someone acts. So the owner hears of it, once per reason, as
        a withdrawn repair is told: the flow, why the save was refused, and what to do. The repair notes it
        (`not_saved`), so the panel and flow_repairs show it too."""
        why = clip_text(str(why), MAX_REASON)

        def note(doc: dict[str, Any] | None) -> dict[str, Any] | None:  # one write transaction, as the counts
            if doc is None or (doc.get("not_saved") or {}).get("reason") == why:
                return None  # told already: a run that proves it again is no news
            return {**doc, "not_saved": {"at": iso(self.clock.now()), "reason": why}}

        doc = self.store.change(note, repair_id=repair_id)
        if doc is None:
            return
        step = (doc.get("failure") or {}).get("path")
        body = (f"Repair {doc['id']} of {doc['flow']} (step {step}) proved itself on a run, but the node's save of it as "
                f"a new version was refused, so nothing was saved: {clip_text(why, 300)} Until someone acts, every run "
                f"of version {doc['base']} stops at that step for a rescue again. Look at it with `openajar flows "
                f"repairs --flow {doc['flow']}`, then fix the step and save the flow yourself (flow_save, or `openajar "
                f"flows push`), or withdraw the repair with `openajar flows repair reject {doc['id']} --reason "
                "\"...\"`.")
        runner = self.runtime.get("runner") if self.runtime is not None else None
        notify = getattr(runner, "_notify", None)
        if not callable(notify):
            log.warning("repair %s could not be saved, and no notifier tells the owner: %s", doc["id"], why)
            return
        try:
            notify("A repair could not be saved", body, level="warning",
                   data={"kind": "repair_not_saved", "repair_id": doc["id"], "flow": doc["flow"]})
        except Exception:  # a notice that cannot go never changes the repair
            log.exception("the notice for repair %s could not be sent", doc["id"])

    def _saved(self, flow_id: str, fv: FlowVersion) -> None:
        """A flow saved with exactly a repair's patched hash, with its marks or without them: its source has caught
        up (merged). An accepted one too: the node saved it on its own, and the push from git that holds it says the
        source has it now."""
        for doc in self.store.list(flow=flow_id, states=(*OPEN, "accepted"), patched=fv.version):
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


def reusable(doc: dict[str, Any]) -> bool:
    """A repair the next run of its version applies on its own: proven by its last run (or accepted or merged
    since), whatever step it touches (D6). A failed, unproven, withdrawn or rejected one never is."""
    return doc["state"] in ("proven", "accepted", "merged") and doc.get("last_outcome") == "succeeded_verified"


def _did_not_hold(doc: dict[str, Any], run: Any, *, other_fix: bool) -> str | None:
    """Why a run that reused this repair says it no longer holds, or None when the run failed elsewhere: another
    fix had to follow it at the same step, or the run ended at a step the repair changed or added, or its
    proof (a readback, a check of an added step's element) failed."""
    error = dict(getattr(run, "error", None) or {})
    step, code = str(error.get("step") or ""), str(error.get("code") or "")
    paths = {static_path(str(op.get("path"))) for op in doc.get("ops") or [] if op.get("path")}
    failed_at = (doc.get("failure") or {}).get("path")
    run_id = getattr(run, "id", "?")
    if error.get("page_missing"):  # its page did not load: it says nothing of the repair (T13)
        return None
    if code in ("readback_failed", "readback_error", "fix_check_failed", "rescue_would_write"):
        return f"run {run_id} reused it and its proof failed ({code} at step {step})"
    met = static_path(step.split(".int")[0].split(".before.")[0]) if step else ""
    if met and (met in paths or met == failed_at):
        return f"run {run_id} reused it and ended at step {step} ({code}), a step the repair changed"
    if other_fix and failed_at and any(static_path(h) == failed_at for h in _stops(run)):
        return f"run {run_id} reused it and still stopped at step {failed_at}"
    return None


def _stops(run: Any) -> list[str]:
    return [str(h.get("path")) for h in ((getattr(run, "rescue", None) or {}).get("history") or [])
            if h.get("path") and (h.get("fix") or {}).get("kind") != "reuse"]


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
        elif op.op in LIST_OPS:
            out.append(describe_list_op(op))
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
