# mcp-waste

[![CI](https://github.com/agrahri1997/mcp-waste/actions/workflows/ci.yml/badge.svg)](https://github.com/agrahri1997/mcp-waste/actions/workflows/ci.yml)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-green.svg)](LICENSE)
[![Zero Runtime Dependencies](https://img.shields.io/badge/dependencies-zero%20runtime-brightgreen.svg)](pyproject.toml)

**Your MCP servers send the model a bill on every request. See what you're paying for — and which tools your sessions never call.**

Every tool definition an MCP server advertises (name, description, JSON
schema) can be injected into the model's context on every request, whether
or not the tool is ever called — five typical servers can mean ~55K tokens
before the user types a word, and users have reported 40%+ of a context
window consumed. When GitHub reported cutting agentic CI workflow token
spend by up to 62%, pruning unused MCP tools was one of three combined
measures (with replacing MCP calls and daily audits). Deciding *what* to
prune requires evidence: per-tool cost crossed with real usage.

Measuring that today is manual: Claude Code's `/context` shows one live
session, and the published measurement methodology is a five-step manual
procedure. **mcp-waste automates the per-tool answer, offline, from
your own configs and session logs, with zero dependencies — and it is
static analysis by default**: it never starts your servers or contacts any
endpoint unless you explicitly pass `--probe`.

```
$ mcp-waste --demo
mcp-waste 0.2.1 — MCP context weight audit
============================================================
servers: 1 configured (1 measured, 0 unreachable)    tools: 3    token counter: tiktoken
usage: 1 session file(s) scanned (2026-11-20..2026-11-21), 4 MCP tool calls, 1 non-MCP; observation window 0 day(s), confidence: low

Per-server weight (paid on EVERY request when your client eagerly loads tools)
  server                           tools    tokens   share   calls
  github                          3 (+1)       426  100.0%       4

Heaviest tool definitions (eagerly loaded)
     tokens   calls  server.tool
        265       3  github.search_issues
        120       0  github.get_workflow_run_logs
         41       1  github.list_labels

Deferred tools (annotations.defer_loading — not paid until fetched by supporting clients)
     tokens  server.tool
         35  github.get_status

Not observed — available but not called in the observed window (confidence: low)
  Observation-based evidence only — a tool may be legitimately rare.
     tokens  server.tool
        120  github.get_workflow_run_logs
  -> if your client eagerly loads all tools, pruning 1 tool(s) could save ~120 tokens per request

Rarely observed (1-2 calls in the observed window)
     tokens   calls  server.tool
         41       1  github.list_labels

TOTAL: 426 tokens per request (measured tool definitions, eagerly loaded)
  x100 requests   = 42,600 input tokens
  x1,000 requests = 426,000 input tokens
  + 35 tokens parked in 1 deferred tool(s) (not paid until fetched)

Recommendations
  1. [review] 1 tool(s) were available but never called in the observed window (0 day(s), 1 session file(s); confidence: low). Candidates for deferral or removal — confirm over a longer observation window first; a tool may be legitimately rare. Biggest: github.get_workflow_run_logs (120 tokens). If your client eagerly loads all tools, pruning them could save ~120 tokens per request.
     evidence: 0 observed calls across 1 scanned session file(s) (2026-11-20T10:15:00+00:00..2026-11-21T09:30:00+00:00); observation-based, not proof of irrelevance
```

(That's the built-in demo — `mcp-waste --demo`, offline, under a second.)

## What problem does this solve?

- Tool definitions are per-request overhead *for clients that eagerly load
  them*. A server's whole catalog — names, descriptions, input schemas —
  rides along on every model call, so unused tools are pure overhead. One
  caveat this tool tracks: servers can mark tools
  `annotations.defer_loading: true`, and clients that support deferral do
  not pay for those until fetched. Deferred tools are measured but reported
  separately, never counted in the per-request total.
- Usage attribution is invisible. Token dashboards count consumed prompt
  tokens but cannot attribute them to specific tool definitions;
  `/context`-style views are per-session, in-client, and disappear.
- Pruning decisions should be evidence-based. "Remove a server and see if
  things improve" is guesswork. mcp-waste reports which tools cost how
  much, which of them your sessions actually called, and how much
  confidence to place in that observation — and never tells you to remove a
  tool just because it was not seen in a short window.

## How is it different?

- **Catalog-weight CLIs** (`mcp-weigh`, `contexttax`, `ctxwise`) measure
  tool-schema weight but do not read session logs — they cannot show which
  tools your sessions never call.
- **Server-level usage auditors** attribute cost at the server/plugin level
  or auto-edit configs; `mcp-waste` gives **per-tool granularity**, probes
  each server's advertised catalog directly (stdio or Streamable HTTP), and
  is **read-only by construction** (no config mutations).
- **Session-scoped audit skills** inspect the current session only;
  `mcp-waste` scans your transcript history with observation-window length
  and confidence reported.
- **Tree-shaker proxies** filter catalogs at runtime; `mcp-waste` produces
  the static/probed evidence those filtering decisions need.

## Install

Requires Python 3.9+ and nothing else.

```bash
# Install the CLI (recommended)
pipx install mcp-waste

# Or with pip
pip install mcp-waste

# Optional: tiktoken-based counting
pip install "mcp-waste[exact]"

# Or from source
git clone https://github.com/agrahri1997/mcp-waste
cd mcp-waste
pip install .
```

## Quickstart

```bash
# 1. See it work on the bundled demo (offline, deterministic, < 1s):
mcp-waste --demo

# 2. Static analysis of your real setup (reads configs + session logs,
#    starts NOTHING, contacts NOTHING):
mcp-waste

# 3. Measure tool-catalog weight (starts the servers / contacts the URLs
#    in YOUR configs — explicit opt-in):
mcp-waste --probe

# 4. Budget gate in CI (exit 1 when the catalog bill exceeds a limit):
mcp-waste --probe --budget 20000 --format markdown --output mcp-report.md
```

## Security model — read before `--probe`

- **Static by default.** Without `--probe`, the tool reads config files and
  session logs and starts no processes and makes no network requests.
- **Probing is explicit.** `--probe` starts every configured stdio server
  and POSTs to every configured HTTP URL — that is code execution and
  network traffic, so it is opt-in, it prints exactly which servers it will
  contact first, and it should only be used on configs you trust.
- **No `tools/call` anywhere.** The probe client implements only the MCP
  `initialize` handshake and paginated `tools/list`; there is no code path
  that can execute a tool.
- **Hostile-server hardening:** every response is bounded (line/body size
  caps, tool-count cap, overall deadline); server-originated text is
  redacted (secret-shaped substrings) and truncated before it reaches any
  report; HTTP redirects are refused; spawned servers run in their own
  process group and are fully terminated after probing.

See [SECURITY.md](SECURITY.md) for the full threat model and the measured
audit behind these claims.

## Usage

```
mcp-waste [--config PATH]... [--no-discover] [--probe]
          [--sessions PATH] [--no-usage] [--usage-format claude-code|generic]
          [--since-days N]
          [--format text|markdown|json] [--output FILE]
          [--budget TOKENS] [--top N] [--timeout SECONDS]
          [--encoding ENC] [--prefer-heuristic]
          [--demo] [--version]
```

| Flag | Meaning |
|---|---|
| `--config PATH` | extra config file (JSON with `mcpServers` or `servers`); repeatable |
| `--no-discover` | skip auto-discovery; audit only explicit `--config` files |
| `--probe` | actively probe configured servers (spawns stdio servers, POSTs to configured URLs) to measure catalog weight |
| `--sessions PATH` | session logs to scan (file or dir; default `~/.claude/projects`) |
| `--no-usage` | skip usage scanning (weight report only, no usage findings) |
| `--usage-format` | `claude-code` (default) or `generic` NDJSON (`{"server":..., "tool":...}` per line, or `{"tool_calls":[...]}`) |
| `--since-days N` | only count tool calls from the last N days |
| `--format` | `text` (default), `markdown`, or `json` (full audit, stable schema) |
| `--budget TOKENS` | exit code 1 if measured catalog tokens exceed the budget |
| `--top N` | rows in "heaviest tools" (default 12) |
| `--timeout SECONDS` | per-request probe timeout (default 20; overall probe deadline is capped too) |
| `--encoding ENC` | tiktoken encoding in tiktoken mode (default `o200k_base`) |
| `--prefer-heuristic` | use the built-in estimator even when tiktoken is installed |
| `--demo` | run the bundled offline demo (includes its bundled server) |

Exit codes: `0` OK · `1` budget exceeded · `2` usage or runtime error (no
servers found, bad arguments, unexpected failure).

Auto-discovered configs (all optional): `.mcp.json` in the current
directory and the git root, `.vscode/mcp.json` in the current directory and
the git root, `~/.claude.json` (global servers plus the current project's
entry), Claude Desktop's `claude_desktop_config.json`, `~/.cursor/mcp.json`,
`.cursor/mcp.json`, and Windsurf's `~/.codeium/windsurf/mcp_config.json`.
Entries marked `"disabled": true` are skipped — they cost nothing. `${VAR}` and
`${VAR:-default}` expansion is applied like Claude Code does.

## How token counting works

- **No mode is exact for Claude models.** In tiktoken mode the tool counts
  with `o200k_base` — the GPT-4o-family tokenizer — which is a cross-model
  approximation for Claude/Gemini/etc. Different providers tokenize
  differently; treat every absolute number as an estimate. The counter mode
  is printed on every report.
- **The built-in heuristic** (always available, no dependencies) is a
  two-parameter linear model over character composition. Calibrated and
  validated on a deterministic 57-payload corpus
  (`scripts/calibrate.py --check`): mean error 5.7%, median 5.4%, p90
  11.1%, worst 14.8%, 0/57 payloads beyond the 20% suite tolerance. The
  corpus and methodology are in the script; the tolerance is enforced by
  the test suite, not hand-waved.
- **What is counted:** the JSON payload a client sends the model
  (`name`, `description`, `input_schema` — the Anthropic tool-use shape).
  Rankings, shares, byte counts, and the usage join are exact regardless of
  tokenizer; only absolute counts are estimates.

## How usage evidence works (and its limits)

Usage comes from local session logs (Claude Code transcripts by default, or
your own generic NDJSON). The report tells you what that evidence is worth:

- **Observation window and confidence** (low/moderate/good, from session
  count and window length) are printed with every usage-based finding.
- **Classifications are conservative**: `used`, `rarely observed`,
  `not observed` (never "unnecessary"), `deferred`, or `unknown` (no usage
  data). A tool that was not observed may simply be rarely but legitimately
  used — recommendations say exactly that.
- **Truncated scans warn.** If you have more session files than the scan
  cap, the newest are kept and a warning is printed: treat "not observed"
  findings with caution.
- Claude Code can delete old transcripts (`cleanupPeriodDays`); the
  evidence window is bounded by what exists on disk.

## Session log support

- **`claude-code`** (default): `*.jsonl` transcripts under
  `~/.claude/projects`. Every `tool_use` block named
  `mcp__<server>__<tool>` counts as one call; non-MCP calls are counted
  separately. Corrupt or oversized lines are ignored; never written; never
  sent anywhere.
- **`generic`**: your own NDJSON — one `{"server": ..., "tool": ...}` per
  line, or `{"tool_calls": [{"server":..., "tool":...}, ...]}`, optional
  ISO `timestamp`/`ts` per line.

## Known limitations

Honestly maintained in [KNOWN_LIMITATIONS.md](KNOWN_LIMITATIONS.md): token
counts are tokenizer-relative; the Claude Code transcript format is
observed, not an official spec; deferral support is client-dependent; one
usage format family in v0.2; TOML/Codex configs are on the roadmap.

## Roadmap

Product direction and planned enhancements live in [ROADMAP.md](ROADMAP.md).

## Contributing

Bug reports and PRs are welcome — zero-runtime-dependency code, stdlib
tests (`python -m unittest discover -s tests -t . -v`). See
[CONTRIBUTING.md](CONTRIBUTING.md). Licensed under the
[MIT License](LICENSE).

## Sources for the problem statement

- Anthropic's five-server example: 58 tools ≈ 55K tokens before the user types (agent-context.org guide, Nov 2026; also documents `defer_loading`)
- "MCP Server tools using up 83.3k tokens (41.6%) of context immediately after /clear" (r/ClaudeCode, 2025)
- GitHub cut agentic workflow token spend by up to 62% via daily audits + MCP pruning + replacing MCP calls with CLI invocations — three combined measures (InfoQ, May 2026)
- Claude Code issue #7172, "Improve Claude Code Token Management with MCP Servers"

---

Built by **[ForgeGrow AI](https://forgegrowai.com)** — open-source MCP tooling.
Security-hardened and release-gated with [ForgeShield](https://github.com/agrahri1997/forgeshield).
