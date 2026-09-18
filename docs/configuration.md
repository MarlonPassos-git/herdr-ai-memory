# Configuration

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

## Herdr keybindings

The `prefix+f`, `prefix+a`, and `prefix+m` bindings are managed by the local
installer in `~/.config/herdr/config.toml`, in blocks marked
`herdr-ai-memory`. Suggested manual configuration:

| Shortcut | Command |
|---|---|
| `prefix+c` | `herdr-ai-memory` |
| `prefix+Backspace` | `herdr-ai-memory-close-workspace` |

## Environment

The AI Memory URL and bearer use `AI_MEMORY_*` environment variables first (for
example, `AI_MEMORY_SERVER_URL`), then the `config.toml` next to the data dir.
In v2, the bearer can also come from `<data-dir>/auth-token`, with lower
precedence. Security details in
[CONTRIBUTING.md](../CONTRIBUTING.md#security-and-compatibility).
