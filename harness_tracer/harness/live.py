"""Follow mutable Harness inputs and expose provisional worker progress only in the live view."""
import json
import math
from pathlib import Path
import time

from .. import __version__
from ..graph import build_dag
from ..harness_sync import sync_harness_project
from ..store import atomic_write_json, utc_now
from .contracts import _PHASE_NAMES, _verify_ref, parse_harness_markdown
from .measurements import _rows, COPY_LIMIT


def _file(path):
    return path.is_file() and path.resolve() == path


def _stat(path):
    try:
        stat = path.stat()
        return str(path), stat.st_mtime_ns, stat.st_size, stat.st_ino
    except FileNotFoundError:
        return str(path), None


def _discrepancies(tree, dag, project_dir):
    view = dag["operator_harness"]
    project = view.get("project") or {}
    events = tree.get("events") or []
    last = events[-1].get("operation", {}).get("event_id") if events else None
    runs = (view.get("execution_timeline") or {}).get("runs", [])
    candidates = view.get("candidates") or {}
    checks = {
        "project_id": (tree["project_id"], project.get("project_id")),
        "event_count": (len(events), project.get("upstream_event_count")),
        "last_event": (last, project.get("last_upstream_event_id")),
        "promoted": ((tree.get("best") or {}).get("candidate_id"), project.get("promoted_candidate_id")),
        "runs": (sorted(tree.get("runs", {})), sorted(r["run_id"] for r in runs)),
        "candidates": (sorted(tree.get("candidates", {})), sorted(candidates)),
    }
    issues = [dict(field=k, expected=a, actual=b) for k, (a, b) in checks.items() if a != b]
    newest = {}
    for event in events:
        op = event.get("operation") or {}
        if op.get("op") != "record-measurements":
            continue
        newest[op["candidate_id"]] = op
        cid, rid = op["candidate_id"], op["run_id"]
        batches = candidates.get(cid, {}).get("unaccepted_measurements", [])
        digest = op["evidence"]["sha256"]
        if not any(b["run_id"] == rid and b["sha256"] == digest for b in batches):
            issues.append(dict(field="measurement", candidate_id=cid, run_id=rid, expected=digest, actual=None))
    for cid, op in newest.items():
        rid, ref = op["run_id"], op["evidence"]
        path = _verify_ref(project_dir.parent.parent, project_dir, ref, "published measurement")
        batch = next((b for b in candidates.get(cid, {}).get("unaccepted_measurements", [])
                      if b["sha256"] == ref["sha256"] and b["run_id"] == rid), None)
        if batch and path.stat().st_size <= COPY_LIMIT:
            expected = _rows(path)
            actual = batch.get("rows", [])
            if expected != actual:
                first = next((i for i, (x, y) in enumerate(zip(expected, actual)) if x != y),
                             min(len(expected), len(actual)))
                issues.append(dict(field="measurement_rows", candidate_id=cid, run_id=rid,
                    row=first, expected=expected[first:first+1], actual=actual[first:first+1]))
    return issues


def add_live_phases(project, dag):
    runs = (dag.get("operator_harness", {}).get("execution_timeline") or {}).get("runs", [])
    for run in runs:
        rid = run["run_id"]
        if not run.get("open") or Path(rid).name != rid:
            continue
        for path in (project / "runs" / rid / "evaluations").glob("*/live-phases.json"):
            request = path.parent.name
            job = project / "runs" / rid / "jobs" / request
            identity = dict(project_id=project.name, run_id=rid, request_id=request)
            try:
                if ((job / "process-receipt.json").exists() or not _file(job / "state.json")
                        or not _file(path) or path.stat().st_size > 65536):
                    continue
                state = json.loads((job / "state.json").read_bytes())
                beat = json.loads(path.read_bytes())
                if (state.get("status") != "running" or beat.get("schema") != "operator-harness/live-phases@1"
                        or any(state.get(k) != v or beat.get(k) != v for k, v in identity.items())):
                    continue
                observed_at = path.stat().st_mtime
                age = time.time() - observed_at
                for row in beat["phases"]:
                    elapsed = row.get("elapsed_s")
                    if (row.get("phase") not in _PHASE_NAMES or type(elapsed) not in (int, float)
                            or not math.isfinite(elapsed) or elapsed < 0 or any(row.get(k) != v for k, v in identity.items())):
                        continue
                    run.setdefault("live_phases", []).append(dict(request_id=request, phase=row["phase"],
                        case_id=row.get("case_id"), elapsed_s=elapsed, observed_at=observed_at, stale=not -1 <= age <= 12))
            except (OSError, ValueError, TypeError, KeyError, AttributeError):
                continue


class HarnessPreview:
    def __init__(self, store, binding):
        self.store = store
        self.project = Path(binding["project_dir"])
        self.tree = self.project / "search/tree.json"
        self.command = self.config().get("command")
        self.signature = None
        self.sources = set()
        self.health = {"state": "awaiting_first_sync"}
        self.retry_at = 0.0

    def config(self):
        return json.loads((self.project / "project.json").read_bytes()).get("tracing") or {}

    def inputs(self):
        paths = {self.tree, self.project / "project.json"}
        for pattern in ("runs/*/RESULT.md", "runs/*/TASK.md", "deliveries/*/DELIVERY.md", "*.md"):
            paths.update(p for p in self.project.glob(pattern) if _file(p))
        return tuple(_stat(p) for p in sorted(paths | self.sources))

    def check(self, port, force=False):
        """Run one idempotent projection and verify its result against independent ledger fields."""
        cfg = self.config()
        ws = self.project.parent.parent
        descriptor = self.store.trace_dir / "live-preview.json"
        if (cfg.get("enabled") is not True or cfg.get("command") != self.command
                or cfg.get("trace_id", "harness-" + self.project.name) != self.store.trace_id
                or (ws / cfg.get("store_dir", str(self.project / "tracing"))).resolve() != self.store.base_dir.resolve()
                or json.loads(descriptor.read_bytes()).get("port") != port):
            return {"state": "inactive"}
        if not _file(self.tree):
            return {"state": "missing_tree" if self.store.meta_path.exists() else "awaiting_first_sync"}
        inputs = self.inputs()
        outputs = (self.store.meta_path, self.store.trace_dir / "index.html")
        before = inputs, tuple(_stat(p) for p in outputs)
        if not force and before == self.signature and time.monotonic() < self.retry_at:
            return self.health
        try:
            tree_bytes = self.tree.read_bytes()
            sync_harness_project(self.project, self.store, self.store.trace_id)
            dag = build_dag(self.store)
            view = dag["operator_harness"]
            # Track referenced mutable raw measurements as well as the RESULT that names them.
            sources = {ws / b["source"] for c in view["candidates"].values()
                       for b in c.get("unaccepted_measurements", [])}
            sources.update(ws / m["path"] for m in view.get("materials", []) if m.get("path"))
            for report in self.project.glob("runs/*/RESULT.md"):
                if not _file(report):
                    continue
                try:
                    fields, _ = parse_harness_markdown(report.read_text(encoding="utf-8"))
                except ValueError:
                    continue
                raw = ws / fields.get("performance_evidence", "")
                if report.parent in raw.parents:
                    sources.add(raw)
            issues = _discrepancies(json.loads(tree_bytes), dag, self.project)
            if self.inputs() != inputs or self.tree.read_bytes() != tree_bytes:
                return {"state": "updating"}
            self.sources = {p for p in sources if p.is_relative_to(self.project) and p.resolve() == p}
            if issues:
                self.report("projection_mismatch", issues)
            else:
                self.health = {"state": "current"}
        except (OSError, ValueError, KeyError, TypeError, RuntimeError) as exc:
            self.report("sync_error", [dict(error=str(exc))])
        self.signature = self.inputs(), tuple(_stat(p) for p in outputs)
        self.retry_at = float("inf") if self.health["state"] == "current" else time.monotonic() + 30
        return self.health

    def report(self, state, issues):
        path = self.store.trace_dir / "selfcheck-report.json"
        atomic_write_json(path, dict(state=state, project_id=self.project.name, trace_id=self.store.trace_id,
            version=__version__, runtime=self.command, checked_at=utc_now(), issues=issues,
            reproduce="Open the project with harness-tracer-show and inspect /api/selfcheck."))
        self.health = dict(state=state, report=str(path))
        if issues and issues[0].get("error"):
            self.health["error"] = issues[0]["error"]
