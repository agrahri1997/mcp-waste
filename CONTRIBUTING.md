# Contributing to mcp-waste

Thanks for your interest in making MCP context costs visible.

## Development setup

```bash
git clone https://github.com/agrahri1997/mcp-waste && cd mcp-waste
python3 -m venv .venv && source .venv/bin/activate
pip install -e .          # optional: needed only for the console script
python -W error::ResourceWarning -m unittest discover -s tests -t . -v   # no pytest required
```

The test suite is stdlib `unittest` only — it runs without installing
anything (the `tests/__init__.py` bootstrap adds `src/` to `sys.path`).

Optional: `pip install -e .[exact]` also installs `tiktoken` so the
exact-mode tests run instead of skipping.

## Project rules (please read before your first PR)

1. **Zero runtime dependencies.** Core code is Python 3.9+ stdlib only.
   Anything that would need a third-party package belongs behind an
   optional extra or does not belong here.
2. **Read-only guarantees.** The client must never implement `tools/call`;
   the tool must never modify configs, logs, or server state. Active
   probing must stay behind the explicit `--probe` opt-in (static analysis
   is the default). If your change can execute a tool, mutate state, or
   probe without consent, it will be rejected.
3. **Deterministic reports.** Same inputs must produce the same report:
   every ranking and recommendation is sorted by explicit keys.
4. **Failures are findings.** New failure modes (weird configs, broken
   servers, corrupt logs) degrade to warnings, never crashes.
5. **Tests are stdlib unittest.** No new test-framework dependency.

## Making changes

- Keep PRs focused; one logical change per PR.
- Add or update tests for any behavior change. Bug-fix PRs should include a
  test that fails before the fix.
- Run the full suite locally before pushing.
- Docs count: if you add a flag, update `README.md` (usage table) and, if it
  changes report content, `ARCHITECTURE.md`.

## Adding a config format or session-log format

Formats are the most requested additions. For configs: implement parsing in
`configs.py`, cover it in `tests/test_configs.py` (including malformed
variants), and note it in the README discovery list. For session logs: add a
scanner in `usage.py` plus a `--usage-format` choice, and document the exact
line shape in the module docstring — undocumented formats are untestable.

## Reporting bugs

Open an issue with: the tool version, Python version, how you ran it
(flags), and the report output with any secrets removed. For suspected
vulnerabilities, see [SECURITY.md](SECURITY.md) — do not open public issues
for those.
