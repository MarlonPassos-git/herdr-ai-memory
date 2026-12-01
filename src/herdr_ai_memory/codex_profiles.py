"""Discover installed Codex profiles and prepare one private native profile."""

from collections.abc import Callable, Mapping
from datetime import date, datetime, time
import hashlib
import json
import os
from pathlib import Path
import stat
import subprocess
import tempfile
import tomllib

from .errors import PluginError
from .models import CODEX_PROFILE_PREFIX, CodexProfiles, is_codex_session_id, is_installed_codex_profile

_SUFFIX = ".config.toml"
_REASONING_EFFORTS = ("none", "minimal", "low", "medium", "high", "xhigh", "ultra")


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
            except (OSError, UnicodeError, ValueError):
                continue
            seen.add(identity)
            profiles[name] = path
    except OSError as error:
        raise PluginError("Codex profiles: could not read the catalog") from error
    return dict(sorted(profiles.items(), key=lambda item: item[0].casefold()))


def prepare_profiles(home: Path, names: tuple[str, ...], resolve: ConflictResolver,
                     *, cwd: Path | None = None) -> CodexProfiles:
    """Use the installed files and validate the derived profile before launch."""
    if not names:
        return CodexProfiles()
    catalog = discover_profiles(home)
    if len(set(names)) != len(names) or any(name not in catalog for name in names):
        raise PluginError("Codex profiles: the selection changed on disk; reopen the selector")
    try:
        configs = [(name, _profile_settings(_read_profile(catalog[name]))) for name in names]
        if any(not config for _, config in configs):
            raise ValueError("empty profile")
        merged = _merge(configs, names[0], (), resolve)
        contents = _encode_profile(merged)
        if _encode_profile(tomllib.loads(contents.decode("utf-8"))) != contents:
            raise ValueError("TOML round trip changed the configuration")
    except (OSError, UnicodeError, ValueError) as error:
        raise PluginError("Codex profiles: could not prepare valid TOML for the selection") from error
    digest = hashlib.sha256(contents).hexdigest()
    identifier = names[0] if len(names) == 1 else CODEX_PROFILE_PREFIX + digest
    selection = CodexProfiles(names, identifier, digest, str(home))
    if len(names) > 1:
        path = home / (identifier + _SUFFIX)
        try:
            _publish(_snapshot_path(path), contents, lambda existing: existing == contents)
            _publish(path, contents, lambda existing: _matches_composition(contents, existing))
        except (OSError, UnicodeError, ValueError) as error:
            raise PluginError(f"Codex profiles {selection.label!r}: could not save or reuse the composed profile",
                              code="codex_profile_composition_unavailable") from error
    if cwd is not None:
        validate_profiles(selection, cwd)
    return selection


def require_profiles(selection: CodexProfiles | None, *, unchanged: bool = False) -> None:
    """Check that the exact saved composition or installed profile is available."""
    if selection is None or not selection.names:
        return
    path = Path(selection.home) / (selection.identifier + _SUFFIX)
    try:
        if len(selection.names) == 1:
            installed = _profile_settings(_read_profile(path)) if path.is_file() else {}
            if not installed or (unchanged and hashlib.sha256(_encode_profile(installed)).hexdigest()
                                 != selection.digest):
                raise ValueError("empty or missing profile")
        else:
            contents = _private_contents(_snapshot_path(path))
            if hashlib.sha256(contents).hexdigest() != selection.digest:
                raise ValueError("composition snapshot changed")
            _publish(path, contents, lambda existing: _matches_composition(contents, existing))
    except (OSError, UnicodeError, ValueError) as error:
        raise PluginError(f"Codex profiles {selection.label!r}: expected available profiles; "
                          "reopen Edit Codex profiles to prepare a new selection") from error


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


def has_codex_session(home: Path, checkout: Path, session_id: str | None) -> bool:
    """Verify the expected native rollout exists in this Codex home and checkout."""
    if not is_codex_session_id(session_id):
        return False
    try:
        rollouts = list((home / "sessions").glob(f"*/*/*/rollout-*-{session_id}.jsonl"))
        if len(rollouts) != 1:
            return False
        with rollouts[0].open(encoding="utf-8") as handle:
            meta = json.loads(handle.readline(1_048_576))
        payload = meta.get("payload", {}) if isinstance(meta, dict) else {}
        return (isinstance(meta, dict) and meta.get("type") == "session_meta" and isinstance(payload, dict)
                and payload.get("id") == session_id and isinstance(payload.get("cwd"), str)
                and Path(payload["cwd"]).resolve(strict=True) == checkout)
    except (OSError, ValueError, RuntimeError):
        return False


def _read_profile(path: Path) -> dict:
    fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
    with os.fdopen(fd, "rb") as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            raise ValueError("expected a regular profile file")
        return tomllib.load(handle)


def _merge(values: list[tuple[str, object]], primary: str, path: tuple[str, ...],
           resolve: ConflictResolver) -> object:
    if len(values) == 1:
        return values[0][1]
    if path == ("skills", "config") and all(_skill_entries(value) is not None for _, value in values):
        entries = [(name, _skill_entries(value)) for name, value in values]
        return list(_merge(entries, primary, path, resolve).values())
    if all(isinstance(value, dict) for _, value in values) and _compatible_tables(values, path):
        grouped = {}
        for name, table in values:
            for key, value in table.items():
                grouped.setdefault(key, []).append((name, value))
        return {key: _merge(items, primary, (*path, key), resolve) for key, items in grouped.items()}
    preferred = next((name for name, _ in values if name == primary), None)
    if preferred is None:
        variants = {}
        for name, value in values:
            variants.setdefault(_toml_value(value), name)
        if len(variants) == 1:
            return values[0][1]
        choices = tuple(variants.values())
        preferred = resolve(_key_label(path), choices)
        if preferred not in choices:
            raise PluginError("Codex profiles: expected a listed conflict resolution")
    return next(value for name, value in values if name == preferred)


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


def _compatible_tables(values: list[tuple[str, object]], path: tuple) -> bool:
    if len(path) != 2 or path[0] != "mcp_servers":
        return True
    transports = {key for _, value in values for key in ("command", "url") if key in value}
    return len(transports) < 2


def _key_label(path: tuple) -> str:
    keys = [part[1] if isinstance(part, tuple) else part for part in path]
    return ".".join(_toml_value("<URL key>" if "://" in key else key) for key in keys)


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


def _matches_composition(contents: bytes, existing: bytes) -> bool:
    if contents == existing:
        return True
    expected, current = (tomllib.loads(value.decode("utf-8")) for value in (contents, existing))
    expected_tui = expected.get("tui", {})
    keep_animations = isinstance(expected_tui, dict) and "animations" in expected_tui
    _normalize_model_migration(expected, current)
    return contents == _encode_profile(_profile_settings(current, keep_animations))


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
        if effort != expected.get("model_reasoning_effort") and effort not in _REASONING_EFFORTS:
            return
        for key in ("model", "model_reasoning_effort"):
            if key in expected:
                current[key] = expected[key]
            else:
                current.pop(key, None)

    if "model_migrations" in expected_notice:
        notice["model_migrations"] = expected_notice["model_migrations"]
    else:
        del notice["model_migrations"]
        if not notice and "notice" not in expected:
            del current["notice"]


def _is_migrated_model(original: object, active: object, migrations: dict[str, str]) -> bool:
    if not isinstance(active, str) or not active:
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
            raise ValueError("occupied composition name")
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
                raise ValueError("occupied composition name")
