"""A sound device for the node's own browsers (lanes on the node's Camoufox and its Xvfb screens).

A page in a browser on a machine with no sound server reads an audio output of 0 channels at 44100 Hz (the red
team's engine.audio, docs/design/redteam.md), which a person's computer does not have: theirs has a stereo
output, mostly at 48 kHz. So the node runs one PulseAudio of its own user with a single output that plays to
nowhere, named as a computer's built-in one is, and its lanes' browsers are pointed at it (PULSE_SERVER). It
loads nothing else: no hardware detection, no network, no X11. Its socket is in the node's home, in a folder
only this user opens.

It starts with the first browser that launches and stops with the lane manager. A node without PulseAudio
(deploy/install-node.sh installs it) or where it does not start launches its browsers as before, and the log
says so once. The same device on an environment's machine: openajar.environments.vmbrowser_ctl SOUND.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import shutil
import socket
import sys
from pathlib import Path

log = logging.getLogger("openajar.sound")

START_WAIT_S = 6.0
MAX_SOCKET_PATH = 100  # a unix socket's path fits in 108 bytes


def argv(sock: Path) -> list[str]:
    return ["pulseaudio", "-n", "--daemonize=no", "--exit-idle-time=-1", "--disallow-exit", "--log-target=stderr",
            f"--load=module-native-protocol-unix socket={sock} auth-anonymous=1",
            ("--load=module-null-sink sink_name=speakers rate=48000 channels=2 "
             "sink_properties=\"device.description='Built-in Audio Analog Stereo'\"")]


def listening(sock: Path) -> bool:
    s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    s.settimeout(0.3)
    try:
        return s.connect_ex(str(sock)) == 0
    except OSError:
        return False
    finally:
        s.close()


class NodeSound:
    """The node's one sound device: `server()` is its PULSE_SERVER, or None when it has none."""

    def __init__(self, home: Path):
        self.dir = Path(home) / "sound"
        self.sock = self.dir / "pulse.sock"
        self.proc: asyncio.subprocess.Process | None = None
        self._lock = asyncio.Lock()
        self._said = False

    def _say(self, why: str) -> None:
        if not self._said:
            self._said = True
            log.info("the node's browsers have no sound device: %s", why)

    async def server(self) -> str | None:
        if not sys.platform.startswith("linux"):
            return None  # a Mac's or a Windows browser has the computer's own
        async with self._lock:
            if listening(self.sock) and (self.proc is None or self.proc.returncode is None):
                return f"unix:{self.sock}"  # ours, or the one a node before this left running
            if shutil.which("pulseaudio") is None:
                self._say("PulseAudio is not installed (deploy/install-node.sh installs it)")
                return None
            if len(str(self.sock)) > MAX_SOCKET_PATH:
                self._say(f"{self.sock} is too long a path for a socket")
                return None
            try:
                self.dir.mkdir(mode=0o700, parents=True, exist_ok=True)
                self.sock.unlink(missing_ok=True)
                self.proc = await asyncio.create_subprocess_exec(
                    *argv(self.sock), stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.DEVNULL,
                    stderr=asyncio.subprocess.DEVNULL, start_new_session=True)
            except OSError as e:
                self._say(f"PulseAudio did not start ({e})")
                return None
            deadline = asyncio.get_running_loop().time() + START_WAIT_S
            while not listening(self.sock):
                if self.proc.returncode is not None or asyncio.get_running_loop().time() > deadline:
                    await self._end()
                    self._say("PulseAudio did not start")
                    return None
                await asyncio.sleep(0.1)
            self._said = False
            return f"unix:{self.sock}"

    async def _end(self) -> None:
        proc, self.proc = self.proc, None
        if proc is None or proc.returncode is not None:
            return
        with contextlib.suppress(ProcessLookupError):
            proc.terminate()
        try:
            await asyncio.wait_for(proc.wait(), 3)
        except TimeoutError:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()

    async def stop(self) -> None:
        async with self._lock:
            await self._end()
            with contextlib.suppress(OSError):
                self.sock.unlink(missing_ok=True)
