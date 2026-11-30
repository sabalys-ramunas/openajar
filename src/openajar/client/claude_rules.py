"""Claude Code allow rules for an agent's own shell on its environments, which `openajar setup agents` offers once.

Each `ssh openajar-<id> ...` or `openajar send <url>` is a Bash command Claude Code asks a person about, and the
alias changes with every environment and every resume, so a run with nobody to click allow (claude -p, a
scheduled task, a strict allowlist) stopped on it (U7-13: three runs blocked). With the person's yes, these rules
go into `permissions.allow` of each Claude Code profile's user settings (~/.claude/settings.json, or
<CLAUDE_CONFIG_DIR>/settings.json for a profile started with one), the same profiles the MCP entry goes into
(openajar.client.claude.profiles), and nothing else in the file changes:

- `Bash(ssh openajar-*)`, and the same with `-F <the openajar ssh config>` for a computer whose ~/.ssh/config
  does not include it: the command after the alias runs on the environment's machine, where openajar logs it
  (openajar.environments.sshaccess). ssh reads its own options only before the host, so nothing after the
  alias runs here;
- `Bash(openajar send *)` and `Bash(openajar fetch *)`: they take only an openajar link of this computer
  (openajar.client.transfer).

Not rsync or scp: both run a command of the caller's choice on this computer (`rsync -e`, `scp -o
ProxyCommand=`), which an allow rule cannot tell apart, so they keep asking; send and fetch move files instead.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from openajar.client.claude import Profile

SETTINGS = "settings.json"


def rules(openajar_home: Path) -> list[str]:
    from openajar.environments import sshaccess

    cfg = sshaccess.shown_path(sshaccess.config_path(openajar_home))
    return ["Bash(ssh openajar-*)", f"Bash(ssh -F {cfg} openajar-*)", "Bash(openajar send *)", "Bash(openajar fetch *)"]


def settings_path(profile: Profile) -> Path:
    return (profile.config_dir or profile.home / ".claude") / SETTINGS


def _read(path: Path) -> dict[str, Any] | None:
    """The settings, {} when there is no file, None when it does not parse (then it is left alone)."""
    try:
        text = path.read_text()
    except FileNotFoundError:
        return {}
    except OSError:
        return None
    try:
        data = json.loads(text) if text.strip() else {}
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def missing(profile: Profile, wanted: list[str]) -> list[str]:
    """The rules of `wanted` this profile does not allow yet ([] for a file it cannot read: nothing to do there)."""
    data = _read(settings_path(profile))
    if data is None:
        return []
    have = (data.get("permissions") or {}).get("allow") or []
    return [r for r in wanted if r not in have]


def add(profile: Profile, wanted: list[str]) -> list[str]:
    """Add the missing rules to the profile's permissions.allow, keeping everything else as it was. Returns the
    rules added. A settings file that does not parse is not touched (OSError says so)."""
    path = settings_path(profile)
    if path.is_symlink():  # a dotfiles setup links it: change the file it points at, keep the link
        path = path.resolve()
    data = _read(path)
    if data is None:
        raise OSError(f"{path} is not a JSON object, so it was left as it is")
    perms = data.setdefault("permissions", {})
    if not isinstance(perms, dict):
        raise OSError(f"{path} has a `permissions` that is not an object, so it was left as it is")
    allow = perms.setdefault("allow", [])
    if not isinstance(allow, list):
        raise OSError(f"{path} has a `permissions.allow` that is not a list, so it was left as it is")
    added = [r for r in wanted if r not in allow]
    if not added:
        return []
    allow.extend(added)
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
    fd, tmp = tempfile.mkstemp(prefix=".settings-", dir=path.parent)
    try:
        with os.fdopen(fd, "w") as f:
            json.dump(data, f, indent=2)
            f.write("\n")
        os.chmod(tmp, mode)
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise
    return added
