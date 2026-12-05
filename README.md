<div align="center">
  <h1>Herdr AI Memory</h1>

  <p>AI Memory and Herdr in the same workflow, with a TUI and Vim-style shortcuts.</p>

  <p>
    <img alt="Version" src="https://img.shields.io/badge/version-0.8.0-2088FF" />
    <img alt="License" src="https://img.shields.io/badge/license-MIT-111111" />
    <a href="https://sonarcloud.io/summary/overall?id=MarlonPassos-git_herdr-ai-memory&amp;branch=main"><img src="https://sonarcloud.io/api/project_badges/measure?project=MarlonPassos-git_herdr-ai-memory&amp;branch=main&amp;metric=security_rating" alt="SonarQube Cloud security rating"></a>
    <a href="https://sonarcloud.io/summary/new_code?id=MarlonPassos-git_herdr-ai-memory&amp;branch=main"><img src="https://sonarcloud.io/api/project_badges/measure?project=MarlonPassos-git_herdr-ai-memory&amp;branch=main&amp;metric=alert_status" alt="SonarQube Cloud Quality Gate"></a>
  </p>
</div>

## Features

| Feature | Demo |
| --- | --- |
| **Workstream picker**<br>Search and open a workstream with Vim-style shortcuts. | <a href="docs/assets/features/demos/workstream-picker.gif"><img src="docs/assets/features/demos/workstream-picker.gif" width="460" alt="Type a search query and open the selected workstream in Neovim, agent, and shell panes"></a> |
| **Reconnect to Herdr**<br>Detach and reopen Herdr in the calling terminal with your panes and agents still running. | <a href="docs/assets/features/demos/reconnect.gif"><img src="docs/assets/features/demos/reconnect.gif" width="460" alt="Detach from Herdr and reconnect to the same running workspace"></a> |
| **Restore after a restart**<br>Resume managed workstreams and restore their layout after stopping and reopening Herdr. | <a href="docs/assets/features/demos/cold-restore.gif"><img src="docs/assets/features/demos/cold-restore.gif" width="460" alt="Stop the Herdr server, reopen it, and watch it restore the agent and editor"></a> |
| **Choose an AI Memory project**<br>Resolve overlapping project names once and reuse the saved choice for this checkout. | <a href="docs/assets/features/demos/choose-project.gif"><img src="docs/assets/features/demos/choose-project.gif" width="460" alt="Filter overlapping project names, select one, and open its workstream"></a> |
| **Switch agents**<br>Continue with Codex, Claude, or another supported harness in the same pane, with portable history. | <a href="docs/assets/features/demos/switch-agent.gif"><img src="docs/assets/features/demos/switch-agent.gif" width="460" alt="Switch a running workstream from Codex to Claude while keeping the Neovim pane"></a> |
| **Switch workstreams**<br>Open another existing or new workstream in the agent pane through the command palette. | <a href="docs/assets/features/demos/switch-workstream.gif"><img src="docs/assets/features/demos/switch-workstream.gif" width="460" alt="Choose Switch workstream and confirm a different workstream in the same pane"></a> |
| **Restart Fresh**<br>Start a new agent session in the current workstream and preserve its memory. | <a href="docs/assets/features/demos/restart-fresh.gif"><img src="docs/assets/features/demos/restart-fresh.gif" width="460" alt="Confirm Restart AI Agent Fresh and watch Codex restart in its original pane"></a> |
| **Run workstreams in parallel**<br>Create a Git branch, worktree, and Herdr workspace for a new workstream. | <a href="docs/assets/features/demos/create-worktree.gif"><img src="docs/assets/features/demos/create-worktree.gif" width="460" alt="Create a preview worktree and open it beside the original active workspace"></a> |
| **Terminate a managed run**<br>Verify the process before sending a signal and release its AI Memory lease. | <a href="docs/assets/features/demos/terminate-run.gif"><img src="docs/assets/features/demos/terminate-run.gif" width="460" alt="Confirm termination of the selected worktree run and see its pane return to the shell"></a> |

You can also manage workstreams directly with the AI Memory and Herdr CLIs.
The plugin brings common actions into the picker and command palette.

## Requirements

- Linux
- [Herdr](https://herdr.dev/) >= 0.8.0
- [Python](https://www.python.org/) >= 3.11
- [AI Memory](https://github.com/akitaonrails/ai-memory) >= 3.7.3 (client and server)
- [fzf](https://github.com/junegunn/fzf) >= 0.74
- [Neovim](https://neovim.io/)

> **Recommended:** have AI Memory already configured in the project (active
> project, hooks, and server). The full setup from scratch is in
> [Full Setup](docs/full-setup.md).

## Installation

<details>
<summary><strong>Via Herdr (recommended)</strong></summary>

```bash
herdr plugin install MarlonPassos-git/herdr-ai-memory
```

Herdr clones the managed checkout and validates the plugin manifest.

</details>

<details>
<summary><strong>Via Git (development)</strong></summary>

```bash
git clone https://github.com/MarlonPassos-git/herdr-ai-memory.git
cd herdr-ai-memory
python3 scripts/install-local
```

The installer links the checkout with `herdr plugin link`, creates the
`config.toml`, and installs the entrypoints in `~/.local/bin`. Details in
[CONTRIBUTING.md](CONTRIBUTING.md#local-installer).

</details>

## Usage

From a terminal in your checkout, including a Herdr pane:

```bash
herdr-ai-memory
```

In a standalone terminal, the launcher opens Herdr there and shows the workstream
picker, reusing a running session or asking which one to use. Create a separate
session with `herdr-ai-memory --new-session NAME`, or choose an existing one
directly with `--session NAME`. Run it again to reconnect to the session and agent. Inside a
Herdr pane, it opens the picker directly. Use Herdr's configured detach shortcut
to leave the interface and keep the work running. Closing the terminal also
preserves it. To finalize the run and close the workspace, use
`herdr-ai-memory-close-workspace` from a Herdr shell pane or its configured shortcut.
Controls, agent selection, Fresh, and worktree creation are in
[Commands and shortcuts](docs/commands.md).

## Agent integration

The plugin works without integration, but we recommend enabling the Herdr
integration with your agent (for example, Codex) to see the `idle`, `working`,
and `blocked` states in the panel:

- [Herdr integrations](https://herdr.dev/docs/integrations/)
- [AI Memory inside Herdr](https://github.com/akitaonrails/ai-memory/blob/main/docs/managed-workstreams.md#running-inside-herdr)

## Documentation

- [Full Setup](docs/full-setup.md)
- [Commands and shortcuts](docs/commands.md)
- [Configuration](docs/configuration.md)
- [Contributing guide](CONTRIBUTING.md)
- [Changelog](CHANGELOG.md)

## Contributing

Suggestions and fixes are welcome; see the
[contributing guide](CONTRIBUTING.md). Report problems in
[GitHub Issues](https://github.com/MarlonPassos-git/herdr-ai-memory/issues).

## License

Distributed under the [MIT license](LICENSE).
