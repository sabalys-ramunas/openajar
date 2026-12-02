"""A warm machine's browser, started before an open takes the machine (openajar.environments.warmpool).

Measured after a warm open (docker, n = 5): the open was ready in 3.6 s and its first browser_navigate waited
18 s more, nearly all of it the browser server starting on the machine. So a warm machine whose browser runs
there (browser = "vm") starts it in its prework, the way a new environment's first launch would
(vmbrowser.VmBrowsers._launch): the screen with its desktop at the usual size, then Camoufox with a freshly
drawn device (no pin), the owner's proxy the next new environment would take (pick: the one the fewest open
environments use) with that exit's place and languages, or with no proxy the machine's own place.

The open's first launch adopts it (`adopt`) only when that launch would start the very same browser: its
environment has no pinned device yet, and every input it starts the browser with (the options before the
device is drawn, the keyboard's layout, the window on the desktop) equals what the warm machine used. Anything
else (a resumed title with its device, another proxy or exit, a setting changed since, another size) starts
the browser as before, and the machine's control script stops the one that ran first. An adopted launch pins
the device the warm machine drew, as a first launch pins the one it drew.

The browser server listens where an environment's does since 0.8.2: an address and a port of the machine's
loopback drawn for it (tunnels.vm_browser_place), never a known one. The warm machine draws its own, and the
environment that takes it opens its tunnel to that place (`place`), so the launch finds it there. The page is
kept off the gateway's port on the machine as the environment's own launch keeps it (network.own_ports_prefs),
and PulseAudio is put on the machine first, so the browser starts with its sound device (vmsound).

Nothing of the owner's is on the machine before the claim: the proxy's credentials stay on the node (the
browser's proxy pref points at the machine's 127.0.0.1:3132, which only the environment's tunnel carries), and
the browser holds no sign-in, no profile and no cookie.
"""

from __future__ import annotations

import json
import logging
import secrets
from dataclasses import dataclass
from types import SimpleNamespace
from typing import Any

log = logging.getLogger("openajar.environments")


@dataclass
class Ahead:
    key: str               # launch_key of what it started with
    ws_path: str           # its browser server's path at `at`
    started: dict          # the control script's answer: what it read back (`running`), its keyboard helper
    label: str | None      # the owner's proxy it exits through, or None
    at: tuple[str, int] = ("", 0)  # where its server listens on the machine (tunnels.vm_browser_place)


def launch_key(options: dict[str, Any], keys: dict[str, Any], on_desktop: bool) -> str:
    """What a launch starts the browser with, before its device is drawn: equal keys, the same browser."""
    return json.dumps({"options": options, "keys": keys, "desktop": on_desktop}, sort_keys=True, default=str)


def _store(vb: Any) -> dict[str, Ahead]:
    return vb.__dict__.setdefault("_ahead", {})


async def _exit_options(svc: Any, label: str | None) -> dict[str, Any] | None:
    """The exit's options (browserproxy.exit_options) for `label`, asked through it from the node as the launch's
    own check does; {} with no proxy; None when it cannot be asked (the open's launch then checks it itself)."""
    if label is None:
        return {}
    import asyncio

    from openajar.environments import browserproxy
    from openajar.environments.thiscomputer import is_this_computer

    proxy = None if is_this_computer(label) else svc.owner_proxies().get(label)
    if proxy is None and not is_this_computer(label):
        return None
    probe = getattr(svc, "proxy_probe", None) or browserproxy._probe
    try:
        info = await asyncio.wait_for(asyncio.to_thread(probe, proxy, browserproxy.PROBE_TIMEOUT_S),
                                      2 * browserproxy.PROBE_TIMEOUT_S + 2)
    except (OSError, TimeoutError) as e:
        log.info("warm pool: the browser's proxy %s did not answer its check (%s); no browser ahead", label,
                 str(e)[:120] or "no answer")
        return None
    return browserproxy.exit_options(info, svc.browser_language())


async def start(vb: Any, vm_id: str, lane: str) -> bool:
    """Start the warm machine's screen and browser as a new environment's first launch would; True when it runs."""
    from openajar.core.models import LaneSpec
    from openajar.environments import browserproxy, machineplace, vmkeys, vmpin, vmsound
    from openajar.environments.network import own_ports_prefs, vm_browser_prefs
    from openajar.environments.tunnels import GATEWAY_PORT_ON_VM, vm_browser_place
    from openajar.environments.vmbrowser import (
        DESKTOP,
        READBACK_BYTES,
        STEP_LIMIT_S,
        browser_options,
        desktop_request,
    )

    svc = vb.svc
    pool = svc.browser_proxy_pool()
    in_use = [e.browser_proxy for e in svc.store.open() if e.browser_proxy]
    label = browserproxy.pick(pool, browserproxy.known_labels(svc.owner_proxies()), in_use) if pool else None
    if pool and label is None:
        return False
    proxied = await _exit_options(svc, label)
    if proxied is None:
        return False
    ns = SimpleNamespace(id=vm_id, vm_id=vm_id, terminal_lane=lane, browser="vm", network="full", browser_proxy=label,
                         title="", created_at=svc._clock())
    desktop = desktop_request(getattr(svc, "home", None), DESKTOP) if vb.wants_desktop() else None
    shown = await vb.ctl(ns, "display", width=DESKTOP[0], height=DESKTOP[1],
                         **({"desktop": desktop, "keep": True} if desktop else {}))
    on_desktop = bool(shown.get("desktop"))
    spec = LaneSpec(id=f"{lane}-browser", proxy_label=f"env-{vm_id}")
    options = browser_options(spec, identity_os=getattr(vb.engine, "identity_os", None), size=DESKTOP,
                              desktop=on_desktop)
    options["firefox_user_prefs"].update(vm_browser_prefs("full", proxied=bool(proxied)))
    # the ports an environment's tunnel will hold on the machine's loopback: the git gateway's, when the node has one
    git = svc._get("git") if callable(getattr(svc, "_get", None)) else None
    held = (GATEWAY_PORT_ON_VM,) if git is not None and callable(getattr(git, "vm_listener", None)) else ()
    options["firefox_user_prefs"].update(own_ports_prefs(held))
    options.update(proxied or await machineplace.place_options(svc, ns))
    keys = vmkeys.request(options, spec.locale)
    key = launch_key(options, keys, on_desktop)
    pinning = vmpin.prepare(svc, ns, spec.id, options, build=vb.builds.get(vm_id))
    if pinning.pin is not None:
        return False  # never: a machine has no pin of its own
    ws_path = "/" + secrets.token_urlsafe(24)
    host, port = vm_browser_place()
    await vmsound.install(vb, ns)  # the browser starts with its sound device, as an environment's launch does
    started = await vb.ctl(ns, "browser", options=options, host=host, port=port, ws_path=ws_path,
                           timeout_s=STEP_LIMIT_S["start"] - 5, max_bytes=READBACK_BYTES, **pinning.request, **keys,
                           **({"own_titlebar": True} if on_desktop else {}))
    _store(vb)[vm_id] = Ahead(key, ws_path, started, label, (host, port))
    return True


def place(vb: Any, vm_id: str | None) -> tuple[str, int] | None:
    """Where the browser the warm machine `vm_id` started listens, for the tunnel of the environment that takes it."""
    ahead = _store(vb).get(vm_id or "") if vb is not None else None
    return ahead.at if ahead is not None and ahead.at[0] else None


def adopt(vb: Any, env: Any, key: str, pinning: Any, at: tuple[str, int]) -> Ahead | None:
    """The browser the warm machine `env` took started ahead, when this launch would start the same one (no pin,
    the same inputs, at the place its tunnel carries); else None. Taken once either way: a later launch starts its
    own."""
    ahead = _store(vb).pop(getattr(env, "vm_id", None) or "", None)
    if ahead is None:
        return None
    if pinning.pin is not None or ahead.key != key or tuple(ahead.at) != tuple(at):
        why = ("the environment has its own device" if pinning.pin is not None
               else "its tunnel carries another place" if tuple(ahead.at) != tuple(at)
               else "it starts with other settings")
        log.info("environment %s: the browser its warm machine started is not used (%s); it starts its own",
                 env.id, why)
        return None
    return ahead


def forget(vb: Any, vm_id: str) -> None:
    _store(vb).pop(vm_id, None)
