# Architecture

mcp-waste is a single-pass, read-only audit pipeline with two modes:

- **Static analysis (default)** — discover configs, scan session logs. No
  processes started, no network requests.
- **Active probing (`--probe`)** — additionally start each configured
  server (stdio) or contact each configured URL (HTTP) to enumerate and
  count tool definitions. Explicit opt-in; prints what it will contact.

```
configs.py        client.py            usage.py          audit.py          report.py
discover &  --->  probe every   --->  scan session  --->  join weight  ---> text /
parse MCP         server (stdio/       logs for           x usage,         markdown /
configs           HTTP), fetch         mcp__<server>      findings,        json render
(static only      tools/list,            __<tool> calls     recommendations  (full parity
by default)       never tools/call)                       + confidence    between formats)
```

## Data flow

1. **Config discovery** (`configs.py`) — reads Claude Code (`.mcp.json`,
   `~/.claude.json` global + current project entry), Claude Desktop,
   Cursor, VS Code (`.vscode/mcp.json`), and Windsurf
   (`~/.codeium/windsurf/mcp_config.json`) configs, plus any explicit
   `--config` paths. Normalizes every
   entry to a `ServerConfig` (`stdio` = command/args/env, `http` =
   url/headers), expands `${VAR}` / `${VAR:-default}`, rejects control
   characters in header values, caps file sizes and expanded value lengths,
   skips `"disabled": true` entries, and deduplicates by server name.
   Configs are untrusted input: parsing never raises.
2. **Probing** (`client.py`) — a minimal, dependency-free MCP client. For
   each server: spawn/connect, `initialize` handshake, then paginated
   `tools/list`. The client deliberately implements **no `tools/call`**.
   Transports: stdio (byte-level `os.read` reader threads with line caps,
   process groups, timeout guards) and Streamable HTTP via `urllib` (JSON or
   `text/event-stream`, session headers, **redirects refused**). All
   responses are untrusted input: line/body/tool-count caps, an overall
   per-server deadline, and every failure — including unexpected exceptions
   — returns as `ProbeResult(ok=False)`, never raises. Server-originated
   text is sanitized (control chars stripped, secrets redacted, truncated)
   before it can reach any report.
3. **Usage scan** (`usage.py`) — reads session logs (default:
   `~/.claude/projects/**/*.jsonl`, Claude Code transcript shape) and counts
   `tool_use` events named `mcp__<server>__<tool>`. Iterative parsing, line
   size caps, corrupt-line tolerance. When more than `MAX_FILES` session
   files exist the NEWEST are kept and a truncation warning is recorded — a
   truncated sample is never presented as complete evidence.
4. **Audit join** (`audit.py`) — the only place numbers are computed. Each
   tool's payload is serialized exactly as a client passes it to the model
   (`name`, `description`, `input_schema`) and counted by the
   `TokenCounter`. Tools with `annotations.defer_loading: true` are
   classified *deferred*: measured, reported separately, and excluded from
   per-request totals. Usage evidence is joined conservatively: every
   row is classified (`used` / `rarely_observed` / `not_observed` /
   `deferred` / `unknown`), the observation window and a confidence level
   (low/moderate/good) travel with the audit, "not observed" never means
   "unnecessary", and recommendations carry their evidence. All orderings
   are deterministic.
5. **Rendering** (`report.py`) — plain-ASCII text (CI logs), Markdown (PRs,
   with untrusted cells escaped), and JSON (machine consumption) from the
   same audit dict, with full parity: every section in one format exists in
   the others.

## Token counting

`tokens.py` has two modes: **tiktoken** (`o200k_base` — a GPT-4o-family
tokenizer, i.e. a cross-model approximation, not a Claude tokenizer) and a
**calibrated heuristic** (linear over character composition: `RUN_COST` per
alphanumeric char + `SYMBOL_COST` per other non-whitespace char). Constants
are fitted by `scripts/calibrate.py` against tiktoken over a deterministic
57-payload corpus; the error distribution (mean 5.7%, median 5.4%, p90
11.1%, worst 14.8%, 0/57 beyond the 20% suite tolerance) is machine-checked
by the test suite. Findings tuning uses named constants
(`EXPENSIVE_MIN_TOKENS`, `EXPENSIVE_MAX_CALLS`, `USED_MIN_CALLS`, ...) — the
knobs are greppable.

## Design rules

- **Zero runtime dependencies.** The whole tool is Python 3.9+ stdlib; the
  only optional import is `tiktoken`.
- **Static by default; probing is consented.** Nothing executes and no
  network happens without `--probe` (or the offline `--demo`).
- **Read-only.** No `tools/call`, no config mutation, no writes outside
  `--output` (which is written 0o600).
- **Deterministic.** Same inputs → same report; the only volatile field is
  probe `elapsed_ms`, excluded from every ranking and the stability test.
- **Failures are findings.** Unreachable servers, unreadable configs, and
  corrupt log lines degrade to warnings — an audit that crashes on one
  broken server is useless on real setups. This is regression-tested with
  hostile-server fixtures (oversized lines, deep nesting, crashes, hangs,
  redirects, secret-bearing stderr).

## Test strategy

`tests/` (stdlib `unittest`, no pytest needed): an env-driven mock MCP stdio
server (pagination, garbage output, stray messages, hangs, crashes, init
errors, oversized lines, deep nesting, secret-bearing stderr), an in-process
mock HTTP server (JSON + SSE response modes, 5xx, redirects, non-JSON 200
bodies), config/usage/token/audit/report unit tests, and end-to-end CLI
tests covering static-vs-probe modes, budget gates, exit codes, output file
permissions, and demo determinism. The demo (`--demo`) is itself a
regression fixture: a bundled server + session log with a known not-observed
tool and a known deferred tool.
