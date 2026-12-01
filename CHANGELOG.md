# Changelog

All notable changes to this project will be documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and
this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Added

- Select one or more installed Codex profiles and edit the selection from the
  command palette. Fresh and restore reuse saved profiles. Herdr can display
  the selection on the pane border.
- Open or focus an existing Git worktree from the picker, including detached
  checkouts and worktrees created outside Herdr. The picker shows the repository,
  checkout path, and branch or commit. Starting an agent is a separate action.
- Add `codex-concurrent-context` E2E coverage for ambiguous shared-daemon startup,
  exact native-session resume, and isolation from another task's project handoff.
- Recover ambiguous AI Memory project names through an explicit project choice
  on AI Memory 3.3+. Remember the UUID per checkout and server, and preserve it
  through launch, resume, Fresh, switching, close and cold restore.
- `Switch workstream` in the command palette reuses the managed agent pane for
  another existing or new workstream, preserving the editor and layout. Active
  source runs require confirmed finalization; occupied destinations are refused.
- Launch from a standalone terminal into a checkout-specific Herdr session in
  that same terminal. Repeated calls reconnect to existing panes and agents,
  including worktrees already opened in another Herdr session. Detaching or
  closing the terminal keeps managed work running in the background.

### Changed

- Reuse running Herdr sessions across checkouts instead of creating one per
  project. Offer explicit session choices and `--new-session NAME` /
  `--session NAME`, with readable state, workstream, and agent labels.
- Require AI Memory 2.6.0+. Codex uses its default daemon in the primary checkout
  and `--no-daemon` in linked worktrees so its hooks receive the current managed
  run's identity.
- Verify the Git checkout and the agent shell's working directory before
  launching, resuming, switching agents, or restoring a managed workstream.
- Standardized all project text in English: documentation, plugin UI strings,
  test expectations, and managed keybinding descriptions.
- Bind launch provenance, actions, close hooks, and cold restore to the owning
  Herdr server. Legacy records require live certification before attribution;
  unknown ownership remains preserved and is skipped by cold restore.
- Serialize bootstrap and checkout mutations, and lock atomic registry updates
  so simultaneous calls cannot duplicate initial pickers or lose other launches.

### Fixed

- Reuse the repository's existing parent workspace when creating or opening
  worktrees from another workspace in the same repository.
- Wait for transient shell prompt activity during cold restore while preserving
  shell, pane, workspace, and checkout validation. Explain that a failed startup
  leaves the server available for a reconnection attempt.
- Defer cold restore when a project name still needs a choice, and reconcile
  its recorded idle panes after selection. Finalize ID-pinned orphan sessions
  through the official run-bound SessionEnd hook without resolving an ambiguous
  project name or closing another project's session.
- Reopen an inactive workstream selected from an idle terminal even when an
  unassigned legacy launch record exists. Create a new session-scoped launch
  without reusing the old pane, and keep picker errors visible until dismissed.
- Wait for the pane's shell to finish preparing its prompt after agent exit,
  so switching to a new workstream or restarting Fresh does not stop after
  finalization. Apply the same bounded wait when relaunching an already finished
  run or rechecking after finalization, revalidating pane, checkout, and shell identity.
- Preserve certified pane assignments when Fresh restart or agent switching
  finalizes a run but its relaunch fails. Finished workstreams can restart while
  other workstreams remain active. Already unassigned idle agent panes can be
  reused through an explicit `Switch workstream` selection beside Neovim.
- Locate the adjacent editor during pane recovery and restore, instead of
  mistaking the agent pane for its own neighbor.
- Keep workstreams visible when reopening the picker from another terminal
  after AI Memory stores the project under its repository-derived name.
  Resolve its recorded canonical and legacy names within the same workspace.
- Recover the database-backed project scope when a live managed run has lost
  its launch record, allowing Fresh restart without weakening process validation.
- Ignore mouse, focus, and arrow escape sequences while dismissing action errors,
  preventing terminal events from appearing as raw text in the popup.
- Accept the Codex `--no-daemon` launch option during lifecycle certification
  so Fresh restart can terminate the verified run before relaunching it.
- Select each harness's canonical `--executable` so AI Memory 2.6's post-run
  menu cannot delay Fresh restart, agent switching, or graceful termination.
  Legacy launches remain certifiable; arbitrary executable overrides are refused.

### Known issues

- Official AI Memory 3.4.2/3.4.3 can deliver another task's project handoff when
  shared-daemon startup recovery has multiple eligible runs in one checkout
  ([upstream #2194](https://github.com/akitaonrails/ai-memory/issues/2194)).
  `codex-concurrent-context` detects this failure and records startup observations;
  the plugin keeps using the official binary.
- The README demo GIF (`docs/assets/picker.gif`) still shows the Portuguese UI
  and needs to be re-recorded.

## [0.8.0] - 2026-09-18

### Added

- Modal selector that filters AI Memory workstreams by the current checkout and
  opens the `hdl` layout (editor, agent, and terminal) in Herdr.
- Resumption of existing sessions or start of a Fresh session for Codex, Claude,
  and other supported harnesses.
- Worktree, branch, and Herdr workspace creation to run new workstreams in
  parallel, with resumption from linked worktrees.
- Fail-closed termination from the selector (`x`) and the close shortcut
  (`prefix+Backspace`), validating process, pane, workspace, and lease before
  signaling and releasing the lease through the official AI Memory API.
- Pane actions `Restart AI Agent Fresh` (`prefix+f`) and `Switch agent`
  (`prefix+a`), with single-key confirmations and session continuity.
- Pane command palette (`prefix+m`).
- Rehydration of managed panes and workstreams after reboot, without duplicating
  processes on detach/reattach or live handoff.
- Read-only SQLite database and lifecycle mutations exclusively through the
  official AI Memory API.
- Execution with Python and the standard library, without third-party Python
  dependencies.
