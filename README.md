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

![Herdr AI Memory workstream picker](docs/assets/picker.gif)

## Features

- Opens or reconnects Herdr in the calling terminal, keeping existing agents and panes.
- Restores the managed layout and workstreams after a Herdr server restart.
- Opens a TUI with the workstreams of the current checkout: search, keyboard navigation, and confirmations.
- Remembers your project choice when AI Memory finds overlapping project names.
- Vim-style navigation and actions: `j`/`k`, `l`/`Enter`, `h`/`q`, and `/` to search.
- Switches the agent in the same pane, keeping the layout and the open Neovim instance.
- Reuses the agent pane for another existing or new workstream through `Switch workstream` in the command palette.
- Restarts the agent in the same pane with `Restart Fresh`, starting a new session in the same workstream and preserving its memory.
- Creates a worktree, branch, and Herdr workspace to run several workstreams in parallel.
- Resumes Codex, Claude, and other harness sessions, with portable history across them.
- Terminates runs only after verifying the process, releasing the lease safely.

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
