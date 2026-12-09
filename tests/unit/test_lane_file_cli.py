"""`openajar lane file put` (openajar.client.lane_file): a file into a lane's inbox, from the node's own disk, or from
a computer connected with `openajar connect` over SSH. The entry it writes is the one browser_upload takes."""

from __future__ import annotations

import asyncio
import hashlib
import json
import os
import random
import re
import shlex
import subprocess
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fakes import FakeLaneManager
from test_io_tools import Ctx, Interaction, Lanes
from typer.testing import CliRunner

from openajar.cli import app
from openajar.client import install, lane_file
from openajar.commands import base as cli_base
from openajar.core.config import load_config
from openajar.core.runtime import Runtime
from openajar.node import daemon, io_tools
from openajar.node.files import FilesConfig

LANE = "acme/instagram"
JPEG = b"\xff\xd8\xff\xe0" + random.Random(3).randbytes(4000)
EM_DASH = "—"
RUNNER = CliRunner()


@pytest.fixture
def home(tmp_path, monkeypatch):
    home = tmp_path / "agentos-home"
    monkeypatch.setenv("OPENAJAR_HOME", str(home))
    return home


@pytest.fixture
def node(home, monkeypatch):
    """A node with one browser lane. The lane store is FakeLaneManager, and no daemon runs."""
    assert RUNNER.invoke(app, ["node", "init"]).exit_code == 0
    manager = FakeLaneManager(load_config(home))
    monkeypatch.setattr(daemon, "build_lane_manager", lambda cfg: manager)

    def no_daemon(method, url, *, body, headers):
        raise httpx.ConnectError("connection refused")

    monkeypatch.setattr(cli_base, "_send", no_daemon)
    created = RUNNER.invoke(app, ["lane", "create", LANE])
    assert created.exit_code == 0, created.output
    return home


def put(*args: str, input: bytes | None = None):
    return RUNNER.invoke(app, ["lane", "file", "put", *args], input=input)


def photo(tmp_path: Path, name: str = "beach.jpg", data: bytes = JPEG) -> Path:
    path = tmp_path / "Pictures" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


# ---- on the node --------------------------------------------------------------------------------

def test_the_node_stores_a_file_that_browser_upload_takes(node, tmp_path):
    out = put(LANE, str(photo(tmp_path)))
    assert out.exit_code == 0, out.output
    assert EM_DASH not in out.output
    file_id = re.search(r"^file id: (in_[0-9a-f]{12})$", out.output, re.MULTILINE).group(1)

    entry = load_config(node).lane_dir(LANE) / "files" / "inbox" / file_id
    assert (entry / "beach.jpg").read_bytes() == JPEG
    meta = json.loads((entry / ".meta.json").read_text())
    assert meta["box"] == "inbox" and meta["status"] == "complete" and meta["mime"] == "image/jpeg"
    assert meta["size"] == len(JPEG) and meta["sha256"] == hashlib.sha256(JPEG).hexdigest()

    config = load_config(node)
    lanes = Lanes(config)
    lanes.add(LANE)
    runtime = Runtime(config=config, lanes=lanes, interaction=Interaction())
    uploaded = asyncio.run(io_tools.browser_upload(Ctx(runtime), on=LANE, ref="e7", file_id=file_id))
    assert uploaded["ok"] and uploaded["file_ids"] == [file_id]


def test_standard_input_needs_a_name_and_takes_one(node):
    refused = put(LANE, "-", input=JPEG)
    assert refused.exit_code == 1 and "give --name" in refused.output
    out = put(LANE, "-", "--name", "beach.jpg", input=JPEG)
    assert out.exit_code == 0, out.output
    assert "Stored beach.jpg in the inbox of acme/instagram" in out.output


def test_the_inbox_refusals_apply_to_the_cli_too(node, tmp_path):
    zipped = tmp_path / "bundle.zip"
    zipped.write_bytes(b"PK\x03\x04" + b"0" * 200)
    out = put(LANE, str(zipped))
    assert out.exit_code == 1 and "the inbox takes only" in out.output


def test_the_nodes_size_limit_applies(node, tmp_path, monkeypatch):
    monkeypatch.setattr(FilesConfig, "from_node", classmethod(lambda cls, cfg: cls(max_bytes=1000)))
    out = put(LANE, str(photo(tmp_path)))
    assert out.exit_code == 1 and "larger than the 1000 bytes limit" in out.output


def test_a_missing_file_or_an_unknown_lane_is_a_plain_error(node, tmp_path):
    out = put(LANE, str(tmp_path / "nope.jpg"))
    assert out.exit_code == 1 and "is not a file on this computer" in out.output
    out = put("acme/nobody", str(photo(tmp_path)))
    assert out.exit_code == 1 and "acme/nobody" in out.output and "Traceback" not in out.output


def test_node_flag_is_for_a_connected_computer(node, tmp_path):
    out = put(LANE, str(photo(tmp_path)), "--node", "mynode")
    assert out.exit_code == 1 and "leave it out on the node" in out.output


# ---- from a computer connected with `openajar connect` ---------------------------------------------

def connected(monkeypatch, run) -> None:
    """A computer with one connection (no node.toml here): ssh is `ssh`, and `run` stands for subprocess.run."""
    conn = SimpleNamespace(ssh_host="mynode", remote_home="/var/lib/agentos")
    fake = SimpleNamespace(connections=lambda: [conn], get=lambda name: conn, _require=lambda tool, hint: "ssh")
    monkeypatch.setattr(lane_file, "client", lambda: fake)
    monkeypatch.setattr(install.subprocess, "run", run)


def test_a_connected_computer_streams_the_file_to_the_node_over_ssh(home, tmp_path, monkeypatch):
    calls = []

    def run(argv, **kwargs):
        calls.append((argv, kwargs))
        return subprocess.CompletedProcess(argv, 0, stdout="file id: in_0123456789ab\n", stderr="")

    connected(monkeypatch, run)
    path = photo(tmp_path)
    out = put(LANE, str(path))
    assert out.exit_code == 0, out.output
    assert "file id: in_0123456789ab" in out.output
    argv, kwargs = calls[0]
    assert argv[0] == "ssh" and "BatchMode=yes" in argv and "mynode" in argv
    assert argv[-1] == install.lane_file_command("/var/lib/agentos", LANE, "beach.jpg")
    assert kwargs["stdin"].name == str(path)  # the bytes go up the SSH pipe, not into a command line


def test_an_unreachable_node_is_a_plain_error(home, tmp_path, monkeypatch):
    def run(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 255, stdout="", stderr="ssh: Could not resolve hostname mynode")

    connected(monkeypatch, run)
    out = put(LANE, str(photo(tmp_path)))
    assert out.exit_code == 1 and "error:" in out.output and "Traceback" not in out.output


def test_the_remote_command_quotes_every_value_and_runs_as_the_service_user(tmp_path, monkeypatch):
    if os.geteuid() == 0:
        pytest.skip("the root branch runs runuser, which this test does not fake")
    fake_bin = tmp_path / "bin"
    fake_bin.mkdir()
    sudo = fake_bin / "sudo"  # prints each argument on its own line, in place of running it
    sudo.write_text('#!/bin/sh\nfor a in "$@"; do printf "%s\\n" "$a"; done\n')
    sudo.chmod(0o755)
    name = "x'; touch PWNED; echo '.jpg"
    argv = shlex.split(install.lane_file_command("/var/lib/agentos home", LANE, name))
    assert argv[:2] == ["sh", "-c"]
    monkeypatch.setenv("PATH", f"{fake_bin}{os.pathsep}{os.environ['PATH']}")
    proc = subprocess.run(argv, capture_output=True, text=True, cwd=tmp_path, check=False)
    lines = proc.stdout.splitlines()
    assert lines[:4] == ["-n", "-u", "openajar", "env"]
    assert "OPENAJAR_HOME=/var/lib/agentos home" in lines and install.OPENAJAR_BIN in lines
    assert lines[-6:] == ["lane", "file", "put", LANE, "-", f"--name={name}"]
    assert not (tmp_path / "PWNED").exists()
