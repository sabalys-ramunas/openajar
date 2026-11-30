"""`openajar job wait <job id>`: wait for an environment's job to end, from a shell, with no model turns.

An agent starts a long build or test suite with terminal_job_start, then runs this in its own background
shell (Claude Code: a background Bash command, which wakes the model when it exits). Each wait is one
terminal_job_read(until_exit=true) over the same connection and grant as `openajar call`, so the job
stays an openajar job: in terminal_jobs, counted as use of the machine, its output kept on the node.
When it ends, the command prints the end of its output and its exit code, and exits with that code.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Annotated, Any

import typer

from openajar.client.call import CallError, NodeOpt, Session, UrlOpt, call_tool, open_session
from openajar.client.errors import ClientError

WAIT_S = 280  # one read's wait, as the node allows a long-waiting client (openajar.env.tools.JOB_WAIT_EXIT_S)
TAIL_BYTES = 4000
EXIT_STILL_RUNNING = 124  # --timeout passed and the job still runs (as timeout(1))
EXIT_NOT_EXITED = 125     # cancelled, timed out on the node, or lost


def wait_for(session: Session, job: str, *, on: str | None = None, timeout_s: float | None = None,
             say: Callable[[str], None] = lambda _: None, clock: Callable[[], float] = time.monotonic) -> dict:
    """Read the job until it ends (or `timeout_s` passes), then its end: the last read's fields with
    stdout and stderr the last TAIL_BYTES of each."""
    began = clock()
    base: dict[str, Any] = {"job": job, **({"on": on} if on else {})}
    while True:
        left = None if timeout_s is None else timeout_s - (clock() - began)
        if left is not None and left <= 0:
            break
        wait = WAIT_S if left is None else max(1, min(WAIT_S, int(left)))
        got = call_tool(session, "terminal_job_read", {**base, "until_exit": True, "wait_s": wait,
                                                        "stdout_offset": -1, "stderr_offset": -1})
        if not isinstance(got, dict):
            raise CallError(f"terminal_job_read answered {got!r}")
        if got.get("state") != "running":
            break
        say(f"job {job} still runs ({int(clock() - began)} s so far)")
    end = call_tool(session, "terminal_job_read", {**base, "stdout_offset": -TAIL_BYTES,
                                                   "stderr_offset": -TAIL_BYTES, "max_bytes": 2 * TAIL_BYTES + 2000})
    return end if isinstance(end, dict) else {"state": "unknown"}


def exit_code_of(end: dict) -> int:
    if end.get("state") == "running":
        return EXIT_STILL_RUNNING
    code = end.get("exit_code")
    return code if isinstance(code, int) and end.get("state") == "exited" else EXIT_NOT_EXITED


def wait_command(
    job: Annotated[str, typer.Argument(help="The job's id, from terminal_job_start (job-...).")],
    on: Annotated[str | None, typer.Option("--on", help="The environment's on (the job id alone is enough).")] = None,
    timeout: Annotated[float | None, typer.Option("--timeout", help="Give up after this many seconds "
                                                                   f"(exit {EXIT_STILL_RUNNING}; the job runs on).")]
    = None,
    node: NodeOpt = None,
    url: UrlOpt = None,
) -> None:
    """Wait for an environment's job to end, then print the end of its output and its exit code.

    For an agent's own background shell: it waits with no tool calls and no model turns, and the job
    stays an openajar job (terminal_jobs lists it, its output stays on the node).

    Example: openajar job wait job-5c01eb9f2d

    Exit code: the job's own; 124 when --timeout passed first; 125 when it was cancelled, timed out on the node or lost; 1 when the call failed."""
    try:
        with open_session(node, url, timeout=WAIT_S + 60) as session:
            end = wait_for(session, job, on=on, timeout_s=timeout, say=lambda line: typer.echo(line, err=True))
    except ClientError as exc:
        typer.secho(f"error: {exc.message}", err=True, fg=typer.colors.RED)
        if exc.hint:
            typer.echo(f"  {exc.hint}", err=True)
        raise typer.Exit(1) from None
    for stream, to_err in (("stdout", False), ("stderr", True)):
        text = str(end.get(stream) or "")
        if text:
            typer.echo(text.rstrip("\n"), err=to_err)
    state, code = end.get("state"), exit_code_of(end)
    took = f" after {end['duration_s']:g} s" if isinstance(end.get("duration_s"), int | float) else ""
    words = (f"job {job} still runs (--timeout passed)" if state == "running" else
             f"job {job} exited {end.get('exit_code')}{took}" if state == "exited" else
             f"job {job} {state}" + (f" ({end['signal']})" if end.get("signal") else "") + took)
    typer.echo(words, err=True)
    raise typer.Exit(code)


app = typer.Typer(no_args_is_help=True, help="An environment's background jobs, from a shell.")
app.command("wait")(wait_command)
