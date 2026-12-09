"""Tests for token counting: payload serialization, heuristic, and tiktoken mode."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "tests"))
sys.path.insert(0, str(REPO / "scripts"))

from mcpdeadweight._demo_server import TOOLS  # noqa: E402
from mcpdeadweight.tokens import (  # noqa: E402
    TokenCounter,
    heuristic_tokens,
    tool_payload,
)

try:
    import tiktoken  # noqa: F401

    HAVE_TIKTOKEN = True
except ImportError:
    HAVE_TIKTOKEN = False


class PayloadTests(unittest.TestCase):
    def test_exact_serialization(self):
        tool = {
            "name": "echo",
            "description": "Echo the input.",
            "inputSchema": {"type": "object", "properties": {"x": {"type": "string"}}},
        }
        self.assertEqual(
            tool_payload(tool),
            '{"name":"echo","description":"Echo the input.",'
            '"input_schema":{"type":"object","properties":{"x":{"type":"string"}}}}',
        )

    def test_missing_fields_become_defaults(self):
        self.assertEqual(tool_payload({"name": "bare"}), '{"name":"bare","description":"","input_schema":{}}')

    def test_output_schema_and_annotations_not_counted(self):
        base = {"name": "t", "description": "d", "inputSchema": {"type": "object"}}
        extended = dict(base)
        extended["outputSchema"] = {"type": "object", "properties": {"big": {"type": "string"}}}
        extended["annotations"] = {"readOnlyHint": True, "title": "A very long title that would cost tokens"}
        self.assertEqual(tool_payload(base), tool_payload(extended))


class HeuristicTests(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(heuristic_tokens(""), 0)

    def test_known_values(self):
        # 8 alnum chars x 0.19 = 1.52 -> 2, no symbols
        self.assertEqual(heuristic_tokens("abcdefgh"), 2)
        # 10 alnum chars x 0.19 = 1.9 -> 2
        self.assertEqual(heuristic_tokens("abcdefghij"), 2)
        # 3 alnum + 2 symbols = 0.57 + 0.66 = 1.23 -> 1
        self.assertEqual(heuristic_tokens("a-b-c"), 1)
        # 2 symbols x 0.33 = 0.66 -> 1
        self.assertEqual(heuristic_tokens("{}"), 1)

    def test_monotonic_in_length(self):
        base = "search_issues_in_repository_for_query_strings_and_labels"
        self.assertGreater(heuristic_tokens(base + " extra words here"), heuristic_tokens(base))

    def test_never_zero_for_nonempty(self):
        self.assertGreaterEqual(heuristic_tokens("!!!"), 1)


class CounterTests(unittest.TestCase):
    def test_heuristic_mode(self):
        counter = TokenCounter(prefer_tiktoken=False)
        self.assertEqual(counter.mode, "heuristic")
        self.assertEqual(counter.count("abcdefgh"), heuristic_tokens("abcdefgh"))
        self.assertIn("calibrated", counter.mode_label())

    @unittest.skipUnless(HAVE_TIKTOKEN, "tiktoken not installed")
    def test_tiktoken_mode_matches_tiktoken(self):
        counter = TokenCounter(encoding="o200k_base")
        self.assertEqual(counter.mode, "tiktoken")
        self.assertIn("not a Claude tokenizer", counter.mode_label())
        text = "a tool definition with some punctuation: {\"x\": 1}"
        self.assertEqual(counter.count(text), len(tiktoken.get_encoding("o200k_base").encode(text)))

    @unittest.skipUnless(HAVE_TIKTOKEN, "tiktoken not installed")
    def test_heuristic_within_tolerance_on_calibration_corpus(self):
        """The README's accuracy claim, enforced on the calibration corpus
        (sample size and distribution reported by scripts/calibrate.py)."""
        import calibrate

        exact = TokenCounter(encoding="o200k_base")
        corpus = calibrate.corpus()
        self.assertGreaterEqual(len(corpus), 30)  # the claim is about THIS corpus
        for label, text in corpus:
            target = exact.count(text)
            estimate = heuristic_tokens(text)
            error = abs(estimate - target) / target
            self.assertLessEqual(
                error,
                calibrate.TOLERANCE,
                "heuristic off by %.1f%% on %s (est %d vs %d)"
                % (error * 100, label, estimate, target),
            )

    @unittest.skipUnless(HAVE_TIKTOKEN, "tiktoken not installed")
    def test_heuristic_within_25pct_on_tool_payloads(self):
        exact = TokenCounter(encoding="o200k_base")
        for tool in TOOLS:
            payload = tool_payload(tool)
            target = exact.count(payload)
            estimate = heuristic_tokens(payload)
            error = abs(estimate - target) / target
            self.assertLessEqual(
                error,
                0.25,
                "heuristic off by %.1f%% on %s (est %d vs exact %d)"
                % (error * 100, tool["name"], estimate, target),
            )


if __name__ == "__main__":
    unittest.main()
