# Known limitations

Honest, current, and referenced from the README. Each entry says what the
tool does about it.

1. **Token counts are tokenizer-relative.** No mode is exact for Claude
   models: tiktoken `o200k_base` is the GPT-4o tokenizer; the heuristic is
   an approximation of it. Rankings, shares, byte counts, and the usage
   join are exact; absolute counts are estimates. The counter mode is
   printed on every report.
2. **The Claude Code transcript format is observed, not an official
   spec.** Parsing is lenient (corrupt/oversized lines ignored, nested
   structures walked iteratively) and attributes tools by the
   `mcp__<server>__<tool>` naming convention. Server names containing `__`
   are attributed by the first separator. Format changes in Claude Code may
   require a usage-scan update.
3. **Per-request weight is the eager-load worst case.** Clients that
   support deferred loading (or tool search) do not pay for
   `defer_loading: true` tools until fetched — those are measured and
   reported separately, never counted in per-request totals. What a
   specific client actually sends on a specific request can only be lower;
   we cannot see per-request payloads from configs alone.
4. **Usage evidence has limits.** "Not observed" is observation-based, not
   proof of irrelevance: rare-but-legitimate tools exist, the evidence
   window is bounded by transcript retention (Claude Code can delete old
   transcripts per `cleanupPeriodDays`), and scans above 5,000 session
   files are truncated to the newest (with a warning). Confidence levels and
   observation windows are printed with every usage-based finding.
5. **One usage format family in v0.2.** Claude Code transcripts out of the
   box; everything else needs the documented generic NDJSON format. More
   formats (Codex, OpenTelemetry GenAI spans) are on the roadmap.
6. **Config coverage.** Claude Code (project `.mcp.json` + `~/.claude.json`),
   Claude Desktop, Cursor (`.cursor/mcp.json` + `~/.cursor/mcp.json`),
   VS Code (`.vscode/mcp.json`), Windsurf (`~/.codeium/windsurf/mcp_config.json`),
   and explicit `--config` files. Codex TOML configs are not parsed yet (roadmap).
7. **Probing starts your servers.** Measuring catalogs requires executing
   the configured commands (with your environment) or POSTing to the
   configured URLs — hence the `--probe` opt-in. A server that cannot start
   is reported as unreachable, which is a finding, not a failure.
8. **Windows-specific command wrappers** (e.g. `npx.cmd`) are not resolved
   specially; commands must be resolvable executables.
9. **CI workflow matrix** (`ubuntu-latest`, `macos-latest`, `windows-latest`)
   runs the full stdlib test suite under `-W error::ResourceWarning` and builds
   and validates distribution packages on push/PR.
