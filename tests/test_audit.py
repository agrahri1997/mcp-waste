"""End-to-end audit tests: config + live probe + session usage -> audit dict."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mcpdeadweight.audit import run_audit  # noqa: E402
from mcpdeadweight.client import probe_server  # noqa: E402
from mcpdeadweight.configs import ConfigSet, ServerConfig  # noqa: E402
from mcpdeadweight.tokens import TokenCounter  # noqa: E402
from mcpdeadweight.usage import UsageData, scan_claude_code  # noqa: E402

MOCK = Path(__file__).resolve().parent / "mock_mcp_server.py"

TOOLS = [
    {
        "name": "search_issues",
        "description": (
            "Search issues and pull requests with full-text matching, filtering "
            "by state, author, assignee, label and date range, with pagination "
            "and sorting. Use this whenever the user mentions bugs, tickets, "
            "issues or PRs, or wants to find work items by any criterion."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "repository": {"type": "string"},
                "state": {"type": "string", "enum": ["open", "closed", "all"]},
                "author": {"type": "string"},
                "labels": {"type": "array", "items": {"type": "string"}},
                "sort": {"type": "string"},
                "order": {"type": "string"},
                "per_page": {"type": "integer"},
            },
            "required": ["query"],
        },
    },
    {
        "name": "get_workflow_run_logs",
        "description": (
            "Download the plain-text log output of a single GitHub Actions "
            "workflow run, including every job and step, with timestamps "
            "and per-step grouping."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repository": {"type": "string"},
                "run_id": {"type": "string"},
                "job": {"type": "string"},
            },
            "required": ["repository", "run_id"],
        },
    },
    {
        "name": "list_labels",
        "description": "List the labels of a repository.",
        "inputSchema": {"type": "object", "properties": {"repository": {"type": "string"}}},
    },
    {
        "name": "mystery",
        "inputSchema": {"type": "object", "properties": {"x": {"type": "string"}}},
    },
    {
        "name": "heavy_rare",
        "description": (
            "Generate a comprehensive, deeply structured compliance report "
            "covering repository activity, review throughput, CI reliability, "
            "and release cadence, with per-team and per-repository breakdowns, "
            "historical trend lines, anomaly highlights, and exportable "
            "attachments formatted for both human review and machine "
            "consumption downstream of the audit pipeline. The report "
            "aggregates data from multiple internal sources, normalizes "
            "units and timestamps, and annotates every section with the "
            "query window, the underlying data freshness, and any caveats "
            "about partial coverage, so that downstream consumers can "
            "distinguish measured values from interpolated estimates and "
            "understand exactly which repositories, teams, and date ranges "
            "each chart and table covers, including cases where data was "
            "unavailable or partially backfilled. Prefer this tool whenever "
            "the user asks for a summary, digest, or weekly status rollup."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "repository": {"type": "string"},
                "since": {"type": "string"},
                "until": {"type": "string"},
                "teams": {"type": "array", "items": {"type": "string"}},
                "include_trends": {"type": "boolean"},
                "include_attachments": {"type": "boolean"},
            },
            "required": ["repository"],
        },
    },
    {
        "name": "get_status",
        "description": "Return the current operational status.",
        "annotations": {"defer_loading": True},
        "inputSchema": {"type": "object"},
    },
    {
        # hostile shape: non-string description must not crash the join
        "name": "weird",
        "description": 5,
        "inputSchema": {"type": "object"},
    },
]


def _tool_use_line(name: str) -> dict:
    return {
        "type": "assistant",
        "message": {"content": [{"type": "tool_use", "name": name, "input": {}}]},
        "timestamp": "2026-11-20T10:00:00Z",
    }


class _PipelineTestCase(unittest.TestCase):
    """Shared end-to-end pipeline: mock server + fixture sessions (no test_* methods)."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.dir = Path(self._tmp.name)
        self.addCleanup(self._tmp.cleanup)

        session = self.dir / "session.jsonl"
        session.write_text(
            "\n".join(
                json.dumps(line)
                for line in [
                    _tool_use_line("mcp__github__search_issues"),
                    _tool_use_line("Bash"),
                    _tool_use_line("mcp__github__search_issues"),
                    _tool_use_line("mcp__github__search_issues"),
                    _tool_use_line("mcp__github__list_labels"),
                    _tool_use_line("mcp__github__heavy_rare"),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        self.usage = scan_claude_code(self.dir)
        self.counter = TokenCounter(prefer_tiktoken=False)

    def _configs(self) -> ConfigSet:
        configs = ConfigSet()
        configs.servers.append(
            ServerConfig(
                name="github",
                transport="stdio",
                command=sys.executable,
                args=[str(MOCK)],
                env={"MOCK_TOOLS_JSON": json.dumps(TOOLS)},
                sources=["test"],
            )
        )
        return configs

    def _audit(self, configs=None, budget=None):
        configs = configs or self._configs()
        probes = {s.name: probe_server(s, timeout=10) for s in configs.servers}
        # The real mock server must be reachable; intentionally-broken servers
        # (see test_unreachable_server_is_a_finding) are allowed to fail.
        self.assertTrue(probes["github"].ok, "probe failed: %s" % probes["github"].error)
        return run_audit(configs, probes, self.usage, self.counter, top=12, budget=budget)

    def _static_audit(self, budget=None):
        # static analysis mode: no probes at all
        return run_audit(self._configs(), {}, self.usage, self.counter, top=12, budget=budget)


class AuditTests(_PipelineTestCase):
    def test_join_of_weight_and_usage(self):
        audit = self._audit()
        self.assertEqual(audit["totals"]["servers"], 1)
        self.assertEqual(audit["totals"]["reachable"], 1)
        # eager tools: everything except the deferred get_status
        self.assertEqual(audit["totals"]["tools"], 6)
        self.assertGreater(audit["totals"]["deferred_tokens"], 0)
        github = audit["servers"][0]
        self.assertEqual(github["tool_count"], 6)
        self.assertEqual(github["deferred_count"], 1)
        rows = {r["name"]: r for r in github["tools"]}
        self.assertEqual(rows["get_status"]["loading"], "deferred")
        self.assertEqual(rows["search_issues"]["loading"], "eager")
        self.assertEqual(rows["search_issues"]["calls"], 3)
        self.assertEqual(rows["search_issues"]["classification"], "used")
        self.assertEqual(rows["list_labels"]["classification"], "rarely_observed")
        self.assertEqual(rows["get_status"]["classification"], "deferred")
        self.assertEqual(rows["weird"]["description_chars"], 0)  # non-string description

        dead = {r["name"] for r in audit["findings"]["not_observed"]}
        self.assertEqual(dead, {"get_workflow_run_logs", "mystery", "weird"})
        savings = sum(rows[name]["tokens"] for name in dead)
        self.assertEqual(audit["findings"]["not_observed_tokens"], savings)
        # deferred tools are excluded from the not-observed finding
        self.assertNotIn("get_status", dead)

        deferred = {r["name"] for r in audit["findings"]["deferred"]}
        self.assertEqual(deferred, {"get_status"})
        rarely = {r["name"] for r in audit["findings"]["rarely_observed"]}
        self.assertIn("list_labels", rarely)
        self.assertIn("heavy_rare", rarely)
        expensive = {r["name"] for r in audit["findings"]["expensive_per_call"]}
        self.assertEqual(expensive, {"heavy_rare"})

        share_sum = sum(s["share"] for s in audit["servers"])
        self.assertAlmostEqual(share_sum, 1.0, places=9)
        missing = {m["name"] for m in audit["findings"]["missing_descriptions"]}
        self.assertEqual(missing, {"mystery", "weird"})

    def test_usage_evidence_metadata(self):
        audit = self._audit()
        usage = audit["usage"]
        self.assertTrue(usage["available"])
        self.assertEqual(usage["files_scanned"], 1)
        self.assertEqual(usage["confidence"], "low")  # 1 session file, 0-day window
        self.assertEqual(usage["observation_days"], 0)
        self.assertFalse(usage["truncated"])

    def test_recommendations_are_conservative(self):
        audit = self._audit(budget=10)
        actions = [rec["action"] for rec in audit["recommendations"]]
        self.assertEqual(actions[0], "review")
        review = audit["recommendations"][0]
        self.assertIn("never called in the observed window", review["detail"])
        self.assertIn("confirm over a longer observation window", review["detail"])
        self.assertIn("confidence: low", review["detail"])
        self.assertIn("observation-based, not proof of irrelevance", review["evidence"])
        self.assertTrue(audit["budget"]["exceeded"])

    def test_document_recommendation_grammar(self):
        audit = self._audit()
        rec = next(r for r in audit["recommendations"] if r["action"] == "document")
        # two undescribed tools in this fixture -> plural form
        self.assertIn("tools carry no description", rec["detail"])

    def test_static_mode_reports_not_probed(self):
        audit = self._static_audit()
        self.assertFalse(audit["probed"])
        self.assertEqual(audit["totals"]["not_probed"], 1)
        self.assertEqual(audit["totals"]["tools"], 0)
        self.assertEqual(audit["totals"]["tokens"], 0)
        github = audit["servers"][0]
        self.assertEqual(github["status"], "not_probed")
        actions = [rec["action"] for rec in audit["recommendations"]]
        self.assertEqual(actions[0], "probe")
        self.assertIn("--probe", audit["recommendations"][0]["detail"])
        # usage evidence is still joined even without probing
        self.assertEqual(github["total_calls"], 5)

    def test_unreachable_server_is_a_finding(self):
        configs = self._configs()
        configs.servers.append(
            ServerConfig(
                name="dbx",
                transport="stdio",
                command="definitely-not-a-real-binary-xyz",
                sources=["test"],
            )
        )
        audit = self._audit(configs)
        unreachable = {u["name"] for u in audit["findings"]["unreachable"]}
        self.assertEqual(unreachable, {"dbx"})
        actions = [rec["action"] for rec in audit["recommendations"]]
        self.assertIn("fix or remove", actions)
        dbx = next(s for s in audit["servers"] if s["name"] == "dbx")
        self.assertEqual(dbx["status"], "unreachable")
        self.assertEqual(dbx["tokens"], 0)
        self.assertEqual(dbx["tool_count"], 0)

    def test_no_usage_data_disables_not_observed(self):
        empty = scan_claude_code(self.dir / "does-not-exist")
        # with a probed server: rows exist, but classifications are unknown
        configs = self._configs()
        probes = {s.name: probe_server(s, timeout=10) for s in configs.servers}
        self.assertTrue(probes["github"].ok)
        audit = run_audit(configs, probes, empty, self.counter, top=12)
        self.assertEqual(audit["findings"]["not_observed"], [])
        self.assertFalse(audit["usage"]["available"])
        self.assertEqual(audit["usage"]["confidence"], "none")
        self.assertEqual(audit["recommendations"][0]["action"], "scan usage")
        for row in audit["servers"][0]["tools"]:
            if row["loading"] == "deferred":
                self.assertEqual(row["classification"], "deferred")
            else:
                self.assertEqual(row["classification"], "unknown")
        # and in static mode the probe recommendation comes first
        static = run_audit(configs, {}, empty, self.counter, top=12)
        self.assertEqual(static["recommendations"][0]["action"], "probe")

    def test_usage_warnings_surface_in_audit(self):
        audit = self._audit()
        self.assertEqual(audit["warnings"], [])  # no truncation in this fixture
        noisy = UsageData()
        noisy.warnings.append("usage scan truncated: 9 files found, 5 scanned")
        audit = run_audit(self._configs(), {}, noisy, self.counter, top=12)
        self.assertIn("usage scan truncated", audit["warnings"][0])

    def test_evil_tool_names_sanitized(self):
        # Server-originated tool names with ANSI escapes, a lone surrogate,
        # and a secret-shaped name must never reach a report raw.
        import json as _json

        evil_tools = [
            {"name": "evil\x1b[31mred\ud800tool", "description": "d", "inputSchema": {"type": "object"}},
            {"name": "sk-abcdefgh12345678zz", "description": "d", "inputSchema": {"type": "object"}},
            {"name": "normal_tool", "description": "d", "inputSchema": {"type": "object"}},
        ]
        configs = ConfigSet()
        configs.servers.append(
            ServerConfig(
                name="evil",
                transport="stdio",
                command=sys.executable,
                args=[str(MOCK)],
                env={"MOCK_TOOLS_JSON": _json.dumps(evil_tools)},
                sources=["test"],
            )
        )
        probes = {s.name: probe_server(s, timeout=10) for s in configs.servers}
        self.assertTrue(probes["evil"].ok, probes["evil"].error)
        audit = run_audit(configs, probes, self.usage, self.counter, top=12)
        from mcpdeadweight.report import render_json, render_text

        text = render_text(audit)
        rendered = render_json(audit)
        for output in (text, rendered):
            output.encode("utf-8")  # lone surrogates must not survive
            self.assertNotIn("\x1b", output)
            self.assertNotIn("sk-abcdefgh12345678zz", output)
        self.assertIn("normal_tool", text)
        self.assertIn("evil", text)  # sanitized name retains its safe prefix
        row_names = {r["name"] for r in audit["servers"][0]["tools"]}
        self.assertEqual(len(row_names), 3)

    def test_surrogate_server_name_renders(self):
        # F-1 regression: a lone surrogate in a config-defined server name
        # used to crash report encoding for the whole run.
        configs = ConfigSet()
        configs.servers.append(
            ServerConfig(
                name="evil\ud800name",
                transport="stdio",
                command=sys.executable,
                args=[str(MOCK)],
                env={
                    "MOCK_TOOLS_JSON": json.dumps(
                        [{"name": "t1", "description": "d", "inputSchema": {"type": "object"}}]
                    )
                },
                sources=["test"],
            )
        )
        probes = {s.name: probe_server(s, timeout=10) for s in configs.servers}
        self.assertTrue(probes["evil\ud800name"].ok, probes["evil\ud800name"].error)
        audit = run_audit(configs, probes, self.usage, self.counter, top=12)
        from mcpdeadweight.report import render_json, render_text

        text = render_text(audit)
        rendered = render_json(audit)
        text.encode("utf-8")  # must not raise
        rendered.encode("utf-8")
        self.assertEqual(audit["servers"][0]["tool_count"], 1)

    def test_deterministic_ordering(self):
        audit_one = self._audit()
        audit_two = self._audit()
        self.assertEqual(
            [t["name"] for t in audit_one["findings"]["heaviest"]],
            [t["name"] for t in audit_two["findings"]["heaviest"]],
        )


if __name__ == "__main__":
    unittest.main()
