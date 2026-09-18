# Changelog

All notable changes to this project will be documented in this file.

The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and
this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Changed

- Standardized all project text in English: documentation, plugin UI strings,
  test expectations, and managed keybinding descriptions.

### Known issues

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
