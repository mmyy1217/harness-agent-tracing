# Operator Harness Integration (`sync-harness`)

This reference documents the narrow, single-command integration boundary between `harness-tracer` (on the `operator-harness` branch) and `tile-ai/tilelang-mlir-ascend` (`harness` branch).

## Single Interface Command

```bash
harness-tracer sync-harness --project-dir /path/to/workspace/.workspace/<project_id> [--json]
```

- Always pass `--project-dir` explicitly so parallel worktrees never guess the wrong project.
- Validates `project.json` (`operator-harness/project@1`), `search/tree.json` (`operator-harness/search@1` or `@2`), candidate manifests (`operator-harness/candidate@2`), TASK/RESULT headers (`operator-harness/node-task@4`, `operator-harness/node-result@4`), and referenced validation/evidence SHA-256 digests.
- Reads facts from `search/tree.json` and accepted structured artifacts (never treats `STATE.md` as source of truth).
- Separates candidate revisions (Attempts + source snapshots + parent-child diffs) from execution runs (multiple accuracy, performance, analysis, or closed-run items).
- The task window spans coordinator admission through acceptance or closure. Resource reservations describe budget ownership. Execution requests span intent through their terminal event. These can overlap, and each measures a different activity.
- Worker stages come from `HARNESS_PHASE_V1` records in the stdout log bound to the process receipt. Loading, case preparation, correctness, benchmarking, diagnostics and cleanup measure host wall time. TileLang JIT intervals can nest inside any of them. Device kernel samples retain their original units and protocol.
- A sync imports completed or interrupted intervals after the process receipt is available. Place intervals on the shared axis only when their clocks fit the task and request boundaries. Historical timestamped TileLang begin/end lines support approximate elapsed seconds only. Uncovered time, missing boundaries and unsampled stages stay explicit.
- Preserves distinct semantics:
  - `best_attempt_id`: fastest candidate by tracing's primary metric
  - `promoted_attempt_id` + `promoted_info.reason`: candidate explicitly promoted by the Operator Harness coordinator (`promote-candidate` / `tree["best"]`)
  - `selected_attempt_id`: left `null` unless explicitly set for delivery/handoff
- Strictly idempotent via stable upstream-derived `event_id`s: repeating `sync-harness` with no upstream changes appends `0` events.

## Reading contracts, tests and baselines

Open **契约与基线** in the viewer or append `#materials` to its URL. The same reader works in an offline HTML export. Project documents come from the selected project, node tasks and evaluation inputs come from run references, and initial implementation sources come from candidate manifests. The reader shows the originating path and a SHA-256 digest for each embedded text.

The baseline reader follows local source links from the baseline run’s `BASELINE.md`, `SOURCE.md` and `PROTOCOL.md`. Link the actual implementation files or a source tarball from these records. Linked source archives are read in memory and text members are indexed individually. An external repository link documents provenance; its contents are not automatically downloaded.

## Recommended Operator Harness Hook Points

1. **Project opt-in.** Operator Harness installs the bundled, pinned tracer and verifies the local preview URL. Opening the viewer uses the current project's binding.
2. **Live refresh.** Candidate and run registration, job transitions, measurement batches, acceptance and promotion publish ledger progress. The managed loopback viewer also checks for file-only changes to results, deliveries and referenced measurements while open. An explicit show verifies the projection and returns the live URL or a local diagnostic report.
3. **Read-only status.** `tracing-status` compares ledger and report versions with the sync state. The project's private trace directory holds the offline viewer and any `selfcheck-report.json`.
4. **Worker progress.** Live worker heartbeats are provisional. Final durations come from the receipt-bound stdout. Unpaired starts retain an unknown end. Nested compilation is shown inside its enclosing phase when containment is unambiguous.
