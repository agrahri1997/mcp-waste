## What

<!-- One-sentence summary of the change. -->

## Why

<!-- The decision or evidence this improves. Link an issue if one exists. -->

## Checklist

- [ ] Tests added or updated (stdlib unittest; a failing-first test for bug fixes)
- [ ] Full suite passes locally: `python -m unittest discover -s tests -t . -v`
- [ ] Read-only guarantees preserved (no `tools/call`, no config/log mutation)
- [ ] No new runtime dependencies (stdlib only in core)
- [ ] `README.md` usage table updated for any flag changes
- [ ] `CHANGELOG.md` entry added
