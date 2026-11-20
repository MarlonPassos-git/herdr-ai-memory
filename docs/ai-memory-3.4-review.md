# AI Memory 3.4 integration review

Reviewed on 2026-11-11 against installed AI Memory 3.4.2 and upstream
[v3.4.3](https://github.com/akitaonrails/ai-memory/releases/tag/v3.4.3).
The official 3.4.3 binary, verified against its published SHA-256, reproduces
the same concurrent-context failure. Updating to that release alone is insufficient.

The plugin continues to use the official AI Memory binary. No custom client or
server is installed or required for the plugin changes below. The concurrency
defect is tracked separately in
[upstream #2194](https://github.com/akitaonrails/ai-memory/issues/2194), as a
follow-up to [#987](https://github.com/akitaonrails/ai-memory/issues/987).

## Confirmed context incident

The plugin selected `eengs-519` with `--workstream eengs-519 --fresh` in the
correct checkout. Codex's shared backend retained an older `AI_MEMORY_RUN_ID`.
Two eligible runs in the same `Work` checkout made upstream recovery ambiguous;
the run's context remained undelivered. The startup endpoint nevertheless
claimed a project-wide handoff about another task (`eengs734`).

The saved `eengs-519` native-session association was also already incorrect.
Its original Codex conversation still exists; preventing another wrong delivery
does not repair historical associations or reconstruct their intended history.
Do not rewrite those records directly in SQLite.

The `codex-concurrent-context` E2E reproduces the incident without production
data, credentials or model calls. The old `codex-daemon-context` scenario covered
only one eligible live run and therefore could not detect this failure.

## Upstream proposal

The following direction was evaluated in a separate local worktree. It is not
part of the plugin runtime or the official installed binary.

Keep the shared Codex daemon. Recover a unique saved native-session match before
falling back to sole-candidate checkout recovery, preserving project, owner,
checkout, agent and lease validation. Repeated startup must find an already
linked session after context delivery.

Do not inject or claim project-wide handoffs, interrupted-session recovery or
continuity notices during managed startup. Those sources do not identify the
selected workstream. Explicit claims and unmanaged launches retain their
existing behavior.

When startup is ambiguous or a managed boundary is refused, return a versioned refusal packet. Native Codex
and Claude clients translate it into `continue: false` with a reason before the
first model turn. Both client and server need the patch. New/Fresh sessions
with multiple eligible runs remain ambiguous and must be refused; picking the
newest candidate would reintroduce the bug.

A direct Codex launch can also inherit a stale daemon ID. With no eligible
scoped run it starts without task-continuity injection, rather than blocking
an otherwise unmanaged session or claiming a project handoff.

## Release changes relevant to this plugin

| Upstream change | Decision |
| --- | --- |
| 3.3.1 terminal hook rejection versus renewable lease | Keep official hook/CLI handling; the plugin does not maintain a hook retry spool. Preserve lease and process checks. |
| 3.3.2 Claude `/clear` and `/resume` in ID-pinned runs | Retain upstream session rebinding and the plugin's exact-ID orphan finalization. This is not equivalent to the plugin's Fresh action. |
| 3.4.2 split-project repair | Use the official repair for confirmed repository-identity splits. This incident concerns two tasks in the same project, so project renaming does not fix it. |
| 3.4.3 `agent_mismatch` HTTP 409 | Existing HTTP failures already stop lifecycle operations; the plugin has no retry loop to change. |
| 3.4.3 nearest-marker server profiles | Requires separate validation before adopting multiple servers: SQLite listing and direct lifecycle HTTP must target the same server as the CLI and hooks. A CLI-only routing upgrade does not prove this. |
| 3.4 compact anchors | Keep upstream capture; this plugin does not emit compaction hooks. |
| `AI_MEMORY_AUTO_HANDOFF=off` | Controls creation, not delivery of an existing handoff. It is not the fix for this incident. |
| 3.4.3 search migrations and `--yolo` | Do not upgrade the live store as part of this fix. Back up before upgrading; a migrated 3.4.3 store cannot be opened by 3.4.2. The plugin does not pass `--yolo`. |

These decisions do not change the supported minimum version or global user
configuration. See [the E2E guide](e2e.md#codex-shared-daemon-context) for the
separate one-candidate and concurrent-candidate scenarios.

## Validation

The local upstream patch is based on v3.4.3, without a version bump or schema
migration. Validation on 2026-11-11 passed:

- Upstream `cargo test --workspace`: 7,838 tests passed.
- Upstream `cargo clippy --workspace --all-targets -- -D warnings`,
  `cargo fmt --check`, and `git diff --check`.
- Plugin `python3 scripts/run_tests.py`: 350 tests passed.
- Plugin `python3 -m compileall -q src bin scripts e2e` and `git diff --check`.
- Both native Codex E2Es against the patched client/server; the concurrent
  scenario fails against both official 3.4.2 and 3.4.3 binaries as expected.

All runtime tests used disposable stores and a model endpoint on loopback.
The production installation, store and historical workstream bindings were not
changed. The patch has not been published or installed on this workstation.

## Plugin changes with the official binary

The following changes are implemented independently of the upstream proposal:

- The terminal selector describes session state and managed work, and workspace
  choices show the workstream and agent. Routing uses the original socket or
  workspace ID rather than a display label; canceling preserves existing work.
- Ambiguous project names require an authorized UUID choice that is remembered
  per checkout/server and retained through the lifecycle.
- Workstream switching reuses the agent pane and preserves the editor and layout.
- Fresh restart and cold restore wait for the same shell to become idle after
  preflight, rechecking checkout/pane ownership before submitting a command.
- The concurrent native regression records observable startup behavior and
  detects the known foreign-handoff failure without masking it as a pass.

Validated on 2026-11-11 using the installed official AI Memory 3.4.2:

- `python3 scripts/run_tests.py`: 350 tests passed.
- Native scenarios passed: `terminal-shared-session`, `terminal-reconnect`,
  `project-id-recovery`, `switch-workstream`, `switch-workstream-delayed-shell`,
  `restart-fresh`, `terminal-restore`, and `codex-daemon-context`.
- `codex-concurrent-context` failed as expected on the upstream defect. Its
  native hook delivered `FOREIGN-HANDOFF-734` while the selected managed context
  remained undelivered. This is an outstanding upstream limitation, not a claim
  that the plugin changes resolve context isolation.
