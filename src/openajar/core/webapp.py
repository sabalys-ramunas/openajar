"""Where the web app the node serves at `/` comes from, and which prebuilt copy is installed.

The order: $OPENAJAR_PANEL_DIR when set, then a checkout's own build (web/dist next to the code),
then the prebuilt copy `openajar web install` unpacked under the home (<home>/web/app). A checkout
that builds its own app keeps serving it; an installed openajar (a uv tool, no web/ beside it)
serves the release's copy. Nothing here touches the network; openajar.ops.webapp_install downloads.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

WEB_DIR = "web"          # <home>/web: the installed app and what was installed
APP_DIR = "app"          # <home>/web/app: the unpacked files, served as they are
STATE_FILE = "web.json"  # <home>/web/web.json: {"version", "sha256", "wanted"}


def checkout_dist() -> Path:
    """web/dist of the checkout this code runs from (it need not exist)."""
    return Path(__file__).resolve().parents[3] / "web" / "dist"  # src/openajar/core/webapp.py -> the repo root


def installed_dir(home: Path) -> Path:
    return Path(home) / WEB_DIR / APP_DIR


def state_path(home: Path) -> Path:
    return Path(home) / WEB_DIR / STATE_FILE


def built(path: Path) -> bool:
    """Is there an app to serve here (an index.html)?"""
    return (Path(path) / "index.html").is_file()


def panel_dir(home: Path | None) -> Path:
    """The folder to serve at `/`. With no app anywhere it is the checkout's web/dist, so the page
    that says how to get one (openajar.api.static.placeholder) can tell a checkout from an install."""
    env = os.environ.get("OPENAJAR_PANEL_DIR")
    if env:
        return Path(env)
    checkout = checkout_dist()
    if built(checkout):
        return checkout
    if home is not None and built(installed_dir(home)):
        return installed_dir(home)
    return checkout


def running_node_homes() -> list[Path]:
    """OPENAJAR_HOME of every running `openajar node serve` whose environment this user can read
    (Linux /proc; empty elsewhere). A node started with none set uses the server default."""
    from openajar.core.config import DEFAULT_HOME
    from openajar.core.proc import iter_processes

    homes: list[Path] = []
    for pid, argv in iter_processes():
        words = argv[:4]
        if not (any(os.path.basename(a) == "openajar" for a in words[:2]) and "node" in words and "serve" in words):
            continue
        try:
            env = Path(f"/proc/{pid}/environ").read_bytes().split(b"\0")
        except OSError:
            continue
        found = [e.split(b"=", 1)[1].decode(errors="replace") for e in env if e.startswith(b"OPENAJAR_HOME=")]
        home = Path(found[0]) if found else DEFAULT_HOME
        if home not in homes:
            homes.append(home)
    return homes


def node_home_here() -> Path | None:
    """The home of the node on this machine, for a command that names none (no --home, no
    $OPENAJAR_HOME): the one running node's home, else the user's own home when it is a node's (the
    service user's home is OPENAJAR_HOME), else None. Without this, `openajar web install` run as the
    service user put the app under ~/.openajar, where the node never looks."""
    running = running_node_homes()
    if len(running) == 1:
        return running[0]
    try:
        own = Path.home()
    except (KeyError, RuntimeError):
        return None
    return own if (own / "node.toml").is_file() else None


def read_state(home: Path) -> dict[str, Any] | None:
    """What `openajar web install` or `remove` wrote last, or None (never asked, or unreadable)."""
    try:
        data = json.loads(state_path(home).read_text())
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


@dataclass(frozen=True)
class WebStatus:
    source: str               # "env", "checkout", "installed" or "none": what `/` serves
    path: Path                # the folder served (or the checkout's web/dist, for "none")
    installed: str | None     # the version unpacked under the home, if any
    wanted: bool | None       # the person's last answer: True, False, or None (never asked)
    expected: str             # the version this openajar needs (its own)

    @property
    def mismatched(self) -> bool:
        """An installed copy from another release (the installer updated openajar, not the app)."""
        return self.installed is not None and self.installed != self.expected


def status(home: Path, version: str | None = None) -> WebStatus:
    from openajar import __version__

    expected = version or __version__
    saved = read_state(home) or {}
    have = built(installed_dir(home))
    installed = str(saved.get("version")) if have and saved.get("version") else None
    wanted = saved.get("wanted") if isinstance(saved.get("wanted"), bool) else (True if have else None)
    served = panel_dir(home)
    if os.environ.get("OPENAJAR_PANEL_DIR"):
        source = "env"
    elif built(served) and served == checkout_dist():
        source = "checkout"
    elif built(served):
        source = "installed"
    else:
        source = "none"
    return WebStatus(source=source, path=served, installed=installed, wanted=wanted, expected=expected)
