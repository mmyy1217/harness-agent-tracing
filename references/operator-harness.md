# Operator Harness Integration (`sync-harness`)

This reference documents the narrow, single-command integration boundary between `harness-agent-tracing` (on the `operator-harness` branch) and `tile-ai/tilelang-mlir-ascend` (`harness` branch).

## Single Interface Command

```bash
agent-trace sync-harness --project-dir /path/to/workspace/.workspace/<project_id> [--json]
```

- Always pass `--project-dir` explicitly so parallel worktrees never guess the wrong project.
- Validates `project.json` (`operator-harness/project@1`), `search/tree.json` (`operator-harness/search@1` or `@2`), candidate manifests (`operator-harness/candidate@2`), TASK/RESULT headers (`operator-harness/node-task@4`, `operator-harness/node-result@4`), and referenced validation/evidence SHA-256 digests.
- Reads facts from `search/tree.json` and accepted structured artifacts (never treats `STATE.md` as source of truth).
- Separates candidate revisions (Attempts + source snapshots + parent-child diffs) from execution runs (multiple accuracy, performance, analysis, or closed-run items).
- Uses real timestamps/durations only when present in `process-receipt@1`; never fabricates phase timing.
- Preserves distinct semantics:
  - `best_attempt_id`: fastest candidate by tracing's primary metric
  - `promoted_attempt_id` + `promoted_info.reason`: candidate explicitly promoted by the Operator Harness coordinator (`promote-candidate` / `tree["best"]`)
  - `selected_attempt_id`: left `null` unless explicitly set for delivery/handoff
- Strictly idempotent via stable upstream-derived `event_id`s: repeating `sync-harness` with no upstream changes appends `0` events.

## Recommended Operator Harness Hook Points

1. **Separate installation from per-project enablement**: Install `agent-trace` once globally (validate with read-only `agent-trace doctor`; never run `doctor --repair` automatically). Each Operator Harness project explicitly opts in.
2. **Invoke after `accept` and `promote-candidate`**: When tracing is enabled for a project, the coordinator runs `agent-trace sync-harness --project-dir <project_dir>` immediately after `searchctl` successfully commits `accept` or `promote-candidate`. Do **not** hide failures behind `|| true`; surface sync lag so it can be retried without re-running NPU jobs.
3. **Keep `harness-status` strictly read-only**: `harness-status` reads `<workspace>/.agent-tracing/traces/harness-<project_id>/harness_sync_state.json` to display the viewer path and compare `upstream_event_count` against `search/tree.json` without mutating any project state.
