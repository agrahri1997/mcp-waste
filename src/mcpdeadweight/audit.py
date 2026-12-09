"""Join config, probe, and usage data into the audit report structure.

The audit dict produced here is the single source of truth for all three
renderers (text, markdown, json) — every number displayed in a report is
computed exactly once, here, and all orderings are deterministic.

Usage evidence is interpreted CONSERVATIVELY: a tool not observed during the
available observation window is reported as *not observed*, never as
"unnecessary". Each audit carries the observation window, a confidence level,
and any sampling truncation warnings, and recommendations never suggest
removal on non-observation alone.

Tool loading: tools whose ``annotations.defer_loading`` is ``true`` are
classified as *deferred* — clients that support deferred loading do not send
their definitions on every request, so deferred tokens are excluded from the
per-request total and reported separately. For clients without deferral
support everything is eagerly loaded; see KNOWN_LIMITATIONS.md.
"""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Tuple

from . import __version__
from .client import ERROR_SNIPPET, ProbeResult, sanitize_untrusted
from .configs import ConfigSet
from .tokens import TokenCounter, tool_payload
from .usage import UsageData

# --- Findings tuning (named so future maintainers can find the knobs) ------
EXPENSIVE_MIN_TOKENS = 200      # minimum eager tokens for 'expensive per call'
EXPENSIVE_MAX_CALLS = 2         # maximum observed calls for 'expensive per call'
EXPENSIVE_LIMIT = 5             # rows kept in 'expensive per call'
RARELY_LIMIT = 10               # rows kept in 'rarely observed'
USED_MIN_CALLS = 3              # observed calls needed to classify as 'used'
NAME_TRUNC = 200                # display cap for tool/server names
MAX_TOOL_PAYLOAD_CHARS = 1_048_576  # counting cap for pathological payloads


def _fmt(number: int) -> str:
    return "{:,}".format(number)


def _parse_iso(value: Optional[str]) -> Optional[datetime]:
    if not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    return parsed.replace(tzinfo=timezone.utc) if parsed.tzinfo is None else parsed


def _observation_days(first_ts: Optional[str], last_ts: Optional[str]) -> Optional[int]:
    first, last = _parse_iso(first_ts), _parse_iso(last_ts)
    if first is None or last is None or last < first:
        return None
    return (last - first).days


def _usage_confidence(usage: UsageData, observation_days: Optional[int]) -> str:
    """How much to trust 'not observed' evidence. Conservative by design."""
    if not usage.available:
        return "none"
    if usage.files_with_mcp_calls >= 5 and observation_days is not None and observation_days >= 14:
        return "good"
    if usage.files_with_mcp_calls >= 2 and (observation_days is None or observation_days >= 7):
        return "moderate"
    return "low"


def _tool_row(server: str, tool: Dict[str, Any], counter: TokenCounter) -> Optional[Dict[str, Any]]:
    name = tool.get("name")
    if not isinstance(name, str) or not name:
        return None
    # Tool names are server-originated untrusted text: sanitize (ANSI
    # escapes, lone surrogates, secret-shaped names) before anything renders.
    name = sanitize_untrusted(name, NAME_TRUNC)
    if not name:
        return None
    payload = tool_payload(tool)
    oversized = len(payload) > MAX_TOOL_PAYLOAD_CHARS
    # Hostile payloads may contain lone surrogates: make counting safe.
    count_payload = (payload[:MAX_TOOL_PAYLOAD_CHARS] if oversized else payload)
    count_payload = count_payload.encode("utf-8", "replace").decode("utf-8")
    description = tool.get("description")
    input_schema = tool.get("inputSchema")
    properties = None
    if isinstance(input_schema, dict) and isinstance(input_schema.get("properties"), dict):
        properties = input_schema["properties"]
    annotations = tool.get("annotations")
    loading = (
        "deferred"
        if isinstance(annotations, dict) and annotations.get("defer_loading") is True
        else "eager"
    )
    return {
        "server": server,
        "name": name,
        "loading": loading,
        "tokens": counter.count(count_payload),
        "bytes": len(payload.encode("utf-8", "replace")),
        "description_chars": len(description) if isinstance(description, str) else 0,
        "properties": len(properties) if properties is not None else 0,
        "calls": 0,
        "used": False,
        "classification": "unknown",
        "oversized": oversized,
    }


def _classify(row: Dict[str, Any], usage_available: bool) -> None:
    if row["loading"] == "deferred":
        # Deferred tools cost nothing per request until fetched; 'not observed'
        # would be misleading for them.
        row["classification"] = "deferred"
    elif not usage_available:
        row["classification"] = "unknown"
    elif row["calls"] >= USED_MIN_CALLS:
        row["classification"] = "used"
    elif row["calls"] >= 1:
        row["classification"] = "rarely_observed"
    else:
        row["classification"] = "not_observed"
    row["used"] = row["calls"] > 0


def _recommendations(audit: Dict[str, Any]) -> List[Dict[str, Any]]:
    """Build the ranked, evidence-linked recommendation list (conservative)."""
    recommendations: List[Dict[str, Any]] = []
    findings = audit["findings"]
    usage = audit["usage"]
    window = (
        "%s day(s), %d session file(s)"
        % (usage["observation_days"] if usage["observation_days"] is not None else "unknown", usage["files_scanned"])
    )

    if audit["totals"]["not_probed"]:
        recommendations.append(
            {
                "rank": 1,
                "action": "probe",
                "detail": (
                    "Tool-catalog weight was not measured for %d server(s). Re-run with "
                    "--probe to measure definitions — this starts the configured stdio "
                    "servers and sends requests to the configured URLs, so pass it only "
                    "for configs you trust." % audit["totals"]["not_probed"]
                ),
                "evidence": "static config analysis only; no servers were started",
            }
        )

    if not usage["available"]:
        recommendations.append(
            {
                "rank": len(recommendations) + 1,
                "action": "scan usage",
                "detail": (
                    "Usage evidence is off — either no session logs were found "
                    "or scanning was disabled with --no-usage. Pass --sessions "
                    "PATH (and drop --no-usage) to see which tools you never call."
                ),
                "evidence": "usage scan found 0 files",
            }
        )

    not_observed = findings["not_observed"]
    if usage["available"] and not_observed:
        biggest = not_observed[0]
        recommendations.append(
            {
                "rank": len(recommendations) + 1,
                "action": "review",
                "detail": (
                    "%d tool(s) were available but never called in the observed window "
                    "(%s; confidence: %s). Candidates for deferral or removal — confirm "
                    "over a longer observation window first; a tool may be legitimately "
                    "rare. Biggest: %s.%s (%s tokens). If your client eagerly loads all "
                    "tools, pruning them could save ~%s tokens per request."
                    % (
                        len(not_observed),
                        window,
                        usage["confidence"],
                        biggest["server"],
                        biggest["name"],
                        _fmt(biggest["tokens"]),
                        _fmt(findings["not_observed_tokens"]),
                    )
                ),
                "evidence": (
                    "0 observed calls across %d scanned session file(s) (%s..%s); "
                    "observation-based, not proof of irrelevance"
                    % (usage["files_scanned"], usage["first_ts"] or "?", usage["last_ts"] or "?")
                ),
            }
        )

    expensive = findings["expensive_per_call"]
    if expensive:
        first = expensive[0]
        recommendations.append(
            {
                "rank": len(recommendations) + 1,
                "action": "review",
                "detail": (
                    "%d heavy tools are barely used: %s.%s costs %s tokens per request "
                    "but was called %d time(s) in the observed window."
                    % (
                        len(expensive),
                        first["server"],
                        first["name"],
                        _fmt(first["tokens"]),
                        first["calls"],
                    )
                ),
                "evidence": "token weight vs. observed call counts",
            }
        )

    unreachable = findings["unreachable"]
    if unreachable:
        recommendations.append(
            {
                "rank": len(recommendations) + 1,
                "action": "fix or remove",
                "detail": (
                    "%d configured server%s could not be probed (%s). Unreachable "
                    "servers cost no context, but signal a broken setup."
                    % (
                        len(unreachable),
                        "" if len(unreachable) == 1 else "s",
                        ", ".join(u["name"] for u in unreachable[:5]),
                    )
                ),
                "evidence": "; ".join((u["error"] or "")[:ERROR_SNIPPET] for u in unreachable[:3]),
            }
        )

    duplicates = findings["duplicates"]
    if duplicates:
        recommendations.append(
            {
                "rank": len(recommendations) + 1,
                "action": "dedupe",
                "detail": (
                    "Same tool name exposed by multiple servers: %s. Duplicate "
                    "surfaces confuse tool selection and double the weight."
                    % ", ".join(
                        "%s (%s)" % (d["name"], ", ".join(d["servers"][:4])) for d in duplicates[:4]
                    )
                ),
                "evidence": "cross-server tool-name comparison",
            }
        )

    missing = findings["missing_descriptions"]
    if missing:
        recommendations.append(
            {
                "rank": len(recommendations) + 1,
                "action": "document",
                "detail": (
                    "%d tool%s %s no description. Models rely on descriptions to pick "
                    "tools; undescribed tools waste calls."
                    % (len(missing), "" if len(missing) == 1 else "s", "carries" if len(missing) == 1 else "carry")
                ),
                "evidence": ", ".join("%s.%s" % (m["server"], m["name"]) for m in missing[:4]),
            }
        )

    if not recommendations:
        recommendations.append(
            {
                "rank": 1,
                "action": "none",
                "detail": (
                    "No dead weight detected: every measured tool was called at "
                    "least once in the observed window."
                ),
                "evidence": "%d sessions scanned" % audit["usage"]["files_scanned"],
            }
        )
    return recommendations


def run_audit(
    configs: ConfigSet,
    probes: Dict[str, ProbeResult],
    usage: UsageData,
    counter: TokenCounter,
    top: int = 12,
    budget: Optional[int] = None,
) -> Dict[str, Any]:
    """Build the audit dict (see ARCHITECTURE.md for the schema).

    ``probes`` may be empty (static analysis mode): those servers are
    reported as ``not_probed`` and contribute no weight.
    """
    observation_days = _observation_days(usage.first_ts, usage.last_ts)
    confidence = _usage_confidence(usage, observation_days)

    audit: Dict[str, Any] = {
        "tool": "mcp-waste",
        "version": __version__,
        "counter_mode": counter.mode,
        "counter_label": counter.mode_label(),
        "probed": any(s.name in probes for s in configs.servers),
        "servers": [],
        "totals": {
            "servers": 0,
            "reachable": 0,
            "unreachable": 0,
            "not_probed": 0,
            "tools": 0,
            "tokens": 0,
            "deferred_tokens": 0,
            "bytes": 0,
            "calls": 0,
        },
        "usage": {
            "available": usage.available,
            "format": usage.format,
            "files_scanned": usage.files_scanned,
            "files_found": usage.files_found,
            "truncated": usage.truncated,
            "sessions_with_mcp_calls": usage.files_with_mcp_calls,
            "total_mcp_calls": usage.total_mcp_calls,
            "non_mcp_calls": usage.non_mcp_calls,
            "first_ts": usage.first_ts,
            "last_ts": usage.last_ts,
            "observation_days": observation_days,
            "confidence": confidence,
        },
        "findings": {
            "not_observed": [],
            "not_observed_tokens": 0,
            "rarely_observed": [],
            "deferred": [],
            "heaviest": [],
            "expensive_per_call": [],
            "duplicates": [],
            "missing_descriptions": [],
            "unreachable": [],
        },
        "warnings": list(usage.warnings),
        "recommendations": [],
    }

    all_rows: List[Dict[str, Any]] = []
    for server_config in sorted(configs.servers, key=lambda s: s.name):
        probe = probes.get(server_config.name)
        if probe is None:
            status = "not_probed"
        elif probe.ok:
            status = "ok"
        else:
            status = "unreachable"
        # Config-sourced name, sanitized ONCE (F-1): used for the entry AND
        # for every tool row of this server — raw names could carry control
        # characters or lone surrogates that would crash report encoding.
        display_name = sanitize_untrusted(server_config.name, NAME_TRUNC)
        if not display_name:
            # every character was a control char / redacted (R-5): never fall
            # back to the raw name — it is the same untrusted input
            display_name = "unnamed"
        entry: Dict[str, Any] = {
            "name": display_name,
            "transport": server_config.transport,
            "sources": list(server_config.sources),
            "status": status,
            "error": probe.error if probe is not None and probe.error else None,
            "protocol_version": probe.protocol_version if probe is not None else None,
            "server_info": probe.server_info if probe is not None else None,
            "elapsed_ms": probe.elapsed_ms if probe is not None else None,
            "tools": [],
            "tool_count": 0,
            "deferred_count": 0,
            "tokens": 0,
            "deferred_tokens": 0,
            "bytes": 0,
            "share": 0.0,
            "total_calls": 0,
        }
        if status == "ok":
            for tool in probe.tools:
                row = _tool_row(display_name, tool, counter)
                if row is None:
                    continue
                row["calls"] = usage.per_tool.get((server_config.name, row["name"]), 0)
                _classify(row, usage.available)
                if row["oversized"]:
                    audit["warnings"].append(
                        "tool %s.%s payload exceeds %d chars; token count computed on a "
                        "truncated payload" % (row["server"], row["name"], MAX_TOOL_PAYLOAD_CHARS)
                    )
                entry["tools"].append(row)
                all_rows.append(row)
            entry["tool_count"] = sum(1 for r in entry["tools"] if r["loading"] == "eager")
            entry["deferred_count"] = sum(1 for r in entry["tools"] if r["loading"] == "deferred")
            entry["tokens"] = sum(r["tokens"] for r in entry["tools"] if r["loading"] == "eager")
            entry["deferred_tokens"] = sum(r["tokens"] for r in entry["tools"] if r["loading"] == "deferred")
            entry["bytes"] = sum(r["bytes"] for r in entry["tools"] if r["loading"] == "eager")
            entry["total_calls"] = sum(r["calls"] for r in entry["tools"])
        elif status == "not_probed":
            # Static mode: per-server usage is available without probing.
            entry["total_calls"] = usage.per_server.get(server_config.name, 0)
        audit["servers"].append(entry)

    total_tokens = sum(s["tokens"] for s in audit["servers"])
    for server_entry in audit["servers"]:
        server_entry["share"] = (server_entry["tokens"] / total_tokens) if total_tokens else 0.0

    audit["totals"]["servers"] = len(audit["servers"])
    audit["totals"]["reachable"] = sum(1 for s in audit["servers"] if s["status"] == "ok")
    audit["totals"]["unreachable"] = sum(1 for s in audit["servers"] if s["status"] == "unreachable")
    audit["totals"]["not_probed"] = sum(1 for s in audit["servers"] if s["status"] == "not_probed")
    audit["totals"]["tools"] = sum(s["tool_count"] for s in audit["servers"])
    audit["totals"]["tokens"] = total_tokens
    audit["totals"]["deferred_tokens"] = sum(s["deferred_tokens"] for s in audit["servers"])
    audit["totals"]["bytes"] = sum(s["bytes"] for s in audit["servers"])
    audit["totals"]["calls"] = sum(s["total_calls"] for s in audit["servers"])

    usage_dict = audit["usage"]
    eager_rows = [r for r in all_rows if r["loading"] == "eager"]
    if usage.available:
        not_observed = [r for r in eager_rows if r["calls"] == 0]
        not_observed.sort(key=lambda r: (-r["tokens"], r["server"], r["name"]))
        audit["findings"]["not_observed"] = not_observed
        audit["findings"]["not_observed_tokens"] = sum(r["tokens"] for r in not_observed)

    heaviest = sorted(eager_rows, key=lambda r: (-r["tokens"], r["server"], r["name"]))[: max(top, 0)]
    audit["findings"]["heaviest"] = heaviest

    if usage.available:
        rarely = [
            r for r in eager_rows if 1 <= r["calls"] <= EXPENSIVE_MAX_CALLS
        ]
        rarely.sort(key=lambda r: (-r["tokens"], r["server"], r["name"]))
        audit["findings"]["rarely_observed"] = rarely[:RARELY_LIMIT]

        expensive = [
            r
            for r in eager_rows
            if r["used"] and r["calls"] <= EXPENSIVE_MAX_CALLS and r["tokens"] >= EXPENSIVE_MIN_TOKENS
        ]
        expensive.sort(key=lambda r: (-(r["tokens"] / r["calls"]), r["server"], r["name"]))
        audit["findings"]["expensive_per_call"] = expensive[:EXPENSIVE_LIMIT]

    deferred = [r for r in all_rows if r["loading"] == "deferred"]
    deferred.sort(key=lambda r: (-r["tokens"], r["server"], r["name"]))
    audit["findings"]["deferred"] = deferred

    by_tool_name: Dict[str, List[str]] = {}
    for row in all_rows:
        by_tool_name.setdefault(row["name"], [])
        if row["server"] not in by_tool_name[row["name"]]:
            by_tool_name[row["name"]].append(row["server"])
    audit["findings"]["duplicates"] = [
        {"name": name, "servers": sorted(servers)}
        for name, servers in sorted(by_tool_name.items())
        if len(servers) > 1
    ]

    audit["findings"]["missing_descriptions"] = [
        {"server": r["server"], "name": r["name"]}
        for r in sorted(all_rows, key=lambda r: (r["server"], r["name"]))
        if r["description_chars"] == 0
    ]

    audit["findings"]["unreachable"] = [
        {"name": s["name"], "error": s["error"] or ""}
        for s in audit["servers"]
        if s["status"] == "unreachable"
    ]

    audit["recommendations"] = _recommendations(audit)

    if budget is not None:
        audit["budget"] = {
            "tokens": budget,
            "measured": total_tokens,
            "exceeded": total_tokens > budget,
            "over_by": max(total_tokens - budget, 0),
        }
    return audit
