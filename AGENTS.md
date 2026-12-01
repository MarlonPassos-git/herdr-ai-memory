# Herdr AI Memory

Herdr plugin that opens AI Memory workstreams in the current checkout.

## Project boundaries

- Python 3.11+ and the standard library only; do not add third-party
  dependencies.
- `herdr-plugin.toml` is the contract with Herdr; manifest changes require
  updating `__tests__/manifest.integration.spec.py`.
- The workstream SQLite database is read-only; lifecycle mutations go through
  the official AI Memory HTTP API.
- Termination is fail-closed: never relax process, pane, workspace, and lease
  validations.

## Commands

```bash
python3 scripts/run_tests.py        # full suite (unittest)
python3 -m compileall -q src bin scripts
python3 scripts/run_e2e.py list     # opt-in E2E (Docker or --sandbox native)
```

When starting work on a running installation, check
`${XDG_STATE_HOME:-$HOME/.local/state}/herdr-ai-memory/summary.json` for recent
plugin failures if the file exists. See [diagnostics](docs/full-setup.md#6-diagnostics).

## Verification

- Run `python3 scripts/run_tests.py` after changes to `src/`, `scripts/`, or the
  manifest.
- Pane or lifecycle behavior changes require a unit or integration test in
  `__tests__/`.
- E2E does not run in the normal suite; see [docs/e2e.md](docs/e2e.md).

## Constraints

- Version synchronized across `herdr-plugin.toml`,
  `src/herdr_ai_memory/__init__.py`, the README badge, and `CHANGELOG.md`.
- Use English for every project artifact: user-facing strings, documentation,
  tests, configuration, identifiers, docstrings, and commits.
- Contribution guide and internals in [CONTRIBUTING.md](CONTRIBUTING.md);
  commands in [docs/commands.md](docs/commands.md) and configuration in
  [docs/configuration.md](docs/configuration.md).
