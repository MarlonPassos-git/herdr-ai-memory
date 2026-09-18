"""Command-line entry point for the opt-in E2E suite."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time
import uuid
from pathlib import Path

import e2e.scenarios  # noqa: F401 - importing registers every scenario
from e2e.config import (
    DEFAULT_AI_MEMORY_VERSION,
    DEFAULT_HERDR_VERSION,
    DEFAULT_IMAGE,
    ROOT,
)
from e2e.registry import SCENARIOS
from e2e.sandbox import E2EFailure, Sandbox

def build_image(args: argparse.Namespace) -> int:
    """Build the sandbox image with pinned binary versions."""
    command = [
        "docker", "build",
        "-f", str(ROOT / "docker" / "e2e" / "Dockerfile"),
        "--build-arg", f"HERDR_VERSION={args.herdr_version}",
        "--build-arg", f"AI_MEMORY_VERSION={args.ai_memory_version}",
        "-t", args.image,
        str(ROOT / "docker" / "e2e"),
    ]
    return subprocess.run(command, check=False).returncode


def ensure_image(image: str) -> None:
    """Fail with actionable guidance when the sandbox image is missing."""
    probe = subprocess.run(
        ["docker", "image", "inspect", image], check=False, capture_output=True, text=True,
    )
    if probe.returncode != 0:
        raise E2EFailure(
            f"docker image {image!r} not found: run `python3 scripts/run_e2e.py build` first",
        )


def run_in_docker(args: argparse.Namespace) -> int:
    """Run one scenario inside a fresh container from the sandbox image."""
    name = f"herdr-ai-memory-e2e-{uuid.uuid4().hex[:8]}"
    command = [
        "docker", "run", "--name", name, "--init",
        "-v", f"{ROOT}:/plugin:ro",
        "-e", f"E2E_KEEP={'1' if args.keep else '0'}",
        args.image,
        "python3", "/plugin/scripts/run_e2e.py", args.command, "--worker",
    ]
    print(f"docker run {name} ({args.image})")
    try:
        return subprocess.run(command, check=False, timeout=args.timeout).returncode
    except subprocess.TimeoutExpired:
        print(f"FAIL: scenario {args.command} timed out after {args.timeout}s", file=sys.stderr)
        return 1
    finally:
        subprocess.run(["docker", "rm", "-f", name], check=False, capture_output=True)


def run_in_native(args: argparse.Namespace) -> int:
    """Run one scenario directly on the host with a sandboxed HOME."""
    command = [sys.executable, str(ROOT / "scripts" / "run_e2e.py"), args.command, "--worker"]
    if args.keep:
        command.append("--keep")
    return subprocess.run(command, check=False, timeout=args.timeout).returncode


def run_worker(args: argparse.Namespace) -> int:
    """Execute one scenario inside the sandbox (container or host)."""
    scenario_function = SCENARIOS[args.command]
    keep = args.keep or os.environ.get("E2E_KEEP") == "1"
    sandbox = Sandbox(keep=keep)
    started = time.monotonic()
    try:
        scenario_function(sandbox)
    except Exception as error:  # noqa: BLE001 - report any scenario failure as FAIL
        print(f"FAIL: {args.command}: {error}", file=sys.stderr)
        sandbox.dump_logs()
        return 1
    finally:
        sandbox.cleanup()
    print(f"PASS: {args.command} in {time.monotonic() - started:.1f}s")
    return 0


def main(argv: list[str] | None = None) -> int:
    """Parse arguments and dispatch host or worker execution."""
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--sandbox", choices=("docker", "native"), default="docker")
    common.add_argument("--image", default=DEFAULT_IMAGE)
    common.add_argument("--keep", action="store_true")
    common.add_argument("--timeout", type=float, default=300)
    common.add_argument("--herdr-version", default=DEFAULT_HERDR_VERSION)
    common.add_argument("--ai-memory-version", default=DEFAULT_AI_MEMORY_VERSION)
    common.add_argument("--worker", action="store_true", help=argparse.SUPPRESS)

    parser = argparse.ArgumentParser(
        prog="run_e2e.py",
        description="Opt-in end-to-end scenarios for the Herdr AI Memory plugin.",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)
    subparsers.add_parser("build", parents=[common], help="build the sandbox image")
    subparsers.add_parser("list", parents=[common], help="list available scenarios")
    for name in SCENARIOS:
        subparsers.add_parser(name, parents=[common], help=SCENARIOS[name].__doc__)
    args = parser.parse_args(argv)

    if args.command == "build":
        return build_image(args)
    if args.command == "list":
        for name, function in SCENARIOS.items():
            print(f"{name}: {(function.__doc__ or '').strip().splitlines()[0]}")
        return 0
    if args.worker:
        return run_worker(args)
    if args.sandbox == "docker":
        try:
            ensure_image(args.image)
        except E2EFailure as error:
            print(f"FAIL: {error}", file=sys.stderr)
            return 1
        return run_in_docker(args)
    return run_in_native(args)
