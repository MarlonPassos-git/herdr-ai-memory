# End-to-end tests

Opt-in suite that exercises **real Herdr and AI Memory** in an isolated sandbox,
without replacing the current tests. Implemented in `scripts/run_e2e.py` with its
own Docker image.

The plugin scenarios cover every manifest entrypoint:
launcher, picker and its menus, hooks, pane actions, palette, workspace close,
and installer. Seven scenarios use a controlling terminal to verify standalone
launch, reconnection, session ownership, and restoration. The native
Codex scenarios validate context recovery, isolation, and checkout identity. Nothing here runs in
`python3 scripts/run_tests.py`.

`project-id-recovery` additionally requires AI Memory 3.3+ and validates explicit
selection of populated projects with overlapping names, separate same-name
workstreams, a remembered UUID, real Herdr launch/termination/cold restore, and
run-bound SessionEnd of the exact native session while another project's session
stays open. Historical project metadata is created only in an offline disposable
database; workstream/run/session mutations use the official CLI or HTTP API.

```bash
python3 scripts/run_e2e.py project-id-recovery --sandbox native
```

The native `codex-worktree-context` scenario launches Codex in a linked
worktree and resumes the same session through the Herdr picker. It uses a
loopback model fixture to inspect the runtime context and Codex's native
shell to verify the Git checkout, repository, and branch.

```bash
python3 scripts/run_e2e.py codex-worktree-context --sandbox native
```

The profile scenarios use a local SDS plugin and frontend skill fixtures.
They compare SDS alone with the composed profiles, edit the session in place,
and check profile reuse on Fresh and cold restore. The title check uses the
Herdr fork with configurable pane title tokens.

```bash
python3 scripts/run_e2e.py codex-profiles --sandbox native
python3 scripts/run_e2e.py codex-profiles-worktree --sandbox native
```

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
| **Native Codex integration** | Real Codex app-server + AI Memory | Native SessionStart, stale daemon identity, correct workstream context |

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
├── terminal.py       # controlling PTY, UI capture, keyboard detach, terminal HUP
└── scenarios/
    ├── doctor.py
    ├── codex.py      # real native hooks and shared-backend context recovery
    ├── launch.py     # launch-smoke, popup-smoke
    ├── lifecycle.py  # terminate-*, workspace-closed, startup-restore, close-workspace
    ├── picker.py     # picker-agent, picker-fresh, picker-new
    ├── panes.py      # switch-agent, switch-workstream, restart-fresh, palette, actions-disabled
    ├── worktree.py
    ├── terminal.py   # standalone launch, reconnect, manual ownership, restore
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
| `switch-workstream` | Uses the palette to resume another workstream, then create a new one | Source finalized, one replacement launch record, same agent pane, editor process, and layout |
| `switch-workstream-delayed-shell` | Creates a new workstream while Bash runs a delayed prompt hook after the source exits | Waits for the shell, starts the new run, and preserves the original agent pane |
| `restart-recovery` | Restarts a finished run with another workstream active, then explicitly reopens a lost pane assignment | The other run stays unchanged; the same agent pane, editor, and layout are reused |
| `restart-fresh` | Invokes the `Restart AI Agent Fresh` Action and runs the direct confirmation | Action log `succeeded`, relaunch in the same pane with `--fresh` in argv |
| `palette` | Invokes the palette Action and dispatches `Restart AI Agent Fresh` through the palette entrypoint | Action log `succeeded`, enabled command executed (`--fresh` in argv) |
| `close-workspace` | Runs `herdr-ai-memory-close-workspace` with the active workspace context | Workspace closed, run finalized, registry clean |
| `picker-agent` | Opens the picker, uses `a` to choose `claude`, and resumes the workstream | Wrapper argv with `claude`, registry updated |
| `picker-fresh` | Opens the picker, uses `f` to turn Fresh off, and resumes | Wrapper argv without `--fresh` |
| `picker-new` | Opens the picker, uses `n` to create `extra` in the current checkout | 3 panes, registry with `extra`, workstream listed by AI Memory |
| `actions-disabled` | Configures both Actions as disabled and invokes each one | Logs `failed` with the configuration error; palette workstream switching still requires a managed source |
| `install-local` | Installs and uninstalls the local wiring in an isolated HOME | Symlink entrypoints, `prefix+f/a/m` bindings marked in the Herdr config, plugin linked/unlinked |
| `codex-daemon-context` | Opens two real Codex sessions in one persistent backend holding the first run's environment | Current native session linked, `context_delivered=true`, current context delivered, previous context excluded |
| `codex-concurrent-context` | Keeps two runs eligible in the same checkout and a foreign task's project handoff | Ambiguous first turn stops; exact native resume receives only selected history, preserving the other run and handoff |
| `terminal-reconnect` | Starts the external launcher in a controlling PTY and attaches a second client while the picker is pending | One picker, three panes, stable run ID/PID/count through detach, subdirectory reconnection with another `--agent`, and terminal HUP |
| `terminal-restore` | Stops the default server and reopens it through the launcher | Actual `startup` hook succeeds on the owning server; editor and exactly one new managed run are restored |
| `terminal-shared-session` | Opens two checkouts through the launcher | One running server, distinct workspaces, and an unchanged first run |
| `terminal-manual` | Starts the real in-pane launcher from a subdirectory in a manual session, then reconnects by symlink | Canonical pane CWDs, certified live legacy migration, no nested server, and real cold startup on the same manual server |
| `terminal-lifecycle` | Uses Fresh, palette switching, and explicit close in the default session | Declined confirmation preserves work; relaunch follows termination; panes/editor survive; close finalizes and removes provenance |
| `session-isolation` | Explicitly creates a second named server for a homonymous checkout with matching local workspace/pane IDs | Separate provenance, untouched first run during second-server bootstrap/restore, and session-scoped `workspace.closed` cleanup |
| `terminal-worktree` | Calls the external launcher from a worktree already opened in another session | Existing parent session and worktree run are reused, without another server or process |
| `project-id-recovery` | Selects and remembers colliding project UUIDs through launch, termination, and cold restore | Separate workstream history, exact pinned-session finalization, and preservation of the other project's session |

The popup opens and runs the picker **even without an attached TUI client**: the
`plugin pane open` returns `ok` and the entrypoint process runs. With a headless
TUI client on a PTY the behavior is the same. `terminal-reconnect` additionally
asserts the initial popup title in the calling terminal's rendered UI. The popup
has no pane ID and does not participate in the pane APIs. Terminal scenarios
use actual controlling PTYs and Herdr/AI Memory, with deterministic fzf/harness
stand-ins; they explicitly disable Herdr onboarding in the throwaway config.

Run the terminal scenarios with the existing runner:

```bash
python3 scripts/run_e2e.py terminal-reconnect --sandbox native
python3 scripts/run_e2e.py terminal-restore --sandbox native
python3 scripts/run_e2e.py terminal-shared-session --sandbox native
python3 scripts/run_e2e.py terminal-manual --sandbox native
python3 scripts/run_e2e.py terminal-lifecycle --sandbox native
python3 scripts/run_e2e.py session-isolation --sandbox native
python3 scripts/run_e2e.py terminal-worktree --sandbox native
```

The same scenario names run in Docker by omitting `--sandbox native`. Remaining
roadmap: interactive picker navigation with real fzf and execution in CI.

Verified on 2026-10-10: all six terminal scenarios passed with Herdr 0.8.0 and
0.8.2 plus AI Memory 2.6.1 natively. They also passed with Herdr 0.8.2 and AI
Memory 2.2.2 in the existing local Docker image. Rebuild the image to use the
current version pins.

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

The default image pins AI Memory 2.6.2, which includes the post-run harness
menu introduced in 2.6.0. `restart-fresh` and `switch-agent` require graceful
wrapper exit without signal escalation, so a menu that holds the pane open
fails these scenarios even if a later SIGTERM would eventually release it.

## Codex shared-daemon context

This opt-in scenario requires an installed Codex CLI with the app-server
`hooks/list` API. The default Docker image does not include Codex; run it natively:

```bash
python3 scripts/run_e2e.py codex-daemon-context --sandbox native --keep
```

It installs the real AI Memory native hooks in the temporary HOME, trusts their
exact hashes, and starts a persistent Codex app-server without `--no-daemon`.
The first run finishes; a second workstream with a distinct portable context
then opens a new native session in that same process. SessionStart still
receives the first run's ID, reproducing the stale environment that caused the
shared-daemon bug. Assertions check both the official run status and the
native hook's context output. A successful hook alone is insufficient.

The provider points to loopback with authentication disabled, and the sandbox
has no account credentials. Starting a turn triggers SessionStart before the
model request; no external model is contacted. This verifies the persistent
backend and native hooks, not service autostart, TUI attachment, or model output.
Logs include the tested binary versions and native hook evidence.

Verified on 2026-10-09 with Codex 0.162.0:

| AI Memory | Result |
| --- | --- |
| 2.2.2 | Expected negative control: second run has `context_delivered=false` and receives no portable context |
| 2.6.1 | Pass: second native session linked and receives only its workstream context |
| 2.6.2 | Pass: same recovery as 2.6.1 |

These results validate the recovery introduced in 2.6.0 for one eligible live
run in the authorized checkout/operator scope. They do not establish context
isolation when multiple runs are eligible: managed run adoption is refused,
but official 3.4.2/3.4.3 can still fall through to another task's project handoff
([upstream #2194](https://github.com/akitaonrails/ai-memory/issues/2194)).
The plugin requires AI Memory 2.6.0+. Managed Codex launches in linked
worktrees use `--no-daemon`. In the primary checkout, Codex uses its default
daemon behavior.

The `codex-concurrent-context` regression covers that previously untested case:

```bash
python3 scripts/run_e2e.py codex-concurrent-context --sandbox native --keep
```

It uses real native hooks and a persistent Codex backend, with two eligible
runs and a legacy handoff belonging to a third task. It is an opt-in regression
for the upstream behavior: stock 3.4.2/3.4.3 are expected to fail because they
continue after ambiguous recovery and can claim the unrelated baton. The plugin
does not require or install a custom AI Memory build. The proposed corrected
path, validated separately with a local candidate, blocks the first turn with a
reason, then resumes an existing native session in that same backend and
checks its exact run binding, portable history, and preservation of the other
run and pending handoff. New/Fresh sessions with no identifying native binding
remain refused when multiple candidates match; the test does not claim to
recover an identity that Codex did not propagate. No project-wide handoff
opt-out, daemon disablement, hook-trust bypass, or model service is used.

Before asserting isolation, the scenario saves
`logs/codex-concurrent-startup.json` with the inherited run check, selected
context delivery, startup refusal, and foreign handoff delivery/state. `--keep`
preserves this evidence; failure output also includes it. A red result remains
visible until the upstream behavior is corrected; it is not skipped or converted
into a passing plugin check.

Resolve mise shims against the host installation before changing HOME, so the
native scenarios use the installed Codex instead of downloading another copy
into every throwaway sandbox.

Validated on 2026-11-11 with Codex 0.167.1:

| AI Memory | Scenario | Result |
| --- | --- | --- |
| Stock 3.4.2 | `codex-concurrent-context` | Fails as expected: ambiguous startup receives the foreign handoff |
| Stock 3.4.3 | `codex-concurrent-context` | Same failure, confirmed with the official release binary and its published SHA-256 |
| 3.4.3 with the local upstream isolation patch | `codex-concurrent-context` | Pass: native turn stops, exact resume succeeds, other run and handoff preserved |
| 3.4.3 with the same patch | `codex-daemon-context` | Pass: single-candidate recovery remains supported |

## Concurrency

Parallel scenarios require distinct Herdr sessions, ports, data dirs, and
`HOME`s: the session socket and the HTTP port are exclusive resources. The
plugin's registry supports concurrent updates across sessions; `session-isolation`
deliberately shares one config/database to verify server ownership. The runner
executes one scenario at a time; parallelizing would be possible by creating a complete
sandbox per process, but there is no gain that justifies it now.

## Cleanup

- **Docker**: each scenario runs in an ephemeral container; the runner forces
  `docker rm -f` in the `finally`, including on timeout. Nothing touches the
  host.
- **Native**: the sandbox is removed in the `finally`; servers are stopped and
  child processes are signaled. `--keep` preserves the directory and prints the
  path.
- The plugin `startup` hook runs whenever a sandbox server starts. It restores
  recorded work in the cold-restore scenarios and otherwise has no owned launches.

## Limitations

- The 28 plugin scenarios use fake harnesses and validate transport, layout,
  popup, and lifecycle. Both `codex-*` scenarios additionally validate the real
  Codex backend and native hooks; model output remains outside the suite.
- The PTY scenarios cover actual UI attach and the detach keyboard chord. Actions are validated by
  opening through `plugin action invoke` (`succeeded` log) and the confirmation
  flow is executed directly in the entrypoint with `stdin="y"`. Typing inside the
  popup and picker navigation with `j`/`k` remain outside these scenarios.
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
