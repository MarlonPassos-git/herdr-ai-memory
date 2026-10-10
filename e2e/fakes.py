"""Deterministic fakes written into the sandbox PATH.

The harness is a single Python process on purpose: the plugin certifies
exactly one foreground child carrying the managed-run environment.
"""

FAKE_HARNESS = '''#!/usr/bin/env python3
"""Deterministic harness stand-in for the E2E sandbox.

Single-process on purpose: the plugin certifies exactly one foreground child
carrying AI_MEMORY_RUN_ID/WORKSTREAM_ID, so a shell wrapper spawning `sleep`
grandchildren would break the identity check. Records lifecycle events in
$E2E_HARNESS_LOG and stays alive until signalled.

E2E_HARNESS_MODE: stay (default, exits on INT/TERM) | stubborn (ignores
INT/TERM so the plugin must escalate) | exit (returns at once).
"""
import os
import signal
import sys
import time

mode = os.environ.get("E2E_HARNESS_MODE", "stay")
log_path = os.environ.get("E2E_HARNESS_LOG", "/dev/null")
agent = os.environ.get("HERDR_AGENT", "unknown")


def record(event: str, detail: str = "") -> None:
    with open(log_path, "a", encoding="utf-8") as handle:
        handle.write(f"{event}\\t{agent}\\t{detail}\\n")


if mode == "exit":
    record("exit", " ".join(sys.argv[1:]))
    raise SystemExit(0)

record("start", " ".join(sys.argv[1:]))


def handle(signum, _frame) -> None:
    record(signal.Signals(signum).name)
    if mode != "stubborn":
        raise SystemExit(0)


for name in ("SIGINT", "SIGTERM", "SIGHUP"):
    signal.signal(getattr(signal, name), handle)

print(f"E2E fake harness ready (mode={mode}): {' '.join(sys.argv[1:])}", flush=True)
while True:
    time.sleep(0.2)
'''

FAKE_FZF = '''#!/usr/bin/env python3
"""Deterministic fzf stand-in for the E2E sandbox.

Selects the row named by E2E_FZF_PICK (exact first tab-delimited field) or the
first non-sentinel row. Mirrors the --expect contract when requested. With
E2E_FZF_PICKS/E2E_FZF_KEYS (comma-separated) both the row and the key advance
per call through E2E_FZF_KEY_FILE, so composed flows can answer several
selectors; E2E_FZF_PICK is the fixed fallback.
"""
import os
import sys
import time

call_log = os.environ.get("E2E_FZF_CALL_LOG", "")
if call_log:
    with open(call_log, "a", encoding="utf-8") as handle:
        handle.write(str(os.getpid()) + "\\n")
gate = os.environ.get("E2E_FZF_GATE", "")
if gate:
    print("E2E picker ready", file=sys.stderr, flush=True)
    while not os.path.exists(gate):
        time.sleep(0.05)

lines = [line.rstrip("\\n") for line in sys.stdin if line.strip()]
want = os.environ.get("E2E_FZF_PICK", "")
key_file = os.environ.get("E2E_FZF_KEY_FILE", "")
keys = [value for value in os.environ.get("E2E_FZF_KEYS", "").split(",") if value]
picks = [value for value in os.environ.get("E2E_FZF_PICKS", "").split(",") if value]
index = 0
if key_file and os.path.exists(key_file):
    try:
        index = int(open(key_file, encoding="utf-8").read().strip() or "0")
    except ValueError:
        index = 0
if keys:
    key = keys[min(index, len(keys) - 1)]
else:
    key = "enter"
if picks:
    want = picks[min(index, len(picks) - 1)]
if key_file:
    with open(key_file, "w", encoding="utf-8") as handle:
        handle.write(str(index + 1))


def row_id(line: str) -> str:
    return line.split("\\t", 1)[0]


chosen = next((line for line in lines if want and row_id(line) == want), None)
if chosen is None:
    chosen = next((line for line in lines if not row_id(line).startswith("__")), None)
if chosen is None:
    chosen = lines[0] if lines else ""
if any(argument.startswith("--expect") for argument in sys.argv[1:]):
    print(key)
if chosen:
    print(chosen)
'''
