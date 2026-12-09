# Examples

Runnable examples for the audit CLI. See `README.md` for the full reference.

> Note: examples 2 and 3 keep config auto-discovery ON, so any MCP servers
> in your own `~/.claude.json`, Cursor, or Claude Desktop configs are
> included in the audit — and, with `--probe`, started. Point them at a
> scratch `HOME` if you want strictly the bundled example, or add
> `--no-discover`.

## 1. The offline demo

```bash
mcp-waste --demo
```

Audits a bundled mock GitHub server against a bundled session fixture —
deterministic, no network, no real configs touched. Try all three formats:

```bash
mcp-waste --demo --format text
mcp-waste --demo --format markdown
mcp-waste --demo --format json | python -m json.tool | less
```

## 2. Static analysis of a config (starts nothing)

Use `mcp.json` as a starting point for an explicit `--config` (it is the
Claude Code `.mcp.json` shape; `generic-usage.jsonl` is a generic NDJSON
tool-call log):

```bash
mcp-waste --config examples/mcp.json \
  --sessions examples/generic-usage.jsonl \
  --usage-format generic
```

Static mode: no servers are started and nothing is contacted — the report
lists configured servers and their observed usage counts, and tells you to
pass `--probe` to measure catalog weight. The bundled `lazy-helper` entry
is disabled in the config, so it is skipped entirely (disabled servers cost
no context).

## 3. Measuring catalog weight + a budget gate (CI-friendly)

```bash
mcp-waste --config examples/mcp.json \
  --sessions examples/generic-usage.jsonl \
  --usage-format generic \
  --probe \
  --budget 500 --format markdown --output audit.md
echo "exit code: $?"   # 0 = within budget, 1 = exceeded, 2 = usage error
```

`--probe` starts the configured servers (here: the bundled demo server) —
this is the explicit consent gate; the tool prints which servers it will
contact before doing so.
