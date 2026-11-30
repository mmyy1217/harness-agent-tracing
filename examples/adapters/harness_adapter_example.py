"""Example standalone adapter showing how to map an external harness workspace
into the standard `agent-tracing/ingest@1` contract without coupling the core.

Usage:
    harness-tracer init "Imported Harness Run" --metric latency_ms
    harness-tracer ingest --adapter examples/adapters/harness_adapter_example.py /path/to/harness_project
"""

import json
from pathlib import Path
from typing import Any, Dict, List


def collect(source_path: Path) -> Dict[str, Any]:
    """Read a generic harness directory with `runs/<run_id>/summary.json` files
    and emit an `agent-tracing/ingest@1` payload.
    """
    root = Path(source_path)
    runs_dir = root / "runs"
    attempts: List[Dict[str, Any]] = []
    results: List[Dict[str, Any]] = []
    edges: List[Dict[str, Any]] = []

    if not runs_dir.exists():
        return {"schema": "agent-tracing/ingest@1", "attempts": [], "results": [], "edges": []}

    for run_dir in sorted(runs_dir.iterdir()):
        summary_file = run_dir / "summary.json"
        if not run_dir.is_dir() or not summary_file.exists():
            continue
        data = json.loads(summary_file.read_text(encoding="utf-8"))
        aid = data.get("attempt_id") or data.get("run_id") or run_dir.name
        attempts.append(
            {
                "id": aid,
                "title": data.get("title", aid),
                "hypothesis": data.get("hypothesis", ""),
                "status": data.get("status", "passed"),
                "summary": data.get("summary", ""),
                "metrics": data.get("metrics") or {},
                "ts": data.get("started_at"),
                "updated_at": data.get("ended_at"),
            }
        )
        if data.get("parent_run"):
            edges.append(
                {
                    "source": data["parent_run"],
                    "target": aid,
                    "type": data.get("relation_type", "motivated_by"),
                    "reason": data.get("relation_reason", ""),
                }
            )
        for step in data.get("steps") or []:
            results.append(
                {
                    "attempt_id": aid,
                    "title": step.get("title", step.get("phase", "step")),
                    "status": step.get("status", "passed"),
                    "primitive": step.get("primitive", "eval_perf"),
                    "phase": step.get("phase"),
                    "duration_s": step.get("duration_s"),
                    "started_at": step.get("started_at"),
                    "ended_at": step.get("ended_at"),
                    "metrics": step.get("metrics") or {},
                    "artifacts": step.get("artifacts") or [],
                }
            )

    return {
        "schema": "agent-tracing/ingest@1",
        "attempts": attempts,
        "results": results,
        "edges": edges,
    }
