"""`openajar lane file put LANE PATH [--name NAME]`: copy a file into a lane's inbox, where browser_upload takes it.

Use it for a file too large to paste through a chat, or one already on a disk. It ends in the store the
browser_file_put tool writes (openajar.node.files.LaneFiles.put_bytes), so the file is checked and recorded the
same way: the type is judged by its bytes, the size limit applies, and the .meta.json is written there.

- On the node, PATH is read from that computer's disk.
- On a computer connected with `openajar connect`, the file is streamed over the connection's SSH to the node's
  own `openajar lane file put`, which stores it. It is not kept on this computer.

It lives in client/, not commands/: it needs the client's SSH connections, and commands/ may not import client/.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Annotated, Any, BinaryIO

import typer

from openajar.client.cli import _only_connection, client
from openajar.client.cli import fail as client_fail
from openajar.client.errors import ClientError
from openajar.client.install import RemoteInstaller
from openajar.client.state import Connection
from openajar.commands.base import LaneIdArg, fail, fail_coded, initialized_config, run_manager
from openajar.commands.lanes import lane_app
from openajar.core.config import config_path, home_from_env
from openajar.core.errors import OpenajarError
from openajar.core.models import LaneKind
from openajar.node.files import human_size

lane_file_app = typer.Typer(no_args_is_help=True,
                            help="A lane's files. `put` copies one into its inbox, for browser_upload.")
lane_app.add_typer(lane_file_app, name="file")


@lane_file_app.command("put")
def lane_file_put(
    lane_id: LaneIdArg,
    path: Annotated[str, typer.Argument(help="The file, on this computer. `-` reads standard input (then give "
                                             "--name).")],
    name: Annotated[str | None, typer.Option(help="The name the site sees (default: the file's own name).")] = None,
    node: Annotated[str | None, typer.Option(
        help="From a computer with several connections: which one (see `openajar nodes`).")] = None,
) -> None:
    """Copy a file into a lane's inbox, for browser_upload. It prints the file id to attach. Use it for a large
    photo or video, or a file already on a disk, instead of pasting it through a chat. On a computer connected
    with `openajar connect`, the file goes to the node over SSH."""
    if config_path(home_from_env()).is_file():
        if node is not None:
            raise fail("--node is for a computer connected with `openajar connect`; leave it out on the node")
        _put_here(lane_id, path, name)
    else:
        _put_over_ssh(lane_id, path, name, node)


# ---- on the node -------------------------------------------------------------------------------

def _put_here(lane_id: str, path: str, name: str | None) -> None:
    cfg = initialized_config()
    _browser_lane(lane_id)
    from openajar.node.io_tools import lane_files_at  # the browser tools stay unloaded until a put

    files = lane_files_at(cfg, lane_id)
    data, file_name = _read_local(path, name, files.config.max_bytes)
    try:
        stored = files.put_bytes(file_name, data)  # the same store as the browser_file_put tool
    except OpenajarError as exc:
        raise fail_coded(exc.code, exc.message) from None
    typer.echo(f"Stored {stored.name} in the inbox of {lane_id} ({human_size(stored.size)}, {stored.mime}).")
    typer.echo(f"file id: {stored.id}")
    typer.echo(f'Attach it with browser_upload(on="{lane_id}", ref=<the file field or its button>, '
               f'file_id="{stored.id}").')


async def _lookup(manager: Any, lane_id: str) -> Any:
    return manager.get(lane_id)


def _browser_lane(lane_id: str) -> None:
    info = run_manager(lambda manager: _lookup(manager, lane_id))
    if info.spec.kind is not LaneKind.BROWSER:
        raise fail(f"{lane_id} is a {info.spec.kind.value}, not a browser: files are for browsers")


def _bounded(stream: BinaryIO, cap: int, what: str) -> bytes:
    data = stream.read(cap + 1)  # one byte past the limit is enough to refuse
    if len(data) > cap:
        raise fail(f"{what} is larger than the {human_size(cap)} limit")
    return data


def _read_local(path: str, name: str | None, cap: int) -> tuple[bytes, str]:
    """(the bytes, the name they are stored under) from standard input or a file on this computer."""
    if path == "-":
        if not name:
            raise fail("standard input has no file name: give --name, for example --name photo.jpg")
        return _bounded(sys.stdin.buffer, cap, "standard input"), name
    source = Path(path).expanduser()
    if not source.is_file():
        raise fail(f"{path} is not a file on this computer")
    try:
        with source.open("rb") as handle:
            data = _bounded(handle, cap, path)
    except OSError as exc:
        raise fail(f"cannot read {path}: {exc.strerror or exc}") from None
    return data, name or source.name


# ---- from a computer connected with `openajar connect` -------------------------------------------

def _put_over_ssh(lane_id: str, path: str, name: str | None, node: str | None) -> None:
    c = client()
    try:
        conn = c.get(node) if node else _only_connection(c)
        ssh = c._require("ssh", "install OpenSSH")
    except ClientError as exc:
        raise client_fail(exc) from None
    if path == "-":
        if not name:
            raise fail("standard input has no file name: give --name, for example --name photo.jpg")
        _send(conn, ssh, lane_id, name, sys.stdin.buffer)
        return
    source = Path(path).expanduser()
    if not source.is_file():
        raise fail(f"{path} is not a file on this computer")
    try:
        with source.open("rb") as handle:
            _send(conn, ssh, lane_id, name or source.name, handle)
    except OSError as exc:
        raise fail(f"cannot read {path}: {exc.strerror or exc}") from None


def _send(conn: Connection, ssh: str, lane_id: str, name: str, source: BinaryIO) -> None:
    try:
        proc = RemoteInstaller(ssh, lambda _line: None).put_lane_file(conn.ssh_host, conn.remote_home, lane_id,
                                                                      name, source)
    except ClientError as exc:
        raise client_fail(exc) from None
    if proc.stdout:
        typer.echo(proc.stdout, nl=False)  # the node's own lines: stored, the file id, the browser_upload to use
    if proc.returncode != 0:
        if proc.stderr:
            typer.echo(proc.stderr.rstrip(), err=True)
        raise typer.Exit(1)
