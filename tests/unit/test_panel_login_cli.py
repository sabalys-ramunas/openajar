"""`openajar panel login`: the link, where it lands once signed in, and --open (the code goes to the
browser, never to the terminal an agent reads)."""

from __future__ import annotations

import pytest
import typer
from typer.testing import CliRunner

from openajar.api import cli as panel_cli


@pytest.fixture
def node_home(tmp_path, monkeypatch):
    home = tmp_path / "home"
    home.mkdir()
    (home / "node.toml").write_text('name = "node-1"\nmcp_port = 7410\n')
    monkeypatch.setenv("OPENAJAR_HOME", str(home))
    return home


def test_the_link_lands_on_the_approval_once_signed_in(node_home):
    r = CliRunner().invoke(panel_cli.app, ["login", "--approval", "ap_123"])
    assert r.exit_code == 0, r.output
    assert "http://localhost:7410/login#code=" in r.output and "&next=/local/needs-you%23ap_123" in r.output


def test_open_hands_the_link_to_the_browser_and_prints_no_code(node_home, monkeypatch):
    opened: list[str] = []
    monkeypatch.setattr(panel_cli.webbrowser, "open", lambda url: opened.append(url) or True)
    r = CliRunner().invoke(panel_cli.app, ["login", "--open", "--approval", "ap_123"])
    assert r.exit_code == 0, r.output
    assert len(opened) == 1 and "#code=" in opened[0] and "next=/local/needs-you%23ap_123" in opened[0]
    assert "code=" not in r.output and "Opened the panel" in r.output and "—" not in r.output


def test_next_is_a_path_on_the_panel_only():
    assert panel_cli.landing("/local/settings", None) == "/local/settings"
    for bad in ("https://evil.example", "//evil.example"):
        with pytest.raises(typer.BadParameter):
            panel_cli.landing(bad, None)


def test_a_computer_with_no_node_mints_over_its_connection(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAJAR_HOME", str(tmp_path / "nothing-here"))
    monkeypatch.setattr(panel_cli, "_remote_link", lambda node: "http://localhost:7411/login#code=abc")
    opened: list[str] = []
    monkeypatch.setattr(panel_cli.webbrowser, "open", lambda url: opened.append(url) or True)
    r = CliRunner().invoke(panel_cli.app, ["login", "--open", "--approval", "ap_9"])
    assert r.exit_code == 0, r.output
    assert opened == ["http://localhost:7411/login#code=abc&next=/local/needs-you%23ap_9"]


def test_the_remote_login_script_runs_as_the_owner_of_the_node_home(tmp_path):
    """The node's home belongs to agentosd's user (openajar, agentos, or root): the script runs the CLI as
    that user, with runuser from root and sudo -n from anyone else, and directly when it already is them."""
    import subprocess

    from openajar.client.install import login_script

    script = login_script("/var/lib/openajar", 7411)
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()

    def shim(name: str, body: str) -> None:
        (bin_dir / name).write_text(f"#!/bin/sh\n{body}\n")
        (bin_dir / name).chmod(0o755)

    def run(uid: str, user: str) -> str:
        shim("id", f'[ "$1" = "-un" ] && echo {user} || echo {uid}')
        return subprocess.run(["sh", "-c", script], capture_output=True, text=True, check=False,
                              env={"PATH": f"{bin_dir}:/usr/bin:/bin"}).stdout

    for name in ("runuser", "sudo", "env"):
        shim(name, f'echo {name} "$@"')
    shim("stat", "echo agentos")
    assert run("0", "root").startswith("runuser -u agentos -- env OPENAJAR_HOME=/var/lib/openajar")
    assert "panel login --base-url http://localhost:7411" in run("0", "root")
    assert run("1000", "ramunas").startswith("sudo -n -u agentos env")
    assert run("998", "agentos").startswith("env OPENAJAR_HOME=")
