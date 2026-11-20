# Local Herdr fork preference

This workstation temporarily prefers the personal Herdr fork as of 2026-10-30.
The change originated in this project while aligning Alacritty's vi-mode keys
with Herdr's copy mode.

- Fork: <https://github.com/MarlonPassos-git/herdr>
- Implementation: <https://github.com/MarlonPassos-git/herdr/pull/1>
- Reference: <https://github.com/shibayu36/herdr/pull/3>
- Upstream proposal: <https://github.com/herdrdev/herdr/discussions/587>
- Installed build: release 0.9.5, commit `ac00ff4`.

## Active configuration

`~/.local/bin/herdr` is a relative symlink to `herdr-fork` in the same directory.
Both the shell and desktop environment resolve it before `/usr/bin/herdr`.
Herdr AI Memory already discovers `herdr` through `PATH` when no
`HERDR_BIN_PATH` is supplied, so no machine-specific Python change is needed.
Existing server-provided `HERDR_BIN_PATH` values continue to identify that
server's executable.

`Super+Ctrl+Enter` explicitly launches the fork through
`omarchy-launch-terminal`. The personal and work entries in the Omarchy menu
also explicitly select the fork. These are local settings, not packaged
Omarchy changes.

`Ctrl+Shift+Space` still routes to the foreground Herdr client's copy mode.
The helper at `~/.config/hypr/scripts/herdr-copy-mode.py` recognizes both
`herdr` and `herdr-fork`. The following marked block in
`~/.config/herdr/config.toml` supplies the copy behavior:

```toml
copy_mode_cancel = ["i", "ctrl+c", "q"]
copy_mode_copy = ""
copy_mode_copy_selection = "y"
```

Inside copy mode, `y` copies and clears the selection while keeping navigation
active; `i` or Ctrl+C exits. Outside Herdr, the shortcut retains the terminal's
own action. The other shared movement and search commands retain their defaults.

## Existing sessions

Closing a terminal window detaches its client; it does not necessarily stop the
server or its agents. The fork reports the currently running 0.9.1 server as
endpoint-compatible, and its workspace API was checked successfully. Reopening
through the configured launchers selects the fork's TUI; an existing server
continues using its original binary until it is stopped and started again.

When all workloads in a session may be ended, explicitly stopping that session
and reopening it through `herdr` starts the fork server. Do not stop servers just
to change copy-mode keys: stopping a server terminates its pane processes.

The local changes do not rewrite launch records, AI Memory runs, or leases.

## Return to the packaged Herdr

Remove only the local preference and marked overrides, preserving later edits:

```bash
python3 - <<'PY'
from pathlib import Path

home = Path.home()
link = home / ".local/bin/herdr"
if link.is_symlink() and link.readlink() == Path("herdr-fork"):
    link.unlink()

for relative, begin, end in [
    (".config/hypr/bindings.lua", "-- BEGIN local-herdr-fork", "-- END local-herdr-fork"),
    (".config/herdr/config.toml", "# BEGIN local-herdr-fork: Alacritty-style copy mode",
     "# END local-herdr-fork: Alacritty-style copy mode"),
]:
    path = home / relative
    text = path.read_text()
    if begin in text:
        start = text.index(begin)
        stop = text.index(end, start) + len(end)
        path.write_text(text[:start] + text[stop:].lstrip("\n"))

menu = home / ".config/omarchy/extensions/omarchy-menu.jsonc"
text = menu.read_text()
menu.write_text(text.replace(str(home / ".local/bin/herdr-fork") + " --session ",
                             "herdr --session "))
PY
hyprctl reload
hyprctl configerrors
hash -r
herdr --version
```

The copy-shortcut helper may keep recognizing both executable names. The fork
binary can remain installed for future use. Reopened clients then use the
packaged Herdr; server replacement remains a separate lifecycle operation.

Backups created before this switch use the suffix
`.bak.local-herdr-fork-20261030-144146` beside each edited local configuration
file. Prefer the targeted rollback above when other settings have changed.

To update the fork, build its checkout and reinstall the release executable.
The official `herdr update` command is not the fork's build/install workflow.
