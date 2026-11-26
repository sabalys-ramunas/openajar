"""The agent's own ssh in local mode (openajar.environments.sshaccess): the host entry in
OPENAJAR_HOME/ssh/config is written when an environment is ready and goes when it closes or fails, the
Include at the top of ~/.ssh/config, no `ssh` on a server node, and the agent's ssh sessions counting as
use for the idle rule. HOME is a temporary folder in every test: nothing reaches this computer's ~/.ssh.
The fake machine answers the node's commands (no SSH here)."""

from __future__ import annotations

import stat
import subprocess
from datetime import timedelta
from pathlib import Path

import pytest
from test_environments import node, opened  # noqa: F401  (node is a fixture)

from openajar.core.models import utcnow
from openajar.env.models import ExecResult
from openajar.environments import sshaccess


@pytest.fixture(autouse=True)
def user_home(tmp_path, monkeypatch):
    user = tmp_path / "user"
    user.mkdir()
    monkeypatch.setenv("HOME", str(user))
    return user


class Ssh:
    """What the machine says about the agent's ssh (sshaccess.ACTIVITY), and what was authorized."""

    def __init__(self, node):  # noqa: F811
        self.age_s, self.live = -1, 0
        self.authorized: list[str] = []
        self.refuse = False
        fake = node["machine"]
        inner = fake.exec

        async def exec(lane_id, cmd, *, timeout_s=None, stdin=None, grant_id=None, max_bytes=None):
            if cmd == sshaccess.ACTIVITY:
                fake.ran.append((cmd, grant_id))
                node["envs"].store.touch(lane_id)  # as EnvManager.exec does after every command
                last = 0 if self.age_s < 0 else 1_000_000 - self.age_s
                return ExecResult(exit_code=0, stdout=f"agentos-ssh now=1000000 last={last} live={self.live}\n",
                                  stderr="", duration_s=0.01)
            if cmd == "sh -s" and stdin and sshaccess.WRAPPER in stdin:
                fake.ran.append((cmd, grant_id))
                if self.refuse:
                    return ExecResult(exit_code=1, stdout="", stderr="read-only file system", duration_s=0.01)
                self.authorized.append(stdin)
                return ExecResult(exit_code=0, stdout="", stderr="", duration_s=0.01)
            return await inner(lane_id, cmd, timeout_s=timeout_s, stdin=stdin, grant_id=grant_id,
                               max_bytes=max_bytes)

        node["envs"].exec = exec


@pytest.fixture
def local(node):  # noqa: F811
    node["mgr"].on_laptop = True
    node["ssh"] = Ssh(node)
    return node


def config(node) -> str:  # noqa: F811
    path = sshaccess.config_path(node["mgr"].home)
    return path.read_text() if path.exists() else ""


async def test_ready_writes_the_entry_and_the_result_says_how_to_use_it(local, user_home):
    out = await opened(local, repo="example.test/me/shop")
    eid, home = out["id"], local["mgr"].home
    text = config(local)
    rec = local["vms"].store.get(local["mgr"].get(eid).vm_id)
    key = home / "ssh" / eid / "id_ed25519"
    kh = home / "ssh" / eid / "known_hosts"
    for line in (f"Host openajar-{eid}", f"HostName {rec.host}", "User root", f"IdentityFile {key}",
                 "IdentitiesOnly yes", "ForwardAgent no", f"HostKeyAlias openajar-{eid}",
                 f"UserKnownHostsFile {kh}", "StrictHostKeyChecking yes", "ServerAliveInterval 15"):
        assert f"\n  {line}\n" in text or text.startswith(line) or f"\n{line}\n" in text, line
    # the agent's own key, not the node's VM key; the host key the node pinned, under the entry's alias
    assert key.exists() and stat.S_IMODE(key.stat().st_mode) == 0o600
    pinned = (home / "vms" / rec.id / "known_hosts").read_text().split()[1:3]
    assert kh.read_text().split() == [f"openajar-{eid}", *pinned]
    assert stat.S_IMODE(sshaccess.config_path(home).stat().st_mode) == 0o600
    # on the machine: that key, restricted, through the forced command that notes each session
    [script] = local["ssh"].authorized
    pub = (home / "ssh" / eid / "id_ed25519.pub").read_text().split()[1]
    assert f'restrict,pty,command="{sshaccess.WRAPPER}" ssh-ed25519 {pub} {sshaccess.KEY_COMMENT}' in script
    assert f"mkdir -p {sshaccess.WRAPPER.rsplit('/', 1)[0]} ~/.ssh {sshaccess.LOG_DIR}\nchmod 700 {sshaccess.LOG_DIR}" in script
    # no Include in ~/.ssh/config yet: the command names the openajar config
    cfg = str(sshaccess.config_path(home))  # this node's home is not under HOME: the full path
    assert out["ssh"] == {"command": f"ssh -F {cfg} openajar-{eid}",
                          "rsync": (f"rsync -az -e 'ssh -F {cfg}' --exclude node_modules --exclude .git ./ "
                                    f"openajar-{eid}:/work/shop/"),
                          "port_forwards": sshaccess.FORWARDS_WORDS}
    # round 3 (T3): ssh -L did nothing and nothing said so; the block and the entry name environment_port
    assert "ssh -L" in out["ssh"]["port_forwards"] and "environment_port" in out["ssh"]["port_forwards"]
    entry = config(local)
    assert sshaccess.FORWARDS_COMMENT in entry and entry.index(sshaccess.FORWARDS_COMMENT) < entry.index(
        "ClearAllForwardings yes")
    assert "\u2014" not in out["ssh"]["port_forwards"] + sshaccess.FORWARDS_COMMENT
    assert "Your own shell reaches it too: ssh.command" in out["next"] and "openajar logs those commands as ssh calls" in out["next"]
    assert "—" not in out["next"]
    # with the Include: plain ssh, and environment() says the same
    assert sshaccess.add_include(home)
    got = await local["call"]("environment")
    assert "ssh" not in got  # environment_open gave it to this chat already, and its -F command still works
    from openajar.environments.tools import told

    told(local["mgr"]).clear()  # a node that restarted since: environment() says it once more, as it is now
    got = await local["call"]("environment")
    assert got["ssh"]["command"] == f"ssh openajar-{eid}"
    assert got["ssh"]["rsync"].startswith("rsync -az --exclude node_modules")
    # never in the rows that list environments
    assert all("ssh" not in row for row in got["open"])


async def test_close_removes_the_entry_and_its_key_and_keeps_the_others(local):
    one = await opened(local, title="One")
    two = await opened(local, title="Two", session="chat-2")
    home = local["mgr"].home
    assert f"Host openajar-{one['id']}" in config(local) and f"Host openajar-{two['id']}" in config(local)
    await local["call"]("environment_close", on=one["on"])  # the lease: its handle, never the title
    text = config(local)
    assert f"openajar-{one['id']}" not in text and f"Host openajar-{two['id']}" in text
    assert not (home / "ssh" / one["id"]).exists() and (home / "ssh" / two["id"] / "id_ed25519").exists()


async def test_a_failed_open_leaves_no_entry(local):
    local["machine"].setup = "status: error\nE: Unable to locate package nodejs"
    with pytest.raises(Exception, match="environment_failed"):
        await opened(local)
    env = local["mgr"].store.recent(1)[0]
    assert "openajar-" not in config(local) and not (local["mgr"].home / "ssh" / env.id).exists()


async def test_the_entry_goes_when_the_reaper_closes_it_and_comes_back_after_a_restart(local):
    out = await opened(local)
    mgr = local["mgr"]
    sshaccess.remove_entry(mgr.home, out["id"])  # as after a node restart that lost it
    await mgr.reap_once()
    assert f"Host openajar-{out['id']}" in config(local) and len(local["ssh"].authorized) == 2
    later = utcnow() + timedelta(minutes=mgr.settings.idle_minutes + 1)
    got = await mgr.reap_once(later)
    assert got["closed"] == [out["id"]] and "openajar-" not in config(local)


async def test_a_machine_that_refuses_the_key_still_comes_up_without_ssh(local):
    local["ssh"].refuse = True
    out = await opened(local)
    assert out["state"] == "ready" and "ssh" not in out and "openajar-" not in config(local)
    await local["mgr"].reap_once()  # tried once: the reaper does not try again every minute
    assert sum(1 for c, _ in local["machine"].ran if c == "sh -s") == 1  # tried at ready, not again


async def test_a_server_node_gives_no_ssh(node, user_home):  # noqa: F811
    assert node["mgr"].on_laptop is False
    out = await opened(node, repo="example.test/me/shop")
    assert "ssh" not in out and "own shell" not in out["next"]
    assert "ssh" not in await node["call"]("environment")
    assert not sshaccess.config_path(node["mgr"].home).exists()
    await node["mgr"].reap_once()
    assert not any(c == sshaccess.ACTIVITY for c, _ in node["machine"].ran)


# ------------------------------------------------------------------ idle


async def test_a_running_ssh_command_keeps_the_machine(local):
    """An agent that works only over ssh makes no openajar call: its running session is use."""
    out = await opened(local)
    mgr = local["mgr"]
    later = utcnow() + timedelta(minutes=mgr.settings.idle_minutes + 1)
    local["ssh"].age_s, local["ssh"].live = 0, 1  # `ssh openajar-<id> 'pnpm test'` runs now
    got = await mgr.reap_once(later)
    assert got["closed"] == [] and mgr.get(out["id"]).state == "ready"
    # it ended 10 minutes before the next pass: still in use within the idle window
    local["ssh"].age_s, local["ssh"].live = 600, 0
    got = await mgr.reap_once(later + timedelta(minutes=10))
    assert got["closed"] == []
    # and once nothing ran for longer than the window, it is idle again
    local["ssh"].age_s = 60 * (mgr.settings.idle_minutes + 1)
    got = await mgr.reap_once(later + timedelta(minutes=10 + mgr.settings.idle_minutes + 1))
    assert got["closed"] == [out["id"]]


async def test_the_nodes_own_check_is_not_use(local):
    """The check is a command of the node's on the terminal lane: it must not count as use itself."""
    out = await opened(local)
    mgr = local["mgr"]
    before = mgr._last_used(mgr.get(out["id"]))
    await mgr.reap_once()
    assert any(c == sshaccess.ACTIVITY for c, _ in local["machine"].ran)
    assert mgr._last_used(mgr.get(out["id"])) == before
    later = utcnow() + timedelta(minutes=mgr.settings.idle_minutes + 1)
    assert (await mgr.reap_once(later))["closed"] == [out["id"]]


def test_the_activity_line_is_read_by_the_machines_clock():
    assert sshaccess.parse_activity("agentos-ssh now=5000 last=4400 live=0\n") == (600, 0)
    assert sshaccess.parse_activity("agentos-ssh now=5000 last=5000 live=2") == (0, 2)
    assert sshaccess.parse_activity("agentos-ssh now=5000 last=0 live=0") == (-1, 0)  # never used
    assert sshaccess.parse_activity("bash: stat: not found") is None


# ------------------------------------------------------------------ ~/.ssh/config


def test_the_include_goes_at_the_top_once_and_keeps_the_rest(tmp_path, user_home):
    home = user_home / ".openajar"
    cfg = user_home / ".ssh" / "config"
    cfg.parent.mkdir(mode=0o700)
    mine = "Host *\n  ForwardAgent yes\n\nHost box\n  HostName 192.0.2.4\n  User me\n"
    cfg.write_text(mine)
    cfg.chmod(0o644)
    assert not sshaccess.included(home)
    assert sshaccess.add_include(home) is True
    text = cfg.read_text()
    first = next(line for line in text.splitlines() if line and not line.startswith("#"))
    assert first == "Include ~/.openajar/ssh/config" and text.endswith(mine)
    assert stat.S_IMODE(cfg.stat().st_mode) == 0o644  # the person's own mode stays
    assert sshaccess.included(home) and sshaccess.config_path(home).exists()
    assert sshaccess.add_include(home) is False and cfg.read_text() == text  # idempotent


def test_a_linked_ssh_config_stays_a_link(user_home):
    """A dotfiles setup links ~/.ssh/config to its repository: the Include goes into that file."""
    home = user_home / ".openajar"
    real = user_home / "dotfiles" / "ssh_config"
    real.parent.mkdir()
    real.write_text("Host box\n  User me\n")
    cfg = user_home / ".ssh" / "config"
    cfg.parent.mkdir(mode=0o700)
    cfg.symlink_to(real)
    assert sshaccess.add_include(home) is True
    assert cfg.is_symlink() and "Include ~/.openajar/ssh/config" in real.read_text()
    assert real.read_text().endswith("Host box\n  User me\n")


def test_a_missing_ssh_config_is_made_private(user_home):
    home = user_home / ".openajar"
    assert sshaccess.add_include(home) is True
    cfg = user_home / ".ssh" / "config"
    assert stat.S_IMODE(cfg.stat().st_mode) == 0o600 and stat.S_IMODE(cfg.parent.stat().st_mode) == 0o700
    assert "Include ~/.openajar/ssh/config" in cfg.read_text()


def test_an_include_the_person_wrote_another_way_counts(user_home):
    home = user_home / ".openajar"
    cfg = user_home / ".ssh" / "config"
    cfg.parent.mkdir()
    cfg.write_text(f"Host box\n  User me\n\ninclude {home}/ssh/config\n")
    assert sshaccess.included(home) and sshaccess.add_include(home) is False


def test_another_home_is_included_by_its_full_path(tmp_path, user_home):
    home = tmp_path / "elsewhere"
    assert sshaccess.add_include(home)
    assert f"Include {home}/ssh/config" in (user_home / ".ssh" / "config").read_text()


def test_entries_are_replaced_and_removed_alone(tmp_path):
    from types import SimpleNamespace

    home = tmp_path / "h"
    kh = tmp_path / "kh"
    kh.write_text("openajar-vm_1 ssh-ed25519 AAAAhost\n")
    remote = SimpleNamespace(host="192.0.2.9", port=22, user="root", known_hosts=str(kh), vm_id="vm_1")
    for eid in ("eaaaa", "ebbbb"):
        key, _pub = sshaccess.make_key(home, eid)
        sshaccess.write_entry(home, eid, remote, key)
    remote.host = "192.0.2.10"
    sshaccess.write_entry(home, "eaaaa", remote, home / "ssh" / "eaaaa" / "id_ed25519")  # a resume: new address
    text = sshaccess.config_path(home).read_text()
    assert text.count("Host openajar-eaaaa") == 1 and "HostName 192.0.2.10" in text and "HostName 192.0.2.9" in text
    assert sshaccess.remove_entry(home, "ebbbb") is True and sshaccess.remove_entry(home, "ebbbb") is False
    assert "ebbbb" not in sshaccess.config_path(home).read_text()
    with pytest.raises(ValueError):
        sshaccess.make_key(home, "../x")



def _remote(tmp_path, via=None):
    from types import SimpleNamespace

    kh = tmp_path / "kh"
    kh.write_text("openajar-vm_1 ssh-ed25519 AAAAhost\n")
    return SimpleNamespace(host="192.0.2.9", port=22, user="root", known_hosts=str(kh), vm_id="vm_1", via=via)


@pytest.fixture
def request_cleanup():
    done: list = []
    yield done
    for f in done:
        f()


def test_the_entry_shares_one_connection_in_the_environments_own_folder(tmp_path, request_cleanup):
    """S4-13: every `ssh openajar-<id>` was a new login (114 ms); a session on a shared one is about 15 ms."""
    import shutil
    import tempfile

    home = Path(tempfile.mkdtemp(prefix="oa", dir="/tmp"))  # a socket's path must be short: no pytest tmp_path
    request_cleanup.append(lambda: shutil.rmtree(home, ignore_errors=True))
    key, _ = sshaccess.make_key(home, "eaaaa")
    sshaccess.write_entry(home, "eaaaa", _remote(tmp_path), key)
    text = sshaccess.config_path(home).read_text()
    sock = home / "ssh" / "eaaaa" / "cm"
    assert sshaccess.control_path(home, "eaaaa") == sock
    for line in ("ControlMaster auto", f"ControlPath {sock}", f"ControlPersist {sshaccess.CONTROL_PERSIST_S}"):
        assert f"\n  {line}\n" in text, line
    assert stat.S_IMODE(sock.parent.stat().st_mode) == 0o700


def test_a_deep_home_puts_the_socket_in_a_private_folder_of_its_own(tmp_path, monkeypatch):
    """A unix socket's path holds 104 bytes on macOS, and ssh binds a longer one first."""
    fallback = tmp_path / "t"
    fallback.mkdir()
    monkeypatch.setattr(sshaccess, "CONTROL_FALLBACK", str(fallback))
    home = tmp_path / ("d" * 90)
    sock = sshaccess.control_path(home, "eaaaa")
    assert sock.parent == fallback / f"openajar-ssh-{__import__('os').getuid()}"
    assert sock != sshaccess.control_path(tmp_path / ("e" * 90), "eaaaa")  # another node's home: another socket
    key, _ = sshaccess.make_key(home, "eaaaa")
    sshaccess.write_entry(home, "eaaaa", _remote(tmp_path), key)
    assert f"ControlPath {sock}\n" in sshaccess.config_path(home).read_text()


def test_a_socket_folder_others_can_open_gets_no_shared_connection(tmp_path, monkeypatch):
    fallback = tmp_path / "t"
    (fallback / f"openajar-ssh-{__import__('os').getuid()}").mkdir(parents=True, mode=0o777)
    (fallback / f"openajar-ssh-{__import__('os').getuid()}").chmod(0o777)
    monkeypatch.setattr(sshaccess, "CONTROL_FALLBACK", str(fallback))
    home = tmp_path / ("d" * 90)
    key, _ = sshaccess.make_key(home, "eaaaa")
    sshaccess.write_entry(home, "eaaaa", _remote(tmp_path), key)
    assert "ControlMaster" not in sshaccess.config_path(home).read_text()


def test_a_machine_through_a_hop_shares_its_connection_too(tmp_path):
    from types import SimpleNamespace

    via = SimpleNamespace(host="198.51.100.4", port=22, user="me", key_path="/k/m/id", known_hosts="/k/m/kh",
                          host_alias="openajar-machine-home")
    home = tmp_path / "h"
    key, _ = sshaccess.make_key(home, "eaaaa")
    sshaccess.write_entry(home, "eaaaa", _remote(tmp_path, via), key)
    text = sshaccess.config_path(home).read_text()
    assert "\n  ProxyCommand ssh " in text and "-W %h:%p" in text and "\n  ControlMaster auto\n" in text


def test_the_shared_connection_ends_with_the_entry(tmp_path, monkeypatch):
    """A master outlived the key otherwise: ControlPersist kept a way in after the close."""
    import os

    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    log = tmp_path / "ssh.log"
    (bin_dir / "ssh").write_text(f'#!/bin/sh\nprintf "%s\\n" "$@" > {log}\n')
    (bin_dir / "ssh").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    home = tmp_path / "h"
    key, _ = sshaccess.make_key(home, "eaaaa")
    sshaccess.write_entry(home, "eaaaa", _remote(tmp_path), key)
    sock = sshaccess.control_path(home, "eaaaa")
    sock.write_text("")  # stands in for the master's socket
    assert sshaccess.remove_entry(home, "eaaaa") is True
    args = log.read_text().split("\n")
    assert "-O" in args and args[args.index("-O") + 1] == "exit" and f"ControlPath={sock}" in args
    assert not sock.exists()


# ---------------------------------------------------------------- the agent's ssh commands in the call log


def _wrapper(tmp_path) -> tuple[Path, Path]:
    """The forced command with its folders under tmp_path, run here with the system's sh."""
    logs, sessions = tmp_path / "log", tmp_path / "run"
    text = sshaccess.AGENT_SSH.replace(sshaccess.LOG_DIR, str(logs)).replace(sshaccess.SESSIONS, str(sessions))
    logs.mkdir(mode=0o700)  # as authorize_script makes it
    path = tmp_path / "agent-ssh"
    path.write_text(text)
    path.chmod(0o755)
    return path, logs


def _ssh(wrapper: Path, command: str | None, stdin: bytes = b"") -> subprocess.CompletedProcess:
    import os

    env = {"PATH": os.environ["PATH"], "SHELL": "/bin/sh", "HOME": str(wrapper.parent)}
    if command is not None:
        env["SSH_ORIGINAL_COMMAND"] = command
    return subprocess.run([str(wrapper)], input=stdin, capture_output=True, env=env, timeout=20, check=False)


def _read(logs: Path, acked=(), paused=None) -> tuple[list[str], list, bool]:
    script = sshaccess.log_read_script(acked, paused).replace(sshaccess.LOG_DIR, str(logs))
    out = subprocess.run(["sh", "-c", script], capture_output=True, timeout=20, check=True).stdout.decode()
    return sshaccess.parse_log(out)


def test_the_forced_command_runs_what_was_asked_unchanged_and_writes_it_down(tmp_path):
    wrapper, logs = _wrapper(tmp_path)
    tricky = "printf '%s|' \"a b\" 'c\"d' $((1+2)) é; echo; echo err >&2; cat; exit 3"
    r = _ssh(wrapper, tricky, stdin=b"from stdin\n")
    assert (r.returncode, r.stdout, r.stderr) == (3, "a b|c\"d|3|é|\nfrom stdin\n".encode(), b"err\n")
    parts, cmds, complete = _read(logs)
    assert complete and len(parts) == 1
    start, end = cmds
    assert start.end is None and start.command == tricky and start.exit_code is None
    assert end.key == start.key and end.exit_code == 3 and end.command == tricky and end.end >= end.start
    # a read takes each part until the node says it has it: then it goes
    again = _read(logs)
    assert again[0] == parts and len(again[1]) == 2
    assert _read(logs, acked=parts)[:2] == ([], [])


def test_the_forced_command_keeps_exit_codes_and_the_login_shell(tmp_path):
    wrapper, logs = _wrapper(tmp_path)
    assert _ssh(wrapper, "true").returncode == 0
    assert _ssh(wrapper, "exit 255").returncode == 255
    assert _ssh(wrapper, "kill -s TERM $$").returncode == 128 + 15  # killed by a signal: 128 + its number
    shell = _ssh(wrapper, None, stdin=b"echo in-shell; exit 4\n")  # `ssh host` with no command
    assert shell.returncode == 4 and b"in-shell" in shell.stdout
    _, cmds, _ = _read(logs)
    ends = [c for c in cmds if c.end is not None]
    assert [(c.shown, c.exit_code) for c in ends] == [("true", 0), ("exit 255", 255), ("kill -s TERM $$", 143),
                                                      ("(a login shell)", 4)]
    sftp = sshaccess.SshCommand("1", 1.0, 2.0, 0, "/usr/lib/openssh/sftp-server")
    assert sftp.shown == "(sftp: scp or sftp)"


def test_a_pause_refuses_every_session_and_says_why(tmp_path):
    wrapper, logs = _wrapper(tmp_path)
    marker = tmp_path / "ran"
    _read(logs, paused="commands over ssh are refused: this node is frozen")
    r = _ssh(wrapper, f"touch {marker}")
    assert r.returncode == 126 and b"openajar: commands over ssh are refused: this node is frozen" in r.stderr
    assert not marker.exists()
    _read(logs)  # cleared
    assert _ssh(wrapper, f"touch {marker}").returncode == 0 and marker.exists()


def test_a_log_line_that_is_not_one_is_left_out():
    import base64

    good = base64.b64encode(b"ls").decode()
    text = (f"@@ h.1.2\nS 7 100.5 {good}\nE 7 100.5 101.25 0 {good}\nE 8 nope 1 0 {good}\nS 9 5 !!!\n"
            f"junk\nE 10 3 4 x {good}\n")
    parts, cmds, complete = sshaccess.parse_log(text)
    assert parts == ["h.1.2"] and not complete  # no `@@ end`: the read was cut short, nothing is removed
    assert [(c.pid, c.start, c.end, c.exit_code) for c in cmds] == [("7", 100.5, None, None), ("7", 100.5, 101.25, 0),
                                                                     ("10", 3.0, 4.0, None)]
    assert sshaccess.parse_log("S 1 1700000000.%N\n@@ end")[1][0].start == 1700000000.0  # a date without %N
    # the kernel's uptime in centiseconds, placed by the machine's boot time the read prints
    b = base64.b64encode(b"make\n").decode()
    _, [s, e], _ = sshaccess.parse_log(f"@@ boot 1700000000\nS 4 u12345 {b}\nE 4 u12345 u12600 2 {b}\n@@ end\n")
    assert (s.start, e.end, e.exit_code, e.command) == (1700000123.45, 1700000126.0, 2, "make")
    assert sshaccess.parse_log(f"S 4 u12345 {b}\n")[1] == []  # no boot time: not placed


def _machine_log(*commands: tuple[str, int]) -> str:
    import base64

    lines = ["@@ h.1700000000.1"]
    for i, (cmd, rc) in enumerate(commands):
        b = base64.b64encode(cmd.encode()).decode()
        t = 1_700_000_000 + i
        lines += [f"S {100 + i} {t}.250000000 {b}", f"E {100 + i} {t}.250000000 {t + 1}.5 {rc} {b}"]
    return "\n".join([*lines, "@@ end", ""])


async def test_ssh_commands_land_in_the_call_log_redacted_with_the_chat_once(local, monkeypatch):
    from datetime import UTC, datetime

    out = await opened(local, repo="example.test/me/shop")
    mgr = local["mgr"]
    secret = "gh" + "p_" + "Zq81xW" * 6  # put together here: no secret in the source
    text = _machine_log(("pytest -x tests/", 1), (f"git push https://x:{secret}@example.test/me/shop", 0))
    scripts: list[str] = []

    async def machine(env, script, *, timeout_s):
        scripts.append(script)
        return 0, text

    monkeypatch.setattr(mgr, "ssh_machine_run", machine)
    shown: list = []
    monkeypatch.setattr(local["envs"], "mirror_tap", lambda lane, cmd, cwd: shown.append(cmd) or Tap(shown),
                        raising=False)
    env = mgr.get(out["id"])
    assert await mgr.ssh_log(env) == 2
    assert await mgr.ssh_log(mgr.get(out["id"])) == 0  # the same part again: once
    assert "rm -f -- h.1700000000.1" in scripts[1]  # and then it goes from the machine
    calls = [c for c in mgr.get(out["id"]).calls if c.tool == "ssh"]
    assert (calls[0].summary, calls[0].exit_code, calls[0].ok) == ("pytest -x tests/", 1, True)
    assert secret not in calls[1].summary and "git push" in calls[1].summary
    assert calls[0].at == datetime.fromtimestamp(1_700_000_000.25, UTC)
    assert calls[0].chat == sshaccess.chat_tag(env.binding) and calls[0].chat.startswith("chat-")
    assert env.binding not in calls[0].chat
    got = await local["call"]("environment", on=out["on"])
    row = next(c for c in got["calls"] if c["tool"] == "ssh")
    assert row["chat"] == calls[0].chat and "exit_code" in row
    # the live view's terminal showed both, each with its end
    assert shown[0] == "(ssh) pytest -x tests/" and shown.count("end") == 2


class Tap:
    def __init__(self, seen):
        self.seen = seen

    def end(self, res, *, cancelled=False):
        self.seen.append("end")


async def test_a_frozen_environment_pauses_its_ssh(local, monkeypatch):
    out = await opened(local, repo="example.test/me/shop")
    mgr = local["mgr"]
    env = mgr.get(out["id"])
    assert mgr.ssh_paused(env) is None

    class Freeze:
        def frozen_for(self, lane_id, workspace=None):
            return object() if lane_id == env.terminal_lane else None

        def message(self, lane_id, rec):
            return f"{lane_id} is frozen by the owner."

    plain = mgr._get
    monkeypatch.setattr(mgr, "_get", lambda name: Freeze() if name == "freeze" else plain(name))
    why = mgr.ssh_paused(env)
    assert why == f"commands over ssh are refused: {env.terminal_lane} is frozen by the owner."
    scripts: list[str] = []

    async def machine(env, script, *, timeout_s):
        scripts.append(script)
        return 0, "@@ end\n"

    monkeypatch.setattr(mgr, "ssh_machine_run", machine)
    await mgr.ssh_log(env)
    assert sshaccess.PAUSED in scripts[0] and "frozen by the owner" in scripts[0]


async def test_the_last_commands_are_read_before_the_machine_goes(local, monkeypatch):
    out = await opened(local, repo="example.test/me/shop")
    mgr = local["mgr"]
    reads: list[str] = []

    async def machine(env, script, *, timeout_s):
        reads.append(env.id)
        return 0, _machine_log(("make release", 0))

    monkeypatch.setattr(mgr, "ssh_machine_run", machine)
    await local["call"]("environment_close", on=out["on"])
    assert reads and any(c.tool == "ssh" and c.summary == "make release" for c in mgr.get(out["id"]).calls)


def test_a_long_command_runs_whole_and_is_written_down_cut(tmp_path):
    wrapper, logs = _wrapper(tmp_path)
    long = "echo done; : " + "a" * 5000
    r = _ssh(wrapper, long)
    assert (r.returncode, r.stdout) == (0, b"done\n")
    _, cmds, _ = _read(logs)
    assert [len(c.command) for c in cmds] == [sshaccess.LOG_CMD_MAX] * 2 and long.startswith(cmds[1].command)
