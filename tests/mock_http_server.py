"""In-process mock MCP server for Streamable HTTP tests.

Serves POST /mcp with either plain JSON responses or an SSE stream,
mirroring the two Streamable HTTP response shapes a real server can use.
Adversarial modes: non-JSON success bodies, redirects, and oversized bodies.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import List, Optional
from urllib.parse import urlparse

DEFAULT_TOOLS = [
    {
        "name": "remote_alpha",
        "description": "Remote first tool.",
        "inputSchema": {"type": "object", "properties": {"q": {"type": "string"}}},
    },
    {
        "name": "remote_beta",
        "description": "Remote second tool.",
        "inputSchema": {"type": "object"},
    },
]


class _Handler(BaseHTTPRequestHandler):
    server_version = "MockMcpHTTP/1.0"

    def log_message(self, *args) -> None:  # silence test output
        return

    def do_POST(self) -> None:
        if urlparse(self.path).path != "/mcp":
            self._json_status(404, {"error": "not found"})
            return
        length = int(self.headers.get("Content-Length") or 0)
        try:
            message = json.loads(self.rfile.read(length).decode("utf-8"))
        except ValueError:
            self._json_status(400, {"error": "bad json"})
            return
        mock: "_MockMcpServer" = self.server  # type: ignore[assignment]
        method = message.get("method")
        if mock.bad_body and method == "initialize":
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "19")
            self.end_headers()
            self.wfile.write(b"<html>not json</html>")  # 17 bytes; fine for reads
            return
        if mock.redirect:
            self.send_response(301)
            self.send_header("Location", mock.redirect)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if mock.fail_on and method == mock.fail_on:
            self._json_status(500, {"error": "mock internal error"})
            return
        if method == "initialize":
            response = {
                "jsonrpc": "2.0",
                "id": message.get("id"),
                "result": {
                    "protocolVersion": "2025-06-18",
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "mock-http-server", "version": "1.2.3"},
                },
            }
        elif method == "tools/list":
            response = {
                "jsonrpc": "2.0",
                "id": message.get("id"),
                "result": {"tools": mock.tools},
            }
        else:
            self._json_status(400, {"error": "unknown method %r" % method})
            return
        if mock.sse:
            body = json.dumps(response, separators=(",", ":"))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Mcp-Session-Id", "sess-mock-1")
            self.end_headers()
            self.wfile.write(b"event: message\n")
            self.wfile.write(
                b"data: " + json.dumps({"jsonrpc": "2.0", "method": "notifications/progress", "params": {}}).encode() + b"\n\n"
            )
            self.wfile.write(b"data: " + body.encode() + b"\n\n")
            self.wfile.flush()
        else:
            body = json.dumps(response, separators=(",", ":")).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Mcp-Session-Id", "sess-mock-1")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

    def _json_status(self, status: int, payload: dict) -> None:
        body = json.dumps(payload).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


class _MockMcpServer(ThreadingHTTPServer):
    def __init__(
        self,
        tools: Optional[List[dict]] = None,
        sse: bool = False,
        fail_on: Optional[str] = None,
        bad_body: bool = False,
        redirect: Optional[str] = None,
    ):
        self.tools = tools if tools is not None else DEFAULT_TOOLS
        self.sse = sse
        self.fail_on = fail_on
        self.bad_body = bad_body
        self.redirect = redirect
        super().__init__(("127.0.0.1", 0), _Handler)


class MockMcpHTTP:
    """Context manager yielding the base URL of a mock MCP HTTP endpoint."""

    def __init__(
        self,
        tools: Optional[List[dict]] = None,
        sse: bool = False,
        fail_on: Optional[str] = None,
        bad_body: bool = False,
        redirect: Optional[str] = None,
    ):
        self._server = _MockMcpServer(
            tools=tools, sse=sse, fail_on=fail_on, bad_body=bad_body, redirect=redirect
        )
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)

    def __enter__(self) -> str:
        self._thread.start()
        return "http://127.0.0.1:%d/mcp" % self._server.server_address[1]

    def __exit__(self, *exc) -> None:
        self._server.shutdown()
        self._server.server_close()
