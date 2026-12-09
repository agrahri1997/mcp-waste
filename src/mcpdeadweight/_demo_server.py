"""Bundled demo MCP server (stdio, newline-delimited JSON-RPC 2.0).

A tiny but complete MCP server used by ``mcp-waste --demo``. It answers
``initialize`` and ``tools/list`` with four tools of deliberately different
shapes: a heavyweight eagerly-loaded tool, a medium one, a tiny one, and a
deferred one (``annotations.defer_loading: true``) to demonstrate deferred
loading. Run as a module: ``python -m mcpdeadweight._demo_server``.
"""

from __future__ import annotations

import json
import sys

PROTOCOL_VERSION = "2025-06-18"

TOOLS = [
    {
        "name": "search_issues",
        "description": (
            "Search issues and pull requests across one repository or an entire "
            "organization. Supports full-text search, filtering by state, author, "
            "assignee, label, and date ranges, and returns paginated results with "
            "issue numbers, titles, states, authors, labels, and links. Use this "
            "tool whenever the user mentions bugs, tickets, issues, PRs, or wants "
            "to find work items by any criterion. Prefer it over listing labels or "
            "reading workflow logs unless the user asks for those specifically."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "Full-text search query"},
                "repository": {"type": "string", "description": "owner/name, e.g. forgegrow/demo"},
                "state": {"type": "string", "enum": ["open", "closed", "all"]},
                "author": {"type": "string", "description": "Filter by issue author login"},
                "assignee": {"type": "string", "description": "Filter by assignee login"},
                "labels": {"type": "array", "items": {"type": "string"}},
                "sort": {"type": "string", "enum": ["created", "updated", "comments"]},
                "order": {"type": "string", "enum": ["asc", "desc"]},
                "per_page": {"type": "integer", "minimum": 1, "maximum": 100},
                "page": {"type": "integer", "minimum": 1},
            },
            "required": ["query"],
        },
    },
    {
        "name": "get_workflow_run_logs",
        "description": (
            "Download the plain-text log output of a single GitHub Actions "
            "workflow run, including every job and step, with timestamps and "
            "per-step grouping. Requires the repository, the run identifier, "
            "and optionally a job name to narrow the output."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repository": {"type": "string"},
                "run_id": {"type": "string"},
                "job": {"type": "string", "description": "Optional job name filter"},
                "max_bytes": {"type": "integer", "minimum": 100, "default": 100000},
            },
            "required": ["repository", "run_id"],
        },
    },
    {
        "name": "list_labels",
        "description": "List the labels of a repository with their colors and descriptions.",
        "inputSchema": {
            "type": "object",
            "properties": {"repository": {"type": "string"}},
            "required": ["repository"],
        },
    },
    {
        "name": "get_status",
        "description": "Return the current operational status of the GitHub API.",
        "annotations": {"defer_loading": True, "readOnlyHint": True},
        "inputSchema": {
            "type": "object",
            "properties": {"component": {"type": "string"}},
        },
    },
]


def main() -> None:
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            continue
        if not isinstance(message, dict) or "method" not in message:
            continue
        method = message.get("method")
        if method == "initialize":
            response = {
                "jsonrpc": "2.0",
                "id": message.get("id"),
                "result": {
                    "protocolVersion": PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "demo-github-server", "version": "0.2.1"},
                },
            }
        elif method == "tools/list":
            response = {
                "jsonrpc": "2.0",
                "id": message.get("id"),
                "result": {"tools": TOOLS},
            }
        elif method == "ping":
            response = {"jsonrpc": "2.0", "id": message.get("id"), "result": {}}
        else:
            continue  # notifications (notifications/initialized) expect no reply
        sys.stdout.write(json.dumps(response, separators=(",", ":")) + "\n")
        sys.stdout.flush()


if __name__ == "__main__":
    main()
