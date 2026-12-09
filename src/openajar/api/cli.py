"""`openajar panel ...`, mounted by the lead in openajar.cli."""

from __future__ import annotations

import webbrowser
from pathlib import Path
from typing import Annotated
from urllib.parse import quote

import typer

from openajar.api.auth import CODE_TTL_SECONDS, create_login_code

app = typer.Typer(no_args_is_help=True, help="The web panel.")

ORG = "local"  # the panel's one organisation on a node (openajar.policy.notifier.Notifier.ORG)


@app.callback()
def panel() -> None:
    """The web panel."""


def landing(next_path: str | None, approval: str | None) -> str | None:
    """Where the panel goes once signed in: --next as given (a path on the panel), or the approval's
    card in Needs you. None: the panel's home."""
    if approval:
        return f"/{ORG}/needs-you#{approval}"
    if next_path:
        if not next_path.startswith("/") or next_path.startswith("//"):
            raise typer.BadParameter("--next is a path on the panel, such as /local/needs-you")
        return next_path
    return None


def with_landing(url: str, target: str | None) -> str:
    """The sign-in link, told where to go after: the page reads `next` beside the code, after the #."""
    return f"{url}&next={quote(target, safe='/')}" if target else url


def _node_here(home: Path | None) -> bool:
    from openajar.core.config import config_path

    try:
        return config_path(home).is_file()
    except OSError:
        return False


def _remote_link(node: str | None) -> str:
    """A link minted on the node this computer reached with `openajar connect`, over its SSH, that
    opens through this computer's tunnel."""
    from openajar.client.cli import _only_connection, client, fail
    from openajar.client.errors import ClientError
    from openajar.client.install import RemoteInstaller

    c = client()
    try:
        conn = c.get(node) if node else _only_connection(c)
        ssh = c._require("ssh", "install OpenSSH")
    except ClientError as exc:
        raise fail(exc) from None
    link = RemoteInstaller(ssh, lambda _line: None).sign_in_link(conn.ssh_host, conn.remote_home, conn.local_port)
    if link is None:
        typer.secho(f"error: {conn.ssh_host} did not give a sign-in link", err=True, fg=typer.colors.RED)
        typer.echo(f"  On the node, run: sudo openajar panel login --base-url http://localhost:{conn.local_port}",
                   err=True)
        raise typer.Exit(1)
    return link


@app.command()
def login(
    base_url: Annotated[str | None, typer.Option(help="Where you open the panel, e.g. http://localhost:7400.")] = None,
    home: Annotated[Path | None, typer.Option(envvar="OPENAJAR_HOME", help="Node data directory.")] = None,
    ttl: Annotated[int, typer.Option(help="Seconds the link stays valid.")] = CODE_TTL_SECONDS,
    open_browser: Annotated[bool, typer.Option(
        "--open", help="Open the link in this computer's browser instead of printing it.")] = False,
    approval: Annotated[str | None, typer.Option(help="Land on this approval in Needs you once signed in.")] = None,
    next_path: Annotated[str | None, typer.Option("--next", help="Land on this panel path once signed in.")] = None,
    node: Annotated[str | None, typer.Option(
        help="From a computer with several connections: which one (see `openajar nodes`).")] = None,
) -> None:
    """A one-time sign-in link for the panel (valid for 10 minutes, works once). On the node it is minted
    here; on a computer connected with `openajar connect`, on the node over SSH, opening through the tunnel."""
    target = landing(next_path, approval)
    if _node_here(home) or base_url is not None:
        url = create_login_code(home, base_url=base_url, ttl_seconds=ttl).url
        remote = False
    else:
        url = _remote_link(node)
        remote = True
    url = with_landing(url, target)
    minutes = max(1, ttl // 60)
    if open_browser:
        if webbrowser.open(url):
            typer.echo(f"Opened the panel in your browser, signed in{' on the approval' if approval else ''}. "
                       f"The link worked once and ends in {minutes} minutes.")
            return
        typer.echo("No browser could be opened here, so here is the link instead.")
    typer.echo(f"Open this link within {minutes} minutes. It works once:\n\n  {url}\n")
    if not remote:
        typer.echo("From your computer, reach the node first: ssh -N -L 7400:localhost:7400 <your node>. "
                   "Or, on a computer set up with `openajar connect`, run `openajar panel login --open` there.")
