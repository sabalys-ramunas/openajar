"""One HTTP client per event loop for a cloud provider's API, kept between calls, so its TCP and TLS
connection stays open. A client per call made a new handshake for each, and an open makes several (the
firewall, the snapshot, the SSH key, the locations, the server, its boot). The CLI runs a new event loop per
command, so a client made in another loop is never reused there."""

from __future__ import annotations

import asyncio

import httpx


class KeptClient:
    def __init__(self, timeout_s: float, transport: httpx.AsyncBaseTransport | None = None):
        self._timeout_s = timeout_s
        self._transport = transport
        self._http: httpx.AsyncClient | None = None
        self._loop: asyncio.AbstractEventLoop | None = None

    def get(self) -> httpx.AsyncClient:
        loop = asyncio.get_running_loop()
        if self._http is None or self._http.is_closed or self._loop is not loop:
            self._http = httpx.AsyncClient(timeout=self._timeout_s, transport=self._transport)
            self._loop = loop
        return self._http

    async def aclose(self) -> None:
        """Close the kept connection (the node's shutdown); the next call opens a new one."""
        http, self._http = self._http, None
        if http is not None and self._loop is asyncio.get_running_loop():
            await http.aclose()
