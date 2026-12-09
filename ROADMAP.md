# Roadmap

Guiding rule: the tool stays read-only, zero-dependency, and focused on
**evidence for decisions**. Intervention (rewriting configs, filtering
catalogs) is always opt-in and always writes a backup.

## v0.2 — more formats

- Codex configs (`~/.codex/config.toml`, TOML, stdlib-parsed where available)
- VS Code MCP configs (`.vscode/mcp.json`, `servers` key) — shipped in v0.2.1
- More session-log formats (Codex, OpenCode, generic OpenTelemetry GenAI
  spans), each documented line-shape first

## v0.3 — evidence → action (opt-in)

- `--prune`: emit a slimmed `.mcp.json` (dead-weight tools disabled or a
  filtered proxy config) next to the original, never in place
- `mcp-waste diff <a.json> <b.json>`: compare two audits (e.g., before
  and after a config change) for PR review
- `--include-usage-unmeasured`: annotate tools whose usage can't be
  attributed (missing server in config) instead of counting them as dead

## v0.4 — automation & hardening

- GitHub Action: post the Markdown report + budget verdict on config PRs
- `--budget-file`: per-repo budget checked in next to the config
- SARIF output for security/quality dashboards
- Explicit `--allow-insecure` warning / opt-in for non-TLS (`http://`) probed endpoints
- Optional minimal-environment mode for spawned servers (config `env` + `PATH`/`HOME` only)
- Optional extendable redaction patterns for custom secret formats
- Static type checking (`mypy`/`pyright`) and lint (`ruff`) CI checks (dev-only)

## Later / exploratory

- Prompts and resources measurement where clients surface them to models
- Historical trend charts from repeated audits (`--history DIR`)
- JSON usage-evidence export for tree-shaker proxies
- Deferred tool-name-only context weight measurement for clients that load tool names
- Rate/share rendering of `bytes` alongside token counts
- Accuracy correlations: catalog weight vs. observed tool-selection failures
  (needs a session-log feature to detect mis-selection; format proposal
  welcome)

## Non-goals

- Becoming a proxy or gateway (mcp-diet-style filtering is a different job —
  but mcp-waste's evidence is the input it needs)
- Executing tools (the read-only guarantee is permanent)
- Runtime dependencies in core
