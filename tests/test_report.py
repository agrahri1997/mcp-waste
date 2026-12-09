"""Tests for the three report renderers (text, markdown, json) — parity included."""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from mcpdeadweight.report import render_json, render_markdown, render_text  # noqa: E402
from test_audit import _PipelineTestCase  # noqa: E402  (reuse the full pipeline)


class ReportTests(_PipelineTestCase):
    """Run the same pipeline, then render."""

    def test_text_report(self):
        audit = self._audit()
        text = render_text(audit)
        self.assertIn("Per-server weight", text)
        self.assertIn("github", text)
        self.assertIn("Heaviest tool definitions", text)
        self.assertIn("Not observed — available but not called", text)
        self.assertIn("confidence: low", text)
        self.assertIn("Observation-based evidence only", text)
        self.assertIn("get_workflow_run_logs", text)
        self.assertIn("TOTAL:", text)
        self.assertIn("Recommendations", text)
        self.assertIn("confirm over a longer observation window", text)

    def test_text_report_deferred_section(self):
        audit = self._audit()
        text = render_text(audit)
        self.assertIn("Deferred tools", text)
        self.assertIn("get_status", text)
        self.assertIn("not paid until fetched", text)

    def test_text_report_without_usage(self):
        audit = self._audit()
        audit["usage"]["available"] = False
        audit["findings"]["not_observed"] = []
        text = render_text(audit)
        self.assertNotIn("Not observed", text)
        self.assertIn("none scanned", text)

    def test_markdown_report_has_full_parity(self):
        audit = self._audit(budget=10)
        markdown = render_markdown(audit)
        for section in [
            "## Per-server weight",
            "## Heaviest tool definitions",
            "## Deferred tools",
            "## Not observed",
            "## Rarely observed",
            "## Expensive per call",
            "## Tools without a description",
            "## Recommendations",
        ]:
            self.assertIn(section, markdown)
        self.assertIn("| server | tools | tokens | share | calls |", markdown)
        self.assertIn("`github.get_workflow_run_logs`", markdown)
        self.assertIn("**EXCEEDED by", markdown)  # budget verdict rendered
        self.assertIn("confidence", markdown)

    def test_markdown_escapes_untrusted_cells(self):
        audit = self._audit()
        audit["servers"][0]["tools"][0]["name"] = "evil|injection"
        markdown = render_markdown(audit)
        self.assertIn("evil\\|injection", markdown)
        self.assertNotIn("evil|injection`", markdown.replace("evil\\|injection", ""))

    def test_static_mode_rendering(self):
        audit = self._static_audit()
        text = render_text(audit)
        self.assertIn("Not probed (static analysis only — pass --probe to measure)", text)
        self.assertIn("tools: 0", text)
        # usage-side call counts are known even without probing
        self.assertIn("%5s" % "5", text)
        markdown = render_markdown(audit)
        self.assertIn("pass `--probe` to measure", markdown)

    def test_json_report_round_trips(self):
        audit = self._audit()
        rendered = render_json(audit)
        parsed = json.loads(rendered)
        self.assertEqual(parsed, audit)

    def test_json_is_stable_across_renders(self):
        # elapsed_ms is the one legitimately volatile field; drop it before
        # comparing two runs of the same pipeline.
        def stable(audit):
            for server in audit["servers"]:
                server["elapsed_ms"] = None
            return render_json(audit)

        self.assertEqual(stable(self._audit()), stable(self._audit()))


if __name__ == "__main__":
    unittest.main()
