#!/usr/bin/env python3
"""Calibrate and validate the dependency-free token heuristic.

Usage:
    python scripts/calibrate.py            # fit coefficients, print stats
    python scripts/calibrate.py --check    # report the CURRENT constants'
                                           # error distribution

Methodology (reproducible — this script IS the documentation):

1. Build a deterministic corpus of tool-definition payloads: every
   combination of 5 description lengths x 5 schema shapes x 2 name styles,
   plus the bundled demo tools and adversarial shapes (compact JSON, long
   prose, CJK). Sample size is printed with every result.
2. The heuristic models token count as ``RUN_COST * alnum_chars +
   SYMBOL_COST * symbol_chars`` (constants live in ``tokens.py``).
3. Fit those two coefficients against tiktoken (o200k_base) by grid search,
   minimizing mean absolute percentage error.
4. ``--check`` reports the error distribution of the SHIPPED constants:
   mean, median, p90, worst case, and the count beyond TOLERANCE.

The tolerance below is enforced by the test suite
(tests/test_tokens.py::test_heuristic_within_tolerance_on_calibration_corpus),
so the README's accuracy claim is machine-checked, not hand-waved.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "src"))

from mcpdeadweight._demo_server import TOOLS as DEMO_TOOLS  # noqa: E402
from mcpdeadweight.tokens import RUN_COST, SYMBOL_COST, heuristic_tokens, tool_payload  # noqa: E402

#: Per-payload error the test suite enforces against the corpus below.
TOLERANCE = 0.20

_ALNUM = re.compile(r"[A-Za-z0-9]+")

_SHORT_DESC = "Search issues."
_MEDIUM_DESC = (
    "Search issues and pull requests with full-text matching and filtering "
    "by state, author, and label. Returns paginated results with numbers, "
    "titles, states, and labels."
)
_LONG_DESC = (
    "Search issues and pull requests across one repository or an entire "
    "organization. Supports full-text search, filtering by state, author, "
    "assignee, label, and date ranges, and returns paginated results with "
    "issue numbers, titles, states, authors, labels, and links. Use this "
    "tool whenever the user mentions bugs, tickets, issues, PRs, or wants "
    "to find work items by any criterion. Prefer it over listing labels or "
    "reading workflow logs unless the user asks for those specifically. "
    "All filtering parameters are optional except the query itself, and the "
    "result set is capped by the per-page limit with a cursor for paging."
)
_VERBOSE_DESC = (
    "Generate a comprehensive, deeply structured compliance report covering "
    "repository activity, review throughput, CI reliability, and release "
    "cadence, with per-team and per-repository breakdowns, historical trend "
    "lines, anomaly highlights, and exportable attachments formatted for "
    "both human review and machine consumption downstream of the audit "
    "pipeline. The report aggregates data from multiple internal sources, "
    "normalizes units and timestamps, and annotates every section with the "
    "query window, the underlying data freshness, and any caveats about "
    "partial coverage. Use this whenever the user asks for a summary, a "
    "digest, a compliance export, or a weekly status rollup, and prefer it "
    "over issuing several narrower queries, because it guarantees a "
    "consistent snapshot across all sections."
)

_PROPSETS = [
    {},
    {"query": {"type": "string", "description": "Full-text query"}},
    {
        "query": {"type": "string"},
        "repository": {"type": "string"},
        "state": {"type": "string", "enum": ["open", "closed", "all"]},
        "per_page": {"type": "integer", "minimum": 1, "maximum": 100},
    },
    {
        "repository": {"type": "string"},
        "title": {"type": "string"},
        "body": {"type": "string"},
        "labels": {"type": "array", "items": {"type": "string"}},
        "assignees": {"type": "array", "items": {"type": "string"}},
        "milestone": {"type": "string"},
        "state": {"type": "string", "enum": ["open", "closed"]},
        "draft": {"type": "boolean"},
        "priority": {"type": "integer", "minimum": 1, "maximum": 5},
    },
    {
        "a_query": {"type": "string"},
        "b_repository": {"type": "string"},
        "c_state": {"type": "string", "enum": ["open", "closed", "all"]},
        "d_author": {"type": "string"},
        "e_assignee": {"type": "string"},
        "f_labels": {"type": "array", "items": {"type": "string"}},
        "g_sort": {"type": "string", "enum": ["created", "updated", "comments"]},
        "h_order": {"type": "string", "enum": ["asc", "desc"]},
        "i_per_page": {"type": "integer"},
        "j_page": {"type": "integer"},
        "k_since": {"type": "string"},
        "l_until": {"type": "string"},
        "m_milestone": {"type": "string"},
        "n_project": {"type": "string"},
        "o_draft": {"type": "boolean"},
        "p_priority": {"type": "integer"},
        "q_include_attachments": {"type": "boolean"},
        "r_include_trends": {"type": "boolean"},
        "s_format": {"type": "string", "enum": ["text", "json", "markdown", "csv"]},
        "t_locale": {"type": "string"},
    },
]

_NAMES = ["get_issue", "get_workflow_run_logs_for_repository_scope_summary"]


def _make_tool(name: str, description: str, props: dict) -> dict:
    schema = {"type": "object", "properties": props}
    if props:
        schema["required"] = [sorted(props.keys())[0]]
    return {"name": name, "description": description, "inputSchema": schema}


def corpus():
    """Deterministic corpus of tool-definition payloads: (label, payload) pairs."""
    entries = []
    descs = [
        ("", "empty-desc"),
        (_SHORT_DESC, "short-desc"),
        (_MEDIUM_DESC, "medium-desc"),
        (_LONG_DESC, "long-desc"),
        (_VERBOSE_DESC, "verbose-desc"),
    ]
    for desc, desc_label in descs:
        for index, props in enumerate(_PROPSETS):
            for name in _NAMES:
                label = "gen:%s/props%d/%s" % (desc_label, index, name)
                entries.append((label, tool_payload(_make_tool(name, desc, props))))
    for tool in DEMO_TOOLS:
        entries.append(("demo:" + tool["name"], tool_payload(tool)))
    entries.append(
        (
            "adversarial:compact",
            tool_payload({"name": "t", "description": "a", "inputSchema": {"type": "object", "properties": {"a": {"type": "string"}}}}),
        )
    )
    entries.append(
        (
            "adversarial:unicode",
            tool_payload({"name": "unicode_tool", "description": "转换仓库日志并发送摘要到团队频道。", "inputSchema": {"type": "object"}}),
        )
    )
    entries.append(("adversarial:prose", _VERBOSE_DESC))
    return entries


def _components(text: str):
    alnum = sum(m.end() - m.start() for m in _ALNUM.finditer(text))
    non_space = len(re.sub(r"\s+", "", text))
    return alnum, max(non_space - alnum, 0)


def _percentile(sorted_errors, fraction):
    index = min(int(len(sorted_errors) * fraction), len(sorted_errors) - 1)
    return sorted_errors[index]


def _evaluate(corpus_entries, targets, run_cost, symbol_cost):
    errors = []
    for (_, text), target in zip(corpus_entries, targets):
        alnum, symbols = _components(text)
        estimate = run_cost * alnum + symbol_cost * symbols
        errors.append(abs(estimate - target) / target)
    return errors


def _targets(corpus_entries):
    import tiktoken

    enc = tiktoken.get_encoding("o200k_base")
    return [len(enc.encode(text)) for _, text in corpus_entries]


def fit():
    entries = corpus()
    targets = _targets(entries)
    best = None
    for run_x100 in range(15, 36):
        for symbol_x100 in range(15, 71):
            errors = _evaluate(entries, targets, run_x100 / 100.0, symbol_x100 / 100.0)
            score = sum(errors) / len(errors) + max(errors)
            if best is None or score < best[0]:
                best = (score, run_x100 / 100.0, symbol_x100 / 100.0)
    _, run_cost, symbol_cost = best
    errors = _evaluate(entries, targets, run_cost, symbol_cost)
    print("corpus size: %d payloads" % len(entries))
    print("best fit: RUN_COST=%.2f SYMBOL_COST=%.2f" % (run_cost, symbol_cost))
    print(
        "  mean=%.1f%% median=%.1f%% p90=%.1f%% worst=%.1f%%"
        % (
            100 * sum(errors) / len(errors),
            100 * _percentile(sorted(errors), 0.5),
            100 * _percentile(sorted(errors), 0.9),
            100 * max(errors),
        )
    )


def check():
    entries = corpus()
    targets = _targets(entries)
    errors = []
    worst_label, worst_error = None, -1.0
    for (label, text), target in zip(entries, targets):
        estimate = heuristic_tokens(text)
        error = abs(estimate - target) / target
        errors.append(error)
        if error > worst_error:
            worst_label, worst_error = label, error
    over = sum(1 for e in errors if e > TOLERANCE)
    print("corpus size: %d payloads (deterministic, scripts/calibrate.py)" % len(entries))
    print("shipped constants: RUN_COST=%.2f SYMBOL_COST=%.2f" % (RUN_COST, SYMBOL_COST))
    print(
        "  mean=%.1f%% median=%.1f%% p90=%.1f%% worst=%.1f%% (%s)"
        % (
            100 * sum(errors) / len(errors),
            100 * _percentile(sorted(errors), 0.5),
            100 * _percentile(sorted(errors), 0.9),
            100 * max(errors),
            worst_label,
        )
    )
    print("  payloads beyond %.0f%% tolerance: %d/%d" % (100 * TOLERANCE, over, len(entries)))
    if over:
        print("  FAIL: the shipped constants exceed the suite tolerance")
        return 1
    print("  OK: all payloads within the %.0f%% suite tolerance" % (100 * TOLERANCE))
    return 0


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="only report current error")
    args = parser.parse_args()
    if args.check:
        sys.exit(check())
    fit()
