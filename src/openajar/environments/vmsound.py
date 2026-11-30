"""PulseAudio on an environment's machine, for its browser's sound device (vmbrowser_ctl SOUND).

browser.sh installs it; a machine of an image made before that gets it as it comes up (seconds, from Ubuntu's
archive), in the background, and the first browser waits for it a while so it is the same device from its
first launch on. A machine that cannot get it (a network with no way to the archive) keeps a browser with no
sound device, as before: a page there reads an audio output of 0 channels.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
from typing import Any

log = logging.getLogger("openajar.environments")

INSTALL = ("command -v pulseaudio >/dev/null 2>&1 || { export DEBIAN_FRONTEND=noninteractive; "
           "apt-get install -y -q --no-install-recommends pulseaudio >/dev/null 2>&1 || "
           "{ apt-get update -q >/dev/null 2>&1 && "
           "apt-get install -y -q --no-install-recommends pulseaudio >/dev/null 2>&1; }; }")
INSTALL_TIMEOUT_S = 180.0
INSTALL_WAIT_S = 40.0


async def install(vm: Any, env: Any) -> bool:
    """PulseAudio on the machine (`vm`: its VmBrowsers). Never raises: a machine that cannot get it is logged."""
    try:
        res = await vm._exec(env, INSTALL, timeout_s=INSTALL_TIMEOUT_S)
    except Exception as e:  # noqa: BLE001 - the browser works without it
        log.info("environment %s: PulseAudio was not installed on its machine (%s); its browser has no sound "
                 "device", env.id, getattr(e, "message", e))
        return False
    if res.exit_code != 0:
        log.info("environment %s: PulseAudio was not installed on its machine (exit %s); its browser has no "
                 "sound device", env.id, res.exit_code)
        return False
    return True


def install_soon(vm: Any, env: Any) -> None:
    """Start the install in the background, once an environment at a time."""
    if env.id in vm._sounding:
        return
    task = asyncio.create_task(install(vm, env), name=f"sound-install-{env.id}")
    vm._sounding[env.id] = task
    task.add_done_callback(lambda _t, i=env.id: vm._sounding.pop(i, None))


async def ready(vm: Any, env: Any) -> None:
    """Before a browser starts: wait a while for an install that runs, so this launch has the device."""
    pending = vm._sounding.get(env.id)
    if pending is not None:
        with contextlib.suppress(Exception):
            await asyncio.wait_for(asyncio.shield(pending), INSTALL_WAIT_S)
