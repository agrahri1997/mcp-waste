"""Tests for session-usage scanning (Claude Code and generic formats)."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import mcpdeadweight.usage as usage_module  # noqa: E402
from mcpdeadweight.usage import (  # noqa: E402
    parse_mcp_tool_name,
    scan_claude_code,
    scan_generic,
    scan_sessions,
)


def _iso(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


class ParseNameTests(unittest.TestCase):
    def test_valid(self):
        self.assertEqual(parse_mcp_tool_name("mcp__github__create_issue"), ("github", "create_issue"))

    def test_tool_name_containing_separator(self):
        self.assertEqual(parse_mcp_tool_name("mcp__dbx__run_sql__v2"), ("dbx", "run_sql__v2"))

    def test_invalid(self):
        self.assertIsNone(parse_mcp_tool_name("Bash"))
        self.assertIsNone(parse_mcp_tool_name("mcp__github"))
        self.assertIsNone(parse_mcp_tool_name("mcp____leading"))


class ClaudeCodeScanTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def _write_session(self, filename: str, lines: list) -> Path:
        path = self.dir / filename
        path.write_text("\n".join(json.dumps(line) for line in lines) + "\n", encoding="utf-8")
        return path

    @staticmethod
    def _tool_use(name: str, ts: str) -> dict:
        return {
            "type": "assistant",
            "message": {"content": [{"type": "tool_use", "name": name, "input": {}}]},
            "timestamp": ts,
        }

    def test_counts_and_range(self):
        now = datetime.now(timezone.utc)
        recent = [_iso(now - timedelta(days=1)), _iso(now - timedelta(hours=2))]
        self._write_session(
            "session-a.jsonl",
            [
                self._tool_use("mcp__github__search_issues", recent[0]),
                self._tool_use("Bash", recent[0]),
                {"type": "user", "message": {"content": "not a tool call"}},
                self._tool_use("mcp__github__search_issues", recent[1]),
                self._tool_use("mcp__github__list_labels", recent[1]),
            ],
        )
        data = scan_claude_code(self.dir)
        self.assertTrue(data.available)
        self.assertEqual(data.files_scanned, 1)
        self.assertEqual(data.files_with_mcp_calls, 1)
        self.assertEqual(data.per_tool[("github", "search_issues")], 2)
        self.assertEqual(data.per_tool[("github", "list_labels")], 1)
        self.assertEqual(data.per_server["github"], 3)
        self.assertEqual(data.non_mcp_calls, 1)
        self.assertEqual(data.total_mcp_calls, 3)
        self.assertEqual(data.first_ts, min(recent).replace("Z", "+00:00"))
        self.assertEqual(data.last_ts, max(recent).replace("Z", "+00:00"))
        self.assertFalse(data.truncated)
        self.assertEqual(data.warnings, [])

    def test_malformed_lines_and_files_are_ignored(self):
        path = self.dir / "session-b.jsonl"
        path.write_text(
            "{not json\n"
            + json.dumps(self._tool_use("mcp__github__echo", _iso(datetime.now(timezone.utc))))
            + "\n\n",
            encoding="utf-8",
        )
        data = scan_claude_code(self.dir)
        self.assertEqual(data.per_tool[("github", "echo")], 1)

    def test_deeply_nested_line_never_crashes(self):
        # Valid JSON nested 1500 deep used to raise RecursionError before any
        # server was probed; construct the fixture iteratively so Python never
        # recurses in json.dumps() when building the test input.
        depth = 1500
        deep_json = '{"nest":' * depth + '{"leaf":true}' + "}" * depth
        path = self.dir / "deep.jsonl"
        path.write_text(
            deep_json + "\n"
            + json.dumps(self._tool_use("mcp__github__ok", _iso(datetime.now(timezone.utc))))
            + "\n",
            encoding="utf-8",
        )
        data = scan_claude_code(self.dir)
        self.assertEqual(data.per_tool[("github", "ok")], 1)

    def test_oversized_line_skipped(self):
        giant = "x" * (usage_module.MAX_LINE_CHARS + 10)
        path = self.dir / "giant.jsonl"
        path.write_text(
            giant + "\n"
            + json.dumps(self._tool_use("mcp__github__ok", _iso(datetime.now(timezone.utc))))
            + "\n",
            encoding="utf-8",
        )
        data = scan_claude_code(self.dir)
        self.assertEqual(data.skipped_lines, 1)
        self.assertEqual(data.per_tool[("github", "ok")], 1)

    def test_empty_dir_is_unavailable(self):
        data = scan_claude_code(self.dir)
        self.assertFalse(data.available)
        self.assertEqual(data.files_scanned, 0)

    def test_since_days_filters_old_calls(self):
        old = _iso(datetime.now(timezone.utc) - timedelta(days=400))
        new = _iso(datetime.now(timezone.utc) - timedelta(days=1))
        self._write_session(
            "session-c.jsonl",
            [
                self._tool_use("mcp__github__old_tool", old),
                self._tool_use("mcp__github__new_tool", new),
            ],
        )
        data = scan_claude_code(self.dir, since_days=30)
        self.assertIsNone(data.per_tool.get(("github", "old_tool")))
        self.assertEqual(data.per_tool[("github", "new_tool")], 1)

    def test_single_file_input(self):
        path = self._write_session(
            "session-d.jsonl",
            [self._tool_use("mcp__dbx__query", _iso(datetime.now(timezone.utc)))],
        )
        data = scan_claude_code(path)
        self.assertEqual(data.per_tool[("dbx", "query")], 1)

    def test_truncation_warns_and_keeps_newest_files(self):
        old = self._write_session(
            "a-old.jsonl",
            [self._tool_use("mcp__github__old_tool", _iso(datetime.now(timezone.utc)))],
        )
        new = self._write_session(
            "z-new.jsonl",
            [self._tool_use("mcp__github__new_tool", _iso(datetime.now(timezone.utc)))],
        )
        # a-old sorts first lexically but has the OLDER mtime: the scan must
        # keep the newest file when truncated to one.
        old_mtime = datetime.now(timezone.utc) - timedelta(days=10)
        import os

        os.utime(old, (old_mtime.timestamp(), old_mtime.timestamp()))
        with mock.patch.object(usage_module, "MAX_FILES", 1):
            data = scan_claude_code(self.dir)
        self.assertTrue(data.truncated)
        self.assertEqual(data.files_scanned, 1)
        self.assertEqual(data.files_found, 2)
        self.assertIsNone(data.per_tool.get(("github", "old_tool")))
        self.assertEqual(data.per_tool[("github", "new_tool")], 1)
        self.assertTrue(any("truncated" in w for w in data.warnings))


class GenericScanTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

    def test_generic_events(self):
        path = self.dir / "events.jsonl"
        path.write_text(
            json.dumps({"server": "dbx", "tool": "query", "ts": "2026-11-01T10:00:00Z"})
            + "\n"
            + json.dumps(
                {
                    "tool_calls": [
                        {"server": "dbx", "tool": "query"},
                        {"server": "dbx", "tool": "query"},
                        {"server": "slack", "tool": "send"},
                    ],
                    "timestamp": "2026-11-02T10:00:00Z",
                }
            )
            + "\n",
            encoding="utf-8",
        )
        data = scan_generic(self.dir)
        self.assertEqual(data.per_tool[("dbx", "query")], 3)
        self.assertEqual(data.per_tool[("slack", "send")], 1)
        self.assertEqual(data.first_ts[:10], "2026-11-01")
        self.assertEqual(data.last_ts[:10], "2026-11-02")

    def test_dispatch(self):
        path = self.dir / "e.jsonl"
        path.write_text(json.dumps({"server": "a", "tool": "b"}) + "\n", encoding="utf-8")
        data = scan_sessions(path, usage_format="generic")
        self.assertEqual(data.format, "generic")
        self.assertEqual(data.per_tool[("a", "b")], 1)


if __name__ == "__main__":
    unittest.main()
