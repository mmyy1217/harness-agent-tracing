---
name: harness-tracer-example
description: Run the Harness Tracer demo in a fresh workspace and open the offline timeline. Use for requests to try Harness Tracer, preview TileLang Harness integration, or see an example operator optimization and its trace.
---

# Harness Tracer Example

Run the bundled example when the user invokes this skill. It explores CPU matrix multiplication with unsigned four-bit inputs across four shapes. The search compares loop reordering, transposed dot products, unrolling and bit-plane reductions. An aligned-only candidate passes a focused run and fails the full exam on a tail case. A later candidate dispatches by reduction depth and gets a separate full rerun with a CPU profile.

1. Use Python 3.10 or later with the tracing-enabled TileLang Harness checkout. If the local checkout is beside the Tracer checkout, the script finds it automatically. Otherwise pass its path with `--tilelang-harness` or use a Python environment with that version installed.
2. Run `python3 <skill-directory>/scripts/demo.py`. This creates a fresh temporary workspace and reports its path, timing results, and the offline HTML path. If the user names a destination, pass `--workspace <path>` and use an empty directory there.
3. Open the reported `viewer_path` when a browser is available. Give the user the page link and measured wall-clock results. In the graph, inspect the failed aligned-only candidate and its tail fix, then select the dispatch candidate to see the source of each route. In the timeline, compare the two evaluations inside `unroll-aligned` and the full profile-backed run `confirm`. The project contract contains the measured speedup by candidate and shape.

The example uses ordinary Python on the CPU. Its diagnostic timings include the layout transforms and can vary with machine load.
