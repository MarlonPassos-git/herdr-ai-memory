# Full Setup

Guide to configure AI Memory, Herdr, and the plugin from scratch. For day-to-day
commands, see [Commands and shortcuts](commands.md); for the plugin
configuration file, see [Configuration](configuration.md).

## 1. AI Memory

The plugin does not replace AI Memory: it lists and resumes workstreams that
already exist in the project. Configure AI Memory first, following the
[project README](https://github.com/akitaonrails/ai-memory).

```bash
ai-memory init          # initialize the data dir
ai-memory status        # check version, database, and paths
```

Install the hooks for the agents you use. With `--project-strategy repo-root`,
linked worktrees share the same project:

```bash
ai-memory install-hooks --agent codex --apply --project-strategy repo-root
ai-memory install-hooks --agent claude-code --apply --project-strategy repo-root
```

The recommended way to start a harness is `ai-memory run`, which installs the
hooks automatically on first execution and keeps continuity across harnesses.
See
[managed workstreams](https://github.com/akitaonrails/ai-memory/blob/main/docs/managed-workstreams.md).

## 2. Herdr

1. Install Herdr: [herdr.dev/docs/install](https://herdr.dev/docs/install/).
2. Install the integration for your agent to have `idle`, `working`, and
   `blocked` states in the panel:

```bash
herdr integration install codex
herdr integration install claude
```

See [Herdr integrations](https://herdr.dev/docs/integrations/) and
[AI Memory inside Herdr](https://github.com/akitaonrails/ai-memory/blob/main/docs/managed-workstreams.md#running-inside-herdr).

## 3. Plugin

```bash
herdr plugin install MarlonPassos-git/herdr-ai-memory
```

Herdr clones the managed checkout and validates the manifest. To develop from
the source, see the
[contributing guide](../CONTRIBUTING.md#local-installer).

## 4. Shortcuts

The local installer registers `prefix+f`, `prefix+a`, and `prefix+m` in
`~/.config/herdr/config.toml`. Suggested manual configuration:

| Shortcut | Command |
|---|---|
| `prefix+c` | `herdr-ai-memory` |
| `prefix+Backspace` | `herdr-ai-memory-close-workspace` |

Details in [Configuration](configuration.md#herdr-keybindings).

## 5. First use

Inside a Herdr pane:

```bash
herdr-ai-memory
```

- `n` creates a workstream in the current checkout (or in a new worktree with
  `w`).
- `l`/`Enter` resumes the agent session or starts Fresh.
- `a` switches the agent and `f` toggles Fresh.

The `hdl` layout opens the editor (`nvim .`), the agent, and the terminal. See
[Commands and shortcuts](commands.md).

## 6. Diagnostics

```bash
ai-memory status
herdr plugin config-dir marlonpassos.herdr-ai-memory
herdr plugin log list --plugin marlonpassos.herdr-ai-memory
```

If the picker lists nothing, confirm that AI Memory has workstreams in the
checkout (`ai-memory workstreams --json`) and that the `database_path` in
`config.toml` points to the right database.

## References

- [AI Memory](https://github.com/akitaonrails/ai-memory) and
  [managed workstreams](https://github.com/akitaonrails/ai-memory/blob/main/docs/managed-workstreams.md)
- [Herdr: plugins](https://herdr.dev/docs/plugins/) and
  [integrations](https://herdr.dev/docs/integrations/)
- [Commands and shortcuts](commands.md) and [Configuration](configuration.md)
