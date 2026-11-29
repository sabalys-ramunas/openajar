#!/usr/bin/env python3
"""SPIKE, NOT PRODUCT CODE. The evidence behind docs/design/rescue.md 13, "Round 7 as verified" (WebSockets).

Does the node's Camoufox (Juggler) hold what a page sends on a WebSocket when the context routes them
(BrowserContext.route_web_socket, R7.3)? A page on 127.0.0.1 opens sockets to a local server and sends on them,
while a route that should hold every message is on:

  early    a socket opened before the route was bound
  late     a page loaded after the route was bound, its socket opened then
  early2   the early page opens a new socket after the route (no reload)

It prints whether the route bound, the sockets its handler saw, what the server got (a held message must not be
there), the `framesent` events Playwright reported, and whether the page's WebSocket class is still the native one
(the route works by replacing it with a page script). Local only: nothing leaves the machine.

    uv run python scripts/spikes/ws_route.py
"""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any

PAGE = """<!doctype html><title>ws</title><body><script>
window.socks = [];
function openSock(tag) {
  const s = new WebSocket('ws://127.0.0.1:%(ws)d/' + tag);
  window.socks.push(s);
  return new Promise(r => s.addEventListener('open', () => r(true)));
}
window.sendOn = (i, m) => window.socks[i].send(m);
</script>ws page</body>"""


async def _http(port_ws: int) -> Any:
    async def handle(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        await reader.readuntil(b"\r\n\r\n")
        body = (PAGE % {"ws": port_ws}).encode()
        writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nContent-Length: %d\r\nConnection: close\r\n\r\n"
                     % len(body) + body)
        await writer.drain()
        writer.close()

    return await asyncio.start_server(handle, "127.0.0.1", 0)


async def main() -> None:
    import websockets
    from camoufox.async_api import AsyncCamoufox

    got: list[str] = []

    async def on_ws(conn: Any) -> None:
        async for m in conn:
            got.append(f"{conn.request.path}:{m}")

    wss = await websockets.serve(on_ws, "127.0.0.1", 0)
    http = await _http(wss.sockets[0].getsockname()[1])
    url = f"http://127.0.0.1:{http.sockets[0].getsockname()[1]}/"
    hold, routed, sent, out = {"on": False}, [], [], {}

    def route(ws: Any) -> None:
        routed.append(ws.url)
        server = ws.connect_to_server()
        ws.on_message(lambda m: None if hold["on"] else server.send(m))

    async with AsyncCamoufox(headless=True, main_world_eval=True) as browser:  # "mw:": the page's own scripts
        ctx = await browser.new_context()
        ctx.on("page", lambda p: p.on("websocket", lambda ws: ws.on("framesent", lambda f: sent.append(f"{ws.url}:{f}"))))
        early = await ctx.new_page()
        await early.goto(url)
        await early.evaluate("mw:openSock('early')")
        await early.evaluate("mw:sendOn(0, 'early-before-route')")
        try:
            await ctx.route_web_socket(re.compile(".*"), route)
            out["route_web_socket"] = "bound"
        except Exception as e:  # noqa: BLE001 - what the browser says is the finding
            out["route_web_socket"] = f"error: {type(e).__name__}: {e}"
        late = await ctx.new_page()
        await late.goto(url)
        await late.evaluate("mw:openSock('late')")
        await late.evaluate("mw:sendOn(0, 'late-go')")
        await asyncio.sleep(0.6)
        hold["on"] = True
        await late.evaluate("mw:sendOn(0, 'late-held')")
        await early.evaluate("mw:sendOn(0, 'early-held')")
        await early.evaluate("mw:openSock('early2')")
        await early.evaluate("mw:sendOn(1, 'early2-held')")
        await asyncio.sleep(0.6)
        out["native_websocket_class"] = await late.evaluate("mw:WebSocket.toString().includes('[native code]')")
    out.update(route_handler_saw=routed, server_got=got, framesent=sent,
               held_messages_that_reached_the_server=[m for m in got if m.endswith("-held")])
    print(json.dumps(out, indent=1))
    http.close()
    wss.close()


if __name__ == "__main__":
    asyncio.run(main())
