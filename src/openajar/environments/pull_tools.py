"""environment_pull_request, the tool: a pull request for a branch the environment pushed (the work is
openajar.environments.pulls)."""

from __future__ import annotations

from openajar.core.errors import OpenajarError
from openajar.core.models import Effect
from openajar.core.tools import ToolContext
from openajar.environments.errors import NoEnvironment
from openajar.environments.models import Environment


async def environment_pull_request(ctx: ToolContext, *, title: str, body: str | None = None,
                                   base: str | None = None, draft: bool = False,
                                   branch: str | None = None, proofs: bool | list[str] | None = None,
                                   on: str | None = None) -> dict:
    """Open a pull request on GitHub for a branch your environment pushed, with the node's GitHub
    token (the VM has no gh and no credential). Only a branch this environment created; it never
    merges. Your proofs (screenshots, recordings) go in its Proof section, stored on the repository's
    agentos-proofs branch, never in the diff. One already open for the branch comes back with its
    Proof section brought up to date. Give the human its url. pull_request_failed: no token on the
    node, or GitHub refused.

    Args:
        title: The pull request's title.
        body: Its description (Markdown): what changed, how it was tested.
        base: The branch to merge into (default: the repository's default branch).
        draft: Open it as a draft.
        branch: Which pushed branch (default: the newest one this environment pushed).
        proofs: false leaves the proofs out; a list of proof ids or titles shows only those.
        on: The on environment_open gave.
    """
    from openajar.environments import pulls
    from openajar.environments.tools import _find, _mgr

    mgr = _mgr(ctx)
    env = _find(ctx, on)
    if env is None:
        raise NoEnvironment("this chat has no environment; environment_open first, push a branch, then call this")
    await ctx.authorize(Effect.READ, lane_id=None,
                        summary=f"open a pull request for environment {env.id}'s branch on {env.repo}")
    try:
        out = await pulls.open_pull_request(mgr, env, title=title, body=body, base=base, draft=draft, branch=branch,
                                            proofs=proofs)
    except OpenajarError as e:
        mgr.record_call(env.terminal_lane, "environment_pull_request", ok=False, error=e.code)
        raise
    row = {"url": out["url"], "number": out["number"], "branch": out["branch"], "base": out["base"]}

    def add(e: Environment) -> None:
        e.pull_requests = [p for p in e.pull_requests if p.get("url") != row["url"]][-9:] + [row]

    mgr.store.update(env.id, add)
    mgr.record_call(env.terminal_lane, "environment_pull_request", ok=True, summary=str(out["url"]))
    ctx.trace("environment_pull_request", lane=env.terminal_lane, environment=env.id, url=out["url"])
    out["next"] = (("opened. " if out["created"] else "it was open already. ") +
                   f"Give the human {out['url']}; do not delete the branch {out['branch']} while it is open")
    return out
