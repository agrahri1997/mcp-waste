"""Discovery and parsing of MCP client configuration files.

Supported configuration sources (v0.2):

* Claude Code project configs: ``.mcp.json`` in the current directory and in
  the enclosing git repository root.
* Claude Code user config: ``~/.claude.json`` — top-level ``mcpServers`` plus
  the ``mcpServers`` of the project entry matching the current directory.
* Claude Desktop: ``claude_desktop_config.json`` in the platform config dir.
* Cursor: ``~/.cursor/mcp.json`` and ``.cursor/mcp.json`` in the current
  directory.
* VS Code: ``.vscode/mcp.json`` in the current directory and in the enclosing
  git repository root.
* Windsurf: ``~/.codeium/windsurf/mcp_config.json``.
* Any explicit ``--config PATH`` (JSON with an ``mcpServers`` or ``servers``
  top-level object).

Security notes (see SECURITY.md): config files are treated as untrusted
input. File sizes are capped, values are length-capped after ``${VAR}``
expansion, header values are validated for control characters, and parsing
never raises. Entries carrying ``"disabled": true`` are skipped: they are
not sent to the model, so they carry no context weight. Discovery is static
analysis only — nothing is executed until the user explicitly passes
``--probe``.
"""

from __future__ import annotations

import json
import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_ENV_RE = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)(?::-([^}]*))?\}")

MAX_CONFIG_BYTES = 10 * 1024 * 1024  # config files above 10 MiB are rejected
MAX_EXPANSION_CHARS = 10_000          # expanded values above this are rejected


@dataclass
class ServerConfig:
    """One configured MCP server, deduplicated across config files."""

    name: str
    transport: str  # "stdio" | "http"
    command: Optional[str] = None
    args: List[str] = field(default_factory=list)
    env: Dict[str, str] = field(default_factory=dict)
    url: Optional[str] = None
    headers: Dict[str, str] = field(default_factory=dict)
    sources: List[str] = field(default_factory=list)

    def fingerprint(self) -> Tuple:
        return (
            self.transport,
            self.command,
            tuple(self.args),
            tuple(sorted(self.env.items())),
            self.url,
            tuple(sorted(self.headers.items())),
        )


@dataclass
class ConfigSet:
    servers: List[ServerConfig] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    checked_locations: List[str] = field(default_factory=list)


def expand_env(value: str) -> str:
    """Expand ``${VAR}`` and ``${VAR:-default}`` in a config string."""

    def repl(match: "re.Match") -> str:
        name, default = match.group(1), match.group(2)
        if name in os.environ:
            return os.environ[name]
        return default if default is not None else ""

    return _ENV_RE.sub(repl, value)


def _expand_capped(value: str, what: str) -> Tuple[Optional[str], Optional[str]]:
    """Expand a config value; reject results that grew past the length cap."""
    expanded = expand_env(value)
    if len(expanded) > MAX_EXPANSION_CHARS:
        return None, "%s expands beyond %d characters (rejected)" % (what, MAX_EXPANSION_CHARS)
    return expanded, None


def _entry_to_config(name: str, entry: Dict[str, Any], source: str) -> Tuple[Optional[ServerConfig], Optional[str]]:
    """Convert one config entry; returns (config, error). (None, None) = skipped."""
    if not isinstance(entry, dict):
        return None, "entry is not an object"
    if entry.get("disabled") is True:
        return None, None  # intentionally disabled; not a warning
    url = entry.get("url")
    if isinstance(url, str) and url.startswith(("http://", "https://")):
        expanded_url, error = _expand_capped(url, "'url'")
        if error or not expanded_url:
            return None, error or "empty 'url' after expansion"
        headers = entry.get("headers") or {}
        if not isinstance(headers, dict):
            headers = {}
        clean_headers: Dict[str, str] = {}
        for key, value in headers.items():
            if not isinstance(value, str):
                return None, "header %r has a non-string value" % key
            if "\r" in value or "\n" in value or "\r" in str(key) or "\n" in str(key):
                return None, "header %r contains control characters" % key
            clean_headers[str(key)] = expand_env(value)
        cfg = ServerConfig(
            name=name,
            transport="http",
            url=expanded_url,
            headers=clean_headers,
            sources=[source],
        )
        return cfg, None
    if entry.get("type") == "http":
        return None, "http server entry is missing a valid 'url'"
    command = entry.get("command")
    if not isinstance(command, str) or not command:
        return None, "entry has neither a 'command' nor an 'http' 'url'"
    expanded_command, error = _expand_capped(command, "'command'")
    if error or not expanded_command:
        return None, error or "command expanded to an empty string (unset environment variable?)"
    args = entry.get("args") or []
    if not isinstance(args, list):
        args = []
    env = entry.get("env") or {}
    if not isinstance(env, dict):
        env = {}
    clean_args: List[str] = []
    for arg in args:
        expanded, arg_error = _expand_capped(str(arg), "an entry of 'args'")
        if arg_error:
            return None, arg_error
        clean_args.append(expanded)
    clean_env: Dict[str, str] = {}
    for key, value in env.items():
        expanded_value, env_error = _expand_capped(str(value), "an 'env' value")
        if env_error:
            return None, env_error
        clean_env[str(key)] = expanded_value
    cfg = ServerConfig(
        name=name,
        transport="stdio",
        command=expanded_command,
        args=clean_args,
        env=clean_env,
        sources=[source],
    )
    return cfg, None


def _load_json(path: Path) -> Tuple[Optional[Any], Optional[str]]:
    try:
        if path.stat().st_size > MAX_CONFIG_BYTES:
            return None, "config file exceeds %d MiB cap: %s" % (MAX_CONFIG_BYTES // 1048576, path)
        with open(path, "r", encoding="utf-8") as handle:
            return json.load(handle), None
    except FileNotFoundError:
        return None, "file not found: %s" % path
    except (json.JSONDecodeError, UnicodeDecodeError, OSError, ValueError, RecursionError) as exc:
        return None, "could not read %s: %s" % (path, type(exc).__name__)


def _merge_entries(config_set: ConfigSet, by_name: Dict[str, ServerConfig], servers: Dict[str, Any], source: str) -> None:
    if not isinstance(servers, dict):
        return
    for name in sorted(servers.keys()):
        entry = servers[name]
        cfg, error = _entry_to_config(str(name), entry, source)
        if error is None and cfg is None:
            continue  # disabled entry: not sent to the model, so no context weight
        if error is not None or cfg is None:
            config_set.warnings.append("%s: server %r skipped (%s)" % (source, name, error))
            continue
        existing = by_name.get(cfg.name)
        if existing is None:
            by_name[cfg.name] = cfg
        else:
            if source not in existing.sources:
                existing.sources.append(source)
            if existing.fingerprint() != cfg.fingerprint():
                config_set.warnings.append(
                    "conflicting definitions for server %r; using the one from %s"
                    % (cfg.name, existing.sources[0])
                )


def _git_root(start: Path) -> Optional[Path]:
    current = start.resolve()
    if not current.is_dir():
        current = current.parent
    for candidate in [current] + list(current.parents):
        if (candidate / ".git").exists():
            return candidate
    return None


def _claude_desktop_path(home: Path) -> Optional[Path]:
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
    if sys.platform.startswith("win"):
        appdata = os.environ.get("APPDATA")
        if appdata:
            return Path(appdata) / "Claude" / "claude_desktop_config.json"
        return None
    return home / ".config" / "Claude" / "claude_desktop_config.json"


def discover(
    cwd: Optional[Path] = None,
    home: Optional[Path] = None,
    explicit: Optional[List[Path]] = None,
    include_desktop: bool = True,
    include_cursor: bool = True,
    include_vscode: bool = True,
    include_windsurf: bool = True,
    auto: bool = True,
) -> ConfigSet:
    """Collect MCP server configs from every supported location.

    Explicit ``--config`` paths are honored first; later duplicates of the
    same server name keep the first definition and only record the source.
    With ``auto=False`` only the explicit paths are scanned. This function
    performs static analysis only — nothing is executed here.
    """
    cwd = Path(cwd) if cwd else Path.cwd()
    home = Path(home) if home else Path.home()
    result = ConfigSet()
    by_name: Dict[str, ServerConfig] = {}
    scanned: set = set()

    candidate_files: List[Path] = []
    for path in (explicit or []):
        candidate_files.append(Path(path))

    git_root: Optional[Path] = None
    if auto:
        candidate_files.append(cwd / ".mcp.json")
        git_root = _git_root(cwd)
        if git_root and git_root != cwd.resolve():
            candidate_files.append(git_root / ".mcp.json")
        if include_vscode:
            candidate_files.append(cwd / ".vscode" / "mcp.json")
            if git_root and git_root != cwd.resolve():
                candidate_files.append(git_root / ".vscode" / "mcp.json")
        if include_cursor:
            candidate_files.append(home / ".cursor" / "mcp.json")
            candidate_files.append(cwd / ".cursor" / "mcp.json")
        if include_windsurf:
            candidate_files.append(home / ".codeium" / "windsurf" / "mcp_config.json")
        if include_desktop:
            desktop = _claude_desktop_path(home)
            if desktop:
                candidate_files.append(desktop)

    for path in candidate_files:
        if str(path) in scanned:
            continue
        data, error = _load_json(path)
        scanned.add(str(path))
        result.checked_locations.append(str(path))
        if error:
            if path in (explicit or []):
                result.warnings.append(error)  # user explicitly asked for this file
            continue
        if not isinstance(data, dict):
            continue
        servers = data.get("mcpServers")
        if servers is None:
            servers = data.get("servers")
        _merge_entries(result, by_name, servers if isinstance(servers, dict) else {}, str(path))

    # ~/.claude.json: global servers plus the current project's entry.
    if auto:
        claude_user = home / ".claude.json"
        if str(claude_user) not in scanned:
            result.checked_locations.append(str(claude_user))
            data, error = _load_json(claude_user)
            if data is not None and isinstance(data, dict):
                _merge_entries(result, by_name, data.get("mcpServers"), str(claude_user))
                projects = data.get("projects")
                if isinstance(projects, dict):
                    for project_path in (cwd.resolve(), git_root) if git_root else (cwd.resolve(),):
                        entry = projects.get(str(project_path))
                        if isinstance(entry, dict) and isinstance(entry.get("mcpServers"), dict):
                            _merge_entries(
                                result,
                                by_name,
                                entry["mcpServers"],
                                "%s [project %s]" % (claude_user, project_path),
                            )
        elif claude_user in (explicit or []) and error:
            result.warnings.append(error)

    result.servers = [by_name[name] for name in sorted(by_name.keys())]
    return result
