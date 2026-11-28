"""A tunnel to a VM's port over ssh's own standard input and output, for a host whose sshd forwards nothing
(an openajar environment's VM: `ssh -L` does nothing there).

A local listener on 127.0.0.1; for each connection it starts `ssh <host> python3 -c RELAY`, where RELAY opens the
VM's 127.0.0.1:<port> and copies bytes both ways, and this side copies the connection to and from ssh. One ssh a
connection: an HTTP client keeps its connection alive, so an MCP session costs a handful.

    with SshRelay("openajar-e9xzrkyv9kk", 7600) as relay:   # relay.url == "http://127.0.0.1:<local port>"
"""

from __future__ import annotations

import asyncio
import contextlib
import socket
import threading
from typing import Any, Self

RELAY = """
import socket, sys, threading
s = socket.create_connection(("127.0.0.1", {port}))
def up():
    while True:
        b = sys.stdin.buffer.read1(65536)
        if not b:
            s.shutdown(socket.SHUT_WR)
            return
        s.sendall(b)
threading.Thread(target=up, daemon=True).start()
while True:
    b = s.recv(65536)
    if not b:
        break
    sys.stdout.buffer.write(b)
    sys.stdout.buffer.flush()
"""


class SshRelay:
    def __init__(self, host: str, port: int) -> None:
        self.host, self.port = host, port
        self.local_port = 0
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._server: Any = None

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.local_port}"

    async def _pipe(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        proc = await asyncio.create_subprocess_exec(
            "ssh", "-o", "ConnectTimeout=30", "-o", "ServerAliveInterval=30", self.host, "python3", "-c",
            f"'{RELAY.format(port=self.port)}'", stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL)

        async def up() -> None:
            with contextlib.suppress(Exception):
                while data := await reader.read(65536):
                    proc.stdin.write(data)
                    await proc.stdin.drain()
            with contextlib.suppress(Exception):
                proc.stdin.close()

        async def down() -> None:
            with contextlib.suppress(Exception):
                while data := await proc.stdout.read(65536):
                    writer.write(data)
                    await writer.drain()
            with contextlib.suppress(Exception):
                writer.close()

        try:
            await asyncio.gather(up(), down())
        finally:
            with contextlib.suppress(ProcessLookupError):
                proc.kill()
            await proc.wait()

    def __enter__(self) -> Self:
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            self.local_port = s.getsockname()[1]
        ready = threading.Event()

        def run() -> None:
            self._loop = asyncio.new_event_loop()

            async def start() -> None:
                self._server = await asyncio.start_server(self._pipe, "127.0.0.1", self.local_port)
                ready.set()
                await self._server.serve_forever()

            with contextlib.suppress(Exception, asyncio.CancelledError):
                self._loop.run_until_complete(start())

        self._thread = threading.Thread(target=run, daemon=True)
        self._thread.start()
        ready.wait(10)
        return self

    def __exit__(self, *exc: object) -> None:
        if self._loop is not None and self._server is not None:
            self._loop.call_soon_threadsafe(self._server.close)
