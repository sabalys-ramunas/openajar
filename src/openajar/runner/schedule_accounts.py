"""A schedule for several accounts (docs/design/many-accounts.md): one schedule per account, made together,
so each account fires on its own, with its own pace slot, holds and history, and nothing of one account's
fire waits for another's.

    add_for_accounts(scheduler, flow="any.linkedin.post", accounts=["biz-a/linkedin", "biz-b/linkedin"],
                     cron="0 9 * * 1", per_account={"biz-b/linkedin": {"text": "..."}}, principal=OWNER)

All or none: every account is checked first (its lane, its params, the grant), a schedule that would post
the same content from two accounts of one site is refused (openajar.runner.same_content, since every fire
would post it again), and only then are the schedules made. A pattern matches the node's lanes. At most
fanout.MAX_ACCOUNTS accounts.
"""

from __future__ import annotations

from typing import Any

from openajar.core.errors import InvalidRequest
from openajar.runner import fanout
from openajar.runner.same_content import check_posts, content_of


class _Owner:
    """A context that sees every lane: the owner's own CLI or panel call (its grant is checked by add())."""

    def __init__(self, runtime: Any):
        self.runtime = runtime

    def can_access_lane(self, lane_id: str) -> bool:
        return True


def add_for_accounts(scheduler: Any, *, flow: str, accounts: Any, params: dict[str, Any] | None = None,
                     per_account: dict[str, Any] | None = None, version: str | None = None,
                     **kwargs: Any) -> list[tuple[Any, dict[str, Any]]]:
    """One schedule per account, made together; [(schedule, extras), ...] in the accounts' order."""
    if kwargs.get("on") is not None:
        raise InvalidRequest("pass either on (one browser) or accounts (several), not both")
    if kwargs.get("route") is not None:
        raise InvalidRequest("a trigger's schedule fires one route; accounts are for a flow")
    runner = scheduler.runner
    fv = runner.flows.get(flow, version)
    ctx = _Owner(scheduler.runtime)
    names = fanout.expand(ctx, fv, accounts)
    accs = fanout.accounts_of(ctx, runner, fv, names, params, per_account)
    check_posts(runner, fv, [content_of(scheduler.runtime, fv, a.on, a.lane, a.params) for a in accs])
    for acc in accs:  # every grant check before anything is made
        scheduler.runner.check_grant(_grant(scheduler, kwargs), kwargs.get("principal"), effect=fv.effect,
                                     lane=acc.lane)
    return [scheduler.add(flow=flow, params=acc.params, on=acc.on, version=version, **kwargs) for acc in accs]


def _grant(scheduler: Any, kwargs: dict[str, Any]) -> str | None:
    from openajar.runner.owner import is_owner
    from openajar.runner.run_rules import OWNER_GRANT

    principal = kwargs.get("principal")
    dump = getattr(principal, "model_dump", None)
    p = dump() if callable(dump) else dict(principal or {})
    return kwargs.get("grant_id") or p.get("grant_id") or (OWNER_GRANT if not p.get("id") or is_owner(p) else None)
