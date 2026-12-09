"""Env-driven mock MCP server for tests (stdio, newline-delimited JSON-RPC).

Behavior is controlled with MOCK_* environment variables so the same file can
play many roles: pagination, garbage output, stray messages, hanging, crashing,
erroring, oversized lines, deeply nested payloads, and secret-bearing stderr.
See test_client.py for usage.
"""

from __future__ import annotations

import json
import os
import sys
import time

DEFAULT_TOOLS = [
    {
        "name": "alpha",
        "description": "First tool.",
        "inputSchema": {"type": "object", "properties": {"x": {"type": "string"}}},
    },
    {
        "name": "beta",
        "description": "Second tool.",
        "inputSchema": {"type": "object", "properties": {"y": {"type": "integer"}}},
    },
    {
        "name": "gamma",
        "description": "Third tool.",
        "inputSchema": {"type": "object"},
    },
]


def _deep_payload(depth: int) -> str:
    """Build a deeply nested JSON string iteratively without json.dumps recursion."""
    return '{"nest":' * depth + '{"leaf":true}' + "}" * depth


def _send(payload: dict, garbage: bool, stray: bool) -> None:
    if garbage:
        sys.stdout.write("this is not json\n")
    if stray:
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": 999, "result": {}}) + "\n")
    sys.stdout.write(json.dumps(payload, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def main() -> None:
    tools = DEFAULT_TOOLS
    if os.environ.get("MOCK_TOOLS_JSON"):
        tools = json.loads(os.environ["MOCK_TOOLS_JSON"])
    page_size = int(os.environ["MOCK_PAGE_SIZE"]) if os.environ.get("MOCK_PAGE_SIZE") else None
    garbage = os.environ.get("MOCK_GARBAGE") == "1"
    stray = os.environ.get("MOCK_STRAY") == "1"
    hang_on = os.environ.get("MOCK_HANG_ON")
    die_on = os.environ.get("MOCK_DIE_ON")
    protocol = os.environ.get("MOCK_PROTOCOL") or "2025-06-18"
    if os.environ.get("MOCK_PROTOCOL_SURROGATE") == "1":
        protocol = "2026\ud800proto"

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if not isinstance(message, dict):
            continue
        method = message.get("method")
        if method == die_on:
            sys.exit(1)
        if method == hang_on:
            time.sleep(999)
            continue
        if method == "initialize":
            if os.environ.get("MOCK_STDERR_SECRET") == "1":
                sys.stderr.write("FATAL: api_key=sk-abc123def456ghi789jkl012 AWS_KEY=AKIAIOSFODNN7EXAMPLE\n")
                sys.stderr.flush()
                sys.exit(1)
            if os.environ.get("MOCK_BIG_LINE") == "1":
                # Untrusted oversized line: must be dropped by the client.
                sys.stdout.write("x" * (2 * 1024 * 1024) + "\n")
                sys.stdout.flush()
            if os.environ.get("MOCK_DEEP") == "1":
                # Valid JSON nested far beyond a recursive parser's limit.
                sys.stdout.write(_deep_payload(2000) + "\n")
                sys.stdout.flush()
                time.sleep(999)
                continue
            if os.environ.get("MOCK_INIT_ERROR") == "1":
                error_code = "x\ud800y" if os.environ.get("MOCK_ERROR_CODE_SURROGATE") == "1" else -32600
                _send(
                    {
                        "jsonrpc": "2.0",
                        "id": message.get("id"),
                        "error": {"code": error_code, "message": "mock init failure"},
                    },
                    garbage,
                    stray,
                )
                continue
            _send(
                {
                    "jsonrpc": "2.0",
                    "id": message.get("id"),
                    "result": {
                        "protocolVersion": protocol,
                        "capabilities": {"tools": {}},
                        "serverInfo": {"name": "mock-server", "version": "9.9.9"},
                    },
                },
                garbage,
                stray,
            )
        elif method == "tools/list":
            if page_size:
                params = message.get("params") or {}
                cursor = params.get("cursor")
                index = int(cursor) if cursor else 0
                chunks = [tools[i : i + page_size] for i in range(0, len(tools), page_size)]
                result = {"tools": chunks[index] if index < len(chunks) else []}
                if index + 1 < len(chunks):
                    result["nextCursor"] = str(index + 1)
                _send({"jsonrpc": "2.0", "id": message.get("id"), "result": result}, garbage, stray)
            else:
                _send(
                    {"jsonrpc": "2.0", "id": message.get("id"), "result": {"tools": tools}},
                    garbage,
                    stray,
                )
        elif method == "ping":
            _send({"jsonrpc": "2.0", "id": message.get("id"), "result": {}}, garbage, stray)
        # notifications (e.g. notifications/initialized) get no reply


if __name__ == "__main__":
    main()
