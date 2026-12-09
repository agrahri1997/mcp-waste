"""Command-line interface for mcp-waste.

Security model (see SECURITY.md): the tool NEVER starts servers or contacts
network endpoints unless the user explicitly opts in with ``--probe`` (or
runs the offline ``--demo``). The default run is static analysis: configs
are listed, session logs are read, nothing is executed. Before any probe, a
one-line notice states exactly which servers will be started / contacted.
"""

from __future__ import annotations

import argparse
import os
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import List, Optional, Tuple

from . import __version__
from .audit import run_audit
from .client import probe_server, sanitize_untrusted
from .configs import ConfigSet, ServerConfig, discover
from .report import render_json, render_markdown, render_text
from .tokens import DEFAULT_ENCODING, TokenCounter
from .usage import UsageData, scan_sessions


def _non_negative_days(value: str) -> int:
    try:
        days = int(value)
    except ValueError:
        raise argparse.ArgumentTypeError("must be an integer number of days")
    if days < 0:
        raise argparse.ArgumentTypeError("must be >= 0")
    return days


def _public_url(url: str) -> str:
    """Render a configured URL for the consent notice: scheme + host only
    (credentials in the userinfo part or query are never echoed)."""
    try:
        scheme, rest = url.split("://", 1)
        authority = rest.split("/", 1)[0]
        host = authority.rsplit("@", 1)[-1]
        return "%s://%s" % (scheme, host)
    except ValueError:
        return "(invalid url)"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="mcp-waste",
        description=(
            "Audit what your MCP servers cost: tool-definition token weight per "
            "request, cross-referenced with the tools your sessions actually "
            "call. Static analysis by default; pass --probe to measure."
        ),
    )
    parser.add_argument(
        "--config",
        action="append",
        default=[],
        metavar="PATH",
        help="explicit MCP config file (JSON with 'mcpServers' or 'servers'); repeatable",
    )
    parser.add_argument(
        "--no-discover",
        action="store_true",
        help="skip config auto-discovery; use only --config files",
    )
    parser.add_argument(
        "--probe",
        action="store_true",
        help=(
            "actively probe configured servers: starts every configured stdio server "
            "and sends requests to the configured HTTP URLs (explicit consent; "
            "without this flag only static config analysis runs)"
        ),
    )
    parser.add_argument(
        "--sessions",
        metavar="PATH",
        help="session log file or directory (default: ~/.claude/projects when present)",
    )
    parser.add_argument(
        "--no-usage", action="store_true", help="skip session-usage scanning entirely"
    )
    parser.add_argument(
        "--usage-format",
        choices=["claude-code", "generic"],
        default="claude-code",
        help="session log format (default: %(default)s)",
    )
    parser.add_argument(
        "--since-days",
        type=_non_negative_days,
        default=None,
        metavar="N",
        help="only count tool calls from the last N days of sessions",
    )
    parser.add_argument(
        "--format",
        choices=["text", "markdown", "json"],
        default="text",
        help="report format (default: %(default)s)",
    )
    parser.add_argument(
        "--output", metavar="FILE", help="write the report to FILE instead of stdout"
    )
    parser.add_argument(
        "--budget",
        type=int,
        default=None,
        metavar="TOKENS",
        help="fail (exit code 1) if total measured tokens exceed TOKENS",
    )
    parser.add_argument(
        "--top", type=int, default=12, metavar="N", help="rows in 'heaviest tools' (default: 12)"
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=20.0,
        metavar="SECONDS",
        help="per-request probe timeout (default: %(default)s)",
    )
    parser.add_argument(
        "--encoding",
        default=DEFAULT_ENCODING,
        help="tiktoken encoding in tiktoken mode (default: %(default)s)",
    )
    parser.add_argument(
        "--prefer-heuristic",
        action="store_true",
        help="use the built-in estimator even when tiktoken is installed",
    )
    parser.add_argument(
        "--demo",
        action="store_true",
        help="audit a bundled example server + session fixture (safe, offline, deterministic)",
    )
    parser.add_argument("--version", action="version", version="%(prog)s " + __version__)
    return parser


def _demo_inputs() -> Tuple[ConfigSet, Path]:
    """Bundled, deterministic demo: one fake 'github' server + a session log."""
    configs = ConfigSet()
    configs.servers.append(
        ServerConfig(
            name="github",
            transport="stdio",
            command=sys.executable,
            args=["-m", "mcpdeadweight._demo_server"],
            sources=["bundled demo"],
        )
    )
    sessions = Path(__file__).resolve().parent / "_demo_session.jsonl"
    return configs, sessions


def _write_report(path: Path, content: str) -> None:
    """Write with owner-only permissions: reports may quote server output."""
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        if hasattr(os, "fchmod"):
            os.fchmod(fd, 0o600)  # also fix the mode of a pre-existing file
        os.write(fd, content.encode("utf-8", "replace"))
    finally:
        os.close(fd)


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    try:
        return _run(args)
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 2
    except Exception as exc:  # a runtime failure must not masquerade as exit 1
        print("error: %s: %s" % (type(exc).__name__, exc), file=sys.stderr)
        return 2


def _run(args: argparse.Namespace) -> int:
    if args.demo:
        ignored = [
            flag
            for flag, present in (
                ("--config", args.config),
                ("--sessions", args.sessions),
                ("--no-discover", args.no_discover),
                ("--probe", args.probe),
            )
            if present
        ]
        if ignored:
            print("note: --demo ignores %s" % ", ".join(ignored), file=sys.stderr)
        configs, sessions_path = _demo_inputs()
    else:
        if args.no_discover and not args.config:
            print("error: --no-discover requires at least one --config PATH", file=sys.stderr)
            return 2
        configs = discover(explicit=[Path(p) for p in args.config], auto=not args.no_discover)
        if not configs.servers:
            print("error: no MCP servers found", file=sys.stderr)
            for warning in configs.warnings:
                print("warning: %s" % warning, file=sys.stderr)
            if configs.checked_locations:
                print("checked locations:", file=sys.stderr)
                for loc in configs.checked_locations:
                    print("  - %s" % loc, file=sys.stderr)
            print(
                "hint: run `mcp-waste --demo` for an instant offline walkthrough, "
                "or pass `mcp-waste --config <path>` to point at a config file.",
                file=sys.stderr,
            )
            return 2
        if args.sessions:
            sessions_path = Path(args.sessions)
        else:
            sessions_path = Path.home() / ".claude" / "projects"

    for warning in configs.warnings:
        print("warning: %s" % warning, file=sys.stderr)

    if args.no_usage:
        usage = UsageData()
    elif args.demo or args.sessions or sessions_path.exists():
        usage = scan_sessions(sessions_path, args.usage_format, args.since_days)
        if not usage.available:
            print(
                "note: no session logs found at %s; usage evidence is off" % sessions_path,
                file=sys.stderr,
            )
    else:
        usage = UsageData()
        print(
            "note: no session logs found at %s; pass --sessions PATH to add usage evidence"
            % sessions_path,
            file=sys.stderr,
        )

    counter = TokenCounter(prefer_tiktoken=not args.prefer_heuristic, encoding=args.encoding)

    probes = {}
    if args.demo or args.probe:
        notice = ", ".join(
            "%s (%s)"
            % (
                sanitize_untrusted(server.name, 60),  # config names are echoed to a terminal (R-4)
                _public_url(server.url) if server.transport == "http" else "stdio",
            )
            for server in configs.servers
        )
        print(
            "probing %d configured server(s): %s — only the endpoints above are contacted"
            % (len(configs.servers), notice),
            file=sys.stderr,
        )
        with ThreadPoolExecutor(max_workers=min(8, max(len(configs.servers), 1))) as pool:
            futures = {
                server.name: pool.submit(probe_server, server, args.timeout)
                for server in configs.servers
            }
            for name, future in futures.items():
                probes[name] = future.result()

    audit = run_audit(configs, probes, usage, counter, top=max(args.top, 0), budget=args.budget)

    renderers = {"text": render_text, "markdown": render_markdown, "json": render_json}
    rendered = renderers[args.format](audit)
    if args.output:
        _write_report(Path(args.output), rendered)
        print("report written to %s" % args.output, file=sys.stderr)
    else:
        sys.stdout.write(rendered)

    budget = audit.get("budget")
    if budget and budget["exceeded"]:
        print(
            "budget exceeded: %d tokens measured, %d allowed (%d over)"
            % (budget["measured"], budget["tokens"], budget["over_by"]),
            file=sys.stderr,
        )
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
