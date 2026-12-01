# On-the-Fly Workspace & Harness Onboarding

Workspaces and kernel harnesses vary widely (bare CUDA/Triton repos, KernelBench, Operator Harness `.workspace/`, custom benchmark suites). Rather than hardcoding parsers into `agent-tracing`, determine a lightweight collection strategy when entering a repo:

## Step 1: Inspect the Workspace (15–30s)

Check:
1. Where build / accuracy / benchmark / profiler commands live (`Makefile`, `pytest`, `bench.py`, harness scripts).
2. Whether the workspace already writes structured logs/JSON/CSV (e.g., `results.json`, `profile.csv`, `.workspace/<project>/runs/`).
3. What primary metric defines progress (e.g., `latency_ms` lower-is-better, `tflops` / `speedup` higher-is-better).

## Step 2: Pick the Lightest Collection Strategy

| Situation | Recommended Strategy |
| --- | --- |
| Bare repo (no harness) | Use `harness-tracer attempt` + `harness-tracer run --phase ... -- <cmd>` + `phase start` |
| Repo with existing benchmark JSON output | Wrap benchmark with `harness-tracer run --metric-json results.json -- <cmd>` |
| Multi-attempt remote sweep writing span JSONL + `clock.json` | Batch-import atomically with `harness-tracer ingest-spans spans.jsonl --clock-file clock.json --reference-attempts <BASE> --perf-evidence-quality diagnostic` (idempotent, clock-calibrated, folds per-case tables in UI) |
| Operator Harness project (`.workspace/<project>/project.json` with `tracing.enabled: true`) | **Never** double-write manual `init/attempt/result` into the Harness trace; use `$harness-tracer-show` or `harness-tracer --dir <tracing.store_dir> --trace <tracing.trace_id> sync-harness --project-dir .workspace/<project>` |
| Other Harness with its own run ledger | Write a small project-local Python adapter defining `collect(source_path) -> dict` (`agent-tracing/ingest@1`) and run `harness-tracer ingest --adapter adapter.py <dir>` |

See `examples/adapters/harness_adapter_example.py` for a complete ~60-line reference adapter.

## Step 3: Keep Large Artifacts Referenced, Not Copied

Profiler dumps (`nsys`, `ncu`, `msprof`, simulator traces) can be hundreds of megabytes. Always pass them via `--artifact <path>` so `agent-tracing` stores only the path + SHA-256 hash.
