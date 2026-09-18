# End-to-end tests

Opt-in suite that exercises **real Herdr and AI Memory** in an isolated sandbox,
without replacing the current tests. Implemented in `scripts/run_e2e.py` with its
own Docker image.

Status: 17 scenarios implemented and green in Docker and on the host, covering
every manifest entrypoint: launcher, picker and its menus, hooks, pane actions,
palette, workspace close, and installer. Nothing here runs in
`python3 scripts/run_tests.py`.

## Goal

The `unittest` suite covers unit and integration, but uses fakes at the
subprocess boundaries. That leaves out the contracts that only exist with the
real binaries:

- Herdr CLI JSONs (`pane split`, `worktree create`, `process-info`, etc.);
- Herdr socket, headless server, and popup;
- PTYs, `/proc`, signals, and real process ancestors;
- AI Memory HTTP (`/workstream/runs/{id}`, `/cancel`);
- Workstream SQLite and the active runs table;
- `startup` and `workspace.closed` hooks fired by the server.

## Layers

| Layer | How it runs | What it validates |
|---|---|---|
| Unit | Pure modules with injected fakes | Selection rules, config, commands, models |
| Integration | Real modules with subprocess/DB fakes (`*.integration.spec.py`) | App composition, lifecycle, database, palette |
| Process integration | `__tests__/processes.integration.spec.py` | `/proc` identity and signals on a real group |
| **E2E** | Real Herdr + AI Memory, fake harness/fzf | CLI/socket/HTTP/PTY/popup contracts and lifecycle |

## How to run

Requirements: Linux and Docker. Without Docker, use `--sandbox native` with
`herdr` and `ai-memory` on `PATH` (the same host versions).

```bash
python3 scripts/run_e2e.py build     # build the image (once)
python3 scripts/run_e2e.py list      # all scenarios and what each one does
python3 scripts/run_e2e.py doctor
python3 scripts/run_e2e.py switch-agent   # and any other name from list
```

Options:

| Option | Effect |
|---|---|
| `--sandbox docker\|native` | Where the scenario runs (default `docker`) |
| `--keep` | Preserves the sandbox (native) and logs for inspection |
| `--timeout S` | Host scenario limit (default 300s) |
| `--image TAG` | Sandbox image (default `herdr-ai-memory-e2e:local`) |
| `--herdr-version V` | Herdr version in the build (default in `e2e/config.py`) |
| `--ai-memory-version V` | AI Memory version in the build (default in `e2e/config.py`) |

The runner is Python stdlib (`argparse` + `subprocess`) and works as an
orchestrator with two roles: the host process builds/locates the image and runs
the container; inside it, the same script runs as `--worker`, creates the
temporary sandbox, executes the scenario, and cleans everything. In `native`
mode, the worker role runs directly on the host.

## Organization

`scripts/run_e2e.py` is a thin wrapper; the implementation lives in the `e2e/`
package:

```text
e2e/
├── cli.py            # argparse, image build, docker/native dispatch, worker
├── config.py         # ROOT, PLUGIN_ID, and pinned versions
├── fakes.py          # deterministic harness and fzf
├── registry.py       # @scenario decorator
├── sandbox.py        # isolated Sandbox (HOME/XDG, servers, waits, popup)
├── support.py        # fixtures and assertions for the launch scenarios
└── scenarios/
    ├── doctor.py
    ├── launch.py     # launch-smoke, popup-smoke
    ├── lifecycle.py  # terminate-*, workspace-closed, startup-restore, close-workspace
    ├── picker.py     # picker-agent, picker-fresh, picker-new
    ├── panes.py      # switch-agent, restart-fresh, palette, actions-disabled
    ├── worktree.py
    └── installer.py  # install-local
```

Separated responsibilities: the sandbox and the fakes do not know about
scenarios; scenarios are functions that receive a `Sandbox` and do not know
argparse or Docker; the CLI does not know Herdr/AI Memory details. A new
scenario module imports `e2e.registry`/`e2e.support` and is registered when
imported by `e2e/scenarios/__init__.py`.

## Sandbox architecture

Real components: Herdr (`herdr server` headless), AI Memory (`ai-memory init`
+ HTTP `serve`), and Git (temporary repo with a commit).

Isolation:

| Resource | Mechanism |
|---|---|
| Herdr session | `HERDR_SESSION=e2e-<id>` (own socket in `$HOME/.config/herdr/sessions/<id>`) |
| Herdr config/state | `HOME` and `XDG_*` in a temporary directory |
| Plugin registry | `herdr plugin link /plugin` in the temporary HOME |
| AI Memory | `AI_MEMORY_DATA_DIR` derived from the temporary HOME |
| HTTP port | Ephemeral free port with `AI_MEMORY_BIND` + `AI_MEMORY_SERVER_URL` |
| Repository | `git init` in the sandbox; the plugin resolves the scope from the checkout |

**Never use the default port (`49374`) in native mode.** The AI Memory CLI
resolves the server through `AI_MEMORY_SERVER_URL`; without it, the process talks
to the machine's real server and can write to the real database. That is exactly
what happened during the development of this suite: a test `ai-memory run`
created a project/workstream in the real database, and cleanup was done with
`ai-memory purge-project`. The sandbox always sets the port before starting any
command.

## Docker image

`docker/e2e/Dockerfile`:

- base `python:3.13-slim` (Debian trixie, glibc 2.41);
- `git`, `fzf`, `neovim`, `procps`, `curl`, `ca-certificates`;
- Herdr and AI Memory downloaded from official releases with a **pinned
  version** in `e2e/config.py` and in the `Dockerfile` args, with a verified
  SHA-256 checksum for AI Memory;
- the plugin is mounted read-only at `/plugin` by the runner, so the image is
  reused without a rebuild on every change.

Do not mount host binaries into the image: besides not being reproducible, Herdr
requires glibc >= 2.39 (`GLIBC_2.39 not found` on Debian bookworm). The trixie
base solves it. To test new versions before changing the defaults:

```bash
python3 scripts/run_e2e.py build --herdr-version 0.9.1 --ai-memory-version 2.3.1 \
  --image herdr-ai-memory-e2e:0.9.1
python3 scripts/run_e2e.py doctor --image herdr-ai-memory-e2e:0.9.1
```

The Herdr and AI Memory pins are updated by Renovate (`renovate.json`); run the
scenarios with the new image before merging the PR.

## Scenarios

| Scenario | What it does | Assertions |
|---|---|---|
| `doctor` | Starts isolated AI Memory and headless Herdr, creates a real workspace, and runs a command in a pane | Versions, HTTP endpoint, `pane run` + `wait-output`, SQLite path |
| `launch-smoke` | Creates a reference workstream, runs the real picker (fake fzf), and applies the layout | 3 panes (hdl), `launches.json` with the correct workspace/checkout, workstream listed, fake harness executed |
| `popup-smoke` | Runs the `bin/herdr-ai-memory` launcher → `herdr plugin pane open` → real popup → picker | Same assertions as `launch-smoke`, proving the production popup path |
| `terminate-smoke` | Terminates an active run through the picker (`x` + `y` confirmation) with a fake harness that records signals | Wrapper process is gone, run no longer `active` in SQLite, registry clean, `SIGINT` delivered to the harness |
| `terminate-stale` | Kills the wrapper with `SIGKILL` (stale lease) and terminates through the picker | Stale lease released through the official API (`expired`), registry clean, no signal to a missing process |
| `workspace-closed` | Closes the workspace with an active run and lets the `workspace.closed` hook run | Workspace removed, hook recorded successfully in `plugin log list`, lease recovered (`expired`), registry clean |
| `startup-restore` | Restarts the Herdr server and verifies rehydration through the `startup` hook | 3 panes restored, `startup` hook successful, old lease canceled, harness reapplied (new `start` in the log) |
| `worktree` | Creates a real Git worktree through the picker (`w` + new name) and launches on it | New workspace with 3 panes, checkout in `git worktree list`, registry with the new checkout, harness executed |
| `switch-agent` | Invokes the `Switch agent` Action and runs the direct confirmation (`y`) | Action log `succeeded`, pane reused, wrapper argv with `claude`, registry with the new agent |
| `restart-fresh` | Invokes the `Restart AI Agent Fresh` Action and runs the direct confirmation | Action log `succeeded`, relaunch in the same pane with `--fresh` in argv |
| `palette` | Invokes the palette Action and dispatches `Restart AI Agent Fresh` through the palette entrypoint | Action log `succeeded`, enabled command executed (`--fresh` in argv) |
| `close-workspace` | Runs `herdr-ai-memory-close-workspace` with the active workspace context | Workspace closed, run finalized, registry clean |
| `picker-agent` | Opens the picker, uses `a` to choose `claude`, and resumes the workstream | Wrapper argv with `claude`, registry updated |
| `picker-fresh` | Opens the picker, uses `f` to turn Fresh off, and resumes | Wrapper argv without `--fresh` |
| `picker-new` | Opens the picker, uses `n` to create `extra` in the current checkout | 3 panes, registry with `extra`, workstream listed by AI Memory |
| `actions-disabled` | Configures both Actions as disabled and invokes each one | Logs `failed` with the configuration error, palette without enabled commands |
| `install-local` | Installs and uninstalls the local wiring in an isolated HOME | Symlink entrypoints, `prefix+f/a/m` bindings marked in the Herdr config, plugin linked/unlinked |

The popup opens and runs the picker **even without an attached TUI client**: the
`plugin pane open` returns `ok` and the entrypoint process runs. With a headless
TUI client on a PTY the behavior is the same (verified in a probe with
`pty.openpty`), but that is not required for the automated scenario. What is not
asserted is the popup's visual interface, which has no pane ID and does not
participate in the pane APIs.

Remaining roadmap: interactive scenario with real fzf/TUI and execution in CI.

> The E2E already paid for itself: `startup-restore` revealed that Herdr 0.8
> reports its own shell in `foreground_processes`, and the old idle-pane check
> (empty list) never triggered reconciliation. The fix is in `_is_idle_shell`,
> covered by a unit test and by the scenario.

## Assertions and observability

- JSON from the CLIs (`herdr ...`, `ai-memory ... --json`) instead of parsing the
  TUI.
- `herdr pane list`, `pane run`, `pane wait-output` for real state.
- `launches.json` and the sandbox SQLite for plugin state.
- Deadline-based waits (`Sandbox.wait_until`) instead of a fixed `sleep`.
- Before terminating/switching a run, the scenarios wait for `pane process-info`
  to report the wrapper's foreground child: Herdr updates that list with a delay
  inside the container, and the plugin certifies exactly that child.
- On failure, the runner prints the tail of the sandbox logs (Herdr, AI Memory,
  harness).

## Fakes

- **Harness** (`codex` and `claude` on the sandbox PATH): a single Python process
  (no `sleep`/children, because the plugin certifies exactly one foreground child
  with `AI_MEMORY_RUN_ID`/`AI_MEMORY_WORKSTREAM_ID`), records events in the log,
  and stays alive until it receives a signal. Modes: `stay` (default; exits on
  INT/TERM), `stubborn` (ignores INT/TERM), and `exit` (exits immediately, used
  to create the already-finalized reference workstream).
- **fzf**: reads stdin and chooses the line indicated by `E2E_FZF_PICK` (or the
  first real line), respecting `--expect`. With `E2E_FZF_PICKS` and
  `E2E_FZF_KEYS` (comma-separated lists advanced on every call through
  `E2E_FZF_KEY_FILE`), a single flow answers several pickers — this is how
  `x`/`q`, `a`/agent, `f`/Fresh, and `n`/new are exercised. The real fzf stays
  installed in the image for a future interactive scenario, but automation does
  not depend on a TTY.

Herdr, git, PTYs, `/proc`, SQLite, and AI Memory HTTP remain real.

## Concurrency

Parallel scenarios require distinct Herdr sessions, ports, data dirs, and
`HOME`s: the session socket and the HTTP port are exclusive resources, and two
workers sharing either one interfere with each other (including in the
`launches.json` registry, which is per config dir). The runner executes one
scenario at a time; parallelizing would be possible by creating a complete
sandbox per process, but there is no gain that justifies it now.

## Cleanup

- **Docker**: each scenario runs in an ephemeral container; the runner forces
  `docker rm -f` in the `finally`, including on timeout. Nothing touches the
  host.
- **Native**: the sandbox is removed in the `finally`; servers are stopped and
  child processes are signaled. `--keep` preserves the directory and prints the
  path.
- The plugin `startup` hook also runs in the sandbox when the Herdr server
  starts; old launch records do not exist, so it is a no-op.

## Limitations

- It does not validate the real harness/LLM; it validates transport, layout,
  popup, and lifecycle. AI Memory's real harness acceptance is another exercise.
- The real TUI/popup keyboard is not covered: the Actions are validated by
  opening through `plugin action invoke` (`succeeded` log) and the confirmation
  flow is executed directly in the entrypoint with `stdin="y"`. Typing inside the
  popup and visual navigation with `j`/`k` are left for an interactive TTY
  scenario.
- Embeddings stay disabled in the sandbox (`embedding_provider = "none"`) to
  avoid downloading the ~87 MB local model.
- Platform: Linux (the plugin manifest is `linux` only).

## Maintenance

- When raising the minimum Herdr version in the manifest, run the E2E with the
  corresponding pinned version (`--herdr-version`).
- If the AI Memory schema changes, `doctor` and `launch-smoke` fail early,
  before any layout assertion.
- Failure logs go to stderr; use `--keep` in native mode for complete
  inspection.
- Scenarios are `scenario(sandbox)` functions without a framework dependency; if
  the project adopts pytest in the future, a `conftest.py` exposing
  `@pytest.fixture def sandbox()` is enough, without rewriting the logic.
