"""A chat that ends lets go of its machines (openajar.environments.picking): the MCP session's DELETE reaches the
environments service, and the stdio bridge sends environment_close(keep_open=true) for each machine its chat
opened before it exits."""

from __future__ import annotations

import http.server
import io
import json
import threading


async def test_a_delete_of_the_mcp_session_tells_the_environments_service():
    from starlette.responses import Response

    from openajar.mcp.http import BearerAuth

    ended: list[str] = []

    async def app(scope, receive, send):
        await Response(status_code=200 if scope["method"] == "DELETE" else 404)(scope, receive, send)

    guard = BearerAuth(app, "t" * 24, on_session_end=ended.append)

    async def request(method: str, session: str | None) -> None:
        headers = [(b"authorization", b"Bearer " + b"t" * 24), (b"host", b"127.0.0.1")]
        if session:
            headers.append((b"mcp-session-id", session.encode()))
        scope = {"type": "http", "method": method, "path": "/mcp", "headers": headers, "query_string": b""}

        async def receive():
            return {"type": "http.request", "body": b""}

        async def send(_message):
            return None

        await guard(scope, receive, send)

    await request("POST", "s1")
    await request("DELETE", None)
    await request("DELETE", "s1")
    assert ended == ["s1"]


def test_the_bridge_lets_go_of_its_chats_machines_when_the_chat_ends():
    from openajar.client.bridge import Bridge

    seen: list[dict] = []
    handle = "e7k2ab.abcdefgh12345678"

    class Node(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            msg = json.loads(self.rfile.read(int(self.headers.get("content-length") or 0)))
            seen.append(msg)
            name = msg.get("params", {}).get("name")
            text = json.dumps({"on": handle, "state": "ready"}) if name == "environment_open" else \
                json.dumps({"kept_open": True})
            body = json.dumps({"jsonrpc": "2.0", "id": msg.get("id"),
                               "result": {"content": [{"type": "text", "text": text}]}}).encode()
            self.send_response(200)
            self.send_header("content-type", "application/json")
            self.send_header("content-length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    httpd = http.server.HTTPServer(("127.0.0.1", 0), Node)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        out = io.BytesIO()
        bridge = Bridge(name="n", host="127.0.0.1", port=httpd.server_address[1], path="/mcp",
                        token=lambda: "t" * 20, out=out)
        bridge.handle(json.dumps({"jsonrpc": "2.0", "id": 7, "method": "tools/call",
                                  "params": {"name": "environment_open", "arguments": {"title": "x"}}}).encode())
        bridge.handle(json.dumps({"jsonrpc": "2.0", "id": 8, "method": "tools/call",
                                  "params": {"name": "terminal_exec", "arguments": {"on": handle}}}).encode())
        assert bridge.serve(io.BytesIO(b"")) == 0  # the client closed stdin: the chat ended
    finally:
        httpd.shutdown()
    closes = [m for m in seen if m.get("params", {}).get("name") == "environment_close"]
    assert [c["params"]["arguments"] for c in closes] == [{"on": handle, "keep_open": True}]
