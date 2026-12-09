# Security Policy

## Supported versions

Security fixes target the latest released version. 0.x is pre-1.0: report
issues against the latest release only.

## Reporting a vulnerability

Do not open public issues for suspected vulnerabilities. Use GitHub's
private vulnerability reporting on this repository, or email the maintainers
(the address is in the commit history / repo profile). Include reproduction
steps and affected versions. Expect a response within 7 days.

## Threat model

mcp-waste is an **auditing tool that runs on your machine, reads your
configs and session logs, and — only with your explicit consent — starts
the MCP servers you configured.**

### What the tool does and does not do

| Asset | Threat | Mitigation |
|---|---|---|
| Your machine | running the tool executes code | **Static analysis by default.** Without `--probe`, no processes are started and no network requests are made. `--probe` is an explicit opt-in that first prints which servers will be started / which URLs will be contacted, and should only be used on configs you trust. |
| Session logs | transcripts may contain secrets | logs are only read locally; the only data that enters reports is tool names and integer counts; `--output` files are written owner-only (0o600) |
| Configs | `${VAR}` expansion could leak env values into reports | expanded values are used for the subprocess, never echoed; probe error text never embeds expanded command lines (regression-tested) |
| Server output | a probed server's stderr / HTTP error bodies may contain secrets or ANSI escapes | all server-originated text is sanitized before entering any report: control characters stripped, secret-shaped substrings (Bearer/sk-/ghp_/AKIA/xox…/PEM/base64/hex blobs) redacted, length capped |
| Probed servers | a server is executed code | the tool starts only servers already present in the user's own configs — it never installs or fetches servers; spawned servers run in their own process group and the whole group is terminated after probing; treat any MCP server as semi-trusted code and audit untrusted ones in a sandbox |
| Tool payloads | tool descriptions could contain prompt-injection or secrets | payloads are data: they are counted, never executed; no LLM is involved at any point |
| Network | data exfiltration | the tool contacts only: (1) MCP endpoints listed in the user's own configs — and only under `--probe`, (2) tiktoken's model files when that mode is enabled. **HTTP redirects are refused** (a probed endpoint cannot bounce the request or its Authorization header elsewhere). No telemetry, no analytics, no other outbound traffic |
| Hostile responses | a malicious catalog could OOM or hang the audit | every path is bounded: stdio lines capped at 1 MiB (oversized lines dropped), HTTP bodies capped at 16 MiB, SSE streams capped, tool count capped at 10,000, pagination capped, an overall per-server deadline applies, and the reader queue is bounded |
| Malformed data | a poisoned transcript line could crash the run | all parsing is iterative (no recursion), size-capped, and exception-guarded; corrupt lines are ignored (regression-tested, including 2000-deep nesting) |
| Supply chain | malicious dependencies | zero runtime dependencies (Python stdlib only); `tiktoken` is an optional, pinned extra |

### Read-only guarantees

- No `tools/call`: the client layer implements only `initialize` and
  `tools/list` — there is no code path that can execute an MCP tool.
  (Note: this does NOT make running `--probe` safe against untrusted
  servers — spawning a server is code execution; that is why probing is
  opt-in.)
- No mutation: configs, session logs, and server state are never written.
- Writes go only to an explicit `--output` path, with 0o600 permissions.

### Verification

The v0.2+ security controls are covered by automated unit and subprocess
tests in `tests/test_client.py`, `tests/test_usage.py`, `tests/test_configs.py`,
and `tests/test_cli.py`, including hostile stdio/HTTP servers, deep JSON
nesting, secret redaction, redirect refusal, header validation, and pipe/process
cleanup.

## Accepted risks

- **Environment inheritance for spawned servers.** Probing starts servers
  with the user's full environment (plus config `env`), because real
  servers need API keys and PATH from the user's shell — this matches how
  MCP clients launch servers. A malicious config therefore executes with
  the user's privileges under `--probe`; mitigated by the opt-in gate, the
  pre-probe notice, and the guidance to probe only trusted configs.
- **tiktoken model file download** on first use of tiktoken mode (from
  OpenAI's public blob storage). Documented; avoid with `--prefer-heuristic`.
- **HTTP (non-TLS) endpoints** in user configs are probed if the user
  passes `--probe`; the consent notice shows scheme and host. A future
  release may warn explicitly on non-HTTPS targets.
