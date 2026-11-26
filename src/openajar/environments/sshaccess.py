"""The agent's own shell on its environment's machine, in local mode: `ssh openajar-<env id>`, and with it
scp, rsync and git, the way it works on the laptop.

In local mode (`openajar local`) the agent runs on the same computer as the node, and the node already
reaches the VM over SSH. When an environment is ready the node gives the agent the same reach:

- a key of the environment's own (OPENAJAR_HOME/ssh/<env id>/id_ed25519), not the node's VM key, put
  in the machine's authorized_keys with `restrict,pty` and a forced command (AGENT_SSH below). So the
  agent's sessions get a terminal and run what was asked, but forward nothing: no ssh agent (the
  person's own keys never reach the VM), no X11, no port in either direction (a `-R` would let code on
  the VM reach this computer's loopback, where the node listens; `ssh.port_forwards` and a comment in
  the entry point at environment_port instead, FORWARDS_COMMENT). The forced command notes each
  session in /run/agentos-ssh, which is how the idle rule tells the agent's sessions from the node's
  own (ACTIVITY), since both come from this computer's address;
- a host entry in OPENAJAR_HOME/ssh/config: `Host openajar-<env id>`, the VM's address, user root, that
  key with IdentitiesOnly, and the VM's host key pinned (the node made it and handed it to the VM, so
  StrictHostKeyChecking is yes against a known_hosts file of one line under the entry's own alias).
  `openajar setup ssh` puts `Include ~/.openajar/ssh/config` at the top of ~/.ssh/config, so plain
  `ssh openajar-<id>` works; without it the command is `ssh -F ~/.openajar/ssh/config openajar-<id>`.
  The entry shares one connection among the agent's commands (ControlMaster auto, its socket in the
  environment's own folder, ControlPersist CONTROL_PERSIST_S): a command after the first opens a
  session on it, about 15 ms instead of a new login, through a hop (`ProxyCommand`) too. The
  connection ends with the entry (`ssh -O exit`), so it never outlives the key.

The entry and the key go when the environment closes, fails, or is saved and its VM deleted, and come
back when it is resumed (a new machine, a new key). A server node writes none: there the agent is on
another computer, and it works through openajar's tools only.

What runs over this ssh is in openajar's call log too, as `ssh` calls: the forced command writes each
command's start, end and exit status on the machine (AGENT_SSH), and the node reads them every
LOG_EVERY_S over its own connection (LOG_READ, SshAccess.ssh_log), redacts them as it does every
summary, notes the chat that holds the environment, and shows them in the live view's terminal. While
the environment is frozen or its grant revoked (what would refuse terminal_exec there), the forced
command refuses every session. What it cannot do: tell one chat on this computer from another (any
process of this user can use the key), or show a command's output.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import logging
import os
import re
import shlex
import shutil
import stat
import subprocess
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from openajar.core.config import write_private
from openajar.core.errors import OpenajarError
from openajar.environments.models import Environment

log = logging.getLogger("openajar.environments")

DIR = "ssh"
CONFIG = "config"
KEY_COMMENT = "agentos-agent-ssh"
WRAPPER = "/usr/local/lib/agentos-env/agent-ssh"
SESSIONS = "/run/agentos-ssh"
BEGIN, END = "# >>> agentos environment ", "# <<< agentos environment "
_ID_OK = re.compile(r"^[a-z0-9]{4,40}$")
CONTROL_PERSIST_S = 300  # the agent's shared connection stays this long after its last command
# sockaddr_un holds 104 bytes on macOS (108 on Linux), and ssh first binds `<path>.<16 random characters>`
CONTROL_PATH_MAX = 104 - 18
CONTROL_FALLBACK = "/tmp"  # a home whose folder is too deep for a socket: a private folder here instead

# Port forwards stay off on both ends: the machine's key is `restrict` (a -R would let code on the VM
# reach this computer's loopback, where the node listens), and the entry has ClearAllForwardings, so
# a forward in the person's own `Host *` is not even tried. ssh then ignores -L silently (exit 0, a
# local port that refuses: round 3, T3), so the entry and the `ssh` block say it, and what to use.
# Why not a refusal from ssh itself: ClearAllForwardings clears the command line's forwards and the
# config's alike, and no option clears only the config's; without it a `Host *` LocalForward or
# DynamicForward of the person's would bind ports on every session (and ExitOnForwardFailure end it),
# and the server's refusal ("administratively prohibited") shows only once a connection is made.
# A LocalCommand that prints a warning would run for every scp and rsync too.
FORWARDS_COMMENT = ("# Port forwards (ssh -L, -R, -D) are off for this host and are ignored. For a dev server, "
                    "environment_port(port) gives a local link.")
FORWARDS_WORDS = ("off: ssh -L, -R and -D do nothing here. For a dev server, environment_port(port=3000) gives a "
                  "local http://127.0.0.1:<port>/ link")

# The forced command of the agent's key: note the session (for the idle rule), refuse while the node paused
# commands over ssh (PAUSED: the environment is frozen or its grant revoked, as terminal_exec would be
# refused), write the command to LOG_DIR (`S` at its start; `E` at its end with its exit status), then run
# it as sshd would: a login shell, the sftp server (scp uses SFTP now), or the command through the user's
# shell (rsync, git, a plain command). It runs as a child, not exec'd, so its end and exit status are
# known; the session's exit status is the command's (one killed by a signal gives 128 + its number). It
# starts one process of its own (base64): the session note and each line are builtin redirections (the
# node makes LOG_DIR, 0700, when it authorizes the key), and a moment is the kernel's uptime in
# centiseconds (`u<n>`, read with the builtin read; the node adds the boot time, LOG_READ prints it), or
# `date +%s` where there is no /proc. No signal is trapped, so a dropped connection ends a terminal session
# as it would without this script (the kernel hangs up the session's leader, then its foreground group);
# for a session with a terminal a watcher writes the end then, with `-` for the unknown exit status. The
# node reads LOG_DIR into its call log and empties it (log_read_script). The command is written in
# base64 (with the newline the here-document adds), so no quoting of the agent's can break a line; at
# most LOG_CMD_MAX bytes of it.
LOG_DIR = "/var/lib/openajar-ssh"
LOG_CMD_MAX = 3000
PAUSED = f"{LOG_DIR}/paused"
AGENT_SSH = f"""#!/bin/sh
# openajar: the agent's own ssh into this machine (openajar local). Each session is noted in {SESSIONS},
# so the node counts it as work when it decides the machine is idle; what it runs goes to openajar's
# call log through {LOG_DIR}; then it runs as asked.
[ -d {SESSIONS} ] || mkdir -p {SESSIONS} 2>/dev/null
{{ : > {SESSIONS}/last; : > {SESSIONS}/s.$$; }} 2>/dev/null
c=${{SSH_ORIGINAL_COMMAND:-}}
if [ -f {PAUSED} ]; then
  echo "openajar: $(head -c 400 {PAUSED})" >&2
  exit 126
fi
d={LOG_DIR}
note() {{ printf '%s\\n' "$1" >> "$d/calls"; }} 2>/dev/null
tick() {{ if read -r t _ < /proc/uptime; then t="u${{t%.*}}${{t#*.}}"; else t=$(date +%s); fi; }} 2>/dev/null
tick; t0=$t
b=
if [ -n "$c" ]; then
  if [ ${{#c}} -le {LOG_CMD_MAX} ]; then b=$(base64 -w0 2>/dev/null <<OPENAJAR_CMD
$c
OPENAJAR_CMD
)
  fi
  [ -n "$b" ] || b=$(printf '%s\\n' "$c" | head -c {LOG_CMD_MAX} | base64 | tr -d '\\n')
fi
note "S $$ $t0 $b"
if [ -t 0 ]; then
  ( trap '' HUP INT QUIT TERM
    while kill -0 $$ 2>/dev/null; do sleep 1; done
    if [ -e "$d/done.$$" ]; then rm -f "$d/done.$$"; else tick; note "E $$ $t0 $t - $b"; fi
  ) </dev/null >/dev/null 2>&1 &
  w=1
fi
case "$c" in
  "") "${{SHELL:-/bin/sh}}" -l ;;
  internal-sftp)
    r=127
    for s in /usr/lib/openssh/sftp-server /usr/libexec/openssh/sftp-server /usr/lib/ssh/sftp-server; do
      if [ -x "$s" ]; then "$s"; r=$?; break; fi
    done
    [ $r = 127 ] && echo "openajar: no sftp-server on this machine" >&2
    (exit $r) ;;
  *) "${{SHELL:-/bin/sh}}" -c "$c" ;;
esac
rc=$?
tick; note "E $$ $t0 $t $rc $b"
[ -n "${{w:-}}" ] && : > "$d/done.$$" 2>/dev/null
exit $rc
"""

LOG_EVERY_S = 5.0          # how often the node reads the agent's ssh commands into its call log
LOG_EVERY_DIRECT_S = 30.0  # without a shared connection to the machine (OPENAJAR_SSH_MUX=0) each read is a login
LOG_READ_MAX = 1 << 20     # what one read takes at most; the rest comes with the next
LOG_READ_TIMEOUT_S = 15.0
LAST_READ_TIMEOUT_S = 5.0  # the read just before the machine goes (a close)
_PART_RE = re.compile(r"^h\.\d+\.\d+$")


def log_read_script(acked: Iterable[str] = (), paused: str | None = None) -> str:
    """What the node runs over its own connection: remove the parts of LOG_DIR it read last time
    (`acked`), set or clear the pause, move the commands written since aside as a new part, and print
    every part not yet removed (`@@ <part>`, its lines), then `@@ end`. A part goes only once the node
    said it has it, so a read cut short loses nothing."""
    names = " ".join(n for n in acked if _PART_RE.match(n))
    gate = (f"printf '%s\\n' {shlex.quote(paused)} > {PAUSED}.n && mv -f {PAUSED}.n {PAUSED}" if paused
            else f"rm -f {PAUSED}")
    return (f"umask 077; mkdir -p {LOG_DIR} && cd {LOG_DIR} || exit 0\n{gate}\n"
            + (f"rm -f -- {names}\n" if names else "")
            + '[ -s calls ] && mv -f calls "h.$(date +%s).$$"\n'
            'echo "@@ boot $(sed -n \'s/^btime //p\' /proc/stat 2>/dev/null)"\n'
            'for f in h.*; do [ -f "$f" ] || continue; echo "@@ $f"; cat "$f"; done\necho "@@ end"\n')


@dataclass
class SshCommand:
    """One line of LOG_DIR: a session's start (`end` None) or its end, by the machine's clock."""
    pid: str
    start: float
    end: float | None
    exit_code: int | None
    command: str

    @property
    def key(self) -> tuple[str, float]:
        return self.pid, self.start

    @property
    def shown(self) -> str:
        """What the call log says it ran: the command, or what an empty one or the sftp server is."""
        c = self.command.strip()
        if not c:
            return "(a login shell)"
        if c == "internal-sftp" or c.endswith("/sftp-server"):
            return "(sftp: scp or sftp)"
        return self.command


def chat_tag(binding: str | None) -> str | None:
    """The chat that holds an environment, as the call log names it: a short hash of its binding (a session
    id is how that chat reaches the machine, so it is never shown), None for nobody's."""
    if not binding or binding.startswith("kept:"):
        return None
    return "chat-" + hashlib.sha256(binding.encode()).hexdigest()[:8]


def _moment(word: str, boot: int | None) -> float | None:
    """`u<centiseconds since boot>` (with the machine's boot time), `date +%s` or `+%s.%N` (a date without %N
    prints it as it is). A line written before the machine restarted (a part a save kept) is placed by the
    new boot time: off, but kept."""
    if word.startswith("u"):
        return boot + int(word[1:]) / 100 if boot is not None and word[1:].isdigit() else None
    head = word.split(".", 1)
    try:
        return float(word) if head[-1].isdigit() else float(head[0])
    except ValueError:
        return None


def parse_log(text: str) -> tuple[list[str], list[SshCommand], bool]:
    """LOG_READ's output: (the parts it printed, their lines in order, whether it ended with `@@ end`)."""
    import base64
    import binascii

    parts: list[str] = []
    out: list[SshCommand] = []
    complete = False
    boot: int | None = None
    for line in (text or "").splitlines():
        w = line.split()
        if not w:
            continue
        if w[0] == "@@":
            if len(w) > 1 and w[1] == "end":
                complete = True
            elif len(w) > 2 and w[1] == "boot" and w[2].isdigit():
                boot = int(w[2])
            elif len(w) > 1 and _PART_RE.match(w[1]):
                parts.append(w[1])
            continue
        if w[0] == "S" and len(w) in (3, 4):
            start, end, code, raw = _moment(w[2], boot), None, None, w[3] if len(w) == 4 else ""
        elif w[0] == "E" and len(w) in (5, 6):
            start, end, raw = _moment(w[2], boot), _moment(w[3], boot), w[5] if len(w) == 6 else ""
            code = int(w[4]) if w[4].isdigit() else None  # `-`: a terminal session that hung up
        else:
            continue
        if start is None:
            continue
        try:
            command = base64.b64decode(raw, validate=True).decode(errors="replace")
        except (binascii.Error, ValueError):
            continue
        out.append(SshCommand(w[1], start, end, code, command.removesuffix("\n")))  # the here-document's
    return parts, out, complete


# What the node runs over its own connection to see the agent's ssh: the machine's clock, the last
# session start, and each session still running. A session running a command (rsync, a test) is in use
# now; an interactive one counts from the last time its terminal was used. Ends that left a note behind
# are swept. One line: `agentos-ssh now=<epoch> last=<epoch> live=<n>`.
ACTIVITY = f"""d={SESSIONS}; now=$(date +%s); last=0; live=0
[ -f "$d/last" ] && last=$(stat -c %Y "$d/last" 2>/dev/null || echo 0)
for f in "$d"/s.*; do
  [ -e "$f" ] || continue
  p=${{f##*/s.}}
  if cat "/proc/$p/environ" 2>/dev/null | tr '\\0' '\\n' | grep -q '^SSH_CONNECTION='; then
    live=$((live + 1))
    t=$(readlink "/proc/$p/fd/0" 2>/dev/null || true)
    case "$t" in
      /dev/pts/*) for x in $(stat -c '%X %Y' "$t" 2>/dev/null); do [ "$x" -gt "$last" ] && last=$x; done ;;
      *) last=$now ;;
    esac
  else
    rm -f "$f"
  fi
done
echo "agentos-ssh now=$now last=$last live=$live"
"""
_ACTIVITY_RE = re.compile(r"agentos-ssh now=(\d+) last=(\d+) live=(\d+)")


def authorize_script(public_key: str) -> str:
    """Run on the machine by the node: the forced command, and the agent's key in authorized_keys in
    place of any earlier one (a resumed save still has the last machine's)."""
    line = f'restrict,pty,command="{WRAPPER}" {public_key.strip()} {KEY_COMMENT}'
    return (f"set -eu\numask 077\nmkdir -p {WRAPPER.rsplit('/', 1)[0]} ~/.ssh {LOG_DIR}\nchmod 700 {LOG_DIR}\n"
            f"cat > {WRAPPER}.new <<'OPENAJAR_AGENT_SSH'\n{AGENT_SSH.rstrip()}\nOPENAJAR_AGENT_SSH\n"
            f"chmod 755 {WRAPPER}.new && mv {WRAPPER}.new {WRAPPER}\n"
            "f=~/.ssh/authorized_keys\ntouch \"$f\"\n"
            f"grep -v ' {KEY_COMMENT}$' \"$f\" > \"$f.new\" || true\n"
            f"printf '%s\\n' {shlex.quote(line)} >> \"$f.new\"\nchmod 600 \"$f.new\" && mv \"$f.new\" \"$f\"\n")


def parse_activity(text: str) -> tuple[int, int] | None:
    """(seconds since the agent's ssh was last used, sessions running), by the machine's own clock."""
    m = _ACTIVITY_RE.search(text or "")
    if m is None:
        return None
    now, last, live = (int(g) for g in m.groups())
    return (max(0, now - last) if last else -1), live


# ------------------------------------------------------------------ files on this computer


def ssh_dir(home: Path) -> Path:
    return Path(home) / DIR


def config_path(home: Path) -> Path:
    return ssh_dir(home) / CONFIG


def alias(env_id: str) -> str:
    return f"openajar-{env_id}"


def shown_path(path: Path) -> str:
    """A path as a person types it: ~/... under the home folder."""
    try:
        return "~/" + str(Path(path).relative_to(Path.home()))
    except ValueError:
        return str(path)


def user_config() -> Path:
    return Path.home() / ".ssh" / "config"


def _q(value: str) -> str:
    return f'"{value}"' if any(c.isspace() for c in value) else value


def control_path(home: Path, env_id: str) -> Path:
    """The socket of the agent's shared connection: in the environment's own folder (it goes with it), or,
    when that path is too long for a socket, in a private folder of this user's under /tmp."""
    p = ssh_dir(home) / env_id / "cm"
    if len(str(p).encode()) <= CONTROL_PATH_MAX:
        return p
    tag = hashlib.sha256(f"{Path(home).resolve()}|{env_id}".encode()).hexdigest()[:12]
    return Path(CONTROL_FALLBACK) / f"openajar-ssh-{os.getuid()}" / tag


def _control_dir(path: Path) -> bool:
    """The socket's folder is there and this user's alone (0700): else no shared connection."""
    d = path.parent
    try:
        d.mkdir(mode=0o700, parents=True, exist_ok=True)
        st = os.lstat(d)
    except OSError:
        return False
    return stat.S_ISDIR(st.st_mode) and st.st_uid == os.getuid() and not st.st_mode & 0o077


def end_shared(path: Path) -> None:
    """End the agent's shared connection now (`ssh -O exit`), so it never outlives its key or entry."""
    if not path.exists():
        return
    with contextlib.suppress(OSError, subprocess.SubprocessError):
        subprocess.run(["ssh", "-F", "/dev/null", "-o", f"ControlPath={str(path).replace('%', '%%')}", "-O", "exit",
                        "openajar-env"], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=5, check=False)
    with contextlib.suppress(OSError):
        path.unlink()


def entry(env_id: str, remote: Any, key: Path, known_hosts: Path, control: Path | None = None) -> str:
    name = alias(env_id)
    via = []
    if getattr(remote, "via", None) is not None:  # a container on the person's own machine: through that machine
        from openajar.vms.ssh import via_command

        via = [f"  ProxyCommand {via_command(remote.via)}"]
    lines = [f"{BEGIN}{env_id} (openajar writes this and removes it when the environment closes)",
             f"Host {name}",
             f"  HostName {remote.host}",
             f"  Port {remote.port}",
             f"  User {remote.user}",
             *via,
             f"  IdentityFile {_q(str(key))}",
             "  IdentitiesOnly yes",
             "  IdentityAgent none",
             "  ForwardAgent no",
             "  ForwardX11 no",
             f"  {FORWARDS_COMMENT}",
             "  ClearAllForwardings yes",
             f"  HostKeyAlias {name}",
             f"  UserKnownHostsFile {_q(str(known_hosts))}",
             "  StrictHostKeyChecking yes",
             "  UpdateHostKeys no",
             "  ServerAliveInterval 15",
             "  ServerAliveCountMax 4",
             *(["  ControlMaster auto",
                f"  ControlPath {_q(str(control).replace('%', '%%'))}",
                f"  ControlPersist {CONTROL_PERSIST_S}"] if control is not None else []),
             f"{END}{env_id}"]
    return "\n".join(lines) + "\n"


def _blocks(text: str) -> list[tuple[str | None, str]]:
    """The config as (env id or None, text) pieces, so one entry is replaced or removed alone."""
    out: list[tuple[str | None, str]] = []
    cur: str | None = None
    buf: list[str] = []
    for line in text.splitlines(keepends=True):
        if cur is None and line.startswith(BEGIN):
            if buf:
                out.append((None, "".join(buf)))
            cur, buf = line[len(BEGIN):].split(" ", 1)[0].strip(), [line]
        elif cur is not None and line.startswith(END):
            buf.append(line)
            out.append((cur, "".join(buf)))
            cur, buf = None, []
        else:
            buf.append(line)
    if buf:
        out.append((cur, "".join(buf)))
    return out


def _write_config(home: Path, pieces: list[tuple[str | None, str]]) -> None:
    d = ssh_dir(home)
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(d, 0o700)
    write_private(config_path(home), "".join(text for _, text in pieces))


def present(home: Path, env_id: str) -> bool:
    path = config_path(home)
    with contextlib.suppress(OSError):
        return any(eid == env_id for eid, _ in _blocks(path.read_text()))
    return False


def make_key(home: Path, env_id: str) -> tuple[Path, str]:
    """A new key for the environment's agent: (the private key's path, the public line)."""
    from openajar.vms.keys import _pair

    if not _ID_OK.match(env_id):
        raise ValueError(f"not an environment id: {env_id!r}")
    d = ssh_dir(home) / env_id
    d.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(ssh_dir(home), 0o700)
    priv, pub = _pair(f"openajar-{env_id}")
    key = d / "id_ed25519"
    write_private(key, priv)
    write_private(d / "id_ed25519.pub", pub + "\n")
    return key, " ".join(pub.split()[:2])


def write_entry(home: Path, env_id: str, remote: Any, key: Path) -> None:
    """The host entry, and its known_hosts line: the VM's host key as the node pinned it."""
    pinned = Path(remote.known_hosts).read_text().split()
    if len(pinned) < 3:
        raise ValueError(f"no pinned host key for {remote.vm_id}")
    kh = ssh_dir(home) / env_id / "known_hosts"
    write_private(kh, f"{alias(env_id)} {pinned[1]} {pinned[2]}\n")
    path = config_path(home)
    text = path.read_text() if path.exists() else ""
    pieces = [(eid, t) for eid, t in _blocks(text) if eid != env_id]
    if pieces and not pieces[-1][1].endswith("\n"):
        pieces[-1] = (pieces[-1][0], pieces[-1][1] + "\n")
    control = control_path(home, env_id)
    pieces.append((env_id, entry(env_id, remote, key, kh, control if _control_dir(control) else None)))
    _write_config(home, pieces)


def remove_entry(home: Path, env_id: str) -> bool:
    """The entry, its key and its known_hosts go, and its shared connection ends first. True when there
    was an entry."""
    path = config_path(home)
    had = False
    if _ID_OK.match(env_id):
        end_shared(control_path(home, env_id))
    with contextlib.suppress(OSError):
        pieces = _blocks(path.read_text())
        had = any(eid == env_id for eid, _ in pieces)
        if had:
            _write_config(home, [(eid, t) for eid, t in pieces if eid != env_id])
    if _ID_OK.match(env_id):
        shutil.rmtree(ssh_dir(home) / env_id, ignore_errors=True)
    return had


# ------------------------------------------------------------------ ~/.ssh/config


def include_target(home: Path) -> str:
    return shown_path(config_path(home))


def _include_paths(line: str) -> list[str]:
    parts = line.strip().split(None, 1)
    if len(parts) != 2 or parts[0].lower() != "include":
        return []
    return shlex.split(parts[1], comments=True)


def included(home: Path) -> bool:
    """~/.ssh/config includes the openajar config (anywhere in it), so plain `ssh openajar-<id>` works."""
    want = config_path(home).resolve()
    try:
        text = user_config().read_text()
    except OSError:
        return False
    for line in text.splitlines():
        for p in _include_paths(line):
            q = Path(os.path.expanduser(p))
            if not q.is_absolute():
                q = user_config().parent / q
            with contextlib.suppress(OSError):
                if q.resolve() == want:
                    return True
    return False


def add_include(home: Path) -> bool:
    """Put `Include <openajar config>` at the top of ~/.ssh/config (made 0600 if it is not there), and
    keep the rest as it is. At the top, so its entries' settings come before any `Host *` of the
    person's (ssh takes the first value it reads). False when it was there already."""
    if included(home):
        return False
    path = user_config()
    if path.is_symlink():  # a dotfiles setup links it: change the file it points at, keep the link
        path = path.resolve()
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    head = (f"# openajar: your agents' environments (ssh openajar-<id>); `openajar setup ssh` added this\n"
            f"Include {_q(include_target(home))}\n\n")
    if path.exists():
        mode = path.stat().st_mode & 0o777
        rest = path.read_text()
        tmp = path.with_name(path.name + ".openajar-new")
        tmp.write_text(head + rest)
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    else:
        write_private(path, head)
    config_path(home).parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not config_path(home).exists():
        write_private(config_path(home), "")
    return True


def ssh_field(home: Path, env: Environment) -> dict:
    """What an environment's result says about the agent's own ssh."""
    host = alias(env.id)
    w = env.workdir or "/work"
    if included(home):
        ssh, rsync = "ssh", "rsync -az"
    else:
        cfg = shown_path(config_path(home))
        ssh, rsync = f"ssh -F {cfg}", f"rsync -az -e 'ssh -F {cfg}'"
    return {"command": f"{ssh} {host}", "rsync": f"{rsync} --exclude node_modules --exclude .git ./ {host}:{w}/",
            "port_forwards": FORWARDS_WORDS}  # scp and git go over `command`'s host as well


# ------------------------------------------------------------------ the manager's side


class SshAccess:
    """For EnvironmentManager (its home, store, vms, envs and on_laptop)."""

    _ssh_failed: set[str]
    _ssh_follow: dict[str, asyncio.Task]
    _ssh_read: dict[str, dict]  # env id -> {"parts": read last time, "seen": ends taken, "taps": live view}

    def ssh_wanted(self) -> bool:
        """Local mode only: the agent is on this computer. A server node's agent is not."""
        from openajar.environments.ports import on_laptop

        return on_laptop(self)

    def ssh_of(self, env: Environment) -> dict | None:
        """The `ssh` field for the environment's holder; None on a server node or while it has no entry."""
        if not self.ssh_wanted() or env.state != "ready" or not present(self.home, env.id):
            return None
        return ssh_field(self.home, env)

    async def ssh_up(self, env: Environment) -> bool:
        """The agent's key on the machine, then its host entry. Never fails the environment: without it
        the agent still has every openajar tool."""
        if not self.ssh_wanted() or not env.vm_id:
            return False
        try:
            vms = self.vms()
            remote = vms.remote(vms.store.get(env.vm_id))
            key, pub = make_key(self.home, env.id)
            res = await self.envs().exec(env.terminal_lane, "sh -s", stdin=authorize_script(pub), timeout_s=30)
            if res.exit_code != 0:
                raise RuntimeError((res.stderr or res.stdout or "").strip()[-300:] or f"exit {res.exit_code}")
            write_entry(self.home, env.id, remote, key)
            self.ssh_follow(env.id)
        except (OpenajarError, OSError, ValueError, RuntimeError) as e:
            self.ssh_failed().add(env.id)
            log.warning("environment %s: no ssh for the agent: %s", env.id, getattr(e, "message", e))
            with contextlib.suppress(OSError):
                remove_entry(self.home, env.id)
            return False
        self.ssh_failed().discard(env.id)
        log.info("environment %s: ssh %s works from this computer", env.id, alias(env.id))
        return True

    def ssh_failed(self) -> set[str]:
        if not hasattr(self, "_ssh_failed"):
            self._ssh_failed = set()
        return self._ssh_failed

    def ssh_down(self, env: Environment) -> None:
        task = self._ssh_tasks().pop(env.id, None)
        if task is not None and task is not asyncio.current_task():
            task.cancel()
        reads = self._ssh_reads().pop(env.id, None)
        for tap in (reads or {}).get("taps", {}).values():  # the live view: what was running ends with it
            with contextlib.suppress(Exception):
                tap.end(None, cancelled=True)
        with contextlib.suppress(OSError):
            if remove_entry(self.home, env.id):
                log.info("environment %s: its ssh entry %s is removed", env.id, alias(env.id))

    async def ssh_keep(self, env: Environment, now: datetime | None = None) -> None:
        """For the reaper: the entry back after a restart (once; a machine that refused it is left), and
        the agent's ssh use counted as use of the machine (`ssh_seen`)."""
        if not self.ssh_wanted() or env.state != "ready":
            return
        if not present(self.home, env.id):
            if env.id in self.ssh_failed():
                return
            await self.ssh_up(env)
        else:
            self.ssh_follow(env.id)  # after a restart of the node: its commands are read again
        await self.ssh_seen(env, now)

    # ---------------------------------------------------------------- the agent's ssh in the call log
    def _ssh_tasks(self) -> dict[str, asyncio.Task]:
        if not hasattr(self, "_ssh_follow"):
            self._ssh_follow = {}
        return self._ssh_follow

    def _ssh_reads(self) -> dict[str, dict]:
        if not hasattr(self, "_ssh_read"):
            self._ssh_read = {}
        return self._ssh_read

    def ssh_followers(self) -> list[asyncio.Task]:
        """The readers of the agent's ssh commands, for the manager's shutdown (they start again with the
        reaper's next pass after a start)."""
        tasks = list(self._ssh_tasks().values())
        self._ssh_tasks().clear()
        return tasks

    def ssh_follow(self, env_id: str) -> None:
        """Read the environment's ssh commands into the call log every LOG_EVERY_S, in the background,
        while its entry is there (once per environment)."""
        task = self._ssh_tasks().get(env_id)
        if task is not None and not task.done():
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        self._ssh_tasks()[env_id] = loop.create_task(self._ssh_follower(env_id), name=f"ssh-log-{env_id}")

    async def _ssh_follower(self, env_id: str) -> None:
        from openajar.vms.sshmux import MUX

        while True:
            try:
                env = self.store.get(env_id)  # type: ignore[attr-defined]
            except (OpenajarError, KeyError, ValueError):
                return
            if env.state != "ready" or not present(self.home, env_id):  # type: ignore[attr-defined]
                return
            try:
                await self.ssh_log(env)
            except asyncio.CancelledError:
                raise
            except Exception:  # never in the way: the next round reads it
                log.debug("environment %s: reading its ssh commands failed", env_id, exc_info=True)
            await asyncio.sleep(LOG_EVERY_S if MUX.enabled else LOG_EVERY_DIRECT_S)

    async def ssh_last(self, env: Environment) -> None:
        """One more read just before the machine goes (a close), so the last commands are not lost."""
        if not self.ssh_wanted() or env.gone_at is not None or not present(self.home, env.id):  # type: ignore[attr-defined]
            return
        with contextlib.suppress(Exception):
            await asyncio.wait_for(self.ssh_log(env, timeout_s=LAST_READ_TIMEOUT_S), LAST_READ_TIMEOUT_S + 1)

    def ssh_paused(self, env: Environment) -> str | None:
        """Why the agent's commands over ssh must stop, as terminal_exec would be refused there: the
        environment's lane (or the node) is frozen, or the grant that opened it is revoked. None: they run."""
        freeze = self._get("freeze")  # type: ignore[attr-defined]
        frozen_for = getattr(freeze, "frozen_for", None)
        if callable(frozen_for):
            with contextlib.suppress(Exception):
                rec = frozen_for(env.terminal_lane)
                if rec is not None:
                    return f"commands over ssh are refused: {freeze.message(env.terminal_lane, rec)}"
        policy = self._get("policy")  # type: ignore[attr-defined]
        db = getattr(policy, "db", None)
        ids = [g for g in (env.grant_id, env.grant_root) if g and g != "owner"]
        if ids and db is not None and callable(getattr(db, "one", None)):
            with contextlib.suppress(Exception):
                marks = ",".join("?" * len(ids))
                if db.one(f"SELECT grant_id FROM revoked WHERE grant_id IN ({marks})", ids) is not None:
                    return ("commands over ssh are refused: the grant of the agent that opened this environment "
                            "was revoked. Tell your user; do not look for another way in.")
        return None

    async def ssh_log(self, env: Environment, *, timeout_s: float = LOG_READ_TIMEOUT_S) -> int:
        """Read the agent's ssh commands from the machine into the call log (and the live view's terminal),
        and set or clear the pause. Returns how many ended commands it noted."""
        if not env.vm_id:
            return 0
        reads = self._ssh_reads().setdefault(env.id, {"parts": [], "seen": {}, "taps": {}})
        code, text = await self.ssh_machine_run(env, log_read_script(reads["parts"], self.ssh_paused(env)),
                                                timeout_s=timeout_s)
        if code != 0:
            return 0
        parts, commands, complete = parse_log(text)
        if complete:
            reads["parts"] = parts
        noted = 0
        for c in commands:
            if c.end is None:
                self._ssh_begin(env, reads, c)
            elif c.key not in reads["seen"]:
                reads["seen"][c.key] = True
                if len(reads["seen"]) > 2000:
                    reads["seen"].pop(next(iter(reads["seen"])))
                noted += self._ssh_noted(env, reads, c)
        return noted

    async def ssh_machine_run(self, env: Environment, script: str, *, timeout_s: float) -> tuple[int, str]:
        """The node's own script on the environment's machine, over the shared connection when one is up
        (openajar.vms.ssh.run): not a command of the lane's, so it is no use of the machine and a failure of
        it never asks the provider whether the machine is gone (the reaper does that)."""
        from openajar.vms import ssh as vm_ssh

        vms = self.vms()  # type: ignore[attr-defined]
        remote = vms.remote(vms.store.get(env.vm_id))
        return await vm_ssh.run(remote, script, timeout_s=timeout_s, keep=LOG_READ_MAX)

    def _ssh_begin(self, env: Environment, reads: dict, c: SshCommand, *, ended: bool = False) -> None:
        """The command in the live view's terminal, when the machine's screen shows it."""
        if c.key in reads["taps"] or (c.key in reads["seen"] and not ended):
            return
        mirror = getattr(self._get("envs"), "mirror_tap", None)  # type: ignore[attr-defined]
        tap = mirror(env.terminal_lane, f"(ssh) {c.shown}", None) if callable(mirror) else None
        if tap is not None:
            reads["taps"][c.key] = tap

    def _ssh_noted(self, env: Environment, reads: dict, c: SshCommand) -> int:
        """One ended command into the call log, once (a node that restarted reads parts again)."""
        at = datetime.fromtimestamp(c.start, UTC)
        shown = self._scrub(c.shown)  # type: ignore[attr-defined]
        if any(k.tool == "ssh" and _aware(k.at) == at and k.summary == shown for k in env.calls):
            reads["taps"].pop(c.key, None)
            return 0
        tap = reads["taps"].pop(c.key, None)
        if tap is None:
            self._ssh_begin(env, reads, c, ended=True)
            tap = reads["taps"].pop(c.key, None)
        if tap is not None:
            with contextlib.suppress(Exception):
                tap.end(SimpleNamespace(exit_code=c.exit_code, signal=None, timed_out=False,
                                        duration_s=round(max(0.0, (c.end or c.start) - c.start), 3)))
        chat = chat_tag(env.binding)
        self.record_call(env.terminal_lane, "ssh", ok=c.exit_code is not None, summary=c.shown,  # type: ignore[attr-defined]
                         exit_code=c.exit_code, at=at, chat=chat)
        return 1

    async def ssh_seen(self, env: Environment, now: datetime | None = None) -> datetime | None:
        """Ask the machine when the agent's ssh was last used, and note it as the terminal lane's last use,
        so the idle rule and the autosave see it like a command run through openajar. The check is the
        node's own command: its own use of the lane is not noted (else the check alone would keep every
        machine busy). Returns the time noted, or None."""
        envs = self._get("envs")
        if envs is None:
            return None
        lane = env.terminal_lane
        before = seen = None
        with contextlib.suppress(Exception):
            before = envs.store.last_used(lane)
        try:
            from openajar.environments.activity import own

            res = await envs.exec(lane, ACTIVITY, timeout_s=15, **own(envs))
            got = parse_activity(res.stdout)
            if got is not None and got[0] >= 0:
                seen = (now or self._clock()) - timedelta(seconds=got[0])
        except OpenajarError:
            pass
        finally:
            keep = [t for t in (before, seen) if t is not None]
            with contextlib.suppress(Exception):
                envs.store.touch(lane, at=max(_aware(t) for t in keep) if keep else env.created_at)
        return seen


def _aware(t: datetime) -> datetime:
    from datetime import UTC

    return t if t.tzinfo else t.replace(tzinfo=UTC)
