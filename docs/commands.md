# Commands and shortcuts

`prefix` is the value configured in Herdr. For example, with
`prefix = "ctrl+space"`, `prefix+f` means `Ctrl+Space` then `f`.

The workstream and harness pickers use Vim-style keys: `j`/`k` navigate, `l`
opens, `h`/`q` cancel, and `/` searches.

## Shortcuts

| Shortcut | Origin | Action |
|---|---|---|
| `prefix+f` | Installed by the plugin when `restart_fresh_action.enabled = true` | Confirms, adopts/finalizes the certified workspace run, and restarts its agent Fresh in the original pane |
| `prefix+a` | Installed by the plugin when `switch_agent_action.enabled = true` | Lists available harnesses, terminates the certified run, and starts the target in the same pane |
| `prefix+m` | Installed by the plugin | Opens the palette with the enabled pane commands |
| `prefix+c` | Suggested manual configuration | Opens the `herdr-ai-memory` launcher |
| `prefix+Backspace` | Suggested manual configuration | Runs `herdr-ai-memory-close-workspace` |

## Installation

| Command | Purpose |
|---|---|
| `herdr plugin install MarlonPassos-git/herdr-ai-memory` | Installs the version published by the Herdr marketplace |
| `python3 scripts/install-local` | Installs the local plugin, entrypoints, and managed bindings |
| `python3 scripts/install-local refresh` | Reapplies installation and configuration without duplicating artifacts |
| `python3 scripts/install-local repair` | Repairs links and managed bindings |
| `python3 scripts/install-local uninstall` | Removes only managed links and bindings and unlinks the local plugin |

## Public commands

| Command | Purpose |
|---|---|
| `herdr-ai-memory` | Opens the picker inside Herdr, or opens/reconnects Herdr in the calling terminal |
| `herdr-ai-memory --agent claude` | Chooses the initial picker agent for a new launch; reconnection keeps the existing agent |
| `herdr-ai-memory --session trabalho` | Connects to or restarts the existing `trabalho` session |
| `herdr-ai-memory --new-session experimento` | Creates a separate named session; refuses an existing name |
| `herdr-ai-memory-close-workspace` | Finalizes the managed run and closes the workspace after success |
| `python3 scripts/run_tests.py` | Runs the project's full suite |
| `python3 scripts/run_e2e.py {list,build,<scenario>}` | Runs E2E scenarios with real Herdr and AI Memory in Docker (see `docs/e2e.md`) |
| `python3 scripts/run_e2e.py <scenario> --sandbox native` | Runs the same scenarios without Docker, with the host binaries |

## Standalone terminals

Run `herdr-ai-memory` in an interactive terminal in the checkout. It opens the
Herdr interface in that terminal, with the same picker, layout, Fresh, agent
switching, palette, and worktree controls. Within an existing Herdr pane it
opens the picker without nesting another interface.

The command reuses the only running Herdr session, opening a workspace for the
checkout when needed. It does not create a separate session for every project.
When several sessions are running, choose one in the terminal selector. Stopped
sessions with recorded work for this checkout are also offered, so you can
restart them. If none is running and this checkout has no recorded session,
choose from the known stopped sessions; a fresh installation uses `default`.

Use `--new-session NAME` to create a separate session deliberately, or
`--session NAME` to connect to an existing one without the session selector.
These two options are mutually exclusive and are available only outside Herdr.
New names accept 1–64 ASCII letters, digits, dots, underscores, and hyphens,
except `.` and `..`.

The terminal reports the selected session. Session rows show their name,
running/stopped state, and recorded workstreams for this checkout (or project
names when the session has other managed work). Older automatic names are
shortened for display while retaining a distinguishing hash. Workspace rows
show workstream names, agents, and workspace IDs, for example
`chrome_e (codex) [w7]`. Selection always targets the original server and
workspace IDs.

The first call without managed work opens one picker. Subsequent calls in the
same session reconnect to recorded work, preserving the run, panes, and agent
even with `--agent`. Canonical Git paths keep symlinks and subdirectories on the
same checkout; worktrees and homonymous directories keep distinct workspaces.

Use Herdr's configured detach shortcut (`Ctrl+b`, then `q`, by default).
Closing the terminal also leaves the server and agent running.
Use `herdr-ai-memory-close-workspace` through the configured
Herdr shortcut to finalize work deliberately. After a full server stop,
reopening uses the plugin's certified startup restore.
Restore waits briefly for prompt subprocesses to finish and requires the same
shell, workspace, pane, and checkout before resuming. A restore failure leaves
the server running; retrying the command can reconcile the selected idle
workspace after the cause is resolved.

Partial pane context, unknown legacy ownership, unexpected topology, and
bootstrap failures return an error while preserving existing work. Retry after
correcting the reported cause. Legacy launches can be attributed while their
original run is live; unassigned records are never resumed from guessed pane IDs.

## Workstream picker

If several AI Memory projects match the checkout's project name, an additional
project selector appears first (AI Memory 3.3+). Choose the intended project with
the arrow keys and Enter; Escape cancels. Only projects you may write are
offered. The choice is remembered for this checkout and server. Later launches
and cold restores reuse the selected project without asking again. The
workstream controls and layout stay the same.

An unattended startup defers an unresolved collision. Run `herdr-ai-memory`
from a standalone terminal to choose the project and resume its recorded idle
panes, or open the picker inside Herdr. Older launches and unambiguous names
continue to work with AI Memory 2.6+.

| Key | Action |
|---|---|
| `j`/`k` | Navigate the list |
| `l`/`Enter` | Open |
| `a` | Choose an available agent |
| `f` | Toggle `Fresh: OFF/ON` |
| `w` | Toggle creation in the current checkout or in a new worktree |
| `x` | Terminate the `[in use]` row's run |
| `h`/`q` | Cancel |
| `n` | New workstream |
| `/` | Search |

The header shows the current agent. `a` opens a second list without losing the
row or the Fresh state; canceling keeps the previous agent. In search mode,
characters filter normally and `Esc` returns to normal mode.

### Codex profiles

When opening a Codex workstream for the first time, mark installed profiles with
`Tab` and confirm with `Enter`. Leave the list unmarked to use Default. For
multiple profiles, choose the primary profile. Its settings win on conflicts.
If only additional profiles disagree, choose which one supplies the conflicting
setting. `Esc` cancels before the workstream or worktree is created.

In the managed Codex pane, choose **Edit Codex profiles** from `prefix+m`.
The selector opens with the current profiles marked. For an active session,
confirm to sync and resume the same Codex conversation in that pane. If the
conversation is unavailable, the palette asks whether to start Fresh. A
recorded idle pane can launch immediately when no conversation needs to be
replaced. Selecting the same effective profiles leaves the run alone.

Fresh, resume and cold restore reuse the recorded selection. A workstream
previously opened with Default keeps that choice. Switch workstream recalls the
destination's selection when available and offers the picker for a new Codex
destination. [Configure the pane border](configuration.md#workstream-names-and-codex-profiles-on-pane-borders)
to show the primary profile followed by its additional profiles.

### Fresh and resume

The picker starts with `Fresh: ON`. In this mode, an available workstream runs
`--fresh`: it keeps the same workstream and memory but starts a new
Codex/Claude/other harness session. On an `[in use]` row, `l`/`Enter` asks for
confirmation, terminates and syncs the current run, and only opens the Fresh
session after success. On failure it returns to the list without starting a
duplicate process. `Fresh: OFF` resumes the existing native session and keeps
in-use rows blocked. The selection stays on the same row when toggling. New
workstream ignores the toggle because it already starts a new session.

`expired` runs are already terminated by AI Memory; there is no live session to
finalize. Fresh can start the next session, but it does not recover a transcript
that was never synced before expiry.

`x` asks for confirmation with the name and agent, finalizes the run, and returns
to the list. `prefix+Backspace` performs the same finalization and only closes
the workspace after success. On failure it keeps the workspace open with the
error. Canceling the `x` confirmation changes nothing in the process, pane,
database, or layout.

`Worktree: ON` applies only to `New workstream`; details are in
[Worktrees](#worktrees).

## Agent picker

| Key | Action |
|---|---|
| `a` | Opens the list of available agents on `PATH` |
| `j`/`k` | Navigate the list |
| `Enter` | Confirm the agent |
| `q`/`Esc` | Cancel and keep the current agent |

`agents = ["codex", "claude", "opencode"]` defines the allowlist and manual
order. Accepted aliases are normalized to the official AI Memory names. Agents
without a matching executable on `PATH` do not appear. `--agent` must belong to
the configured allowlist and be available.

## Worktrees

`Worktree: ON` applies only to `New workstream`. After entering the workstream
name, the picker suggests the same name for the branch; Enter accepts the
suggestion or the typed text chooses another valid branch (it may contain
segments such as `fix/login`, as long as `git check-ref-format --branch`
accepts it). Herdr creates the checkout from `HEAD` in its `worktrees.directory`,
opens the workspace without stealing focus, the plugin mounts the layout, and
only then focuses the new workspace. The workstream and the branch can have
different names. The picker uses the repository's existing parent workspace
when creating or opening a worktree, including from a second shell in the
same repository. Existing workstreams are not moved.

A failure after Herdr creates the worktree preserves the checkout/workspace for
inspection; the plugin does not remove the branch nor run a forced removal
automatically. Uncommitted changes from the source checkout do not enter the
worktree, whose default base is the current `HEAD`.

To open a checkout created by Codex, another harness, or Git, leave
`Worktree: OFF` and choose its **Open existing worktree** row. Each row shows
the checkout path, repository, and branch or detached commit. Herdr opens the
workspace or focuses it if it is already open. Any native chat keeps running
in its original tool.

To start a managed session, open the picker inside the target workspace and
choose **New workstream** or select one of that checkout's existing
workstreams. You can also select a linked workstream from the original
workspace. Use `f` to turn Fresh off when you want to continue its existing
native session. The plugin checks the recorded checkout and repository before
starting or restoring a managed agent. If either has changed, the diagnostic
shows the expected checkout and what the plugin found.

After resuming or losing context, run these commands in the agent's terminal
to identify the active checkout, the repository's shared Git directory, and
the current branch or detached commit.

```bash
git rev-parse --show-toplevel
git rev-parse --path-format=absolute --git-common-dir
git symbolic-ref --quiet --short HEAD || git rev-parse HEAD
```

The checkout path comes from the first command. Linked checkouts of the same
repository share the second path and retain separate AI Memory workstreams.
See [Worktree roots](configuration.md#worktree-roots) for optional directory
settings.

Install hooks with `repo-root` so linked worktrees resolve to the same AI
Memory project. If you use a custom workspace or project marker, make its
scope available from each checkout where the agent runs.

For Codex, run

```bash
ai-memory install-hooks --agent codex --apply --project-strategy repo-root
```

## Pane actions

### Restart AI Agent Fresh

`prefix+f` keeps the `Restart AI Agent Fresh` Action: it finalizes the certified
run and restarts the same harness with `--fresh`.

Plugin launches return to the shell after the agent exits, without AI Memory's
post-run harness menu. This also applies to agent switching and termination.
If a session launched before this fix is already waiting at `Select [q]:`,
choose `q` in the agent pane and then invoke Fresh again.

### Switch agent

`prefix+a` opens a list with the same harnesses as the picker
(`agent_selector`), with the current agent marked `(current)`. `f` toggles
`Fresh: OFF/ON` (default OFF), `Enter` confirms, choosing the current agent
cancels, and `q`/`Esc` cancels. Switching to another harness asks for
confirmation when an active run exists, terminates the certified run, and starts
the target in the same pane. With no active run but with a workspace record, it
starts the target directly. With `Fresh: OFF`, AI Memory resumes the target
harness's native session or injects the workstream's portable history;
`Fresh: ON` forces a new session.

### Command palette

`prefix+m` opens the palette with the enabled pane commands. `Enter` runs and
`q`/`Esc` cancels. It always offers `Switch workstream`; `Restart AI Agent Fresh`
and `Switch agent` appear when their respective Actions are enabled.

### Switch workstream

Choose `Switch workstream` from `prefix+m` to reuse the managed agent pane for
another task. Pick an inactive workstream from the current checkout or press
`n` to create one. The current workstream is omitted. `a` chooses the agent,
starting with the current one when available. Existing destinations resume with
`Fresh: OFF` by default; `f` toggles a new native session. `h`/`q` cancels the
picker, and Ctrl-C cancels a new-name prompt.

When the source run is active, confirmation terminates and syncs it before
starting the destination. An already finished run switches directly. The editor,
terminal, layout, and Herdr workspace stay in place. Destinations with an active
run or a launch registered in another pane are refused before terminating the
source. Worktree creation and destination termination are unavailable here.

The new workstream replaces the old pane assignment after its launch command
is submitted successfully. The previous workstream remains in AI Memory and can
be resumed later. This palette command is available independently of the Fresh
and agent-switch Action toggles.

If a failed restart has already lost the pane assignment, focus the empty agent
pane and select `Switch workstream` to choose the workstream explicitly. The
pane must be an idle shell beside a running Neovim pane in the same checkout.
The command records this new selection and reuses the existing layout; active
workstreams in other panes stay unavailable. Toggle `f` on before selecting to
start Fresh.

Fresh restart and agent switching retain their certified pane assignment after
finalization, so a failed relaunch can be retried. Restarting a finished
workstream does not require stopping other workstreams in the same checkout.
After confirmed termination, pane actions wait briefly for the shell to finish
its prompt hooks before submitting the next command. The wait is bounded and
refuses a changed checkout, a replaced shell, or a pane that stays occupied.

## Confirmations

The `[y/N]` prompt answers with a single key, without Enter: `y`/`Y` confirms,
`n`/`N` cancels, and `Esc` cancels. Other keys and terminal combinations are
ignored. Piped input keeps accepting one `y` line. It applies to the picker
confirmations (Fresh and `x`), Restart AI Agent Fresh, Switch agent, and
Switch workstream.

After an action fails, Enter or Esc closes the error notice. Mouse, focus,
and arrow events are ignored without echoing their terminal escape sequences.

## Configuration

The plugin's `config.toml` (database, agent, allowlist, and Action toggles) is
documented in [Configuration](configuration.md), along with the Herdr
keybindings and the environment precedence.

## Repository identity and resumption

Named workstreams belong to `(workspace, project, repository fingerprint,
worktree fingerprint)`, and the repository fingerprint derives from the Git
remotes. If the remote changes during the session (for example, the agent adds
`origin`), the old name starts responding 404 on `--workstream`. Before
relaunching, Fresh and Switch agent query `ai-memory workstreams --json` in the
checkout; when the name is no longer selectable, the plugin recreates the
workstream with `--new` in the same pane and warns in the popup, instead of
terminating the agent and leaving the pane without a process.

Resumption runs `ai-memory run --executable <harness-executable>
--workspace <workspace> --project <project>
--workstream <name> [--fresh] <agent>`. Creation uses the same scope arguments
with `--new <name>`. The chosen agent applies to new, resume, and Fresh,
including a switch after confirmed termination of an active run. `--agent`
defines the initial selection; without the argument, the configuration decides.
The plugin does not accept arbitrary native arguments or `--yolo`. Managed
Codex launches in linked worktrees use `--no-daemon` so startup and resume
hooks receive the current run's identity. Codex launches in the primary
checkout use its default daemon behavior. The minimum supported AI Memory
version, 2.6.0, fixes shared-daemon recovery for a single eligible run
([#987](https://github.com/akitaonrails/ai-memory/issues/987)). With multiple
eligible runs in one checkout, official AI Memory 3.4.2 and 3.4.3 can still
deliver an unrelated project handoff
([#2194](https://github.com/akitaonrails/ai-memory/issues/2194)). The plugin uses
the official binary and does not install a patched build.

The layout reproduces `hdl`: 85% top, 15% bottom terminal, 70% editor of the top,
and 30% agent. The original pane starts `nvim .`; the right pane receives
`HERDR_AGENT=<agent>`; focus stays on the editor.

## Internal entrypoints

| Command | Use by Herdr |
|---|---|
| `herdr-ai-memory-picker` | Picker popup process |
| `herdr-ai-memory-workspace-closed` | `workspace.closed` event |
| `herdr-ai-memory-restore` | `startup` hook that rehydrates idle panes after reboot |
| `herdr-ai-memory-restart-fresh-action` | `restart-codex-fresh` plugin Action |
| `herdr-ai-memory-restart-fresh-confirm` | Fresh confirmation modal popup |
| `herdr-ai-memory-switch-agent-action` | `switch-agent` plugin Action |
| `herdr-ai-memory-switch-agent-confirm` | Agent switch selection and confirmation popup |
| `herdr-ai-memory-palette-action` | `command-palette` plugin Action |
| `herdr-ai-memory-palette` | Command palette popup process |
