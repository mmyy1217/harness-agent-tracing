---
name: harness-tracer
description: Lightweight, pluggable DAG tracing and phase profiling for any KernelAgent (bare Codex/Claude/AGY or any harness; CUDA/Triton/TileLang/Ascend). Use when optimizing a kernel to record attempts, causal pivots, primitive actions, and phase timings into an interactive white-box DAG.
---

# Harness Tracer Skill

For an autonomous TileLang Harness search, enable `require_case_strategies` in the project spec before freezing the exam. Register each candidate with the manifest fields returned by `store.case_strategy_fields(rows)`. Build the rows from the same per-shape route decision used by the implementation. Include the active strategies and their candidate origins for every declared case, including baseline and single-route candidates.


Record **what you tried, what evidence motivated it, what happened, which outcomes triggered subsequent attempts, and where time was spent** — without pre-planning the graph or filling heavy forms.

## Interactive Shortcuts (`/harness-tracer <subcommand>`)

If the user invokes this skill with one of these short arguments, handle it directly and stop:
- **`help`** (`/harness-tracer help`): Reply with a concise Chinese usage guide (how to start an optimization trace, core commands `init / attempt / run / update / sync-usage / render / check --final / serve`, optional `guard` hook, and `/harness-tracer update`). Do **not** modify any files.
- **`update` / `upgrade`** (`/harness-tracer update`): Run `harness-tracer upgrade` (pulls latest repo and automatically re-syncs any copy-mounted `SKILL.md` & `references/`) followed by `harness-tracer doctor`, then report the new commit/version and skill mount status.
- **`status` / `show`** (`/harness-tracer status`): Run `harness-tracer show` and `harness-tracer check` to summarize current trace progress and any warnings.

## Core Principles

1. **Attempt-centric Global DAG**: Each `attempt` is one node in the global graph. Keep titles short and concrete.
2. **Never link by chronology alone — distinguish code inheritance (solid) from non-inherited references (dashed)**:
   - Use `--from <ID>` for normal follow-up iterations: it records both motivation and **automatically inherits `<ID>` as the code parent** (`code_from`, rendered as a **solid** blue inheritance edge).
   - Use `--pivot <ID> --code-from <BASE>` when a failed/slow attempt caused you to abandon `<ID>` and branch from an earlier checkpoint `<BASE>` (`<ID>` renders as a **dashed** red pivot edge; `<BASE>` renders as a **solid** blue inheritance edge).
   - Use `--absorb <ID>` when merging optimizations from another branch into one kernel (rendered as a **solid** green merge edge).
   - Use `--from <ID> --no-code-from` (or combine `--from <REF>` with `--code-from <BASE>`) only for cross-branch inspiration without reusing `<REF>`'s code (rendered as a **dashed** blue reference edge).
   - Leave relations **empty** for genuinely independent ideas — they stay as independent nodes.
3. **Never type timestamps manually**: The CLI timestamps every event automatically. Wrap compile/eval/profile commands with `run --phase <phase> -- <cmd>`, and use `phase start <name>` for non-command phases (`analysis`, `edit`); starting a new phase auto-closes the previous one.
4. **Organize details with Primitives & Blocks**: Tag actions with built-in or custom primitives (`write_kernel`, `compile`, `eval_accuracy`, `eval_perf`, `wait_device`, `run_simulator`, `run_profiler`, `use_skill`, `web_search`, `cite_knowledge`, `produce_hot_knowledge`, `suggest_cool_knowledge`). Use `block start loop|tree` for explicit internal loops or local micro-branches (repeated compile/eval cycles are also auto-folded if ungrouped).
5. **Never Dual-Write Into Operator Harness-Managed Traces**: Before running `harness-tracer init`, check whether an Operator Harness project (`.workspace/<project>/project.json` with `schema: "operator-harness/project@1"` and `tracing.enabled: true`) already manages `(store_dir, trace_id)`. Never mix manual `init/attempt/result/run` events into a Harness-managed trace — use `$harness-tracer-show` (`harness-tracer --dir <tracing.store_dir> --trace <tracing.trace_id> sync-harness --project-dir .workspace/<project>`) for Harness projects, or choose a separate scratch `--id` if you explicitly need an ad-hoc manual trace.
6. **Narrative Language & Rich Code-Linked Explanations (Default: Simplified Chinese `zh-CN`, optional `en`)**: Write natural-language explanations (`attempt` titles, `--idea`/`--hypothesis`, `--summary`, `--reason`, `--abandon-reason`, `write_kernel --detail`, `evidence`/`action` descriptions) in **Simplified Chinese (`zh-CN`) by default**, or in English when the trace is configured with `--lang en` (or `default_language: "en"` in `.agent-tracing/config.json`) or when requested by the user. Always keep CLI commands, primitive names, edge types, metric keys, and hardware terms (`warp`, `CTA`, `shared memory`, `occupancy`, `MTE2`, etc.) in English.
   - **Never write one-phrase placeholders**: Every attempt should let a reviewer understand *both* the optimization rationale and the exact code change without reading external logs:
     - `--idea` (or `--hypothesis`) on `attempt`: state **bottleneck evidence + concrete code/algorithm change + expected gain** (2–3 concrete sentences).
     - `action write_kernel --target <source_file> [--file <extra_file>] --detail "<multi-line explanation>"`: always point `--target`/`--file` at the actual edited kernel file(s) so the tool auto-snapshots the source and computes a parent-child unified diff (works even without Git!), and use `--detail` (or `--detail-file`) to walk through the diff point by point (what code/data structure changed, why it helps hardware execution, and any edge-case tradeoffs).
     - `--summary` on `update`: report **primary metric delta + key non-primary/stress shape behavior + hardware/tradeoff takeaway**.
   - If you receive a `[trace-hint]` or `check` warning about thin explanations or missing code snapshots, immediately run the suggested `action write_kernel` / `update --idea ... --summary ...` command to enrich the record before moving on.

## Live recording and measurement

Create the attempt **before** editing code or starting an experiment. Record each edit or analysis phase while it happens. Wrap each actual build, accuracy test, benchmark and profiler command separately with `harness-tracer run --attempt ID --primitive NAME -- COMMAND`, including remote SSH commands. One wrapper around a whole pipeline records only its outer command. Never reconstruct live attempts in a batch at the end. For historical imports, preserve original timestamps and artifacts when available and leave unknown timing and usage unassigned.

Every performance candidate must report the numeric primary metric declared at initialization, using the same unit, workload and comparison rule. Keep speedup as a separate number. When a run is only diagnostic/co-tenant (not exclusive acceptance), explicitly label it with `--evidence-quality diagnostic` (or `insufficient` / `blocked`) so it never competes with exclusive verified baselines; record device contention / wait timeouts explicitly with `harness-tracer result "..." --primitive wait_device --phase wait_device --status timeout --duration <sec> --error "..."` and `update --blocked-reason "..."`. For a multi-attempt remote sweep producing JSONL spans, use `harness-tracer ingest-spans spans.jsonl --clock-file clock.json --reference-attempts <BASE> --perf-evidence-quality diagnostic` instead of ad-hoc subprocess loops. For a sweep retain per-shape measurements and identify the comparison shape or aggregate explicitly. Failed compiles and unmeasured attempts should carry their actual status without invented metrics. Record which shapes and input distributions passed correctness via explicit `eval_accuracy` results. Attach the raw results and revision used. Keep attempt IDs out of titles and record each confirmed contributing branch using `--absorb`.

For handoff, use `harness-tracer export --format bundle --output experiment.zip`. The archive contains the original events, metadata, stored artifacts and offline viewer. Include externally referenced datasets or profiler directories separately when required for reproduction.

## Quick Workflow

### 0. First-Time Workspace Onboarding & Resuming Existing Traces (30 seconds)

Before tracing in an unfamiliar repo or harness, check `references/workspace-onboarding.md`:
- Inspect how builds, correctness tests, benchmarks, and profilers are invoked.
- Prefer **reusing** existing JSON/CSV outputs or harness logs via `harness-tracer ingest` (or a small local adapter) instead of duplicating work.
- **Check for an existing trace before running `init`**:
  ```bash
  harness-tracer list
  harness-tracer show
  ```
  - If a trace for this operator already exists, **resume it directly** (do **not** re-run `init` — continue with `harness-tracer attempt --from <ID>`).
  - When multiple agents collaborate or hand off work, pass `--actor <name>` so each agent keeps its own `current_attempt` and attribution.
  - Before pausing or handing off, run `harness-tracer phase end` if a phase is open (long idle gaps > 5 min are also excluded from active `unattributed` time automatically).
- Otherwise, initialize a new trace once per operator optimization task:

```bash
harness-tracer init "GEMM FP16 optimization" --operator gemm_fp16 --target "CUDA H100" --metric latency_ms
```

*(If not installed via `pip install -e .`, invoke `python3 -m harness_tracer` with the repo on `PYTHONPATH`.)*

### 1. Record an Attempt & Causal Links

```bash
# Independent attempt (use --idea / --hypothesis for bottleneck + change + expected win)
harness-tracer attempt "Baseline tiled GEMM" --idea "建立可复现基线：按 64x64 分块并在 UB 中缓存权重，验证 FP64 参考精度并采集首轮 msprof 时延。"

# Failed pivot or inspired follow-up (minimum: title + relation + 1-sentence reason)
harness-tracer attempt "Adjust block tiling 64x128" \
  --pivot A2 \
  --code-from A1 \
  --reason "Double buffering spilled registers and gave no speedup" \
  --idea "针对 A2 寄存器溢出问题，回退至 A1 单缓冲并扩大 N 维分块至 128，提高单次 DMA 事务长度以降低 MTE2 占比。"

# After editing kernel code: snapshot source file(s) for auto parent-child diff + write code-linked walkthrough
harness-tracer action write_kernel "实现 64x128 分块与原位写回" \
  --target operators/gemm/kernel.py \
  --detail "1) 将 BLOCK_N 从 64 扩至 128，减少一半 GM->UB DMA 次数；2) 复用输入缓冲做原位写回，保持 UB 占用在 192KB 内；3) 尾块通过掩码边界处理。"
```

### 2. Record Primitives, Phase Timings, and Wrapped Commands

*(Creating an `attempt` automatically sets your actor's `current_attempt`, so you do not need to repeat `--attempt` on `phase start`, `block start`, `action`, `evidence`, `result`, `run`, or `update` — pass `--attempt <ID>` (or positional `<ID>` for `update`) to override, and `--no-attempt` on item/phase commands to detach.)*

```bash
# Non-command phase (auto-timestamps & auto-closes previous open phase)
harness-tracer phase start analysis
harness-tracer action use_skill "Load roofline skill" --target ascend-roofline
harness-tracer action web_search "Check shared memory bank conflict" --target "https://docs.nvidia.com/..."
harness-tracer action cite_knowledge "Prior tiling rule" --target "knowledge/tiling.md"

# Wrap compile / accuracy / benchmark / profiler commands (auto-infers phase/primitive when omitted)
harness-tracer run -- make build
harness-tracer run --metric-regex "latency_ms=latency:\s*([0-9.]+)" -- python3 bench.py
# Remote server via SSH in sandboxed agents (e.g. Codex):
#   - Preferred: request escalated/network permission for the ENTIRE `harness-tracer run --phase ... -- ssh/runner ...` command (do not test inside a no-network sandbox first).
#   - Fallback (if policy only approves running the raw remote launcher directly): record the completed run with
#     `harness-tracer result "<title>" --status passed --primitive eval_perf --phase eval_perf --target "<exact cmd>" --duration <sec> --metric-json <results.json> --log <job.log>`
# Windows shell built-ins: wrap with `cmd /c ...` or `powershell -Command ...`

# Knowledge output primitives
harness-tracer action produce_hot_knowledge "Double buffer > 128KB spills UB"
harness-tracer action suggest_cool_knowledge "Promote UB budget rule"
```

### 3. Close Attempt, Render & Maintain

```bash
harness-tracer update --status abandoned --abandon-reason "No speedup; UB spilled"
harness-tracer update A3 --select --status improved --summary "Selected delivery baseline"  # mark persistent handoff/delivery baseline
harness-tracer render            # writes .agent-tracing/traces/<id>/index.html
harness-tracer render --all      # renders index.html for every trace in the workspace
harness-tracer show              # terminal summary + phase profiling
harness-tracer check --final     # verify primary metrics, closed phases, and fresh render before handoff
harness-tracer serve             # optional live preview at http://127.0.0.1:8765/
harness-tracer doctor [--repair] # verify skill mount, CLI version, and events.jsonl health
harness-tracer upgrade           # fast-forward pull the harness-tracer repo
```

## References

- [Schema, Primitives & Blocks](references/schema-and-primitives.md)
- [Workspace & Harness Onboarding Strategy](references/workspace-onboarding.md)
