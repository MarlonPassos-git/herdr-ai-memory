#!/usr/bin/env python3
"""Prepare synchronized release metadata or extract the tagged release notes."""

import argparse
import re
import subprocess
import tomllib
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
VERSION = r"(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)\.(?:0|[1-9][0-9]*)"
HEADINGS = re.compile(rf"^## \[(Unreleased|{VERSION})\](?: - ([0-9-]+))?$", re.MULTILINE)
RELEASE_LINK = re.compile(rf"^\[(Unreleased|{VERSION})\]: .+$", re.MULTILINE)
REPOSITORY = "https://github.com/MarlonPassos-git/herdr-ai-memory"
MANIFEST = "herdr-plugin.toml"
MODULE = "src/herdr_ai_memory/__init__.py"
README = "README.md"
CHANGELOG = "CHANGELOG.md"
VERSION_LOCATIONS = {
    MANIFEST: r'(?m)^version = "(' + VERSION + r')"\s*$',
    MODULE: r'(?m)^__version__ = "(' + VERSION + r')"\s*$',
    README: r'img\.shields\.io/badge/version-(' + VERSION + r')-',
}


def version_match(content: str, path: str) -> re.Match[str]:
    matches = list(re.finditer(VERSION_LOCATIONS[path], content))
    if len(matches) != 1:
        raise ValueError(f"{path}: expected exactly one stable SemVer version")
    return matches[0]


def read_metadata(root: Path) -> tuple[str, dict[str, str]]:
    files = {path: (root / path).read_text(encoding="utf-8") for path in (*VERSION_LOCATIONS, CHANGELOG)}
    version = tomllib.loads(files[MANIFEST])["version"]
    for path in VERSION_LOCATIONS:
        found = version_match(files[path], path)[1]
        if found != version:
            raise ValueError(f"{path}: found version {found!r}, expected {version!r}")
    return version, files


def release_notes(changelog: str, version: str) -> str:
    headings = list(HEADINGS.finditer(changelog))
    for index, heading in enumerate(headings):
        if heading[1] == version and heading[2]:
            date.fromisoformat(heading[2])
            end = headings[index + 1].start() if index + 1 < len(headings) else len(changelog)
            link = RELEASE_LINK.search(changelog, heading.end(), end)
            if link is not None:
                end = link.start()
            notes = changelog[heading.end():end].strip()
            if notes:
                return notes + "\n"
    raise ValueError(f"{CHANGELOG}: expected a dated, nonempty [{version}] section")


def prepare(root: Path, new_version: str, release_date: date) -> None:
    current_version, files = read_metadata(root)
    current = tuple(map(int, current_version.split(".")))
    requested = tuple(map(int, new_version.split(".")))
    if requested <= current:
        raise ValueError(f"version {new_version!r}: expected a stable version newer than {current_version}")
    changelog = files[CHANGELOG]
    headings = list(HEADINGS.finditer(changelog))
    if len(headings) < 2 or headings[0][1] != "Unreleased" or headings[1][1] != current_version:
        raise ValueError(f"{CHANGELOG}: expected [Unreleased] followed by [{current_version}]")
    unreleased = headings[0]
    if not changelog[unreleased.end():headings[1].start()].strip():
        raise ValueError(f"{CHANGELOG}: expected release notes under [Unreleased]")
    updated = (
        changelog[:unreleased.end()] + f"\n\n## [{new_version}] - {release_date}"
        + changelog[unreleased.end():]
    )
    updated = update_changelog_links(root, updated, current_version, new_version)
    release_notes(updated, new_version)
    for path in VERSION_LOCATIONS:
        match = version_match(files[path], path)
        (root / path).write_text(files[path][:match.start(1)] + new_version + files[path][match.end(1):],
                                 encoding="utf-8")
    (root / CHANGELOG).write_text(updated, encoding="utf-8")


def update_changelog_links(root: Path, changelog: str, current: str, version: str) -> str:
    previous = subprocess.run(
        ["git", "tag", "--list", f"v{current}"], cwd=root, check=True, capture_output=True, text=True,
    ).stdout.strip()
    tag = f"v{version}"
    target = f"compare/{previous}...{tag}" if previous else f"releases/tag/{tag}"
    lines = [
        f"[Unreleased]: {REPOSITORY}/compare/{tag}...main",
        f"[{version}]: {REPOSITORY}/{target}",
    ]
    existing = RELEASE_LINK.search(changelog)
    if existing is None:
        return changelog.rstrip() + "\n\n" + "\n".join(lines) + "\n"
    if existing[1] == "Unreleased":
        return changelog[:existing.start()] + "\n".join(lines) + changelog[existing.end():]
    return changelog[:existing.start()] + "\n".join(lines) + "\n" + changelog[existing.start():]


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="command", required=True)
    prepare_command = commands.add_parser("prepare", help="move Unreleased notes into a new stable version")
    prepare_command.add_argument("version")
    prepare_command.add_argument("--date", type=date.fromisoformat, default=date.today())
    notes_command = commands.add_parser("notes", help="check the tagged metadata and print GitHub Release notes")
    notes_command.add_argument("tag")
    args = parser.parse_args()
    try:
        if args.command == "prepare":
            if not re.fullmatch(VERSION, args.version):
                raise ValueError(f"version {args.version!r}: expected X.Y.Z")
            prepare(ROOT, args.version, args.date)
            print(f"Prepared v{args.version}. Review and commit the updated files before tagging.")
        else:
            version, files = read_metadata(ROOT)
            if args.tag != f"v{version}":
                raise ValueError(f"tag {args.tag!r}: expected v{version}")
            print(release_notes(files[CHANGELOG], version), end="")
    except (KeyError, OSError, ValueError, subprocess.CalledProcessError) as error:
        parser.error(str(error))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
