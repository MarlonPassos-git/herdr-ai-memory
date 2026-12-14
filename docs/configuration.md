# Configuration

The workstation's temporary Herdr fork preference and rollback procedure are
recorded in [Local Herdr fork preference](local-fork.md).

The plugin reads `config.toml` from the directory returned by
`herdr plugin config-dir marlonpassos.herdr-ai-memory`. The local installer
creates the file with the default values when it does not exist.

## Full file

```toml
database_path = "/home/marlonpassos/.local/share/ai-memory/db/memory.sqlite"

[agent_selector]
default = "codex"
auto_detect = true

[restart_fresh_action]
enabled = true

[switch_agent_action]
enabled = true
```

### `database_path`

Path to the AI Memory SQLite used to list workstreams. The plugin opens the
database in read-only mode; adjust the path for another Linux account after
installation.

### `[agent_selector]`

- `default`: initial picker agent (`codex` by default). The command-line
  `--agent` overrides this value.
- `auto_detect = true`: offers only supported agents whose executable is on
  `PATH`.
- `agents = ["codex", "claude"]`: allowlist and manual order. It requires the
  executables to be installed and the `default` to belong to the list.

Accepted aliases are normalized to the official AI Memory names.

### `[restart_fresh_action]` and `[switch_agent_action]`

`enabled = false` removes the managed binding (`prefix+f` or `prefix+a`) and
makes the Action refuse to run; in the switch case, the item also disappears
from the palette. Herdr plugin v1 keeps the Actions declared in the manifest
visible even when the feature is disabled.

## Remembered project selections

The plugin stores explicit choices for ambiguous project names in `projects.json`
beside its `config.toml`. Bindings are private to the server URL (including its
mount), AI Memory workspace and requested project, canonical checkout, Git
repository location, and remotes. Another checkout or changed repository identity
requires its own choice. Credentials are not stored in this file.

The UUID is carried in `launches.json` so existing launches keep their selected
project through resume, Fresh, agent/workstream switching, close and restore.
The official AI Memory CLI rechecks the selected scope before reuse; a revoked
permission or unreachable server does not silently select another project.

## Herdr keybindings

The `prefix+f`, `prefix+a`, and `prefix+m` bindings are managed by the local
installer in `~/.config/herdr/config.toml`, in blocks marked
`herdr-ai-memory`. Suggested manual configuration:

| Shortcut | Command |
|---|---|
| `prefix+c` | `herdr-ai-memory` |
| `prefix+Backspace` | `herdr-ai-memory-close-workspace` |

## Codex profile files

The picker reads installed `<name>.config.toml` files from `CODEX_HOME` or
`~/.codex`. It refreshes the catalog every time the profile selector opens.
A single profile normally uses its installed name. Multiple profiles and
profiles that inherit an MCP server's `command` or `url` from `config.toml`
use a private, content-addressed profile in the same Codex home. Including
the inherited transport lets Codex save settings such as the default model
to that profile. The reserved name starts with `herdr-ai-memory-`. The plugin
keeps a private snapshot to verify the profile. Keep both files while a saved
launch may reuse the selection.

Codex can change the service tier, reasoning effort (including plan mode),
personality, theme, status line, terminal title and Vim default. Model-specific
tier and effort identifiers can change without a plugin update. A replacement
model needs an explicit effort or a recorded migration. Clearing an effort
while keeping the same model is supported.

The plugin checks other settings independently. Changes to MCP commands,
sandbox policy, approval policy or hook definitions block reuse even when
preferences also changed. See [profile recovery](commands.md#codex-profiles)
for skill and plugin conflicts.

## Workstream names and Codex profiles on pane borders

The plugin publishes `ai_memory_workstream` pane metadata after a successful
launch, resume, Fresh restart, agent switch, workstream switch or cold restore.
Switching workstreams replaces the value in the same agent pane. Explicitly
terminating a certified run clears the token; a metadata failure warns without
undoing a successful launch or termination. Other plugins' tokens, manual pane
names and agent identity are preserved.

The optional `codex_profiles` token lists the selected profiles. Default omits
the token. The plugin clears it after terminating a profiled run or switching
the pane to a different agent.

To display both tokens beside the agent, configure Herdr's `config.toml`:

```toml
[ui]
pane_title_tokens = ["agent", "$ai_memory_workstream", "$codex_profiles"]
```

This displays titles such as `codex · feature-name · front + sds` on the top border. It
requires the pane-title-token implementation from the personal Herdr fork
([PR #3](https://github.com/MarlonPassos-git/herdr/pull/3)); stock Herdr can
receive metadata without displaying it on pane borders. Missing workstream
values are skipped. New launches report automatically; already running panes
need a label refresh or the next managed relaunch. This setting does not start
or restart agents.

## Worktree roots

Set the directory for new Herdr worktrees in Herdr's own configuration file.
[Herdr worktree configuration](https://herdr.dev/tui/docs/configuration/#worktrees)

```toml
[worktrees]
directory = "~/worktrees/herdr"
```

In the Codex desktop app, set **Settings > Worktrees > Worktree root** to
`~/worktrees/codex`. For clients without a documented root setting, use their
native location. [Codex worktree configuration](https://developers.openai.com/codex/app/worktrees)

These settings apply to new checkouts. The picker discovers existing checkouts
through Git, including those outside either directory. Each tool keeps its own
cleanup policy. Codex may remove eligible managed checkouts under that policy
even after you have opened them in Herdr.

## Environment

Automatic sessions use the existing Herdr global configuration and plugin
configuration. They share the configured AI Memory database and credentials;
no additional Git checkout or memory database is created by reconnecting.

Inside Herdr, the authoritative `HERDR_SOCKET_PATH` selects the server ahead of
`HERDR_SESSION`. External bootstrap discards inherited server selectors and
chooses the checkout's recorded session or its stable automatic name. Agent and
AI Memory environment variables are preserved. Session configuration directory
names and sockets are obtained through the official Herdr CLI.

The AI Memory URL and bearer use `AI_MEMORY_*` environment variables first (for
example, `AI_MEMORY_SERVER_URL`), then the `config.toml` next to the data dir.
In v2, the bearer can also come from `<data-dir>/auth-token`, with lower
precedence. Security details in
[CONTRIBUTING.md](../CONTRIBUTING.md#security-and-compatibility).
