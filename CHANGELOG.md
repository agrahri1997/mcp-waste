# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project uses
[semantic versioning](https://semver.org/).

## [0.2.1] — 2026-12-09

### Added
- Auto-discovery for VS Code (`.vscode/mcp.json` in `cwd` and git root) and
  Windsurf (`~/.codeium/windsurf/mcp_config.json`).
- Helpful empty-discovery onboarding message on stderr listing checked
  locations and suggesting `mcp-waste --demo` or `mcp-waste --config <path>`.
- `python -m mcpdeadweight.cli` execution support alongside `python -m mcpdeadweight`.
- PyPI Trusted Publishing workflow (`.github/workflows/publish.yml`) and
  `windows-latest` CI matrix coverage running under `-W error::ResourceWarning`.

### Fixed
- Windows portability: `_claude_desktop_path` now checks `sys.platform == "darwin"` /
  `sys.platform.startswith("win")`; `_StdioTransport.close` and `_signal_group`
  guard `signal.SIGKILL`/`signal.SIGTERM` and use `terminate()`/`kill()` on Windows;
  `_write_report` guards `os.fchmod` when unavailable; stdio `eof` handling waits
  briefly for child exit and stderr drain so crash exit codes and redacted stderr
  tails surface reliably.
- Test fixtures for deep JSON nesting now construct JSON strings iteratively
  without `json.dumps()` recursion limits on Python 3.9–3.13.

### Changed
- Published package and CLI renamed to **`mcp-waste`** (`PEP 639` MIT license
  metadata, author/maintainer & PyPI project URLs configured).

## [0.2.0] — 2026-12-04

Security-focused release making **static analysis the default** and active
probing strictly opt-in (`--probe`).

### Security
- `--probe` now gates all active probing: without it, the tool performs
  static config analysis + session-log scanning only — no processes are
  started, no network requests are made. Before probing, the tool prints
  which servers will be started / which URLs will be contacted.
- Spawned servers run in their own process group; the whole group is
  terminated on close (wrapper processes no longer survive audits).
- All server responses treated as untrusted input: stdio lines capped at
  1 MiB (oversized lines dropped), HTTP/SSE bodies capped at 16 MiB, tool
  count capped at 10,000, overall per-server deadline added, reader queue
  bounded.
- Server-originated text (stderr tails, HTTP error bodies, JSON-RPC error
  messages) is sanitized before reaching reports: control characters
  stripped, secret-shaped substrings redacted, length capped. Probe errors
  no longer embed expanded `${VAR}` command lines (regression-tested).
- HTTP redirects are refused (never followed) — a probed endpoint cannot
  bounce requests or the `Authorization` header to a third party.
- Header values in configs are validated (no control characters); config
  files capped at 10 MiB; expanded values capped in length.
- Session-log parsing is iterative and line-size-capped: a poisoned
  transcript line (deeply nested or oversized) can no longer crash or OOM
  the run.
- `--output` files are written with 0o600 permissions.
- Uncaught runtime failures now exit 2 with a clear message instead of
  exiting 1 (which is reserved for budget-exceeded).

### Changed
- Usage evidence is now conservative and labeled: per-tool classifications
  (`used` / `rarely observed` / `not observed` / `deferred` / `unknown`),
  observation window, confidence level (low/moderate/good), truncation
  warnings when more than 5,000 session files exist (newest kept), and
  recommendations that never imply removal from non-observation alone.
  Unused tools are reported under `"not observed"`.
- Deferred tool loading: tools with `annotations.defer_loading: true` are
  classified deferred, measured, and reported separately — excluded from
  per-request totals (they are not paid until fetched by supporting
  clients).
- Token counting is honestly labeled: tiktoken `o200k_base` is a GPT-4o
  tokenizer (cross-model approximation, not a Claude tokenizer); the
  built-in heuristic is calibrated on a deterministic 57-payload corpus
  (mean error 5.7%, worst 14.8%, 0/57 beyond the 20% suite tolerance;
  `scripts/calibrate.py --check`).
- Static mode still joins session-usage per server (call counts) without
  starting anything.
- Markdown renderer now has full parity with the text renderer (budget
  verdict, missing descriptions, warnings; untrusted table cells escaped).

### Fixed
- HTTP transport can no longer crash the whole audit on malformed
  responses (non-JSON 200 bodies, silent SSE streams, deep nesting,
  CRLF-in-header values) — all become per-server findings.
- Usage scan truncation no longer silently biases evidence (warns + keeps
  newest files); `~/.claude.json` no longer double-lists sources; dead
  code removed; grammar fix in the "document" recommendation.
- README's own test command now works on a fresh clone
  (`discover -s tests -t .`).

### Security & reliability follow-ups
- Tool and server names (server-originated untrusted text) are now sanitized
  before rendering: ANSI escapes, lone surrogates, and secret-shaped names
  are stripped or redacted.
- The stdio reader queue is now bounded by queued bytes (16 MiB) in addition
  to entry count.
- Transcript reading is chunked so oversized lines are skipped without full
  buffering.
- Process-group sweep on close runs even after the direct child exited and
  was reaped, and closes pipes deterministically.
- `--output` files get an explicit `fchmod(0o600)` when supported.
- tiktoken counter label no longer hardcodes "GPT-4o-family" wording for
  non-default encodings; `scan usage` recommendation wording distinguishes
  disabled scanning from missing logs.

## [0.1.0] — unreleased

Initial feature set: read-only MCP probe client (stdio + Streamable HTTP,
no `tools/call`), config discovery (Claude Code / Desktop / Cursor),
session-usage scanning (Claude Code + generic NDJSON), token counting
(tiktoken + calibrated heuristic), the weight×usage audit join with
findings and recommendations, text/markdown/json reports, `--budget` gate,
`--demo` offline fixture, CI (3.9–3.13 on Linux/macOS + exact-mode job).
