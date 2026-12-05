# Contributing to Herdr AI Memory

Setup, verification, architecture, and publishing guide for the plugin. To
install and use it, see the [README](README.md) and the
[command reference](docs/commands.md).

## Requirements

- Linux;
- Python 3.11+ — the project uses the standard library only, without third-party
  dependencies;
- Herdr 0.8+ and AI Memory 3.7.3+ (client and server) to exercise the plugin manually;
- Neovim, fzf 0.74+, and the chosen harness on `PATH` (`codex` by default) for
  the full workflows.

## Setup

For the complete step-by-step guide (AI Memory, Herdr, and plugin), see
[docs/full-setup.md](docs/full-setup.md).

```bash
git clone https://github.com/MarlonPassos-git/herdr-ai-memory.git
cd herdr-ai-memory
python3 scripts/install-local
```

### Local installer

What `python3 scripts/install-local` does:

- links the checkout with `herdr plugin link` and leaves the plugin enabled;
- creates `$(herdr plugin config-dir marlonpassos.herdr-ai-memory)/config.toml`
  only when absent;
- creates the `herdr-ai-memory`, `herdr-ai-memory-picker`,
  `herdr-ai-memory-close-workspace`, and `herdr-ai-memory-workspace-closed`
  entrypoints in `~/.local/bin` only when the paths are free or already point
  correctly;
- does not install or update AI Memory and does not change the Omarchy
  configuration, `prefix+c`, or the `hdl` layout.

The `refresh`, `repair`, and `uninstall` subcommands are in
[docs/commands.md](docs/commands.md#installation).

### AI Memory hooks

To exercise the workflows with AI Memory, install the hooks with the
`repo-root` strategy:

```bash
ai-memory install-hooks --agent codex --apply --project-strategy repo-root
ai-memory install-hooks --agent claude-code --apply --project-strategy repo-root
```

## Structure

```text
src/herdr_ai_memory/   # implementation: config, read-only database, lifecycle,
                       # processes, registry, agents, selectors, and pane actions
bin/                   # public launcher herdr-ai-memory
scripts/               # manifest entrypoints, installer, and runners
__tests__/             # unittest suite (unit and integration)
e2e/                   # opt-in suite with real Herdr and AI Memory
docs/                  # command reference and E2E documentation
```

The contract with Herdr is in `herdr-plugin.toml` and is validated by
`__tests__/manifest.integration.spec.py`.

## Verification

```bash
python3 scripts/run_tests.py
python3 -m compileall -q src bin scripts
uvx --from ruff==0.17.6 ruff check .
```

The suite uses `unittest`, a temporary SQLite database, and fakes at the
subprocess boundaries; it never writes to the real database nor starts an agent.
CI runs the tests and compilation on Python 3.11 and 3.13 and checks lint with
Ruff. To enable the SonarQube Cloud job, set the GitHub Actions repository
variable `SONAR_CI_ENABLED` to `true` and add the `SONAR_TOKEN` repository
secret. The job generates branch coverage from the same test suite on Python
3.11 and analyzes pushes to `main` and pull requests from the repository.

End-to-end tests are opt-in and separate: they use real Herdr and AI Memory in a
Docker image with pinned versions (or `--sandbox native`). See
[docs/e2e.md](docs/e2e.md):

```bash
python3 scripts/run_e2e.py list      # available scenarios
python3 scripts/run_e2e.py build     # build the image (once)
python3 scripts/run_e2e.py doctor    # validate the sandbox
```

### README demos

Store feature GIFs under `docs/assets/features/demos/` and link each thumbnail
to the full GIF. Record real interactions with a disposable Herdr session and
AI Memory server, using demo harnesses when the focus is on plugin behavior.
Review the opening state, actions, and outcome before exporting. Keep clips
short and check readability and file size after conversion.

## Conventions

- Python 3.11+ and the standard library only; do not add third-party
  dependencies.
- Tests in `__tests__/{name}.{unit|integration}.spec.py`, at the lowest level
  that proves the changed behavior.
- All project text in English: user-facing text (popups, messages, README,
  docs), identifiers, docstrings, and commits.
- Commits follow Conventional Commits.
- The workstream SQLite database is read-only; lifecycle mutations use the
  official AI Memory HTTP API.
- Validation errors report the field, the invalid value, and the expected
  format, without exposing credentials.

## Architecture and guarantees

### Fail-closed lifecycle

The plugin records every launch it makes, binding the workstream, checkout,
Herdr server socket, workspace, pane, and agent. A live run's missing record is
only rebuilt when the process and pane of the current workspace pass the
complete validation. Finalization for a relaunch retains this certified record,
allowing retries when command submission fails.
After termination, a bounded idle-shell poll allows prompt hooks to finish.
Each poll rechecks the workspace pane and checkout; a changed shell PID aborts
the handoff without submitting another command or signaling that shell.

For an already inactive pane without a record, `Switch workstream` accepts a new
explicit selection only in the focused idle shell beside a running Neovim pane
in the same checkout. This starts a new managed launch with the selected scope;
it does not infer a finished workstream's old ownership or signal other runs.

Recovery preserves a live run's project scope from the read-only database.
When the launch uses a project alias that differs from the stored name, the
official `ai-memory workstreams --json` listing must confirm the exact active
workstream ID before the record is saved or the process is interrupted.

This enables fail-closed termination:

1. confirm the launch record and the full identity of the active run;
2. validate the lease hostname/PID, `/proc`, CWD, argv, process group, the pane
   shell ancestry, and the IDs exported by AI Memory to the agent;
3. send `Ctrl-C` to the pane and wait for the wrapper to exit normally;
4. if needed, revalidate the identity before `SIGTERM` and again before
   `SIGKILL`;
5. query the identity on the official endpoint and use
   `POST /workstream/runs/{run_id}/cancel` to release the lease;
6. keep the popup open with progress or error and refresh the list after
   success.

A reused PID, unreadable process, diverging pane, another workspace, or another
checkout are refused without sending signals. When the verified process belongs
to another workspace, the error reports the ID and the command to focus it. A
missing process is treated as a stale lease by the official run identity and the
current checkout, even when an old local record does not exist.

If `Ctrl-C` terminates the agent but leaves the wrapper and lease active, a still
recorded launch allows state recovery: the plugin validates argv, checkout,
pane, ancestry, and PID, finalizes the exact native session by ID, and only then
signals the orphaned group. The shell's current foreground process receives no
interrupt. Without a record, recovery remains fail-closed.

### Recovery and restore

Herdr 0.8 exposes the official post-event hook `workspace.closed`. The plugin
uses the hook only as lease recovery after the teardown performed by Herdr
itself. The hook is not a graceful termination and does not import a transcript.
Closing/detaching a window and `Super+W` do not emit `workspace.closed`;
therefore they do not trigger recovery.

Herdr limitation: the hook runs after closing. Herdr already applies its
HUP → TERM → KILL sequence to the runtimes; the hook cannot delay or veto the
close to give the wrapper extra time. Truly graceful termination is available on
`x`, while the pane still exists. The post-close hook only confirms that the
process is gone and releases the lease; if the process persists, it fails closed
instead of signaling an unverifiable target.

After a full restart, Herdr restores only workspaces, panes, directories, and
layout; arbitrary processes do not survive. The plugin's official `startup` hook
reconciles the recorded launches after that restore. It only runs `nvim .` and
`ai-memory run --workstream ... <agent>` when the expected panes exist in the
same workspace/checkout and are provably on an idle shell. Before resuming, an
active lease whose local PID has already disappeared is canceled through the
official AI Memory API. On detach/reattach and live handoff, live processes make
reconciliation a no-op. Old records without `editor_pane_id` are migrated by the
spatial relationship of the `hdl` layout (pane to the left of the agent).

### Terminal bootstrap and server ownership

`bootstrap.py` resolves the canonical checkout and reuses a running session.
If several servers are running, or a stopped server owns recorded work for the
checkout, the caller chooses the destination. With no candidates it offers known
stopped sessions or starts `default` on a fresh installation. `--session NAME`
selects an existing server; `--new-session NAME` deliberately creates a separate
one. Existing automatic session names and socket ownership remain valid.
Session rows show state and recorded work; workspace rows show workstream names
and agents. A hidden ID field maps selections to original sockets/workspaces.
It starts the headless server with an explicit `--session`, waits for the official
startup hook, verifies workspace topology, opens the initial plugin popup, and
attaches the UI with the calling terminal's descriptors. It never synthesizes
pane environment variables or starts AI Memory outside the picker.

`sessions.py` centralizes socket precedence and discovery. `HerdrClient` carries
the resolved server target, and `LaunchRegistry` keys records by canonical API
socket, checkout, and workstream. Registry writes hold an independent Linux file
lock across read/modify/atomic-replace; checkout locks serialize launch and
lifecycle operations. Bootstrap has a separate global lock so discovery across
checkouts cannot create duplicate servers and startup restore can acquire the
checkout lock. A pending picker token prevents repeated attaches
from opening another popup while the initial selection is still running.

Old records remain unassigned until the original live process passes socket,
lease, argv, checkout, ancestry, pane, and agent certification. A conditional
migration preserves concurrent changes. Cold restore skips unassigned records;
topology or local pane ID coincidence alone cannot certify a server. All close
events and restores use a session-scoped registry view.

`pane_readiness.py` shares pane/checkout validation and bounded idle polling
between lifecycle handoffs and cold restore. Restore pins the shell PID before
preflight and refuses a replacement shell or a busy pane after the wait. It
never interrupts a foreground command to make a restored pane available.

### Security and compatibility

- SQLite opens with the URI `mode=ro` and `PRAGMA query_only`.
- The expected schema is validated before the query; an incompatible change
  fails explicitly.
- Project lookup accepts the current name and the `canonical_name` and
  `legacy_name` aliases within the selected workspace.
  Ambiguous keys require an explicit selection from the official writable
  project candidates. The selected UUID is persisted per
  checkout/server/repository identity and carried through scope, provenance,
  listing, launch, restore and process certification. The official CLI checks
  current permissions and checkout fingerprints before reusing a binding.
  Unattended restore defers unresolved selections; it never picks the first
  candidate. Older name-only launches remain certifiable.
- Queries use parameters and no mutable statement.
- A new name must match `^[a-z0-9][a-z0-9._-]{0,63}$` and be unique in the
  checkout.
- A run is disabled only when `state = active` and the lease has not expired
  yet.
- Every release uses the official AI Memory HTTP endpoint; there is no `UPDATE`
  or `DELETE` in the plugin code.
- URL and bearer use the `AI_MEMORY_*` environment first, then `config.toml`
  next to the data dir corresponding to the configured SQLite. In v2, the
  bearer can also come from `<data-dir>/auth-token`, with lower precedence and
  without appearing in argv.
- The preflight validates every executable, config, and database before changing
  the layout.
- A pre-process failure closes only the panes created by the plugin, in reverse
  order.

The workstream SQLite remains an internal interface for read-only listing and
selection. The official listing `ai-memory workstreams --json` confirms whether
the recorded name is still selectable before relaunching. It does not include
the active-run state/identity required by fail-closed termination; discovery and
termination keep using the read-only SQLite and the official cancellation
endpoint.

### AI Memory 2.6 integration review

The later [AI Memory 3.4 review](docs/ai-memory-3.4-review.md) records the
concurrent-run context incident and the upstream correction required to keep
shared-daemon startup isolated between tasks.

Reviewed the installed 2.6.1 CLI and the 2.6.2 release on 2026-10-09. The
plugin required AI Memory 2.6.0+ at the time of this review.

| Surface | Integration decision |
| --- | --- |
| Post-run harness menu ([#975](https://github.com/akitaonrails/ai-memory/pull/975)) | Launch with the canonical `--executable` from the existing harness map. This is the documented way to keep custom-executable runs from offering the menu, so the plugin can restart or switch without waiting and escalating. The option predates 2.6. |
| Codex shared-daemon recovery ([#987](https://github.com/akitaonrails/ai-memory/issues/987)) | 2.6.0 recovers the sole eligible live run within the authorized checkout and operator scope. Launch Codex with its default daemon behavior; certify legacy launches with `--no-daemon` for lifecycle operations. Multiple eligible runs can still receive unrelated handoffs on official 3.4.2/3.4.3 ([#2194](https://github.com/akitaonrails/ai-memory/issues/2194)); the upstream fix shipped in 3.4.6. The current scenario verifies context refusal and handoff preservation on 3.7.3. |
| `workstreams --json` / `POST /workstream/recent` | Keep the official CLI for project-scope verification and SQLite for active-run discovery. The public summaries lack run IDs, lease owners, lease expiry, and checkout paths. Calling HTTP directly also requires repository/worktree fingerprints already owned by the CLI. |
| `GET /workstream/runs/{id}` and `POST .../cancel` | Keep the official status-before-cancel flow. Cancellation releases a lease; it does not stop the local process or import its transcript. Process and pane certification remain necessary. |
| `finalize-session --session-id` | Keep exact-ID finalization for recorded orphan recovery. It owns session scope, operator filtering, and synthetic SessionEnd delivery, avoiding a second implementation in the plugin. |
| `--require-server` / `AI_MEMORY_RUN_REQUIRE_SERVER=true` | On 2.6, an unreachable server otherwise starts the harness without a managed lease. The plugin now passes `--require-server` on every managed launch. |
| Read-only `/api/v1`, `memory_briefing`, session observations, and named run profiles | Useful for a future memory-status pane or multiple-account configuration. They do not replace the current workstream lifecycle, and no new UI or credential configuration is needed for this fix. |

Contracts and behavior are documented in the upstream
[managed-workstream guide](https://github.com/akitaonrails/ai-memory/blob/v2.6.2/docs/managed-workstreams.md),
[workstream HTTP types](https://github.com/akitaonrails/ai-memory/blob/v2.6.2/crates/ai-memory-core/src/workstream.rs),
and [read-only API reference](https://github.com/akitaonrails/ai-memory/blob/v2.6.2/docs/frontend-api.md).

The native `codex-daemon-context` scenario reproduces the stale environment in
one real persistent Codex backend. With Codex 0.162.0 it passes on AI Memory
2.6.1 and 2.6.2, while 2.2.2 fails to deliver the second workstream's context.
See [the scenario and version matrix](docs/e2e.md#codex-shared-daemon-context)
for the command, assertions, and limits of this validation.

### AI Memory 3.3 project selection

ID-selected commands use `--project-id=UUID` instead of `--project NAME`.
The equals form works around the missing value-option entry in 3.3.0's
`delimit_run_native_args` parser ([upstream feature #1834](https://github.com/akitaonrails/ai-memory/pull/1834)).
Never treat a cached binding as authority: discovery and launch must still be
accepted by the server, and certification checks the stored database project
ID and `scope_by_id` alongside the exact wrapper arguments.

For an ID-pinned orphan, `finalize-session` in 3.3.0 still resolves by name and
has no ID selector. The plugin instead sends the official synchronous
`POST /hook/batch` SessionEnd with `managed_run`, after verifying the remote
run/native-session identity and authorized checkout-local workstream listing.
The server's pinned hook checks the active lease, operator, project write access,
agent, checkout and exact linked native session. The batch must acknowledge a
committed end before any orphan signal is sent; policy/permission/collision drops
fail closed. Name-based orphans retain exact-ID CLI finalization.

`project-id-recovery` validates populated legacy collisions, remembered choice,
real Herdr launch and cold restore, exact process certification, and native
session finalization without closing the other project's session. It uses the
real 3.3+ CLI/server and disposable project metadata, with a fake harness.

## Publishing and releases

1. Review the user-facing notes under `[Unreleased]` in the [changelog](CHANGELOG.md).
2. Run `python3 scripts/release.py prepare X.Y.Z` from the repository root.
   This updates the manifest, Python version, and README badge and moves the
   pending notes into a dated release section. Use `--date YYYY-MM-DD` to
   override the date when preparing a release in advance.
3. Review the diff, run `python3 scripts/run_tests.py`, and merge the release
   commit into `main`. Wait for CI on that commit.
4. Create the annotated tag on the release commit and push it deliberately.

   ```bash
   git tag -a vX.Y.Z RELEASE_COMMIT -m "Herdr AI Memory vX.Y.Z"
   git push origin refs/tags/vX.Y.Z
   ```

The release workflow runs on version tags. It verifies that the tagged commit
belongs to `main`, checks all four version locations, runs the test suite, and
publishes the matching changelog section to [GitHub Releases](https://github.com/MarlonPassos-git/herdr-ai-memory/releases).
The Herdr marketplace indexes public repositories with the `herdr-plugin`
topic and a valid manifest on the default branch.

When raising `min_herdr_version`, run the E2E with the corresponding pinned
version (`--herdr-version`) and update the sandbox versions. Renovate proposes
these updates (see `renovate.json`).
