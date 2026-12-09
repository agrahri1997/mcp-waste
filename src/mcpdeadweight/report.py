"""Renderers for the audit dict: text (CI-friendly), markdown, and JSON.

All three renderers display the same findings: every section present in one
format is present in the others (ARCH-4 remediation). Untrusted strings
(server/tool names, error text) are escaped for markdown table cells.
"""

from __future__ import annotations

import json
from typing import Any, Dict, List

from .client import ERROR_SNIPPET


def _fmt(number: int) -> str:
    return "{:,}".format(number)


def _pct(share: float) -> str:
    return "%.1f%%" % (share * 100.0)


def _md_cell(text: str) -> str:
    """Escape untrusted text for a markdown table cell."""
    return str(text).replace("|", "\\|").replace("\n", " ")


def render_json(audit: Dict[str, Any]) -> str:
    return json.dumps(audit, indent=2, ensure_ascii=False, sort_keys=False) + "\n"


def _usage_note(usage: Dict[str, Any]) -> str:
    if not usage["available"]:
        return "usage: none scanned (pass --sessions PATH to add usage evidence)"
    window = ""
    if usage["first_ts"] and usage["last_ts"]:
        window = " (%s..%s)" % (usage["first_ts"][:10], usage["last_ts"][:10])
    return (
        "usage: %d session file(s) scanned%s, %d MCP tool calls, %d non-MCP; "
        "observation window %s day(s), confidence: %s"
        % (
            usage["files_scanned"],
            window,
            usage["total_mcp_calls"],
            usage["non_mcp_calls"],
            usage["observation_days"] if usage["observation_days"] is not None else "unknown",
            usage["confidence"],
        )
    )


def _window_summary(usage: Dict[str, Any]) -> str:
    if usage["first_ts"] and usage["last_ts"]:
        return "%s..%s" % (usage["first_ts"][:10], usage["last_ts"][:10])
    return "dates unknown"


def render_text(audit: Dict[str, Any]) -> str:
    lines: List[str] = []
    totals = audit["totals"]
    usage = audit["usage"]
    findings = audit["findings"]

    lines.append("mcp-waste %s — MCP context weight audit" % audit["version"])
    lines.append("=" * 60)
    probed_part = "%d measured, %d unreachable" % (totals["reachable"], totals["unreachable"])
    if totals["not_probed"]:
        probed_part += ", %d not probed — pass --probe to measure" % totals["not_probed"]
    lines.append(
        "servers: %d configured (%s)    tools: %d    token counter: %s"
        % (totals["servers"], probed_part, totals["tools"], audit["counter_mode"])
    )
    lines.append(_usage_note(usage))
    lines.append("")

    lines.append("Per-server weight (paid on EVERY request when your client eagerly loads tools)")
    lines.append("  %-28s %9s %9s %7s %7s" % ("server", "tools", "tokens", "share", "calls"))
    for server in sorted(audit["servers"], key=lambda s: (-s["tokens"], s["name"])):
        if server["status"] == "not_probed":
            # usage-side call counts are still known in static mode
            tools, tokens, share = "-", "-", "-"
            calls = _fmt(server["total_calls"])
        else:
            tools = "%d (+%d)" % (server["tool_count"], server["deferred_count"]) if server["deferred_count"] else str(server["tool_count"])
            tokens = _fmt(server["tokens"])
            share = _pct(server["share"])
            calls = _fmt(server["total_calls"])
        lines.append(
            "  %-28s %9s %9s %7s %7s"
            % (server["name"][:28], tools, tokens, share, calls)
        )
    lines.append("")

    not_probed = [s for s in audit["servers"] if s["status"] == "not_probed"]
    if not_probed:
        lines.append("Not probed (static analysis only — pass --probe to measure)")
        for server in not_probed:
            lines.append("  %-28s %s" % (server["name"][:28], ", ".join(server["sources"][:2])))
        lines.append("")

    if findings["heaviest"]:
        lines.append("Heaviest tool definitions (eagerly loaded)")
        lines.append("  %9s %7s  %s" % ("tokens", "calls", "server.tool"))
        for row in findings["heaviest"]:
            lines.append(
                "  %9s %7d  %s.%s"
                % (_fmt(row["tokens"]), row["calls"], row["server"], row["name"])
            )
        lines.append("")

    if findings["deferred"]:
        lines.append(
            "Deferred tools (annotations.defer_loading — not paid until fetched by supporting clients)"
        )
        lines.append("  %9s  %s" % ("tokens", "server.tool"))
        for row in findings["deferred"]:
            lines.append("  %9s  %s.%s" % (_fmt(row["tokens"]), row["server"], row["name"]))
        lines.append("")

    not_observed = findings["not_observed"]
    if usage["available"] and not_observed:
        lines.append(
            "Not observed — available but not called in the observed window (confidence: %s)"
            % usage["confidence"]
        )
        lines.append(
            "  Observation-based evidence only — a tool may be legitimately rare."
        )
        lines.append("  %9s  %s" % ("tokens", "server.tool"))
        for row in not_observed:
            lines.append("  %9s  %s.%s" % (_fmt(row["tokens"]), row["server"], row["name"]))
        lines.append(
            "  -> if your client eagerly loads all tools, pruning %d tool(s) could save ~%s tokens per request"
            % (len(not_observed), _fmt(findings["not_observed_tokens"]))
        )
        lines.append("")

    if findings["rarely_observed"]:
        lines.append("Rarely observed (1-2 calls in the observed window)")
        lines.append("  %9s %7s  %s" % ("tokens", "calls", "server.tool"))
        for row in findings["rarely_observed"]:
            lines.append(
                "  %9s %7d  %s.%s"
                % (_fmt(row["tokens"]), row["calls"], row["server"], row["name"])
            )
        lines.append("")

    if findings["expensive_per_call"]:
        lines.append("Expensive per call (heavy definitions, barely used)")
        lines.append("  %9s %7s %12s  %s" % ("tokens", "calls", "tok/call", "server.tool"))
        for row in findings["expensive_per_call"]:
            lines.append(
                "  %9s %7d %12s  %s.%s"
                % (
                    _fmt(row["tokens"]),
                    row["calls"],
                    "%.0f" % (row["tokens"] / max(row["calls"], 1)),
                    row["server"],
                    row["name"],
                )
            )
        lines.append("")

    if findings["unreachable"]:
        lines.append("Unreachable servers")
        for server in findings["unreachable"]:
            lines.append(
                "  %-28s %s" % (server["name"][:28], (server["error"] or "")[:ERROR_SNIPPET])
            )
        lines.append("")

    others: List[str] = []
    if findings["duplicates"]:
        others.append(
            "duplicate tool names: "
            + ", ".join(
                "%s (%s)" % (d["name"], ", ".join(d["servers"])) for d in findings["duplicates"][:6]
            )
        )
    if findings["missing_descriptions"]:
        others.append(
            "tools without a description: %d (%s)"
            % (
                len(findings["missing_descriptions"]),
                ", ".join("%s.%s" % (m["server"], m["name"]) for m in findings["missing_descriptions"][:4]),
            )
        )
    if others:
        lines.append("Other findings")
        for other in others:
            lines.append("  - %s" % other)
        lines.append("")

    if audit.get("warnings"):
        lines.append("Warnings")
        for warning in audit["warnings"]:
            lines.append("  - %s" % warning)
        lines.append("")

    lines.append(
        "TOTAL: %s tokens per request (measured tool definitions, eagerly loaded)"
        % _fmt(totals["tokens"])
    )
    if totals["tokens"]:
        lines.append("  x100 requests   = %s input tokens" % _fmt(totals["tokens"] * 100))
        lines.append("  x1,000 requests = %s input tokens" % _fmt(totals["tokens"] * 1000))
    if totals["deferred_tokens"]:
        lines.append(
            "  + %s tokens parked in %d deferred tool(s) (not paid until fetched)"
            % (
                _fmt(totals["deferred_tokens"]),
                sum(s["deferred_count"] for s in audit["servers"]),
            )
        )
    budget = audit.get("budget")
    if budget:
        if budget["exceeded"]:
            lines.append(
                "BUDGET: %s tokens — EXCEEDED by %s"
                % (_fmt(budget["tokens"]), _fmt(budget["over_by"]))
            )
        else:
            lines.append(
                "BUDGET: %s tokens — OK (measured %s)"
                % (_fmt(budget["tokens"]), _fmt(budget["measured"]))
            )

    recommendations = audit.get("recommendations", [])
    if recommendations:
        lines.append("")
        lines.append("Recommendations")
        for rec in recommendations:
            lines.append("  %d. [%s] %s" % (rec["rank"], rec["action"], rec["detail"]))
            lines.append("     evidence: %s" % rec["evidence"])
    return "\n".join(lines) + "\n"


def render_markdown(audit: Dict[str, Any]) -> str:
    lines: List[str] = []
    totals = audit["totals"]
    usage = audit["usage"]
    findings = audit["findings"]

    lines.append("# MCP context weight audit (mcp-waste %s)" % audit["version"])
    lines.append("")
    probed_part = "**%d** measured, **%d** unreachable" % (totals["reachable"], totals["unreachable"])
    if totals["not_probed"]:
        probed_part += ", **%d** not probed (pass `--probe` to measure)" % totals["not_probed"]
    lines.append("**%d** servers configured (%s), **%d** eagerly loaded tools, **%s tokens** per request." % (
        totals["servers"], probed_part, totals["tools"], _fmt(totals["tokens"]),
    ))
    lines.append("")
    lines.append("Counter: %s. %s." % (audit["counter_mode"], _md_cell(audit["counter_label"])))
    lines.append("")

    lines.append("## Per-server weight")
    lines.append("")
    lines.append("| server | tools | tokens | share | calls |")
    lines.append("|---|---:|---:|---:|---:|")
    for server in sorted(audit["servers"], key=lambda s: (-s["tokens"], s["name"])):
        if server["status"] == "not_probed":
            # usage-side call counts are still known in static mode
            lines.append(
                "| `%s` | — | — | — | %s |" % (_md_cell(server["name"]), _fmt(server["total_calls"]))
            )
            continue
        tools = "%d (+%d)" % (server["tool_count"], server["deferred_count"]) if server["deferred_count"] else str(server["tool_count"])
        lines.append(
            "| `%s` | %s | %s | %s | %s |"
            % (
                _md_cell(server["name"]),
                tools,
                _fmt(server["tokens"]),
                _pct(server["share"]),
                _fmt(server["total_calls"]),
            )
        )
    lines.append("")

    not_probed = [s for s in audit["servers"] if s["status"] == "not_probed"]
    if not_probed:
        lines.append("## Not probed (static analysis only — pass `--probe` to measure)")
        lines.append("")
        for server in not_probed:
            lines.append("- `%s` — %s" % (_md_cell(server["name"]), _md_cell(", ".join(server["sources"][:2]))))
        lines.append("")

    if findings["heaviest"]:
        lines.append("## Heaviest tool definitions (eagerly loaded)")
        lines.append("")
        lines.append("| tokens | calls | server.tool |")
        lines.append("|---:|---:|---|")
        for row in findings["heaviest"]:
            lines.append(
                "| %s | %d | `%s.%s` |" % (_fmt(row["tokens"]), row["calls"], _md_cell(row["server"]), _md_cell(row["name"]))
            )
        lines.append("")

    if findings["deferred"]:
        lines.append("## Deferred tools (`annotations.defer_loading` — not paid until fetched)")
        lines.append("")
        lines.append("| tokens | server.tool |")
        lines.append("|---:|---|")
        for row in findings["deferred"]:
            lines.append("| %s | `%s.%s` |" % (_fmt(row["tokens"]), _md_cell(row["server"]), _md_cell(row["name"])))
        lines.append("")

    not_observed = findings["not_observed"]
    if usage["available"] and not_observed:
        lines.append("## Not observed — available but not called")
        lines.append("")
        lines.append(
            "Observed window: %d session file(s) scanned (%s), confidence: **%s**. "
            "Observation-based evidence only — a tool may be legitimately rare."
            % (usage["files_scanned"], _window_summary(usage), usage["confidence"])
        )
        lines.append("")
        lines.append("| tokens | server.tool |")
        lines.append("|---:|---|")
        for row in not_observed:
            lines.append("| %s | `%s.%s` |" % (_fmt(row["tokens"]), _md_cell(row["server"]), _md_cell(row["name"])))
        lines.append("")
        lines.append(
            "If your client eagerly loads all tools, pruning these %d tool(s) could save "
            "**~%s tokens per request** — confirm over a longer observation window first."
            % (len(not_observed), _fmt(findings["not_observed_tokens"]))
        )
        lines.append("")

    if findings["rarely_observed"]:
        lines.append("## Rarely observed (1-2 calls)")
        lines.append("")
        lines.append("| tokens | calls | server.tool |")
        lines.append("|---:|---:|---|")
        for row in findings["rarely_observed"]:
            lines.append(
                "| %s | %d | `%s.%s` |" % (_fmt(row["tokens"]), row["calls"], _md_cell(row["server"]), _md_cell(row["name"]))
            )
        lines.append("")

    if findings["expensive_per_call"]:
        lines.append("## Expensive per call (heavy, barely used)")
        lines.append("")
        lines.append("| tokens | calls | tokens/call | server.tool |")
        lines.append("|---:|---:|---:|---|")
        for row in findings["expensive_per_call"]:
            lines.append(
                "| %s | %d | %.0f | `%s.%s` |"
                % (
                    _fmt(row["tokens"]),
                    row["calls"],
                    row["tokens"] / max(row["calls"], 1),
                    _md_cell(row["server"]),
                    _md_cell(row["name"]),
                )
            )
        lines.append("")

    if findings["unreachable"]:
        lines.append("## Unreachable servers")
        lines.append("")
        for server in findings["unreachable"]:
            lines.append(
                "- `%s` — %s" % (_md_cell(server["name"]), _md_cell((server["error"] or "")[:ERROR_SNIPPET]))
            )
        lines.append("")

    if findings["duplicates"]:
        lines.append("## Duplicate tool names")
        lines.append("")
        for duplicate in findings["duplicates"]:
            lines.append(
                "- `%s` exposed by: %s"
                % (_md_cell(duplicate["name"]), _md_cell(", ".join(duplicate["servers"])))
            )
        lines.append("")

    if findings["missing_descriptions"]:
        lines.append("## Tools without a description")
        lines.append("")
        for missing in findings["missing_descriptions"]:
            lines.append("- `%s.%s`" % (_md_cell(missing["server"]), _md_cell(missing["name"])))
        lines.append("")

    if audit.get("warnings"):
        lines.append("## Warnings")
        lines.append("")
        for warning in audit["warnings"]:
            lines.append("- %s" % _md_cell(warning))
        lines.append("")

    lines.append("---")
    lines.append(
        "Total: **%s tokens per request** — x100 requests = %s input tokens."
        % (_fmt(totals["tokens"]), _fmt(totals["tokens"] * 100))
    )
    if totals["deferred_tokens"]:
        lines.append(
            "Plus %s tokens parked in deferred tools (not paid until fetched)."
            % _fmt(totals["deferred_tokens"])
        )
    budget = audit.get("budget")
    if budget:
        if budget["exceeded"]:
            lines.append(
                "Budget: %s tokens — **EXCEEDED by %s**."
                % (_fmt(budget["tokens"]), _fmt(budget["over_by"]))
            )
        else:
            lines.append("Budget: %s tokens — OK (measured %s)." % (_fmt(budget["tokens"]), _fmt(budget["measured"])))
    lines.append("")

    recommendations = audit.get("recommendations", [])
    if recommendations:
        lines.append("## Recommendations")
        lines.append("")
        for rec in recommendations:
            lines.append("%d. **%s** — %s" % (rec["rank"], rec["action"], _md_cell(rec["detail"])))
            lines.append("   - evidence: %s" % _md_cell(rec["evidence"]))
        lines.append("")
    return "\n".join(lines) + "\n"
