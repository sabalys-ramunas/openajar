"""One flow for several accounts (docs/design/many-accounts.md): a fan-out is one parent with one child run
per account, on the machine that holds those accounts.

    flow_run(name="any.linkedin.post", accounts=["biz-a/linkedin", "biz-b/linkedin", "biz-c/linkedin"],
             params={"text": "..."}, per_account={"biz-b/linkedin": {"text": "..."}})

What it is:
- The parent is a row of `fanouts` (in the runner's database), id `fan_...`, holding the flow version, who
  asked, the grant, how many children may run at once, and per account the child run's id or why that
  account was refused. It holds no outputs: each child's result stays on the child run, in its own
  workspace, and a view shows a child only to a caller whose grant sees that child's browser or surface.
- Each child is an ordinary run (parent = the fan-out's id) on its own lane: its own grant check, its own
  authorization (its own approval card when Ask me first is on), its own posting pace, its own holds and
  signals. A captcha or a hold on one account defers that account's run only; the others go on. A child
  refused at the start (its pace, a broken connector, its grant) is recorded as refused and the others
  are queued anyway.
- Parallel: at most `parallel` children run at once (dispatch asks fanout_turn), by default the node's
  warm browser cap, so one machine switches from one account's browser to the next instead of needing a
  machine per account. parallel=1 is one account at a time.
- run_status and run_cancel take a fan-out's id: the parent's status is read from its children, and a
  cancel cancels every child that has not finished.
- A publish (commit or above) is refused whole, before anything is authorized or queued, when two
  accounts would post the same content on one site (openajar.runner.same_content). A read, a draft or a
  download fans out freely.
- An idempotency key makes a retry safe (each child gets `<key>/<account>`). A keyless call identical to
  a fan-out still open within TWIN_WINDOW gets that fan-out back.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from openajar.core.errors import ApprovalPending, InvalidRequest, NotFound, OpenajarError
from openajar.core.models import LANE_ID_RE, Effect, RunStatus
from openajar.runner.names import lane_matches
from openajar.runner.records import SUCCEEDED, TERMINAL
from openajar.runner.run_rules import OPEN_STATUSES, TWIN_WINDOW
from openajar.runner.same_content import check_posts, content_of
from openajar.runner.util import new_id

PREFIX = "fan_"
MAX_ACCOUNTS = 10  # one business's handful of accounts (docs/RESPONSIBLE-USE.md "No mass accounts")
SCHEMA = """
CREATE TABLE IF NOT EXISTS fanouts (
  id TEXT PRIMARY KEY, idempotency_key TEXT UNIQUE, flow_id TEXT NOT NULL, created_at TEXT NOT NULL,
  doc TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS fanouts_flow ON fanouts(flow_id, created_at);
"""


def is_fanout(run_id: str | None) -> bool:
    return isinstance(run_id, str) and run_id.startswith(PREFIX)


@dataclass
class Account:
    """One account of a fan-out: where it runs (a lane, or a connector's surface) and its params."""
    on: str
    params: dict[str, Any] = field(default_factory=dict)
    lane: str | None = None   # the lane it runs on (a surface's binding)
    target: Any = None        # a surface's binding (connectors.surfaces.Target)


class FanoutStore:
    """The `fanouts` table, beside the runs in the runner's database."""

    def __init__(self, store: Any):
        self.store = store
        with store._lock:
            store._db.executescript(SCHEMA)

    def put(self, doc: dict[str, Any]) -> None:
        self.store._exec("INSERT OR REPLACE INTO fanouts (id, idempotency_key, flow_id, created_at, doc) "
                         "VALUES (?,?,?,?,?)", (doc["id"], doc.get("idempotency_key"), doc["flow"],
                                                doc["created_at"], json.dumps(doc, default=str)))

    def get(self, fan_id: str) -> dict[str, Any] | None:
        rows = self.store._rows("SELECT doc FROM fanouts WHERE id = ?", (fan_id,))
        return json.loads(rows[0]["doc"]) if rows else None

    def by_key(self, key: str) -> dict[str, Any] | None:
        rows = self.store._rows("SELECT doc FROM fanouts WHERE idempotency_key = ?", (key,))
        return json.loads(rows[0]["doc"]) if rows else None

    def recent(self, flow_id: str, since: datetime) -> list[dict[str, Any]]:
        rows = self.store._rows("SELECT doc FROM fanouts WHERE flow_id = ? AND created_at >= ? "
                                "ORDER BY created_at DESC LIMIT 50", (flow_id, since.isoformat()))
        return [json.loads(r["doc"]) for r in rows]


def fanouts(runner: Any) -> FanoutStore:
    """The runner's fan-out store, made on first use."""
    fs = getattr(runner, "_fanouts", None)
    if fs is None:
        fs = runner._fanouts = FanoutStore(runner.store)
    return fs


# ---------------------------------------------------------------- which accounts


def _lane_ids(runtime: Any) -> list[str]:
    lanes = runtime.get("lanes") if runtime is not None else None
    listing = getattr(lanes, "list", None)
    if not callable(listing):
        return []
    out = []
    for info in listing():
        spec = getattr(info, "spec", info)
        lane_id = getattr(spec, "id", None)
        if isinstance(lane_id, str):
            out.append(lane_id)
    return sorted(out)


def expand(ctx: Any, fv: Any, accounts: Any, *, surfaces: bool = False) -> list[str]:
    """The accounts a fan-out names: a list of lanes (or surfaces), or one pattern ("*/linkedin") that
    matches the node's lanes your grant reaches. In the order given, each once, at most MAX_ACCOUNTS."""
    d = fv.definition
    if isinstance(accounts, str):
        if surfaces:
            raise InvalidRequest("a connector fans out over a list of surfaces (see connectors_list), not a pattern")
        if not any(c in accounts for c in "*?["):
            names = [accounts]
        else:
            names = [lane for lane in _lane_ids(ctx.runtime)
                     if lane_matches(accounts, lane) and (not d.lane_is_pattern or lane_matches(d.lane, lane))
                     and _sees(ctx, lane)]
            if not names:
                raise InvalidRequest(f"no browser on this node matches {accounts!r} (and {d.lane!r}) within your grant")
    elif isinstance(accounts, list) and all(isinstance(a, str) and a for a in accounts):
        names = list(dict.fromkeys(accounts))
    else:
        raise InvalidRequest("accounts is a list of browsers like ['biz-a/linkedin', 'biz-b/linkedin'], or one "
                             "pattern like '*/linkedin'")
    if not names:
        raise InvalidRequest("accounts names no browser")
    if len(names) > MAX_ACCOUNTS:
        raise InvalidRequest(f"a fan-out runs for at most {MAX_ACCOUNTS} accounts: one business's own handful, "
                             "never a network of accounts (docs/RESPONSIBLE-USE.md)")
    if not surfaces:
        bad = [n for n in names if not LANE_ID_RE.match(n)]
        if bad:
            raise InvalidRequest(f"{bad[0]!r} is not a browser id like 'workspace/name'")
        if not d.lane_is_pattern and names != [d.lane]:
            raise InvalidRequest(f"flow {fv.id} is bound to one browser ({d.lane}); to run it for several "
                                 "accounts, save it bound to a pattern like '*/" + d.lane.split("/", 1)[-1] + "'")
    return names


def _sees(ctx: Any, target: str) -> bool:
    try:
        return bool(ctx.can_access_lane(target))
    except Exception:  # noqa: BLE001 - a target the policy cannot parse is outside every scope
        return False


def accounts_of(ctx: Any, runner: Any, fv: Any, names: list[str], params: dict[str, Any] | None,
                per_account: dict[str, Any] | None, *, surfaces: bool = False) -> list[Account]:
    """Each account with its params checked: the shared params, then its own (per_account) over them."""
    per = per_account or {}
    if not isinstance(per, dict) or not all(isinstance(v, dict) for v in per.values()):
        raise InvalidRequest("per_account maps a browser to its own params: {'biz-b/linkedin': {'page_id': '42'}}")
    extra = sorted(set(per) - set(names))
    if extra:
        raise InvalidRequest(f"per_account names {extra[0]}, which is not one of the accounts")
    if params is not None and not isinstance(params, dict):
        raise InvalidRequest("params must be a JSON object of name: value")
    out = []
    for name in names:
        merged = {**(params or {}), **per.get(name, {})}
        if surfaces:
            target = runner.connector_target(fv, name, merged)
            out.append(Account(on=name, params=target.caller_params, lane=target.lane, target=target))
        else:
            lane = runner.flows.resolve_lane(fv, name)
            out.append(Account(on=name, params=runner.flows.validate_params(fv, merged), lane=lane))
    return out


# ---------------------------------------------------------------- starting one


def _grant(ctx: Any) -> str | None:
    gid = getattr(getattr(ctx, "grant", None), "id", None)
    return gid or getattr(getattr(ctx, "principal", None), "grant_id", None)


def _twin(runner: Any, fv: Any, accounts: list[Account], grant: str | None, start: datetime | None) -> dict | None:
    """A fan-out still open that this keyless call repeats: same flow version, accounts, params, grant, start."""
    if not grant:
        return None
    now = runner.clock.now()
    want = [[a.on, a.params] for a in accounts]
    for doc in fanouts(runner).recent(fv.id, now - TWIN_WINDOW):
        if doc.get("version") != fv.version or doc.get("grant_id") != grant or doc.get("asked") != want:
            continue
        if doc.get("not_before") != (start.isoformat() if start else None):
            continue
        if any(_open(runner, c.get("run_id")) for c in doc["children"]):
            return doc
    return None


def _open(runner: Any, run_id: str | None) -> bool:
    if not run_id:
        return False
    run = runner.store.get_run(run_id)
    return run is not None and run.status in OPEN_STATUSES


def _slot(start: datetime | None, runner: Any) -> dict[str, float]:
    return {"at": start.timestamp()} if start is not None and start > runner.clock.now() else {}


async def _start_child(ctx: Any, runner: Any, fv: Any, fan_id: str, acc: Account, opts: dict[str, Any]) -> dict:
    """Authorize and queue one account's run; what the fan-out keeps of it (run_id, or why it was refused)."""
    from openajar.runner.tools import pace_row

    d = fv.definition
    key = f"{opts['key']}/{acc.on}" if opts.get("key") else None
    approval_id = decision = None
    try:
        if acc.target is not None:
            runner.check_connector(fv, acc.on)  # broken, pace: before any approval routing
            summary, content = runner.surfaces.approval(fv, acc.target)
        else:
            summary = runner.flows.run_summary(fv, acc.lane, acc.params)
            content = runner.flows.approval_content(fv, acc.lane, acc.params)
        try:
            decision = await ctx.authorize(fv.effect, lane_id=acc.on, domain=d.domain, summary=summary,
                                           content=content, **_slot(opts.get("start"), runner))
        except ApprovalPending as e:
            approval_id = e.approval_id
        surface = acc.on if acc.target is not None else None
        run, _ = runner.submit(flow_id=fv.id, version=fv.version, params=acc.params,
                               lane=None if surface else acc.lane, surface=surface, idempotency_key=key,
                               parent=fan_id, principal=ctx.principal, source="tool",
                               authorized=approval_id is None, approval_id=approval_id, grant_id=_grant(ctx),
                               not_before=opts.get("start"), auto=getattr(decision, "route", None) == "auto",
                               pace_id=pace_row(decision), rescue=opts.get("rescue"), trail=bool(opts.get("trail")))
    except OpenajarError as e:  # this account only: the others go on
        return {"on": acc.on, "lane": acc.lane, "run_id": None, "refused": {"code": e.code, "message": e.message}}
    return {"on": acc.on, "lane": acc.lane, "run_id": run.id}


def default_parallel(runtime: Any, runner: Any) -> int:
    """How many of a fan-out's children run at once by default: as many as the node's warm browser cap
    and its runner (which keeps one warm browser free for an agent's own work) allow."""
    lanes = runtime.get("lanes") if runtime is not None else None
    cap = getattr(getattr(lanes, "config", None), "max_warm_lanes", None)
    return max(1, min(int(cap) if isinstance(cap, int) else runner.max_concurrent, runner.max_concurrent))


async def start(ctx: Any, fv: Any, accounts: list[Account], *, wait_seconds: float, parallel: int | None = None,
                key: str | None = None, start_at: datetime | None = None, rescue: str | None = None,
                trail: bool = False) -> dict[str, Any]:
    """Start (or find again) a fan-out of `fv` for `accounts`; wait up to wait_seconds for it."""
    runner = ctx.runtime.require("runner")
    store = fanouts(runner)
    if key:
        found = store.by_key(key)
        if found is not None:
            if found["flow"] != fv.id or found.get("asked") != [[a.on, a.params] for a in accounts]:
                raise InvalidRequest(f"idempotency key {key!r} is already used by another fan-out; use a new key")
            return {**await view(ctx, runner, found, wait_seconds), "duplicate": True}
    if parallel is not None and (not isinstance(parallel, int) or isinstance(parallel, bool) or parallel < 1):
        raise InvalidRequest("parallel is how many accounts run at once: 1 or more")
    check_posts(runner, fv, [content_of(ctx.runtime, fv, a.on, a.lane, a.params) for a in accounts])
    twin = None if key else _twin(runner, fv, accounts, _grant(ctx), start_at)
    if twin is not None:
        return {**await view(ctx, runner, twin, wait_seconds), "duplicate": True}
    cap = default_parallel(ctx.runtime, runner)
    doc: dict[str, Any] = {
        "id": new_id("fan"), "flow": fv.id, "version": fv.version, "effect": str(fv.effect),
        "created_at": runner.clock.now().isoformat(), "idempotency_key": key, "grant_id": _grant(ctx),
        "principal": {k: getattr(ctx.principal, k, None) for k in ("kind", "id", "thread")},
        "parallel": min(parallel or cap, len(accounts)), "not_before": start_at.isoformat() if start_at else None,
        "asked": [[a.on, a.params] for a in accounts], "children": [],
    }
    store.put(doc)  # first, so a child dispatched at once finds its parent's limit
    opts = {"key": key, "start": start_at, "rescue": rescue, "trail": trail}
    for acc in accounts:
        doc["children"].append(await _start_child(ctx, runner, fv, doc["id"], acc, opts))
        store.put(doc)
    ctx.trace("flow_fanout", fanout=doc["id"], flow=fv.id, version=fv.version,
              accounts=[c["on"] for c in doc["children"]],
              refused=[c["on"] for c in doc["children"] if c.get("refused")])
    return await view(ctx, runner, doc, wait_seconds)


# ---------------------------------------------------------------- dispatch, reads, cancel


def fanout_turn(runner: Any, run: Any) -> bool:
    """May `run` start now? A fan-out's child waits while `parallel` of its siblings are running."""
    if not is_fanout(run.parent):
        return True
    doc = fanouts(runner).get(run.parent)
    if doc is None:
        return True
    limit = int(doc.get("parallel") or 1)
    running = 0
    for child in doc["children"]:
        rid = child.get("run_id")
        if rid and rid != run.id:
            sib = runner.store.get_run(rid)
            running += int(sib is not None and sib.status == RunStatus.RUNNING)
    return running < limit


def status_of(runs: list[Any], refused: int) -> str:
    """The parent's status, read from its children."""
    statuses = [r.status for r in runs]
    if any(s not in TERMINAL for s in statuses):
        if all(s in (RunStatus.WAITING_APPROVAL, RunStatus.WAITING_RESCUE) or s in TERMINAL for s in statuses):
            return "waiting"
        return "running"
    if not refused and statuses and all(s == RunStatus.SUCCEEDED_VERIFIED for s in statuses):
        return str(RunStatus.SUCCEEDED_VERIFIED)
    if not refused and statuses and all(s in SUCCEEDED for s in statuses):
        return str(RunStatus.SUCCEEDED_UNVERIFIED)
    if statuses and all(s == RunStatus.CANCELLED for s in statuses):
        return str(RunStatus.CANCELLED)
    if not any(s in SUCCEEDED for s in statuses):
        return str(RunStatus.FAILED)
    return str(RunStatus.PARTIAL)


def _seen(ctx: Any, target: str | None) -> bool:
    from openajar.runner.tools import flow_seen

    return bool(target) and flow_seen(ctx, str(target))


async def view(ctx: Any, runner: Any, doc: dict[str, Any], wait_seconds: float = 0.0) -> dict[str, Any]:
    """The fan-out as its caller sees it: one entry per account its grant sees, others only counted."""
    from openajar.runner.rescue.tools import label_brief
    from openajar.runner.tools import MAX_WAIT_S

    if wait_seconds > 0:
        await _wait(runner, doc, min(float(wait_seconds), MAX_WAIT_S))
    runs, entries, hidden, refused = [], [], 0, 0
    for child in doc["children"]:
        if not _seen(ctx, child["on"]):
            hidden += 1
            continue
        if child.get("refused"):
            refused += 1
            entries.append({"on": child["on"], "status": "refused", "error": child["refused"]})
            continue
        run = runner.get(child["run_id"])
        runs.append(run)
        entries.append({"on": child["on"], **label_brief(ctx, runner.describe(
            run, steps=run.terminal and run.status != RunStatus.SUCCEEDED_VERIFIED))})
    status = status_of(runs, refused)
    out: dict[str, Any] = {"id": doc["id"], "kind": "fanout", "flow": doc["flow"], "version": doc["version"],
                           "status": status, "done": status not in ("running", "waiting"),
                           "parallel": doc.get("parallel"), "accounts": entries,
                           "counts": _counts(entries), "created_at": doc["created_at"]}
    if hidden:
        out["hidden"] = hidden  # children on browsers outside this grant: not named back
    if not out["done"]:
        out["message"] = ("Each account runs as itself, one after another or side by side up to `parallel`. "
                          "Check back with run_status on this id; run_cancel on it stops every account.")
    return out


def _counts(entries: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for e in entries:
        counts[e["status"]] = counts.get(e["status"], 0) + 1
    return counts


async def _wait(runner: Any, doc: dict[str, Any], timeout: float) -> None:
    loop_time = runner.clock.monotonic
    deadline = loop_time() + timeout
    for child in doc["children"]:
        rid = child.get("run_id")
        if not rid:
            continue
        run = runner.get(rid)
        if run.status not in (RunStatus.QUEUED, RunStatus.RUNNING) or not run.authorized:
            continue
        if run.not_before is not None and run.not_before > runner.clock.now() and run.error is None:
            continue  # queued for a later slot: nothing to wait for now
        remaining = deadline - loop_time()
        if remaining <= 0:
            return
        await runner.wait(rid, remaining)


def get(runner: Any, fan_id: str) -> dict[str, Any]:
    doc = fanouts(runner).get(fan_id)
    if doc is None:
        raise NotFound(f"run {fan_id!r} not found")
    return doc


def seen_doc(ctx: Any, runner: Any, fan_id: str) -> dict[str, Any]:
    """The fan-out, or not_found when the caller sees none of its accounts."""
    doc = get(runner, fan_id)
    if not any(_seen(ctx, c["on"]) for c in doc["children"]):
        raise NotFound(f"run {fan_id!r} not found")
    return doc


async def status(ctx: Any, fan_id: str, *, wait_s: float = 0) -> dict[str, Any]:
    """The fan-out now, or once it is done or waiting, within wait_s (run_status's wait, at most MAX_WAIT_S)."""
    runner = ctx.runtime.require("runner")
    doc = seen_doc(ctx, runner, fan_id)
    for child in doc["children"]:
        if _seen(ctx, child["on"]):
            await ctx.authorize(Effect.READ, lane_id=child["on"])
    return await view(ctx, runner, doc, wait_s)


async def cancel(ctx: Any, fan_id: str) -> dict[str, Any]:
    """Cancel every child the caller sees that has not finished; a running one stops at its next step."""
    runner = ctx.runtime.require("runner")
    doc = seen_doc(ctx, runner, fan_id)
    for child in doc["children"]:
        rid = child.get("run_id")
        if not rid or not _seen(ctx, child["on"]) or runner.get(rid).terminal:
            continue
        await ctx.authorize(Effect.DRAFT, lane_id=child["on"], summary=f"Cancel run {rid} on {child['on']}")
        await runner.cancel(rid, by=ctx.principal.id)
    return await view(ctx, runner, doc)
