"""environment_pull_request, the tool: a pull request for a branch the environment pushed (the work is
openajar.environments.pulls)."""

from __future__ import annotations

from openajar.core import progress
from openajar.core.errors import OpenajarError
from openajar.core.models import Effect
from openajar.core.tools import ToolContext
from openajar.environments.errors import NoEnvironment
from openajar.environments.models import Environment


async def environment_pull_request(ctx: ToolContext, *, title: str, body: str | None = None,
                                   base: str | None = None, draft: bool = False,
                                   branch: str | None = None, proofs: bool | list[str] | None = None,
                                   on: str | None = None, commit: str | None = None, push: bool = False,
                                   close: bool = False) -> dict:
    """Open a pull request on GitHub for a branch your environment pushed, with the node's token (the VM
    has no gh). Only a branch this environment created; it never merges. commit="<message>" first
    commits every change git does not ignore and pushes; close=true then closes the environment. Your
    proofs go in its Proof section. Give the human its url. pull_request_failed: no token on the node,
    or GitHub or git refused.

    Args:
        title: Its title.
        body: Markdown: what changed, how it was tested.
        base: The branch to merge into (default: the repository's).
        draft: As a draft.
        branch: Which branch (default: the newest pushed; with commit, the current one or a new one).
        proofs: false: none; a list of proof ids or titles: only those.
        on: The on environment_open gave.
        commit: A commit message: commit all and push first.
        push: Push the current branch first.
        close: Close the environment after.
    """
    from openajar.environments import caller, pulls
    from openajar.environments.tools import _find, _mgr, environment_close

    mgr = _mgr(ctx)
    env = _find(ctx, on)
    if env is None:
        raise NoEnvironment("this chat has no environment; environment_open first, push a branch, then call this")
    shipping = commit is not None or bool(push)
    await ctx.authorize(Effect.READ, lane_id=None,
                        summary=(("commit and push, then " if commit is not None else "push, then " if push else "")
                                 + f"open a pull request for environment {env.id}'s branch on {env.repo}"
                                 + (", then close it" if close else "")))
    shipped = None
    try:
        if shipping:
            pulls.github_repo(env)  # not on GitHub: refused before anything is committed
            progress.step("committing and pushing" if commit is not None else "pushing")
            shipped = await pulls.commit_and_push(mgr, env, message=commit, branch=branch, title=title,
                                                  grant_id=getattr(caller.grant_of(ctx), "id", None))
            env = mgr.get(env.id)  # the git gateway recorded the push: the branch is the environment's own now
            branch = shipped.get("branch") or branch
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
    if shipped is not None:
        out["committed"] = {k: shipped[k] for k in ("commit", "files") if shipped.get(k)}
    out["next"] = (("opened. " if out["created"] else "it was open already. ") +
                   f"Give the human {out['url']}; do not delete the branch {out['branch']} while it is open")
    if close:
        try:
            closed = await environment_close(ctx, on=on)
        except OpenajarError as e:  # the pull request stands; the machine is still open, and why
            out["closed"] = {"state": env.state, "why": f"{e.code}: {e.message}"}
            out["next"] += ". The environment is still open: " + e.message
        else:
            out["closed"] = {k: closed[k] for k in ("state", "machine", "cost_eur", "still_working", "saves")
                             if k in closed}
            out["next"] += ". The environment is " + ("closing" if closed.get("state") == "closing" else "closed")
    return out
