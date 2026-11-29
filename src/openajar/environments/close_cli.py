"""`openajar environments close <id>`: the owner's close of an environment, from the node's shell.

Its command joins `openajar environments` (openajar.environments.cli's app; resume_cli imports this module). It asks the
running node (POST /api/environments/{id}/close, the owner in person: openajar.environments.closing.owner_close) to
close it now, so the machine goes with its browser and tunnels and the answer says what became of it. With no
node answering (none runs here, or an older one without that route) it closes it from here: a keep "save" one
waits for the node (only the node saves), any other has its machine deleted as `openajar vm destroy` does and its
record closed (field report 2026-11-29: this command only marked the record and promised a pass of agentosd's,
which in local mode is no process of its own and, with a close of the node's own still counted as running,
never came).
"""

from __future__ import annotations

import asyncio
import contextlib
from typing import Annotated, Any

import typer

from openajar.core.errors import InvalidRequest, NotFound, OpenajarError
from openajar.environments import cli as base
from openajar.environments.cli import app


@app.command()
def close(env_id: Annotated[str, typer.Argument(metavar="ID", help="An environment id, like e7k2.")],
          discard: Annotated[bool, typer.Option("--discard", help="Close it even with work that is not pushed.")]
          = False) -> None:
    """Close an environment now; refused while its work is not pushed, unless --discard.

    The running node (agentosd, or openajar local's service) closes it at once: its browser, tunnels and
    machine go, a keep "save" one saved first. It says what became of the machine. With no node
    running, this deletes the machine itself."""
    mgr, vms = base._managers()
    try:
        env = mgr.get(env_id)
    except (NotFound, ValueError):
        raise base._fail(NotFound(f"no environment {env_id}")) from None
    if not env.open:
        typer.echo(f"Environment {env.id} is already {env.state}.")
        return
    out = _node_close(env.id, discard)
    if out is not None:
        typer.echo(_closed_words(out))
        if out["state"] != "closing" and out["machine"] not in ("deleted", "none", "paused"):
            raise typer.Exit(1)
        return
    _close_here(mgr, vms, env, discard)


def _closed_words(out: dict) -> str:
    return f"Environment {out['id']} ({out['title']}): {out['next']}."


def _node_close(env_id: str, discard: bool) -> dict | None:
    """The running node's close of the environment (POST /api/environments/{id}/close, the owner in person), or
    None when no node answers here or it is a node without that route (an older one): then this CLI closes it."""
    from openajar.core.config import config_path, load_config

    home = base._home()
    if not config_path(home).exists():
        return None
    cfg = load_config(home)
    if not cfg.mcp_token:
        return None
    import httpx

    from openajar.commands.base import operator_presence

    try:
        with base._http_client() as http:
            r = http.post(f"{base._daemon_base(cfg)}/api/environments/{env_id}/close", json={"discard": discard},
                          headers={"Authorization": f"Bearer {cfg.mcp_token}", **operator_presence(cfg)})
    except httpx.TransportError:
        return None
    if r.status_code in (404, 405):
        return None
    if r.status_code != 200:
        raise base._fail(InvalidRequest(base._daemon_error(r)))
    return r.json()


def _close_here(mgr: Any, vms: Any, env: Any, discard: bool) -> None:
    """No node runs: the close from this shell. A keep "save" one without --discard waits for the node (only it
    saves); any other has its machine deleted from here, as `openajar vm destroy` does, then its record closed."""
    if env.keep == "save" and not discard:
        pass  # the node saves it (disk snapshot and files) before it deletes the machine
    elif not discard and env.state == "ready":
        repos = base._git_state(vms, env)
        unsaved = mgr.unsaved_of(repos) if repos is not None else {"dirty_files": [], "unpushed": []}
        if repos is None or unsaved:
            from openajar.environments.errors import UnsavedWork

            why = ("its machine does not answer, so its work cannot be checked" if repos is None else
                   f"it has {base._unsaved_words(unsaved)}")
            raise base._fail(UnsavedWork(f"environment {env.id}: {why}; run again with --discard to delete it anyway"))
    reason = "closed by the owner (openajar environments close)" + (" (discarded)" if discard else "")

    def closing(e: Any) -> bool:
        if not e.open:
            return False
        e.state, e.closed_reason = "closing", reason
        return True

    # one write transaction: a node records calls on the same row meanwhile, and neither loses the other's
    env = mgr.store.update(env.id, closing)
    if env.state != "closing":
        typer.echo(f"Environment {env.id} is already {env.state}.")
        return
    if env.keep == "save" and not discard:
        typer.echo(f"Closing {env.id} ({env.title}). No node runs here, and only the node saves it: once it runs "
                   "(`openajar local start`, or agentosd on a server) it saves it, then deletes its machine. "
                   f"`openajar environments close {env.id} --discard` deletes it now without a save.")
        return
    state, why = asyncio.run(_delete_here(vms, env, reason))
    if state not in ("deleted", "none"):
        from openajar.environments.closing import left_words

        raise base._fail(OpenajarError(left_words(env, why or f"the provider still has it ({state})")))

    def closed(e: Any) -> None:
        e.state, e.closed_at, e.vm_state = "closed", mgr._clock(), state

    mgr.store.update(env.id, closed)
    with contextlib.suppress(Exception):  # its ssh entry only names a machine that is gone
        mgr.ssh_down(env)
    typer.echo(f"Closed {env.id} ({env.title}): its machine is {state}. No node runs here, so its browser and "
               "terminal lanes go when the node next starts.")


async def _delete_here(vms: Any, env: Any, reason: str) -> tuple[str, str | None]:
    """The environment's machine deleted from this shell: ("deleted" | "none" | "deleting" | "unknown", why not)."""
    if not env.vm_id:
        return "none", None
    try:
        rec = vms.store.get(env.vm_id)
    except NotFound:
        return "none", None
    try:
        if rec.live:  # deleting is live too: the provider's delete is sent again
            rec = await vms.destroy(rec.id, reason=f"environment {env.id}: {reason}")
    except Exception as e:  # noqa: BLE001 - named to the owner, with the command that deletes it
        return "unknown", str(getattr(e, "message", e))
    if rec.state in ("deleted", "failed"):
        return "deleted", None
    return rec.state, rec.error
