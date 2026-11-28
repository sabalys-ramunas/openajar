"""Panel API routes for repairs (docs/API.md): the list with each repair's diff in words, one repair,
and a person's Accept and Reject.

Mounted by openajar.api.mounts behind the panel's auth; Accept and Reject are person decisions there
(PERSON_DECISIONS), as deciding a run is. Accept saves the patched flow as the caller: a person in the
panel vouches for the version, as a save from the panel does (runner.api save_flow), and a token that is
not a person in the panel saves as an agent.
"""

from __future__ import annotations

from typing import Any

from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.routing import Route

from openajar.core.locator import Locator
from openajar.core.models import Principal
from openajar.core.presence import Presence
from openajar.runner.api import _body, _principal, handle
from openajar.runner.owner import is_owner
from openajar.runner.rescue.patch import parse_ops
from openajar.runner.rescue.repairs import RepairService, describe_ops
from openajar.runner.steps import step_at


def diff_in_words(svc: RepairService, doc: dict[str, Any]) -> list[dict[str, Any]]:
    """Each operation as the panel shows it: the step, the old locator and the new one, an added
    interruption, a step inserted or taken out."""
    base = svc.base_of(doc).definition
    out = []
    for op, words in zip(parse_ops(doc["ops"]), describe_ops(doc["ops"]), strict=True):
        row: dict[str, Any] = {"step": getattr(op, "path", None), "kind": op.op, "words": words}
        if op.op in ("set_locator", "add_alternate"):
            try:
                old = step_at(base.steps, op.path).locator
                row["old"] = old.describe() if isinstance(old, Locator) else None
            except (KeyError, IndexError, ValueError, AttributeError):
                row["old"] = None
            row["new"] = op.locator.describe()
        elif op.op == "add_interruption":
            row["new"] = op.interruption.name
        out.append(row)
    return out


def _decider(request: Request) -> tuple[Any, bool]:
    """(who saves, whether a person decided): the owner in the panel in person, else an agent."""
    by: Any = _principal(request)
    auth = getattr(request.state, "auth", None)
    presence = getattr(getattr(auth, "access", None), "presence", None)
    below = auth is not None and (auth.via == "bearer" or (presence is not None and presence < Presence.PERSON))
    if isinstance(by, Principal):
        if below or not is_owner(by.model_dump()):
            return {"kind": "agent", "id": by.id, "owner": by.owner or "owner", "via": "panel"}, False
        return by, True
    return by, False


def _who(by: Any) -> dict[str, Any]:
    return by.model_dump(include={"kind", "id", "owner"}) if isinstance(by, Principal) else dict(by)


def routes(runtime: Any) -> list[Route]:
    def svc() -> RepairService:
        return runtime.require("repairs")

    def row(doc: dict[str, Any], **kw: Any) -> dict[str, Any]:
        return {**svc().view(doc, **kw), "diff": diff_in_words(svc(), doc)}

    @handle
    async def list_repairs(request: Request) -> Response:
        q = request.query_params
        return JSONResponse([row(d) for d in svc().list(flow=q.get("flow") or None, state=q.get("state") or None)])

    @handle
    async def get_repair(request: Request) -> Response:
        return JSONResponse(row(svc().get(request.path_params["id"]), recording=True))

    @handle
    async def accept_repair(request: Request) -> Response:
        by, person = _decider(request)
        again = svc().accepted_already(request.path_params["id"])
        if again is not None:  # a retry, or a repair the node accepted on its own: the same answer, no save
            return JSONResponse(again)
        plan, defn = svc().plan_accept(request.path_params["id"])
        fv = None
        if defn is not None:
            with svc().deciding(plan["id"]):
                fv = svc().flows.save(defn, by=by, agent=None if person else True)[0]
        return JSONResponse(svc().accepted(plan, fv, by=_who(by), person=person))

    @handle
    async def reject_repair(request: Request) -> Response:
        body = await _body(request)
        by, person = _decider(request)
        return JSONResponse(svc().reject(request.path_params["id"], str(body.get("reason") or ""), by=_who(by),
                                         person=person))

    return [
        Route("/api/repairs", list_repairs, methods=["GET"]),
        Route("/api/repairs/{id}", get_repair, methods=["GET"]),
        Route("/api/repairs/{id}/accept", accept_repair, methods=["POST"]),
        Route("/api/repairs/{id}/reject", reject_repair, methods=["POST"]),
    ]
