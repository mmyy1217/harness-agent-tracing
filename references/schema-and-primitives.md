# Schema, Primitives, Blocks & Edge Semantics

## 1. Built-In Primitives (Extensible)

Every `action`, `evidence`, or `result` carries a `primitive` name mapped to a visual category:

| Category | Primitives | Default Phase |
| --- | --- | --- |
| `code_build` | `write_kernel`, `compile` | `edit`, `compile` |
| `verify_diagnose` | `eval_accuracy`, `eval_perf`, `run_simulator`, `run_profiler`, `wait_device` | `eval`, `simulate`, `profile`, `wait_device` |
| `knowledge_input` | `use_skill`, `web_search`, `cite_knowledge`, `analyze` | `analysis` |
| `knowledge_output` | `produce_hot_knowledge`, `suggest_cool_knowledge` | `analysis` |
| `control` | `decision` | `analysis` |

### Registering Custom Primitives

Any agent or harness can extend the vocabulary without modifying core code:

```bash
harness-tracer register-primitive run_ncu \
  --category verify_diagnose \
  --label "Nsight Compute" \
  --default-phase profile
```

Unregistered primitive names are also accepted and rendered cleanly under the `custom` category.

## 2. Control-Flow Blocks (`loop` / `tree`)

Inside an Attempt detail view, events can be grouped into structured containers:

- **`loop`**: Repeated fix/compile/eval iterations inside one Attempt (`--block B1 --iter 1`, `--iter 2`, ...).
- **`tree`**: Local micro-branches explored inside one Attempt (`--block B2 --branch tile_64`, `--branch tile_128`).
- **Auto-folding**: If an Attempt has >= 2 consecutive ungrouped `write_kernel`/`compile`/`eval_*` cycles, the graph builder creates an `auto_grouped: true` loop block while preserving all raw events.

## 3. Edge Types

| Edge Type | Kind | Meaning |
| --- | --- | --- |
| `code_from` | `code` | Reuses code base from source Attempt (auto-inferred from `--from`, explicit `--code-from`, or exact Git parent commit match) |
| `motivated_by` | `causal` | Inspired by source Attempt's measurement, profile, or evidence |
| `pivoted_from` | `causal` | Changed direction after source Attempt failed or underperformed |
| `absorbed` | `causal` | Combined lessons or optimizations from another branch |

Chronological order alone **never** creates an edge.

## 4. Standard Ingestion Contract (`agent-tracing/ingest@1`)

```json
{
  "schema": "agent-tracing/ingest@1",
  "primitives": [
    {"name": "run_ncu", "category": "verify_diagnose", "label": "Nsight Compute", "default_phase": "profile"}
  ],
  "attempts": [
    {
      "id": "A1",
      "title": "Baseline kernel",
      "hypothesis": "Initial reference",
      "status": "passed",
      "metrics": {"latency_ms": 1.2},
      "relations": [{"source": "A0", "type": "motivated_by", "reason": "..."}]
    }
  ],
  "blocks": [
    {"id": "B1", "kind": "loop", "title": "Compile fix loop", "attempt_id": "A1"}
  ],
  "actions": [],
  "evidence": [],
  "results": [],
  "phases": [
    {"attempt_id": "A1", "phase": "compile", "started_at": "...", "ended_at": "..."}
  ],
  "edges": [
    {"source": "A1", "target": "A2", "type": "pivoted_from", "reason": "..."}
  ]
}
```
