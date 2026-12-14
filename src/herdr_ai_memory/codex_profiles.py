"""Discover installed Codex profiles and prepare one private native profile."""

import hashlib
import json
import os
import re
import secrets
import stat
import subprocess
import tempfile
import tomllib
from collections.abc import Callable, Mapping
from datetime import date, datetime, time
from pathlib import Path

from .confirmation import confirm
from .errors import PluginError
from .models import (
    CODEX_PROFILE_PREFIX,
    CodexProfiles,
    is_installed_codex_profile,
)

_SUFFIX = ".config.toml"
_OCCUPIED_COMPOSITION = "occupied composition name"


# Only schema keys may appear in diagnostics. Dynamic identifiers such as
# server names, skill paths and environment variables stay private.
_PROFILE_FIELDS = frozenset({
    "model", "model_provider", "model_providers", "model_reasoning_effort", "plan_mode_reasoning_effort",
    "service_tier", "personality", "mcp_servers", "plugins", "skills", "skills.config", "hooks",
    "projects", "approval_policy", "sandbox_mode", "sandbox_workspace_write", "permissions", "features",
    "agents", "tools", "notice", "notice.model_migrations", "tui", "tui.status_line", "tui.terminal_title",
    "tui.theme", "tui.vim_mode_default", "tui.animations", "tui.screen_reader_detection_done",
    "tui.model_availability_nux",
})


class ProfileConflict(PluginError):
    """A private profile differs from its verified configuration."""

    selection: CodexProfiles | None = None

    def __init__(self, fields: set[str]):
        self.fields = {field if field in _PROFILE_FIELDS else "other" for field in fields}
        super().__init__(f"Codex profile changed: {', '.join(sorted(self.fields))}; "
                         "expected the saved settings", code="codex_profile_selection_unavailable")


def codex_home(environment: Mapping[str, str] = os.environ) -> Path:
    configured = environment.get("CODEX_HOME")
    home = Path(environment.get("HOME") or Path.home())
    return (Path(configured).expanduser() if configured else home / ".codex").resolve()


def discover_profiles(home: Path) -> dict[str, Path]:
    """Read the current catalog, preferring real files to their aliases."""
    profiles = {}
    seen = set()
    try:
        candidates = sorted(home.glob(f"*{_SUFFIX}"),
                            key=lambda path: (path.is_symlink(), path.name.casefold(),
                                              path.name != path.name.casefold(), path.name))
        for path in candidates:
            name = path.name.removesuffix(_SUFFIX)
            if not is_installed_codex_profile(name):
                continue
            try:
                info = path.stat()
                identity = info.st_dev, info.st_ino
                if not stat.S_ISREG(info.st_mode) or identity in seen or not _read_profile(path):
                    continue
            except (OSError, ValueError):
                continue
            seen.add(identity)
            profiles[name] = path
    except OSError as error:
        raise PluginError("Codex profiles: could not read the catalog") from error
    return dict(sorted(profiles.items(), key=lambda item: item[0].casefold()))


def prepare_profiles(home: Path, names: tuple[str, ...], *, cwd: Path | None = None,
                     keep_installed_name: bool = False) -> CodexProfiles:
    """Prepare profiles or preserve the native name of an already-running legacy selection."""
    if not names:
        return CodexProfiles()
    catalog = discover_profiles(home)
    selected = set(names)
    if len(selected) != len(names) or not selected.issubset(catalog):
        raise PluginError("Codex profiles: the selection changed on disk; reopen the selector")
    names = tuple(name for name in catalog if name in selected)
    try:
        configs = [_profile_settings(_read_profile(catalog[name])) for name in names]
        if not all(configs):
            raise ValueError("empty profile")
        merged = _merge(configs, ())
        # Live legacy certification must keep the native name already passed to Codex.
        inherited = {} if keep_installed_name else _inherited_mcp_transports(home, merged)
        _add_mcp_transports(merged, inherited)
        contents = _encode_profile(merged)
        if _encode_profile(tomllib.loads(contents.decode("utf-8"))) != contents:
            raise ValueError("TOML round trip changed the configuration")
    except (OSError, ValueError) as error:
        raise PluginError("Codex profiles: could not prepare valid TOML for the selection") from error
    if len(names) > 1 or inherited:
        selection = _save_composition(home, names, contents)
    else:
        selection = CodexProfiles(names, names[0], hashlib.sha256(contents).hexdigest(), str(home))
    if cwd is not None:
        validate_profiles(selection, cwd)
    return selection


def _save_composition(home: Path, names: tuple[str, ...], contents: bytes) -> CodexProfiles:
    digest = hashlib.sha256(contents).hexdigest()
    selection = CodexProfiles(names, CODEX_PROFILE_PREFIX + digest, digest, str(home))
    path = home / (selection.identifier + _SUFFIX)
    try:
        _publish(_snapshot_path(path), contents, lambda existing: existing == contents)
        _publish(path, contents, lambda existing: _check_composition(contents, existing))
    except ProfileConflict as error:
        error.selection = selection
        error.code = "codex_profile_composition_unavailable"
        raise
    except (OSError, ValueError) as error:
        raise PluginError(f"Codex profiles {selection.label!r}: could not save or reuse the composed profile",
                          code="codex_profile_composition_unavailable") from error
    return selection


def interactive_profiles(selection: CodexProfiles, cwd: Path,
                         reader: Callable[[str], str] | None = None) -> CodexProfiles | None:
    """Return a checked selection, or None if the user declines a separate restored copy."""
    try:
        require_profiles(selection)
        return selection
    except ProfileConflict as error:
        if not error.fields <= {"skills", "skills.config", "plugins"}:
            raise
        if not confirm(f"{error}. Restore all saved settings in a separate profile "
                       "and leave the edited file intact? [y/N] ", reader):
            return None
        approved = error.fields

    # The file may have changed while the confirmation was open.
    try:
        require_profiles(selection)
        return selection
    except ProfileConflict as error:
        if error.fields != approved:
            raise
    home = Path(selection.home)
    path = home / (selection.identifier + _SUFFIX)
    try:
        contents = _verified_snapshot(path, selection.digest)
        config = tomllib.loads(contents.decode("utf-8"))
        _add_mcp_transports(config, _inherited_mcp_transports(home, config))
    except (OSError, ValueError) as error:
        raise PluginError("Codex profiles: could not verify the saved snapshot",
                          code="codex_profile_selection_unavailable") from error
    # Distinguish the restored copy from the occupied content-addressed path.
    restored = f"# Restored copy {secrets.token_hex(16)}\n".encode() + _encode_profile(config)
    result = _save_composition(home, selection.names, restored)
    validate_profiles(result, cwd)
    return result


def _verified_snapshot(path: Path, digest: str) -> bytes:
    contents = _private_contents(_snapshot_path(path))
    if hashlib.sha256(contents).hexdigest() != digest:
        raise ValueError("composition snapshot changed")
    return contents


def require_profiles(selection: CodexProfiles | None, *, unchanged: bool = False) -> None:
    """Check that the exact saved composition or installed profile is available."""
    if selection is None or not selection.names:
        return
    path = Path(selection.home) / (selection.identifier + _SUFFIX)
    try:
        if selection.identifier == selection.names[0]:
            installed = _profile_settings(_read_profile(path)) if path.is_file() else {}
            if not installed or (unchanged and hashlib.sha256(_encode_profile(installed)).hexdigest()
                                 != selection.digest):
                raise ValueError("empty or missing profile")
        else:
            _require_managed_profile(path, _verified_snapshot(path, selection.digest))
    except (OSError, ValueError) as error:
        raise PluginError(f"Codex profiles {selection.label!r}: expected available profiles; "
                          "reopen Edit Codex profiles to prepare a new selection",
                          code="codex_profile_selection_unavailable") from error


def validate_profiles(selection: CodexProfiles, cwd: Path) -> None:
    """Let Codex parse the selected config without starting a session or any MCP server."""
    require_profiles(selection, unchanged=True)
    if selection.home is None:
        return
    profile = ["-p", selection.identifier] if selection.names else []
    try:
        result = subprocess.run(
            ["codex", *profile, "mcp", "list", "--json"], cwd=cwd,
            env={**os.environ, "CODEX_HOME": selection.home}, check=False, timeout=15,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
        )
    except (OSError, subprocess.TimeoutExpired) as error:
        raise PluginError("Codex profiles: could not validate the selection with Codex") from error
    if result.returncode:
        raise PluginError(f"Codex profiles {selection.label!r}: Codex rejected the configuration")


def _read_profile(path: Path) -> dict:
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise ValueError("expected a regular profile file")
        return tomllib.load(handle)


def _merge(values: list, path: tuple) -> object:
    if len(values) == 1:
        return values[0]
    if path == ("skills", "config"):
        entries = [_skill_entries(value) for value in values]
        if all(entry is not None for entry in entries):
            return list(_merge(entries, path).values())
    if all(isinstance(value, dict) for value in values) and _compatible_tables(values, path):
        grouped = {}
        for table in values:
            for key, value in table.items():
                grouped.setdefault(key, []).append(value)
        return {key: _merge(items, (*path, key)) for key, items in grouped.items()}
    return values[0]


def _skill_entries(value: object) -> dict | None:
    if not isinstance(value, list):
        return None
    entries = {}
    for entry in value:
        if not isinstance(entry, dict):
            return None
        identity = next(((key, entry[key]) for key in ("path", "name")
                         if isinstance(entry.get(key), str)), None)
        if identity is None or identity in entries:
            return None
        entries[identity] = entry
    return entries


def _compatible_tables(values: list, path: tuple) -> bool:
    if len(path) != 2 or path[0] != "mcp_servers":
        return True
    transports = {key for value in values for key in ("command", "url") if key in value}
    return len(transports) < 2


def _inherited_mcp_transports(home: Path, config: dict) -> dict[str, tuple[str, str]]:
    servers = config.get("mcp_servers")
    if not isinstance(servers, dict):
        return {}
    incomplete = [name for name, server in servers.items()
                  if isinstance(server, dict) and not ({"command", "url"} & server.keys())]
    if not incomplete:
        return {}
    try:
        base = _read_profile(home / "config.toml").get("mcp_servers", {})
    except FileNotFoundError:
        return {}
    if not isinstance(base, dict):
        return {}
    inherited = {}
    for name in incomplete:
        server = base.get(name)
        if not isinstance(server, dict):
            continue
        transports = [(key, server[key]) for key in ("command", "url") if key in server]
        if len(transports) == 1 and isinstance(transports[0][1], str) and transports[0][1]:
            inherited[name] = transports[0]
    return inherited


def _add_mcp_transports(config: dict, inherited: dict[str, tuple[str, str]]) -> None:
    # Codex config/batchWrite validates the profile itself before the effective config.
    for name, (key, value) in inherited.items():
        config["mcp_servers"][name][key] = value


def _encode_profile(config: dict) -> bytes:
    return "".join(f"{_toml_string(key)} = {_toml_value(value)}\n"
                   for key, value in sorted(config.items())).encode("utf-8")


def _toml_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False).replace(chr(127), r"\u007f")


def _toml_value(value: object) -> str:
    if isinstance(value, dict):
        return "{ " + ", ".join(f"{_toml_string(key)} = {_toml_value(item)}"
                                for key, item in sorted(value.items())) + " }"
    if isinstance(value, list):
        return "[" + ", ".join(map(_toml_value, value)) + "]"
    if isinstance(value, str):
        return _toml_string(value)
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, (datetime, date, time)):
        return value.isoformat()
    raise ValueError("unsupported TOML type")


def _snapshot_path(path: Path) -> Path:
    return path.with_name(f".{path.name.removesuffix(_SUFFIX)}.toml")


def _private_contents(path: Path) -> bytes:
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        info = os.fstat(handle.fileno())
        if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
                or info.st_uid != os.getuid()):
            raise ValueError("expected a private profile file")
        return handle.read()


def _require_managed_profile(path: Path, contents: bytes) -> None:
    snapshot = tomllib.loads(contents.decode("utf-8"))
    inherited = _inherited_mcp_transports(path.parent, snapshot)
    if not inherited:
        _publish(path, contents, lambda existing: _check_composition(contents, existing))
        return

    # Keep older launch identifiers and their verified snapshots. Complete only
    # the active file, carrying forward Codex's saved interface and model state.
    _add_mcp_transports(snapshot, inherited)
    completed = _encode_profile(snapshot)
    try:
        existing = _private_contents(path)
    except FileNotFoundError:
        _publish(path, completed, lambda current: _check_composition(completed, current))
        return
    completed_changes = _composition_changes(completed, existing)
    if not completed_changes:
        return
    original_changes = _composition_changes(contents, existing)
    if original_changes:
        # A legacy file can legitimately have either transport layout.
        # Report an MCP conflict only if neither layout matches its servers.
        if "mcp_servers" not in original_changes:
            completed_changes.discard("mcp_servers")
        raise ProfileConflict(completed_changes)
    active = tomllib.loads(existing.decode("utf-8"))
    _add_mcp_transports(active, inherited)
    with tempfile.TemporaryDirectory(dir=path.parent, prefix=".herdr-ai-memory-") as directory:
        with tempfile.NamedTemporaryFile(dir=directory, delete=False) as replacement:
            replacement.write(_encode_profile(active))
            replacement.flush()
            os.fsync(replacement.fileno())
        current = _private_contents(path)
        if current == existing:
            os.replace(replacement.name, path)
        elif _composition_changes(completed, current):
            raise ValueError("composition changed while restoring its MCP transports")


def _token(value: object) -> bool:
    return isinstance(value, str) and bool(value) and value.isprintable() and not any(c.isspace() for c in value)


def _normalize_preferences(expected: dict, current: dict) -> None:
    # Models advertise their own effort and speed identifiers.
    for key in ("service_tier", "plan_mode_reasoning_effort"):
        if key not in current or _token(current[key]):
            _restore_defaults(expected, current, key)
    # Unlike model-specific identifiers, Codex parses personality as an enum.
    if current.get("personality") in (None, "none", "friendly", "pragmatic"):
        _restore_defaults(expected, current, "personality")

    effort = "model_reasoning_effort"
    if effort not in current or _token(current[effort]):
        # A standalone model replacement still needs a migration record.
        if "model" not in current or (_token(current["model"]) and effort in current):
            _restore_defaults(expected, current, "model")
        _restore_defaults(expected, current, effort)


def _normalize_interface(expected: dict, current: dict) -> None:
    original = expected.get("tui", {})
    active = current.get("tui", {})
    if not isinstance(original, dict) or not isinstance(active, dict):
        return
    for key in ("status_line", "terminal_title"):
        items = active.get(key)
        if items is None or (isinstance(items, list) and all(_token(item) for item in items)):
            _restore_defaults(original, active, key)
    if "vim_mode_default" not in active or isinstance(active["vim_mode_default"], bool):
        _restore_defaults(original, active, "vim_mode_default")
    theme = active.get("theme")
    if theme is None or (isinstance(theme, str) and theme.strip() and theme.isprintable()):
        _restore_defaults(original, active, "theme")
    if active:
        current["tui"] = active


def _check_composition(contents: bytes, existing: bytes) -> bool:
    changes = _composition_changes(contents, existing)
    if changes:
        raise ProfileConflict(changes)
    return True


def _composition_changes(contents: bytes, existing: bytes) -> set[str]:
    if contents == existing:
        return set()
    expected, current = (tomllib.loads(value.decode("utf-8")) for value in (contents, existing))
    if not current:
        raise ValueError("empty managed profile")
    expected_tui = expected.get("tui", {})
    keep_animations = isinstance(expected_tui, dict) and "animations" in expected_tui
    _normalize_preferences(expected, current)
    _normalize_interface(expected, current)
    _normalize_model_migration(expected, current)
    _normalize_trust_decisions(expected, current)
    _profile_settings(current, keep_animations)
    return _changed_fields(expected, current)


def _changed_fields(expected: dict, current: dict) -> set[str]:
    # Compare TOML types exactly (Python considers True and 1 equal). Never
    # include user-provided table names, paths, environment keys or values.
    fields = set()
    for key in expected.keys() | current.keys():
        before, after = expected.get(key), current.get(key)
        if before is not None and after is not None and _toml_value(before) == _toml_value(after):
            continue
        if (key in ("skills", "tui", "notice") and isinstance(expected.get(key, {}), dict)
                and isinstance(current.get(key, {}), dict)):
            nested = _changed_fields(before or {}, after or {})
            if nested:
                fields.update(f"{key}.{field}" for field in nested)
                continue
        fields.add(key if "." not in key else "other")
    return fields


def _normalize_trust_decisions(expected: dict, current: dict) -> None:
    # Codex saves trust decisions into the active profile. Ignore only new
    # records in the comparison, leaving the saved decisions on disk.
    _remove_added_records(expected, current, "projects", _is_project_trust)
    hooks = current.get("hooks")
    expected_hooks = expected.get("hooks", {})
    if not isinstance(hooks, dict) or not isinstance(expected_hooks, dict):
        return
    if _remove_added_records(expected_hooks, hooks, "state", _is_hook_trust) and not hooks and "hooks" not in expected:
        del current["hooks"]


def _remove_added_records(expected: dict, current: dict, key: str,
                          matches: Callable[[str, object], bool]) -> bool:
    original = expected.get(key, {})
    active = current.get(key)
    if not isinstance(original, dict) or not isinstance(active, dict):
        return False
    added = active.keys() - original.keys()
    for name in added:
        if matches(name, active[name]):
            del active[name]
    if added and not active and key not in expected:
        del current[key]
        return True
    return False


def _is_project_trust(path: str, record: object) -> bool:
    return Path(path).is_absolute() and record in (
        {"trust_level": "trusted"}, {"trust_level": "untrusted"},
    )


def _is_hook_trust(identifier: str, record: object) -> bool:
    if not identifier or not isinstance(record, dict) or record.keys() != {"trusted_hash"}:
        return False
    digest = record["trusted_hash"]
    return isinstance(digest, str) and re.fullmatch(r"sha256:[0-9a-f]{64}", digest) is not None


def _normalize_model_migration(expected: dict, current: dict) -> None:
    # The Codex 0.172 startup prompt records the migration and saves the new model and effort.
    notice = current.get("notice")
    expected_notice = expected.get("notice", {})
    if not isinstance(notice, dict) or not isinstance(expected_notice, dict):
        return
    migrations = notice.get("model_migrations")
    if not isinstance(migrations, dict) or not all(isinstance(target, str) for target in migrations.values()):
        return

    original, active = expected.get("model"), current.get("model")
    if active != original:
        effort = current.get("model_reasoning_effort")
        if not _is_migrated_model(original, active, migrations):
            return
        if effort != expected.get("model_reasoning_effort") and not _token(effort):
            return
        _restore_defaults(expected, current, "model", "model_reasoning_effort")

    if "model_migrations" in expected_notice:
        notice["model_migrations"] = expected_notice["model_migrations"]
    else:
        del notice["model_migrations"]
        if not notice and "notice" not in expected:
            del current["notice"]


def _restore_defaults(expected: dict, current: dict, *keys: str) -> None:
    for key in keys:
        if key in expected:
            current[key] = expected[key]
        else:
            current.pop(key, None)


def _is_migrated_model(original: object, active: object, migrations: dict[str, str]) -> bool:
    if not _token(active):
        return False
    if original is None:
        # A composition without a model can inherit the migration source from the base config.
        return any(source != active and target == active for source, target in migrations.items())
    for _ in migrations:
        if not isinstance(original, str) or original not in migrations:
            return False
        original = migrations[original]
        if original == active:
            return True
    return False


def _profile_settings(config: dict, keep_animations: bool = False) -> dict:
    # Codex 0.172 writes first-run TUI state back to the active profile.
    tui = config.get("tui")
    if not isinstance(tui, dict):
        return config
    if (not keep_animations and tui.get("animations") is False
            and tui.get("screen_reader_detection_done") is True):
        tui.pop("animations")
    if isinstance(tui.get("screen_reader_detection_done"), bool):
        tui.pop("screen_reader_detection_done")
    nux = tui.get("model_availability_nux")
    if isinstance(nux, dict) and all(type(count) is int for count in nux.values()):
        tui.pop("model_availability_nux")
    if not tui:
        config.pop("tui")
    return config


def _publish(path: Path, contents: bytes, matches: Callable[[bytes], bool]) -> None:
    try:
        existing = _private_contents(path)
    except FileNotFoundError:
        pass
    else:
        if not matches(existing):
            raise ValueError(_OCCUPIED_COMPOSITION)
        return

    # Linking a complete file publishes it atomically without replacing a user
    # file or a composition referenced by another launch.
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix=".herdr-ai-memory-") as handle:
        handle.write(contents)
        handle.flush()
        os.fsync(handle.fileno())
        try:
            os.link(handle.name, path)
        except FileExistsError:
            if not matches(_private_contents(path)):
                raise ValueError(_OCCUPIED_COMPOSITION)
