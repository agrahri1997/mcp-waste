"""Session-usage scanning: which MCP tools did you actually call?

Two log formats are supported (``--usage-format``):

* ``claude-code`` (default) — Claude Code session transcripts, the
  ``*.jsonl`` files under ``~/.claude/projects/``. Every assistant message
  carries ``content`` blocks; blocks with ``"type": "tool_use"`` and a name
  of the form ``mcp__<server>__<tool>`` are counted, one row per call.
  Lines that are not valid JSON are ignored; file scanning is read-only.
* ``generic`` — any newline-delimited JSON where each line is either
  ``{"server": ..., "tool": ...}`` or ``{"tool_calls": [{"server": ...,
  "tool": ...}, ...]}``. Timestamps, when present (``timestamp`` or ``ts``,
  ISO 8601), are used for the report's date range.

Robustness: transcript lines are untrusted input. Parsing is iterative (no
recursion), per-line length-capped, and never raises. When more than
``MAX_FILES`` session files exist, the NEWEST files are kept (mtime order)
and a truncation warning is recorded — a truncated sample must never be
silently presented as complete evidence.

MCP tool names containing ``__`` in the server name are ambiguous and are
attributed by the first ``__`` separator, which matches how Claude Code
builds ``mcp__<server>__<tool>`` names.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional, Tuple

MCP_PREFIX = "mcp__"
MAX_FILES = 5000
MAX_LINE_CHARS = 2 * 1024 * 1024  # transcript lines above 2 MiB are skipped
_READ_CHUNK = 65536


@dataclass
class UsageData:
    """Aggregated tool-call counts across scanned session logs."""

    per_tool: Dict[Tuple[str, str], int] = field(default_factory=dict)
    per_server: Dict[str, int] = field(default_factory=dict)
    non_mcp_calls: int = 0
    files_scanned: int = 0
    files_with_mcp_calls: int = 0
    first_ts: Optional[str] = None
    last_ts: Optional[str] = None
    format: str = "claude-code"
    truncated: bool = False
    files_found: int = 0
    skipped_lines: int = 0
    warnings: List[str] = field(default_factory=list)

    @property
    def available(self) -> bool:
        return self.files_scanned > 0

    @property
    def total_mcp_calls(self) -> int:
        return sum(self.per_tool.values())


def parse_mcp_tool_name(name: str) -> Optional[Tuple[str, str]]:
    """Split ``mcp__<server>__<tool>`` into ``(server, tool)``."""
    if not name.startswith(MCP_PREFIX):
        return None
    rest = name[len(MCP_PREFIX):]
    if "__" not in rest:
        return None
    server, tool = rest.split("__", 1)
    if not server or not tool:
        return None
    return server, tool


def _walk_tool_uses(root: object) -> Iterator[str]:
    """Yield every ``tool_use`` name found anywhere in a parsed JSON line.

    Deliberately iterative (explicit stack): transcript lines are untrusted
    input and a deeply nested line must never raise RecursionError.
    """
    stack: List[object] = [root]
    while stack:
        obj = stack.pop()
        if isinstance(obj, dict):
            if obj.get("type") == "tool_use" and isinstance(obj.get("name"), str):
                yield obj["name"]
            stack.extend(obj.values())
        elif isinstance(obj, list):
            stack.extend(obj)


def _parse_ts(value: object) -> Optional[datetime]:
    if not isinstance(value, str) or not value:
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        parsed = datetime.fromisoformat(text)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _cutoff(since_days: Optional[int]) -> Optional[datetime]:
    if since_days is None or since_days < 0:
        return None
    return datetime.now(timezone.utc) - timedelta(days=since_days)


def _collect_files(root: Path) -> List[Path]:
    """All ``*.jsonl`` files under root, NEWEST first (mtime)."""
    if root.is_file():
        return [root]
    if not root.exists():
        return []

    def mtime(path: Path) -> float:
        try:
            return path.stat().st_mtime
        except OSError:
            return 0.0

    files = sorted(
        (p for p in root.rglob("*.jsonl") if p.is_file()),
        key=lambda p: (-mtime(p), str(p)),
    )
    return files


class _UsageAccumulator:
    def __init__(self) -> None:
        self.data = UsageData()
        self.file_has_mcp = False

    def add_call(self, server: str, tool: str) -> None:
        key = (server, tool)
        self.data.per_tool[key] = self.data.per_tool.get(key, 0) + 1
        self.data.per_server[server] = self.data.per_server.get(server, 0) + 1
        self.file_has_mcp = True

    def add_non_mcp(self) -> None:
        self.data.non_mcp_calls += 1

    def note_timestamp(self, ts: Optional[datetime]) -> None:
        if ts is None:
            return
        iso = ts.astimezone(timezone.utc).isoformat()
        if self.data.first_ts is None or iso < self.data.first_ts:
            self.data.first_ts = iso
        if self.data.last_ts is None or iso > self.data.last_ts:
            self.data.last_ts = iso

    def finish_file(self) -> None:
        self.data.files_scanned += 1
        if self.file_has_mcp:
            self.data.files_with_mcp_calls += 1
        self.file_has_mcp = False

    def _iter_lines(self, path: Path) -> Iterator[str]:
        """Yield bounded-size lines; oversized lines are skipped without ever
        being fully buffered (memory stays bounded on hostile logs)."""
        buffer = ""
        skipping = False
        try:
            with open(path, "r", encoding="utf-8", errors="replace") as handle:
                while True:
                    chunk = handle.read(_READ_CHUNK)
                    if not chunk:
                        break
                    buffer += chunk
                    while True:
                        nl = buffer.find("\n")
                        if nl < 0:
                            break
                        line = buffer[:nl]
                        buffer = buffer[nl + 1 :]
                        if skipping:
                            # first newline after an oversized partial line:
                            # it closes the skipped line
                            skipping = False
                            self.data.skipped_lines += 1
                            continue
                        if len(line) > MAX_LINE_CHARS:
                            self.data.skipped_lines += 1
                            continue
                        yield line
                    if not skipping and len(buffer) > MAX_LINE_CHARS:
                        # partial line already too big: skip without buffering
                        self.data.skipped_lines += 1
                        skipping = True
                        buffer = ""
            if buffer and not skipping:
                if len(buffer) > MAX_LINE_CHARS:
                    self.data.skipped_lines += 1
                else:
                    yield buffer  # final line without trailing newline
        except OSError:
            return

    def _parse_line(self, line: str) -> Optional[Dict[str, Any]]:
        line = line.strip()
        if not line:
            return None
        try:
            record = json.loads(line)
        except (ValueError, RecursionError):
            return None
        return record if isinstance(record, dict) else None


def scan_claude_code(root: Path, since_days: Optional[int] = None) -> UsageData:
    """Scan Claude Code session transcripts (``*.jsonl``) for MCP tool calls."""
    acc = _UsageAccumulator()
    acc.data.format = "claude-code"
    cutoff = _cutoff(since_days)
    files = _collect_files(root)
    acc.data.files_found = len(files)
    selected = files[:MAX_FILES]
    acc.data.truncated = len(files) > len(selected)
    if acc.data.truncated:
        acc.data.warnings.append(
            "usage scan truncated: %d session file(s) found, only the newest %d scanned "
            "— treat 'not observed' findings with caution" % (len(files), len(selected))
        )
    for path in selected:
        for line in acc._iter_lines(path):
            record = acc._parse_line(line)
            if record is None:
                continue
            ts = _parse_ts(record.get("timestamp"))
            if cutoff is not None and ts is not None and ts < cutoff:
                continue
            acc.note_timestamp(ts)
            for name in _walk_tool_uses(record):
                parsed = parse_mcp_tool_name(name)
                if parsed is None:
                    acc.add_non_mcp()
                else:
                    acc.add_call(*parsed)
        acc.finish_file()
    return acc.data


def scan_generic(root: Path, since_days: Optional[int] = None) -> UsageData:
    """Scan a generic NDJSON tool-call log (see module docstring for the shape)."""
    acc = _UsageAccumulator()
    acc.data.format = "generic"
    cutoff = _cutoff(since_days)

    def handle_event(server: object, tool: object) -> None:
        if isinstance(server, str) and isinstance(tool, str) and server and tool:
            acc.add_call(server, tool)

    files = _collect_files(root)
    acc.data.files_found = len(files)
    selected = files[:MAX_FILES]
    acc.data.truncated = len(files) > len(selected)
    if acc.data.truncated:
        acc.data.warnings.append(
            "usage scan truncated: %d session file(s) found, only the newest %d scanned "
            "— treat 'not observed' findings with caution" % (len(files), len(selected))
        )
    for path in selected:
        for line in acc._iter_lines(path):
            record = acc._parse_line(line)
            if record is None:
                continue
            ts = _parse_ts(record.get("timestamp") or record.get("ts"))
            if cutoff is not None and ts is not None and ts < cutoff:
                continue
            acc.note_timestamp(ts)
            if "tool_calls" in record and isinstance(record["tool_calls"], list):
                for call in record["tool_calls"]:
                    if isinstance(call, dict):
                        handle_event(call.get("server"), call.get("tool"))
            else:
                handle_event(record.get("server"), record.get("tool"))
        acc.finish_file()
    return acc.data


def scan_sessions(root: Path, usage_format: str = "claude-code", since_days: Optional[int] = None) -> UsageData:
    if usage_format == "generic":
        return scan_generic(root, since_days)
    return scan_claude_code(root, since_days)
